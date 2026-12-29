"""Lock first: a relaunch takes the seat's post admission before it ends anything, and a busy admission ends nothing.

Each case has its own drydock and private tmux server. A separate process holds admission before the route
begins. The old pane, program, launch and trusted files must survive refusal intact. All seats are synthetic.
"""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path
import hashlib
import inspect
import subprocess
import sys
from textwrap import dedent
import threading
import time

import pytest

from quarterdeck import lifecycle, post, quota, relaunch_intent, service_status, ship_locks
from quarterdeck import seat as seatmod
from quarterdeck import ship as shipmod
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from .lock_waits import BOUND, SHORT, Sender, busy_cli, on_contention
from .test_launch_lifecycle import process_identity, windows
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

HOLD = '''import sys
from pathlib import Path
from quarterdeck import post
with post.admission(Path(sys.argv[1]), sys.argv[2], wait=0):
    print('held', flush=True)
    sys.stdin.read()
'''


def ship_for(drydock: Path, route: str) -> shipmod.Ship:
    """The drydock as it is; for the failover route, worker-1 also declares a second pool on the same program."""
    if route == 'failover':
        file = drydock / 'ship.toml'
        text = shipmod.edit(file.read_text(), 'pools.fake-b', 'provider', 'synthetic')
        file.write_text(shipmod.edit(text, 'seats.worker-1', 'pool', ['fake', 'fake-b']))
    return shipmod.load(drydock)


def start_with_open_work(seat):
    """A first complete turn, its order left open: a working seat has work in hand, so `fresh = "after-order"`
    (worker-1's) does not turn a recovery into a fresh start for a reason outside this measure."""
    store = post.Store(seat.ship.runtime)
    store.new('order', 'issuer', seat.name, 'Synthetic opening turn, left open')
    seat.up(resume=False)
    record = wait_for(seat.record, BOUND)
    wait_for(lambda: seat.harness.state(record).turns and not seat.harness.state(record).turn_open, BOUND)
    return record



NOTHING_ENDED = 'its post is busy for the moment, so nothing was ended; its program and window are as they were'
DIRECT = NOTHING_ENDED + '. Earlier steps of this command may already have taken effect.'  # a person's command
MOVE_HELD = ('move to fake-b held: its post is busy for the moment, so nothing was ended; the next pass tries again '
             'if the move is still due')


class Holder:
    """A real process holding one seat's post admission until released."""

    def __init__(self, runtime, name):
        self.process = subprocess.Popen([sys.executable, '-c', HOLD, str(runtime), name], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True)
        assert self.process.stdout.readline().strip() == 'held'

    def release(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            self.process.wait(timeout=BOUND)


def snapshot(seat, tmux):
    launched = seat.launched()
    pane = seat.pane()
    files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(seat.trusted.iterdir())
             if path.is_file() and path.name not in ('person-quiet.json', 'human-wake-status.json', '.moved',
                                                     *service_status.SERVICE_WRITTEN)}  # the service's own readings
    return dict(launch=(launched.pane, launched.pid, launched.at) if launched else None,
                pane=(pane.id, pane.pid, pane.dead) if pane else None,
                alive=launched is not None and process_identity(launched.pid) is not None,
                windows=len(windows(tmux)), files=files,
                intent=relaunch_intent.path(seat.ship.runtime, seat.name).exists())


def fresh(ship, name, tmux):
    loaded = shipmod.load(ship.folder)
    return seatmod.Seat(loaded, loaded.seat(name), tmux)


ROUTES = ('crew restart', 'desk restart', 'crew fresh', 'service failover')


def run_route(route, seat, ship, tmux, monkeypatch):
    began = time.monotonic()
    try:
        if route.endswith('restart'):
            seat.restart()
        elif route == 'crew fresh':
            seat.fresh()
        else:
            monkeypatch.setattr(quota, 'refresh', lambda *a: None)
            monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
            svc = Service(ship, tmux)
            try:
                now = post.now()
                for name, used in (('fake', 1.0), ('fake-b', 0.0)):
                    svc.ledger.record_usage(name, Usage((Window('5h', used, now + timedelta(hours=1)),), now))
                svc.account()
                svc.failover()
                holds = {f'{k[0]}/{k[1]}': v for k, v in svc.__dict__.get('seat_holds', {}).items()}
            finally:
                svc.ledger.close()
            return None, round(time.monotonic() - began, 1), holds
        return None, round(time.monotonic() - began, 1), None
    except ShipError as error:
        return f'{type(error).__name__}: {error}', round(time.monotonic() - began, 1), None


