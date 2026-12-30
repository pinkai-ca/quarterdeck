"""Lock first, the waits: what a busy post does to a post, a service pass and the acts that wait on it.

A real process holds one seat's post admission. ``qd post`` saves a drop at once and the service files it once, after
the hold; the service's own saves wait one deadline for all their parties; and an automatic act or a request that met
the busy post ended nothing, is not used up, and is tried again on the next pass. Stand-ins only: no real seat, queue,
post, key or provider; every tmux server is the test's own.
"""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from quarterdeck import cli, idle, post, quota, refusal, request_queue, ship_locks
from quarterdeck import ship as shipmod
from quarterdeck.seat import BusyHeld, TransitionBusy
from quarterdeck.service import REQUEST_BUSY, Service
from .lock_waits import BOUND, SHORT, Sender, busy_cli, on_contention
from .test_lock_first_admission import DIRECT, NOTHING_ENDED, Holder, fresh, ship_for, start_with_open_work
from .waiting import wait_for
from tests.sender import at_terminal, seat_named

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FRESH_HELD = ('its post is busy for the moment, so nothing was ended; the next pass tries again if the fresh start '
              'is still due')
RETURN_HELD = ('return to fake held: its post is busy for the moment, so nothing was ended; the next pass tries again '
               'if the return is still due')


@pytest.fixture(autouse=True)
def short_pass(monkeypatch):
    assert post.PASS_WAIT == 1
    monkeypatch.setattr(post, 'PASS_WAIT', SHORT)


def _cli(monkeypatch, ship, tmux):
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.delenv('QD_SEAT', raising=False)
    at_terminal(monkeypatch)  # the person's own terminal


def _qd(capsys, *argv):
    """qd in this process; a --from that names a seat is that seat's own post (tests.sender.seat_named)."""
    began = time.monotonic()
    with seat_named(argv):
        code = cli.main(list(argv))
    out = capsys.readouterr()
    assert code == 0, out.err
    return out.out.strip(), time.monotonic() - began


def _service(ship, tmux, monkeypatch):
    monkeypatch.setattr(quota, 'refresh', lambda *a: None)
    monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
    return Service(ship, tmux)


def _stored(ship, body):
    return [m for m in post.Store(ship.runtime).all() if m.body.strip() == body]


def _pass(svc, step):
    began = time.monotonic()
    with post.service_pass():
        step()
    return time.monotonic() - began


def _nowhere(ship):
    """The sentence a person's command adds appears in no file of the ship: no hold, request, status or log."""
    found = [str(p) for p in ship.runtime.rglob('*') if p.is_file() and not p.is_symlink()
             and b'Earlier steps of this command' in p.read_bytes()]
    assert found == [], found


def _holds(svc):
    return {f'{k[0]}/{k[1]}': v for k, v in svc.__dict__.get('seat_holds', {}).items()}


def test_qd_post_to_a_busy_seat_is_saved_at_once_and_filed_once_in_order(drydock, tmux, monkeypatch, capsys):
    ship = ship_for(drydock, 'crew')
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    bodies = [f'Made-up order {n} to a busy seat' for n in range(3)]
    # Force the walk to span slices even on a quiet machine.
    svc.drop_filer.operations = 1

    def scan():
        for _ in range(100):  # safety bound for four drops, not a count of slices needed to file them
            svc.file_drops()
            if svc.drop_filer.steps is None:
                return
        pytest.fail('filing scan did not finish')

    # Observe the wait requested from the real lock, independent of scheduling delays.
    waits, held = [], ship_locks.held
    busy_lock = post._admission_lock(ship.runtime, 'worker-1')

    def observe(lock, what, **kwargs):
        if lock == busy_lock:
            waits.append(kwargs['wait'])
        return held(lock, what, **kwargs)

    monkeypatch.setattr(ship_locks, 'held', observe)
    try:
        holder = Holder(ship.runtime, 'worker-1')
        try:
            for body in bodies:
                out, _ = _qd(capsys, 'post', 'order', '--from', 'captain', '--to', 'worker-1', body)
                assert out.startswith('Posted '), out
            assert not waits, 'saving a drop does not wait for the busy seat'
            _qd(capsys, 'post', 'order', '--from', 'desk', '--to', 'captain', 'Made-up order to a free seat')
            with post.service_pass():
                scan()
                assert len(_stored(ship, 'Made-up order to a free seat')) == 1
                scan()
            assert waits == [post.PASS_WAIT, 0], 'the busy seat costs one share across the pass'
            assert all(not _stored(ship, body) for body in bodies), 'nothing to the busy seat is filed meanwhile'
            assert not list(post._hold_dir(ship.runtime).glob('*.json')), 'a busy post is no refusal of the drop'
        finally:
            holder.release()
        for _ in range(2):  # the first complete scan files all three, the second files nothing again
            _pass(svc, scan)
            assert len(_stored(ship, 'Made-up order to a free seat')) == 1
            assert [len(_stored(ship, body)) for body in bodies] == [1, 1, 1]
        inbox = [m.body.strip() for m in post.Store(ship.runtime).for_seat('worker-1') if m.body.strip() in bodies]
        assert inbox == bodies, 'the busy seat reads them in the order they were posted'
    finally:
        svc.ledger.close()


