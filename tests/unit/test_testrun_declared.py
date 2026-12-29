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


def test_imported_package_from_an_unrelated_site_is_seen(tmp_path, monkeypatch):
    import importlib
    import sys

    site = tmp_path / 'outside'
    site.mkdir()
    (site / 'unlisted_test_module.py').write_text('VALUE = 42\n')
    monkeypatch.syspath_prepend(str(site))
    name = 'unlisted_test_module'
    try:
        module = importlib.import_module(name)
        assert declared_origins.borrowed({name: module}, tmp_path / 'checkout', tmp_path / 'lib',
                                         tmp_path / 'standard') == [name]
    finally:
        sys.modules.pop(name, None)