@pytest.mark.parametrize('route', ROUTES)
def test_a_busy_post_ends_nothing(drydock, tmux, monkeypatch, route):
    monkeypatch.setattr(ship_locks, 'WAIT', SHORT)
    ship = ship_for(drydock, 'failover' if route == 'service failover' else ('desk' if route == 'desk restart' else 'crew'))
    name = 'desk' if route == 'desk restart' else 'worker-1'
    seat = fresh(ship, name, tmux)
    start_with_open_work(seat)
    before = snapshot(seat, tmux)
    holder = Holder(ship.runtime, name)
    try:
        raised, seconds, holds = run_route(route, fresh(ship, name, tmux), ship, tmux, monkeypatch)
        after = snapshot(fresh(ship, name, tmux), tmux)
    finally:
        holder.release()
    print(f'\nLOCKFIRST {route}: raised={raised!r} seconds={seconds} holds={holds} '
          f'before={before["pane"]} after={after["pane"]} alive={after["alive"]}')
    changed = sorted(k for k in set(before['files']) | set(after['files']) if before['files'].get(k) != after['files'].get(k))
    assert not changed, f'{route}: trusted files changed: {changed}'
    assert {k: v for k, v in after.items() if k != 'files'} == {k: v for k, v in before.items() if k != 'files'}, (
        f'{route}: the old pane, program, launch and intent must be as they were: {raised}')
    if route == 'service failover':
        assert holds == {'worker-1/pool move': MOVE_HELD}, holds
    else:
        assert raised is not None and NOTHING_ENDED in raised, raised
    try:
        fresh(ship, name, tmux).down()
    except ShipError:
        pass


def _production_bounds():
    """Pin the unscaled defaults separately from the proof that the real caller waits out its bound."""
    from quarterdeck import cli, credential, handoff_refresh, program_rollout

    assert ship_locks.WAIT == inspect.signature(ship_locks.held).parameters['wait'].default == 30
    assert post.HANDOFF_LOCK_WAIT == handoff_refresh.POST_LIMIT == lifecycle.WAIT_SECONDS == credential.DOWN_WAIT == 30
    assert post.POST_WAIT == 90 and post.PASS_WAIT == 1
    assert post._bounded('worker-1', None) == (30, None)
    with lifecycle.explicit():
        assert lifecycle.explicit_wait() == 30
    for caller in (post.admission, post.own_admission, seatmod.Seat._own_transition_post):
        assert inspect.signature(caller).parameters['wait'].default is None

    # Audit the entire CLI, including commands outside the four subprocess examples. The lifecycle claim
    # delegates to its owner. Waiting for a tended ship to be quiet is independent of admission. A counted
    # self-release asks the service and does not wait for its answer, which is independent of admission.
    tree = ast.parse(inspect.getsource(cli))
    overrides = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = ast.unparse(node.func)
            if func == 'post.admission':
                assert len(node.args) == 2 and not node.keywords
            for kw in node.keywords:
                if kw.arg == 'wait':
                    overrides.append((func, ast.unparse(kw.value)))
            assert func not in ('post.shared_limit', 'ship_locks.held', 'post.own_admission')
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            assert node.attr not in ('WAIT', 'WAIT_SECONDS', 'POST_LIMIT', 'POST_WAIT')
    assert sorted(overrides) == [('lifecycle.claim', 'lifecycle.explicit_wait()'), ('service.request_counted', '0'),
                                 ('tended_sync.run', 'args.wait')]

    # Follow the two claims through their adapters. An omitted or locally chosen bound changes this list.
    def waits(source, name):
        body = ast.parse(dedent(source))
        return [[ast.unparse(kw.value) for kw in call.keywords if kw.arg in ('wait', None)]
                for call in ast.walk(body) if isinstance(call, ast.Call) and ast.unparse(call.func) == name]

    assert waits(inspect.getsource(program_rollout.launch_scope), '_claim') == [['ship_locks.WAIT']]
    assert waits(inspect.getsource(seatmod.Seat._admit_transition), 'self._own_transition_post') == [[]]
    assert waits(inspect.getsource(seatmod.Seat._own_transition_post), 'post.own_admission') == [['wait']]
    assert waits(inspect.getsource(post.Store.write), 'self._admitted') == [['POST_WAIT']]
    assert waits(inspect.getsource(post.Store._admitted), 'admission') == [['left']]
    assert waits(inspect.getsource(post._held), 'ship_locks.held') == [['seconds']]
    attempts = waits(inspect.getsource(post.Attempts._locked), 'ship_locks.held')
    assert attempts == [['ship_locks.WAIT if wait is None else wait']]


