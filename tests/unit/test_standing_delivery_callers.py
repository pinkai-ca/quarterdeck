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
GUARDS = 'tests/unit/test_adapter_guards.py'  # the Claude-owned adapter guards, standing on Claude alone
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


def select(*items, top=TOP, lane=None, claude=False, seat=None):
    args = SimpleNamespace(targets=items, lane=lane, workers=1, claude_standing=claude,
                           **({} if seat is None else {'claude_seat': seat}))
    selected = run.selection(args, top)
    return selected, run.claude_standing(args, top, selected)


def test_every_direct_caller_is_standing_in_exactly_one_set():
    found = callers()
    assert len(found) == 43
    every = standing.FILES + standing.SERVICE_CHANGED + standing.CLAUDE_ONLY
    assert found <= set(every) and len(set(every)) == len(every) == 80  # each in exactly one set
    assert len(standing.FILES) == 71 and len(standing.SERVICE_CHANGED) == 3 and len(standing.CLAUDE_ONLY) == 6
    assert set(HELPER_OR_ALIAS) <= set(standing.FILES) | set(standing.SERVICE_CHANGED)  # ordinary, not Claude-only
    callers_group = standing.GROUPS['Delivery callers']
    assert list(standing.GROUPS)[-1] == 'Delivery callers' and len(callers_group) == 34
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


def test_the_adapter_guards_stand_on_claude_alone_and_a_fast_lane_covers_them():
    """The sixth Claude-only file: mandatory with --claude-standing on a named run, never added to an ordinary one,
    and covered by a fast lane's own tests/unit directory, so neither appended there nor counted as ordinary."""
    assert standing.CLAUDE_ONLY_GROUPS['Adapter guards on Claude'] == (GUARDS,) and standing.CLAUDE_ONLY[-1] == GUARDS
    assert GUARDS not in standing.FILES + standing.SERVICE_CHANGED + standing.PENDING_CHANGED
    selected, record = select(OTHER)
    assert GUARDS not in selected['targets'] and GUARDS in record['omitted']
    selected, record = select(OTHER, claude=True)
    assert selected['targets'][-1] == GUARDS and GUARDS in record['selected']
    for claude in (False, True):
        fast, record = select(claude=claude, lane='fast')
        assert GUARDS not in fast['targets'] and GUARDS in record['covered']


# --- a run from any program but Claude never collects a Claude-only standing file -------------------------------------

def test_only_a_process_that_claude_code_runs_reads_as_on_claude():
    assert standing.on_claude({'CLAUDECODE': '1'})
    assert not standing.on_claude({}) and not standing.on_claude({'CLAUDECODE': '0'})


@pytest.mark.parametrize('lane, items', [('fast', ()), ('whole', ()), (None, ('tests',)),
                                         (None, ('tests/integration',)), (None, ('tests/unit', OTHER))])
def test_a_run_from_another_program_ignores_every_claude_only_file_under_any_directory(lane, items):
    """One rule for all six: the fast lane, a whole run and any named directory alike, each ignored before the
    selectors, and recorded omitted, never covered or selected."""
    selected, record = select(*items, lane=lane, seat=False)
    assert selected['excluded'] == list(standing.CLAUDE_ONLY) and len(standing.CLAUDE_ONLY) == 6
    assert not set(standing.CLAUDE_ONLY) & set(selected['targets'])
    argv = [str(part) for part in run.pytest_argv(Path('python'), Path('scratch'), 1, selected['targets'],
                                                  excluded=selected['excluded'])]
    ignores = [f'--ignore={name}' for name in standing.CLAUDE_ONLY]
    assert argv[len(argv) - len(selected['targets']) - len(ignores):] == ignores + selected['targets']
    assert record['omitted'] == list(standing.CLAUDE_ONLY) and record['covered'] == record['selected'] == []


@pytest.mark.parametrize('name', standing.CLAUDE_ONLY)
def test_a_run_from_another_program_refuses_a_named_claude_only_file_or_node(name):
    for item in (name, name + '::test_synthetic'):
        with pytest.raises(Refused, match='runs on Claude alone'):
            select(item, seat=False)


def test_a_run_from_another_program_refuses_the_claude_switch():
    with pytest.raises(Refused, match='--claude-standing runs on Claude alone'):
        select(OTHER, claude=True, seat=False)


def test_a_claude_run_keeps_every_claude_only_route():
    for seat in (None, True):  # a caller that names no program reads as Claude, as before
        assert 'excluded' not in select(lane='fast', seat=seat)[0] and 'excluded' not in select(OTHER, seat=seat)[0]
        selected, record = select(OTHER, claude=True, seat=seat)
        assert selected['targets'][-len(standing.CLAUDE_ONLY):] == list(standing.CLAUDE_ONLY)
        assert record['selected'] == list(standing.CLAUDE_ONLY)
        assert select(lane='whole', seat=seat)[1]['covered'] == list(standing.CLAUDE_ONLY)


