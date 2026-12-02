"""Program holds with synthetic launch, allowance and service evidence."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import time

import pytest

from quarterdeck import caller_seat, cli, lifecycle, output, post, presentation, program_holds, servicectl
from quarterdeck import quota, resting_failover, status_snapshot, watch
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_cross_program_failover import running, usage  # noqa: F401
from .test_resting_failover import world, unprove  # noqa: F401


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
        with pytest.raises(ShipError, match='program hold path unsafe or unavailable'):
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
    with pytest.raises(ShipError, match='no seat named worker'):
        command(service, args())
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
    with pytest.raises(ShipError, match='worker: could not confirm whether the program hold changed; check qd status'):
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
    assert command(service, data) == f'worker: program hold set until {when}; current program unproved'
    assert list(program_holds.details(service.ship, service.seat)) == [
        f'worker: program hold until {when}. Reason: {REASON}']


def test_wall_keeps_current_program_until_expiry_and_then_moves_with_notice(running, monkeypatch):
    r = running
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
    assert launch.pool == 'rest'
    assert (launch.resume is None) is fresh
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
