"""Claude Code's adapter for the uncounted release rehearsal (release_rehearsal), disabled beyond its offline start.

What a Claude Code release can show with no account is its first screen: a sign-in, a folder-trust or an account
question, a composer, or a screen this adapter does not know. Each start runs offline (bwrap --unshare-net), in a
private home under the rehearsal's own root, on a private tmux server, with no credential, no key, no endpoint and
nothing typed; with no bwrap it holds rather than run online. Everything past the sign-in, the composer, its footer
and settings and every record observation, needs the live part, which this adapter does not have: those
observations are 'unknown' with that prerequisite named, never 'shared', and a live request is refused before
anything is spent.

Comparing two releases here proves nothing for a qualification: the rehearsal never reads or writes
claude_qualification's attempts and never makes an admission.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import time

from .. import release_rehearsal as rehearsal

PROGRAM = 'claude'
RELEASE_DIRECTORY = re.compile(r'claude-(\d+\.\d+\.\d+)-(linux-x64)-([0-9a-f]{64})')
ENTRY = 'claude'
SAMPLE_WIDTH = 80
HEIGHT = 78
STARTUP_PATIENCE = 30.0
SIGN_IN = 'sign-in: no account is used offline'
LIVE = 'the live part: not built for Claude Code'
LIVE_HOLD = 'live-part-not-built'

# The first screen of an offline start, by fixed label. A known one is the start's reading; nothing is typed into it.
FIRST = {'login': 'sign-in-screen', 'trust dialog': 'trust-question', 'permission prompt': 'account-question'}
STOP = {'unknown': 'unfamiliar-screen', 'timeout': 'no-screen-within-patience', 'exited': 'program-exited',
        'no-bwrap': 'offline start needs bwrap; held'}

OBSERVATIONS = ('first-screen', 'first-screen-structure', 'composer-framing', 'input-boundary', 'record-row-kinds',
                'idle-footer-shape', 'tool-join', 'finished-turn-shape')
OFFLINE_OBSERVATIONS = ('first-screen', 'first-screen-structure')
PREREQUISITES = {'composer-framing': SIGN_IN, 'input-boundary': LIVE, 'record-row-kinds': LIVE,
                 'idle-footer-shape': SIGN_IN, 'tool-join': LIVE, 'finished-turn-shape': LIVE}

# The environment of an offline start: what the program needs to draw, and the switches that keep it from looking
# for updates or sending anything. No ANTHROPIC_* variable, no key and no endpoint is ever set.
QUIET = {'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'DISABLE_TELEMETRY': '1',
         'DISABLE_ERROR_REPORTING': '1'}


class Executable:
    """One executable as its own check proves it, and the file that check proved, by device and inode."""

    def __init__(self, path: Path, check, label: str = PROGRAM):
        self.path, self._check, self.label, self.file_id = path, check, label, None

    def verified(self) -> Path:
        """Run the source's own check again (before the run and before every launch) and keep the file it proved. A
        check that fails holds the whole run before anything is launched (HeldBeforeLaunch), whatever it raised."""
        try:
            self.file_id = self._check()
        except rehearsal.Refused as error:
            raise rehearsal.HeldBeforeLaunch(str(error)) from None
        except Exception as error:
            raise rehearsal.HeldBeforeLaunch(f'{self.label}: the executable does not verify '
                                             f'({type(error).__name__})') from None
        return self.path


@dataclass(frozen=True)
class Artifact:
    """A Claude Code executable bound by its own SHA-256, from exactly one source: the ship's declared pin
    ('retained-pin') or the release look's whole receipt ('signature-verified')."""
    program: str
    version: str
    target: str
    digest: str
    source: str
    manifest_sha256: str | None
    signing_fingerprint: str | None
    pin: Executable

    def identity(self) -> dict:
        return dict(program=self.program, version=self.version, target=self.target, source=self.source,
                    digest_kind='executable-sha256', executable_sha256=self.digest,
                    manifest_sha256=self.manifest_sha256, signing_fingerprint=self.signing_fingerprint,
                    archive_sha256=None, path=self.pin.path.name if self.source == 'retained-pin'
                    else f'{self.pin.path.parent.name}/{self.pin.path.name}')


def _file_id(info) -> tuple:
    return (info.st_dev, info.st_ino)


def _pin_check(pin):
    """The declared pin's own checks, unchanged; the file they proved is the one named before and after them."""
    def check():
        before = _file_id(pin.path.lstat())
        pin.check_entry()
        pin.verified()
        if _file_id(pin.path.lstat()) != before:
            raise rehearsal.Refused('claude: the pinned executable changed while it was verified')
        return before
    return check


