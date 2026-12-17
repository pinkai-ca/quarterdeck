"""The test tool's shared queue: its pytest arguments, the order of its tests and the catalogue behind it."""
import json
import math
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import cli, evidence, order_plugin, run, schedule
from tests.testrunner.layout import Refused

QUEUE = ['-p', 'qd_testrun_order', '--dist', 'load', '--maxschedchunk', '1']


@pytest.mark.parametrize('workers', [0, 2, 8])
def test_pytest_arguments_preserve_workers_and_selection(tmp_path, workers):
    python = tmp_path / 'venv' / 'bin' / 'python'
    scratch = tmp_path / 'scratch'
    targets = ['tests/unit', 'tests/integration/test_example.py::test_selected']
    original_targets = targets.copy()

    arguments = run.pytest_argv(python, scratch, workers, targets)

    expected = [python, '-m', 'pytest', '-q', '-rs', '-p', 'qd_testrun_evidence',
                '-p', 'no:cacheprovider', f'--basetemp={scratch / "tmp" / "b"}']
    if workers:
        expected += ['-n', str(workers), *QUEUE]
    assert arguments == expected + original_targets
    assert targets == original_targets


def test_the_longest_known_groups_start_first_then_unknown_ones_each_in_collected_order():
    nodeids = ['tests/unit/test_a.py::one', 'tests/unit/test_a.py::two', 'tests/unit/test_new.py::x',
               'tests/integration/test_long.py::slow[1]', 'tests/unit/test_b.py::one',
               'tests/integration/test_long.py::slow[2]', 'tests/unit/test_newer.py::y',
               'tests/unit/test_b.py::two']
    seconds = {'tests/unit/test_a.py': 2.0, 'tests/unit/test_b.py': 2.0, 'tests/integration/test_long.py': 90.0}
    ordered = [nodeids[index] for index in order_plugin.order(nodeids, seconds)]
    assert ordered == ['tests/integration/test_long.py::slow[1]', 'tests/integration/test_long.py::slow[2]',
                       'tests/unit/test_a.py::one', 'tests/unit/test_a.py::two',
                       'tests/unit/test_b.py::one', 'tests/unit/test_b.py::two',
                       'tests/unit/test_new.py::x', 'tests/unit/test_newer.py::y']
    assert sorted(ordered) == sorted(nodeids)


def test_an_empty_catalogue_keeps_the_collected_order():
    nodeids = [f'tests/unit/test_{name}.py::case' for name in 'cab'] + ['tests/unit/test_c.py::again']
    assert order_plugin.order(nodeids, {}) == [0, 3, 1, 2]


def test_the_hook_reorders_every_item_once_from_the_installed_catalogue(tmp_path, monkeypatch):
    catalogue = tmp_path / 'qd_testrun_order.json'
    catalogue.write_text(json.dumps({'format': 1, 'workers': 8, 'groups': {'tests/b.py': 5, 'tests/a.py': 1}}))
    monkeypatch.setattr(order_plugin, 'CATALOGUE', str(catalogue))
    items = [SimpleNamespace(nodeid=nodeid) for nodeid in ('tests/a.py::t', 'tests/b.py::t', 'tests/c.py::t')]
    collected = list(items)
    order_plugin.pytest_collection_modifyitems(None, None, items)
    assert [item.nodeid for item in items] == ['tests/b.py::t', 'tests/a.py::t', 'tests/c.py::t']
    assert sorted(map(id, items)) == sorted(map(id, collected))


def test_install_puts_the_plugin_and_the_exact_checked_catalogue_into_the_run_venv(tmp_path):
    source = tmp_path / 'durations.json'
    source.write_text(json.dumps({'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py': 3.5}}))
    purelib = tmp_path / 'site'
    purelib.mkdir()
    installed = schedule.install(purelib, source)
    assert (purelib / 'qd_testrun_order.json').read_bytes() == source.read_bytes()
    assert (purelib / 'qd_testrun_order.py').read_bytes() == schedule.PLUGIN.read_bytes()
    assert installed['catalogue']['groups'] == 1 and installed['catalogue']['workers'] == 8
    assert installed['distribution'] == ['--dist', 'load', '--maxschedchunk', '1']


STALE = {'qd_testrun_order.py': b'# a stale plugin\n', 'qd_testrun_order.json': b'{"format": 1}\n'}


@pytest.mark.parametrize('catalogue', [None, b'not json', b'\xff\xfe', b'{"format": 2, "workers": 8, "groups": {}}',
                                       b'{"format": 1, "workers": 8, "groups": {"tests/a.py": -1}}'])
