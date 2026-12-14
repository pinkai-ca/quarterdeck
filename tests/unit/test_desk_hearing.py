"""Generated stand-ins for the recovery of a desk that cannot hear. Nothing is launched, typed or ended."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import desk_hearing as dh, end_proof, idle, person_quiet, post, request_queue
from quarterdeck.harness.types import State
from quarterdeck.seat import TransitionBusy, process_start
from quarterdeck.ship import ShipError

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
DEST = dict(pool='fake', harness='claude')  # what record_destination writes beside the mode
REAL_CHOSEN = dh.chosen_handoff  # before any fixture stands in for it
GEN_A, GEN_B = 'a' * 32, 'b' * 32
L1 = dict(pane='%7', pid=101, at='2026-12-14T08:00:00+00:00', harness='claude')
L2 = dict(pane='%8', pid=102, at='2026-12-14T09:30:00+00:00', harness='claude')


def minutes(n, seconds=0):
    return T0 + timedelta(minutes=n, seconds=seconds)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A desk, a systems seat and a worker, with every reading the route takes as a stand-in."""
    runtime = tmp_path / 'runtime'
    w = SimpleNamespace(watch=post.WatchReading(False, GEN_A), launch=dict(L1), quiet_at=T0, admissions=[],
                        inside=False, waiting=[], relaunch=None, reading=None, handoff=None, launched=[],
                        record='conv-1.jsonl', proof_origin=None, joined=True, alive=True, carried='launch',
                        stop_changes=None, stopped=[], rows=True, skip_check=False, complete=True, unjoin=False,
                        intent=None, destination=None, argv=None)

    def seat_of(name, role, human):
        trusted = runtime / 'trusted' / name
        trusted.mkdir(parents=True, exist_ok=True)

        def launched():
            if name != 'desk':
                return SimpleNamespace(pane='%1', pid=os.getpid(), at='x', harness='claude',
                                       start=process_start(os.getpid()))
            key = w.launch
            return SimpleNamespace(pane=key['pane'], pid=key['pid'], at=key['at'], harness=key['harness'],
                                   resume=w.launched[-1] if w.launched else 'conv-1', start='1', argv=w.argv)

        def newest(store, attempts):
            if isinstance(w.handoff, Exception):
                raise w.handoff
            return SimpleNamespace(id=w.handoff) if w.handoff else None

        def pane():
            key = w.launch
            return SimpleNamespace(id=key['pane'], pid=key['pid'], dead=not w.alive)

        return SimpleNamespace(name=name, trusted=trusted, ship=ship, spec=SimpleNamespace(role=role),
                               folder=runtime / 'seats' / name,
                               session=SimpleNamespace(human=human), launched=launched, pane=pane,
                               record=lambda: Path(w.record),
                               join=lambda: SimpleNamespace(record=Path(w.record) if w.joined else None),
                               harness=SimpleNamespace(state=lambda record: w.reading[0]),
                               newest_handoff=newest)

    ship = SimpleNamespace(runtime=runtime)
    seats = {'desk': seat_of('desk', 'desk', True), 'spock': seat_of('spock', 'systems', False),
             'worker': seat_of('worker', 'worker', False)}
    ship.seats = {name: SimpleNamespace(name=name, role=seat.spec.role) for name, seat in seats.items()}

    @contextmanager
    def admission(runtime_, name, wait=None):
        w.admissions.append(name)
        w.inside = True
        try:
            yield
        finally:
            w.inside = False

    def watch_reading(runtime_, name):
        assert w.inside, 'the watch is read under the desk\'s post admission'
        return w.watch

    monkeypatch.setattr(post, 'admission', admission)
    monkeypatch.setattr(post, 'watch_reading', watch_reading)
    monkeypatch.setattr(dh, 'launch_key', lambda seat: dict(w.launch) if seat.name == 'desk' else None)
    monkeypatch.setattr(person_quiet, 'read', lambda seat, now: dict(
        version=1, launch=dict(w.launch), at=w.quiet_at.isoformat() if w.quiet_at else None,
        reason=None if w.quiet_at else 'record unreadable'))
    monkeypatch.setattr(idle, 'reading', lambda seat, **kw: w.reading)

    def relaunch(service, seat, resume, *, reading=None, **kw):
        assert dh.episode(seat)['phase'] == dh.ACTING, 'the episode is recorded before anything ends'
        if isinstance(w.relaunch, BaseException) and not isinstance(w.relaunch, ShipError):
            raise w.relaunch
        if isinstance(w.relaunch, (TransitionBusy,)):
            raise w.relaunch
        if w.relaunch == 'refuse':  # a hold the relaunch meets before its stop, as recovery.held is
            service.request_wait = ('recovery', 'a recovery holds it')
            return None
        if w.stop_changes is not None:
            w.stop_changes(w)  # something changes after the action's first check, before the stop
        # What the act records before retiring anything: the stand-in's own choice, or the test's.
        w.intent = (w.destination if w.destination is not None
                    else dict(resume=resume, target=dict(id='conv-1') if resume else None,
                              destination=dict(pool='fake', harness='claude')))
        if not w.skip_check:
            end_proof._LAST.get()(seat, 'restart' if resume else 'fresh')  # the stop boundary: nothing ended yet
        w.stopped.append(resume)
        if isinstance(w.relaunch, ShipError):
            raise w.relaunch  # after the stop: the old program may have ended
        w.launch = dict(L2, pid=102 + len(w.launched), at=f'2026-12-14T09:3{len(w.launched)}:00+00:00')
        w.launched.append('conv-1' if resume else None)
        if w.rows:
            append_row(seat, w.launch['at'])
        if w.relaunch == 'same-launch':
            w.launch = dict(L1)
        if w.relaunch == 'wrong-conversation':
            w.launched[-1] = 'conv-9'
        if not resume:
            w.record = 'conv-2.jsonl'
            carried = (dh.INLINE_HANDOFF + f'qd > order from desk · {post.short_of(w.handoff)} · Handoff\nbody\n'
                       if isinstance(w.handoff, str) else '')
            w.argv = ['claude', opening(carried)]
        if w.unjoin:
            w.joined = False
        return 'restarted' if resume else 'started fresh'

    from quarterdeck import service as servicemod
    monkeypatch.setattr(servicemod.Service, '_relaunch', staticmethod(relaunch))
    monkeypatch.setattr(dh, '_now', lambda: w.now)
    from quarterdeck import seat as seatmod
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: w.alive)

    class Attempts:
        def __init__(self, runtime):
            pass

        def all(self):
            if w.carried is None or not w.launched:
                return []
            return [SimpleNamespace(message=w.handoff, seat='desk', launched_at=w.launch['at'], result=w.carried)]

    monkeypatch.setattr(post, 'Attempts', Attempts)
    w.now = minutes(30)
    w.seats, w.ship = seats, ship
    w.desk = seats['desk']
    w.service = SimpleNamespace(store=SimpleNamespace(inventory_complete=lambda: w.complete), request_wait=None,
                                seat=lambda name: seats[name],
                                attempts=SimpleNamespace(undelivered=lambda store, name: list(w.waiting),
                                                         inventory_complete=lambda: w.complete))
    from quarterdeck import relaunch_intent

    def read_intent(runtime_, name, seats_):
        if w.intent is None:
            raise ShipError('no intent')
        return dict(w.intent)

    monkeypatch.setattr(relaunch_intent, 'read', read_intent)

    def chosen(service, seat):
        if isinstance(w.handoff, Exception):
            raise dh.Unproved('the handoff it would carry cannot be read')
        return w.handoff

    monkeypatch.setattr(dh, 'chosen_handoff', chosen)
    w.waiting = [SimpleNamespace(at=minutes(0))]
    w.reading = (idle_state(), idle.Hold('tools-unknown', idle.REASONS['tools-unknown']))
    return w


