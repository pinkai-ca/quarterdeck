"""Claude Code's rehearsal adapter, offline and signed out, with synthetic screens and a stand-in tmux only."""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import release_rehearsal as rr
from quarterdeck.harness import claude_rehearsal as adapter
from quarterdeck.harness import rehearsal_jail, release_sources

from .test_release_rehearsal import CODE, SWEEP_HOLD, StandIn, run, ship  # noqa: F401 (fixture)

READY = '────────────\n❯ \n────────────\n'
SCREENS = {
    'sign-in-screen': 'Welcome to Claude Code\n\n Select login method:\n\n ❯ 1. Claude account with subscription\n',
    'trust-question': ' Do you trust the files in this folder?\n\n ❯ 1. Yes, proceed\n   2. No, exit\n',
    'account-question': ' Do you want to proceed?\n ❯ 1. Yes\n',
    'composer': READY,
}
BUNDLE = SimpleNamespace(pin=SimpleNamespace(path=Path('/synthetic/claude-9.9.9-linux-x64-' + 'a' * 64 + '/claude')),
                         digest='a' * 64, version='9.9.9')


NO_SUCH_PID = 4194305  # above Linux's pid_max: a server identity no real process can have
STAND_INS = []  # every stand-in server process started, ended after each test whatever it did


@pytest.fixture(autouse=True)
def _stand_in_servers_end():
    yield
    while STAND_INS:
        process = STAND_INS.pop()
        if process.poll() is None:
            process.kill()
        process.wait()


class Tmux:
    """A private tmux server's stand-in: it records the window it is asked for and shows scripted screens. Its server
    is one real process of its own, started at the first look and ended by close, so a registration of it is proved
    and its end is proved too: a pid that never ends would rightly keep the start's folder."""

    def __init__(self, screens, dead=False):
        self.screens, self.dead, self.windows, self.closed = list(screens), dead, [], False
        self.socket, self.process = '/synthetic/socket', None

    def server_pid(self):
        if self.closed:
            return None
        if self.process is None:
            self.process = subprocess.Popen(['sleep', '600'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, start_new_session=True)
            STAND_INS.append(self.process)
        return self.process.pid

    def new_session(self, name, *, default_size):
        self.size = default_size

    def new_window(self, session, name, cwd, command, *, env, retain_clean_exit):
        self.windows.append(dict(cwd=cwd, command=command, env=env))
        return SimpleNamespace(id='%1')

    def read_pane(self, ident):
        text = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return SimpleNamespace(dead=self.dead), text

    def close(self):
        self.closed = True
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        return 'closed'


def start(tmp_path, screens, *, which=lambda name: '/usr/bin/bwrap', dead=False, patience=5.0, name='place'):
    tmux = Tmux(screens, dead=dead)
    ticks = iter(range(1000))
    place = tmp_path / name
    place.mkdir(mode=0o700)
    reading = adapter.startup(BUNDLE, adapter.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[],
                              tmux_factory=lambda *a, **k: tmux, which=which, ran=lambda: [],
                              patience=patience, clock=lambda: next(ticks), sleep=lambda s: None)
    return reading, tmux


@pytest.mark.parametrize('label', sorted(SCREENS))
def test_an_offline_start_reads_its_first_known_screen_by_a_fixed_label(tmp_path, label):
    reading, tmux = start(tmp_path, ['', SCREENS[label]])
    assert (reading['verdict'], reading['first_screen']) == ('passed', label)
    assert reading['screen']['first_screen'] == label and tmux.closed


MARKER = 'synthetic-secret-marker-7f3a'


def test_the_start_runs_offline_from_a_cleared_environment_with_no_credential_key_or_endpoint(tmp_path, monkeypatch):
    for name in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'SOME_KEY', 'TMUX', 'QD_SHIP', 'QD_SEAT'):
        monkeypatch.setenv(name, MARKER)
    reading, tmux = start(tmp_path, [SCREENS['sign-in-screen']])
    [window] = tmux.windows
    command = window['command']
    assert command[:2] == ['/usr/bin/bwrap', '--clearenv'] and command[-1] == str(BUNDLE.pin.path)
    assert window['env'] == {}  # tmux passes nothing; bwrap's --clearenv starts from nothing
    pairs = {command[i + 1]: command[i + 2] for i, word in enumerate(command) if word == '--setenv'}
    assert set(pairs) == {'HOME', 'CLAUDE_CONFIG_DIR', 'TERM', 'LANG', 'PATH', *adapter.QUIET}
    assert MARKER not in ' '.join(command) and MARKER not in json.dumps(reading)
    assert Path(pairs['HOME']).is_relative_to(tmp_path / 'place')
    assert Path(pairs['CLAUDE_CONFIG_DIR']).is_relative_to(Path(pairs['HOME']))
    for flag in ('--unshare-net', '--unshare-pid', '--die-with-parent', '--new-session'):
        assert flag in command
    assert not any((Path(pairs['HOME']) / '.claude').iterdir())  # nothing of a sign-in is put there


