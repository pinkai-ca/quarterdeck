"""The drill's synthetic crash catch waits on events: one attempt, its accept rendezvous, its submitted journal.

No window runs from the order's creation. Before the rendezvous only an event ends the wait; from it, the
program's release limit does. The clock here is the catch's own and advances only at its waits."""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import drill, shutdown
from quarterdeck.harness.synthetic_control import Rendezvous


MARKER = 'drill: the service dies mid-delivery'
BOX_DRAWING = 'obstructed: starting, the input box is not drawn yet, time'
START = datetime(2026, 1, 1, tzinfo=timezone.utc)  # the wall time that the catch's own clock begins at


@pytest.fixture
def catching(tmp_path, monkeypatch):
    clock = [0.0]
    runtime = tmp_path / 'runtime'
    exercise = drill.Drill(SimpleNamespace(runtime=runtime), Mock(), patience=30, settlement_clock=lambda: clock[0])
    order = exercise.store.new('order', 'ship', 'captain', MARKER + '\n$ qd post report --re {this} survived')
    state = SimpleNamespace(phase=None, confirmed=None, payload=None, same_launch=True, alive=True, lease=None, began=START,
                            pane=SimpleNamespace(pid=7, dead=False), earlier_proofs=[])
    captain = SimpleNamespace(name='captain', home=tmp_path / 'home', pane=lambda: state.pane)
    monkeypatch.setattr(drill, 'current_identity', lambda seat: dict(pane='%7', pid=7, launch='synthetic launch'))
    monkeypatch.setattr(drill.service, 'alive', lambda runtime: state.alive)
    monkeypatch.setattr(drill.disposable_lease, 'refusal', lambda ship: state.lease)
    monkeypatch.setattr(drill.post, 'now', lambda: START + timedelta(seconds=clock[0]))

    def journals(seat):
        if state.phase is None:
            return state.earlier_proofs, []
        return [*state.earlier_proofs, SimpleNamespace(data={'phase': state.phase, 'attempts': [state.attempt.path.name],
                                      'at': state.began.isoformat(),
                                      'payload': state.payload or drill.post.delivered_forms(order)[0]},
                                same_launch=lambda seat: state.same_launch,
                                confirmed=lambda seat: state.confirmed)], []
    monkeypatch.setattr(drill, 'journals', journals)

    def unexpected_sleep(seconds):
        pytest.fail('the catch used a clock sleep instead of its event wait')
    monkeypatch.setattr(drill.time, 'sleep', unexpected_sleep)

    class Events:
        def __init__(self):
            self.refreshes, self.waits, self.closed = [], [], 0
            self.at = {}  # clock reading -> what the fake service, program or lease does then

        def refresh(self, names, *, extra=()):
            self.refreshes.append((tuple(names), tuple(extra)))

        def wait(self, seconds):
            assert 0 < seconds <= drill.SETTLEMENT_FALLBACK
            self.waits.append(seconds)
            clock[0] += seconds
            for when in sorted(self.at):
                if when <= clock[0]:
                    self.at.pop(when)()
            return False

        def close(self):
            self.closed += 1
    events = Events()
    monkeypatch.setattr(drill.service_wait, 'Arrivals', lambda runtime: events)
    gate = Rendezvous(captain.home, 'accept', MARKER, 60)
    gate.__enter__()

    def open_attempt(pane='%7'):
        state.attempt = exercise.attempts.open(order, captain.name, pane, 7, 'synthetic launch')
        state.began = START + timedelta(seconds=clock[0])  # its journal begins with it

    def arrive(pid=7):
        gate.arrived.write_text(json.dumps(
            {'text': drill.post.delivered_forms(order)[0].strip(), 'pid': pid, 'phase': 'accept'}))

    def submit():
        state.phase = 'submitted'

    def pend():  # the door's own confirmation wait ends: submitted once, waiting for the record
        exercise.attempts.close(state.attempt, 'pending',
                                'submitted once; waiting for record confirmation')
    yield SimpleNamespace(exercise=exercise, order=order, captain=captain, gate=gate, events=events,
                          clock=clock, state=state, runtime=runtime, open_attempt=open_attempt,
                          arrive=arrive, submit=submit, pend=pend)
    gate.__exit__()


