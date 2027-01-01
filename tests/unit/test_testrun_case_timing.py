"""Opt-in per-case timing from the controller's own reports: generated events only, no pytest run."""

import hashlib
import json

import pytest

from tests.testrunner import cli, evidence, report
from tests.unit.test_testrun_evidence import BASE, START, write


def case(nodeid, setup=0.1, call=1.0, teardown=0.1, *, skipped=False, node='gw0'):
    """One case's three phase reports, as the evidence plugin writes them; a value of None leaves that phase out."""
    out = []
    for when, seconds in (('setup', setup), ('call', call), ('teardown', teardown)):
        if seconds is None:
            continue
        outcome = 'skipped' if skipped and when == 'setup' else 'passed'
        out.append({'kind': 'report', 'nodeid': nodeid, 'when': when, 'outcome': outcome, 'wasxfail': False,
                    'longrepr': '', 'sections': [], 'duration': seconds, 'node': node})
        if skipped and when == 'setup':
            break
    if skipped:
        out.append({'kind': 'report', 'nodeid': nodeid, 'when': 'teardown', 'outcome': 'passed', 'wasxfail': False,
                    'longrepr': '', 'sections': [], 'duration': 0.0, 'node': node})
    return out


def digest(nodeid):
    return hashlib.sha256(nodeid.encode()).hexdigest()[:16]


ORDER = ['tests/unit/test_a.py::test_fast', 'tests/unit/test_a.py::test_slow[secret-word]',
         'tests/unit/test_b.py::test_one', 'tests/unit/test_b.py::test_skipped', 'tests/unit/test_b.py::test_crashed',
         'tests/unit/test_b.py::test_twice', 'tests/unit/test_b.py::test_bad', 'tests/unit/test_c.py::test_never']


def main_events():
    return [
        {'kind': 'start', 'at': 1.0},
        *case(ORDER[0], 0.1, 0.2, 0.1),
        *case(ORDER[1], 0.5, 30.0, 1.5),
        *case(ORDER[2], 0.2, 4.0, 0.3),
        *case(ORDER[3], skipped=True),
        *case(ORDER[4], 0.1, 2.0, None),  # its worker died after call: no teardown report
        *case(ORDER[5], 0.1, 1.0, 0.1), *case(ORDER[5], 0.1, 1.0, 0.1)[1:2],  # call reported twice
        *case(ORDER[6], 0.1, float('nan'), 0.1),
        *case('tests/unit/test_d.py::test_unlisted', 0.1, 0.1, 0.1),  # reported, never in the collection
    ]  # ORDER[7] was collected and never reported


def test_only_complete_cases_are_ranked_and_every_other_state_is_kept_and_counted():
    found = evidence.cases(main_events(), [ORDER])
    assert found['counts'] == dict(collections=1, collection_agreed=True, collected=8, reported=8, complete=3,
                                   incomplete=6, skipped=1, invalid=1, duplicate=1, missing_phase=1, unreported=1,
                                   collection_disagrees=0, repeated_in_collection=0, uncollected=1)
    longest = found['longest']
    assert [(entry['case'], entry['ordinal'], entry['total']) for entry in longest] == [
        (digest(ORDER[1]), 1, 32.0), (digest(ORDER[2]), 2, 4.5), (digest(ORDER[0]), 0, 0.4)]
    assert longest[0] == dict(path='tests/unit/test_a.py', case=digest(ORDER[1]), ordinal=1, setup=0.5, call=30.0,
                              teardown=1.5, total=32.0), 'setup, call and teardown, and their total'
    flags = {entry['case']: entry['flags'] for entry in found['incomplete']}
    assert flags == {digest(ORDER[3]): ['skipped'], digest(ORDER[4]): ['missing phase'],
                     digest(ORDER[5]): ['duplicate'], digest(ORDER[6]): ['invalid'], digest(ORDER[7]): ['unreported'],
                     digest('tests/unit/test_d.py::test_unlisted'): ['uncollected']}
    assert all(entry.get('total') is None and 'call' not in entry for entry in found['incomplete']), 'never a zero'
    files = found['files']
    within = {key: value for key, value in longest[1].items() if key != 'path'}
    assert files['tests/unit/test_b.py'] == dict(cases=5, complete=1, incomplete=4, longest=[within])
    assert files['tests/unit/test_c.py'] == dict(cases=1, complete=0, incomplete=1, longest=[])