def opening(handoff_part='', subject='Subject'):
    """An opening as carriage_plan.build writes it: header, the handoff part, then the index account."""
    return ('qd > briefed as desk, desk · 1 orders open\n' + handoff_part
            + 'qd > open threads: 1; carry_bytes=100000 (policy bound)\n'
            + json.dumps(dict(id='ord-1', subject=subject)) + '\n')


def append_row(seat, at):
    from quarterdeck import trusted_files
    with open(seat.trusted / trusted_files.LAUNCHES, 'a') as stream:
        stream.write(json.dumps(dict(at=at)) + '\n')


def idle_state(**changes):
    turn = SimpleNamespace(timed=True, started=minutes(1), ended=minutes(2))
    values = dict(turn_open=False, queued=(), pending_tools=None, last_input_at=minutes(1, 30), completed_turns=(turn,))
    values.update(changes)
    return State(**values)


def meta(world, step=dh.RESTART, episode='e1', caller='spock'):
    seat = world.seats.get(caller) or world.seats['spock']
    origin = request_queue.launch_binding(seat)
    return dict(caller=caller, caller_origin=origin, target='desk', step=step, episode=episode,
                target_launch=dict(world.launch), caller_proof=dict(pane=origin['pid'], pane_start=origin['start']))


def observe_at(world, when):
    dh.observe(world.desk, now=when)


# --- the watch's absence ---------------------------------------------------------------------------------------------

def test_absence_keeps_its_first_sight_across_readings(world):
    observe_at(world, minutes(0))
    observe_at(world, minutes(5))  # the same generation: no registration came between
    data = json.loads(dh.absence_path(world.desk).read_text())
    assert data['since'] == minutes(0).isoformat() and data['generation'] == GEN_A and data['launch'] == L1
    assert 'desk' in world.admissions


def test_a_new_generation_or_launch_starts_the_absence_again(world):
    observe_at(world, minutes(0))
    world.watch = post.WatchReading(False, GEN_B)
    observe_at(world, minutes(4))
    assert json.loads(dh.absence_path(world.desk).read_text())['since'] == minutes(4).isoformat()
    world.launch = dict(L2)
    observe_at(world, minutes(6))
    assert json.loads(dh.absence_path(world.desk).read_text())['since'] == minutes(6).isoformat()


@pytest.mark.parametrize('reading', [post.WatchReading(None, GEN_A, 'unknown'), post.WatchReading(False, None),
                                     post.WatchReading(False, 'nothex')])
def test_unknown_watch_neither_starts_nor_ends_an_absence(world, reading):
    observe_at(world, minutes(0))
    world.watch = reading
    observe_at(world, minutes(20))
    assert json.loads(dh.absence_path(world.desk).read_text())['since'] == minutes(0).isoformat()
    with pytest.raises(dh.Unproved, match='unknown'):
        dh.absent_since(world.desk)


def test_armed_watch_ends_absence_and_episode(world):
    observe_at(world, minutes(0))
    dh._save(world.desk, dict(format=1, episode='e1', step=dh.RESTART, phase=dh.PROVED, launch=L1, result_launch=L1))
    world.watch = post.WatchReading(True, GEN_A)
    observe_at(world, minutes(3))
    assert not dh.absence_path(world.desk).exists()
    assert dh.episode(world.desk)['phase'] == 'ended'


def test_only_the_desk_is_observed(world):
    dh.observe(world.seats['worker'], now=minutes(0))
    assert not dh.absence_path(world.seats['worker']).exists() and world.admissions == []


# --- the three conditions --------------------------------------------------------------------------------------------

@pytest.mark.parametrize('now, ok', [(minutes(9, 59), False), (minutes(10), True)])
def test_absence_boundary_survives_a_restart_of_the_service(world, now, ok):
    observe_at(world, minutes(0))
    world.quiet_at = minutes(-30)
    world.waiting = [SimpleNamespace(at=minutes(-30))]
    # A new service reads the same file: nothing in memory carries the first sight.
    if ok:
        assert dh.conditions(world.service, world.desk, now=now)['absent'] == minutes(0).isoformat()
    else:
        with pytest.raises(dh.Unproved, match='absent ten minutes'):
            dh.conditions(world.service, world.desk, now=now)


@pytest.mark.parametrize('posted, ok', [(minutes(20, 1), False), (minutes(20), True)])
def test_waiting_boundary_by_posted_time(world, posted, ok):
    observe_at(world, minutes(0))
    world.waiting = [SimpleNamespace(at=minutes(25)), SimpleNamespace(at=posted)]
    if ok:
        dh.conditions(world.service, world.desk, now=minutes(30))
    else:
        with pytest.raises(dh.Unproved, match='waited ten minutes'):
            dh.conditions(world.service, world.desk, now=minutes(30))


@pytest.mark.parametrize('quiet, ok', [(minutes(10, 1), False), (minutes(10), True)])
def test_quiet_boundary(world, quiet, ok):
    observe_at(world, minutes(0))
    world.quiet_at = quiet
    if ok:
        dh.conditions(world.service, world.desk, now=minutes(30))
    else:
        with pytest.raises(dh.Unproved, match='quiet twenty minutes'):
            dh.conditions(world.service, world.desk, now=minutes(30))


@pytest.mark.parametrize('change, words', [
    (lambda w: setattr(w, 'quiet_at', None), 'quiet time is unknown'),
    (lambda w: setattr(w, 'waiting', []), 'no message waits'),
    (lambda w: setattr(w, 'waiting', [SimpleNamespace(at=datetime(2026, 12, 14, 9, 0))]), 'no readable posted time'),
    (lambda w: setattr(w, 'watch', post.WatchReading(True, GEN_A)), 'watch is armed'),
    (lambda w: setattr(w, 'watch', post.WatchReading(False, GEN_B)), 'not of its current launch and watch'),
    (lambda w: dh.absence_path(w.desk).write_text('{'), 'cannot be read'),
])
def test_unknown_or_unreadable_never_qualifies(world, change, words):
    observe_at(world, minutes(0))
    change(world)
    with pytest.raises(dh.Unproved, match=words):
        dh.conditions(world.service, world.desk, now=minutes(30))


