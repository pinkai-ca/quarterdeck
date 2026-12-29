"""Synthetic card, user unit, media gate, health, clock and hands. No subprocess or device."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest

from quarterdeck import cli, lifecycle, local_engines, post, render_card, render_lend as lend, watch
from quarterdeck.caller_seat import Caller
from quarterdeck.ship import LocalEngine, LocalMedia, Pool, SeatSpec, Ship, ShipError
from .test_fresh_after_order import worker  # noqa: F401
from .test_pending_delivery import setup  # noqa: F401


def _token(number: int) -> str:
    """A synthetic id. Built here so the source holds no session-shaped literal."""
    return str(uuid.UUID(int=number))


GPU = 'GPU-' + _token(1)
ORIGIN = 'http://127.0.0.1:8123'
BOOT = _token(2)
DISPLAY = BOOT + ':1678'
ON = render_card.Observation('active', '10', 'a' * 32, True)
OFF = render_card.Observation('inactive', '0', '', False)


class World:
    def __init__(self, folder):
        pool = Pool('model', 'local', endpoint=ORIGIN + '/v1', start_gate=folder / 'gate', start_gate_card=1)
        seats = {name: SeatSpec(name, 'crew', name, 'fake', ('model',) if name == 'hand' else ())
                 for name in ('media', 'operations', 'systems', 'hand', 'worker')}
        self.ship = Ship(folder, 'example', 'operator', folder, {'model': pool}, {}, seats,
                         local_engines=(LocalEngine('model', 'model.service', ORIGIN, 'alpha'),),
                         local_media=LocalMedia('/synthetic/reader', (('alpha', GPU),)))
        self.now = 1000
        self.until = datetime.fromtimestamp(1100, timezone.utc).isoformat()
        self.actions = []
        self.card = ON
        self.gate = 'free'
        self.health = self.free = True
        self.idle = lambda ship, binding: True
        self.on_tick = lambda: None

    def command(self, caller=Caller('terminal')):
        return lend.Command(lambda: self.ship, caller, hardware=self, idle=self.idle,
                            wall=lambda: self.now, clock=lambda: self.now, sleep=self.sleep)

    def start(self, **kwargs):
        return self.command().run('start', 'model', self.until, **kwargs)

    def end(self, **kwargs):
        return self.command().run('end', 'model', **kwargs)

    def state(self):
        return lend.read(self.ship.runtime)

    def sleep(self, seconds):
        self.now += seconds
        self.on_tick()

    def observe(self, binding, ambient):
        assert (binding.index, binding.uuid) == (1, GPU)
        return self.card

    def media(self, source, binding):
        assert source() == self.ship and binding.reader == '/synthetic/reader'
        return self.gate

    def quiet(self, binding):
        return self.free

    def healthy(self, binding):
        assert self.state() is not None
        return self.health

    def change(self, binding, action):
        assert binding.unit == 'model.service'
        assert self.state().phase == {'stop': 'stopping', 'start': 'starting'}[action]
        self.actions.append(action)
        self.card = OFF if action == 'stop' else ON


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.mark.parametrize('role', ('media', 'operations', 'systems'))
def test_command_from_the_declared_role(world, role):
    args = cli.build_parser().parse_args(['render-lend', 'start', 'model', '--until', world.until, '--wait', '20'])
    assert args.run is cli.cmd_render_lend
    line = world.command(Caller('seat', role)).run(args.action, args.engine, args.until, args.wait)
    assert line.startswith('free:') and len(line.splitlines()) == 1
    assert world.end().startswith('restored:')
    assert world.actions == ['stop', 'start'] and world.state() is None


@pytest.mark.parametrize('caller', [Caller('seat', 'worker'), Caller('uncertain'), Caller('seat', 'hand')])
def test_other_callers_have_no_effect(world, caller):
    with pytest.raises(ShipError):
        world.command(caller).run('start', 'model', world.until)
    assert not world.actions and world.state() is None


@pytest.mark.parametrize('until', [None, 'bad', '2030-01-01T12:00', '1970-01-01T00:00Z'])
def test_future_zoned_end_required(world, until):
    with pytest.raises(ShipError):
        world.command().run('start', 'model', until)
    assert not world.actions and world.state() is None


def test_hold_precedes_drain_and_survives_another_command_and_watch(world):
    def idle(ship, binding):
        assert world.state().phase == 'draining'
        with pytest.raises(lifecycle.Busy), lifecycle.claim(ship.runtime, 'hand'):
            pytest.fail('a new delivery or launch began')
        with pytest.raises(ShipError, match='transition'):
            world.end()
        return world.now >= 1002

    world.idle = idle
    world.gate = 'playing'
    world.on_tick = lambda: setattr(world, 'gate', 'free' if world.now >= 1004 else 'playing')
    world.start()
    assert world.now == 1004 and world.state().phase == 'lent'
    with pytest.raises(ShipError, match='already'):
        world.start()

    def unexpected(*args):
        pytest.fail('the ordinary watch probed a lent engine')

    world.now = 1200
    assert local_engines.look(lambda: world.ship, now=world.now, show=unexpected, fetch=unexpected,
                              restart=unexpected, media=unexpected) == []
    assert world.actions == ['stop']
    world.gate = 'playing'
    with pytest.raises(ShipError, match='media'):
        world.end(wait=1)
    assert world.state().phase == 'lent' and world.actions == ['stop']
    world.end()
    assert world.actions == ['stop', 'start']


def test_detail_is_quiet_and_held_work_and_overdue_are_one_line(world, monkeypatch):
    world.ship.file.write_text('# synthetic declaration')
    monkeypatch.setattr(lend.ships, 'load', lambda folder: world.ship)
    world.start()
    detail, alerts = lend.status(world.ship, [], world.now)
    assert 'card 1 lent for render since' in detail[0] and alerts == []
    facts = watch.Facts('ok', 0, 0, 0, render_details=detail, render_alerts=alerts)
    assert 'render' not in facts.line()
    mail = [SimpleNamespace(to=name) for name in ('hand', 'worker', 'hand')]
    _, alerts = lend.status(world.ship, mail, 1101)
    assert alerts == ['Operations: card 1 render overdue, 2 held for render']
    assert alerts[0] in replace(facts, render_alerts=alerts).line()
    assert world.actions == ['stop']


@pytest.mark.parametrize('reason', ['orders', 'engine work', 'media', 'unknown'])
def test_pre_stop_failure_reopens_ordinary_delivery(world, reason):
    world.idle = lambda *_: reason != 'orders'
    world.free = reason != 'engine work'
    world.gate = {'media': 'playing', 'unknown': 'unknown'}.get(reason, 'free')
    with pytest.raises(ShipError, match=reason):
        world.start(wait=2)
    assert world.state() is None and not world.actions


def test_new_card_mapping_during_gate_stops_the_command(world):
    def swap(source, binding):
        world.ship = replace(world.ship, local_media=replace(world.ship.local_media, reader='/synthetic/other'))
        return 'free'

    world.media = swap
    with pytest.raises(ShipError, match='changed'):
        world.start()
    assert world.state() is None and not world.actions


def test_stop_and_start_timeouts_require_explicit_recovery(world):
    change = world.change

    def stop_later(binding, action):
        change(binding, action)
        world.card = replace(ON, job=True)

    world.change = stop_later
    with pytest.raises(ShipError, match='unit stop'):
        world.start(wait=2)
    assert world.state().phase == 'stopping'
    world.card, world.change, world.health = OFF, change, False
    with pytest.raises(ShipError, match='health'):
        world.end(wait=2)
    assert world.state().phase == 'starting'
    world.health = True
    world.end()
    assert world.actions == ['stop', 'start'] and world.state() is None


@pytest.mark.parametrize('fail', ['stop', 'start'])
def test_uncertain_unit_request_is_read_back_on_recovery(world, fail):
    change = world.change

    def interrupted(binding, action):
        change(binding, action)
        if action == fail:
            raise OSError

    world.change = interrupted
    if fail == 'start':
        world.start()
    with pytest.raises(ShipError, match='unconfirmed'):
        world.start() if fail == 'stop' else world.end()
    assert lend.held(world.ship.runtime, 'hand')
    world.end()
    assert world.actions == ['stop', 'start']


def test_a_foreign_holder_or_changed_engine_never_gets_a_unit_request(world):
    samples = iter([ON, replace(ON, invocation='c' * 32)])
    world.observe = lambda *_: next(samples)
    with pytest.raises(ShipError, match='changed'):
        world.start()
    assert not world.actions

    def foreign(*_):
        raise ShipError('another process holds the card')

    world.observe = foreign
    with pytest.raises(ShipError, match='another process'):
        world.start()
    assert not world.actions
    del world.observe
    world.start()
    world.observe = foreign
    with pytest.raises(ShipError, match='another process'):
        world.end()
    assert world.actions == ['stop'] and world.state().phase == 'lent'


def test_card_read_includes_graphics_and_checks_the_main_process_and_workers():
    xml = f'''<nvidia_smi_log><gpu><uuid>{GPU}</uuid><processes>
        <process_info><pid>12</pid><type>C</type></process_info>
        <process_info><pid>13</pid><type>G</type></process_info>
        </processes></gpu></nvidia_smi_log>'''
    pids = render_card.holders(xml, GPU)
    assert pids == {'12': 'C', '13': 'G'}
    assert render_card.owned('/group', '10', pids, lambda _: '/group', lambda _: DISPLAY, {}) == (True, {})
    for other in ('10', '12', '13'):
        with pytest.raises(ShipError):
            render_card.owned('/group', '10', pids, lambda pid: '/other' if pid == other else '/group',
                              lambda _: DISPLAY, {})
    for bad in ('', xml.replace(GPU, 'different'), xml.replace('13', 'unknown'),
                xml.replace('<processes>', '<processes>N/A'), xml.replace('13', '12'),
                xml.replace('<type>G</type>', ''), xml.replace('<type>G</type>', '<type>?</type>')):
        with pytest.raises(ShipError):
            render_card.holders(bad, GPU)


def test_inflight_claim_blocks_drain_even_with_no_order_yet(world):
    world.idle = lend.drained
    with lifecycle.claim(world.ship.runtime, 'hand'):
        with pytest.raises(ShipError, match='orders'):
            world.start(wait=1)
    assert not world.actions and world.state() is None


def test_report_can_close_the_last_given_order_while_new_work_waits(world, monkeypatch):
    from quarterdeck import seat as seats, pending
    runtime = world.ship.runtime
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    first = store.new('order', 'desk', 'hand', 'first')
    attempts.close(attempts.open(first, 'hand', None, None, None), 'delivered', 'observed')
    second = store.new('order', 'desk', 'hand', 'second')
    stopped = SimpleNamespace(launched=lambda: None, is_up=False, retiring=lambda: None)
    monkeypatch.setattr(seats, 'Seat', lambda *_: stopped)
    monkeypatch.setattr(pending, 'active', lambda _: [])
    monkeypatch.setattr(seats.Tmux, 'for_ship', lambda *_, **kwargs: None)
    world.idle = lend.drained
    world.on_tick = lambda: store.new('report', 'hand', 'desk', 'done', re=first.id)
    world.start(wait=3)
    assert world.now == 1001
    world.end()
    assert [m.id for m in attempts.undelivered(store, 'hand')] == [second.id]


def test_a_waiting_order_is_delivered_once_through_the_ordinary_door(setup, tmp_path):  # noqa: F811
    service, seat, live, _ = setup
    world = World(tmp_path)
    world.ship.seats['worker'] = replace(world.ship.seats['worker'], pools=('model',))
    world.start()
    message = service.store.new('order', 'desk', seat.name, 'synthetic work')
    for _ in range(2):
        assert 'render' in service.deliver(seat, [message])
        assert not service.attempts.for_message(message.id)
    assert live['pasted'] == 0
    world.end()
    service.deliver(seat, [message])
    assert live['pasted'] == live['submitted'] == 1
    assert not service.attempts.undelivered(service.store, seat.name)


def test_interrupted_drain_is_recoverable_without_starting_a_second_engine(world):
    with lend.engine_gate(world.ship.runtime), pytest.raises(ShipError, match='transition'):
        world.start()
    assert not world.actions and world.state() is None
    # The process exited after the initial publication, before the stop request.
    hold = lend.Hold(lend.binding(world.ship, 'model'), 1000, 1100, 'draining')
    (world.ship.runtime / lend.FILE).write_bytes(lend._encode(hold))
    world.end()
    assert not world.actions and world.state() is None


def test_replaced_hold_cannot_authorize_a_stop_or_be_cleared_by_the_old_caller(world):
    def changed(ship, binding):
        replacement = replace(world.state(), until=1200)
        (ship.runtime / lend.FILE).write_bytes(lend._encode(replacement))
        return True

    world.idle = changed
    with pytest.raises(ShipError, match='changed'):
        world.start()
    assert world.state().until == 1200 and not world.actions


def test_unreadable_hold_is_an_alert_and_no_transition(world):
    world.start()
    (world.ship.runtime / lend.FILE).write_text('{')
    with pytest.raises(ShipError, match='unreadable'):
        world.end()
    assert world.actions == ['stop']
    assert lend.suspended(world.ship, world.ship.local_engines[0])
    assert 'unreadable' in lend.status(world.ship, [], world.now)[1][0]


def test_in_progress_watch_cannot_issue_a_restart_after_the_hold_appears(world):
    from .test_local_engines import World as Watch
    watch_world = Watch(world.ship.runtime)
    watch_world.running = 1
    watch_world.look()
    watch_world.advance(local_engines.STALL_S - 30)
    watch_world.now += 30
    # The restart was already being considered when the command took over.
    def media(card):
        if world.state() is None:
            world.start()
        return 'free'

    watch_world.media_of = media
    assert watch_world.look() == []
    assert world.actions == ['stop'] and watch_world.restarts == []


def test_held_inbox_offer_stays_in_the_ordinary_queue(world):
    import os
    from quarterdeck import watch_broker
    from .test_watch_broker import armed, service
    world.start()
    runtime = world.ship.runtime
    host = service(runtime)
    seat = SimpleNamespace(name='hand', ship=world.ship)
    message = host.store.new('order', 'desk', 'hand', 'an invented task')
    _, lease = armed(runtime, seat.name)
    try:
        watch_broker.run(host, seat)
        assert not host.attempts.for_message(message.id)
        world.end()
        watch_broker.run(host, seat)
        watch_broker.run(host, seat)
        assert len(host.attempts.for_message(message.id)) == 1
    finally:
        os.close(lease)


def test_closing_turn_defers_exactly_one_fresh_start_and_carries_the_first_order(worker):  # noqa: F811
    from .test_hand_door_one_order import as_role

    service, seat = worker.svc, worker.seat
    as_role(service, seat, 'hand')
    world = World(service.ship.folder)
    world.ship.seats[seat.name] = replace(seat.spec, pools=('model',))
    launch = seat.launched()
    attempts = service.attempts
    attempts.close(attempts.open(worker.order, seat.name, launch.pane, launch.pid, launch.at), 'launch')
    worker.record.begin()
    worker.record.finish()
    world.start()
    first = service.store.new('order', 'operator', seat.name, 'the first waiting order')
    worker.clock[0] += timedelta(milliseconds=1)
    second = service.store.new('order', 'operator', seat.name, 'a later waiting order')
    for _ in range(2):
        service.fresh_after_order()
    assert not worker.fresh and not attempts.for_message(first.id)
    world.end()
    assert seat.carriage().text == post.typed([first])
    for _ in range(2):
        service.fresh_after_order()
    assert worker.fresh == [True] and not attempts.for_message(second.id)


@pytest.mark.parametrize('phase', ['stopping', 'starting'])
def test_playback_returning_after_publication_keeps_the_transition_held(world, phase):
    if phase == 'starting':
        world.start()
    prior = list(world.actions)
    media = world.media
    world.media = lambda *args: 'playing' if world.state().phase == phase else media(*args)
    with pytest.raises(ShipError, match='media'):
        (world.end if prior else world.start)(wait=2)
    assert world.state().phase == phase and world.actions == prior
    world.media = media
    world.end()
    assert world.actions == (['stop', 'start'] if prior else [])
    assert world.state() is None


@pytest.mark.parametrize('outcome', ['blocked', 'late yes', 'second check', 'lost reader'])
def test_slow_order_reader_is_reaped_before_timeout_release(world, monkeypatch, outcome):
    """No actual process, socket, signal or sleep. Even startup spends the caller's one budget."""
    events = []
    world.idle = None  # exercise Command.orders and its real deadline protocol

    class Channel:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def close(self):
            pass

        def fileno(self):
            return 123

        def settimeout(self, seconds):
            self.timeout = seconds

        def sendall(self, data):
            assert data == b'?' and 0 < self.timeout <= 0.75
            world.now += 0.125

        def recv(self, size):
            assert size == 1 and self.timeout == 1001 - world.now
            events.append('read')
            if outcome == 'second check' and events.count('read') == 1:
                return b'Y'
            if outcome == 'lost reader':
                return b''
            world.now += self.timeout
            if outcome == 'late yes':
                return b'Y'
            raise TimeoutError

    def launch(args, **options):
        assert options['pass_fds'] == (123,) and options['close_fds'] and options['start_new_session']
        assert world.state().phase == 'draining'
        events.append('spawn')
        world.now += 0.25
        return SimpleNamespace(pid=42, wait=lambda: events.append(('wait', world.state().phase)))

    def kill(group, sig):
        assert group == 42 and sig == lend.signal.SIGKILL
        events.append(('kill', world.state().phase))

    monkeypatch.setattr(lend.socket, 'socketpair', lambda: (Channel(), Channel()))
    monkeypatch.setattr(lend.subprocess, 'Popen', launch)
    monkeypatch.setattr(lend.os, 'killpg', kill)
    reason = 'reader failed' if outcome == 'lost reader' else 'timed out waiting for orders'
    with pytest.raises(ShipError, match=reason):
        world.start(wait=1)
    assert world.now == (1000.375 if outcome == 'lost reader' else 1001)
    reads = 2 if outcome == 'second check' else 1
    assert events == ['spawn'] + ['read'] * reads + [('kill', 'draining'), ('wait', 'draining')]
    assert world.state() is None and not world.actions
    with lend.lock(world.ship.runtime), lifecycle.claim(world.ship.runtime, 'hand'):
        pass