def catch(c):
    return c.exercise.catch_submitted(c.captain, c.order, c.gate)


@pytest.mark.parametrize('pending', [False, True])
def test_a_delivery_past_the_old_thirty_second_window_is_caught_held_and_unconfirmed(catching, pending):
    c = catching
    c.events.at = {35: c.open_attempt, 40: c.arrive, 46: c.submit}
    if pending:
        c.events.at[45] = c.pend
    attempt, detail = catch(c)
    assert attempt is not None, detail
    assert attempt.path.name == c.state.attempt.path.name
    assert attempt.result == ('pending' if pending else None)
    assert detail == ('attempt pending' if pending else 'attempt open')
    assert c.clock[0] == 46 and len(c.events.waits) == 46
    assert c.events.closed == 1
    assert c.events.refreshes[0] == (('captain',), (
        c.runtime / 'post/attempts', c.runtime / 'post/pending', c.runtime / 'post/pending/captain', c.gate.folder))


def test_no_clock_ends_the_wait_before_the_rendezvous(catching):
    c = catching
    c.events.at = {900: c.open_attempt, 905: c.arrive, 906: c.submit}  # far past any window from the order
    attempt, detail = catch(c)
    assert attempt is not None and detail == 'attempt open'
    assert c.clock[0] == 906


def withhold_on_drawing(c, *, before_paste=True):
    c.open_attempt()
    attempt = c.state.attempt
    c.state.earlier_proofs.append(SimpleNamespace(
        data={'phase': 'cancelled', 'paste_boundary': shutdown.BEFORE_PASTE if before_paste else None,
              'attempts': [attempt.path.name], 'payload': drill.post.delivered_forms(c.order)[0]},
        same_launch=lambda _: True))
    c.exercise.attempts.close(attempt, 'withheld', BOX_DRAWING)


def test_the_catch_waits_through_a_pre_paste_withhold_for_the_submitted_attempt(catching):
    c = catching
    c.events.at = {5: lambda: withhold_on_drawing(c), 8: c.open_attempt, 9: c.arrive, 10: c.submit}
    attempt, detail = catch(c)
    assert attempt is not None, detail
    assert attempt.path == c.state.attempt.path and detail == 'attempt open'
    assert c.clock[0] == 10


def test_a_withhold_without_pre_paste_evidence_is_not_ignored(catching):
    c = catching
    withhold_on_drawing(c, before_paste=False)
    attempt, detail = catch(c)
    assert attempt is None and detail == f'its attempt closed withheld: {BOX_DRAWING}'
    assert c.clock[0] == 0


@pytest.mark.parametrize('event, expected', [
    ('service', "the drill's service ended"),
    ('pane dead', "the seat's pane ended"),
    ('pane gone', "the seat's pane ended"),
    ('lease', "the throwaway's lifetime ended: synthetic lease reason"),
])
@pytest.mark.parametrize('opened, reason', [(False, 'no attempt opened'),
                                            (True, 'attempt open; accept rendezvous not reached')])
def test_before_the_rendezvous_only_an_event_ends_a_stuck_catch(catching, event, expected, opened, reason):
    c = catching

    def end():
        if event == 'service':
            c.state.alive = False
        elif event == 'pane dead':
            c.state.pane = SimpleNamespace(pid=7, dead=True)
        elif event == 'pane gone':
            c.state.pane = None
        else:
            c.state.lease = 'synthetic lease reason'
    c.events.at = {5: end}
    if opened:
        c.open_attempt()
    attempt, detail = catch(c)
    assert attempt is None and detail == f'{expected}: {reason}'
    assert c.clock[0] == 5 and c.events.closed == 1


