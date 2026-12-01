"""Muse in the nightly check, on stand-ins only: no Muse program, provider, sign-in or paid input is reached.

Muse is planned although no seat runs it; its check home is contributor-off before any input; and the report
gives what the check used of Muse's week only from the check's own measured readings before and after its turn.
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import check, daily_live, program_use, seat as seatmod
from quarterdeck.harness import muse_home
from quarterdeck.harness.muse import AUTH_PENDING, MuseHarness
from quarterdeck.ship import Pool, SeatSpec, ShipError, load

FIXTURES = Path(__file__).parents[1] / 'fixtures/muse'
ZONE = timezone(timedelta(hours=-7))
NOW = datetime(2026, 11, 14, 23, 0, tzinfo=ZONE)
WEEK_RESET = 1894060800000  # ms; a fixed synthetic reset

SHIP = """\
[ship]
name = "daily"
operator = "operator"
code = "checkout"

[pools.fake]
provider = "synthetic"

[pools.muse]
provider = "meta"
config_dir = "{signin}"

[pools.check-grok]
provider = "xai"

[sessions.office]
title = "Office"
human = true

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
model = "fake-1"
"""


@pytest.fixture(autouse=True)
def private_daily_slots(tmp_path, monkeypatch):
    """Stand-in checks use private locks, never the running suite's real slots."""
    from quarterdeck import check_capacity
    root = tmp_path / 'private-test-slots'
    root.mkdir(mode=0o700)
    for name in check_capacity.NAMES:
        (root / name).touch(mode=0o600)
    monkeypatch.setattr(check_capacity, 'folder', lambda origin: root)


def signin(tmp_path) -> Path:
    folder = tmp_path / 'synthetic-signin'
    folder.mkdir(mode=0o700)
    (folder / 'auth.json').write_text('{"synthetic": true}\n')  # a stand-in file, never a credential
    return folder


def origin(tmp_path):
    folder = tmp_path / 'daily'
    folder.mkdir()
    (folder / 'ship.toml').write_text(SHIP.format(signin=signin(tmp_path)))
    return load(folder)


def test_only_muse_opts_in_to_planning_by_pool():
    from quarterdeck import harness
    assert [name for name in harness.NAMES
            if getattr(harness.get(name), 'daily_live_by_pool', False) is True] == ['muse']


def test_without_muses_pool_nothing_is_added(tmp_path):
    folder = tmp_path / 'poolless'
    folder.mkdir()
    (folder / 'ship.toml').write_text(SHIP.format(signin=signin(tmp_path)).replace(
        '[pools.muse]\nprovider = "meta"\nconfig_dir = "' + str(tmp_path / 'synthetic-signin') + '"\n', ''))
    ship = load(folder)
    assert 'muse' not in ship.pools
    assert daily_live.pooled(ship, []) == []


def test_the_muse_hold_is_gone_and_its_check_terms_stay():
    adapter = MuseHarness()
    assert daily_live.exclusions() == {}
    assert daily_live.checkable('muse')
    assert adapter.check_model == 'muse-wonder-1.0' and adapter.check_effort == 'minimal'
    assert adapter.minimal_check_task == 'Write OK to proof.txt.'
    assert adapter.check_model_reason('muse-wonder-1.0') is None
    for contributor in ('muse-wonder-1.0-contributor', 'muse-spark', 'muse-spark-2'):
        assert 'contributor model is not allowed' in adapter.check_model_reason(contributor)


def test_auth_pending_gates_nothing_in_the_framework():
    """The constant is a note: no module of the framework reads it, so it holds no launch or usage read."""
    source = Path(daily_live.__file__).parent
    users = [path for path in source.rglob('*.py') if 'AUTH_PENDING' in path.read_text()]
    assert [path.relative_to(source).as_posix() for path in users] == ['harness/muse.py']
    assert (source / 'harness/muse.py').read_text().count('AUTH_PENDING') == 1
    assert AUTH_PENDING


