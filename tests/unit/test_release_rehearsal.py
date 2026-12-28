"""The uncounted release rehearsal's runner, on generated bundles, a stand-in adapter and a stand-in for the leased
subscription path: identity, the gates, cleanup and the report on every path, and that nothing of a credential
reaches its evidence. No program runs and no account is used.
"""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace

import pytest

from quarterdeck import program_bundle, release_rehearsal as rr
from quarterdeck.harness import codex_release

MARKER = 'qd-generated-credential-marker-7f3a91'  # a fake credential's unique text: it must reach no evidence
TARGET = 'x86_64-unknown-linux-musl'
STAND_IN = '#!/bin/sh\nexec sleep 600\n'


def make_bundle(runtime: Path, version: str, text: str = STAND_IN) -> str:
    """A bundle laid out as the ship stages one: bin/codex 0500 in owned 0700 folders, named by its digest."""
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = programs / f'staging-{version}'
    (staging / 'bin').mkdir(mode=0o700, parents=True)
    os.chmod(staging, 0o700)
    entry = staging / 'bin' / 'codex'
    entry.write_text(text)
    entry.chmod(0o500)
    digest = program_bundle.bundle_digest(staging, Path('bin/codex'))
    staging.rename(programs / f'codex-{version}-{TARGET}-{digest}')
    return digest


KEY = 'e' * 64  # the installed code's attempt key in these tests (rr.installed_key; its own tests prove it)


@pytest.fixture
def ship(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, 'installed_key', lambda origin, program: KEY)
    folder = tmp_path / 'project' / 'ships' / 'example'
    runtime = folder / 'runtime'
    runtime.mkdir(parents=True)
    (folder / 'ship.toml').write_text('[ship]\nname = "example"\n')
    candidate = make_bundle(runtime, '0.177.1')
    baseline = make_bundle(runtime, '0.166.0', STAND_IN + '# the release before\n')
    origin = SimpleNamespace(folder=folder, runtime=runtime, file=folder / 'ship.toml', program_pins={}, seats={},
                             pools={}, workspace=tmp_path / 'workspace')
    return origin, candidate, baseline


class StandIn:
    """A rehearsal adapter whose every step can be made to fail; it keeps structure only, as the real one does."""

    RELEASE_DIRECTORY = codex_release.RELEASE_DIRECTORY
    ENTRY = codex_release.ENTRY
    OBSERVATIONS = ('framing', 'input-boundary')

    def __init__(self, fail=None, pool=('valid', 'valid', 'valid')):  # at each version's use, then after
        self.fail, self.pool, self.alarms, self.pool_reads = fail, list(pool), [], 0

    def receipts(self, ship):
        return {}

    def geometry(self, ship):
        return [SimpleNamespace(width=80, path_cells=106, label='fixed-80')]

    def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
        (place / 'home').mkdir()
        (place / 'home' / 'auth.json').write_text(MARKER)  # as a credential copy would lie in a disposable
        if self.fail == 'startup':
            raise RuntimeError(MARKER)
        return dict(verdict='passed', screen=dict(kind='framed' if bundle.version == '0.177.1' else 'plain'),
                    ran=[bundle.digest])  # as read from the process

    def exercise(self, origin, bundle, reading, *, tracked, sockets, guard, gate, servers=None):
        def run(copied, tmux, qd, env):
            guard(copied)
            try:
                gate.admit([bundle.digest])  # the actual launch, confirmed
                gate.take('tool')
                gate.take('plain')
            except rr.Refused as error:  # as the real adapter keeps a gate's hold
                reading['held'] = str(error)
                return
            reading['paid_turns'] = 2
            reading['ran'] = [bundle.digest]
            if self.fail == 'exercise':
                raise RuntimeError(MARKER)
            reading['cases'] = {'launch': dict(verdict='passed'), 'tool': dict(verdict='failed', reason='unproved (tool)')}
            reading['input_boundary'] = {'tool': 'final-newline-dropped'}
        return run

    def observations(self, version):
        starts = version.get('startup', [])
        live = version.get('live', {})
        return {'framing': sorted({s['screen']['kind'] for s in starts if s.get('verdict') == 'passed'}) or None,
                'input-boundary': live.get('input_boundary')}

    def pool_sign_in(self, ship):
        self.pool_reads += 1
        return self.pool.pop(0)

    def alarm_signed_out(self, ship, reading):
        self.alarms.append(reading)