def test_no_node_id_or_parameter_is_kept():
    text = json.dumps(evidence.cases(main_events(), [ORDER]))
    assert 'secret-word' not in text and '::' not in text and 'test_slow' not in text


def test_the_lists_are_bounded_and_the_counts_are_whole():
    order = [f'tests/unit/test_{n % 7}.py::test_{n}' for n in range(400)]
    main = [event for n, nodeid in enumerate(order) for event in case(nodeid, 0.0, float(n), 0.0)]
    main += [event for nodeid in order[:120] for event in case(nodeid, 0.0, 1.0, 0.0)[1:2]]  # 120 duplicates
    found = evidence.cases(main, [order])
    assert found['counts']['complete'] == 280 and found['counts']['incomplete'] == 120
    assert len(found['longest']) == evidence.CASE_LONGEST and found['longest'][0]['total'] == 399.0
    assert len(found['incomplete']) == evidence.CASE_INCOMPLETE
    assert all(len(row['longest']) <= evidence.CASE_PER_FILE for row in found['files'].values())


def test_a_whole_run_shape_stays_within_its_bound():
    """About this suite's size: 1,100 files and 31,000 cases, a tenth of them incomplete."""
    order = [f'tests/integration/test_generated_file_{n % 1100:04d}.py::test_case_{n}[{n}]' for n in range(31000)]
    main = []
    for n, nodeid in enumerate(order):
        main += case(nodeid, 0.01, (n % 97) / 10, 0.01, skipped=n % 10 == 0)
    size = len(json.dumps(evidence.cases(main, [order] * 8)))  # eight workers
    assert size < 320 * 1024, f'{size} bytes of case timing in a whole-run receipt'


def test_analyse_adds_case_timing_only_when_opted_in(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'at': 1.0}, {'kind': 'collected', 'nodeids': ORDER[:3], 'complete': True},
          *[event for event in main_events() if event.get('nodeid') in ORDER[:3]],
          {'kind': 'finish', 'exitstatus': 0})
    plain = evidence.analyse(tmp_path / 'e', 0)
    opted = evidence.analyse(tmp_path / 'e', 0, case_timing=True)
    assert 'cases' not in plain['timing'], 'the default receipt is unchanged'
    cases = opted['timing'].pop('cases')
    assert opted == plain, 'only timing.cases is added: everything else is exactly the default receipt'
    assert cases['counts']['complete'] == 3
    assert [entry['ordinal'] for entry in cases['longest']] == [1, 2, 0], 'ordinals in collection order'


def test_with_workers_the_ordinal_is_each_workers_collection_order(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'at': 1.0},
          {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ORDER[:3]},
          {'kind': 'node_collected', 'node': 'gw1', 'nodeids': ORDER[:3]},
          *[event for event in main_events() if event.get('nodeid') in ORDER[:3]],
          {'kind': 'finish', 'exitstatus': 0})
    cases = evidence.analyse(tmp_path / 'e', 0, case_timing=True)['timing']['cases']
    assert cases['counts']['collected'] == 3 and [entry['ordinal'] for entry in cases['longest']] == [1, 2, 0]


def test_the_report_says_case_timing_was_kept_without_any_node_id(tmp_path):
    found = dict(counts={}, observed_at_least={},
                 timing={'cases': evidence.cases(main_events(), [ORDER])})
    text = report.render(dict(BASE, evidence=found), '', [])
    assert ('- case timing: 8 collected, 3 complete, 6 incomplete; bounded, by hash and ordinal, '
            'in result.json evidence.timing.cases') in text
    assert 'secret-word' not in text and 'test_slow' not in text
    assert '- case timing' not in report.render(dict(BASE, evidence=dict(counts={}, observed_at_least={})), '', [])