def test_the_real_bound_ends_nothing_for_the_whole_wait(drydock, tmux, monkeypatch):
    _production_bounds()
    monkeypatch.setattr(ship_locks, 'WAIT', SHORT)
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    before = snapshot(seat, tmux)
    holder = Holder(ship.runtime, 'worker-1')
    began = time.monotonic()
    try:
        with pytest.raises(ShipError) as refused:
            fresh(ship, 'worker-1', tmux).restart()
        took = time.monotonic() - began
        after = snapshot(fresh(ship, 'worker-1', tmux), tmux)
    finally:
        holder.release()
    assert NOTHING_ENDED in str(refused.value) and took >= ship_locks.WAIT and after == before, (str(refused.value), took)
    fresh(ship, 'worker-1', tmux).down()


def test_a_post_released_before_the_limit_lets_the_restart_go_on(drydock, tmux, monkeypatch):
    monkeypatch.setattr(ship_locks, 'WAIT', 10.0)
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    holder = Holder(ship.runtime, 'worker-1')
    try:
        with on_contention(ship.runtime, 'worker-1', holder.release):
            proof = fresh(ship, 'worker-1', tmux).restart()
    finally:
        holder.release()
    after = fresh(ship, 'worker-1', tmux)
    assert after.is_up and after.launched().pid != old.pid and 'resumed' in proof, proof
    after.down()


def test_ownership_is_this_transition_alone(drydock, tmux, monkeypatch):
    """Another thread, another seat, or no lifecycle claim: no owner; the lock is taken (and waited for) as always."""
    monkeypatch.setattr(ship_locks, 'WAIT', SHORT)
    ship = ship_for(drydock, 'crew')
    runtime = ship.runtime
    with lifecycle.claim(runtime, 'worker-1'):
        with post.own_admission(runtime, 'worker-1') as owner:
            assert post.admission_owner(runtime, 'worker-1') is owner
            assert post.admission_owner(runtime, 'captain') is None
            with post.admission(runtime, 'worker-1'):
                pass  # the owner admits its own nested act, without opening the lock again
            seen = []

            def other_thread():
                seen.append(post.admission_owner(runtime, 'worker-1'))
                try:
                    with post.admission(runtime, 'worker-1'):
                        seen.append('entered')
                except ship_locks.Busy:
                    seen.append('busy')
            thread = threading.Thread(target=other_thread)
            thread.start()
            thread.join()
            assert seen == [None, 'busy'], seen
        assert post.admission_owner(runtime, 'worker-1') is None
    seat = fresh(ship, 'worker-1', tmux)
    with pytest.raises(ShipError, match='must run inside its transition; nothing was ended'):
        seat._admit_transition()


def test_a_post_sent_while_the_transition_holds_admission_is_saved_once(drydock, tmux, monkeypatch, request):
    """A message posted to the seat while its relaunch holds admission waits, then is saved exactly once: carried in
    the new opening or left open for delivery, never lost and never twice."""
    assert ship_locks.WAIT == 30
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    real_up = seatmod.Seat._up
    posted = {}

    def up(self, *args, **kwargs):  # the new launch decision, admission held: another process posts now
        posted['sender'] = Sender(request, ship.runtime, 'captain', 'worker-1', 'A made-up late order')
        posted['launch'] = time.monotonic()
        return real_up(self, *args, **kwargs)
    monkeypatch.setattr(seatmod.Seat, '_up', up)
    fresh(ship, 'worker-1', tmux).restart()
    message_id, saved = posted['sender'].saved()
    assert saved >= posted['launch']
    stored = [m for m in post.Store(ship.runtime).all() if m.body == 'A made-up late order']
    assert len(stored) == 1 and stored[0].id == message_id, stored
    fresh(ship, 'worker-1', tmux).down()