def stand_in_invoke(fail=None, retain=False):
    """daily_live.invoke's stand-in: a disposable with a credential copy in it, the exercise, and its teardown."""
    calls = []

    def invoke(origin, program, root, *, exercise, artifact, discovered=False):
        parent = root / f'qd-daily-live-{len(calls):016x}'
        (parent / 'home').mkdir(parents=True, mode=0o700)
        (parent / 'home' / 'auth.json').write_text(MARKER)
        copied = SimpleNamespace(folder=parent / origin.folder.name, file=parent / origin.folder.name / 'ship.toml')
        calls.append(dict(artifact=artifact.sha256, discovered=discovered))
        try:
            if fail == 'invoke':
                raise OSError(MARKER)
            exercise(copied, SimpleNamespace(socket=None, server_pid=lambda: None), 'qd', {})
            code = 0
        except Exception:
            code = None
        if not retain:
            shutil.rmtree(parent)
        return SimpleNamespace(exit_code=code, retained='kept' if retain else None, not_tested=None)
    invoke.calls = calls
    return invoke


CODE = rr.Code('worktree', 'a' * 40, 'b' * 40, '/generated')
SWEEP_HOLD = rr.sweep_hold  # the real reading, kept before the autouse fixture quiets it for the other tests


def run(ship, tmp_path, *, adapter=None, live=False, invoke=None, delivered=None, now=None):
    origin, candidate, baseline = ship
    return rr.rehearse(origin, 'codex', candidate, baseline, live=live, root=tmp_path / 'tmp', invoke=invoke,
                       code=CODE, rehearsal=adapter or StandIn(), deliver=delivered.append if delivered is not None else None,
                       now=now)


def evidence_text(result) -> str:
    folder = Path(result.evidence)
    return '\n'.join(path.read_text() for path in folder.iterdir())


def root_of(tmp_path):
    return tmp_path / 'tmp' / f'{rr.ROOT_PREFIX}{os.getuid()}'


@pytest.fixture(autouse=True)
def quiet_sweep(monkeypatch):
    monkeypatch.setattr(rr, 'sweep_hold', lambda now=None, **_: None)


# -- identity ----------------------------------------------------------------------------------------------------

def test_a_bundle_is_bound_by_its_verified_tree_and_named_by_version_and_source(ship):
    origin, candidate, baseline = ship
    bound = rr.bind_bundle(origin, 'codex', candidate, StandIn())
    assert (bound.version, bound.target, bound.digest, bound.source) == ('0.177.1', TARGET, candidate, 'retained-pin')
    assert bound.identity()['path'].startswith('runtime/programs/codex-0.177.1-')
    signed = StandIn()
    signed.receipts = lambda ship: {candidate: 'c' * 64}
    assert rr.bind_bundle(origin, 'codex', candidate, signed).identity()['archive_sha256'] == 'c' * 64
    assert rr.bind_bundle(origin, 'codex', candidate, signed).source == 'signature-verified'


@pytest.mark.parametrize('digest', ['', 'f' * 64, 'abc'])
def test_an_unknown_or_partial_digest_binds_nothing(ship, digest):
    with pytest.raises(rr.Refused):
        rr.bind_bundle(ship[0], 'codex', digest, StandIn())


def test_a_changed_byte_holds_the_run_before_its_launch(ship):
    origin, candidate, _ = ship
    bound = rr.bind_bundle(origin, 'codex', candidate, StandIn())
    entry = bound.pin.path
    entry.chmod(0o700)
    entry.write_text(STAND_IN + '# changed\n')
    entry.chmod(0o500)
    with pytest.raises(rr.Refused, match='changed before its launch'):
        rr.recheck(bound)
    with pytest.raises(rr.Refused, match='does not verify'):
        rr.bind_bundle(origin, 'codex', candidate, StandIn())


def test_the_code_is_bound_by_a_clean_commit_and_refused_with_any_change(tmp_path):
    repository = tmp_path / 'tip'
    repository.mkdir()
    git = ['git', '-C', str(repository), '-c', 'user.name=generated', '-c', 'user.email=generated@example.invalid']
    subprocess.run([*git, 'init', '-q'], check=True)
    (repository / 'file').write_text('one\n')
    subprocess.run([*git, 'add', 'file'], check=True)
    subprocess.run([*git, 'commit', '-q', '-m', 'generated'], check=True)
    code = rr.bind_code(repository)
    assert code.kind == 'worktree' and len(code.commit) == 40 and len(code.tree) == 40
    (repository / 'untracked').write_text('two\n')
    with pytest.raises(rr.Refused, match='has changes'):
        rr.bind_code(repository)


