"""The Seat: one running harness in one tmux pane under one role, and its lifecycle.

Up, down, restart and fresh are one relaunch path with one difference, whether the program
resumes its record. A seat's identity is its pane id, its process id and its record; the
persona and the window name are display (law: identity).
"""

from __future__ import annotations

import copy
import errno
import fcntl
import hashlib
import io
import json
import weakref
import os
import re
import secrets
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, ExitStack, nullcontext, suppress
from contextvars import ContextVar
from typing import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from . import providers, durable, harness as harnesses, input_receipt, pending, post, provenance, record_owner, ship as shipmod, standing
from . import carriage as carriagemod
from . import resting_failover
from . import key_launch, keyfile, version_reading
from .harness.base import Harness, Join, Launch, _version_in_runtime
from .harness.capabilities import validate_selection
from .pricing import binding as price_binding, save_price
from . import launch_records, pool_plan, trusted_cache, trusted_files
from .harness import resume_target
from .ship import Pool, SeatSpec, Ship, ShipError
from .tmux import Pane, Tmux, TmuxError, check_private_folder


CREW_DEFAULT_SIZE = "120x30"  # Headroom for 800-character literal drafts with up to two newlines.
PROCESS_END_SECONDS = 10.0  # how long down watches a closed pane's program end before it leaves the rest to the tick
# A check program still wrote 43.436 s after its pane closed. Round that lower bound up to the next 10 s.
CHECK_END_SECONDS = 50.0
RELAUNCH_END_SECONDS = 60.0  # a relaunch (restart, fresh, a pool move) watches a program end this long in all
RETIRING = trusted_files.RETIRING
TEMPORARY = 'temporary.json'  # in a temporary seat's trusted folder: its raising, for qd down if it is left behind
REFUSED_RELAUNCH = trusted_files.REFUSED_RELAUNCH  # a relaunch refused while the old program was ending, until up succeeds
ROUTE_RESUME_HELD = 'route-resume-held'  # in the seat's trusted folder until a launch succeeds
LOCAL_ENDPOINT_HELD = 'local-endpoint-held.json'  # a whole-ship startup left this seat waiting for its pool


def process_start(pid: int) -> str | None:
    """A process of this user's, by its start time; any other process, or none, is None."""
    from .servicectl import process_start as start
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return None  # never another user's process, a kernel thread among them, taken for a seat's program
    except (OSError, ValueError):
        return None
    return start(pid)


def process_alive(pid: int, start: str | None) -> bool:
    """The process recorded at launch is still running: the same pid with the same start time."""
    return start is not None and process_start(pid) == start


def wait_for_end(pid: int, start: str | None, seconds: float) -> bool:
    """Observe, never signal: True once that process has ended within ``seconds``."""
    deadline = time.monotonic() + seconds
    while process_alive(pid, start):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


class TransitionBusy(ShipError):
    """A relaunch found the seat's post admission held for its whole bounded wait: nothing of the seat was ended."""


class FreshPreflight(ShipError):
    """A fresh start's knowable refusal, proved before the old session ends. The launch stays up."""


BUSY_WORDS = '{seat}: its post is busy for the moment, so nothing was ended; its program and window are as they were'
# An automatic act (a move, a return, a fresh start) held by a busy post: nothing was ended, nothing set it aside, and
# the next pass weighs it again from the start.
BUSY_HELD = 'its post is busy for the moment, so nothing was ended; the next pass tries again if the {due} is still due'


def direct_busy(error: TransitionBusy) -> str:
    """The whole line for a person's command that ended on a busy post (and only that): the route's sentence, then
    that the command's earlier steps may stand. Never an automatic hold's, a waiting request's or a log line's."""
    text = f'{error}. Earlier steps of this command may already have taken effect.'
    retired = getattr(error, 'retired', None)
    return text + (f' Retired pending relaunch request(s): {", ".join(retired)}.' if retired else '')


class BusyHeld(TransitionBusy):
    """An automatic act a busy post held, whose words are the whole hold (``{act} held: BUSY_HELD``)."""

    reason = BUSY_HELD

    def __init__(self, act: str, due: str):
        super().__init__(f'{act} held: ' + self.reason.format(due=due))


class DeskBusy(BusyHeld):
    """The required before notice cannot be admitted on this pass. No use has begun."""

    reason = "the desk's post is busy"

    def __init__(self, start, until):
        super().__init__('fresh start', 'fresh start')
        self.start, self.until = start, until


class _Releasable:
    """A context entered once and left once: early, by release(), or at its scope's end."""

    def __init__(self, context):
        self.context, self.held = context, False

    def __enter__(self):
        value = self.context.__enter__()
        self.held = True
        return self

    def release(self):
        if self.held:
            self.held = False
            self.context.__exit__(None, None, None)

    def __exit__(self, *exc):
        if self.held:
            self.held = False
            return self.context.__exit__(*exc)
        return False


def _transitional(method):
    """A relaunch method: it opens this seat's transition, or joins the one already open."""
    import functools

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._transition():
            return method(self, *args, **kwargs)
    return wrapper


class _MoveChanged(Exception):
    """A guarded pool move lost its proof before retirement."""


class StrictResumeHeld(ShipError):
    """A strict restart (Seat.strict_resume) that would not continue the conversation on its program and pin."""

    def __init__(self, dimension: str, reason: str):
        super().__init__(reason)
        self.dimension = dimension


class NoticeResumeHeld(ShipError):
    """A restart after a completed notice (Seat.notice_resume) that would not continue the bound conversation on the
    bound launch's own program and pool, exactly: it ends nothing and starts nothing."""

    def __init__(self, dimension: str, reason: str):
        super().__init__(reason)
        self.dimension = dimension


@dataclass(frozen=True)
class NoticeBinding:
    """What another caller's restart after a completed notice is bound to, read positively before its proof and
    again after it and under the act's claim (Seat.notice_binding): the launch by its time, pane and process, the
    joined record, and the conversation a resume would continue (its resume target, None only while unread)."""

    launch_at: str
    pane: str
    pid: int
    record: Path
    target: resume_target.Target | None = None


@dataclass(frozen=True)
class Launched:
    """What ``qd up`` wrote the moment a seat's program started."""

    pane: str
    pid: int
    at: str
    pool: str
    resume: str | None
    argv: list[str]
    version: str | None
    harness: str | None = None
    records_before: list[str] = field(default_factory=list)
    price: dict | None = None
    recovery: dict | None = None
    notice: str | None = None
    answered: list[dict] | None = None  # the account holder's questions the framework answered in this launch
    start: str | None = None  # the program process's start time, read from /proc at launch: its identity with pid
    pool_selected: str | None = None  # the key pool explicitly selected for this live launch
    provider_route: dict[str, str] | None = None
    route_unproved: bool = False  # the side evidence does not establish a route or a legacy shape
    # The fixed-size reference to the beginning of the seat's record-reader journal that names records_before
    # (launch_records). Saved in its place where the launch proved it; records_before is then read from it.
    records_prefix: dict | None = None
    program_evidence: dict | None = None  # selected executable and the joined prefix before resume
    release_artifact: dict[str, str] | None = None
    handoff_prefix: dict | str | None = None  # optional resume boundary in the launch-route companion only

    def write(self, path: Path, *, at_gate=False) -> None:
        data = asdict(self)
        price = data.pop("price")
        if data['records_prefix'] is None:
            data.pop('records_prefix')  # the inline list, as every launch before the reference saved it
        else:
            data.pop('records_before')  # the reference alone names them, at a fixed size
        if data['recovery'] is None:
            data.pop('recovery')  # unchanged launch shape for programs without this optional proof
        if data['notice'] is None:
            data.pop('notice')
        if data['answered'] is None:
            data.pop('answered')  # unchanged launch shape until a question is answered
        if data['pool_selected'] is None:
            data.pop('pool_selected')
        if data['program_evidence'] is None:
            data.pop('program_evidence')
        if data['start'] is None:
            data.pop('start')  # unchanged launch shape where the start was not read
        data.pop('release_artifact')  # the optional launch-side evidence leaves launch.json compatible
        data.pop('handoff_prefix')
        data.pop('provider_route')
        data.pop('route_unproved')
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # the seat's trusted folder (trusted_files)
        # A proved companion is published once. An answer or opening notice rewrites the launch and
        # price only. Never recreate a lost prefix from an old in-memory launch or move it to another.
        if self.provider_route is not None:
            provenance.save_launch_route(path.parent, self, at_gate=at_gate)
        durable.replace_file(path, json.dumps(data, indent=2) + "\n")
        if self.provider_route is not None or self.route_unproved:
            side = {'binding': price_binding(path), 'price': price, 'route_evidence': True}
            durable.replace_file(path.with_name(trusted_files.PRICE), json.dumps(side) + "\n")
        else:
            save_price(path, price)

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.at)


def qd_bin() -> Path:
    """The folder holding the ``qd`` the seats will run: beside this interpreter, else on the PATH."""
    beside = Path(sys.executable).parent
    if (beside / "qd").exists():
        return beside
    found = shutil.which("qd")
    return Path(found).parent if found else beside


def binding_reader(seat, name: str, adapter: Harness) -> Harness:
    """The adapter reading this seat's records under the admitted release its launches prove (admission_keys); every
    other adapter, and a seat with no admitted pin, reads as ever."""
    from .harness import admission_keys
    owner = weakref.ref(seat)

    def binder(record):
        found = owner()
        return admission_keys.bind(found, record) if found is not None else admission_keys.unbound()
    return admission_keys.reading_adapter(name, adapter, binder)


def program_path() -> str:
    """Find programs on the caller's PATH without adding the framework's interpreter."""
    framework_bin = Path(sys.prefix) / 'bin' if sys.prefix != sys.base_prefix else None
    return os.pathsep.join(entry for entry in os.environ.get('PATH', '').split(os.pathsep)
                           if not framework_bin or Path(entry).resolve() != framework_bin.resolve())


def _program_path_layout(ship: Ship, bin_dir: Path | None) -> tuple[Path, Path, str]:
    source = bin_dir or qd_bin()
    # No import here: during an upgrade this runs while another copy's modules may be the ones on disk.
    elsewhere = next((folder for folder in (source.resolve(), *source.resolve().parents)
                      if folder.name == 'runtime' and (folder.parent / 'ship.toml').is_file()), None)
    own = ship.runtime / 'venv' / 'bin'
    if (elsewhere is not None and elsewhere.resolve() != ship.runtime.resolve()
            and (own / 'qd').is_file() and os.access(own / 'qd', os.X_OK)):
        source = own  # raised from another ship's shell: this ship's seats run this ship's own installed qd
    commands = ship.runtime / 'bin'
    excluded = {commands.resolve(), (ship.runtime / 'venv/bin').resolve()}
    if (source.parent / 'pyvenv.cfg').is_file():
        excluded.add(source.resolve())
    entries = [entry for entry in program_path().split(os.pathsep) if Path(entry).resolve() not in excluded]
    return source, commands, os.pathsep.join([str(commands), *entries])


def seat_program_path(ship: Ship, harness) -> str:
    """The native program's PATH, available to the version probe before launch files exist."""
    _, _, path = _program_path_layout(ship, None)
    pin = getattr(harness, 'program_pin', None)
    if pin is None or pin.bundle is None:
        return path
    commands, _, external = path.partition(os.pathsep)
    return os.pathsep.join((commands, pin.with_companions(external)))


def prepare_program_path(ship: Ship, *, bin_dir: Path | None = None, synthetic: bool = False) -> str:
    """Publish only the framework commands in a ship-owned PATH folder, before launching."""
    source, commands, path = _program_path_layout(ship, bin_dir)
    commands.mkdir(parents=True, exist_ok=True)
    names = ['qd', *(['qd-fakeharness'] if synthetic else [])]
    for name in names:
        target = (source / name).resolve()
        if not target.is_file() or not os.access(target, os.X_OK):
            if name != 'qd':
                continue  # the synthetic adapter can also launch through its interpreter
            raise ShipError('qd is not executable; install the framework before launching a seat')
        link = commands / name
        if link.is_symlink() and link.resolve() == target:
            continue
        temporary = commands / f'.{name}-{secrets.token_hex(8)}'
        try:
            temporary.symlink_to(target)
            os.replace(temporary, link)
        finally:
            temporary.unlink(missing_ok=True)
    return path


def launch_words(path: str, argv: list[str], *, socket: str | None, tmux_tmpdir: Path,
                 markers: tuple[str, ...] | list[str] = (), qd_command: Path | None = None) -> list[str]:
    """The words launch.sh hands to exec: the seat's program, cut off from the tmux server it runs in.

    tmux gives every pane TMUX and TMUX_PANE, and a bare tmux command takes its server from TMUX: a
    seat's shell that ran ``tmux kill-server`` would stop the whole ship. So both go; TMUX_TMPDIR names
    a fresh private folder of this launch's own, where a bare tmux finds no server but one it starts
    itself; QD_TMUX_SOCKET names the ship's server for qd alone. The ``markers`` are the session marks
    another program left in the server's environment, removed by name; the refused names
    (jail_environment.REFUSED) are removed always.
    """
    from .jail_environment import REFUSED

    reach = ["QD_TMUX_SOCKET=" + socket] if socket else ["-u", "QD_TMUX_SOCKET"]
    # The refused names go too, whatever the server or the session holds (jail_environment.REFUSED).
    unset = [word for name in (*markers, *(name for name in REFUSED if name not in markers)) for word in ("-u", name)]
    # Add this after launch.sh's sh: a shell may discard imported function variables. Child Bash
    # shells import it before reading their rc files, so a later PATH prepend cannot shadow qd.
    function = ([f'BASH_FUNC_qd%%=() {{ {shlex.quote(str(qd_command))} "$@"; }}']
                if qd_command is not None else [])
    return ["env", "-u", "TMUX", "-u", "TMUX_PANE", *unset, *reach, f"TMUX_TMPDIR={tmux_tmpdir}", f"PATH={path}",
            *function, *argv]


def refuse_secret_names(seat: str, env: dict[str, str], pool) -> None:
    """An unjailed seat's program receives no variable whose name looks secret, by the jail's rule (jail_environment):
    a refusal before anything opens. A pool's key is not among them: it travels by the launcher (key_launch)."""
    from . import jail_environment

    # A refused name is dropped at the window, never judged here: naming it does not stop the launch.
    secret = sorted(name for name in env if jail_environment.looks_secret(name) and not jail_environment.refused(name))
    if secret:
        raise ShipError(f"{seat}: its program's environment names {', '.join(secret)}, which looks secret; no "
                        "secret-named variable reaches a seat by its launch, so nothing was started")


def gate_command(words: list[str], *, jailed: bool, environ=None, executable=None) -> bytes:
    """The start gate's command file. A jailed seat's is its words alone, as ever. An unjailed seat's adds this
    launcher's proxy settings (jail_environment.proxy_snapshot), present ones set and absent ones removed, which the
    gate applies to its own environment just before the exec: they never pass through tmux, the launch script, a
    command line or the launch record, and the file goes at 'go', at 'cancel' and at the settling of a start cut short."""
    if jailed and executable is None:
        return json.dumps(words).encode()
    from .jail_environment import proxy_snapshot
    command = {'words': words}
    if not jailed:
        command['environment'] = proxy_snapshot(os.environ if environ is None else environ)
    if executable is not None:
        command['executable'] = executable
    return json.dumps(command).encode()


def launch_script(seat: str, words: list[str]) -> str:
    """The seat's command as a script for tmux to run: tmux refuses a window command over 16 KiB, and a
    brief or a first message can be longer. The PATH travels inside it, since the login shell resets the
    one tmux passes."""
    return (f"#!/bin/sh\n# {seat}: the command qd up ran, kept in a file because tmux's command line is short\n"
            f"exec {shlex.join(words)}\n")


SEAT_HOLDS = "seat-holds.json"  # runtime/seat-holds.json: the service's steps held for one seat alone, for the line


_DIGESTS: dict = {}
_DECIDED: dict = {}  # a seat's attempts folder -> its last answer, kept by the stamps of the files it read
_IN_HAND: set = set()  # the attempts this process is starting now: its own readers may read them before 'go'
_LAUNCH_READINGS = 3  # launched(): readings of a launch whose check moved under it, at most, in all


def _launch_digest(trusted: Path) -> str | None:
    """The launch record's digest, computed again only when its file's stamp changes (launched() is read often)."""
    from . import start_attempt
    path = Path(trusted) / trusted_files.LAUNCH
    try:
        stamp = trusted_cache.stamp(path)
    except OSError:
        stamp = None
    if stamp is None:
        _DIGESTS.pop(str(path), None)
        return start_attempt.launch_digest(trusted)
    kept = _DIGESTS.get(str(path))
    if kept is not None and kept[0] == stamp:
        return kept[1]
    found = start_attempt.launch_digest(trusted)
    _DIGESTS[str(path)] = (stamp, found)
    return found


class LaunchUnreadable(ShipError, ValueError):
    """A launch record that is not one qd wrote. The service holds that seat alone; no reader acts on it.

    ``malformed``: the file is not JSON at all, which readers that name evidence say as such.
    ``undecided``: G1, the id of the seat's newest start, recorded but not yet given its go; a reader measures the
    gate's wait from that attempt's own trusted files (start_attempt.undecided_wait), never from these words."""

    malformed = False
    undecided: str | None = None


# The fields qd writes in launch.json, and the types each may hold. The record sits in the seat's folder, which the
# seat's jail can write, so it is read as a claim: an unknown key, a missing one or a wrong type is refused whole.
_LAUNCH_FIELDS = {
    'pane': (str,), 'pid': (int,), 'at': (str,), 'pool': (str,), 'resume': (str, type(None)), 'argv': (list,),
    'version': (str, type(None)), 'harness': (str, type(None)), 'records_before': (list,),
    'recovery': (dict, type(None)), 'notice': (str, type(None)), 'answered': (list, type(None)),
    'start': (str, type(None)), 'pool_selected': (str,), 'records_prefix': (dict,), 'program_evidence': (dict,),
}
_LAUNCH_REQUIRED = ('pane', 'pid', 'at', 'pool', 'resume', 'argv', 'version')


IN_HAND_LAUNCH_DETAIL = 'typed whole at launch, the order in hand'
_LAUNCHES = trusted_cache.Kept()  # launch.json path -> its Launched, by its stamp and its price file's
_LOOKUPS = trusted_cache.Kept()  # a seat's trusted folder -> its last read-only record reader answer


def _binding(info: os.stat_result, raw: bytes) -> list:
    """pricing.binding's exact form (inode, size, mtime_ns, ctime_ns and the sha256 of the bytes), taken from one read
    of the file and its stat. pricing.py is in reader stamps and stays as it is; a test pins the two forms equal."""
    return [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, hashlib.sha256(raw).hexdigest()]


def _launch_companion(price_path: Path, info: os.stat_result, raw: bytes) -> dict | None:
    """Read the launch-price companion under the exact binding of the bytes already read."""
    binding = _binding(info, raw)
    try:
        extra = json.loads(price_path.read_text())
        return extra if extra['binding'] == binding and 'price' in extra else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _saved_price(price_path: Path, info: os.stat_result, raw: bytes) -> dict | None:
    return (_launch_companion(price_path, info, raw) or {}).get('price')


# Compatibility first: every launch keeps writing the inline list until a revision that reads the reference
# (launch_records) is the supported rollback target of every ship this code runs, the copy `qd sync --back` selects.
# Turning this on is a change of its own, reviewed with that proof; until then no launch saves a reference, so every
# copy a rollback or a recovery can select reads every launch this code writes. It lives here, outside every reader
# set (harness/reader_stamp.py), so turning it on moves no reader stamp.
WRITE_RECORDS_REFERENCE = False


def _records_reference(trusted: Path, prior) -> dict | None:
    """The fixed-size reference that names ``prior`` in a launch, proved under the record-reader journal's own lock
    (record_owner.register's): the journal's whole present bytes name exactly ``prior``. None while the writer is off
    (WRITE_RECORDS_REFERENCE), where they do not, the lock is busy or the journal cannot be read: the launch then keeps
    its inline list."""
    if not WRITE_RECORDS_REFERENCE:
        return None
    from . import ship_locks
    registry = record_owner.registry(trusted)
    try:
        with ship_locks.held(ship_locks.for_seat_file(trusted, registry.name), f"{trusted.name}: record registry"):
            return launch_records.reference(launch_records.journal(trusted), prior)
    except (ship_locks.Busy, ShipError, OSError):
        return None


def parse_launch(text: str, name: str) -> dict:
    """The launch record's fields, checked whole; LaunchUnreadable says why not."""
    def refuse(why: str):
        return LaunchUnreadable(f"{name}: launch record refused ({why}); this seat is held, no other")
    try:
        data = json.loads(text)
    except ValueError:
        error = refuse('not JSON')
        error.malformed = True
        raise error from None
    if not isinstance(data, dict):
        raise refuse('not an object')
    if unknown := sorted(set(data) - set(_LAUNCH_FIELDS)):
        raise refuse(f"unknown field {unknown[0]!r}")
    if missing := [key for key in _LAUNCH_REQUIRED if key not in data]:
        raise refuse(f"missing field {missing[0]!r}")
    for key, value in data.items():
        if not isinstance(value, _LAUNCH_FIELDS[key]) or isinstance(value, bool):
            raise refuse(f"field {key!r} of the wrong type")
    if 'pool_selected' in data and data['pool_selected'] != data['pool']:
        raise refuse('explicit pool selection disagrees with the launch pool')
    if launch_records.FIELD in data and (launch_records.INLINE in data
                                         or not launch_records.valid_reference(data[launch_records.FIELD])):
        raise refuse('its earlier records named ambiguously or malformed')
    if data['pid'] <= 0 or not all(isinstance(item, str) for item in [*data['argv'], *data.get('records_before', [])]):
        raise refuse('a field out of its range')
    try:
        datetime.fromisoformat(data['at'])
    except ValueError:
        raise refuse("field 'at' is not a time") from None
    return data


def declared_pools(seat) -> tuple[str, ...] | None:
    """The pools the ship file authorizes for this seat.

    Every Seat carries its declaration. None only for an object that carries none (a test's stand-in), which the
    service never builds: there the launch's pool is not judged.
    """
    spec = getattr(seat, 'spec', None)
    pools = getattr(spec, 'pools', None)
    return tuple(pools) if pools is not None else None


def jailed_seat(seat) -> bool:
    """Whether the ship jails this seat: then its own folder, launch record included, is its jail's to write."""
    spec, ship = getattr(seat, 'spec', None), getattr(seat, 'ship', None)
    if spec is None or ship is None or not hasattr(ship, 'jailed'):
        return False
    try:
        if (old := getattr(seat, 'withdrawn_pool', None)) is not None:
            pool = ship.pools.get(old)
            # The observed name cannot turn off accounting restrictions for a potentially jailed launch.
            return (pool is None or pool.kind == 'endpoint'
                    or any(ship.jailed(spec, ship.pool(name)) for name in spec.pools))
        return ship.jailed(spec, seat.pool)
    except (ShipError, AttributeError, KeyError):
        return True  # a seat whose jail cannot be read is judged as jailed


def launch_pool_refusal(seat, launched, *, every_seat: bool = False) -> str | None:
    """Why a launch record's pool is refused: it names a pool not declared for the seat. None when it is declared.

    For accounting, walls and the line this is judged for jailed seats alone: the threat is a jail writing its own
    folder, and an unjailed seat already holds the operator's power, so its launch is charged to the pool it names
    (a harness or pool switch still charges a running launch's turns to its old pool). Credentials judge every
    seat (``every_seat``).
    """
    if not every_seat and not jailed_seat(seat):
        return None
    declared = declared_pools(seat)
    if launched is not None and declared is not None and launched.pool not in declared:
        return (f"{seat.name}: launch record names pool {launched.pool!r}, not one declared for it; "
                + ("refused for credentials, accounting and walls" if jailed_seat(seat) else "refused for credentials"))
    return None


def declared_launch_pool(seat, launched, default):
    """The launch's pool where the ship file declares it for the seat, else ``default``: what accounting, walls and
    usage may charge or read."""
    return launched.pool if launched is not None and launch_pool_refusal(seat, launched) is None else default


class SelectionError(ShipError):
    """One seat's saved selection cannot establish its current program and pool. ``undecided``: as LaunchUnreadable's,
    when the selection could not be read because the seat's newest start is not yet decided (G1)."""

    undecided: str | None = None

    def __init__(self, seat: str, reason: str):
        self.seat = seat
        super().__init__(reason)


def start_waits(runtime: Path, name: str, error: BaseException) -> bool:
    """Whether ``error`` is G1 for the seat's newest start, and that is a wait, not a hold: the gate's own bound for
    its decision still runs (start_attempt.undecided_wait), or the attempt has its decision since it was read
    (start_attempt.decided_since), so it is read again. Proved from the attempt's trusted files, never from the
    refusal's words. Every other refusal, an unproved start and one undecided past the bound stay as they are."""
    from . import start_attempt
    attempt = error.undecided if isinstance(error, (LaunchUnreadable, SelectionError)) else None
    if attempt is None:
        return False
    trusted = trusted_files.folder(runtime, name)
    return (start_attempt.undecided_wait(trusted, name, attempt) is not None
            or start_attempt.decided_since(trusted, attempt))


class SelectionChanging(SelectionError):
    """The launch changed while the selection was being read."""


@dataclass(frozen=True)
class UnresolvedSeat:
    ship: Ship
    spec: SeatSpec
    tmux: Tmux
    error: SelectionError

    @property
    def name(self) -> str:
        return self.spec.name


EXPLICIT = trusted_files.EXPLICIT  # beside ``pool``: a person chose that pool for the next launch, which takes it


class ProgramObservationChanged(ShipError):
    """A check or pin could not use its earlier executable observation."""


def _died_at_once(seat, pane, pane_id: str, program: str):
    """The refusal of a program that exited as soon as it started (Seat._survives): its pane stays for a look."""
    exit_detail = ("exited at once; exit status not yet known" if pane.exit_status is None
                   else f"exited {pane.exit_status} at once")
    if getattr(getattr(seat, 'pool', None), 'paid_by_key', False):  # a failing program may print part of its key
        raise ShipError(f"{seat.name}: {program} {exit_detail}; its pane stays for a look, and "
                        f"qd up {seat.name} tries again. What it printed is not quoted on a key pool; "
                        f"qd doctor reads the key")
    shown = " ".join(seat.tmux.capture(pane_id, history=20).split())[-240:]  # its last words scroll above the death notice
    raise ShipError(f"{seat.name}: {program} {exit_detail}; its pane stays for a look, and "
                    f"qd up {seat.name} tries again. It printed: {shown}")


_LIVE = object()  # carriage loads the live journal and hold unless a projection is passed
# The service's own warm post readers, lent to one automatic fresh start of one seat (warm_post_readers): the
# runtime, the seat's name, and its Store and Attempts. Only that seat's carriage on that runtime reads through them,
# after its independent claim; every other reader, and every caller without the pair, reads cold as before.
_WARM_POST: ContextVar[tuple | None] = ContextVar('quarterdeck_seat_warm_post', default=None)


@contextmanager
def warm_post_readers(seat, store, attempts):
    """Lend the service's Store and Attempts to SEAT's carriage for this one fresh start, and take them back in
    finally, whatever ends it. Each access keeps the readers' own checks (their stamps, listings and inventory): no
    view is shared, nothing is cached beyond what they already keep. A caller missing either reader lends none, and
    masks any pair lent around it for the extent of its own scope."""
    lent = (None if store is None or attempts is None
            else (Path(seat.ship.runtime).absolute(), seat.name, store, attempts))
    token = _WARM_POST.set(lent)
    try:
        yield
    finally:
        _WARM_POST.reset(token)