def _receipt_check(runtime: Path, candidate):
    """claude_release's own check of the staged executable, unchanged; the file proved is the stream it read."""
    from . import claude_release as releases

    def check():
        try:
            with releases.verified_executable(runtime, candidate) as stream:
                return _file_id(os.fstat(stream.fileno()))
        except releases.Held as error:
            raise rehearsal.Refused(f'claude {candidate.version}: the staged executable does not verify '
                                    f'({error.reason})') from None
    return check


def bind(ship, digest: str) -> Artifact:
    """The one Claude Code executable whose SHA-256 is DIGEST, from exactly one source, verified now. A staged folder
    with neither a pin nor a receipt naming that digest binds nothing: a missing receipt never makes a 'retained' pin."""
    from . import claude_release as releases
    if not re.fullmatch(r'[0-9a-f]{64}', digest or ''):
        raise rehearsal.Refused('a Claude Code executable is named by its full SHA-256')
    pin = getattr(ship, 'program_pins', {}).get(PROGRAM)
    if pin is not None and pin.sha256 == digest:
        version = releases._active_version(pin)
        found = Artifact(PROGRAM, version, 'linux-x64', digest, 'retained-pin', None, None,
                         Executable(pin.path, _pin_check(pin), f'{PROGRAM} {version}'))
    else:
        try:
            candidate = releases.staged_candidate(ship.runtime)
        except releases.Held:
            candidate = None
        if candidate is None or candidate.sha256 != digest:
            raise rehearsal.Refused(f'claude: no declared pin or whole release receipt names {digest[:12]}')
        found = Artifact(PROGRAM, candidate.version, candidate.platform, digest, 'signature-verified',
                         candidate.manifest_sha256, releases.FINGERPRINT,
                         Executable(ship.runtime.parent / candidate.path, _receipt_check(ship.runtime, candidate),
                                    f'{PROGRAM} {candidate.version}'))
    found.pin.verified()
    return found


@dataclass(frozen=True)
class Sample:
    width: int
    path_cells: int
    label: str
    height: int = HEIGHT


@dataclass(frozen=True)
class Setting:
    """A display setting a person can switch on in the pane. Offline, Claude Code stops before its composer, so every
    setting but the default is named with that prerequisite and never launched."""
    name: str
    prerequisite: str | None = None


SETTINGS = (
    Setting('default'),
    Setting('theme', prerequisite='colours only: the structural capture is text'),
    Setting('vim', prerequisite=SIGN_IN),
    Setting('statusline', prerequisite=SIGN_IN),
    Setting('output-style', prerequisite=SIGN_IN),
    Setting('spinner-tips-off', prerequisite=SIGN_IN),
)
SETTING_OBSERVATIONS = tuple(f'setting:{setting.name}' for setting in SETTINGS if setting.name != 'default')
SETTING_NOTES: dict = {}


def shown_path(path: Path) -> str:
    home, text = str(Path.home()), str(path)
    return '~' + text[len(home):] if text == home or text.startswith(home + '/') else text


def geometry(ship, *, widths=None) -> list[Sample]:
    """The narrowest and widest pane of the ship's Claude seats now up, and the fixed 80 columns, each at the longest
    workspace path a Claude seat has as shown."""
    seats = [spec for spec in ship.seats.values() if spec.harness == PROGRAM]
    paths = [shown_path(Path(spec.cwd or ship.workspace)) for spec in seats] or [shown_path(Path(ship.workspace))]
    longest = max(len(path) for path in paths)
    panes = sorted(set(_panes(ship, seats) if widths is None else
                       ((width, HEIGHT) if isinstance(width, int) else tuple(width) for width in widths)))
    samples = []
    if panes:
        samples.append(Sample(panes[0][0], longest, 'narrowest', panes[0][1]))
        if panes[-1][0] != panes[0][0]:
            samples.append(Sample(panes[-1][0], longest, 'widest', panes[-1][1]))
    if SAMPLE_WIDTH not in [sample.width for sample in samples]:
        samples.append(Sample(SAMPLE_WIDTH, longest, 'fixed-80', max((pane[1] for pane in panes), default=HEIGHT)))
    return samples


