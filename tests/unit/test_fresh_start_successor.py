"""A seat's own counted fresh start is not blocked by its own wait.

Two shapes, generated: a fresh start that waits on the seat's tool state is never told to that very seat (its turn on
the notice would stale the handoff), and an earlier 'starting' use of another handoff, on the same up and live launch
past the ten minutes, does not hold against the counted successor whose own relaunch intent is the only one pending,
proved again from disk under the lifecycle claim. Everything else holds as before. Real service passes, a real stop
controller, so that the relaunch intent is written; generated records, seats and messages only."""

import contextvars
import json
import os
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import cli, compaction, handoff_refresh, lifecycle, post, relaunch_intent, request_queue
from quarterdeck import seat as seatmod
from quarterdeck import shutdown
from quarterdeck.service import Service

from .test_restart_input_proof import direct_fresh, handed_off, stand_in, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def controlled(tmp_path, monkeypatch):
    """A refresh seat with a running service's stop controller, so that a relaunch section writes its intent."""
    r = stand_in(tmp_path, monkeypatch, refresh=True)
    controller = shutdown.Stop(r.ship.runtime)
    controller.owner = dict(version=1, pid=os.getpid(), start='synthetic-service-start', token='synthetic-owner',
                            device=1, inode=1)
    monkeypatch.setattr(shutdown, '_controller', controller)
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: True)  # the very same old process, still running
    r.controller = controller
    return r


def earlier_use(r, *, minutes=11, phase='starting', launch=None, at=None):
    """An earlier counted start of another handoff on this launch, saved and never ended (this morning's shape)."""
    store = post.Store(r.ship.runtime)
    order = store.new('order', 'operator', 'worker', 'Generated earlier refresh request',
                      subject=handoff_refresh.SUBJECT)
    handoff = store.new('order', 'worker', 'worker', 'Generated earlier handoff', re=order.id)
    use = dict(version=1, seat='worker', order=order.id, handoff=handoff.id, phase=phase,
               at=(at or post.now() - timedelta(minutes=minutes)).isoformat(),
               launch=compaction.key_for(r.seat.launched()) if launch is None else launch,
               why='asked', count=None, notices=['generated earlier start'])
    handoff_refresh._save(r.ship.runtime, use)
    return use, (handoff_refresh.folder(r.ship.runtime) / f'{order.id}.json').read_bytes()


def proofs(monkeypatch):
    """Every proof of the acting successor asked during the act, with whether its own intent was on disk then."""
    seen, real = [], handoff_refresh._acting_successor

    def spy(seat, acting):
        intent = real(seat, acting)
        seen.append(dict(on_disk=relaunch_intent.pending(seat), proved=intent is not None))
        return intent
    monkeypatch.setattr(handoff_refresh, '_acting_successor', spy)
    return seen


def intent_file(r):
    return relaunch_intent.path(r.ship.runtime, 'worker')


# -- the morning's second shape: the successor goes ahead, the earlier use stays spent ----------------------------

@pytest.mark.parametrize('word', ['release', 'ordinary'])
def test_the_counted_successor_is_not_held_by_an_earlier_starting_use_its_own_intent_ends(controlled, monkeypatch,
                                                                                         word):
    r = controlled
    _, kept = earlier_use(r)
    handoff = handed_off(r)
    seen = proofs(monkeypatch)
    if word == 'release':
        monkeypatch.setenv('QD_SEAT', 'worker')  # the seat's own word, the last act of its handoff turn
        answer = cli.relaunch(r.ship, 'worker', resume=False, release=True)
    else:
        monkeypatch.delenv('QD_SEAT', raising=False)
        answer = direct_fresh(r)()
    assert went_ahead(handoff) in answer.splitlines() and r.live['killed'] == ['%1'] and len(r.launches) == 1
    # It reached selection inside the transition and the admission checks with its own intent pending on disk.
    assert len([s for s in seen if s['on_disk'] and s['proved']]) >= 2
    old = next(use for use in handoff_refresh.records(r.ship.runtime) if use['handoff'] != handoff.id)
    assert (handoff_refresh.folder(r.ship.runtime) / f"{old['order']}.json").read_bytes() == kept, 'left as it was'
    _, why = handoff_refresh.check(SimpleNamespace(runtime=r.ship.runtime), r.seat, old['order'],
                                   post.Store(r.ship.runtime))
    assert why == f"request {old['order']} was already used", 'the earlier order is never freed for reuse'
    assert not intent_file(r).exists()


