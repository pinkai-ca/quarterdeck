"""An uncounted rehearsal of a verified program release beside the release in use, from start to finish.

It counts for nothing. It spends no one-use entry, makes no daily claim, writes no qualification state, moves no seat
and changes no declaration: the fixed qualification (release_qualification) and the moves stay where they are, and
nothing here calls their driver or their state writers. A program plugs in through an adapter
(harness.release_sources.rehearsal), which shares the fixed cases' own predicates, so every case gets a verdict of
its own: passed, failed with its reason, or not reached, with the prerequisite that was missing.

Each run binds, by identity, the two bundles it compares (version, the verified tree's manifest digest, and the
archive digest where a signature receipt holds one) and the clean code it runs from (commit and tree). Each bundle is
verified whole again just before every launch, and a changed byte holds the run. It runs only in private disposable
ships: an account-free start at the fleet's measured geometry, and, live and only on request, one plain turn and one
tool turn per version on the ship's own leased subscription path (daily_live.invoke), unchanged. It never fetches.

What it keeps is structure only (classes, labels, booleans, bounded counts and lengths), in a private folder of the
ship's runtime, bounded. Cleanup runs on every path, and the run proves after it that no process it started is left,
that none of its listeners is left and that its disposable folders are gone; a sweep at the next start removes any
disposable a cut left. The ship file, the release claims and the fleet's declarations are digested before and after,
and a difference fails the run. The report is written on every path, and posted where the caller names a recipient.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess

from .ship import ProgramPin, ProgramPinError, ShipError

EVIDENCE = 'release-rehearsals'  # under the origin's runtime: never tracked by git, never a worktree
ROOT_PREFIX = 'qd-rehearsal-'  # the disposable root, under the system's temporary folder: never ~/dev or ~/data
STARTUP_PREFIX = 'startup-'  # an account-free disposable the rehearsal made itself
LIVE_PREFIX = 'qd-daily-live-'  # a disposable ship daily_live.invoke made inside the rehearsal's root
FILE_BYTES = 256 * 1024
RUN_BYTES = 4 * 1024 * 1024
VERDICTS = ('passed', 'failed', 'not-reached')
LABELS = ('shared', 'differs', 'unknown')
PAID_TURNS = 4  # a plain turn and a tool turn on each of the two versions
SWEEP_UNIT = 'harness-sweep'  # the old system's release sweep: a real sign-in holds while it runs or is near
SWEEP_MARGIN = timedelta(minutes=5)
LABEL = re.compile(r'[a-z0-9][a-z0-9.+-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')


class Refused(ShipError):
    """The rehearsal cannot establish what it needs, and nothing of it starts or continues."""


def adapter(program: str):
    """The program's rehearsal adapter (harness.release_sources.rehearsal), or a refusal."""
    from .harness.release_sources import rehearsal
    found = rehearsal(program)
    if found is None:
        raise Refused(f'no rehearsal adapter for {program!r}')
    return found


# -- identity: the bundles and the code ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Bundle:
    program: str
    version: str
    target: str
    digest: str  # the verified tree's manifest digest (program_bundle.bundle_digest)
    archive_sha256: str | None  # from the signature receipt that staged it, where one holds it
    source: str  # 'signature-verified' or 'retained-pin'
    pin: ProgramPin

    def identity(self) -> dict:
        return dict(program=self.program, version=self.version, target=self.target, manifest_digest=self.digest,
                    archive_sha256=self.archive_sha256, source=self.source,
                    path=str(self.pin.path.relative_to(self.pin.bundle.parent.parent.parent)))