def test_reader_reuses_validated_files_but_sees_the_last_report(world, monkeypatch):
    import hashlib
    from quarterdeck import seat as seats, pending

    runtime = world.ship.runtime
    hold = lend.Hold(lend.binding(world.ship, 'model'), 1000, 1100, 'draining')
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    order = store.new('order', 'desk', 'hand', 'in progress')
    attempts.close(attempts.open(order, 'hand', None, None, None), 'delivered', 'observed')
    (runtime / lend.FILE).write_bytes(lend._encode(hold))
    stopped = SimpleNamespace(launched=lambda: None, is_up=False, retiring=lambda: None)
    monkeypatch.setattr(seats, 'Seat', lambda *_: stopped)
    monkeypatch.setattr(seats.Tmux, 'for_ship', lambda *_, **kwargs: None)
    monkeypatch.setattr(pending, 'active', lambda _: [])
    monkeypatch.setattr(lend.ships, 'load', lambda folder: world.ship)
    responses, observed = [], []
    drain = lend.drained

    def reading(ship, binding, readers):
        observed.append(readers)
        return drain(ship, binding, readers)

    def request(size):
        if len(responses) == 1:
            store.new('report', 'hand', 'desk', 'finished', re=order.id)
        return b'?' if len(responses) < 2 else b''

    monkeypatch.setattr(lend, 'drained', reading)
    channel = SimpleNamespace(recv=request, sendall=responses.append)
    lend._serve(channel, runtime, hashlib.sha256(lend._encode(hold)).hexdigest())
    assert responses == [b'N', b'Y'] and observed[0] is observed[1]


