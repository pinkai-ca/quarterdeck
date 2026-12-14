"""Advisory select against tiny local commits. No collection or run of the fixture projects."""
import json
from pathlib import Path

import pytest

from tests.conftest import git
from tests.testrunner import cli, standing


@pytest.fixture
def project(tmp_path, monkeypatch):
    git(tmp_path, 'init', '-q')
    monkeypatch.chdir(tmp_path)
    return tmp_path


def commit(project, files):
    for name, contents in files.items():
        path = project / name
        if contents is None:
            path.unlink()
        else:
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(contents)
    git(project, 'add', '-A')
    git(project, 'commit', '-qm', 'fixture')
    return git(project, 'rev-parse', 'HEAD')


def preview(base, tip, *lists):
    arguments = ['select', '--base', base, '--tip', tip, '--out', 'preview']
    for index, items in enumerate(lists):
        path = Path(f'files-{index}')
        path.write_text(''.join(line + '\n' for line in items))
        arguments += ['--list', str(path)]
    assert cli.main(arguments, []) == 0
    out = Path('preview')
    result = json.loads((out / 'summary.json').read_text())
    assert result['base'] == base and result['tip'] == tip
    for name in ('required', 'omitted', 'additions', 'node-only', 'missing'):
        lines = (out / (name + '.txt')).read_text().splitlines()
        assert lines == sorted(set(lines))
        assert len(lines) == result['counts'][name.replace('-', '_')]
        result[name] = lines
    return result


def test_cycle_relative_function_import_helper_and_package_initializers(project):
    base = commit(project, {
        'src/pkg/__init__.py': 'raise RuntimeError("never import")',
        'src/pkg/a.py': 'from . import b',
        'src/pkg/b.py': 'from .a import value',
        'src/pkg/sub/__init__.py': '',
        'src/pkg/sub/c.py': 'def load():\n    from .. import a as alias',
        'tests/shared.py': 'from pkg.sub.c import load',
        'tests/test_use.py': 'import tests.shared',
        'tests/sub/other_test.py': 'from tests import shared',
        'tests/test_unrelated.py': 'import pkg',
    })
    middle = commit(project, {'src/pkg/b.py': 'from .a import value\nvalue = 1'})
    tip = commit(project, {'src/pkg/__init__.py': 'raise RuntimeError("still never import")'})
    Path('src/pkg/b.py').write_text('invalid syntax here')
    assert preview(base, middle)['omitted'] == ['tests/sub/other_test.py', 'tests/test_use.py']
    assert preview(middle, tip)['required'] == ['tests/sub/other_test.py', 'tests/test_unrelated.py', 'tests/test_use.py']
    assert not Path('.testruns').exists()
    assert not list(project.rglob('__pycache__'))


def test_old_and_new_names_and_removed_imports_survive(project):
    base = commit(project, {
        'src/pkg/old.py': 'old = 1',
        'tests/glue.py': 'import pkg.old',
        'tests/test_previous.py': 'import tests.glue',
        'tests/test_stale.py': 'import pkg.old',
        'tests/test_next.py': 'import pkg.new',
        'tests/test_removed.py': 'import pkg.old',
    })
    tip = commit(project, {
        'src/pkg/old.py': None, 'src/pkg/new.py': 'old = 1',
        'tests/glue.py': '', 'tests/test_removed.py': None,
        'tests/test_fresh.py': 'raise RuntimeError("never execute")',
    })
    result = preview(base, tip)
    assert result['required'] == ['tests/test_fresh.py', 'tests/test_next.py', 'tests/test_previous.py',
                                  'tests/test_stale.py']
    assert result['changed_prod'] == ['src/pkg/new.py', 'src/pkg/old.py']
    assert result['changed_tests'] == ['tests/test_fresh.py']


def test_conftest_and_literal_plugin_are_scoped_to_descendants(project):
    base = commit(project, {
        'tests/plugin.py': 'VALUE = 1',
        'tests/sub/conftest.py': 'pytest_plugins = ["tests.plugin"]',
        'tests/sub/test_local.py': '', 'tests/sub/deeper/test_local.py': '',
        'tests/neighbor/test_elsewhere.py': '',
    })
    tip = commit(project, {'tests/plugin.py': 'VALUE = 2'})
    assert preview(base, tip)['required'] == ['tests/sub/deeper/test_local.py', 'tests/sub/test_local.py']