# The fault itself: the post becomes busy AFTER the old program was ended (yesterday's matrix injection). Main leaves
# the seat down after the bounded wait; here the transition already owns admission, so nothing can take it between.

TRY_HOLD = '''import sys
from pathlib import Path
from quarterdeck import post, ship_locks
try:
    with post.admission(Path(sys.argv[1]), sys.argv[2], wait=0):
        print('held', flush=True)
        sys.stdin.read()
except ship_locks.Busy:
    print('busy', flush=True)
'''


@pytest.mark.parametrize('route', ROUTES)
def test_nothing_can_take_the_post_between_the_stop_and_the_new_launch(drydock, tmux, monkeypatch, route):
    monkeypatch.setattr(ship_locks, 'WAIT', 3.0)
    ship = ship_for(drydock, 'failover' if route == 'service failover' else ('desk' if route == 'desk restart' else 'crew'))
    name = 'desk' if route == 'desk restart' else 'worker-1'
    seat = fresh(ship, name, tmux)
    start_with_open_work(seat)
    old = seat.launched()
    holders, tried = [], []
    real = seatmod.Seat._relaunch_down

    def down(self):
        proof = real(self)
        if not tried:
            holder = subprocess.Popen([sys.executable, '-c', TRY_HOLD, str(self.ship.runtime), self.name],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            tried.append(holder.stdout.readline().strip())
            holders.append(holder)
        return proof
    monkeypatch.setattr(seatmod.Seat, '_relaunch_down', down)
    try:
        raised, seconds, holds = run_route(route, fresh(ship, name, tmux), ship, tmux, monkeypatch)
    finally:
        for holder in holders:
            if holder.poll() is None:
                holder.stdin.close()
                holder.wait(timeout=BOUND)
    after = fresh(ship, name, tmux)
    print(f'\nMIDWAY {route}: tried={tried} raised={raised!r} seconds={seconds} holds={holds} up={after.is_up} '
          f'old_alive={process_identity(old.pid) is not None}')
    assert tried == ['busy'], f'{route}: a holder took the post between the stop and the new launch: {raised}'
    assert raised is None and after.is_up and after.launched().pid != old.pid, (raised, holds)
    after.down()


# Each further route, a post busy from its start: nothing is ended.

FURTHER = {
    'pin restart': lambda seat: seat.restart(strict=(seat.spec.harness, '0' * 64)),  # admitted before its check
    'off-wall restart': lambda seat: (setattr(seat, '_off_wall_destination', lambda: ('fake-b', 'walled')),
                                      seat.restart())[1],
    'pool move (failover_to)': lambda seat: seat.failover_to('fake-b'),
    'fresh-handoff start (_fresh)': lambda seat: _locked(seat, seat._fresh),
    'pool fresh (_fresh_on_pool)': lambda seat: _locked(seat, lambda: seat._fresh_on_pool('fake-b')),
}


def _locked(seat, call):
    with seat._lifecycle():
        return call()


@pytest.mark.parametrize('route', sorted(FURTHER))
def test_each_further_route_ends_nothing_on_a_busy_post(drydock, tmux, monkeypatch, route):
    monkeypatch.setattr(ship_locks, 'WAIT', SHORT)
    ship = ship_for(drydock, 'failover')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    before = snapshot(seat, tmux)
    holder = Holder(ship.runtime, 'worker-1')
    try:
        with pytest.raises(ShipError) as refused:
            FURTHER[route](fresh(ship, 'worker-1', tmux))
        after = snapshot(fresh(ship, 'worker-1', tmux), tmux)
    finally:
        holder.release()
    assert NOTHING_ENDED in str(refused.value), str(refused.value)
    assert after == before, route
    fresh(ship, 'worker-1', tmux).down()


# A failure with the admission held: the route fails as it does today, and the admission is released with it.

def _free(runtime, name):
    probe = subprocess.run([sys.executable, '-c', TRY_HOLD.replace("sys.stdin.read()", "pass"), str(runtime), name],
                           capture_output=True, text=True, timeout=BOUND)
    return probe.stdout.strip() == 'held'


@pytest.mark.parametrize('point', ['record link', 'carriage', 'window', 'after the launch is recorded'])
def test_a_failure_while_admission_is_held_releases_it(drydock, tmux, monkeypatch, point):
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    failing = {'record link': ('quarterdeck.pending_lifecycle', 'link_launch_record'),
               'carriage': ('quarterdeck.seat', 'Seat.carriage'),
               'window': ('quarterdeck.seat', 'Seat._open_window'),
               'after the launch is recorded': ('quarterdeck.brief_change', 'mark')}[point]
    import importlib
    module = importlib.import_module(failing[0])
    owner, _, attribute = failing[1].rpartition('.')
    target = getattr(module, owner) if owner else module

    def fail(*args, **kwargs):
        raise ShipError(f'made-up failure at {point}')
    monkeypatch.setattr(target, attribute, fail)
    try:
        fresh(ship, 'worker-1', tmux).restart()
    except (ShipError, OSError):
        pass
    monkeypatch.undo()
    assert _free(ship.runtime, 'worker-1'), f'the admission was released after a failure at {point}'
    after = fresh(ship, 'worker-1', tmux)
    if after.is_up:
        after.down()


def test_an_admission_holder_that_dies_frees_the_post(drydock, tmux, monkeypatch):
    monkeypatch.setattr(ship_locks, 'WAIT', 10.0)
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    holder = Holder(ship.runtime, 'worker-1')
    try:
        with on_contention(ship.runtime, 'worker-1', holder.process.kill):
            proof = fresh(ship, 'worker-1', tmux).restart()
        assert holder.process.wait(timeout=BOUND) < 0  # the holder died without releasing the lock
    finally:
        holder.release()
    assert 'resumed' in proof and fresh(ship, 'worker-1', tmux).is_up, proof
    fresh(ship, 'worker-1', tmux).down()


# What a person sees from the real CLI, with no service running: its exit, its words, the seat as it was.

@pytest.mark.parametrize('command', ['restart', 'fresh'])
def test_the_cli_says_nothing_was_ended(drydock, tmux, command):
    import os
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    before = snapshot(seat, tmux)
    holder = Holder(ship.runtime, 'worker-1')
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_SHIP=str(ship.folder), QD_TMUX_SOCKET=tmux.socket)
    qd = Path(sys.executable).parent / 'qd'
    try:
        done = busy_cli([str(qd), command, 'worker-1'], env)
        after = snapshot(fresh(ship, 'worker-1', tmux), tmux)
    finally:
        holder.release()
    print(f'\nCLI qd {command}: exit={done.returncode} stdout={done.stdout!r} stderr={done.stderr!r}')
    assert done.returncode == 2 and done.stdout == '', (done.returncode, done.stdout, done.stderr)
    assert done.stderr == f'qd: worker-1: {DIRECT}\n', done.stderr
    assert after == before
    fresh(ship, 'worker-1', tmux).down()