def _panes(ship, seats) -> list[tuple[int, int]]:
    from ..seat import Seat
    from ..tmux import Tmux
    try:
        tmux = Tmux.for_ship(ship)
    except Exception:
        return []
    sizes = []
    for spec in seats:
        try:
            pane = Seat(ship, spec, tmux).pane()
        except Exception:
            continue
        if (pane is not None and isinstance(pane.width, int) and 20 <= pane.width <= 1000
                and isinstance(pane.height, int) and 10 <= pane.height <= 500):
            sizes.append((pane.width, pane.height))
    return sizes


def synthetic_workspace(place: Path, cells: int) -> Path:
    """A folder under the start's own place whose shown path is at least CELLS long."""
    workspace = place / 'w'
    while len(shown_path(workspace)) < cells:
        workspace = workspace / ('x' * max(1, min(40, cells - len(shown_path(workspace)) - 1)))
    workspace.mkdir(parents=True, mode=0o700)
    return workspace


def environment(home: Path) -> dict:
    """Only what draws the screen and keeps the program quiet: a private home, no credential, key or endpoint."""
    return {'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(home / '.claude'), 'TERM': 'xterm-256color',
            'LANG': 'C.UTF-8', 'PATH': '/usr/bin:/bin', **QUIET}


SYSTEM = ('/usr', '/etc')  # read-only: the system's programs, libraries and settings; nothing of the home folder


def offline_command(executable: Path, place: Path, workspace: Path, home: Path, *, which=shutil.which,
                    exists=os.path.lexists, islink=os.path.islink, readlink=os.readlink) -> list[str]:
    """The program under bwrap: its environment built from nothing, no network, its own process group and session,
    read-only system folders and the one executable, and the start's own place read-write. Nothing else of the
    machine is bound, the home folder above all. A missing bwrap holds the start."""
    bwrap = which('bwrap')
    if bwrap is None:
        raise rehearsal.HeldBeforeLaunch(STOP['no-bwrap'])
    command = [bwrap, '--clearenv']
    for name, value in environment(home).items():
        command += ['--setenv', name, value]
    command += ['--unshare-net', '--unshare-pid', '--die-with-parent', '--new-session']
    for folder in SYSTEM:
        command += ['--ro-bind', folder, folder]
    for name in ('/bin', '/sbin', '/lib', '/lib64', '/lib32'):  # usr-merged links, or folders, as the host has them
        if islink(name):
            command += ['--symlink', readlink(name), name]
        elif exists(name):
            command += ['--ro-bind', name, name]
    command += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
                '--ro-bind', str(executable), str(executable),
                '--bind', str(place), str(place), '--chdir', str(workspace), str(executable)]
    return command


def startup(bundle, sample: Sample, place: Path, *, tracked: dict, sockets: list, setting: Setting | None = None,
            tmux_factory=None, which=shutil.which, ran=None, patience: float = STARTUP_PATIENCE,
            clock=time.monotonic, sleep=time.sleep) -> dict:
    """Start BUNDLE's executable offline, signed out, at the sample's size and path length, and read its first screen
    as structure. Nothing is typed into it."""
    from ..tmux import Tmux
    from .claude import ClaudeHarness
    workspace = synthetic_workspace(place, sample.path_cells)
    home = place / 'home'
    command = offline_command(bundle.pin.path, place, workspace, home, which=which)
    (home / '.claude').mkdir(parents=True, mode=0o700)
    home.chmod(0o700)
    socket_folder = place / 't'
    socket_folder.mkdir(mode=0o700)
    tmux = (tmux_factory or Tmux.private)(socket_folder, use_environment=False, environment={})
    sockets.append(tmux.socket)
    native = ClaudeHarness()
    reading = dict(verdict='not-reached', path_cells=len(shown_path(workspace)),
                   setting=setting.name if setting else 'default')
    ran = ran or (lambda: ran_executables(tracked, bundle.pin.path, bundle.digest, bundle.pin.file_id))

    def follow():
        if (server := tmux.server_pid()) is not None:
            tracked.update(rehearsal.descendants(server))

    try:
        tmux.new_session('rehearsal', default_size=f'{sample.width}x{sample.height}')
        pane = tmux.new_window('rehearsal', PROGRAM, workspace, command, env={}, retain_clean_exit=True)
        follow()
        deadline, screen = clock() + patience, None
        while True:
            read = tmux.read_pane(pane.id)
            follow()
            reading['ran'] = ran() or reading.get('ran', [])
            if read is None or read[0].dead:
                reading['reason'] = STOP['exited']
                break
            screen = native.screen(read[1])
            if (label := first_screen(native, screen, read[1])) is not None:
                reading.update(verdict='passed', first_screen=label)
                break
            if screen.unknown and not screen.starting:
                reading['reason'] = STOP['unknown']
                break
            if clock() >= deadline:
                reading['reason'] = STOP['timeout']
                break
            sleep(0.5)
        if screen is not None:
            reading['screen'] = screen_structure(screen, reading.get('first_screen'))
    finally:
        follow()
        reading['closed'] = tmux.close()
    return reading