def _post_readers(seat, cold=None):
    """The Store and Attempts SEAT's carriage reads through: the service's warm pair where it lent them to this very
    seat on this very runtime (warm_post_readers), each access keeping their own checks; else cold ones, as before, the
    Store being COLD (the claim's own, independent of any lent pair) where the caller has one. It reads only the
    seat's ship and name, so any seat-shaped caller of Seat.carriage takes it."""
    lent = _WARM_POST.get()
    runtime = Path(seat.ship.runtime).absolute()
    if lent is not None and lent[0] == runtime and lent[1] == seat.name:
        store, attempts = lent[2], lent[3]
        if (isinstance(store, post.Store) and isinstance(attempts, post.Attempts)
                and Path(store.dir).absolute() == runtime / 'post' / 'store'
                and Path(attempts.dir).absolute() == runtime / 'post' / 'attempts'):
            return store, attempts
    return (cold if cold is not None else post.Store(seat.ship.runtime)), post.Attempts(seat.ship.runtime)


class Seat:
    _withdrawn_launch: Launched | None = None
    _check_teardown = False
    _check_opening_readiness = None  # set only by the temporary check that observes this launch
    # The release check's restart guard: called with a launch's final opening before its window opens (None: no guard).
    opening_guard = None
    # (resume id, opening) of this seat's last launch as it was finally planned, file fallback included; None until
    # a launch reaches its plan. Only what the adapter was handed, never read back from the saved argv.
    planned_launch: tuple[str | None, str | None] | None = None
    _staged_handoff = False
    missing_handoff = None  # a staged start's words for the handoff it could not carry (fresh_handoff._start)

    def __init__(self, ship: Ship, spec: SeatSpec, tmux: Tmux, *, launching: bool = False):
        self.ship, self.spec, self.tmux = ship, spec, tmux
        self._declaration = replace(spec, human_session=self.session.human)
        self.defer_opening = False  # service-owned seats advance the opening on later passes
        self.folder = ship.runtime / "seats" / spec.name  # its own: its jail may write all of it
        self.trusted = trusted_files.folder(ship.runtime, spec.name)  # what the service writes and trusts: no jail sees it
        if self.folder.is_dir():  # a seat that exists has both; reading a ship that has none makes nothing
            try:
                trusted_files.make(ship.runtime, spec.name)  # private; inside a jail, in that jail's own empty tmpfs
            except OSError:
                pass  # a runtime that cannot be written: nothing is written there either
        self.home = self.folder / "home"
        self._check_program: version_reading.Observation | None = None
        self._startup_input_bytes: int | None = None
        self._check_opening: str | None = None  # only temporary_seat's task-only check lifetime sets this
        try:
            self.spec = self._read_selection(launching)
            from .program_rollout import Held
            try:
                self.harness = self._adapter_for(self.spec)
            except Held:
                # Keep the record reader available without selecting a pin. A reused seat still needs
                # its program's launch environment if the hold later clears to PATH.
                from .harness.capabilities import path_program
                self.harness = path_program(harnesses.get(self.spec.harness))
        except SelectionError:
            raise
        except (ShipError, OSError, ValueError, TypeError) as error:
            reason = str(error).removeprefix(f'{spec.name}: ')
            held = SelectionError(spec.name, f"{spec.name}: selection unknown: {reason}")
            held.undecided = error.undecided if isinstance(error, LaunchUnreadable) else None  # its attempt, if G1
            raise held from error

    def _read_selection(self, launching: bool) -> SeatSpec:
        # A move removes the old launch before saving the new selection. A disagreement only holds if the
        # same launch was seen on both sides of the pool read. If the launch changed, try one fresh pair.
        for _ in range(2):
            try:
                launched = self.launched() if self.spec.pool_choices or self.tmux is not None else None
            except LaunchUnreadable:
                if self.spec.pool_choices:
                    raise
                launched = None  # a plain selection can still be read; launch readers report the error
            self._launching = launching and launched is None  # only a down seat may replace an undeclared choice
            saved = self._selection_name()
            if (launched is not None and launched.pool not in self.spec.pools
                    and (self.tmux is None or self._launch_is_live(launched))):
                if saved is None or saved == launched.pool:
                    reader = record_owner.launch_reader(launched)
                    if reader is None:
                        raise ShipError(f"{self.name}: the saved launch on {launched.pool!r} has no known program")
                    self._withdrawn_launch = launched
                    return replace(self._declaration, harness=reader, model=None, effort=None,
                                   model_mode=None, effort_mode=None, settings={})
                disagreement = 'saved launch and selected pool disagree'
            else:
                pool = self._selected_pool(saved, launched)
                spec = self._declaration.for_pool(pool.name)
                if not (spec.pool_choices and launched is not None
                        and (launched.pool != pool.name or record_owner.launch_reader(launched) != spec.harness)):
                    return spec
                disagreement = 'saved launch and selected program disagree'
            if self.launched() == launched:
                raise ShipError(f"{self.name}: {disagreement}; restore its pool declaration/selection")
        raise SelectionChanging(self.name, f'{self.name}: selection unknown: launch changed during the pool read')

    @property
    def name(self) -> str:
        return self.spec.name

    def _adapter_for(self, spec: SeatSpec, *, pool: Pool | None = None) -> Harness:
        def fresh_route():
            if self.fresh_only_reason():
                return spec, pool if pool is not None else self.pool

        adapter = shipmod.program_adapter(self.ship, harnesses.get(spec.harness), seat=self.name, fresh_route=fresh_route)
        return binding_reader(self, spec.harness, adapter)

    @property
    def session(self) -> shipmod.Session:
        return self.ship.session_of(self.spec)

    @property
    def withdrawn_pool(self) -> str | None:
        return self._withdrawn_launch.pool if self._withdrawn_launch is not None else None

    @property
    def declaration(self) -> SeatSpec:
        """The spec used to select a destination, even when a retained launch uses another adapter."""
        return self._declaration if self.withdrawn_pool is not None else self.spec

    @property
    def pool_move_hold(self) -> str | None:
        if (old := self.withdrawn_pool) is not None:
            return f"{self.name}: automatic pool move held; launch pool {old!r} is no longer declared"
        return None

    def _launch_is_live(self, launch: Launched) -> bool:
        pane = self.tmux.pane(launch.pane)
        return pane is not None and pane.pid == launch.pid and not pane.dead

    # -- state files -------------------------------------------------------------------

    @property
    def pool(self) -> Pool:
        """The current selection, or the pool named by a retained launch whose choice was withdrawn."""
        return self.pool_for_launch(None)

    def pool_for_launch(self, launched: Launched | None) -> Pool:
        """Resolve the selection using the caller's launch snapshot when supplied."""
        if (old := self.withdrawn_pool) is not None:
            # If the ship removed the pool itself, only its name remains. There is no credential or destination.
            return self.ship.pools.get(old) or Pool(old, 'unknown')
        name = self._selection_name()
        if self.spec.pool_choices and name is None and launched is None:
            launched = self.launched()
        return self._selected_pool(name, launched)

    def _selected_pool(self, name: str | None, launched: Launched | None) -> Pool:
        if self.spec.pool_choices:
            if name is not None and name not in self.spec.pools and self._launching:
                return self.ship.pool(self.spec.pools[0])  # the ship file dropped it: the declared order chooses
            if name is not None and name not in self.spec.pools:
                raise ShipError(f"{self.name}: saved pool {name!r} has no declared choice; restore its declaration")
            if name is None:
                if launched is not None:
                    name = launched.pool
                    if name not in self.spec.pools:
                        raise ShipError(f"{self.name}: saved launch pool has no declared choice; restore its declaration")
                elif any((self.trusted / file).exists() for file in
                         (trusted_files.RECORD, trusted_files.READERS, trusted_files.LAUNCHES)):
                    raise ShipError(f"{self.name}: saved pool missing with retained record; restore the selected pool")
        return self.ship.pool(name if name in self.spec.pools else self.spec.pools[0])

    def move_to(self, pool: str, *, explicit: bool | None = False, departure=None) -> None:
        """Select ``pool``. ``explicit``: True records a person's choice for the next launch, False clears any, and
        None leaves it as it is, for a selection made before a launch that can still be refused."""
        self.declaration.for_pool(pool)
        self._save_pool(pool, explicit)
        if explicit:
            self.save_plan(pool, departure=departure)
        self._withdrawn_launch = None

    def save_plan(self, pool: str, *, departure=None) -> None:
        # A key's next-launch marker is separate from the saved subscription.
        saved = pool_plan.read(self).saved if self.ship.pool(pool).paid_by_key else pool
        prior = pool_plan.read(self)
        pending = pool_plan.departure(self, pool, departure) if departure else None
        pool_plan.Plan(saved, departure=prior.departure, pending_departure=pending).write(self)

    @contextmanager
    def _starting_on(self, pool):
        """Publish the destination for the briefing. Only the start decision saves a new preference."""
        from . import relaunch_intent
        selected = self.declaration.for_pool(pool)
        manual = relaunch_intent.explicit_pool(self, pool) is not None
        if manual:
            previous = self._selection_name()
            plan = pool_plan.read(self, settle=True)
            if not plan.saved and not plan.once and not (previous == pool and self.ship.pool(pool).paid_by_key):
                # Even a killed first override must leave an ordinary routing hint, never a manual choice.
                replace(plan, once=previous or self.spec.pools[0]).write(self)
            old = self.spec, self.harness, self._withdrawn_launch
        try:
            if manual:
                self.move_to(pool, explicit=None)  # keep the pending choice until the start is decided
            else:
                self.move_to(pool)
            self.spec = selected
            if selected.harness != self.harness.name:
                self.harness = self._adapter_for(selected)
            yield
        except BaseException:
            if manual:
                try:
                    started = self.launched()
                except LaunchUnreadable:
                    started = True  # an unsettled launch still needs its selected program
                if started is None:
                    if previous is None:
                        (self.trusted / trusted_files.POOL).unlink(missing_ok=True)
                    else:
                        self._save_pool(previous, None)
                    plan.write(self)
                    self.spec, self.harness, self._withdrawn_launch = old
            raise

    def _save_pool(self, pool: str, explicit: bool | None) -> None:
        trusted_files.make(self.ship.runtime, self.name)
        path = self.trusted / trusted_files.POOL
        durable.replace_file(path, pool + '\n')
        if explicit:
            durable.replace_file(self.trusted / EXPLICIT, pool + '\n')
        elif explicit is False:
            (self.trusted / EXPLICIT).unlink(missing_ok=True)

    def _selection_name(self) -> str | None:
        try:
            return (self.trusted / trusted_files.POOL).read_text().strip()
        except FileNotFoundError:
            return None

    def _saved_name(self) -> str | None:
        plan = pool_plan.read(self)
        return plan.saved or plan.once or self._selection_name() or None

    def _explicit_launch_pool(self) -> str | None:
        try:
            chosen = (self.trusted / EXPLICIT).read_text().strip()
        except FileNotFoundError:
            return None
        if chosen not in self.spec.pools:
            return None
        if self.ship.pool(chosen).paid_by_key:
            # A decided key launch has consumed its marker even if cleanup was interrupted.
            return chosen if chosen == self.pool.name and not pool_plan.read(self).once else None
        return chosen if chosen == self._saved_name() else None

    def launch_choice(self, *, current_walled: bool = False, program=None) -> tuple[str, str]:
        """The pool a launch of this down seat takes, and why: the ship file is the Admiral's order.

        A saved manual subscription stays while declared, eligible and unspent. Without one, an earlier
        declared choice with room may replace a legacy hint. Room is what the service routes by
        (``quota.cached_open``): a choice whose room is unknown, with no ledger, its usage not yet read or its
        history still catching up, is never taken over the saved one. The saved choice stays while the ledger does
        not show it walled; with no choice that has room, the saved choice stays, or the first declared one. A
        choice whose key is missing or refused is never taken while another is not shown walled, a saved one included
        (keyfile); left alone, its launch is refused and says why.

        A key listed after a subscription is a fallback (``quota.fallback_keys``), and at a wall (``current_walled``)
        every key is: it is taken only once every subscription the seat lists is proved spent for it (``quota.key_wait``).
        While it waits, an ordinary launch keeps a saved subscription not proved spent; a saved subscription proved spent,
        a saved key no one chose for this launch, or a saved choice no longer declared gives way to the first subscription
        not proved spent, its room not proved.
        """
        pools = self.spec.pools
        current = self.pool.name
        plan = pool_plan.read(self)
        saved = plan.saved or plan.once or self._selection_name() or current
        if not current_walled and (explicit := self._explicit_launch_pool()) is not None:
            return explicit, 'chosen for this launch by qd set'
        from . import ledger, program_holds, quota
        program = program if program is not None else program_holds.policy(self)
        if program.hold.restricts and not current_walled:
            pools = tuple(name for name in pools if program.permits(self, name))
            if not pools:
                raise program_holds.Blocked(program.blocked(self.name, self.declaration.for_pool(self.spec.pools[0]).harness))
        filtered_saved = saved in self.spec.pools and saved not in pools
        choice_kind = 'eligible' if filtered_saved else 'declared'
        saved_unavailable = (f'its program hold sets aside its saved choice, {saved}' if filtered_saved
                             else f'its saved {saved} is no longer declared')
        # A key listed after a subscription is a fallback: it is taken only once every subscription the seat lists is
        # proved spent for it, read afresh (quota.key_wait). A saved fallback key no person chose for this launch is no
        # choice of this launch. A key listed before every subscription is the seat's own first choice, as before.
        gated = set(quota.fallback_keys(self))
        saved_counts = saved not in gated
        book = ledger.Ledger.reading(self.ship.runtime / 'ledger.sqlite')
        unknown, fallbacks, waits = [], [], None
        try:
            if current_walled:
                # A move off a wall is a move at a limit: the one decision of every such move (quota.destination),
                # later choices then earlier ones, every subscription before a key, the seat's own read afresh.
                if book is None:
                    return current, 'no ledger shows another choice with room; it stays'
                chosen, waits = quota.destination(book, self, lambda name: quota.cached_open(self.ship, book, name, self),
                                                  program=program)
                if chosen is None:
                    return current, 'no other choice is known to have room; it stays' + (f'; {waits}' if waits else '')
                if quota.by_key(self.ship.pool(chosen)):
                    return chosen, 'its key: every subscription it lists is proved spent'
                return chosen, f'the next choice with room after its walled {current}'
            if (plan.saved in pools and saved_counts and keyfile.usable(self.ship.pool(saved))
                    and (book is None or not book.walled(saved, self.ship, scope=quota.model_scope(self, saved)))):
                return saved, 'its saved manual choice'
            for name in pools:
                if not keyfile.usable(self.ship.pool(name)):
                    continue  # never a launch's choice, saved or not: its launch would be refused
                if name in gated:
                    fallbacks.append(name)
                    continue
                if name == saved:
                    if book is None or not book.walled(name, self.ship, scope=quota.model_scope(self, name)):
                        return name, 'its saved choice'
                    continue  # spent: a declared choice with room after it may take its place
                if book is not None and quota.cached_open(self.ship, book, name, self):
                    if filtered_saved:
                        return name, f'{saved_unavailable}; the first eligible choice with room'
                    return name, f'the first declared choice with room, before its saved {saved}'
                if book is None or not book.walled(name, self.ship, scope=quota.model_scope(self, name)):
                    unknown.append(name)  # not shown walled, and its room not known either
            if fallbacks:
                waits = ('no ledger proves its subscriptions spent' if book is None
                         else quota.key_wait(book, self, running=False))
                if waits is None and (key := next((name for name in fallbacks
                                                   if quota.cached_open(self.ship, book, name, self)), None)):
                    return key, 'its key: every subscription it lists is proved spent'
                if waits is not None:
                    # An ordinary launch whose fallback key must wait. A saved subscription not proved spent stays, as
                    # before. One proved spent, a saved key no one chose for this launch, or a saved choice no longer
                    # declared gives way to the first subscription not proved spent, in list order: its room is not
                    # proved either, and no key is used to find out.
                    subscriptions = [name for name in quota.subscriptions(self) if name in pools]
                    if not saved_counts:
                        given = f'its saved key {saved} is a fallback no one chose for this launch'
                    elif saved not in pools:
                        given = saved_unavailable
                    elif saved in subscriptions and book is not None and quota.proved_spent(book, saved, self):
                        given = f'its saved {saved} is proved spent'
                    else:
                        given = None
                    pick = next((name for name in subscriptions if name != saved
                                 and (book is None or not quota.proved_spent(book, name, self))), None)
                    if given is not None and pick is not None:
                        return pick, (f'{given}; {pick} is the first subscription not proved spent, its room not '
                                      f'proved; {waits}')
        finally:
            if book is not None:
                book.close()
        waiting = f'; {waits}' if waits else ''
        if saved not in pools:
            # The ship file is the Admiral's order: a saved choice it no longer declares gives way even where no
            # declared choice's room is known, to the first one not shown walled, else to the first declared.
            if unknown:
                return unknown[0], (f'{saved_unavailable}; the first {choice_kind} choice not shown walled, '
                                    f'its room unknown{waiting}')
            if (first := next((name for name in pools if name not in gated), None)) is not None:
                return first, f'{saved_unavailable} and every {choice_kind} choice is walled{waiting}'
            raise ShipError(f'{self.name}: not launched: {saved_unavailable}{waiting}')
        if unknown and (not keyfile.usable(self.ship.pool(saved)) or not saved_counts):
            if saved_counts:
                return unknown[0], (f'the key of its saved {saved} is missing or refused; the first declared choice not '
                                    f'shown walled, its room unknown{waiting}')
            return unknown[0], (f'its saved key {saved} is a fallback no one chose for this launch; the first declared '
                                f'choice not shown walled, its room not proved{waiting}')
        retained = saved if plan.once or plan.saved or (program.hold.restricts and current not in pools) else current
        if unknown:
            return retained, f"saved choice retained; room unknown on {', '.join(unknown)}{waiting}"
        if not saved_counts and waits is not None:
            raise ShipError(f'{self.name}: not launched: {waits}; no subscription it lists is shown to have room')
        return retained, f'every declared choice is walled; its saved choice stays{waiting}'

    def _key_admission(self, target: str, *, running: bool) -> str | None:
        """Why a key is not yet this seat's to take, read afresh from the ledger; None for a subscription, or a key with
        room of its own that every subscription the seat lists is proved spent for (quota.key_wait)."""
        from . import ledger, quota
        if not quota.by_key(self.ship.pool(target)):
            return None
        book = ledger.Ledger.reading(self.ship.runtime / 'ledger.sqlite')
        if book is None:
            return 'no ledger proves its subscriptions spent'
        try:
            if found := keyfile.problem(self.ship.pool(target)):  # its key file's present state, read now
                return f'its key {target} cannot be used: {found}'
            if not quota.cached_open(self.ship, book, target, self):
                return f'its key {target} has no room: its budget is spent or its limit reached'
            return quota.key_wait(book, self, running=running)
        finally:
            book.close()

    def failover_to(self, pool: str, *, ready=None, key_rule: bool = False, recheck=False) -> str | None:
        """Preserve the source before selecting another program or paying pool. ``key_rule``: an automatic move, whose
        key must still be admitted by the key rule when the destination is about to be committed."""
        from . import program_holds

        with self._lifecycle(automatic=ready is not None, resting_clear=True):
            if not program_holds.policy(self).permits(self, pool):
                return None  # a set or lift ordered against the lifecycle claim may change the choice
            if recheck:
                if ready is None:
                    raise ValueError('a final pool check requires a readiness proof')
                with self._transition():
                    self._admit_transition()  # exclude new selections before disarming any preparation
                    if not ready():
                        return None
                    self._disarm_compaction()
                    self._pool_recheck = ready
                    try:
                        return self._failover_to(pool, key_rule=key_rule)
                    except _MoveChanged:
                        return None
                    finally:
                        del self._pool_recheck
            if ready is not None:
                if not ready():
                    return None
                self._disarm_compaction()
            return self._failover_to(pool, key_rule=key_rule)

    def _disarm_compaction(self) -> None:
        """Disarm a prepared compaction under the seat's post, before anything of the act begins: a post busy for the
        whole wait changed nothing, so it is the busy transition, said in its words."""
        from . import compaction, ship_locks
        try:
            compaction.disarm(self, adopt_successor=True)
        except ship_locks.Busy:
            raise TransitionBusy(BUSY_WORDS.format(seat=self.name)) from None

    @_transitional
    def _failover_to(self, pool: str, *, reserve=None, key_rule: bool = False) -> str | None:
        """``reserve(target, unproved)`` admits the move once the conversation is read. With a reservation, a crew
        conversation that cannot be proved is offered to it as a new conversation; the reservation decides."""
        from .recovery import require_clear
        require_clear(self)
        self._admit_transition()

        selected = self.declaration.for_pool(pool)
        observation = self._observe_selection(selected, self.ship.pool(pool))
        same_program = selected.harness == self.spec.harness
        resume = same_program and self.resumable()
        target = unproved = None
        if resume:
            try:
                target = self._require_resume(selected, pool=pool)
            except resume_target.Unproved as error:
                if reserve is None or self.session.human:
                    raise
                resume, unproved = False, error
        if reserve is not None:
            if not reserve(target, unproved):
                return None
            from . import compaction
            compaction.disarm(self, adopt_successor=True)
        from . import relaunch_intent, quota
        relaunch_intent.record_destination(self, resume, pool=pool, harness=selected.harness, target=target)
        self.record()
        if self.launched() is None:
            self._reseed_for_launch()
        # A key is read again as late as the source allows, the step before its retirement. An automatic move whose key
        # the rule no longer admits, its key file included, returns with nothing moved: its section ends and clears
        # its intent. A person's choice is refused at its own door (a select section clears its intent too).
        if quota.by_key(self.ship.pools.get(pool)):
            if key_rule:
                if self._key_admission(pool, running=True) is not None:
                    return None
            else:
                self._accept_pool(selected, self.ship.pool(pool))
        with self._scoped_destination(resume=resume, pool=pool, harness=selected.harness):
            stopped = self._relaunch_down()
        with self._starting_on(pool):
            proof = stopped + '\n' + self._up(resume=resume, observation=observation, target=target)
        return proof if resume else f'{proof} · {resume_target.NEW_CONVERSATION}'

    def launch_stamp(self) -> tuple | None:
        """Canonical launch/selection/readability metadata, without reading a launch."""
        from . import seat_migration
        result = []
        for name in (trusted_files.LAUNCH, trusted_files.PRICE, provenance.LAUNCH_ROUTES, trusted_files.POOL,
                     seat_migration.UNCONFIRMED):
            try:
                info = trusted_files.path(self.ship.runtime, self.name, name).stat()
            except FileNotFoundError:
                result.append(None)
                continue
            except OSError:
                return None
            result.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                           info.st_ctime_ns, info.st_mode))
        return tuple(result)

    def launched(self) -> Launched | None:
        """The launch on file, read as ever, and refused (LaunchUnreadable: held, nothing typed or started) while its
        start is not decided or its decision does not name it (_start_decided)."""
        # Called through the class, so that launched() reads only the seat's attributes, as it always has: a reader
        # that stands in for a seat with those attributes alone gets the same reading and the same check.
        # The record and the attempt are two reads. A start between them (the old one retired and its record gone, a
        # successor's record and 'go' written) leaves a reading of one moment checked against another. A mismatch is
        # read again only where the launch or its newest attempt moved while it was read, three readings at most; one
        # that stands on a steady reading holds as ever, and one still moving at the third says so.
        from . import start_attempt
        for reading in range(1, _LAUNCH_READINGS + 1):
            seen = Seat._launch_moment(self)
            result = Seat._read_launched(self)
            try:
                Seat._start_decided(self, result)
            except LaunchUnreadable as refused:
                if start_attempt.MISMATCHED not in str(refused) or seen is None:
                    raise
                after = Seat._launch_moment(self)
                if after is None or after == seen:  # movement is two readable samples that differ, nothing less
                    raise
                if reading == _LAUNCH_READINGS:
                    raise LaunchUnreadable(f"{self.trusted.name}{start_attempt.CHANGING}") from refused
            else:
                return result
        raise AssertionError('unreachable: the last reading returns or raises')

    def _launch_moment(self) -> tuple | None:
        """The stamps a launch's check rests on: its record, 'latest', and the newest attempt's decision and retirement.
        None where they cannot be read, before the read or after its check, which shows no movement: the refusal stands
        as read. A file that is absent is its own None inside a readable sample, and its coming or going is movement."""
        from . import start_attempt
        try:
            newest = start_attempt.latest(self.trusted)
            marks = () if newest is None else tuple(
                trusted_cache.stamp(newest.path / name) for name in (start_attempt.DECISION, start_attempt.RETIRED))
            return (trusted_cache.stamp(self.trusted / trusted_files.LAUNCH),
                    trusted_cache.stamp(start_attempt.folder(self.trusted) / start_attempt.LATEST),
                    None if newest is None else newest.id, marks)
        except (OSError, start_attempt.Damaged):
            return None

    def _decision_key(self, result: Launched | None) -> tuple | None:
        """Bind a decision to the attempt whose marks we sampled and the exact launch checked."""
        from . import start_attempt
        try:
            latest = trusted_cache.link_stamp(start_attempt.folder(self.trusted) / start_attempt.LATEST)
            if latest is None:
                return None
            newest = start_attempt.latest(self.trusted)
            if newest is None or newest.id in _IN_HAND:
                return None
            marks = tuple(trusted_cache.link_stamp(newest.path / name) for name in
                          (start_attempt.DECISION, start_attempt.RETIRED, start_attempt.OPENED))
            launch = trusted_cache.stamp(self.trusted / trusted_files.LAUNCH)
            identity = None if result is None else (result.pane, result.pid, result.start, result.at)
            return newest.id, identity, (latest, *marks, launch)
        except (OSError, start_attempt.Damaged):
            return None  # the ordinary read below decides, including the reason for a hold

    def _start_decided(self, result: Launched | None) -> None:
        """Never keep an answer under marks published after the read that gave it."""
        from . import start_attempt
        base = str(start_attempt.folder(self.trusted))
        started = trusted_cache.now()
        before = Seat._decision_key(self, result)
        kept = _DECIDED.get(base)
        if before is not None and kept is not None and kept[0] == before:
            if kept[1] is not None:
                refused = LaunchUnreadable(kept[1][0])
                refused.undecided = kept[1][1]
                raise refused
            return

        _DECIDED.pop(base, None)

        def keep(outcome):
            if (before is not None and trusted_cache.certified(before[2], started)
                    and before == Seat._decision_key(self, result)):
                _DECIDED[base] = (before, outcome)

        try:
            Seat._start_decided_read(self, result)
        except LaunchUnreadable as refused:
            if start_attempt.MISMATCHED in str(refused):
                raise  # the live process can end without moving a stamp
            keep((str(refused), refused.undecided))
            raise
        keep(None)

    def _start_decided_read(self, result: Launched | None) -> None:
        from . import start_attempt
        name = self.trusted.name
        try:
            newest = start_attempt.latest(self.trusted)
            if newest is None:
                return
            made = newest.decision()
            if made is None:
                if newest.id in _IN_HAND:
                    return  # this process's own start, between its launch record and its 'go'
                refused = LaunchUnreadable(f"{name}{start_attempt.NOT_DECIDED}")
                refused.undecided = newest.id
                raise refused
            if made['word'] == start_attempt.CANCEL:
                opened = newest.opened() if result is not None else None
                if opened is not None and (result.pane, result.pid, result.start) == (
                        opened['pane'], opened['pid'], opened['start']):
                    raise LaunchUnreadable(f"{name}{start_attempt.CANCELLED} (its launch record is still on file)")
                return
            own = None if result is None else (result.pane, result.pid, result.start, result.at)
            if newest.retired() is not None:
                # Retired by proof. Its own record goes with the retirement (a cut may leave it, read as it stands);
                # any other record on file is no gated start's, since every gated start names a newer attempt in
                # 'latest' before it writes its record: it is an old one (older code, after a rollback), read as today.
                return
            if own == start_attempt.identity_of(made):
                return  # the launch its start went with (updated in place by qd, or as written)
            if start_attempt.ended(made):
                return  # its record is not on file and its program has ended: retired by that proof (as settle())
            raise LaunchUnreadable(f"{name}{start_attempt.MISMATCHED} (its launch record is "
                                   + ('missing without its retirement)' if own is None else 'not the one on file)'))
        except start_attempt.Damaged as error:
            raise LaunchUnreadable(f"{name}{start_attempt.UNREADABLE} ({error})") from None

    def _read_launched(self) -> Launched | None:
        path = self.trusted / trusted_files.LAUNCH
        from . import seat_migration
        if (hold := seat_migration.unconfirmed(self.trusted)) is not None:
            raise LaunchUnreadable(f"{self.trusted.name}: its live window could not be joined to its old launch record when "
                                   f"its files moved ({hold.get('reason', 'unknown')}); this seat is held, no other; "
                                   f"qd down {self.trusted.name} closes that window")
        # launch.json is read once, its price binding taken over those same bytes, and the result kept while it and
        # launch-price.json stand as they were read (trusted_cache). Each caller gets its own copy.
        price_path = path.with_name(path.stem + '-price.json')
        journal = self.trusted / trusted_files.READERS  # a launch's reference reads its beginning (launch_records)
        key, started = str(path), trusted_cache.now()
        try:
            before = (trusted_cache.stamp(path), trusted_cache.stamp(price_path), trusted_cache.stamp(journal))
        except OSError:
            before = None  # read afresh below, which says why
        if before is not None and before[0] is None:
            _LAUNCHES.drop(key)
            return None
        if before is not None and (kept := _LAUNCHES.get(key, before)) is not None:
            return provenance.load_launch_route(self.trusted, copy.deepcopy(kept))
        try:
            with open(path, 'rb') as stream:
                info = os.fstat(stream.fileno())
                raw = stream.read()
            text = io.TextIOWrapper(io.BytesIO(raw)).read()  # decoded as Path.read_text decodes
        except FileNotFoundError:
            _LAUNCHES.drop(key)
            return None
        except (OSError, UnicodeError) as error:
            raise LaunchUnreadable(f"{self.folder.name}: launch record unreadable ({type(error).__name__}); "
                                   "this seat is held, no other") from None
        data = parse_launch(text, self.folder.name)
        if data.get('recovery') is not None:
            from .harness.thinking import validate_launch
            try:
                validate_launch(data['recovery'])
            except ValueError as error:
                raise LaunchUnreadable(f"{self.folder.name}: launch record refused ({error}); "
                                       "this seat is held, no other") from None
        try:  # the inline list as it stands, or the journal reference read back (launch_records)
            data[launch_records.INLINE] = launch_records.members(self.trusted, data)
        except launch_records.Unproved as error:
            raise LaunchUnreadable(f"{self.folder.name}: launch record refused (its earlier records: {error}); "
                                   "this seat is held, no other") from None
        companion = _launch_companion(price_path, info, raw)
        result = Launched(**data, price=companion.get('price') if companion else None,
                          route_unproved=companion is None or 'route_evidence' in companion)
        if before is None:
            return provenance.load_launch_route(self.trusted, result)
        try:
            after = (trusted_cache.stamp(path), trusted_cache.stamp(price_path), trusted_cache.stamp(journal))
        except OSError:
            return provenance.load_launch_route(self.trusted, result)
        if trusted_cache.stamp_of(info) == before[0] and _LAUNCHES.keep(key, before, after, started, result):
            result = copy.deepcopy(result)
        return provenance.load_launch_route(self.trusted, result)

    def pane(self) -> Pane | None:
        """The live pane of this seat's launch, by pane id and process id, or None."""
        launched = self.launched()
        if launched is None or not self._matches_observed_launch(launched):
            return None
        pane = self.tmux.pane(launched.pane)
        if pane is None or pane.pid != launched.pid:
            return None  # law: identity
        return pane

    def _matches_observed_launch(self, launched: Launched) -> bool:
        """The observed adapter belongs to that launch alone."""
        old = self._withdrawn_launch
        return old is None or ((launched.pane, launched.pid, launched.at, launched.pool)
                               == (old.pane, old.pid, old.at, old.pool)
                               and record_owner.launch_reader(launched) == self.harness.name)

    def _lifecycle_pane(self, launched: Launched | None) -> Pane | None:
        """Unmatched live evidence is a refusal, not permission to forget a launch."""
        if launched is not None and not self._matches_observed_launch(launched):
            raise ShipError(f"{self.name}: launch identity changed; retained for inspection")
        pane = self.tmux.pane(launched.pane) if launched is not None else None
        if self.launched() != launched:
            raise ShipError(f"{self.name}: launch identity changed; retained for inspection")
        if pane is not None and pane.pid != launched.pid and self._earlier_server():
            return None  # the saved id named a pane of an earlier server lifetime; this one is another's
        if pane is not None and pane.pid != launched.pid:
            raise ShipError(f"{self.name}: pane {launched.pane} no longer matches its launch PID; "
                            "launch retained, no window closed or new launch allowed")  # law: identity
        return pane

    def _earlier_server(self) -> bool:
        """The running tmux server began after this launch was written, so the launch's pane cannot be in it.

        launch.json is written after its pane exists, and a server's start is whole seconds rounded
        down, so a start later than the file's write time is proof, and any doubt (an unreadable
        start, a restart within the same second) keeps the refusal. The launch's own `at` is no
        proof: it is stamped before the window opens, and opening it can start the server.
        """
        started = self.tmux.started()
        try:
            written = (self.trusted / trusted_files.LAUNCH).stat().st_mtime
        except FileNotFoundError:
            return False
        return started is not None and started > written

    def _retire_window(self, launched: Launched | None) -> None:
        pane = self._lifecycle_pane(launched)
        if pane is not None:
            self.tmux.kill_window(pane.id, expected_pid=launched.pid)
            if self.tmux.pane(pane.id) is not None:
                raise ShipError(f"{self.name}: pane {pane.id} retirement is unconfirmed; launch retained")

    @property
    def is_up(self) -> bool:
        pane = self.pane()
        return pane is not None and not pane.dead

    def record_answer(self, launched: Launched, entry: dict) -> Launched | None:
        """Write one answered question into this launch's record, only while the launch is still ``launched``.

        Written before the press and again with its outcome, so a crash between them never lets the same
        launch be pressed twice.
        """
        if self.launched() != launched:
            return None  # law: identity
        answered = [item for item in (launched.answered or []) if item.get("question") != entry["question"]]
        updated = replace(launched, answered=[*answered, entry])
        updated.write(self.trusted / trusted_files.LAUNCH)
        return updated

    def read_pane(self, history: int = 0) -> tuple[Pane, str] | None:
        """A fresh screen still belongs to the launch whose identity we checked."""
        options = {"styles": True} if getattr(self.harness, "styled_screen", False) else {}
        if not hasattr(self.tmux, 'read_pane'):
            pane = self.pane()
            return (pane, self.tmux.capture(pane.id, history=history, **options)) if pane and not pane.dead else None
        launched = self.launched()
        if launched is None or not self._matches_observed_launch(launched):
            return None
        found = self.tmux.read_pane(launched.pane, history, **options)
        if (found is None or found[0].pid != launched.pid or found[0].dead
                or self.launched() != launched):
            return None  # law: identity
        return found

    def read_control_frame(self):
        """Positive cursor/style evidence belongs to this same live launch, or remains unknown."""
        launched = self.launched()
        if (launched is None or not self._matches_observed_launch(launched)
                or not hasattr(self.tmux, 'read_control_frame')):
            return None
        frame = self.tmux.read_control_frame(launched.pane)
        if (frame is None or frame.pane.pid != launched.pid or frame.pane.dead or frame.pane.in_mode
                or self.launched() != launched):
            return None  # law: identity
        return frame

    def _lookup_reader(self, record: Path) -> str | None:
        """record_owner.lookup_reader, read-only (bindings with publish=False), kept per seat while every file it reads
        stands as it was read (trusted_cache): the reader registry, the launches journal, the record pin, the launch
        and its unconfirmed-move hold, and the home's conversations.owned, that one stamped with and without following
        a link, since it is read without following one. The record, the home and the program's home variable are part
        of what it answered for. A refusal is never kept; publishing never comes through here."""
        from . import seat_migration
        trusted = self.trusted
        owned = self.home / 'conversations.owned'
        context = (str(record), str(self.home), getattr(self.harness, 'home_variable', ''))
        key, started = str(trusted), trusted_cache.now()
        files = (record_owner.registry(trusted), trusted / trusted_files.LAUNCHES, trusted / trusted_files.RECORD,
                 trusted / trusted_files.LAUNCH, trusted / seat_migration.UNCONFIRMED)
        try:
            before = (*(trusted_cache.stamp(path) for path in files), trusted_cache.stamp(owned),
                      trusted_cache.link_stamp(owned))
        except OSError:
            return record_owner.lookup_reader(self, record)
        kept = _LOOKUPS.get(key, before)
        if kept is not None and kept[0] == context:
            return kept[1]
        owner = record_owner.lookup_reader(self, record)
        try:
            after = (*(trusted_cache.stamp(path) for path in files), trusted_cache.stamp(owned),
                     trusted_cache.link_stamp(owned))
        except OSError:
            return owner
        _LOOKUPS.keep(key, before, after, started, (context, owner))
        return owner

    def _pinned_join(self, *, publish: bool) -> Join | None:
        """Validate a pin; None alone means that no join has been pinned yet."""
        pinned = self.trusted / trusted_files.RECORD
        if pinned.is_file():
            try:
                named = pinned.read_text().strip()
            except (OSError, UnicodeDecodeError) as error:
                return Join(None, f"record pointer unreadable: {error}; inspect with qd watch {self.name}")
            if not named:  # an emptied pointer names no record; Path('') would be the working folder
                return Join(None, f"record pointer empty: {pinned}; restore the owned record if available; inspect with qd watch {self.name}")  # law: one-record
            record = Path(named)
            from .harness.base import inside_home
            if self.harness.home_variable is not None and not inside_home(record, self.home):
                # A home is its jail's to write: a pin through a link there is never this seat's record.
                return Join(None, f"record outside the home: {record.name} is not this seat's own; inspect with qd watch {self.name}")  # law: one-record
            from . import seat_files
            try:
                owner = (record_owner.pinned_reader(self, record) if publish else
                         self._lookup_reader(record))
            except (OSError, seat_files.LinkRefused) as error:  # a link its jail planted on the way: refused, named
                return Join(None, f"record reader unknown: {error}; inspect with qd watch {self.name}")
            if owner != self.spec.harness:
                return Join(None, f"record reader {'unknown' if owner is None else 'changed'}: retained {owner or 'untyped'} record {record.name}; "
                            f"historical reader evidence is unchanged by a new launch; inspect with qd watch {self.name}")
            if self.launched() is not None and record_owner.launch_reader(self.launched()) != owner:
                return Join(None, f"record reader changed: {record.name} and saved launch disagree; inspect with qd watch {self.name}")
            from .record_location import retired
            if retired(record):
                return Join(None, f"record retired: {record.name}; use qd fresh {self.name}")
            if record.exists():
                if publish and not self._join_retained(record, self.launched()):
                    if refused := self._noted_or_refused(record):
                        return refused
                return Join(record)
            return Join(None, f"record missing: {record.name}; restore the owned record if available; inspect with qd watch {self.name}")
        return None

    def lookup_record(self) -> Path | None:
        """Read only an already-pinned join, without discovering or publishing one.

        A missing, unreadable or mismatched record is never a replacement candidate.
        This lookup neither registers a reader nor retains a launch boundary.
        """
        found = self._pinned_join(publish=False)
        return found.record if found is not None else None

    def join(self, *, publish=True) -> Join:
        """Find the first record after launch and ordinarily pin it and retain its ownership."""
        found = self._pinned_join(publish=publish)
        if found is not None:
            return found
        pinned = self.trusted / trusted_files.RECORD
        launched = self.launched()
        if launched is None:
            return Join(None, "not up")
        if record_owner.launch_reader(launched) != self.spec.harness:
            return Join(None, f"record reader changed: launch belongs to another or unknown harness; inspect with qd watch {self.name}")
        if self.harness.home_variable is None and self._shared_state_contended():
            return Join(None, f"ambiguous: another {self.harness.name} seat is up without a record of its own")  # law: one-record
        try:
            # The same Path exclusions, hashed: each adapter join asks only whether a candidate is among them, and a
            # long history made that a scan of the whole tuple for every candidate.
            excluded = frozenset(Path(p) for p in launched.records_before)
            found = self.harness.join(self.home, launched.when, excluded)
        except OSError as error:
            return Join(None, f"record unreadable: {error}; inspect with qd watch {self.name}")
        if found.record is not None and publish:
            trusted_files.make(self.ship.runtime, self.name)
            durable.replace_file(pinned, str(found.record) + "\n")  # law: one-record
            if refused := self._noted_or_refused(found.record):
                return refused
        return found

    def _noted_or_refused(self, record: Path) -> Join | None:
        """Note the record as owned; a link its jail planted where the home belongs refuses that, and the join with
        it: a record found through such a link is not this seat's own. Named, never raised."""
        from . import seat_files
        try:
            self._note_owned(record)
        except seat_files.LinkRefused as error:
            return Join(None, f"record ownership refused: {error}; inspect with qd watch {self.name}")
        return None

    def _note_owned(self, record: Path) -> None:
        record_owner.register(self.trusted, record, self.spec.harness)
        launched = self.launched()
        provenance.remember_launch(self.trusted, record,
                                   launched if record_owner.launch_reader(launched) == self.spec.harness else None)
        owned = self.home / "conversations.owned"
        from . import seat_files
        seat_files.make_folder(self.home)  # never through a link its jail planted  # the home is its jail's to write: read and write here never follow a link
        existing = (seat_files.read_text(owned) or '').splitlines()
        if str(record) not in existing:
            durable.replace_file(owned, "".join(f"{line}\n" for line in [*existing, str(record)]))

    def _shared_state_contended(self) -> bool:
        """A program with no home of its own writes every seat's record to one place: two unjoined seats cannot be told apart."""
        for other in self.ship.seats.values():
            if other.name != self.name:
                if not any(other.for_pool(pool).harness == self.spec.harness for pool in other.pools):
                    continue
                try:
                    sibling = Seat(self.ship, other, self.tmux)
                except SelectionError:
                    return True  # an unresolved sibling cannot certify exclusive shared state
                if sibling.spec.harness == self.spec.harness and sibling.is_up:
                    pinned = sibling.trusted / trusted_files.RECORD
                    if not pinned.is_file():
                        return True
                    from . import seat_files
                    try:
                        record = Path(pinned.read_text().strip())
                        if not record.exists() or record_owner.pinned_reader(sibling, record) != sibling.spec.harness:
                            return True
                    except (OSError, seat_files.LinkRefused):  # a sibling's planted link: it cannot certify either
                        return True
        return False

    def is_working(self) -> bool | None:
        """Whether a turn is open: from the record first, from the screen when its state is unknown.

        A screen that cannot show it, or a pane that cannot be read, answers True. A saved launch whose
        pane is absent is off, as is a known dead pane.
        Every caller holds on True or None, never treating unseen activity as idle (law: record-first).
        """
        try:
            pane = self.pane()
        except (OSError, TmuxError):
            return True
        if pane is None:
            return False
        if pane.dead:
            return False
        try:
            if (record := self.record()) is not None:
                try:
                    turn_open = self.harness.state(record).turn_open
                except OSError:
                    turn_open = None
                if turn_open is not None:
                    return turn_open  # law: record-first
            found = self.read_pane()
            return found is None or self.harness.screen(found[1]).working is not False
        except (OSError, TmuxError):
            return True

    def record(self) -> Path | None:
        """Read a retained join; otherwise discover/journal it through the one joining path."""
        launched = self.launched()
        record = self.lookup_record()
        if record is not None:
            if self._join_retained(record, launched):
                return record
        return self.join().record

    def _join_retained(self, record: Path, launched: Launched | None) -> bool:
        """Check all publication stages, including a resumed launch, without writing."""
        owned = self.home / "conversations.owned"
        registered = {"record": str(record), "harness": self.spec.harness}
        from . import seat_files  # the home is its jail's: read without following a link, and bounded
        return (registered in record_owner.registry_events(self.trusted)
                and str(record) in (seat_files.read_text(owned) or '').splitlines()
                and provenance.retained_launch(self.trusted, record, launched)
                and self.launched() == launched)

    # -- the one relaunch path -----------------------------------------------------------

    @contextmanager
    def _lifecycle(self, *, automatic: bool = False, wait: bool = False, resting_clear: bool = False,
                   disarm: bool = True) -> Iterator[None]:
        """One caller owns the whole seat transition, including compound relaunches.

        The inode is outside removable seat homes. An ended check can retire it
        after its session is gone and while holding its temporary lifetime lock.
        """
        from . import lifecycle

        seconds = 0 if automatic else lifecycle.WAIT_SECONDS if wait else lifecycle.explicit_wait()
        with lifecycle.claim(self.ship.runtime, self.name, wait=seconds):
            # Rule: every _up runs under this claim, so a start undecided once it is held was cut short: settled here.
            self._settle_under_claim()
            if resting_clear:
                resting_failover.require_clear(self)
            if not automatic and disarm:
                self._disarm_compaction()
            yield

    def _settle_under_claim(self) -> None:
        """Every start runs under this claim for its whole _up, and the claim is one lock no second holder shares; so
        once it is held, a start not decided is one that was cut short, and is settled before any act of the seat
        reads its launch (restart, fresh, a pool move, a down, the service's own). Its holds are not raised here: each
        act reads them where it must (G2, G3, G5)."""
        from . import start_attempt
        self._start_cancelled = False
        try:
            newest = start_attempt.latest(self.trusted)
            if newest is not None and newest.id in _IN_HAND:
                return  # this process's own start, in hand
            undecided = newest is not None and newest.decision() is None
            start_attempt.settle(self.trusted)
            self._start_cancelled = undecided and newest.decision()['word'] == start_attempt.CANCEL  # G4, for down
            self._drop_cancelled_launch()
        except (OSError, start_attempt.Damaged, LaunchUnreadable):
            pass  # unreadable: the act's own reading holds, in its words

    def up(self, resume: bool = True, *, pool: str | None = None, pool_once: bool = False) -> str:
        """Bring the seat up. A seat with declared choices, being down, launches on ``launch_choice``, or on
        ``pool`` (saved unless ``pool_once``); a move to another program starts it fresh, as failover does."""
        with self._lifecycle(resting_clear=True):
            return self._up_with_pool_choice(resume, pool=pool, fresh_after_order=True, pool_once=pool_once)

    def require_declared_pool(self, pool: str, *, once: bool = False) -> None:
        """Refuse a choice the seat does not declare, in a list or in tables."""
        if pool not in self.spec.pools:
            option = '--pool-once' if once else '--pool'
            raise ShipError(f"{self.name}: {option} {pool!r} is not one of its declared choices "
                            f"({', '.join(self.spec.pools)})")

    @_transitional
    def _up_with_pool_choice(self, resume: bool, *, pool: str | None = None, fresh_after_order: bool = False,
                             pool_once: bool = False, recorded: bool = False, require_resume_target: bool = False,
                             expected: resume_target.Target | None = None) -> str:
        """Choose and launch while the caller holds the seat's lifecycle claim."""
        self.migrate()  # before the launch choice reads the pool selection in its new place
        if pool is not None:
            self.require_declared_pool(pool, once=pool_once)
        reported = (fresh_after_order and resume and self.spec.fresh == 'after-order' and not self.is_up
                    and self._last_delivered_order_reported())
        if reported:
            resume = False
        from . import program_holds, relaunch_intent
        explicit = None
        if not recorded:
            explicit = pool if pool is not None else self._explicit_launch_pool()

        def start(*args, destination=None, **kwargs):
            selection = (relaunch_intent.selecting_pool(self, explicit, once=pool_once)
                         if explicit is not None else nullcontext())
            with selection, self._starting_on(destination) if destination is not None else nullcontext():
                text = self._up(*args, **kwargs)
            if pool is not None and not recorded:
                if pool_once or self.ship.pool(pool).paid_by_key:
                    text += ' · this launch only, saved choice unchanged'
                else:
                    text += f' · saved pool {pool}'
            return text + (' · fresh: its last order is reported' if reported else '')

        resume = resume and self.resumable()
        if self.withdrawn_pool is not None and not (fresh_after_order or recorded):
            raise ShipError(self.pool_move_hold)
        redeclared = self._redeclared_while_down()
        if (len(self.spec.pools) < 2 and self.withdrawn_pool is None and not redeclared) or self.is_up:
            if not recorded and explicit is None:
                reason = program_holds.policy(self).blocked(self.name, self.spec.harness)
                if reason is not None and not self.is_up:
                    raise program_holds.Blocked(reason)
            prepared = self._require_resume(expected=expected) if resume and require_resume_target else None
            relaunch_intent.record_destination(self, resume, target=prepared, explicit=explicit is not None)
            return start(resume=resume, target=prepared)
        from .recovery import require_clear
        require_clear(self)
        if pool is None:
            target, why = self.launch_choice()
        else:
            target = pool
            why = 'recorded relaunch destination' if recorded else 'chosen for this launch by qd up --pool'
            if pool_once:
                why += '-once'
        current = self.pool.name
        saved = self._saved_name()
        selected = self.declaration.for_pool(target)
        same_program = selected.harness == self.spec.harness
        resume = resume and same_program
        self._accept_pool(selected, self.ship.pool(target))
        prior_launch = self.launched()
        prepared = (self._require_resume(selected, pool=target, expected=expected)
                    if resume and (require_resume_target or prior_launch is not None) else None)
        if resume and prepared is None:
            prepared = self._resume_target(self.ship.pool(target))
        if prepared is not None:
            self.require_not_refused(prepared)  # before the destination is recorded or the selection moves
        if prior_launch is not None:
            # A kept launch is retired below and a new one recorded after: one transition holds the post from before
            # either, so nothing is admitted between the retirement and the new launch record.
            self._admit_transition()
        if (pool is None and target != explicit and target in _fallback_keys(self)
                and (waits := self._key_admission(target, running=False))):
            raise ShipError(f'{self.name}: not launched on its key {target}: {waits}')  # read again at the last moment
        relaunch_intent.record_destination(self, resume, pool=target, harness=selected.harness, target=prepared,
                                           explicit=explicit is not None)
        if target == current and pool is None and why == 'its saved choice' and not redeclared:
            (self.trusted / EXPLICIT).unlink(missing_ok=True)
            return start(resume=resume, target=prepared)  # nothing chosen: the launch is as it always was
        observation = self._observe_selection(selected, self.ship.pool(target))
        if prior_launch is not None:
            with self._scoped_destination(resume=resume, pool=target, harness=selected.harness):
                self._relaunch_down()  # retain the old record and reseed its source pool before changing selection
            if recorded and self.launched() is not None:
                raise ShipError(self.relaunch_refused() or f'{self.name}: old launch still retained')
        started = start(resume=resume, observation=observation, target=prepared, destination=target)
        if not resume and target != current:
            started += f' · {resume_target.NEW_CONVERSATION}'
        moved = f"{self.name}: launched on {target} ({why})" + (
            f"; its saved choice was {saved}" if saved is not None and target != saved else "")
        return moved + '\n' + started

    def _redeclared_while_down(self) -> bool:
        """A down seat with one declared pool whose saved choice or retained launch names another pool or program:
        its declaration changed while it was down. Its launch then moves as a chosen launch does (the new pool's
        selection and home, the old launch retained), and a launch on the same program may still resume."""
        if len(self.spec.pools) != 1:
            return False  # a seat with several choices already takes the chosen path, and keeps its saved one
        declared = self.spec.pools[0]
        # The home follows the actual selection, which a one-launch override
        # can leave different from the preference for the next start.
        saved = self._selection_name()
        try:
            launched = self.launched()
        except LaunchUnreadable:
            return False  # the ordinary path reports it
        # The retained launch's program by its own record (record_owner), never by the declaration that replaced it.
        changed = (saved is not None and saved != declared
                   or launched is not None and (launched.pool != declared
                                                or record_owner.launch_reader(launched) != self.spec.harness))
        # The pane last, and only for a changed declaration: an unchanged seat reads nothing live here, so its
        # ordinary path refuses a pool it cannot use before any reading of its pane, as it did before.
        return changed and not self.is_up

    def _up_on_recorded_pool(self, pool: str, harness: str, *, resume: bool,
                             expected: resume_target.Target | None = None) -> str:
        """Finish a service transaction without choosing from current quota or a saved pool hint."""
        selected = self.declaration.for_pool(pool)
        if selected.harness != harness:
            raise ShipError(f'{self.name}: its recorded destination no longer names the same program')
        if resume and (harness != self.harness.name or not self.resumable()):
            raise resume_target.Unproved(self.name)
        if pool == self.pool.name:
            target = self._require_resume(expected=expected) if resume else None
            return self._up(resume=resume, target=target)
        return self._up_with_pool_choice(resume, pool=pool, recorded=True, require_resume_target=resume,
                                         expected=expected)

    def _last_delivered_order_reported(self) -> bool:
        """Use the service's open-work reading; an ack is never a closing report.

        Leave the read-only view before launching, just as fresh_after_order does,
        so the normal fresh carriage reads any newly arrived open messages.
        """
        store, attempts = post.Store(self.ship.runtime), post.Attempts(self.ship.runtime)
        with post.reading_pass(store=store, attempts=attempts):
            if store.open_for(self.name):  # the same reading as Service._fresh_after_order_ready
                return False
            orders = {message.id: message for message in store.for_seat(self.name)
                      if message.kind == 'order'}
            latest = {attempt.message: attempt for attempt in attempts.all() if attempt.seat == self.name}
            delivered = [attempt for message, attempt in latest.items() if message in orders
                         and attempt.result in ('delivered', 'watch', 'launch')]
            last = max(delivered, key=lambda attempt: (attempt.when, attempt.message), default=None)
            return last is not None and store.closing_report(orders[last.message]) is not None

    def _accept_pool(self, spec: SeatSpec | None = None, pool: Pool | None = None) -> None:
        selected = spec or self.spec
        paid = pool or self.pool
        if paid.name not in selected.pools:
            raise ShipError(self.pool_move_hold or f"{self.name}: pool {paid.name!r} is no longer declared")
        reader = (self._adapter_for(selected, pool=paid) if pool is not None and self.fresh_only_reason()
                  else self._adapter_for(selected))
        if reason := keyfile.accepts(reader, paid, selected):
            raise ShipError(f"{self.name}: {reason}")
        if found := keyfile.problem(paid):  # every launch door passes here, before anything of a launch is made
            raise shipmod.KeyRefused(f"{self.name}: its pool {paid.name}: {found}; nothing was started")
        validate_selection(selected, reader)
        reader.check_defaults(selected, self.ship.folder / 'homes' / reader.name)

    def _observe_selection(self, spec: SeatSpec | None = None, pool: Pool | None = None):
        """Reuse the normal version observation before any retirement or startup."""
        selected = spec or self.spec
        self._accept_pool(selected, pool)
        reader = self._adapter_for(selected, pool=pool) if pool is not None and self.fresh_only_reason() else (
            self._adapter_for(selected))
        if reader.private_version_home:
            shipmod.fence(self.ship)
        observed = self._check_program
        if observed is None:
            same_program = (reader.name == self.harness.name
                            and getattr(reader, 'program_pin', None) == getattr(self.harness, 'program_pin', None))
            path = self._path() if same_program else seat_program_path(self.ship, reader)
            observed = version_reading.observe(lambda: _version_in_runtime(reader, self.ship.runtime),
                                               path, self.ship.cwd_of(selected),
                                               synthetic=reader.synthetic)
        note = validate_selection(selected, reader, version=observed.version, installed=True)
        return observed, note

    def migrate(self) -> dict[str, str]:
        """Consider this seat's files in its own folder once, before anything reads their new place (seat_migration)."""
        from . import seat_migration
        return seat_migration.migrate(self.ship, self.spec, self.tmux)

    def _screened(self) -> bool:
        """A record a launch of this hand wrote while screening a pull request is still in its home: no launch of it
        resumes, whatever asked for one (a restart, a relaunch intent's finish, a failover), until the retirement
        has moved that record out (pr_screen, hand_transcripts)."""
        from . import pr_screen
        return pr_screen.screening_left(self.ship.runtime, self.name)

    def adapter_spec(self, spec: SeatSpec | None = None) -> SeatSpec:
        """The seat as its adapter is given it, at a launch and at every resume's preflight alike: with the working
        directory it runs in (ship.cwd_of: its declared cwd, else the ship's workspace), never None. One rule for
        both, so the folder a resume is checked against is the folder its launch works in."""
        spec = self.spec if spec is None else spec
        from . import remote_test  # a test seat's link is withheld here too, so a preflight expects what was launched
        spec = remote_test.decide(self.ship, spec)[0]
        return replace(spec, cwd=self.ship.cwd_of(spec))

    def _never_resumed(self) -> bool:
        """A hand takes one order at a time in a fresh context, so no launch of it ever resumes its conversation, by
        whatever path it comes: qd up, restart or relaunch, the service's relaunch, a failover or pool move, an
        alarm's or a server's recovery, a sync's relaunch. Each starts it fresh with its open messages carried."""
        return self.spec.role == 'hand'

    def fresh_only_reason(self) -> str | None:
        if self._never_resumed():
            return 'a hand starts fresh on every launch'
        if self._screened():
            return 'a record of a screened pull request is still in its home, so it would start fresh'
        return None

    def resumable(self) -> bool:
        return self.fresh_only_reason() is None

    def _up(self, resume: bool = True, *, observation=None, target: resume_target.Target | None = None) -> str:
        from . import program_rollout
        with program_rollout.launch_scope(self):
            return self._start(resume, observation=observation, target=target)

    def _start(self, resume, *, observation, target):
        from . import program_rollout
        self.planned_launch = None  # a launch that ends before its plan leaves no earlier launch's plan behind
        program_rollout.require_launch(self)
        self.migrate()
        fresh_only = self.fresh_only_reason() is not None
        resume = resume and not fresh_only
        if fresh_only:
            chosen = self._adapter_for(self.spec)
            if getattr(chosen, 'program_pin', None) != getattr(self.harness, 'program_pin', None):
                self.harness, observation = chosen, None
        self._accept_pool()
        if launchable := getattr(self.tmux, "launchable", None):
            launchable()  # a socket too long or not this user's refuses before anything of the launch is made
        from .recovery import require_clear
        require_clear(self)
        from . import write_bound
        write_bound.require_clear(self)  # a seat stopped at its write bound stays down until a person lifts it
        from . import jail_end
        if (sandbox := jail_end.held(self.trusted)) is not None:
            # The one hold every launch path meets: restart, fresh, failover, a pool move, the service's relaunch.
            raise ShipError(jail_end.words(self.name, sandbox) + "; the service's tick lifts it once they have")
        if (held := self.retiring()) is not None:
            if not isinstance(held.get("pid"), int) or process_alive(held["pid"], held.get("start")):
                raise ShipError(f"{self.name}: the program its last launch ran is still ending (pid {held.get('pid')}); "
                                "up waits for it, so nothing it writes meets the new launch")
            if not self._finish_retirement(self.launched()):
                raise ShipError(self.relaunch_refused())
        from . import start_attempt
        if holds := start_attempt.settle(self.trusted):  # every earlier start settled before anything changes
            raise ShipError(f"{self.name}{holds[0]}")  # each hold carries its own lead
        self._drop_cancelled_launch()
        previous = self.launched()
        left = self._lifecycle_pane(previous)
        if left is not None and not left.dead:
            raise ShipError(f"{self.name} is up in {left.id}; qd restart {self.name} relaunches it")
        if target is not None and not resume:
            raise ShipError(f'{self.name}: the proved conversation cannot be resumed on this launch')
        pool = self.pool
        if resume:
            if target is None:
                target = self._resume_target()
            else:
                self._require_record_route(target.record, pool, previous)
            if target is not None:
                self.require_not_refused(target)  # the one launch step every resume passes, whatever route led here
            program_rollout.require_resume(self, target)
        if self.spec.remote_control and not self.harness.remote_control:
            raise ShipError(f"{self.name}: remote_control = true, and {self.harness.name} has no Remote Control; "
                            "select a harness that offers it or drop the key")
        from . import remote_test
        # A test seat (temporary, disposable or held in another ship's runtime) launches with its remote control
        # withheld, at every start and restart, unless an agreed test's claimed grant names it in this throwaway.
        remote_spec, remote_withheld, remote_grant, remote_permitted = remote_test.decide(self.ship, self.spec)
        if self.ship.jailed(self.spec, self.pool):
            from . import sandbox  # the sandbox reads the ship and the standing orders, so it is imported here, not above

            # A jailed seat's own folder under its ship's work/ or its workspace's, or a common workspace that is its
            # ship's own work/ (the forum's shape), as declared, never through a link, before anything of the launch is
            # made (law: one-folder).
            sandbox.check_own_work(self.ship, self.name, self.spec)
        observed, effort_note = observation if observation is not None else self._observe_selection()
        shipmod.fence(self.ship)
        self.folder.mkdir(parents=True, exist_ok=True)
        trusted_files.make(self.ship.runtime, self.name)
        from . import seat_home
        # Every launch proves the home its owner's alone, 0700, before anything in it is built or read; a resume
        # expects the home its conversation was made in, and refuses one that is absent.
        seat_home.owner_only(self.home, built=target is not None)
        if left is not None and left.dead:
            self._retire_window(previous)  # the last launch's failed pane goes only with matching identity
        if self.launched() is not None:
            self._reseed_for_launch()
        prior = {item.path for item in record_owner.records(self)}
        from .harness.base import inside_home
        prior.update(path for path in self.harness.records(self.home)  # never through a link out of its home
                     if self.harness.home_variable is None or inside_home(path, self.home))
        for record in prior:
            record_owner.register(self.trusted, record, None)  # retain even untyped history before clearing a fresh pin
        records_prefix = _records_reference(self.trusted, prior)
        if self._check_opening is None:
            brief = standing.render(self.ship, self.spec)
        else:
            brief = self.folder / 'check-opening-brief.txt'
            durable.replace_file(brief, '')  # a throwaway task-only check is not a crew conversation
        ship_home = self.ship.folder / "homes" / self.harness.name
        spec = self.adapter_spec(remote_spec)  # the adapter sees the seat's real working directory, as every preflight does
        if pool.paid_by_key:
            from . import credential
            credential.drop_plain_copy(self.ship, self.harness, self.home)
        self.harness.build_home(self.home, spec, pool, ship_home if ship_home.is_dir() else None)
        (self.trusted / LOCAL_ENDPOINT_HELD).unlink(missing_ok=True)
        key_route = keyfile.route(self.harness.name, pool)
        key_file = None
        if key_route is not None:
            try:
                from .harness.key_routes import prepare_zai
                prepare_zai(self.harness.name, pool, self.home)
                keyfile.prepare_home(key_route, self.home)
                key_file = keyfile.path(self.ship.folder)
            except keyfile.KeyProblem as problem:
                raise shipmod.KeyRefused(f"{self.name}: its pool {pool.name}: {problem}") from None
        resume_id = target.id if target else None
        if resume and target is None and prior:
            self.harness.preflight_resume(spec, self.home, lambda: None)
        carriage = self._launch_carriage(resume_id)
        indexed_request = None
        if resume_id:
            from . import launch_opening
            indexed_request = launch_opening.indexed_request(self, carriage.rows, resume_id)
        # Plan after supplying the brief, while the last record is still pinned.
        if self._check_opening is not None and (resume_id or carriage.rows or carriage.carried):
            raise ShipError('task-only check needs a fresh empty carriage; no launch')
        carried = carriage.carried
        from .harness import scratch_retention
        previous_scratch = None
        if not resume_id:
            if os.path.lexists(self.trusted / scratch_retention.JOURNAL):
                previous_scratch = scratch_retention.predecessor(self)
            (self.trusted / trusted_files.RECORD).unlink(missing_ok=True)
        prepare_program_path(self.ship, synthetic=self.harness.synthetic)
        path = self._path()
        jailed = self.ship.jailed(self.spec, pool)
        from .harness import scratch as scratchmod
        scratch = scratchmod.choose(self, resume_id)

        pin = getattr(self.harness, 'program_pin', None)

        def command(opening: str | None):
            if self._check_opening is not None:
                opening = self._check_opening
            if (self._startup_input_bytes is not None and opening is not None
                    and len(opening.encode()) > self._startup_input_bytes):
                raise ShipError(f'{self.name}: launch opening exceeds its input bound')
            launch_with_record = getattr(self.harness, 'launch_with_record', None)
            if target is not None and launch_with_record is not None:
                launch = launch_with_record(spec, pool, self.home, brief, target.id, opening, target.record)
            else:
                launch = self.harness.launch(spec, pool, self.home, brief, resume_id, opening)
            if scratch is not None:
                launch = scratch.apply(launch)
            native = launch.argv[0]
            effective_path = launch.env.get('PATH', path) if jailed else path
            guard = observed.guard(native, effective_path, spec.cwd)
            version = observed.version
            note = effort_note
            if guard is None and not self.harness.synthetic:
                if (self._check_program is not None
                        or pin is not None and (observed.identity is not None or self.spec.temporary
                                                or observed.reason == version_reading.CHANGED)):
                    raise ProgramObservationChanged(f'{self.name}: executable no longer matches its version observation; no launch')
                version = None
                note = validate_selection(spec, self.harness, version=None, installed=True)
            if version_reading.program_identity(native, effective_path, spec.cwd) is None:
                raise ShipError(f"{self.name}: {native} is not on the PATH qd runs with; install it, or put it on that PATH")
            if key_route is not None:  # the launcher fills it: a launch's environment reaches tmux's and bwrap's arguments
                from .harness import key_prices
                price = launch.price or key_prices.snapshot(self.harness.name, pool)
                recorded_cost = getattr(self.harness, 'recorded_cost_snapshot', None)
                if recorded_cost is not None and (evidence := recorded_cost(pool, version)):
                    price = {**(price or {}), **evidence}
                launch = replace(launch, env={name: value for name, value in launch.env.items()
                                              if name != key_route.variable}, price=price)
            argv = list(launch.argv)
            if jailed:
                from . import sandbox  # the sandbox reads the ship and the standing orders, so it is imported here, not above

                endpoint = pool.endpoint if pool.kind == 'endpoint' else None  # its one way out, relayed in
                # The adapter verifies its pin when it selects the executable for this launch.
                pinned_program = (pin.bundle or pin.path) if pin is not None and launch.argv[0] == str(pin.path) else None
                jail = sandbox.plan(self.ship, self.name, self.folder, self.home, self.ship.cwd_of(self.spec), launch.argv[0], path,
                                    endpoint=endpoint, pool=pool, synthetic=self.harness.synthetic, pinned_program=pinned_program)
                argv = sandbox.command(jail, argv, launch.env)  # the jail starts from nothing but these
            else:
                refuse_secret_names(self.name, launch.env, pool)
            if key_route is not None:
                argv = key_launch.command(key_file, pool, key_route, launch.argv[0], argv, home=self.home,
                                          private=self.trusted, jailed=jailed)
            remote_test.require_off(self.name, launch.argv, remote_permitted, launch.env)  # the launch boundary, as built
            remote_test.require_off(self.name, argv, remote_permitted)
            return launch, argv, version, note, guard if version is not None else None

        self._launch_tmpdir = self._fresh_tmux_tmpdir()

        def words(argv: list[str], env: dict[str, str]) -> list[str]:
            return self._launch_words(argv, env, path)

        def misfit(launch: Launch, argv: list[str]) -> str | None:
            return carriagemod.misfit(words(argv, launch.env), launch.env)  # the words launch.sh hands to exec

        from . import carriage_plan, post_threads

        generation = self.folder / carriagemod.FOLDER / secrets.token_hex(12)

        def plan(force_files=False):
            try:
                if carriage.in_hand:  # a hand's fresh start: the order in hand, whole, and nothing else
                    return carriage_plan.in_hand(carriage.text, directory=generation,
                                                 limit=getattr(self.ship, 'carry_bytes', shipmod.CARRY_BYTES),
                                                 inline_limit=carriagemod.INLINE_BYTES, force_files=force_files)
                # law: context-is-cache -- only admitted self-orders are full, and only on an actual fresh conversation
                return carriage_plan.build(carriage.rows, handoff=carriage.text or '', header=carriage.header,
                                           directory=generation, limit=getattr(self.ship, 'carry_bytes', shipmod.CARRY_BYTES),
                                           inline_limit=carriagemod.INLINE_BYTES, force_files=force_files,
                                           history=carriage.history, idle=self._idle_line())
            except carriage_plan.ImpossibleBudget as error:
                raise ShipError(f'{self.name}: {error}; nothing was started or published') from None

        planned = plan()
        launch, argv, version, effort_note, executable = command(planned.opening)
        if misfit(launch, argv):
            planned = plan(force_files=True)
            launch, argv, version, effort_note, executable = command(planned.opening)
        opening = self._check_opening if self._check_opening is not None else planned.opening  # as command() takes it
        if self.opening_guard is not None:
            self.opening_guard(opening)  # before anything is published, prepared or opened
        self.planned_launch = (resume_id, opening)
        carried_file = planned.index_path
        known = {**launch.env, "QD_SHIP": str(self.ship.folder), "QD_SEAT": self.name}  # a lower bound: tmux adds its own
        if reason := carriagemod.refused(words(argv, launch.env), known):  # refused only where exec surely would
            raise ShipError(f"{self.name}: exec would refuse this launch for its size, whatever it carries: {reason}; "
                            "nothing was started")
        if planned.files:
            try:
                carriagemod.folder_of(self.folder)
                carriage_plan.publish(planned)
            except (OSError, UnicodeError, carriage_plan.ImpossibleBudget) as error:
                raise ShipError(f'{self.name}: bounded carriage could not be published ({error}); nothing was started') from None
        if scratch is not None:
            scratch.prepare(self.name)
            scratch_retention.prepared(self, scratch)
        from .harness import handoff_prefix
        program_evidence, prefix = handoff_prefix.before_start(
            self.ship, self.harness.name, argv, target, pin, previous)
        at = datetime.now(timezone.utc).isoformat()  # before the program can write a record (law: one-record)
        route = provenance.provider_route(pool)
        # One certain start (start_attempt, start_gate): the window runs only the gate, which waits; the launch record
        # is written whole; then one decision. The gate becomes the program only on this attempt's exact 'go'.
        prior_plan, next_plan = pool_plan.for_start(self, pool)
        attempt = start_attempt.begin(self.trusted, self.name, server=None, copy=str(Path(__file__).resolve().parent))
        _IN_HAND.add(attempt.id)
        try:
            self._launch_executable = executable
            remote_test.require_settings_off(self.name, self.home, remote_permitted)  # the home as prepared
            remote_test.record(remote_spec, self.folder, remote_withheld, remote_grant)
            try:
                pane = self._open_window(argv, launch.env, path, attempt=attempt)
            finally:
                self._launch_executable = None
            attempt.mark_opened(pane.id, pane.pid, process_start(pane.pid))
            launched = self._gated_launch(pane, at, pool, resume_id, argv, version, prior, launch, route,
                                          records_prefix, carried, program_evidence=program_evidence, pin=pin,
                                          handoff_prefix=prefix, indexed_request=indexed_request)
            pool_plan.stage(self, launched, prior_plan, next_plan)
            self._go(attempt, pane, launched)
        except BaseException:
            try:
                made = attempt.decide(start_attempt.CANCEL)  # before 'go': this attempt's program can never start
                if made['word'] == start_attempt.CANCEL:
                    attempt.drop_command()  # it may hold this launcher's proxy settings: gone with the start
            except Exception:
                pass  # left undecided: the next start settles it, and nothing reads its launch as live
            raise
        finally:
            _IN_HAND.discard(attempt.id)
            self._gate_interpreter = self._gate_command = None  # never kept past this attempt, whatever ended it
        if next_plan != prior_plan:
            next_plan.write(self)
        self._launch_recorded()  # on file and given its 'go': a relaunch's post admission is released here
        from . import relaunch_intent
        start_attempt.prune(self.trusted, attempt)
        (self.trusted / REFUSED_RELAUNCH).unlink(missing_ok=True)  # up again: a refused relaunch is over
        from . import brief_change
        try:
            brief_change.mark(self.ship.runtime, self.name, brief.read_text())  # this launch loads the current brief
        except OSError:
            pass  # unmarked, the next message carries the change once more: nothing is lost
        if self.spec.pool_choices:
            self.move_to(pool.name, explicit=None)
        if not relaunch_intent.one_launch(self, pool.name):
            (self.trusted / EXPLICIT).unlink(missing_ok=True)
        if resume_id:
            self.record()  # retain the resumed record's new pool boundary immediately
        # This launch's own nonce: only its acknowledgement ends the synthetic watch, never an earlier launch's.
        from .harness import synthetic_start
        self._start_nonce = synthetic_start.nonce(self.harness, launch)
        try:
            self._survives(pane.id, launch.argv[0])
        finally:
            self._start_nonce = None
        (self.trusted / ROUTE_RESUME_HELD).unlink(missing_ok=True)
        from . import override_stop  # a seat an override stopped: this started launch is its ordinary recovery
        override_stop.recovered(self.ship.runtime, self.name, launched, 'resumed' if resume_id else 'fresh')
        if launch.deferred_opening is not None:
            launched = self._deliver_opening(launched)
        attempts = post.Attempts(self.ship.runtime)
        for message in (() if launch.deferred_opening is not None else carried):
            attempt = attempts.open(message, self.name, pane.id, pane.pid, launched.at)
            attempts.close(attempt, "launch", IN_HAND_LAUNCH_DETAIL if carriage.in_hand
                           else post_threads.INDEXED_LAUNCH_DETAIL)
        if launch.deferred_opening is None and indexed_request is not None:
            from . import launch_opening
            launch_opening.receipt_indexed(self, launched, indexed_request)
        if previous_scratch is not None:
            scratch_retention.started(self, previous_scratch, launched)
        how = f"resumed {resume_id[:8]}" if resume_id else "fresh"
        carried_note = (f" · its order typed whole" if carriage.in_hand and carried else
                        f" · {len(carriage.rows)} thread{'s' if len(carriage.rows) != 1 else ''} indexed")
        if carried_file:
            carried_note += f" in {carried_file.relative_to(self.ship.runtime)}"
        jail_note = " · jailed: the operator's home hidden, the workspace writable" if jailed else ""
        notice_note = f" · {launched.notice}" if launched.notice else ""
        if launch.deferred_opening is not None and self.defer_opening:
            notice_note += " · opening deferred; ordinary delivery held until record confirmation"
        unchecked_note = f" · {effort_note}" if effort_note else ""
        if started := getattr(self, "server_started", None):
            unchecked_note += f" · {started}"
        return f"{self.name} up in {pane.id} · {self.harness.name} {launched.version or 'unknown'} · provider {providers.display(pool.provider)} · pool {pool.name} · {how}{carried_note}{jail_note}{notice_note}{unchecked_note}"

    def _deliver_opening(self, launched):
        from . import launch_opening
        if self.defer_opening:
            return launched
        return launch_opening.deliver(self, launched, readiness=self._check_opening_readiness)

    def local_endpoint_hold(self) -> str | None:
        """Read the latest startup hold against the declaration, without probing the pool."""
        if not self.spec.up:
            return None
        from . import endpoint
        try:
            data = json.loads((self.trusted / LOCAL_ENDPOINT_HELD).read_text())
            name, url = data['pool'], data['endpoint']
            pool = self.ship.pools.get(name) if name in self.spec.pools else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return f'{self.name}: startup pool hold unreadable; run qd up {self.name}'
        if pool is not None and endpoint.is_local(pool) and pool.endpoint == url:
            return f'{self.name}: pool {pool.name} unavailable; retry qd up {self.name}'
        return None

    def route_resume_hold(self) -> str | None:
        if (self.trusted / ROUTE_RESUME_HELD).exists():
            return f'{self.name}: conversation resume held; use qd fresh {self.name} to start a new conversation'
        return None

    def _require_record_route(self, record: Path | None, pool: Pool, launched: Launched | None) -> None:
        """Compare only evidence already bound to this record, including launches that have ended."""
        destination = provenance.provider_route(pool)
        zai = pool.provider == 'zai'
        from . import route_cutover

        cutover = route_cutover.first(self.ship)
        try:
            routes = list(provenance.retained_routes(self.trusted, record, cutover=cutover)) if record is not None else []
            compatible = all((route == destination and (not zai or source == pool.name))
                             or (route is None and not zai) for route, source in routes)
            current_known = (launched is None or launched.provider_route is not None or
                             (not launched.route_unproved and provenance.before_cutover(launched.at, cutover)))
            if routes and compatible and current_known and (not zai or all(route for route, _ in routes)):
                return
        except (OSError, ValueError, AttributeError):
            pass  # an unreadable journal cannot prove equality
        if self.session.human and not (hold := self.trusted / ROUTE_RESUME_HELD).exists():
            durable.replace_file(hold, 'conversation resume held\n')
        raise resume_target.Unproved(self.name, "the existing conversation's provider route could not be proved",
                                     launch=launched, pool=pool.name)

    def _failed_launch_without_record(self, launched: Launched, pinned: Path) -> bool:
        """An exact dead pane that never had a conversation can be retried fresh."""
        if (launched.start is not None or launched.resume is not None or launched.records_before
                or self.tmux is None or self.harness.home_variable is None or os.path.lexists(pinned)):
            return False
        pane = self._lifecycle_pane(launched)
        if pane is None or not pane.dead:
            return False
        try:
            return not self.harness.records(self.home) and not os.path.lexists(pinned)
        except (OSError, ValueError):
            return False

    def _resume_target(self, pool: Pool | None = None) -> resume_target.Target | None:
        from .record_location import retired
        pinned = self.trusted / trusted_files.RECORD
        launched = self.launched()
        saved = None
        try:
            if pinned.is_file():
                saved = Path(pinned.read_text().strip())
                if retired(saved):
                    raise resume_target.Unproved(self.name, 'the conversation is retired', launch=launched)
            record = self.record()
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            record = None
        if record is None and saved is not None:
            owner = record_owner.lookup_reader(self, saved)
            if owner is not None and owner != self.harness.name:
                return None  # the selected program cannot resume a different program's record
        if record is not None or saved is not None:
            self._require_record_route(record or saved, pool if pool is not None else self.pool, launched)
        elif launched is not None and launched.route_unproved:
            if self._failed_launch_without_record(launched, pinned):
                return None
            self._require_record_route(None, pool if pool is not None else self.pool, launched)
        try:
            identity = resume_target.identify(self.harness, record) if record is not None else None
            if self.launched() != launched or (launched is not None and launched.resume and identity != launched.resume):
                return None
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            return None
        return resume_target.Target(identity, record) if identity is not None else None

    def _require_resume(self, spec: SeatSpec | None = None, *, pool: str | None = None,
                        expected: resume_target.Target | None = None) -> resume_target.Target:
        launched = self.launched()
        if self.resumable():
            from . import seat_home
            try:
                seat_home.require_built(self.home)  # read only: the launch that follows mends it
            except seat_home.Absent:
                raise resume_target.Unproved(self.name, f'its seat home {self.home} is absent',
                                             launch=launched) from None
        target = None
        if self.resumable():
            target = self._resume_target() if pool is None else self._resume_target(self.ship.pool(pool))
            from . import program_rollout
            program_rollout.require_resume(self, target, program=spec.harness if spec is not None else None)
        if target is None or (expected is not None and target != expected):
            raise resume_target.Unproved(self.name, launch=launched)
        self.require_not_refused(target)  # before any route ends the old program or records a destination
        self.harness.preflight_resume(self.adapter_spec(spec), self.home, lambda: target.id)
        return target

    def require_not_refused(self, target: resume_target.Target) -> None:
        """Hold a launch that would continue a conversation its provider refused (refusal.resume_hold), raising
        resume_target.Refused. One reading per record state: a route that proved it before ending anything does not
        read the same unchanged record again at the launch."""
        from . import refusal
        from .harness.base import record_fingerprint
        try:
            stamp = (target, record_fingerprint(target.record),
                     record_fingerprint(refusal.path(self.ship.runtime, self.name)))
        except OSError:
            stamp = None
        if stamp is not None and getattr(self, '_refusal_cleared', None) == stamp:
            return
        if (reason := refusal.resume_hold(self, target.record)) is not None:
            raise resume_target.Refused(reason)
        self._refusal_cleared = stamp

    def resume_refused(self) -> str | None:
        """Why a resume of the seat's joined conversation would be held for a refusal; None where it would not, or where
        no conversation is joined (a resume's own proof then decides). Read only, for a route's decision before its act."""
        try:
            record = self.record()
        except (OSError, ValueError, ShipError):
            record = None
        if record is None:
            return None
        from . import refusal
        return refusal.resume_hold(self, record)

    def first_message(self, *, resume_id: str | None = None) -> tuple[str | None, list[post.Message]]:
        """Preview the policy-bounded first message without publishing its files."""
        from . import carriage_plan
        carriage = self.carriage_preview(resume_id=resume_id)
        if carriage.in_hand:
            planned = carriage_plan.in_hand(carriage.text, directory=self.folder / carriagemod.FOLDER / 'preview',
                                            limit=getattr(self.ship, 'carry_bytes', shipmod.CARRY_BYTES))
            return planned.opening, carriage.carried
        planned = carriage_plan.build(carriage.rows, handoff=carriage.text or '', header=carriage.header,
                                      directory=self.folder / carriagemod.FOLDER / 'preview',
                                      limit=getattr(self.ship, 'carry_bytes', shipmod.CARRY_BYTES),
                                      history=carriage.history, idle=self._idle_line())
        return planned.opening, carriage.carried

    def _idle_line(self) -> str:
        """A hand's opening with nothing open ends with this line: it runs no command and waits for an order."""
        return carriagemod.HAND_IDLE if self.spec.role == 'hand' else ''

    def _launch_carriage(self, resume_id):
        from . import program_rollout
        if resume_id is not None and program_rollout.restarting(self):
            return carriagemod.Carriage(None, [])
        return self.carriage(resume_id=resume_id, brief_at=datetime.now(timezone.utc))

    def carriage_preview(self, *, resume_id: str | None = None, brief_at=None, journal=_LIVE, hold=_LIVE
                         ) -> carriagemod.Carriage:
        """The carriage decision without claiming a reading or publishing a file."""
        return self.carriage(resume_id=resume_id, brief_at=brief_at, journal=journal, hold=hold, claim=False)

    def carriage(self, *, resume_id: str | None = None, brief_at=None, journal=_LIVE, hold=_LIVE,
                 claim: bool = True) -> carriagemod.Carriage:
        """Index incoming work and outgoing waits; a fresh start includes the newest eligible handoff in full.

        Closed obligations never return through unread or unconfirmed transport
        history. Answers below this recipient's reported order are settled too;
        other unread answers and reports still arrive as before.
        """
        from . import post_reads, refusal, thread_context, post_threads
        from .pr_screen import held as screening

        if screening(self.ship.runtime, self.name):
            # A launch the pull-request screen starts sits beside an outsider's text: it gets its brief and, once
            # typed, the screen's own instruction, and nothing else of the post. No index line, no message id, no
            # handoff, no notice history. A hand screens only with no open order of its own; an unreadable hold
            # counts as one. The hand's next ordinary start, once the hold is released, carries its index again.
            return carriagemod.Carriage(None, [])  # no first message at all: the native brief still loads
        with post.admission(self.ship.runtime, self.name):
            # law: context-is-cache -- what the seat printed whole with qd thread is receipted here, by this unjailed
            # qd, before the index is built, so a reading made before this launch is dated before it.
            # A preview takes the same lock and claims nothing. The claim reads the post on its own, as before.
            claimed = post.Store(self.ship.runtime) if claim else None
            if claimed is not None:
                try:
                    post_reads.take(self.ship.runtime, self.name, lambda: (
                        message.id for message in claimed.all() if self.name in (message.sender, message.to)))
                except Exception as error:  # a claim never stops a launch: the index is built without it
                    post_reads.refused(self.ship.runtime, self.name, f'taking its claim failed ({error!r})')
            # Without a lent pair the claim's own Store is the cold reader, with its ordinary checks on each access.
            store, attempts = _post_readers(self, cold=claimed)
            chosen = self._carry_selection(store, attempts, resume_id, brief_at)
            refused, history, latest, queued, outstanding = (chosen.refused, chosen.history, chosen.latest,
                                                             chosen.queued, chosen.outstanding)
            extra, consumed, settled, selection = chosen.extra, chosen.consumed, chosen.settled, chosen.selection
            messages = store.all()
            sent = tuple(message for message in messages
                         if message.sender == self.name and message.to != self.name and store.is_open(message))
            pending_messages = tuple(message for message in extra if message.id not in consumed)
            delivered = {attempt.message for attempt in history if attempt.result in ('delivered', 'watch')}
            queued_ids = {message.id for message in queued}
            unconfirmed = tuple(message for message in store.for_seat(self.name)
                                if message.kind != 'ack' and outstanding(message)
                                and message.id not in consumed and message.id not in delivered
                                and not ((attempt := latest.get(message.id)) is not None
                                         and attempt.result == 'queued' and message.id not in queued_ids))
            if self.spec.role == 'hand' and not resume_id:
                # law: context-is-cache -- a hand's fresh start carries the order in hand, typed whole, and nothing
                # else: no index, no handoff, no earlier thread, no notice history. It holds one order at a time:
                # its oldest open order or question, with that order's own conversation so far, in thread order.
                return self._in_hand(store, messages, refused)
            rows = post_threads.index_rows(store, selection.roots, (*pending_messages, *unconfirmed), refused, sent,
                                           seat=self.name)
        handoff = reply = None
        if not resume_id:
            # Open roots are ordered by timestamp and id. Refused bodies stay out of the opening.
            bound = getattr(self, 'bound_handoff', None)
            excluded = refused
            if bound is None and not self._staged_handoff:
                # A start with no handoff of its own carries the ending conversation's proved reply to its
                # compaction request, marked or not, or none; never an older order in its place, nor another
                # generation's compaction reply as the ordinary choice (compaction.current_reply).
                from . import compaction
                journal_arg = compaction.LIVE if journal is _LIVE else journal
                hold_arg = compaction.LIVE if hold is _LIVE else hold
                reply = compaction.current_reply(self, store, selection.roots, refused,
                                                 journal=journal_arg, hold=hold_arg)
                excluded = set(refused) | reply.excluded
            if reply is not None and reply.required:
                handoff = reply.handoff
            elif self._staged_handoff:
                # A staged start carries the very handoff its proof named (fresh_handoff), never a newer self-order in
                # its place; one that is not open to carry is refused below and nothing starts. With none proved it
                # carries none, and its opening names the missing handoff.
                handoff = next((message for message in selection.roots
                                if message.id == bound and message.id not in excluded), None)
            elif getattr(self, '_historical_handoff', False):
                handoff = self._historical_reply(store, selection.roots, excluded)
            else:
                handoff = self._newest_self_order(selection.roots, excluded,
                                                 prefer_marked=bound is None and not self._staged_handoff)
            if bound not in (None, handoff and handoff.id):
                raise ShipError(f'{self.name}: its bound handoff {bound} is not open to carry; not started')
        carried = list({message.id: message for message in (*selection.roots, *pending_messages)
                        if message.id not in refused}.values())
        header = post.briefed_header(self.name, self.spec.role, list(selection.roots))
        if staged := getattr(self, 'staged_notices', ()):  # a refresh's notices for the seat it starts (handoff_refresh)
            header = '\n'.join([header, *(f'qd > {line}' for line in staged)])
        if handoff is None and reply is not None and reply.note:
            header = f'{header}\nqd > no handoff carried: {reply.note}'
        elif handoff is None and self._staged_handoff and (missing := getattr(self, 'missing_handoff', None)):
            header = f'{header}\nqd > no handoff carried: {missing}'
        from .post_notices import summary
        return carriagemod.Carriage(post.typed([handoff], whole=True) if handoff else None, carried, header, rows,
                                   summary(settled))

    def _carry_selection(self, store, attempts, resume_id=None, brief_at=None):
        """The open messages a launch carries, as the carriage reads them: the same list, order and refused rule
        for the carriage itself and for anyone who must know its handoff before a start (handoff_refresh)."""
        from . import refusal, thread_context
        from types import SimpleNamespace
        try:
            refused = refusal.excluded(self.ship.runtime, self.name)
        except refusal.JournalError as error:
            raise ShipError(f"{self.name}: {error}; inspect it before a launch carries anything") from None
        history = [attempt for attempt in attempts.all() if attempt.seat == self.name]
        latest = {attempt.message: attempt for attempt in history}
        unread = attempts.undelivered(store, self.name, results={key: value.result for key, value in latest.items()}, for_launch=True)
        queued = self._queued_unread(store, attempts)
        def outstanding(message):
            # law: open-until-closed -- a missing receipt cannot reopen completed work.
            return message.kind not in ('order', 'question') or store.is_open(message)

        extra = [message for message in (*unread, *queued) if outstanding(message)]
        # A message a launch carried as an index line alone leaves the index once the seat has printed it whole
        # after that launch: a reading before it belongs to a conversation this one does not hold.
        indexed: dict = {}
        for attempt in history:
            if attempt.result == 'launch':
                indexed[attempt.message] = max(indexed.get(attempt.message, attempt.when), attempt.when)
        consumed = (self._consumed_messages(store, attempts, resume_id, refused)
                    | store.read_ids(self.name, after=indexed))
        settled = store.settled_notices(self.name, brief_at=brief_at)
        consumed |= settled.keys()
        from .pr_screen import spent_instructions  # a screen's instruction never comes back at a launch
        consumed |= spent_instructions(self.ship.runtime, self.name, store)
        consumed |= thread_context.closed_order_answers(store, self.name)
        consumed |= frozenset(message.id for message in store.for_seat(self.name)
                              if message.obligation and not store.is_open(message))
        selection = thread_context.select(store, self.name, extra, consumed=consumed, excluded=refused)
        return SimpleNamespace(refused=refused, history=history, latest=latest, queued=queued, outstanding=outstanding,
                               extra=extra, consumed=consumed, settled=settled, selection=selection)

    def _newest_self_order(self, roots, refused, *, prefer_marked=False):
        """Choose among open self-orders whose bodies may appear in the opening."""
        newest = None
        for message in reversed(roots):
            if message.kind != 'order' or message.sender != self.name or message.id in refused:
                continue
            if not prefer_marked or post.marked_handoff(self.ship.runtime, message):
                return message
            if newest is None:
                newest = message
        return newest

    def _historical_reply(self, store, roots, excluded):
        """An old reply may supply context, never authority. Leave ordinary self-orders in the index."""
        from . import handoff_refresh, subscription_break
        for order in reversed(roots):
            if order.kind != 'order' or order.sender != self.name or order.to != self.name or order.id in excluded:
                continue
            if post.successor_only(self.ship.runtime, store, order):
                return order
            if order.re:
                request = subscription_break.reference(store, order.re)
                if request and (request.kind, request.to, request.subject) == ('order', self.name, handoff_refresh.SUBJECT):
                    return order

    def newest_handoff(self, store=None, attempts=None):
        """Read-only selection for a request-bound start. The service can pass its warm post and attempt readers."""
        store = post.Store(self.ship.runtime) if store is None else store
        attempts = post.Attempts(self.ship.runtime) if attempts is None else attempts
        chosen = self._carry_selection(store, attempts)
        return self._newest_self_order(chosen.selection.roots, chosen.refused)

    def _in_hand(self, store: post.Store, messages: list[post.Message], refused) -> carriagemod.Carriage:
        """The order in hand and its conversation, excluding acknowledgments, refusals and marked handoffs."""
        from .hand_door import order_in_hand  # the door holds by this same reading
        from .post_threads import _descends
        order = order_in_hand(store, self.name, refused)
        if order is None:
            return carriagemod.Carriage(None, [], in_hand=True)
        by_id = {message.id: message for message in messages}
        below = [message for message in messages
                 if message.id not in refused and message.kind != 'ack'
                 and self.name in (message.sender, message.to) and _descends(message, {order.id}, by_id)
                 and not post.marked_handoff(self.ship.runtime, message)]
        in_hand = [order, *sorted(below, key=lambda message: (message.at, message.id))]
        carried = [message for message in in_hand if message.to == self.name]
        return carriagemod.Carriage(post.typed(in_hand), carried, in_hand=True)

    def _consumed_messages(self, store: post.Store, attempts: post.Attempts, resume_id: str | None,
                           excluded: frozenset[str]) -> frozenset[str]:
        from . import thread_context

        if not resume_id or (record := self.record()) is None:
            return frozenset()
        try:
            if (record_owner.pinned_reader(self, record) != self.spec.harness
                    or self.harness.session_id(record) != resume_id):
                return frozenset()
            consumed = thread_context.consumed_ids(store, self.name, self.spec.role, self.harness.inputs(record),
                                                   excluded=excluded)
        except (OSError, ValueError, TypeError, AttributeError):
            return frozenset()  # unknown consumption can never suppress amended work
        unacted = {message for message, result in attempts.last_results(self.name).items() if result == 'unacted'}
        return consumed - unacted  # retain the existing next-start carriage of proved unacted input

    def _queued_unread(self, store: post.Store, attempts: post.Attempts) -> list[post.Message]:
        """Carry queued messages whose exact input has not been consumed since their latest attempt."""
        latest = {a.message: a for a in attempts.all() if a.seat == self.name}
        queued = [m for m in store.for_seat(self.name) if m.id in latest and latest[m.id].result == "queued"]
        if not queued:
            return []
        owned = record_owner.records(self)
        unread = []
        for message in queued:
            consumed = False
            for item in owned:
                if item.reader is None:
                    continue
                try:
                    if input_receipt.confirmed(item.reader, item.path, post.delivered_forms(message), latest[message.id].receipt_since) == "delivered":
                        consumed = True
                        break
                except OSError:
                    continue
            if not consumed:
                unread.append(message)
        return unread

    def _path(self) -> str:
        return seat_program_path(self.ship, self.harness)

    @property
    def _tmux_tmpdirs(self) -> Path:
        """Where each launch's private TMUX_TMPDIR is made: a folder of the seat's own, mode 700."""
        return self.folder / "tmux"

    def _fresh_tmux_tmpdir(self) -> Path:
        """A new empty private folder for this launch's TMUX_TMPDIR, so a bare tmux in the seat reaches no
        server, not even one an earlier launch started there. Earlier launches' folders go only when empty."""
        base = self._tmux_tmpdirs
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_private_folder(base)
        for earlier in base.iterdir():
            if earlier.is_dir() and not earlier.is_symlink():
                for folder in (earlier / f"tmux-{os.getuid()}", earlier):
                    try:
                        folder.rmdir()  # never a socket or a file: an earlier launch's server keeps its folder
                    except FileNotFoundError:
                        continue
                    except OSError:
                        break
        # Mode 700, made by this launch alone. Where the ship's folder is so deep that a socket in it would be
        # too long, a bare tmux there fails with "File name too long" and reaches no server at all.
        return Path(tempfile.mkdtemp(prefix="l", dir=base))

    def _launch_words(self, argv: list[str], env: dict[str, str], path: str) -> list[str]:
        """This launch's exec words: its fresh private TMUX_TMPDIR, the server it runs on, every adapter's
        session marks removed but the ones the seat's own adapter sets in ``env``, and the variables the seat's
        own adapter removes from its launch."""
        markers = [name for name in harnesses.inherited_markers() if name not in env]
        markers += [name for name in self.harness.launch_unset if name not in env and name not in markers]
        if getattr(self, "_launch_tmpdir", None) is None:
            self._launch_tmpdir = self._fresh_tmux_tmpdir()  # set afresh by every up; made here only for another path
        return launch_words(path, argv, socket=self._socket_for_seat(), tmux_tmpdir=self._launch_tmpdir, markers=markers,
                            qd_command=self.ship.runtime / 'bin/qd')

    def _socket_for_seat(self) -> str | None:
        """What QD_TMUX_SOCKET tells qd inside the seat: the server it runs on, by its path. A seat launched on
        tmux's default server, before its ship moved to its own, is told that server, explicitly. A jailed
        seat is told none: tmux stays out of its reach."""
        if self.ship.jailed(self.spec, self.pool):
            return None
        socket = getattr(self.tmux, "socket", None)
        return socket if socket and Path(socket).is_absolute() else None

    def _drop_cancelled_launch(self) -> None:
        """A launch record left by a start whose 'cancel' won: its gate never ran the program, so the record of that
        exact pane, pid and start goes, and that gate's window too, by its pid, never another's."""
        from . import start_attempt
        newest = start_attempt.latest(self.trusted)
        if newest is None:
            return
        made, opened = newest.decision(), newest.opened()
        if made is None or made['word'] != start_attempt.CANCEL or opened is None:
            return
        try:
            launched = self._read_launched()  # launched() refuses this very record: read it as it stands
        except LaunchUnreadable:
            return
        if launched is None:
            return
        if (launched.pane, launched.pid, launched.start) != (opened['pane'], opened['pid'], opened['start']):
            return  # another launch's record: read as ever
        (self.trusted / trusted_files.LAUNCH).unlink(missing_ok=True)
        provenance.launch_route_path(self.trusted, launched).unlink(missing_ok=True)
        if self.tmux is not None and self.tmux.pane(launched.pane) is not None:
            try:
                self.tmux.kill_window(launched.pane, expected_pid=launched.pid)
            except TmuxError:
                pass  # a pane that is not that gate's any more is left as it is

    def _gated_launch(self, pane, at, pool, resume_id, argv, version, prior, launch, route, records_prefix,
                      carried, *, program_evidence=None, pin=None, handoff_prefix=None,
                      indexed_request=None) -> Launched:
        """The launch record of the gate's pane, written whole before its decision."""
        from . import program_rollout, relaunch_intent
        selected = relaunch_intent.explicit_pool(self, pool.name) if pool.paid_by_key else None
        launched = Launched(pane.id, pane.pid, at, pool.name, resume_id, argv, version, self.spec.harness,
                            sorted(map(str, prior)), launch.price, launch.recovery, notice=launch.notice,
                            start=process_start(pane.pid), pool_selected=selected, provider_route=route,
                            records_prefix=records_prefix, program_evidence=program_evidence,
                            release_artifact=program_rollout.launch_artifact(self), handoff_prefix=handoff_prefix)
        if launch.deferred_opening is not None:
            from . import launch_opening
            try:
                launch_opening.prepare(self, launched, launch.deferred_opening, carried=carried,
                                       indexed_request=getattr(indexed_request, 'id', None))
            finally:
                # Even failed journal publication leaves the live pane owned,
                # with a missing-journal hold rather than an unrecorded program.
                launched.write(self.trusted / trusted_files.LAUNCH, at_gate=True)
        else:
            launched.write(self.trusted / trusted_files.LAUNCH, at_gate=True)
        if getattr(pin, 'trial', None) is not None:
            from .harness.claude_trial_proof import note_launch
            note_launch(self, launched, pin)
        return launched

    def _go(self, attempt, pane, launched: Launched) -> None:
        """This attempt's one decision, 'go', naming the launch on file by its digest with the gate's exact pane, pid
        and start. If 'cancel' won (the gate gave up first), the program never starts: its launch record goes."""
        from . import start_attempt
        own = start_attempt.launch_digest(self.trusted)
        if launched.start is None or own is None:
            raise ShipError(f'{self.name}: its start cannot be checked; nothing was started')
        interpreter, command = getattr(self, '_gate_interpreter', None), getattr(self, '_gate_command', None)
        self._gate_interpreter = self._gate_command = None  # the command holds the launch's environment and brief
        if interpreter is not None and command is not None:
            from . import launch_stages
            launch_stages.record(self, pane, launched, interpreter, command)  # before its gate's 'go'
        selection = getattr(self, '_queued_subscription', None)
        if selection is not None:
            selection.before_go(self, attempt, launched, own)
        made = attempt.decide(start_attempt.GO, dict(launch=own, pane=pane.id, pid=pane.pid, start=launched.start,
                                                      at=launched.at, boot=start_attempt.boot_id()))
        if made['word'] != start_attempt.GO:
            if start_attempt.launch_digest(self.trusted) == own:
                (self.trusted / trusted_files.LAUNCH).unlink(missing_ok=True)
            raise ShipError(f'{self.name}{start_attempt.CANCELLED}')

    def _open_window(self, argv: list[str], env: dict[str, str], path: str, *, attempt=None) -> Pane:
        self.server_started = None  # where this launch started the ship's own tmux server, if it did
        from . import disposable_lease
        disposable_lease.require_armed(self.ship, f"{self.name}'s launch")
        session = self.session
        ship_env = {"QD_SHIP": str(self.ship.folder)}
        ship_server = getattr(self.tmux, "ship", False)
        if split := (self.tmux.split(self.ship) if ship_server else []):
            raise ShipError(f"this ship runs in two places: {', '.join(split)}, and also on its own server "
                            f"{self.tmux.socket}; nothing was started. qd down, then qd up, puts it in one")
        if self.tmux.has_session(session.title):
            owner = self.tmux.session_environment(session.title, "QD_SHIP")
            if owner != str(self.ship.folder):
                raise ShipError(f"tmux session {session.title!r} belongs to {owner or 'another server user'}; "
                                f"give this ship's session another title")
        else:
            options = {}
            if ship_server:
                self.tmux.started_server = None  # this launch's own start of the ship's server, and no earlier one
                if not (self.tmux.legacy or session.human):
                    options["default_size"] = CREW_DEFAULT_SIZE
            self.tmux.new_session(session.title, env=ship_env, **options)
            self.server_started = getattr(self.tmux, "started_server", None)
            status = shlex.join([str(qd_bin() / "qd"), "--ship", str(self.ship.folder), "status", "--line"])
            self.tmux.status_line(session.title, status)
            with suppress(TmuxError, OSError):
                self.tmux.session_label(session.title, self.ship.folder)
        disposable_lease.pin_server(self.ship, self.tmux)  # a throwaway's server, by its exact identity, before a pane
        from .jail_environment import without_refused

        env = without_refused({**env, **ship_env, "QD_SEAT": self.name})  # a refused name reaches no pane
        cwd = self.ship.cwd_of(self.spec)
        if not cwd.is_dir():
            raise ShipError(f"{self.name}: working directory {cwd} does not exist; qd creates nothing outside its folder")  # law: one-folder
        # tmux runs it as the operator: kept where no jail reaches, and written through a temporary renamed over the
        # name, so a link at the name is replaced, never followed.
        script = trusted_files.make(self.ship.runtime, self.name) / trusted_files.LAUNCH_SCRIPT
        if attempt is None:
            prepare_program_path(self.ship, synthetic=self.harness.synthetic)
            words = self._launch_words(argv, env, path)
        else:  # the gate alone, which execs the words its attempt holds only on that attempt's exact 'go'
            self._gate_command = gate_command(self._launch_words(argv, env, path),  # these words, these alone
                                              jailed=self.ship.jailed(self.spec, self.pool),
                                              executable=getattr(self, '_launch_executable', None))
            attempt.write_command(self._gate_command)
            from . import start_gate
            words = [sys.executable, '-I', str(Path(start_gate.__file__).resolve()), str(attempt.path)]
            self._gate_interpreter = words[0]  # the gate's own interpreter, as this launch writes it (launch_stages)
            # Each attempt's window runs a script only that attempt wrote, in its own new folder: a window whose shell
            # reads its script late, after its start was cut and the next start began, still runs its own gate,
            # which finds its own 'cancel'. One script for the seat would hand it the next attempt's gate instead,
            # which refuses that attempt's 'go' and drops its command, so the new program never starts.
            script = attempt.path / trusted_files.LAUNCH_SCRIPT
        if attempt is None:
            durable.replace_file(script, launch_script(self.name, words))
        else:
            attempt.write_script(launch_script(self.name, words))
        window = {"window_size": session.window_size} if session.window_size is not None else {}
        return self.tmux.new_window(session.title, self.spec.display, cwd, ["sh", str(script)], env,
                                    retain_clean_exit=not self.spec.temporary, **window)

    def _survives(self, pane_id: str, program: str, seconds: float = 0.5) -> None:
        """A program that exits as soon as it starts is a refusal, not an "up"; its pane stays for a look.

        A real program, or a launch without a synthetic startup nonce, is watched for ``seconds`` as ever. A cooperating
        synthetic launch is watched until it acknowledges this launch's own nonce and tmux shows its whole first
        frame (harness/synthetic_start), so that up and restart never return with a blank pane on a slow machine.
        Past the harness's start_seconds without that proof it fails in words, never taken as ready. No hold of
        what follows is changed."""
        nonce = getattr(self, '_start_nonce', None)
        if nonce:
            return Seat._synthetic_starts(self, pane_id, program, nonce)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(0.01 if self.harness.synthetic else 0.05)
            pane = self.tmux.pane(pane_id)
            if pane is not None and pane.dead:
                _died_at_once(self, pane, pane_id, program)
            if pane is not None and self.harness.synthetic and self.harness.synthetic_ready(self.home):
                return

    def _synthetic_starts(self, pane_id: str, program: str, nonce: str) -> None:
        """An opted-in synthetic launch: watched until its own nonce and a whole frame show, or it dies, or the bound
        passes, when it fails in words. A capture that cannot be read is no frame yet, and is read again."""
        from .harness import synthetic_start
        bound = self.harness.start_seconds
        deadline = time.monotonic() + bound
        while time.monotonic() < deadline:
            time.sleep(0.01)
            pane = self.tmux.pane(pane_id)
            if pane is not None and pane.dead:
                _died_at_once(self, pane, pane_id, program)
            if pane is None or not synthetic_start.acknowledged(self.home, nonce):
                continue
            try:
                text = self.tmux.capture(pane_id)
            except (OSError, TmuxError):
                continue
            if synthetic_start.frame_complete(self.harness, text):
                return
        raise ShipError(f"{self.name}: {program} did not show that it had started within "
                        f"{bound:g} s; its pane stays for a look, and qd up {self.name} "
                        f"tries again")

    def down(self, *, caller=None, override: str | None = None, cleared_by: str | None = None,
             handoff: str | None = None) -> str:
        """End this seat. ``caller`` (caller_seat.Caller) is who asked through qd down: a seat's or an unproved
        caller's down of this seat while it is live and holds a handoff from its current launch is refused, before
        its relaunch intent is cleared (``cleared_by``) or its compaction readiness disarmed, unless a systems seat
        gives ``override`` (override_stop). ``handoff``, given with ``override`` alone, names the reply that stop is
        made to keep for the fresh start that follows: where that reply is not the one the stop's selection keeps,
        the down is refused before anything changes, and again at its last check before the seat ends. The
        operator's own down, and every internal one (caller None), are as ever."""
        guarded = caller is not None and caller.kind != 'terminal'
        self.override_act = None  # this call's own act, read by its caller (qd down's result): never another's
        if handoff is not None and override is None:
            raise ShipError('--handoff names the reply an --override stop keeps, and is given with --override alone; '
                            'nothing was ended')
        if override is not None:
            from . import override_stop
            override = override_stop.reason(override)
            spec = self.ship.seats.get(caller.name) if guarded and caller.kind == 'seat' else None
            if spec is None or spec.role != 'systems':
                raise ShipError('only a systems seat of this ship may stop a seat with --override; nothing was ended')
        with self._lifecycle(wait=True, disarm=False), ExitStack() as owned:
            guard = None
            if guarded:
                guard = self._down_guard_under_claim(owned, caller, override, handoff)
            acting = guard is not None and guard.get('act') is not None
            if acting:
                self.override_act = guard['act']  # under the claim: the act this stop recorded or continued
            # Until the stop is certain, every reply stays as this override found it: a reservation its own disarm
            # releases is given back if the stop defers, fails or ends unknown (_give_back_reservation).
            found_reserved = self._valid_reservation() if acting else None
            certain = False
            try:
                if cleared_by is not None:
                    from . import relaunch_intent
                    relaunch_intent.clear(self.ship.runtime, self.name, cleared_by)
                self._disarm_compaction()  # reentrant under the admission the guard owns
                from . import seat_migration
                if (lifted := seat_migration.close_unconfirmed(self.ship, self.name, self.tmux)) is not None:
                    return lifted  # a person's down on a seat its files move held: its own window alone
                cancelled = self._cancel_undecided_start() or getattr(self, '_start_cancelled', False)
                self._down_guard = guard
                try:
                    proof = self._down()
                except BaseException as error:
                    if acting:
                        from . import override_stop
                        override_stop.ended(self.ship.runtime, self.name, guard['act'],
                                            'failed', (str(error).splitlines() or [type(error).__name__])[0][:200])
                    raise
                finally:
                    self._down_guard = None
                if acting:
                    certain = self._override_outcome(guard, proof)
            finally:
                if acting and not certain:
                    self._give_back_reservation(found_reserved)
            (self.trusted / LOCAL_ENDPOINT_HELD).unlink(missing_ok=True)
            from . import start_attempt
            return (f'{self.name}{start_attempt.CANCELLED}\n{proof}' if cancelled
                    else proof)

    def _down_guard_under_claim(self, owned, caller, override, handoff=None) -> dict | None:
        """Under the lifecycle claim and this seat's own post admission, before anything changes: read whether the
        live seat holds a handoff from its current launch. With one (or with a reading that cannot tell) and no
        override, refuse with the fresh start's own reason; with an override, record the act and void what was found
        before anything else. With HANDOFF named, refuse unless the stop's selection keeps exactly that reply, before
        the act is recorded. Returns the binding the last check in _end_down compares, or None for a seat not live."""
        from . import override_stop, ship_locks
        launched = self.launched()
        pane = self.pane()
        if launched is None or pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid):
            if override is not None:
                raise ShipError(f'{self.name} is not live; --override stops a live seat alone, and qd down '
                                f'{self.name} retires what is left. Nothing was ended.')
            return None  # a stopped seat: its recovery is ordinary, as ever
        try:
            owned.enter_context(post.own_admission(self.ship.runtime, self.name))
        except ship_locks.Busy:
            raise TransitionBusy(BUSY_WORDS.format(seat=self.name)) from None
        identity = dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start)
        try:
            found, uncertain = self.current_handoffs(launched), None
        except (OSError, ValueError, TypeError, KeyError, ShipError) as error:
            found, uncertain = set(), (str(error).splitlines() or ['unreadable'])[0]
        if not found and uncertain is None:
            if override is not None:
                raise ShipError(f'{self.name} holds no handoff from its current launch; qd down {self.name} '
                                'stops it without --override. Nothing was ended.')
            return dict(launch=identity, found=set(), act=None)
        if override is None:
            raise ShipError(self._down_refusal(uncertain))
        if uncertain is not None:
            found |= self._open_own_orders()  # void every open order to itself as well, since none can be told apart
        from . import handoff_refresh
        preserved, request = (None, None)
        indexed = []
        unkept = handoff_refresh.KEEP_UNREADABLE
        if uncertain is None:
            preserved, request, unkept = handoff_refresh.preserved_selection(self, found)
            if preserved is None:
                # The reservation may already name nothing: a cut-short attempt disarmed it, or a later
                # proof replaced it. The act of this launch still names the reply that attempt proved.
                # The hold's current publication is kept when the selection still accepts that reply.
                # One ruled out before the selection is not brought back. Missing evidence raises here,
                # so the stop is held instead of voiding that reply or keeping an older one.
                preserved, request = handoff_refresh.published_keep(self, self._published_handoff(), found)
            if preserved is None:
                # A retry after disarm, when the publication itself cannot be selected. The reply that act
                # kept still counts when its publication and the record agree, and the selection still accepts it.
                previous = override_stop.load(self.ship.runtime, self.name)
                act = previous['acts'][-1] if previous and previous['acts'] else None
                if (act is not None and act.get('recovery') is None and act['launch'] == identity
                        and act['state'] != 'superseded'):
                    for item in act.get('preserved') or []:
                        preserved, request = handoff_refresh.published_keep(self, item, found)
                        if preserved is not None:
                            break
            if preserved is not None and request is not None:
                try:
                    store = post.Store(self.ship.runtime)
                    if handoff_refresh.resume_carried(self, launched, store.get(request), store.get(preserved)):
                        indexed = [request]
                except (OSError, ValueError, TypeError, KeyError, ShipError):
                    indexed = []  # the reply can still be kept; carriage proves the index from the attempt itself
        if preserved is not None and handoff is None:
            # The selection leaves a later turn to the publication's own proof: read it here too, so that the act
            # never names as kept a reply already stale. Evidence that cannot be read is left to the last check
            # before the seat ends, which holds the stop in its own words.
            try:
                current = handoff_refresh.still_current(self, preserved)
            except ShipError:
                current = True
            if not current:
                preserved, request, indexed, unkept = None, None, [], handoff_refresh.KEEP_NOT_CURRENT
        if preserved is not None:
            unkept = None
        named = None
        if handoff is not None:
            named = self._named_keep(handoff, found, launched, preserved, unkept)  # refuses: nothing has changed
        act = override_stop.begin(self.ship.runtime, self.name, caller=caller.name, why=override,
                                  launch=identity, handoffs=found,
                                  preserved=() if preserved is None else (preserved,), indexed=indexed, unkept=unkept)
        override_stop.tell_captain(self.ship, self.name, act)
        # No hold is cancelled here: a reply's hold ends only once the stop is certain (_override_outcome), so a stop
        # deferred or failed after this point leaves every hold as it found it.
        return dict(launch=identity, found=found, act=act['id'], preserved=preserved, named=named)

    def _named_keep(self, handoff, found, launched, preserved, unkept) -> str:
        """The full id of the reply ``qd down --override --handoff HANDOFF`` names, where it is exactly the reply this
        stop's selection keeps; else ShipError, before the act is recorded or anything disarmed. HANDOFF is a full id,
        its short form or its hash, among the handoffs this launch gave. Kept means the selection's choice and the
        final binding's own proof alike: its publication current on its record with no later turn, and the carriage's
        selection accepting it (handoff_refresh.named_keep_refusal). A record-size handoff is refused in its own
        words: fresh_handoff's start alone carries it, so no override can prove its carriage."""
        from . import handoff_refresh
        store = post.Store(self.ship.runtime)
        matches = sorted(item for item in found
                         if handoff in (item, post.short_of(item), item.rsplit('-', 1)[-1]))
        if len(matches) != 1:
            raise ShipError(f'{self.name}: not stopped; {handoff} does not name one handoff of its current launch. '
                            'Nothing was ended.')
        named = matches[0]
        if handoff_refresh.record_size_reply(store, named):
            raise ShipError(handoff_refresh.named_refusal(self, store, launched, named,
                                                          handoff_refresh.KEEP_RECORD_SIZE))
        if preserved != named:
            why = unkept if preserved is None else ('its counted handoff no longer has the exact posting proof: '
                                                    'a different handoff is current')
            raise ShipError(handoff_refresh.named_refusal(self, store, launched, named, why))
        # The selection leaves a later turn to the publication's own proof: a named stop proves the whole of what its
        # final binding reads, here, before the act, the notice, the intent's clear or the disarm.
        if (why := handoff_refresh.named_keep_refusal(self, named)) is not None:
            raise ShipError(handoff_refresh.named_refusal(self, store, launched, named, why))
        return named

    def current_handoffs(self, launched) -> set[str]:
        """Every handoff the current launch has given, counted or not: its compaction reservation, the handoffs of
        its compaction journal and of its delivery hold that this launch posted, and its own orders answering this
        launch's compaction or refresh request, or the ship's staged order for its record-size start (fresh_handoff),
        closed or released included: a renewed handoff and the stale one it replaces alike. A bare request with no
        reply or reservation is none. Anything that cannot be read raises."""
        from . import compaction, delivery_hold, fresh_handoff, handoff_refresh
        runtime, name = self.ship.runtime, self.name
        since = datetime.fromisoformat(launched.at)
        store = post.Store(runtime)

        def own(message):
            return (message.kind, message.sender, message.to) == ('order', name, name) and message.at >= since

        found = set()
        data = compaction.load(runtime, name)
        if data is not None:
            for handoff_id in [data['reserved'], *data['used']]:
                if handoff_id is not None and own(store.get(handoff_id)):
                    found.add(store.get(handoff_id).id)
        # Every request to this launch, not only the newest: an older request's handoff still guards the launch when
        # a bare newer request follows it.
        asked = compaction._compaction_requests(store, name, data) | {
            message.id for message in store.for_seat(name)
            if (message.kind, message.to, message.subject) == ('order', name, handoff_refresh.SUBJECT)
            and message.sender != name}
        staged = fresh_handoff.load(runtime, name)  # the ship's staged order, where it is the record-size request
        if staged is not None and staged.get('record_size') and staged.get('order') is not None:
            asked.add(compaction.decode(staged['order']).id)
        found.update(message.id for message in store.for_seat(name)
                     if own(message) and message.re in asked and message.at > store.get(message.re).at)
        hold = delivery_hold.load(runtime, name)
        if hold is not None and hold['launch'] == dict(pane=launched.pane, pid=launched.pid, at=launched.at):
            for handoff_id in {hold['handoff'], (hold.get('publication') or {}).get('handoff')} - {None}:
                if own(store.get(handoff_id)):
                    found.add(store.get(handoff_id).id)
        return found

    def _open_own_orders(self) -> set[str]:
        try:
            store = post.Store(self.ship.runtime)
            return {message.id for message in store.open_for(self.name)
                    if (message.kind, message.sender, message.to) == ('order', self.name, self.name)}
        except (OSError, ValueError, ShipError):
            return set()  # the record's launch window voids them all the same (override_stop.counts)

    def _down_refusal(self, uncertain: str | None) -> str:
        """The refusal of a crew seat's down: what qd fresh would do now, in its own words."""
        opening = f'{self.name}: not stopped; it stays running and this request changed nothing.'
        tail = (f' A systems seat that must stop it whatever its handoff gives qd down {self.name} --override REASON.')
        if uncertain is not None:
            return (f'{opening} Whether it holds a handoff from its current launch cannot be read ({uncertain}), '
                    f'and a down would end that handoff without the fresh start\'s checks.{tail}')
        verdict = self._fresh_verdict()
        said = (f'qd fresh {self.name} replaces it on that proof.' if verdict is None
                else f'qd fresh {self.name} refuses now: {verdict}')
        return (f'{opening} It holds a handoff from its current launch, and a down would end it without the fresh '
                f'start\'s checks; {said}{tail}')

    def _fresh_verdict(self) -> str | None:
        """What qd fresh of this live seat would refuse with now, in its own words and in its own order, or None when
        it would go ahead. Its resting hold; its selection (explicit_handoff, with the ordinary notice's holds and the
        unsettled refusal); with a counted candidate, its one desk and the counted act's own first check
        (handoff_refresh.first_check), then its recovery hold and its write bound; without one, its recovery hold and
        the ordinary proof of what waits in its program. Read only: nothing is claimed, saved or changed."""
        from types import SimpleNamespace
        from . import end_proof, handoff_refresh, write_bound
        from .recovery import require_clear
        try:
            resting_failover.require_clear(self)
            store = post.Store(self.ship.runtime)
            candidate, why = handoff_refresh.explicit_handoff(self, store)
            if candidate is None:
                if why == handoff_refresh.COUNTED_UNSETTLED:
                    return end_proof.words(self, 'fresh', why, look=False)
                require_clear(self)
                try:
                    end_proof.require(self, 'fresh')
                except end_proof.Held as error:  # as qd fresh itself words it (_ordinary_fresh_proof)
                    from . import fresh_handoff
                    return fresh_handoff.counted_route(self, str(error))
                return None
            order, handoff, _ = candidate
            if len([spec for spec in self.ship.seats.values() if spec.role == 'desk']) > 1:
                return f'{self.name}: the counted fresh start has more than one desk for its notices'
            acting = SimpleNamespace(request=None, handoff=handoff.id, counted_record=None, direct=True)
            # Read only: a lapsed reservation's successor counts here on a proof that would commit whole, unwritten.
            _, refused = handoff_refresh.first_check(SimpleNamespace(runtime=self.ship.runtime), self, self.name,
                                                     order.id, store, acting=acting, projected=True)
            if refused is not None:
                return refused
            require_clear(self)
            write_bound.require_clear(self)
            return None
        except ShipError as error:  # end_proof.Held and every other hold: its own words
            return str(error)

    def _final_down_binding(self, launched) -> None:
        """Defence in depth at the last step of a guarded down, before its window is closed. The binding that decides is
        the guard's, under the claim and the owned post admission, before any intent is cleared or anything disarmed;
        that admission keeps every writer of a handoff, its reservation and its hold out until the stop. Here the
        launch must still be the guard's, and a handoff it did not see (none can appear) refuses, or under an
        override is voided too, before anything ends."""
        # A covered-composer move also proves the very last frame, now under
        # both the lifecycle claim and post admission, after preflight.
        check = getattr(self, '_pool_recheck', None)
        if check is not None:
            if not check():
                raise _MoveChanged()
            self._pool_recheck = None  # only this old program, never a successor
        guard = getattr(self, '_down_guard', None)
        if guard is None or guard.get('checked'):
            return
        guard['checked'] = True
        identity = dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start) if launched else None
        if identity != guard['launch']:
            raise ShipError(f'{self.name}: launch identity changed during its down; nothing was ended')
        try:
            found = self.current_handoffs(launched)
        except (OSError, ValueError, TypeError, KeyError, ShipError):
            found = None
        if guard['act'] is not None:
            from . import handoff_refresh, override_stop
            if found is None:
                found = self._open_own_orders()
            keep = guard.get('preserved')
            # Disarm has moved the proved reservation into used. This rechecks the posting and the use
            # records, and accepts only the reply the selection proved. The publication is not a second proof.
            kept, _request = handoff_refresh.published_keep(self, keep, found)
            if kept is None:
                kept, _request = handoff_refresh.published_keep(self, self._published_handoff(), found)
            keep = kept
            if guard.get('named') is not None and keep != guard['named']:
                # The reply this stop was named for is no longer the one it keeps: refused before the seat ends,
                # before note_found voids anything. The act ends failed, its kept reply still kept.
                raise ShipError(handoff_refresh.named_refusal(self, post.Store(self.ship.runtime), launched,
                                                              guard['named'], handoff_refresh.KEEP_LAST_CHECK))
            override_stop.note_found(self.ship.runtime, self.name, guard['act'], found, keep)
            guard['settle'] = (set(found), keep)
            guard['unkept'] = handoff_refresh.KEEP_LAST_CHECK if keep is None and guard.get('preserved') else None
            return
        if found is None or found - guard['found']:
            raise ShipError(f'{self.name}: not stopped; a handoff from its current launch appeared, or could not be '
                            f'read, while it was being stopped. Nothing was ended; qd down {self.name} reads it again.')

    def _cancel_unkept_hold(self, found, keep) -> None:
        """End a holding delivery whose current publication this stop is not keeping.

        The id compared with ``keep`` is the current publication, not the top-level handoff a later proof
        replaced. ``end`` matches the top-level id, so the call names that id. A publication that names
        nothing does not leave the older id holding. An unreadable hold is left as it is."""
        from . import delivery_hold
        try:
            hold = delivery_hold.load(self.ship.runtime, self.name)
            if hold is None or hold['state'] != 'holding':
                return
            current = delivery_hold.published_reply(hold)
            if current == keep:
                return
            named = hold.get('handoff')
            if current is None or current in set(found) or named in set(found):
                delivery_hold.end(self.ship.runtime, self.name, 'cancelled', handoff=named)
        except ShipError:
            pass  # an unreadable hold authorizes no fresh start; its own status names it

    def _published_handoff(self) -> str | None:
        from . import delivery_hold
        try:
            hold = delivery_hold.load(self.ship.runtime, self.name)
        except ShipError:
            return None
        return delivery_hold.published_reply(hold)

    def _override_outcome(self, guard, proof) -> bool:
        """The stop's outcome on its act; True where the stop is certain, so its voids and hold ends now apply."""
        from . import override_stop
        act_id = guard['act']
        launched = self.launched()
        if 'process still ending' in proof:
            # Its window is closed and its program ending: certain. The reply begin kept stays kept (settling it now
            # would promise a carriage the unfinished stop has not earned); every other handoff it found is void.
            found = set(guard.get('settle', (guard.get('found', ()), None))[0])
            override_stop.void_unkept(self.ship.runtime, self.name, act_id)
            self._cancel_unkept_hold(found, guard.get('preserved'))
            override_stop.ended(self.ship.runtime, self.name, act_id, 'still ending')
            override_stop.report_outcomes(self.ship.runtime, self.name)  # a failure stays owed: the service retries
            return True
        if launched is None and not self.is_up:
            found, keep = guard.get('settle', (guard.get('found', ()), guard.get('preserved')))
            kept = override_stop.settle(self.ship.runtime, self.name, act_id, found, keep, guard.get('unkept'))
            self._cancel_unkept_hold(found, kept)
            override_stop.ended(self.ship.runtime, self.name, act_id, 'stopped')
            override_stop.report_outcomes(self.ship.runtime, self.name)  # a failure stays owed: the service retries
            return True
        override_stop.ended(self.ship.runtime, self.name, act_id, 'unknown', proof.splitlines()[0][:200])
        return False

    def _valid_reservation(self):
        """The compaction reservation as this stop found it, while it is a valid one (reserved, not yet used): what a
        stop that does not complete gives back. None where there is none or the journal cannot be read."""
        from . import compaction
        try:
            data = compaction.load(self.ship.runtime, self.name)
        except ShipError:
            return None
        if not data or not data.get('reserved') or data['reserved'] in data['used']:
            return None
        return dict(reserved=data['reserved'], handoff_digest=data.get('handoff_digest'))

    def _give_back_reservation(self, found) -> None:
        """A stop deferred, failed or of unknown outcome after its disarm: the reservation that disarm released is
        reserved again, exactly as found, under the post admission the guard still owns. Only where the journal holds
        no other reservation and the reply sits in used as this disarm left it; nothing else of the journal (its
        readiness, its request, its intents) is touched, so no automatic start is armed again and no post is made."""
        if found is None:
            return
        from . import compaction
        try:
            data = compaction.load(self.ship.runtime, self.name)
            if not data or data.get('reserved') is not None or data['used'][-1:] != [found['reserved']]:
                return
            data['used'] = data['used'][:-1]
            data.update(reserved=found['reserved'], handoff_digest=found['handoff_digest'])
            compaction.save(self.ship.runtime, self.name, data)
        except (OSError, ShipError):
            pass  # the reply stays released; its own selection names that, never a guess

    def _cancel_undecided_start(self) -> bool:
        """qd down's first step: a start not yet decided gets 'cancel'. When cancel wins, that program can never start:
        its launch record and its gate's window go (by that gate's exact pane, pid and start, never another's), and
        the down goes on. When 'go' won meanwhile, the launch is the recorded one, taken down as ever."""
        from . import start_attempt
        try:
            newest = start_attempt.latest(self.trusted)
            if newest is None or newest.decision() is not None:
                return False
            made = newest.decide(start_attempt.CANCEL)
        except start_attempt.Damaged as error:
            raise ShipError(f'{self.name}{start_attempt.UNREADABLE} ({error}); nothing was ended') from None
        if made['word'] != start_attempt.CANCEL:
            return False
        newest.drop_command()
        self._drop_cancelled_launch()
        return True

    @contextmanager
    def _transition(self):
        """One relaunch of this seat, entered inside its lifecycle claim by the outermost relaunch method: the post
        admission it takes (_admit_transition) is released when it ends, or once its new launch is recorded."""
        if getattr(self, '_admission_scope', None) is not None:
            yield  # a nested relaunch method: the outer one's scope
            return
        scope = ExitStack()
        self._admission_scope = scope
        try:
            with scope:
                yield
        finally:
            self._admission_scope = None

    def _admit_transition(self) -> None:
        """Take this seat's post admission before anything of its old launch is ended, and hold it, as its owner,
        through the stop, the record links, the retirement, the carriage and the new launch decision, until the new
        launch is recorded (_launch_recorded) or the transition ends. Busy for its whole bounded wait: nothing is
        ended (TransitionBusy). Only inside a transition (_transition)."""
        from . import program_rollout
        program_rollout.require_launch(self)
        scope = getattr(self, '_admission_scope', None)
        if scope is None:
            raise ShipError(f'{self.name}: a relaunch must run inside its transition; nothing was ended')
        if post.admission_owner(self.ship.runtime, self.name) is not None:
            return  # this transition already owns it
        scope.enter_context(program_rollout.launch_scope(self))
        self._own_transition_post()

    def _own_transition_post(self, *, wait: float | None = None) -> None:
        """Inside the transition, after rollout admission. Compaction takes this before its first gate
        and still checks launch eligibility with _admit_transition after the notice."""
        from . import ship_locks
        scope = self._admission_scope
        try:
            admission = post.own_admission(self.ship.runtime, self.name, wait=wait)
            self._admission_held = scope.enter_context(_Releasable(admission))
        except ship_locks.Busy:
            raise TransitionBusy(BUSY_WORDS.format(seat=self.name)) from None

    def _launch_recorded(self) -> None:
        """The new launch is on file: the transition's post admission is released now, before the program's start is
        waited for, so that a post arriving during a slow start is admitted under its ordinary rules."""
        held = getattr(self, '_admission_held', None)
        if held is not None:
            self._admission_held = None
            held.release()

    def _relaunch_down(self) -> str:
        """Down as the first half of a relaunch in this lifecycle: the longer observation applies. Every earlier start
        of the seat is settled first (start_attempt): a hold refuses here, before its post admission is taken and
        before the stop, and its program runs on. Its post admission is taken next (_admit_transition), if its route
        did not already take it."""
        from . import start_attempt
        if holds := start_attempt.settle(self.trusted):
            raise ShipError(f"{self.name}{holds[0]}; nothing was ended")
        with self._transition():
            self._admit_transition()
            spent = None
            if getattr(self, '_spent_request', None):
                from . import relaunch_intent
                spent = relaunch_intent.spent_intent(self)
            stopped = self._relaunch_down_admitted()
            if spent is not None:
                from . import spent_request
                spent_request.settle(self, spent)
            return stopped

    def _relaunch_down_admitted(self) -> str:
        self._relaunching = True
        try:
            return self._down()
        finally:
            self._relaunching = False

    def _check_down(self) -> str:
        """Only the check owner's final down observes the longer shutdown."""
        self._check_teardown = True
        try:
            return self.down()
        finally:
            self._check_teardown = False

    def _down(self, relaunch: bool = False) -> str:
        """Close the pane, observe the program end, then reseed and remove the launch.

        ``relaunch``: an up follows in this lifecycle (restart, fresh, a pool move), so past the first bound
        down keeps observing the same process up to RELAUNCH_END_SECONDS before the relaunch is refused.
        """
        relaunch = relaunch or getattr(self, "_relaunching", False)
        if (held := self.retiring()) is not None and (held["pid"] is None or process_alive(held["pid"], held["start"])):
            raise ShipError(f"{self.name}: prior retirement not proved; its launch is retained")
        launched = self.launched()
        pane = self._lifecycle_pane(launched)
        if launched is not None:
            from .harness import scratch_retention
            from .pending_lifecycle import link_launch_record
            link_launch_record(self, launched)
            scratch_retention.observe_successor(self, launched)
            if self.withdrawn_pool is not None:
                self._save_pool(self.withdrawn_pool, False)  # retain the source evidence through retirement
            elif self.spec.pool_choices:
                if pool_plan.read(self).once:
                    self.move_to(self.pool.name, explicit=None)
                else:
                    self.move_to(self.pool.name)  # retain the corroborated selection before its launch disappears
        # The program recorded at launch, by pid and start time; a launch without its start (written before
        # the start was recorded, or a stand-in's) is not waited for: no other process is taken for it.
        program = ((launched.pid, launched.start) if pane is not None and launched is not None and launched.start
                   and process_alive(launched.pid, launched.start) else None)
        from . import jail_end
        # The program's whole tree, read while the window still holds it: a jail's inner bwrap is still its child.
        tree = jail_end.snapshot(launched) if program is not None else {}
        with jail_end.stopping(self.trusted):
            return self._end_down(launched, pane, program, tree, relaunch)

    @contextmanager
    def _scoped_destination(self, *, resume, pool=None, harness=None):
        """The destination this one act admits. It unwinds when the act does, including a missing controller."""
        from types import SimpleNamespace
        prior = getattr(self, '_act_destination', None)
        self._act_destination = SimpleNamespace(
            resume=bool(resume),
            pool=self.pool.name if pool is None else pool,
            harness=self.spec.harness if harness is None else harness)
        try:
            yield self._act_destination
        finally:
            if prior is None:
                self._act_destination = None
            else:
                self._act_destination = prior

    def _fresh_preflight_due(self, relaunch: bool) -> bool:
        """A fresh relaunch whose destination is known.

        A true resume, an ordinary down and a missing decision are not. A destination that still says resume,
        while this seat can only start fresh, is the fresh start _start will launch."""
        dest = getattr(self, '_act_destination', None)
        if not relaunch or dest is None:
            return False
        if dest.resume and self.fresh_only_reason() is None:
            return False
        return True

    def _carriage_projection(self):
        """The journal and hold an explicit fresh start's carriage will see after disarm. Live otherwise.

        ``release`` appends the reserved reply to used. Only an active holding hold is shown as taken. A hold
        that is already taken or failed, and one that is not active, stays the live record.
        """
        from . import compaction, delivery_hold
        proving = getattr(self, '_end_proof', None)
        if proving is None or proving.get('verb') != 'fresh':
            return compaction.LIVE, compaction.LIVE
        try:
            journal = compaction.load(self.ship.runtime, self.name)
        except ShipError:
            # disarm_locked leaves it in place. Preview must apply current_reply's unknown-journal
            # rule, including the hold on an open reply or publication of this launch.
            journal = compaction.UNREADABLE
        if isinstance(journal, dict):
            if proving.get('handoff') is None and journal['intents']:
                # Disarm recovers posts after retirement. The current store cannot preview
                # a new reply without posting proof, or the index after a request or report.
                pending = compaction.pending_publication(self.ship.runtime, self.name, journal)
                if pending is not None:
                    raise compaction.ReplyHeld(f'{self.name}: compaction post {pending.short} awaits publication; '
                                               'the fresh opening cannot be checked yet')
            journal = copy.deepcopy(journal)
            compaction.release(journal, 'ordinary lifecycle action; prepare a current handoff')
            journal.pop('manual', None)
            journal.pop('manual_attestation', None)
            journal['transition'] = None
        try:
            active = delivery_hold.active(self.ship.runtime, post.Store(self.ship.runtime), self.name,
                                          now=post.now())
        except ShipError as error:
            raise FreshPreflight(str(error)) from error
        if isinstance(active, dict) and active.get('state') == 'holding':
            held = copy.deepcopy(active)
            held['state'] = 'taken'
            return journal, held
        return journal, compaction.LIVE

    def _preflight_fresh(self, launched) -> None:
        """Knowable refusals of this fresh start, before the old window is closed.

        The destination is the one this act scoped. ``program_holds.blocked`` stays with the callers that
        already read it. The automatic tick does not, so this check does not either. Version observation,
        ``start_attempt.settle`` and ``seat_home.owner_only`` stay where they already run: the first is slow
        and unread here, and the others write. A jailed destination's own work folder is refused here without
        changing its mode. What remains unknown until after the stop is named on ``counted_approval``.
        """
        from . import carriage_plan, compaction, jail_end, program_rollout, recovery, seat_home, write_bound
        from .carriage_plan import ImpossibleBudget
        dest = self._act_destination
        acting = None
        proving = getattr(self, '_end_proof', None)
        if proving is not None:
            acting = proving.get('acting')
        if acting is None:
            acting = getattr(self, '_counted_act', None)
        try:
            if acting is not None and getattr(acting, 'approval', None):
                from . import counted_approval
                counted_approval.require_admission(self, acting)
            selected = self.declaration.for_pool(dest.pool)
            pool = self.ship.pool(dest.pool)
            program_rollout.require_launch(self, destination=selected, pool=pool)
            self._accept_pool(selected, pool)
            launchable = getattr(self.tmux, 'launchable', None)
            if launchable is not None:
                launchable()
            recovery.require_clear(self)
            write_bound.require_clear(self)
            if (held_sandbox := jail_end.held(self.trusted)) is not None:
                raise ShipError(jail_end.words(self.name, held_sandbox) + "; the service's tick lifts it once they have")
            fresh_only = self.fresh_only_reason() is not None
            reader = (self._adapter_for(selected, pool=pool) if fresh_only else self._adapter_for(selected))
            if selected.remote_control and not getattr(reader, 'remote_control', False):
                raise ShipError(f"{self.name}: remote_control = true, and {reader.name} has no Remote Control; "
                                "select a harness that offers it or drop the key")
            seat_home.stated(self.home)
            if self.ship.jailed(selected, pool):
                from . import sandbox
                sandbox.refuse_own_work(self.ship, self.name, self.adapter_spec(selected))
            journal, hold = self._carriage_projection()
            preview = self.carriage_preview(journal=journal, hold=hold, brief_at=datetime.now(timezone.utc))
            limit = getattr(self.ship, 'carry_bytes', shipmod.CARRY_BYTES)
            directory = self.folder / carriagemod.FOLDER / ('0' * 24)
            if preview.in_hand:
                planned = carriage_plan.in_hand(preview.text, directory=directory, limit=limit,
                                                inline_limit=carriagemod.INLINE_BYTES)
            else:
                planned = carriage_plan.build(preview.rows, handoff=preview.text or '', header=preview.header,
                                              directory=directory, limit=limit, inline_limit=carriagemod.INLINE_BYTES,
                                              history=preview.history, idle=self._idle_line())
            carriage_plan.fits(planned)
        except compaction.ReplyHeld as error:
            # An ordinary fresh start can already be held by a claim, an unproved reply or waiting
            # input. Preserve that specific refusal. Even a clear input proof cannot clear carriage.
            if (proving is not None and proving['verb'] == 'fresh' and not proving['ended']
                    and proving.get('handoff') is None):
                self._ordinary_fresh_proof(proving)
            raise FreshPreflight(str(error)) from error
        except FreshPreflight:
            raise
        except (ShipError, ImpossibleBudget) as error:
            raise FreshPreflight(str(error)) from error

    def _ordinary_fresh_proof(self, proving):
        from . import end_proof, fresh_handoff, handoff_refresh
        proving['compaction_note'] = handoff_refresh.ordinary_fresh_notice(self)
        try:
            proving['blind'] = end_proof.require(self, 'fresh').blind
        except end_proof.Held as error:
            # Its own refusal, whole; where a counted record-size handoff stands, the route that does start it too.
            raise end_proof.Held(fresh_handoff.counted_route(self, str(error))) from error

    def _end_down(self, launched, pane, program, tree, relaunch: bool) -> str:
        """The rest of down, while the sweep leaves this seat's sandbox to it."""
        from . import jail_end
        # Retirement has not been attempted until the window is entered. A preflight refusal is before that.
        self._retirement_attempted = False
        if relaunch and getattr(self, '_act_destination', None) is None:
            raise FreshPreflight(f'{self.name}: its fresh start has no destination')
        if self._fresh_preflight_due(relaunch):
            self._preflight_fresh(launched)  # knowable refusals, before the last end and idle checks
        explicit_fresh = False
        if (proving := getattr(self, '_end_proof', None)) is not None and not proving['ended']:
            from . import end_proof
            # the last step, after every other hold: nothing has ended yet
            if proving.get('handoff') is None:
                if proving['verb'] == 'fresh':
                    self._ordinary_fresh_proof(proving)
                else:
                    proving['blind'] = end_proof.require(self, proving['verb']).blind
            else:
                self._require_counted_handoff(proving)
            explicit_fresh = proving['verb'] == 'fresh'
            proving['ended'] = True  # proved once, for this act's one old program; a later down is not its to prove
        self._final_down_binding(launched)  # a guarded qd down's last check, before its window is closed
        if (proving := getattr(self, '_end_proof', None)) is not None:
            proving['retiring'] = True
        self._retirement_attempted = True
        self._retire_window(launched)
        if self.launched() != launched:
            raise ShipError(f"{self.name}: launch identity changed during retirement; launch retained")
        if explicit_fresh:
            proving['retired'] = True
            from . import compaction, delivery_hold
            # The old hold remains in force and post admission stays owned through retirement and takeover.
            proving['delivery'].enter_context(delivery_hold.taken_into(
                self.ship.runtime, self.name, counted=getattr(self, 'counted_start', False)))
            if compaction.path(self.ship.runtime, self.name).exists():
                compaction.disarm_locked(self, 'ordinary lifecycle action; prepare a current handoff',
                                         adopt_successor=True)
        if program is not None:
            durable.replace_file(self.trusted / RETIRING, json.dumps(self._retirement_binding(launched)) + "\n")
        waited = ""
        first = (CHECK_END_SECONDS if self._check_teardown and self.spec.temporary and not relaunch
                 else PROCESS_END_SECONDS)
        if program is not None and not wait_for_end(*program, first):
            started = time.monotonic() - first
            if not (relaunch and wait_for_end(*program, RELAUNCH_END_SECONDS - first)):
                # The pane is closed but the program still runs: it may still write its credential or record.
                # Nothing is reseeded and the launch stays, for the service's tick to finish once it has ended.
                bound = RELAUNCH_END_SECONDS if relaunch else first
                if relaunch:
                    durable.replace_file(self.trusted / REFUSED_RELAUNCH, json.dumps(dict(
                        at=datetime.now(timezone.utc).isoformat(), pid=program[0])) + "\n")
                    from . import relaunch_intent  # a hold that keeps the seat down: no intent brings it up
                    relaunch_intent.clear(self.ship.runtime, self.name, 'a relaunch refused while its program was ending')
                return (f"{self.name} down · pane {pane.id} closed · process still ending after {bound:g}s; "
                        + ("relaunch refused; " if relaunch else "") + "credential and launch left for the next tick")
            waited = (f" · still ending after {first:g}s, ended after "
                      f"{time.monotonic() - started:.0f}s; the relaunch follows")
        from . import seat_exit
        seat_exit.retirement(self, launched, pane)
        # The program has ended. Its jail's tree, and any orphan of the seat, end now, confirmed by pid and start:
        # what still runs holds the seat, with its launch, so that nothing is launched beside it.
        if left := jail_end.end(self, tree):
            jail_end.hold(self.trusted, self.name, left)
            from . import relaunch_intent  # a hold that keeps the seat down: no intent brings it up
            relaunch_intent.clear(self.ship.runtime, self.name, 'held: its old sandbox did not end')
            if relaunch:
                durable.replace_file(self.trusted / REFUSED_RELAUNCH, json.dumps(dict(
                    at=datetime.now(timezone.utc).isoformat(), pid=launched.pid if launched else None)) + "\n")
            (self.trusted / RETIRING).unlink(missing_ok=True)  # the sandbox hold now owns deferred cleanup
            closed = f"pane {pane.id} closed" if pane is not None else "no pane"
            return (f"{self.name} down · {closed} · "
                    + jail_end.words(self.name, jail_end.held(self.trusted)).removeprefix(f"{self.name}: ")
                    + ("; relaunch refused" if relaunch else ""))
        if program is not None and launched is not None and launched.pid in tree:
            # Every process of the live program's tree, read before the window closed, is gone: qd's own record of it,
            # for the one move that needs it (launch_teardown). Not written, that move holds; nothing else changes.
            from . import launch_teardown
            launch_teardown.record(self.trusted, launched)
        if not self._finish_retirement(launched):
            closed = f"pane {pane.id} closed" if pane is not None else "no pane"
            proof = f"{self.name} down · {closed} · process ended; credential renewal for {launched.pool} pending"
            if kept := getattr(self, "carry_kept", None):
                proof += f" ({kept})"
            if relaunch:
                raise ShipError(proof)
            return proof
        from .harness import scratch_retention
        scratch_retention.stopped(self, launched, program, tree)
        if pane is None:
            return f"{self.name} was not up" + (f" · pane {launched.pane} is gone" if launched else "")
        return f"{self.name} down · pane {pane.id} closed · process ended" + waited

    def _reseed_for_launch(self) -> None:
        """An old credential must settle against its own pool before a build can reuse the home."""
        from . import credential

        lines = credential.reseed(self.ship, [self], wait=credential.DOWN_WAIT, include_usage=False)
        if credential.deferred(lines):
            raise ShipError(f"{self.name}: credential renewal for {self.pool.name} pending; retry after it settles")

    def _finish_retirement(self, launched: Launched | None, *, background: bool = False) -> bool:
        if self.launched() != launched or ((held := self.retiring()) is not None and held["pid"] is None):
            raise ShipError(f"{self.name}: retirement does not prove this launch; launch and retirement record retained")
        if background:
            from . import seat_exit
            seat_exit.retirement(self, launched)
        if launched is not None:
            from .pending_lifecycle import link_launch_record
            link_launch_record(self, launched)  # include a last write before the program ended
            from . import credential

            wait = credential.RESEED_WAIT if background else credential.DOWN_WAIT
            from . import pool_fence
            folder = getattr(self.ship, "folder", None)  # a stand-in with no folder is ordinary, as the fence has it
            if folder is not None and pool_fence.root_of(folder) is not None:
                # A throwaway's renewal reaches the shared sign-in at this proved end, before its launch goes. A seat
                # the carry keeps keeps its launch and home, temporary or not, for the next round or the teardown's
                # own check (scratch_teardown), and the reason goes back with the down.
                lines, kept = credential.carry_before_teardown(self.ship, [self],
                                                               wait=min(wait, credential.TEARDOWN_WAIT))
                if kept:
                    self.carry_kept = "; ".join(lines) or "its renewal was not carried"
                    binding = dict(self._retirement_binding(launched), credential_pool=launched.pool)
                    durable.replace_file(self.trusted / RETIRING, json.dumps(binding) + "\n")
                    return False
                lines = []
            else:
                lines = credential.reseed(self.ship, [self], wait=wait, include_usage=False)
            if credential.deferred(lines):
                if not self.spec.temporary:
                    binding = dict(self._retirement_binding(launched), credential_pool=launched.pool)
                    durable.replace_file(self.trusted / RETIRING, json.dumps(binding) + "\n")
                    return False
                credential.hold_home(self.ship, self, reseed_skipped=True)
        (self.trusted / RETIRING).unlink(missing_ok=True)
        if launched is not None:
            from . import program_rollout
            pool_plan.read(self, settle=True)
            program_rollout.remember_retired(self, launched)
            self._mark_launch_retired()  # before the record goes: its start's 'go' is settled by proof
            (self.trusted / trusted_files.LAUNCH).unlink(missing_ok=True)
            provenance.launch_route_path(self.trusted, launched).unlink(missing_ok=True)
        return True

    def _mark_launch_retired(self) -> None:
        """The launch on file was retired by proof: the attempt whose 'go' names it, by identity, says so before the
        record is removed. That attempt is found by reading every attempt of the seat (a retirement may, launched()
        never does): a later start, cut short or cancelled, may be the newest. A launch with no attempt (an old one)
        needs no mark. A cut between the mark and the removal leaves the record with the mark: the next retirement
        removes it, and it is read as retired meanwhile."""
        from . import start_attempt
        own = start_attempt.launch_identity(self.trusted)
        if own is None:
            return
        for attempt in start_attempt.every(self.trusted):
            try:
                made = attempt.decision()
                if made is None or made['word'] != start_attempt.GO or start_attempt.identity_of(made) != own:
                    continue
                if attempt.retired() is None:
                    attempt.mark_retired(start_attempt.launch_digest(self.trusted), own)
                start_attempt.drop_ended_command(attempt, made)  # a gate that ended before it took its command
                return
            except start_attempt.Damaged:
                continue  # it holds by itself (G3); it is not this launch's proof

    def relaunch_refused(self) -> str | None:
        """Plain words for the status line while the seat is down because its relaunch met a program still ending."""
        from . import jail_end
        if (sandbox := jail_end.held(self.trusted)) is not None:
            return jail_end.words(self.name, sandbox)  # the same count the refused launch gives
        held = self.retiring()
        if held is not None:
            if "credential_pool" in held:
                return f"{self.name}: its process ended; credential renewal for {held['credential_pool']} pending"
            return f"{self.name}: its program is still ending; " + (
                "its relaunch was refused" if (self.trusted / REFUSED_RELAUNCH).exists() else "it is not retired yet")
        if (self.trusted / REFUSED_RELAUNCH).exists():
            return f"{self.name}: its relaunch was refused while its program was ending; qd up {self.name}"
        return None

    def _retirement_binding(self, launched: Launched) -> dict:
        return dict(seat=self.name, pid=launched.pid, start=launched.start,
                    launch=dict(pane=launched.pane, at=launched.at))

    def retiring(self) -> dict | None:
        """The closed pane's old program, bound to its launch until retirement is proved."""
        from . import seat_files
        path = self.trusted / RETIRING
        unknown = dict(pid=None, start=None)
        try:
            raw = seat_files.read_text(path)
            if raw is None:
                path.lstat()  # an unreadable entry still holds
                return unknown
            data = json.loads(raw)
        except FileNotFoundError:
            return None
        except (OSError, ShipError, ValueError):
            return unknown
        if not isinstance(data, dict) or type(data.get("pid")) is not int or data["pid"] <= 0:
            return unknown
        pending_pool = data.get("credential_pool")
        if pending_pool is not None and (not isinstance(pending_pool, str) or not pending_pool):
            return unknown
        start = data.get("start")
        if not (isinstance(start, str) and start or pending_pool is not None and "start" in data and start is None):
            return unknown
        try:
            launched = self.launched()
            if launched is None and trusted_cache.link_stamp(self.trusted / trusted_files.LAUNCH) is not None:
                return unknown  # absence requires the name itself to be gone
        except (OSError, ShipError, ValueError):
            return unknown
        if data.keys() == {"pid", "start"}:  # the older marker has only the process identity
            return data if launched is None or (data["pid"], data["start"]) == (launched.pid, launched.start) else unknown
        if launched is not None:
            binding = self._retirement_binding(launched)
            if pending_pool is not None:
                binding["credential_pool"] = launched.pool
            return data if data == binding else unknown
        # An older removal order could leave the marker after completing and removing its launch.
        identity = data.get("launch")
        fields = {"seat", "pid", "start", "launch"}
        if pending_pool is not None:
            fields.add("credential_pool")
        if (data.keys() != fields or data["seat"] != self.name
                or not isinstance(identity, dict) or identity.keys() != {"pane", "at"}
                or not isinstance(identity["pane"], str) or not re.fullmatch(r"%[0-9]+", identity["pane"])
                or not isinstance(identity["at"], str)):
            return unknown
        try:
            return data if datetime.fromisoformat(identity["at"]).tzinfo is not None else unknown
        except ValueError:
            return unknown

    def finish_retirement(self) -> str | None:
        """The service's tick: reseed and remove the launch once the program down left running has ended, and end
        a held sandbox again until none of it runs."""
        from . import jail_end
        with self._lifecycle():
            marker = self.trusted / RETIRING
            held = self.retiring()
            if held is not None:
                if held["pid"] is None or process_alive(held["pid"], held["start"]):
                    return None
                if jail_end.held(self.trusted) is not None:
                    marker.unlink()  # an interruption may have left both records after the sandbox hold was written
                    held = None
                elif "launch" in held and self.launched() is None:
                    self._finish_retirement(None)
                    return f"{self.name} retired · process {held['pid']} ended · retirement record removed"
            lifted = jail_end.retry(self.trusted)
            if lifted is False:
                return None  # still held: the status line names it
            if lifted is True:
                if self._finish_retirement(self.launched(), background=True):
                    return f"{self.name} retired · its old sandbox has ended · credential reseeded, launch removed"
                return None
            if held is None:
                return None
            with jail_end.stopping(self.trusted):
                if left := jail_end.end(self, {}):  # the program has ended: its jail's orphans end with it
                    jail_end.hold(self.trusted, self.name, left)
                    marker.unlink()
                    return jail_end.words(self.name, jail_end.held(self.trusted))
            if self._finish_retirement(self.launched(), background=True):
                return f"{self.name} retired · process {held['pid']} ended · credential reseeded, launch removed"
            return None

    @_transitional
    def restart(self, *, strict: tuple[str, str] | None = None, notice: NoticeBinding | None = None) -> str:
        """Relaunch with resume: the conversation continues in a new process.

        ``strict``, a (program, SHA-256) pair, is a pin rollout's restart: the conversation continues on that program,
        on that declared pin, or nothing happens. Its check (strict_resume) runs under the lifecycle claim, before any
        down or selection write, and refuses with StrictResumeHeld what an ordinary restart would do instead.

        What waits in the program is read before anything of it ends, and read again as the last step before its window
        is closed (end_proof). Only the automatic recoveries that keep their own rules are outside it
        (end_proof.automatic).

        ``notice``, a binding another caller's restart after a completed notice proved (NoticeBinding), continues that
        conversation on the bound launch's own program and pool, exactly, or nothing happens (_notice_restart)."""
        if strict is not None and notice is not None:
            raise ShipError(f'{self.name}: a restart takes one binding, a pin or a completed notice, never both')
        with self._lifecycle(resting_clear=True):
            self._accept_pool()
            from .recovery import require_clear
            require_clear(self)
            self._admit_transition()  # before anything of the old launch is ended or a destination recorded
            with self._input_proved('restart'):
                if strict is not None:
                    return self._proved_line('restart', self._strict_restart(*strict))
                if notice is not None:
                    return self._proved_line('restart', self._notice_restart(notice))
                hand = self._never_resumed()
                if moved := self._relaunch_off_wall(resume=not hand):
                    return self._proved_line('restart', moved)
                screened = self._screened()
                resume = not (screened or hand)
                target = self._require_resume() if resume else None
                observation = self._observe_selection()
                from . import relaunch_intent
                relaunch_intent.record_destination(self, resume, target=target)
                with self._scoped_destination(resume=resume):
                    return self._proved_line('restart', (
                        self._relaunch_down() + "\n" + self._up(resume=resume, observation=observation, target=target)
                        + (" · fresh: a hand starts fresh on every launch" if hand else
                           " · fresh: a record of a launch that screened a pull request is still in its home"
                           if screened else "")))

    @contextmanager
    def _input_proved(self, verb: str) -> Iterator[None]:
        """A hand restart or fresh start, under the caller's lifecycle claim: what waits in the program is proved as
        the last step before its window is closed (_end_down, end_proof.require). A reading that does not prove nothing
        waits raises end_proof.Held there, before anything of the program ends, and the program runs on."""
        from . import end_proof
        if not end_proof.wanted() or getattr(self, '_end_proof', None) is not None:
            yield  # an automatic recovery's own route, or this act's own proof already stands
            return
        with ExitStack() as delivery:
            self._end_proof = dict(verb=verb, ended=False, delivery=delivery)
            try:
                yield
            finally:
                self._end_proof = None

    def _require_counted_handoff(self, proving) -> None:
        from types import SimpleNamespace
        from . import end_proof, handoff_refresh, write_bound
        runtime = self.ship.runtime
        write_bound.require_clear(self)
        _, why = handoff_refresh.check(SimpleNamespace(runtime=runtime), self, proving['order'],
                                       post.Store(runtime), own=proving['order'], acting=proving['acting'])
        acting = proving['acting']
        if why is None and getattr(acting, 'grouped_stop', None) is not None:
            # Both readings under the final admission. Each includes the handoff, current
            # launch, record, empty composer, delivery inventory and every other hold.
            first = acting.grouped_reading
            _, why = handoff_refresh.check(SimpleNamespace(runtime=runtime), self, proving['order'],
                                           post.Store(runtime), own=proving['order'], acting=acting)
            if why is None and acting.grouped_reading != first:
                why = 'its grouped restart reading changed at the stop'
        if why is not None:
            if getattr(proving['acting'], 'approval', None):
                from . import approval_words  # its fixed reason, kept through the final pre-stop refusal in one form
                raise end_proof.Held(approval_words.at_stop(self, why))
            raise end_proof.Held(end_proof.words(self, 'fresh', why, look=False))

    def _proved_line(self, verb: str, proof: str) -> str:
        """The act's proof line, with what no reading could keep, once its own proof ended the old program."""
        proving = getattr(self, '_end_proof', None)
        if proving is None or not proving['ended']:
            return proof
        from . import end_proof
        added = end_proof.note(self, verb, proving.get('blind'), proving.get('handoff'))
        return '\n'.join(line for line in (proof, added, proving.get('compaction_note')) if line)

    @resting_failover.reading_pass()
    def fresh(self, *, explicit: bool = False, recheck=None, counted=None, counted_record=None, counted_act=None) -> str:
        """Relaunch without resume: a new conversation that begins with the brief and the open messages.

        What waits in the program is proved as for restart (end_proof). The counted act stays visible to the
        preflight, which runs before the old session ends, and is cleared when this call returns."""
        self._counted_act = counted_act
        try:
            return self._fresh_body(explicit=explicit, recheck=recheck, counted=counted,
                                    counted_record=counted_record, counted_act=counted_act)
        finally:
            self._counted_act = None

    def _fresh_body(self, *, explicit, recheck, counted, counted_record, counted_act) -> str:
        from . import end_proof, handoff_refresh
        proving_input = end_proof.wanted()
        with self._lifecycle(resting_clear=True, disarm=not proving_input):
            if recheck is not None and not recheck():
                raise ShipError(f'{self.name}: the order or idle launch changed before its fresh start')
            with self._input_proved('fresh'):
                if explicit and self.withdrawn_pool is not None:
                    pool, _ = self.launch_choice()
                    if pool in _fallback_keys(self) and (waits := self._key_admission(pool, running=False)):
                        raise ShipError(f'{self.name}: not started fresh on its key {pool}: {waits}')  # read again last
                    start = lambda: self._fresh_on_pool(pool)
                else:
                    start = self._fresh
                # The service chose an exact handoff for its durable request before entering this transition.
                # An ordinary queued request cannot pick up a new one across that boundary.
                if proving_input and (counted is not None or getattr(self, 'acting_request', None) is None):
                    store = post.Store(self.ship.runtime)
                    candidate, why = handoff_refresh.explicit_handoff(self, store, expected=counted, acting=counted_act)
                    if candidate is not None and getattr(self, 'acting_request', None) is None and counted_act is None:
                        # A counted handoff is the service's alone, from its published request: a start with no request
                        # of the service behind it never runs one, even where it began as ordinary recovery.
                        raise end_proof.Held(f'{self.name}: its counted handoff {candidate[1].id} goes through the '
                                             'service; nothing was ended')
                    if candidate is not None:
                        proof = self._fresh_with_counted_handoff(store, candidate, start, counted_record, counted_act)
                    elif counted is not None or why == handoff_refresh.COUNTED_UNSETTLED:
                        if getattr(counted_act, 'approval', None):
                            from . import approval_words
                            raise end_proof.Held(approval_words.at_stop(
                                self, approval_words.words(approval_words.handoff_reason(why))))
                        raise end_proof.Held(end_proof.words(self, 'fresh', why, look=False))
                    else:
                        proof = self._proved_line('fresh', start())
                elif proving_input:
                    proof = self._proved_line('fresh', start())
                else:
                    proof = start()
        if self.session.human and resume_target.NEW_CONVERSATION not in proof:
            proof = f'{self.name} {resume_target.NEW_CONVERSATION} on the explicit fresh request.\n{proof}'
        return proof

    def _fresh_with_counted_handoff(self, store, candidate, start, counted_record, acting):
        from types import SimpleNamespace
        from . import end_proof, handoff_refresh
        order, handoff, held = candidate
        if acting is None:
            request = getattr(self, 'acting_request', None)
            acting = SimpleNamespace(request=request, handoff=handoff.id, counted_record=counted_record,
                                     direct=request is None)
        self._end_proof.update(order=order.id, handoff=handoff.id, acting=acting)
        desks = [spec.name for spec in self.ship.seats.values() if spec.role == 'desk']
        if len(desks) > 1:
            raise ShipError(f'{self.name}: the counted fresh start has more than one desk for its notices')
        desk = desks[0] if desks else None
        reason = 'compactions' if held['owner'] == 'compaction' else 'asked'
        with post.shared_limit(handoff_refresh.POST_LIMIT):
            proof = handoff_refresh._claimed(SimpleNamespace(runtime=self.ship.runtime), self, store, desk,
                                             self.name, order.id, reason, acting=acting, explicit_start=start)
        if proof.startswith('refused:'):
            raise end_proof.Held(proof)
        if proof.startswith(('failed:', 'unknown:')):
            raise ShipError(proof)
        added = end_proof.note(self, 'fresh')
        return f'{proof}\n{added}' if added else proof

    def _fresh_delivery(self):
        from . import delivery_hold
        proving = getattr(self, '_end_proof', None)
        if proving is not None and proving['verb'] == 'fresh':
            return nullcontext()  # explicit fresh claims the hold only after the last check in _end_down
        return delivery_hold.taken_into(self.ship.runtime, self.name, counted=getattr(self, 'counted_start', False))

    @_transitional
    def _fresh(self) -> str:
        """Start fresh under the caller's lifecycle claim."""
        resting_failover.require_clear(self)
        self._accept_pool()
        from .recovery import require_clear
        require_clear(self)
        self._admit_transition()
        selection = getattr(self, '_queued_subscription', None)
        if selection is not None:
            with selection.choosing(self) as pool:
                return self._fresh_on_pool(pool)
        from . import subscription_break
        returning = subscription_break.home(self)
        if returning is subscription_break.MISSING:
            raise FreshPreflight(returning.reason)
        if returning:
            with subscription_break.fresh_return(self, returning) as pool:
                return self._fresh_on_pool(pool)
        # Check a departure against its publication before taking the delivery hold.
        if moved := self._relaunch_off_wall(resume=False, fresh=True):
            return moved
        with self._fresh_delivery():
            from . import program_holds, relaunch_intent
            if reason := program_holds.policy(self).blocked(self.name, self.spec.harness):
                raise program_holds.Blocked(reason)
            observation = self._observe_selection()
            relaunch_intent.record_destination(self, False)
            with self._scoped_destination(resume=False):
                return self._relaunch_down() + "\n" + self._up(resume=False, observation=observation)

    @_transitional
    def _fresh_on_pool(self, pool: str) -> str:
        """A new conversation on a pool the caller already chose. The caller holds the lifecycle claim."""
        resting_failover.require_clear(self)
        from .recovery import require_clear
        require_clear(self)
        from . import program_holds, relaunch_intent
        selected = self.declaration.for_pool(pool)
        if reason := program_holds.policy(self).blocked(self.name, selected.harness):
            raise program_holds.Blocked(reason)
        self._admit_transition()
        with self._fresh_delivery():
            observation = self._observe_selection(selected, self.ship.pool(pool))
            relaunch_intent.record_destination(self, False, pool=pool, harness=selected.harness)
            self.record()
            if self.launched() is None:
                self._reseed_for_launch()
            with self._scoped_destination(resume=False, pool=pool, harness=selected.harness):
                stopped = self._relaunch_down()
            with self._starting_on(pool):
                proof = stopped + '\n' + self._up(resume=False, observation=observation)
        return f'{proof} · {resume_target.NEW_CONVERSATION}'

    def _walled_now(self) -> bool:
        """Whether the ledger shows the seat's current pool walled, under its running model's scope."""
        from . import ledger, quota
        book = ledger.Ledger.reading(self.ship.runtime / 'ledger.sqlite')
        if book is None:
            return False
        try:
            return quota.current_walled(self, book, declared_fallback=True)
        finally:
            book.close()

    def _off_wall_destination(self) -> tuple[str, str] | None:
        if self.withdrawn_pool is None and len(self.spec.pools) > 1:
            walled = self._walled_now()
            if not walled and not pool_plan.read(self).once:
                return None
            target, why = self.launch_choice(current_walled=walled)
            if not walled:
                why = 'one-launch choice ended, ' + why
            if target != self.pool.name:
                return target, why
        return None

    @_transitional
    def _strict_restart(self, program: str, sha256: str) -> str:
        """The committing branch of a strict restart, under the caller's lifecycle claim. The pool and the resume
        target are proved once (strict_resume), proved again at the last boundary before the seat is retired, and
        must be unchanged; the down, the pool move and the launch then use exactly those proved values. Nothing here
        decides anew, so a changed fallback or resume fact holds the restart before anything of the seat changes."""
        pool, target = self.strict_resume(program, sha256)
        selected = self.declaration.for_pool(pool) if pool is not None else self.spec
        observation = (self._observe_selection(selected, self.ship.pool(pool)) if pool is not None
                       else self._observe_selection())
        if self.strict_resume(program, sha256) != (pool, target):  # the last boundary before retirement
            raise StrictResumeHeld('changed', f'{self.name}: its pool choice or resume target changed while the '
                                   'restart was prepared; a pin restart never starts a new conversation')
        from . import relaunch_intent
        if pool is None:
            relaunch_intent.record_destination(self, True, target=target)
        else:
            relaunch_intent.record_destination(self, True, pool=pool, harness=selected.harness, target=target)
        came_from = self.pool.name
        temporary = pool is not None and pool_plan.read(self).once
        scope = dict(resume=True)
        if pool is not None:
            scope.update(pool=pool, harness=selected.harness)
        with self._scoped_destination(**scope):
            stopped = self._relaunch_down()
        with self._starting_on(pool) if pool is not None else nullcontext():
            proof = self._up(resume=True, observation=observation, target=target)
        if pool is not None:
            source = f'one-launch choice {came_from} ended' if temporary else f'not on its walled {came_from}'
            proof = f"{self.name}: relaunched on {pool}, {source}\n" + proof
        return stopped + "\n" + proof

    def notice_binding(self) -> NoticeBinding:
        """This seat's binding for a restart after a completed notice, read now and read only (notice_resume); else
        NoticeResumeHeld, naming why."""
        launched = self.launched()
        pane = self.pane()
        record = self.record()
        if launched is None or pane is None or pane.dead or record is None:
            raise NoticeResumeHeld('binding', f'{self.name}: its launch, pane or joined record is not proved; '
                                   'a restart after a completed notice never starts a new conversation')
        unread = NoticeBinding(launched.at, launched.pane, launched.pid, Path(record))
        return replace(unread, target=self.notice_resume(unread))

    def notice_resume(self, binding: NoticeBinding) -> resume_target.Target:
        """The resume target a restart after a completed notice continues, on the bound launch's own program and pool;
        else NoticeResumeHeld, naming why. Read only. Where an ordinary restart would start a hand or a screened record
        fresh, or move a walled pool to another choice (another program's included), this restart holds; the launch,
        its pane and its joined record must be the bound ones, and the conversation the bound one where it is bound.
        """
        def held(dimension: str, reason: str):
            raise NoticeResumeHeld(dimension, f'{self.name}: {reason}; a restart after a completed notice never starts '
                                   'a new conversation')

        if reason := self.fresh_only_reason():
            held('fresh-only', reason)
        if self._off_wall_destination() is not None:
            held('fallback', 'its pool is walled or its one-launch choice has ended, so a restart would move it')
        launched = self.launched()
        if launched is None or (launched.at, launched.pane, launched.pid) != (binding.launch_at, binding.pane,
                                                                              binding.pid):
            held('launch', 'its launch is not the bound one')
        pane = self.pane()
        if pane is None or pane.dead or pane.id != binding.pane:
            held('pane', 'its pane is not the bound one')
        record = self.record()
        if record is None or Path(record) != binding.record:
            held('record', 'its joined record is not the bound one')
        try:
            target = self._require_resume(expected=binding.target)
        except resume_target.Unproved as error:
            held('continuity', f'its bound conversation is not proved resumable ({error.reason})')
        except resume_target.Refused as error:
            raise NoticeResumeHeld('refused' if error.proved else error.kind,
                                   f'{error.reason}; a restart after a completed notice never starts a new '
                                   'conversation') from None
        if target.record != binding.record:
            held('conversation', 'its conversation is not in its joined record')
        return target

    def _notice_restart(self, binding: NoticeBinding) -> str:
        """The committing branch of a restart after a completed notice, under the caller's lifecycle claim: the exact
        resume is proved on the bound launch, record and conversation (notice_resume), proved again at the last
        boundary before the seat is retired, and must be unchanged; the destination recorded is its own pool with that
        target and resume, so a finish cut short resumes it or leaves the seat down (_up_on_recorded_pool), and the
        launch uses exactly that target (_start refuses a target it cannot resume). Nothing here decides anew."""
        if binding.target is None:
            raise NoticeResumeHeld('binding', f'{self.name}: its conversation is not bound; a restart after a '
                                   'completed notice never starts a new conversation')
        target = self.notice_resume(binding)
        observation = self._observe_selection()
        if self.notice_resume(binding) != target:  # the last boundary before retirement
            raise NoticeResumeHeld('changed', f'{self.name}: its launch, record or conversation changed while the '
                                   'restart was prepared; a restart after a completed notice never starts a new '
                                   'conversation')
        from . import relaunch_intent
        relaunch_intent.record_destination(self, True, target=target)
        with self._scoped_destination(resume=True):
            stopped = self._relaunch_down()
        return stopped + "\n" + self._up(resume=True, observation=observation, target=target)

    def strict_resume(self, program: str, sha256: str, *, release_move: bool = False) -> tuple[str | None, resume_target.Target]:
        """The pool (None: its own) and resume target a restart would continue this conversation with, on
        ``program``'s declared pin ``sha256``; else StrictResumeHeld, naming why. Read only: an ordinary restart starts
        a hand or a screened record fresh, and a walled pool may move it to a choice that runs another program; a pin
        rollout does neither."""
        def held(dimension: str, reason: str):
            raise StrictResumeHeld(dimension, f'{self.name}: {reason}; a pin restart never starts a new conversation')

        if reason := self.fresh_only_reason():
            held('fresh-only', reason)
        launched = self.launched()
        running = launched.harness if launched is not None and launched.harness else self.spec.harness
        if running != program or self.spec.harness != program:
            held('program', f'it runs {running}, not {program}')
        pin = self.ship.artifact(program, sha256) if release_move else self.ship.program_pins.get(program)
        if pin is None or pin.sha256 != sha256:
            held('superseded', f'the declared {program} pin is no longer {sha256[:12]}')
        if not release_move and getattr(self.ship, 'program_candidates', {}).get(program) is not None:
            if getattr(self._adapter_for(self.spec), 'program_pin', None) != pin:
                held('superseded', 'the seat selects a different declared release')
        if release_move and self._walled_now():
            held('fallback', 'the current pool is at a limit and must settle its ordinary failover first')
        destination = None if release_move else self._off_wall_destination()
        if destination is not None and self.declaration.for_pool(destination[0]).harness != program:
            held('fallback', f'its pool is walled and its next choice, {destination[0]}, runs another program')
        pool = destination[0] if destination is not None else None
        try:
            if pool is None:
                return None, self._require_resume()
            return pool, self._require_resume(self.declaration.for_pool(pool), pool=pool)
        except resume_target.Unproved as error:
            held('continuity', f'its conversation is not proved resumable ({error.reason})')
        except resume_target.Refused as error:
            raise StrictResumeHeld('refused' if error.proved else error.kind,
                                   f'{error.reason}; a pin restart never starts a new conversation') from None

    def require_restart_target(self) -> None:
        """Diagnose missing identity when the service cannot read the current turn."""
        if self.resumable():
            destination = self._off_wall_destination()
            if destination is None:
                self._require_resume()
            else:
                pool = destination[0]
                selected = self.declaration.for_pool(pool)
                if selected.harness == self.spec.harness:
                    self._require_resume(selected, pool=pool)

    @_transitional
    def _relaunch_off_wall(self, *, resume: bool, fresh=False) -> str | None:
        """A relaunch never lands on a walled pool while a declared choice has room: it takes the launch's choice.

        A one-launch override also ends here. Ordinary seats with room relaunch where they are.
        """
        destination = self._off_wall_destination()
        if destination is None:
            return None
        target, why = destination
        came_from = self.pool.name
        selected = self.declaration.for_pool(target)
        observation = self._observe_selection(selected, self.ship.pool(target))
        same_program = selected.harness == self.spec.harness
        departure = nullcontext()
        notice = None
        from . import quota
        if (not same_program and self.spec.pool_choices and not pool_plan.read(self).once
                and quota.between_subscriptions(self, target)):
            from . import subscription_break
            if selected.harness == self.declaration.for_pool(self.spec.pools[0]).harness:
                return None  # home is decided at a fresh start or a worker break
            launch = self.launched()
            crossing = subscription_break.departure(self, launch)
            if crossing is subscription_break.MISSING:
                raise FreshPreflight(crossing.reason)
            if not crossing:
                return None
            notice = crossing.notice
            departure = subscription_break.wall_departure(self, launch, target, crossing)
        resume = resume and same_program and self.resumable()
        prepared = self._require_resume(selected, pool=target) if resume else None
        from . import relaunch_intent
        with departure, self._fresh_delivery() if fresh else nullcontext():
            relaunch_intent.record_destination(self, resume, pool=target, harness=selected.harness, target=prepared)
            if self._key_admission(target, running=True) is not None:
                # Read again the step before the source is retired: the key waits, and the seat relaunches where it is.
                # Its caller records its own destination over this one before it ends anything.
                return None
            with self._scoped_destination(resume=resume, pool=target, harness=selected.harness):
                stopped = self._relaunch_down()
            with self._starting_on(target):
                proof = self._up(resume=resume, observation=observation, target=prepared)
        if not resume:
            proof += f' · {resume_target.NEW_CONVERSATION}'
            extra = f' · {notice}' if notice else ''
            proof += extra
            post.Store(self.ship.runtime).new('report', post.SHIP, self.name,
                                              f'Moved to pool {target} from {came_from} and {resume_target.NEW_CONVERSATION}.{extra}')
        source = f'from {came_from}' if why.startswith('one-launch') else f'not on its walled {came_from}'
        return stopped + f"\n{self.name}: relaunched on {target}, {source} ({why})\n" + proof