def test_the_flag_is_off_by_default_and_on_by_name():
    parser = cli.parser()
    assert parser.parse_args(['run']).case_timing is False
    assert parser.parse_args(['run', '--case-timing']).case_timing is True
    assert parser.parse_args(['run', '--case-timing']).case_timing_over is None
    assert parser.parse_args(['run', '--case-timing', '--case-timing-over', '0.25']).case_timing_over == 0.25


def test_threshold_requires_case_timing_and_finite_nonnegative_seconds(monkeypatch, capsys):
    admitted = []
    monkeypatch.setattr(cli.run.Runner, 'main', lambda self: admitted.append(self.args.case_timing_over))
    assert cli.main(['run', '--case-timing-over', '0'], []) == 2
    assert '--case-timing-over requires --case-timing' in capsys.readouterr().err
    for value in ('-1', 'nan', 'inf', '1e999'):
        assert cli.main(['run', '--case-timing', '--case-timing-over', value], []) == 2
        assert '--case-timing-over must be finite and nonnegative' in capsys.readouterr().err
    for tail in ([], ['five']):
        with pytest.raises(SystemExit) as refused:
            cli.parser().parse_args(['run', '--case-timing', '--case-timing-over', *tail])
        assert refused.value.code == 2
    cli.main(['run', '--case-timing', '--case-timing-over', '0'], [])
    assert admitted == [0]


def test_threshold_keeps_every_qualifying_case_beyond_both_bounds():
    path = 'tests/unit/test_many.py'
    ids = [f'{path}::test_duration[private-{i}]' for i in range(65)]
    main = [event for i, nodeid in enumerate(ids) for event in case(nodeid, 0, i, 0)]
    bounded = evidence.cases(main, [ids])
    found = evidence.cases(main, [ids], over=0)
    selected = found.pop('over')
    assert found == bounded and 'over' not in bounded
    assert len(found['longest']) == 50 and len(found['files'][path]['longest']) == 1
    assert selected['seconds'] == 0
    assert [row['ordinal'] for row in selected['cases']] == list(range(64, 0, -1))
    assert 'private-' not in json.dumps(selected) and 'test_duration' not in json.dumps(selected)


def test_threshold_compares_and_keeps_raw_phase_totals_before_rounding():
    ids = ORDER[:3]
    # All three totals display as 5.000. The setup and teardown together put only the last one above five.
    step = 2 ** -13
    main = [event for i, nodeid in enumerate(ids) for event in case(nodeid, step, 5 - (3 - i) * step, step)]
    found = evidence.cases(main, [ids], over=5)
    assert [row['total'] for row in found['longest']] == [5, 5, 5]
    assert found['over'] == dict(seconds=5, cases=[
        dict(path='tests/unit/test_b.py', case=digest(ids[2]), ordinal=2,
             setup=step, call=5 - step, teardown=step, total=5 + step)])
    assert evidence.cases(main, [ids], over=6)['over'] == dict(seconds=6, cases=[])


def test_threshold_excludes_ambiguous_uncollected_and_incomplete_cases():
    other = [ORDER[1], ORDER[0], *ORDER[2:]]
    for collections, expected in (([ORDER, other], [2]), ([ORDER + [ORDER[1]]], [2, 0])):
        found = evidence.cases(main_events(), collections, over=0)
        assert [row['ordinal'] for row in found.pop('over')['cases']] == expected
        assert found == evidence.cases(main_events(), collections)