def test_a_closing_report_waits_for_both_seats_and_closes_once(drydock, tmux, monkeypatch, capsys):
    ship = ship_for(drydock, 'crew')
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    order = post.Store(ship.runtime).new('order', 'captain', 'worker-1', 'Made-up order to close')
    try:
        holder = Holder(ship.runtime, 'captain')  # the report's addressee; its sender's post is free
        try:
            out, took = _qd(capsys, 'post', 'report', '--from', 'worker-1', '--re', order.id, 'Made-up closing report')
            assert out.startswith('Posted ') and took < 10
            _pass(svc, svc.file_drops)
            assert not _stored(ship, 'Made-up closing report') and post.Store(ship.runtime).is_open(order)
        finally:
            holder.release()
        _pass(svc, svc.file_drops)
        _pass(svc, svc.file_drops)
        assert len(_stored(ship, 'Made-up closing report')) == 1
        assert not post.Store(ship.runtime).is_open(order)
    finally:
        svc.ledger.close()


def test_a_group_post_with_one_busy_member_waits_that_hold_and_files_each_copy_once(drydock, tmux, monkeypatch,
                                                                                    capsys):
    file = drydock / 'ship.toml'
    file.write_text(file.read_text() + '\n[groups.reviewers]\nlead = "captain"\nmembers = ["worker-1"]\n')
    ship = shipmod.load(drydock)
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'worker-1')
        try:
            out, took = _qd(capsys, 'post', 'order', '--from', 'desk', '--to', 'reviewers', 'Made-up group order')
            assert out.startswith('Posted ') and took < 10

            def both():
                svc.file_drops()
                svc.groups()

            # A group's own save must wait beyond the service pass's ordinary share.
            with on_contention(ship.runtime, 'worker-1', holder.release, after=post.PASS_WAIT):
                took = _pass(svc, both)
        finally:
            holder.release()
        copies = _stored(ship, 'Made-up group order')
        assert sorted(m.to for m in copies) == ['captain', 'worker-1'], [(m.id, m.to) for m in copies]
        assert post.PASS_WAIT <= took < 10 + 2 * post.PASS_WAIT, took
        _pass(svc, both)
        assert len(_stored(ship, 'Made-up group order')) == 2, 'each copy is filed once'
        assert not list(post._hold_dir(ship.runtime).glob('*.json')), 'no hold names the busy post as a refusal'
        holder = Holder(ship.runtime, 'worker-1')  # the group's own step, its notice frozen under every member's post
        try:
            _pass(svc, svc.groups)
            assert not list((ship.runtime / 'post/group-holds').glob('*.json')), 'a busy member is no group fault'
        finally:
            holder.release()
    finally:
        svc.ledger.close()


def test_several_service_saves_in_one_pass_wait_one_hold_not_one_each(drydock, tmux):
    ship = ship_for(drydock, 'crew')
    store = post.Store(ship.runtime)
    holder = Holder(ship.runtime, 'worker-1')
    try:
        began = time.monotonic()
        with post.service_pass(), on_contention(ship.runtime, 'worker-1', holder.release, after=post.PASS_WAIT):
            for n in range(3):
                store.new('report', post.SHIP, 'worker-1', f'Made-up notice {n}')
        assert post.PASS_WAIT <= time.monotonic() - began < 10
    finally:
        holder.release()
    assert [len(_stored(ship, f'Made-up notice {n}')) for n in range(3)] == [1, 1, 1]