def _fallback_keys(seat) -> list[str]:
    from . import quota
    return quota.fallback_keys(seat)


_CHECK_CLEANUP_NOTICES: ContextVar[list[str] | None] = ContextVar('check_cleanup_notices', default=None)


@contextmanager
def collect_check_cleanup_notices(notices: list[str]) -> Iterator[None]:
    """Collect notices from this check's throwaway seats, even if startup aborts before yielding one."""
    token = _CHECK_CLEANUP_NOTICES.set(notices)
    try:
        yield
    finally:
        _CHECK_CLEANUP_NOTICES.reset(token)


@contextmanager
def temporary_seat(ship: Ship, tmux: Tmux, spec: SeatSpec, orders: list[post.Message], purpose: str,
                   *, installed_version: str | None = None, human: bool = False, check_inbox: bool = False,
                   check_watch: bool = False, check_teardown: bool = False, minimal_opening: str | None = None,
                   program_observation: version_reading.Observation | None = None) -> Iterator[Seat]:
    """Own a fresh temporary seat through transport retirement and every teardown stage.

    Callers register only orders this operation opened. Posts and receipts remain;
    a failure to retire transport leaves its home intact for later inspection.
    """
    # The check owns its task folder for the same lifetime as its seat.
    task = _check_task(ship, spec.name) if minimal_opening is not None else None
    spec = replace(spec, temporary=True, cwd=task if task is not None else spec.cwd)
    session = shipmod.Session(spec.session, spec.session, human=human)
    treated = replace(ship, sessions={**ship.sessions, spec.session: session}, seats={**ship.seats, spec.name: spec})
    seat = Seat(treated, spec, tmux)
    if minimal_opening is not None:
        if (human or not check_inbox or not minimal_opening
                or minimal_opening != seat.harness.minimal_check_task
                or not seat.harness.requires_deferred_opening):
            raise ShipError('task-only opening requires the adapter-declared temporary check; no launch')
    # A legacy bare version is a caller's hint. Only an executable observation
    # can stand in for a new probe of this seat's adapter.
    seat._check_program = program_observation
    store = post.Store(ship.runtime)
    storage_retired = False
    task_created = False

    def retire_storage() -> None:
        nonlocal storage_retired
        if check_inbox and not os.path.lexists(seat.trusted / trusted_files.LAUNCH) and not tmux.has_session(session.title):
            _retire_check_storage(ship.runtime, seat.name, remove_task=task_created)
            storage_retired = True
            # A home held only for credential settlement can outlive a completed retirement.
            if not os.path.lexists(seat.folder) or _held_for_renewal(ship, seat.name):
                _retire_check_seat_files(seat)

    with pending.transient_lock(ship.runtime, seat.name,
                                retire=(lambda: storage_retired) if check_inbox else None) as owned:
        if not owned:
            raise ShipError(f"{seat.name}: temporary seat ownership is busy; retry {purpose}")
        # A held renewal's record is unlinked after its home is gone. A stop between the two leaves the
        # record with no home, so that name stays taken until the record itself is gone.
        if (spec.name in ship.seats or spec.session in ship.sessions or tmux.has_session(session.title)
                or seat.folder.exists() or seat.trusted.exists() or (ship.runtime / "post" / "pending" / seat.name).exists()
                or store.for_seat(seat.name)
                or any(a.seat == seat.name for a in post.Attempts(ship.runtime).all())
                or _held_for_renewal(ship, spec.name)
                or (task is not None and os.path.lexists(task.parent))):
            raise ShipError(f"{seat.name}: temporary seat/session/history already exists; retry {purpose}")
        session_id = None
        # The seat, its inbox registration and its scratch retire in that order.
        # The transient lock remains held throughout.
        with ExitStack() as storage, ExitStack() as lifetime, ExitStack() as cleanup:
            seat.folder.mkdir(parents=True, exist_ok=False)
            storage.callback(retire_storage)
            _teardown(cleanup, treated, seat, tmux, orders, purpose,
                      lambda: tmux.kill_session_id(session_id) if session_id is not None else None,
                      down=seat._check_down if check_teardown else None)
            trusted_files.make(ship.runtime, seat.name)
            # Written before anything of it runs: an abandoned seat is named and qd down can take it.
            durable.replace_file(seat.trusted / TEMPORARY, json.dumps(
                {"purpose": purpose, "harness": spec.harness, "pool": spec.pools[0], "human": human}) + "\n")
            if task is not None:
                from . import sandbox

                sandbox.ensure_check_proof_folder(ship.runtime, seat.name)
                task.mkdir(exist_ok=False)
                task_created = True
            lifetime.enter_context(pending.check_inbox_registration(
                ship.runtime, seat.name, human, enabled=check_inbox, watch=check_watch))
            from . import disposable_lease
            disposable_lease.require_armed(ship, f"{seat.name}'s launch")
            session_id = tmux.new_session(session.title, env={"QD_SHIP": str(ship.folder)})
            disposable_lease.pin_server(ship, tmux)
            status = shlex.join([str(qd_bin() / "qd"), "--ship", str(ship.folder), "status", "--line"])
            tmux.status_line(session.title, status)
            with suppress(TmuxError, OSError):
                tmux.session_label(session.title, ship.folder)
            seat._check_opening = minimal_opening
            try:
                yield seat
            finally:
                seat._check_opening = None