# -- every other shape still holds -----------------------------------------------------------------------------------

def refused_unsettled(r):
    before = len(r.launches)
    answer = None
    try:
        answer = direct_fresh(r)()
    except Exception as error:  # the CLI raises a refusal for an idle seat
        answer = str(error)
    assert len(r.launches) == before and not r.live['killed']
    return answer


def test_exactly_ten_minutes_is_not_past_the_bound(controlled, monkeypatch):
    r = controlled
    handed_off(r)
    frozen = post.now() + timedelta(seconds=1)
    earlier_use(r, at=frozen - handoff_refresh.UNSETTLED_AFTER)
    monkeypatch.setattr(post, 'now', lambda: frozen)
    assert 'unsettled' in refused_unsettled(r)


@pytest.mark.parametrize('phase', ['failed', 'unknown'])
def test_a_failed_or_unknown_earlier_use_still_holds(controlled, phase):
    r = controlled
    earlier_use(r, phase=phase)
    handed_off(r)
    said = refused_unsettled(r)
    assert 'unsettled' in said or 'cannot be read' in said


def test_the_wrong_process_still_holds(controlled, monkeypatch):
    r = controlled
    earlier_use(r)
    handed_off(r)
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: False)
    assert 'unsettled' in refused_unsettled(r)


def test_an_earlier_use_on_an_earlier_launch_keeps_the_later_launch_rule(controlled):
    r = controlled
    earlier_use(r, launch=dict(pane='%0', pid=1, at='2000-01-01T00:00:00+00:00', harness='claude'))
    handoff = handed_off(r)
    assert went_ahead(handoff) in direct_fresh(r)().splitlines()


def test_without_a_service_controller_no_intent_is_written_and_the_existing_rule_alone_decides(controlled,
                                                                                               monkeypatch):
    """_section writes no intent without a controller: nothing is pending, so the earlier rule already lets the
    old use go, and the successor's own proof is never what frees it there."""
    r = controlled
    monkeypatch.setattr(shutdown, '_controller', None)
    earlier_use(r)
    handoff = handed_off(r)
    seen = proofs(monkeypatch)
    assert went_ahead(handoff) in direct_fresh(r)().splitlines()
    assert not any(s['proved'] for s in seen) and not intent_file(r).exists()


@pytest.mark.parametrize('change', ['resume', 'phase', 'before', 'owner', 'type'])
def test_an_intent_changed_on_disk_never_borrows_the_exception(controlled, monkeypatch, change):
    r = controlled
    earlier_use(r)
    handed_off(r)
    real = relaunch_intent._write

    def write(runtime, data):
        real(runtime, data)
        if data.get('kind') == 'relaunch':
            altered = dict(data)
            if change == 'resume':
                altered['resume'] = True
            elif change == 'phase':
                altered['phase'] = relaunch_intent.FAILED
            elif change == 'before':
                altered['before'] = '2000-01-01T00:00:00+00:00'
            elif change == 'owner':
                altered['owner'] = dict(altered['owner'], token='synthetic-other-owner')
            else:
                altered['resume'] = 0  # equal to False, but not the same native type
            relaunch_intent.path(runtime, data['seat']).write_text(json.dumps(altered) + '\n')
    monkeypatch.setattr(relaunch_intent, '_write', write)
    assert 'unsettled' in refused_unsettled(r)


# -- an earlier intent is never replaced by the counted start -------------------------------------------------------

def other_intent(r, kind='relaunch'):
    data = dict(version=1, seat='worker', kind=kind, resume=False, at='2000-01-01T00:00:00+00:00',
                phase=relaunch_intent.RELAUNCHING, owner=dict(version=1, pid=1, start='synthetic-dead-start',
                                                              token='synthetic-dead', device=1, inode=1),
                before=None, explicit_act=False, source_program=None)
    relaunch_intent._write(r.ship.runtime, data)
    return intent_file(r).read_bytes()


@pytest.mark.parametrize('kind', ['relaunch', relaunch_intent.REFRESH])
def test_an_intent_standing_at_selection_holds_and_stays_unchanged(controlled, kind):
    r = controlled
    handed_off(r)
    kept = other_intent(r, kind)
    said = refused_unsettled(r)
    assert intent_file(r).read_bytes() == kept, 'never replaced, and kept through the cleanup'
    assert 'relaunch intent' in said or 'pending' in said