def test_one_deadline_covers_every_party_of_a_save(drydock, tmux, monkeypatch):
    assert post.POST_WAIT == 90
    monkeypatch.setattr(post, 'POST_WAIT', 3 * SHORT)
    ship = ship_for(drydock, 'crew')
    store = post.Store(ship.runtime)
    order = store.new('order', 'captain', 'worker-1', 'Made-up opening order')
    holders = [Holder(ship.runtime, 'worker-1'), Holder(ship.runtime, 'captain')]
    try:
        began = time.monotonic()
        with pytest.raises(ship_locks.Busy):
            store.new('order', 'captain', 'worker-1', 'Made-up order between two held seats')
        assert post.POST_WAIT <= time.monotonic() - began < 5

        # An order takes only its recipient. A closing report really takes both parties. Spend part of
        # its deadline on captain, then check the remaining budget at the still-held worker.
        waits, held = [], ship_locks.held

        def observe(lock, what, **kwargs):
            if lock.parent.name == 'admission':
                waits.append((what, kwargs['wait']))
                if what == 'captain: post admission':
                    # Release on entry to the first lock, before its own clock starts. Even a long
                    # deschedule here must be charged to the shared deadline.
                    holders[1].release()
            return held(lock, what, **kwargs)

        monkeypatch.setattr(ship_locks, 'held', observe)
        with pytest.raises(ship_locks.Busy, match='worker-1: post admission'):
            store.new('report', 'worker-1', 'captain', 'Made-up closing report', re=order.id)
        assert [what for what, _ in waits] == ['captain: post admission', 'worker-1: post admission']
        assert 0 <= waits[1][1] < waits[0][1] <= post.POST_WAIT
        assert store.is_open(order) and not _stored(ship, 'Made-up closing report')
    finally:
        for holder in holders:
            holder.release()
    assert not _stored(ship, 'Made-up order between two held seats'), 'never called sent unless saved'