def _teardown(cleanup: ExitStack, treated: Ship, seat: Seat, tmux: Tmux, orders: list[post.Message], purpose: str,
              end_session, down=None) -> None:
    """Register a temporary seat's teardown, run last-first: retire its transport, take it down, end its
    session, close the orders it was given, then remove its home, only once its program is proved ended."""
    store = post.Store(treated.runtime)
    retired = False
    launched = None

    def retire() -> None:
        nonlocal retired, launched
        try:
            launched = seat.launched()  # the program to prove ended before the home goes
        except (LaunchUnreadable, OSError):
            launched = None  # its launch.json stands, so the home stays; the status line names the seat
        pending.abandon(treated.runtime, seat.name, f"{purpose} ended; submission unconfirmed and never resent")
        retired = True

    def close_orders() -> None:
        with ExitStack() as closing:
            for order in orders:
                if order.kind == "order" and order.to == seat.name and store.is_open(order):
                    closing.callback(store.new, "report", seat.name, order.sender,
                                     f"{purpose} ended; closed by the temporary operation", re=order.id)

    def remove_home() -> None:
        # A launch still standing means down did not prove its program ended: the home stays, the status
        # line names the seat, and qd down <seat> finishes it (law: nothing-waits-silently).
        running = launched is not None and launched.start and process_alive(launched.pid, launched.start)
        if retired and not running:
            from . import credential

            with seat._lifecycle(wait=True):
                if not os.path.lexists(seat.trusted / trusted_files.LAUNCH):
                    credential.retire_home(treated, seat)

    held: list[int] = []
    previous: dict = {}

    def hold() -> None:
        """A signal that arrives during teardown waits for it: a second Ctrl-C or TERM never cuts it short."""
        if threading.current_thread() is threading.main_thread():
            for number in TEARDOWN_SIGNALS:
                previous[number] = signal.signal(number, lambda signum, frame: held.append(signum))

    def release() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if held:
            signal.raise_signal(held[0])  # acts now, through whatever handler stood before the teardown

    cleanup.callback(release)
    cleanup.callback(remove_home)
    cleanup.callback(close_orders)
    cleanup.callback(end_session)
    cleanup.callback(down or seat.down)
    cleanup.callback(retire)
    cleanup.callback(hold)


TEARDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


# -- a temporary seat that outlived its run --------------------------------------------------

# A check's seat raised before temporary seats recorded their raising: read from its name alone.
CHECK_SEAT = re.compile(r"check-(?:wake-)?[a-z][a-z0-9]*(?:-[a-z0-9]+)*-[0-9a-f]{4}")
UNREADABLE = "unreadable"


def _check_task(ship: Ship, name: str) -> Path:
    from .sandbox import check_proof_folder

    return check_proof_folder(ship.runtime, name) / 'task'


def is_check_scratch(ship: Ship, name: str) -> bool:
    return (name not in ship.seats and CHECK_SEAT.fullmatch(name) is not None
            and os.path.lexists(_check_task(ship, name).parent))


def _remove_check_task(runtime: Path, name: str, *, empty_only: bool) -> None:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as folders:
        try:
            check_root = os.open(runtime / 'check', flags)
            folders.callback(os.close, check_root)
            folder = os.open(name, flags, dir_fd=check_root)
            folders.callback(os.close, folder)
            if empty_only:
                try:
                    os.rmdir('task', dir_fd=folder)
                except OSError as error:
                    if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        raise ShipError(f"{runtime / 'check' / name / 'task'} still holds files") from None
                    raise
            else:
                shutil.rmtree('task', dir_fd=folder)
        except FileNotFoundError:
            pass


