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
from quarterdeck import shutdown, write_bound
from quarterdeck.service import Service

from .test_restart_input_proof import direct_fresh, handed_off, stand_in, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def controlled(tmp_path, monkeypatch):
    """A refresh seat launched an hour ago, with a running service's stop controller (so that a relaunch section
    writes its intent). Its original program, pid and start as the launch records them, runs until its window is
    closed and has ended after: synthetic process evidence, its tree that one process, so that the stop's real wait,
    its real kill of that tree and its retirement run, and nothing is ever signalled."""
    real_now = post.now
    monkeypatch.setattr(post, 'now', lambda: real_now() - timedelta(minutes=59))  # the launch, an hour before now
    r = stand_in(tmp_path, monkeypatch, refresh=True)
    monkeypatch.setattr(post, 'now', real_now)
    original = r.seat.launched()

    def running(pid, start):
        return (pid, start) == (original.pid, original.start) and original.pane not in r.live['killed']

    def processes():
        return {original.pid: (1, original.start, ['synthetic-program'])} if running(original.pid, original.start) else {}
    monkeypatch.setattr(seatmod, 'process_alive', running)
    monkeypatch.setattr(write_bound, '_processes', processes)
    monkeypatch.setattr(write_bound, '_state', lambda pid: 'S' if running(pid, original.start) else 'X')

    def no_signal(*args, **kwargs):
        pytest.fail('a synthetic process tree is never signalled')
    # The real write_bound.kill runs, reading the synthetic table: once the window is closed it finds nothing alive and
    # sends nothing. Any signal it or any other caller would send fails the test instead, for this test's duration.
    monkeypatch.setattr(os, 'kill', no_signal)
    monkeypatch.setattr(os, 'killpg', no_signal)
    controller = shutdown.Stop(r.ship.runtime)
    controller.owner = dict(version=1, pid=os.getpid(), start='synthetic-service-start', token='synthetic-owner',
                            device=1, inode=1)
    monkeypatch.setattr(shutdown, '_controller', controller)
    r.controller, r.original = controller, original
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
        try:
            disk = relaunch_intent.read(seat.ship.runtime, intent_file_of(seat).name, {seat.name})
        except Exception:
            disk = None
        seen.append(dict(on_disk=relaunch_intent.pending(seat), proved=intent is not None,
                         destination=isinstance(disk, dict) and 'destination' in disk))
        return intent
    monkeypatch.setattr(handoff_refresh, '_acting_successor', spy)
    return seen


def intent_file(r):
    return relaunch_intent.path(r.ship.runtime, 'worker')


def intent_file_of(seat):
    return relaunch_intent.path(seat.ship.runtime, seat.name)


def own_word(monkeypatch):
    """The seat's own request, as the existing synthetic caller proof files it (test_restart_input_proof's
    queue_own_fresh): its filer proved descended from the pane of the launch it runs. The service's own check of
    that proof (request_queue.proved_own) is kept, and spied."""
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    verdicts, real = [], request_queue.proved_own

    def proved(seat_name, data, origin):
        verdicts.append((real(seat_name, data, origin), data.get('release') is True))
        return verdicts[-1][0]
    monkeypatch.setattr(request_queue, 'proved_own', proved)
    return verdicts


# -- the morning's second shape: the successor goes ahead, the earlier use stays spent ----------------------------

@pytest.mark.parametrize('word', ['release', 'ordinary'])
def test_the_counted_successor_is_not_held_by_an_earlier_starting_use_its_own_intent_ends(controlled, monkeypatch,
                                                                                         word):
    r = controlled
    _, kept = earlier_use(r)
    handoff = handed_off(r)
    seen = proofs(monkeypatch)
    if word == 'release':
        verdicts = own_word(monkeypatch)
        monkeypatch.setenv('QD_SEAT', 'worker')  # the seat's own word, the last act of its handoff turn
        answer = cli.relaunch(r.ship, 'worker', resume=False, release=True)
        assert (True, True) in verdicts, 'the service saw its own request, with the word'
    else:
        monkeypatch.delenv('QD_SEAT', raising=False)
        answer = direct_fresh(r)()
    assert went_ahead(handoff) in answer.splitlines() and r.live['killed'] == ['%1'] and len(r.launches) == 1
    # It reached selection inside the transition and the admission checks with its own intent pending on disk,
    # the last of them after record_destination had rewritten that intent.
    assert len([s for s in seen if s['on_disk'] and s['proved']]) >= 2
    assert any(s['proved'] and s['destination'] for s in seen), 'the post-destination check proved it its own too'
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
    assert not intent_file(r).exists(), 'an unchanged own intent is still cleaned up after its refusal'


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


@pytest.mark.parametrize('change', ['resume', 'phase', 'before', 'owner', 'type', 'unreadable'])
def test_an_intent_changed_on_disk_never_borrows_the_exception_and_is_kept(controlled, monkeypatch, change):
    r = controlled
    earlier_use(r)
    handed_off(r)
    real, left = relaunch_intent._write, []

    def write(runtime, data):
        real(runtime, data)
        if data.get('kind') == 'relaunch' and change == 'unreadable':
            relaunch_intent.path(runtime, data['seat']).write_text('{')
            left.append(b'{')
        elif data.get('kind') == 'relaunch':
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
            left.append(relaunch_intent.path(runtime, data['seat']).read_bytes())
    monkeypatch.setattr(relaunch_intent, '_write', write)
    assert 'unsettled' in refused_unsettled(r)
    assert intent_file(r).read_bytes() == left[-1], 'kept byte for byte: no longer this section\'s own to remove'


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