def test_the_nightly_entry_plans_muse_from_its_pool_though_no_seat_runs_it(tmp_path, monkeypatch):
    ship = origin(tmp_path)
    assert not any(spec.harness == 'muse' for spec in ship.seats.values())
    monkeypatch.setattr(seatmod, 'seats', lambda *args, **kwargs: [])
    monkeypatch.setattr(daily_live.Tmux, 'for_ship', lambda _: None)
    monkeypatch.setattr(program_use, 'collect', lambda ship, selected: (
        [{'harness': 'fake', 'working_now': False, 'last_turn_ended': None}], None))
    calls = []

    def runner(origin, program, root, qd):
        calls.append(program)
        return daily_live.CheckRun(program, 0, 'stood in', week=f'{program}: use of its week: stood in')

    message, failed = daily_live.run(ship, now=NOW, runner=runner, scratch=tmp_path / 'scratch')
    assert calls == ['muse'] and failed is False  # grok's pool alone plans nothing: only Muse opts in
    assert 'muse: use unknown; check passed\n  muse: use of its week: stood in\n' in message.body
    assert 'Muse was skipped' not in message.body
    assert 'fake: not a program a live check runs; not checked' in message.body


@pytest.fixture
def stand_in_muse(tmp_path, monkeypatch):
    """A Muse install marker and versioned binary that answer only ``usage --json``, and record what they saw."""
    folder = tmp_path / 'synthetic-install'
    folder.mkdir()
    (folder / '.muse-version').write_text('1.4.25-R1\n')
    program = folder / 'muse-bin-1.4.25-R1'
    program.write_text('#!' + sys.executable + '\n' + f'''import json, sys
from pathlib import Path
seen = Path({str(tmp_path / 'seen.jsonl')!r})
settings = Path('config/muse/settings.json')
with seen.open('a') as out:
    out.write(json.dumps({{'argv': sys.argv[1:], 'settings': json.loads(settings.read_text())
                          if settings.is_file() else None}}) + '\\n')
if sys.argv[1:] != ['usage', '--json']:
    sys.exit(9)
used = 40 + len(seen.read_text().splitlines())
print(json.dumps({{'schemaVersion': 1, 'allowance': {{
    'window': {{'usedPercent': 20, 'resetsAtMs': 1893459600000}},
    'weekly': {{'usedPercent': used, 'resetsAtMs': {WEEK_RESET}}}}}}}))
''')
    program.chmod(0o700)
    (folder / 'muse').symlink_to(program.name)
    monkeypatch.setenv('PATH', f'{folder}{os.pathsep}{os.environ.get("PATH", os.defpath)}')
    return tmp_path / 'seen.jsonl'


def check_seat(tmp_path, ship_folder: Path):
    """A check seat as check._check builds one for Muse: its check model and effort, its pool, a fresh home."""
    adapter = MuseHarness()
    pool = Pool('muse', 'meta', config_dir=signin(tmp_path))
    folder = ship_folder / 'runtime' / 'check' / 'check-muse-0001'
    task = folder / 'task'
    task.mkdir(parents=True)
    spec = SeatSpec('check-muse-0001', 'qd-check-muse-0001', 'worker', 'muse', ('muse',),
                    model=adapter.check_model, effort=adapter.check_effort, cwd=task)
    ship = SimpleNamespace(folder=ship_folder, runtime=ship_folder / 'runtime')
    return SimpleNamespace(ship=ship, spec=spec, name=spec.name, harness=adapter, pool=pool,
                           home=folder / 'home', _check_opening_readiness=None)


def seen(record: Path) -> list[dict]:
    return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []


def test_the_check_home_is_contributor_off_before_any_input(tmp_path, stand_in_muse):
    seat = check_seat(tmp_path, tmp_path / 'throwaway')
    events = []

    def up(*, resume):
        # The launch is the first moment any input could reach Muse. By then the home was built by the actual
        # adapter, carries the framework's own off setting, and the usage reading saw it off.
        assert resume is False
        settings = muse_home.seeded_settings(seat.home)
        assert settings is not None and settings['contributor_mode_enabled'] is False
        assert [entry['settings']['contributor_mode_enabled'] for entry in seen(stand_in_muse)] == [False]
        brief = seat.home.parent / 'brief.md'
        brief.write_text('')
        launch = seat.harness.launch(seat.spec, seat.pool, seat.home, brief, False, seat.harness.minimal_check_task)
        assert launch.argv[launch.argv.index('--contributor-mode') + 1] == 'off'
        assert launch.argv[launch.argv.index('--model') + 1] == 'muse-wonder-1.0'
        assert launch.argv[launch.argv.index('--reasoning-effort') + 1] == 'minimal'
        assert '--disable-request-user-input' in launch.argv
        assert launch.deferred_opening == 'Write OK to proof.txt.'  # nothing typed at launch; the door waits
        # No positive off line on the screen: the opening is refused, and so is a contributor-on screen.
        assert seat._check_opening_readiness(seat.home, None, '')[0] is False
        assert seat.harness.opening_readiness(seat.home, None) == (
            False, 'Muse startup screen unavailable; no opening input')
        on = seat.harness.screen((FIXTURES / '1.4.20/contributor-on-120x40.txt').read_text())
        assert seat._check_opening_readiness(seat.home, on, '')[0] is False
        assert not muse_home.previously_off(seat.home)  # building the home grants no proof of its own
        events.append('up')
        raise ShipError('stand-in: no program started')

    seat.up = up
    checks = check._probe_task_opening(seat, seat.harness.minimal_check_task, requested_model='muse-wonder-1.0')
    assert events == ['up']
    names = [step.name for step in checks]
    assert names[0] == 'native usage read before the turn' and checks[0].passed is True
    assert 'Muse contributor mode' in names
    contributor = checks[names.index('Muse contributor mode')]
    assert contributor.passed is False and contributor.reason == 'launch-setting-on'
    assert names[-1] == 'native usage read after the turn'
    assert [entry['argv'] for entry in seen(stand_in_muse)] == [['usage', '--json']] * 2
    assert all(entry['settings']['contributor_mode_enabled'] is False
               and entry['settings']['model'] == 'muse-wonder-1.0' for entry in seen(stand_in_muse))


def test_a_home_whose_off_setting_is_changed_refuses_before_any_reading_or_launch(tmp_path, stand_in_muse, monkeypatch):
    seat = check_seat(tmp_path, tmp_path / 'throwaway')
    build = seat.harness.build_home

    def build_then_turn_on(home, spec, pool, ship_home):
        result = build(home, spec, pool, ship_home)
        path = home / 'config/muse/settings.json'
        settings = json.loads(path.read_text())
        settings['contributor_mode_enabled'] = True
        path.write_text(json.dumps(settings))
        return result

    monkeypatch.setattr(seat.harness, 'build_home', build_then_turn_on)
    seat.up = lambda **_: pytest.fail('a home without its off setting was launched')
    checks = check._probe_task_opening(seat, seat.harness.minimal_check_task, requested_model='muse-wonder-1.0')
    assert seen(stand_in_muse) == []  # no usage call, no launch
    assert [step.name for step in checks] == ['native usage read before the turn']
    assert checks[0].passed is False
    usage = json.loads((seat.home.parent / 'usage-before.json').read_text())
    assert usage['called'] is False and usage['error'] == 'Muse check settings changed; no usage call'
    assert not seat.harness.opening_current(seat.home)
    brief = seat.home.parent / 'brief.md'
    brief.write_text('')
    with pytest.raises(ShipError, match='contributor-off settings changed'):
        seat.harness.launch(seat.spec, seat.pool, seat.home, brief, False, seat.harness.minimal_check_task)


def readings(runtime: Path, before: dict | None, after: dict | None, *, folder='check-muse-0001'):
    place = runtime / 'check' / folder
    place.mkdir(parents=True)
    for stage, data in (('before', before), ('after', after)):
        if data is not None:
            (place / f'usage-{stage}.json').write_text(json.dumps(data) + '\n')


def usage(weekly: float | None, reset: str = '2030-01-08T00:00:00+00:00', *, error=None, called=True):
    windows = [] if weekly is None else [
        {'name': 'window', 'used': .2, 'resets_at': '2030-01-01T05:00:00+00:00', 'error': None},
        {'name': 'weekly', 'used': weekly, 'resets_at': reset, 'error': None}]
    return {'windows': windows, 'read_at': '2030-01-01T00:00:00+00:00', 'error': error, 'called': called}