def test_threshold_receipt_preserves_skips_coverage_and_private_identity(tmp_path):
    ids = ORDER[:2]
    write(tmp_path / 'e', 'main', START, dict(kind='collected', nodeids=ids, complete=True),
          *case(ids[0], setup=9, skipped=True), *case(ids[1], 1, 4, 1), dict(kind='finish', exitstatus=0))
    found = evidence.analyse(tmp_path / 'e', 0, case_timing=True, case_timing_over=5.0)
    timing = found['timing']['cases']
    assert timing['identity_check']['complete'] and timing['counts']['skipped'] == 1
    text = report.render(dict(BASE, evidence=found), '', [])
    assert 'Complete cases strictly over 5.0 seconds (1)' in text
    assert 'secret-word' not in text + json.dumps(timing)
    assert [row['case'] for row in timing.pop('over')['cases']] == [digest(ids[1])]
    sequence = json.dumps(ids, separators=(',', ':')).encode()
    assert timing['identity_check'].pop('collection_order') == [len(ids), hashlib.sha256(sequence).hexdigest()]
    assert found == evidence.analyse(tmp_path / 'e', 0, case_timing=True)


def test_threshold_binds_ordinals_only_for_a_proved_collection(tmp_path):
    a, b = ORDER[:2]

    def proof(name, first, second, reports):
        folder = tmp_path / name
        workers = {'gw0': first, 'gw1': second}
        for worker, ids in workers.items():
            write(folder, worker, START, dict(kind='collected', nodeids=ids, complete=True))
        write(folder, 'main', START, *(dict(kind='node_collected', node=k, nodeids=v) for k, v in workers.items()),
              *reports, dict(kind='finish', exitstatus=0))
        found = evidence.analyse(folder, 0, case_timing=True, case_timing_over=5)
        return found['timing']['cases']['identity_check']

    rows = [*case(a), *case(b)]
    original = proof('original', [a, b], [a, b], rows)
    assert original == proof('same', [a, b], [a, b], [*case(b), *case(a)])
    reordered = proof('reordered', [b, a], [b, a], rows)
    assert 'secret-word' not in json.dumps(original) and '::' not in json.dumps(original)
    assert original.pop('collection_order') != reordered.pop('collection_order')
    assert original == reordered and original['complete']
    for invalid in (proof('disagreement', [a, b], [b, a], rows),
                    proof('missing', [a, b], [a, b], rows[:-1])):
        assert not invalid['complete'] and 'collection_order' not in invalid


def test_a_case_another_workers_collection_alone_lists_is_kept_and_flagged_never_lost():
    first, second = ORDER[:3], [*ORDER[:3], 'tests/unit/test_e.py::test_only_on_gw1']
    found = evidence.cases([event for event in main_events() if event.get('nodeid') in ORDER[:3]], [first, second])
    assert found['counts']['collection_agreed'] is False and found['counts']['collected'] == 4
    assert found['counts']['collection_disagrees'] == 1 and found['counts']['unreported'] == 1
    [flagged] = found['incomplete']
    assert flagged == dict(path='tests/unit/test_e.py', case=digest('tests/unit/test_e.py::test_only_on_gw1'),
                           ordinal=None, flags=['collection disagrees', 'unreported'])
    assert [entry['ordinal'] for entry in found['longest']] == [1, 2, 0], 'cases every worker agrees on keep theirs'


def test_a_case_at_different_places_or_listed_twice_has_no_ordinal_and_no_rank():
    events = [event for event in main_events() if event.get('nodeid') in ORDER[:3]]
    swapped = evidence.cases(events, [ORDER[:3], [ORDER[1], ORDER[0], ORDER[2]]])
    assert swapped['counts']['collection_disagrees'] == 2 and swapped['counts']['complete'] == 1
    assert [entry['ordinal'] for entry in swapped['longest']] == [2], 'only the case at the same place everywhere'
    assert {entry['case']: entry['ordinal'] for entry in swapped['incomplete']} == {digest(ORDER[0]): None,
                                                                                  digest(ORDER[1]): None}
    twice = evidence.cases(events, [[*ORDER[:3], ORDER[1]]])
    assert twice['counts']['repeated_in_collection'] == 1 and twice['counts']['complete'] == 2
    assert [entry['flags'] for entry in twice['incomplete']] == [['repeated in collection']]


