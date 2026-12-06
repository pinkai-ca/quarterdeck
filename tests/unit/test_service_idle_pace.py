"""Generated service passes and real arrival events, with an injected scheduling clock."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import service as servicemod, service_status, service_wait, ship
from quarterdeck.service import RelaunchRetry, Service


class Finished(BaseException):
    pass


class DormantThread:
    def __init__(self, **kwargs):
        pass

    def start(self):
        pass

    def join(self, **kwargs):
        pass


class Clock:
    now = 0.0

    def __init__(self):
        self.waits = []
        self.arrival = None

    def wait(self, seconds, *, paced=False):
        self.waits.append((self.now, seconds, paced))
        if self.arrival is not None and self.now <= self.arrival <= self.now + seconds:
            self.now, self.arrival = self.arrival, None
            return True
        self.now += seconds
        return False


@pytest.fixture
def loop(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\ncode="checkout"\ntick=1\n')
    svc = Service(ship.load(tmp_path), SimpleNamespace(clients_attached=lambda _: False))
    clock = Clock()
    monkeypatch.setattr(servicemod.time, 'monotonic', lambda: clock.now)
    monkeypatch.setattr(servicemod.threading, 'Thread', DormantThread)
    svc.drain_accounting = lambda: None
    svc.next_status = float('inf')
    starts = []

    def run(*passes):
        def tick():
            starts.append(clock.now)
            if len(starts) > len(passes):
                raise Finished
            svc.pass_had_work = False
            passes[len(starts) - 1]()

        svc.tick = tick
        with pytest.raises(Finished):
            svc.run()
        return starts

    yield svc, clock, run
    svc.lock.close()
    svc.ledger.close()


def generated_waiter(monkeypatch, clock, *, token=True):
    waiter = SimpleNamespace(pace=lambda: None, coverage=lambda: token, refresh=lambda _: None,
                             wait=clock.wait, close=lambda: None)
    monkeypatch.setattr(service_wait, 'Arrivals', lambda _: waiter)
    return waiter


@pytest.mark.parametrize(('active', 'start'), [(2.0, 10.0), (9.7, 10.7)])
def test_quiet_pass_uses_start_plus_pace_or_later_tick(loop, monkeypatch, active, start):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    assert run(lambda: clock.wait(active)) == pytest.approx([0, start])


def test_rest_ends_immediately_on_arrival(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    clock.arrival = 3.25
    assert run(lambda: None) == [0, 3.25]


def test_due_retry_keeps_its_own_pass_deadline(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)

    seat = SimpleNamespace(name='worker', ship=svc.ship, launched=lambda: None,
                           pool='pool', spec='worker', session=SimpleNamespace(human=False))
    inputs = (svc._relaunch_inputs(seat), None, False)
    svc.relaunch_retries = {('worker', 'retry'): RelaunchRetry(inputs, 3.25, False)}

    def pass_seeing_retry():
        svc._automatic_transition(seat, 'retry', lambda: pytest.fail('retry not due during this pass'))

    assert run(pass_seeing_retry) == [0, 3.25]


def test_withheld_screen_retry_keeps_tick(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    svc.withheld['message', 'worker'] = 'same screen'
    monkeypatch.setattr(servicemod, 'Door',
                        lambda _: SimpleNamespace(screen=lambda: SimpleNamespace(text='same screen')))

    def pass_seeing_withheld():
        assert not svc._due(SimpleNamespace(id='message'), SimpleNamespace(name='worker'))

    assert run(pass_seeing_withheld) == [0, 1]


def test_unproved_watcher_keeps_configured_tick(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock, token=None)
    svc.ship = replace(svc.ship, tick=1.75)
    assert run(lambda: None) == [0, 1.75]


def test_status_wake_runs_publication_and_uses_original_rest(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    monkeypatch.setattr(service_status, 'inputs', lambda _: ())
    svc.tmux.clients_attached = lambda _: True
    svc.next_status, svc.status_checked, svc.status_refresh = 2.5, 0, 2.5
    svc.status_inputs = ((), (), None)
    published = []

    def publish():
        published.append(clock.now)
        clock.now += 0.2

    svc.publish_status = publish
    assert run(lambda: None) == [0, 10]
    assert published == [2.5]
    assert clock.waits[-1][0] + clock.waits[-1][1] == 10


def test_rest_rechecks_deadline_after_status(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    svc.next_status = 2

    def status():
        service_wait.defer(svc, at=2.75)
        svc.next_status = 4

    svc.status_due = status
    assert run(lambda: service_wait.defer(svc, at=7)) == [0, 2.75]


@pytest.mark.parametrize(('due', 'wake'), [(4.0, 1.0), (0.65, 0.65)])
def test_live_lifecycle_hold_keeps_tick_even_with_a_future_retry(loop, monkeypatch, due, wake):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    seat = SimpleNamespace(name='worker', ship=svc.ship, launched=lambda: None,
                           pool='pool', spec='worker', session=SimpleNamespace(human=False))
    inputs = (svc._relaunch_inputs(seat), None, False)
    svc.relaunch_retries = {('worker', 'retry'): RelaunchRetry(inputs, due, False)}
    svc.seat_hold('retry', seat, 'transition in progress')

    def pass_seeing_hold():
        svc._automatic_transition(seat, 'retry', lambda: pytest.fail('retry not due during this pass'))

    assert run(pass_seeing_hold) == [0, wake]


def test_pending_tick_serves_status_and_preserves_earlier_duty(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    svc.next_status = 0.2
    observed = []

    def status():
        observed.append(clock.now)
        svc.next_status += 0.4

    def pass_seeing_pending():
        service_wait.defer(svc)
        service_wait.defer(svc, at=0.8)

    svc.status_due = status
    assert run(pass_seeing_pending) == [0, 0.8]
    assert observed == pytest.approx([0.2, 0.6])


def test_status_can_end_rest_when_pending_is_observed(loop, monkeypatch):
    svc, clock, run = loop
    generated_waiter(monkeypatch, clock)
    svc.next_status = 3
    svc.status_due = lambda: service_wait.defer(svc)
    assert run(lambda: None) == [0, 3]


@pytest.mark.parametrize('event', ['request', 'store', 'drop', 'follow', 'watch-lost', 'overflow', 'read-error'])
def test_actual_service_arrival_event_and_fallback(loop, monkeypatch, event):
    svc, clock, run = loop
    requests = svc.runtime / 'requests'
    requests.mkdir(exist_ok=True)
    follow = svc.runtime / 'locks/follow'
    svc.follow_windows = SimpleNamespace(directory=follow)
    real_select = service_wait.select.select
    real_read = service_wait.os.read
    injected = False
    active_waiter = []
    overflow_sent = False

    def select_with_clock(fds, write, errors, timeout):
        nonlocal injected
        if clock.now == 1 and timeout > 1 and not injected:
            injected = True
            clock.now += 0.25
            targets = {'request': requests / 'generated.json', 'store': svc.store.dir / 'generated.json',
                       'drop': svc.runtime / 'post/drop/worker/generated.json', 'follow': follow / 'intent.json'}
            if event in targets:
                target = targets[event]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('{}')
            elif event == 'watch-lost':
                requests.rename(requests.with_name('old-requests'))
                requests.mkdir(exist_ok=True)
            else:
                return fds, (), ()
        ready = real_select(fds, write, errors, 0)
        if not ready[0]:
            clock.now += timeout
        return ready

    def read(fd, size):
        nonlocal overflow_sent
        if injected and active_waiter and fd == active_waiter[0].fd:
            if event == 'read-error':
                raise OSError('generated read error')
            if event == 'overflow' and not overflow_sent:
                overflow_sent = True
                return service_wait.EVENT.pack(-1, service_wait.OVERFLOW, 0, 0)
        return real_read(fd, size)

    original = service_wait.Arrivals

    def record_waiter(runtime):
        waiter = original(runtime)
        active_waiter.append(waiter)
        return waiter

    monkeypatch.setattr(service_wait, 'Arrivals', record_waiter)
    monkeypatch.setattr(service_wait.select, 'select', select_with_clock)
    monkeypatch.setattr(service_wait.os, 'read', read)
    monkeypatch.setattr(service_wait.time, 'sleep', lambda seconds: clock.wait(seconds))

    def quiet():
        pass

    # A newly reachable child is covered by its parent immediately. The change
    # to the registrations still takes one ordinary tick to prove continuity.
    next_pass = 11.25 if event == 'request' else 2.25
    following = next_pass + (1 if event == 'read-error' else 10)
    assert run(quiet, quiet, quiet, quiet) == [0, 1, 1.25, next_pass, following]
    assert injected
