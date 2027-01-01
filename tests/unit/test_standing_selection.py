"""Focused selection and saved selectors, using paths only. No nested run."""
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from tests.testrunner import run, selection_check, standing
from tests.testrunner.layout import Refused


TOP = Path(__file__).resolve().parents[2]
CHECK = 'tests/unit/test_repository.py'
OTHER = 'tests/unit/test_other.py'
DRILL = 'tests/integration/test_drill_round2.py'
ENDPOINT = 'tests/integration/test_up_local_endpoint.py'


def select(*items, top=TOP, lane=None):
    return run.selection(SimpleNamespace(targets=items, lane=lane, workers=1), top)


def make_files(top, *paths):
    for name in paths:
        path = top / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def receipt(selection):
    argv = run.pytest_argv(Path('python'), Path('scratch'), selection['workers'], selection['targets'])
    return {'outcome': {'wrapper_exit': 0}, 'selection': selection, 'argv': list(map(str, argv))}


def test_canonical_groups_are_whole_existing_files_and_already_expanded_lists_are_stable():
    assert len(set(standing.FILES)) == len(standing.FILES) == 74
    assert all(name.startswith('tests/') and name.endswith('.py') and (TOP / name).is_file()
               for name in standing.FILES)
    usual = standing.ordinary(TOP)  # FILES, and the slow callers where this checkout's service may have changed
    supplied = [OTHER, *reversed(usual)]
    assert select(*supplied)['targets'] == supplied
    assert select(OTHER)['targets'] == [OTHER, *usual]


def test_an_unrelated_run_includes_subscription_moves_and_held_drops_once():
    targets = select(OTHER)['targets']
    for name in ('test_claude_plan_limit_turn', 'test_claude_unread_before_refusal', 'test_fresh_hold_success'):
        assert targets.count(f'tests/unit/{name}.py') == 1


def test_standing_node_becomes_one_whole_file_at_first_position_and_other_nodes_survive():
    first = 'tests/unit/test_ship_selection.py'
    node = OTHER + '::Test::test_case[a//b::c]'
    another = OTHER + '::Test::test_case[d]'
    selected = select('./' + first + '::test_a', node, './' + node, another, first, first + '::test_b')
    assert selected['targets'] == [first, node, another, *(p for p in standing.ordinary(TOP) if p != first)]
    full, nodes = selection_check.recorded_selectors(receipt(selected))
    assert full == set(map(PurePosixPath, standing.ordinary(TOP)))
    assert nodes == {PurePosixPath(OTHER)}


def test_directories_in_either_order_cover_only_their_descendants(tmp_path):
    neighbor = 'tests/unit_extra/test_other.py'
    helper = 'tests/unit/measure.py'
    make_files(tmp_path, CHECK, DRILL, OTHER, neighbor, helper)
    for items in [(CHECK, './tests//unit/'), ('./tests//unit/', CHECK + '::test_one')]:
        selected = select(*items, 'tests/unit', OTHER, neighbor, helper, top=tmp_path)
        assert selected['targets'] == ['./tests//unit/', neighbor, helper, DRILL]
    assert select('tests/unit', DRILL, 'tests', top=tmp_path)['targets'] == ['tests']
    assert select('tests', '.', top=tmp_path)['targets'] == ['.']


def test_duplicate_nodes_and_whole_file_aliases_are_coalesced():
    assert select(OTHER + '::test_a', OTHER, './' + OTHER, CHECK)['targets'] == [OTHER, *standing.ordinary(TOP)]


@pytest.mark.parametrize('node', sorted(standing.EXPLICIT))
def test_only_explicit_opt_ins_keep_their_names_under_a_directory_or_file(node):
    file = node.partition('::')[0]
    for enclosing in ('tests/integration', file):
        ordinary = select(enclosing)['targets']
        assert not any('::' in target for target in ordinary)
        assert select(enclosing, node, './' + node)['targets'] == [enclosing, node, *ordinary[1:]]
        assert select('./' + node, enclosing)['targets'] == ['./' + node, *ordinary]


@pytest.mark.parametrize('item', ['../tests', '/tests', '::test_a', '-x', CHECK + '::'])
def test_an_invalid_explicit_target_cannot_disappear_under_a_directory(item):
    with pytest.raises(Refused):
        select('tests', item)


def test_directory_does_not_hide_a_missing_explicit_file_at_preflight(tmp_path, monkeypatch, capsys):
    make_files(tmp_path, CHECK)
    monkeypatch.setattr(run.resources, 'apply_open_files', lambda: None)
    monkeypatch.setattr(run.gitops, 'resolve', lambda path: SimpleNamespace(top=tmp_path))
    monkeypatch.setattr(run.gitops, 'dirty', lambda path: [])
    args = SimpleNamespace(target=None, targets=['tests', OTHER], workers=1, timeout=1)
    with pytest.raises(Refused, match='does not exist'):
        run.Runner(args, []).main()
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == 'testrun: targets: tests'
    assert DRILL in printed[1] and CHECK not in printed[1]


def test_older_target_records_absence_and_only_names_existing_files(tmp_path):
    make_files(tmp_path, CHECK, ENDPOINT)
    selected = select(CHECK, top=tmp_path)
    assert selected['targets'] == [CHECK, ENDPOINT]
    assert selected['standing_absent'] == [p for p in standing.ordinary(tmp_path) if p not in (CHECK, ENDPOINT)]
    fast = select(top=tmp_path)
    assert fast['targets'] == ['tests/unit', ENDPOINT]
    assert fast['standing_absent'] == selected['standing_absent']
    assert select(top=tmp_path, lane='whole') == {'name': 'whole', 'targets': ['tests'], 'workers': 1, 'slots': 1}


def test_no_standard_directories_still_means_whole_discovery(tmp_path):
    make_files(tmp_path, DRILL)
    assert select(top=tmp_path)['targets'] == []
    assert select(top=tmp_path)['name'] == 'whole'


@pytest.mark.parametrize('dirs', [['tests/unit'], ['tests/contract'], ['tests/unit', 'tests/contract']])
def test_old_and_expanded_fast_receipts_read_exactly_the_recorded_paths(dirs):
    for paths in (dirs, [*dirs, DRILL, ENDPOINT]):
        saved = receipt({'name': 'fast', 'targets': paths, 'workers': 1})
        assert selection_check.recorded_selectors(saved) == (set(map(PurePosixPath, paths)), set())
        saved['argv'][-1] = 'tests'
        with pytest.raises(Refused, match='matching'):
            selection_check.recorded_selectors(saved)


@pytest.mark.parametrize('targets', [[DRILL], ['tests/unit', CHECK], ['tests/unit', DRILL, DRILL],
                                     ['tests/unit', ENDPOINT, DRILL], ['tests/unit', DRILL + '::test_one'],
                                     ['tests/unit', 'tests/integration'], ['tests/contract', 'tests/unit']])
def test_fast_receipts_cannot_claim_arbitrary_files_or_order(targets):
    with pytest.raises(Refused, match='malformed'):
        selection_check.recorded_selectors(receipt({'name': 'fast', 'targets': targets, 'workers': 1}))
