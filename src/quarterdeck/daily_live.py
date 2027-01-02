"""The daily live test: one minimal check for each program the ship did not use that day.

The schedule is a user timer of the same kind as the desk's morning report. This module
does not install that timer. Operations installs the text from ``qd daily-live --units``
after the desk agrees, as it does for the other ``qd-*`` units. Adapter-declared
exclusions remain held for the person to decide.
"""

from __future__ import annotations

import json
import math
import os
import secrets
import sqlite3
import shlex
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import check_capacity, durable, harness as harnesses, install, program_use, ship as shipmod
from .ship import Ship, ShipError
from .tmux import Tmux, TmuxError

WHEN = "23:00:00"  # the civil day is the one ending; the machine's zone, never a named zone
REPORTED = "daily-live-reported"  # in the ship's runtime: the latest civil day whose report is filed
OUTPUT_LIMIT = 2000

TIMER = f"""\
[Unit]
Description=Quarterdeck: the daily live test of programs the ship did not use

[Timer]
OnCalendar=*-*-* {WHEN}
Persistent=true

[Install]
WantedBy=timers.target
"""


@dataclass(frozen=True)
class Choice:
    program: str
    action: str  # check or skip
    use: str  # used, unused, unknown, held
    why: str


@dataclass(frozen=True)
class CheckRun:
    program: str
    exit_code: int | None
    output: str
    place: str | None = None
    socket: str | None = None
    retained: str | None = None
    not_tested: str | None = None
    week: str | None = None  # what the check used of the program's week, or that no measured reading says
    not_tested_tonight: bool = False
    home: dict[str, str] | None = None  # each stage's fixed verdict: 'private', 'not private' or 'not observed'
    operator_home: bool = False  # the named exception ran, in the operator's own home (OPERATOR_HOME)
    stopped: str | None = None  # the STAGES code where its first failure ended it, or None
    stopped_class: str | None = None  # that failure's FAILURE_CLASSES code, or None


# Where an invocation's first failure ended it, in fixed codes: the pool choice, each setup step of the throwaway
# before its private home, the private server, the home verdict, then the exercise or the check. Nothing else is
# ever said of a failure here: its class is one of FAILURE_CLASSES, and no output, message or repr is carried.
STAGES = ('no-pool', 'root', 'copy', 'pool-changed', 'setup', 'pool-staging', 'fence', 'stable-bundle', 'candidate',
          'framework', 'private-roots', 'server', 'home', 'exercise', 'check')
FAILURE_CLASSES = ('TmuxError', 'ShipError', 'OSError', 'other')


def failure_class(error: BaseException) -> str:
    """The fixed class of a failure: one of FAILURE_CLASSES, by type alone."""
    for name, kind in (('TmuxError', TmuxError), ('ShipError', ShipError), ('OSError', OSError)):
        if isinstance(error, kind):
            return name
    return 'other'


# Every check's program runs in private roots of its own under its throwaway. The one exception is named, by program,
# in its adapter registry (harness.capabilities.OPERATOR_HOME_PROGRAMS): it runs in the operator's home, as before,
# and its report says so each time it runs, by its adapter's own display name. No metadata makes another exception.
OPERATOR_HOME = "ran in the operator's home: {program} has no home switch"


def private_for(adapter) -> bool:
    """Whether a check of this adapter's program runs in private roots: always, but for the named exception."""
    from .harness.capabilities import runs_in_operator_home
    return not runs_in_operator_home(adapter.name)


def operator_home_line(program: str) -> str:
    adapter = harnesses.get(program)
    return OPERATOR_HOME.format(program=getattr(adapter, 'display_name', None) or program)
PRIVATE_XDG = ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR')
NOT_OBSERVED = 'not observed'


def home_names() -> tuple[str, ...]:
    """HOME, the XDG roots and every registered adapter's own home variable, from adapter metadata alone. An adapter
    that cannot be built is an error here, never a variable silently left out."""
    names = {'HOME', *PRIVATE_XDG}
    for name in harnesses.NAMES:
        variable = harnesses.get(name).home_variable
        if variable:
            names.add(variable)
    return tuple(sorted(names))


def private_roots(parent: Path) -> dict[str, str]:
    """A fresh 0700 folder for each name, made exclusively inside the throwaway, which its teardown removes."""
    base = parent / 'private-home'
    base.mkdir(mode=0o700)
    roots = {}
    for name in home_names():
        folder = base / name.lower()
        folder.mkdir(mode=0o700)
        roots[name] = str(folder)
    return roots


