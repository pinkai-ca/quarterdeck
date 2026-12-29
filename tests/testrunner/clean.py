"""Registration of a change, retirement of a run's scratch, same-change recovery of abandoned runs, ``clean``
after a change is merged or deliberately dropped, ``keep`` and ``release``. Eligibility comes from
registration and Git state. Both clean paths may remove ignored Python bytecode caches only when
``worktree_bytecode`` has recorded them and they are unchanged at removal.

``clean``, ``keep`` and ``release`` refuse while the marker named by the project's landing site is present.
The site is ``work/builder-site.json``: absent means a standalone project, and present but broken, invalid or
unreadable refuses. Its shape is the builder checks' decoder. Its landing window must be an absolute path and
must not contain a NUL. The site is opened without blocking, so a fifo is refused rather than waited on. The
same facts are read again on the changes lock, immediately before a drop is recorded or an unregistered intent
is journaled, immediately before the empty registered journal, and immediately before each removal. Recovery and
release read them again under the run guard and after the abandoned result is written. They read them again after
services are stopped. Scratch is measured before anything is unlinked; they read again before that destructive
walk and before each retry of it. They read again after a session's private servers are retired and before that
session is removed, before a Git admin entry is removed, after session metadata is dropped and before ownership
is unlinked, and, once a reservation lock is held and the record validated, before the reservation is written
or discarded. A refusal keeps the ownership record and leaves those helpers. Ownership is unlinked only after
storage discard has returned, so a refusal inside that lock keeps the owner for a retry. Already-retired
clean, release and recovery pass the same reading into each of those steps, and that refusal propagates. A
removal that has finished stays recorded if a window opens before the next step.
``clean --signing`` is the only way through a window, and only when ``QD_SEAT`` is named by that site. The
signing run's own recovery is unchanged, and ``retire`` does not consult the window."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time

from . import (builder_checks, evidence, gitops, layout, owned, procs, report, resources, services, sessions,
               scratch as storage)
from .layout import (CHANGES, DIRECTORY, KEEPS, RESULTS, RETIREMENTS, RUNS, RUN_SOCKETS, SOCKETS, LandingRefused, Refused, Root, RunGuard, RunBusy, Slot, change_file,
                     identity, read_json, run_active, run_name, write_json)


def now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


# -- registration ---------------------------------------------------------------------------------------------
def register(root: Root, target, run: str) -> None:
    fd = root.child(CHANGES)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # brief registration update; peers must not lose a run
        name = change_file(target.branch) + '.json'
        data = read_json(fd, name, root.path / CHANGES / name)
        worktree_id = identity(os.lstat(target.top))
        if data is None:
            data = {'change': target.branch, 'branch': target.branch, 'worktree': str(target.top),
                    'worktree_identity': worktree_id, 'registered': now(),
                    'main_at_registration': gitops.git(target.project, 'rev-parse', gitops.MAIN).strip(),
                    'runs': [], 'drop': None, 'retired': None}
        if data.get('retired'):
            raise Refused(f'change {target.branch} was retired {data["retired"]["at"]}; a new change needs a new branch')
        if data['worktree'] != str(target.top) or data['worktree_identity'] != worktree_id:
            raise Refused(f'change {target.branch} is registered to worktree {data["worktree"]} '
                          f'{data["worktree_identity"]}, not {target.top} {worktree_id}')
        data['runs'].append({'run': run, 'head': target.head, 'tree': target.tree, 'at': now()})
        write_json(fd, name, data)
    finally:
        os.close(fd)


# -- one run's scratch ----------------------------------------------------------------------------------------
def drop_worktree_admin(admin: Path) -> bool:
    """Remove one recorded worktree admin directory without invoking git.

    ``git worktree remove`` reads the checkout's git pointer. A jailed step can rewrite that file, so once
    scratch is gone the tool removes this entry itself, and only after its gitdir still names that checkout.
    """
    if admin.is_symlink() or not admin.is_dir():
        return False
    parent = admin.parent
    if parent.name != 'worktrees' or parent.parent.name != '.git':
        return False
    shutil.rmtree(admin)
    return not os.path.lexists(admin)


def _gitdir_text(backlink: Path) -> str | None:
    """A worktree admin entry's gitdir: its text when it is a regular file reached without a link; None when it is
    absent; Refused when it is anything else or cannot be read."""
    try:
        fd = os.open(backlink, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused(f'{backlink}: not a plain gitdir file ({type(error).__name__})') from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f'{backlink}: not a plain gitdir file')
        chunks = []
        while chunk := os.read(fd, 65536):
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        return b''.join(chunks).decode()
    except UnicodeError:
        raise Refused(f'{backlink}: gitdir is not text') from None


def points_to(admin: Path, checkout: Path) -> bool:
    """A whole admin entry of this checkout: a real directory whose plain gitdir names the checkout's .git."""
    try:
        return (not admin.is_symlink() and admin.is_dir()
                and (_gitdir_text(admin / 'gitdir') or '').strip() == str(checkout / '.git'))
    except Refused:
        return False


def interrupted_add(admin: Path, checkout: Path, state: dict, project: Path) -> bool:
    """The run's own 'git worktree add', cut short by the run's stop: git, interrupted, can leave its new admin entry
    half made or half removed, its gitdir missing or only begun. It is the run's own only when the run recorded that
    checkout under its own name, which it checked absent before the add began (checkout_intent 1); when the entry is a
    real directory directly under the project's .git/worktrees, by that name; and when its gitdir is absent, or a
    plain file whose text is a prefix of the checkout's own .git path, the empty text included."""
    if state.get('checkout_intent') != 1 or admin.name != checkout.name:
        return False
    if admin.parent != project / '.git' / 'worktrees':
        return False
    try:
        if not stat.S_ISDIR(os.lstat(admin).st_mode):
            return False
        text = _gitdir_text(admin / 'gitdir')
    except (OSError, Refused):
        return False
    return text is None or str(checkout / '.git').startswith(text)


def kept(root: Root, run: str) -> dict | None:
    fd = root.child(KEEPS)
    try:
        return read_json(fd, run + '.json', root.path / KEEPS / (run + '.json'))
    finally:
        os.close(fd)


def retire_run(root: Root, runs_fd: int, run: str, state: dict, *, releasing=False,
               landing: 'LandingHold | None' = None) -> dict:
    """Cleanup is reported separately from the first test outcome, including ordinary cleanup errors."""
    try:
        return _retire_run(root, runs_fd, run, state, releasing=releasing, landing=landing)
    except LandingRefused:
        raise  # a window refuses the command; it is not one run left held
    except Exception as error:
        # The finalization alarm is a BaseException: its emergency ending still owns that deadline.
        return {'outcome': 'held', 'scratch': str(storage.path(root, run)),
                'reason': f'{type(error).__name__}: {error}; exact remainder retained'}