def test_a_single_reading_is_never_ten_minutes(world):
    with pytest.raises(dh.Unproved, match='no absence'):
        dh.conditions(world.service, world.desk, now=minutes(30))  # the mail is old, but no absence was observed
    observe_at(world, minutes(30))
    with pytest.raises(dh.Unproved, match='absent ten minutes'):
        dh.conditions(world.service, world.desk, now=minutes(30))


# --- the idle reading ------------------------------------------------------------------------------------------------

def test_unknown_tools_alone_is_admitted(world):
    assert dh.admitted(world.desk, (idle_state(), idle.Hold('tools-unknown', 'tool state unknown'))) is None
    assert dh.admitted(world.desk, (idle_state(pending_tools=()), None)) is None


@pytest.mark.parametrize('state, hold, words', [
    (idle_state(active_tools=(SimpleNamespace(name='Bash'),)), 'tools-unknown', 'known work is active'),
    (idle_state(open_tool='Bash'), 'tools-unknown', 'known work is active'),
    (idle_state(queue_error='unknown queue operation'), 'tools-unknown', 'queue unknown'),
    (idle_state(queued=None), 'tools-unknown', 'not proved empty'),
    (idle_state(queued=('x',)), 'tools-unknown', 'not proved empty'),
    (idle_state(completed_turns=()), 'tools-unknown', idle.REASONS['completion']),
    (idle_state(turn_open=None), 'tools-unknown', idle.REASONS['turn-unknown']),
    (idle_state(pending_tools=('Bash',)), 'tools-pending', 'tools pending'),
    (idle_state(), 'turn-open', 'held as given'),
])
def test_every_other_requirement_is_read_again(world, state, hold, words):
    reason = 'held as given' if hold == 'turn-open' else ('tools pending: x' if hold == 'tools-pending' else 'x')
    assert words in dh.admitted(world.desk, (state, idle.Hold(hold, reason)))


# --- the caller ------------------------------------------------------------------------------------------------------

def test_the_systems_seat_on_its_launch_is_the_caller(world):
    assert dh.caller_proved(world.service, world.ship, meta(world)) is None


@pytest.mark.parametrize('change, words', [
    (lambda m: m.update(caller='worker'), 'only a systems seat'),
    (lambda m: m.update(caller='spock@other'), 'only a systems seat'),
    (lambda m: m.update(caller='nobody'), 'only a systems seat'),
    (lambda m: m.update(caller_origin={**m['caller_origin'], 'pid': 1}), 'not proved'),
    (lambda m: m.update(caller_proof=None), 'not proved'),
    (lambda m: m.update(caller_proof={**m['caller_proof'], 'pane_start': 'other'}), 'not proved'),
])
def test_any_other_caller_is_refused(world, change, words):
    data = meta(world)
    change(data)
    assert words in dh.caller_proved(world.service, world.ship, data)


def test_enqueue_makes_the_caller_proof_into_metadata_alone(tmp_path):
    origin = dict(pane='%1', pid=os.getpid(), at='x', harness='claude', start=process_start(os.getpid()))
    path = request_queue.enqueue(tmp_path, 'recover', dict(seat='desk', target='desk', caller='spock',
                                                           caller_origin=origin, step='restart', episode='e1'))
    body = json.loads(path.read_text())
    assert body == dict(kind='recover', seat='desk')
    stored = request_queue.metadata(path)
    assert stored['caller_proof']['pane'] == os.getpid() and stored['step'] == 'restart'


def test_enqueue_refuses_a_caller_it_cannot_prove(tmp_path):
    with pytest.raises(ShipError, match='does not descend'):
        request_queue.enqueue(tmp_path, 'recover', dict(seat='desk', caller='spock', step='restart', episode='e1',
                                                        caller_origin=dict(pid=1, start='1')))


# --- the episode and its steps ---------------------------------------------------------------------------------------

def ready(world):
    observe_at(world, minutes(0))
    world.quiet_at = minutes(-30)
    world.waiting = [SimpleNamespace(at=minutes(-30))]


def test_restart_then_fresh_each_read_back(world):
    ready(world)
    assert dh.select(world.desk)['step'] == dh.RESTART
    answer = dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert 'restarted, keeping its conversation' in answer
    data = dh.episode(world.desk)
    assert data['phase'] == dh.PROVED and data['result_launch'] == world.launch and data['reason'] == 'desk cannot hear'
    bound = dh.select(world.desk)
    assert bound == dict(step=dh.FRESH, episode='e1')
    # The three conditions again, on the new launch, with no carry-over from the old one.
    with pytest.raises(dh.Unproved, match='not of its current launch'):
        dh.conditions(world.service, world.desk)  # the old launch's absence never counts for the new one
    world.now = minutes(50)
    observe_at(world, minutes(35))
    world.handoff = 'ord-20261214-0900-desk-a1b2c'
    answer = dh.act(world.service, world.desk, meta(world, step=dh.FRESH, episode='e1'))
    assert 'started fresh on its newest handoff ord-20261214-0900-desk-a1b2c' in answer
    assert dh.episode(world.desk)['phase'] == dh.PROVED and dh.episode(world.desk)['step'] == dh.FRESH


def test_fresh_with_no_handoff_and_with_unreadable_handoffs(world):
    ready(world)
    world.relaunch = 'refuse'
    assert 'a recovery holds it' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == dh.REFUSED and dh.select(world.desk)['step'] == dh.FRESH
    world.relaunch = None
    world.handoff = OSError('store')
    assert 'handoff it would carry cannot be read' in dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    world.handoff = None
    assert 'with no handoff of its own' in dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))


@pytest.mark.parametrize('failure, phase', [
    (TransitionBusy('busy'), dh.REFUSED), (ShipError('mid-way'), dh.UNCERTAIN), (RuntimeError('x'), dh.UNCERTAIN),
    ('same-launch', dh.UNCERTAIN), ('wrong-conversation', dh.UNCERTAIN)])
def test_refusal_and_uncertainty(world, failure, phase):
    ready(world)
    world.relaunch = failure
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == phase
    if phase == dh.UNCERTAIN:
        with pytest.raises(dh.Unproved, match='nothing more'):
            dh.select(world.desk)
        world.relaunch = None
        assert 'already stands' in dh.act(world.service, world.desk, meta(world, episode='e2'))


def test_two_copies_of_a_step_never_become_both(world):
    ready(world)
    first, second = meta(world, episode='e1'), meta(world, episode='e2')
    dh.act(world.service, world.desk, first)
    assert 'already stands' in dh.act(world.service, world.desk, second)
    world.now = minutes(50)
    observe_at(world, minutes(35))
    copy = meta(world, dh.FRESH, 'e1')
    dh.act(world.service, world.desk, copy)
    assert 'not of the episode that restarted it' in dh.act(world.service, world.desk, copy)
    assert len(world.launched) == 2


def test_a_fresh_start_of_another_episode_is_refused(world):
    ready(world)
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert 'not of the episode' in dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e9'))


def test_an_unrelated_launch_ends_the_episode(world):
    ready(world)
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.launch = dict(L1, at='2026-12-14T10:00:00+00:00')  # a launch this route did not make
    assert dh.select(world.desk)['step'] == dh.RESTART