def private_environment(parent: Path, roots: dict[str, str]) -> dict[str, str]:
    """The environment the throwaway's server and child start with: this process's, with the private roots in place of
    HOME, the XDG roots and the home variables, and the two markers that carry them through a child's own probes and
    each pane's gate. This process's own environment is never changed: a service thread shares it with the crew."""
    from . import version_reading
    env = os.environ.copy()
    for key in ('TMUX', 'TMUX_PANE'):
        env.pop(key, None)  # the server is never started from inside another
    env.update(roots)
    env[version_reading.PRIVATE_ROOT] = str(parent)
    env[version_reading.PRIVATE_NAMES] = ':'.join(roots)
    return env


def server_verdict(tmux: Tmux, roots: dict[str, str], parent: Path) -> str:
    """The server's own global environment, which every pane inherits, read once after it starts."""
    from . import version_reading
    try:
        lines = tmux.run('show-environment', '-g').splitlines()
    except (TmuxError, OSError):
        return NOT_OBSERVED
    found = {}
    for line in lines:
        name, assignment, value = line.partition('=')
        if assignment and not name.startswith('-'):
            found[name] = value
    return version_reading.private_verdict(found, roots, str(parent))


def recorded_verdicts(parent: Path, stage: str) -> str:
    """A stage the throwaway's probes or gates judged and recorded (version_reading.record_verdict,
    start_gate._record): 'not private' where any did, 'private' where all did, 'not observed' where none did."""
    from . import version_reading
    folder = parent / version_reading.VERDICTS
    try:
        names = os.listdir(folder) if folder.is_dir() and not folder.is_symlink() else []
    except OSError:
        names = []
    if any(name.startswith(f'{stage}-not-private-') for name in names):
        return 'not private'
    return 'private' if any(name.startswith(f'{stage}-private-') for name in names) else NOT_OBSERVED


def _no_pool_reason(program: str) -> str:
    return (f'no subscription or local pool that {program} can use is declared; '
            'the nightly check never pays by a key')


def wall_reason(ship: Ship, program: str, now: datetime) -> str | None:
    """Read the originating book for the first pool eligible for the nightly check.

    No native usage refresh or pool fallback belongs to this nightly preflight.
    A missing book has no recorded wall; an unreadable one cannot establish
    whether this check is safe to start, so it is deferred without spending.
    """
    from .ledger import Ledger
    from .quota import reset_text
    from .usage_cache import parse
    from .check import LENT, check_pool
    pool, reason = check_pool(ship, harnesses.get(program))
    if reason == LENT:
        return reason
    if pool is None:
        return _no_pool_reason(program)
    try:
        book = Ledger.reading(ship.runtime / 'ledger.sqlite')
        if book is None:
            return None
        with book:
            walls = book.walls(ship, now, pool=pool.name)
            if not walls:
                return None
            resets = [reset_text(row.resets_at) for row in book.usage.rows(pool.name)
                      if row.blocks and row.complete and row.used >= 1 and parse(row.resets_at) > now]
            detail = '; '.join(dict.fromkeys([*walls, *resets]))
            return f'pool {pool.name} is at its limit: {detail}; try again the next night'
    except (OSError, sqlite3.Error, ValueError):
        return 'pool limit reading is unavailable; try again the next night'


def machine_zone():
    """The zone the machine is set to, from its localtime link. A fixed offset is the fallback."""
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return datetime.now().astimezone().tzinfo
    name = target.replace("\\", "/").split("zoneinfo/")[-1]
    if not name or name == target.replace("\\", "/"):
        return datetime.now().astimezone().tzinfo
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except (OSError, ValueError, KeyError, ModuleNotFoundError):
        return datetime.now().astimezone().tzinfo


def current_time() -> datetime:
    zone = machine_zone()
    try:
        return datetime.now(zone)
    except (TypeError, ValueError, OverflowError):
        return datetime.now().astimezone()


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.tzinfo.utcoffset(moment) is None:
        raise ShipError("the daily live clock needs a timezone")
    return moment


def covered_day(moment: datetime) -> datetime:
    """The latest civil day whose 23:00 has passed, at its 23:00 in ``moment``'s zone.

    The timer is persistent, so a 23:00 the machine missed runs on its next start, after
    midnight: that catch-up covers the day that ended, never the day just begun.
    """
    moment = _aware(moment)
    hour, minute, second = (int(part) for part in WHEN.split(":"))
    day = moment.date()
    if moment.time().replace(tzinfo=None) < time(hour, minute, second):
        day -= timedelta(days=1)
    return datetime.combine(day, time(hour, minute, second), tzinfo=moment.tzinfo)


def last_reported(ship: Ship) -> tuple[date, str] | None:
    """The latest civil day this ship's daily live test has filed a report for, and that report's id."""
    path = ship.runtime / REPORTED
    try:
        data = json.loads(path.read_text())
        day, report = date.fromisoformat(data["day"]), data["report"]
        if not isinstance(report, str):
            raise ValueError
        return day, report
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        raise ShipError(f"{path}: the daily live test's record of its last reported day is unreadable; "
                        "nothing was run, so no day is reported twice") from None