def test_with_no_relaunch_pending_the_unchanged_rule_already_lets_the_old_use_go(controlled):
    r = controlled
    use, _ = earlier_use(r)
    assert handoff_refresh._open_use(use, r.seat) is False, 'past ten minutes, same live process, nothing pending'
    assert handoff_refresh.unsettled_words(r.seat) is None


def test_under_its_own_pending_intent_only_the_acting_successor_sees_the_old_use_go(controlled):
    """A real pending own intent, written by the relaunch section under the seat's lifecycle claim: the acting
    counted successor's proof succeeds, while status, alerts, unsettled_words, an approval's act and a plain fresh
    start, none of which is that successor, still read the old use as holding."""
    r = controlled
    use, _ = earlier_use(r)
    handoff = handed_off(r)
    request = r.ship.runtime / 'requests' / 'synthetic-successor.json'
    successor = SimpleNamespace(request=request, handoff=handoff.id, counted_record=None,
                                metadata=dict(expected_handoff=handoff.id))
    approval = SimpleNamespace(request=request, handoff=handoff.id, counted_record=None, approval='synthetic-approval',
                               metadata=dict(route='synthetic-approval-route'))
    with lifecycle.claim(r.ship.runtime, 'worker'), \
            relaunch_intent.section(None, r.seat, 'relaunch', resume=False, counted_successor=True):
        assert intent_file(r).exists() and relaunch_intent.acting_own_intent(r.seat) is not None
        assert handoff_refresh._open_use(use, r.seat, successor) is False, 'its own pending intent ends the old use'
        assert handoff_refresh._open_use(use, r.seat) is True, 'status, alerts and a plain fresh start: still held'
        assert handoff_refresh._open_use(use, r.seat, approval) is True, 'an approval act is not this successor'
        assert handoff_refresh.unsettled_words(r.seat) is not None
    assert not intent_file(r).exists()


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


# -- around the destination: the counted successor's own intent, changed or gone, is never adopted or recreated ----

def around_destination(r, monkeypatch, when, change):
    """Change or remove the successor's own intent just before record_destination runs, or just after it, before the
    final admission check."""
    real, left = relaunch_intent.record_destination, []

    def alter(seat):
        target = relaunch_intent.path(seat.ship.runtime, seat.name)
        if change == 'gone':
            target.unlink()
            left.append(None)
            return
        if change == 'unreadable':
            target.write_text('{')
            left.append(target.read_bytes())
            return
        data = json.loads(target.read_text())
        if change == 'version 1.0':
            data['version'] = 1.0
        elif change == 'version true':
            data['version'] = True
        else:
            data['explicit_act'] = not data['explicit_act']
        target.write_text(json.dumps(data) + '\n')
        left.append(target.read_bytes())

    def recording(seat, *args, **kwargs):
        if when == 'before':
            alter(seat)
        real(seat, *args, **kwargs)
        if when == 'after':
            alter(seat)
    monkeypatch.setattr(relaunch_intent, 'record_destination', recording)
    return left


@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('change', ['version 1.0', 'version true', 'another field', 'unreadable', 'gone'])
def test_a_changed_or_vanished_own_intent_around_its_destination_holds_with_no_retirement(controlled, monkeypatch,
                                                                                          when, change):
    r = controlled
    earlier_use(r)
    handed_off(r)
    left = around_destination(r, monkeypatch, when, change)
    refused_unsettled(r)  # held: nothing was retired, nothing launched
    assert r.live['killed'] == [] and r.launches == [] and left, 'reached the change, then held before retirement'
    if change == 'gone':
        assert not intent_file(r).exists(), 'never recreated'
    else:
        assert intent_file(r).read_bytes() == left[-1], 'never adopted as its own, never overwritten nor removed'


@pytest.mark.parametrize(('change', 'reason'), [
    ('gone', 'its own relaunch intent is gone during this fresh start'),
    ('version 1.0', 'its own relaunch intent changed during this fresh start'),
    ('version true', 'its own relaunch intent changed during this fresh start'),
    ('another field', 'its own relaunch intent changed during this fresh start'),
    ('unreadable', 'its own relaunch intent cannot be read during this fresh start'),
])
def test_its_own_intent_after_its_destination_is_proved_again_at_final_admission_with_no_earlier_use(
        controlled, monkeypatch, change, reason):
    """No earlier use, so no open-use proof: the final admission itself requires the file to be its latest own write,
    type for type, and holds in its own words before anything is retired."""
    r = controlled
    handed_off(r)
    left = around_destination(r, monkeypatch, 'after', change)
    assert reason in refused_unsettled(r)
    assert r.live['killed'] == [] and r.launches == [] and left
    if change == 'gone':
        assert not intent_file(r).exists(), 'never recreated'
    else:
        assert intent_file(r).read_bytes() == left[-1], 'kept byte for byte, never adopted nor removed'