def test_the_sandbox_binds_only_the_system_read_only_the_executable_and_its_own_place(tmp_path):
    place, workspace = tmp_path / 'place', tmp_path / 'place' / 'w'
    command = rehearsal_jail.offline_command(Path('/synthetic/claude'), place, workspace,
                                             adapter.environment(place / 'home'),
                                             which=lambda name: '/usr/bin/bwrap', exists=lambda name: name == '/lib64',
                                             islink=lambda name: name in ('/bin', '/lib'),
                                             readlink=lambda name: 'usr' + name)
    binds = [(command[i], command[i + 1]) for i, word in enumerate(command)
             if word in ('--bind', '--ro-bind', '--dev-bind', '--symlink')]
    assert binds == [('--ro-bind', '/usr'), ('--ro-bind', '/etc'), ('--symlink', 'usr/bin'), ('--symlink', 'usr/lib'),
                     ('--ro-bind', '/lib64'), ('--ro-bind', '/synthetic/claude'), ('--bind', str(place))]
    assert str(Path.home()) not in [source for _, source in binds] and '/' not in [source for _, source in binds]
    assert '--dev-bind' not in command and command[command.index('--chdir') + 1] == str(workspace)


def test_a_sign_in_screen_keeps_no_address_or_code(tmp_path):
    screen = (SCREENS['sign-in-screen'] + " Browser didn't open? Use the url below to sign in:\n"
              ' https://claude.example/oauth/authorize?code=' + MARKER + '\n Paste code here if prompted > ' + MARKER + '\n')
    reading, _ = start(tmp_path, [screen])
    assert reading['first_screen'] == 'sign-in-screen'
    assert MARKER not in json.dumps(reading) and 'https' not in json.dumps(reading)


def test_no_bwrap_holds_the_start_before_anything_runs(tmp_path):
    with pytest.raises(rr.Refused, match='needs bwrap'):
        start(tmp_path, [READY], which=lambda name: None)


def test_an_exit_and_a_screen_that_never_settles_are_not_reached(tmp_path):
    reading, _ = start(tmp_path, [READY], dead=True)
    assert (reading['verdict'], reading['reason']) == ('not-reached', adapter.STOP['exited'])
    reading, _ = start(tmp_path, ['⠋ starting'], patience=3, name='second')
    assert reading['verdict'] == 'not-reached' and reading['reason'] in (adapter.STOP['timeout'], adapter.STOP['unknown'])


def test_observations_offline_are_the_first_screens_and_every_other_is_unknown():
    version = dict(startup=[
        dict(verdict='passed', setting='default', sample=dict(label='fixed-80'), first_screen='sign-in-screen',
             screen=dict(first_screen='sign-in-screen', box='none', starting=False, unknown=False, working=None)),
        dict(verdict='not-reached', setting='vim', reason=adapter.SIGN_IN),
    ])
    found = adapter.observations(version)
    assert found['first-screen'] == {'fixed-80': 'sign-in-screen'}
    assert all(found[name] is None for name in adapter.PREREQUISITES)
    assert all(found[name] is None for name in adapter.SETTING_OBSERVATIONS)
    assert set(adapter.PREREQUISITES) | set(adapter.OFFLINE_OBSERVATIONS) == set(adapter.OBSERVATIONS)


def test_every_setting_but_the_default_names_its_prerequisite_and_is_never_launched():
    assert adapter.SETTINGS[0].name == 'default' and adapter.SETTINGS[0].prerequisite is None
    assert all(setting.prerequisite for setting in adapter.SETTINGS[1:])


