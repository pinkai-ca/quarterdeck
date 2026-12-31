"""A crew seat's stop of a live seat over its current handoff, and a systems seat's recorded override.

Generated stand-ins only, on the measured Codex 0.177.1 resting screen (test_codex_background_177.framed) and the
synthetic records of test_restart_input_proof: no live seat, program, account or tmux server is touched.
"""

import inspect
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import (cli, compaction, delivery_hold, end_proof, handoff_refresh, override_stop, post,
                         relaunch_intent, scratch_teardown)
from quarterdeck import caller_seat
from quarterdeck.caller_seat import Caller
from quarterdeck.ship import ShipError

from .test_codex_background_177 import framed
from .test_restart_input_proof import direct_fresh, handed_off, lifecycle_request, publish_reply, stand_in, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

CREW = Caller('seat', 'desk', 'QD_SEAT names it')
SYSTEMS = Caller('seat', 'spock', 'QD_SEAT names it')
TERMINAL = Caller('terminal', why='no QD_SEAT')
UNCERTAIN = Caller('uncertain', why='synthetic')


def codex(tmp_path, monkeypatch, **options):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version='0.177.1', **options)
    r.live['text'] = framed()
    seats = r.ship.seats
    seats['spock'] = replace(seats['desk'], name='spock', role='systems')
    seats['kirk'] = replace(seats['desk'], name='kirk', role='captain')
    return r


def counted(r, monkeypatch, *, clearance=True):
    """The Codex 0.177.1 threshold handoff of test_counted_fresh_waiting: two compactions, the ship's request, the
    proved reply and its clearance in one closed turn."""
    store = post.Store(r.ship.runtime)
    for i in range(2):
        r.source.line('compacted', {'message': f'Synthetic checkpoint {i}'})
    compaction.tick(r.seat)
    order = compaction.decode(compaction.load(r.ship.runtime, 'worker')['request'])
    reply = publish_reply(r, store, order, monkeypatch, clearance=clearance)
    r.source.end('Synthetic final answer')
    return order, reply


USED = 'its counted handoff has already been used or released'
PROOF = 'its counted handoff no longer has the exact posting proof'


def disarm_trace(r, monkeypatch, handoff_id, rejected=None):
    """Journal, proof and selection on each side of a stop's own disarm. Read only.

    ``why`` is the public selector, ``explicit_handoff`` with the id. ``accepted`` and ``published`` are
    the stop's check. The before sample is after ``override_stop.begin``: a reply the selection refused
    is already voided, while its reservation can still name it, and the selector then has no candidate.
    A later up, fresh start or failover also disarms, through the lifecycle or ``failover_to``, not
    through ``down``. Those calls are not read: that selection is not this stop's, and a reading that
    raises would stop the act."""
    seen = {'steps': []}
    real = r.seat._disarm_compaction

    def snap():
        runtime = r.ship.runtime
        data = compaction.load(runtime, 'worker')
        recorded = override_stop.load(runtime, 'worker')
        found = r.seat.current_handoffs(r.seat.launched())
        _public, why = handoff_refresh.explicit_handoff(r.seat, post.Store(runtime), expected=handoff_id)
        row = dict(reserved=data.get('reserved'), used=list(data.get('used') or []),
                   voided=list(recorded['voided']) if recorded else [],
                   proved=handoff_refresh._reply_proved_before_disarm(r.seat, handoff_id), why=why,
                   accepted=handoff_refresh.accepted_keep(r.seat, handoff_id),
                   published=handoff_refresh.published_keep(r.seat, handoff_id, found))
        if rejected is not None:
            row['rejected'] = handoff_refresh.published_keep(r.seat, rejected, found)
        return row

    def wrapped():
        frame = inspect.currentframe()
        caller = frame.f_back.f_code.co_name if frame is not None and frame.f_back is not None else None
        del frame
        if caller != 'down':
            real()
            return
        before = snap()
        real()
        seen['steps'].append(dict(before=before, after=snap()))

    monkeypatch.setattr(r.seat, '_disarm_compaction', wrapped)
    return seen