def test_the_act_rechecks_target_caller_and_conditions(world):
    ready(world)
    assert 'desk alone' in dh.act(world.service, world.seats['worker'], {**meta(world), 'target': 'worker'})
    assert 'only a systems seat' in dh.act(world.service, world.desk, meta(world, caller='worker'))
    assert 'not bound' in dh.act(world.service, world.desk, {**meta(world), 'step': None})
    world.watch = post.WatchReading(True, GEN_A)
    assert 'watch is armed' in dh.act(world.service, world.desk, meta(world))
    world.watch = post.WatchReading(False, GEN_A)
    world.reading = (idle_state(queue_error='x'), idle.Hold('tools-unknown', 'tool state unknown'))
    assert 'queue unknown' in dh.act(world.service, world.desk, meta(world))
    assert world.launched == [] and not dh.episode_path(world.desk).exists()


def test_unreadable_episode_holds_filing_and_acting(world):
    ready(world)
    dh.episode_path(world.desk).write_text('not json')
    with pytest.raises(dh.Unproved, match='cannot be read'):
        dh.select(world.desk)
    assert 'cannot be read' in dh.act(world.service, world.desk, meta(world))
    assert world.launched == []


# --- the stop boundary, the readback and the history -----------------------------------------------------------------

@pytest.mark.parametrize('change, words', [
    (lambda w: setattr(w, 'watch', post.WatchReading(True, GEN_A)), 'watch is armed'),
    (lambda w: setattr(w, 'reading', (idle_state(queue_error='late'), None)), 'queue unknown'),
    (lambda w: setattr(w, 'reading', (idle_state(active_tools=(SimpleNamespace(name='Bash'),)), None)),
     'known work is active'),
    (lambda w: setattr(w, 'quiet_at', minutes(29)), 'quiet twenty minutes'),
    (lambda w: setattr(w, 'launch', dict(L1, at='other')), 'not the one the request was filed against'),
])
def test_everything_is_checked_again_at_the_stop(world, change, words):
    ready(world)
    world.stop_changes = change
    answer = dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert words in answer and world.stopped == []
    assert dh.episode(world.desk)['phase'] == dh.REFUSED  # refused before the stop: distinct from uncertain


def test_a_changed_newest_handoff_is_refused_at_the_stop(world):
    ready(world)
    world.relaunch = 'refuse'
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.relaunch, world.handoff = None, 'ord-20261214-0900-desk-aaaac'
    world.stop_changes = lambda w: setattr(w, 'handoff', 'ord-20261214-0900-desk-bbbbc')
    assert 'would carry in full changed' in dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    assert world.stopped == []


def test_queue_error_holds_even_with_no_hold_named(world):
    assert 'queue unknown' in dh.admitted(world.desk, (idle_state(pending_tools=(), queue_error='x'), None))
    assert 'known work' in dh.admitted(world.desk, (idle_state(pending_tools=(), open_tool='Bash'), None))


def test_a_failure_after_the_stop_is_uncertain(world):
    ready(world)
    world.relaunch = ShipError('mid-way')
    assert 'uncertain' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN and world.stopped == [True]


def test_readback_needs_live_pane_and_process(world):
    ready(world)
    world.alive = False
    world.relaunch = None
    assert 'alive' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN


def test_no_record_yet_leaves_a_pending_readback_finished_without_replay(world):
    ready(world)
    world.unjoin = True  # the new launch has not joined its record yet; the old one was known at the act
    assert 'readback waits' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == dh.PENDING
    with pytest.raises(dh.Unproved, match='readback is pending'):
        dh.select(world.desk)
    world.joined = True
    dh.observe(world.desk, now=minutes(31))  # the service's pass finishes it
    assert dh.episode(world.desk)['phase'] == dh.PROVED and world.stopped == [True]


def test_fresh_readback_needs_the_carried_handoff(world):
    ready(world)
    world.relaunch = 'refuse'
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.relaunch, world.handoff = None, 'ord-20261214-0900-desk-aaaac'
    answer = dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    # Affirmative: the opening typed the chosen handoff in full, so the readback proves the step.
    assert 'started fresh on its newest handoff ord-20261214-0900-desk-aaaac' in answer
    assert dh.episode(world.desk)['phase'] == dh.PROVED
    # Negative: the same launch's opening read back without any opening of the framework's proves nothing.
    world.argv = ['claude', 'some other words']
    dh._save(world.desk, {**dh.episode(world.desk), 'phase': dh.PENDING})
    dh.complete(world.desk)
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN
    assert dh.episode(world.desk)['uncertain'] == 'its opening cannot be read back'


def test_the_second_step_keeps_the_first_in_its_history(world):
    ready(world)
    world.relaunch = 'refuse'
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.relaunch = None
    dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    data = dh.episode(world.desk)
    assert data['step'] == dh.FRESH and data['history'][0]['step'] == dh.RESTART
    assert data['history'][0]['phase'] == dh.REFUSED and data['handoff_absent'] is True


def test_the_service_observes_the_desk_alone_and_survives_a_busy_post(world, monkeypatch):
    from quarterdeck import service as servicemod, ship_locks
    calls, logged, deferred = [], [], []
    stand_in = SimpleNamespace(log=lambda *a, **k: logged.append(k), rest=SimpleNamespace(pending=False))
    monkeypatch.setattr(dh, 'observe', lambda seat: calls.append(seat.name))
    servicemod.Service.desk_watch_absence(stand_in, world.seats['worker'])
    servicemod.Service.desk_watch_absence(stand_in, world.desk)
    assert calls == ['desk']

    def busy(seat):
        raise ship_locks.Busy('busy')

    monkeypatch.setattr(dh, 'observe', busy)
    monkeypatch.setattr(servicemod.service_wait, 'defer', lambda service, at=None: deferred.append(True))
    servicemod.Service.desk_watch_absence(stand_in, world.desk)
    assert deferred == [True] and logged == []

    def broken(seat):
        raise OSError('secret words')

    monkeypatch.setattr(dh, 'observe', broken)
    servicemod.Service.desk_watch_absence(stand_in, world.desk)
    assert logged == [dict(step='desk-watch-absence', seat='desk', error='OSError')]


def test_a_request_with_no_caller_is_filed_unproved_and_refused(world, tmp_path):
    path = request_queue.enqueue(tmp_path, 'recover', dict(seat='desk'))
    assert 'caller_proof' not in request_queue.metadata(path)
    ready(world)
    data = {**meta(world), 'caller_proof': None}
    assert "caller's launch is not proved" in dh.act(world.service, world.desk, data)


def test_a_launch_not_yet_on_its_history_waits(world):
    ready(world)
    world.rows = False
    assert 'readback waits' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    dh.complete(world.desk)
    assert dh.episode(world.desk)['phase'] == dh.PENDING
    append_row(world.desk, world.launch['at'])
    dh.complete(world.desk)
    assert dh.episode(world.desk)['phase'] == dh.PROVED