def _retire_run(root: Root, runs_fd: int, run: str, state: dict, *, releasing=False,
                landing: 'LandingHold | None' = None) -> dict:
    """Remove a finished run's scratch by its recorded identity, and its checkout's Git admin entry."""
    note = kept(root, run)
    if note and not releasing:
        return {'outcome': 'kept', 'reason': note['reason'], 'scratch': str(storage.path(root, run))}
    admin = state.get('admin')
    independent = state.get('repository_kind') == 'independent'
    if admin or independent:
        # The forced removal below must reach this run's own checkout only. state.json is read back from disk
        # on recovery, so before anything goes it must name what run.py made: the run's own checkout path and
        # an admin entry directly under the project's .git/worktrees. Otherwise nothing is touched.
        own = storage.path(root, run) / (f'checkout-{run}' if state.get('checkout_intent') == 1 else 'checkout')
        checkout = state.get('checkout')
        valid_admin = (admin == str(own / '.git') if independent else
                       (Path(admin).parent == root.project / '.git' / 'worktrees'
                        and (state.get('checkout_intent') != 1 or Path(admin).name == own.name)))
        if checkout != str(own) or not valid_admin or state.get('checkout_admin_mismatch'):
            return {'outcome': 'held', 'scratch': str(storage.path(root, run)),
                    'reason': f'state.json names checkout {checkout} and Git admin {admin}, not this run\'s own '
                              f'{own} under {root.project / ".git" / "worktrees"}; nothing removed'}
        if independent and os.path.lexists(own):
            if identity(os.lstat(own)) != state.get('checkout_identity'):
                return {'outcome': 'held', 'reason': 'independent checkout identity changed; nothing removed'}
            try:
                info = os.lstat(own / '.git')
            except OSError as error:
                return {'outcome': 'held', 'reason': f'independent Git directory cannot be verified: {error}; '
                                                    'nothing removed'}
            if not stat.S_ISDIR(info.st_mode):
                return {'outcome': 'held', 'reason': 'independent .git is not a real directory; nothing removed'}
        if not independent and os.path.lexists(admin):
            path = Path(admin)
            if not points_to(path, own) and not interrupted_add(path, own, state, root.project):
                return {'outcome': 'held', 'scratch': str(storage.path(root, run)),
                        'reason': f'Git admin {admin} does not point to this run\'s checkout {own}; retained'}
    # Every ship service the run's tests started is stopped before anything is deleted: a service lives in a scope
    # and a session of its own, so no test's ending reaches it, and one left behind writes into its deleted ship for
    # hours. One that still runs holds the cleanup, with nothing removed (services).
    stopped = services.stop(root.path / RESULTS / run / 'services', storage.path(root, run))
    if stopped['outcome'] == 'held':
        return {'outcome': 'held', 'scratch': str(storage.path(root, run)), 'services': stopped,
                'reason': ('a ship service or tmux server the run started still runs; nothing removed'
                           if stopped.get('servers') and any(s['outcome'] == 'held' for s in stopped['servers'])
                           else 'a ship service the run started still runs; nothing removed')}
    budget = owned.Budget()
    parent = None
    try:
        parent = storage.parent(root, run, create=False)
    except FileNotFoundError:
        cleanup = {'outcome': 'complete', 'scratch': str(storage.path(root, run)), 'removed': {}}
    else:
        try:
            # services.stop returns only after it has waited. Read the window again before scratch goes.
            # owned.retire measures the whole tree before it unlinks, and reads again at that boundary.
            if landing is not None:
                landing.recheck()
                cleanup = owned.retire(parent, run, state.get('scratch'), storage.path(root, run),
                                       state.get('owner'), budget=budget, before_remove=landing.recheck)
            else:
                cleanup = owned.retire(parent, run, state.get('scratch'), storage.path(root, run),
                                       state.get('owner'), budget=budget)
        finally:
            os.close(parent)
    cleanup['services'] = stopped
    if landing is not None:
        landing.recheck()
        cleanup['sessions'] = sessions.retire(root, run, budget=budget, before_remove=landing.recheck, state=state)
    else:
        cleanup['sessions'] = sessions.retire(root, run, budget=budget, state=state)
    if cleanup['sessions']['outcome'] == 'held':
        cleanup['outcome'] = 'held'
    if admin and independent and cleanup['outcome'] == 'complete':
        cleanup['git_admin'] = {'path': admin, 'removed': not os.path.lexists(admin),
                                'repository_kind': 'independent', 'external_admin': False}
    elif admin and cleanup['outcome'] == 'complete':
        path = Path(admin)
        checkout = Path(state['checkout'])
        partial = False
        if not os.path.lexists(path):
            done = True
        elif points_to(path, checkout) or (partial := interrupted_add(path, checkout, state, root.project)):
            if landing is not None:
                landing.recheck()
            done = drop_worktree_admin(path)
        else:
            done = False
        cleanup['git_admin'] = {'path': admin, 'removed': not os.path.lexists(path), 'command_ok': done}
        if partial:
            cleanup['git_admin']['interrupted_add'] = True  # git's own add, cut short by the run's stop
        if os.path.lexists(path):
            cleanup['outcome'] = 'held'
            cleanup['reason'] = f'git worktree admin {admin} remains; the recorded entry was not removed'
    return cleanup


def record(root: Root, run: str, state: dict) -> None:
    """Keep exact ownership evidence outside scratch before it can be partially retired."""
    fd = root.child(RESULTS, run)
    try:
        write_json(fd, 'ownership.json', state)
    finally:
        os.close(fd)


def discard_records(root: Root, run: str, state: dict, cleanup: dict, *,
                    landing: 'LandingHold | None' = None) -> dict:
    """Recovery records survive only a crash, keep or incomplete retirement, never a clean ending.

    The ownership record stays until storage discard has returned. A refusal inside that lock leaves the
    owner in place, so a later release or recovery still has it.
    """
    if cleanup['outcome'] != 'complete':
        return cleanup
    fd = None
    try:
        # A window here keeps the ownership record. The command refuses instead of recording a held cleanup.
        if landing is not None:
            landing.recheck()
        budget = owned.Budget()
        sessions.discard_records(root, run, budget)
        # Session metadata can take the time between the check above and the ownership record. Read again
        # before that record, or any other recovery record, is dropped.
        if landing is not None:
            landing.recheck()
        fd = root.child(RESULTS, run, create=False)
        owner = None
        for name in ('retirement.json', 'retirement-timeout.json', 'ownership.json'):
            where = root.path / RESULTS / run / name
            budget.check(where)
            data = read_json(fd, name, where)
            if data is None:
                continue
            if data.get('run') != run:
                raise Refused(f'{name}: not this run\'s recovery record; retained')
            if name == 'ownership.json' and (data.get('scratch') != state.get('scratch')
                                            or data.get('owner') != state.get('owner')):
                raise Refused('ownership record changed; retained')
            if name == 'ownership.json':
                # scratch.discard waits on its lock and can refuse there. Unlink this only after that returns.
                owner = where
                continue
            owned.unlink_file(fd, name, where)
        if landing is not None:
            storage.discard(root, run, before_remove=landing.recheck)
        else:
            storage.discard(root, run)
        if owner is not None:
            if landing is not None:
                landing.recheck()
            budget.check(owner)
            data = read_json(fd, 'ownership.json', owner)
            if data is not None:
                if data.get('run') != run:
                    raise Refused('ownership.json: not this run\'s recovery record; retained')
                if data.get('scratch') != state.get('scratch') or data.get('owner') != state.get('owner'):
                    raise Refused('ownership record changed; retained')
                owned.unlink_file(fd, 'ownership.json', owner)
    except LandingRefused:
        raise
    except Exception as error:
        cleanup.update(outcome='held', reason=f'recovery records retained: {error}')
    finally:
        if fd is not None:
            os.close(fd)
    return cleanup


def retirement_result(root: Root, run: str, cleanup: dict) -> None:
    """The explicit command's result is beside, never inside or over, the original test evidence."""
    fd = root.child(RETIREMENTS)
    try:
        write_json(fd, run + '.json', {'run': run, 'at': now(), 'cleanup': cleanup,
                                      'first_result_preserved': True})
    finally:
        os.close(fd)


def release(args) -> int:
    """Release one explicit keep through the same bounded, ownership-checked retirement."""
    return retire(args, releasing=True)