def outcome_reports(runtime, seat='worker'):
    """The outcome reports filed from ship to ship for the seat's acts, as the act records them: (act, report)."""
    store = post.Store(runtime)
    found = []
    for act in (override_stop.load(runtime, seat) or {}).get('acts', ()):
        published = (act.get('outcome') or {}).get('published')
        if published:
            found.append((act, store.get(published)))
    return found


def reserved_before(step, reply_id):
    assert step['before']['reserved'] == reply_id and reply_id not in step['before']['used']


def voided_before(step, reply_id, why=PROOF):
    """``begin`` has not kept ``reply_id`` and the reservation still names it. No candidate remains. Its void waits for
    the certain stop, so it is not on the void list yet. ``why`` is the check that refused it, in its own fixed words:
    the proof's by default, or the case's own reason where its state refuses it first."""
    reserved_before(step, reply_id)
    assert step['before']['proved'] is False and reply_id not in step['before']['voided']
    assert step['before']['why'] == why
    assert step['before']['accepted'] == (None, None) and step['before']['published'] == (None, None)


def kept_across(step, reply_id):
    """The stop keeps ``reply_id`` across this disarm. The public selector accepts it only while reserved."""
    assert step['before']['proved'] is True
    assert step['before']['accepted'][0] == reply_id and step['before']['published'][0] == reply_id
    if step['before']['reserved'] == reply_id and reply_id not in step['before']['used']:
        assert step['before']['why'] is None
    else:
        assert step['before']['why'] == USED
    assert step['after']['reserved'] is None and reply_id in step['after']['used']
    assert step['after']['proved'] is True and step['after']['why'] == USED
    assert step['after']['accepted'][0] == reply_id and step['after']['published'][0] == reply_id


def state(r):
    """Everything a refused down must leave as it was."""
    runtime = r.ship.runtime
    files = [r.seat.trusted / 'launch.json', compaction.path(runtime, 'worker'), delivery_hold.path(runtime, 'worker'),
             relaunch_intent.path(runtime, 'worker'), override_stop.path(runtime, 'worker')]
    return {str(f): f.read_bytes() if f.exists() else None for f in files}


def refused(r, caller=CREW, **options):
    before = state(r)
    with pytest.raises(ShipError) as error:
        r.seat.down(caller=caller, cleared_by='qd down by synthetic', **options)
    assert state(r) == before
    assert r.live['killed'] == [] and r.launches == []
    return str(error.value)


def fresh_words(r):
    """What qd fresh says now, refusing; the test then knows it changed nothing."""
    with pytest.raises(end_proof.Held) as held:
        direct_fresh(r)()
    assert r.live['killed'] == []
    return str(held.value)


def fresh_opening(r):
    """The text ``qd up --fresh`` plans and passes to the program. A successful up alone is not that text."""
    proof = r.seat.up(resume=False)
    assert 'worker up in' in proof and r.launches
    resume_id, opening = r.seat.planned_launch
    assert resume_id is None and isinstance(opening, str) and opening
    assert r.launches[-1][-1] == opening
    return opening


# -- the refusal, with the fresh start's own words ------------------------------------------------------------------