def test_an_intent_appearing_after_the_service_check_holds_before_the_write(controlled, monkeypatch):
    r = controlled
    handed_off(r)
    kept, real = [], relaunch_intent._intent_lock

    def lock(runtime, seat):
        if not kept and sys._getframe(1).f_code.co_name == '_section':
            kept.append(other_intent(r))  # after every check of the service, just before this section's write
        return real(runtime, seat)
    monkeypatch.setattr(relaunch_intent, '_intent_lock', lock)
    said = refused_unsettled(r)
    assert intent_file(r).read_bytes() == kept[0] and 'earlier relaunch intent is pending' in said


def test_an_unreadable_intent_holds_and_stays_unchanged(controlled):
    r = controlled
    handed_off(r)
    folder = relaunch_intent.folder(r.ship.runtime)
    folder.mkdir(parents=True, exist_ok=True)
    intent_file(r).write_text('{')
    said = refused_unsettled(r)
    assert intent_file(r).read_text() == '{' and 'pending' in said


# -- the proof's own parts --------------------------------------------------------------------------------------------

def test_the_lifecycle_witness_is_the_active_claims_alone_even_in_a_copied_context(tmp_path):
    with lifecycle.claim(tmp_path, 'worker'):
        assert lifecycle.held_here(tmp_path, 'worker')
        assert not lifecycle.held_here(tmp_path, 'another') and not lifecycle.held_here(tmp_path / 'x', 'worker')
        copied = contextvars.copy_context()
        assert copied.run(lifecycle.held_here, tmp_path, 'worker')
    assert not lifecycle.held_here(tmp_path, 'worker')
    assert not copied.run(lifecycle.held_here, tmp_path, 'worker'), 'the copy stops vouching when the claim ends'


@pytest.mark.parametrize(('left', 'right', 'equal'), [
    (dict(a=False), dict(a=False), True), (dict(a=False), dict(a=0), False), (dict(a=[1]), dict(a=(1,)), False),
    (dict(a=dict(b=1)), dict(a=dict(b=True)), False), (dict(a=1), dict(a=1, b=None), False),
])
def test_intent_equality_is_type_strict(left, right, equal):
    assert relaunch_intent._strictly_equal(left, right) is equal


def test_status_and_alerts_still_read_the_earlier_use_as_holding(controlled):
    r = controlled
    use, _ = earlier_use(r)
    assert handoff_refresh._open_use(use, r.seat) is True, 'no acting start: the rule as before'
    assert handoff_refresh.unsettled_words(r.seat) is not None


# -- the morning's first shape: a waiting fresh start is never told to the seat it waits on -------------------------

def told(store, seat):
    return [m for m in store.for_seat(seat) if m.kind == 'report' and m.sender == post.SHIP]


@pytest.mark.parametrize(('resume', 'own', 'answer', 'tells'), [
    (False, True, None, False), (False, False, None, False),   # a waiting fresh start, whoever asked: never told
    (True, True, None, True), (True, False, None, True),       # a waiting restart: told as before
    (False, True, 'refused: synthetic turn ended with it held', True),  # its own refusal at its turn's end: told
])
def test_a_waiting_fresh_start_is_never_told_to_its_own_seat(tmp_path, monkeypatch, resume, own, answer, tells):
    runtime = tmp_path / 'runtime'
    (runtime / 'post').mkdir(parents=True)
    store = post.Store(runtime)
    at = post.now() - timedelta(seconds=120)
    path = request_queue.enqueue(runtime, 'relaunch', {'seat': 'reader', 'resume': resume})
    meta = dict(caller='reader' if own else 'operator',
                waiting=dict(dimension='tools-unknown', reason='tool state unknown', since=at.isoformat()))
    service = SimpleNamespace(runtime=runtime, store=store, request_path=path, request_own=own,
                              request_wait=('tools-unknown', 'tool state unknown'), log=lambda *a, **k: None)
    Service.tell_held(service, dict(kind='relaunch', seat='reader', resume=resume), meta, answer)
    assert bool(told(store, 'reader')) is tells and ('told' in meta) is tells
    assert meta['waiting']['reason'] == 'tool state unknown', 'its wait stays recorded for status and watch'


def test_a_genuine_later_turn_still_stales_the_handoff_whatever_the_earlier_use(controlled):
    r = controlled
    earlier_use(r)
    handed_off(r, stale=True)  # a later turn after the handoff: no reply is exempt
    assert 'stale' in refused_unsettled(r)
