"""The opt-in Python package set, with synthetic distributions and import roots only."""

import hashlib
from importlib.machinery import ModuleSpec
import os
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.testrunner import cli, declared, declared_origins, run
from tests.testrunner.layout import Refused


def test_stock_default_and_separate_ordinary_option():
    parse = cli.parser().parse_args
    assert not run.Runner(parse(['run']), []).declared
    assert run.Runner(parse(['run', '--declared-packages']), []).declared
    for incompatible in ('--ci-layout', '--jail', '--quiet-machine'):
        with pytest.raises(Refused, match='ordinary'):
            run.Runner(parse(['run', '--declared-packages', incompatible]), [])


def source(tmp_path):
    folder = tmp_path / 'wheels'
    folder.mkdir()
    scratch = tmp_path / 'run'
    scratch.mkdir()
    return SimpleNamespace(child=lambda name: os.open(tmp_path / name, os.O_DIRECTORY)), folder, scratch


def test_missing_wheel_names_the_file(tmp_path):
    root, _, scratch = source(tmp_path)
    with pytest.raises(Refused) as caught:
        declared.stage(root, scratch)
    assert next(iter(declared.WHEELS)) in str(caught.value)


@pytest.mark.parametrize('content', [b'bad', b'wrong size'])
def test_changed_wheel_cannot_reach_install(tmp_path, monkeypatch, content):
    root, folder, scratch = source(tmp_path)
    monkeypatch.setattr(declared, 'WHEELS', {'a.whl': (3, hashlib.sha256(b'abc').hexdigest())})
    (folder / 'a.whl').write_bytes(content)
    with pytest.raises(Refused, match='a.whl'):
        declared.stage(root, scratch)
    assert not (scratch / 'wheels' / 'a.whl').exists()


def test_only_pins_are_staged_and_the_installer_cannot_resolve_or_fetch(tmp_path, monkeypatch):
    root, folder, scratch = source(tmp_path)
    declared.declaration(Path(__file__).resolve().parents[2])
    assert len(declared.WHEELS) == 9
    monkeypatch.setattr(declared, 'WHEELS', {'a.whl': (3, hashlib.sha256(b'abc').hexdigest())})
    (folder / 'a.whl').write_bytes(b'abc')
    (folder / 'extra.whl').touch()
    local = declared.stage(root, scratch)
    assert list(local.iterdir()) == [local / 'a.whl']
    assert (local / 'a.whl').read_bytes() == b'abc'
    commands = dict(declared.steps('python3', scratch / 'venv', scratch / 'checkout', local))
    assert '--system-site-packages' not in commands['venv']
    for title in ('declared wheels', 'editable dev'):
        argv = commands[title]
        assert {'--no-index', '--no-deps', '--no-build-isolation'} <= set(argv)
        assert all('://' not in str(value) for value in argv)
    assert commands['declared wheels'][-1] == local / 'a.whl'
    assert commands['editable dev'][-1].endswith('/checkout[dev]')
    assert commands['package check'][-1] == 'check'


def test_a_changed_dev_declaration_requires_review(tmp_path):
    (tmp_path / 'pyproject.toml').write_text('[project]\ndependencies = ["new"]\n')
    with pytest.raises(Refused, match='pins'):
        declared.declaration(tmp_path)


def test_borrowed_host_import_fails_the_observer(tmp_path, monkeypatch):
    checkout, lib, standard = (tmp_path / name for name in ('checkout', 'venv/lib', 'standard'))
    module = ModuleType('planted')
    module.__file__ = str(lib / 'planted.py')
    module.__spec__ = ModuleSpec('planted', None, origin=module.__file__)
    modules = {'planted': module}
    assert declared_origins.borrowed(modules, checkout, lib, standard) == []
    module.__spec__.origin = str(standard / 'dist-packages/planted.py')
    assert declared_origins.borrowed(modules, checkout, lib, standard) == ['planted']
    module.__spec__.origin = module.__file__
    module.__path__ = [str(tmp_path / 'user-site')]
    assert declared_origins.borrowed(modules, checkout, lib, standard) == ['planted']
    fake = SimpleNamespace(modules=modules, prefix=str(lib.parent), base_prefix=str(standard))
    monkeypatch.setattr(declared_origins, 'sys', fake)
    config = SimpleNamespace(rootpath=checkout)
    with pytest.raises(RuntimeError, match='planted'):
        declared_origins.observe(config, 'finish')


def test_success_requires_both_edges_for_every_role(tmp_path):
    for role in ('main', 'gw0'):
        (tmp_path / (role + '.origins')).write_bytes(b'start\nfinish\n')
    assert declared.verify_roles(tmp_path, 1) == ['gw0', 'main']
    for mark in (None, b'start\n', b'start\nfinish\nfinish\n'):
        if mark:
            (tmp_path / 'gw1.origins').write_bytes(mark)
        with pytest.raises(Refused, match='gw1'):
            declared.verify_roles(tmp_path, 2)


