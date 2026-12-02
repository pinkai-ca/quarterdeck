"""Ship-owned code at one real live path, with one backup and durable recovery.

Reads select only recorded usable code. Sync/back/up own every mutation under the
install lock; a backup is never executed until restored to the canonical live path.
"""

from __future__ import annotations

import ast
import base64
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
import csv
import ctypes
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from uuid import uuid4
from datetime import datetime, timezone
from pathlib import Path

from . import trusted_files
from . import copy_state, durable, journal_generation, lock_holders, resources, route_cutover, servicectl
from .ship import Ship, ShipError, fence
from .tmux import Tmux, TmuxError

RECORD = copy_state.RECORD
# Targets declare their own support. Never insert this into a historical target.
COPY_SAFETY = "real-directory-v1"
# Public failure categories are fixed; exception/provider text is never a cause.
FAILURE_CAUSES = frozenset({
    'source archive unavailable', 'resource declaration invalid',
    'service could not be stopped', 'brief snapshot failed',
    'previous copy could not be saved', 'copy swap failed',
    'environment could not be made', 'package build failed',
    'resource synchronization failed', 'proof command failed',
    'copy activation failed', 'copy cleanup failed',
})
PHASE_CAUSES = {
    'stopping': 'service could not be stopped', 'snapshotting': 'brief snapshot failed',
    'backing_up': 'previous copy could not be saved', 'backup_ready': 'previous copy could not be saved',
    'swapping': 'copy swap failed', 'resources': 'resource synchronization failed',
    'proving': 'proof command failed', 'target_ready': 'copy activation failed',
    'activated': 'copy cleanup failed', 'cleanup': 'copy cleanup failed',
}
FAILURE_STEPS = frozenset(PHASE_CAUSES) | {'preparing', 'installing', 'origin', '--version', 'laws', '--help'}
LOADED_COPY = copy_state.loaded_identity(__file__, sys.prefix)
STARTING_ROUTE_ENROLLMENT = None
# The live copy, its previous copy, the older journal's swap, and the forward
# staging role that receives the displaced live contents at publication.
ROLES = ('venv', 'venv.prev', 'venv.swap', 'venv.backup')
BACKUP = 'venv.backup'
RENAME_EXCHANGE = 2


