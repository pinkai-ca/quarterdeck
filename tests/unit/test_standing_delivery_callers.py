"""Generated: every test file that calls Service.deliveries is standing, the ordinary ones in every focused run and the
Claude-only ones on --claude-standing alone; each run records what its own selectors did with the Claude-only ones."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import cli, report, run, standing
from tests.testrunner.layout import Refused

TOP = Path(__file__).resolve().parents[2]
OTHER = 'tests/unit/test_other.py'
HELPER_OR_ALIAS = ('tests/integration/test_lock_first_busy_waits.py', 'tests/unit/test_delivery_store_append.py')


def callers(top=TOP):
    """The audit, scoped and fast: only test files whose text names deliveries are parsed."""
    found = set()
    for path in sorted((top / 'tests').rglob('test_*.py')):
        text = path.read_text()
        if 'deliveries' not in text:
            continue
        tree = ast.parse(text, str(path))
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'deliveries'
               for node in ast.walk(tree)):
            found.add(str(path.relative_to(top)))
    return found


def select(*items, top=TOP, lane=None, claude=False):
    args = SimpleNamespace(targets=items, lane=lane, workers=1, claude_standing=claude)
    selected = run.selection(args, top)
    return selected, run.claude_standing(args, top, selected)


def test_every_direct_caller_is_standing_in_exactly_one_set():
    found = callers()
    assert len(found) == 39
    every = standing.FILES + standing.SERVICE_CHANGED + standing.CLAUDE_ONLY
    assert found <= set(every) and len(set(every)) == len(every) == 75  # each in exactly one set
    assert len(standing.FILES) == 67 and len(standing.SERVICE_CHANGED) == 3 and len(standing.CLAUDE_ONLY) == 5
    assert set(HELPER_OR_ALIAS) <= set(standing.FILES) | set(standing.SERVICE_CHANGED)  # ordinary, not Claude-only
    callers_group = standing.GROUPS['Delivery callers']
    assert list(standing.GROUPS)[-1] == 'Delivery callers' and len(callers_group) == 30
    assert callers_group[0] == 'tests/unit/test_stop_wake_composition.py'
    assert all((TOP / name).is_file() for name in every)


def test_the_audit_itself_is_ordinary_standing_and_leaves_the_three_laws_first():
    """Run in every focused selection, so a caller added in a new test file fails its own change's run."""
    audit = str(Path(__file__).resolve().relative_to(TOP))
    assert audit in standing.GROUPS['Repository checks'] and audit in standing.ordinary(TOP)
    assert audit not in standing.CLAUDE_ONLY and audit not in standing.SERVICE_CHANGED
    assert standing.FILES[:3] == ('tests/unit/test_repository.py', 'tests/unit/test_adapter_boundary.py',
                                  'tests/unit/test_storage_writes.py')  # the preview's laws
    assert audit in select(OTHER)[0]['targets']


def test_by_default_the_claude_only_files_are_never_added_and_are_recorded_as_omitted():
    selected, record = select(OTHER)
    assert selected['targets'] == [OTHER, *standing.ordinary(TOP)]
    assert record == {'included': False, 'selected': [], 'covered': [], 'partial': [],
                      'omitted': list(standing.CLAUDE_ONLY), 'absent': []}
    assert standing.claude_line(record) == ('Claude-only standing files: omitted from the selection: '
                                            + ', '.join(standing.CLAUDE_ONLY))


def test_the_switch_adds_them_last_and_records_them_selected():
    selected, record = select(OTHER, claude=True)
    assert selected['targets'] == [OTHER, *standing.ordinary(TOP), *standing.CLAUDE_ONLY]
    assert record['included'] is True and record['selected'] == list(standing.CLAUDE_ONLY)
    assert standing.claude_line(record) == ('Claude-only standing files: selected by --claude-standing: '
                                            + ', '.join(standing.CLAUDE_ONLY))
    fast, record = select(claude=True, lane='fast')
    assert fast['targets'][-len(standing.CLAUDE_ONLY):] == list(standing.CLAUDE_ONLY)
    assert standing.fast_selectors(fast['targets'])
    assert record['selected'] == list(standing.CLAUDE_ONLY)