def test_what_ran_is_read_from_the_process_and_never_assumed(tmp_path):
    folder = tmp_path / f'codex-0.177.1-{TARGET}-{"d" * 64}' / 'bin'
    folder.mkdir(parents=True)
    shutil.copy2(shutil.which('bash'), folder / 'codex')  # a real executable at a bundle's path; it waits on its pipe
    child = subprocess.Popen([str(folder / 'codex'), '--norc', '-c', 'read -t 30'], stdin=subprocess.PIPE)
    try:
        tracked = rr.descendants(child.pid)
        assert rr.ran(tracked, codex_release.RELEASE_DIRECTORY) == ['d' * 64]
        assert rr.left(tracked, [])['processes'] == 1
    finally:
        child.kill()
        child.wait()
    assert rr.ran(tracked, codex_release.RELEASE_DIRECTORY) == [] and rr.left(tracked, [])['processes'] == 0
    bundle = SimpleNamespace(digest='d' * 64)
    assert rr._ran_matches(dict(ran=['d' * 64]), bundle) is True
    assert rr._ran_matches(dict(ran=['e' * 64]), bundle) is False
    assert rr._ran_matches({}, bundle) is None


# -- the ship's state and the gates ------------------------------------------------------------------------------

def test_the_fence_sees_the_ship_file_the_claims_and_the_fleet(ship):
    origin = ship[0]
    before = rr.fence(origin)
    claims = origin.runtime / 'program-releases' / 'codex'
    claims.mkdir(parents=True)
    (claims / 'state.json').write_text('{}')
    assert rr.fence(origin)['claims'] != before['claims']
    other = origin.folder.parent / 'other'
    other.mkdir()
    (other / 'ship.toml').write_text('[ship]\n')
    assert rr.fence(origin)['fleet'] != before['fleet']
    origin.file.write_text('[ship]\nname = "changed"\n')
    assert rr.fence(origin)['ship'] != before['ship']


@pytest.mark.parametrize('relative', ['.', 'runtime', 'inner/ship'])
def test_the_real_ship_is_refused_as_the_disposable(ship, relative):
    origin = ship[0]
    copied = SimpleNamespace(folder=origin.folder / relative, file=origin.folder / relative / 'ship.toml')
    with pytest.raises(rr.Refused, match='real ship'):
        rr.refuse_origin(origin, copied)


def test_a_disposable_elsewhere_passes(ship, tmp_path):
    rr.refuse_origin(ship[0], SimpleNamespace(folder=tmp_path / 'elsewhere' / 'example',
                                              file=tmp_path / 'elsewhere' / 'example' / 'ship.toml'))


@pytest.mark.parametrize(('active', 'due', 'held'), [
    ('inactive', '', None),
    ('inactive', '@2000', None),
    ('inactive', '@400', 'old-sweep-due'),
    ('active', '', 'old-sweep-running'),
    ('activating', '', 'old-sweep-running'),
    ('weird', '', 'old-sweep-unreadable'),
    ('inactive', 'Sun 2026-12-13', 'old-sweep-unreadable'),
])
def test_a_real_sign_in_holds_for_the_old_sweep(active, due, held):
    from datetime import UTC, datetime
    values = {'harness-sweep.service': active, 'harness-sweep.timer': due}
    assert SWEEP_HOLD(datetime.fromtimestamp(200, UTC), show=lambda unit, prop: values[unit]) == held


def test_an_unreadable_sweep_holds():
    def broken(unit, prop):
        raise subprocess.CalledProcessError(1, 'systemctl')
    assert SWEEP_HOLD(show=broken) == 'old-sweep-unreadable'


def test_the_disposable_root_never_lies_under_the_home_projects_or_data(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    with pytest.raises(rr.Refused):
        rr.disposable_root(tmp_path / 'dev')
    root = rr.disposable_root(tmp_path / 'tmp')
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_one_rehearsal_owns_the_root_at_a_time(tmp_path):
    root = rr.disposable_root(tmp_path)
    with rr.owned_root(root):
        with pytest.raises(rr.Refused, match='another rehearsal'):
            with rr.owned_root(root):
                pass


def test_evidence_is_private_and_bounded(tmp_path):
    evidence = rr.Evidence(tmp_path / 'runtime', 'codex', 'generated-run')
    path = evidence.write('one.json', {'a': 1})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(evidence.folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / 'runtime' / rr.EVIDENCE).stat().st_mode) == 0o700
    with pytest.raises(rr.Refused, match='bound'):
        evidence.write('big.txt', 'x' * (rr.FILE_BYTES + 1))


