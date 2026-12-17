"""How a run hands its tests to its workers: one shared queue, the longest known groups first.

xdist's own ``load`` distribution with ``--maxschedchunk 1`` gives each worker its running test and one more, and the
next test in the queue to whichever worker finishes. An xdist worker takes its next test before it runs the current
one (pytest's ``nextitem``, which decides what fixtures to tear down), so that successor is bound to it. The guarantee
is therefore exactly: no worker idles while the controller's queue holds an unsent test, and no sent test waits on a
busy worker except that worker's one bound successor. At most (workers - 1) tests start late, each behind its own
worker's running test; with the longest known files first, such a successor comes from the short end of the queue.
``order_plugin`` sets the queue: known groups (test files) longest first, then groups the catalogue does not know,
in collection order. The catalogue is ``durations.json`` beside this file, built by ``catalogue`` from a passed whole
run's result. It holds data alone: its format, the workers it was measured with and seconds per file. Where it came
from (the run, its commit and tree) stays in ``.testruns/catalogues``, under the catalogue's blob. It is one of the
runner's own files, so a run records its blob.

ci.yml hands out its tests the same way: its test step runs ``install-order`` (``install_here``) in its own venv,
then pytest with ``-n 8`` and ``ARGS``. The CI layout reproduces that command (pytest_argv) and installs the same two
files with ``install``.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path, PurePosixPath
import sys
import sysconfig

from . import gitops
from .layout import Refused, Root, run_name, write_json

CATALOGUE = Path(__file__).with_name('durations.json')
PLUGIN = Path(__file__).with_name('order_plugin.py')
FORMAT = 1
PROVENANCE = 'catalogues'  # under .testruns: which saved run each catalogue blob was written from
ARGS = ['-p', 'qd_testrun_order', '--dist', 'load', '--maxschedchunk', '1']


def valid_group(name: object) -> bool:
    if not isinstance(name, str) or not name.endswith('.py') or '::' in name or '\0' in name:
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and '..' not in path.parts and path.parts[:1] == ('tests',)


def check(data: object, where: object) -> dict:
    """The catalogue as the order plugin reads it, or a refusal naming what is wrong."""
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise Refused(f'{where}: not a format {FORMAT} duration catalogue')
    groups, workers = data.get('groups'), data.get('workers')
    if set(data) != {'format', 'groups', 'workers'} or not isinstance(groups, dict):
        raise Refused(f'{where}: a catalogue holds its format, its workers and its groups, and nothing else')
    if type(workers) is not int or workers < 1:
        raise Refused(f'{where}: workers must be a whole number above zero')
    for name, seconds in groups.items():
        if not valid_group(name):
            raise Refused(f'{where}: {name!r} is not a test file under tests/')
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise Refused(f'{where}: {name}: seconds must be a finite number, not below zero')
    return data


def load(path: Path = CATALOGUE) -> dict:
    try:
        return check(json.loads(path.read_text(encoding='utf-8')), path)
    except (OSError, ValueError) as error:
        raise Refused(f'{path}: the duration catalogue cannot be read ({error})') from None


def install(purelib: Path, path: Path = CATALOGUE) -> dict:
    """Put the order plugin and the checked catalogue into the run venv; what was installed, for the result.
    The catalogue is read once and checked before anything is written, and the bytes written are read back."""
    try:
        raw = path.read_bytes()
        data = check(json.loads(raw.decode('utf-8')), path)
    except (OSError, ValueError) as error:
        raise Refused(f'{path}: the duration catalogue cannot be read ({error})') from None
    plugin = PLUGIN.read_bytes()
    (purelib / 'qd_testrun_order.py').write_bytes(plugin)
    (purelib / 'qd_testrun_order.json').write_bytes(raw)
    if ((purelib / 'qd_testrun_order.py').read_bytes() != plugin
            or (purelib / 'qd_testrun_order.json').read_bytes() != raw):
        raise Refused(f'{purelib}: the installed order plugin or catalogue differs from what was written')
    return {'plugin': {'source': str(PLUGIN), 'blob': gitops.blob_sha(plugin)},
            'catalogue': {'source': str(path), 'blob': gitops.blob_sha(raw), 'groups': len(data['groups']),
                          'workers': data['workers']},
            'distribution': ARGS[2:]}


def install_here() -> int:
    """``install-order``: install into the checkout's own ``.venv``, run by that venv's python, as ci.yml's test step
    does. The checkout is the one this tool lies in; any other interpreter or venv is refused before anything is read."""
    venv = Path(__file__).resolve().parents[2] / '.venv'
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != venv.resolve():
        raise Refused(f'install-order installs into this checkout\'s own venv {venv}: run it with {venv}/bin/python')
    purelib = Path(sysconfig.get_path('purelib'))
    if not purelib.is_dir() or purelib.is_symlink() or not purelib.resolve().is_relative_to(venv.resolve()):
        raise Refused(f'{purelib} is not the site-packages of the checkout\'s own venv {venv}')
    installed = install(purelib)
    catalogue = installed['catalogue']
    print(f'testrun: order plugin (blob {installed["plugin"]["blob"]}) and catalogue of {catalogue["groups"]} '
          f'groups measured at {catalogue["workers"]} workers (blob {catalogue["blob"]}) installed in {purelib}, '
          f'for {" ".join(ARGS)}', flush=True)
    return 0


def build(result: dict) -> dict:
    """A catalogue from one saved result: a whole, ordinary run that passed with complete evidence."""
    run = result.get('run')
    selection, outcome = result.get('selection') or {}, result.get('outcome') or {}
    evidence = result.get('evidence') or {}
    if selection.get('name') != 'whole' or result.get('mode') != 'isolated':
        raise Refused(f'run {run}: a catalogue comes from a whole run of the ordinary lane')
    if outcome.get('status') != 'passed' or evidence.get('complete') is not True:
        raise Refused(f'run {run}: a catalogue comes from a run that passed with complete evidence')
    groups = (evidence.get('timing') or {}).get('groups')
    if not isinstance(groups, dict) or not groups:
        raise Refused(f'run {run}: its result records no time per group (a runner older than the catalogue)')
    data = {'format': FORMAT, 'workers': selection.get('workers'),
            'groups': {name: round(seconds, 1) for name, seconds in sorted(groups.items())}}
    return check(data, f'run {run}')


def render(data: dict) -> str:
    """The one text of a catalogue: what ``catalogue`` writes, and what the committed file must be."""
    return json.dumps(data, indent=1, sort_keys=True) + '\n'


def write(run: str, output: str) -> int:
    from .selection_check import read_receipt
    run = run_name(run)
    try:
        project = gitops.resolve(Path.cwd()).project
        result = read_receipt(project, run)
        data = build(result)
    except OSError as error:
        raise Refused(f'run {run}: cannot read the saved result ({error.strerror})') from None
    text = render(data)
    blob = gitops.blob_sha(text.encode())
    root = Root(project)
    try:
        fd = root.child(PROVENANCE)
        try:
            target = result.get('target') or {}
            write_json(fd, blob + '.json', {'run': run, 'head': target.get('head'), 'tree': target.get('tree'),
                                            'workers': data['workers'], 'groups': len(data['groups'])})
        finally:
            os.close(fd)
    finally:
        root.close()
    target = Path(output)
    temporary = target.with_name(f'.{target.name}.{os.getpid()}')
    temporary.write_text(text, encoding='utf-8')
    os.replace(temporary, target)
    print(f'testrun: catalogue of {len(data["groups"])} groups written to {target} (blob {blob}); '
          f'its run is noted in {root.path / PROVENANCE / (blob + ".json")}')
    return 0