def classify(row: dict, *, history_known: bool, day: datetime) -> str:
    """``used``, ``unused`` or ``unknown`` for one program on ``day``'s civil date.

    Used is a positive reading only: a seat working now, or a turn that ended on that
    civil date while the history reading is complete. Anything else is not treated as used.
    """
    if row.get("working_now") is True:
        return "used"
    ended = program_use.instant(row.get("last_turn_ended"))
    on_day = ended is not None and ended.astimezone(day.tzinfo).date() == day.date()
    if history_known and on_day:
        return "used"
    stamp = row.get("last_turn_ended")
    stamp_known = stamp in (None, "") or ended is not None
    if history_known and row.get("working_now") is False and stamp_known and not on_day:
        return "unused"
    return "unknown"


def exclusions() -> dict[str, str]:
    """Pure adapter metadata; no installed program or provider is called."""
    return {name: reason for name in harnesses.NAMES
            if (reason := harnesses.get(name).daily_live_hold_reason) is not None}


def checkable(name: str) -> bool:
    """A native program that is not excluded from unattended checks."""
    if name not in harnesses.NAMES:
        return False
    try:
        adapter = harnesses.get(name)
        return not adapter.synthetic and adapter.daily_live_hold_reason is None
    except ShipError:
        return False


def pooled(ship: Ship, readings) -> list[dict]:
    """Plan a pool-only program when its native provider is declared, even if preflight must skip the check."""
    rows = list(readings or ())
    seen = {row.get("harness") for row in rows if isinstance(row, dict)}
    for name in harnesses.NAMES:
        if name in seen or not checkable(name):
            continue
        try:
            adapter = harnesses.get(name)
            if getattr(adapter, "daily_live_by_pool", False) is not True:
                continue
        except ShipError:
            continue
        if any(pool.provider == adapter.native_provider for pool in ship.pools.values()):
            rows.append(dict(harness=name, working_now=None, last_turn_ended=None))
    return rows


def plan(readings, *, history_error: str | None, day: datetime) -> list[Choice]:
    """Excluded and used programs are skipped. Unknown use is checked."""
    day = _aware(day)
    found: dict[str, dict] = {}
    for row in readings or ():
        if not isinstance(row, dict):
            continue
        name = row.get("harness")
        if not isinstance(name, str) or not name.strip():
            continue
        found[name] = row
    held = exclusions()
    choices = [Choice(name, "skip", "held", reason) for name, reason in held.items()]
    history_known = history_error is None
    for name in sorted(found, key=str.casefold):
        if name.casefold() in held:
            continue
        use = classify(found[name], history_known=history_known, day=day)
        if use == "used":
            choices.append(Choice(name, "skip", use, "used that day"))
        elif not checkable(name):
            choices.append(Choice(name, "skip", use, "not a program a live check runs"))
        else:
            why = "use unknown" if use == "unknown" else "not used that day"
            choices.append(Choice(name, "check", use, why))
    return choices


def memory_root() -> Path | None:
    """``/dev/shm`` when it is a real writable directory. A link is not accepted."""
    path = Path("/dev/shm")
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode) and os.access(path, os.W_OK | os.X_OK):
        return path
    return None


def ship_root(scratch: Path | None) -> Path:
    """Use memory when available, else explicit scratch or the system temporary directory."""
    found = memory_root()
    if found is not None:
        return found
    return scratch if scratch is not None else SYSTEM_TMP


def _bounded(text: str) -> str:
    text = text.strip()
    if len(text) <= OUTPUT_LIMIT:
        return text
    return text[:OUTPUT_LIMIT] + "\n… truncated"


def _restore(previous: str | None) -> None:
    if previous is None:
        os.environ.pop("TMUX_TMPDIR", None)
    else:
        os.environ["TMUX_TMPDIR"] = previous


SYSTEM_TMP = Path('/tmp')  # what every jail replaces with its own; TMPDIR may name a folder a jail is given

def open_private(ship_parent: Path, environment: dict[str, str] | None = None) -> Tmux:
    """A creator-owned server. An inherited ``TMUX_TMPDIR`` is not where it is created. With ``environment``, the
    server is born with it and every client command runs with it (Tmux.private)."""
    places: list[Path] = []
    memory = memory_root()
    if memory is not None:
        places.append(memory)
    places.append(ship_parent)
    # Last, a private folder of this user's own under the system's temporary folder: never the project's work/,
    # which jails see through the workspaces bound from it.
    private = SYSTEM_TMP / f"qd-live-tmux-{os.getuid()}"  # the system's own, never TMPDIR's
    try:
        private.mkdir(mode=0o700, exist_ok=True)
        info = private.lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not stat.S_ISLNK(info.st_mode):
            places.append(private)
    except OSError:
        pass
    errors = []
    for place in places:
        try:
            place.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            errors.append(f"{place}: {error}")
            continue
        previous = os.environ.get("TMUX_TMPDIR")
        os.environ["TMUX_TMPDIR"] = str(place)
        try:
            return Tmux.private(place) if environment is None else Tmux.private(place, environment=environment)
        except (TmuxError, OSError) as error:
            errors.append(f"{place}: {error}")
        finally:
            _restore(previous)
    raise TmuxError("no private tmux server; " + "; ".join(errors))