@pytest.mark.parametrize('operation', ['restart', 'fresh'])
def test_a_queued_relaunch_on_a_busy_post_waits_and_applies_on_the_next_pass(drydock, tmux, monkeypatch, operation):
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    monkeypatch.setattr('quarterdeck.service.idle.reading', lambda *args, **kwargs: (None, None))
    svc = _service(ship, tmux, monkeypatch)
    path = request_queue.enqueue(ship.runtime, 'relaunch', dict(seat='worker-1', resume=operation == 'restart'),
                                 name='request-busy-0-zz')
    try:
        holder = Holder(ship.runtime, 'worker-1')
        try:
            _pass(svc, svc.requests)
            assert path.exists() and not path.with_suffix('.done').exists(), 'the request is not used up'
            [row] = request_queue.pending(ship.runtime, 'worker-1')
            assert (row['dimension'], row['reason'], row['claimed']) == ('post-busy', REQUEST_BUSY, False)
            _nowhere(ship)
            after = fresh(ship, 'worker-1', tmux)
            assert after.launched() == old and after.is_up, 'nothing was ended'
        finally:
            holder.release()
        _pass(svc, svc.requests)
        answer = path.with_suffix('.done').read_text()
        assert not answer.startswith('refused'), answer
        assert fresh(ship, 'worker-1', tmux).launched().pid != old.pid
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def test_an_after_order_fresh_start_on_a_busy_post_is_held_then_tried_on_the_next_pass(drydock, tmux, monkeypatch):
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    store = post.Store(ship.runtime)
    [opening] = [m for m in store.for_seat('worker-1') if m.kind == 'order']
    store.new('report', 'worker-1', opening.sender, 'Made-up report closing the order', re=opening.id)
    old = seat.launched()
    svc = _service(ship, tmux, monkeypatch)
    # Its readiness (main's own, re-read every pass) is taken as proved: what is measured is what a busy post does.
    monkeypatch.setattr(Service, '_fresh_after_order_ready', lambda self, seat: True)
    try:
        holder = Holder(ship.runtime, 'worker-1')
        try:
            _pass(svc, svc.fresh_after_order)
            after = fresh(ship, 'worker-1', tmux)
            assert after.launched() == old and after.is_up, 'nothing was ended'
            assert _holds(svc).get('worker-1/after-order fresh start') == f'after-order fresh start held: {FRESH_HELD}'
            _nowhere(ship)
        finally:
            holder.release()
        _pass(svc, svc.fresh_after_order)  # the next pass: still due, its post free
        moved = fresh(ship, 'worker-1', tmux)
        assert moved.is_up and moved.launched().pid != old.pid
        assert 'worker-1/after-order fresh start' not in _holds(svc)
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def test_a_refusal_fresh_start_on_a_busy_post_keeps_its_claim_and_is_tried_on_the_next_pass(drydock, tmux,
                                                                                          monkeypatch):
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    svc = _service(ship, tmux, monkeypatch)
    event = dict(stage='claimed', launch=refusal.launch_key(seat), quarantined=[], notices=[], reason=None)
    events = [event]
    try:
        holder = Holder(ship.runtime, 'worker-1')
        try:
            with post.service_pass():
                refusal.relaunch(svc, fresh(ship, 'worker-1', tmux), events, event)
            assert event['stage'] == 'claimed', 'not held, not used up'
            assert _holds(svc).get(f'worker-1/{refusal.FRESH_STEP}') == f'{refusal.FRESH_STEP} held: {FRESH_HELD}'
            _nowhere(ship)
            assert fresh(ship, 'worker-1', tmux).launched() == old
        finally:
            holder.release()
        with post.service_pass():
            refusal.relaunch(svc, fresh(ship, 'worker-1', tmux), events, event)
        assert event['stage'] == 'launched' and fresh(ship, 'worker-1', tmux).launched().pid != old.pid
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def test_a_return_held_by_a_busy_post_sets_no_cooldown_and_says_so(drydock, tmux, monkeypatch):
    """The return's own step weighs it again every pass; the busy case adds no cooldown that could skip one."""
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    svc = _service(ship, tmux, monkeypatch)
    calls = []

    def busy():
        calls.append(1)
        raise TransitionBusy('made-up busy')
    try:
        for _ in range(2):
            Service._automatic_transition(svc, seat, 'pool move', busy, target='fake', returning=True)
        assert len(calls) == 2, 'the second pass tried again at once'
        assert _holds(svc).get('worker-1/pool move') == RETURN_HELD
        assert isinstance(BusyHeld('return to fake', 'return'), TransitionBusy)
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('route', ['crew restart', 'desk restart', 'crew fresh', 'service failover'])
def test_inside_its_transition_a_route_waits_for_no_other_post(drydock, tmux, monkeypatch, route):
    """Every ship lock a route takes while it owns its seat's post is recorded: no other seat's post is among them,
    so a transition never waits for another post while holding its own."""
    from contextlib import contextmanager
    from .test_lock_first_admission import run_route
    name = 'desk' if route == 'desk restart' else 'worker-1'
    ship = ship_for(drydock, 'failover' if route == 'service failover' else ('desk' if name == 'desk' else 'crew'))
    seat = fresh(ship, name, tmux)
    start_with_open_work(seat)
    taken, real = [], ship_locks.held

    @contextmanager
    def held(lock, what, *args, **kwargs):
        owners = [o.seat for o in post._ADMISSION_OWNERS.get() if o.owns(o.runtime, o.seat)]
        if owners:
            taken.append((owners[0], what, kwargs.get('wait')))
        with real(lock, what, *args, **kwargs) as descriptor:
            yield descriptor
    monkeypatch.setattr(ship_locks, 'held', held)
    import fcntl
    import os
    import traceback
    flocks, real_flock = set(), fcntl.flock

    def flock(fd, operation):  # every file lock, ship_locks' own included, taken while the route owns its post
        if operation & (fcntl.LOCK_EX | fcntl.LOCK_SH) and any(o.owns(o.runtime, o.seat)
                                                              for o in post._ADMISSION_OWNERS.get()):
            caller = next(f for f in reversed(traceback.extract_stack()[:-1]) if 'ship_locks' not in f.filename)
            try:
                target = os.readlink(f'/proc/self/fd/{fd if isinstance(fd, int) else fd.fileno()}')
            except OSError:
                target = '?'
            flocks.add((Path(caller.filename).stem, caller.name, Path(target).parent.name + '/' + Path(target).name[:12],
                        bool(operation & fcntl.LOCK_NB)))
        return real_flock(fd, operation)
    monkeypatch.setattr(fcntl, 'flock', flock)
    try:
        raised, _, _ = run_route(route, fresh(ship, name, tmux), ship, tmux, monkeypatch)
        assert raised is None, raised
    finally:
        fresh(ship, name, tmux).down()
    print(f'\nLOCKS inside {route}: {sorted({what for _, what, _ in taken})}; file locks {sorted(flocks)}')
    assert taken, 'the recording saw the route'
    others = [what for owner, what, _ in taken if 'post admission' in what and not what.startswith(f'{owner}:')]
    assert others == [], others