def test_geometry_takes_the_claude_seats_narrowest_and_widest_and_the_fixed_80(tmp_path):
    spec = lambda harness, cwd: SimpleNamespace(harness=harness, cwd=cwd)
    origin = SimpleNamespace(seats={'a': spec('claude', '/w/short'), 'b': spec('claude', '/w/a/much/longer/path'),
                                    'c': spec('codex', '/w/' + 'z' * 90)}, workspace='/w', runtime=tmp_path)
    samples = adapter.geometry(origin, widths=[(120, 40), (319, 78)])
    assert [(s.width, s.label) for s in samples] == [(120, 'narrowest'), (319, 'widest'), (80, 'fixed-80')]
    assert {s.path_cells for s in samples} == {len('/w/a/much/longer/path')}


def test_a_live_request_holds_before_its_one_attempt_is_spent(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, 'sweep_hold', lambda now=None: None)
    origin = SimpleNamespace(runtime=tmp_path)
    result = rr.Result('run', 'claude', True)
    bundle = SimpleNamespace(digest='a' * 64)
    gate = rr.LiveGate(origin, adapter, result, bundle, None)
    gate.bind('candidate', bundle)
    with pytest.raises(rr.Refused, match='no paid input before'):
        gate.take('plain')  # no turn before the launch is admitted and the attempt claimed
    with pytest.raises(rr.Refused, match=adapter.LIVE_HOLD):
        gate.admit([bundle.digest])  # the pool reading holds even an exactly bound launch: nothing is claimed
    assert not gate.claimed and not (tmp_path / rr.EVIDENCE / 'claude' / 'attempts').exists()
    with pytest.raises(rr.Refused):
        adapter.exercise(origin, BUNDLE, {}, tracked={}, sockets=[], guard=None, gate=gate, servers=None)
    assert result.paid_turns in (None, 0) and not gate.claimed


def test_the_adapter_is_registered_and_codex_keeps_its_own():
    assert release_sources.rehearsal('claude') is adapter
    assert release_sources.rehearsal('codex').PROGRAM == 'codex'


class Prerequisites(StandIn):
    PREREQUISITES = {'input-boundary': 'needs the live part'}


def test_an_unread_observation_names_what_it_lacked_and_a_read_one_does_not(ship, tmp_path):
    result = run(ship, tmp_path, adapter=Prerequisites())
    assert result.observations['input-boundary'] == dict(label='unknown', candidate=None, baseline=None,
                                                         prerequisite='needs the live part')
    assert 'prerequisite' not in result.observations['framing']


# ---- binding: exactly two sources, each by its digest ---------------------------------------------------------------

class Pin:
    """The ship's declared pin, as far as the binding uses it: its own two checks, counted."""

    def __init__(self, path, digest, fail=None, swap=None):
        self.name, self.path, self.sha256, self.fail, self.swap, self.calls = 'claude', path, digest, fail, swap, []

    def check_entry(self):
        self.calls.append('check_entry')

    def verified(self):
        self.calls.append('verified')
        if self.fail:
            from quarterdeck.ship import ProgramPinError
            raise ProgramPinError('synthetic: does not match ship.toml')
        if self.swap:
            self.swap()
        return self.path


