"""The follow viewer's liveness reading: slowness is a hold, and only proven loss or a changed owner ends it."""

from io import StringIO
import os
from types import SimpleNamespace

import pytest

from quarterdeck import follow
from quarterdeck.follow import ENDED, HELD, REFUSED, RUNNING, Presence
from quarterdeck.ship import ShipError
from quarterdeck.tmux import PrivateTmuxError, TmuxError, TmuxFormatError, TmuxNoServer, TmuxUnanswered

OWNER = '/ships/this'


class Server:
    """A fake server: listed titles with their QD_SHIP, or a failure raised by either read."""

    def __init__(self, sessions=None, *, listing=None, environment=None):
        self.sessions, self.listing, self.environment = sessions, listing, environment
        self.reads = []

    def session_details(self, titles, *, owner=None):
        self.reads.append(('list-sessions', owner))
        if self.listing is not None:
            raise self.listing
        if self.sessions is None:
            return None
        return {title: object() for title in self.sessions if title in titles}

    def session_environment(self, title, name, *, strict=False):
        self.reads.append(('show-environment', title, name, strict))
        if self.environment is not None:
            raise self.environment
        return self.sessions[title]


UNANSWERED = TmuxUnanswered('tmux list-sessions: private server did not answer within 5 s (stopped or hung); retained')
BUSY = PrivateTmuxError('private namespace busy; ownership uncertain, retained')


@pytest.mark.parametrize('server, expected', [
    (Server({'Crew': OWNER, 'Office': OWNER}), Presence(RUNNING)),
    (Server({'Crew': OWNER, 'Office': '/ships/other'}), Presence(RUNNING)),
    (Server(None), Presence(ENDED, "the ship's tmux server is gone")),
    (Server({}), Presence(ENDED, 'no selected session is running')),
    (Server({'Elsewhere': OWNER}), Presence(ENDED, 'no selected session is running')),
    (Server({'Crew': '/ships/other', 'Office': None}),
     Presence(REFUSED, 'session Crew, Office runs for another ship, not this one')),
    (Server(listing=UNANSWERED), Presence(HELD, str(UNANSWERED))),
    (Server(listing=BUSY), Presence(HELD, str(BUSY))),
    (Server({'Crew': OWNER}, environment=UNANSWERED), Presence(HELD, str(UNANSWERED))),
    (Server({'Crew': OWNER}, environment=BUSY), Presence(HELD, str(BUSY))),
    (Server(listing=TmuxError('tmux list-sessions: unfamiliar')), Presence(HELD, 'tmux list-sessions: unfamiliar')),
    (Server(listing=TmuxFormatError('tmux printed a session line not in qd\'s session format: x')),
     Presence(HELD, 'tmux printed a session line not in qd\'s session format: x')),
    (Server({'Crew': OWNER}, environment=TmuxError("tmux show-environment: can't find session: Crew")),
     Presence(HELD, "tmux show-environment: can't find session: Crew")),
    (Server(listing=OSError(12, 'Cannot allocate memory')), Presence(HELD, '[Errno 12] Cannot allocate memory')),
    (Server(listing=TmuxNoServer('tmux list-sessions: no server running')),
     Presence(ENDED, "the ship's tmux server is gone")),
], ids=['owned', 'one-owned', 'server-gone', 'no-session', 'unselected', 'changed-owner', 'unanswered-listing',
        'busy-listing', 'unanswered-owner', 'busy-owner', 'listing-error', 'format-error', 'owner-read-error',
        'spawn-error', 'no-server-raised'])
def test_a_reading_is_running_held_ended_or_refused(server, expected):
    assert follow.presence(server, {'Crew', 'Office'}, OWNER) == expected
    assert all(read[0] in ('list-sessions', 'show-environment') for read in server.reads), 'reads only'
    assert all(read[-1] is True for read in server.reads if read[0] == 'show-environment'), 'strict owner reads'


class Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def liveness(readings, clock, budget=60.0):
    readings = iter(readings)
    watch = follow.Liveness(lambda: next(readings), interval=1.0, budget=budget, cap=15.0, clock=clock)
    watch.close()  # driven by step() alone
    return watch


def test_a_hold_outlasts_the_budget_on_a_bounded_backoff_and_a_confirmation_restarts_it():
    clock = Clock()
    held = Presence(HELD, 'busy')
    watch = liveness([held] * 8 + [Presence(RUNNING), held, Presence(ENDED, 'gone')], clock)
    assert watch.current == Presence(RUNNING)
    clock.now += 59.9
    assert (watch.step(), watch.wait) == (held, 1.0)
    waits = []
    for _ in range(7):
        clock.now += watch.wait
        reading = watch.step()
        assert reading.state == HELD and 'busy' in reading.reason
        waits.append(watch.wait)
    assert waits == [2.0, 4.0, 8.0, 15.0, 15.0, 15.0, 15.0]
    assert watch.current.reason == 'ship unconfirmed for 120 s, next check in 15 s (busy)'
    assert (watch.step(), watch.wait) == (Presence(RUNNING), 1.0)
    clock.now += 1
    assert (watch.step(), watch.wait) == (held, 1.0), 'a new hold starts its budget again'
    assert watch.step() == Presence(ENDED, 'gone')


@pytest.mark.parametrize('final', [Presence(ENDED, 'gone'), Presence(REFUSED, 'foreign')])
def test_proven_loss_and_a_changed_owner_end_even_a_long_hold(final):
    clock = Clock()
    watch = liveness([Presence(HELD, 'busy'), final], clock)
    clock.now += 600
    assert watch.step().state == HELD
    assert watch.step() == final


def test_the_check_thread_stops_at_an_end_and_never_blocks_its_close():
    readings = iter([Presence(HELD, 'slow'), Presence(ENDED, 'gone')])
    watch = follow.Liveness(lambda: next(readings), interval=0.01)
    watch.thread.join(timeout=5)
    assert not watch.thread.is_alive() and watch.current == Presence(ENDED, 'gone')
    watch.close()


def test_confirmation_retries_only_an_uncertain_reading_within_its_budget():
    clock = Clock()
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        clock.now += seconds

    readings = iter([Presence(HELD, 'slow'), Presence(HELD, 'slow'), Presence(RUNNING)])
    assert follow.confirm(lambda: next(readings), budget=10, interval=1, clock=clock, sleep=sleep) == Presence(RUNNING)
    assert slept == [1, 1]
    assert follow.confirm(lambda: Presence(ENDED, 'gone'), clock=clock, sleep=sleep) == Presence(ENDED, 'gone')
    assert slept == [1, 1]
    assert follow.confirm(lambda: Presence(HELD, 'slow'), budget=3, interval=1, clock=clock, sleep=sleep) == Presence(
        REFUSED, 'ship unconfirmed for 3 s (slow)')
    assert slept == [1, 1, 1, 1, 1]


class Intent:
    def __init__(self):
        self.updates = []

    def update(self, targets):
        self.updates.append(dict(targets))


def sized_viewer(drydock, fit=True):
    from quarterdeck import ship as shipmod
    ship = shipmod.load(drydock)
    chosen = follow.sessions(ship, ['crew'])
    viewer = follow.Viewer(ship, None, chosen, Intent(), fit=fit)
    viewer.room.target = [{}]
    return viewer


def test_geometry_is_left_alone_while_the_ship_is_unconfirmed(drydock):
    viewer = sized_viewer(drydock)
    (name,) = viewer.room.columns[0]
    launch = ('%1', 10, 'stamp')
    observed = {name: follow.Observation(viewer.specs[name], launch=launch)}
    viewer.hold('private namespace busy', 1.0)
    viewer._size(1.0, [40], 20, observed)
    assert viewer.intent.updates == [] and viewer.geometry_due == float('-inf')
    viewer.hold(None, 3.5)
    assert (viewer.holds, viewer.unconfirmed, viewer.held) == (1, 2.5, None)
    viewer._size(3.5, [40], 20, observed)
    assert viewer.intent.updates == [{name: (launch, 40, 19)}]