def test_the_week_line_comes_from_the_checks_own_two_readings(tmp_path, stand_in_muse):
    """The readings are written by check._check_usage itself, from the stand-in program, in the check seat's home."""
    seat = check_seat(tmp_path, tmp_path / 'throwaway')
    seat.harness.build_home(seat.home, seat.spec, seat.pool, None)
    assert check._check_usage(seat, 'before').passed is True
    assert check._check_usage(seat, 'after').passed is True
    assert daily_live.week_used('muse', seat.ship.runtime) == (
        'muse: use of its week: 1 percentage points measured (41% before the turn, 42% after; '
        'whole percents as the program reports them)')


@pytest.mark.parametrize('before,after,why', [
    (usage(.41), None, 'after the turn unavailable'),
    (None, usage(.42), 'before the turn unavailable'),
    (usage(None, error='Muse usage no_allowance'), usage(.42), 'before the turn unavailable'),
    (usage(.41, called=False), usage(.42), 'before the turn unavailable'),
    (usage(.41), usage(.02, reset='2030-01-15T00:00:00+00:00'), 'the week reset between the two readings'),
])
def test_without_two_comparable_readings_the_report_says_there_is_none(tmp_path, before, after, why):
    readings(tmp_path, before, after)
    assert daily_live.week_used('muse', tmp_path) == f'muse: use of its week: no measured reading ({why})'


def test_no_check_folder_or_two_of_them_is_no_reading(tmp_path):
    assert daily_live.week_used('muse', tmp_path) == 'muse: use of its week: no measured reading (the check took none)'
    readings(tmp_path, usage(.4), usage(.41))
    readings(tmp_path, usage(.4), usage(.41), folder='check-muse-0002')
    assert daily_live.week_used('muse', tmp_path).endswith('(the check left more than one)')


def test_a_program_that_names_no_week_gets_no_line(tmp_path):
    readings(tmp_path, usage(.4), usage(.41), folder='check-claude-0001')
    assert daily_live.week_used('claude', tmp_path) is None


def raw(runtime: Path, before: bytes, after: bytes):
    place = runtime / 'check' / 'check-muse-0001'
    place.mkdir(parents=True)
    (place / 'usage-before.json').write_bytes(before)
    (place / 'usage-after.json').write_bytes(after)


def weekly(used, *, reset='2030-01-08T00:00:00+00:00', read='2030-01-01T00:00:00+00:00', extra=()):
    data = usage(.4, reset)
    data['read_at'] = read
    data['windows'][1]['used'] = used
    data['windows'].extend(extra)
    return data


@pytest.mark.parametrize('before,after,why', [
    # ambiguous: two buckets of the week's name in one reading
    (weekly(.4, extra=[{'name': 'weekly', 'used': .1, 'resets_at': '2030-01-08T00:00:00+00:00', 'error': None}]),
     weekly(.41), 'before the turn unavailable'),
    # malformed shapes
    ({**weekly(.4), 'windows': {'weekly': .4}}, weekly(.41), 'before the turn unavailable'),
    ([weekly(.4)], weekly(.41), 'before the turn unavailable'),
    (weekly(.4, reset='not a time'), weekly(.41), 'before the turn unavailable'),
    (weekly(.4, reset='2030-01-08T00:00:00'), weekly(.41), 'before the turn unavailable'),  # no zone
    (weekly(.4, read=None), weekly(.41), 'before the turn unavailable'),
    (weekly('0.4'), weekly(.41), 'before the turn unavailable'),
    (weekly(True), weekly(.41), 'before the turn unavailable'),
    # out of range
    (weekly(-.01), weekly(.41), 'before the turn unavailable'),
    (weekly(.4), weekly(1.5), 'after the turn unavailable'),
    # out of order, and falling use within one window
    (weekly(.4, read='2030-01-01T00:10:00+00:00'), weekly(.41, read='2030-01-01T00:00:00+00:00'),
     'the readings are out of order'),
    (weekly(.41), weekly(.4, read='2030-01-01T00:10:00+00:00'), "the week's use fell between the two readings"),
])
def test_a_reading_that_cannot_be_compared_gives_no_figure(tmp_path, before, after, why):
    readings(tmp_path, before, after)
    assert daily_live.week_used('muse', tmp_path) == f'muse: use of its week: no measured reading ({why})'