@pytest.mark.parametrize('when', [['setup'], {'phase': 'call'}, '???', 'crash', None, 3])
def test_a_phase_of_no_known_kind_is_invalid_and_never_breaks_the_analysis(when):
    odd = {'kind': 'report', 'nodeid': ORDER[0], 'when': when, 'outcome': 'failed', 'wasxfail': False,
           'longrepr': '', 'sections': [], 'duration': 0.5, 'node': 'gw0'}
    found = evidence.cases([*case(ORDER[0]), odd, *case(ORDER[2])], [[ORDER[0], ORDER[2]]])
    assert found['counts']['invalid'] == 1 and found['counts']['complete'] == 1
    assert [entry['flags'] for entry in found['incomplete']] == [['invalid']]
    assert [entry['case'] for entry in found['longest']] == [digest(ORDER[2])]


def test_an_odd_phase_reaches_the_opted_in_receipt_without_breaking_it(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'at': 1.0}, {'kind': 'collected', 'nodeids': ORDER[:1], 'complete': True},
          *case(ORDER[0]), {'kind': 'report', 'nodeid': ORDER[0], 'when': ['call'], 'outcome': 'failed',
                            'wasxfail': False, 'longrepr': '', 'sections': [], 'duration': 0.1, 'node': None},
          {'kind': 'finish', 'exitstatus': 1})
    cases = evidence.analyse(tmp_path / 'e', 1, case_timing=True)['timing']['cases']
    assert cases['counts']['invalid'] == 1 and cases['longest'] == []


def trial_identity(ids, reports, *, other=None, complete=True):
    workers = {'gw0': ids, 'gw1': ids if other is None else other}
    controller = [dict(kind='node_collected', node=k, nodeids=v) for k, v in workers.items()]
    events = {k: [dict(kind='collected', nodeids=v, complete=True)] for k, v in workers.items()}
    events['main'] = [*controller, *reports]
    return evidence.identity_check(events, set(workers), workers, complete)


def test_identity_check_canonical_and_binds_outcomes_to_the_actual_ids():
    a, b = ORDER[:2]
    rows = [*case(a), *case(b, skipped=True)]
    proof = trial_identity([a, b], rows)
    assert proof['complete'] and proof['workers'] == 2
    assert proof['collected'] == [2, hashlib.sha256(json.dumps(sorted([a, b]), separators=(',', ':')).encode()).hexdigest()]
    assert proof == trial_identity([b, a], list(reversed(rows)))
    swapped = trial_identity([a, b], [*case(b), *case(a, skipped=True)])
    assert proof['collected'] == swapped['collected'] and proof['outcomes'] != swapped['outcomes']
    assert 'secret-word' not in json.dumps(proof) and 'test_slow' not in json.dumps(proof)


def test_no_parity_for_incomplete_or_ambiguous_evidence():
    a, b = ORDER[:2]
    rows = [*case(a), *case(b)]
    for proof in [trial_identity([a, b], rows, other=[b, a]), trial_identity([a, b], rows, complete=False),
                  trial_identity([a, a], rows), trial_identity([a, b], rows[:-1]),
                  trial_identity([a, b], rows + rows[:1]), trial_identity([a], rows),
                  trial_identity([a], case(a, call=None)), trial_identity([a], [])]:
        assert not proof['complete'] and 'outcomes' not in proof
    rows[1]['outcome'] = 'rerun'
    assert 'rerun' in trial_identity([a, b], rows)['problems']


def test_outcome_categories_include_no_call_and_multiple_terminal_reports():
    a = ORDER[0]
    rows = [case(a), case(a, skipped=True), case(a, skipped=True), case(a), case(a), case(a), case(a)]
    rows[2][0]['wasxfail'] = True
    rows[3][1]['wasxfail'] = True
    rows[4][1]['outcome'] = 'failed'
    rows[5][2]['outcome'] = 'failed'
    rows[6][1].update(outcome='skipped', wasxfail=True)
    proofs = [trial_identity([a], events) for events in rows]
    assert all(p['complete'] for p in proofs)
    assert len({p['outcomes'][1] for p in proofs}) == len(rows)