@pytest.mark.parametrize('item', ['tests/integration', 'tests', standing.CLAUDE_ONLY[0]])
def test_selectors_that_already_cover_a_file_record_it_covered_with_or_without_the_switch(item):
    for claude in (False, True):
        _, record = select(item, claude=claude)
        assert standing.CLAUDE_ONLY[0] in record['covered']
    _, whole = select(lane='whole')
    assert whole['covered'] == list(standing.CLAUDE_ONLY) and whole['included'] is False
    line = standing.claude_line(whole)
    assert line == 'Claude-only standing files: already covered by the selection: ' + ', '.join(standing.CLAUDE_ONLY)
    assert 'omitted' not in line and 'not included' not in line  # nothing ambiguous for a whole run


def test_a_named_node_alone_is_partial_and_the_switch_takes_the_whole_file():
    node = standing.CLAUDE_ONLY[1] + '::test_synthetic'
    selected, record = select(node)
    assert node in selected['targets'] and record['partial'] == [standing.CLAUDE_ONLY[1]]
    line = standing.claude_line(record)
    assert 'node-only selection: ' + standing.CLAUDE_ONLY[1] in line and 'ran' not in line  # no execution claim
    selected, record = select(node, claude=True)
    assert node not in selected['targets'] and standing.CLAUDE_ONLY[1] in selected['targets']
    assert standing.CLAUDE_ONLY[1] in record['selected']


def test_an_older_target_records_them_absent_and_keeps_its_own_standing_absence(tmp_path):
    check = 'tests/unit/test_repository.py'
    (tmp_path / check).parent.mkdir(parents=True)
    (tmp_path / check).touch()
    selected, record = select(check, top=tmp_path, claude=True)
    assert selected['targets'] == [check]
    assert selected['standing_absent'] == [p for p in standing.ordinary(tmp_path) if p != check]  # as before
    assert record['absent'] == list(standing.CLAUDE_ONLY) and record['selected'] == record['omitted'] == []
    assert standing.claude_line(record) == ('Claude-only standing files: absent from the target: '
                                            + ', '.join(standing.CLAUDE_ONLY))


def test_a_target_with_only_the_claude_only_files_is_still_recorded(tmp_path):
    for name in standing.CLAUDE_ONLY[:2]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    other = 'tests/unit/test_other.py'
    (tmp_path / other).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / other).touch()
    selected, record = select(other, top=tmp_path)
    assert selected['targets'] == [other] and record is not None
    assert record['omitted'] == list(standing.CLAUDE_ONLY[:2]) and record['absent'] == list(standing.CLAUDE_ONLY[2:])
    selected, record = select(other, top=tmp_path, claude=True)
    assert selected['targets'] == [other, *standing.CLAUDE_ONLY[:2]]  # what expand adds, the record names
    assert record['selected'] == list(standing.CLAUDE_ONLY[:2]) and record['absent'] == list(standing.CLAUDE_ONLY[2:])


def test_every_kind_is_named_with_its_paths_and_no_empty_kind_is_shown():
    record = {'included': True, 'selected': ['a.py'], 'covered': ['b.py'], 'partial': ['c.py'], 'omitted': [],
              'absent': ['d.py']}
    assert standing.claude_line(record) == ('Claude-only standing files: selected by --claude-standing: a.py; '
                                            'already covered by the selection: b.py; node-only selection: c.py; '
                                            'absent from the target: d.py')
    assert standing.claude_line({'included': False, **{kind: [] for kind in standing.COVERAGE}}) is None


def test_a_project_without_the_standing_set_records_nothing(tmp_path):
    (tmp_path / 'tests').mkdir()
    selected, record = select('tests', top=tmp_path)
    assert record is None


def test_historical_fast_selectors_still_read():
    old = [*standing.FAST_DIRS, *(p for p in standing.FILES[:36] if p.startswith('tests/integration/'))]
    assert standing.fast_selectors(old)
    assert not standing.fast_selectors([*standing.FAST_DIRS, *reversed(standing.CLAUDE_ONLY)])


def test_the_switch_is_refused_for_a_whole_run():
    with pytest.raises(Refused, match='--claude-standing'):
        select(lane='whole', claude=True)


def test_the_cli_takes_the_switch_and_the_report_shows_the_record():
    args = cli.parser().parse_args(['run', '--claude-standing', OTHER])
    assert args.claude_standing is True and args.targets == [OTHER]
    _, record = select(OTHER)
    assert report._claude_standing(record) == ['- ' + standing.claude_line(record)]
    assert report._claude_standing(None) == []  # an older receipt