def bind_bundle(ship, program: str, digest: str, rehearsal=None) -> Bundle:
    """The one staged bundle of PROGRAM whose tree has DIGEST, verified whole now. Nothing is fetched or staged."""
    rehearsal = rehearsal or adapter(program)
    if not SHA256.fullmatch(digest or ''):
        raise Refused('a bundle is named by its full manifest digest')
    programs = ship.runtime / 'programs'
    found = [name for name in sorted(os.listdir(programs))
             if (match := rehearsal.RELEASE_DIRECTORY.fullmatch(name)) and match[3] == digest]
    if len(found) != 1:
        raise Refused(f'{program}: no single staged bundle has the digest {digest[:12]}')
    match = rehearsal.RELEASE_DIRECTORY.fullmatch(found[0])
    folder = programs / found[0]
    pin = ProgramPin(program, folder / rehearsal.ENTRY, digest, folder)
    try:
        pin.check_entry()
        pin.verified()
    except (ProgramPinError, OSError) as error:
        raise Refused(f'{program} {match[1]}: the bundle does not verify ({type(error).__name__})') from None
    archive = rehearsal.receipts(ship).get(digest)
    return Bundle(program, match[1], match[2], digest, archive, 'signature-verified' if archive else 'retained-pin', pin)


def recheck(bundle: Bundle) -> None:
    """Just before a launch: the tree is the bound one, byte for byte, or the run holds."""
    try:
        bundle.pin.verified()
    except (ProgramPinError, OSError):
        raise Refused(f'{bundle.program} {bundle.version}: the bundle changed before its launch; the run holds') from None


@dataclass(frozen=True)
class Code:
    kind: str  # 'worktree' or 'installed'
    commit: str
    tree: str | None
    where: str


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True, check=True,
                          timeout=60).stdout


def bind_code(package: Path | None = None, *, git=_git) -> Code:
    """The code this process runs, by identity: a clean git worktree at its exact commit, or an installed copy by
    the commit its copy record proves. Anything else, or a worktree with any change, refuses."""
    package = (package or Path(__file__).parent).resolve()
    try:
        top = Path(git(package, 'rev-parse', '--show-toplevel').strip())
    except (OSError, subprocess.SubprocessError):
        top = None
    if top is not None:
        if git(top, 'status', '--porcelain', '--untracked-files=all', '--ignored=no').strip():
            raise Refused('the chosen code has changes: commit them or choose a clean tip')
        commit = git(top, 'rev-parse', 'HEAD').strip()
        tree = git(top, 'rev-parse', 'HEAD^{tree}').strip()
        return Code('worktree', commit, tree, str(top))
    from . import copy_state
    for parent in package.parents:
        if (parent / 'pyvenv.cfg').is_file() and parent.name == 'venv':
            fact = copy_state.current(copy_state.read(parent.parent))
            if fact and isinstance(fact.get('commit'), str):
                return Code('installed', fact['commit'], None, str(parent))
    raise Refused('the code this rehearsal runs from has no identity: run it from a clean worktree')


# -- the ship's own state, unchanged -------------------------------------------------------------------------------

def _digest_files(paths) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=str):
        digest.update(os.fsencode(str(path)) + b'\0')
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except FileNotFoundError:
            digest.update(b'absent')
    return digest.hexdigest()


def fence(origin) -> dict:
    """Digests of the ship file, the release claims and the fleet's declarations: equal after a run, or it failed."""
    claims = origin.runtime / 'program-releases'
    claimed = [path for path in claims.rglob('*') if path.is_file() and not path.is_symlink()] if claims.is_dir() else []
    ships = origin.folder.parent
    fleet = sorted(ships.glob('*/ship.toml')) if ships.name == 'ships' else [origin.file]
    return dict(ship=_digest_files([origin.file]), claims=_digest_files(claimed), fleet=_digest_files(fleet))


def refuse_origin(origin, copied) -> None:
    """The disposable is never the real ship, its folder or its declaration."""
    real, made = origin.folder.resolve(), copied.folder.resolve()
    if made == real or made.is_relative_to(real) or real.is_relative_to(made) or copied.file.resolve() == origin.file.resolve():
        raise Refused('the rehearsal refuses the real ship as its target')