def write(path, data=b'synthetic executable'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_the_declared_pin_binds_as_retained_by_its_own_checks_and_its_file(tmp_path):
    path = write(tmp_path / 'runtime' / 'programs' / 'claude-9.9.8')
    pin = Pin(path, 'b' * 64)
    origin = SimpleNamespace(runtime=tmp_path / 'runtime', program_pins={'claude': pin})
    found = adapter.bind(origin, 'b' * 64)
    assert (found.version, found.source, found.digest) == ('9.9.8', 'retained-pin', 'b' * 64)
    assert pin.calls == ['check_entry', 'verified'] and found.pin.file_id == (path.stat().st_dev, path.stat().st_ino)
    identity = found.identity()
    assert identity['digest_kind'] == 'executable-sha256' and identity['archive_sha256'] is None
    assert identity['manifest_sha256'] is None and 'manifest_digest' not in identity
    rr.recheck(found)
    assert pin.calls == ['check_entry', 'verified'] * 2  # again before every launch


def test_a_pin_swapped_while_it_is_verified_binds_nothing(tmp_path):
    path = write(tmp_path / 'runtime' / 'programs' / 'claude-9.9.8')

    def swap():
        os.replace(write(tmp_path / 'other', b'another file'), path)

    origin = SimpleNamespace(runtime=tmp_path / 'runtime', program_pins={'claude': Pin(path, 'b' * 64, swap=swap)})
    with pytest.raises(rr.Refused, match='changed while it was verified'):
        adapter.bind(origin, 'b' * 64)


def test_a_staged_release_binds_only_through_its_whole_receipt_and_its_own_check(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from quarterdeck.harness import claude_release as releases
    candidate = releases.Candidate('9.9.9', 'linux-x64', 'a' * 64, 20, 'c' * 64)
    executable = write(tmp_path / candidate.path)
    checked = []

    @contextmanager
    def verified_executable(runtime, found):
        checked.append(found)
        with open(executable, 'rb') as stream:
            yield stream

    monkeypatch.setattr(releases, 'staged_candidate', lambda runtime: candidate)
    monkeypatch.setattr(releases, 'verified_executable', verified_executable)
    origin = SimpleNamespace(runtime=tmp_path / 'runtime', program_pins={'claude': Pin(tmp_path / 'claude-9.9.8', 'b' * 64)})
    found = adapter.bind(origin, 'a' * 64)
    assert (found.version, found.source, found.manifest_sha256) == ('9.9.9', 'signature-verified', 'c' * 64)
    assert found.signing_fingerprint == releases.FINGERPRINT and checked == [candidate]
    assert found.pin.file_id == (executable.stat().st_dev, executable.stat().st_ino)


@pytest.mark.parametrize('receipt', ['none', 'another digest', 'held'])
def test_without_a_pin_or_a_receipt_for_that_digest_nothing_binds(tmp_path, monkeypatch, receipt):
    from quarterdeck.harness import claude_release as releases

    def staged(runtime):
        if receipt == 'held':
            raise releases.Held(releases.Reason.STORAGE)
        return None if receipt == 'none' else releases.Candidate('9.9.9', 'linux-x64', 'c' * 64, 20, 'c' * 64)

    monkeypatch.setattr(releases, 'staged_candidate', staged)
    write(tmp_path / 'runtime' / 'programs' / ('claude-9.9.7-linux-x64-' + 'd' * 64) / 'claude')  # staged, no receipt
    origin = SimpleNamespace(runtime=tmp_path / 'runtime', program_pins={'claude': Pin(tmp_path / 'claude-9.9.8', 'b' * 64)})
    with pytest.raises(rr.Refused, match='no declared pin or whole release receipt'):
        adapter.bind(origin, 'd' * 64)


def test_a_pin_that_fails_its_own_check_binds_nothing(tmp_path):
    path = write(tmp_path / 'runtime' / 'programs' / 'claude-9.9.8')
    origin = SimpleNamespace(runtime=tmp_path / 'runtime', program_pins={'claude': Pin(path, 'b' * 64, fail=True)})
    with pytest.raises(rr.Refused, match='does not verify'):
        adapter.bind(origin, 'b' * 64)


def test_what_ran_is_the_bound_digest_only_for_the_very_file_that_was_proved(tmp_path):
    path = tmp_path / 'claude'
    same = SimpleNamespace(st_dev=1, st_ino=2)
    renamed = SimpleNamespace(st_dev=1, st_ino=3)
    realpath = lambda value: str(path) if 'exe' in str(value) else str(value)
    assert rehearsal_jail.ran_executables({7: 's'}, path, 'a' * 64, (1, 2), stat=lambda _: same, realpath=realpath) == ['a' * 64]
    assert rehearsal_jail.ran_executables({7: 's'}, path, 'a' * 64, (1, 2), stat=lambda _: renamed, realpath=realpath) == ['other']
    assert rehearsal_jail.ran_executables({7: 's'}, path, 'a' * 64, None, stat=lambda _: same, realpath=realpath) == ['other']


# ---- end to end through the common rehearsal: the real adapter, scripted starts, and the report ------------------

CANDIDATE, BASELINE, MANIFEST = 'a' * 64, 'b' * 64, 'c' * 64
SAMPLES = [adapter.Sample(80, 40, 'fixed-80'), adapter.Sample(319, 40, 'widest')]


class Scripted:
    """The real Claude adapter, binding included, with each start given a stand-in tmux, a scripted first screen per
    (version, sample) and a scripted reading of what ran: 'bound', 'other' or 'unread'."""

    def __init__(self, screens=None, ran=None, which=lambda name: '/usr/bin/bwrap'):
        self.screens, self.ran, self.which = screens or {}, ran or {}, which

    def __getattr__(self, name):
        return getattr(adapter, name)

    def geometry(self, ship):
        return SAMPLES

    def startup(self, bundle, sample, place, *, tracked, sockets, setting=None, servers=None):
        shown = self.screens.get((bundle.version, sample.label), 'sign-in-screen')
        tmux = Tmux([SCREENS.get(shown, READY)], dead=shown == 'exited')
        read = {'bound': [bundle.digest], 'other': ['other'], 'unread': []}[
            self.ran.get((bundle.version, sample.label), 'bound')]
        ticks = iter(range(1000))
        return adapter.startup(bundle, sample, place, tracked=tracked, sockets=sockets, setting=setting,
                               servers=servers, tmux_factory=lambda *a, **k: tmux, which=self.which,
                               ran=lambda: list(read),
                               patience=5.0, clock=lambda: next(ticks), sleep=lambda s: None)


@pytest.fixture
def claude_ship(tmp_path, monkeypatch):
    """A ship whose declared pin is 9.9.8 (the baseline) and whose release look's whole receipt names 9.9.9."""
    from contextlib import contextmanager
    from quarterdeck.harness import claude_release as releases
    folder = tmp_path / 'project' / 'ships' / 'example'
    runtime = folder / 'runtime'
    runtime.mkdir(parents=True)
    (folder / 'ship.toml').write_text('[ship]\nname = "example"\n')
    pin = Pin(write(runtime / 'programs' / 'claude-9.9.8'), BASELINE)
    candidate = releases.Candidate('9.9.9', 'linux-x64', CANDIDATE, 20, MANIFEST)
    executable = write(folder / candidate.path)

    @contextmanager
    def verified_executable(found_runtime, found):
        with open(executable, 'rb') as stream:
            yield stream

    monkeypatch.setattr(releases, 'staged_candidate', lambda found_runtime: candidate)
    monkeypatch.setattr(releases, 'verified_executable', verified_executable)
    origin = SimpleNamespace(folder=folder, runtime=runtime, file=folder / 'ship.toml', program_pins={'claude': pin},
                             seats={}, pools={}, workspace=tmp_path / 'workspace')
    return origin, pin


def rehearse_claude(claude_ship, tmp_path, scripted):
    result = rr.rehearse(claude_ship[0], 'claude', CANDIDATE, BASELINE, root=tmp_path / 'tmp', code=CODE,
                         rehearsal=scripted)
    assert result.cleanup['left'] == dict(processes=0, listeners=0, folders=0, sockets=0, swept_after=0)
    assert result.fence['unchanged']
    return result, rr.report_text(result)


def test_a_whole_offline_comparison_shares_its_first_screens_and_names_each_executable(claude_ship, tmp_path):
    result, text = rehearse_claude(claude_ship, tmp_path, Scripted())
    assert result.held is None
    for name in adapter.OFFLINE_OBSERVATIONS:
        assert result.observations[name]['label'] == 'shared' and 'incomplete' not in result.observations[name]
    assert result.observations['first-screen']['candidate'] == {'fixed-80': 'sign-in-screen', 'widest': 'sign-in-screen'}
    assert (f'candidate: 9.9.9 executable sha256 {CANDIDATE}, release manifest sha256 {MANIFEST} (signature-verified)'
            in text)
    assert f'baseline: 9.9.8 executable sha256 {BASELINE} (retained-pin)' in text
    assert 'manifest None' not in text and 'manifest_digest' not in json.dumps(result.versions)
    assert text.count('  startup: 2 of 2 launched starts read') == 2 and text.count('  ran: the bound bundle\n') == 2
    assert 'first-screen: shared\n' in text


def test_a_sample_both_versions_missed_alike_is_unknown_and_never_shared(claude_ship, tmp_path):
    scripted = Scripted(screens={('9.9.9', 'widest'): 'exited', ('9.9.8', 'widest'): 'exited'})
    result, text = rehearse_claude(claude_ship, tmp_path, scripted)
    assert result.held is None
    found = result.observations['first-screen']
    assert found['candidate'] == found['baseline'] == {'fixed-80': 'sign-in-screen',
                                                       'widest': f"not-reached: {adapter.STOP['exited']}"}
    assert found['label'] == 'unknown'  # the per-sample facts are kept, and they are equal: still no comparison
    assert 'candidate widest not reached (program-exited)' in found['incomplete']
    assert 'baseline widest not reached (program-exited)' in found['incomplete']
    assert result.observations['first-screen-structure']['label'] == 'unknown'
    assert text.count('  startup: 1 of 2 launched starts read') == 2
    assert 'first-screen: unknown (incomplete: candidate widest not reached' in text
    assert 'first-screen: shared' not in text and 'first-screen-structure: shared' not in text


@pytest.mark.parametrize(('ran', 'gap', 'line'), [
    ('other', 'candidate widest ran another executable', '  ran: a different bundle\n'),
    ('unread', 'candidate widest: what ran was not read from the process',
     '  ran: the bound bundle in 1 of 2 launched readings; 1 not read from the process\n'),
])
def test_a_start_whose_running_program_is_another_or_unread_leaves_the_comparison_unknown(claude_ship, tmp_path, ran,
                                                                                          gap, line):
    result, text = rehearse_claude(claude_ship, tmp_path, Scripted(ran={('9.9.9', 'widest'): ran}))
    assert result.held is None
    for name in adapter.OFFLINE_OBSERVATIONS:
        assert result.observations[name]['label'] == 'unknown' and result.observations[name]['incomplete'] == gap
    candidate, baseline = text.split('\nbaseline: ', 1)
    assert line in candidate + '\n' and '  ran: the bound bundle\n' in baseline.split('\nfirst-screen', 1)[0] + '\n'
    assert ': shared' not in text.split('\nfirst-screen-structure', 1)[0].split('\nfirst-screen', 1)[1]


def test_a_missing_offline_prerequisite_holds_the_run_and_counts_no_launch(claude_ship, tmp_path):
    result, text = rehearse_claude(claude_ship, tmp_path, Scripted(which=lambda name: None))
    assert result.held == f"claude 9.9.9: held before its launch ({adapter.STOP['no-bwrap']})"
    [reading] = result.versions['candidate']['startup']
    assert (reading['verdict'], reading['launched'], reading['ran_matches']) == ('held', False, None)
    assert 'startup' not in result.versions['baseline'] and result.observations == {}
    assert text.startswith(f'Release rehearsal {result.run} of claude: held: claude 9.9.9: held before its launch')
    assert '  startup: 0 of 0 launched starts read; held before launch, not counted: 1' in text
    assert '  ran: not read from the process' in text and 'shared' not in text


def test_a_check_that_fails_just_before_a_launch_holds_the_run(claude_ship, tmp_path):
    origin, pin = claude_ship

    def swap():
        if len(pin.calls) > 2:  # the binding's own check passed; the recheck before the baseline's first launch fails
            os.replace(write(tmp_path / 'other', b'another file'), pin.path)

    pin.swap = swap
    result, text = rehearse_claude(claude_ship, tmp_path, Scripted())
    assert result.held.startswith('claude 9.9.8: held before its launch (claude: the pinned executable changed')
    launched = [reading for reading in result.versions['candidate']['startup'] if 'left' in reading]
    assert [reading['verdict'] for reading in launched] == ['passed', 'passed']  # both of its samples, before
    [reading] = result.versions['baseline']['startup']
    assert reading['verdict'] == 'held' and reading['launched'] is False and result.observations == {}
    assert '  startup: 0 of 0 launched starts read; held before launch, not counted: 1' in text


class Recorded(Tmux):
    def __init__(self, screens, pids=None, **options):
        super().__init__(screens, **options)
        self.order, self.pids, self.observed = [], list(pids or []), 0

    def server_pid(self):
        self.observed += 1
        if not self.pids:
            return super().server_pid()
        return self.pids.pop(0) if len(self.pids) > 1 else self.pids[0]

    def new_window(self, *args, **kwargs):
        self.order.append('window')
        return super().new_window(*args, **kwargs)


class Servers:
    def __init__(self, tmux, failing=False):
        self.tmux, self.failing = tmux, failing

    def started(self, socket, pid):
        self.tmux.order.append(('server', socket, pid))
        if self.failing:
            raise OSError('the record of the server could not be written')


def recorded_start(tmp_path, tmux, servers, name):
    bundle = SimpleNamespace(pin=SimpleNamespace(path=Path('/synthetic/claude'), file_id=None), digest='a' * 64)
    place = tmp_path / name
    place.mkdir(mode=0o700)
    ticks = iter(range(1000))
    return adapter.startup(bundle, SAMPLES[0], place, tracked={}, sockets=[], servers=servers,
                           tmux_factory=lambda *a, **k: tmux, which=lambda name: '/usr/bin/bwrap', ran=lambda: [],
                           patience=5.0, clock=lambda: next(ticks), sleep=lambda s: None)


def test_the_server_is_registered_once_before_its_window_through_every_observation(tmp_path):
    tmux = Recorded([SCREENS['sign-in-screen']])
    reading = recorded_start(tmp_path, tmux, Servers(tmux), 'once')
    assert reading['verdict'] == 'passed' and reading['closed'] == 'closed'
    assert tmux.order == [('server', '/synthetic/socket', tmux.process.pid), 'window']  # once, and before the window
    assert tmux.observed >= 3  # observed again after the window, at each read and at the close, never re-recorded


def test_a_server_that_cannot_be_registered_opens_no_window_and_is_closed(tmp_path):
    tmux = Recorded([SCREENS['sign-in-screen']])
    with pytest.raises(OSError):
        recorded_start(tmp_path, tmux, Servers(tmux, failing=True), 'failing')
    assert 'window' not in tmux.order and tmux.closed


def test_a_server_with_no_identity_holds_before_any_window(tmp_path):
    tmux = Recorded([SCREENS['sign-in-screen']], pids=[None])
    with pytest.raises(rr.HeldBeforeLaunch, match='identity unknown'):
        recorded_start(tmp_path, tmux, Servers(tmux), 'none')
    assert tmux.order == [] and tmux.closed


def test_a_server_whose_identity_changes_holds_the_start_and_is_closed(tmp_path):
    tmux = Recorded([SCREENS['sign-in-screen']], pids=[NO_SUCH_PID, NO_SUCH_PID + 1])
    with pytest.raises(rr.Refused, match='private-server-changed'):
        recorded_start(tmp_path, tmux, Servers(tmux), 'changed')
    assert tmux.order == [('server', '/synthetic/socket', NO_SUCH_PID), 'window'] and tmux.closed


def test_the_live_pool_reading_names_the_gate_not_an_old_entry():
    assert '_admit_live' not in adapter.pool_sign_in.__doc__ and 'LiveGate' in adapter.pool_sign_in.__doc__


def test_qd_rehearse_claude_runs_the_registered_adapter_from_the_command(claude_ship, tmp_path, monkeypatch, capsys):
    """The command's parser takes 'claude' (REHEARSALS), and its handler reaches this adapter through the registry,
    on stand-in starts: no program, sign-in or network."""
    from quarterdeck import cli
    assert 'claude' in release_sources.REHEARSALS and release_sources.rehearsal('claude') is adapter
    scripted = Scripted()
    monkeypatch.setattr(cli, 'load_ship', lambda args: claude_ship[0])
    monkeypatch.setattr(adapter, 'geometry', scripted.geometry)
    real = adapter.startup
    monkeypatch.setattr(adapter, 'startup', lambda *args, **kwargs: Scripted.startup(
        SimpleNamespace(screens={}, ran={}, which=lambda name: '/usr/bin/bwrap'), *args, **kwargs)
        if 'tmux_factory' not in kwargs else real(*args, **kwargs))
    monkeypatch.setattr(rr, 'bind_code', lambda: CODE)
    original_root = rr.disposable_root
    monkeypatch.setattr(rr, 'disposable_root', lambda root: original_root(tmp_path / 'tmp'))
    code = cli.main(['--ship', str(claude_ship[0].folder), 'rehearse', 'claude', '--candidate', CANDIDATE,
                     '--baseline', BASELINE])
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.startswith('Release rehearsal ') and ' of claude' in out.splitlines()[0]
    assert 'first-screen: shared' in out
    with pytest.raises(SystemExit):
        cli.main(['--ship', str(claude_ship[0].folder), 'rehearse', 'opencode', '--candidate', CANDIDATE,
                  '--baseline', BASELINE])