def test_install_refuses_a_bad_catalogue_before_writing_and_leaves_a_stale_pair_as_it_was(tmp_path, catalogue):
    source = tmp_path / 'durations.json'
    if catalogue is not None:
        source.write_bytes(catalogue)
    purelib = tmp_path / 'site'
    purelib.mkdir()
    for name, data in STALE.items():
        (purelib / name).write_bytes(data)
    with pytest.raises(Refused, match='durations.json'):
        schedule.install(purelib, source)
    assert {path.name: path.read_bytes() for path in purelib.iterdir()} == STALE


def test_install_replaces_a_stale_pair_with_the_exact_checked_bytes(tmp_path):
    source = tmp_path / 'durations.json'
    source.write_bytes(b'{"format": 1, "groups": {"tests/unit/test_a.py": 2}, "workers": 4}\n')
    purelib = tmp_path / 'site'
    purelib.mkdir()
    for name, data in STALE.items():
        (purelib / name).write_bytes(data)
    installed = schedule.install(purelib, source)
    assert (purelib / 'qd_testrun_order.json').read_bytes() == source.read_bytes()
    assert (purelib / 'qd_testrun_order.py').read_bytes() == schedule.PLUGIN.read_bytes()
    assert installed['catalogue']['workers'] == 4 and installed['catalogue']['source'] == str(source)


def site_packages(monkeypatch, purelib):
    monkeypatch.setattr(schedule, 'sysconfig',
                        SimpleNamespace(get_path=lambda name: str(purelib) if name == 'purelib' else None))


def synthetic_checkout(tmp_path, monkeypatch, *, prefix=None, base_prefix='/synthetic/base'):
    """schedule as if it lay in a checkout under tmp_path, run by that checkout's own .venv (or by PREFIX)."""
    top = tmp_path / 'checkout'
    venv = top / '.venv'
    purelib = venv / 'lib' / 'site-packages'
    purelib.mkdir(parents=True)
    monkeypatch.setattr(schedule, '__file__', str(top / 'tests' / 'testrunner' / 'schedule.py'))
    monkeypatch.setattr(schedule, 'sys', SimpleNamespace(prefix=str(prefix or venv), base_prefix=base_prefix))
    site_packages(monkeypatch, purelib)
    return venv, purelib


def test_install_order_installs_into_the_checkouts_own_venv(tmp_path, monkeypatch, capsys):
    venv, purelib = synthetic_checkout(tmp_path, monkeypatch)
    assert schedule.install_here() == 0
    assert (purelib / 'qd_testrun_order.json').read_bytes() == schedule.CATALOGUE.read_bytes()
    assert (purelib / 'qd_testrun_order.py').read_bytes() == schedule.PLUGIN.read_bytes()
    out = capsys.readouterr().out
    assert f'installed in {purelib}' in out and '-p qd_testrun_order --dist load --maxschedchunk 1' in out


@pytest.mark.parametrize('other', ['another-venv', 'not-a-venv'])
def test_install_order_refuses_any_interpreter_but_the_checkouts_own_venv(tmp_path, monkeypatch, other):
    prefix = tmp_path / 'elsewhere'
    options = {'prefix': prefix} if other == 'another-venv' else {'prefix': prefix, 'base_prefix': str(prefix)}
    venv, purelib = synthetic_checkout(tmp_path, monkeypatch, **options)
    with pytest.raises(Refused, match='own venv'):
        schedule.install_here()
    assert list(purelib.iterdir()) == []


def test_install_order_refuses_a_site_packages_outside_the_checkouts_venv(tmp_path, monkeypatch):
    venv, purelib = synthetic_checkout(tmp_path, monkeypatch)
    outside = tmp_path / 'outside'
    outside.mkdir()
    site_packages(monkeypatch, outside)
    with pytest.raises(Refused, match='is not the site-packages'):
        schedule.install_here()
    assert list(outside.iterdir()) == [] and list(purelib.iterdir()) == []