class FakeHost:
    """The process, cgroup and loopback boundaries of render_card.Hardware."""

    def __init__(self, world):
        self.world = world
        self.running = True
        self.job = b''
        self.media = b'free'
        self.foreign = False
        self.unknown = False
        self.health_reads = self.media_reads = 0
        self.groups = set()
        self.changes = []
        self.external = {}  # pid -> (type, boot and start ticks)
        self.samples = 0
        self.before_sample = lambda: None

    def command(self):
        command = self.world.command()
        command.hardware = render_card.Hardware(command.remaining, run=self.process, fetch=self.fetch,
                                                read_group=self.group, read_start=self.start_stamp)
        return command

    def start_stamp(self, pid):
        return self.external[pid][1]

    def group(self, pid):
        self.groups.add(pid)
        if pid in self.external:
            return '/desktop'
        return '/other' if self.foreign and pid == '12' else '/model'

    def fetch(self, url, timeout):
        assert self.running and 0 < timeout <= local_engines.HTTP_TIMEOUT
        if url == ORIGIN + '/metrics':
            return 200, (b'vllm:num_requests_running 0\nvllm:num_requests_waiting 0\n'
                         b'vllm:prompt_tokens_total 120\nvllm:generation_tokens_total 50\n')
        assert url == ORIGIN + '/health' and self.world.state().phase == 'starting'
        self.health_reads += 1
        return (503 if self.health_reads == 1 else 200), b''

    def process(self, command, *, capture_output, check, timeout):
        assert capture_output and not check and 0 < timeout <= local_engines.MEDIA_TIMEOUT
        code = 0
        if command[0] == '/usr/bin/python3':
            assert command == ['/usr/bin/python3', '-I', '/synthetic/reader', '--once', '--uuid', GPU]
            self.media_reads += 1
            data = self.media + b'\n'
            code = {b'free': 0, b'playing': 1, b'unknown': 2}[self.media]
        elif command[0] == 'nvidia-smi':
            assert command == ['nvidia-smi', '-i', '1', '-q', '-x']
            self.samples += 1
            self.before_sample()
            occupied = self.running or self.foreign
            rows = '<process_info><pid>12</pid><type>C</type></process_info>' if occupied else ''
            for pid, (kind, _) in self.external.items():
                rows += f'<process_info><pid>{pid}</pid><type>{kind}</type></process_info>'
            if self.unknown:
                rows = 'N/A'
            data = (f'<nvidia_smi_log><gpu><uuid>{GPU}</uuid><processes>{rows}</processes>'
                    '</gpu></nvidia_smi_log>').encode()
        else:
            assert command[:2] == ['systemctl', '--user'] and command[-2:] == ['--', 'model.service']
            action = command[2]
            if action == 'show':
                state = 'active' if self.running else 'inactive'
                pid = '10' if self.running else '0'
                invocation = 'a' * 32 if self.running else ''
                group = '/model' if self.running else ''
                data = (f'Id=model.service\nLoadState=loaded\nActiveState={state}\nSubState={state}\n'
                        f'UnitFileState=enabled\nControlGroup={group}\nMainPID={pid}\n'
                        f'InvocationID={invocation}\n').encode()
            elif action == 'list-jobs':
                data, self.job = self.job, b''  # changes during one observation
            else:
                assert action in ('stop', 'start') and '--no-block' in command
                assert self.running == (action == 'stop') and self.media == b'free'
                assert self.world.state().phase == ('stopping' if self.running else 'starting')
                self.changes.append(action)
                self.running = action == 'start'
                self.job = b'1 model.service transitioning\n'
                data = b''
        return SimpleNamespace(returncode=code, stdout=data, stderr=b'')