def test_imported_package_from_an_unrelated_site_is_seen(tmp_path):
    """Use a child so deliberately importing an outside module cannot taint the outer stage-one proof."""
    import subprocess
    import sys
    generated = r"""
from pathlib import Path
import importlib, runpy, sys, sysconfig
api = runpy.run_path(sys.argv[1])
roots = (Path.cwd() / 'checkout', Path(sysconfig.get_path('purelib')), Path(sysconfig.get_path('stdlib')))
outside = Path.cwd() / 'outside'
outside.mkdir()
roots[0].mkdir()
sys.path[:0] = [str(roots[0]), str(outside)]
loader, reload_hook = importlib._bootstrap._load_unlocked, importlib._bootstrap._exec

def interval(case, act):
    seen = api['Imports'](roots)
    seen.start()
    try:
        act()
    finally:
        try:
            seen.stop()
        except RuntimeError as exc:
            assert case and case in str(exc), str(exc)
        else:
            assert not case, case
        assert importlib._bootstrap._load_unlocked is loader and importlib._bootstrap._exec is reload_hook

(outside / 'unlisted_test_module.py').write_text('VALUE = 42')
def transient():
    module = importlib.import_module('unlisted_test_module')
    assert module.VALUE == 42
    assert api['borrowed']({'unlisted_test_module': module}, *roots) == ['unlisted_test_module']
    del sys.modules['unlisted_test_module']
interval('unlisted_test_module', transient)

(roots[0] / 'swapped.py').write_text('VALUE = 1')
import swapped
(outside / 'swapped.py').write_text('VALUE = 2')
sys.path.insert(0, str(outside))
def change():
    assert importlib.reload(swapped) is swapped
    assert swapped.VALUE == 2
    del sys.modules['swapped']
interval('swapped', change)

(outside / 'temporary_namespace').mkdir()
def namespace():
    import temporary_namespace
    assert temporary_namespace.__spec__.origin is None
    del sys.modules['temporary_namespace']
interval('temporary_namespace', namespace)

package = roots[0] / 'inside'
package.mkdir()
(package / '__init__.py').write_text('from .part import VALUE')
(package / 'part.py').write_text('VALUE = 3')
(package / 'broken.py').write_text('raise ValueError(42)')
def normal():
    import inside
    assert inside.VALUE == 3
    try:
        import inside.broken
    except ValueError as exc:
        assert exc.args == (42,)
    else:
        raise AssertionError('lost import exception')
interval(None, normal)
"""
    subprocess.run([sys.executable, '-I', '-B', '-c', generated, str(Path(declared_origins.__file__).resolve())],
                   cwd=tmp_path, check=True, timeout=60)


def fake_bootstrap(monkeypatch):
    def load(spec):
        module = ModuleType(spec.name)
        module.__spec__ = spec
        return module
    hooks = SimpleNamespace(_load_unlocked=load, _exec=lambda spec, module: module)
    monkeypatch.setattr(declared_origins, 'importlib', SimpleNamespace(_bootstrap=hooks))
    return hooks, (hooks._load_unlocked, hooks._exec)


@pytest.mark.parametrize('worker', [None, 'gw0'])
@pytest.mark.parametrize('fault', [None, 'load', 'reload', 'teardown', 'namespace', 'recursion'])
def test_only_an_uninterrupted_interval_marks_finish(tmp_path, monkeypatch, worker, fault):
    hooks, originals = fake_bootstrap(monkeypatch)
    config = SimpleNamespace(rootpath=tmp_path / 'source')
    if worker:
        config.workerinput = {'workerid': worker}
    callbacks = []
    config.add_cleanup = callbacks.append
    session = SimpleNamespace(config=config)
    mark = tmp_path / ((worker or 'main') + '.origins')
    monkeypatch.setattr(declared_origins, 'observe', lambda *_: mark)
    declared_origins.pytest_configure(config)
    declared_origins.pytest_sessionstart(session)
    declared_origins.pytest_sessionfinish(session, 0)
    assert mark.read_bytes() == b'start\n'
    spec = ModuleSpec('unlisted', None, origin=str(tmp_path / 'unlisted.py'))
    if fault == 'load':
        hooks._load_unlocked = originals[0]
    elif fault == 'reload':
        hooks._exec = originals[1]
    elif fault == 'teardown':
        for _ in range(30):
            hooks._load_unlocked(spec)
    elif fault == 'namespace':
        spec.origin = None
        spec.submodule_search_locations = [str(tmp_path / 'other')]
        hooks._load_unlocked(spec)
    elif fault == 'recursion':
        def paths():
            hooks._load_unlocked(spec)
            yield str(config.rootpath)
        spec.origin = None
        spec.submodule_search_locations = paths()
        hooks._load_unlocked(spec)
    close, = callbacks
    if fault:
        with pytest.raises(RuntimeError, match='declared import'):
            close()
        assert mark.read_bytes() == b'start\n'
    else:
        close()
        assert mark.read_bytes() == b'start\nfinish\n'
    assert (hooks._load_unlocked, hooks._exec) == originals


@pytest.mark.parametrize('missing', ['interpreter', '_exec', '_load_unlocked'])
def test_unavailable_import_observation_refuses_before_changing_hooks(monkeypatch, missing):
    hooks, originals = fake_bootstrap(monkeypatch)
    if missing == 'interpreter':
        monkeypatch.setattr(declared_origins, 'sys', SimpleNamespace(implementation=SimpleNamespace(name='other')))
    else:
        delattr(hooks, missing)
    before = vars(hooks).copy()
    with pytest.raises(RuntimeError, match='CPython'):
        declared_origins.Imports(()).start()
    assert vars(hooks) == before