def test_from_its_arrival_the_rendezvous_release_limit_bounds_the_catch(catching):
    c = catching
    c.events.at = {100: c.open_attempt, 170: c.arrive, 229: c.submit}
    attempt, detail = catch(c)
    assert attempt is not None and detail == 'attempt open'
    assert c.clock[0] == 229


def test_a_held_submission_that_never_journals_ends_at_the_release_limit(catching):
    c = catching
    c.events.at = {100: c.open_attempt, 170: c.arrive}
    attempt, detail = catch(c)
    assert attempt is None
    assert detail == 'the accept rendezvous release limit of 60s passed: no journal names its attempt'
    assert c.clock[0] == 230


@pytest.mark.parametrize('failure, expected', [
    ('blind', 'its attempt closed blind: synthetic paste unconfirmed'),
    ('second', '2 attempts opened'),
    ('foreign attempt', 'its attempt belongs to another pane, process or launch'),
    ('other pid', 'the accept rendezvous was reached by another input or process'),
    ('confirmed', 'the record confirmed it before the catch'),
    ('payload', 'its journal holds another payload'),
])
def test_a_transport_that_ends_otherwise_fails_at_once(catching, failure, expected):
    c = catching
    c.open_attempt(pane='%other' if failure == 'foreign attempt' else '%7')
    c.arrive(pid=8 if failure == 'other pid' else 7)
    c.submit()
    if failure == 'blind':
        c.exercise.attempts.close(c.state.attempt, 'blind', 'synthetic paste unconfirmed')
    elif failure == 'second':
        c.open_attempt()
    elif failure == 'confirmed':
        c.state.confirmed = 'delivered'
    elif failure == 'payload':
        c.state.payload = 'another payload\n'
    attempt, detail = catch(c)
    assert attempt is None and detail == expected
    assert c.clock[0] == 0 and not c.events.waits and c.events.closed == 1


def test_a_journal_of_another_launch_is_never_caught(catching):
    c = catching
    c.open_attempt()
    c.arrive()
    c.submit()
    c.state.same_launch = False
    attempt, detail = catch(c)
    assert attempt is None
    assert detail == 'the accept rendezvous release limit of 60s passed: journal submitted of another launch'
    assert c.clock[0] == 60


@pytest.mark.parametrize('late', ['arrival', 'submission'])
@pytest.mark.parametrize('arrival, caught', [(539, True), (541, False)])
def test_the_whole_hold_stays_within_the_looks_rule_when_typing_or_arrival_is_late(catching, late, arrival, caught):
    """The journal began at 0. The hold ends 60 s after the arrival; the look's rule is 600 s from the journal."""
    c = catching
    c.open_attempt()
    if late == 'arrival':
        c.submit()
        c.events.at = {arrival: c.arrive}
    else:
        c.events.at = {arrival: lambda: (c.arrive(), c.submit())}
    attempt, detail = catch(c)
    assert c.clock[0] == arrival
    if caught:
        assert attempt is not None and detail == 'attempt open'
    else:
        assert attempt is None and detail == "the hold could end 601s after its journal began, past the look's 600s rule"


def test_the_catch_wakes_on_the_arrival_itself(tmp_path):
    """The real subscription: the program's arrival in the rendezvous folder wakes the catch's wait."""
    from quarterdeck import service_wait
    gate = Rendezvous(tmp_path / 'home', 'accept', MARKER, 60)
    with gate:
        notifications = service_wait.Arrivals(tmp_path / 'runtime')
        try:
            notifications.refresh(('captain',), extra=(gate.folder,))
            if notifications.fd is None:
                pytest.skip('notifications unavailable here; the catch keeps its one-second fallback')
            assert notifications.wait(0) is False
            gate.arrived.write_text(json.dumps({'text': MARKER, 'pid': 7, 'phase': 'accept'}))
            assert notifications.wait(60) is True  # returns at the event; the bound is only for a broken watch
        finally:
            notifications.close()