def test_an_unread_seat_keeps_its_asked_size_and_an_absent_one_leaves(drydock):
    viewer = sized_viewer(drydock)
    (name,) = viewer.room.columns[0]
    spec = viewer.specs[name]
    launch = ('%1', 10, 'stamp')
    viewer._size(0.0, [40], 20, {name: follow.Observation(spec, launch=launch)})
    viewer._size(1.0, [40], 20, {name: follow.Observation(spec, uncertain=True)})
    viewer._size(2.0, [40], 20, {name: follow.Observation(spec, False)})
    viewer._size(3.0, [40], 20, {name: follow.Observation(spec, uncertain=True)})
    assert viewer.intent.updates == [{name: (launch, 40, 19)}, {name: (launch, 40, 19)}, {}, {}]


def test_a_failed_record_reading_is_uncertain_not_absent(drydock, monkeypatch):
    from quarterdeck import ship as shipmod
    ship = shipmod.load(drydock)
    spec = next(iter(ship.seats.values()))

    def unread(*_):
        raise UNANSWERED

    monkeypatch.setattr(follow, 'read_seat', unread)
    assert follow.observe(ship, [spec], None) == {spec.name: follow.Observation(spec, uncertain=True)}


def run_viewer(monkeypatch, readings, keys):
    """Drive Viewer.run with liveness readings, one per frame, and keyboard reads, one per frame."""
    now = [10.0]
    readings, keys = iter(readings), iter(keys)
    watch = SimpleNamespace(current=Presence(RUNNING), close=lambda: None)
    viewer = SimpleNamespace(ship=None, specs={}, room=SimpleNamespace(activity={}), checker=None,
                             paint=lambda *_, notice: ('terminal',), held=None, holds=0, unconfirmed=0.0, held_since=None,
                             ended=None, presence=None)
    viewer.hold = lambda reason, at: follow.Viewer.hold(viewer, reason, at)

    def clock():
        return now[0]

    def wait(descriptors, *_):
        now[0] += 1.0
        watch.current = next(readings, watch.current)
        return descriptors, [], []

    monkeypatch.setattr(follow, 'Arrivals', lambda *_: SimpleNamespace(fd=None, notice=None, recipients=lambda: [],
                                                                       close=lambda: None))
    monkeypatch.setattr(follow, 'Records', lambda *_: SimpleNamespace(current=({}, 0.0), close=lambda: None))
    monkeypatch.setattr(follow, 'Liveness', lambda *_: watch)
    monkeypatch.setattr(follow.os, 'get_terminal_size', lambda _: os.terminal_size((80, 24)))
    monkeypatch.setattr(follow.os, 'read', lambda *_: next(keys))
    monkeypatch.setattr(follow.select, 'select', wait)
    terminal = StringIO()
    terminal.fileno = lambda: 9
    return viewer, lambda: follow.Viewer.run(viewer, 7, terminal, None, clock=clock)


def test_the_view_holds_through_uncertainty_and_reports_it(monkeypatch):
    held = Presence(HELD, 'busy')
    viewer, run = run_viewer(monkeypatch, [held, held, Presence(RUNNING), held], [b'x'] * 4 + [b'q'])
    run()
    assert viewer.ended is None
    assert (viewer.holds, viewer.unconfirmed, viewer.held) == (2, 3.0, None)


@pytest.mark.parametrize('reason', ["the ship's tmux server is gone", 'no selected session is running'])
def test_proven_loss_ends_the_view_with_its_reason(monkeypatch, reason):
    viewer, run = run_viewer(monkeypatch, [Presence(ENDED, reason)], [b'x', b'x'])
    run()
    assert viewer.ended == reason


