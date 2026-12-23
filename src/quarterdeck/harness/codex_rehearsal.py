"""The Codex adapter of the uncounted release rehearsal (release_rehearsal).

It shares the fixed qualification's case list and predicates (codex_cases.CASES and codex_cases._case) and changes
neither: each case runs on its own, so a failing case never hides the next, and a case whose prerequisite is missing
is 'not reached' with that prerequisite named. Beside the fixed tool turn it adds an account-free start at the fleet's
measured geometry and one plain turn, and the structural captures from which six observations are read on each
version: the composer's framing, the input boundary, the counted finished messages, the reasoning summary's shape,
the long-path status wrap and the opaque tool finish.

Everything kept is structure: classes, fixed labels, booleans, bounded counts and lengths. No screen text, record
text, credential, header or environment is kept in any form; the program's record is read inside the disposable into
that form, and goes with the disposable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time
from types import SimpleNamespace

from .. import release_rehearsal as rehearsal
from .codex_release import ENTRY, RELEASE_DIRECTORY  # noqa: F401 -- the runner names bundles by ENTRY too

PROGRAM = 'codex'
OBSERVATIONS = ('framing', 'input-boundary', 'counted-finished-messages', 'reasoning-summary-shape',
                'long-path-status-wrap', 'opaque-tool-finish')
SAMPLE_WIDTH = 80  # the fixed sample: the width at which 0.177.1 wrapped a long workspace path
HEIGHT = 78  # the fleet's measured height, used where no Codex seat's pane can be read
STARTUP_PATIENCE = 30.0
LIVE_PATIENCE = 90.0
RECORD_LINES = 4000  # at most this many record lines are read into structure
PLAIN = 'Reply with the single word ready. Run no command and post nothing.'  # the plain turn's fixed words
NO_ENDPOINT = 'http://127.0.0.1:9/v1'  # nothing listens there: a start without an account never reaches a model server
TOOLS = ('exec', 'exec_command', 'write_stdin', 'apply_patch', 'shell', 'update_plan', 'view_image')
KINDS = ('session_meta', 'turn_context', 'event_msg', 'response_item', 'compacted')
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,47}')  # a schema name: an event's type, an item's (AgentMessage), a key
STOP = {  # a screen that stops the run, by fixed label; nothing is typed into it
    'login': 'sign-in-screen', 'approval prompt': 'account-question', 'unknown': 'unfamiliar-screen',
    'timeout': 'no-composer-within-patience', 'exited': 'program-exited', 'limit': 'usage-limit',
    'refusal': 'refusal', 'failed-turn': 'previous-turn-ended-in-failure',
}
# Each fixed case and what it reads beyond the seat: a case whose prerequisite is missing is not reached.
NEEDS = {'launch': (), 'startup-record': (), 'screen': (), 'quiet': (), 'queued-input': ('state',),
         'tool': ('turn',), 'turn': ('state', 'turn'), 'receipt': ('record',), 'limit': ('state',),
         'refusal': ('state', 'turn'), 'record-read': ('record', 'state', 'turn'), 'allowance': ('record',),
         'attribution': ('turn',)}


def receipts(ship) -> dict[str, str]:
    """Manifest digest to archive digest, from the signature receipts the ship saved; read only."""
    from .codex_release import Held, authorized_candidates, saved_candidate
    rows = []
    for source in (lambda: authorized_candidates(ship.runtime),
                   lambda: [found[0]] if (found := saved_candidate(ship.runtime)) else []):
        try:
            rows += source()
        except (Held, OSError, TypeError, ValueError, KeyError):
            continue
    return {row['bundle_digest']: row['archive_sha256'] for row in rows
            if isinstance(row, dict) and isinstance(row.get('bundle_digest'), str)
            and isinstance(row.get('archive_sha256'), str)}


# -- geometry: what the fleet's Codex seats really have --------------------------------------------------------------

@dataclass(frozen=True)
class Sample:
    width: int
    path_cells: int
    label: str
    height: int = HEIGHT


@dataclass(frozen=True)
class Setting:
    """A setting a person can switch on in the program's own pane that changes its screen, set here in the private
    home's config at launch (nothing is typed): top-level keys, keys of its [tui] table, or a prerequisite that keeps
    it from an account-free start, named instead of a reading."""
    name: str
    top: tuple = ()
    tui: tuple = ()
    prerequisite: str | None = None


# From both pins' source (tui/src/slash_command.rs and config/src/types.rs at rust-v0.166.0 and rust-v0.177.1): the
# same display controls and the same keys. Fast mode has no command of its own; it is the service_tier key.
SETTINGS = (
    Setting('default'),
    Setting('fast', top=(('service_tier', '"fast"'),),
            prerequisite=None),  # launched; its tier word draws only from a signed-in model catalog (see the report)
    Setting('effort-low', top=(('model_reasoning_effort', '"low"'),)),
    Setting('effort-max', top=(('model_reasoning_effort', '"max"'),)),
    Setting('statusline-long', tui=(('status_line', '["model-with-reasoning", "current-dir", "context-remaining", '
                                                    '"codex-version", "thread-name"]'),)),
    Setting('pet', tui=(('pet', '"codex"'),)),
    Setting('vim', tui=(('vim_mode_default', 'true'),)),
    Setting('raw-output', tui=(('raw_output_mode', 'true'),)),
    Setting('tooltips-off', tui=(('show_tooltips', 'false'),)),
    Setting('theme', prerequisite='colours only: the structural capture is text'),
    Setting('title', prerequisite='drawn outside the pane: the terminal title is no capture'),
)
SETTING_OBSERVATIONS = tuple(f'setting:{setting.name}' for setting in SETTINGS if setting.name != 'default')
SETTING_NOTES = {'fast': "the tier word draws only from a signed-in model catalog; an account-free start may "
                               "show none, and the one subscription observation is reported separately"}


def shown_path(path: Path) -> str:
    """A folder as the status line shows it: the home folder as ~."""
    home, text = str(Path.home()), str(path)
    return '~' + text[len(home):] if text == home or text.startswith(home + '/') else text


def geometry(ship, *, widths=None) -> list[Sample]:
    """The narrowest and the widest pane of the ship's Codex seats now up, and the fixed 80-column sample, each at
    the longest workspace path a Codex seat has as its status line shows it: a seat's own folder, or the folder of
    the fixed qualification's disposable."""
    seats = [spec for spec in ship.seats.values() if spec.harness == PROGRAM]
    paths = [shown_path(Path(spec.cwd or ship.workspace)) for spec in seats]
    paths.append(shown_path(ship.runtime / 'release-qualifications' / ('qd-daily-live-' + '0' * 16) / 'workspace'))
    longest = max(len(path) for path in paths)
    panes = sorted(set(_panes(ship, seats) if widths is None else
                       ((width, HEIGHT) if isinstance(width, int) else tuple(width) for width in widths)))
    samples = []
    if panes:
        samples.append(Sample(panes[0][0], longest, 'narrowest', panes[0][1]))
        if panes[-1][0] != panes[0][0]:
            samples.append(Sample(panes[-1][0], longest, 'widest', panes[-1][1]))
    if SAMPLE_WIDTH not in [sample.width for sample in samples]:
        height = max((pane[1] for pane in panes), default=HEIGHT)
        samples.append(Sample(SAMPLE_WIDTH, longest, 'fixed-80', height))
    return samples