@pytest.mark.parametrize('value, claude', [('1', True), (None, False)])
def test_the_runner_reads_its_program_from_the_environment(monkeypatch, value, claude):
    if value is None:
        monkeypatch.delenv('CLAUDECODE', raising=False)
    else:
        monkeypatch.setenv('CLAUDECODE', value)
    monkeypatch.setattr(run.resources, 'apply_open_files', lambda: None)
    monkeypatch.setattr(run.gitops, 'resolve', lambda path: SimpleNamespace(top=TOP))
    monkeypatch.setattr(run.gitops, 'dirty', lambda path: [])
    args = SimpleNamespace(target=None, targets=['tests', OTHER], workers=1, timeout=1)
    runner = run.Runner(args, [])
    with pytest.raises(Refused, match='does not exist'):
        runner.main()
    assert args.claude_seat is claude and ('excluded' in runner.selection) is not claude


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
    # A fast lane's directories already cover a Claude-only unit file: it is recorded covered and never appended.
    fast, record = select(claude=True, lane='fast')
    beyond = [p for p in standing.CLAUDE_ONLY if not any(p.startswith(d + '/') for d in standing.FAST_DIRS)]
    within = [p for p in standing.CLAUDE_ONLY if p not in beyond]
    assert fast['targets'][-len(beyond):] == beyond and not set(within) & set(fast['targets'])
    assert standing.fast_selectors(fast['targets'])
    assert record['selected'] == beyond and record['covered'] == within == [GUARDS]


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
    claude = [p for p in standing.CLAUDE_ONLY if p.startswith('tests/integration/')]  # the five a receipt can name
    assert standing.fast_selectors([*standing.FAST_DIRS, *usual])
    assert standing.fast_selectors([*standing.FAST_DIRS, *usual, *slow, *claude])
    assert len(claude) == 5 and GUARDS not in claude  # a receipt from before the sixth still reads the same way
    assert not standing.fast_selectors([*standing.FAST_DIRS, *usual, *slow, *claude, GUARDS])  # never appended


# --- the queue settlement and look tests, by whether the target's pending.py may have changed --------------------------

LOOK = ('one_look(', '.looks()', 'screen_queue', 'Proof.begin', 'holds_screen_queue', 'native_queue')


def look_callers(top=TOP):
    """Every test file whose text calls the look, begins a delivery journal or reads a visible queue's evidence."""
    return {str(path.relative_to(top)) for path in sorted((top / 'tests').rglob('test_*.py'))
            if any(word in path.read_text() for word in LOOK)}


def test_every_look_and_queue_test_stands_on_a_change_to_pending_alone():
    """With the service unchanged, every look and queue test still stands: those in FILES always, the rest by
    PENDING_CHANGED, the service's slow callers among them; only the Claude-only ones wait for --claude-standing."""
    found = look_callers()
    always = set(standing.FILES) | set(standing.CLAUDE_ONLY)
    assert set(standing.PENDING_CHANGED) == found - always, 'kept whole, and nothing else in it'
    assert len(standing.PENDING_CHANGED) == len(set(standing.PENDING_CHANGED)) == 39
    assert not set(standing.PENDING_CHANGED) & always, 'never beside an unconditional set'
    assert set(standing.PENDING_CHANGED) & set(standing.SERVICE_CHANGED) == {'tests/unit/test_door_unread_screen.py'}
    assert 'tests/unit/test_grok_queue_settlement.py' in standing.PENDING_CHANGED  # the case a selection once omitted
    assert all((TOP / name).is_file() for name in standing.PENDING_CHANGED)


@pytest.fixture
def pending_project(tmp_path):
    """A target checkout with main, the service, pending.py and every ordinary standing file."""
    top = tmp_path / 'project'
    for name in (standing.SERVICE, standing.PENDING, *standing.FILES, *standing.SERVICE_CHANGED,
                 *standing.PENDING_CHANGED):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text('# synthetic\n')
    git(top, 'init', '--quiet', '-b', 'main')
    git(top, 'add', '-A')
    git(top, 'commit', '--quiet', '-m', 'main')

    def commit(name, text, message):
        (top / name).write_text(text)
        git(top, 'add', '-A')
        git(top, 'commit', '--quiet', '-m', message)
    git(top, 'checkout', '--quiet', '-b', 'change')
    return SimpleNamespace(top=top, commit=commit)