def _child_env(folder: Path, socket: str, base: dict[str, str] | None = None) -> dict[str, str]:
    env = (os.environ if base is None else base).copy()
    for key in ("QD_SEAT", "TMUX", "TMUX_PANE", "TMUX_TMPDIR", "QD_DEFAULT_SHIP",
                "QD_COPY_START", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"):
        env.pop(key, None)
    env["QD_SHIP"] = str(folder)
    env["QD_TMUX_SOCKET"] = socket
    return env


def start_private(tmux: Tmux) -> None:
    """Start and size the private server before handing it to the check child.

    The creator API keeps exit-empty off. Retire the bootstrap session by its
    identity, leaving the empty server available until this creator closes it.
    """
    previous = {key: os.environ.pop(key, None) for key in ('TMUX', 'TMUX_PANE')}
    try:
        bootstrap = tmux.new_session('qd-daily-live-bootstrap')
        tmux.kill_session_id(bootstrap)
        width = tmux.run('show-options', '-gv', 'default-size').strip().split('x', 1)[0]
        tmux.run('set-option', '-g', 'default-size', f'{width}x50')
    finally:
        for key, value in previous.items():
            if value is not None:
                os.environ[key] = value


def _release(tmux: Tmux | None, parent: Path | None, *, made: dict | None = None) -> str | None:
    """Close the private server, which ends the check's panes, then carry every renewal of the copy before its
    scratch is removed (scratch_teardown); a copy that keeps one stays whole, and the words say where and why."""
    if tmux is not None and not tmux.close():
        return f"private tmux retained: {tmux.held}; ship retained at {parent}"
    if parent is not None:
        from . import scratch_teardown
        _, retained = scratch_teardown.remove(parent, made=made)
        return retained
    return None


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _bucket(reading, name: str) -> tuple[float, datetime, datetime] | None:
    """The used fraction, reset and reading time of the one complete measured bucket ``name`` of a retained check
    reading; None for a reading that is missing, refused, malformed or ambiguous, or a fraction outside 0 to 1."""
    if not isinstance(reading, dict) or reading.get("error") is not None or reading.get("called") is not True:
        return None
    windows = reading.get("windows")
    if not isinstance(windows, list):
        return None
    named = [window for window in windows if isinstance(window, dict) and window.get("name") == name]
    if len(named) != 1 or named[0].get("error") is not None:
        return None
    used, resets, read = named[0].get("used"), _moment(named[0].get("resets_at")), _moment(reading.get("read_at"))
    if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 1:
        return None
    if resets is None or read is None:
        return None
    return float(used), resets, read


UNREADABLE = "the readings could not be read"


def week_used(program: str, runtime: Path) -> str | None:
    """What the check used of ``program``'s week, from the check's own readings before and after its turn.

    Only for a program whose adapter names its week's bucket. The two readings are the ones the check took in its
    one seat's home on its one pool (check._check_usage); nothing is requested here. They are compared only when
    both are complete, in order, name the same reset, so the same window, and the use did not fall; otherwise the
    words say there is no measured figure, and no estimate stands in for one. Never raises for what it reads."""
    try:
        bucket = getattr(harnesses.get(program), "daily_live_week_window", None)
    except ShipError:
        return None
    if bucket is None:
        return None
    lead = f"{program}: use of its week: no measured reading"
    try:
        place = runtime / "check"
        folders = sorted(place.glob(f"check-{program}-*")) if place.is_dir() else []
        if len(folders) != 1:
            return f"{lead} ({'the check took none' if not folders else 'the check left more than one'})"
        found = {}
        for stage in ("before", "after"):
            path = folders[0] / f"usage-{stage}.json"
            found[stage] = (_bucket(json.loads(path.read_bytes()), bucket)
                            if path.is_file() and not path.is_symlink() else None)
    except (OSError, ValueError, TypeError, RecursionError):
        return f"{lead} ({UNREADABLE})"
    missing = [stage for stage, value in found.items() if value is None]
    if missing:
        return f"{lead} ({' and '.join(missing)} the turn unavailable)"
    (before, reset, first), (after, later, second) = found["before"], found["after"]
    if second < first:
        return f"{lead} (the readings are out of order)"
    if reset != later:
        return f"{lead} (the week reset between the two readings)"
    if after < before:
        return f"{lead} (the week's use fell between the two readings)"
    spent = round((after - before) * 100)
    return (f"{program}: use of its week: {spent} percentage points measured ({round(before * 100)}% before "
            f"the turn, {round(after * 100)}% after; whole percents as the program reports them)")


class _LentDuringSetup(Exception):
    """A lend began while making the copy, before any exercise started."""


def invoke(origin: Ship, program: str, root: Path, qd: str | None = None, *,
           exercise=None, after_teardown=None, artifact=None, pool_name=None, discovered=False,
           remote_test: str | None = None, remote_test_name: str | None = None, stopped_at=None,
           life: int | None = None) -> CheckRun:
    """``qd check PROGRAM --minimal`` with every copied seat's workspace inside the throwaway.

    The workspace sits beside the copied ship, outside its folder and away from the originating project.
    Remove both with the throwaway and its server afterward.

    ``discovered`` marks ``artifact`` as a publisher candidate the origin has verified but not declared: only the
    throwaway declares it, as its program's pin, staged and verified like any pin. The origin's file is unchanged.

    ``remote_test`` is the full id of one agreed test's approval post, an order to ``ship`` from the origin's desk or
    captain, and ``remote_test_name`` the name it gives the test (remote_test.approval): this invocation claims it once
    for its own throwaway and this process, before any seat of it starts, so the one seat it names keeps its declared
    remote control through this invocation's restarts and fresh Seats alone. Every exit closes it before the teardown
    and records the teardown on it apart; a close or a teardown record that fails makes the run unsuccessful. Without
    it, every seat of the throwaway launches with its remote control withheld.

    ``stopped_at`` is told the first failure once, before the teardown, as (STAGES code, FAILURE_CLASSES code), so a
    caller's teardown callback can keep it through a cut; the result carries the same pair.

    ``life`` is the throwaway's lease in seconds (disposable_lease, 1 minute to 8 hours), 30 minutes unless given;
    it is checked before anything is made and fixed when the lease is armed, before the server starts.
    """
    from .check import LENT, check_pool

    adapter = harnesses.get(program)
    def scoped(ship):
        return ship if pool_name is None else replace(ship, pools={pool_name: ship.pool(pool_name)})

    if pool_name is not None and exercise is None:
        raise ShipError('a named pool requires a fixed qualification exercise')
    if (remote_test is None) != (remote_test_name is None):
        raise ShipError('an agreed remote-control test is named by its approval post and its own name, both')
    from . import disposable_lease
    disposable_lease.initial(life)  # a life outside the lease's bounds is refused before anything is made
    if discovered and (exercise is None or artifact is None or pool_name is not None
                       or origin.program_pins.get(program) is None or origin.artifact(program, artifact.sha256)):
        raise ShipError('a discovered candidate needs a fixed exercise, the declared stable pin and its own digest')
    pool, reason = check_pool(scoped(origin), adapter)
    if reason == LENT:
        return CheckRun(program, 0, '', not_tested=LENT)
    if pool is None:
        return CheckRun(program, None, '', not_tested=_no_pool_reason(program), stopped='no-pool')
    parent = root / f"qd-daily-live-{secrets.token_hex(8)}"
    owned = None
    made = None  # the root this check made, by device and inode and creation token, carried to its removal
    tmux = None
    code: int | None = None
    output = ""
    socket = None
    retained = None
    not_tested = None
    week = None
    folder = None
    roots = None  # the private roots, from staging to teardown; None for the named exception
    home = None
    ran = False
    claimed = None  # the agreed remote-control test this invocation holds, by its throwaway's token
    private = private_for(adapter)
    stage = 'root'  # the step now running: a failure is told at this code, and the first one stands
    stopped = None
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=False)
        owned = parent
        stage = 'copy'
        from . import pool_fence
        created_as = list(pool_fence._identity(parent.lstat()))  # the folder this check just made
        folder = parent / origin.folder.name
        shutil.copytree(origin.folder, folder, symlinks=True,
                        ignore=shutil.ignore_patterns("runtime", ".git", "__pycache__"))
        copied = shipmod.load(folder)
        declaration = copied.file.read_text()
        original_layout = shipmod._from_text(declaration, origin.folder)
        confirmed, reason = check_pool(scoped(original_layout), adapter)
        if reason == LENT:
            raise _LentDuringSetup
        if confirmed != pool:
            not_tested = 'the declared check pool changed'
            stage = 'pool-changed'
            raise ShipError(not_tested)
        stage = 'setup'
        workspace = parent / 'workspace'
        workspace.mkdir(mode=0o700)  # a fresh writable folder, never the originating workspace
        declaration = shipmod.edit(declaration, 'ship', 'workspace', str(workspace))
        for name in copied.seats:
            declaration = shipmod.edit(declaration, f'seats.{name}', 'cwd', str(workspace))
        durable.replace_file(folder / 'ship.toml', declaration)
        from . import pool_fence
        creation = pool_fence.creation('daily-live', origin.runtime)
        pool_fence.mark(parent, life=life, created=creation)  # made just above
        # From here the root is removed only as the folder made, with this creation's token: a failure before the
        # mark keeps the plain removal of an unmarked root.
        made = dict(identity=created_as, token=creation["token"])
        if remote_test is not None:
            from . import remote_test as remote
            remote.claim(origin, remote_test, remote_test_name or '', program, root=parent, token=creation["token"],
                         folder=folder)
            claimed = creation["token"]  # from here every exit closes it, before the teardown
        stage = 'pool-staging'
        pool_fence.stage_copy(parent, folder, origin.folder, socket=None)  # before anything of it starts
        copied = shipmod.load(folder)
        # The copy left its runtime behind: make it as any ship's is made, fence first, before anything of it is
        # read or written. A private version home is made only inside a fenced runtime (_version_in_runtime).
        stage = 'fence'
        shipmod.fence(copied)
        stage = 'stable-bundle'
        if pool_name is not None and artifact is not None and origin.program_pins.get(program) == artifact:
            # A promoted route qualifies that artifact alone. Its former release may still be declared.
            shipmod._stage_program_pin(copied, program, artifact, copied.program_pins.get(program))
        else:
            shipmod.stage_program_pin(origin, copied, program)
        stage = 'candidate'
        if discovered:
            staged = artifact.for_ship(folder)
            shipmod._stage_program_pin(copied, program, artifact, staged)
            declaration = copied.file.read_text()  # includes the staged pool locations
            declaration = shipmod.edit(declaration, f'programs.{program}', 'path',
                                       f'runtime/programs/{staged.program_path}')
            declaration = shipmod.edit(declaration, f'programs.{program}', 'sha256', staged.sha256)
            durable.replace_file(folder / 'ship.toml', declaration)
            copied = shipmod.load(folder)
            if copied.program_pins.get(program) != staged:
                raise ShipError('the throwaway does not declare the discovered candidate')
        elif artifact is not None and origin.program_pins.get(program) != artifact:
            if origin.program_candidates.get(program) != artifact:
                raise ShipError('qualification names an undeclared artifact')
            stable = copied.program_pins[program]
            candidate = copied.program_candidates[program]
            declaration = copied.file.read_text()  # includes the staged pool locations
            for section, pin in ((f'programs.{program}', candidate), (f'programs.{program}.candidate', stable)):
                declaration = shipmod.edit(declaration, section, 'path', f'runtime/programs/{pin.program_path}')
                declaration = shipmod.edit(declaration, section, 'sha256', pin.sha256)
            durable.replace_file(folder / 'ship.toml', declaration)
            copied = shipmod.load(folder)
        stage = 'framework'
        if origin.code == "checkout":
            qd = qd or installed_qd(origin)
        else:
            qd = str(install.stage_disposable_copy(origin, copied))
        environment = None
        stage = 'private-roots'
        if private:
            # After staging, with the origin's own HOME, so every pool resolves as it always has; before the server,
            # every probe and every program. They go with the throwaway at teardown.
            roots = private_roots(parent)
            environment = private_environment(parent, roots)
            home = {}
        stage = 'server'
        tmux = open_private(parent, environment)
        socket = tmux.socket
        pool_fence.bind_socket(parent, folder, socket)  # the scratch names its server before the check starts
        disposable_lease.admit(copied, "daily live check")  # its lifetime timer runs before its server does
        start_private(tmux)
        disposable_lease.pin_server(copied, tmux)  # the timer ends this exact server and no other
        env = _child_env(folder, socket, environment)
        from . import version_reading
        if roots is not None:
            home['server'] = server_verdict(tmux, roots, parent)
            if exercise is None:
                home['child'] = version_reading.private_verdict(env, roots, str(parent))
            if 'not private' in home.values():  # judged before anything runs: nothing runs outside its roots
                stage = 'home'
                raise ShipError('its private home was not in place before the check; nothing was run')
        if getattr(origin, 'local_engines', ()) and check_pool(scoped(origin), adapter)[1] == LENT:
            raise _LentDuringSetup
        stage = 'check' if exercise is None else 'exercise'
        if exercise is None:
            completed = subprocess.run(
                [qd, "--ship", str(folder), "check", program, "--minimal"],
                env=env, capture_output=True, text=True, check=False,
            )
            ran = True  # the child started and ended: a creation that failed raised above, and claims no run
            code = completed.returncode
            output = _bounded(completed.stdout + completed.stderr)
        else:
            ran = True
            try:
                if roots is None:
                    exercise(scoped(copied), tmux, qd, env)
                else:
                    with version_reading.private_roots(roots, str(parent)):
                        exercise(scoped(copied), tmux, qd, env)
            except Exception as error:
                output = f'qualification exercise did not finish ({type(error).__name__})'
                stopped = ('exercise', failure_class(error))
            else:
                code = 0
    except _LentDuringSetup:
        code, not_tested = 0, LENT
    except (OSError, TmuxError, ShipError) as error:
        code = None
        output = _bounded(f"check did not finish: {error}")
        stopped = stopped or (stage, failure_class(error))
    except BaseException as error:  # not caught here; its stage is still told before the teardown below
        stopped = stopped or (stage, failure_class(error))
        raise
    finally:
        if stopped is not None and stopped_at is not None:
            try:  # told once, before the teardown, so the caller's teardown callback can keep it
                stopped_at(*stopped)
            except Exception:
                pass  # a caller's record of the stop never keeps the throwaway from its cleanup below
        if folder is not None:
            try:
                week = week_used(program, folder / shipmod.RUNTIME)  # read before the throwaway is removed
            except Exception:  # nothing read here may keep the throwaway from its cleanup below
                week = f"{program}: use of its week: no measured reading ({UNREADABLE})"
        if home is not None:
            try:  # read before the throwaway is removed; what was never recorded stays 'not observed'
                home.setdefault('server', NOT_OBSERVED)
                if exercise is None:
                    home.setdefault('child', NOT_OBSERVED)
                home['probes'] = recorded_verdicts(parent, 'probe')
                home['launch'] = recorded_verdicts(parent, 'launch')
            except Exception:
                home = {stage: NOT_OBSERVED for stage in ('server', 'child', 'probes', 'launch')}
            if 'not private' in home.values() and code is not None:
                code = None
                output = _bounded('check did not finish: its program would not have run in its private home at: '
                                  + ', '.join(stage for stage, verdict in home.items() if verdict == 'not private'))
        if claimed is not None:
            from . import remote_test as remote
            try:  # spent whatever the end, and before the teardown: no seat starts under it again
                remote.close(origin.runtime, remote_test, claimed, 'passed' if code == 0 else 'failed')
            except Exception as error:  # never keeps the throwaway from its cleanup below, never a silent success
                code = None
                output = _bounded(f"{output}\nagreed remote test {remote_test} not closed: {type(error).__name__}")
        try:
            retained = _release(tmux, owned, made=made)
        except OSError as error:
            retained = f"throwaway retained at {parent}: {error}"
        if claimed is not None:
            try:  # the teardown beside the test's outcome: clean, or what was retained, whether or not it passed
                remote.torn_down(origin.runtime, remote_test, claimed, retained)
            except Exception as error:  # the run is not a success while its teardown is unrecorded
                code = None
                output = _bounded(f"{output}\nagreed remote test {remote_test} teardown not recorded: "
                                  f"{type(error).__name__}")
        if after_teardown is not None:
            after_teardown(retained is None)
    return CheckRun(program, code, output, place=str(parent), socket=socket, retained=retained, week=week,
                    not_tested=not_tested, not_tested_tonight=not_tested is not None, home=home,
                    operator_home=ran and not private, stopped=None if stopped is None else stopped[0],
                    stopped_class=None if stopped is None else stopped[1])


