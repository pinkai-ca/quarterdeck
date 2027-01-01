"""Program holds with synthetic launch, allowance and service evidence."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import time

import pytest

from quarterdeck import caller_seat, cli, lifecycle, output, post, presentation, program_holds, servicectl
from quarterdeck import fresh_handoff, handoff_refresh, quota, record_growth, refusal, relaunch_intent
from quarterdeck import resting_failover, server_recovery, status_snapshot, watch
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_cross_program_failover import current_handoff, running, usage  # noqa: F401
from .test_key_moves import KEY, RETURN_RATES, keyed, key_return, report_return_handoff, return_orders, return_reports  # noqa: F401
from .test_resting_failover import world, unprove  # noqa: F401
from .test_ship_server_recovery import choice_world  # noqa: F401


REASON = '  private synthetic program hold reason 702  '


def args(seat='worker', **changes):
    data = dict(kind='hold-program', caller_kind='terminal', caller=None, seat=seat, action='set',
                until=(post.now() + timedelta(hours=1)).isoformat(), reason=REASON)
    return data | changes


def record(runtime, seat='worker'):
    return runtime / program_holds.DIRECTORY / f'{seat}.json'


def command(svc, data):
    return Service.answer(svc, data)


@pytest.fixture
def service(tmp_path):
    def seat(name):
        if name not in specs:
            raise ShipError(f'no seat named {name}')
        return specs[name]

    roles = {'worker': 'worker', 'desk': 'desk', 'spock': 'systems', 'captain': 'captain'}
    specs = {name: SimpleNamespace(name=name, role=role) for name, role in roles.items()}
    ship = SimpleNamespace(runtime=tmp_path, seats=specs, seat=seat)
    return SimpleNamespace(ship=ship, refresh_ship=lambda: None,
                           seat=lambda name: SimpleNamespace(launched=lambda: SimpleNamespace(harness='claude')))


@pytest.mark.parametrize('kind, caller', [('terminal', None), ('seat', 'desk'), ('seat', 'spock')])
def test_set_and_lift_at_service_and_preserve_reason(service, kind, caller):
    r = service
    data = args(caller_kind=kind, caller=caller)
    at = datetime.fromisoformat(data['until'])
    local = at.astimezone().strftime('%m-%d %H:%M')
    assert command(r, data) == f'worker: program hold set: it stays on Claude Code until {local}'
    assert json.loads(record(r.ship.runtime).read_text()) == {
        'version': 1, 'seat': 'worker', 'until': at.astimezone(timezone.utc).isoformat(),
        'reason': REASON, 'setter': caller or 'operator',
    }
    assert list(program_holds.details(r.ship, r.seat)) == [
        f'worker: program hold: it stays on Claude Code until {local}. Reason: {REASON}']
    assert command(r, data | {'action': 'lift'}) == 'worker: program hold lifted'
    assert program_holds.read(r.ship.runtime, 'worker').state == 'absent'


@pytest.mark.parametrize('kind, caller', [('seat', 'worker'), ('seat', 'captain'), ('seat', None),
                                         ('seat', 'elsewhere'), ('uncertain', None), ('terminal', 'captain')])
def test_service_checks_both_acts(service, kind, caller):
    for action in ('set', 'lift'):
        with pytest.raises(ShipError, match=program_holds.AUTHORITY):
            command(service, args(action=action, caller_kind=kind, caller=caller))
    assert not record(service.ship.runtime).parent.exists()


@pytest.mark.parametrize(('changes', 'words'), [
    ({'seat': None}, 'a program hold needs the name of a declared seat'),
    ({'seat': 'undeclared'}, 'a program hold needs the name of a declared seat'),
    ({'action': None}, 'a program hold request must say set or lift'),
    ({'action': 'wait'}, 'a program hold request must say set or lift'),
])
def test_service_names_invalid_program_hold_requests(service, changes, words):
    with pytest.raises(ShipError) as error:
        command(service, args() | changes)
    assert str(error.value) == words


@pytest.mark.parametrize('until', ['2020-01-01T14:10:00+03:00', '2099-01-01T06:00:00', '2099-01-01',
                                  '2099-01-01X06:00+00:00', 'whenever', None])
def test_time_is_explicit_and_future(service, until):
    with pytest.raises(ShipError, match=program_holds.EXPIRY):
        command(service, args(until=until))


@pytest.mark.parametrize('reason', ['one\ntwo', 'one\u2028two', '\x1b[31m', ' ', 'é' * 257])
def test_reason_is_bounded_and_single_line(service, reason):
    with pytest.raises(ShipError, match=program_holds.REASON):
        command(service, args(reason=reason))


def test_cmd_uses_caller_reading_and_explicit_seat(service, monkeypatch):
    monkeypatch.setattr(cli, 'load_ship', lambda _: service.ship)
    monkeypatch.setattr(cli, 'seat_of', lambda _, name: service.seat(name))
    monkeypatch.setattr(cli.service, 'request', lambda _, kind, **data: command(service, dict(kind=kind, **data)))
    monkeypatch.setattr(caller_seat, 'read', lambda *_: caller_seat.Caller('seat', 'spock'))
    parser = cli.build_parser()
    at = args()['until']
    parsed = parser.parse_args(['hold-program', 'set', 'worker', '--until', at, '--reason', REASON])
    assert parsed.run(parsed).startswith('worker: program hold set:')
    assert json.loads(record(service.ship.runtime).read_text())['setter'] == 'spock'
    parsed = parser.parse_args(['hold-program', 'lift', 'worker'])
    assert parsed.run(parsed) == 'worker: program hold lifted'
    with pytest.raises(SystemExit):
        parser.parse_args(['hold-program', 'lift'])


def test_reads_distinguish_expiry_and_repair_damaged_regular_records(service):
    runtime = service.ship.runtime
    data = args(until='2099-02-03T04:05:06-08:00')
    command(service, data)
    until = datetime(2099, 2, 3, 12, 5, 6, tzinfo=timezone.utc)
    assert program_holds.read(runtime, 'worker', now=until - timedelta(microseconds=1)).state == 'active'
    assert program_holds.read(runtime, 'worker', now=until).state == 'expired'
    path = record(runtime)
    for raw in ('{', '[]', '{"version": 1, "version": 1}', 'x' * (program_holds.MAX_RECORD + 1)):
        path.write_text(raw)
        assert program_holds.read(runtime, 'worker').state == 'damaged'
        assert program_holds.read(runtime, 'worker').restricts
        command(service, data)
        assert program_holds.read(runtime, 'worker').state == 'active'
    path.write_text('{')
    command(service, args(action='lift'))
    assert not path.exists()


def test_nonregular_path_is_left_alone(service):
    path = record(service.ship.runtime)
    path.mkdir(parents=True)
    assert program_holds.read(service.ship.runtime, 'worker').state == 'damaged'
    for action in ('set', 'lift'):
        with pytest.raises(ShipError, match='program hold file unsafe or unavailable'):
            command(service, args(action=action))
        assert path.is_dir()


def test_set_and_lift_use_the_lifecycle_claim_and_check_declaration(service, monkeypatch):
    runtime = service.ship.runtime
    with lifecycle.claim(runtime, 'worker'):
        for action in ('set', 'lift'):
            with pytest.raises(lifecycle.Busy):
                command(service, args(action=action))
    assert not record(runtime).exists()
    checks = iter((False, True))

    def reload():
        if next(checks):
            del service.ship.seats['worker']

    monkeypatch.setattr(service, 'refresh_ship', reload)
    with pytest.raises(ShipError) as error:
        command(service, args())
    assert str(error.value) == 'a program hold needs the name of a declared seat'
    assert not record(runtime).exists()


def test_reason_only_in_detailed_local_text(running, monkeypatch, tmp_path):
    r = running
    ship = r.seat.ship
    data = args()
    when = datetime.fromisoformat(data['until']).astimezone().strftime('%m-%d %H:%M')
    monkeypatch.setattr(cli, 'load_ship', lambda _: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda _: r.seat.tmux)
    monkeypatch.setattr(watch, 'seats', lambda *a: [r.seat])
    assert command(r.svc, data) == f'worker: program hold set: it stays on Codex until {when}'
    reading = watch.status_reading(ship, r.seat.tmux)
    facts = reading['facts']
    assert f'worker (staying on Codex until {when}) held at limit' in facts.line()
    assert facts.move_holds[0] == (
        f'worker: no eligible Codex pool is known to have room; its program hold keeps it on Codex until {when}')
    assert REASON.strip() not in facts.line() and REASON.strip() not in json.dumps(output.value(facts))
    local = cli.cmd_status(SimpleNamespace(json=False, line=False))
    assert f'worker: program hold: it stays on Codex until {when}. Reason: {REASON}' in local.render(local.data)
    assert REASON.strip() not in json.dumps(output.value(local.data))
    cold = cli.cmd_status(SimpleNamespace(json=True, line=False))
    assert cold.data['reading']['mode'] == 'cold'
    assert REASON.strip() not in json.dumps(output.value(cold.data))
    with servicectl.acquire_lock(ship.runtime):
        servicectl.write_heartbeat(ship.runtime)
        servicectl.write_pass(ship.runtime, 'pass')
        status_snapshot.publish(ship, watch.status_reading(ship, r.seat.tmux),
                                wall=time.time_ns(), monotonic=time.monotonic_ns(),
                                framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
        for name in (status_snapshot.NAME, status_snapshot.PUBLIC):
            assert REASON.strip() not in status_snapshot.path(ship.runtime, name).read_text()
        served = cli.cmd_status(SimpleNamespace(json=True, line=False))
        assert served.data['reading']['mode'] == 'served'
        assert REASON.strip() not in json.dumps(served.data)
        policy = tmp_path / 'public-policy.toml'
        policy.write_text('office_seats = []\nprivate_ships = []\n')
        monkeypatch.setattr(cli, 'ship_folder', lambda _: ship.folder)
        public = cli.cmd_status(SimpleNamespace(json=True, line=False, public_status=policy))
        assert public.data['seats'][0]['name'] == 'worker'
        assert REASON.strip() not in json.dumps(public.data)


def test_write_outcome_unknown_after_possible_commit(service, monkeypatch):
    write = program_holds.seat_files.write_bytes_at

    def uncertain(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError('synthetic late write error')

    monkeypatch.setattr(program_holds.seat_files, 'write_bytes_at', uncertain)
    with pytest.raises(ShipError, match='worker: program hold change unconfirmed; read its state in status before relying on it'):
        command(service, args())
    assert program_holds.read(service.ship.runtime, 'worker').state == 'active'


def test_damaged_word_and_unproved_source(service):
    path = record(service.ship.runtime)
    path.mkdir(parents=True)
    assert program_holds.unreadable('worker') == (
        'worker: program hold unreadable; it is moved to no other program until the hold is set again or lifted')
    path.rmdir()
    service.seat = lambda name: SimpleNamespace(launched=lambda: None)
    data = args()
    when = datetime.fromisoformat(data['until']).astimezone().strftime('%m-%d %H:%M')
    assert command(service, data) == (f'worker: program hold set until {when}; its current program is unproved, '
             'so every automatic move of it waits meanwhile')
    assert list(program_holds.details(service.ship, service.seat)) == [
        f'worker: program hold until {when}; its current program is unproved. Reason: {REASON}']


def test_wall_keeps_current_program_until_expiry_and_then_moves_with_notice(running, monkeypatch):
    r = running
    current_handoff(r)
    clock = [datetime.now(timezone.utc)]
    until = clock[0] + timedelta(minutes=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)

    monkeypatch.setattr(program_holds, 'datetime', Clock)
    command(r.svc, args(until=until.isoformat()))
    assert r.seat._off_wall_destination() is None
    r.svc.failover()
    assert not r.launches and r.seat.launched().pool == 'first'
    clock[0] = until
    assert r.seat._off_wall_destination()[0] == 'second'
    r.svc.failover()
    assert len(r.launches) == 1 and r.seat.launched().pool == 'second'
    assert any('moved to pool second from first at its wall' in message.body
               for message in r.svc.store.for_seat('worker'))


def test_launch_names_the_saved_pool_set_aside_by_the_hold(running):
    r = running
    command(r.svc, args())
    r.seat.move_to('second')  # a saved choice differs from the retained source's program
    words = 'its program hold sets aside its saved choice, second'
    assert r.seat.launch_choice() == ('first', f'{words} and every eligible choice is walled')
    usage(r.svc, 'first', 0.1)
    assert r.seat.launch_choice() == ('first', f'{words}; the first eligible choice with room')


@pytest.mark.parametrize('damaged', [False, True])
def test_explicit_move_sets_the_program_and_earlier_same_program_recovers(running, damaged):
    r = running
    command(r.svc, args())
    if damaged:
        record(r.svc.runtime).write_text('{}')
    r.svc.select(r.seat, 'third')  # the explicit pool choice bypasses the hold
    assert r.seat.launched().harness == 'claude'
    usage(r.svc, 'third', 1.0)
    usage(r.svc, 'second', 1.0)
    usage(r.svc, 'first', 0.0)
    r.svc.failover()
    assert r.seat.launched().pool == 'third' and len(r.launches) == 1
    usage(r.svc, 'second', 0.0)
    if not damaged:
        assert watch.limit_state(r.seat.ship, [r.seat])[2][0] == (
            'worker: next eligible pool is second on Claude Code')
    assert r.seat._off_wall_destination()[0] == 'second'
    r.svc.failover()
    assert r.seat.launched().pool == 'second' and len(r.launches) == 2


def test_wall_rechecks_under_move_claim(running, monkeypatch):
    r = running
    current_handoff(r)
    claim = r.seat._lifecycle

    @contextmanager
    def with_new_hold(**kwargs):
        command(r.svc, args())
        with claim(**kwargs):
            yield

    monkeypatch.setattr(r.seat, '_lifecycle', with_new_hold)
    r.svc.failover()
    assert program_holds.read(r.svc.runtime, 'worker').restricts
    assert r.seat.launched().pool == 'first' and not r.launches


def test_key_admission_still_requires_every_subscription_spent(world, monkeypatch):
    w = world
    command(w.svc, args())
    monkeypatch.setattr(quota, 'by_key', lambda pool: pool is w.ship.pools['third'])
    monkeypatch.setattr(quota.keyfile, 'usable', lambda _: True)
    monkeypatch.setattr(quota, 'proved_spent', lambda book, name, *args, **kw: name != 'rest')
    chosen, waits = quota.destination(w.svc.ledger, w.seat, lambda name: name == 'third')
    assert chosen is None and waits == 'its key waits until rest is proved spent'
    monkeypatch.setattr(quota, 'proved_spent', lambda *args, **kw: True)
    assert quota.destination(w.svc.ledger, w.seat, lambda name: name == 'third') == ('third', None)


@pytest.mark.parametrize('fresh', [False, True])
def test_resting_trial_same_program_at_hold(world, monkeypatch, fresh):
    w = world
    command(w.svc, args(until=(w.clock.wall + timedelta(hours=2)).isoformat()))
    w.remember('rest', w.window())
    w.expired()
    if fresh:
        unprove(w, monkeypatch, 'unidentified')
    w.svc.failover()
    launch = w.seat.launched()
    if fresh:
        assert launch.pool != 'rest' and not w.live.launches
        return
    assert launch.pool == 'rest'
    assert launch.resume is not None
    assert len(w.live.launches) == 1


def test_resting_candidate_iterator_observes_a_new_hold(running, monkeypatch):
    r = running
    called = []
    monkeypatch.setattr(resting_failover, 'candidate', lambda *args: called.append(args))
    launch = r.seat.launched()
    command(r.svc, args())
    # The ordered choices were captured just before the hold took effect.
    r.svc._try_resting_failover(r.seat, ['second', 'third'], None, 'first')
    assert not called and not r.launches and r.seat.launched() == launch


@pytest.mark.parametrize('route', ['after-order', 'refusal', 'refresh', 'explicit'])
@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_fresh_dispatch_uses_the_act_policy(running, monkeypatch, route):
    r = running
    command(r.svc, args())
    monkeypatch.setattr(r.svc, 'seat', lambda name: r.seat)
    if route == 'after-order':
        r.svc._fresh_closed_order(r.seat)
    elif route == 'refusal':
        monkeypatch.setattr(refusal, '_tell', lambda *_: None)
        monkeypatch.setattr(refusal, 'save', lambda *_: None)
        event = {}
        refusal.relaunch(r.svc, r.seat, [event], event)
        assert event['stage'] == 'launched'
    elif route == 'refresh':
        r.seat.ship.seats['desk'] = replace(r.seat.spec, name='desk', role='desk')
        handoff = r.svc.store.new('order', 'worker', 'worker', 'synthetic work to carry')
        monkeypatch.setattr(handoff_refresh, 'check', lambda *a, **k: (handoff, None))
        r.svc.request_metadata = {'created_at': post.now().isoformat()}
        report = command(r.svc, dict(kind='refresh', seat='worker', order=handoff.id, why='plan-spent'))
        assert report.startswith(handoff_refresh.started_line('worker', handoff.id))
    else:
        current_handoff(r)
        assert 'relaunched on second' in r.svc.relaunch(r.seat, False)
    launch = r.seat.launched()
    assert len(r.launches) == 1 and launch.resume is None
    assert (launch.pool, launch.harness) == (('second', 'claude') if route == 'explicit' else ('first', 'codex'))


def test_unproved_source_blocks_even_same_pool_automatic_choice(running, monkeypatch):
    r = running
    original = r.seat.launched()
    command(r.svc, args())
    monkeypatch.setattr(r.seat, 'launched', lambda: replace(original, harness=None, argv=['synthetic-unknown']))
    with pytest.raises(program_holds.Blocked, match='automatic move held by its program hold; its current program is unproved'):
        r.seat.launch_choice()
    with pytest.raises(program_holds.Blocked, match='its current program is unproved'):
        r.svc._fresh_closed_order(r.seat)
    assert not r.launches and r.seat._off_wall_destination() is None


def test_unproved_resume_inherits_automatic_or_explicit_policy(running, monkeypatch):
    from quarterdeck.harness import resume_target

    r = running
    launch = r.seat.launched()
    error = resume_target.Unproved('worker', launch=launch, pool='second')
    command(r.svc, args())
    automatic = r.svc._fresh_unproved_move(r.seat, error, 'second')
    assert automatic.disposition == 'program-hold'
    assert automatic.proof == 'worker: automatic move held by its program hold; the destination is on another program'
    assert fresh_handoff.load(r.svc.runtime, 'worker') is None and not r.launches

    usage(r.svc, 'first', 0.1)
    explicit = r.svc._stage_unproved_select(r.seat, error, 'second')
    assert 'waits for its report' in explicit
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['pool'] == 'second' and data['explicit_act'] is True


def test_server_recovery_keeps_the_proved_source_at_a_wall(choice_world):
    w = choice_world('next')
    command(w.svc, args('builder'))
    assert server_recovery.pass_once(w.svc) == 'recovered'
    assert [(pool, program) for pool, program, _ in w.starts] == [('first', 'codex')]
    assert w.svc.seat('builder').launched().resume == 'synthetic-resume-target'


def test_staged_return_rechecks_hold_before_claiming_start(key_return):
    r = key_return
    original = r.seat.launched()
    [order] = return_orders(r)
    report_return_handoff(r, order)
    r.created[-1].end('Handoff ready.')
    assert fresh_handoff.load(r.svc.runtime, 'worker')['explicit_act'] is False
    command(r.svc, args())
    assert r.svc._key_return_target(r.seat, cached=True) is None
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'
    assert not return_reports(r) and r.seat.launched() == original
    assert any('automatic move held by its program hold; the destination is on another program' in line
               for line in watch.service_holds(r.svc.runtime))
    command(r.svc, args(action='lift'))
    r.svc.fresh_handoffs()
    assert r.seat.launched().pool == 'first' and len(return_reports(r)) == 1


def untyped_launch(r):
    # A plain selection can retain an older launch whose command does not identify its program.
    spec = replace(r.seat.spec, pools=('first',), pool_choices={})
    r.seat.spec = r.seat._declaration = r.seat.ship.seats['worker'] = spec
    launch = replace(r.seat.launched(), harness=None, argv=['synthetic-unknown'])
    launch.write(r.seat.trusted / 'launch.json')
    assert program_holds.proved_source(r.svc.seat('worker')) is None
    return launch


def test_record_growth_handoff_requires_a_proved_record_reader(running):
    r = running
    assert record_growth._sample(r.seat) is not None
    launch = untyped_launch(r)
    assert record_growth._sample(r.seat) is None

    # Even if a published forecast reached staging, its real readiness still requires a joined record.
    forecast = r.svc.store.new('report', post.SHIP, 'systems', 'Synthetic record growth forecast')
    journal = dict(version=1, first=[0, 1], last=[900, 10], published=True, crew_accepted=False,
                   report=forecast.to_json())
    path = r.seat.trusted / record_growth.FOLDER / 'forecast.json'
    record_growth._finish(r.svc, r.seat, path, journal, ['systems'], launch)
    assert journal['crew_accepted']
    waiting = fresh_handoff.load(r.svc.runtime, 'worker')
    assert waiting['restart'] is False and waiting['explicit_act'] is False and 'pool' not in waiting
    [order] = r.svc.store.open_for('worker')
    r.svc.attempts.close(r.svc.attempts.open(order, 'worker', launch.pane, launch.pid, launch.at), 'delivered')
    r.source.begin('Synthetic handoff preparation', r.seat.spec.model, 'high')
    handoff = r.svc.store.new('order', 'worker', 'worker', 'Synthetic handoff', re=order.id)
    # The record-size request is in the one form, whose report is its three lines (fresh_handoff._named).
    report = r.svc.store.new('report', 'worker', post.SHIP,
                             f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: none', re=order.id)
    r.source.end('Synthetic handoff complete')
    assert fresh_handoff._reported_handoff(r.svc.store, order) == (report, handoff)
    assert r.seat.record() is None
    command(r.svc, args())
    r.svc.fresh_handoffs()
    # No record was pinned when the handoff was asked: the record-size start is refused at once, naming this handoff,
    # and the first reason is kept once on the same waiting claim.
    refused = dict(waiting, refused=dict(handoff=handoff.id, why=fresh_handoff.UNPINNED))
    assert fresh_handoff.load(r.svc.runtime, 'worker') == refused

    r.live['pane'] = replace(r.live['pane'], dead=True)
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker') == refused, 'the first reason is kept, once'
    assert not r.launches and r.seat.launched() == launch


@pytest.mark.parametrize('release', ['lift', 'expiry', 'explicit'])
def test_no_pool_restart_handoff_waits_for_program_hold(running, monkeypatch, release):
    r = running
    launch = untyped_launch(r)
    staged = fresh_handoff.request(r.seat, reason='synthetic unproved resume', expected_launch=launch,
                                   service=r.svc, restart=True, explicit=release == 'explicit')
    assert staged.disposition == 'staged'
    waiting = fresh_handoff.load(r.svc.runtime, 'worker')
    assert 'pool' not in waiting and waiting['record'] is None
    [order] = r.svc.store.open_for('worker')
    assert order.to_json() == waiting['order']
    clock = [datetime.now(timezone.utc)]
    until = clock[0] + timedelta(minutes=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)

    monkeypatch.setattr(program_holds, 'datetime', Clock)
    command(r.svc, args(until=until.isoformat()))
    r.live['pane'] = replace(r.live['pane'], dead=True)
    r.svc.fresh_handoffs()

    if release != 'explicit':
        assert fresh_handoff.load(r.svc.runtime, 'worker') == waiting
        assert r.seat.launched() == launch and not r.launches
        assert r.svc.store.is_open(order)
        assert any('automatic move held by its program hold; its current program is unproved' in line
                   for line in watch.service_holds(r.svc.runtime))
        if release == 'lift':
            command(r.svc, args(action='lift'))
        else:
            clock[0] = until
        r.svc.fresh_handoffs()

    assert fresh_handoff.load(r.svc.runtime, 'worker') == {**waiting, 'phase': 'done'}
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert not r.svc.store.is_open(order)
    assert not watch.service_holds(r.svc.runtime)


def replay_record(r, monkeypatch, **changes):
    before = r.seat.launched()
    data = dict(version=1, seat='worker', kind='failover', resume=False,
                at=post.now().isoformat(), phase=relaunch_intent.RELEASED,
                owner={'pid': 999, 'start': 'synthetic-ended'}, before=before.at,
                destination=dict(pool='second', harness='claude')) | changes
    r.seat.down()
    assert not r.seat.is_up
    monkeypatch.setattr(r.svc, 'seat', lambda _: r.seat)
    monkeypatch.setattr(relaunch_intent, '_gone', lambda _: True)
    relaunch_intent._write(r.svc.runtime, data)
    return data


@pytest.mark.parametrize(('fields', 'reason'), [
    ({}, 'its current program is unproved'),
    ({'source_program': 'codex', 'explicit_act': False}, 'the destination is on another program'),
])
def test_replay_hold_remains_pending_before_finish_and_lift_allows_it(running, monkeypatch, fields, reason):
    r = running
    command(r.svc, args())
    data = replay_record(r, monkeypatch, **fields)
    runtime = r.svc.runtime
    relaunch_intent.finish(r.svc)
    assert relaunch_intent.read(runtime, 'worker.json', r.seat.ship.seats) == data
    assert relaunch_intent.status(r.seat.ship) == [f'worker: automatic move held by its program hold; {reason}']
    assert not r.launches
    command(r.svc, args(action='lift'))
    relaunch_intent.finish(r.svc)
    assert r.seat.launched().pool == 'second' and len(r.launches) == 1
    assert not relaunch_intent.path(runtime, 'worker').exists()


@pytest.mark.parametrize('fields', [
    {'kind': 'select'},
    {'kind': 'relaunch'},
    {'kind': 'server-recovery', 'source_program': 'codex', 'explicit_act': True, 'explicit_pool': 'second'},
    {'source_program': 'claude', 'explicit_act': False},
])
def test_proved_same_program_and_explicit_choices_replay_with_hold(running, monkeypatch, fields):
    r = running
    command(r.svc, args())
    replay_record(r, monkeypatch, **fields)
    relaunch_intent.finish(r.svc)
    launch = r.seat.launched()
    assert launch.pool == 'second' and len(r.launches) == 1
    assert launch.pool_selected is None  # ordinary subscriptions do not carry a key-selection marker


def test_fresh_key_reselection_uses_recorded_source(running, monkeypatch):
    r = running
    command(r.svc, args())
    replay_record(r, monkeypatch, source_program='claude', explicit_act=False,
                  destination=dict(pool='third', harness='claude'))
    usage(r.svc, 'first', 0.1)  # earlier and open, but runs Codex
    monkeypatch.setattr(relaunch_intent, '_key_waits', lambda seat, pool: 'synthetic key wait' if pool == 'third' else None)
    relaunch_intent.finish(r.svc)
    assert r.seat.launched().pool == 'second' and r.seat.launched().resume is None
    assert len(r.launches) == 1


def test_explicit_recorded_key_choice_keeps_its_replay_admission(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'second', price=RETURN_RATES)
    command(r.svc, args())
    replay_record(r, monkeypatch, kind='server-recovery', source_program='codex',
                  explicit_act=True, explicit_pool='second')
    # A fallback key would wait for the third subscription. An explicit choice keeps its original admission.
    relaunch_intent.finish(r.svc)
    assert r.seat.launched().pool == 'second' and r.seat.launched().pool_selected == 'second'
    assert len(r.launches) == 1


def test_automatic_key_return_prefers_earlier_same_program_with_room(running, key_file):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third', price=RETURN_RATES)
    usage(r.svc, 'second', 1.0)
    r.svc.failover()
    assert r.seat.launched().pool == 'third'
    command(r.svc, args())
    usage(r.svc, 'first', 0.1)
    usage(r.svc, 'second', 0.1)
    assert r.svc._key_return_target(r.seat) == 'second'
    r.svc.failover()
    assert r.seat.launched().pool == 'second'
    assert len(return_reports(r)) == 1 and len(r.launches) == 2


def test_single_saved_pool_recovery_holds_when_source_is_unproved(choice_world, monkeypatch):
    w = choice_world('no-choice')
    command(w.svc, args('builder'))
    monkeypatch.setattr(program_holds, 'proved_source', lambda _: None)
    assert server_recovery.pass_once(w.svc) == 'failed'
    assert not w.starts
    assert 'builder: automatic move held by its program hold; its current program is unproved' in (
        server_recovery.read(w.ship.runtime)['stopped'])


def test_reselection_blocked_by_hold_leaves_finish_for_later(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'second', price=RETURN_RATES)
    spec = replace(r.seat.declaration, pools=('first', 'second'),
                   pool_choices={name: choice for name, choice in r.seat.declaration.pool_choices.items()
                                 if name in ('first', 'second')})
    r.seat._declaration = r.seat.spec = spec
    r.seat.ship.seats['worker'] = spec
    command(r.svc, args())
    replay_record(r, monkeypatch, source_program='claude', explicit_act=False)
    r.seat.move_to('second')
    r.seat.spec = spec.for_pool('second')
    usage(r.svc, 'first', 0.1)
    runtime = r.svc.runtime
    relaunch_intent.finish(r.svc)
    data = relaunch_intent.read(runtime, 'worker.json', r.seat.ship.seats)
    assert data['phase'] == relaunch_intent.RELEASED and 'finisher' not in data and not r.launches
    assert relaunch_intent.status(r.seat.ship) == [
        'worker: automatic move held by its program hold; the destination is on another program']
    command(r.svc, args(action='lift'))
    relaunch_intent.finish(r.svc)
    assert r.seat.launched().pool == 'first' and len(r.launches) == 1


def test_recorded_key_on_another_program_can_give_way_to_proved_source(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'second', price=RETURN_RATES)
    command(r.svc, args())
    replay_record(r, monkeypatch, source_program='codex', explicit_act=False)
    usage(r.svc, 'first', 0.1)
    relaunch_intent.finish(r.svc)
    assert r.seat.launched().pool == 'first' and r.seat.launched().harness == 'codex'
    assert len(r.launches) == 1