def _retire_check_storage(runtime: Path, name: str, *, remove_task: bool, empty_only: bool = False) -> None:
    from . import lifecycle

    _, registration = pending._check_paths(runtime, name)
    if os.path.lexists(registration):
        raise ShipError(f"{name}: check inbox registration still stands; scratch and locks retained")
    with lifecycle.claim(runtime, name, retire=True):
        if remove_task:
            _remove_check_task(runtime, name, empty_only=empty_only)


def _retire_check_seat_files(seat: Seat) -> None:
    from . import brief_change, ship_locks

    notices = _CHECK_CLEANUP_NOTICES.get()
    try:
        brief_change.forget(seat.ship.runtime, seat.name)
    except OSError as error:
        if notices is not None:
            notices.append(f'{seat.name}: brief-told marker retained ({error})')

    # Use exact names. A file with the same seat-name prefix may belong to another seat.
    for name in ('move', trusted_files.READERS, trusted_files.LAUNCHES):
        lock = ship_locks.for_seat_file(seat.trusted, name)
        try:
            ship_locks.retire_empty(lock, seat.name)
        except ship_locks.Busy:
            if notices is not None:
                notices.append(f'{lock.name}: held seat-file lock retained')
        except (ShipError, OSError) as error:
            if notices is not None:
                notices.append(f'{lock.name}: seat-file lock retained ({error})')