def test_how_long_a_restart_holds_the_post(drydock, tmux, monkeypatch, capsys):
    """Measured, not bounded: the admission's hold from its taking to the new launch's record, for one restart."""
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    marks = {}
    real_admit, real_recorded = seatmod.Seat._admit_transition, seatmod.Seat._launch_recorded

    def admit(self):
        marks.setdefault('taken', time.monotonic())
        return real_admit(self)

    def recorded(self):
        marks.setdefault('released', time.monotonic())
        return real_recorded(self)
    monkeypatch.setattr(seatmod.Seat, '_admit_transition', admit)
    monkeypatch.setattr(seatmod.Seat, '_launch_recorded', recorded)
    began = time.monotonic()
    fresh(ship, 'worker-1', tmux).restart()
    ended = time.monotonic()
    with capsys.disabled():
        print(f"\nHOLD restart: admission held {marks['released'] - marks['taken']:.2f} s of a {ended - began:.2f} s restart")
    assert marks['released'] >= marks['taken']
    fresh(ship, 'worker-1', tmux).down()



# The service pass skips a seat whose post is held, after a short wait, and the move it held really happens next.

def _service(ship, tmux, monkeypatch, spent=True):
    monkeypatch.setattr(quota, 'refresh', lambda *a: None)
    monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
    svc = Service(ship, tmux)
    if spent:
        now = post.now()
        for name, used in (('fake', 1.0), ('fake-b', 0.0)):
            svc.ledger.record_usage(name, Usage((Window('5h', used, now + timedelta(hours=1)),), now))
        svc.account()
    return svc