def test_hardware_waits_for_stable_job_empty_card_and_healthy_return(world):
    host = FakeHost(world)
    assert host.command().run('start', 'model', world.until).startswith('free:')
    assert host.groups == {'10', '12'} and not host.running
    assert world.now == 1001 and world.state().phase == 'lent'  # stop job changed during the first read
    host.media = b'playing'
    world.on_tick = lambda: setattr(host, 'media', b'free')
    assert host.command().run('end', 'model').startswith('restored:')
    assert world.now == 1004  # playback, changing start job, then one unhealthy response
    assert host.changes == ['stop', 'start'] and host.running and world.state() is None
    assert host.health_reads == 2 and host.media_reads >= 5


@pytest.mark.parametrize('failure,reason', [('unknown', 'inventory|list unavailable'),
                                            ('foreign', 'another process'), ('media', 'media state unknown'),
                                            ('job', 'changed')])
def test_hardware_rejects_unproved_card_or_transition_before_stop(world, failure, reason):
    host = FakeHost(world)
    setattr(host, failure, {'media': b'unknown', 'job': b'2 model.service start\n'}.get(failure, True))
    with pytest.raises(ShipError, match=reason):
        host.command().run('start', 'model', world.until)
    assert not host.changes and world.state() is None


@pytest.mark.parametrize('failure,reason', [('unknown', 'list unavailable'), ('foreign', 'another process')])
def test_hardware_unproved_card_after_render_keeps_hold_and_never_starts(world, failure, reason):
    host = FakeHost(world)
    host.command().run('start', 'model', world.until)
    setattr(host, failure, True)
    with pytest.raises(ShipError, match=reason):
        host.command().run('end', 'model')
    assert world.state().phase == 'lent' and host.changes == ['stop']