def test_a_change_to_pending_anywhere_in_the_stack_takes_the_look_and_queue_tests(pending_project):
    pending_project.commit(standing.PENDING, '# changed\n', 'pending')
    pending_project.commit('README', 'later\n', 'later')
    assert standing.pending_changed(pending_project.top) and not standing.service_changed(pending_project.top)
    targets = chosen(pending_project.top, OTHER)
    assert targets == [OTHER, *standing.FILES, *standing.PENDING_CHANGED]
    assert targets.count('tests/unit/test_door_unread_screen.py') == 1, 'the slow look caller, on pending alone'


def test_a_change_to_the_service_alone_takes_its_slow_callers_as_before(pending_project):
    pending_project.commit(standing.SERVICE, '# changed\n', 'service')
    assert standing.service_changed(pending_project.top) and not standing.pending_changed(pending_project.top)
    assert chosen(pending_project.top, OTHER) == [OTHER, *standing.FILES, *standing.SERVICE_CHANGED]


def test_a_stack_that_leaves_pending_unchanged_goes_without_them(pending_project):
    pending_project.commit('README', 'one\n', 'one')
    pending_project.commit(standing.PENDING, '# changed and changed back\n', 'touch')
    pending_project.commit(standing.PENDING, '# synthetic\n', 'back')
    assert not standing.pending_changed(pending_project.top)  # proved unchanged against the merge base
    assert chosen(pending_project.top, OTHER) == [OTHER, *standing.FILES]


def test_with_the_service_also_changed_both_sets_come_in_order_each_file_once(pending_project):
    pending_project.commit(standing.SERVICE, '# changed\n', 'service')
    pending_project.commit(standing.PENDING, '# changed\n', 'pending')
    targets = chosen(pending_project.top, OTHER)
    assert targets == [OTHER, *standing.FILES, *standing.SERVICE_CHANGED,
                       *(name for name in standing.PENDING_CHANGED if name not in standing.SERVICE_CHANGED)]
    assert len(targets) == len(set(targets)) and targets.count('tests/unit/test_door_unread_screen.py') == 1


@pytest.mark.parametrize('broken', ['no git', 'no main'])
def test_anything_that_cannot_prove_pending_unchanged_takes_them(pending_project, broken):
    if broken == 'no git':
        import shutil
        shutil.rmtree(pending_project.top / '.git')
    else:
        git(pending_project.top, 'branch', '-D', 'main')
    assert standing.pending_changed(pending_project.top) and standing.service_changed(pending_project.top)
    assert chosen(pending_project.top, OTHER) == [OTHER, *standing.FILES, *standing.SERVICE_CHANGED,
                                                  *(n for n in standing.PENDING_CHANGED if n not in standing.SERVICE_CHANGED)]


def test_main_itself_takes_them(pending_project):
    git(pending_project.top, 'checkout', '--quiet', 'main')
    assert standing.pending_changed(pending_project.top)


def test_a_node_of_a_look_test_becomes_its_whole_file_once_and_a_named_file_is_not_repeated(pending_project):
    pending_project.commit(standing.PENDING, '# changed\n', 'pending')
    settlement = 'tests/unit/test_grok_queue_settlement.py'
    node = settlement + '::test_grok_visible_queue_waits_past_600s_then_settles_once'
    targets = chosen(pending_project.top, node)
    assert node not in targets and targets.count(settlement) == 1 and targets[0] == settlement, 'the whole file'
    named = 'tests/unit/test_door_one_look.py'
    targets = chosen(pending_project.top, named, OTHER)
    assert targets[:2] == [named, OTHER] and targets.count(named) == 1


def test_an_older_target_without_the_look_tests_records_them_absent(pending_project):
    pending_project.commit(standing.PENDING, '# changed\n', 'pending')
    gone = standing.PENDING_CHANGED[3]
    git(pending_project.top, 'rm', '--quiet', gone)
    git(pending_project.top, 'commit', '--quiet', '-m', 'older layout')
    selected = select(OTHER, top=pending_project.top)[0]
    assert gone not in selected['targets'] and selected['standing_absent'] == [gone]


def test_fast_receipts_with_the_look_tests_still_read():
    usual = [p for p in standing.FILES if p.startswith('tests/integration/')]
    looks = [p for p in standing.PENDING_CHANGED if p.startswith('tests/integration/')]
    slow = [p for p in standing.SERVICE_CHANGED if p.startswith('tests/integration/')]
    assert looks and standing.fast_selectors([*standing.FAST_DIRS, *usual, *looks])
    assert standing.fast_selectors([*standing.FAST_DIRS, *usual, *slow, *looks])
    assert not standing.fast_selectors([*standing.FAST_DIRS, *usual, *reversed(looks)])