def retire(args, *, releasing=False) -> int:
    """Retry exactly one recorded crashed run, retaining its first result and every other run."""
    # Reuse the landed finalization policy; the local import avoids the runner/cleanup import cycle.
    from .run import Runner, FinalizationTimeout, FINALIZATION_SECONDS, EMERGENCY_SECONDS, FINALIZATION_EXIT

    try:
        resources.apply_open_files()
    except RuntimeError as error:
        raise Refused(str(error)) from error
    run = run_name(args.run)
    project = gitops.resolve(Path.cwd()).project
    # Release consults the landing window before it takes a slot. Retire does not: it is not one of the
    # three verbs the window holds, and a crashed run's own cleanup must stay available.
    landing = LandingHold.enter(project, signing=False) if releasing else None
    root = Root(project, create=False)
    slot = Slot(root)
    acquired = False
    timer = Runner(args, [])
    try:
        if releasing and not kept(root, run):
            raise Refused(f'run {run}: not kept by this tool; nothing removed')
        slot.acquire({'verb': 'release' if releasing else 'retire', 'run': run, 'seat': os.environ.get('QD_SEAT')}, args.wait)
        acquired = True
        with timer.alarm(FINALIZATION_SECONDS, timer.on_finalization_timeout):
            if not releasing:
                reservations(root, release=True, exclude=run)
            return retire_within(root, run, releasing=releasing, landing=landing)
    except FinalizationTimeout:
        where = root.path / RESULTS / run
        try:
            with timer.alarm(EMERGENCY_SECONDS, timer.on_finalization_timeout):
                fd = root.child(RESULTS, run, create=False)
                try:
                    write_json(fd, 'retirement-timeout.json', {'run': run, 'outcome': 'retirement-timeout',
                               'scratch': str(storage.path(root, run)), 'first_result_preserved': True,
                               'finalization_seconds': FINALIZATION_SECONDS, 'emergency_seconds': EMERGENCY_SECONDS})
                finally:
                    os.close(fd)
        except (FinalizationTimeout, OSError, Refused):
            pass
        print(f'run {run}: retirement timed out; first result and exact remaining paths retained · {where}',
              file=sys.stderr)
        return FINALIZATION_EXIT
    finally:
        slot.release()
        root.close()


def retire_within(root: Root, run: str, *, releasing=False, landing: 'LandingHold | None' = None) -> int:
    try:
        guard = RunGuard(root, run)
    except FileNotFoundError:
        raise Refused(f'run {run}: no recorded result directory; nothing removed') from None
    try:
        guard.acquire()
        if landing is not None:
            landing.recheck()
        try:
            if line := reconcile(root, guard, release=True, landing=landing):
                print(line)
        except ReservationLive:
            # Its lock was seen held: that ends the run's handling for this pass, in retirement's own words. The
            # lock is never tried again, since one that comes free a moment later proves nothing the reservation's
            # own judgment did not.
            raise Refused(f'{storage.path(root, run)}: run lock is held; nothing removed') from None
        except ReservationHeld as error:
            raise Refused(f'run {run}: reservation held ({error})') from None
        except OSError as error:
            raise Refused(f'run {run}: reservation held ({error})') from None
        # A refusal of the paths themselves keeps its own words, as retirement refused them before.
        return _retire_within(root, run, releasing=releasing, landing=landing)
    finally:
        guard.release()


def _retire_within(root: Root, run: str, *, releasing=False, landing: 'LandingHold | None' = None) -> int:
    where = storage.path(root, run)
    results = runs = scratch = lock = keeps_fd = None
    try:
        if releasing:
            keeps_fd = root.child(KEEPS)
            # Keep can be requested while a run is active. Serialize its validation/publication
            # with release so that it cannot publish a stale note after scratch is removed.
            fcntl.flock(keeps_fd, fcntl.LOCK_EX)
            note = read_json(keeps_fd, run + '.json', root.path / KEEPS / (run + '.json'))
            if not note or note.get('run') != run:
                raise Refused(f'run {run}: not kept by this tool; nothing removed')
        results = root.child(RESULTS, run, create=False)
        try:
            runs = storage.parent(root, run, create=False)
        except FileNotFoundError:
            runs = root.child(RUNS)
        state = read_json(results, 'ownership.json', root.path / RESULTS / run / 'ownership.json')
        try:
            scratch = storage.child(root, run, create=False)
        except FileNotFoundError:
            pass
        if state is None and scratch is not None:
            state = read_json(scratch, 'state.json', where / 'state.json')
        if state is None and scratch is None:
            previous = anchor = None
            try:
                try:
                    previous = root.child(RETIREMENTS, create=False)
                    done = read_json(previous, run + '.json', root.path / RETIREMENTS / (run + '.json'))
                except FileNotFoundError:
                    done = None
                completed = done.get('cleanup', {}) if done and done.get('run') == run else {}
                if completed.get('outcome') == 'complete':
                    for entry in completed.get('sessions', {}).get('entries', []):
                        path = Path(entry['path'])
                        if anchor is not None:
                            os.close(anchor)
                            anchor = None
                        try:
                            anchor = sessions.retired_anchor(root, path.parent)
                        except FileNotFoundError:
                            pass
                        if anchor is not None:
                            try:
                                os.stat(path.name, dir_fd=anchor, follow_symlinks=False)
                            except FileNotFoundError:
                                pass
                            else:
                                raise Refused(f'{path}: recorded retirement is no longer absent; held')
                    for name in ('sessions', 'retirement.json', 'retirement-timeout.json'):
                        try:
                            os.stat(name, dir_fd=results, follow_symlinks=False)
                        except FileNotFoundError:
                            pass
                        else:
                            raise Refused(f'{name}: recovery metadata remains without ownership; held')
                    if releasing:
                        if landing is not None:
                            landing.recheck()
                        owned.unlink_file(keeps_fd, run + '.json', root.path / KEEPS / (run + '.json'))
                    print(f'run {run}: already retired; first result/report/failures retained')
                    return 0
            finally:
                for fd in (anchor, previous):
                    if fd is not None:
                        os.close(fd)
        if not state or state.get('run') != run or not state.get('scratch') or not state.get('owner'):
            raise Refused(f'{where}: no exact recorded run identity and owner; nothing inferred or removed')
        if releasing:
            if note.get('scratch') != state['scratch']:
                raise Refused(f'{where}: keep note and recorded scratch differ; nothing removed')
        elif kept(root, run):
            raise Refused(f'{where}: kept by note; nothing removed')
        first = read_json(results, 'result.json', root.path / RESULTS / run / 'result.json')
        if first is None and scratch is None:
            raise Refused(f'{where}: no first result or scratch evidence; recovery records retained')
        if scratch is not None:
            if identity(os.fstat(scratch)) != state['scratch']:
                raise Refused(f'{where}: run directory identity changed; nothing removed')
            verified = owned._open_exact(runs, run, state['scratch'], where, state['owner'])
            os.close(verified)
            lock = try_lock(scratch)
            if lock is None:
                raise Refused(f'{where}: run lock is held; nothing removed')
        require_gone(state, where)
        record(root, run, state)
        finish_abandoned(root, run, state, scratch_fd=scratch)
        # The result is already durable. A window that opens here keeps that evidence and the scratch.
        if releasing and landing is not None:
            landing.recheck()
        cleanup = retire_run(root, runs, run, state, releasing=releasing, landing=landing)
        retirement_result(root, run, cleanup)  # durable completion before the last recovery record goes
        cleanup = discard_records(root, run, state, cleanup, landing=landing)
        if releasing and cleanup['outcome'] == 'complete':
            # Completion precedes releasing the keep. A partial cleanup retains its note and
            # ownership proof so that the same explicit command can retry it.
            if landing is not None:
                landing.recheck()
            owned.unlink_file(keeps_fd, run + '.json', root.path / KEEPS / (run + '.json'))
        retirement_result(root, run, cleanup)
        action = 'release' if releasing else 'retirement'
        print(f'run {run}: {action} {cleanup["outcome"]} · {where} · '
              f'{root.path / RETIREMENTS / (run + ".json")}')
        if cleanup.get('reason'):
            print(cleanup['reason'])
        return 0 if cleanup['outcome'] == 'complete' else 2
    except OSError as error:
        raise Refused(f'{where}: retirement held ({error}); remaining paths and first result retained') from None
    finally:
        for fd in (lock, scratch, runs, results, keeps_fd):
            if fd not in (None, -1):
                os.close(fd)