def test_idle_proof_never_publishes_a_join_and_rechecks_the_launch():
    from .test_idle_proof_ordinary import completed

    launch = SimpleNamespace(pid=12)
    joined = SimpleNamespace(record='invented')
    fresh = completed()
    state = replace(fresh, turn_open=True)

    def join(*, publish):
        assert publish is False
        return joined

    seat = SimpleNamespace(join=join, launched=lambda: launch, is_up=True,
                           harness=SimpleNamespace(state=lambda path: state))
    assert not lend._idle(seat, launch)
    state = fresh
    assert lend._idle(seat, launch)
    seat.launched = lambda: SimpleNamespace(pid=13)
    assert not lend._idle(seat, launch)
    seat.launched = lambda: launch
    seat.is_up = False
    assert not lend._idle(seat, launch)


def test_display_remains_on_the_empty_card_through_cold_load_and_repeated_end(world):
    host = FakeHost(world)
    host.external['33'] = ('G', DISPLAY)

    def draining(*_):
        assert world.state().phase == 'draining' and world.state().ambient == {'33': DISPLAY}
        return True

    world.idle = draining
    assert host.command().run('start', 'model', world.until).startswith('free:')
    assert not host.running and world.state().ambient == {'33': DISPLAY}
    assert host.external == {'33': ('G', DISPLAY)}
    # The first end spends its budget waiting for a stable job and health.
    with pytest.raises(ShipError, match='engine health'):
        host.command().run('end', 'model', wait=2)
    assert world.state().phase == 'starting' and world.state().ambient == {'33': DISPLAY}
    assert lend.held(world.ship.runtime, 'hand')
    assert host.command().run('end', 'model', wait=900).startswith('restored:')
    assert host.changes == ['stop', 'start'] and world.state() is None