def test_a_changed_owner_refuses_with_its_reason(monkeypatch):
    viewer, run = run_viewer(monkeypatch, [Presence(REFUSED, 'session Crew runs for another ship, not this one')],
                             [b'x', b'x'])
    with pytest.raises(ShipError, match='follow view: session Crew runs for another ship, not this one'):
        run()


def test_a_closed_terminal_ends_the_view_and_says_so(monkeypatch):
    viewer, run = run_viewer(monkeypatch, [], [b''])
    run()
    assert viewer.ended == 'the terminal closed'


@pytest.mark.parametrize('key', [b'q', b'\x03'])
def test_the_viewers_own_word_needs_no_reason(monkeypatch, key):
    viewer, run = run_viewer(monkeypatch, [Presence(HELD, 'busy')], [key])
    run()
    assert viewer.ended is None


def test_a_view_held_past_the_budget_stays_open_publishes_nothing_and_recovers(drydock, monkeypatch):
    """The whole loop on a real Viewer and Liveness, on a clock: a hold of 100 s, then a confirmed return."""
    viewer = sized_viewer(drydock)
    (name,) = viewer.room.columns[0]
    launch = ('%1', 10, 'stamp')
    observed = {name: follow.Observation(viewer.specs[name], launch=launch)}
    clock = Clock(1000.0)
    returns = 1100.0
    watch = follow.Liveness(lambda: Presence(RUNNING) if clock.now >= returns else Presence(HELD, 'busy'),
                            interval=1.0, budget=60.0, cap=15.0, clock=clock)
    watch.close()
    readings, published, alive = [], [], []
    viewer.paint = lambda now, size, seen, *, notice: viewer._size(now, [40], 20, seen) or ('terminal',)

    def wait(descriptors, *_):
        clock.now += 0.5
        if clock.now >= next_check[0]:
            readings.append(watch.step())
            next_check[0] = clock.now + watch.wait
        published.append((clock.now, len(viewer.intent.updates)))
        alive.append(clock.now)
        return (descriptors if clock.now >= returns + 20 else []), [], []

    next_check = [clock.now + 1.0]
    viewer.intent.updates.clear()
    monkeypatch.setattr(follow, 'Arrivals', lambda *_: SimpleNamespace(fd=None, notice=None, recipients=lambda: [],
                                                                       close=lambda: None))
    monkeypatch.setattr(follow, 'Records', lambda *_: SimpleNamespace(current=(observed, 1.0), close=lambda: None))
    monkeypatch.setattr(follow, 'Liveness', lambda *_: watch)
    monkeypatch.setattr(follow.os, 'get_terminal_size', lambda _: os.terminal_size((80, 24)))
    monkeypatch.setattr(follow.os, 'read', lambda *_: b'q')
    monkeypatch.setattr(follow.select, 'select', wait)
    terminal = StringIO()
    terminal.fileno = lambda: 9
    follow.Viewer.run(viewer, 7, terminal, None, clock=clock)

    assert viewer.ended is None, 'a hold, however long, never ends the view'
    expired = [r for r in readings if r.state == HELD and r.reason.startswith('ship unconfirmed for')]
    assert expired and all(r.state in (HELD, RUNNING) for r in readings)
    assert readings[-1] == Presence(RUNNING)
    assert viewer.intent.updates[0] == {name: (launch, 40, 19)}
    before = {count for at, count in published if at == 1001.0}
    held = {count for at, count in published if 1001.0 <= at < returns}
    assert len(before) == 1 and held == before, 'nothing is published while held, past 60 s included'
    assert published[-1][1] > held.pop(), 'publication resumes once a reading confirms the ship'
    assert viewer.intent.updates[-1] == {name: (launch, 40, 19)}
    assert viewer.holds == 1 and viewer.unconfirmed == pytest.approx(returns - 1001.0, abs=16)
    assert viewer.held is None