def test_two_launches_after_one_stop_are_uncertain(world):
    ready(world)
    world.rows = False
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    append_row(world.desk, '2026-12-14T09:59:00+00:00')  # a launch this step did not make
    append_row(world.desk, world.launch['at'])
    dh.complete(world.desk)
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN


def test_a_stop_path_that_never_ran_the_check_is_uncertain(world):
    ready(world)
    world.skip_check = True
    assert 'did not run' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN


def test_a_failing_reading_at_the_stop_refuses(world):
    ready(world)
    world.relaunch = 'refuse'
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.relaunch, world.handoff = None, 'ord-20261214-0900-desk-aaaac'
    world.stop_changes = lambda w: setattr(w, 'handoff', OSError('store'))
    answer = dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    assert 'handoff it would carry cannot be read' in answer and world.stopped == []
    assert dh.episode(world.desk)['phase'] == dh.REFUSED


def test_filing_never_writes_the_episode(world):
    ready(world)
    world.unjoin = True
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    before = dh.episode_path(world.desk).read_bytes()
    world.joined = True  # the readback could finish now, but only the service settles it
    with pytest.raises(dh.Unproved, match='readback is pending'):
        dh.select(world.desk)
    assert dh.episode_path(world.desk).read_bytes() == before


def test_a_new_episode_keeps_the_ended_one_in_its_history(world):
    ready(world)
    dh._save(world.desk, dict(format=1, episode='old', step=dh.FRESH, phase='ended', launch=L1, result_launch=L1))
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    data = dh.episode(world.desk)
    assert data['episode'] == 'e1' and data['history'][0]['episode'] == 'old'


# --- the real destination, the handoff chosen in full and the inventories ---------------------------------------------

@pytest.mark.parametrize('destination, step, words', [
    (dict(resume=False, target=None, destination=DEST), dh.RESTART, 'not a resume of its joined conversation'),
    (dict(resume=True, target=dict(id='conv-9'), destination=DEST), dh.RESTART, 'not a resume of its joined'),
    (dict(resume=True, target=None, destination=DEST), dh.RESTART, 'not a resume of its joined conversation'),
    (dict(resume=True, target=dict(id='conv-1'), destination=DEST), dh.FRESH, 'not a new conversation'),
    (dict(resume=True, target=dict(id='conv-1')), dh.RESTART, 'no destination'),
    (dict(resume=False, target=None), dh.FRESH, 'no destination'),
])
def test_the_recorded_destination_decides_at_the_stop(world, destination, step, words):
    ready(world)
    if step == dh.FRESH:
        world.relaunch = 'refuse'
        dh.act(world.service, world.desk, meta(world, episode='e1'))
        world.relaunch = None
    world.destination = destination
    answer = dh.act(world.service, world.desk, meta(world, step, 'e1'))
    assert words in answer and world.stopped == [] and dh.episode(world.desk)['phase'] == dh.REFUSED


def test_no_recorded_destination_refuses(world):
    ready(world)
    world.destination = {}
    assert 'no destination' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    with pytest.raises(dh.StopRefused, match='no destination'):
        world.intent = None
        dh.destination(world.desk, dh.RESTART, 'conv-1')


def test_a_restart_needs_its_joined_conversation_known(world):
    ready(world)
    world.joined = False
    assert 'joined conversation is unknown' in dh.act(world.service, world.desk, meta(world, episode='e1'))
    assert world.stopped == []


def test_an_incomplete_inventory_never_shows_mail_waiting(world):
    ready(world)
    world.complete = False
    with pytest.raises(dh.Unproved, match='inventory is incomplete'):
        dh.oldest_waiting(world.service, world.desk)


@pytest.mark.parametrize('argv, expected', [
    (['claude', opening(dh.INLINE_HANDOFF + 'qd > order from desk · ord-ab12c · H\nx\n')], (True, 'ord-ab12c')),
    (['claude', opening()], (True, None)),  # a genuine opening with no handoff
    (['claude', opening(subject='qd > read /tmp/x/handoff.txt whole first, before acting; it is your handoff')],
     (True, None)),  # marker-like words in an index subject are never read
    (['claude', opening(), 'qd > your handoff, in full; read it first\nqd > order from desk · ord-ee11c'],
     (True, None)),  # another argument is never read
    (['claude', 'qd > briefed as desk, desk · 1 orders open\n'], (False, None)),  # no index account
    (['claude', opening(), opening()], (False, None)),  # two openings: none is the one
    (['claude', 'no opening here'], (False, None)),
    (None, (False, None)),
    (['claude', opening(dh.INLINE_HANDOFF + 'qd > order from captain · ord-ab12c\n')], (False, None)),
    (['claude', opening('qd > read handoff.txt whole first\n')], (False, None)),  # a malformed marker
])
def test_only_the_opening_says_which_handoff_was_carried_in_full(world, argv, expected):
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=argv)) == expected


def file_opening(world, parent):
    return ['claude', opening(f'qd > read {parent}/handoff.txt whole first, before acting; it is your handoff\n')]


def test_the_claude_file_opening_reads_back_from_its_own_generation(world):
    parent = world.desk.folder / 'carried' / ('ab' * 12)
    parent.mkdir(parents=True)
    (parent / 'handoff.txt').write_text('qd > order from desk · ord-cd34c · H\n' + 'x' * 100000)
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=file_opening(world, parent))) == (True, 'ord-cd34c')


def test_a_handoff_file_path_with_spaces(world, monkeypatch):
    spaced = world.desk.folder.parent / 'desk with spaces'
    monkeypatch.setattr(world.desk, 'folder', spaced)
    parent = spaced / 'carried' / ('cd' * 12)
    parent.mkdir(parents=True)
    (parent / 'handoff.txt').write_text('qd > order from desk · ord-9f9fc\n')
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=file_opening(world, parent))) == (True, 'ord-9f9fc')


@pytest.mark.parametrize('where', ['other seat', 'not a generation', 'link', 'linked folder'])
def test_a_handoff_file_elsewhere_or_linked_proves_nothing(world, tmp_path, where):
    import os
    real = tmp_path / 'elsewhere'
    real.mkdir()
    (real / 'handoff.txt').write_text('qd > order from desk · ord-1111c\n')
    carried = world.desk.folder / 'carried'
    carried.mkdir(parents=True, exist_ok=True)
    if where == 'other seat':
        parent = world.seats['worker'].folder / 'carried' / ('ab' * 12)
        parent.mkdir(parents=True)
        (parent / 'handoff.txt').write_text('qd > order from desk · ord-1111c\n')
    elif where == 'not a generation':
        parent = carried / 'notes'
        parent.mkdir()
        (parent / 'handoff.txt').write_text('qd > order from desk · ord-1111c\n')
    elif where == 'link':
        parent = carried / ('ef' * 12)
        parent.mkdir()
        os.symlink(real / 'handoff.txt', parent / 'handoff.txt')
    else:
        parent = carried / ('fe' * 12)
        os.symlink(real, parent)
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=file_opening(world, parent))) == (False, None)