def down_check_scratch(ship: Ship, tmux: Tmux, name: str) -> str:
    """Retire the empty task and coordination of an exact check with no temporary seat."""
    if not is_check_scratch(ship, name):
        raise ShipError(f"{name}: no check scratch by that name")
    retired = False
    with pending.transient_lock(ship.runtime, name, retire=lambda: retired) as owned:
        if not owned:
            raise ShipError(f"{name}: its qd check is still running; scratch retained")
        if (_held_for_renewal(ship, name) or os.path.lexists(ship.runtime / 'seats' / name)
                or os.path.lexists(trusted_files.path(ship.runtime, name, TEMPORARY).parent)
                or tmux.has_session('qd-' + name)):
            raise ShipError(f"{name}: a check home, hold or session still stands; scratch retained")
        _retire_check_storage(ship.runtime, name, remove_task=True, empty_only=True)
        retired = True
    return f"{name}: empty check scratch and coordination retired"


def _temporary(ship: Ship, name: str, *, require_folder: bool = True) -> dict | str | None:
    """What temporary_seat recorded of a seat it raised whose home is still here: purpose, harness, pool and human;
    UNREADABLE when that record cannot be used; None when the name is no temporary seat's home.
    The release authority check reads the trusted record before looking for the folder."""
    folder = ship.runtime / "seats" / name
    if name in ship.seats or not shipmod.valid_name(name) or (require_folder and not folder.is_dir()):
        return None
    try:
        record = json.loads(trusted_files.path(ship.runtime, name, TEMPORARY).read_text())
    except FileNotFoundError:
        if not CHECK_SEAT.fullmatch(name):
            return None
        return {"purpose": "qd check", "harness": name.removeprefix("check-").removeprefix("wake-").rsplit("-", 1)[0],
                "pool": None, "human": name.startswith("check-wake-")}
    except (OSError, ValueError):
        return UNREADABLE
    valid = (isinstance(record, dict) and isinstance(record.get("purpose"), str) and record["purpose"].isprintable()
             and record.get("harness") in harnesses.NAMES and isinstance(record.get("pool"), str)
             and isinstance(record.get("human"), bool))
    return record if valid else UNREADABLE


