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

from types import SimpleNamespace

import pytest

from quarterdeck import compaction, override_stop, post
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


def service(r):
    """The service's own pass, on a stand-in holding only what the pass reads: a service that has not looked yet."""
    return SimpleNamespace(ship=r.ship, runtime=r.ship.runtime, log=lambda *args, **fields: None)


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
    old = r.seat.launched()
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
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
    Service.override_outcomes(service(r))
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
    svc = service(r)
    Service.override_outcomes(svc)  # still failing: logged, still owed
    assert override_stop.owed(runtime, 'worker') == [act['id']]
    switch['fail'] = False
    Service.override_outcomes(svc)
    [(reported, report)] = outcome_reports(runtime)
    assert report.id == post.Message.from_json(act['outcome']['message']).id, 'its saved id, not a new one'
    assert override_stop.owed(runtime, 'worker') == [] and r.seat.launched() is None
    assert 'outcome reported in' in override_stop.status(runtime, r.ship.seats)[0]
    Service.override_outcomes(svc)
    assert ship_reports(runtime) == [report]


def test_a_service_started_after_the_stop_reports_what_is_owed(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    switch['fail'] = False
    Service.override_outcomes(service(r))  # a service that has not looked yet: its first pass after a start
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
    Service.override_outcomes(service(r))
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
    Service.override_outcomes(service(r))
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
    Service.override_outcomes(service(r))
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
    Service.override_outcomes(service(r))
    assert override_stop.owed(runtime, 'worker') == [] and ship_reports(runtime) == [report]
    assert 'outcome' not in override_stop.line('worker', override_stop.load(runtime, 'worker')['acts'][-1])
    assert act['id'] == data['acts'][-1]['id']


def test_an_unpaid_report_is_never_pruned(tmp_path, monkeypatch):
    acts = [dict(id=f'a{i}', state='stopped', outcome=dict(message=None, published=None if i == 0 else 'rep-x'))
            for i in range(override_stop.KEPT + 3)]
    kept = override_stop._pruned(acts)
    assert kept[0]['id'] == 'a0' and len(kept) == override_stop.KEPT + 1


def other_launch(r):
    """Another launch than the one the seat's latest act names (the seat itself is down by then)."""
    recorded = override_stop.load(r.ship.runtime, 'worker')['acts'][-1]['launch']
    return dict(pane='%9', pid=recorded['pid'] + 1, at=recorded['at'], start=str(int(recorded['start']) + 1))


def test_a_certain_unpaid_act_keeps_its_decision_and_report_through_a_later_act(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    first = stop(r)
    assert first['state'] == 'stopped' and first['recovery'] is None and override_stop.owed(runtime, 'worker')
    # No recovery recorded (a missed save), then another act: on another launch, and again on the same one.
    later = override_stop.begin(runtime, 'worker', caller='spock', why='another stall', launch=other_launch(r),
                                handoffs=[])
    same = override_stop.begin(runtime, 'worker', caller='spock', why='a third stall', launch=first['launch'],
                               handoffs=[])
    data = override_stop.load(runtime, 'worker')
    kept = next(act for act in data['acts'] if act['id'] == first['id'])
    assert later['id'] != first['id'] and same['id'] not in (first['id'],)
    assert kept['state'] == 'stopped' and kept['preserved'] == [reply.id] and kept['attempts'] == []
    assert kept['outcome'] == first['outcome'] and override_stop.owed(runtime, 'worker') == [first['id']]
    assert override_stop._pruned([kept] + [dict(id=str(i), state='stopped') for i in range(override_stop.KEPT)])[0] \
        is kept
    switch['fail'] = False
    Service.override_outcomes(service(r))
    [(reported, report)] = outcome_reports(runtime)
    assert reported['id'] == first['id'] and report.body == override_stop.outcome('worker', kept)


def test_one_conflicting_report_does_not_starve_a_later_one(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    first = stop(r)
    saved = post.Message.from_json(first['outcome']['message'])
    with post.admission(runtime, post.SHIP):  # other bytes under the first report's id
        post.Store(runtime)._write(post.Message.from_json(first['outcome']['message'].replace('is certain', 'odd')))
    second = override_stop.begin(runtime, 'worker', caller='spock', why='another stall', launch=other_launch(r),
                                 handoffs=[])
    override_stop.settle(runtime, 'worker', second['id'], [], None)
    switch['fail'] = False
    with pytest.raises(ShipError, match='another post holds'):
        override_stop.deliver_outcomes(runtime, 'worker')
    data = override_stop.load(runtime, 'worker')
    reports = {act['id']: act['outcome']['published'] for act in data['acts']}
    assert reports[first['id']] is None and reports[second['id']] is not None
    assert override_stop.owed(runtime, 'worker') == [first['id']] and saved.id != reports[second['id']]


def test_the_down_result_names_this_downs_act_and_never_a_later_one(tmp_path, monkeypatch):
    from quarterdeck import cli
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    proof = r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    own = r.seat.override_act
    later = override_stop.begin(runtime, 'worker', caller='spock', why='later', launch=other_launch(r), handoffs=[])
    assert override_stop.load(runtime, 'worker')['acts'][-1]['id'] == later['id'] != own
    words = cli._override_where('worker', proof, r.seat.override_act)
    assert f'act {own};' in words and later['id'] not in words and 'override-stop/worker.json' in words
    assert cli._override_where('worker', 'proof', None) == 'proof', 'a down with no act of its own names none'


@pytest.mark.parametrize('notice', ['absent', 'unreadable'])
def test_an_absent_notice_leaves_the_report_unlinked_and_an_unreadable_one_waits(tmp_path, monkeypatch, notice):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    # The report was prepared before the notice changed; prepare it again from the act, as an interruption before
    # preparation would have it.
    data = override_stop.load(runtime, 'worker')
    data['acts'][-1]['outcome']['message'] = None
    override_stop._save(runtime, 'worker', data)
    target = post.Store(runtime).dir / f'{act["notified"]}.json'
    if notice == 'absent':
        target.unlink()
    else:
        target.write_text('not a message')
    switch['fail'] = False
    if notice == 'absent':
        override_stop.deliver_outcomes(runtime, 'worker')
        [(_, report)] = outcome_reports(runtime)
        assert report.re is None
    else:
        with pytest.raises((ShipError, ValueError)):
            override_stop.deliver_outcomes(runtime, 'worker')
        assert override_stop.owed(runtime, 'worker') == [act['id']]
        assert override_stop.load(runtime, 'worker')['acts'][-1]['outcome']['message'] is None, 'nothing prepared'


@pytest.mark.parametrize('flaw', ['id', 'id not a string', 'naive time', 'extra field'])
def test_a_saved_report_out_of_form_is_never_posted(tmp_path, monkeypatch, flaw):
    import json
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    counted(r, monkeypatch)
    switch = failing_publication(monkeypatch)
    act = stop(r)
    saved = json.loads(act['outcome']['message'])
    if flaw == 'id':
        saved['id'] = 'rep-synthetic-ship-0000'
    elif flaw == 'id not a string':
        saved['id'] = 20261231
    elif flaw == 'naive time':
        saved['at'] = saved['at'][:19]
    else:
        saved['extra'] = 1
    data = override_stop.load(runtime, 'worker')
    data['acts'][-1]['outcome']['message'] = json.dumps(saved)
    override_stop._save(runtime, 'worker', data)
    later = override_stop.begin(runtime, 'worker', caller='spock', why='another stall', launch=other_launch(r),
                                handoffs=[])
    override_stop.settle(runtime, 'worker', later['id'], [], None)  # a later valid report of the same seat
    switch['fail'] = False
    with pytest.raises(ShipError, match='out of form|cannot be read'):
        override_stop.deliver_outcomes(runtime, 'worker')
    [(reported, report)] = outcome_reports(runtime)
    assert reported['id'] == later['id'] and ship_reports(runtime) == [report], 'the bad one starves nothing'
    assert override_stop.owed(runtime, 'worker') == [act['id']]