def test_a_fresh_destination_needs_its_recorded_object(world):
    world.intent = dict(resume=False, target=None)  # no destination object
    with pytest.raises(dh.StopRefused, match='no destination'):
        dh.destination(world.desk, dh.FRESH, None)
    world.intent = dict(resume=False, target=None, destination=dict(pool='fake', harness='claude'))
    dh.destination(world.desk, dh.FRESH, None)


def test_a_fresh_readback_with_the_wrong_full_handoff_is_uncertain(world):
    ready(world)
    world.relaunch = 'refuse'
    dh.act(world.service, world.desk, meta(world, episode='e1'))
    world.relaunch, world.handoff = None, 'ord-20261214-0900-desk-aaaac'
    dh.act(world.service, world.desk, meta(world, dh.FRESH, 'e1'))
    assert dh.episode(world.desk)['phase'] == dh.PROVED
    world.argv = ['claude', opening(dh.INLINE_HANDOFF + 'qd > order from desk · ord-ffffc · H\n')]
    dh._save(world.desk, {**dh.episode(world.desk), 'phase': dh.PENDING})
    dh.complete(world.desk)
    assert dh.episode(world.desk)['phase'] == dh.UNCERTAIN


def test_the_choice_follows_the_carriage_a_marked_handoff_first(world, monkeypatch):
    from quarterdeck import compaction
    from quarterdeck.seat import Seat
    marked = SimpleNamespace(id='ord-20261214-0900-desk-aaaac', kind='order', sender='desk')
    later = SimpleNamespace(id='ord-20261214-0930-desk-bbbbc', kind='order', sender='desk')
    roots = [marked, later]
    desk = world.desk
    desk._carry_selection = lambda store, attempts: SimpleNamespace(selection=SimpleNamespace(roots=roots),
                                                                     refused=set())
    desk._newest_self_order = lambda roots_, refused, prefer_marked=False: Seat._newest_self_order(
        desk, roots_, refused, prefer_marked=prefer_marked)
    ordinary = SimpleNamespace(required=False, excluded=set(), handoff=None)
    monkeypatch.setattr(compaction, 'current_reply', lambda seat, store, roots_, refused: ordinary)
    monkeypatch.setattr(post, 'marked_handoff', lambda runtime, message: message is marked)
    assert REAL_CHOSEN(world.service, desk) == marked.id  # a marked handoff before a later ordinary self-order
    monkeypatch.setattr(post, 'marked_handoff', lambda runtime, message: False)
    assert REAL_CHOSEN(world.service, desk) == later.id
    reply = SimpleNamespace(id='ord-20261214-0940-desk-ccccc')
    monkeypatch.setattr(compaction, 'current_reply', lambda seat, store, roots_, refused: SimpleNamespace(
        required=True, excluded=set(), handoff=reply))
    assert REAL_CHOSEN(world.service, desk) == reply.id  # the current compaction reply, where one is required
    monkeypatch.setattr(compaction, 'current_reply', lambda seat, store, roots_, refused: ordinary)
    roots.clear()
    assert REAL_CHOSEN(world.service, desk) is None  # proved absent on a complete inventory
    world.complete = False
    with pytest.raises(dh.Unproved, match='no absence of a handoff'):
        REAL_CHOSEN(world.service, desk)
    desk._carry_selection = lambda store, attempts: (_ for _ in ()).throw(OSError('store'))
    with pytest.raises(dh.Unproved, match='cannot be read'):
        REAL_CHOSEN(world.service, desk)


def test_a_multibyte_character_across_the_bound_leaves_the_header_readable(world):
    parent = world.desk.folder / 'carried' / ('9a' * 12)
    parent.mkdir(parents=True)
    head = 'qd > order from desk · ord-5e5ec · H\n'.encode()
    body = b'x' * (dh.HEADER_BYTES - len(head) - 1) + 'é'.encode()  # its second byte falls past the bound
    (parent / 'handoff.txt').write_bytes(head + body + b' more')
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=file_opening(world, parent))) == (True, 'ord-5e5ec')


def test_a_header_without_its_line_end_within_the_bound_proves_nothing(world):
    parent = world.desk.folder / 'carried' / ('8b' * 12)
    parent.mkdir(parents=True)
    (parent / 'handoff.txt').write_text('qd > order from desk · ord-5e5ec' + ' H' * dh.HEADER_BYTES)
    assert dh.carried_in_full(world.desk, SimpleNamespace(argv=file_opening(world, parent))) == (False, None)


# --- an unnamed failure: refused only on positive proof that nothing ended ---------------------------------------------

@pytest.fixture
def on_disk(world, tmp_path):
    """The desk's joined record as a real file, so its file identity can be read before and after the act."""
    record = tmp_path / 'conv-1.jsonl'
    record.write_text('{}\n')
    world.record = str(record)
    ready(world)
    return world


def test_an_unnamed_failure_before_the_stop_with_everything_unchanged_is_refused(on_disk):
    on_disk.relaunch = RuntimeError('private words')
    answer = dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    data = dh.episode(on_disk.desk)
    assert data['phase'] == dh.REFUSED and data['exception'] == 'RuntimeError'
    assert 'an unnamed failure before the stop (RuntimeError)' in answer and 'private words' not in answer
    assert 'private words' not in json.dumps(data)
    assert dh.select(on_disk.desk)['step'] == dh.FRESH  # the two-step rule goes on: a refused restart allows a fresh


@pytest.mark.parametrize('change', ['retiring', 'refused relaunch', 'jail stopping', 'jail marker out of form',
                                    'relaunch intent', 'launch',
                                    'pane dead', 'process gone', 'record replaced', 'episode changed', 'no hook'])
def test_an_unnamed_failure_without_every_proof_stays_uncertain(on_disk, monkeypatch, change):
    import os
    from quarterdeck import end_proof as ep, jail_end, relaunch_intent, trusted_files
    desk = on_disk.desk
    def before_raise(w):
        if change == 'retiring':
            (desk.trusted / trusted_files.RETIRING).write_text('{}')
        elif change == 'refused relaunch':
            (desk.trusted / trusted_files.REFUSED_RELAUNCH).write_text('{}')
        elif change == 'jail stopping':
            (desk.trusted / trusted_files.JAIL_STOPPING).write_text('{"pid": 1, "start": "1"}')
        elif change == 'jail marker out of form':
            (desk.trusted / trusted_files.JAIL_STOPPING).write_text('{}')  # valid JSON with no pid: still not absent
        elif change == 'relaunch intent':
            path = relaunch_intent.path(desk.ship.runtime, desk.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}')
        elif change == 'launch':
            w.launch = dict(L1, at='2026-12-14T09:45:00+00:00')
        elif change == 'pane dead':
            w.alive = False
        elif change == 'process gone':
            from quarterdeck import seat as seatmod
            monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: False)
        elif change == 'record replaced':
            fresh = Path(w.record).with_name('replacement')
            fresh.write_text('{}\n')
            os.replace(fresh, w.record)  # the same name, another file
        elif change == 'episode changed':
            dh._save(desk, {**dh.episode(desk), 'phase': dh.UNCERTAIN})
    if change == 'no hook':
        monkeypatch.setattr(ep, 'wanted', lambda: False)  # an automatic route: end_proof's check would never run
    original = on_disk.relaunch

    class Failing(RuntimeError):
        pass

    def relaunch_then_fail(*a, **k):
        before_raise(on_disk)
        raise Failing('x')
    from quarterdeck import service as servicemod
    monkeypatch.setattr(servicemod.Service, '_relaunch', staticmethod(relaunch_then_fail))
    from quarterdeck import alarms
    on_disk.ship.seats['pike'] = SimpleNamespace(name='pike', role='captain')
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: told.append((key, kw)))
    answer = dh.act(on_disk.service, desk, meta(on_disk, episode='e1'))
    data = dh.episode(desk)
    assert data['phase'] == dh.UNCERTAIN
    if change == 'episode changed':  # its own alarm, outside any lock, with the step and class alone
        assert told and told[0][0] == ['e1', dh.RESTART, 'left-as-is', 'Failing'] and told[0][1]['channel'] == dh.LEFT
        assert sorted(told[0][1]['initial']) == ['pike', 'spock']
    if change == 'episode changed':  # never written over: the other reading stands, and the answer says so
        assert 'exception' not in data and 'left as it is' in answer
    else:
        assert data['exception'] == 'Failing'
    with pytest.raises(dh.Unproved, match='nothing more'):
        dh.select(desk)  # no later step after an uncertain one