@pytest.mark.parametrize('data', [
    [], {'format': 2, 'workers': 8, 'groups': {}}, {'format': 1, 'groups': {}},
    {'format': 1, 'workers': 8, 'groups': {}, 'run': '20261206-120000-abcd'},
    {'format': 1, 'workers': 8, 'groups': {}, 'source': {'head': 'a' * 40}},
    {'format': 1, 'workers': 0, 'groups': {}}, {'format': 1, 'workers': 8.0, 'groups': {}},
    {'format': 1, 'workers': 8, 'groups': []},
    {'format': 1, 'workers': 8, 'groups': {'/etc/test_a.py': 1}},
    {'format': 1, 'workers': 8, 'groups': {'tests/../test_a.py': 1}},
    {'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py::case': 1}},
    {'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py': -1}},
    {'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py': math.inf}},
    {'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py': '3'}},
    {'format': 1, 'workers': 8, 'groups': {'tests/unit/test_a.py': True}},
])
def test_a_malformed_catalogue_is_refused_before_anything_runs(data):
    with pytest.raises(Refused):
        schedule.check(data, 'catalogue')


def test_the_tools_own_catalogue_is_exactly_what_catalogue_writes_and_names_no_run():
    data = schedule.load()
    assert schedule.CATALOGUE.read_text(encoding='utf-8') == schedule.render(data)
    text = schedule.CATALOGUE.read_text(encoding='utf-8')
    assert set(data) == {'format', 'workers', 'groups'}  # data alone: no run, commit, path or seat
    assert not re.search(r'\d{8}-\d{6}-[0-9a-f]{4}|[0-9a-f]{40}|/home/|worker\d|/dev/shm', text)


def whole_result(**changes):
    result = {'run': 'r1', 'mode': 'isolated', 'selection': {'name': 'whole', 'targets': ['tests'], 'workers': 8},
              'outcome': {'status': 'passed'}, 'target': {'head': 'a' * 40, 'tree': 'b' * 40},
              'evidence': {'complete': True, 'timing': {'groups': {'tests/unit/test_b.py': 1.26,
                                                                   'tests/unit/test_a.py': 30.04}}}}
    result.update(changes)
    return result


def test_a_catalogue_is_built_from_a_passed_whole_ordinary_run():
    data = schedule.build(whole_result())
    assert data == {'format': 1, 'workers': 8,
                    'groups': {'tests/unit/test_a.py': 30.0, 'tests/unit/test_b.py': 1.3}}


@pytest.mark.parametrize('changes', [
    {'mode': 'ci-layout'}, {'selection': {'name': 'fast', 'targets': ['tests/unit'], 'workers': 16}},
    {'outcome': {'status': 'failed'}}, {'evidence': {'complete': False, 'timing': {'groups': {'tests/a.py': 1}}}},
    {'evidence': {'complete': True}},
])
def test_no_catalogue_comes_from_another_lane_a_failed_run_or_one_without_timing(changes):
    with pytest.raises(Refused):
        schedule.build(whole_result(**changes))


def test_the_catalogue_verb_names_its_run_and_output():
    args = cli.parser().parse_args(['catalogue', '20261206-120000-abcd', '--output', 'out.json'])
    assert (args.verb, args.run, args.output) == ('catalogue', '20261206-120000-abcd', 'out.json')


def test_timing_counts_each_workers_busy_seconds_tests_and_last_report_and_each_groups_seconds():
    main = [{'kind': 'start', 'at': 100.0}]
    for node, nodeid, at, durations in (('gw0', 'tests/a.py::one', 101.0, (0.5, 2.0, 0.5)),
                                        ('gw1', 'tests/b.py::two', 104.0, (0.0, 1.0, 0.0)),
                                        ('gw0', 'tests/a.py::three', 109.5, (0.0, 3.0, None))):
        for when, seconds in zip(('setup', 'call', 'teardown'), durations):
            main.append({'kind': 'report', 'nodeid': nodeid, 'when': when, 'duration': seconds, 'node': node, 'at': at})
    found = evidence.timing(main)
    assert found['workers'] == {'gw0': {'busy': 6.0, 'tests': 2, 'last': 9.5},
                                'gw1': {'busy': 1.0, 'tests': 1, 'last': 4.0}}
    assert found['groups'] == {'tests/a.py': 6.0, 'tests/b.py': 1.0}


def test_timing_reads_evidence_that_lacks_times_durations_or_names():
    main = [{'kind': 'start'}, {'kind': 'report', 'when': 'call', 'nodeid': 'tests/a.py::t', 'node': 'gw0'},
            {'kind': 'report', 'when': 'teardown', 'duration': float('nan'), 'at': 3.0, 'node': 7},
            {'kind': 'report'}]
    found = evidence.timing(main)
    assert found['workers'] == {'gw0': {'busy': 0.0, 'tests': 0, 'last': None},
                                'main': {'busy': 0.0, 'tests': 1, 'last': None}}
    assert found['groups'] == {'tests/a.py': 0.0}


