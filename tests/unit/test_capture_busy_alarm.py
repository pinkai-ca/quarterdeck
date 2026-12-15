"""Generated: only the door's own capture, refused by a private namespace's one-try shared lease, is busy. A busy
capture alone sends no notice and leaves the door's standing alarm, its age and its frame untouched; any other reason,
a stalled turn or a genuine capture failure is told as before."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from types import SimpleNamespace

import pytest

from quarterdeck import (alarms, auth_failure, box_text_frames, pending, program_rollout, service as servicemod,
                         service_wait, signed_out, stalled_turn, tmux as tmuxmod, tmux_socket, turn_failure,
                         unconfirmed_alert)
from quarterdeck.door import CAPTURE_BUSY, Door, Reading
from quarterdeck.tmux import PrivateNamespaceBusy, PrivateTmuxError, Tmux, TmuxError

CAPTURE = ('capture-pane', '-p', '-t', '%1')


# -- the typed distinction ---------------------------------------------------------------------------------------------

def test_only_a_shared_lease_is_typed_busy_and_the_words_are_unchanged():
    shared, exclusive = tmux_socket._busy(fcntl.LOCK_SH), tmux_socket._busy(fcntl.LOCK_EX)
    assert type(shared) is tmux_socket.NamespaceBusy and isinstance(shared, tmux_socket.OwnershipError)
    assert type(exclusive) is tmux_socket.OwnershipError  # an exclusive wait's refusal stays as it was
    assert str(shared) == str(exclusive) == 'private namespace busy; ownership uncertain, retained'


@pytest.mark.parametrize('refusal, kind', [(tmux_socket.NamespaceBusy('busy'), PrivateNamespaceBusy),
                                           (tmux_socket.OwnershipError('busy'), PrivateTmuxError)])
def test_the_observer_keeps_the_type(tmp_path, monkeypatch, refusal, kind):
    server = Tmux(str(tmp_path / 's'))  # a private observer: absolute, not a ship's, not the creator
    assert server._private and server._owned is None

    @contextmanager
    def refused(*args, **kwargs):
        raise refusal
        yield
    monkeypatch.setattr(tmuxmod, 'locked', refused)
    with pytest.raises(PrivateTmuxError) as caught:
        server.run(*CAPTURE)
    assert type(caught.value) is kind


# -- the door's flag: the capture alone, reset on every attempt --------------------------------------------------------

def door_with(read_pane=None, pane=None, capture=None):
    door = Door.__new__(Door)  # the capture path only: no reading, no screen interpretation
    seat = SimpleNamespace(pane=lambda: pane)
    if read_pane is not None:
        seat.read_pane = read_pane
    door.seat, door.tmux = seat, SimpleNamespace(capture=capture)
    return door


def raising(error):
    def call(*args, **kwargs):
        raise error
    return call


def test_a_busy_capture_is_flagged_and_still_a_failed_capture():
    door = door_with(read_pane=raising(PrivateNamespaceBusy('busy')))
    assert door.screen() is None and door.capture_busy is True and door.capture_failed is True


@pytest.mark.parametrize('error', [TmuxError('tmux capture-pane: synthetic'), PrivateTmuxError('private namespace busy'),
                                   OSError('synthetic')], ids=['tmux', 'same-words', 'os'])
def test_any_other_capture_failure_is_not_busy(error):
    door = door_with(read_pane=raising(error))
    assert door.screen() is None and door.capture_failed is True and door.capture_busy is False


def test_a_busy_pane_lookup_before_the_capture_is_not_the_capture():
    door = door_with(pane=None)
    door.seat.pane = raising(PrivateNamespaceBusy('busy'))  # the lookup, not the capture
    assert door.screen() is None and door.capture_failed is True and door.capture_busy is False
    door = door_with(pane=SimpleNamespace(id='%1', dead=False), capture=raising(PrivateNamespaceBusy('busy')))
    assert door.screen() is None and door.capture_busy is True  # the capture itself, on the plain route


def test_the_flag_is_reset_on_every_attempt():
    errors = [PrivateNamespaceBusy('busy'), TmuxError('tmux capture-pane: synthetic')]
    door = door_with(read_pane=lambda: (_ for _ in ()).throw(errors.pop(0)))
    door.screen()
    assert door.capture_busy is True
    door.screen()
    assert door.capture_busy is False and door.capture_failed is True


# -- the alarm ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def world(monkeypatch):
    w = SimpleNamespace(door=None, notified=[], frames=[], deferred=0, unconfirmed=[], signed=[], detached={},
                        authentication=None, stalled=None, human=False)

    class FakeDoor:
        """The reading a real door gives for each case (the reading itself is the door's own test)."""
        def __init__(self, seat):
            self.capture_failed = self.capture_busy = False

        def human_obstruction(self):
            if w.door == 'busy':
                self.capture_failed = self.capture_busy = True
                return Reading(False, CAPTURE_BUSY, 'time'), None
            if w.door == 'failed':
                self.capture_failed = True
                return Reading(False, 'screen could not be captured', 'needs a human'), 'screen could not be captured'
            if w.door == 'busy-other':  # a non-capture reason stands first, even beside a busy capture
                self.capture_failed = self.capture_busy = True
                return Reading(False, 'synthetic launch hold', 'needs a human'), 'synthetic launch hold'
            return Reading(True), None

    monkeypatch.setattr(servicemod, 'Door', FakeDoor)
    monkeypatch.setattr(program_rollout, 'fresh_start_hold', lambda seat: None)
    monkeypatch.setattr(turn_failure, 'error_hold', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'status', lambda seat: w.authentication)
    monkeypatch.setattr(auth_failure, 'waiting', lambda authentication: False)
    monkeypatch.setattr(pending, 'detached', lambda seat: w.detached)
    monkeypatch.setattr(unconfirmed_alert, 'step', lambda service, seat, detached: w.unconfirmed.append(dict(detached)))
    monkeypatch.setattr(signed_out, 'observe', lambda service, seat, why: w.signed.append(why))
    monkeypatch.setattr(stalled_turn, 'alarm', lambda seat: w.stalled)
    monkeypatch.setattr(box_text_frames, 'keep', lambda *a: w.frames.append(a[4]))
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: w.notified.append((key, body)))
    monkeypatch.setattr(service_wait, 'defer', lambda service, **kw: setattr(w, 'deferred', w.deferred + 1))
    from quarterdeck import human_wake
    monkeypatch.setattr(human_wake, 'status', lambda seat: None)
    monkeypatch.setattr(human_wake, 'action_required', lambda seat, wake: False)
    w.service = SimpleNamespace(told={'worker-1': 'an earlier genuine reason'}, store=None, attempts=None,
                                alarm_recipients=lambda seat, reason: ['desk'])
    return w