@pytest.mark.parametrize('kind', ['C', 'C+G'])
def test_an_outside_compute_client_is_never_in_the_display_snapshot(world, kind):
    host = FakeHost(world)
    host.external.update({'33': ('G', DISPLAY), '34': (kind, BOOT + ':312')})
    with pytest.raises(ShipError, match='another process'):
        host.command().run('start', 'model', world.until)
    assert not host.changes and world.state() is None


@pytest.mark.parametrize('drift', ['new', 'reuse', 'compute', 'mixed', 'unknown'])
def test_only_the_original_graphics_identity_can_remain_at_reload(world, drift):
    host = FakeHost(world)
    host.external['33'] = ('G', DISPLAY)
    host.command().run('start', 'model', world.until)
    if drift == 'new':
        host.external['34'] = ('G', DISPLAY)  # same tick, different PID
    elif drift == 'reuse':
        host.external['33'] = ('G', BOOT + ':1679')
    elif drift == 'unknown':
        host.external['33'] = ('G', None)
    else:
        host.external['33'] = ('C' if drift == 'compute' else 'C+G', DISPLAY)
    with pytest.raises(ShipError, match='another process|graphics client'):
        host.command().run('end', 'model')
    assert world.state().ambient == {'33': DISPLAY} and world.state().phase == 'lent'
    assert host.changes == ['stop']
    host.external.clear()  # a recorded display may exit
    host.command().run('end', 'model')
    assert host.changes == ['stop', 'start']