class Worker:
    """xdist's view of a worker node, as its scheduler uses it."""

    def __init__(self, name):
        self.gateway = SimpleNamespace(id=name)
        self.shutting_down = False

    def send_runtest_some(self, items):
        pass

    def shutdown(self):
        self.shutting_down = True


def queue(names, workers):
    from xdist.scheduler.load import LoadScheduling
    assert schedule.ARGS[schedule.ARGS.index('--dist') + 1] == 'load'
    chunk = int(schedule.ARGS[schedule.ARGS.index('--maxschedchunk') + 1])
    config = SimpleNamespace(getvalue=lambda name: [f'{len(workers)}*popen'] if name == 'tx' else None,
                             getoption=lambda name: chunk if name == 'maxschedchunk' else None)
    scheduler = LoadScheduling(config)
    for worker in workers:
        scheduler.add_node(worker)
        scheduler.add_node_collection(worker, names)
    scheduler.schedule()
    return scheduler


def test_the_queues_tail_leaves_only_each_busy_workers_bound_successor():
    # xdist's worker takes its next test before it runs the current one (runtest_protocol's nextitem), so that
    # successor is bound to it and no scheduler can move it. The shared queue's guarantee is therefore: no worker
    # idles while the controller holds an unsent test, and a busy worker holds only its running test and that one
    # successor. The interleaving: the slow worker runs t2 while the fast one finishes t0, t1 and t4.
    fast, slow = Worker('fast'), Worker('slow')
    scheduler = queue([f'tests/unit/test_{n}.py::case' for n in range(5)], [fast, slow])
    assert scheduler.node2pending == {fast: [0, 1], slow: [2, 3]}
    for item in (0, 1, 4):
        assert scheduler.node2pending[fast][0] == item  # t4 is the last sent; shutdown follows it at once
        scheduler.mark_test_complete(fast, item, duration=0.01)
    assert fast.shutting_down and scheduler.node2pending[fast] == [] and scheduler.pending == []
    assert scheduler.node2pending[slow] == [2, 3]  # t2 running, t3 its bound successor: the boundary


@pytest.mark.parametrize('tests', [3, 5, 7])
def test_in_every_completion_order_no_worker_idles_while_an_unsent_test_remains(tests):
    names = [f'tests/unit/test_{n}.py::case' for n in range(tests)]

    def explore(done):
        workers = [Worker('a'), Worker('b')]
        scheduler = queue(names, workers)
        for name in done:
            worker = next(w for w in workers if w.gateway.id == name)
            scheduler.mark_test_complete(worker, scheduler.node2pending[worker][0], duration=0.01)
        for worker in workers:
            assert len(scheduler.node2pending[worker]) <= 2  # its running test and one bound successor
            assert not worker.shutting_down or scheduler.pending == []
            assert worker.shutting_down or scheduler.node2pending[worker] or not scheduler.pending
        busy = [w.gateway.id for w in workers if scheduler.node2pending[w]]
        if not busy:
            assert len(done) == tests
        for name in busy:
            explore(done + [name])

    explore([])


def test_catalogue_writes_the_canonical_file_and_keeps_its_run_in_private_provenance(tmp_path, monkeypatch):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path / '.gitignore').write_text('.testruns/\n')
    subprocess.run(['git', '-C', str(tmp_path), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                    'commit', '-q', '--allow-empty', '-m', 'a project'], check=True)
    results = tmp_path / '.testruns' / 'results' / '20261206-120000-abcd'
    results.mkdir(parents=True, mode=0o700)
    os.chmod(tmp_path / '.testruns', 0o700)
    os.chmod(results.parent, 0o700)
    (results / 'result.json').write_text(json.dumps({'format': 1, **whole_result(run='20261206-120000-abcd')}))
    monkeypatch.chdir(tmp_path)
    assert schedule.write('20261206-120000-abcd', 'out.json') == 0
    text = (tmp_path / 'out.json').read_text()
    assert text == schedule.render(schedule.build(whole_result(run='20261206-120000-abcd')))
    assert '20261206-120000-abcd' not in text
    note = tmp_path / '.testruns' / 'catalogues' / (schedule.gitops.blob_sha(text.encode()) + '.json')
    assert {key: json.loads(note.read_text())[key] for key in ('run', 'head', 'tree')} == {
        'run': '20261206-120000-abcd', 'head': 'a' * 40, 'tree': 'b' * 40}