def needs_human(w):
    w.seat = SimpleNamespace(name='worker-1', session=SimpleNamespace(human=w.human),
                             harness=SimpleNamespace(name='fake'), ship=SimpleNamespace())
    servicemod.Service.needs_human(w.service, w.seat)


def test_a_busy_capture_alone_sends_no_notice_and_leaves_the_standing_alarm(world):
    world.door = 'busy'
    needs_human(world)
    assert world.notified == [] and world.frames == []  # no notice, no clearing, no frame, no new age
    assert world.service.told == {'worker-1': 'an earlier genuine reason'}
    assert world.deferred >= 1  # the next pass reads the screen again
    assert world.unconfirmed == [{}] and world.signed == [None]  # the unrelated evidence still ran


@pytest.mark.parametrize('other', ['detached', 'authentication', 'stalled'])
def test_a_busy_capture_never_drops_an_independent_alarm(world, other):
    world.door = 'busy'
    if other == 'detached':
        world.detached = {'synthetic detached reason': None}
    elif other == 'authentication':
        world.authentication = 'synthetic sign-in failure'
    else:
        world.human, world.stalled = True, 'synthetic stalled turn'
    needs_human(world)
    assert world.notified, 'told as before'
    key, body = world.notified[0]
    assert key and 'synthetic' in key and 'screen busy' not in body


def test_a_non_capture_reason_is_never_masked_by_a_busy_capture(world):
    world.door = 'busy-other'
    needs_human(world)
    assert world.notified[0] == ('synthetic launch hold', 'worker-1 obstructed, synthetic launch hold')


def test_a_genuine_capture_failure_alarms_as_before(world):
    world.door = 'failed'
    needs_human(world)
    assert world.notified[0] == ('screen could not be captured', 'worker-1 obstructed, screen could not be captured')
    assert world.service.told['worker-1'] == 'screen could not be captured'


def test_a_readable_screen_reads_as_before(world):
    needs_human(world)
    assert world.notified[0] == (None, None) and world.service.told['worker-1'] is None


# -- the flag belongs to the reading the door returns -----------------------------------------------------------------

def test_a_door_starts_not_busy_before_any_capture():
    seat = SimpleNamespace(harness=SimpleNamespace(name='fake'), tmux=SimpleNamespace())
    door = Door(seat)
    assert door.capture_busy is False and door.capture_failed is False  # reading(None) and initial_obstruction(None)


def person_door(first_busy, second):
    """A person's seat on a program with a provider-wait reader: reading() then, at most, one more look."""
    door = Door.__new__(Door)
    door.seat = SimpleNamespace(session=SimpleNamespace(human=True))
    door.harness = SimpleNamespace(name='codex')  # provider_wait_reader is measured for codex alone
    door.capture_busy = door.capture_failed = False
    looks = []

    def reading():
        door.capture_busy = first_busy
        return Reading(False, CAPTURE_BUSY, 'time') if first_busy else Reading(False, "a human's session", 'its watch delivers')

    def screen():
        looks.append(True)
        door.capture_busy = second == 'busy'
        return None
    door.reading, door.screen = reading, screen
    return door, looks


def test_a_busy_reading_on_a_person_seat_is_not_looked_at_again():
    door, looks = person_door(first_busy=True, second='clear')
    reading, reason = door.human_obstruction()
    assert looks == [] and door.capture_busy is True and reason is None  # its flag stands for needs_human


@pytest.mark.parametrize('second, busy', [('busy', True), ('clear', False)])
def test_where_the_reading_took_no_capture_the_one_look_decides(second, busy):
    door, looks = person_door(first_busy=False, second=second)
    door.human_obstruction()
    assert looks == [True] and door.capture_busy is busy  # a busy provider-wait look defers, as Pike confirmed


def test_a_crew_confirmation_keeps_the_first_capture_flag_and_its_old_outcome():
    door = Door.__new__(Door)
    first = SimpleNamespace(interruption=None, unknown='synthetic', box=None, text='synthetic frame')
    launch = object()
    door.seat = SimpleNamespace(session=SimpleNamespace(human=False), launched=lambda: launch)
    door.capture_busy = door.capture_failed = False
    frames = [first, None]

    def screen():
        frame = frames.pop(0)
        door.capture_busy = frame is None  # the confirming look is the busy one
        return frame
    door.screen = screen
    door._reading = lambda frame: Reading(False, 'unknown dialog: synthetic', 'needs a human')
    reading, reason = door.human_obstruction()
    assert reason is None  # an unconfirmed frame raises nothing, as before the change
    assert door.capture_busy is False  # the reading returned was the first capture's, which was not busy