def _systemctl(unit: str, prop: str) -> str:
    return subprocess.run(['systemctl', '--user', 'show', '--timestamp=unix', unit, '-p', prop, '--value'],
                          capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def sweep_hold(now: datetime | None = None, *, show=_systemctl) -> str | None:
    """Why a real sign-in holds for the old system's release sweep, or None: it runs, or it is due within five
    minutes. A reading that fails, or that this cannot read, holds too."""
    now = now or datetime.now(UTC)
    try:
        active = show(f'{SWEEP_UNIT}.service', 'ActiveState')
        due = show(f'{SWEEP_UNIT}.timer', 'NextElapseUSecRealtime')
    except (OSError, subprocess.SubprocessError):
        return 'old-sweep-unreadable'
    if active not in ('inactive', 'failed'):
        return 'old-sweep-running' if active in ('active', 'activating', 'reloading', 'deactivating') \
            else 'old-sweep-unreadable'
    if due in ('', 'n/a'):
        return None  # the timer is stopped: nothing is due
    if not re.fullmatch(r'@[0-9]{1,12}', due):
        return 'old-sweep-unreadable'
    return 'old-sweep-due' if datetime.fromtimestamp(int(due[1:]), UTC) - now <= SWEEP_MARGIN else None


# -- evidence: structure only, private, bounded ----------------------------------------------------------------------

class Evidence:
    """One run's private folder under the origin's runtime: directories 0700, files 0600, each file and the whole
    run bounded. Only structure is written here; a caller passes classes, labels, booleans, counts and lengths."""

    def __init__(self, runtime: Path, program: str, run: str):
        if not LABEL.fullmatch(program) or not LABEL.fullmatch(run):
            raise Refused('invalid rehearsal label')
        self.folder = runtime / EVIDENCE / program / run
        for part in (runtime / EVIDENCE, runtime / EVIDENCE / program):
            part.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private_directory(part)
        self.folder.mkdir(mode=0o700)
        self.written = 0

    def write(self, name: str, value) -> Path:
        if not LABEL.fullmatch(name.removesuffix('.json').removesuffix('.txt')):
            raise Refused('invalid evidence name')
        raw = (value if isinstance(value, str) else json.dumps(value, sort_keys=True, indent=1, default=str)).encode()
        if len(raw) > FILE_BYTES or self.written + len(raw) > RUN_BYTES:
            raise Refused('rehearsal evidence exceeded its bound')
        path = self.folder / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
        self.written += len(raw)
        return path


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refused(f'{path} is not a private folder of this user')
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)


# -- the disposable root, its sweep and the proof that nothing is left -----------------------------------------------

def disposable_root(base: Path | None = None) -> Path:
    """The rehearsal's own folder under the system's temporary folder, private: never ~/dev, ~/data or a scratch
    disk. Everything in it is the rehearsal's."""
    root = (base or Path('/tmp')) / f'{ROOT_PREFIX}{os.getuid()}'
    home = Path.home().resolve()
    for forbidden in (home / 'dev', home / 'data', Path('/mnt/scratch')):
        if root.resolve().is_relative_to(forbidden.resolve()) if root.exists() else root.is_relative_to(forbidden):
            raise Refused('the disposable root may not lie under ~/dev, ~/data or the scratch disk')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private_directory(root)
    return root


