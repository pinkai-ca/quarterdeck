"""Lock first: a relaunch takes the seat's post admission before it ends anything, and a busy admission ends nothing.

The same file runs on main and here. Each case is its own drydock copy on a private tmux server, with the stand-in
program and a real process holding the seat's post admission before the route begins: on main, the route ends the
old program and then refuses at its carriage, the seat left down; here, the route refuses first, with the old pane,
program, launch and trusted files exactly as they were. Stand-ins only: no real seat, queue, post, key or provider.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import hashlib
import subprocess
import sys
import threading
import time

import pytest

from quarterdeck import lifecycle, post, quota, relaunch_intent, service_status, ship_locks
from quarterdeck import seat as seatmod
from quarterdeck import ship as shipmod
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from .test_launch_lifecycle import process_identity, windows
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

BOUND = 120  # seconds for a command or an awaited event to happen at all; never a measure of speed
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



NOTHING_ENDED = 'its post is busy, so nothing was ended; its program and window are as they were'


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
    monkeypatch.setattr(ship_locks, 'WAIT', 2.0)  # the bounded wait, shortened; one case below keeps the real 30 s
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
        assert holds == {'worker-1/pool move': 'move to fake-b held: its post is busy, so nothing was ended; '
                                               'retry delayed'}, holds
    else:
        assert raised is not None and NOTHING_ENDED in raised, raised
    try:
        fresh(ship, name, tmux).down()
    except ShipError:
        pass


def test_the_real_bound_ends_nothing_for_the_whole_wait(drydock, tmux):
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
    threading.Timer(1.0, holder.release).start()
    proof = fresh(ship, 'worker-1', tmux).restart()
    after = fresh(ship, 'worker-1', tmux)
    assert after.is_up and after.launched().pid != old.pid and 'resumed' in proof, proof
    after.down()


def test_ownership_is_this_transition_alone(drydock, tmux, monkeypatch):
    """Another thread, another seat, or no lifecycle claim: no owner; the lock is taken (and waited for) as always."""
    monkeypatch.setattr(ship_locks, 'WAIT', 0.5)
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


def test_a_post_sent_while_the_transition_holds_admission_is_saved_once(drydock, tmux, monkeypatch):
    """A message posted to the seat while its relaunch holds admission waits, then is saved exactly once: carried in
    the new opening or left open for delivery, never lost and never twice."""
    monkeypatch.setattr(ship_locks, 'WAIT', 30.0)
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    real_up = seatmod.Seat._up
    posted = {}

    def up(self, *args, **kwargs):  # the new launch decision, admission held: another process posts now
        done = subprocess.Popen([sys.executable, '-c', (
            'import sys; from pathlib import Path; from quarterdeck import post\n'
            'm = post.Store(Path(sys.argv[1])).new("order", "captain", "worker-1", "A made-up late order")\n'
            'print(m.id, flush=True)'), str(ship.runtime)], stdout=subprocess.PIPE, text=True)
        time.sleep(1.0)
        posted['waiting'] = done.poll() is None
        try:
            return real_up(self, *args, **kwargs)
        finally:
            posted['process'] = done
    monkeypatch.setattr(seatmod.Seat, '_up', up)
    fresh(ship, 'worker-1', tmux).restart()
    message_id = posted['process'].communicate(timeout=BOUND)[0].strip()
    assert posted['waiting'], 'the post waited while the transition held admission'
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