@pytest.mark.parametrize('before', [b'{"windows": [{"name": "weekly", "used": NaN}]', b'\xff\xfe', b'{not json'])
def test_an_unreadable_or_nonfinite_reading_gives_fixed_words(tmp_path, before):
    raw(tmp_path, before, json.dumps(weekly(.41)).encode())
    assert daily_live.week_used('muse', tmp_path) == (
        'muse: use of its week: no measured reading (the readings could not be read)')


def test_a_nonfinite_fraction_in_valid_json_gives_no_figure(tmp_path):
    raw(tmp_path, json.dumps(weekly(float('nan'))).encode(), json.dumps(weekly(.41)).encode())
    assert daily_live.week_used('muse', tmp_path) == (
        'muse: use of its week: no measured reading (before the turn unavailable)')


def receipt_stub(path: Path, before: bytes) -> None:
    """A stand-in qd that leaves the given before-receipt in the throwaway's check folder, as a check would."""
    path.write_text('#!' + sys.executable + '\n' + f'''import sys
from pathlib import Path
place = Path(sys.argv[sys.argv.index('--ship') + 1]) / 'runtime' / 'check' / 'check-muse-0001'
place.mkdir(parents=True)
(place / 'usage-before.json').write_bytes({before!r})
print('minimal check stood in')
''')
    path.chmod(0o700)


@pytest.mark.parametrize('broken', ['receipt', 'reader'])
def test_an_invalid_receipt_never_keeps_the_throwaway(tmp_path, monkeypatch, broken):
    if daily_live.memory_root() is None:
        pytest.skip('no writable /dev/shm for a throwaway ship')
    stub = tmp_path / 'qd-stub'
    receipt_stub(stub, b'{not json')
    if broken == 'reader':
        def explode(*_):
            raise RuntimeError('synthetic reader fault')
        monkeypatch.setattr(daily_live, 'week_used', explode)
    result = daily_live.invoke(origin(tmp_path), 'muse', daily_live.memory_root(), str(stub))
    assert result.exit_code == 0 and result.retained is None
    assert result.week == 'muse: use of its week: no measured reading (the readings could not be read)'
    assert not Path(result.place).exists()


def test_the_copy_is_fenced_before_its_runtime_is_written_or_its_version_read(tmp_path, monkeypatch):
    """The nightly copy leaves its origin's runtime behind; it fences its own before anything of it is touched.

    Without the fence, a private version home is never made, and Muse's version is never read."""
    if daily_live.memory_root() is None:
        pytest.skip('no writable /dev/shm for a throwaway ship')
    fenced = []
    stage = daily_live.shipmod.stage_program_pin

    def stage_after_fence(origin, copied, program):
        fenced.append(('first write', (copied.runtime / '.git').is_dir()))
        return stage(origin, copied, program)

    monkeypatch.setattr(daily_live.shipmod, 'stage_program_pin', stage_after_fence)
    stub = tmp_path / 'qd-stub'
    stub.write_text('#!' + sys.executable + '\n' + f'''import json, sys
from pathlib import Path
runtime = Path(sys.argv[sys.argv.index('--ship') + 1]) / 'runtime'
with open({str(tmp_path / 'seen.json')!r}, 'w') as out:
    json.dump(dict(argv=sys.argv[1:], fenced=(runtime / '.git').is_dir()), out)
print('minimal check stood in')
''')
    stub.chmod(0o700)
    result = daily_live.invoke(origin(tmp_path), 'muse', daily_live.memory_root(), str(stub))
    seen = json.loads((tmp_path / 'seen.json').read_text())
    assert fenced == [('first write', True)]
    assert seen['fenced'] is True and seen['argv'][-3:] == ['check', 'muse', '--minimal']
    assert result.exit_code == 0 and result.retained is None and not Path(result.place).exists()