@pytest.mark.parametrize('phase', ['draining', 'stopping'])
def test_new_graphics_client_never_joins_the_snapshot_before_stop(world, phase):
    host = FakeHost(world)
    host.external['33'] = ('G', DISPLAY)

    def change():
        hold = world.state()
        if hold and hold.phase == phase:
            host.external['34'] = ('G', BOOT + ':2222')

    host.before_sample = change
    with pytest.raises(ShipError, match='graphics client'):
        host.command().run('start', 'model', world.until)
    assert not host.changes
    if phase == 'draining':
        assert world.state() is None
    else:
        assert world.state().phase == 'stopping' and world.state().ambient == {'33': DISPLAY}


def test_new_graphics_client_after_stop_prevents_a_free_line(world):
    host = FakeHost(world)
    host.external['33'] = ('G', DISPLAY)

    def change():
        if not host.running:
            host.external['34'] = ('G', BOOT + ':2222')

    host.before_sample = change
    with pytest.raises(ShipError, match='graphics client'):
        host.command().run('start', 'model', world.until)
    assert host.changes == ['stop'] and world.state().phase == 'stopping'
    assert world.state().ambient == {'33': DISPLAY}


@pytest.mark.parametrize('failure', ['stat', 'load'])
def test_unreadable_declaration_limits_the_hold_and_warns_on_both_status_paths(world, monkeypatch, failure):
    from quarterdeck import presentation

    world.start()
    runtime = world.ship.runtime
    if failure == 'load':
        world.ship.file.write_text('# synthetic declaration')

    def unreadable(folder):
        raise ShipError('synthetic declaration unavailable')

    monkeypatch.setattr(lend.ships, 'load', unreadable)
    assert lend.held(runtime, 'hand')
    assert not lend.held(runtime, 'worker')
    with pytest.raises(lifecycle.Busy), lifecycle.claim(runtime, 'hand'):
        pytest.fail('held hand admitted')
    with lifecycle.claim(runtime, 'worker'):
        pass
    details, alerts = lend.status(world.ship, [SimpleNamespace(to='hand')], 1101)
    assert 'lent for render' in details[0]
    facts = watch.Facts('ok', 0, 0, 0, render_details=details, render_alerts=alerts)
    line = facts.line()
    assert lend.SHIP_WARNING in line and 'overdue' in line and '1 held for render' in line

    # A fresh status process cannot even construct a Ship in this case.
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.delenv(presentation.copy_state.DEFAULT_SHIP_ENV, raising=False)
    monkeypatch.setattr(presentation, 'service_lead', lambda runtime: 'service ok')
    direct = presentation.command_line(['--ship', str(world.ship.folder), 'status', '--line'])
    assert lend.SHIP_WARNING in direct and 'status unknown' in direct


def test_missing_ship_during_hold_does_not_block_an_unrelated_delivery(world, setup):  # noqa: F811
    service, seat, live, _ = setup
    assert not world.ship.file.exists() and seat.name == 'worker'
    world.start()
    message = service.store.new('order', 'desk', seat.name, 'unrelated synthetic task')
    service.deliver(seat, [message])
    assert live['pasted'] == live['submitted'] == 1
    assert len(service.attempts.for_message(message.id)) == 1
    assert world.state().phase == 'lent' and lend.held(world.ship.runtime, 'hand')
