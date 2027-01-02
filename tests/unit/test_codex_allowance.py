"""Offline status observations, joined events and service scheduling. No native executable or network."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from email.utils import format_datetime
from io import BytesIO
import json
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import ledger, ledger_reading, program_bundle, quota, usage_poll
from quarterdeck.harness import allowance, codex_release, codex_usage
from quarterdeck.harness.limits import Wall
from quarterdeck.ledger import Ledger
from quarterdeck.service import Service, ship_file_stamp
from quarterdeck.ship import Pool, ProgramPin

AT = datetime(2032, 1, 1, tzinfo=UTC)
WEEK = int((AT + timedelta(days=7)).timestamp())


def window(seconds=604800, used=42):
    return dict(limit_window_seconds=seconds, used_percent=used, reset_at=WEEK)


def record(at, used=30):
    return codex_usage.snapshot(dict(primary=dict(window_minutes=10080, used_percent=used, resets_at=WEEK),
                                     secondary=None), at)


class Response:
    def __init__(self, at=AT, status=200):
        self.headers = Message()
        self.headers['Date'] = format_datetime(at, usegmt=True)
        self.status = status
        self.slots = dict(primary_window=window(), secondary_window=None)

    def getheader(self, key):
        return self.headers.get(key)

    def read(self, bound):
        assert bound == allowance.LIMIT + 1
        return json.dumps(dict(rate_limit=self.slots, other='unused')).encode()


def package(tmp_path, version):
    programs = tmp_path / 'runtime' / 'programs'
    programs.mkdir(parents=True, mode=0o700)
    bundle = programs / 'synthetic'
    (bundle / 'bin').mkdir(parents=True, mode=0o700)
    bundle.chmod(0o700)
    entry = bundle / codex_release.ENTRY
    entry.write_bytes(b'synthetic')
    entry.chmod(0o500)
    layout = bundle / 'codex-package.json'
    target = 'x86_64-unknown-linux-musl'
    layout.write_text(json.dumps(dict(entrypoint='bin/codex', version=version, target=target)))
    layout.chmod(0o400)
    digest = program_bundle.bundle_digest(bundle, codex_release.ENTRY)
    claimed = programs / codex_release.bundle_name(version, target, digest)
    bundle.rename(claimed)
    pin = ProgramPin('codex', claimed / codex_release.ENTRY, digest, claimed)
    return pin, programs, target


def test_exact_release_and_package_layout(tmp_path, monkeypatch):
    pin, programs, target = package(tmp_path, '0.177.1')
    ship = SimpleNamespace(program_pins={}, program_candidates={'codex': pin})
    assert not allowance.measured(ship)
    ship.program_pins['codex'] = pin
    assert allowance.measured(ship) == '/backend-api/wham/usage'
    claimed, digest = pin.bundle, pin.sha256
    monkeypatch.setitem(codex_release.STATUS_PATHS, '0.180.0', '/synthetic')
    newer = programs / codex_release.bundle_name('0.180.0', target, digest)
    claimed.rename(newer)
    ship.program_pins['codex'] = replace(pin, path=newer / codex_release.ENTRY, bundle=newer)
    assert not allowance.measured(ship)


@pytest.fixture
def offline(tmp_path, monkeypatch):
    pool = Pool('plan', 'openai', tmp_path)
    auth = tmp_path / 'auth.json'
    auth.write_text(json.dumps(dict(auth_mode='chatgpt', tokens=dict(access_token='example', account_id='sample'))))
    auth.chmod(0o600)
    calls = []
    state = SimpleNamespace(response=Response(), pool=pool, auth=auth, calls=calls, change=lambda: None)

    class Connection:
        def __init__(self, host, timeout):
            assert host == 'chatgpt.com' and timeout <= allowance.TIMEOUT

        def request(self, method, path, headers):
            calls.append((method, path))
            assert headers == {'Authorization': 'Bearer example', 'ChatGPT-Account-Id': 'sample',
                               'Accept': 'application/json', 'User-Agent': 'quarterdeck/usage-observation'}

        def getresponse(self):
            state.change()
            return state.response

        def close(self):
            state.closed = True

    monkeypatch.setattr(allowance.http.client, 'HTTPSConnection', Connection)
    monkeypatch.setattr(allowance, 'datetime', SimpleNamespace(now=lambda tz: AT, fromisoformat=datetime.fromisoformat))
    return state


def current_read(offline):
    return allowance.read(offline.pool, lambda: True, codex_release.STATUS_PATHS['0.177.1'])


def test_only_a_measured_package_reads_its_own_path(offline, tmp_path, monkeypatch):
    pin, _, _ = package(tmp_path, '0.999.1')
    ship = SimpleNamespace(program_pins={'codex': pin})
    result = allowance.observe(ship, offline.pool, lambda: True)
    usage = allowance.decode(json.dumps(result), offline.pool, AT, AT)
    assert usage.error == allowance.UNMEASURED and not usage.called and not usage.windows
    assert offline.calls == []
    monkeypatch.setitem(codex_release.STATUS_PATHS, '0.999.1', '/synthetic')
    assert allowance.observe(ship, offline.pool, lambda: True)['error'] is None
    assert offline.calls == [('GET', '/synthetic')]
    pin.path.chmod(0o700)
    pin.path.write_bytes(b'changed')
    pin.path.chmod(0o500)
    assert allowance.observe(ship, offline.pool, lambda: True) == dict(error=allowance.UNMEASURED)
    assert offline.calls == [('GET', '/synthetic')]


@pytest.mark.parametrize('fault', [None, 'pin', 'layout', 'digest', 'changed'])
def test_record_only_requires_a_verified_current_package(offline, tmp_path, fault):
    pin, programs, target = package(tmp_path, '0.177.1' if fault == 'layout' else '0.180.0')
    if fault == 'pin':
        pin = replace(pin, path=pin.bundle / 'codex')
    elif fault == 'layout':
        # Correct digest and name, but the package itself declares a different version.
        claimed = programs / codex_release.bundle_name('0.180.0', target, pin.sha256)
        pin.bundle.rename(claimed)
        pin = replace(pin, path=claimed / codex_release.ENTRY, bundle=claimed)
    elif fault == 'digest':
        pin.path.chmod(0o700)
        pin.path.write_bytes(b'changed')
        pin.path.chmod(0o500)
    ship = SimpleNamespace(program_pins={'codex': pin})
    result = allowance.observe(ship, offline.pool, lambda: fault != 'changed')
    assert offline.calls == []
    if fault:
        assert result == dict(error=allowance.CHANGED if fault == 'changed' else allowance.UNMEASURED)
    else:
        assert result == dict(skipped='0.180.0')
        usage = allowance.decode(json.dumps(result), offline.pool, AT, AT)
        assert isinstance(usage, allowance.RecordOnly)
        assert not usage.called and not usage.error and not usage.windows


def test_measured_current_request(offline, tmp_path):
    pin, _, _ = package(tmp_path, '0.177.1')
    ship = SimpleNamespace(program_pins={'codex': pin})
    assert allowance.observe(ship, offline.pool, lambda: True)['error'] is None
    assert offline.calls == [('GET', '/backend-api/wham/usage')]


@pytest.mark.parametrize('status,error', [(200, None), (302, allowance.FAILED), (401, allowance.REFUSED),
                                          (403, allowance.REFUSED), (429, allowance.FAILED)])
def test_one_read_and_only_normalized_evidence(offline, status, error):
    offline.response.status = status
    offline.response.headers['Retry-After'] = '900'
    before = allowance.generation(offline.pool)
    result = current_read(offline)
    assert offline.calls == [('GET', '/backend-api/wham/usage')] and offline.closed
    assert before == allowance.generation(offline.pool)
    raw = json.dumps(result)
    assert all(value not in raw for value in ('example', 'sample', 'unused'))
    usage = allowance.decode(raw, offline.pool, AT, AT)
    assert usage.error == error
    if error:
        assert usage.retry_after == 900 and not usage.windows
    else:
        assert usage.read_at == AT and usage.absent == ('5h',)
        only, = usage.windows
        assert only.bucket_name == allowance.STATUS and replace(only, bucket_name=None) == record(AT, 42).windows[0]


@pytest.mark.parametrize('bad', ['missing', 'duplicate', 'fraction', 'reset', 'duration', 'date', 'future', 'bucket'])
def test_unproved_snapshot_does_not_supply_room(offline, bad):
    response = offline.response
    slots = response.slots
    if bad == 'missing':
        del slots['secondary_window']
    elif bad == 'duplicate':
        slots['secondary_window'] = window()
    elif bad == 'fraction':
        slots['primary_window']['used_percent'] = True
    elif bad == 'reset':
        slots['primary_window']['reset_at'] = int(AT.timestamp())
    elif bad == 'duration':
        slots['primary_window']['limit_window_seconds'] = 604801
    elif bad == 'date':
        del response.headers['Date']
    elif bad == 'future':
        response.headers.replace_header('Date', format_datetime(AT + timedelta(seconds=1), usegmt=True))
    else:
        slots['limit_id'] = 'another'
    assert current_read(offline)['error'] == allowance.INVALID


def test_full_window_survives_an_unproved_sibling_without_proving_room(offline):
    offline.response.slots.update(primary_window=window(18000, 100), secondary_window=window(604800, 'unknown'))
    result = current_read(offline)
    usage = allowance.decode(json.dumps(result), offline.pool, AT, AT)
    assert usage.error == allowance.INVALID and not usage.absent
    assert [(w.name, w.used) for w in usage.windows] == [('5h', 1), ('7d', None)]


def test_explicit_null_and_window_duration_follow_the_record_reader(offline):
    offline.response.slots.update(primary_window=window(18000, 0), secondary_window=window(604800, 95))
    usage = allowance.decode(json.dumps(current_read(offline)), offline.pool, AT, AT)
    assert [(w.name, w.used) for w in usage.windows] == [('5h', 0), ('7d', .95)]


@pytest.mark.parametrize('when', ['before', 'during', 'after'])
def test_incomplete_or_changing_file_means_one_failure(offline, when):
    def change():
        offline.auth.write_text('{')

    if when == 'before':
        change()
    if when == 'during':
        offline.change = change
    result = current_read(offline)
    if when == 'after':
        change()
    usage = allowance.decode(json.dumps(result), offline.pool, AT, AT)
    assert usage.error == (allowance.UNAVAILABLE if when == 'before' else allowance.CHANGED)
    assert not usage.windows and len(offline.calls) == int(when != 'before')


class Child:
    def __init__(self):
        self.returncode = None
        self.stdout = BytesIO()

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9

    def skip(self):
        self.stdout = BytesIO(json.dumps(dict(skipped='0.180.0')).encode())
        self.returncode = 0

    def finish(self, at=AT, used=42, error=None, retry=None):
        slots = dict(primary=dict(window_minutes=10080, used_percent=used, resets_at=WEEK), secondary=None)
        result = dict(error=error, retry=retry) if error else dict(at=at.isoformat(), slots=slots, generation=[1])
        self.stdout = BytesIO(json.dumps(result).encode())
        self.returncode = 0


@pytest.fixture
def world(tmp_path, monkeypatch):
    state = SimpleNamespace(now=AT, children=[], events={}, logs=[], launches=[])
    ship = SimpleNamespace(file=tmp_path / 'ship.toml', folder=tmp_path, pools={'plan': Pool('plan', 'openai', tmp_path)})
    ship.file.write_text('# synthetic')
    path = tmp_path / 'ledger.sqlite'

    def restart():
        if hasattr(state, 'svc'):
            state.svc.ledger.close()
        state.svc = SimpleNamespace(ship=ship, ship_stamp=ship_file_stamp(ship), ledger=Ledger(path),
                                    usage_read={}, usage_hold={}, usage_logged={}, resolved_seats=lambda: (),
                                    log=lambda event, **fields: state.logs.append((event, fields)))

    def start(args, **kwargs):
        # The exact isolated launch and its whole environment, as key_launch's own tests assert its words.
        assert args[:5] == [sys.executable, '-I', '-B', '-m', allowance.__name__]
        assert set(kwargs['env']) <= set(usage_poll.CHILD_ENVIRONMENT) and 'PYTHONPATH' not in kwargs['env']
        assert kwargs['env'] == {k: os.environ[k] for k in usage_poll.CHILD_ENVIRONMENT if k in os.environ}
        state.launches.append((list(args), dict(kwargs)))
        name = args[6]
        with Ledger.reading(path) as other:
            assert other.db.execute('SELECT error FROM usage_polls WHERE pool=?', (name,)).fetchone() == (usage_poll.PENDING,)
        child = Child()
        state.children.append(child)
        return child

    def tick(seconds=0):
        state.now = AT + timedelta(seconds=seconds)
        with Service.non_accounting(state.svc, 'refresh_usage'):
            quota.refresh_declared(state.svc)

    def records(service, pool, reader):
        return state.events.get(pool.name, codex_usage.read([], state.now))

    clock = SimpleNamespace(now=lambda tz=None: state.now, fromisoformat=datetime.fromisoformat)
    monkeypatch.setattr(quota, 'datetime', clock)
    monkeypatch.setattr(ledger_reading, 'datetime', clock)
    monkeypatch.setattr(usage_poll, 'time', SimpleNamespace(monotonic=lambda: (state.now - AT).total_seconds()))
    monkeypatch.setattr(usage_poll, 'subprocess', SimpleNamespace(Popen=start, DEVNULL=-3, PIPE=-1))
    monkeypatch.setattr(allowance, 'generation', lambda pool: [1])
    monkeypatch.setattr(quota, '_records', records)
    state.tick, state.restart = tick, restart
    restart()
    yield state
    state.svc.ledger.close()


def test_the_child_starts_isolated_from_the_working_directory_and_python_variables(world, tmp_path, monkeypatch):
    """The launch's own flags keep a planted package in the service's working directory or on PYTHONPATH from
    being imported in the child that reads the sign-in. The planted package only writes a mark; the child is given a
    spent deadline, so a real allowance module ends at once, before the ship file, the sign-in or the network."""
    monkeypatch.setenv('PYTHONPATH', str(tmp_path / 'variable'))
    world.tick()
    (args, kwargs), = world.launches
    assert 'PYTHONPATH' not in kwargs['env']
    mark = tmp_path / 'imported'
    for folder in ('cwd', 'variable'):
        package = tmp_path / folder / 'quarterdeck'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text(f'open({str(mark)!r}, "a").write({folder!r})\n')
    environment = dict(kwargs['env'], PYTHONPATH=str(tmp_path / 'variable'))
    child = subprocess.run([*args[:5], str(tmp_path), 'plan', '[]', '0', str(os.getpid())], cwd=tmp_path / 'cwd',
                           env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert not mark.exists(), mark.read_text()
    assert child.returncode == 0 or b'ModuleNotFoundError' in child.stderr


def test_idle_poll_nonblocking_no_turn_or_accounting_invalidation(world):
    svc = world.svc
    before = svc.ledger.db.total_changes
    world.tick()
    world.tick(1)
    assert len(world.children) == 1 and not svc.ledger.db.in_transaction
    world.children[0].finish()
    world.tick(2)
    assert svc.non_accounting_writes == svc.ledger.db.total_changes - before
    assert svc.ledger.db.execute('SELECT COUNT(*) FROM turns').fetchone() == (0,)
    world.tick(70)
    data = ledger_reading.collect(svc.ledger)
    assert len(data['windows']) == 1 and data['windows'][0]['age_seconds'] == 70
    assert '42% used (Codex status)' in '\n'.join(ledger_reading.render(data))
    assert svc.ledger.usage.absent(world.now) == {('plan', '5h')}
    world.restart()
    world.tick(301)
    assert len(world.children) == 1
    world.tick(302)
    assert len(world.children) == 2


@pytest.mark.parametrize('expiry', [600, 3600], ids=['reset', 'age'])
def test_skipped_poll_preserves_record_until_expiry_and_never_proves_a_move(world, monkeypatch, expiry):
    monkeypatch.setattr(ledger, 'datetime', quota.datetime)
    ship, book = world.svc.ship, world.svc.ledger
    usage = record(AT)
    if expiry == 600:
        usage = replace(usage, windows=(replace(usage.windows[0], resets_at=AT + timedelta(seconds=expiry)),))
    world.events['plan'] = usage
    world.tick()
    original, = book.usage.rows('plan')
    assert original.bucket_name == allowance.RECORD and original.read_at == AT.isoformat()
    world.tick(300)
    child, = world.children
    child.skip()
    world.tick(301)
    assert book.usage.rows('plan') == [original]
    assert book.quota.last_attempt('plan') == AT and book.usage.absent(world.now) == {('plan', '5h')}
    assert not world.logs
    data = ledger_reading.collect(book)
    poll, = data['usage_polls']
    assert poll['error'] is None and poll['skipped'] == allowance.SKIPPED
    assert allowance.SKIPPED in '\n'.join(ledger_reading.render(data))
    world.tick(599)
    assert len(world.children) == 1
    world.now = AT + timedelta(seconds=expiry - 1)
    assert book.usage_known('plan') and quota.cached_open(ship, book, 'plan')
    world.now += timedelta(seconds=1)
    assert not book.usage_known('plan') and not quota.cached_open(ship, book, 'plan')
    seat = SimpleNamespace(ship=ship, pool=ship.pools['plan'], name='worker')
    assert not quota.current_walled(seat, book)


def test_skip_without_a_reading_leaves_usage_unknown_after_restart(world):
    world.tick()
    world.children[0].skip()
    world.tick(1)
    world.restart()
    world.tick(300)
    book = world.svc.ledger
    assert len(world.children) == 1 and not world.logs
    assert book.quota.last_attempt('plan') is None and not book.usage.rows('plan')
    assert not quota.cached_open(world.svc.ship, book, 'plan')
    world.tick(301)
    assert len(world.children) == 2


@pytest.mark.parametrize('error', [allowance.REFUSED, allowance.UNMEASURED])
def test_skip_cannot_erase_a_real_failure_or_announce_recovery(world, error):
    world.events['plan'] = record(AT - timedelta(minutes=6))
    world.tick()
    world.children[0].finish(error=error)
    world.tick(1)
    book = world.svc.ledger
    failed, = book.usage.rows('plan')
    assert error in failed.error and not failed.current(world.now)
    world.tick(301)
    world.children[1].skip()
    world.tick(302)
    assert book.usage.rows('plan') == [failed]
    assert error in '\n'.join(book.quota.usage_notes())
    assert world.logs == [('usage', dict(pool='plan', error=error, no_call=error == allowance.UNMEASURED))]


@pytest.mark.parametrize('failure', [False, True])
def test_record_change_during_skipped_poll_still_counts(world, failure):
    world.events['plan'] = record(AT - timedelta(minutes=6))
    world.tick()
    at = AT + timedelta(seconds=1)
    world.events['plan'] = codex_usage.unknown('joined record unreadable', at) if failure else record(at, 75)
    world.children[0].skip()
    world.tick(2)
    rows = world.svc.ledger.usage.rows('plan')
    if failure:
        assert rows and all(row.error == 'joined record unreadable' for row in rows)
    else:
        only, = rows
        assert only.current(world.now) and only.used == .75 and only.read_at == at.isoformat()


def test_record_first_stale_replay_and_newer_recovery(world):
    world.events['plan'] = record(AT)
    world.tick()
    assert not world.children
    world.tick(300)
    world.children[0].finish(world.now)
    world.tick(301)
    world.tick(361)
    book = world.svc.ledger
    row, = book.usage.rows('plan')
    assert row.used == .42 and row.current(world.now) and row.read_at == (AT + timedelta(seconds=300)).isoformat()
    assert book.usage.absent(world.now) == {('plan', '5h')}
    world.events['plan'] = record(world.now, 50)
    world.tick(421)
    row, = book.usage.rows('plan')
    assert row.used == .5 and row.bucket_name == allowance.RECORD
    assert len(world.children) == 1


@pytest.mark.parametrize('failure', [None, allowance.REFUSED])
def test_new_event_during_request_wins_even_over_failure(world, failure):
    world.tick()
    world.events['plan'] = record(AT + timedelta(seconds=1), 75)
    world.children[0].finish(error=failure)
    world.tick(2)
    row, = world.svc.ledger.usage.rows('plan')
    assert row.used == .75 and row.current(world.now)
    assert ledger_reading.collect(world.svc.ledger)['usage_polls'][0]['error'] == failure


def test_newer_cached_event_wins_and_cannot_be_invalidated_by_old_replays(world):
    world.tick()
    book = world.svc.ledger
    at = AT + timedelta(seconds=1)
    book.record_usage('plan', record(at, 60))
    world.events['plan'] = record(AT - timedelta(minutes=10))
    world.children[0].finish()
    world.tick(2)
    world.tick(62)
    only, = book.usage.rows()
    assert only.used == .6 and only.read_at == at.isoformat() and only.current(world.now)
    assert book.usage.absent(world.now) == {('plan', '5h')}


def test_conflicting_tie_is_not_room(world):
    world.tick()
    world.events['plan'] = record(AT)
    world.children[0].finish()
    world.tick(1)
    assert not world.svc.ledger.usage_known('plan')
    assert usage_poll.CONFLICT in '\n'.join(ledger_reading.render(ledger_reading.collect(world.svc.ledger)))


def test_failure_age_wall_restart_and_retry_hold_survive_record_checks(world):
    world.events['plan'] = record(AT - timedelta(seconds=350), 100)
    world.tick()
    world.children[0].finish(error=allowance.REFUSED, retry=900)
    world.tick(1)
    world.tick(61)
    book = world.svc.ledger
    assert book.walls(now=world.now, pool='plan')
    data = ledger_reading.collect(book)
    assert not data['windows'][0]['current'] and data['windows'][0]['age_seconds'] == 411
    assert allowance.REFUSED in '\n'.join(ledger_reading.render(data))
    world.events['plan'] = record(world.now, 55)
    world.tick(121)
    assert book.usage.rows('plan')[0].current(world.now)
    world.restart()
    world.tick(900)
    assert len(world.children) == 1
    world.tick(901)
    assert len(world.children) == 2


def test_interruption_and_wall_cannot_shorten_reservation(world):
    world.tick()
    world.restart()
    world.tick(1)
    book = world.svc.ledger
    assert allowance.INTERRUPTED in '\n'.join(book.quota.usage_notes())
    later = AT + timedelta(seconds=2)
    book.quota.observe('synthetic', 'seat', 'plan', Wall('one', later, later + timedelta(hours=1)), later)
    world.tick(3)
    world.tick(314)
    assert len(world.children) == 1
    world.tick(315)
    assert len(world.children) == 2


def test_changed_declaration_or_timeout_cannot_publish(world):
    world.tick()
    world.children[0].finish()
    world.svc.ship.file.write_text('# new declaration')
    world.tick(1)
    assert not world.svc.ledger.usage.rows('plan')
    assert allowance.CHANGED in '\n'.join(world.svc.ledger.quota.usage_notes())
    world.restart()
    world.tick(301)
    world.tick(320)
    assert world.children[-1].returncode == -9
    assert allowance.INTERRUPTED in '\n'.join(world.svc.ledger.quota.usage_notes())


def test_two_plans_have_independent_jobs_and_key_has_none(world):
    pools = world.svc.ship.pools
    pools['other'] = Pool('other', 'openai', pools['plan'].config_dir / 'other')
    pools['key'] = Pool('key', 'openai', api_key='keys:synthetic')
    world.tick()
    assert len(world.children) == 2
    world.children[1].finish(used=88)
    world.tick(1)
    assert world.svc.ledger.pool_windows()[0][:3] == ('other', '7d', .88)
    del pools['plan']
    world.tick(2)
    assert world.children[0].returncode == -9


def test_failed_reservation_launches_nothing_and_failed_settlement_rolls_back(world):
    book = world.svc.ledger
    book.db.execute("CREATE TRIGGER fail BEFORE INSERT ON usage_polls BEGIN SELECT RAISE(ABORT,'fault'); END")
    with pytest.raises(sqlite3.IntegrityError):
        world.tick()
    assert not world.children and not book.db.in_transaction
    book.db.execute('DROP TRIGGER fail')
    world.tick(60)
    world.children[0].finish(world.now)
    book.db.execute("CREATE TRIGGER fail BEFORE INSERT ON usage_reads BEGIN SELECT RAISE(ABORT,'fault'); END")
    with pytest.raises(sqlite3.IntegrityError):
        world.tick(61)
    assert not book.pool_windows() and not book.db.in_transaction
    assert book.db.execute('SELECT error FROM usage_polls').fetchone() == (usage_poll.PENDING,)


def test_active_failure_transitions_only_after_commit(world):
    def attempt(seconds, error):
        world.tick(seconds)
        assert len(world.children) == seconds // 301 + 1
        world.children[-1].finish(world.now, error=error)
        world.tick(seconds + 1)
        assert world.svc.ledger.db.execute(
            'SELECT error FROM usage_polls WHERE pool=?', ('plan',)).fetchone() == (error,)

    attempt(0, allowance.REFUSED)
    attempt(301, allowance.REFUSED)
    attempt(602, allowance.UNAVAILABLE)
    attempt(903, allowance.UNAVAILABLE)
    attempt(1204, None)
    attempt(1505, None)
    attempt(1806, allowance.REFUSED)
    assert [fields for event, fields in world.logs if event == 'usage'] == [
        dict(pool='plan', error=allowance.REFUSED, no_call=False),
        dict(pool='plan', error=allowance.UNAVAILABLE, no_call=True),
        dict(pool='plan', recovered=True, no_call=False),
        dict(pool='plan', error=allowance.REFUSED, no_call=False),
    ]


def test_passive_recovery_is_independent_and_rollback_cannot_announce(world):
    world.tick()
    world.children[0].finish(error=allowance.FAILED)
    world.tick(1)
    world.events['plan'] = record(AT + timedelta(seconds=10))
    world.tick(61)
    assert world.svc.ledger.usage.rows('plan')[0].current(world.now)
    world.tick(361)
    world.children[1].finish(error=allowance.FAILED)
    world.tick(362)
    world.tick(662)
    world.children[2].finish(world.now)
    world.svc.ledger.db.execute("CREATE TRIGGER fail BEFORE UPDATE ON usage_polls BEGIN SELECT RAISE(ABORT,'fault'); END")
    with pytest.raises(sqlite3.IntegrityError):
        world.tick(663)
    assert [fields for event, fields in world.logs if event == 'usage'] == [
        dict(pool='plan', error=allowance.FAILED, no_call=False)]