def test_a_failure_after_the_stop_check_ran_is_uncertain_even_if_nothing_changed(on_disk):
    on_disk.relaunch = ShipError('mid-way')  # the stand-in raises it after the stop boundary ran
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    assert dh.episode(on_disk.desk)['phase'] == dh.UNCERTAIN


@pytest.mark.parametrize('step', [dh.RESTART, dh.FRESH])
def test_a_nonempty_box_is_refused_through_the_normal_held_path_on_both_steps(on_disk, monkeypatch, step):
    from quarterdeck import end_proof as ep, service as servicemod
    if step == dh.FRESH:
        on_disk.relaunch = 'refuse'
        dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    calls = []

    def held_at_the_stop(service, seat, resume, **kw):
        on_disk.intent = dict(resume=resume, target=dict(id='conv-1') if resume else None,
                              destination=dict(pool='fake', harness='claude'))  # what record_destination writes
        ep._LAST.get()(seat, 'restart' if resume else 'fresh')  # the stop check runs, between the two readings
        calls.append(resume)
        raise ep.Held(f'{seat.name}: input waits in its box; nothing was ended')  # the second reading saw the box
    monkeypatch.setattr(servicemod.Service, '_relaunch', staticmethod(held_at_the_stop))
    answer = dh.act(on_disk.service, on_disk.desk, meta(on_disk, step, 'e1'))
    assert 'input waits in its program' in answer and calls == [step == dh.RESTART]
    assert dh.episode(on_disk.desk)['phase'] == dh.REFUSED and dh.episode(on_disk.desk)['step'] == step


def test_the_uncertainty_shows_on_the_status_line_and_alarms_systems_and_captain(on_disk, monkeypatch):
    from quarterdeck import alarms
    on_disk.ship.seats['pike'] = SimpleNamespace(name='pike', role='captain')
    assert dh.status_words(on_disk.desk) is None
    on_disk.relaunch = ShipError('mid-way')
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    words = dh.status_words(on_disk.desk)
    assert words == 'desk: recovery restart uncertain (ShipError); not repeated'
    sent = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: sent.append((key, body, kw)))
    dh.alarm(on_disk.service, on_disk.desk)
    key, body, options = sent[0]
    assert key == ['e1', dh.RESTART, 'uncertain', 'ShipError'] and options['channel'] == dh.ALARM
    assert sorted(options['initial']) == ['pike', 'spock'] and 'mid-way' not in body
    dh._save(on_disk.desk, {**dh.episode(on_disk.desk), 'phase': 'ended'})
    dh.alarm(on_disk.service, on_disk.desk)
    assert sent[1][0] == key  # an ended episode keeps its uncertainty standing until reported and replaced
    assert dh.status_words(on_disk.desk) is None  # its outcome is known: the line no longer shows it
    dh._save(on_disk.desk, dict(format=1, episode='e2', step=dh.RESTART, phase=dh.PROVED))
    dh.alarm(on_disk.service, on_disk.desk)
    assert sent[2][0] is None and sent[2][2]['initial'] == []  # a new episode with no uncertainty clears it


def test_an_unreadable_episode_is_shown_and_the_alarm_journal_lives_with_the_desk(on_disk):
    from quarterdeck import alarms
    dh.episode_path(on_disk.desk).write_text('{')
    assert dh.status_words(on_disk.desk) == 'desk: recovery episode unreadable'
    assert alarms.path(on_disk.ship.runtime, 'desk', dh.ALARM).name == alarms.DESK_RECOVERY_FILE


@pytest.mark.parametrize('name, expected', [('RuntimeError', 'RuntimeError'), ('x' * 80, 'Exception'),
                                            ('bad name', 'Exception')])
def test_the_exception_class_is_bounded_and_safe(name, expected):
    kind = type(name, (Exception,), {}) if name.isidentifier() else type('Placeholder', (Exception,), {})
    if not name.isidentifier():
        kind.__name__ = name
    assert dh.exception_class(kind()) == expected



@pytest.mark.parametrize('case', ['unreadable marker', 'claim held', 'outer proof'])
def test_unknown_stop_evidence_never_counts_as_absent(on_disk, monkeypatch, case):
    import os
    from quarterdeck import lifecycle, trusted_files
    from contextlib import contextmanager
    desk = on_disk.desk
    if case == 'unreadable marker':
        real = os.lstat
        def lstat(path, *a, **k):
            if str(path).endswith(trusted_files.RETIRING):
                raise PermissionError('unreadable')
            return real(path, *a, **k)
        monkeypatch.setattr(os, 'lstat', lstat)
    elif case == 'claim held':
        @contextmanager
        def busy(*a, **k):
            raise lifecycle.Busy('held') if hasattr(lifecycle, 'Busy') else RuntimeError('held')
            yield
        monkeypatch.setattr(lifecycle, 'claim', busy)
    else:
        desk._end_proof = dict(verb='restart', ended=False)  # an outer proof already stands: this act's could be skipped
    on_disk.relaunch = RuntimeError('x')
    dh.act(on_disk.service, desk, meta(on_disk, episode='e1'))
    assert dh.episode(desk)['phase'] == dh.UNCERTAIN