def _held_for_renewal(ship: Ship, name: str) -> bool:
    """A home kept for reseeding or for human credential review, and named on the status line."""
    from . import credential
    return (ship.runtime / credential.HELD / f"{name}.json").exists()


def _unreadable_launch(name: str) -> str:
    return (f"its launch is unreadable: end its program, move runtime/trusted/{name}/{trusted_files.LAUNCH} "
            f"aside, then qd down {name}")


def _temporary_launch(ship: Ship, name: str) -> dict | str | None:
    """Read launch evidence, distinguishing an absent file from one that cannot be used."""
    path = trusted_files.path(ship.runtime, name, trusted_files.LAUNCH)
    try:
        return parse_launch(path.read_text(), name)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, LaunchUnreadable):
        return UNREADABLE


def _leftover(ship: Ship, name: str) -> tuple[dict | str, dict | str | None] | None:
    """A temporary seat's record and the launch it left, when no live run owns the seat; None otherwise."""
    record = _temporary(ship, name)
    if record is None or _held_for_renewal(ship, name):
        return None
    launch = _temporary_launch(ship, name)
    with pending.transient_lock(ship.runtime, name) as unowned:
        if not unowned:
            return None  # its run is live and owns it; it takes its own seat down
    return record, launch


def leftover_seats(ship: Ship) -> list[str]:
    """Plain words for every temporary seat that outlived its run, for the status line, until it is gone; and for
    every home kept for a renewal or human credential review."""
    from . import credential
    folder = ship.runtime / "seats"
    words = credential.held_words(ship)
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        found = _leftover(ship, path.name)
        if found is None:
            continue
        record, launch = found
        if record == UNREADABLE:
            words.append(f"{path.name}: a temporary seat's record is unreadable; inspect "
                         f"runtime/trusted/{path.name}/{TEMPORARY}")  # law: nothing-waits-silently
            continue
        if launch == UNREADABLE:
            state = _unreadable_launch(path.name)
        elif (pool := (launch or {}).get("pool") or record["pool"]) is not None and pool not in ship.pools:
            state = f"its pool {pool} is not declared: declare it again, then qd down {path.name}"
        else:
            running = launch is not None and process_alive(launch["pid"], launch.get("start"))
            state = f"its program {'still runs' if running else 'has ended'}; qd down {path.name}"
        words.append(f"{path.name} outlived its {record['purpose']}: {state}")  # law: nothing-waits-silently
    return words


def is_leftover(ship: Ship, name: str) -> bool:
    """qd down takes this name as a temporary seat left behind (refused while its run is live), not a declared seat."""
    return _temporary(ship, name) is not None


def down_leftover(ship: Ship, tmux: Tmux, name: str) -> str:
    """qd down <temporary seat>: take down a seat its run left, by that run's own teardown."""
    from . import credential

    folder = ship.runtime / "seats" / name
    record = _temporary(ship, name)
    if record is None:
        raise ShipError(f"{name}: no seat of this ship, and no temporary seat left behind by that name")
    if record == UNREADABLE:
        raise ShipError(f"{name}: its record is unreadable; inspect runtime/trusted/{name}/{TEMPORARY}")
    if _held_for_renewal(ship, name):
        if credential.held_for_review(ship, name):
            raise ShipError(f"{name}: its home is held for credential review; qd credential release {name}")
        if credential.kept_after_review(ship, name):
            raise ShipError(f"{name}: its temporary home was kept by the credential review decision")
        raise ShipError(f"{name}: its home is held for a renewal; the service reseeds its pool from it, then removes it")
    check = record['purpose'] in ('qd check', 'qd check human wake') and CHECK_SEAT.fullmatch(name) is not None
    storage_retired = False
    with pending.transient_lock(ship.runtime, name, retire=(lambda: storage_retired) if check else None) as owned:
        if not owned:
            raise ShipError(f"{name}: its {record['purpose']} is still running and takes its own seat down; nothing done")
        launch = _temporary_launch(ship, name)
        if launch == UNREADABLE:
            raise ShipError(f"{name}: {_unreadable_launch(name)}")
        harness_name = (launch or {}).get("harness") or record["harness"]
        pool = (launch or {}).get("pool") or record["pool"] or next(
            (p.name for p in ship.pools.values() if keyfile.accepts(harnesses.get(harness_name), p) is None), None)
        if pool not in ship.pools:
            raise ShipError(f"{name}: its pool {pool!r} is not declared: declare it again, then qd down {name}")
        title = "qd-" + name
        spec = SeatSpec(name, title, "worker", harness_name, (pool,), cwd=ship.workspace, temporary=True)
        session = shipmod.Session(title, title, human=record["human"])
        treated = replace(ship, sessions={**ship.sessions, title: session}, seats={**ship.seats, name: spec})
        seat = Seat(treated, spec, tmux)
        orders = post.Store(ship.runtime).open_for(name)
        downed: list[str] = []
        with ExitStack() as cleanup:
            _teardown(cleanup, treated, seat, tmux, orders, "qd down of a temporary seat left behind",
                      lambda: tmux.kill_session(title) if tmux.has_session(title) else None,
                      down=lambda: downed.append(seat.down()))
        _, marker = pending._check_paths(ship.runtime, name)
        if not folder.exists():
            try:
                descriptor = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            except FileNotFoundError:
                descriptor = None
            if descriptor is not None:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)  # its check's lease is gone with it
                    marker.unlink()
                except BlockingIOError:
                    pass
                finally:
                    os.close(descriptor)
            if check:
                _retire_check_storage(ship.runtime, name, remove_task=True)
                storage_retired = True
            return f"{name} down: " + (downed[0] if downed else "taken down") + " · its session ended, its home removed"
        if credential.held_for_review(ship, name):
            return f"{name}: its session ended; its home is held for credential review"
        if _held_for_renewal(ship, name):
            return f"{name}: its session ended; its home is held for credential renewal for {pool}"
        return (f"{name}: " + (downed[0] if downed else "not taken down")
                + f" · its home is kept until its program has ended; qd down {name} again")


# -- the ship ------------------------------------------------------------------------------


def read_seat(ship: Ship, spec: SeatSpec, tmux: Tmux) -> Seat | UnresolvedSeat:
    try:
        return Seat(ship, spec, tmux)
    except SelectionError as error:
        return UnresolvedSeat(ship, spec, tmux, error)


def seats(ship: Ship, tmux: Tmux, strict: bool = True, *, launching: bool = False) -> list[Seat | UnresolvedSeat]:
    """Lifecycle callers refuse unknown selection; readings retain its named failure."""
    if strict:
        return [Seat(ship, spec, tmux, launching=launching) for spec in ship.seats.values()]
    return [read_seat(ship, spec, tmux) for spec in ship.seats.values()]


@resting_failover.reading_pass()
def bring_up(ship: Ship, tmux: Tmux) -> list[str]:
    """Bring up unheld seats marked up, resuming what has a record."""
    proofs = [shipmod.fence(ship)]
    if not ship.is_repository:
        proofs.append(f"{ship.folder.name} is not its own repository: its declaration travels with the folder above")
    from . import disposable_lease, endpoint, fresh_handoff, write_bound
    disposable_lease.admit(ship, "ship startup")
    for seat in seats(ship, tmux, launching=True):
        if seat.is_up:
            proofs.append(f"{seat.name} already up in {seat.pane().id}")
        elif seat.spec.up:
            try:
                with seat._lifecycle():
                    pane = seat.pane()
                    if pane is not None and not pane.dead:
                        proof = f"{seat.name} already up in {pane.id}"
                    elif (state := resting_failover.hold_state(seat)) is not resting_failover.Hold.CLEAR:
                        proof = f"{seat.name} left down: {resting_failover.reason(seat, state)}"
                    elif held := write_bound.reason(ship.runtime, seat.name):
                        proof = f"{seat.name} left down: {held}"  # only a word for this seat lifts it
                    else:
                        try:
                            proof = seat._up_with_pool_choice(True, fresh_after_order=True)
                        except endpoint.LocalUnavailable as error:
                            pool = error.pool
                            durable.replace_file(seat.trusted / LOCAL_ENDPOINT_HELD,
                                                 json.dumps({'pool': pool.name, 'endpoint': pool.endpoint}) + '\n')
                            proof = f'{seat.name} left down: {error}; retry qd up {seat.name}'
            except shipmod.KeyRefused as refused:
                proof = str(refused)  # that seat alone stays down; the rest of the ship comes up
            except resume_target.Unproved as error:
                if error.pool is None:
                    raise
                proof = fresh_handoff.resume_unproved(seat, error, caller=ship.operator.lower()).proof
            proofs.append(proof)
    return proofs


def bring_down(ship: Ship, tmux: Tmux) -> list[str]:
    proofs = [seat.down() for seat in seats(ship, tmux)]
    for session in ship.sessions.values():
        if (tmux.has_session(session.title)
                and tmux.session_environment(session.title, "QD_SHIP") == str(ship.folder)
                and not tmux.panes(session.title)):
            tmux.kill_session(session.title)
    return proofs