from .test_down_proves_end import lingering  # noqa: E402,F401  (the stand-in program that is slow to end)


def test_a_post_during_a_slow_ending_restart_waits_out_the_hold_and_is_saved_once(lingering, monkeypatch, request):
    """Keep the old program alive through the first observation. The sender waits for the new launch."""
    from quarterdeck import seat as seatmod
    monkeypatch.setattr(seatmod, 'PROCESS_END_SECONDS', SHORT)
    monkeypatch.setattr(seatmod, 'RELAUNCH_END_SECONDS', 20.0)
    w = lingering
    old = w.start(conversation=True)
    real_admit, real_recorded = seatmod.Seat._admit_transition, seatmod.Seat._launch_recorded
    real_wait = seatmod.wait_for_end
    poster, events, launches = [], [], []

    def admit(self):
        real_admit(self)
        if not poster:
            poster.append(Sender(request, w.ship.runtime, 'desk', 'captain', 'Made-up order during a slow end'))
            events.append('contended')

    def wait(pid, start, seconds):
        if pid == old.pid and seconds != SHORT:
            assert events == ['contended', 'still alive']
            w.hung_up()  # the handler's own write: no clock bounds the wait
            assert poster[0].process.poll() is None
            w.allow_exit()
        ended = real_wait(pid, start, seconds)
        if pid == old.pid:
            events.append('ended' if ended else 'still alive')
        return ended

    def recorded(self):
        launches.append(time.monotonic())
        events.append('launch recorded')
        assert poster[0].process.poll() is None
        real_recorded(self)

    monkeypatch.setattr(seatmod.Seat, '_admit_transition', admit)
    monkeypatch.setattr(seatmod.Seat, '_launch_recorded', recorded)
    monkeypatch.setattr(seatmod, 'wait_for_end', wait)
    w.seat.restart()
    message_id, saved = poster[0].saved()
    assert saved >= launches[0]
    assert events == ['contended', 'still alive', 'ended', 'launch recorded']
    assert w.seat.is_up and w.seat.launched().pid != old.pid
    assert [m.id for m in _stored(w.ship, 'Made-up order during a slow end')] == [message_id]