def report_body(day: datetime, choices: list[Choice], results: dict[str, CheckRun],
                history_error: str | None) -> str:
    from .check import LENT
    lines = [f"Daily live test for {day.date().isoformat()}.", ""]
    if history_error:
        lines.append(f"Readings: {history_error}")
        lines.append("")
    held = exclusions()
    lines.extend(held.values())
    for choice in choices:
        if choice.program.casefold() in held:
            continue
        if choice.action == "skip":
            if choice.use == "used":
                lines.append(f"{choice.program}: used that day; not checked")
            else:
                lines.append(f"{choice.program}: {choice.why}; not checked")
            continue
        run = results[choice.program]
        if run.not_tested:
            when = ' tonight' if run.not_tested_tonight else ''
            note = LENT if run.not_tested == LENT else f'not tested{when}: {run.not_tested}'
            lines.append(f'{choice.program}: {note}')
            if run.retained:
                lines.append(f'  retained: {run.retained}')
            continue
        if run.exit_code == 0 and not run.retained:
            state = "check passed"
        elif run.exit_code is None:
            state = "check did not finish"
        else:
            state = f"check failed (exit {run.exit_code})"
        lines.append(f"{choice.program}: {choice.why}; {state}")
        if run.week:
            lines.append(f"  {run.week}")
        if run.operator_home:
            lines.append(f"  {operator_home_line(run.program)}")
        if run.home:
            lines.append("  home: " + " · ".join(f"{stage} {verdict}" for stage, verdict in run.home.items()))
        if run.retained:
            lines.append(f"  retained: {run.retained}")
        if run.output and (run.exit_code != 0 or run.retained):
            lines.append(run.output)
    return "\n".join(lines) + "\n"