def launch_stamp(path: Path) -> str | None:
    """Bind the complete saved launch without copying its command/brief into requests."""
    if not path.exists():
        return None
    data = json.dumps(json.loads(path.read_text()), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def brief_snapshot(ship: Ship) -> dict:
    """Capture the existing offered brief and complete launch before installation/rendering."""
    before, launches = {}, {}
    for name in ship.seats:
        brief = ship.runtime / 'brief' / f'{name}.md'
        launch = trusted_files.path(ship.runtime, name, trusted_files.LAUNCH)
        before[name] = hashlib.sha256(brief.read_bytes()).hexdigest() if brief.exists() else None
        launches[name] = launch_stamp(launch)
    return dict(before=before, launches=launches)


def queue_rebrief(ship: Ship, commit: str, previous: dict | None, snapshot: dict) -> tuple[Path, dict]:
    """Reuse incomplete work on the current commit; another sync is a new event."""
    folder = ship.runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'upgrade-rebrief-{commit}.json'
    if previous and previous['commit'] == commit and path.exists():
        data = json.loads(path.read_text())
    else:
        data = dict(kind='rebrief', commit=commit, token=uuid4().hex,
                    at=datetime.now(timezone.utc).isoformat(), **snapshot)
    path.with_suffix('.done').unlink(missing_ok=True)  # an old unknown-kind answer is not completion
    write_rebrief(path, data)
    return path, data


def write_rebrief(path: Path, data: dict) -> None:
    """Persist the rebrief request before rendering; reuse the existing request file."""
    durable.replace_file(path, json.dumps(data) + '\n')


def rebrief_result(path: Path, data: dict, timeout: float = servicectl.ANSWER_SECONDS) -> str:
    deadline = time.monotonic() + timeout
    answer = path.with_suffix('.done')
    while time.monotonic() < deadline:
        if answer.exists():
            try:
                result = json.loads(answer.read_text())
                if result.get('token') == data['token'] and result.get('status') == 'complete':
                    return result['proof']
            except (ValueError, AttributeError, KeyError):
                pass
            return 'rebrief incomplete · installed service did not confirm the request'
        time.sleep(0.1)
    return 'rebrief pending · service will retry; no delivery or read is confirmed'


def venv_qd(folder: Path) -> Path | None:
    return copy_state.select(folder).qd


def running_from(bin_dir: Path) -> bool:
    """Use the interpreter's folder, not the external Python its symlink resolves to."""
    return Path(sys.executable).parent.resolve() == bin_dir.resolve()


def handoff(folder: Path, argv: list[str], *, desk_request: dict[str, str] | None = None,
            terminal_replies: bool = False) -> None:
    selected = copy_state.select(folder)
    if desk_request is not None:
        supports = copy_state.supports_terminal_replies if terminal_replies else copy_state.supports_desk_request
        if selected.qd is None or not supports(selected.qd):
            return  # an older copy can file an ordinary order without knowing how to wait and print its reply
    if selected.warning:
        if not terminal_replies:
            print(f'qd: {selected.warning}; continuing with this qd', file=sys.stderr)
    elif selected.qd is not None and not running_from(selected.qd.parent):
        if os.environ.get(copy_state.DEFAULT_SHIP_ENV) == str(folder) and not copy_state.supports_default_annotation(
                selected.qd):
            os.environ.pop(copy_state.DEFAULT_SHIP_ENV)
            print(f'qd: acting on the default ship {folder.name} ({folder}); '
                  'its copy is older than the default-ship annotation', file=sys.stderr, flush=True)
        try:
            command = [str(selected.qd), *argv]
            if desk_request is not None:
                # Preserve the exact argv gate and hand over the original, unread stdin.
                os.execve(command[0], command, {**os.environ, **desk_request, 'QD_SHIP': str(folder)})
            else:
                os.execv(command[0], command)
        except OSError:
            if not terminal_replies:
                print('qd: installed copy could not start; continuing with this qd; '
                      'use qd sync from the checkout or qd doctor', file=sys.stderr)


def installed(runtime: Path) -> dict | None:
    """Legacy projection for existing consumers; unknown is never a successful default."""
    try:
        data = copy_state.read(runtime)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        return None
    fact = copy_state.current(data)
    if fact is None:
        return None
    return {**fact, 'previous': data.get('previous'), 'pending': data.get('pending'),
            'last_failure': data.get('last_failure')}


def source_repo(ship: Ship | None = None) -> Path:
    """Prefer the executing checkout; otherwise require one unambiguous local candidate."""
    executing = Path(__file__).resolve().parents[2]
    def framework(path):
        return ((path / '.git').exists() and (path / 'pyproject.toml').is_file()
                and (path / 'src/quarterdeck/install.py').is_file())
    if framework(executing):
        return executing
    # A project's office is at its top, while crews are under ships/.
    parent = (ship.folder.parent if ship is not None and getattr(ship, 'kind', 'crew') == 'office'
              else ship.folder.parent.parent if ship is not None else None)
    candidates = {parent.resolve()} if parent is not None and framework(parent) else set()
    if len(candidates) == 1:
        return candidates.pop()
    raise ShipError('no unambiguous local framework checkout; run qd sync from the checkout')


def git(repo: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(['git', '-C', str(repo), *args], capture_output=True)
    except OSError:
        raise ShipError('local git could not start; invoke qd sync from a framework checkout with git available') from None
    if done.returncode:
        raise ShipError(f"git {' '.join(args)} failed; invoke qd sync from a local framework checkout")
    return done.stdout


def _extract_commit(repo: Path, commit: str, folder: Path) -> None:
    _extract_archive(git(repo, 'archive', '--format=tar', commit), folder)


def _extract_archive(content: bytes, folder: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        archive.extractall(folder, filter='data')


@dataclass(frozen=True)
class SyncArchive:
    commit: str
    content: bytes
    guarded: bool


def sync_archive(repo: Path, commit: str) -> SyncArchive:
    """Read the capability from the same pinned archive the installer will unpack."""
    content = git(repo, 'archive', '--format=tar', commit)
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        try:
            marker = archive.getmember(f'src/{route_cutover.MODULE}')
        except KeyError:
            marker = None
        if marker is not None and not marker.isfile():
            raise ShipError('provider route capability in the target archive is unreadable')
    return SyncArchive(commit, content, marker is not None)


def previous_install(runtime: Path) -> dict | None:
    return installed(runtime)


def install_direction(repo: Path, commit: str, previous: dict | None) -> str:
    if previous is None:
        return 'unknown'
    if previous['commit'] == commit:
        return 'same commit'
    if previous.get('previous') == commit:
        return 'rollback'
    for older, newer, direction in ((commit, previous['commit'], 'rollback'),
                                     (previous['commit'], commit, 'forward')):
        result = subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', older, newer],
                                capture_output=True)
        if result.returncode == 0:
            return direction
        if result.returncode != 1:
            return 'unknown'
    return 'unknown'


def dirty_notice(ship: Ship, fact: dict | None = None) -> list[str]:
    try:
        repo = source_repo(ship)
        dirty = git(repo, 'status', '--porcelain', '--untracked-files=normal')
        commit = fact['commit'] if fact else git(repo, 'rev-parse', 'HEAD').decode().strip()
    except ShipError:
        return []  # an installed up/back does not require a checkout
    if not dirty:
        return []
    if ship.code == 'checkout':
        return ['uncommitted changes · this ship follows the checkout, including its working files']
    return [f'uncommitted changes · copy is commit {commit[:7]}, not the working files']


def historical_notice(fact: dict | None) -> list[str]:
    if fact and fact.get('safety') != COPY_SAFETY:
        return ['historical target · its own sync handler has old in-place management; '
                'transactional recovery and service identity confirmation are not established for that code']
    return []


def _state(runtime: Path) -> dict:
    try:
        data = copy_state.read(runtime)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        if (runtime / RECORD).exists():
            raise ShipError('installed state is unreadable; no copy operation attempted; inspect qd doctor') from None
        data = None
    if data and 'format' in data:
        if any(data.get(key) is not None and not copy_state.valid_fact(data[key])
               for key in ('current', 'previous_copy')):
            raise ShipError('installed copy facts are malformed; no directory roles guessed; inspect qd doctor')
        if data.get('pending') is not None and not isinstance(data['pending'], dict):
            raise ShipError('installed operation journal is malformed; inspect qd doctor')
        return data
    fact = copy_state.current(data)
    return dict(format=copy_state.FORMAT, current=fact, previous_copy=None,
                pending=None, last_failure=None)


def _save(runtime: Path, data: dict) -> None:
    """Keep the historical top-level projection, without inventing a historical proof."""
    fact, previous = data.get('current'), data.get('previous_copy')
    for key in ('commit', 'ref', 'at', 'proof', 'proof_command'):
        data.pop(key, None)
    if fact:
        for key in ('commit', 'ref', 'at'):
            data[key] = fact[key]
        if fact.get('proof') is not None:
            data['proof'] = fact['proof']
    data['previous'] = previous['commit'] if previous else None
    durable.replace_file(runtime / RECORD, json.dumps(data, indent=2) + '\n')


@contextmanager
def install_lock(ship: Ship, *, blocking: bool = True):
    resources.share_path(ship.runtime / 'venv/share/quarterdeck')
    resources.share_path(ship.runtime / 'upgrade')
    fence(ship)
    from . import ship_locks
    busy = 'another copy operation holds the install lock; try qd up or qd sync after it finishes'
    try:
        # Hidden from every jail, and waited for within a bound long enough for a copy to finish.
        with ship_locks.held(install_lock_path(ship.runtime), 'install', wait=INSTALL_WAIT if blocking else 0):
            _retire_legacy_install_lock(ship.runtime)
            try:
                yield
            except OSError:
                raise ShipError('copy storage/control failed; completion is not confirmed; '
                                'journal retained where written; inspect qd doctor') from None
    except ship_locks.Busy:
        raise ShipError(busy) from None


INSTALL_WAIT = 600.0  # seconds a copy operation waits for another to finish before it refuses


def install_lock_path(runtime: Path) -> Path:
    from . import ship_locks
    return ship_locks.path(runtime, 'install.lock')


LEGACY_INSTALL_LOCK = 'install.lock'  # the lock's earlier place, directly under the runtime


def _retire_legacy_install_lock(runtime: Path) -> None:
    """The lock's earlier place: held by a copy of the earlier code, it refuses; free, it is removed."""
    legacy = runtime / LEGACY_INSTALL_LOCK
    try:
        descriptor = os.open(legacy, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ShipError('a copy operation of the earlier code, or a seat that can see it, holds '
                            f'{legacy}; try again after it finishes') from None
        legacy.unlink()
    finally:
        os.close(descriptor)


def _phase(ship: Ship, data: dict, phase: str, **changes) -> None:
    data['pending'].update(phase=phase, **changes)
    _save(ship.runtime, data)


def _plain(path: Path) -> bool:
    try:
        return copy_state.root_id(path) is not None
    except ValueError:
        raise ShipError(f'{path.name} is not a real copy directory; no copy operation attempted') from None


def _remove(path: Path) -> None:
    if _plain(path):
        shutil.rmtree(path)


def _settle_rename(ship: Ship, data: dict) -> None:
    """An intent survives either side of rename; directory identity disambiguates same-SHA copies."""
    pending = data['pending']
    intent = pending.get('rename')
    if not intent:
        return
    if (intent.get('source') not in ROLES
            or intent.get('destination') not in ROLES
            or intent['source'] == intent['destination']):
        raise ShipError('copy journal rename is unknown; no rename attempted')
    source, destination = (ship.runtime / intent[k] for k in ('source', 'destination'))
    before, after = copy_state.root_id(source), copy_state.root_id(destination)
    if before == intent['identity'] and after is None:
        source.rename(destination)
    elif before is None and after == intent['identity']:
        pass
    else:
        raise ShipError('copy journal directory identity mismatch; recovery remains pending')
    pending['moves'].append(intent)
    pending['rename'] = None
    _save(ship.runtime, data)


def _rename(ship: Ship, data: dict, source: str, destination: str, *, undo: bool = False) -> None:
    identity = copy_state.root_id(ship.runtime / source)
    if identity is None or os.path.lexists(ship.runtime / destination):
        raise ShipError('copy rename source is missing or destination is occupied; recovery remains pending')
    data['pending']['rename'] = dict(source=source, destination=destination, identity=identity, undo=undo)
    _save(ship.runtime, data)  # intent BEFORE the rename
    _settle_rename(ship, data)


def _entry_id(path: Path) -> list[int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino]


def _valid_entry_id(value) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(type(number) is int for number in value)


def _exchange(first: Path, second: Path) -> None:
    """Atomically publish a prepared sibling even when both names hold nonempty directories."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is None:
        raise OSError(errno.ENOSYS, 'atomic directory exchange is unavailable')
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    at_cwd = -100
    if rename(at_cwd, os.fsencode(first), at_cwd, os.fsencode(second), RENAME_EXCHANGE):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))


def _settle_entry(live: Path, peer: Path, temporary: Path, wanted: list[int] | None,
                  displaced: list[int] | None) -> None:
    """Either inode can still be beside its live name after an interruption."""
    at_live, at_peer, at_temporary = map(_entry_id, (live, peer, temporary))
    present = sorted(identity for identity in (at_live, at_peer, at_temporary) if identity is not None)
    if (present != sorted(identity for identity in (wanted, displaced) if identity is not None)
            or at_live is None and at_peer is not None and at_temporary is not None):
        raise ShipError('copy publication entry identity mismatch; recovery remains pending')
    if at_live != wanted:
        if wanted is None:
            live.rename(temporary)
        else:
            if at_peer == wanted:
                peer.rename(temporary)
            if at_live is None:
                temporary.rename(live)
            else:
                _exchange(temporary, live)
    if os.path.lexists(temporary):
        temporary.rename(peer)


def _marker_fields(fact: dict) -> dict:
    return {'commit': fact['commit'], 'instance': fact['instance']}


def _write_marker(folder: Path, fact: dict) -> None:
    durable.replace_file(folder / copy_state.MARKER, json.dumps(_marker_fields(fact)) + '\n')


def _operation_staging(ship: Ship, pending: dict) -> Path:
    return ship.runtime / 'upgrade' / pending['token']


def _settle_legacy_marker(ship: Ship, pending: dict, *, restore: bool = False) -> None:
    marker = pending['legacy_marker']
    staging = _operation_staging(ship, pending)
    previous = ship.runtime / 'venv.prev'
    if (copy_state.root_id(staging) != marker['stage']
            or copy_state.root_id(previous) != pending['old_previous_identity']):
        raise ShipError('copy marker directory identity mismatch; recovery remains pending')
    prepared, prior = marker['prepared'], marker['prior']
    wanted, displaced = (prior, prepared) if restore else (prepared, prior)
    _settle_entry(previous / copy_state.MARKER, staging / copy_state.MARKER,
                  staging / '.marker.swap', wanted, displaced)


def _prepare_legacy_marker(ship: Ship, data: dict) -> None:
    pending = data['pending']
    staging = _operation_staging(ship, pending)
    staging.mkdir(mode=0o700, parents=True)
    fact = pending['target']
    fact['instance'] = uuid4().hex
    _write_marker(staging, fact)
    previous = ship.runtime / 'venv.prev' / copy_state.MARKER
    pending['legacy_marker'] = dict(stage=copy_state.root_id(staging),
                                    prepared=_entry_id(staging / copy_state.MARKER),
                                    prior=_entry_id(previous), publication_restored=False)
    _save(ship.runtime, data)
    _settle_legacy_marker(ship, pending)


def _settle_publication(ship: Ship, pending: dict, *, restore: bool = False) -> None:
    live = ship.runtime / 'venv'
    back = pending['kind'] == 'back'
    peer = ship.runtime / ('venv.prev' if back else BACKUP)
    peer_identity = pending['old_previous_identity'] if back else pending['backup_identity']
    if copy_state.root_id(live) != pending['old_live_identity'] or copy_state.root_id(peer) != peer_identity:
        raise ShipError('copy publication directory identity mismatch; recovery remains pending')
    entries = pending['publication']
    if not isinstance(entries, dict) or any(
            not name or name in ('.', '..') or '/' in name or '\x00' in name or name.startswith('.qd-install-')
            or not isinstance(pair, list) or len(pair) != 2
            or any(identity is not None and not _valid_entry_id(identity) for identity in pair)
            for name, pair in entries.items()):
        raise ShipError('unknown copy publication journal; recovery remains pending')
    order = list(enumerate(entries.items()))
    for index, (name, (original, incoming)) in (reversed(order) if restore else order):
        temporary = live / f'.qd-install-{pending["token"]}-{index}'
        wanted, displaced = (original, incoming) if restore else (incoming, original)
        _settle_entry(live / name, peer / name, temporary, wanted, displaced)


def _publish(ship: Ship, data: dict, peer: Path) -> None:
    live = ship.runtime / 'venv'
    pending = data['pending']
    _phase(ship, data, 'swapping')
    _check_launchers(live, peer)
    # A reader of the older journal format must refuse to recover these moves.
    if pending['old_live_identity'] is None:
        _phase(ship, data, 'swapping', mutable=True, backup_ready=None, publication=None)
        _rename(ship, data, BACKUP, 'venv')
        return
    if pending['kind'] == 'back' and 'instance' not in pending['target']:
        _prepare_legacy_marker(ship, data)
    # Keep the live root inode: running seats may already have it mounted. All
    # executable names (including their interpreter aliases) travel in one bin.
    names = sorted({path.name for root in (live, peer) for path in root.iterdir()},
                   key=lambda name: (name == 'bin', name))
    entries = {name: [_entry_id(live / name), _entry_id(peer / name)] for name in names}
    if marker := pending.get('legacy_marker'):
        if entries.get(copy_state.MARKER, [None, None])[1] != marker['prepared']:
            raise ShipError('prepared copy marker identity changed; recovery remains pending')
    if pending['kind'] == 'sync':
        pending['backup_identity'] = copy_state.root_id(peer)
    _phase(ship, data, 'swapping', mutable=True, backup_ready=None, publication=entries)
    _settle_publication(ship, pending)


def _check_launchers(live: Path, candidate: Path) -> None:
    current_bin, staged_bin = live / 'bin', candidate / 'bin'
    # The canonical commands and any versioned aliases supplied by this environment.
    names = {'qd', 'python'}
    names.update(path.name for pattern in ('python3*', 'pip*') for path in staged_bin.glob(pattern))
    names.update(name for name in ('qd-fakeharness', 'python3', 'pip', 'pip3')
                 if any(os.path.lexists(folder / name) for folder in (current_bin, staged_bin)))
    if not all((staged_bin / name).is_file() and os.access(staged_bin / name, os.X_OK) for name in names):
        raise ShipError('staged copy executable is missing or not executable; live copy left in place')


def _failure(data: dict, phase: str, *, cause: str | None = None) -> None:
    # Fixed vocabulary only: no native output, environment, raw exception or state-file text.
    pending = data.get('pending')
    if pending and pending.get('failure'):
        data['last_failure'] = pending['failure']
        return
    command = pending.get('target', {}).get('proof_command') if pending else None
    proof_step = phase == 'proving' and command in ('origin', '--version', 'laws', '--help')
    reason = cause if cause in FAILURE_CAUSES else 'copy operation did not complete'
    data['last_failure'] = dict(phase=phase, reason=reason,
                                at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    step = command if proof_step else phase if phase != 'proving' and phase in FAILURE_STEPS else None
    if step is not None:
        data['last_failure']['step'] = step
    if pending:
        pending['failure'] = dict(data['last_failure'])


def _cleanup(ship: Ship, data: dict) -> None:
    pending = data['pending']
    _phase(ship, data, 'cleanup')
    _settle_rename(ship, data)
    if pending.get('activated') and pending.get('backup') == BACKUP and os.path.lexists(ship.runtime / BACKUP):
        # Only now does the copy before the old one give way: until activation it stays for --back.
        if copy_state.root_id(ship.runtime / BACKUP) != pending['backup_identity']:
            raise ShipError('copy backup is missing or changed; cleanup remains pending')
        if pending.get('journal_keep_previous'):
            # The earlier copy cannot read the journal floor: the compatible copy before it stays for --back.
            if copy_state.root_id(ship.runtime / 'venv.prev') != pending['old_previous_identity']:
                raise ShipError('retained previous copy changed; cleanup remains pending')
            _remove(ship.runtime / BACKUP)
        else:
            _remove(ship.runtime / 'venv.prev')
            _rename(ship, data, BACKUP, 'venv.prev')
    staging = _operation_staging(ship, pending)
    if (marker := pending.get('legacy_marker')) and os.path.lexists(staging):
        if copy_state.root_id(staging) != marker['stage']:
            raise ShipError('copy marker staging identity changed; cleanup remains pending')
    _remove(staging)
    if (ship.runtime / 'upgrade').is_dir() and not any((ship.runtime / 'upgrade').iterdir()):
        (ship.runtime / 'upgrade').rmdir()
    if os.path.lexists(ship.runtime / 'venv.swap'):
        raise ShipError('copy swap still exists; cleanup remains pending')
    if os.path.lexists(ship.runtime / BACKUP):
        raise ShipError('copy backup still exists; cleanup remains pending')
    data['pending'] = None
    try:
        _save(ship.runtime, data)
    except BaseException:
        data['pending'] = pending
        raise


def _restart_old(ship: Ship, data: dict, *, bootstrap: bool) -> list[str]:
    from . import stop_barrier
    stop_barrier.require_clear(ship.runtime)
    pending = data['pending']
    if not pending['was_running']:
        return []
    if pending['old_live_identity'] is None:
        state = 'running' if servicectl.alive(ship.runtime) else 'stopped'
        return [f'no earlier installed copy to restart; service remains {state}']
    if bootstrap:
        return ['earlier copy restored; this service bootstrap will continue on it']
    fact = data.get('current')
    if copy_state.usable(ship.runtime / 'venv', fact):
        raise ShipError('earlier live copy restored but is unproven; service not restarted; inspect qd doctor')
    return [*historical_notice(fact), servicectl.start(ship, qd=ship.runtime / 'venv/bin/qd',
                            expected=fact if fact.get('safety') == COPY_SAFETY else None,
                            startup_token=pending['token'])]


def _hold_looks(ship: Ship, looks: ExitStack) -> None:
    """Hold every release look's lock until LOOKS closes (release_quiet): a running look is waited for within its
    bound, and none begins meanwhile. A hold this thread already has takes nothing. Raises release_quiet.Looking,
    holding nothing, at the bound."""
    from . import release_quiet
    looks.enter_context(release_quiet.held(ship.runtime, getattr(ship, 'release_sources', ()) or (),
                                           qualification=bool(getattr(ship, 'release_qualification', None))))


def _recover(ship: Ship, data: dict, *, bootstrap: bool = False, looks: ExitStack | None = None) -> list[str]:
    """Undo unfinished mutation, or finish cleanup after durable activation. Caller holds install lock.

    A recovery that may stop a running service, by undoing a mutable copy or by settling forward, first holds the
    release looks (_hold_looks, until LOOKS closes, or until it returns), before it writes anything: at the bound it
    raises with the pending journal kept as it was."""
    pending = data.get('pending')
    if pending is None:
        return []
    if (not isinstance(pending, dict) or pending.get('kind') not in ('sync', 'back')
            or not isinstance(pending.get('token'), str)
            or not re.fullmatch(r'[0-9a-f]{32}', pending['token'])
            or not isinstance(pending.get('moves'), list)
            or pending.get('backup') not in (None, BACKUP)
            or any(type(pending.get(key)) is not bool for key in
                   ('was_running', 'mutable', 'backup_started', 'activated', 'restored'))
            or (pending.get('backup_ready') is not None if 'publication' in pending
                else type(pending.get('backup_ready')) is not bool)):
        raise ShipError('unknown copy journal; recovery cannot infer directory roles; inspect qd doctor')
    marker = pending.get('legacy_marker')
    if 'legacy_marker' in pending and (
            pending['kind'] != 'back' or not copy_state.valid_fact(pending.get('old_previous'))
            or 'instance' in pending['old_previous'] or not isinstance(marker, dict)
            or type(marker.get('publication_restored')) is not bool
            or not _valid_entry_id(marker.get('stage')) or not _valid_entry_id(marker.get('prepared'))
            or 'prior' not in marker or marker['prior'] is not None and not _valid_entry_id(marker['prior'])):
        raise ShipError('unknown copy marker journal; recovery remains pending')
    if pending.get('activated'):
        _cleanup(ship, data)
        return ['completed the activated copy cleanup']
    if looks is None:
        with ExitStack() as own:
            return _recover(ship, data, bootstrap=bootstrap, looks=own)
    if servicectl.alive(ship.runtime):  # its looks run in the service a recovery may stop: wait, writing nothing yet
        _hold_looks(ship, looks)
    _journal_fallback(ship, data)
    phase = pending.get('phase', 'unknown')
    _failure(data, phase)
    _phase(ship, data, 'recovering', recovering=True,
           owner_pid=os.getpid(), owner_start=servicectl.process_start(os.getpid()))
    mutable = pending.get('mutable', False)
    if pending.get('restored') and copy_state.root_id(ship.runtime / 'venv') != pending.get('restored_identity'):
        raise ShipError('restored directory identity changed; recovery remains pending')
    if mutable and not pending.get('restored') and servicectl.alive(ship.runtime):
        servicectl.stop(ship.runtime)
    _settle_rename(ship, data)
    if 'publication' in pending:
        if not pending['restored']:
            if pending['old_live_identity'] is None:
                _remove(ship.runtime / 'venv')  # a failed first install has no earlier live paths
            elif marker is None or not marker['publication_restored']:
                _settle_publication(ship, pending, restore=True)
                if marker is not None:
                    # Once the marker is undone, the publication's recorded inode pair no longer applies.
                    marker['publication_restored'] = True
                    _save(ship.runtime, data)
        data['current'] = pending['old_current']
        if pending['kind'] == 'back':
            data['previous_copy'] = pending['old_previous'] if marker is not None else None
        else:
            data['previous_copy'] = _kept_previous(ship, pending)
    elif pending['kind'] == 'back' and mutable:
        # Undo progress is itself journaled. Completed inverse moves count durably.
        forward = [m for m in pending['moves'] if not m.get('undo')]
        undone = len([m for m in pending['moves'] if m.get('undo')])
        for move in reversed(forward[:len(forward) - undone]):
            _rename(ship, data, move['destination'], move['source'], undo=True)
        if copy_state.root_id(ship.runtime / 'venv') != pending['old_live_identity']:
            raise ShipError('original live directory is not in its recorded role; recovery remains pending')
        previous_identity = copy_state.root_id(ship.runtime / 'venv.prev')
        if (previous_identity != pending['old_previous_identity']
                and not (pending.get('discard_previous') and previous_identity is None)):
            raise ShipError('previous directory is not in its recorded role; recovery remains pending')
        data['current'], data['previous_copy'] = pending['old_current'], None
    elif mutable:
        # A journal written before the backup had a role of its own kept it at venv.prev.
        backup = pending.get('backup') or 'venv.prev'
        # Retrying after backup->live is safe even if the crash preceded its state write.
        restored = any(m['source'] == backup and m['destination'] == 'venv'
                       for m in pending['moves'])
        if not restored:
            if pending.get('backup_ready'):
                if copy_state.root_id(ship.runtime / backup) != pending['backup_identity']:
                    raise ShipError('complete backup is missing or changed; recovery remains pending')
                _phase(ship, data, 'removing_failed_live')
                _remove(ship.runtime / 'venv')
                _rename(ship, data, backup, 'venv')
            elif pending.get('old_live_identity') is None:
                _phase(ship, data, 'removing_failed_first_install')
                _remove(ship.runtime / 'venv')
            else:
                raise ShipError('live mutation has no complete backup; recovery remains pending')
        data['current'], data['previous_copy'] = pending['old_current'], _kept_previous(ship, pending)
    else:
        # Before live mutation, the current directory must still be the recorded one.
        if copy_state.root_id(ship.runtime / 'venv') != pending['old_live_identity']:
            raise ShipError('current directory changed before live mutation; recovery remains pending')
        backup = pending.get('backup') or 'venv.prev'
        if pending.get('backup_started'):
            _remove(ship.runtime / backup)  # a partial backup; the copy before only in a journal that put it there
        # A journal from before the backup's own role had consumed the older rollback once its backup began.
        consumed = pending.get('backup_started') and backup == 'venv.prev'
        data['previous_copy'] = None if consumed else pending['old_previous']
        data['current'] = pending['old_current']
    if marker is not None and not pending['restored']:
        _settle_legacy_marker(ship, pending, restore=True)
    _phase(ship, data, 'restored', restored=True,
           restored_identity=copy_state.root_id(ship.runtime / 'venv'))
    if 'publication' in pending and pending['kind'] == 'sync':
        _remove(ship.runtime / BACKUP)
    # Whoever restored it, this pass or an earlier one, a restarted copy is proved against the floor as it now is.
    unfit = _restart_unfit(ship, data) if (pending['was_running'] or bootstrap) else None
    proofs = [] if unfit else _restart_old(ship, data, bootstrap=bootstrap)
    if pending['kind'] == 'back' and mutable and marker is None:
        # Keep the candidate until the original has been restored/restarted where possible.
        _phase(ship, data, 'discarding_failed_previous', discard_previous=True)
        _remove(ship.runtime / 'venv.prev')
    # A restored startup uses the same token without taking our install lock again.
    _phase(ship, data, 'restored', restored=True)
    _cleanup(ship, data)
    restored = ('interrupted copy operation undone; earlier copy restored'
                if pending['old_live_identity'] is not None else
                'incomplete first install removed; no installed copy selected')
    if unfit:
        raise HeldDown(f'{restored}, but {unfit}; its service was not restarted; qd sync to a copy that reads the '
                       'floor, or inspect qd doctor')
    return [restored, *proofs]


def _restart_unfit(ship: Ship, data: dict) -> str | None:
    """Why the restored copy may not be restarted against the persisted journal floor, or None. A guarded copy is
    read from its installed declaration, one older than the guard from its ancestry in the checkout."""
    if data['pending']['old_live_identity'] is None:
        return None
    try:
        floor = journal_generation.read(ship.runtime)['floor']
    except journal_generation.FloorError:
        return 'the journal generation floor is unreadable'
    if floor == journal_generation.BASE:
        return None
    fact = data.get('current')
    found = journal_generation.of_copy(ship.runtime / 'venv', fact, _checkout_of(ship))
    if found.enforces(floor):
        return None
    commit = fact['commit'][:12] if copy_state.valid_fact(fact) else 'with no recorded fact'
    return f'the restored copy {commit} {found.describe()}, and the floor is journal generation {floor}'


def _journal_fallback(ship: Ship, data: dict) -> None:
    """Choose what recovery may leave in charge against the floor as persisted now, for any journal, including one
    written before the floor existed. A copy that cannot read and enforce the floor is never restored. In order: the
    earlier copy (the reader-first fallback); else the proved target stays selected with its service stopped,
    keeping a compatible retained previous copy for a one-step return; else recovery holds."""
    pending = data['pending']
    if pending.get('restored'):
        return  # the choice was made, by this code or an older one; _restart_unfit proves it again before a restart
    gate = pending.get('journal') if isinstance(pending.get('journal'), dict) else {}
    try:
        floor = journal_generation.read(ship.runtime)['floor']
    except journal_generation.FloorError:
        floor = None
    if floor == journal_generation.BASE:
        return
    if not pending.get('mutable') and not gate.get('raised'):
        return  # nothing moved and no floor was published: the copy in charge before is still in charge as it was
    checkout = _checkout_of(ship)
    old, previous, fact = pending.get('old_current'), pending.get('old_previous'), pending.get('target')
    no = journal_generation.Support(None, None, False, 'there is none')
    earlier = (_recorded(gate.get('earlier')) or (journal_generation.of_fact(old, checkout) if old else no))
    if floor is not None and earlier.enforces(floor):
        return
    reasons = [f'the earlier copy {old["commit"][:12]} {earlier.describe()}' if old else 'there is no earlier copy']
    kept = None
    if pending['kind'] == 'sync' and previous is not None:
        retained = _recorded(gate.get('kept')) or journal_generation.of_fact(previous, checkout)
        if floor is not None and retained.enforces(floor) and pending.get('backup') == BACKUP:
            kept = previous
        else:
            reasons.append(f'the retained previous copy {previous["commit"][:12]} {retained.describe()}')
    if floor is None:
        reasons = ['the journal generation floor is unreadable']
    live = ship.runtime / 'venv'
    proved = (journal_generation.of_copy(live, fact, checkout) if copy_state.valid_fact(fact)
              and fact.get('proof') == 'good' else no)
    if floor is None or not proved.enforces(floor):
        _failure(data, pending.get('phase', 'unknown'))
        _save(ship.runtime, data)
        raise ShipError(f'recovery holds: {"; ".join(reasons)}; and the installed target is not proved to read and '
                        'enforce the journal floor; nothing restored; journal kept; inspect qd doctor')
    _failure(data, pending.get('phase', 'unknown'))
    if servicectl.alive(ship.runtime):
        servicectl.stop(ship.runtime)
    data['current'], data['previous_copy'] = fact, kept or old
    pending['activated'] = True
    _phase(ship, data, 'activated', journal_settled_forward=True, journal_keep_previous=kept is not None)
    _cleanup(ship, data)
    bound = (dict(fact=dict(kept), identity=copy_state.root_id(ship.runtime / 'venv.prev'))
             if kept is not None else None)
    after = (f'qd sync --back returns to the compatible retained copy {kept["commit"][:12]}' if kept else
             f'qd up starts it, or qd sync to a copy that reads generation {floor} replaces it')
    raise SettledForward(
        f'activation of {fact["commit"][:12]} did not complete and was not restored: {"; ".join(reasons)}, so '
        f'no earlier copy can be put back in charge of journal generation {floor}; the proved {fact["commit"][:12]} '
        f'stays selected with its service stopped; {after}', back_to=bound)


def _kept_previous(ship: Ship, pending: dict) -> dict | None:
    """After live mutation, the copy before survives where its directory is still the one recorded at the start.

    A journal from before the backup's own role had consumed venv.prev: it keeps none.
    """
    if pending.get('backup') != BACKUP:
        return None
    if copy_state.root_id(ship.runtime / 'venv.prev') != pending['old_previous_identity']:
        return None
    return pending['old_previous']


def recover(ship: Ship) -> list[str]:
    if ship.code == 'checkout':
        return []
    try:
        data = copy_state.read(ship.runtime)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        raise ShipError('installed state unreadable; no recovery guessed; inspect qd doctor') from None
    if not data or data.get('pending') is None:
        return []
    with install_lock(ship), ExitStack() as looks:
        return _recover(ship, _state(ship.runtime), looks=looks)


def _capable(source: Path) -> bool:
    """Only the target's own literal, never a marker manufactured by its installer."""
    try:
        path = source / 'install.py'
        if path.stat().st_size > 1048576:
            return False
        tree = ast.parse(path.read_text())
        return any(isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'COPY_SAFETY'
                   for t in node.targets) and isinstance(node.value, ast.Constant)
                   and node.value.value == COPY_SAFETY for node in tree.body)
    except (OSError, ValueError, SyntaxError, RecursionError, UnicodeError):
        return False


def _proof_environment() -> dict:
    environment = dict(os.environ)
    for name in ('QD_SHIP', 'QD_SEAT', 'QD_COPY_START', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE'):
        environment.pop(name, None)
    environment['PYTHONNOUSERSITE'] = '1'
    return environment


def package_origin(live: Path, have_laws: bool) -> tuple[Path, str]:
    """Use the copy interpreter to find and hash its own imported package."""
    origin_code = (
        'import hashlib, json, pathlib, sys, quarterdeck\n'
        'root = pathlib.Path(sys.argv[1]).resolve()\n'
        'package = pathlib.Path(quarterdeck.__file__).resolve()\n'
        'assert pathlib.Path(sys.prefix).resolve() == root\n'
        'assert package.is_relative_to(root)\n'
        'if sys.argv[2] == "laws":\n'
        ' from quarterdeck import standing\n'
        ' assert pathlib.Path(standing.PROJECT_DIR).resolve() == root / "share/quarterdeck"\n'
        'digest = hashlib.sha256()\n'
        'for path in sorted(package.parent.rglob("*.py")):\n'
        ' digest.update(path.relative_to(package.parent).as_posix().encode() + b"\\0")\n'
        ' digest.update(path.read_bytes() + b"\\0")\n'
        'print(json.dumps({"package": str(package.parent), "package_digest": digest.hexdigest()}))\n'
    )
    origin = _run([str(live / 'bin/python'), '-I', '-c', origin_code, str(live),
                   'laws' if have_laws else '--help'], 'checking live package, prefix and resources',
                  timeout=60, env=_proof_environment(), cwd=live.parent)
    try:
        identity = json.loads(origin.stdout)
        package = Path(identity['package'])
        digest = identity['package_digest']
        if not package.is_relative_to(live.resolve()) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('invalid package identity')
        return package, digest
    except (ValueError, TypeError, KeyError):
        raise ShipError('live package identity proof returned an invalid answer') from None


def _proof(ship: Ship, fact: dict) -> tuple[str, list[str]]:
    """Exactly the same live-path proof for sync and back; no ship handoff or source redirect."""
    live = ship.runtime / 'venv'
    have_laws = fact['have_laws']
    fact['proof_command'] = 'origin'
    try:
        marker = json.loads((live / copy_state.MARKER).read_text())
    except (OSError, ValueError, RecursionError):
        raise ShipError('published copy identity is missing or unreadable') from None
    if marker != _marker_fields(fact):
        raise ShipError('published copy identity does not match its prepared copy')
    package, fact['package_digest'] = package_origin(live, have_laws)
    environment = _proof_environment()
    fact['proof_command'] = '--version'
    version = _run([str(live / 'bin/qd'), '--version'], 'proving installed version',
                   timeout=60, env=environment, cwd=ship.runtime).stdout.strip()
    command = 'laws' if have_laws else '--help'
    fact['proof_command'] = command
    _run([str(live / 'bin/qd'), command], 'proving installed copy answers',
         timeout=60, env=environment, cwd=ship.runtime)
    fact.update(proof='good', proof_command=command,
                safety=COPY_SAFETY if _capable(package) else None)
    warnings = historical_notice(fact)
    if fact.get('fallback'):
        warnings.append(resources.FALLBACK)
    if not have_laws:
        warnings.append(resources.NO_LAWS)
    return version, warnings


def _rebase_launchers(candidate: Path, live: Path) -> None:
    """Give staged scripts their final interpreter path, including pip's long-path shell header."""
    old, new = os.fsencode(candidate), os.fsencode(live)
    rewritten = {}
    for script in (candidate / 'bin').iterdir():
        if script.is_symlink() or not script.is_file():
            continue
        activation = script.name in ('activate', 'activate.csh', 'activate.fish', 'Activate.ps1')
        with script.open('rb') as stream:
            if activation:
                header = stream.read()
            else:
                header = stream.readline(4096)
                if header == b'#!/bin/sh\n':
                    header += stream.readline(4096)
            if not activation and (not header.startswith(b'#!') or old + b'/' not in header):
                continue
            corrected = header.replace(old, new)
            if corrected == header:
                continue
            content = corrected + stream.read()
        script.write_bytes(content)
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b'=').decode()
        rewritten[script.resolve()] = (f'sha256={digest}', str(len(content)))
    if not rewritten:
        return
    # pip records hashes against paths relative to site-packages, including bin scripts.
    for record in candidate.glob('lib/python*/site-packages/*.dist-info/RECORD'):
        with record.open(newline='', encoding='utf-8') as stream:
            rows = list(csv.reader(stream))
        changed = False
        for row in rows:
            if len(row) == 3 and (update := rewritten.get((record.parent.parent / row[0]).resolve())):
                row[1:] = update
                changed = True
        if changed:
            with record.open('w', newline='', encoding='utf-8') as stream:
                csv.writer(stream).writerows(rows)


def _compile_staged_bytecode(candidate: Path, live: Path) -> None:
    library = candidate / 'lib'
    # A copied cache directory must not redirect compilation out of staging.
    if any(path.is_symlink() for path in library.rglob('__pycache__')):
        raise ShipError('staged environment has a linked bytecode cache')
    # A copied cache can still be current for its source but name a different path.
    _run([str(candidate / 'bin/python'), '-I', '-m', 'compileall', '-q', '-f',
          '-s', str(candidate), '-p', str(live), '-e', str(candidate),
          '-o', '0', '-o', '1', '-o', '2', str(library)], 'compiling archived bytecode')


def stage_disposable_copy(origin: Ship, disposable: Ship) -> Path:
    """Install the origin's proved commit in an empty runtime without touching its live copy."""
    from tempfile import TemporaryDirectory

    selected = copy_state.select(origin.folder, mode=origin.code, mode_known=True)
    if selected.qd is None:
        raise ShipError(selected.warning or 'the originating ship has no installed copy')
    if 'package_digest' not in selected.fact:
        raise ShipError('the originating copy has no recorded package digest; use qd sync to prove it')
    commit = selected.fact['commit']
    repo = source_repo(origin)
    runtime = disposable.runtime
    runtime.mkdir(mode=0o700, exist_ok=True)
    live = runtime / 'venv'
    with TemporaryDirectory(prefix='archive-', dir=runtime) as staging_name:
        staging = Path(staging_name)
        try:
            _extract_commit(repo, commit, staging)
        except tarfile.TarError:
            raise ShipError(f'could not unpack the disposable archive for {commit[:7]}') from None
        environment = {name: value for name, value in os.environ.items()
                       if not name.startswith(('PYTHON', 'PIP_'))}
        environment.update(TMPDIR=str(runtime), PIP_CONFIG_FILE=os.devnull, PIP_NO_CACHE_DIR='1',
                           PIP_DISABLE_PIP_VERSION_CHECK='1')
        _run([sys.executable, '-I', '-m', 'venv', '--system-site-packages', '--without-pip', str(live)],
             'making disposable ship environment', timeout=60, cwd=runtime, env=environment)
        _run([str(live / 'bin/python'), '-I', '-m', 'pip', 'install', '--quiet', '--no-index', '--no-deps',
              '--no-build-isolation', str(staging)], 'installing disposable ship commit',
             timeout=60, cwd=runtime, env=environment)
    fact = dict(commit=commit, ref=commit, at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                have_laws=selected.fact['have_laws'], instance=uuid4().hex)
    _write_marker(live, fact)
    _proof(disposable, fact)
    if fact['package_digest'] != selected.fact['package_digest']:
        raise ShipError(f'disposable package does not match the recorded proof for {commit[:7]}')
    if reason := copy_state.usable(live, fact):
        raise ShipError(f'disposable copy is unusable: {reason}')
    _save(runtime, dict(format=copy_state.FORMAT, current=fact))
    return live / 'bin' / 'qd'


def _snapshot_operation(ship: Ship, data: dict, kind: str, target: dict) -> dict:
    for role in ('venv.swap', BACKUP):
        if os.path.lexists(ship.runtime / role):
            raise ShipError(f'{role} exists without a pending operation; directory roles unknown; inspect qd doctor')
    pending = dict(kind=kind, token=uuid4().hex, phase='preparing', target=target,
                   old_current=data.get('current'), old_previous=data.get('previous_copy'),
                   old_live_identity=copy_state.root_id(ship.runtime / 'venv'),
                   old_previous_identity=copy_state.root_id(ship.runtime / 'venv.prev'),
                   was_running=servicectl.alive(ship.runtime), mutable=False,
                   backup_started=False, backup_ready=False, moves=[], rename=None,
                   activated=False, restored=False, backup=None if kind == 'back' else BACKUP)
    pending.update(owner_pid=os.getpid(), owner_start=servicectl.process_start(os.getpid()))
    data['pending'] = pending
    _save(ship.runtime, data)
    return pending


def _stop_and_snapshot(ship: Ship, data: dict) -> list[str]:
    _phase(ship, data, 'stopping')
    proofs = [servicectl.stop(ship.runtime)] if data['pending']['was_running'] else []
    _phase(ship, data, 'snapshotting')
    data['pending']['snapshot'] = brief_snapshot(ship)
    _save(ship.runtime, data)
    return proofs


def _activate(ship: Ship, data: dict, fact: dict, tmux: Tmux | None) -> list[str]:
    pending = data['pending']
    fact['at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    data['current'] = fact
    data['previous_copy'] = pending['old_current']
    if mode := pending.get('route_cutover_mode'):
        if mode == 'virgin':
            route_cutover.require_virgin(ship)
        pending[route_cutover.REFERENCE] = route_cutover.begin(ship, data, fact, mode)
    _raise_journal_floor(ship, data, fact)
    _phase(ship, data, 'target_ready')  # durable proof, still ineligible for ordinary handoff
    from .seat import prepare_program_path
    prepare_program_path(ship, bin_dir=ship.runtime / 'venv/bin')
    rebrief, request = queue_rebrief(ship, fact['commit'], pending['old_current'], pending['snapshot'])
    proofs = []
    if pending['was_running']:
        proofs.append(servicectl.start(ship, qd=ship.runtime / 'venv/bin/qd',
                                      expected=fact if fact.get('safety') == COPY_SAFETY else None,
                                      startup_token=pending['token']))
    # Only a confirmed startup (or an intentionally stopped ship) may commit activation.
    if receipt := pending.get(route_cutover.REFERENCE):
        data[route_cutover.REFERENCE] = receipt
    pending['activated'] = True
    _phase(ship, data, 'activated')
    _cleanup(ship, data)
    # Post-activation work is visible and retryable; never roll healthy code back for a status-line error.
    if pending['was_running']:
        try:
            proofs.append(rebrief_result(rebrief, request))
        except (OSError, ValueError, TypeError):
            data['last_failure'] = dict(phase='rebrief', reason='rebrief confirmation pending',
                                        at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
            _save(ship.runtime, data)
            proofs.append('rebrief confirmation pending; inspect qd doctor; installed code remains active')
    else:
        proofs += ['service not running; qd up starts it on the installed copy',
                   'rebrief pending · qd up renders current briefs']
    if tmux is not None:
        try:
            pointed = [s.title for s in ship.sessions.values() if tmux.has_session(s.title)]
            for title in pointed:
                tmux.status_line(title, shlex.join([str(ship.runtime / 'venv/bin/qd'), '--ship', str(ship.folder), 'status', '--line']))
            if pointed:
                proofs.append(f"status lines of {', '.join(pointed)} point at the installed copy")
        except Exception:
            data['last_failure'] = dict(phase='status lines', reason='status-line update pending',
                                        at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
            _save(ship.runtime, data)
            proofs.append('status-line update pending; installed code remains active; inspect qd doctor')
    if _reconcile_session_labels(ship, tmux) == _SESSION_LABEL_REFUSAL:
        proofs.append(_SESSION_LABEL_REFUSAL)
    return proofs


class NotQuiet(ShipError):
    """The ship was not proved quiet at the installer's last safe boundary. No copy operation was journalled and no
    service was stopped for the declined operation; the journal compatibility gate before it may already have seeded
    or raised the journal floor from existing evidence and recorded proved copies."""

    def __init__(self, reason: str, proofs: list[str] | None = None):
        super().__init__(reason)
        self.reason, self.proofs = reason, list(proofs or ())


def resolve_target(repo: Path, ref: str = 'HEAD') -> tuple[Path, str]:
    """Pin one local commit for a single sync or a whole sequential project sync."""
    repo = repo.resolve()
    commit = git(repo, 'rev-parse', '--verify', f'{ref}^{{commit}}').decode().strip()
    if copy_state.COMMIT.fullmatch(commit) is None:
        raise ShipError('local target did not resolve to a complete commit')
    return repo, commit


_SESSION_LABEL_REFUSAL = "session labels not updated (tmux refused); the next qd sync sets them"


def _reconcile_session_labels(ship: Ship, tmux: Tmux | None) -> str | None:
    if tmux is None:
        return None
    changed = False
    try:
        sessions = tmux.session_details({session.title for session in ship.sessions.values()})
        for title in sessions or ():
            if tmux.session_label(title, ship.folder):
                changed = True
    except (TmuxError, OSError):
        return _SESSION_LABEL_REFUSAL
    return "session labels updated" if changed else None


def _same_copy_result(ship: Ship, tmux: Tmux | None, commit: str) -> str:
    outcome = _reconcile_session_labels(ship, tmux)
    if outcome is None:
        return f"already runs {commit[:7]}; nothing to do"
    return f"already runs {commit[:7]}; installed copy unchanged; {outcome}"


def preflight_route_sync(ship: Ship, commit: str, *,
                         mode: str | None = None) -> None:
    """Refuse before recovery, shutdown, or creating a pending install."""
    data = _state(ship.runtime)
    if data.get('pending') is not None:
        if problem := route_cutover.doctor(ship, data):
            raise ShipError(problem)
        raise ShipError(f'{ship.folder.name}: copy has a pending operation; recover it before a provider route update')
    route_cutover.check_transition(ship, data, commit, True, mode=mode)


class HeldDown(ShipError):
    """Recovery finished, with its journal cleared, and started no service: the copy it could leave in charge was
    not proved to read and enforce the journal floor."""


class SettledForward(HeldDown):
    """Recovery kept the proved target in charge, service stopped, because the earlier copy cannot read or enforce
    the journal floor. ``back_to`` binds a compatible retained previous copy, by its exact recorded fact and its
    directory's identity, for a one-step return to that copy and no other."""

    def __init__(self, message: str, back_to: dict | None = None):
        super().__init__(message)
        self.back_to = back_to


def _checkout_of(ship: Ship) -> Callable[[], Path | None]:
    """The checkout that holds the copies' commits, looked for only when a copy older than the guard needs it."""
    found = []

    def checkout() -> Path | None:
        if not found:
            try:
                found.append(source_repo(ship))
            except ShipError:
                found.append(None)  # an installed --back needs no checkout; a pre-guard copy then stays unproved
        return found[0]
    return checkout


def _journal_gate(ship: Ship, state: dict, old: dict | None, target: dict | None, commit: str, *, back: bool,
                  archive: SyncArchive | None, repo: Path | None) -> dict:
    """The one check every change of active copy passes, under the install lock, before anything but the floor and
    its proved copy records is written. The floor is seeded from the forms on disk and from what the copy in charge
    is proved to write; the target must read and enforce it with its own writes folded in."""
    checkout = (lambda: repo) if repo is not None else _checkout_of(ship)
    try:
        jg = journal_generation
        floor = jg.seed(ship.runtime)['floor']
        earlier = kept = None
        if old is not None:
            earlier = jg.of_copy(ship.runtime / 'venv', old, checkout)
            if earlier.reads is not None:
                # A historical writer in charge counts before any of its rows reach the disk.
                floor = jg.raise_for_writer(ship.runtime, earlier.writes, old['commit'])['floor']
                jg.record_copy(ship.runtime, old['commit'], earlier)
        retained = copy_state.previous(state)
        if retained is not None:
            kept = jg.of_copy(ship.runtime / 'venv.prev', retained, checkout)
            jg.record_copy(ship.runtime, retained['commit'], kept)
        if back:
            support = kept if kept is not None else jg.Support(None, None, False, 'no retained previous copy')
        elif archive is not None:
            support = jg.of_archive(checkout, commit, archive.content)
        else:
            support = jg.Support(None, None, False, 'the target archive is unavailable')
        proposed = max(floor, support.writes if support.writes is not None else jg.BASE)
        if (words := jg.refusal(proposed, commit, support, jg.read(ship.runtime), checkout)) is not None:
            raise ShipError(words)
    except journal_generation.FloorError as error:
        raise ShipError(f'{error}; no copy operation attempted; inspect qd doctor') from None

    def proved(found):
        return None if found is None else dict(found.as_record(), proof=found.proof)
    return dict(floor=proposed, target=proved(support), earlier=proved(earlier),
                kept=None if back else proved(kept), raised=False)


def _recorded(found: dict | None):
    if not isinstance(found, dict) or found.get('reads', 0) is None:
        return None
    try:
        return journal_generation.Support(found['reads'], found['writes'], found['guarded'], found['proof'])
    except KeyError:
        return None


def _raise_journal_floor(ship: Ship, data: dict, fact: dict) -> None:
    """Publish the writer's floor, journalled first, before the live path is handed to the target."""
    pending = data['pending']
    gate = pending.get('journal')
    if gate is None:
        return
    if gate['floor'] > journal_generation.read(ship.runtime)['floor']:
        gate['raised'] = True
        _save(ship.runtime, data)
        journal_generation.raise_for_writer(ship.runtime, gate['floor'], fact['commit'])
    if (support := _recorded(gate['target'])) is not None:
        journal_generation.record_copy(ship.runtime, fact['commit'], support)


def upgrade(ship: Ship, ref: str = 'HEAD', tmux: Tmux | None = None, **options) -> list[str]:
    """Stable internal API for canonical sync and its shared upgrade alias handler (see ``_upgrade``).

    A recovery that could not restore an earlier copy against the journal floor, but kept a compatible retained
    previous copy, returns to that copy in one step once the install lock is free; its service is left stopped."""
    try:
        return _upgrade(ship, ref, tmux, **options)
    except SettledForward as settled:
        if settled.back_to is None:
            raise
        try:
            returned = _upgrade(ship, tmux=tmux, back=True, expect_previous=settled.back_to)
        except ShipError as error:
            raise ShipError(f'{settled}; the return to it failed: {error}') from None
        raise ShipError(f'{settled}; returned to it: ' + '; '.join(returned)) from None


def _upgrade(ship: Ship, ref: str = 'HEAD', tmux: Tmux | None = None, *,
             back: bool = False, force: bool = False,
             target: tuple[Path, str] | None = None, enroll_route_guard: bool = False,
             skip_route_guard: bool = False, archive: SyncArchive | None = None,
             quiet: Callable[[], str | None] | None = None, expect_previous: dict | None = None) -> list[str]:
    """Stable internal API for canonical sync and its shared upgrade alias handler.

    ``quiet``, when given, is asked once more under the install lock, after recovery and the journal compatibility
    gate, and before the operation is journalled or the service stopped: the last boundary at which the ship's copy
    and service can still be left as they were. A reason it returns refuses the operation (NotQuiet): no copy
    operation is journalled and no service is stopped for it. The gate may already have seeded or raised the journal
    floor from existing evidence and recorded proved copies."""
    if ship.code == 'checkout':
        raise ShipError(copy_state.CHECKOUT_REFUSAL)
    mode = 'enroll' if enroll_route_guard else 'virgin' if skip_route_guard else None
    if (enroll_route_guard and skip_route_guard) or (mode and (back or force)):
        raise ShipError('provider route enrollment requires a single forward sync without --force')
    if back and (force or ref != 'HEAD'):
        raise ShipError('--back cannot be combined with a target or --force')
    if expect_previous is not None and not back:
        raise ShipError('a bound previous copy is returned to only by --back')
    if target is not None and (back or copy_state.COMMIT.fullmatch(target[1]) is None):
        raise ShipError('a pinned local target requires a complete commit and cannot go back')
    from . import release_quiet
    try:
        recovery_proofs = recover(ship)  # before source discovery, target resolution, or a no-op
    except release_quiet.Looking as looking:  # its pending journal kept as it was, nothing stopped
        raise NotQuiet(str(looking)) from None
    repo, commit = (None, None) if back else (target or resolve_target(source_repo(ship), ref))
    if mode:
        if Path(__file__).resolve().parents[2] != repo:
            raise ShipError('enroll the provider route cutover from the guard-aware checkout')
    archive_problem = None
    if not back:
        selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
        if not mode and not force and selected.qd and selected.fact['commit'] == commit:
            if problem := route_cutover.doctor(ship, selected.state):
                raise ShipError(problem)
            return [*recovery_proofs, *dirty_notice(ship, selected.fact), *historical_notice(selected.fact),
                    _same_copy_result(ship, tmux, commit)]
        try:
            archive = archive if archive is not None else sync_archive(repo, commit)
        except (ShipError, tarfile.TarError) as error:
            archive_problem = error  # keep the ordinary transaction's archive failure and recovery
        if archive is not None and archive.commit != commit:
            raise ShipError('source archive differs from the pinned commit')
    guarded = archive is not None and archive.guarded
    if guarded:
        preflight_route_sync(ship, commit, mode=mode)
    if mode and not guarded:
        raise archive_problem or ShipError('target does not implement provider route enrollment')
    # Preload controller dependencies before the live package changes.
    from .seat import prepare_program_path  # noqa: F401
    with install_lock(ship), ExitStack() as release_looks:
        data = _state(ship.runtime)
        try:
            recovered = [*recovery_proofs, *_recover(ship, data, looks=release_looks)]
        except release_quiet.Looking as looking:
            raise NotQuiet(str(looking), recovery_proofs) from None
        old = data.get('current')
        if guarded:
            route_cutover.check_transition(ship, data, commit, True, mode=mode)
        if back:
            target = copy_state.previous(data)
            if expect_previous is not None and (
                    target != expect_previous['fact']
                    or copy_state.root_id(ship.runtime / 'venv.prev') != expect_previous['identity']):
                raise ShipError('the retained previous copy changed after recovery selected it; nothing returned; '
                                'qd doctor shows the copies as they are now')
            reason = copy_state.usable(ship.runtime / 'venv.prev', target)
            if reason:
                raise ShipError('no usable previous copy: ' + reason + '; the first successful sync creates one')
            reason = copy_state.usable(ship.runtime / 'venv', old)
            if reason:
                raise ShipError('cannot swap an unproven current copy: ' + reason + '; use qd sync to repair it')
            fact = {**target, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        else:
            if (not force and old and old['commit'] == commit
                    and copy_state.usable(ship.runtime / 'venv', old) is None):
                return [*recovered, *dirty_notice(ship, old), *historical_notice(old),
                        _same_copy_result(ship, tmux, commit)]
            fact = dict(commit=commit, ref=ref, at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                        instance=uuid4().hex, proof='unproven')
        gate = _journal_gate(ship, data, old, fact if back else None, fact['commit'], back=back,
                             archive=archive, repo=repo)
        try:
            # No release look runs or begins from here until the install lock is released: a running one is waited
            # for, within its bound; at the bound nothing is journalled or stopped, and the look runs on. A hold the
            # recovery above already took is kept, not taken again.
            _hold_looks(ship, release_looks)
        except release_quiet.Looking as looking:
            raise NotQuiet(str(looking), recovered) from None
        if quiet is not None and (reason := quiet()) is not None:  # asked last, after the wait, with the looks held
            raise NotQuiet(reason, recovered)
        pending = _snapshot_operation(ship, data, 'back' if back else 'sync', fact)
        pending['journal'] = gate
        _save(ship.runtime, data)
        proofs = [*recovered, *([] if back else dirty_notice(ship, fact))]
        cause = 'source archive unavailable'
        try:
            if not back:
                staging = ship.runtime / 'upgrade' / pending['token']
                staging.mkdir(parents=True)
                if archive_problem is not None:
                    raise archive_problem
                _extract_archive(archive.content, staging)
                cause = 'resource declaration invalid'
                resource_files = resources.plan(staging)
                if mode:
                    if not (staging / 'src' / route_cutover.MODULE).is_file():
                        raise ShipError('target does not implement provider route enrollment')
                    pending['route_cutover_mode'] = mode
            proofs += _stop_and_snapshot(ship, data)
            if back:
                _publish(ship, data, ship.runtime / 'venv.prev')
                fact.setdefault('have_laws', (ship.runtime / 'venv/share/quarterdeck/standing-orders/laws.md').is_file())
            else:
                # Build in the spare role. After publication it holds the displaced live contents;
                # the earlier backup stays available until successful activation.
                _phase(ship, data, 'backing_up', backup_started=True)
                live, backup = ship.runtime / 'venv', ship.runtime / BACKUP
                if copy_state.root_id(live) != pending['old_live_identity']:
                    raise ShipError('current directory changed before backup; no live install attempted')
                if _plain(live):
                    _run(['cp', '-a', '--', str(live), str(backup)], 'copying current environment')
                for name in ('bin', 'lib', 'share'):
                    _plain(backup / name)  # pip must build inside the staged environment
                cause = 'environment could not be made'
                _phase(ship, data, 'installing')
                if not (backup / 'bin/python').exists():
                    _run([sys.executable, '-m', 'venv', '--system-site-packages', '--prompt', 'venv', str(backup)],
                         'making ship environment')
                cause = 'package build failed'
                _run([str(backup / 'bin/python'), '-m', 'pip', 'install', '--quiet', '--no-index', '--no-deps',
                      '--no-build-isolation', '--no-compile', str(staging)], 'installing archived commit')
                _compile_staged_bytecode(backup, live)
                _rebase_launchers(backup, live)
                _phase(ship, data, 'resources')
                share = backup / 'share/quarterdeck'
                if resource_files is not None:
                    resources.synchronize(staging, share, resource_files)
                    fact.update(have_laws=True, fallback=False)
                else:
                    fact.update(have_laws=resources.fallback(staging, share), fallback=True)
                _write_marker(backup, fact)
                _publish(ship, data, backup)
            # A previous copy's last proof does not establish a command in this attempt.
            fact.pop('proof_command', None)
            _phase(ship, data, 'proving')
            version, warnings = _proof(ship, fact)
            proofs += warnings
            after = _activate(ship, data, fact, tmux)
        except Exception:
            phase = pending.get('phase', 'unknown')
            cause = PHASE_CAUSES.get(phase, cause)
            step = fact.get('proof_command') if phase == 'proving' else phase
            detail = cause + (f' at {step}' if step in FAILURE_STEPS and step != 'proving' else '')
            if pending.get('activated'):
                # A post-activation reporting write can fail after cleanup cleared
                # the journal. Reattach its cleanup-only intent before saying it is kept.
                if data.get('pending') is None:
                    data['pending'] = pending
                _failure(data, phase, cause=cause)
                _save(ship.runtime, data)
                raise ShipError(f'copy active but {phase} incomplete: {detail}; journal kept; qd up or qd sync retries cleanup') from None
            _failure(data, phase, cause=cause)
            try:
                _save(ship.runtime, data)
                restoration = _recover(ship, data, looks=release_looks)  # the operation's own hold, kept
            except SettledForward as settled:
                raise SettledForward(f'copy operation failed during {phase}: {detail}; {settled}',
                                     back_to=settled.back_to) from None
            except HeldDown as held:
                raise HeldDown(f'copy operation failed during {phase}: {detail}; {held}') from None
            except Exception:
                raise ShipError(f'copy operation failed during {phase}: {detail}; restoration/restart incomplete; '
                                'journal kept; inspect qd doctor, then qd up or qd sync') from None
            raise ShipError(f'copy operation failed during {phase}: {detail}; recovery completed; '
                            + '; '.join(restoration)) from None
        before = old['commit'][:7] if old else 'unknown'
        action = 'returned' if back else 'installed'
        remedy = f'qd sync --back returns to {before}' if old else 'no proven previous copy'
        return [*proofs, f'{action} {fact["commit"][:7]} at runtime/venv · {version} · was {before} · {remedy}', *after]


def prepare_up(ship: Ship) -> tuple[list[str], bool]:
    """One seam for direct up and setup, after their existing consent, before any seat."""
    if ship.code == 'checkout':
        return dirty_notice(ship), False
    proofs = recover(ship)
    reload_required = bool(proofs)
    selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
    if selected.qd is None:
        if selected.fact is not None or os.path.lexists(ship.runtime / 'venv'):
            raise ShipError((selected.warning or 'copy is unproven') + '; run qd sync from the checkout')
        proofs += upgrade(ship)
        reload_required = True
        selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
        if selected.qd is None:
            raise ShipError('first install did not leave a proven copy; no seats started; inspect qd doctor')
    else:
        proofs += dirty_notice(ship, selected.fact) + historical_notice(selected.fact)
    return proofs, reload_required


def delegate_up(ship: Ship, *, seat: str | None, fresh: bool, reload_required: bool = False,
                pool: str | None = None, pool_once: bool = False, environment: dict[str, str] | None = None) -> list[str] | None:
    selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
    if selected.checkout:
        return None
    if selected.qd is None:
        raise ShipError('installed copy unavailable; no seats started; inspect qd doctor')
    if running_from(selected.qd.parent) and not reload_required:
        if ('instance' in selected.fact and LOADED_COPY !=
                {key: selected.fact.get(key) for key in ('commit', 'instance', 'package_digest')}):
            raise ShipError('loaded copy identity differs from selected code; no seats started; '
                            'run qd up from the checkout or inspect qd doctor')
        return None
    argv = [str(selected.qd), '--ship', str(ship.folder), '--json', 'up']
    if seat:
        argv.append(seat)
    if fresh:
        argv.append('--fresh')
    if pool is not None:
        argv += ['--pool-once' if pool_once else '--pool', pool]
    try:
        # A raise's own start adds its grant's digest for this child alone (raise_desk.starting).
        extra = dict(env={**os.environ, **environment}) if environment else {}
        done = subprocess.run(argv, capture_output=True, text=True, **extra)
    except OSError:
        raise ShipError('installed up could not start; no fallback or retry made; inspect qd doctor') from None
    if done.returncode:
        # A child may have acted before failing. Never replay its up in the caller.
        raise ShipError(refused_up(ship, done.stderr))
    try:
        result = json.loads(done.stdout)
    except ValueError:
        raise ShipError('installed up returned unreadable proof; no retry made; inspect qd status') from None
    if not isinstance(result, list) or not all(isinstance(line, str) for line in result):
        raise ShipError('installed up returned unknown proof; no retry made; inspect qd status')
    return result


def refused_up(ship: Ship, stderr: str) -> str:
    """Why the installed copy's up failed, in its own words, and the next step that can answer.

    The child prints its refusal as ``qd: <words>``. Those words are the reason; a pointer to qd status could not
    answer for a ship whose first start failed, before any status exists to read.
    """
    said = [line[len('qd: '):].strip() for line in (stderr or '').splitlines() if line.startswith('qd: ')]
    again = f'qd --ship {shlex.quote(str(ship.folder))} up'
    if said:
        return f'installed up refused: {said[-1]}; no retry made; resolve that, then run {again}'
    return f'installed up failed without a reason; no retry made; run {again} to see its output'


def bootstrap_service(ship: Ship, argv: list[str]) -> None:
    """Before construction/lock: recover, then exec if any loaded code may have changed."""
    if ship.code == 'checkout':
        return
    data = _state(ship.runtime)
    pending = data.get('pending')
    token = os.environ.get('QD_COPY_START')
    if (pending and pending.get('phase') in ('target_ready', 'restored')
            and token and token == pending.get('token')
            and (holding := _parent_holds_install_lock(ship, pending))):
        selected = data.get('current')
        if (not running_from(ship.runtime / 'venv/bin')
                or copy_state.usable(ship.runtime / 'venv', selected)
                or LOADED_COPY != {key: selected.get(key) for key in ('commit', 'instance', 'package_digest')}):
            raise ShipError('authorized service startup has unknown live identity; no service constructed')
        if holding == 'earlier':
            global EARLIER_INSTALLER
            EARLIER_INSTALLER = (pending['owner_pid'], pending['owner_start'])
        if pending.get('phase') == 'target_ready':
            global STARTING_ROUTE_ENROLLMENT
            STARTING_ROUTE_ENROLLMENT = pending.get(route_cutover.REFERENCE)
        _start_writer(ship)  # under the lock its installer holds for this startup
        return  # the live parent owns the install lock and will confirm/finalize startup
    changed = False
    with install_lock(ship), ExitStack() as looks:
        data = _state(ship.runtime)
        if data.get('pending'):
            _recover(ship, data, bootstrap=True, looks=looks)
            changed = True
    selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
    if selected.qd is None:
        raise ShipError((selected.warning or 'copy unavailable') + '; service not started')
    if (not changed and running_from(selected.qd.parent) and 'instance' in selected.fact
            and LOADED_COPY != {key: selected.fact.get(key) for key in ('commit', 'instance', 'package_digest')}):
        if LOADED_COPY and LOADED_COPY.get('instance') != selected.fact['instance']:
            changed = True  # another installer completed while this bootstrap waited for its lock
        else:
            raise ShipError('loaded service copy identity is unknown or mismatched; no service constructed; '
                            'run qd sync from the checkout')
    if changed or not running_from(selected.qd.parent):
        os.environ.pop('QD_COPY_START', None)
        os.execv(str(selected.qd), [str(selected.qd), *argv])
    with install_lock(ship):
        _start_writer(ship)


def _start_writer(ship: Ship) -> None:
    """Before a service starts or restarts, it publishes what it writes and proves it reads the floor."""
    try:
        journal_generation.admit_service(ship.runtime, (LOADED_COPY or {}).get('commit'))
    except journal_generation.FloorError as error:
        raise ShipError(f'{error}; no service constructed; inspect qd doctor') from None
    except OSError:
        raise ShipError('the journal generation floor could not be published before the service writes; '
                        'no service constructed; inspect qd doctor') from None


# The installer of the earlier code that started this service, as its journal recorded it: (process, start). Set
# only by an authorized startup it activated; the service then holds the earlier service lock until it has exited.
EARLIER_INSTALLER: tuple[int, str] | None = None


def _parent_holds_install_lock(ship: Ship, pending: dict) -> str | None:
    """Which installer that recorded this activation still runs and still holds its install lock: ``'current'``,
    ``'earlier'`` (a copy of the earlier code, at the lock's earlier place), or None.

    The installer is known by what it recorded before it started this copy: its process and that process's start in
    the journal, and the start token it passed (checked by the caller). Its lock lies at this code's place, or, when
    the installer is a copy of the earlier code activating this one, at the earlier place, ``runtime/install.lock``:
    that installer holds it for its whole operation and releases it only after confirming this startup. At the
    earlier place only the recorded installer itself counts, as the kernel names the holder (/proc/locks): any other
    holder, or a list that cannot be read, is not accepted here, and the caller then takes the lock itself and
    refuses an earlier-code holder there.
    """
    pid = pending.get('owner_pid')
    if (type(pid) is not int or pending.get('owner_start') is None
            or servicectl.process_start(pid) != pending['owner_start']):
        return None
    if _held(install_lock_path(ship.runtime)):
        return 'current'
    if _flock_holder(ship.runtime / LEGACY_INSTALL_LOCK) == pid:
        return 'earlier'
    return None


def _flock_holder(path: Path) -> int | None:
    """The process that holds an exclusive flock on this very file, as the kernel lists it (``lock_holders``); None
    when nobody holds one, the file is a link or absent, the holder cannot be named, or the kernel cannot say."""
    found = lock_holders.reading(path)
    return found[1] if found is not None and found[0] else None


def _held(path: Path) -> bool:
    """Whether a lock file is held now, tested without waiting and without following a link."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return False
    finally:
        os.close(descriptor)


def _run(argv: list[str], doing: str, timeout: float | None = None, **kwargs) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kwargs)
    except (subprocess.TimeoutExpired, OSError):
        raise ShipError(f'{doing} failed or timed out') from None
    if done.returncode:
        raise ShipError(f'{doing} failed (exit {done.returncode})')
    return done