def first_screen(native, screen, text: str) -> str | None:
    """The fixed label of a known first screen: a question by its measured form, or a ready composer."""
    for interruption in native.interruptions():
        if interruption.name in FIRST and interruption.seen_in(text):
            return FIRST[interruption.name]
    if screen is not None and screen.box == '' and screen.working is False and not screen.starting:
        return 'composer'
    return None


def screen_structure(screen, label: str | None) -> dict:
    """A first screen as classes only: its label, its box's state, whether it was still drawing."""
    return dict(first_screen=label, box='none' if screen.box is None else 'empty' if screen.box == '' else 'text',
                starting=bool(screen.starting), unknown=bool(screen.unknown), working=screen.working)


def ran_executables(tracked: dict, path: Path, digest: str, file_id, *, stat=os.stat,
                    realpath=os.path.realpath) -> list[str]:
    """What the processes of a start ran, read from each one's executable: DIGEST only where it is the bound path AND
    the very file its check proved just before the launch (device and inode, so a file renamed in between is caught);
    'other' for any other program but bwrap, the shell and tmux; nothing where none could be read."""
    bound = realpath(path)
    found = []
    for pid in tracked:
        try:
            exe = realpath(f'/proc/{pid}/exe')
            info = stat(f'/proc/{pid}/exe')
        except OSError:
            continue
        if exe == bound and file_id is not None and (info.st_dev, info.st_ino) == tuple(file_id):
            found.append(digest)
        elif os.path.basename(exe) not in ('bwrap', 'sh', 'bash', 'tmux'):
            found.append('other')
    return sorted(set(found))


# -- the live part: not built ----------------------------------------------------------------------------------------

def pool_sign_in(ship) -> str:
    """No live part: the reading that makes a live request hold before its one attempt is spent (_admit_live)."""
    return LIVE_HOLD


def alarm_signed_out(ship, reading: str) -> None:
    """Nothing here ever signs in or out; a live request holds before any turn."""
    return None


def exercise(origin, bundle, reading: dict, *, tracked: dict, sockets: list, guard):
    raise rehearsal.Refused(LIVE)


# -- observations ----------------------------------------------------------------------------------------------------

def _defaults(version: dict) -> list[dict]:
    return [reading for reading in version.get('startup', []) if reading.get('setting', 'default') == 'default']


def observations(version: dict) -> dict:
    """One version's observations: its first screen on every sample, offline, a start that read none kept as what
    stopped it; every other one None, its prerequisite named in PREREQUISITES. A setting is never launched offline,
    so its observation is None too. Whether the comparison is whole is incomplete()'s to say."""
    starts = _defaults(version)
    found = dict.fromkeys(OBSERVATIONS)
    if starts:
        label = lambda reading: reading.get('sample', {}).get('label')
        found['first-screen'] = {label(reading): reading['first_screen'] if reading.get('verdict') == 'passed'
                                 else f"{reading.get('verdict')}: {reading.get('reason')}" for reading in starts}
        found['first-screen-structure'] = {label(reading): reading.get('screen') if reading.get('verdict') == 'passed'
                                           else None for reading in starts}
    for name in SETTING_OBSERVATIONS:
        found[name] = None
    return found


def incomplete(versions: dict) -> dict:
    """Why the offline comparison is not whole, for each offline observation, or nothing where it is: every sample of
    both versions read its first screen, and each was read from the process to be the bound executable. Two versions
    that miss the same sample, or a start whose running program is another or unread, are never 'shared'."""
    gaps = []
    for side, version in versions.items():
        starts = _defaults(version)
        if not starts:
            gaps.append(f'{side}: no start')
        for reading in starts:
            where = f"{side} {reading.get('sample', {}).get('label')}"
            if reading.get('verdict') != 'passed':
                gaps.append(f"{where} not reached ({reading.get('reason')})")
            elif reading.get('ran_matches') is not True:
                gaps.append(f'{where} ran another executable' if reading.get('ran_matches') is False
                            else f'{where}: what ran was not read from the process')
    return {name: '; '.join(gaps) for name in OFFLINE_OBSERVATIONS} if gaps else {}