def desk_name(ship: Ship) -> str:
    desks = sorted(name for name, spec in ship.seats.items() if spec.role == "desk")
    if len(desks) != 1:
        found = ", ".join(desks) if desks else "none"
        raise ShipError(f"daily live test needs one seat with role desk; found {found}")
    return desks[0]


def run(ship: Ship, *, now: datetime | None = None, readings=None, history_error: str | None = None,
        runner=None, scratch: Path | None = None, qd: str | None = None):
    """Check what the covered day did not show as used, then one report to the desk.

    The day is ``covered_day``. A day already reported is not run again: nothing is checked
    or filed, and the message is None. Returns the message and whether any check failed.
    """
    from . import daily_report, ship_locks

    moment = covered_day(now if now is not None else current_time())
    filing = daily_report.Filing(ship.runtime, REPORTED, desk_name(ship), moment)
    reported = last_reported(ship)
    if reported and reported[0] >= moment.date() and filing.settled(reported):
        return None, False
    shipmod.fence(ship)
    # Only another daily run waits here. Neither post admission nor the release journal spans a check.
    with ship_locks.held(ship_locks.path(ship.runtime, "daily-live.lock"), "daily live report"):
        recovered = filing.recover(last_reported(ship))
        if recovered is not None:
            return recovered
        body, failed = _checks(ship, moment, now, readings, history_error, runner, scratch, qd)
        return filing.file(body, failed)