def test_the_alarm_survives_a_rearm_and_an_unreadable_episode_never_clears_it(on_disk, monkeypatch):
    from quarterdeck import alarms
    on_disk.ship.seats['pike'] = SimpleNamespace(name='pike', role='captain')
    on_disk.relaunch = ShipError('mid-way')
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    on_disk.watch = post.WatchReading(True, GEN_A)
    observe_at(on_disk, minutes(40))  # the desk's watch is armed again: the episode ends before any alarm pass
    assert dh.episode(on_disk.desk)['phase'] == 'ended'
    sent = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: sent.append((key, kw)))
    dh.alarm(on_disk.service, on_disk.desk)
    assert sent[-1][0] == ['e1', dh.RESTART, 'uncertain', 'ShipError']
    assert sorted(sent[-1][1]['initial']) == ['pike', 'spock']
    dh.episode_path(on_disk.desk).write_text('{')
    dh.alarm(on_disk.service, on_disk.desk)
    assert sent[-1][0] is alarms.UNKNOWN and sent[-1][1]['initial'] == []  # unknown: nothing filed or cleared


def test_the_service_tells_the_alarm_first_and_on_a_held_launch():
    import inspect
    from quarterdeck import service as servicemod
    source = inspect.getsource(servicemod.Service.deliveries)
    assert source.index('Service.desk_recovery_alarm(self, seat)  # first') < source.index('Service.desk_watch_absence(self, seat)')
    held = source.index('if launch_held:')
    assert held < source.index('Service.desk_recovery_alarm(self, seat)  # an uncertain recovery is told on a held launch')


def test_the_independent_status_line_renders_the_uncertainty(on_disk):
    from quarterdeck import watch
    on_disk.relaunch = ShipError('mid-way')
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    step = watch._run_step('desk-recovery', on_disk.desk, {}, None, None, {})
    assert ('pending', 'desk: recovery restart uncertain (ShipError); not repeated', 'append') in step.ops
    facts = watch.Facts('ok', 0, 0, 0, pending=['desk: recovery restart uncertain (ShipError); not repeated'])
    assert 'desk: recovery restart uncertain (ShipError); not repeated' in facts.line()


def test_status_and_alarm_render_only_fixed_steps_and_safe_classes(on_disk):
    dh._save(on_disk.desk, dict(format=1, episode='e1', step='other', phase=dh.UNCERTAIN, uncertain='x',
                                exception='Bad Class'))
    assert dh.status_words(on_disk.desk) is None
    dh._save(on_disk.desk, dict(format=1, episode='e1', step=dh.FRESH, phase=dh.UNCERTAIN, uncertain='x',
                                exception='Not safe!'))
    assert dh.status_words(on_disk.desk) == 'desk: recovery fresh uncertain; not repeated'



def test_the_claim_is_held_across_every_final_reading_and_the_refusal(on_disk, monkeypatch):
    from contextlib import contextmanager
    from quarterdeck import lifecycle
    held, seen = [], []

    @contextmanager
    def claim(runtime, name, *, wait=0, retire=False):
        assert wait == 0 and name == 'desk'
        held.append(True)
        try:
            yield
        finally:
            held.pop()
    monkeypatch.setattr(lifecycle, 'claim', claim)
    real_ended, real_save = dh.nothing_ended, dh._save
    monkeypatch.setattr(dh, 'nothing_ended', lambda seat, identity: seen.append(('ended', bool(held))) or real_ended(seat, identity))
    monkeypatch.setattr(dh, '_save', lambda seat, data: seen.append(('save', data.get('phase'), bool(held))) or real_save(seat, data))
    on_disk.relaunch = RuntimeError('x')
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    assert ('ended', True) in seen and ('save', dh.REFUSED, True) in seen  # both under the one non-waiting claim
    assert dh.episode(on_disk.desk)['phase'] == dh.REFUSED and held == []


def test_an_unreadable_episode_after_the_act_is_left_as_is_and_told(on_disk, monkeypatch):
    from quarterdeck import alarms, service as servicemod
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: told.append((key, body)))

    def fail_after_breaking(*a, **k):
        dh.episode_path(on_disk.desk).write_text('{')  # the episode cannot be read any more
        raise RuntimeError('x')
    monkeypatch.setattr(servicemod.Service, '_relaunch', staticmethod(fail_after_breaking))
    answer = dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    assert 'left as it is' in answer and dh.episode_path(on_disk.desk).read_text() == '{'  # never written over
    assert told[0][0] == ['e1', dh.RESTART, 'left-as-is', 'RuntimeError'] and 'x' not in told[0][1].split(';')[-1]


def _told(monkeypatch):
    from quarterdeck import alarms
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: told.append(key))
    return told


def test_an_episode_changed_between_the_two_readings_is_left_as_it_is(on_disk, monkeypatch):
    from contextlib import contextmanager
    from quarterdeck import lifecycle
    told = _told(monkeypatch)
    other = dict(format=1, episode='e9', step=dh.RESTART, phase=dh.ACTING)

    @contextmanager
    def claim(runtime, name, *, wait=0, retire=False):
        dh._save(on_disk.desk, other)  # written after the first reading, seen by the one under the claim
        yield
    monkeypatch.setattr(lifecycle, 'claim', claim)
    on_disk.relaunch = RuntimeError('x')
    answer = dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    assert dh.episode(on_disk.desk) == other and 'left as it is' in answer  # the new episode stands untouched
    assert told == [['e1', dh.RESTART, 'left-as-is', 'RuntimeError']]


@pytest.mark.parametrize('fallback', ['busy claim', 'proof fails'])
@pytest.mark.parametrize('after', ['changed', 'unreadable'])
def test_no_fallback_writes_over_a_changed_or_unreadable_episode(on_disk, monkeypatch, fallback, after):
    from contextlib import contextmanager
    from quarterdeck import lifecycle
    told = _told(monkeypatch)

    def change():
        if after == 'changed':
            dh._save(on_disk.desk, dict(format=1, episode='e9', step=dh.FRESH, phase=dh.ACTING))
        else:
            dh.episode_path(on_disk.desk).write_text('{')
    if fallback == 'busy claim':
        @contextmanager
        def claim(runtime, name, *, wait=0, retire=False):
            change()
            raise lifecycle.Busy('held')
            yield
        monkeypatch.setattr(lifecycle, 'claim', claim)
    else:
        monkeypatch.setattr(dh, 'nothing_ended', lambda seat, identity: change() or False)
    on_disk.relaunch = RuntimeError('x')
    answer = dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    if after == 'changed':
        assert dh.episode(on_disk.desk)['episode'] == 'e9' and dh.episode(on_disk.desk)['phase'] == dh.ACTING
    else:
        assert dh.episode_path(on_disk.desk).read_text() == '{'
    assert 'left as it is' in answer and told == [['e1', dh.RESTART, 'left-as-is', 'RuntimeError']]


def test_a_busy_claim_with_the_episode_unchanged_stays_uncertain(on_disk, monkeypatch):
    from contextlib import contextmanager
    from quarterdeck import lifecycle

    @contextmanager
    def claim(runtime, name, *, wait=0, retire=False):
        raise lifecycle.Busy('held')
        yield
    monkeypatch.setattr(lifecycle, 'claim', claim)
    on_disk.relaunch = RuntimeError('x')
    dh.act(on_disk.service, on_disk.desk, meta(on_disk, episode='e1'))
    data = dh.episode(on_disk.desk)
    assert data['episode'] == 'e1' and data['phase'] == dh.UNCERTAIN and data['exception'] == 'RuntimeError'
