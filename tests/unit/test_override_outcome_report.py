"""A systems seat's override stop reports its settled decision once, from ship to ship, after the stop is certain.

The captain's notice, sent before the stop, says only who asked to stop which seat and why, with the act's id and where
its saved outcome is read. Once the stop is certain (stopped, or its window closed over a program still ending), the
save that persists the decision also records the report owed; the report is then prepared under its id, published in
exactly those bytes, linked to the notice where there is one, and marked on the act. The act's record names that
report for every reader, after any recovery, and the status shows it pending or reported while it stands. An act
asked, failed or of unknown outcome owes none, and its retry is the same act. A post failure changes no stop: the
report stays owed, and the service's pass (Service.override_outcomes) posts it, whether the seat stays down, the
service started after the stop, or the report was filed before a crash left it unmarked.

Generated stand-ins only, on the Codex world of test_counted_stop_recovery: no live seat, program or tmux server.
"""

import pytest

from quarterdeck import override_stop, post
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_counted_stop_recovery import SYSTEMS, codex, counted, fresh_opening, outcome_reports

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def to_captain(runtime):
    return [m for m in post.Store(runtime).for_seat('kirk') if m.sender == post.SHIP]


def ship_reports(runtime):
    return [m for m in post.Store(runtime).all() if (m.kind, m.sender, m.to) == ('report', post.SHIP, post.SHIP)]


def stop(r):
    r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    return override_stop.load(r.ship.runtime, 'worker')['acts'][-1]


def failing_publication(monkeypatch):
    """Publication fails until the returned switch is turned off: the stop's own report raises inside its path."""
    state = dict(fail=True)
    real = post.fixed_report

    def fixed(store, message):
        if state['fail']:
            raise OSError('synthetic post failure')
        return real(store, message)

    monkeypatch.setattr(post, 'fixed_report', fixed)
    return state


