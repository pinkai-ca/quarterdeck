"""Advisory select against tiny local commits. No collection or run of the fixture projects."""
import json
from pathlib import Path

import pytest

from tests.conftest import git
from tests.testrunner import cli, run, selection_check, selection_inspect, standing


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


def focused(project, head, *targets):
    args = cli.parser().parse_args(['run', *targets])
    return run.selection(args, project, head=head)


def test_source_readers_are_required_separately_from_ordinary_imports(project):
    source = 'src/pkg/changed.py'
    readers = {
        'tests/test_method.py': 'import inspect\nfrom pkg import changed\ninspect.getsource(changed.Reader.state)',
        'tests/test_alias.py': 'import inspect as i\nimport pkg.changed as m\nread = i.getsource\nread(m)',
        'tests/test_import.py': ('from inspect import getsource as read\nfrom pkg.changed import Reader as R\n'
                                 'def check():\n    read(object=R.state)'),
        'tests/test_direct.py': 'from inspect import getsource\nimport pkg.changed\ngetsource(pkg.changed.fn)',
        'tests/test_loop.py': ('import inspect\nfrom pkg import changed, other\n'
                               'for n, obj in [(1, changed), (2, other)]: inspect.getsource(obj)'),
        'tests/test_pin.py': ('import inspect\nfrom pkg import changed\n'
                              'def digest(fn): return inspect.getsource(fn)'),
    }
    ordinary = 'tests/test_import_only.py'
    base = commit(project, {
        source: 'raise RuntimeError("never load")', 'src/pkg/other.py': '',
        **{p: 'raise RuntimeError("never execute")\n' + text for p, text in readers.items()},
        ordinary: 'import pkg.changed',
        'tests/test_string.py': 'import pkg.changed\n"inspect.getsource(pkg.changed)"',
        'tests/test_else.py': ('import inspect\nfrom pkg import other as m\n'
                               'def a():\n    from pkg import changed as m\n'
                               'def b(): return inspect.getsource(m)'),
        'tests/test_fake.py': 'from pkg import other as inspect, changed\ninspect.getsource(changed)',
    })
    git(project, 'branch', '-M', 'main')
    git(project, 'checkout', '-qb', 'topic')
    commit(project, {source: 'raise RuntimeError("still never load")'})
    tip = commit(project, {'readme': 'unrelated later commit'})
    proposed = [ordinary, 'tests/test_alias.py', 'tests/test_import.py::test_one']
    result = preview(base, tip, proposed)
    assert ordinary in result['required']
    assert Path('preview/inspected.txt').read_text().splitlines() == sorted(readers)
    assert Path('preview/inspected-omitted.txt').read_text().splitlines() == sorted(set(readers) - {proposed[1]})
    assert any('test_pin.py' in w and 'unresolved inspect.getsource' in w for w in result['unresolved_coverage'])
    selected = focused(project, tip, *proposed)
    assert selected['inspected']['base'] == base
    assert selected['targets'] == [ordinary, proposed[1], 'tests/test_import.py',
                                   *sorted(set(readers) - {proposed[1], 'tests/test_import.py'})]
    assert focused(project, tip, 'tests', *proposed)['targets'] == ['tests']
    assert not list(project.rglob('__pycache__'))


def test_focused_preflight_promotes_readers_in_committed_target_before_setup(project, monkeypatch):
    reader = 'tests/contract/test_terminal.py'
    base = commit(project, {'src/pkg/reader.py': '', 'tests/test_other.py': '',
                            reader: 'import inspect\nfrom pkg import reader\ninspect.getsource(reader.Reader.state)'})
    git(project, 'branch', '-M', 'main')
    git(project, 'checkout', '-qb', 'change')
    tip = commit(project, {'src/pkg/reader.py': 'changed = True'})
    (project / reader).write_text('')  # the scan reads the committed version
    monkeypatch.chdir(project.parent)
    monkeypatch.setattr(run.resources, 'apply_open_files', lambda: None)

    def stop(top):
        raise RuntimeError('stop before setup')

    monkeypatch.setattr(run.gitops, 'dirty', stop)
    args = cli.parser().parse_args(['run', '--target', str(project), 'tests/test_other.py'])
    runner = run.Runner(args, [])
    with pytest.raises(RuntimeError, match='stop before setup'):
        runner.main()
    assert runner.selection['targets'] == ['tests/test_other.py', reader]
    assert runner.selection['inspected'] == dict(base=base, files=[reader], warnings=[], reason=None)
    assert focused(project, tip, '--whole')['targets'] == ['tests']