def try_lock(fd: int) -> int | None:
    """The run's lock if no process of the run holds it, else None."""
    try:
        lock = os.open('lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return -1  # made before its lock: nothing of it can be running
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise Refused('unverified run lock')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except BlockingIOError:
        os.close(lock)
        return None
    except BaseException:
        os.close(lock)
        raise


def require_gone(state: dict, where: Path) -> None:
    """A reboot, or positive absence of every recorded process, precedes retirement."""
    if state.get('boot') and state['boot'] != procs.boot_id():
        return
    pid, start = state.get('pid'), state.get('pid_start')
    actual_start = procs.start_time(pid) if pid else None
    if pid and (actual_start is not None and actual_start == start or actual_start is None
                and Path(f'/proc/{pid}').exists()):
        raise Refused(f'{where}: recorded runner is live or uninspectable; nothing removed')
    if any(procs.group_members(pgid) or procs.session_groups(pgid) for pgid, _ in state.get('groups', [])):
        raise Refused(f'{where}: recorded group still has live processes; held, never signalled')


class ReservationHeld(Refused):
    """A memory reservation that cannot be released yet, for a reason about the reservation itself (its owner, its
    ending or its scratch). Its run's other handling goes on as it always did; a refusal of the paths themselves (a
    link, a file of another owner) stays the plain refusal it was, with its own words."""


class ReservationLive(ReservationHeld):
    """The run's own lock is held: the run is live, which its ordinary handling already reports."""


def reservation_ending(root, guard, data, states):
    """Positive evidence of an ended controller. A live controller or step vetoes even a result."""
    from .run import EXIT

    run = guard.run
    where = root.path / RESULTS / run
    result = read_json(guard.fd, 'result.json', where / 'result.json')
    try:
        retired = root.child(RETIREMENTS, create=False)
    except FileNotFoundError:
        receipt = None
    else:
        try:
            receipt = read_json(retired, run + '.json', root.path / RETIREMENTS / (run + '.json'))
        finally:
            os.close(retired)
    if any(item is not None and item.get('run') != run for item in [result, receipt, *states]):
        raise ReservationHeld('run identity differs')
    boot = data.get('boot')
    if not isinstance(boot, str) or not boot or any(s.get('boot', boot) != boot for s in states):
        raise ReservationHeld('boot identity missing or inconsistent')
    current = procs.boot_id()
    if not current:
        raise ReservationHeld('cannot read boot identity')
    saved = result.get('working_storage') if result else None
    if saved is not None and any(saved.get(k) != v for k, v in data.items() if k != 'format'):
        raise ReservationHeld('first result names different storage')
    if boot != current:
        if not any(s.get('boot') == boot for s in states) and not (saved and saved.get('boot') == boot):
            raise ReservationHeld('uncorroborated boot identity')
        return 'previous boot'
    legacy = not any(key in data for key in ('pid', 'pid_start', 'pidns'))
    if not legacy and (not data.get('pidns') or data['pidns'] != layout._pid_namespace()):
        raise ReservationHeld('cannot verify PID namespace')
    reason = None
    owner = None
    for source in ([data] if not legacy else []) + states:
        if source is not data and 'pid' not in source and 'pid_start' not in source:
            continue
        pid, start = source.get('pid'), source.get('pid_start')
        if type(pid) is not int or pid <= 0 or not isinstance(start, str) or not start.isdecimal():
            raise ReservationHeld('runner PID or start tick unproved')
        if owner and owner != (pid, start):
            raise ReservationHeld('recorded runner identities disagree')
        if not owner:
            owner = pid, start
            actual = layout._process_lifetime(pid)
            if actual is None or actual[0] in procs.EXITED:
                reason = f'runner {pid} exited'
            elif actual[1] != int(start):
                reason = f'PID {pid} reused'
            else:
                raise ReservationHeld(f'runner {pid} still live')
    for state in states:
        for group, _ in state.get('groups', []):
            if type(group) is not int or group <= 0:
                raise ReservationHeld('unverified step group')
            if procs.group_members(group) or procs.session_groups(group):
                raise ReservationHeld(f'live step in group or session {group}')
    if receipt and receipt.get('cleanup', {}).get('outcome') == 'complete':
        return 'retirement complete'
    if result and result.get('outcome', {}).get('status') in EXIT:
        return 'run finished'
    if legacy:
        raise ReservationHeld('legacy reservation without an ending or verified PID namespace')
    return reason


def reconcile(root, guard, *, release, landing=None):
    """Called under the same run guard as retirement. No session or scratch cleanup here."""
    run = guard.run
    data = storage.record(root, run)
    if data is None or storage.released(root, data):
        return None
    bound = data.get('bound_bytes', storage.BOUND)
    if type(bound) is not int or bound <= 0:
        raise ReservationHeld('invalid reservation bound')
    with ExitStack() as stack:
        state = read_json(guard.fd, 'ownership.json', root.path / RESULTS / run / 'ownership.json')
        states = [] if state is None else [state]
        try:
            fd = storage.child(root, run, create=False)
        except FileNotFoundError:
            pass
        else:
            stack.callback(os.close, fd)
            lock = try_lock(fd)
            if lock is None:
                raise ReservationLive('run lock is held')
            if lock != -1:
                stack.callback(os.close, lock)
            local = read_json(fd, 'state.json', storage.path(root, run) / 'state.json')
            if local is not None and local != state:
                states.append(local)
            if any(s.get('scratch') != identity(os.fstat(fd)) for s in states):
                raise ReservationHeld('scratch identity changed')
            if lock == -1 and states:
                raise ReservationHeld('recorded scratch lacks its run lock')
        try:
            reason = reservation_ending(root, guard, data, states)
        except (ValueError, IndexError, TypeError, AttributeError) as error:
            raise ReservationHeld(f'unverifiable owner or ending ({error})') from None
        if release:
            if landing is not None:
                landing.recheck()
                storage.end_reservation(root, guard, data, reason, before_write=landing.recheck)
            else:
                storage.end_reservation(root, guard, data, reason)
        return f'run {run}: reservation {"released" if release else "releasable"} ({reason})'


def reservations(root, *, release=False, exclude=None, landing=None):
    """Inspect all outstanding promises, taking one nonblocking run guard at a time."""
    errors = {}
    for run in storage.pending(root, errors=errors):
        if run == exclude:
            continue
        try:
            if run in errors:
                raise Refused('invalid or unreadable storage record')
            guard = RunGuard(root, run)
            try:
                guard.acquire()
                if line := reconcile(root, guard, release=release, landing=landing):
                    print(line)
            finally:
                guard.release()
        except LandingRefused:
            raise  # a window stops the command; it is not one reservation left held
        except (Refused, OSError) as error:
            print(f'run {run}: reservation held ({error})')


def recover(root: Root, change: str | None, *, landing: 'LandingHold | None' = None) -> list[str]:
    """Reconcile promises for all runs. Only this change's abandoned runs can have scratch removed."""
    lines = []
    runs_fd = root.child(RUNS)
    try:
        errors = {}
        pending = storage.pending(root, errors=errors)
        lines.extend(errors.values())
        for name in sorted(set(os.listdir(runs_fd)) | set(pending)):
            guard = None
            try:
                run_name(name)
                guard = RunGuard(root, name)
                guard.acquire()
            except (Refused, OSError) as refused:
                if guard is not None:
                    guard.release()
                lines.append(f'run {name}: left alone ({refused})')
                continue
            try:
                if landing is not None:
                    landing.recheck()
                if name in errors:
                    continue
                if name in pending:
                    try:
                        if landing is not None:
                            landing.recheck()
                        if line := reconcile(root, guard, release=True, landing=landing):
                            lines.append(line)
                    except ReservationLive as error:
                        # Its lock was seen held: its promise stays charged and that ends its handling for this pass,
                        # reported as its ordinary handling reports a live run. Its lock is never tried again.
                        lines.append(f'runs/{name}: left alone (reservation held: {error})')
                        lines.append(f'run {name}: live (its lock is held by a run process); left alone')
                        continue
                    except (ReservationHeld, OSError) as error:
                        lines.append(f'runs/{name}: left alone (reservation held: {error})')
                        continue
                    except Refused as error:
                        if isinstance(error, LandingRefused):
                            raise
                        lines.append(f'runs/{name}: left alone ({error})')  # the paths themselves, as before
                        continue
                try:
                    run_name(name)
                    fd = storage.child(root, name, create=False)
                except FileNotFoundError:
                    record_fd = root.child(RESULTS, name, create=False)
                    try:
                        state = read_json(record_fd, "ownership.json", root.path / RESULTS / name / "ownership.json")
                    finally:
                        os.close(record_fd)
                    if state and state.get("change") != change:
                        lines.append(f"run {name}: memory scratch absent; only its own change recovers its records")
                        continue
                    if state:
                        if kept(root, name):
                            lines.append(f"run {name}: kept by note; left alone")
                            continue
                        try:
                            require_gone(state, storage.path(root, name))
                        except Refused as refused:
                            lines.append(f'run {name}: left alone ({refused})')
                            continue
                        finish_abandoned(root, name, state)
                        if landing is not None:
                            landing.recheck()
                        cleanup = retire_run(root, runs_fd, name, state, landing=landing)
                        retirement_result(root, name, cleanup)
                        cleanup = discard_records(root, name, state, cleanup, landing=landing)
                        retirement_result(root, name, cleanup)
                        lines.append(f"run {name}: absent memory scratch retired; cleanup {cleanup['outcome']}")
                    else:
                        lines.append(f"run {name}: no scratch or ownership record; locator left alone")
                    continue
                except Refused as refused:
                    if isinstance(refused, LandingRefused):
                        raise
                    lines.append(f'runs/{name}: left alone ({refused})')
                    continue
                try:
                    state = read_json(fd, 'state.json', storage.path(root, name) / 'state.json')
                    if state is None or state.get('change') != change:
                        owner = 'unknown' if state is None else state.get('change')
                        lines.append(f'run {name} of change {owner} has scratch left; only its own change recovers it')
                        continue
                    if kept(root, name):
                        lines.append(f'run {name}: kept by note; left alone')
                        continue
                    try:
                        lock = try_lock(fd)
                    except Refused as refused:  # an unusual lock: this run is left alone, and recovery goes on
                        lines.append(f'runs/{name}: left alone ({refused})')
                        continue
                    if lock is None:
                        lines.append(f'run {name}: live (its lock is held by a run process); left alone')
                        continue
                    try:
                        try:
                            require_gone(state, storage.path(root, name))
                        except Refused as refused:
                            lines.append(f'run {name}: left alone ({refused})')
                            continue
                        finish_abandoned(root, name, state)
                        record(root, name, state)
                        if landing is not None:
                            landing.recheck()
                        lines.append(f'recovering abandoned run {name} of change {change}: removing '
                                     f'{storage.path(root, name)} {state["scratch"]} and Git admin {state.get("admin")}')
                        cleanup = retire_run(root, runs_fd, name, state, landing=landing)
                        cleanup = discard_records(root, name, state, cleanup, landing=landing)
                        lines.append(f'run {name}: abandoned · cleanup {cleanup["outcome"]} '
                                     f'{cleanup.get("removed", {})} {cleanup.get("reason", "")}'.rstrip())
                    finally:
                        if lock not in (None, -1):
                            os.close(lock)
                finally:
                    os.close(fd)
            finally:
                guard.release()
    finally:
        os.close(runs_fd)
    return lines


def finish_abandoned(root: Root, run: str, state: dict, *, scratch_fd=None) -> None:
    results_fd = root.child(RESULTS, run)
    try:
        result = read_json(results_fd, 'result.json', root.path / RESULTS / run / 'result.json') or {'run': run}
        if result.get('outcome', {}).get('status') not in (None, 'running'):
            return  # its own ending was written; only the scratch removal was interrupted
        scratch = storage.path(root, run)
        console_path = scratch / 'console.txt'
        if scratch_fd is None:
            console = console_path.read_text(encoding='utf-8', errors='replace') if console_path.is_file() else ''
        else:
            try:
                console = evidence.read_owned(scratch_fd, 'console.txt', console_path)
            except FileNotFoundError:
                console = ''
        found = evidence.analyse(scratch / 'evidence', None, parent_fd=scratch_fd)
        found.update(complete=False, counts=dict.fromkeys(evidence.CATEGORIES),
                     causes=['abandoned: the runner ended without writing its ending', *found['causes']])
        result.setdefault('target', {'top': state.get('target'), 'head': state.get('head'), 'tree': None})
        result.setdefault('runner', {})
        result['evidence'] = {key: value for key, value in found.items() if key != 'failures'}
        result['failures'] = report.write_failures(results_fd, found['failures'])
        result['outcome'] = {'status': 'abandoned', 'wrapper_exit': 5, 'pytest_exit': None, 'signal': None,
                             'note': f'recovered {now()}'}
        result['cleanup'] = {'outcome': 'recovery'}
        report.write(results_fd, result, console, found['failures'])
    finally:
        os.close(results_fd)


# -- clean ----------------------------------------------------------------------------------------------------
def landed_patch(project: Path, head: str, main: str, landed) -> dict:
    """Compare *all* net path, mode and blob changes, including binary files."""
    if not landed or any(not re.fullmatch('[0-9a-f]{40}', oid) for oid in landed):
        raise Refused('a static branch needs --landed BASE TIP with full commit ids')
    before, after = landed
    history = gitops.git(project, 'rev-list', '--first-parent', main).splitlines()
    if before not in history or after not in history or history.index(before) <= history.index(after):
        raise Refused('landed range is not in order on first-parent main')
    base = gitops.git(project, 'merge-base', '--all', main, head).strip()
    if base not in history or gitops.git(project, 'rev-list', '--merges', base + '..' + head):
        raise Refused('static work needs a single linear range from main')

    def delta(start, end):
        return gitops.git(project, 'diff-tree', '-r', '--raw', '-z', '--no-abbrev', '--no-renames',
                          '--ignore-submodules=none', start, end)

    patch = delta(base, head)
    if not patch or patch != delta(before, after):
        raise Refused('empty patch or different from the landed change')
    return {'base': base, 'landed': [before, after], 'raw_sha256': hashlib.sha256(os.fsencode(patch)).hexdigest()}


def retired_worktree_removed(data: dict) -> bool:
    """True when retired.removed records this registration's own finished worktree removal.

    perform returns that step only after git worktree remove and the path is gone, as
    {'what': 'worktree ' + path, 'counts': {files, dirs, links, bytes}} with non-negative
    integers. A branch step, a negative count, an empty removed list, or any other shape
    is not that evidence.
    """
    retired = data.get('retired')
    recorded = data.get('worktree')
    if not isinstance(retired, dict) or not isinstance(recorded, str) or not recorded:
        return False
    removed = retired.get('removed')
    if not isinstance(removed, list):
        return False
    expected = 'worktree ' + recorded
    for item in removed:
        if not isinstance(item, dict) or item.get('what') != expected:
            continue
        counts = item.get('counts')
        # bool is an int. A real measure's counts are plain non-negative integers.
        values = [counts.get(key) for key in ('files', 'dirs', 'links', 'bytes')] if isinstance(counts, dict) else ()
        if values and all(type(value) is int and value >= 0 for value in values):
            return True
    return False


def reservation_blocks(root: Root, run: str, errors: dict) -> bool:
    """True unless this pending run is released and its scratch is proved absent.

    The release reading is storage.released, the same one reservations uses. Absence is
    storage.child(root, run, create=False) raising FileNotFoundError, including a previous
    boot. A read error, a record that is not positively released, an active run, scratch
    that is present, and any unproved ending still block. Nothing is deleted or released.
    """
    if run in errors:
        return True
    try:
        data = storage.record(root, run)
    except (Refused, OSError):
        return True
    if not data:
        return True
    try:
        ended = storage.released(root, data)
    except (Refused, OSError):
        return True
    if not ended or run_active(root, run):
        return True
    try:
        fd = storage.child(root, run, create=False)
    except FileNotFoundError:
        return False
    except (Refused, OSError):
        return True
    os.close(fd)
    return True


def require_unregistered(root: Root, changes: int, path: Path, ident: list) -> None:
    name = path.name
    for file in os.listdir(changes):
        data = read_json(changes, file, root.path / CHANGES / file, limit=16 << 20)
        if not data or not isinstance(data.get('change'), str):
            raise Refused('unknown change record')
        plain = change_file(data['change'])
        journal = file.endswith('.clean.json')
        named = (file in (name + '.json', name + '.clean.json')
                 or name in (data['change'], data.get('branch')))
        same_path = data.get('worktree') == str(path)
        same_identity = data.get('worktree_identity') == ident
        # A later directory can reuse a removed worktree's device, inode and uid. Only that
        # identity, on a different registration file whose retired field records the removal,
        # is not this worktree. Any other file, the same name, path or journal, a live record,
        # and a retirement that does not record the removal still refuse.
        identity_only = (same_identity and not named and not same_path and not journal
                         and file == plain + '.json')
        if (named or same_path or same_identity) and not (
                identity_only and retired_worktree_removed(data)):
            raise Refused('existing registration or journal for this worktree')
        if file != plain + '.clean.json' and not (
                isinstance(data.get('worktree'), str) and isinstance(data.get('worktree_identity'), list)):
            raise Refused('cannot exclude a registration')
    # All slots are held, including for detached runs which never register.
    # Disk scratch still blocks. A storage record blocks only while it is outstanding:
    # pending lists released reservations too, and those are not this worktree's runs.
    runs = root.child(RUNS)
    try:
        errors = {}
        pending = storage.pending(root, errors=errors)
        if os.listdir(runs) or any(reservation_blocks(root, run, errors) for run in pending):
            raise Refused('outstanding run scratch or reservation')
    finally:
        os.close(runs)


def unregistered_plan(root: Root, changes: int, args) -> dict:
    project, name, head = root.project, args.change, args.unregistered
    if change_file(name) != name or name == 'main' or not re.fullmatch('[0-9a-f]{40}', head):
        raise Refused('name one direct work/ child and its full commit id')
    path = project / 'work' / name
    if path.resolve() != path or Path.cwd() != project:
        raise Refused('use the primary checkout and a plain worktree path')
    target = gitops.resolve(path)
    entry = gitops.worktrees(project).get(path, {})
    if (target.project != project or target.top != path or target.head != head or entry.get('HEAD') != head
            or 'locked' in entry or 'prunable' in entry):
        raise Refused('worktree identity or head unproved')
    ident = identity(path.lstat())
    admin = Path(gitops.git(path, 'rev-parse', '--absolute-git-dir').strip())
    if (admin.parent != project / '.git' / 'worktrees' or admin.resolve() != admin
            or not points_to(admin, path) or not stat.S_ISREG((path / '.git').lstat().st_mode)
            or any(os.path.lexists(admin / state) for state in (
                'rebase-apply', 'rebase-merge', 'sequencer', 'MERGE_HEAD', 'CHERRY_PICK_HEAD',
                'REVERT_HEAD', 'BISECT_START', 'index.lock', 'HEAD.lock'))):
        raise Refused('worktree administration unproved or busy')
    require_unregistered(root, changes, path, ident)
    main = gitops.git(project, 'rev-parse', '--verify', gitops.MAIN).strip()
    if target.branch is None:
        if (args.landed or not entry.get('detached') or 'branch' in entry
                or not gitops.ok(project, 'merge-base', '--is-ancestor', head, main)):
            raise Refused('detached worktree must be an ancestor of main without --landed')
        proof = {'ancestor': True}
    else:
        if target.branch != name or entry.get('branch') != 'refs/heads/' + name:
            raise Refused('worktree must be on its own matching static branch')
        proof = landed_patch(project, head, main, args.landed)
    # Same bytecode record as the registered path, status still on the pinned configuration.
    # A submodule, a tracked difference, an empty ignored work directory, or any other Git-visible
    # material still refuses.
    caches = worktree_bytecode(path, ident, config=gitops.PINNED_CONFIG)
    if gitops.gitlinks(path, head) or gitops.tracked_manifest(path, head)['differ']:
        raise Refused('unregistered worktree must be clean, including ignored files')
    return {'path': str(path), 'identity': ident, 'admin': str(admin), 'admin_identity': identity(admin.lstat()),
            'head': head, 'tree': target.tree, 'branch': target.branch,
            'main': main, 'proof': proof, 'bytecode': caches}


LANDING_SITE = Path('work') / 'builder-site.json'


def _stamp(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _site_facts(path: Path, raw: bytes) -> dict:
    """The builder site shape, named as this command's landing site, plus a usable window path."""
    try:
        data = builder_checks.decode(raw)
    except ValueError:
        raise LandingRefused(f'{path}: landing site cannot be read') from None
    except builder_checks.SiteShape:
        raise LandingRefused(f'{path}: landing site must name every site fact: '
                             + ', '.join(builder_checks.KEYS)) from None
    window = data['landing_window']
    if '\0' in window or not Path(window).is_absolute():
        raise LandingRefused(f'{path}: landing window must be an absolute path')
    return data


def read_landing(project: Path):
    """One read of the project's landing site. ``None`` when the path is absent (a standalone project)."""
    path = project / LANDING_SITE
    try:
        link = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise LandingRefused(f'{path}: landing site cannot be read ({error.strerror})') from None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as error:
        raise LandingRefused(f'{path}: landing site cannot be read ({error.strerror})') from None
    try:
        try:
            info = os.fstat(fd)
        except OSError as error:
            raise LandingRefused(f'{path}: landing site cannot be read ({error.strerror})') from None
        if not stat.S_ISREG(info.st_mode):
            raise LandingRefused(f'{path}: landing site cannot be read')
        raw = bytearray()
        try:
            while block := os.read(fd, 65536):
                raw += block
        except OSError as error:
            raise LandingRefused(f'{path}: landing site cannot be read ({error.strerror})') from None
    finally:
        os.close(fd)
    return _stamp(link), _stamp(info), bytes(raw), _site_facts(path, bytes(raw))


def _marker(path: str) -> tuple[str, tuple | None]:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return path, None
    except OSError as error:
        raise LandingRefused(f'{path}: landing window cannot be read ({error.strerror})') from None
    return path, _stamp(info)


class LandingHold:
    """The landing site and marker as ``clean``, ``keep`` or ``release`` saw them at entry.

    Checked again on the changes lock, immediately before a drop or an unregistered journal, immediately
    before the empty registered journal, and immediately before each removal or keep note. Recovery and
    release check again under the run guard, after the abandoned result is written, after services stop,
    after scratch is measured and before it is deleted, after a session's servers are retired and before
    that session is removed, before Git admin is removed, and after session metadata is dropped. Ownership
    is unlinked only after storage discard has passed its lock. A reservation is checked again under its run
    guard, and again after its lock is held, before it is ended or discarded. A missing site stays a
    standalone project only while it is still missing. ``clean --signing`` may remove while the marker it saw
    is still the same file; keep and release have no such route.
    """

    def __init__(self, project: Path, observed, *, allowed: bool):
        self.project = project
        self.observed = observed
        self.allowed = allowed

    @classmethod
    def enter(cls, project: Path, *, signing: bool) -> 'LandingHold':
        path = project / LANDING_SITE
        observed = read_landing(project)
        if observed is None:
            if signing:
                raise LandingRefused(f'{path}: clean --signing needs the landing site')
            return cls(project, None, allowed=False)
        _link, _followed, _raw, facts = observed
        allowed = False
        if signing:
            seat = os.environ.get('QD_SEAT')
            if not isinstance(seat, str) or not seat or seat not in facts['signing_seats']:
                raise LandingRefused(f'{path}: clean --signing is only for a seat named by the landing site')
            allowed = True
        marker, stamp = _marker(facts['landing_window'])
        if stamp is not None and not allowed:
            raise LandingRefused(f'{marker}: a landing window is open')
        return cls(project, (*observed[:3], marker, stamp), allowed=allowed)

    def recheck(self) -> None:
        path = self.project / LANDING_SITE
        observed = read_landing(self.project)
        if self.observed is None:
            if observed is not None:
                raise LandingRefused(f'{path}: landing site changed since entry')
            return
        if observed is None:
            raise LandingRefused(f'{path}: landing site changed since entry')
        link, followed, raw, facts = observed
        old_link, old_followed, old_raw, old_marker, old_stamp = self.observed
        if (link, followed, raw) != (old_link, old_followed, old_raw):
            raise LandingRefused(f'{path}: landing site changed since entry')
        marker, stamp = _marker(facts['landing_window'])
        if marker != old_marker:
            raise LandingRefused(f'{path}: landing site changed since entry')
        if stamp == old_stamp:
            # A window already open at entry stays open only for the signing clean that was allowed through it.
            if stamp is not None and not self.allowed:
                raise LandingRefused(f'{marker}: a landing window is open')
            return
        if stamp is not None and old_stamp is None:
            raise LandingRefused(f'{marker}: a landing window is open')
        raise LandingRefused(f'{marker}: landing window changed since entry')


def clean_unregistered(root: Root, changes: int, args, landing: LandingHold) -> int:
    """Under all test slots and the registration lock. Never drop a ref or recover scratch."""
    if args.drop or args.reason is not None:
        raise Refused('no drop or reason for an unregistered worktree')
    try:
        plan = unregistered_plan(root, changes, args)
        journals = root.child(RETIREMENTS)
        try:
            name = f'worktree-{args.change}-{args.unregistered}-{time.time_ns()}.json'
            intent = {'plan': plan, 'started': now(), 'seat': os.environ.get('QD_SEAT'),
                      'uninspectable_processes_not_participants': unused_worktree(Path(plan['path']))}
            landing.recheck()
            write_json(journals, name, intent)
            if unregistered_plan(root, changes, args) != plan:
                raise Refused('worktree or landing changed during clean')
            final_count = unused_worktree(Path(plan['path']))
            require_recorded_bytecode(Path(plan['path']), plan['identity'], plan['bytecode'],
                                      config=gitops.PINNED_CONFIG)
            landing.recheck()
            gitops.git(root.project, 'worktree', 'remove', plan['path'], config=gitops.PINNED_CONFIG)
            if os.path.lexists(plan['path']) or Path(plan['path']) in gitops.worktrees(root.project):
                raise Refused('worktree removal incomplete')
            write_json(journals, name, {**intent, 'removed': now(),
                                        'final_uninspectable_processes_not_participants': final_count})
            print(f"removed worktree {plan['path']} at {plan['head']} · {root.path / RETIREMENTS / name}")
        finally:
            os.close(journals)
    except OSError as error:
        raise Refused(f'unregistered worktree retirement incomplete: {error}') from None
    return 0


def clean(args) -> int:
    explicit = getattr(args, 'unregistered', None) is not None
    if getattr(args, 'landed', None) and not explicit:
        raise Refused('--landed needs --unregistered HEAD')
    project = gitops.resolve(Path.cwd()).project
    landing = LandingHold.enter(project, signing=bool(getattr(args, 'signing', False)))
    root = Root(project, create=False)
    slot = Slot(root)
    try:
        slot.acquire({'verb': 'clean', 'change': args.change, 'seat': os.environ.get('QD_SEAT')}, args.wait,
                     count=layout.SLOT_COUNT if explicit else 1)
        return clean_within(root, args, landing)
    finally:
        slot.release()
        root.close()


def clean_within(root: Root, args, landing: LandingHold) -> int:
    change, project = args.change, root.project
    changes_fd = root.child(CHANGES)
    name = change_file(change)
    try:
        fcntl.flock(changes_fd, fcntl.LOCK_EX)  # exclude registration while this change is retired
        landing.recheck()
        if getattr(args, 'unregistered', None) is not None:
            return clean_unregistered(root, changes_fd, args, landing)
        data = read_json(changes_fd, name + '.json', root.path / CHANGES / (name + '.json'))
        if data is None:
            raise Refused(f'change {change} is not registered (no run of it was made by this tool); nothing touched')
        if data.get('retired'):
            landing.recheck()
            reservations(root, release=True, landing=landing)
            print(f'change {change} was already retired {data["retired"]["at"]}; nothing to do')
            return 0
        branch, worktree = data['branch'], Path(data['worktree'])
        if branch == 'main' or worktree == project:
            raise Refused('main and the project checkout are never cleaned')
        for line in recover(root, change, landing=landing):
            print(line)
        leftover = [run['run'] for run in data['runs'] if run_active(root, run['run']) or ((storage.path(root, run['run'])).exists()
                    and not kept(root, run['run']))]
        if leftover:
            raise Refused(f'runs {leftover} of {change} still have scratch (live or held); nothing more touched')
        tip = gitops.git(project, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}', check=False).strip() or None
        merged = tip is not None and gitops.ok(project, 'merge-base', '--is-ancestor', tip, gitops.MAIN)
        drop = data.get('drop')
        if args.drop:
            if not args.reason:
                raise Refused('--drop needs --reason TEXT: why this unmerged work is discarded')
            if drop and drop['tip'] != tip:
                raise Refused(f'a drop of {change} was recorded at tip {drop["tip"]}; the branch is now {tip}; '
                              'new work since the drop: nothing touched')
            if not drop:
                landing.recheck()
                drop = {'tip': tip, 'reason': args.reason, 'at': now(), 'seat': os.environ.get('QD_SEAT')}
                data['drop'] = drop
                # A refusal above records nothing, so a later clean cannot treat the branch as already dropped.
                write_json(changes_fd, name + '.json', data)
        elif not merged and tip is not None:
            if not drop or drop['tip'] != tip:
                raise Refused(f'branch {branch} at {tip} is not merged into main; discarding it takes '
                              '--drop --reason TEXT; nothing touched')
        plan = eligible(project, worktree, data, branch, tip)
        journal = name + '.clean.json'
        landing.recheck()
        write_json(changes_fd, journal, {'change': change, 'started': now(), 'plan': plan, 'drop': drop,
                                         'merged': merged, 'done': []})
        print(f'cleaning {change}: ' + '; '.join(step['what'] for step in plan) if plan else
              f'cleaning {change}: worktree and branch already gone')
        done = []
        for step in plan:
            done.append(perform(project, step, drop, landing=landing))
            write_json(changes_fd, journal, {'change': change, 'started': now(), 'plan': plan, 'drop': drop,
                                             'merged': merged, 'done': done})
        data['retired'] = {'at': now(), 'merged': merged, 'dropped': bool(drop), 'removed': done}
        write_json(changes_fd, name + '.json', data)
        kept_runs = [run['run'] for run in data['runs'] if kept(root, run['run'])]
        for item in done:
            print(f'removed {item["what"]}: {item.get("counts", "")}'.rstrip(': '))
        print(f'change {change} retired · {len(data["runs"])} result(s) and report(s) kept under '
              f'{root.path / RESULTS} · ' + (f'kept scratch of runs {kept_runs} remains' if kept_runs
                                             else 'no kept scratch'))
        return 0
    finally:
        os.close(changes_fd)


@contextmanager
def open_directories(path: Path, parent_fd: int | None = None):
    """Open each component as a directory without following links."""
    with ExitStack() as stack:
        fd = parent_fd
        for part in path.parts:
            fd = os.open(part, DIRECTORY, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def bytecode_stamp(info: os.stat_result) -> list:
    return [*identity(info), info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def cache_contents(worktree_fd: int, path: Path) -> dict[str, list]:
    with open_directories(path, worktree_fd) as fd:
        directory = bytecode_stamp(os.fstat(fd))
        entries = {str(path): directory}
        for name in sorted(os.listdir(fd)):
            leaf = path / name
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError as error:
                raise Refused(f'{leaf}: cannot inspect ({error.strerror})') from None
            if leaf.suffix != '.pyc' or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Refused(f'{leaf}: expected a regular .pyc file without links')
            entries[str(leaf)] = bytecode_stamp(info)
        with open_directories(path, worktree_fd) as current:
            if bytecode_stamp(os.fstat(current)) != directory:
                raise Refused(f'{path}: cache directory changed while inspecting it')
        return entries


def worktree_bytecode(worktree: Path, expected: list, *, config: tuple = ()) -> dict[str, list]:
    """Record the exact ignored bytecode entries and refuse other Git-visible material."""
    try:
        with open_directories(worktree) as fd:
            if identity(os.fstat(fd)) != expected:
                raise Refused(f'{worktree} is not the registered worktree (replaced or a link); nothing touched')
            caches, refused = {}, []
            for code, name in gitops.status(worktree, config=config):
                path = Path(name)
                if (code != '!!' or not name.endswith('/') or path.name != '__pycache__'
                        or path.is_absolute() or '..' in path.parts):
                    refused.append(f'{code} {name}')
                    continue
                try:
                    caches.update(cache_contents(fd, path))
                except Refused as error:
                    refused.append(f'{code} {name}: {error}')
                except OSError as error:
                    refused.append(f'{code} {name}: cannot inspect ({error.strerror})')
            if refused:
                shown = '\n  '.join(refused[:30])
                raise Refused(f'{worktree} holds material the tool did not record (modified, untracked or ignored); '
                              f'its owner removes it or commits it first; nothing touched:\n  {shown}')
            with open_directories(worktree) as current:
                if identity(os.fstat(current)) != expected:
                    raise Refused(f'{worktree} is not the registered worktree (replaced or a link); nothing touched')
            return caches
    except OSError as error:
        raise Refused(f'{worktree} cannot be opened as the registered worktree ({error.strerror}); '
                      'nothing touched') from None


def require_recorded_bytecode(worktree: Path, expected: list, planned: dict, *, config: tuple = ()) -> None:
    """Recheck the worktree identity and bytecode metadata immediately before removal."""
    current = worktree_bytecode(worktree, expected, config=config)
    if current != planned:
        changed = next(path for path in sorted(current.keys() | planned.keys())
                       if current.get(path) != planned.get(path))
        raise Refused(f'{worktree / changed}: ignored bytecode cache changed during clean; nothing touched')


def unused_worktree(worktree: Path) -> int:
    users, uninspectable = procs.users_of(worktree)
    if users:
        raise Refused(f'{worktree} is in use by {users}; nothing touched')
    return uninspectable


def eligible(project: Path, worktree: Path, data: dict, branch: str, tip: str | None) -> list[dict]:
    """Plan removal of the verified worktree and branch. A resumed clean may find either already gone."""
    plan = []
    if os.path.lexists(worktree):
        if identity(os.lstat(worktree)) != data['worktree_identity']:
            raise Refused(f'{worktree} is not the registered worktree (replaced or a link); nothing touched')
        listed = gitops.worktrees(project).get(worktree)
        if listed is None or listed.get('branch') != f'refs/heads/{branch}':
            raise Refused(f'{worktree} is not a Git worktree on {branch}; nothing touched')
        caches = worktree_bytecode(worktree, data['worktree_identity'])
        uninspectable = unused_worktree(worktree)
        parent = os.open(worktree.parent, DIRECTORY)
        try:
            counts = owned.measure(parent, worktree.name, data['worktree_identity'], worktree).as_dict()
        finally:
            os.close(parent)
        plan.append({'what': f'worktree {worktree}', 'kind': 'worktree', 'path': str(worktree), 'counts': counts,
                     'identity': data['worktree_identity'], 'bytecode': caches,
                     'uninspectable_processes_not_participants': uninspectable})
    if tip is not None:
        plan.append({'what': f'branch {branch} at {tip}', 'kind': 'branch', 'branch': branch, 'tip': tip})
    return plan


def perform(project: Path, step: dict, drop: dict | None, *, landing: LandingHold | None = None) -> dict:
    if step['kind'] == 'worktree':
        worktree = Path(step['path'])
        unused_worktree(worktree)
        require_recorded_bytecode(worktree, step['identity'], step['bytecode'])
        if landing is not None:
            landing.recheck()
        # Git removes the validated caches with the worktree and still checks tracked and untracked changes.
        gitops.git(project, 'worktree', 'remove', step['path'])
        if os.path.lexists(step['path']):
            raise Refused(f'{step["path"]} remains after git worktree remove')
        return {'what': step['what'], 'counts': step['counts']}
    tip = gitops.git(project, 'rev-parse', '--verify', f'refs/heads/{step["branch"]}').strip()
    if tip != step['tip']:
        raise Refused(f'branch {step["branch"]} moved to {tip} during clean; left alone')
    if drop:
        if drop['tip'] != tip:
            raise Refused(f'branch {step["branch"]} is not at the recorded drop tip {drop["tip"]}; left alone')
        if landing is not None:
            landing.recheck()
        gitops.git(project, 'branch', '-D', step['branch'])
        return {'what': step['what'], 'counts': f'dropped; restore with `git branch {step["branch"]} {tip}` '
                                                 'while the commit exists'}
    if landing is not None:
        landing.recheck()
    gitops.git(project, 'branch', '-d', step['branch'])
    return {'what': step['what'], 'counts': 'merged'}


# -- keep -----------------------------------------------------------------------------------------------------
def keep(args) -> int:
    run = run_name(args.run)
    if not args.reason or not args.reason.strip():
        raise Refused('keep needs --reason TEXT')
    project = gitops.resolve(Path.cwd()).project
    landing = LandingHold.enter(project, signing=False)
    root = Root(project, create=False)
    keeps_fd = None
    try:
        keeps_fd = root.child(KEEPS)
        fcntl.flock(keeps_fd, fcntl.LOCK_EX)
        try:
            fd = storage.child(root, run, create=False)
        except FileNotFoundError:
            raise Refused(f'run {run} has no scratch left to keep; its result, report and failure output are '
                          'always retained') from None
        except Refused as error:
            raise Refused(f'run {run}: its scratch could not be reopened, so nothing was kept: {error}') from None
        try:
            state = read_json(fd, 'state.json', storage.path(root, run) / 'state.json')
            if state is None or identity(os.fstat(fd)) != state['scratch']:
                raise Refused(f'run {run}: scratch identity unrecorded or changed; nothing kept')
        finally:
            os.close(fd)
        landing.recheck()
        write_json(keeps_fd, run + '.json', {'run': run, 'change': state.get('change'), 'reason': args.reason,
                                         'at': now(), 'seat': os.environ.get('QD_SEAT'),
                                         'scratch': state['scratch']})
        print(f'kept run {run} scratch at {storage.path(root, run)}: {args.reason} · its end and its change\'s clean '
              'leave it; the note is ' + str(root.path / KEEPS / (run + '.json')))
        return 0
    finally:
        if keeps_fd is not None:
            os.close(keeps_fd)
        root.close()