# --- the slow delivery callers, by whether the target's service may have changed --------------------------------------

def git(top, *args):
    import subprocess
    from tests.testrunner.gitops import git_environment
    env = {**git_environment(), 'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 't@example.org',
           'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 't@example.org'}
    return subprocess.run(['git', '-C', str(top), *args], check=True, capture_output=True, text=True, env=env).stdout


@pytest.fixture
def project(tmp_path):
    """A target checkout with main, the service and every standing file, so only the rule decides."""
    top = tmp_path / 'project'
    for name in (standing.SERVICE, *standing.FILES, *standing.SERVICE_CHANGED):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text('# synthetic\n')
    git(top, 'init', '--quiet', '-b', 'main')
    git(top, 'add', '-A')
    git(top, 'commit', '--quiet', '-m', 'main')

    def commit(name, text, message):
        (top / name).write_text(text)
        git(top, 'add', '-A')
        git(top, 'commit', '--quiet', '-m', message)
    return SimpleNamespace(top=top, commit=commit)


def chosen(top, *items):
    return select(*items, top=top)[0]['targets']


def test_main_itself_and_any_commit_behind_it_take_the_slow_callers(project):
    assert standing.service_changed(project.top)
    assert chosen(project.top, OTHER)[-3:] == list(standing.SERVICE_CHANGED)
    first = git(project.top, 'rev-parse', 'HEAD').strip()
    project.commit('README', 'later\n', 'a later main')
    git(project.top, 'checkout', '--quiet', '--detach', first)  # behind main
    assert standing.service_changed(project.top)


def test_a_later_stack_that_leaves_the_service_unchanged_goes_without_them(project):
    git(project.top, 'checkout', '--quiet', '-b', 'change')
    project.commit('README', 'one\n', 'one')
    project.commit('README', 'two\n', 'two')  # a stack of commits, none touching the service
    assert not standing.service_changed(project.top)
    targets = chosen(project.top, OTHER)
    assert not set(standing.SERVICE_CHANGED) & set(targets) and targets == [OTHER, *standing.FILES]
    project.commit(standing.SERVICE, '# changed and changed back\n', 'touch')
    project.commit(standing.SERVICE, '# synthetic\n', 'back')
    assert not standing.service_changed(project.top)  # proved unchanged against the merge base


def test_a_change_to_the_service_anywhere_in_the_stack_takes_them(project):
    git(project.top, 'checkout', '--quiet', '-b', 'change')
    project.commit(standing.SERVICE, '# changed\n', 'service')
    project.commit('README', 'later\n', 'later')
    assert standing.service_changed(project.top)
    assert chosen(project.top, OTHER)[-3:] == list(standing.SERVICE_CHANGED)


@pytest.mark.parametrize('broken', ['no git', 'no main'])
def test_anything_that_cannot_prove_the_service_unchanged_takes_them(project, broken):
    if broken == 'no git':
        import shutil
        shutil.rmtree(project.top / '.git')
    else:
        git(project.top, 'checkout', '--quiet', '-b', 'change')
        git(project.top, 'branch', '-D', 'main')
    assert standing.service_changed(project.top)


def test_a_slow_caller_named_explicitly_is_selected_whatever_the_rule(project):
    git(project.top, 'checkout', '--quiet', '-b', 'change')
    project.commit('README', 'one\n', 'one')
    named = standing.SERVICE_CHANGED[2]
    node = standing.SERVICE_CHANGED[0] + '::test_synthetic'
    targets = chosen(project.top, named, node)
    assert targets[:2] == [named, node] and targets[2:] == list(standing.FILES)  # a node stays a node, as before
    assert chosen(project.top, 'tests/integration')[0] == 'tests/integration'  # a directory still covers its files


def test_old_fast_receipts_and_the_slow_integration_caller_read():
    slow = [p for p in standing.SERVICE_CHANGED if p.startswith('tests/integration/')]
    usual = [p for p in standing.FILES if p.startswith('tests/integration/')]
    assert standing.fast_selectors([*standing.FAST_DIRS, *usual])
    assert standing.fast_selectors([*standing.FAST_DIRS, *usual, *slow, *standing.CLAUDE_ONLY])