@contextmanager
def owned_root(root: Path):
    """One rehearsal at a time owns the root; a second is refused, never queued."""
    fd = os.open(root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('another rehearsal owns its disposable root') from None
        yield root
    finally:
        os.close(fd)


def _tree_bytes(path: Path) -> tuple[int, int]:
    files = size = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
                files += 1
            except OSError:
                pass
    return files, size


def remove_disposable(path: Path) -> dict:
    """Remove one disposable of the root whole: a live ship through scratch_teardown, which carries every renewal of
    its pool copy home first; an account-free one as it is. Records what went, in counts."""
    files, size = _tree_bytes(path)
    if path.name.startswith(LIVE_PREFIX):
        from . import scratch_teardown
        _, retained = scratch_teardown.remove(path)
    else:
        try:
            shutil.rmtree(path)
            retained = None
        except OSError as error:
            retained = f'not removed whole ({type(error).__name__})'
    return dict(name=path.name, files=files, bytes=size, removed=not os.path.lexists(path), retained=retained)


def sweep(root: Path) -> list[dict]:
    """At a start: every disposable a cut left in the root, removed. The root holds nothing else of anyone's."""
    found = []
    for name in sorted(os.listdir(root)):
        if name.startswith((STARTUP_PREFIX, LIVE_PREFIX)):
            found.append(remove_disposable(root / name))
    return found


def _start_time(pid: int) -> str | None:
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def descendants(root_pid: int) -> dict[int, str]:
    """Every live process under ROOT_PID, with its start time, so a reused pid is never taken for one of them."""
    children: dict[int, list[int]] = {}
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            try:
                parent = int(Path(f'/proc/{entry}/stat').read_text().rsplit(')', 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            children.setdefault(parent, []).append(int(entry))
    found, queue = {}, [root_pid]
    while queue:
        pid = queue.pop()
        if (started := _start_time(pid)) is not None:
            found[pid] = started
            queue += children.get(pid, [])
    return found


def _listening_inodes() -> set[str]:
    inodes = set()
    for table, state in (('tcp', '0A'), ('tcp6', '0A'), ('udp', '07'), ('udp6', '07')):
        try:
            rows = Path(f'/proc/net/{table}').read_text().splitlines()[1:]
        except OSError:
            continue
        inodes |= {row.split()[9] for row in rows if len(row.split()) > 9 and row.split()[3] == state}
    try:
        for row in Path('/proc/net/unix').read_text().splitlines()[1:]:
            parts = row.split()
            if len(parts) > 6 and parts[5] == '01' and parts[3] == '00010000':  # listening
                inodes.add(parts[6])
    except OSError:
        pass
    return inodes


def listeners(pids: dict[int, str]) -> int:
    """How many listening sockets the processes PIDS still hold."""
    listening, held = _listening_inodes(), 0
    for pid, started in pids.items():
        if _start_time(pid) != started:
            continue
        try:
            links = [os.readlink(f'/proc/{pid}/fd/{fd}') for fd in os.listdir(f'/proc/{pid}/fd')]
        except OSError:
            continue
        held += sum(1 for link in links if link.startswith('socket:[') and link[8:-1] in listening)
    return held


def ran(pids: dict[int, str], pattern) -> list[str]:
    """The manifest digests the live processes PIDS actually run, read from each one's executable path: the bundle
    folder it lies in, named by PATTERN (whose third group is the digest). Never assumed from what was asked."""
    found = set()
    for pid, started in pids.items():
        if _start_time(pid) != started:
            continue
        try:
            executable = Path(os.readlink(f'/proc/{pid}/exe'))
        except OSError:
            continue
        for part in executable.parts:
            if (match := pattern.fullmatch(part)) is not None:
                found.add(match[3])
    return sorted(found)


def left(pids: dict[int, str], folders, sockets=()) -> dict:
    """What a run left: its processes still alive (same pid and start), their listeners, its folders and its tmux
    sockets. All zero is the proof."""
    alive = {pid: started for pid, started in pids.items() if _start_time(pid) == started}
    return dict(processes=len(alive), listeners=listeners(alive),
                folders=sum(1 for folder in folders if os.path.lexists(folder)),
                sockets=sum(1 for socket in sockets if socket and os.path.lexists(socket)))


# -- the run ---------------------------------------------------------------------------------------------------------

@dataclass
class Result:
    run: str
    program: str
    live: bool
    code: dict | None = None
    versions: dict = field(default_factory=dict)  # 'candidate' / 'baseline' -> identity, startup, cases, captures
    observations: dict = field(default_factory=dict)
    paid_turns: int = 0
    cleanup: dict = field(default_factory=dict)
    swept: list = field(default_factory=list)
    fence: dict = field(default_factory=dict)
    pool: dict = field(default_factory=dict)
    held: str | None = None
    evidence: str | None = None
    delivered: bool | None = None  # the report reached its recipients: True, False, or None where none was named


def compare(observed: dict, names) -> dict:
    """Each observation labelled 'shared' or 'differs' by its evidence on both versions; 'unknown' where either
    version gave no reading. Nothing is expected of any observation."""
    found = {}
    for name in names:
        a, b = (observed.get(side, {}).get(name) for side in ('candidate', 'baseline'))
        label = 'unknown' if a is None or b is None else 'shared' if a == b else 'differs'
        found[name] = dict(label=label, candidate=a, baseline=b)
    return found


def rehearse(origin, program: str, candidate: str, baseline: str, *, live: bool = False, root: Path | None = None,
             invoke=None, now=None, code: Code | None = None, rehearsal=None, deliver=None) -> Result:
    """Rehearse CANDIDATE beside BASELINE (both manifest digests). Account-free startup always; live turns only
    with LIVE, once per candidate digest, never retried by itself. Returns the result; the report is written and
    delivered on every path."""
    rehearsal = rehearsal or adapter(program)
    run = datetime.now(UTC).strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(2)
    result = Result(run, program, live)
    evidence = Evidence(origin.runtime, program, run)
    result.evidence = str(evidence.folder)
    before = fence(origin)
    root = disposable_root(root)
    try:
        with owned_root(root):
            result.swept = sweep(root)
            result.code = asdict(code or bind_code())
            bundles = {'candidate': bind_bundle(origin, program, candidate, rehearsal),
                       'baseline': bind_bundle(origin, program, baseline, rehearsal)}
            if bundles['candidate'].digest == bundles['baseline'].digest:
                raise Refused('a rehearsal compares two different bundles')
            for side, bundle in bundles.items():
                result.versions[side] = dict(identity=bundle.identity())
            if live:
                _admit_live(origin, rehearsal, bundles['candidate'], result, now)
            samples = rehearsal.geometry(origin)
            evidence.write('geometry.json', [dict(vars(sample)) for sample in samples])
            settings = getattr(rehearsal, 'SETTINGS', (None,))
            for side, bundle in bundles.items():
                result.versions[side]['startup'] = [
                    _startup(rehearsal, bundle, sample, root, result, setting)
                    for setting in settings for sample in samples]
            if live:
                for side, bundle in bundles.items():
                    result.versions[side]['live'] = _live(origin, rehearsal, bundle, root, result, invoke)
            observed = {side: rehearsal.observations(version) for side, version in result.versions.items()}
            result.observations = compare(observed, (*rehearsal.OBSERVATIONS,
                                                     *getattr(rehearsal, 'SETTING_OBSERVATIONS', ())))
            for name, note in getattr(rehearsal, 'SETTING_NOTES', {}).items():
                if f'setting:{name}' in result.observations:
                    result.observations[f'setting:{name}']['prerequisite'] = note
            for setting in settings:
                if setting is not None and setting.prerequisite and f'setting:{setting.name}' in result.observations:
                    result.observations[f'setting:{setting.name}']['prerequisite'] = setting.prerequisite
    except Refused as error:
        result.held = str(error)
    except Exception as error:  # the report names it; the cleanup below and the report still run
        result.held = f'rehearsal did not finish ({type(error).__name__})'
    except BaseException:
        result.held = 'rehearsal interrupted'
        raise
    finally:
        try:
            result.cleanup['after'] = sweep(root)
        except Exception as error:
            result.cleanup['after'] = [dict(error=type(error).__name__)]
        result.cleanup['left'] = _left_total(result)
        after = fence(origin)
        result.fence = dict(unchanged=after == before, **{key: before[key] == after[key] for key in before})
        if not result.fence['unchanged'] and result.held is None:
            result.held = 'the ship file, the claims or the fleet changed during the rehearsal'
        if live:
            result.pool['after'] = _pool_reading(origin, rehearsal)
            if result.pool['after'] not in ('valid', 'renewable', 'not-read'):
                rehearsal.alarm_signed_out(origin, result.pool['after'])
        _report(evidence, result, deliver)
    return result


def _admit_live(origin, rehearsal, candidate: Bundle, result: Result, now) -> None:
    """The live part's gates: the old sweep quiet, the pool signed in, and then the candidate digest's one attempt,
    spent before any turn: a cut after it loses the attempt, never repeats it."""
    if (hold := sweep_hold(now)) is not None:
        raise Refused(f'live turns hold: {hold}')
    attempts = origin.runtime / EVIDENCE / result.program / 'attempts'
    if (attempts / f'{candidate.digest}.json').exists():
        raise Refused('this candidate digest has had its one live attempt; it is never retried by itself')
    result.pool['before'] = _pool_reading(origin, rehearsal)
    if result.pool['before'] not in ('valid', 'renewable'):
        raise Refused(f'live turns hold: the pool reads {result.pool["before"]}')
    for folder in (origin.runtime / EVIDENCE, origin.runtime / EVIDENCE / result.program, attempts):
        folder.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(attempts / f'{candidate.digest}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise Refused('this candidate digest has had its one live attempt; it is never retried by itself') from None
    with os.fdopen(fd, 'w') as stream:
        json.dump(dict(run=result.run, at=datetime.now(UTC).isoformat(timespec='seconds')), stream)


def _pool_reading(origin, rehearsal) -> str:
    try:
        return rehearsal.pool_sign_in(origin)
    except Exception:
        return 'unreadable'


def _startup(rehearsal, bundle: Bundle, sample, root: Path, result: Result, setting=None) -> dict:
    reading = dict(sample=dict(vars(sample)))
    if setting is not None:
        reading['setting'] = setting.name
        if setting.prerequisite:  # never launched: what it needs is named instead
            return dict(reading, verdict='not-reached', reason=setting.prerequisite)
    place = root / f'{STARTUP_PREFIX}{result.run}-{secrets.token_hex(3)}'
    place.mkdir(mode=0o700)
    tracked: dict[int, str] = {}
    sockets: list[str] = []
    try:
        recheck(bundle)
        reading.update(rehearsal.startup(bundle, sample, place, tracked=tracked, sockets=sockets,
                                         **({'setting': setting} if setting is not None else {})))
    except Refused as error:
        reading.update(verdict='not-reached', reason=str(error))
    except Exception as error:
        reading.update(verdict='not-reached', reason=f'startup did not finish ({type(error).__name__})')
    finally:
        removed = remove_disposable(place) if os.path.lexists(place) else dict(removed=True)
        reading['left'] = left(tracked, [place], sockets)
        reading['removed'] = removed
    reading['ran_matches'] = _ran_matches(reading, bundle)
    return reading


def _ran_matches(reading: dict, bundle: Bundle) -> bool | None:
    """Whether the process that ran was the bound bundle, by its executable's own path; None where none was read."""
    found = reading.get('ran') or []
    return None if not found else found == [bundle.digest]


def _live(origin, rehearsal, bundle: Bundle, root: Path, result: Result, invoke) -> dict:
    from . import daily_live
    invoke = invoke or daily_live.invoke
    reading: dict = {}
    tracked: dict[int, str] = {}
    sockets: list[str] = []
    try:
        recheck(bundle)
        exercise = rehearsal.exercise(origin, bundle, reading, tracked=tracked, sockets=sockets,
                                      guard=lambda copied: refuse_origin(origin, copied))
        declared = origin.program_pins.get(bundle.program)
        if declared is not None and declared.sha256 == bundle.digest:
            run = invoke(origin, bundle.program, root, exercise=exercise, artifact=declared)  # the release in use
        else:
            run = invoke(origin, bundle.program, root, exercise=exercise, artifact=bundle.pin, discovered=True)
        reading['teardown'] = dict(exit=run.exit_code, retained=run.retained is not None, not_tested=run.not_tested)
    except Refused as error:
        reading.setdefault('held', str(error))
    except Exception as error:
        reading.setdefault('held', f'live part did not finish ({type(error).__name__})')
    finally:
        reading['ran_matches'] = _ran_matches(reading, bundle)
        result.paid_turns += int(reading.get('paid_turns', 0))
        reading['left'] = left(tracked, [path for path in root.iterdir() if path.name.startswith(LIVE_PREFIX)], sockets)
    return reading


def _left_total(result: Result) -> dict:
    """What every disposable of the run left after its own cleanup, summed, and what the final sweep found."""
    total = dict(processes=0, listeners=0, folders=0, sockets=0)
    for version in result.versions.values():
        for reading in [*version.get('startup', []), version.get('live') or {}]:
            for key, value in (reading.get('left') or {}).items():
                total[key] += value
    total['swept_after'] = sum(1 for entry in result.cleanup.get('after', []) if entry.get('name'))
    return total


def _report(evidence: Evidence, result: Result, deliver) -> None:
    """Written on every path, then delivered where a recipient is named; neither may undo the other."""
    text = report_text(result)
    try:
        evidence.write('result.json', asdict(result))
    except Exception:
        pass
    try:
        evidence.write('report.txt', text)
    except Exception:
        pass
    if deliver is not None:
        try:
            deliver(text)
            result.delivered = True
        except Exception:
            result.delivered = False
        try:
            evidence.write('delivery.json', dict(delivered=result.delivered))
        except Exception:
            pass


def report_text(result: Result) -> str:
    lines = [f'Release rehearsal {result.run} of {result.program}: '
             + ('held: ' + result.held if result.held else 'finished') + ('' if result.live else ' (account-free only)')]
    if result.code:
        lines.append(f"Code: {result.code['kind']} {result.code['commit'][:12]}"
                     + (f" tree {result.code['tree'][:12]}" if result.code.get('tree') else ''))
    for side, version in result.versions.items():
        identity = version.get('identity', {})
        lines.append(f"{side}: {identity.get('version')} manifest {identity.get('manifest_digest')} "
                     f"({identity.get('source')}" + (f", archive {identity['archive_sha256']}" if identity.get('archive_sha256')
                                                     else '') + ")")
        starts = version.get('startup', [])
        launched = [s for s in starts if 'left' in s]
        never = sorted({s.get('setting') for s in starts if 'left' not in s and s.get('setting')})
        lines.append(f"  startup: {sum(s.get('verdict') == 'passed' for s in launched)} of {len(launched)} launched starts "
                     "read" + (f"; never launched, unobservable: {', '.join(never)}" if never else ''))
        checked = [reading.get('ran_matches') for reading in [*starts, version.get('live') or {}] if reading]
        lines.append('  ran: ' + ('a different bundle' if False in checked else 'the bound bundle' if True in checked
                                  else 'not read from the process'))
        cases = version.get('live', {}).get('cases', {})
        for verdict in VERDICTS:
            names = [name for name, case in cases.items() if case.get('verdict') == verdict]
            if names:
                lines.append(f"  {verdict}: {', '.join(names)}")
    for name, observation in result.observations.items():
        lines.append(f"{name}: {observation['label']}"
                     + (f" (not reached: {observation['prerequisite']})" if observation.get('prerequisite')
                        and observation['label'] == 'unknown' else
                        f" ({observation['prerequisite']})" if observation.get('prerequisite') else ''))
    lines.append(f'Paid turns: {result.paid_turns} of at most {PAID_TURNS}')
    left_total = result.cleanup.get('left') or {}
    lines.append('Left after cleanup: ' + ', '.join(f'{key} {value}' for key, value in left_total.items()))
    lines.append('Ship file, claims and fleet: ' + ('unchanged' if result.fence.get('unchanged') else 'CHANGED'))
    if result.pool:
        lines.append(f"Pool sign-in: before {result.pool.get('before', 'not read')}, after {result.pool.get('after')}")
    lines.append(f'Evidence: {result.evidence}')
    return '\n'.join(lines) + '\n'