def test_a_service_pass_skips_a_held_seat_quickly_and_moves_it_on_the_next_pass(drydock, tmux, monkeypatch):
    monkeypatch.setattr(post, 'PASS_WAIT', SHORT)
    ship = ship_for(drydock, 'failover')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    post.Store(ship.runtime).new('order', 'captain', 'worker-1', 'A made-up order to deliver')
    svc = _service(ship, tmux, monkeypatch)
    holder = Holder(ship.runtime, 'worker-1')
    try:
        began = time.monotonic()
        svc._tick()
        took = time.monotonic() - began
        holds = {f'{k[0]}/{k[1]}': v for k, v in svc.__dict__.get('seat_holds', {}).items()}
        after = fresh(ship, 'worker-1', tmux)
        assert after.launched() == old and after.is_up, 'nothing was ended'
    finally:
        holder.release()
    print(f'\nPASS held seat: {took:.2f} s; holds {holds}')
    assert took < 2 * post.PASS_WAIT + 5, f'a pass waited {took:.1f} s on one held seat'
    assert holds.get('worker-1/pool move') == MOVE_HELD, holds
    try:
        svc._tick()  # the next pass: the move is still due and its post is free
        moved = fresh(ship, 'worker-1', tmux)
        assert moved.is_up and moved.launched().pid != old.pid and moved.pool.name == 'fake-b', moved.launched()
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def test_a_post_waits_through_a_long_hold_and_is_saved_once(drydock, tmux, request):
    """The sender still hits the held lock past the ordinary deadline and then saves exactly once."""
    ship = ship_for(drydock, 'crew')
    holder = Holder(ship.runtime, 'worker-1')
    try:
        sender = Sender(request, ship.runtime, 'captain', 'worker-1', 'A made-up order after a long hold',
                        after=SHORT * 35 / 30)
        releasing = time.monotonic()
    finally:
        holder.release()
    message_id, saved = sender.saved()
    assert saved >= releasing
    stored = [m for m in post.Store(ship.runtime).all() if m.body == 'A made-up order after a long hold']
    assert [m.id for m in stored] == [message_id]


def test_ownership_does_not_outlive_its_scope(drydock, tmux):
    import contextvars
    ship = ship_for(drydock, 'crew')
    runtime = ship.runtime
    later = []
    with post.own_admission(runtime, 'worker-1') as owner:
        context = contextvars.copy_context()  # a callback or helper thread that captured the scope's context
    assert not owner.owns(runtime, 'worker-1') and post.admission_owner(runtime, 'worker-1') is None
    thread = threading.Thread(target=lambda: later.append(context.run(post.admission_owner, runtime, 'worker-1')))
    thread.start()
    thread.join()
    assert later == [None], 'a context captured inside the scope owns nothing after it'


def test_no_other_transition_can_act_between_the_early_release_and_the_end_of_the_start(drydock, tmux, monkeypatch):
    """The admission is released once the new launch is recorded, but the lifecycle claim is held to the end of the
    start: another restart (another process) cannot end the new program meanwhile. Main's claim does the same."""
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    real = seatmod.Seat._launch_recorded
    seen = []

    def recorded(self):
        real(self)
        probe = subprocess.run([sys.executable, '-c', (
            'import sys; from pathlib import Path; from quarterdeck import lifecycle\n'
            'try:\n'
            '    with lifecycle.claim(Path(sys.argv[1]), "worker-1", wait=0): print("claimed")\n'
            'except lifecycle.Busy: print("busy")'), str(ship.runtime)], capture_output=True, text=True, timeout=BOUND)
        seen.append(probe.stdout.strip())
    monkeypatch.setattr(seatmod.Seat, '_launch_recorded', recorded)
    fresh(ship, 'worker-1', tmux).restart()
    assert seen == ['busy'], seen
    fresh(ship, 'worker-1', tmux).down()