def test_the_next_start_sweeps_what_a_cut_left(tmp_path):
    root = rr.disposable_root(tmp_path)
    left = root / f'{rr.STARTUP_PREFIX}cut'
    (left / 'home').mkdir(parents=True)
    (left / 'home' / 'auth.json').write_text(MARKER)
    other = root / 'not-ours'
    other.mkdir()
    [swept] = rr.sweep(root)
    assert swept['removed'] and swept['files'] == 1 and not left.exists() and other.exists()


# -- the run: the report and the cleanup on every path ---------------------------------------------------------------

def test_an_account_free_run_reads_both_versions_and_compares_them(ship, tmp_path):
    delivered = []
    result = run(ship, tmp_path, delivered=delivered)
    assert result.held is None and result.paid_turns == 0 and not result.live
    assert result.observations['framing'] == dict(label='differs', candidate=['framed'], baseline=['plain'])
    assert result.observations['input-boundary']['label'] == 'unknown'
    assert result.fence['unchanged'] and os.listdir(root_of(tmp_path)) == ['.lock']
    [text] = delivered
    assert 'framing: differs' in text and 'account-free only' in text and result.delivered is True
    assert json.loads((Path(result.evidence) / 'delivery.json').read_text()) == dict(delivered=True)
    assert (Path(result.evidence) / 'report.txt').read_text() == text
    assert MARKER not in evidence_text(result) and MARKER not in text


def test_a_live_run_shares_what_both_versions_show_and_counts_its_paid_turns(ship, tmp_path):
    invoke = stand_in_invoke()
    result = run(ship, tmp_path, live=True, invoke=invoke)
    assert result.held is None and result.paid_turns == 4
    assert result.observations['input-boundary']['label'] == 'shared', 'no newline difference is expected'
    assert [call['discovered'] for call in invoke.calls] == [True, True]
    assert result.versions['candidate']['live']['cases']['tool']['verdict'] == 'failed'
    assert result.pool == dict(before='valid', at_use=dict(candidate='valid', baseline='valid'), after='valid')
    assert MARKER not in evidence_text(result)
    assert os.listdir(root_of(tmp_path)) == ['.lock']


def test_a_digest_has_one_live_attempt_and_is_never_retried_by_itself(ship, tmp_path):
    first = run(ship, tmp_path, live=True, invoke=stand_in_invoke())
    assert first.held is None
    again = run(ship, tmp_path, live=True, invoke=stand_in_invoke())
    assert 'one live attempt' in again.held and again.paid_turns == 0


@pytest.mark.parametrize('fail', ['startup', 'exercise', 'invoke', 'retained'])
def test_every_failure_leaves_no_disposable_writes_the_report_and_keeps_the_ship(ship, tmp_path, fail):
    delivered = []
    adapter = StandIn(fail=fail if fail in ('startup', 'exercise') else None)
    invoke = stand_in_invoke(fail='invoke' if fail == 'invoke' else None, retain=fail == 'retained')
    result = run(ship, tmp_path, adapter=adapter, live=True, invoke=invoke, delivered=delivered)
    assert os.listdir(root_of(tmp_path)) == ['.lock'], 'the run removes what it made, the retained copy included'
    assert result.fence['unchanged'] and len(delivered) == 1
    assert (Path(result.evidence) / 'report.txt').is_file() and (Path(result.evidence) / 'result.json').is_file()
    assert MARKER not in evidence_text(result) and MARKER not in delivered[0]


def test_an_interruption_still_cleans_up_and_reports(ship, tmp_path, monkeypatch):
    delivered = []
    adapter = StandIn()

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    adapter.startup = interrupted
    with pytest.raises(KeyboardInterrupt):
        run(ship, tmp_path, adapter=adapter, delivered=delivered)
    assert len(delivered) == 1 and os.listdir(root_of(tmp_path)) == ['.lock']


def test_a_failed_delivery_never_undoes_the_written_report(ship, tmp_path):
    origin, candidate, baseline = ship

    def broken(text):
        raise OSError('generated')
    result = rr.rehearse(origin, 'codex', candidate, baseline, root=tmp_path / 'tmp', code=CODE, rehearsal=StandIn(),
                         deliver=broken)
    assert (Path(result.evidence) / 'report.txt').is_file() and result.delivered is False