def test_fast_reader_receipt_and_no_base_fallback_keep_separate_standing_files(project):
    extra = 'tests/integration/test_source.py'
    separate = standing.CLAUDE_ONLY[0]
    code = 'import inspect\nfrom pkg import mod\ninspect.getsource(mod)'
    head = commit(project, {'src/pkg/mod.py': '', 'tests/unit/test_a.py': '', extra: code, separate: code})
    git(project, 'branch', '-M', 'topic')
    selected = focused(project, head)
    assert selected['targets'] == ['tests/unit', extra]
    assert selected['inspected']['reason'] == 'no reliable merge base with main'
    assert selected['inspected']['files'] == sorted([extra, separate])
    assert focused(project, head, '--claude-standing')['targets'] == ['tests/unit', separate, extra]
    saved = {'selection': selected, 'argv': ['python', '-m', 'pytest', *selected['targets']],
             'outcome': {'wrapper_exit': 0}}
    assert selection_check.recorded_selectors(saved)[0] == {Path('tests/unit'), Path(extra)}
    assert not standing.fast_selectors(selected['targets'])
    assert not standing.fast_selectors(selected['targets'], {'files': [extra, extra]})
    git(project, 'branch', 'main')
    assert focused(project, head)['inspected']['reason'] == 'target at or behind main'
    tip = commit(project, {'src/pkg/other.py': ''})
    assert focused(project, tip)['targets'] == ['tests/unit']
    git(project, 'branch', '-f', 'main', tip)
    assert focused(project, head)['targets'] == ['tests/unit', extra]


def test_relative_reader_removal_and_deleted_test(project):
    code = 'from inspect import getsource\nfrom . import helper\ngetsource(helper.fn)'
    base = commit(project, {'tests/helper.py': '', 'tests/test_a.py': code, 'tests/test_removed.py': code})
    tip = commit(project, {'tests/helper.py': None, 'tests/test_a.py': '', 'tests/test_removed.py': None})
    result = preview(base, tip)
    assert result['counts']['inspected'] == 1
    assert Path('preview/inspected.txt').read_text().splitlines() == ['tests/test_a.py']


STAMP = selection_inspect.STAMP_SOURCE
STAMP_MODULE = '''COMMON = ('harness/reader_stamp.py', 'harness/base.py')
CODEX = ('harness/codex.py',)
MODULES = {'codex': tuple(sorted({*COMMON, *CODEX})), 'muse': tuple(sorted({*COMMON, 'harness/muse.py'}))}
ATTRIBUTION = ('order_attribution.py', 'harness/__init__.py')
LAUNCH_ONLY = {'codex': (('seat.py', 'launch only'),)}
'''


def stamp_project(project, **extra):
    files = {STAMP: STAMP_MODULE, selection_inspect.STAMP_TEST: 'def test_stamp(): pass',
             'tests/unit/test_other.py': 'def test_other(): pass', **extra}
    for name in ('harness/base.py', 'harness/codex.py', 'harness/muse.py', 'harness/__init__.py',
                 'order_attribution.py', 'seat.py', 'other.py'):
        files.setdefault('src/quarterdeck/' + name, '')
    base = commit(project, files)
    git(project, 'branch', '-M', 'main')
    git(project, 'checkout', '-qb', 'change')
    return base