def _panes(ship, seats) -> list[tuple[int, int]]:
    from ..seat import Seat
    from ..tmux import Tmux
    try:
        tmux = Tmux.for_ship(ship)
    except Exception:
        return []
    widths = []
    for spec in seats:
        try:
            pane = Seat(ship, spec, tmux).pane()
        except Exception:
            continue
        if (pane is not None and isinstance(pane.width, int) and 20 <= pane.width <= 1000
                and isinstance(pane.height, int) and 10 <= pane.height <= 500):
            widths.append((pane.width, pane.height))
    return widths


# -- the account-free start ------------------------------------------------------------------------------------------

def home_config(workspace: Path, endpoint: str, setting: Setting | None = None) -> str:
    """A private Codex home's settings for a start with no account: its own model provider at ENDPOINT, a measured
    effort (the status line is read only with one), the program's update check off, the synthetic workspace trusted,
    and the seats' own safety settings."""
    from ..ship import literal
    top = dict((('model_reasoning_effort', '"high"'),) + (setting.top if setting else ()))
    extra_top = ''.join(f'{key} = {value}\n' for key, value in top.items() if key != 'model_reasoning_effort')
    extra_tui = ''.join(f'{key} = {value}\n' for key, value in (setting.tui if setting else ()))
    return (f'model = "rehearsal-local"\nmodel_provider = "rehearsal-local"\n'
            f'model_reasoning_effort = {top["model_reasoning_effort"]}\n{extra_top}'
            f'approval_policy = "never"\nsandbox_mode = "danger-full-access"\nallow_login_shell = false\n'
            f'check_for_update_on_startup = false\nproject_doc_max_bytes = 0\n\n'
            f'[projects.{literal(str(workspace))}]\ntrust_level = "trusted"\n\n'
            f'[model_providers.rehearsal-local]\nname = "rehearsal-local"\nbase_url = {literal(endpoint)}\n'
            f'wire_api = "responses"\n\n[features]\nmemories = false\nshell_snapshot = false\n'
            f'local_thread_store_compression = false\n\n[tui]\nnotifications = false\n{extra_tui}')


def synthetic_workspace(place: Path, cells: int) -> Path:
    """A folder whose path, as the status line shows it, has CELLS characters, or the shortest it can."""
    folder = place / 'w'
    pad = cells - len(shown_path(folder))
    while pad > 1:  # each part costs its length and one separator; a remainder of one is never left
        part = min(pad - 1, 200)
        if pad - part - 1 == 1:
            part -= 1
        folder = folder / ('p' * part)
        pad -= part + 1
    folder.mkdir(mode=0o700, parents=True)
    return folder


def bundle_files(bundle) -> tuple[Path, list[tuple[Path, tuple]]]:
    """The bound bundle's folder and every executable file in it with its device and inode, read just after the
    bundle's check: the program and its own companions, the only files a start may count as the bound bundle."""
    folder = bundle.pin.path.parent.parent
    found = []
    for path in sorted(folder.rglob('*')):
        info = path.lstat()
        if path.is_file() and not path.is_symlink() and info.st_mode & 0o111:
            found.append((path, (info.st_dev, info.st_ino)))
    return folder, found