def test_a_pool_that_reads_signed_out_holds_before_and_alarms_after(ship, tmp_path):
    held = run(ship, tmp_path, adapter=StandIn(pool=['expired', 'expired']), live=True, invoke=stand_in_invoke())
    assert 'pool reads expired' in held.held and held.paid_turns == 0
    assert not (ship[0].runtime / rr.EVIDENCE / 'codex' / 'attempts').exists(), 'a hold spends no attempt'
    adapter = StandIn(pool=['valid', 'valid', 'expired'])
    after = run(ship, tmp_path, adapter=adapter, live=True, invoke=stand_in_invoke())
    assert adapter.alarms == ['expired'] and after.pool['after'] == 'expired'


def test_the_old_sweep_holds_the_live_part(ship, tmp_path, monkeypatch):
    monkeypatch.setattr(rr, 'sweep_hold', lambda now=None, **_: 'old-sweep-due')
    result = run(ship, tmp_path, live=True, invoke=stand_in_invoke())
    assert 'old-sweep-due' in result.held and result.paid_turns == 0


def test_a_change_to_the_ship_during_the_run_fails_it(ship, tmp_path):
    adapter = StandIn()
    origin = ship[0]
    real = adapter.startup

    def changing(*args, **kwargs):
        origin.file.write_text('[ship]\nname = "changed"\n')
        return real(*args, **kwargs)
    adapter.startup = changing
    result = run(ship, tmp_path, adapter=adapter)
    assert result.fence['ship'] is False and 'changed during the rehearsal' in result.held


def test_two_equal_bundles_are_no_comparison(ship, tmp_path):
    origin, candidate, _ = ship
    result = rr.rehearse(origin, 'codex', candidate, candidate, root=tmp_path / 'tmp', code=CODE, rehearsal=StandIn())
    assert 'two different bundles' in result.held


@pytest.mark.parametrize(('a', 'b', 'label'), [
    ('x', 'x', 'shared'), ('x', 'y', 'differs'), (None, 'y', 'unknown'), ('x', None, 'unknown'),
])
def test_an_observation_is_labelled_by_its_evidence_alone(a, b, label):
    assert rr.compare({'candidate': {'o': a}, 'baseline': {'o': b}}, ['o'])['o']['label'] == label


def test_the_installed_codex_config_keeps_its_update_check_off():
    from quarterdeck.harness import codex, codex_rehearsal
    assert 'check_for_update_on_startup = false' in codex.CONFIG
    assert 'check_for_update_on_startup = false' in codex_rehearsal.home_config(Path('/generated'), 'http://127.0.0.1:9/v1')
    assert json.dumps(codex_rehearsal.home_config(Path('/generated'), 'x')).count('api_key') == 0


class Settings(StandIn):
    """The stand-in with two settings: one launched, one whose prerequisite keeps it from any start."""
    SETTINGS = (SimpleNamespace(name='default', prerequisite=None), SimpleNamespace(name='lit', prerequisite=None),
                SimpleNamespace(name='dark', prerequisite='colours only'))
    SETTING_OBSERVATIONS = ('setting:lit', 'setting:dark')
    SETTING_NOTES = {}

    def __init__(self):
        super().__init__()
        self.started = []

    def startup(self, bundle, sample, place, *, tracked, sockets, setting=None, servers=None):
        self.started.append(setting.name)
        return super().startup(bundle, sample, place, tracked=tracked, sockets=sockets)

    def observations(self, version):
        found = super().observations(version)
        for name in ('lit', 'dark'):
            readings = [r for r in version.get('startup', []) if r.get('setting') == name and r.get('verdict') == 'passed']
            found[f'setting:{name}'] = [r['screen']['kind'] for r in readings] or None
        return found


def test_each_setting_runs_on_both_versions_and_one_that_needs_more_is_named_not_launched(ship, tmp_path):
    adapter = Settings()
    result = run(ship, tmp_path, adapter=adapter)
    assert sorted(adapter.started) == sorted(['default', 'lit'] * 2), 'never launched: dark'
    assert result.observations['setting:lit']['label'] == 'differs'
    assert result.observations['setting:dark'] == dict(label='unknown', candidate=None, baseline=None,
                                                       prerequisite='colours only')
    text = (Path(result.evidence) / 'report.txt').read_text()
    assert 'setting:dark: unknown (not reached: colours only)' in text
    assert os.listdir(root_of(tmp_path)) == ['.lock']