def test_the_hands_route_ends_nothing_on_a_busy_post_and_starts_fresh_once_it_is_free(drydock, tmux):
    """A hand is started fresh by `qd fresh <hand>`, the command the pull-request screen and every seat use."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    file = drydock / 'ship.toml'
    file.write_text(file.read_text() + '\n[seats.hand-1]\nsession = "crew"\nrole = "hand"\nharness = "fake"\n'
                    'pool = "fake"\nmodel = "fake-1"\n')
    ship = shipmod.load(drydock)
    hand = fresh(ship, 'hand-1', tmux)
    start_with_open_work(hand)
    old = hand.launched()
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_SHIP=str(ship.folder), QD_TMUX_SOCKET=tmux.socket)
    qd = [str(Path(sys.executable).parent / 'qd'), 'fresh', 'hand-1']
    holder = Holder(ship.runtime, 'hand-1')
    try:
        busy = busy_cli(qd, env)
        after = fresh(ship, 'hand-1', tmux)
        assert after.launched() == old and after.is_up
    finally:
        holder.release()
    assert busy.returncode == 2 and busy.stderr == f'qd: hand-1: {DIRECT}\n', (busy.returncode, busy.stderr)
    done = subprocess.run(qd, env=env, capture_output=True, text=True, timeout=BOUND)
    try:
        assert done.returncode == 0, done.stderr
        assert fresh(ship, 'hand-1', tmux).launched().pid != old.pid
    finally:
        fresh(ship, 'hand-1', tmux).down()


def test_the_move_reader_names_a_busy_post_and_an_older_copy_falls_back_without_error(drydock, tmux, monkeypatch):
    from quarterdeck import move_hold
    ship = ship_for(drydock, 'failover')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    try:
        seat = fresh(ship, 'worker-1', tmux)
        move_hold.publish_wall(seat, move_hold.generation(seat), seat.pool.name, 'post-busy', target='fake-b')
        assert move_hold.wall_reading(seat) == (
            'move held for fake-b: its post is busy for the moment, so nothing was ended', True)
        older = {k: v for k, v in move_hold.SELECTED.items() if k != 'post-busy'}  # an older copy's map
        monkeypatch.setattr(move_hold, 'SELECTED', older)
        text, observed = move_hold.wall_reading(seat)
        assert observed is False and (text == move_hold.UNKNOWN or 'move decision unknown' in text), text
    finally:
        fresh(ship, 'worker-1', tmux).down()


def test_a_staged_fresh_start_on_a_busy_post_goes_back_to_waiting_and_starts_on_the_next_pass(drydock, tmux,
                                                                                            monkeypatch):
    from quarterdeck import fresh_handoff
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    svc = _service(ship, tmux, monkeypatch)
    try:
        staged = fresh_handoff.request(fresh(ship, 'worker-1', tmux), reason='Made-up reason', service=svc,
                                       immediate=False)
        assert staged.disposition == 'staged', staged
        waiting = fresh_handoff.load(ship.runtime, 'worker-1')
        assert waiting['phase'] == 'waiting'
        # Its handoff report and idle break (main's own readings) are taken as proved: what is measured is the busy.
        # The tick reads the one proof (_readiness, which _ready also returns), so that is the reading taken as proved.
        monkeypatch.setattr(fresh_handoff, '_readiness', lambda *args: fresh_handoff.Readiness((False, None)))
        holders, real_start = [], fresh_handoff._start

        def start(*args, **kwargs):  # the post is taken by another process after the claim, before the start
            if not holders:
                holders.append(Holder(ship.runtime, 'worker-1'))
                assert fresh_handoff.load(ship.runtime, 'worker-1')['phase'] == 'starting'
            return real_start(*args, **kwargs)
        monkeypatch.setattr(fresh_handoff, '_start', start)
        try:
            _pass(svc, svc.fresh_handoffs)
            assert holders, 'the start was reached'
            assert fresh_handoff.load(ship.runtime, 'worker-1') == waiting, 'back exactly as it was'
            assert _holds(svc).get('worker-1/fresh_handoffs') == f'fresh start held: {FRESH_HELD}'
            _nowhere(ship)
            assert not [m for m in post.Store(ship.runtime).all() if 'could not start' in m.body], 'no notice'
            after = fresh(ship, 'worker-1', tmux)
            assert after.launched() == old and after.is_up, 'nothing was ended'
        finally:
            for holder in holders:
                holder.release()
        _pass(svc, svc.fresh_handoffs)  # the next pass: still due, its post free
        assert fresh_handoff.load(ship.runtime, 'worker-1')['phase'] == 'done'
        assert fresh(ship, 'worker-1', tmux).launched().pid != old.pid
        assert 'worker-1/fresh_handoffs' not in _holds(svc)
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def test_a_finish_that_meets_a_busy_post_is_left_as_it_was_and_finished_on_the_next_pass(drydock, tmux,
                                                                                       monkeypatch):
    """The route's own refusal (TransitionBusy, raised by its admission before anything begins) is put in at the
    start the finish calls: the intent is put back exactly as it was read, and the next pass finishes it once."""
    from quarterdeck import relaunch_intent
    from quarterdeck import seat as seatmod
    from .test_relaunch_intent_finish import leave, phases, service
    ship = shipmod.load(drydock)
    worker = lambda name: seatmod.Seat(ship, ship.seat(name), tmux)  # noqa: E731
    leave(ship)
    before = relaunch_intent.path(ship.runtime, 'worker-1').read_bytes()
    real_up, calls = seatmod.Seat._up, []

    def up(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TransitionBusy(seatmod.BUSY_WORDS.format(seat=self.name))
        return real_up(self, *args, **kwargs)
    monkeypatch.setattr(seatmod.Seat, '_up', up)
    first = service(ship, worker)
    relaunch_intent.finish(first)
    assert phases(first) == ['finish-begin', 'finish-waits'], first.logs
    assert relaunch_intent.path(ship.runtime, 'worker-1').read_bytes() == before, 'not marked failed or finishing'
    assert relaunch_intent.status(ship) == [] or 'needs a human' not in ' '.join(relaunch_intent.status(ship))
    second = service(ship, worker)
    relaunch_intent.finish(second)
    try:
        assert phases(second) == ['finish-begin', 'finished'] and worker('worker-1').is_up
        assert not relaunch_intent.path(ship.runtime, 'worker-1').exists()
    finally:
        worker('worker-1').down()


def test_a_human_seat_on_a_busy_post_records_no_wake_failure(drydock, tmux, monkeypatch):
    from quarterdeck import human_wake
    ship = ship_for(drydock, 'desk')
    desk = fresh(ship, 'desk', tmux)
    start_with_open_work(desk)
    post.Store(ship.runtime).new('order', 'captain', 'desk', 'Made-up order waiting for the desk')
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'desk')
        try:
            _pass(svc, svc.deliveries)
        finally:
            holder.release()
        status = human_wake.status(fresh(ship, 'desk', tmux)) or ''
        assert 'failure' not in status, status
    finally:
        svc.ledger.close()
        fresh(ship, 'desk', tmux).down()


def test_a_busy_compaction_disarm_is_the_busy_transition_in_its_words(drydock, tmux, monkeypatch):
    from quarterdeck import compaction
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)

    def busy(*args, **kwargs):
        raise ship_locks.Busy('worker-1: post admission: lock synthetic.lock still held after 1s; skipped, tried again '
                              'later')
    monkeypatch.setattr(compaction, 'disarm', busy)
    with pytest.raises(TransitionBusy) as raised:
        seat._disarm_compaction()
    assert str(raised.value) == f'worker-1: {NOTHING_ENDED}'



def test_qd_up_of_a_down_seat_with_a_kept_launch_ends_on_the_whole_direct_line(drydock, tmux):
    """`qd up` of a seat on two pools whose program died, its launch kept: the start retires that launch, so it takes
    the post first; busy, it ends on the person's whole line, and the kept launch is as it was."""
    import os
    import signal
    import subprocess
    import sys
    from pathlib import Path
    ship = ship_for(drydock, 'failover')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    old = seat.launched()
    os.kill(old.pid, signal.SIGKILL)
    wait_for(lambda: not fresh(ship, 'worker-1', tmux).is_up, BOUND)
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_SHIP=str(ship.folder), QD_TMUX_SOCKET=tmux.socket)
    qd = [str(Path(sys.executable).parent / 'qd'), 'up', 'worker-1']
    holder = Holder(ship.runtime, 'worker-1')
    try:
        busy = busy_cli(qd, env)
        assert fresh(ship, 'worker-1', tmux).launched() == old, 'the kept launch is as it was'
    finally:
        holder.release()
    try:
        assert busy.returncode == 2 and busy.stderr == f'qd: worker-1: {DIRECT}\n', (busy.returncode, busy.stderr)
        _nowhere(ship)
        done = subprocess.run(qd, env=env, capture_output=True, text=True, timeout=BOUND)
        assert done.returncode == 0, done.stderr
        assert fresh(ship, 'worker-1', tmux).is_up
    finally:
        # The second qd up, a process of its own, also starts this ship's service, detached: no stub reaches it, so
        # that service is stopped here by its own ship's lock, whatever the test's outcome, and proved gone.
        from quarterdeck import servicectl
        try:
            fresh(ship, 'worker-1', tmux).down()
        finally:
            servicectl.stop(ship.runtime)
    assert not servicectl.alive(ship.runtime), 'no service of this ship is left'


def test_the_direct_line_names_retired_requests_after_it(drydock, tmux):
    from quarterdeck.seat import direct_busy
    error = TransitionBusy(f'worker-1: {NOTHING_ENDED}')
    assert direct_busy(error) == f'worker-1: {DIRECT}'
    error.retired = ['request-a', 'request-b']
    assert direct_busy(error) == f'worker-1: {DIRECT} Retired pending relaunch request(s): request-a, request-b.'
    assert BusyHeld('move to fake', 'move').args[0].endswith('if the move is still due'), 'an automatic hold'