def test_the_stamp_sets_read_statically_are_the_live_sets():
    from quarterdeck.harness import reader_stamp
    live = {*reader_stamp.ATTRIBUTION, *(name for modules in reader_stamp.MODULES.values() for name in modules)}
    data = (Path(__file__).parents[2] / STAMP).read_bytes()
    assert selection_inspect.stamp_sets(data) == {'src/quarterdeck/' + name for name in live}


def test_an_import_added_to_a_stamped_reader_requires_the_stamp_test(project, capsys):
    base = stamp_project(project)
    tip = commit(project, {'src/quarterdeck/harness/codex.py': 'import json\nfrom . import base\n'})
    result = preview(base, tip, ['tests/unit/test_other.py'])
    assert result['stamped'] == ['src/quarterdeck/harness/codex.py']
    assert selection_inspect.STAMP_TEST in result['required'] and selection_inspect.STAMP_TEST in result['omitted']
    assert Path('preview/inspected-omitted.txt').read_text().splitlines() == [selection_inspect.STAMP_TEST]
    assert (f'{selection_inspect.STAMP_TEST} required: {selection_inspect.STAMP_REASON} '
            '(src/quarterdeck/harness/codex.py)') in capsys.readouterr().out
    selected = focused(project, tip, 'tests/unit/test_other.py')
    assert selected['targets'] == ['tests/unit/test_other.py', selection_inspect.STAMP_TEST]
    assert selected['inspected'] == dict(base=base, files=[selection_inspect.STAMP_TEST], warnings=[], reason=None,
                                         stamped=['src/quarterdeck/harness/codex.py'])
    assert focused(project, tip)['targets'] == ['tests/unit']  # the fast lane's directory already holds it


def test_every_way_into_a_stamp_set_counts_and_nothing_else_does(project):
    base = stamp_project(project)
    outside = commit(project, {'src/quarterdeck/seat.py': 'x = 1', 'src/quarterdeck/other.py': 'x = 1'})
    result = preview(base, outside)
    assert result['stamped'] == [] and selection_inspect.STAMP_TEST not in result['required']
    assert 'stamped' not in focused(project, outside, 'tests/unit/test_other.py').get('inspected', {})
    previous = outside
    for path in ('src/quarterdeck/harness/muse.py', 'src/quarterdeck/order_attribution.py',
                 'src/quarterdeck/harness/__init__.py', STAMP):
        tip = commit(project, {path: open(path).read() + '\n# changed\n'})
        assert preview(previous, tip)['stamped'] == [path]
        previous = tip
    # A file the tip takes out of a set still counts: the base's sets are read too.
    tip = commit(project, {STAMP: STAMP_MODULE.replace("'harness/codex.py',", ''),
                           'src/quarterdeck/harness/codex.py': 'x = 1'})
    assert preview(previous, tip)['stamped'] == ['src/quarterdeck/harness/codex.py', STAMP]


def test_unreadable_sets_count_every_changed_package_file_and_no_stamp_test_requires_nothing(project):
    base = stamp_project(project)
    tip = commit(project, {STAMP: 'MODULES = (', 'src/quarterdeck/other.py': 'x = 1', 'readme': 'x'})
    result = preview(base, tip)
    assert result['stamped'] == [STAMP, 'src/quarterdeck/other.py']
    assert any(w.startswith(f'tip {STAMP}: stamp sets unreadable (SyntaxError)') for w in result['unresolved_coverage'])
    tip = commit(project, {STAMP: 'COMMON = ()', 'src/quarterdeck/harness/codex.py': 'x = 1'})
    assert any('stamp sets unreadable (ValueError)' in w for w in preview(base, tip)['unresolved_coverage'])
    tip = commit(project, {selection_inspect.STAMP_TEST: None, 'src/quarterdeck/harness/codex.py': 'x = 2'})
    assert preview(base, tip)['stamped'] == []
    assert 'inspected' not in focused(project, tip, 'tests/unit/test_other.py')


def test_the_stamp_line_names_at_most_five_files():
    names = [f'src/quarterdeck/m{n}.py' for n in range(7)]
    assert selection_inspect.stamp_line(names).endswith('src/quarterdeck/m4.py and 2 more)')