def test_dynamic_imports_warn_and_unknown_destinations_do_not_invent_edges(project):
    base = commit(project, {
        'src/pkg/__init__.py': '', 'src/pkg/leaf.py': 'value = 1',
        'tests/test_literal.py': 'from importlib import import_module as load\nload("pkg.leaf")',
        'tests/test_prefix.py': 'import importlib\nimportlib.import_module(f"pkg.{name}")',
        'tests/test_unknown.py': '__import__(name)',
        'tests/test_missing.py': 'from pkg.absent import value',
    })
    tip = commit(project, {'src/pkg/leaf.py': 'value = 2'})
    result = preview(base, tip)
    assert result['required'] == ['tests/test_literal.py', 'tests/test_prefix.py']
    warnings = '\n'.join(result['unresolved_coverage'])
    for text in ('dynamic import', 'dynamic prefix', 'test_unknown.py:1 unbounded', 'unresolved import', 'pkg.absent'):
        assert text in warnings


def test_lists_union_nodes_helpers_and_the_complete_standing_set(project):
    base = commit(project, {**dict.fromkeys(standing.FILES, ''),
                            'tests/helpers.py': '', 'tests/test_extra.py': '', 'tests/test_more.py': ''})
    tip = commit(project, {'tests/test_changed.py': ''})
    first, second, *others = standing.FILES
    result = preview(base, tip, ['# a list', '', first + '::test_a', second + '::test_b', 'tests/helpers.py'],
                     ['.//' + first, first, 'tests/test_extra.py', 'tests/test_more.py::test_c', 'tests/test_gone.py'])
    assert result['counts']['laws'] == 3 and result['counts']['standing'] == len(standing.FILES)
    assert result['required'] == sorted([*standing.FILES, 'tests/test_changed.py'])
    assert result['omitted'] == sorted([second, *others, 'tests/test_changed.py'])
    assert result['node-only'] == [second]
    assert result['missing'] == ['tests/helpers.py', 'tests/test_gone.py']
    assert result['additions'] == ['tests/test_extra.py', 'tests/test_more.py']
    assert result['counts']['covered'] == 1


def test_changed_source_parse_failure_falls_back_to_all_tip_tests(project):
    base = commit(project, {'src/thing.py': '', 'tests/test_a.py': '', 'tests/test_b.py': ''})
    tip = commit(project, {'src/thing.py': 'def broken('})
    result = preview(base, tip)
    assert result['omitted'] == ['tests/test_a.py', 'tests/test_b.py']
    assert any('falling back' in flag for flag in result['unresolved_coverage'])


def test_missing_base_is_an_input_error_and_writes_no_preview(project, capsys):
    tip = commit(project, {'tests/test_one.py': ''})
    assert cli.main(['select', '--base', 'missing', '--tip', tip, '--out', 'preview'], []) == 2
    assert 'unavailable base revision' in capsys.readouterr().err
    assert not Path('preview').exists()


def test_runner_aliases_and_exact_path_references(project):
    base = commit(project, {
        'tests/testrunner/__init__.py': '',
        'tests/testrunner/entry.py': 'from . import helper',
        'tests/testrunner/helper.py': 'version = 1',
        'tests/test_entry.py': 'from testrunner import entry',
        'tests/test_module.py': 'import tests.testrunner.helper',
        'tests/test_path.py': 'source = "tests/testrunner/helper.py"',
        'tests/test_similar.py': 'other = "tests/testrunner/helper.py.old"',
    })
    tip = commit(project, {'tests/testrunner/helper.py': 'version = 2'})
    assert preview(base, tip)['required'] == ['tests/test_entry.py', 'tests/test_module.py', 'tests/test_path.py']


def test_shared_blob_resolves_relative_dynamic_import_in_its_own_package(project):
    load = 'import importlib\nimportlib.import_module(".worker", __package__)'
    base = commit(project, {
        'src/left/__init__.py': '', 'src/right/__init__.py': '',
        'src/left/loader.py': load, 'src/right/loader.py': load,
        'src/left/worker.py': 'a = 1', 'src/right/worker.py': 'a = 1',
        'tests/test_left.py': 'import left.loader', 'tests/test_right.py': 'import right.loader',
    })
    tip = commit(project, {'src/left/worker.py': 'a = 2'})
    assert preview(base, tip)['omitted'] == ['tests/test_left.py']