def test_one_report_after_the_stop_found_by_both_readers_after_recovery_and_never_delivered(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    act = stop(r)
    [notice] = to_captain(runtime)
    assert f'act {act["id"]}' in notice.body and 'Kept' not in notice.body
    [(reported, report)] = outcome_reports(runtime)
    assert report.re == notice.id and report.body == override_stop.outcome('worker', act)
    assert f'outcome reported in {report.id}' in override_stop.line('worker', reported)
    assert fresh_opening(r).count(reply.body) == 1  # the seat's next start: ordinary recovery
    data = override_stop.load(runtime, 'worker')
    assert data['acts'][-1]['recovery'] is not None and override_stop.status(runtime, r.ship.seats) == []
    # Both readers, the captain and the requesting systems seat, read the same record and find the same report.
    for _reader in ('kirk', 'spock'):
        assert data['acts'][-1]['outcome']['published'] == report.id
        assert post.Store(runtime).get(report.id).body == report.body
    assert post.Attempts(runtime).for_message(report.id) == [], 'filed, never delivered'
    assert to_captain(runtime) == [notice] and ship_reports(runtime) == [report]
    Service.override_outcomes(r.svc)
    assert ship_reports(runtime) == [report], 'the service posts no second report'


def test_a_failed_post_leaves_the_stop_and_the_service_reports_it_while_the_seat_stays_down(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    assert act['state'] == 'stopped' and act['preserved'] == [reply.id], 'the stop stands'
    assert act['outcome']['published'] is None and act['outcome']['message'] is not None
    assert ship_reports(runtime) == [] and override_stop.owed(runtime, 'worker') == [act['id']]
    assert 'outcome report pending' in override_stop.status(runtime, r.ship.seats)[0]
    Service.override_outcomes(r.svc)  # still failing: logged, still owed
    assert override_stop.owed(runtime, 'worker') == [act['id']]
    switch['fail'] = False
    Service.override_outcomes(r.svc)
    [(reported, report)] = outcome_reports(runtime)
    assert report.id == post.Message.from_json(act['outcome']['message']).id, 'its saved id, not a new one'
    assert override_stop.owed(runtime, 'worker') == [] and r.seat.launched() is None
    assert 'outcome reported in' in override_stop.status(runtime, r.ship.seats)[0]
    Service.override_outcomes(r.svc)
    assert ship_reports(runtime) == [report]


def test_a_service_started_after_the_stop_reports_what_is_owed(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    switch['fail'] = False
    for attribute in ('override_seen',):
        r.svc.__dict__.pop(attribute, None)  # a service that has not looked yet: its first pass after a start
    Service.override_outcomes(r.svc)
    [(reported, _)] = outcome_reports(runtime)
    assert reported['id'] == act['id'] and override_stop.owed(runtime, 'worker') == []


def test_a_report_filed_before_a_crash_is_only_marked(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    real = override_stop._save
    calls = []

    def save(runtime_, seat, data):
        # The save that marks the report fails once, after its filing: the crash between filing and marking.
        if any((act.get('outcome') or {}).get('published') for act in data['acts']) and not calls:
            calls.append(seat)
            raise OSError('synthetic crash after filing')
        return real(runtime_, seat, data)

    monkeypatch.setattr(override_stop, '_save', save)
    act = stop(r)
    assert calls == ['worker'] and act['outcome']['published'] is None
    saved = post.Message.from_json(act['outcome']['message'])
    assert [m.id for m in ship_reports(runtime)] == [saved.id], 'filed under its saved id'
    Service.override_outcomes(r.svc)
    [(_, report)] = outcome_reports(runtime)
    assert report.id == saved.id and ship_reports(runtime) == [report], 'marked, not posted again'


def test_other_bytes_under_its_id_are_never_marked(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    saved = post.Message.from_json(act['outcome']['message'])
    other = post.Message.from_json(act['outcome']['message'].replace('is certain', 'is synthetic'))
    store = post.Store(runtime)
    with post.admission(runtime, post.SHIP):
        store._write(other)
    switch['fail'] = False
    with pytest.raises(ShipError, match='another post holds'):
        override_stop.deliver_outcomes(runtime, 'worker')
    assert override_stop.owed(runtime, 'worker') == [act['id']] and saved.id == other.id


def test_a_missing_notice_does_not_suppress_the_report(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    del r.ship.seats['kirk']  # no single captain: the notice is not sent
    act = stop(r)
    assert act['notified'] is False and act['notice_error'] == 'no single captain seat'
    [(_, report)] = outcome_reports(runtime)
    assert report.re is None and report.body == override_stop.outcome('worker', act)


def test_an_uncertain_stop_owes_no_report_and_its_retry_reports_once(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    with pytest.raises(ShipError, match='synthetic cut'):
        stop(r)
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['state'] == 'failed' and 'outcome' not in act and ship_reports(runtime) == []
    line = override_stop.status(runtime, r.ship.seats)[0]
    assert 'failed' in line and 'outcome report' not in line, 'the status stays factual'
    Service.override_outcomes(r.svc)
    assert ship_reports(runtime) == []
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    again = stop(r)
    assert again['id'] == act['id'] and again['state'] == 'stopped' and len(again['attempts']) == 1
    [(reported, report)] = outcome_reports(runtime)
    assert reported['id'] == act['id'] and ship_reports(runtime) == [report]
    assert len(to_captain(runtime)) == 1


def test_an_unknown_outcome_owes_no_report_and_says_no_failure(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    launched = r.seat.launched()
    identity = dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start)
    act = override_stop.begin(runtime, 'worker', caller='spock', why='a stall', launch=identity, handoffs=[])
    override_stop.ended(runtime, 'worker', act['id'], 'unknown', 'synthetic: whether it ended cannot be read')
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['state'] == 'unknown' and 'outcome' not in act and override_stop.owed(runtime, 'worker') == []
    line = override_stop.line('worker', act)
    assert 'failed' not in line and 'outcome report' not in line and 'cannot be read' in line
    Service.override_outcomes(r.svc)
    assert ship_reports(runtime) == []


def test_still_ending_reports_the_saved_decision_and_claims_no_exit(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    monkeypatch.setattr(r.seat, '_down', lambda: 'worker: window closed; process still ending')
    act = stop(r)
    assert act['state'] == 'still ending'
    [(_, report)] = outcome_reports(runtime)
    assert 'still ending' in report.body and 'whether the program has exited is not stated' in report.body
    assert 'it stopped' not in report.body and report.body == override_stop.outcome('worker', act)
    kept = act['preserved']
    assert (f'Kept: {reply.id};' in report.body) is (kept == [reply.id])


def test_a_legacy_act_is_never_reported_late(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    act = stop(r)
    data = override_stop.load(runtime, 'worker')
    [(_, report)] = outcome_reports(runtime)
    data['acts'][-1].pop('outcome')  # as a record written before this change reads
    override_stop._save(runtime, 'worker', data)
    r.svc.__dict__.pop('override_seen', None)
    Service.override_outcomes(r.svc)
    assert override_stop.owed(runtime, 'worker') == [] and ship_reports(runtime) == [report]
    assert 'outcome' not in override_stop.line('worker', override_stop.load(runtime, 'worker')['acts'][-1])
    assert act['id'] == data['acts'][-1]['id']


def test_an_unpaid_report_is_never_pruned(tmp_path, monkeypatch):
    acts = [dict(id=f'a{i}', state='stopped', outcome=dict(message=None, published=None if i == 0 else 'rep-x'))
            for i in range(override_stop.KEPT + 3)]
    kept = override_stop._pruned(acts)
    assert kept[0]['id'] == 'a0' and len(kept) == override_stop.KEPT + 1