def test_a_valid_counted_handoff_points_to_qd_fresh_which_then_goes_ahead(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _, reply = counted(r, monkeypatch)
    text = refused(r)
    assert text.startswith('worker: not stopped; it stays running and this request changed nothing.')
    assert 'qd fresh worker replaces it on that proof.' in text and '--override REASON' in text
    assert went_ahead(reply) in direct_fresh(r)()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1


def test_missing_clearance_is_refused_with_the_counted_acts_own_words(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch, clearance=False)
    text = refused(r)
    words = fresh_words(r)
    assert words.startswith('refused: worker: not started fresh on request ') and words.endswith('nothing was ended')
    assert f'qd fresh worker refuses now: {words}' in text


def test_a_stale_release_falls_to_the_ordinary_refusal_verbatim(tmp_path, monkeypatch):
    """The morning's shape: a real later turn released the reservation; fresh then gives the ordinary Codex 0.177.1
    waiting-input refusal, and so does the refused down."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch)
    r.source.begin('Synthetic later input', 'synthetic-model', 'high')
    r.source.end('Synthetic later reply')
    data = compaction.load(r.ship.runtime, 'worker')  # the release that later turn made (compaction.release)
    compaction.release(data, 'a later turn took input')
    compaction.save(r.ship.runtime, 'worker', data)
    text = refused(r)
    words = fresh_words(r)
    assert 'shorter than the 77 rows its program was measured at' in words  # the 24-row stand-in pane
    assert f'qd fresh worker refuses now: {words}' in text


def test_an_unsettled_counted_start_is_refused_with_its_words(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply = counted(r, monkeypatch)
    handoff_refresh._save(r.ship.runtime, dict(version=1, seat='worker', order='ord-elsewhere', handoff='ord-other',
                                               phase='starting', at=post.now().isoformat(),
                                               launch=compaction.launch_key(r.seat), why='asked'))
    text = refused(r)
    assert handoff_refresh.COUNTED_UNSETTLED in text


@pytest.mark.parametrize('caller', [CREW, UNCERTAIN], ids=['crew seat', 'uncertain caller'])
def test_a_refresh_handoff_followed_by_a_bare_request_still_guards_the_launch(tmp_path, monkeypatch, caller):
    r = codex(tmp_path, monkeypatch, refresh=True)
    handed_off(r)
    store = post.Store(r.ship.runtime)
    store.new('order', 'operator', 'worker', handoff_refresh.request_text(False), subject=handoff_refresh.SUBJECT)
    assert 'holds a handoff from its current launch' in refused(r, caller)


def test_an_unreadable_journal_refuses(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch)
    compaction.path(r.ship.runtime, 'worker').write_text('{not json')
    assert 'cannot be read' in refused(r)


# -- what stays as it was -------------------------------------------------------------------------------------------

@pytest.mark.parametrize('caller', [TERMINAL, None], ids=['operator terminal', 'internal'])
def test_the_operators_and_internal_downs_are_unchanged(tmp_path, monkeypatch, caller):
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch)
    r.seat.down(caller=caller, cleared_by='qd down by synthetic')
    assert r.live['killed'] == ['%1']


def test_a_bare_request_with_no_reply_or_reservation_is_an_ordinary_down(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    lifecycle_request(r, post.Store(r.ship.runtime))
    r.seat.down(caller=CREW, cleared_by='qd down by synthetic')
    assert r.live['killed'] == ['%1']


# -- the override ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('caller, why', [(CREW, 'stalled'), (UNCERTAIN, 'stalled'), (SYSTEMS, '  '),
                                          (SYSTEMS, 'two\nlines'), (SYSTEMS, 'two lines'),
                                          (SYSTEMS, 'x' * (override_stop.REASON_LIMIT + 1))])
def test_an_override_needs_a_systems_seat_and_one_safe_line(tmp_path, monkeypatch, caller, why):
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch)
    refused(r, caller, override=why)


def test_an_override_outside_one_declared_live_seat_is_refused(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    monkeypatch.setattr(cli, 'load_ship', lambda args: r.ship)
    monkeypatch.setattr(scratch_teardown, 'bound_root', lambda ship: None)
    for seat in (None, 'nobody', 'worker@elsewhere'):
        with pytest.raises(ShipError, match='--override stops one live declared seat'):
            cli.cmd_down(SimpleNamespace(seat=seat, override='stalled', json=False))
    r.live['pane'] = None
    with pytest.raises(ShipError, match='is not live'):
        r.seat.down(caller=SYSTEMS, override='stalled')


def test_an_override_records_before_the_stop_keeps_the_current_handoff_and_tells_the_captain(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    seen = []
    retire = r.seat._retire_window

    def retiring(launched):
        seen.append(override_stop.load(runtime, 'worker')['acts'][-1]['state'])
        return retire(launched)

    monkeypatch.setattr(r.seat, '_retire_window', retiring)
    trace = disarm_trace(r, monkeypatch, reply.id)
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    assert seen == ['asked'] and r.live['killed'] == ['%1']
    data = override_stop.load(runtime, 'worker')
    act = data['acts'][-1]
    assert act['state'] == 'stopped' and reply.id in act['handoffs'] and act['recovery'] is None
    assert reply.id in act['preserved'] and reply.id not in data['voided']
    assert override_stop.counts(runtime, 'worker', reply)
    store = post.Store(runtime)
    told = [m for m in store.for_seat('kirk') if m.sender == post.SHIP]
    assert len(told) == 1 and 'was requested by spock' in told[0].body and 'a runaway loop' in told[0].body
    assert 'stopped' not in told[0].body.split('Reason:')[0]
    for decision in ('Kept', 'Still current', 'needs a new handoff', 'voided', 'Not kept'):  # who, which, why alone
        assert decision not in told[0].body
    assert f'act {act["id"]}' in told[0].body and 'override-stop/worker.json' in told[0].body
    [(reported, report)] = outcome_reports(runtime)
    assert reported['id'] == act['id'] and (report.kind, report.sender, report.to, report.re) == (
        'report', post.SHIP, post.SHIP, told[0].id)
    assert report.body == override_stop.outcome('worker', act) and f'Kept: {reply.id};' in report.body
    assert override_stop.status(runtime, r.ship.seats) == [override_stop.line('worker', act)]
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'holding' and hold['handoff'] == reply.id
    assert 'publication' not in hold and delivery_hold.published_reply(hold) == reply.id


@pytest.mark.parametrize('route', ['up', 'up --fresh'])
def test_the_next_start_is_ordinary_recovery_and_its_opening_carries_the_kept_handoff(tmp_path, monkeypatch, route):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    old = r.seat.launched()
    # The stand-in has no start attempt; in a seat the attempt's retired mark names the launch now ending.
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')
    if route == 'up --fresh':
        choice = compaction.current_reply(r.seat, post.Store(runtime), [reply], ())
        assert choice.required and choice.handoff == reply
        assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    journal = compaction.path(runtime, 'worker').read_bytes()
    proof = r.seat.up(resume=route == 'up')
    assert 'worker up in' in proof and len(r.launches) == 1
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['recovery']['kind'] == 'ordinary'
    assert override_stop.status(runtime, r.ship.seats) == []
    candidate, _ = handoff_refresh.explicit_handoff(r.seat, post.Store(runtime))
    assert candidate is None  # the new launch has no handoff of its own
    if route == 'up':
        assert 'resume' in r.launches[-1]
        assert all(reply.body not in item for item in r.launches[-1] if isinstance(item, str))
        return
    resume_id, opening = r.seat.planned_launch
    assert resume_id is None and r.launches[-1][-1] == opening and opening.count(reply.body) == 1
    r.seat.down(cleared_by='qd down by synthetic')
    compaction.path(runtime, 'worker').write_bytes(journal)
    delivery_hold.end(runtime, 'worker', 'done', handoff=reply.id)
    with pytest.raises(ShipError, match='already been used'):
        r.seat.up(resume=False)
    assert len(r.launches) == 1 and r.launches[0][-1].count(reply.body) == 1


def test_a_later_turn_is_absent_from_the_fresh_opening(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _, reply = counted(r, monkeypatch)
    r.source.begin('Synthetic later input', 'synthetic-model', 'high')
    r.source.end('Synthetic later reply')
    data = compaction.load(r.ship.runtime, 'worker')
    compaction.release(data, 'a later turn took input')
    compaction.save(r.ship.runtime, 'worker', data)
    old = r.seat.launched()
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)
    opening = fresh_opening(r)
    assert reply.body not in opening


def test_a_cut_short_override_is_continued_without_a_second_notice(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, reply = counted(r, monkeypatch)
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    trace = disarm_trace(r, monkeypatch, reply.id)
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['state'] == 'failed' and override_stop.counts(runtime, 'worker', reply)
    assert reply.id in act['preserved'] and delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert 'failed' in override_stop.status(runtime, r.ship.seats)[0]
    # After the cut, before the continuation: every reply as the stop found it, the reservation its disarm released
    # given back, so the reply is as eligible as it was. The stop's own check still keeps it.
    data = compaction.load(runtime, 'worker')
    assert data['reserved'] == reply.id and reply.id not in data['used']
    store = post.Store(runtime)
    public, why = handoff_refresh.explicit_handoff(r.seat, store, expected=reply.id)
    assert why is None and public[1].id == reply.id and public[0].id == order.id
    assert handoff_refresh.still_current(r.seat, reply.id) is True
    assert handoff_refresh.published_keep(r.seat, reply.id, {reply.id})[0] == reply.id
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    reserved_before(trace['steps'][1], reply.id)
    kept_across(trace['steps'][1], reply.id)
    data = override_stop.load(runtime, 'worker')
    assert len(data['acts']) == 1 and len(data['acts'][0]['attempts']) == 1
    assert data['acts'][0]['state'] == 'stopped'
    assert reply.id in data['acts'][0]['preserved'] and override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert len([m for m in post.Store(runtime).for_seat('kirk') if m.sender == post.SHIP]) == 1


def test_a_released_later_turn_stays_as_found_when_the_stop_is_cut_short_and_its_retry_voids_it(tmp_path,
                                                                                                monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    r.source.begin('Synthetic later input', 'synthetic-model', 'high')
    r.source.end('Synthetic later reply')
    data = compaction.load(runtime, 'worker')
    compaction.release(data, 'a later turn took input')
    compaction.save(runtime, 'worker', data)
    held = delivery_hold.load(runtime, 'worker')
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    # As found: not voided by a stop that did not complete, its hold as it was; still stale, never revived.
    assert act['state'] == 'failed' and reply.id not in recorded['voided'] and reply.id not in act['preserved']
    assert delivery_hold.load(runtime, 'worker') == held
    assert handoff_refresh.explicit_handoff(r.seat, post.Store(runtime), expected=reply.id) == (None, USED)
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    assert recorded['acts'][-1]['state'] == 'stopped' and reply.id in recorded['voided']
    assert not override_stop.counts(runtime, 'worker', reply)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'


def test_an_unsettled_reply_is_not_preserved(tmp_path, monkeypatch):
    """The open use rules the reply out before down. begin then voids it, so the disarm sample already has no
    candidate. Neither the publication fallback nor the last binding brings it back: the act's preserved list is
    read as that last binding begins, and the binding's own settle pair is what the stop then keeps."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    assert delivery_hold.published_reply(delivery_hold.load(runtime, 'worker')) == reply.id
    handoff_refresh._save(runtime, dict(version=1, seat='worker', order='ord-elsewhere', handoff='ord-other',
                                       phase='starting', at=post.now().isoformat(),
                                       launch=compaction.launch_key(r.seat), why='asked'))
    store = post.Store(runtime)
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, store, expected=reply.id, own=None)
    assert _candidate is None and why == handoff_refresh.COUNTED_UNSETTLED
    named, named_why = handoff_refresh.explicit_handoff(r.seat, store, expected=reply.id)
    assert named is None and named_why == handoff_refresh.COUNTED_UNSETTLED
    trace = disarm_trace(r, monkeypatch, reply.id)
    seen = {}
    real = r.seat._final_down_binding

    def binding(launched):
        if 'initial' not in seen:
            seen['initial'] = list(override_stop.load(runtime, 'worker')['acts'][-1]['preserved'])
        real(launched)
        seen['settle'] = r.seat._down_guard.get('settle')

    monkeypatch.setattr(r.seat, '_final_down_binding', binding)
    r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    step = trace['steps'][0]
    voided_before(step, reply.id, handoff_refresh.COUNTED_UNSETTLED)  # its unsettled fresh start refuses it first
    assert step['after']['proved'] is False and step['after']['published'] == (None, None)
    assert step['after']['why'] == USED and reply.id in step['after']['used']
    found, keep = seen['settle']
    assert reply.id not in seen['initial'] and reply.id in found and keep is None
    recorded = override_stop.load(runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(runtime, 'worker', reply)
    assert any(use.get('phase') == 'starting' for use in handoff_refresh.records(runtime))


def test_a_reply_released_before_selection_is_not_revived(tmp_path, monkeypatch):
    """The publication still names the reply, and the posting has not moved. The selection had already released
    it, so this stop's disarm is not the release that proved it, and the publication does not bring it back."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    data = compaction.load(runtime, 'worker')
    compaction.release(data, 'released before the stop')
    compaction.save(runtime, 'worker', data)
    assert handoff_refresh.still_current(r.seat, reply.id) is True
    assert handoff_refresh.published_keep(r.seat, reply.id, {reply.id}) == (None, None)
    trace = disarm_trace(r, monkeypatch, reply.id)
    r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    step = trace['steps'][0]
    assert step['before']['reserved'] is None and reply.id in step['before']['used']
    assert step['before']['proved'] is False and step['before']['why'] == USED
    assert step['before']['published'] == (None, None)
    assert step['after']['proved'] is False and step['after']['why'] == USED
    assert step['after']['published'] == (None, None)
    recorded = override_stop.load(runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(runtime, 'worker', reply)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'


def test_a_later_turn_on_continuation_is_not_kept(tmp_path, monkeypatch):
    """A cut gives back the reservation its disarm released. A different turn before the continuation is
    rechecked, and the reply the act still names is not kept."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    trace = disarm_trace(r, monkeypatch, reply.id)
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    r.source.begin('Synthetic later input', 'synthetic-model', 'high')
    r.source.end('Synthetic later reply')
    assert reply.id in override_stop.load(runtime, 'worker')['acts'][-1]['preserved']
    assert handoff_refresh._reply_proved_before_disarm(r.seat, reply.id) is True
    assert handoff_refresh.still_current(r.seat, reply.id) is False
    assert compaction.load(runtime, 'worker')['reserved'] == reply.id, 'given back, as the stop found it'
    assert handoff_refresh.published_keep(r.seat, reply.id, {reply.id}) == (None, None)
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    step = trace['steps'][1]
    assert step['before']['proved'] is False and step['before']['published'] == (None, None)
    assert step['after']['published'] == (None, None) and step['after']['proved'] is False
    recorded = override_stop.load(runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(runtime, 'worker', reply)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'


def test_an_open_use_on_continuation_is_not_kept(tmp_path, monkeypatch):
    """A cut gives back the reservation its disarm released. An open use before the continuation is rechecked, and
    that reply is not kept."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _, reply = counted(r, monkeypatch)
    trace = disarm_trace(r, monkeypatch, reply.id)
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    handoff_refresh._save(runtime, dict(version=1, seat='worker', order='ord-elsewhere', handoff='ord-other',
                                       phase='starting', at=post.now().isoformat(),
                                       launch=compaction.launch_key(r.seat), why='asked'))
    assert reply.id in override_stop.load(runtime, 'worker')['acts'][-1]['preserved']
    assert handoff_refresh._reply_proved_before_disarm(r.seat, reply.id) is True
    public, why = handoff_refresh.explicit_handoff(r.seat, post.Store(runtime), expected=reply.id)
    assert public is None and why == handoff_refresh.COUNTED_UNSETTLED
    _candidate, stop_why = handoff_refresh._explicit_handoff(
        r.seat, None, expected=reply.id, own=None, released_authority=True)
    assert _candidate is None and stop_why == handoff_refresh.COUNTED_UNSETTLED
    assert handoff_refresh.published_keep(r.seat, reply.id, {reply.id}) == (None, None)
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    step = trace['steps'][1]
    assert step['before']['proved'] is False and step['before']['why'] == handoff_refresh.COUNTED_UNSETTLED
    assert step['before']['published'] == (None, None)
    assert step['after']['published'] == (None, None)
    recorded = override_stop.load(runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(runtime, 'worker', reply)


def test_an_unreadable_override_record_lets_no_handoff_count(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _, reply = counted(r, monkeypatch)
    target = override_stop.path(r.ship.runtime, 'worker')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('{damaged')
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)
    assert override_stop.status(r.ship.runtime, r.ship.seats) == [f'worker: {override_stop.UNREADABLE}']
    candidate, _ = handoff_refresh.explicit_handoff(r.seat, post.Store(r.ship.runtime))
    assert candidate is None


def test_caller_identity_is_read_for_every_named_down(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    counted(r, monkeypatch)
    monkeypatch.setattr(cli, 'load_ship', lambda args: r.ship)
    monkeypatch.setattr(scratch_teardown, 'bound_root', lambda ship: None)
    monkeypatch.setattr(caller_seat, 'read', lambda ship, seats: CREW)
    with pytest.raises(ShipError, match='holds a handoff from its current launch'):
        cli.cmd_down(SimpleNamespace(seat='worker', override=None, json=False))
    assert r.live['killed'] == []