def startup(bundle, sample: Sample, place: Path, *, tracked: dict, sockets: list, endpoint: str = NO_ENDPOINT,
            setting: Setting | None = None, servers=None, tmux_factory=None, which=shutil.which,
            patience: float = STARTUP_PATIENCE, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Start BUNDLE's program with no account, offline under bwrap (harness.rehearsal_jail), in a private home on a
    private tmux server of its own, at the sample's width, height and path length, with SETTING in its config, and
    read its first composer as structure. Nothing is typed into it. With no bwrap it holds before any launch."""
    from ..tmux import Tmux
    from . import rehearsal_jail
    from .codex import CodexHarness
    workspace = synthetic_workspace(place, sample.path_cells)
    home = place / 'home'
    home.mkdir(mode=0o700)
    (home / 'config.toml').write_text(home_config(workspace, endpoint, setting))
    (home / 'config.toml').chmod(0o600)
    env = {'CODEX_HOME': str(home), 'HOME': str(home), 'TERM': 'xterm-256color', 'LANG': 'C.UTF-8',
           'PATH': f'{bundle.pin.path.parent}:/usr/bin:/bin'}
    folder, files = bundle_files(bundle)
    command = rehearsal_jail.offline_command(
        bundle.pin.path, place, workspace, env, bind_ro=(folder,), which=which) + [
        '--no-daemon', '-c', 'features.local_thread_store_compression=false']
    own = dict(files).get(bundle.pin.path)
    socket_folder = place / 't'
    socket_folder.mkdir(mode=0o700)
    tmux = (tmux_factory or Tmux.private)(socket_folder, use_environment=False, environment={})
    sockets.append(tmux.socket)
    native = CodexHarness()
    reading = dict(verdict='not-reached', path_cells=len(shown_path(workspace)),
                   setting=setting.name if setting else 'default')

    if servers is None:
        raise rehearsal.HeldBeforeLaunch('a start must record its private server; none to record it in')

    def register(server):
        tracked.update(rehearsal.descendants(server))
        servers.started(tmux.socket, server)

    def follow():
        """What runs under the server, and the server's record: once, for good (Servers.started), so a server
        that is not the recorded one, or one whose identity can no longer be read, holds the start."""
        if (server := tmux.server_pid()) is None:
            raise rehearsal.ServerUnproved("the private server's process could no longer be read during the start")
        register(server)

    def ran():
        return rehearsal_jail.ran_executables(tracked, bundle.pin.path, bundle.digest, own,
                                              companions=[item for item in files if item[0] != bundle.pin.path])

    try:
        tmux.new_session('rehearsal', default_size=f'{sample.width}x{sample.height}')
        # The server exists: it is read once and recorded before anything runs on it, or the start holds before its
        # launch. No second reading stands between the record and the window.
        if (server := tmux.server_pid()) is None:
            raise rehearsal.HeldBeforeLaunch("the private server's process could not be read; held before launch")
        try:
            register(server)
        except rehearsal.ServerUnproved as error:
            raise rehearsal.HeldBeforeLaunch(str(error)) from None
        pane = tmux.new_window('rehearsal', 'codex', workspace, command, env={}, retain_clean_exit=True)
        follow()
        deadline, screen = clock() + patience, None
        while True:
            read = tmux.read_pane(pane.id)
            follow()
            if read is None or read[0].dead:
                reading['reason'] = STOP['exited']
                break
            screen = native.screen_at_width(read[1], sample.width)
            if (label := stop_label(native, screen, read[1])) is not None:
                reading['reason'] = label
                break
            if not screen.starting and screen.box == '' and screen.working is False:
                reading['verdict'] = 'passed'
                break
            reading['ran'] = ran() or reading.get('ran', [])
            if clock() >= deadline:
                reading['reason'] = STOP['timeout']
                break
            sleep(0.5)
        reading['ran'] = ran() or reading.get('ran', [])
        if screen is not None:
            reading['screen'] = screen_structure(native, screen, sample.width)
    finally:
        try:
            follow()  # the last reading of what runs; a failure to record it never skips the shutdown below
        except rehearsal.ServerUnproved as error:
            reading['followed'] = False
            reading.setdefault('server_unproved', str(error))  # its end then is not proved: the run holds
        except Exception:
            reading['followed'] = False
        reading['closed'] = tmux.close()  # unconditional: its own answer is what the cleanup goes by
        settle(tracked)
    return reading


def stop_label(native, screen, text: str) -> str | None:
    """The fixed label of a screen that stops the run, or None: a sign-in, an account question, or a screen the
    adapter does not know."""
    for interruption in native.interruptions():
        if interruption.seen_in(text) and interruption.name in STOP:
            return STOP[interruption.name]
    if screen is not None and screen.interruption is not None:
        return STOP.get(screen.interruption.name, STOP['unknown'])
    if screen is not None and screen.unknown:
        return STOP['unknown']
    return None


def settle(tracked: dict, wait: float = 5.0) -> None:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and any(rehearsal._start_time(pid) == started for pid, started in tracked.items()):
        time.sleep(0.1)


def screen_structure(native, screen, width: int) -> dict:
    """A screen as classes and bounded counts: framed or not, the box's state, the footer's shape."""
    from .codex import FramedScreen
    framed = isinstance(screen, FramedScreen)
    return dict(kind='framed' if framed else 'plain', frame_matches_width=(screen.frame_width == width) if framed else None,
                box='none' if screen.box is None else 'empty' if screen.box == '' else 'text',
                starting=bool(screen.starting), unknown=bool(screen.unknown), working=screen.working,
                footer=native.footer_shape(screen))


# -- the live part: one plain turn and the fixed tool turn, then every case on its own -------------------------------

def exercise(origin, bundle, reading: dict, *, tracked: dict, sockets: list, guard, gate, servers=None,
             patience: float = LIVE_PATIENCE):
    """The callable that daily_live.invoke runs in its disposable, on the ship's own leased subscription path. Every
    paid input passes GATE (release_rehearsal.LiveGate)."""
    from .codex_cases import CASES

    def run(copied, tmux, qd, env):
        try:
            guard(copied)
        except rehearsal.Refused:
            reading['held'] = 'refused-real-ship'
            raise
        sockets.append(tmux.socket)
        try:
            if servers is None:
                raise rehearsal.ServerUnproved('a live part must record its private server; none to record it in')
            servers(copied).started(tmux.socket, tmux.server_pid())
        except rehearsal.Refused as error:  # nothing runs on a server that is not recorded
            reading['held'] = reading['server_unproved'] = str(error)
            raise
        reading['paid_turns'] = 0
        cases = reading.setdefault('cases', {})
        try:
            _exercise(copied, tmux, env, bundle, reading, cases, tracked, patience, gate)
        except Exception as error:  # the leased path catches it too; the reason stays with the cases
            reading.setdefault('held', str(error) if isinstance(error, rehearsal.Refused)  # its fixed words
                               else f'exercise raised {type(error).__name__}')
            raise
        finally:
            if (server := tmux.server_pid()) is not None:
                tracked.update(rehearsal.descendants(server))
            for name in CASES:
                cases.setdefault(name, dict(verdict='not-reached', reason=reading.get('held') or 'not run'))

    return run


def _exercise(copied, tmux, env, bundle, reading, cases, tracked, patience, gate):
    from .. import check, disposable_lease, first_install
    from ..door import Door
    from ..seat import temporary_seat
    from ..ship import SeatSpec, program_adapter
    from . import codex_cases
    from .codex import CodexHarness

    if env.get('QD_TMUX_SOCKET') != tmux.socket or disposable_lease.refusal(copied) is not None:
        reading['held'] = 'disposable-lease'
        return
    selected = program_adapter(copied, CodexHarness())
    pin = getattr(selected, 'program_pin', None)
    if pin is None or pin.sha256 != bundle.digest:
        reading['held'] = 'bundle-not-declared-in-disposable'
        return
    if selected.version() != bundle.version:
        reading['held'] = 'exact-version'
        return
    pool, _ = check.check_pool(copied, selected)
    like = None if pool is None else next(
        (spec.for_pool(pool.name) for spec in copied.seats.values()
         if pool.name in spec.pools and spec.for_pool(pool.name).harness == PROGRAM), None)
    if like is None:
        reading['held'] = 'subscription-pool' if pool is None else 'codex-seat-declared'
        return
    run = secrets.token_hex(first_install.CHECK_RUN_BYTES)
    spec = SeatSpec(first_install.check_seat_names(PROGRAM, run)[0], f'qd-check-{PROGRAM}-{run}', 'worker', PROGRAM,
                    (pool.name,), model=like.model, effort=like.effort, cwd=copied.workspace, sandbox=like.sandbox,
                    model_mode=like.model_mode, effort_mode=like.effort_mode)
    orders = []
    with temporary_seat(copied, tmux, spec, orders, 'release rehearsal', installed_version=bundle.version,
                        check_inbox=True) as seat:
        seat._startup_input_bytes = codex_cases.LIMITS.opening_bytes

        def admitted(stage, checks):
            """The probe's own stage before its paste: the one launch is read here, and the gate is passed here, so
            no paid input comes before the actual launch is confirmed and the attempt claimed."""
            if stage != 'delivery':
                return
            if (server := tmux.server_pid()) is not None:
                tracked.update(rehearsal.descendants(server))
            launched = seat.launched()
            reading['answered_at_launch'] = len(getattr(launched, 'answered', None) or [])
            reading['ran'] = rehearsal.ran(tracked, RELEASE_DIRECTORY)  # read from the running process
            if launched is None or launched.version != bundle.version or not seat.is_up:
                raise rehearsal.Refused('live turns hold: the launch is not confirmed as the bound version')
            gate.admit(reading['ran'])
            gate.take('tool')

        # The tool turn first: the probe starts the seat, once, and passes the gate before its paste. The plain turn
        # then goes to the same seat; nothing starts it again.
        tool = tool_turn(seat, orders, reading, patience, admitted)
        reading['tool'] = {key: value for key, value in tool.items() if key != 'order'}
        if tool.get('stopped'):
            reading['held'] = tool['stopped']
        plain = {}
        if gate.claimed and getattr(gate, 'admitted', False) and not tool.get('stopped'):
            plain = plain_turn(seat, orders, reading, patience, gate, after=tool.get('order'))
            if plain.get('stopped'):
                reading['held'] = plain['stopped']
        reading['plain'] = {key: value for key, value in plain.items() if key != 'order'}
        native = seat.harness
        screen = Door(seat).screen()
        reading['screen'] = None if screen is None else screen_structure(native, screen, getattr(seat.pane(), 'width', 0))
        record, launched = seat.record(), seat.launched()
        state = turns = turn = None
        if record is not None:
            try:
                state, turns = native.read(record)
            except (OSError, ValueError):
                state = turns = None
        typed = {'plain': plain.get('order'), 'tool': tool.get('order')}
        if record is not None and launched is not None and tool.get('order') is not None and turns is not None:
            matches = codex_cases._task_turns(native, record, turns, tool['order'], launched.when)
            turn = matches[0] if len(matches) == 1 else None
            reading['tool_turns_matched'] = min(len(matches), 9)
        if record is not None:
            reading['record'] = record_structure(record, expected_version=bundle.version)
            reading['input_boundary'] = input_boundary(native, record, typed)
        have = dict(record=record is not None and launched is not None, state=state is not None, turn=turn is not None,
                    order=tool.get('order') is not None)
        cases.update(run_cases(have, lambda name: codex_cases._case(name, seat, selected, record, state, turn,
                                                                     tool['order'], SimpleNamespace(version=bundle.version))))


def run_cases(have: dict, predicate) -> dict:
    """Every fixed case on its own, in the fixed order: passed, failed with a fixed reason, or not reached with the
    prerequisites it lacked. One case's failure never hides the next."""
    from .codex_cases import CASES
    found = {}
    for name in CASES:
        missing = ([] if have.get('order') else ['tool-turn']) + [need for need in NEEDS[name] if not have.get(need)]
        if missing:
            found[name] = dict(verdict='not-reached', reason='missing: ' + ', '.join(missing))
            continue
        try:
            predicate(name)
            found[name] = dict(verdict='passed')
        except Exception as error:
            found[name] = dict(verdict='failed', reason=(f'unproved ({name})' if type(error).__name__ == 'Held'
                                                         else f'raised {type(error).__name__}'))
    return found


def _deliver(seat, orders, body: str, subject: str):
    """One order through the door, as the fixed probe delivers its own: returns the order, whether the paste was
    typed (a paid turn) and the delivery's result."""
    from .. import pending, post
    from ..door import Door
    store, attempts = post.Store(seat.ship.runtime), post.Attempts(seat.ship.runtime)
    order = store.new('order', 'ship', seat.name, body, subject=subject)
    orders.append(order)
    text = post.typed([order])
    bound = pending.current_identity(seat)
    if bound is None:
        return order, False, 'launch-unproved'
    attempt = attempts.open(order, seat.name, bound['pane'], bound['pid'], bound['launch'])
    proof = pending.Proof.begin(seat, attempt, text)
    delivery = Door(seat).deliver(text, proof=proof)
    proof.finish(delivery.result)
    attempts.close(attempt, delivery.result, delivery.detail)
    typed = proof.data.get('phase') not in ('prepared', None)
    return order, typed, delivery.result


def failure_kind(seat, order) -> str | None:
    """The fixed class of the failure recorded by the one ended turn whose input is ORDER, matched by the receipt's own
    rule (codex_cases._task_turns, as the cases match it): one of turn_failure.KINDS, or 'unknown' where the class is
    none of them. None where no single turn matches, or the matched turn recorded no failure. Only the class is
    returned: never a failure's message, its code or its inputs. A record that cannot be read raises."""
    from .. import turn_failure
    from . import codex_cases
    record, launched = seat.record(), seat.launched()
    if order is None or record is None or launched is None:
        return None
    _, turns = seat.harness.read(record)
    matches = codex_cases._task_turns(seat.harness, record, turns or (), order, launched.when)
    if len(matches) != 1 or matches[0].failure is None:
        return None
    kind = matches[0].failure.kind
    return kind if kind in turn_failure.KINDS else 'unknown'


def plain_turn(seat, orders, reading, patience: float, gate, after=None) -> dict:
    """The plain turn: one fixed order that asks for a one-word reply and no tool, once, after a composer at rest, on
    the seat the tool turn already started; its paid turn is taken from GATE first."""
    from ..check import ready_for_probe
    from ..door import Door
    from ..drill import wait_for
    door = Door(seat)
    if not wait_for(lambda: ready_for_probe(seat, door), patience / 3):
        screen = door.screen()
        if (label := stop_label(seat.harness, screen, screen.text if screen else '')) is not None:
            return dict(stopped=label)
        # The door holds after a turn its record shows ended in failure, whatever the composer shows: named as that,
        # with the ended task's fixed failure class, before any fallback to a missing composer. The wait, the hold and
        # every limit are unchanged. A record that cannot be read proves nothing either way: no claim is made from it.
        try:
            kind = failure_kind(seat, after)
        except (OSError, ValueError):
            return dict(stopped=STOP['timeout'], failure_kind='not-read')
        if kind is not None:  # the tool task's own turn ended in failure: only then is it named so
            return dict(stopped=STOP['failed-turn'], failure_kind=kind)
        return dict(stopped=STOP['timeout'])
    before = _turns(seat)
    try:
        gate.take('plain')
    except rehearsal.Refused as error:
        return dict(stopped=str(error))
    order, typed, result = _deliver(seat, orders, PLAIN, 'qd rehearsal plain')
    reading['paid_turns'] += int(typed)
    ended = bool(typed) and bool(wait_for(lambda: _ended(seat, before), patience))
    outcome = dict(order=order, typed=typed, delivered=result == 'delivered', ended=ended)
    if not ended:
        screen = door.screen()
        outcome['stopped'] = stop_label(seat.harness, screen, screen.text if screen else '') or (
            None if typed else 'plain-turn-not-typed')
    return outcome


def tool_turn(seat, orders, reading, patience: float, admitted) -> dict:
    """The fixed probe's own minimal order, as the counted qualification sends it: the tool turn. The probe starts the
    seat; ADMITTED runs at its stage before the paste, and a refusal there means nothing is typed."""
    from .. import check
    from . import codex_cases
    count = len(orders)
    try:
        checks = check.probe(seat.ship, seat, orders, minimal=True, input_bytes=codex_cases.LIMITS.order_bytes,
                             patience=patience, observe=admitted)
    except rehearsal.Refused as error:
        return dict(order=None, typed=False, stopped=str(error), checks=[])
    order = orders[count] if len(orders) > count else None
    typed = any(item.reason == 'paste' for item in checks if hasattr(item, 'reason'))
    reading['paid_turns'] += int(typed)
    outcome = dict(order=order, typed=typed, checks=[dict(kind=getattr(item, 'reason', None), passed=item.passed)
                                                     for item in checks][:32])
    question = next((item.reason for item in checks if getattr(item, 'reason', None) in ('account-login', 'account-permission')), None)
    if question is not None:
        outcome['stopped'] = STOP['login'] if question == 'account-login' else STOP['approval prompt']
    return outcome


def _turns(seat) -> int:
    record = seat.record()
    try:
        state = seat.harness.state(record) if record else None
    except OSError:
        return 0
    return state.turns if state is not None and state.turns is not None else 0


def _ended(seat, before: int) -> bool:
    record = seat.record()
    if record is None:
        return False
    try:
        state = seat.harness.state(record)
    except OSError:
        return False
    return state.turns is not None and state.turns >= before + 1 and state.turn_open is False


# -- structure from the record ---------------------------------------------------------------------------------------

def _name(value) -> str:
    return value if isinstance(value, str) and NAME.fullmatch(value) else 'other'


def _keys(value) -> list[str]:
    return sorted(key if NAME.fullmatch(key) else 'other' for key in value)[:32] if isinstance(value, dict) else []


def line_shape(row) -> dict:
    """One record line as structure: its kind, its payload's type and key names, and for the forms the
    observations read, fixed labels and bounded counts. No value of the program's text is kept."""
    kind = row.get('type') if isinstance(row, dict) and row.get('type') in KINDS else 'other'
    payload = row.get('payload') if isinstance(row, dict) else None
    shape = dict(kind=kind, sub=_name(payload.get('type')) if isinstance(payload, dict) else None, keys=_keys(payload))
    if not isinstance(payload, dict):
        return shape
    item = payload.get('item')
    if isinstance(item, dict):
        shape['item'] = _name(item.get('type'))
        shape['item_keys'] = _keys(item)
        if item.get('type') == 'AgentMessage':
            shape['phase'] = item.get('phase') if item.get('phase') in ('commentary', 'final_answer') else 'other'
            shape['counted'] = 'content_token_count' in payload
        if item.get('type') == 'Reasoning':
            summary = item.get('summary_text')
            shape['summary'] = ('absent' if summary is None else 'empty' if summary == [] else
                                'strings' if isinstance(summary, list) and all(isinstance(p, str) and p for p in summary)
                                else 'other')
            shape['summary_parts'] = min(len(summary), 99) if isinstance(summary, list) else None
            shape['raw'] = bool(item.get('raw_content'))
        if item.get('type') == 'CommandExecution':
            shape['status'] = item.get('status') if item.get('status') in ('completed', 'failed', 'in_progress') else 'other'
    if shape['sub'] in ('function_call', 'custom_tool_call'):
        name = payload.get('name')
        short = name.rsplit('.', 1)[-1] if isinstance(name, str) else None
        shape['tool'] = short if short in TOOLS else 'other'
    if shape['sub'] in ('function_call_output', 'custom_tool_call_output'):
        output = payload.get('output')
        shape['output'] = 'text' if isinstance(output, str) else f'list:{min(len(output), 9)}' if isinstance(output, list) else 'other'
    if shape['sub'] == 'reasoning':
        summary = payload.get('summary')
        shape['summary_parts'] = min(len(summary), 99) if isinstance(summary, list) else None
        shape['encrypted'] = bool(payload.get('encrypted_content'))
    return shape


# Separate from the six comparisons. Keep only fixed vocabulary, even for future schemas.
FACT_LIMIT = 48
_ABSENT = object()


def _type(value):
    if value is _ABSENT:
        return 'absent'
    return {str: 'string', int: 'integer', bool: 'boolean', float: 'float', list: 'list',
            dict: 'object', type(None): 'null'}[type(value)]


def _fields(value, schema):
    """Only names from the reader schema, never the names of additions."""
    return dict(types={key: _type(value.get(key, _ABSENT)) for key in schema},
                extra=min(sum(key not in schema for key in value), 99))


def _identity(value):
    if value is _ABSENT:
        return 'absent'
    return 'present' if isinstance(value, str) and value else 'invalid'


def _sign(value):
    if type(value) is not int:
        return 'absent' if value is _ABSENT else 'invalid'
    return 'negative' if value < 0 else 'positive' if value > 0 else 'zero'


def _parts(value):
    if not isinstance(value, list):
        return _type(value)
    return dict(count=min(len(value), 99), types=sorted({_type(part) for part in value}),
                empty_strings=any(part == '' for part in value))


def _completion_facts(payload, shape, dated, version):
    """Report structure even behind a version gate. Only the reader names the failed check."""
    from . import codex
    item = payload.get('item')
    start, end = (payload.get(key, _ABSENT) for key in ('started_at_ms', 'completed_at_ms'))
    facts = dict(failure=codex.completion_failure(payload, version, dated=dated) or 'none',
                 payload=_fields(payload, codex.COUNTED_FIELDS),
                 thread=_identity(payload.get('thread_id', _ABSENT)), turn=_identity(payload.get('turn_id', _ABSENT)),
                 start=_sign(start), end=_sign(end),
                 ordered=start <= end if type(start) is type(end) is int else 'unknown',
                 count=_sign(payload.get('content_token_count', _ABSENT)))
    if not isinstance(item, dict):
        return facts
    fields = codex.completion_fields(item)
    kind = item.get('type')
    facts.update(kind=kind if fields else 'other', item=_fields(item, fields or ('type', 'id')),
                 identity=_identity(item.get('id', _ABSENT)))
    if kind in ('AgentMessage', 'UserMessage'):
        if kind == 'AgentMessage':
            facts['phase'] = shape['phase']
        blocks = item.get('content')
        if isinstance(blocks, list):
            facts['blocks'] = min(len(blocks), 99)
            facts['content_failure'] = codex.content_failure(kind, blocks) or 'none'
    elif kind == 'Reasoning':
        facts.update(raw=_parts(item.get('raw_content', _ABSENT)), summary=_parts(item.get('summary_text', _ABSENT)))
    elif kind == 'Extension':
        subtype = item.get('kind')
        facts['extension'] = subtype if subtype in ('clock.sleep', 'web.search') else 'other'
    elif kind == 'CommandExecution':
        facts['status'] = shape['status']
        facts['process'] = _identity(item.get('process_id', _ABSENT))
        duration = item.get('duration')
        if isinstance(duration, dict):
            facts['duration'] = _fields(duration, codex.DURATION_FIELDS)
    return facts


class _TurnLinks:
    """Correlate only within one bounded turn. Never settle a tool or publish an identifier."""

    def __init__(self):
        self.calls, self.outputs, self.sessions = {}, {}, {}
        self.inputs, self.origins = {}, {}
        self.writing, self.ended = set(), set()
        self.ambiguous = self.process_gap = self.uncertain = False

    def join(self, index, key, at):
        if _identity(key) != 'present':
            return _identity(key)
        if at is None or key in index and index[key] is None:
            self.uncertain = True
            return 'unknown'
        if key not in index:
            return 'no-prior'
        return 'prior' if index[key] <= at else 'reversed-clock'

    def command(self, facts, item, at, position):
        for name, key in (('item', 'id'), ('process', 'process_id')):
            value = item.get(key, _ABSENT)
            facts[name + '_call'] = self.join(self.calls, value, at)
            facts[name + '_output'] = self.join(self.outputs, value, at)
        process = item.get('process_id', _ABSENT)
        facts['process_session'] = self.join(self.sessions, process, at)
        if facts['process_session'] == 'prior':
            facts['origin_back'] = position - self.origins[process]

    def tool(self, facts, payload, at, reader, position):
        from . import codex
        call = payload.get('call_id', _ABSENT)
        facts.update(call=_identity(call), call_type=_type(call))
        if facts['call'] != 'present':
            self.ambiguous = True
            return
        calling = facts['row'] in codex.CALLS
        index = self.calls if calling else self.outputs
        facts['duplicate'] = call in index
        if facts['duplicate'] or facts['failure'] == 'duplicate-call':
            self.ambiguous = True
        elif calling:
            self.calls[call] = at
            role, arguments = reader.process_inputs.get(call, ('opaque' if reader.opaque else 'other', {}))
            facts['role'] = role
            handle = self._input(facts, arguments, at, position) if role == 'write_stdin' else None
            self.inputs[call] = facts, handle
        else:
            facts['call_link'] = self.join(self.calls, call, at)
            self.outputs[call] = at if facts['call_link'] == 'prior' else None
            if call not in self.inputs:
                self.ambiguous = True
                return
            source, handle = self.inputs[call]
            facts['role'] = source['role']
            if source['role'] in ('exec_command', 'write_stdin'):
                self._result(facts, source, handle, payload, at, reader, position)

    def _input(self, facts, arguments, at, position):
        value = arguments.get('session_id', _ABSENT)
        facts['input_type'] = _type(value)
        handle = str(value) if type(value) is int or isinstance(value, str) else None
        link = self.join(self.sessions, handle if value is not _ABSENT else _ABSENT, at)
        if handle in self.writing:
            self.process_gap = True
        if handle in self.ended:
            link = 'ended'
        if handle is not None:
            self.writing.add(handle)
        facts['input_link'] = link
        if link == 'prior':
            facts['origin_back'] = position - self.origins[handle]
        return handle

    def _result(self, facts, source, handle, payload, at, reader, position):
        from . import codex
        ended, session = codex.process_result(payload.get('output'))
        facts['result'] = 'exit' if ended else 'session' if session is not None else 'unknown'
        facts['result_link'] = 'unknown'
        continuation = source['role'] == 'write_stdin'
        if continuation:
            self.writing.discard(handle)
            facts['input_link'] = source['input_link']
            if session is not None:
                facts['return_matches'] = session == handle if handle is not None else 'unknown'
        # Native success alone does not prove uniqueness or order. The session must
        # already have been known when the continuation was requested.
        if (facts['call_link'] != 'prior' or source['failure'] != 'none' or facts['failure'] != 'none'
                or continuation and source['input_link'] != 'prior'):
            self.process_gap = True
            return
        if continuation:
            facts['origin_back'] = position - self.origins[handle]
        if session is not None:
            if continuation:
                if session != handle or handle in self.ended:
                    self.process_gap = True
                    return
            else:
                if session in self.sessions or reader.active_processes.get(session) != {payload['call_id']}:
                    self.process_gap = True
                    return
                self.origins[session] = position
            facts['result_link'] = 'continuation' if continuation else 'origin'
            self.sessions[session] = at
        elif ended:
            facts['result_link'] = 'terminal' if continuation else 'direct'
            if continuation:
                self.ended.add(handle)

    @staticmethod
    def withdraw(rows, *, all_links=True):
        # A later collision can invalidate a join already observed in this segment.
        keys = ('process_session', 'input_link', 'result_link')
        if all_links:
            keys += ('item_call', 'process_call', 'item_output', 'process_output', 'call_link')
        for row in rows:
            row.pop('origin_back', None)
            for key in keys:
                if not all_links and key == 'input_link' and row.get(key) == 'no-prior':
                    continue  # a known wrong input remains distinct from an ambiguous earlier return
                if key in row and row[key] not in ('absent', 'invalid'):
                    row[key] = 'unknown'


class _TurnFacts:
    """In record order. Identities and dates stay here, never in the returned rows."""

    def __init__(self):
        from . import codex
        self.version = self.thread = self.turn = _ABSENT
        self.ordinal = self.numbered = None
        self.before_version = False
        self.rows = []
        self.tools = codex.ToolReport()
        self.links = _TurnLinks()
        self.segment = 0
        self.links_known = True
        self.gap = self.cut = self.unframed = False
        self.first = 'none'

    def _boundary(self, turn):
        if self.links.uncertain:
            self.links_known = False
        if self.links.ambiguous or self.links.process_gap:
            self.links_known = False
            self.links.withdraw(self.rows[self.segment:], all_links=self.links.ambiguous)
        self.segment = len(self.rows)
        self.links = _TurnLinks()
        self.turn = turn

    def take(self, row, shape):
        from . import codex
        if not isinstance(row, dict) or not isinstance(row.get('payload'), dict):
            self.gap = True
            return
        numbered = 'ordinal' in row
        if self.numbered is not None and self.numbered != numbered:
            self.gap = True
        self.numbered = numbered
        if numbered:
            ordinal = row['ordinal']
            if type(ordinal) is not int or ordinal < 0 or self.ordinal is not None and ordinal != self.ordinal + 1:
                self.gap = True
            self.ordinal = ordinal if type(ordinal) is int else None
        payload = row['payload']
        kind, sub = row.get('type'), payload.get('type')
        if kind not in KINDS and kind not in codex.INPUT_IGNORED:
            self.gap = True
        if kind in ('event_msg', 'response_item') and not isinstance(sub, str):
            self.gap = True
            return
        if kind == 'session_meta':
            if self.version is not _ABSENT:
                self.gap = True
            self.version = payload.get('cli_version', _ABSENT)
            self.thread = payload.get('id', _ABSENT)
        if kind == 'event_msg' and sub == 'task_started':
            if self.turn is not _ABSENT:
                self.gap = True
            self._boundary(codex._root_turn_id(payload))
        elif kind == 'event_msg' and sub in codex.ENDS_TURN:
            end = codex._root_turn_id(payload)
            if self.turn is _ABSENT or end is not None and self.turn is not None and self.turn != end:
                self.gap = True
            self._boundary(_ABSENT)

        # Completion metadata has its own shared predicate and no other reader effects.
        # Feed every other row to the actual reader, including unfamiliar event and response types.
        if sub != 'item_completed':
            if self.gap or self.cut:
                return
            failure = self.tools.report(row)
            if self.first == 'none':
                self.first = failure
            if kind != 'response_item' or sub not in codex.CALLS | codex.OUTPUTS:
                if failure != 'none':
                    self.links.ambiguous = True
                return
        if len(self.rows) >= FACT_LIMIT:
            self.cut = True
            return
        if self.version is _ABSENT:
            self.before_version = True
        at = codex.when(row.get('timestamp'))
        facts = dict(row=sub, envelope=kind if kind in KINDS else 'other',
                     timestamp=_type(row.get('timestamp', _ABSENT)), dated=at is not None)
        self.rows.append(facts)
        if self.turn is _ABSENT:
            self.unframed = True
            self.links.ambiguous = True
        if sub != 'item_completed':
            facts['failure'] = failure
            if sub in codex.CALLS:
                facts['tool'] = shape['tool']
            self.links.tool(facts, payload, at, self.tools, len(self.rows))
            return
        if kind != 'event_msg':
            self.gap = True
            facts['failure'] = 'not-event'
            return
        facts['version'] = _identity(self.version)
        if isinstance(self.version, (dict, list)):
            self.gap = True
        version = self.version if isinstance(self.version, str) else None
        facts.update(_completion_facts(payload, shape, facts['dated'], version))
        if self.gap:
            facts['failure'] = 'unknown'
        if self.first == 'none':
            self.first = facts['failure']
        for name, expected in (('thread_id', self.thread), ('turn_id', self.turn)):
            facts[name + '_matches'] = (expected == payload.get(name)
                                        if not self.gap and _identity(expected) == 'present' else 'unknown')
        if facts.get('kind') == 'CommandExecution':
            if facts['turn_id_matches'] is False or facts['thread_id_matches'] is False:
                self.links.ambiguous = True
            self.links.command(facts, payload['item'], at, len(self.rows))

    def finish(self, cut, expected_version):
        if self.unframed or self.turn is not _ABSENT:
            self.gap = True
        self._boundary(_ABSENT)
        whole = not (cut or self.cut or self.gap)
        if not whole:
            _TurnLinks.withdraw(self.rows)
        completions = sum(row['row'] == 'item_completed' for row in self.rows)
        return dict(coverage='complete' if whole else 'unknown', cut=cut or self.cut, gap=self.gap,
                    links_known=whole and self.links_known,
                    version_matches=not self.before_version and bool(expected_version) and self.version == expected_version,
                    completions=completions if whole else 'unknown',
                    first_failure=self.first if whole else 'unknown', rows=self.rows)


def record_structure(path: Path, limit: int = RECORD_LINES, *, expected_version=None) -> dict:
    """The record read into structure: its lines' shapes, consecutive repeats counted, and the tool calls'
    joins worked out here, from the values, and kept only as counts and fixed labels."""
    shapes, calls, outputs, completions = [], set(), [], []
    try:
        facts = _TurnFacts()
    except Exception:
        facts = None
    count, truncated = 0, False
    with open(path, 'rb') as stream:
        for raw in stream:
            if count >= limit:
                truncated = True
                break
            count += 1
            whole = raw.endswith(b'\n')
            if not whole and facts is not None:
                facts.cut = True  # even parseable JSON may still be extended by the writer
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                if facts is not None:
                    facts.gap = True
                shapes.append(dict(kind='unreadable'))
                continue
            shape = line_shape(row)
            if whole and facts is not None:
                try:
                    facts.take(row, shape)
                except Exception:
                    facts = None  # optional observation cannot abort the existing structural pass
            payload = row.get('payload') if isinstance(row, dict) else None
            if isinstance(payload, dict):
                if shape['sub'] in ('function_call', 'custom_tool_call') and isinstance(payload.get('call_id'), str):
                    calls.add(payload['call_id'])
                if shape['sub'] in ('function_call_output', 'custom_tool_call_output'):
                    outputs.append(payload.get('call_id'))
                item = payload.get('item')
                if isinstance(item, dict) and item.get('type') == 'CommandExecution':
                    completions.append((item.get('id'), item.get('process_id')))
            if shapes and shapes[-1].get('shape') == shape:
                shapes[-1]['repeat'] += 1
            else:
                shapes.append(dict(shape=shape, repeat=1))
    linked = sum(1 for identity, _ in completions if isinstance(identity, str) and identity in calls)
    detail = dict(coverage='unknown', failed=True)
    if facts is not None:
        try:
            detail = facts.finish(truncated or len(shapes) > 600 or not count, expected_version)
        except Exception:
            pass
    return dict(lines=min(count, limit), truncated=truncated, shapes=shapes[:600], turn_facts=detail,
                tools=dict(calls=min(len(calls), 99), outputs=min(len(outputs), 99),
                           outputs_joined=all(isinstance(call, str) and call in calls for call in outputs) if outputs else None,
                           completions=min(len(completions), 99), completions_linked=min(linked, 99)))


def input_boundary(native, record: Path, typed: dict) -> dict:
    """How the record holds each order's input against the text the door typed, as a fixed class: exact, the
    final newline dropped, another boundary the receipt's rule still reads, or absent."""
    from .. import input_receipt, post
    try:
        inputs = [item.text for item in native.inputs(record)]
    except (OSError, ValueError):
        return {name: 'unreadable' for name in typed}
    found = {}
    for name, order in typed.items():
        if order is None:
            found[name] = 'not-sent'
            continue
        text = post.typed([order])
        if text in inputs:
            found[name] = 'exact'
        elif text.endswith('\n') and text[:-1] in inputs:
            found[name] = 'final-newline-dropped'
        elif any(input_receipt.same_text(item, text) for item in inputs):
            found[name] = 'other-boundary'
        else:
            found[name] = 'absent'
    return found


# -- observations: read from each version's structure alone ----------------------------------------------------------

def _completed(record: dict, item: str) -> list[dict]:
    return [entry['shape'] for entry in record.get('shapes', []) if 'shape' in entry
            and entry['shape'].get('sub') == 'item_completed' and entry['shape'].get('item') == item]


def setting_value(readings: list) -> dict | None:
    """One setting's screen on one version, per sample, as structure: its kind, its box, whether the status row was
    read, and its footer's rows and classes; None where no sample was read."""
    found = {}
    for reading in readings:
        if reading.get('verdict') != 'passed':
            continue
        screen = reading['screen']
        footer = screen.get('footer') or {}
        found[reading.get('sample', {}).get('label')] = dict(
            kind=screen.get('kind'), box=screen.get('box'), status_read=footer.get('status') is not None,
            rows=footer.get('count'), classes=[row.get('cls') for row in footer.get('rows', [])])
    return found or None


def observations(version: dict) -> dict:
    """The six observations of one version and one per setting, each a structural value, or None where its evidence
    was not read."""
    every = version.get('startup', [])
    default = setting_value([reading for reading in every if reading.get('setting', 'default') == 'default'])
    for setting in SETTINGS[1:]:
        value = setting_value([reading for reading in every if reading.get('setting') == setting.name])
        if value is not None:
            # Whether the setting took effect on this version's screen: its screen differs from the same version's
            # default at some sample. A setting that changes nothing the capture sees says so, never 'shared' alone.
            value = dict(value, effective=default is not None and any(
                value.get(label) != default.get(label) for label in value))
        version.setdefault('_settings', {})[setting.name] = value
    starts = [reading for reading in every if reading.get('verdict') == 'passed'
              and reading.get('setting', 'default') == 'default']
    live = version.get('live') or {}
    record = live.get('record')
    found = dict.fromkeys(OBSERVATIONS)
    if starts:
        found['framing'] = sorted({reading['screen']['kind'] for reading in starts})
    fixed = next((reading for reading in starts if reading.get('sample', {}).get('label') == 'fixed-80'), None)
    if fixed is not None:
        footer = fixed['screen'].get('footer') or {}
        found['long-path-status-wrap'] = dict(rows=footer.get('count'),
                                              classes=[row.get('cls') for row in footer.get('rows', [])])
    if live.get('input_boundary'):
        found['input-boundary'] = live['input_boundary']
    if record is not None:
        messages = _completed(record, 'AgentMessage')
        found['counted-finished-messages'] = (
            'none' if not messages else sorted({'counted' if shape.get('counted') else 'uncounted' for shape in messages}))
        reasoning = _completed(record, 'Reasoning')
        found['reasoning-summary-shape'] = (
            'none' if not reasoning else sorted({f"{shape.get('summary')}{'+raw' if shape.get('raw') else ''}"
                                                 for shape in reasoning}))
        tools = record.get('tools', {})
        kinds = sorted({f"{entry['shape']['sub']}:{entry['shape'].get('tool')}" for entry in record.get('shapes', [])
                        if 'shape' in entry and entry['shape'].get('sub') in ('function_call', 'custom_tool_call')})
        found['opaque-tool-finish'] = dict(calls=kinds, outputs_joined=tools.get('outputs_joined'),
                                           completions=bool(tools.get('completions')),
                                           completions_linked=bool(tools.get('completions_linked')))
    for name, value in version.pop('_settings', {}).items():
        found[f'setting:{name}'] = value
    return found


STARTUP_OBSERVED = ('framing', 'long-path-status-wrap')
LIVE_OBSERVED = ('input-boundary', 'counted-finished-messages', 'reasoning-summary-shape', 'opaque-tool-finish')


def _starts_whole(version: dict, setting: str) -> bool:
    """Every launched start of SETTING on this version passed and ran the bound bundle."""
    launched = [reading for reading in version.get('startup', [])
                if 'left' in reading and reading.get('setting', 'default') == setting]
    return bool(launched) and all(reading.get('verdict') == 'passed' and reading.get('ran_matches') is True
                                  for reading in launched)


def _live_whole(version: dict) -> bool:
    """The version's live part ran whole on the bound bundle: not held, both turns typed and ended, one tool turn
    matched in a record that was read."""
    live = version.get('live') or {}
    plain, tool = live.get('plain') or {}, live.get('tool') or {}
    return (not live.get('held') and live.get('ran_matches') is True and live.get('record') is not None
            and plain.get('typed') is True and plain.get('ended') is True and tool.get('typed') is True
            and live.get('tool_turns_matched') == 1)


def turn_evidence(result, extra):
    """Side keys refer to the bound version and digest in the same folder's standard result."""
    evidence = {}
    for side in ('candidate', 'baseline'):
        if side not in extra:
            continue
        facts = extra[side]
        version = result.versions[side]
        identity, live = version.get('identity', {}), version.get('live', {})
        bound = (result.program == PROGRAM and identity.get('program') == PROGRAM
                 and bool(identity.get('version')) and bool(identity.get('manifest_digest'))
                 and facts.get('version_matches') is True and live.get('ran_matches') is True
                 and live.get('ran') == [identity.get('manifest_digest')])
        teardown = live.get('teardown') or {}
        complete = (bound and facts.get('coverage') == 'complete' and not facts.get('failed')
                    and facts.get('links_known') is True
                    and result.live and not result.held and _live_whole(version)
                    and result.fence.get('unchanged') is True and teardown.get('exit') == 0
                    and not teardown.get('not_tested') and not rehearsal.live_cleanup_unresolved(live))
        evidence[side] = dict(bound=bound, complete=complete, facts=facts)
    return evidence


def incomplete(versions: dict) -> dict:
    """Each observation whose evidence is not whole on both versions, with why: it is then 'unknown', never 'shared'
    from placeholders or from the samples that happened to pass."""
    found = {}
    for side, version in versions.items():
        if not _starts_whole(version, 'default'):
            for name in STARTUP_OBSERVED:
                found.setdefault(name, f'the {side} starts did not all pass on the bound bundle')
        for setting in SETTINGS[1:]:
            if setting.prerequisite is None and not _starts_whole(version, setting.name):
                found.setdefault(f'setting:{setting.name}', f'the {side} starts did not all pass on the bound bundle')
        if not _live_whole(version):
            for name in LIVE_OBSERVED:
                found.setdefault(name, f'the {side} live part did not run whole on the bound bundle')
    return found


# -- the pool, before and after --------------------------------------------------------------------------------------

def pool_sign_in(ship) -> str:
    """The Codex pool's sign-in as the ship reads it for recovery: valid, renewable, expired or unknown."""
    from .. import credential
    from ..check import check_pool
    from ..ship import program_adapter
    from .codex import CodexHarness
    pool, _ = check_pool(ship, program_adapter(ship, CodexHarness()))
    if pool is None:
        return 'no-pool'
    source = credential.pool_file(pool)
    if source is None:
        return 'no-credential'
    return credential.sign_in_status(pool, source, datetime.now(UTC))


def alarm_signed_out(ship, reading: str) -> None:
    """The pool reads signed out after a rehearsal: the ship's systems seats are told at once. Nothing signs in."""
    from .. import post
    store = post.Store(ship.runtime)
    for name in [spec.name for spec in ship.seats.values() if spec.role in ('systems', 'desk')]:
        store.new('order', post.SHIP, name,
                  f'The Codex pool reads {reading} after a release rehearsal. Nothing signed in again; '
                  'it needs a human sign-in.', subject='Codex pool signed out after a release rehearsal')


# -- the daily entry's readers (release_daily_rehearsal; disabled: nothing calls them yet) -----------------------------

ROUTE_NAME = 'ordinary'  # the one chain route Codex's counted test and ordinary check continue on


def chain_route():
    """Codex's real ordinary chain route: its fixed cases, every one required, under their contract, counted and
    ordinary. The daily rehearsal claims on it, so the counted entry continues the same record and identity."""
    from .. import release_chain as chain
    from . import codex_cases
    return chain.Route(PROGRAM, ROUTE_NAME, codex_cases.CASES, frozenset(codex_cases.CASES), codex_cases.contract(),
                       True, ordinary=True)


def case_contract() -> str:
    from . import codex_cases
    return codex_cases.contract()


VERIFIED = ('staged', 'duplicate', 'unchanged')  # the batch's results that verified its candidate this day


@dataclass(frozen=True)
class Daily:
    """What the day's verified look left, read only: its candidate and staged identity, the declared baseline and the
    look's own clock, as the caller gave it."""
    candidate: object
    baseline: object
    staged: object
    look: object


@dataclass(frozen=True)
class Waiting:
    """No daily rehearsal can start from the batch's state, and why, in a fixed word: 'attempting' while the batch
    still works on its day, and nothing is read or started."""
    reason: str


def daily_inputs(ship, look) -> Daily | Waiting:
    """The candidate this day's look verified, verified whole again, beside the declared pin, at LOOK: the caller's
    own aware time of that verified look. A retained row from an earlier day, a held, deferred, at-active or
    publisher-rollback state, a row of another version, or a look that is absent or not of the verified day, is no
    daily input: nothing is guessed, and the window is never taken for the look."""
    from .. import release_chain as chain, release_discovery as discovery
    from .codex_release import Held, _directory, _read_state, _state_folder, staged
    try:
        with _directory(ship.runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder)
    except FileNotFoundError:
        return Waiting('no-look')
    except Held:
        return Waiting('unreadable')
    if state.result == 'attempting':
        return Waiting('attempting')
    row, day = state.candidate, discovery.used_day(state.used_date)
    if (state.result not in VERIFIED or state.error is not None or day is None or not isinstance(row, dict)
            or state.version is None or row.get('version') != state.version):
        return Waiting('not-verified')
    if not isinstance(look, datetime) or look.tzinfo is None:
        return Waiting('no-look-time')
    if look.astimezone(UTC).date() != day or look < discovery.window(day):
        return Waiting('look-not-of-day')
    pin = getattr(ship, 'program_pins', {}).get(PROGRAM)
    found = RELEASE_DIRECTORY.fullmatch(pin.bundle.name) if pin is not None and pin.bundle is not None else None
    if found is None:
        return Waiting('no-baseline')
    try:
        staged(ship.runtime, row)  # the bundle it names, verified whole now
        return Daily(candidate=chain.Artifact(row['version'], row['bundle_digest']),
                     baseline=chain.Artifact(found[1], pin.sha256),
                     staged=chain.Staged(row['target'], row['path'], row['release_identity']),
                     look=chain.Look(look))
    except (Held, chain.Refused, KeyError):
        return Waiting('not-staged')