def _checks(ship, moment, now, readings, history_error, runner, scratch, qd):
    if readings is None:
        from .seat import seats
        readings, history_error = program_use.collect(ship, seats(ship, Tmux.for_ship(ship), False))
        readings = pooled(ship, readings)  # a program no seat runs is read from its pool, not from a seat
    choices = plan(readings, history_error=history_error, day=moment)
    results = {choice.program: one(ship, choice.program, moment.date(), now=now, runner=runner,
                                   scratch=scratch, qd=qd)
               for choice in choices if choice.action == "check"}
    failed = any((item.exit_code != 0 or item.retained) and not item.not_tested for item in results.values())
    return report_body(moment, choices, results, history_error), failed


def one(ship, program, day, *, now=None, runner=None, scratch=None, qd=None):
    """One nightly check, including the same preflights on a deferred attempt."""
    from . import daily_render
    from .check import LENT

    def preflight():
        reason = wall_reason(ship, program, now if now is not None else current_time())
        if reason == LENT:
            if daily_render.defer(ship, program, day):
                return CheckRun(program, 0, '', not_tested=LENT)
            # A healthy return won the lock. There is no outstanding check to wake.
            reason = wall_reason(ship, program, now if now is not None else current_time())
        return CheckRun(program, None, '', not_tested=reason) if reason else None

    try:
        if skipped := preflight():
            return skipped
        with check_capacity.reserve(ship) as reason:
            if reason:
                return CheckRun(program, None, '', not_tested=reason)
            # Finding the common repository can take a few seconds.
            if skipped := preflight():
                return skipped
            run = (runner or invoke)(ship, program, ship_root(scratch), qd)
            if run.not_tested == LENT and not run.retained and not daily_render.defer(ship, program, day):
                # The first invocation never started. The lend ended before it could be queued.
                if skipped := preflight():
                    return skipped
                return (runner or invoke)(ship, program, ship_root(scratch), qd)
            return run
    except Exception as error:  # a stand-in or a copy that raises still has to be reported
        return CheckRun(program, None, _bounded(f"check did not finish: {error}"))


def installed_qd(ship: Ship) -> str:
    """The ship's installed command when it has one, otherwise the command now running."""
    candidate = ship.runtime / "venv" / "bin" / "qd"
    if ship.code != "checkout" and os.access(candidate, os.X_OK):
        return str(candidate)
    invoked = Path(sys.argv[0])
    if invoked.is_file():
        return str(invoked.resolve())
    found = shutil.which("qd")
    return found or str(candidate)


def units(qd: str, folder: Path) -> str:
    """The timer and the oneshot, in the form of the desk's morning report. Nothing is installed."""
    service = f"""\
[Unit]
Description=Quarterdeck: check each program the ship did not use today, and report to the desk

[Service]
Type=oneshot
TimeoutStartSec=infinity
Environment=QD_SHIP={shlex.quote(str(folder))}
UnsetEnvironment=QD_SEAT
ExecStart={shlex.quote(qd)} daily-live
"""
    return TIMER + "\n" + service
