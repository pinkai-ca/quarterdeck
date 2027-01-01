"""``testrun.py run``: one run of a clean committed target, in fresh owned scratch, with a fixed ending.

Bounds: setup has its own 600 s, the wait for a slot not counted; ``--timeout`` bounds pytest alone, from its start;
``--wait`` alone bounds the wait for a slot.

Stages: refuse a dirty target; hold the selected slots; recover this change's abandoned runs; make the run folder and
its lock; check out the exact commit detached; make a venv on the ordinary ``python3`` with the system's
read-only test tools; install the checkout editable with no index; prove the imports; compile the run's own
code and make its package folders read-only; run pytest in its own session with the evidence plugin; then
analyse, write the result, the report and every failure, and remove everything else.
"""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
from functools import partial
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from . import builder_checks, clean, declared, environment, evidence, gitops, jail, owned, procs, quiet, report, resources, schedule, scratch as storage, services, sessions, socket_paths, socket_roots, standing, usersite
from .layout import PLAIN_TEMP, RESULTS, RUNS, RUN_SOCKETS, SOCKETS, Refused, Root, RunGuard, Slot, git_environment, identity, remove_empty_run, reserve_run_id, write_json

GRACE = 15.0
STAMP_CLOCK = time.monotonic_ns  # bound at import: a stand-in for this module's time never reaches a stamp
SETUP_SECONDS = 600.0  # setup's own bound, the slot wait not counted; --timeout bounds pytest alone
FINALIZATION_SECONDS = 60.0
EMERGENCY_SECONDS = 5.0
FINALIZATION_EXIT = 7
EXIT = {'passed': 0, 'failed': 1, 'refused': 2, 'timeout': 3, 'interrupted': 4, 'stopped': 4, 'incomplete': 5,
        'abandoned': 5, 'no-tests': 5, 'held': 6}
CLEANUP_HELD = EXIT['held']
PREFLIGHT = r'''
import importlib.util, json, sys, sysconfig
# Match pytest's checkout-root import path while still requiring project code to resolve under src.
sys.path.insert(0, sys.argv[1])
out = {"python": sys.version.split()[0], "executable": sys.executable, "prefix": sys.prefix,
       "base_prefix": sys.base_prefix, "purelib": sysconfig.get_path("purelib"), "imports": {}}
for name in ("pytest", "xdist", "execnet", "pip", "setuptools"):
    try:
        module = __import__(name)
        out[name] = {"version": getattr(module, "__version__", None), "file": module.__file__}
    except ImportError:
        out[name] = None
for name in sys.argv[2:]:
    out["imports"][name] = __import__(name).__file__
tests_spec = importlib.util.find_spec("tests")
if tests_spec is None:
    out["tests_import"] = {"form": "absent", "file": None, "paths": None, "spec_origin": None}
else:
    tests = __import__("tests")
    spec = getattr(tests, "__spec__", None)
    file = getattr(tests, "__file__", None)
    paths = getattr(tests, "__path__", None)
    origin = getattr(spec, "origin", None)
    form = "unknown"
    if spec is not None and spec.submodule_search_locations is not None:
        if file is None and origin is None:
            form = "namespace"
        elif isinstance(file, str) and isinstance(origin, str):
            form = "regular"
    out["tests_import"] = {"form": form, "file": file,
                           "paths": list(paths) if paths is not None else None, "spec_origin": origin}
print(json.dumps(out))
'''


class Stop(Exception):
    """A signal or the time limit ended the run."""


class FinalizationTimeout(BaseException):
    """Escape cleanup error handlers; the remaining scratch and first result must stay."""


def selection(args, top: Path, *, head: str | None = None) -> dict:
    """Resolve a lane, including source readers when given the target's committed revision."""
    quiet.validate(args)
    targets = list(args.targets)
    lane = getattr(args, 'lane', None)
    claude = bool(getattr(args, 'claude_standing', False))
    seat = getattr(args, 'claude_seat', True)  # the Runner reads it from the environment (standing.on_claude)
    if claude and not seat:
        raise Refused(f'--claude-standing {standing.CLAUDE_ONLY_NAMED}')
    if lane is not None and targets:
        raise Refused('--fast and --whole cannot be combined with named targets')
    name = 'targets' if targets else (lane or 'fast')
    if name not in ('fast', 'whole', 'targets'):
        raise Refused('the test selection must be fast, whole or named targets')
    reason = None
    if name == 'fast':
        targets = [path for path in standing.FAST_DIRS if (top / path).exists()]
        if not targets:
            name, reason = 'whole', 'no tests/unit or tests/contract'
            # The old project-wide pytest discovery, including projects with tests at their root.
    elif name == 'whole':
        if claude:
            raise Refused('--claude-standing is for fast and named runs; --whole already takes every test')
        targets = ['tests']
    maximum = 16 if name == 'fast' else 8
    workers = maximum if args.workers is None else args.workers
    if not 0 <= workers <= maximum:
        raise Refused(f'-n takes 0 to {maximum} workers for {name}')
    absent = []
    inspected = None
    if name != 'whole':
        if head:
            from .selection_preview import focused_readers
            inspected = focused_readers(top, head)
        targets, absent = standing.expand(top, targets, claude=claude, inspected=inspected['files'] if inspected else ())
    if getattr(args, 'verb', None) == 'map':
        if args.action not in ('baseline', 'measure') or targets != ['tests'] or lane != 'whole':
            raise Refused('a source comparison needs an explicit whole run')
        name = 'map-' + args.action
    selected = {'name': name, 'targets': targets, 'workers': workers, 'slots': 2 if name == 'fast' else 1}
    if excluded := standing.claude_only_excluded(top, targets, claude=seat):
        selected['excluded'] = excluded  # ignored by pytest_argv: never collected on a run from another program
    if absent:
        selected['standing_absent'] = absent
    if inspected and (inspected['files'] or inspected['warnings']):
        selected['inspected'] = inspected
    if reason:
        selected['reason'] = reason
    return selected


def claude_standing(args, top: Path, selected: dict) -> dict | None:
    """The receipt's record of the Claude-only standing files, by the run's own selectors (standing.claude_coverage);
    None for a project with neither standing set, as before. Paths and kinds only."""
    if not any((top / path).is_file() for path in standing.FILES + standing.SERVICE_CHANGED + standing.CLAUDE_ONLY):
        return None
    if selected['name'] == 'targets':
        requested = list(args.targets)  # the selectors as given, before the standing files were added
    elif selected['name'] == 'fast':
        requested = [path for path in standing.FAST_DIRS if (top / path).exists()]
    else:
        requested = []
    return standing.claude_coverage(top, requested, included=bool(getattr(args, 'claude_standing', False)),
                                    whole=selected['name'] in ('whole', 'map-baseline', 'map-measure'),
                                    excluded=selected.get('excluded', ()))


class Runner:
    def __init__(self, args, runner_files: list[Path]):
        self.args = args
        self.ci_layout = getattr(args, 'ci_layout', False)
        self.declared = getattr(args, 'declared_packages', False)
        if self.declared and (args.verb != 'run' or args.jail or self.ci_layout or args.quiet_machine):
            raise Refused('--declared-packages requires an ordinary run')
        self.selection = None  # resolve only once the run's target project is known
        self.claude_standing = None  # the Claude-only standing files' record, with the selection
        self.runner_files = runner_files
        self.signal = None
        self.timed_out = False
        self.deadline = None  # the bound now running: setup's, then pytest's from its start
        self.limit = None  # what that bound is called when it ends the run
        self.armed = False  # inside time_limit: its alarm is the running bound's
        self.console = None
        self.last_exit = None
        self.started = time.time()
        self.trial = None
        self.monitor = None
        self.storage_refused = False
        self.disk_watch = None  # a builder's run only (--builder-checks), from its admission
        self.disk_stopped = False
        self.listed = None  # what the jail holds, once the run checkout exists
        self.pin = None  # recorded git directories for outer git after the first target-code step
        self.common_dir = None  # the project's git common directory, taken at worktree add
        self.submodule_paths = ()  # gitlinks in the target commit; a jailed run refuses these before checkout

    def jailed(self, argv, cwd):
        """A step that runs the target's code: inside the jail when --jail was given, else as it is."""
        if not getattr(self.args, 'jail', False):
            return argv
        if self.listed is None:
            raise Refused('the jail was asked for before the run checkout existed')
        return jail.argv(argv, env=self.env, cwd=cwd, listed=self.listed)

    # -- signals and process groups -------------------------------------------------------------------------
    def on_signal(self, number, frame):
        self.signal = number

    def on_timeout(self, number, frame):
        self.timed_out = True
        raise Stop(self.limit)

    def bound(self, seconds, limit):
        """Start a bound: the deadline every check reads and, inside time_limit, its alarm too."""
        self.deadline, self.limit = time.monotonic() + seconds, limit
        if self.armed:
            signal.setitimer(signal.ITIMER_REAL, seconds)

    @contextmanager
    def alarm(self, seconds, handler):
        """Main-thread budget; restore the caller's signal policy on every exit."""
        old_handler = signal.getsignal(signal.SIGALRM)
        old_timer = signal.getitimer(signal.ITIMER_REAL)
        started = time.monotonic()
        signal.signal(signal.SIGALRM, handler)
        try:
            signal.setitimer(signal.ITIMER_REAL, seconds)
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_handler)
            if old_timer[0]:
                signal.setitimer(signal.ITIMER_REAL, max(0.000001, old_timer[0] - (time.monotonic() - started)),
                                 old_timer[1])

    @contextmanager
    def time_limit(self):
        """The running bound, setup's or pytest's, as an alarm; interrupted steps retain their bounded stop grace."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.on_timeout(signal.SIGALRM, None)
        with self.alarm(remaining, self.on_timeout):
            self.armed = True
            try:
                yield
            finally:
                self.armed = False

    def on_finalization_timeout(self, number, frame):
        raise FinalizationTimeout

    def check(self):
        if self.monitor is not None:
            try:
                self.monitor.check()
            except Refused:
                self.storage_refused = True
                raise
        if self.disk_watch is not None and (stopped := self.disk_watch.check()):
            self.disk_stopped = True
            raise Stop(stopped)
        if self.signal is not None:
            raise Stop(f'signal {self.signal}')
        if self.deadline is not None and time.monotonic() > self.deadline:
            self.timed_out = True
            raise Stop(self.limit)

    # A step's leader is held by a handle and never collected until its session's sweep has ended: while it is
    # uncollected its number, and so its session's, is no other process's. Every member is signalled through its own
    # handle, read again in that session once held. If the leader is no longer this run's uncollected child, nothing is
    # signalled: what is left is reported and the run is kept.

    @staticmethod
    def ended(process, handle) -> bool:
        """Whether the step's leader has exited, without collecting it. Raises Refused once it is no longer held."""
        try:
            return os.waitid(os.P_PIDFD, handle, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        except ChildProcessError:
            raise Refused('a step\'s leader was collected elsewhere: its session is unproved; held, nothing signalled') from None

    def signal_session(self, process, handle, number) -> None:
        """Signal every member of the step's own session that can be held, by its handle. One that can't be held is
        not signalled and stays alive: who has ended is read from the session, never from the handles opened."""
        self.ended(process, handle)  # still held, uncollected: the session's number is still this step's
        held = procs.held_members(process.pid)
        try:
            for each in held.values():
                procs.send(each, number)
        finally:
            for each in held.values():
                os.close(each)

    def stop_group(self, process, handle):
        """Wait for the whole step session, even when its shell has already exited."""
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
            if not procs.session_members(process.pid):
                return
            self.signal_session(process, handle, number)
            deadline = time.monotonic() + GRACE
            while procs.session_members(process.pid) and time.monotonic() < deadline:
                time.sleep(.05)
        if procs.session_members(process.pid):
            raise Refused('stopped step still has live session members; retained for recovery')

    def sweep(self, process, handle) -> int:
        """Members left in a finished step's own session: ours by its held, uncollected leader (its session, this boot,
        the run lock held); terminated, then killed. Returns how many there were."""
        left = len(procs.session_members(process.pid))
        if left:
            for number in (signal.SIGTERM, signal.SIGKILL):
                self.signal_session(process, handle, number)
                deadline = time.monotonic() + 5
                while procs.session_members(process.pid) and time.monotonic() < deadline:
                    time.sleep(0.1)
                if not procs.session_members(process.pid):
                    break
            if procs.session_members(process.pid):  # a run with live members never looks finished
                raise Refused('a finished step still has live session members; retained for recovery')
        return left

    @staticmethod
    def end_unheld(process):
        """A step with no handle on it: ended through this Popen's own child, not yet collected, so its number is still
        its own. Its session is not proved ended, so the run is held."""
        if process.returncode is None:
            process.kill()
            process.wait()

    def execute(self, argv, *, env, cwd, title, jailed=False):
        """One step in its own session, its output appended to the console, the run lock inherited."""
        if jailed:
            argv = self.jailed(argv, cwd)
        self.console.write(f'\n## {title}\n$ {" ".join(map(str, argv))}\n')
        self.console.flush()
        measuring = self.trial is not None and title == 'pytest'
        apply_limits = quiet.priority if measuring and self.trial.wide else resources.apply_memory
        process = subprocess.Popen([str(part) for part in argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=self.console, stderr=subprocess.STDOUT, start_new_session=True,
                                   pass_fds=(self.lock,),
                                   preexec_fn=partial(apply_limits, self.args.memory_mib)
                                   if title == 'pytest' else None)
        handle = None
        try:
            try:
                handle = os.pidfd_open(process.pid)  # this run's own child, not yet collected: the very process
            except OSError:
                pass  # ended below, once its group is on the record for recovery
            self.state.setdefault('groups', []).append([process.pid, procs.start_time(process.pid)])
            write_json(self.scratch_fd, 'state.json', self.state)
            clean.record(self.root, self.run, self.state)
            if handle is None:
                raise Refused('a step started without a handle on it: its session is not proved ended; '
                              'retained for recovery')
            while not self.ended(process, handle):  # never Popen's poll: it would collect the leader
                self.check()
                if self.trial is not None:
                    self.trial.observe('pytest' if measuring else 'setup')
                    if measuring and self.trial.stop:
                        raise Stop(self.trial.stop)
                time.sleep(0.2)
            if measuring:  # even an immediate exit has an observed boundary
                self.trial.observe('pytest', boundary='exit')
        except (Stop, Refused):
            if handle is not None:
                self.stop_group(process, handle)
            raise
        finally:
            try:
                if handle is not None:
                    self.survivors += self.sweep(process, handle)
                else:
                    self.end_unheld(process)
            finally:
                try:
                    if handle is not None and self.ended(process, handle):
                        process.wait()  # collected only now, after its session's sweep
                finally:
                    if handle is not None:
                        os.close(handle)
                    self.last_exit = process.returncode
                    self.console.write(f'## {title}: exit {process.returncode}\n')
                    self.console.flush()
        return process.returncode

    # -- the run --------------------------------------------------------------------------------------------
    def main(self) -> int:
        args = self.args
        try:
            self.open_files = resources.apply_open_files()  # controller and children own the same policy
        except RuntimeError as error:
            raise Refused(str(error)) from error
        root = slot = None
        self.run_guard = None
        begun = False  # until the run's work begins, a refusal or timeout removes its results folder if still empty
        self.bound(SETUP_SECONDS, f'time limit of setup, {SETUP_SECONDS:g} s')
        try:
            with self.time_limit():
                target = gitops.resolve(Path(args.target) if args.target else Path.cwd())
                if getattr(args, 'claude_seat', None) is None:
                    args.claude_seat = standing.on_claude()  # a run from another program never collects Claude-only
                self.selection = selection(args, target.top, head=getattr(target, 'head', None))
                self.claude_standing = claude_standing(args, target.top, self.selection)
                args.workers = self.selection['workers']
                requested = getattr(args, 'quiet_machine', False)
                if requested or (getattr(args, 'case_timing', False) and self.selection['name'] == 'whole'
                                 and getattr(args, 'lane', None) == 'whole' and args.workers == quiet.ORDINARY
                                 and not self.ci_layout and not getattr(args, 'jail', False)):
                    self.trial = quiet.Trial(requested)
                label = ('whole (non-signing request for 24 workers, admission pending)'
                         if requested else report.selection_label(self.selection))
                print('testrun: ' + label, flush=True)
                if readers := self.selection.get('inspected'):
                    print(f"testrun: {len(readers['files'])} required source readers "
                          f"({readers['reason'] or readers['base']}), {len(readers['warnings'])} warnings", flush=True)
                    if readers.get('stamped'):
                        from .selection_inspect import stamp_line
                        print('testrun: ' + stamp_line(readers['stamped']), flush=True)
                if self.selection.get('standing_absent'):
                    print('testrun: standing files absent from target: ' +
                          ', '.join(self.selection['standing_absent']), flush=True)
                if line := standing.claude_line(self.claude_standing):
                    print('testrun: ' + line, flush=True)
                problems = gitops.dirty(target.top)
                if problems:
                    shown = '\n  '.join(problems[:20]) + ('\n  ...' if len(problems) > 20 else '')
                    raise Refused(f'target {target.top} has uncommitted changes; commit them (a WIP commit is fine) so the '
                                  f'result names exactly what ran:\n  {shown}')
                # An enclosing directory must never mask a misspelled explicit path.
                targets = self.selection['targets']
                for item in dict.fromkeys([*args.targets, *targets]):
                    check_target(target.top, item)
                if getattr(args, 'jail', False):
                    try:
                        jail.tool_outside(self.runner_files, target.top)
                        jail.program()
                        jail.python()
                        held = jail.git_credentials(target.project)
                        if held:
                            raise jail.JailRefused(
                                'the project\'s Git config holds what could be a credential, and the jail shows '
                                '.git read-only to the change: ' + '; '.join(held) + '. Keep credentials out of '
                                'the repository\'s config, then run again')
                    except jail.JailRefused as refused:
                        raise Refused(str(refused)) from None
                socket_paths.preflight(target.top, target.project, jailed=getattr(args, 'jail', False))
                change = None if (target.main_checkout or target.branch is None) else target.branch
                root = Root(target.project)
                slot = self.slot = Slot(root)
                self.run = None
            waiting = time.monotonic()  # the wait for a slot is governed by --wait alone, outside both bounds
            note = {'verb': 'run', 'run': self.run, 'change': change, 'seat': os.environ.get('QD_SEAT'),
                    'lane': self.selection['name']}
            if self.trial is not None:
                self.slot_note = note
                self.trial.acquire(slot, note, args, self.selection, waiting)
            elif self.selection['slots'] == 1:
                slot.acquire(note, args.wait)
            else:
                slot.acquire(note, args.wait, count=self.selection['slots'])
            self.deadline += time.monotonic() - waiting
            with self.time_limit():
                if (facts := getattr(args, 'builder_site', None)) is not None:
                    builder_checks.admit(facts, slot, target)  # at admission, holding our slots; a refusal releases them
                    print('testrun: builder checks passed', flush=True)
                    note['admitted'] = time.monotonic_ns()  # kept by every later description of this run's slots
                    slot.describe(note)
                    self.disk_watch = builder_checks.Watch(slot, note['admitted'], target.project)
                else:
                    # Every other run's own stamp, never 'admitted': no watch or admission reads it as a builder's.
                    # A builder run's final audit reads it to prove a named signing run (builder_survivors).
                    note['stamped'] = STAMP_CLOCK()
                for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                    signal.signal(number, self.on_signal)
                for line in clean.recover(root, change):
                    print(line)
                self.run = reserve_run_id(root)
                slot.describe({**note, 'run': self.run})
                self.run_guard = RunGuard(root, self.run, create=True)
                self.run_guard.acquire()
                if change:
                    clean.register(root, target, self.run)
            self.storage = (storage.prepare(root, self.run, memory_required=True) if self.ci_layout
                            else storage.prepare(root, self.run))
            begun = True
            return self.within(root, target, targets, change)
        except Stop as stopped:
            print(f'testrun: timeout before test setup: {stopped}; no test result claimed', file=sys.stderr)
            return EXIT['timeout']
        finally:
            if not begun and root is not None and self.run is not None:
                remove_empty_run(root, self.run, self.run_guard)
            if self.run_guard is not None:
                self.run_guard.release()
            if slot is not None:
                slot.release()
            if root is not None:
                root.close()

    def within(self, root: Root, target, targets, change) -> int:
        args, run = self.args, self.run
        self.root = root
        runs_fd = storage.parent(root, run)
        results_fd = root.child(RESULTS, run)
        self.scratch_fd = storage.child(root, run)
        scratch = storage.path(root, run)
        self.monitor = storage.Monitor(scratch) if self.storage["kind"] != "disk" else None
        self.disk_before = storage.diskstats(root.project)
        self.io_before = storage.process_io()
        owner = owned.mark(self.scratch_fd)
        self.lock = os.open('lock', os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.scratch_fd)
        fcntl.flock(self.lock, fcntl.LOCK_EX)  # this descriptor is inherited: held while any run process lives
        self.survivors = 0
        self.state = {'run': run, 'change': change, 'target': str(target.top), 'head': target.head,
                      'pid': os.getpid(), 'pid_start': procs.start_time(os.getpid()), 'boot': procs.boot_id(),
                      'scratch': identity(os.fstat(self.scratch_fd)), 'owner': owner, 'stage': 'setup'}
        write_json(self.scratch_fd, 'state.json', self.state)
        clean.record(root, run, self.state)
        os.close(root.child(RESULTS, run, 'sessions'))
        result = {'run': run, 'change': change, 'selection': self.selection,
                  **({'standing_claude_only': self.claude_standing} if self.claude_standing is not None else {}),
                  'mode': 'ci-layout' if self.ci_layout else 'isolated',
                  'ci_full_invocation': bool(self.ci_layout and self.selection is not None
                                             and self.selection['name'] == 'whole' and args.workers == 8),
                  'started': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                  'target': {'top': str(target.top), 'project': str(target.project), 'head': target.head,
                             'tree': target.tree, 'branch': target.branch},
                  'working_storage': self.storage,
                  'runner': {'argv': sys.argv, 'executable': sys.executable},
                  'outcome': {'status': 'running', 'wrapper_exit': None}}
        if self.trial is not None:
            result['capacity_trial'] = self.trial.data
        write_json(results_fd, 'result.json', result)
        self.console = open(scratch / 'console.txt', 'a', encoding='utf-8', errors='replace')
        target_before = None
        pytest_exit, note = None, None
        checkout = scratch / f'checkout-{run}'
        try:  # from here every failure, the runner's own included, reaches the same fixed ending
            with self.time_limit():
                result['runner'].update(gitops.runner_identity(self.runner_files))
                self.python = jail.python() if getattr(args, 'jail', False) else shutil.which('python3')
                if self.python is None:
                    raise Refused('no python3 on the ordinary PATH')
                user_options = {}
                if os.environ.get(storage.CI_DISK_ENV) == '1' and os.environ.get('TESTRUNS_USERBASE'):
                    user_options['carried_base'] = os.environ['TESTRUNS_USERBASE']
                self.user = usersite.resolve(self.python, **user_options)  # before HOME is replaced
                build_options = {'ci_layout': True} if self.ci_layout else {}
                env, settings = environment.build(scratch, run, self.user['base'] if self.user['exists'] else None,
                                                  **build_options)
                if self.declared:
                    env['PIP_CONFIG_FILE'] = settings['fixed']['PIP_CONFIG_FILE'] = os.devnull
                registry = str(root.path / RESULTS / run / 'sessions')
                env[services.RECORD_ENV] = str(root.path / RESULTS / run / 'services')  # each ship service a test starts
                if self.ci_layout:
                    env['TESTRUN_CI_SESSION_CONTEXT'] = json.dumps({'registry': registry, 'run': run})
                else:
                    env[sessions.RECORD_ENV] = registry
                if socket_roots.enabled(target.top):
                    env['TMUX_TMPDIR'] = str(socket_roots.ensure(root.project, RUN_SOCKETS))
                else:
                    os.close(root.child(RUN_SOCKETS))
                    env['TMUX_TMPDIR'] = str(root.path / RUN_SOCKETS)
                settings['fixed']['TMUX_TMPDIR'] = env['TMUX_TMPDIR']
                env[resources.MEMORY_ENV] = str(args.memory_mib)
                self.env = env
                if getattr(args, 'jail', False):
                    result['jail'] = {'jailed': True, 'built': False,
                                      'reason': 'failed before the checkout existed'}
                else:
                    result['jail'] = {'jailed': False}
                result['environment'] = {**settings, 'workers': args.workers, 'timeout': args.timeout,
                                         'memory_mib': args.memory_mib, 'memory_resource': 'RLIMIT_AS',
                                         'memory_soft_and_hard': True, 'open_files': self.open_files,
                                         'uid': os.getuid(), 'cpus': os.cpu_count()}
                result['tools'] = environment.tool_versions(env)
                target_before = {'tracked': gitops.tracked_manifest(target.top, target.head),
                                 'extra': gitops.extra_manifest(target.top)}
                pytest_exit = self.setup_and_test(target, targets, scratch, checkout, env, result)
        except Stop as stop:
            note = str(stop)
            pytest_exit = self.last_exit if self.state['stage'] == 'pytest' else None
        except Refused as refused:
            note = f'setup refused: {refused}'
        except Exception as error:  # the runner's own failure: recorded, then the same fixed ending
            note = f'runner error: {type(error).__name__}: {error}'
        try:
            with self.alarm(FINALIZATION_SECONDS, self.on_finalization_timeout):
                return self.finalize(root, target, target_before, checkout, scratch,
                                     result, results_fd, runs_fd, pytest_exit, note)
        except FinalizationTimeout:
            return self.emergency(root, scratch, result, results_fd, runs_fd)

    def finalize(self, root, target, target_before, checkout, scratch,
                 result, results_fd, runs_fd, pytest_exit, note):
        run = self.run
        self.console.close()
        console = (scratch / 'console.txt').read_text(encoding='utf-8', errors='replace')
        found = evidence.analyse(scratch / 'evidence', pytest_exit,
                                 case_timing=getattr(self.args, 'case_timing', False),
                                 case_timing_over=getattr(self.args, 'case_timing_over', None))
        if self.ci_layout:
            layout_problems = ci_layout_problems(found, checkout, self.args.workers, ci_plain_temp(scratch, checkout))
            result.setdefault('ci_layout', {})['session_verified'] = not layout_problems
            if layout_problems:
                found.update(complete=False, causes=[*layout_problems, *found['causes']],
                             counts=dict.fromkeys(evidence.CATEGORIES))
        if self.trial is not None:
            if 'exit' not in self.trial.data['phases'].get('pytest', {}):
                self.trial.observe('cleanup', boundary='after_stop')
            if self.trial.stop and not note:
                note = self.trial.stop
        if note:
            found.update(complete=False, causes=[note, *found['causes']], counts=dict.fromkeys(evidence.CATEGORIES))
        status = 'refused' if self.storage_refused else decide(found, self.timed_out, self.signal, self.disk_stopped)
        if self.monitor is not None:
            try:
                self.monitor.check(force=True, final=True)
            except Refused as refused:
                status = 'refused'
                note = str(refused)
            result['working_storage']['peak'] = self.monitor.peak
        self.monitor = None
        result['evidence'] = {key: value for key, value in found.items() if key != 'failures'}
        if (self.selection or {}).get('name') in ('map-baseline', 'map-measure'):
            from . import source_map

            result['source_map'] = source_map.retain(result, found, self.scratch_fd, results_fd, scratch)
        result['failures'] = report.write_failures(results_fd, found['failures'])
        if result['failures']:
            if retained_drills := report.write_drill_evidence(results_fd, self.scratch_fd):
                result['drill_evidence'] = retained_drills
        result['manifests'] = {'target': manifests_target(target, target_before) if target_before else {}}
        changed = self.changed_git_files()
        if changed is not None:
            result['git_guard'] = {'changed': changed}
            if changed and status == 'passed':
                status = 'held'
            if changed:
                named = ', '.join(changed)
                note = f'{note}; git guard: {named}' if note else f'git guard: {named}'
        if getattr(self, 'checkout_before', None) is not None and checkout.is_dir():
            result['manifests']['checkout'] = manifests_checkout(checkout, target.head, self.checkout_before,
                                                                 read=self.read_checkout_manifest)
        result['ended'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        result['seconds'] = round(time.time() - self.started, 1)
        result['outcome'] = {'status': status, 'wrapper_exit': EXIT[status], 'pytest_exit': pytest_exit,
                             'signal': self.signal, 'note': note, 'group_survivors_stopped': self.survivors}
        result['cleanup'] = {'outcome': 'pending'}
        report.write(results_fd, result, console, found['failures'])
        if self.trial is not None:
            self.trial.observe('cleanup', boundary='before_retirement')
        cleanup = clean.retire_run(root, runs_fd, run, self.state)
        if getattr(self, 'user_before', None) is not None:
            after = usersite.stamps(self.user['site'])
            moved = usersite.changed(self.user_before, after)
            result['tools']['user_site']['bytecode_folders'] = {'before': self.user_before['count'],
                                                                'digest_before': self.user_before['digest'],
                                                                'digest_after': after['digest'], 'changed': moved}
            if moved:  # the operator's user site must only be read: held, and reported, never repaired
                cleanup['outcome'] = 'held'
                cleanup['user_site_changed'] = moved
        cleanup['socket_entries_left'] = [entry['path'] for entry in cleanup.get('sessions', {}).get('entries', [])
                                          if entry['outcome'] == 'held']
        result['cleanup'] = cleanup
        builder = getattr(self.args, 'builder_site', None)
        if builder is not None:
            cleanup['builder_survivors'] = {'verdict': 'pending'}
        if cleanup['outcome'] == 'held' and status == 'passed':
            result['outcome']['wrapper_exit'] = CLEANUP_HELD
        report.write(results_fd, result, console, found['failures'])
        if builder is None:
            cleanup = clean.discard_records(root, run, self.state, cleanup)
        try:
            cleanup['orphan_socket_roots'] = socket_roots.sweep()
        except (OSError, Refused) as error:
            cleanup['orphan_socket_roots'] = {'outcome': 'held',
                                              'reason': f'{type(error).__name__}: {error}'}
            cleanup['outcome'] = 'held'
        if builder is not None:
            self.finish_builder(result, builder['signing_seats'])
        result['drive_writes'] = storage.writes_since(root.project, self.disk_before, self.io_before)
        if cleanup['outcome'] == 'held' and status == 'passed':
            result['outcome']['wrapper_exit'] = CLEANUP_HELD
        if self.trial is not None:
            self.trial.finish(result)
        report.write(results_fd, result, console, found['failures'])
        for fd in (self.lock, results_fd, runs_fd, self.scratch_fd):
            os.close(fd)
        where = root.path / RESULTS / run
        print(f'run {run}: {status} · {summary(found)} · exits wrapper {result["outcome"]["wrapper_exit"]}, '
              f'pytest {pytest_exit}, signal {self.signal}, cleanup {cleanup["outcome"]} '
              f'({cleanup.get("removed", {}).get("files", 0)} files, {cleanup.get("removed", {}).get("bytes", 0)} bytes '
              f'removed) · target {target.head[:12]} tree {target.tree[:12]} · {where / "result.json"} · '
              f'{where / "report.md"}' + (f' · {len(result["failures"])} failure file(s)' if result['failures'] else ''))
        return result['outcome']['wrapper_exit']

    def finish_builder(self, result, signing_seats):
        from . import builder_survivors

        builder_survivors.check(self.run_guard, self.slot, self.state, result, signing_seats, self.disk_watch)
        cleanup = result['cleanup']
        audit = cleanup['builder_survivors']
        if audit['verdict'] == 'clear':
            clean.discard_records(self.root, self.run, self.state, cleanup)
            if cleanup['outcome'] != 'complete' or not builder_survivors.discarded(self.run_guard):
                cleanup['outcome'] = 'held'
                audit['failures'].append('recovery record removal unproved')
                audit['verdict'] = 'held'
        if audit['verdict'] == 'held' and result['outcome']['status'] == 'passed':
            result['outcome']['wrapper_exit'] = CLEANUP_HELD

    def emergency(self, root, scratch, result, results_fd, runs_fd):
        """Do not overwrite a first result, or attempt another cleanup after its budget expired."""
        where = root.path / RESULTS / self.run
        notice = dict(outcome='finalization-timeout', wrapper_exit=FINALIZATION_EXIT,
                      finalization_seconds=FINALIZATION_SECONDS, emergency_seconds=EMERGENCY_SECONDS,
                      scratch=str(scratch), scratch_retained=True, first_result=str(where / 'result.json'),
                      first_outcome=result.get('outcome'),
                      note='Finalization timed out; first result/report/failures and remaining scratch retained. '
                           'No cleanup retry was attempted; inspect emergency.json before treating the run as passed.')
        recorded = False
        try:
            with self.alarm(EMERGENCY_SECONDS, self.on_finalization_timeout):
                write_json(results_fd, 'emergency.json', notice)
                recorded = True
        except (FinalizationTimeout, OSError):
            pass
        finally:
            for fd in (self.lock, results_fd, runs_fd, self.scratch_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass
        print(f'run {self.run}: finalization-timeout · exit {FINALIZATION_EXIT} · '
              f'first result and remaining scratch retained · '
              f'{where / "emergency.json" if recorded else "emergency report could not be written"} · {scratch}',
              file=sys.stderr)
        return FINALIZATION_EXIT

    def independent_checkout(self, target, scratch, checkout, env):
        """A complete local checkout with its own history/common directory and no borrowed objects."""
        admin = checkout / '.git'
        self.state.update(repository_kind='independent', checkout=str(checkout), admin=str(admin), checkout_intent=1)
        write_json(self.scratch_fd, 'state.json', self.state)
        clean.record(self.root, self.run, self.state)
        ancestry = gitops.history(target.top, target.head, env=env)
        steps = [(['git', '-c', 'init.templateDir=', 'init', '--quiet', checkout], 'init CI repository'),
                 (['git', '-C', checkout, '-c', 'core.hooksPath=/dev/null', 'fetch', '--no-tags',
                   '--no-auto-maintenance', '--no-write-fetch-head', str(target.project), target.head],
                  'fetch exact target history'),
                 (['git', '-C', checkout, '-c', 'core.hooksPath=/dev/null', 'checkout', '--quiet',
                   '--detach', target.head], 'checkout CI commit')]
        for argv, title in steps:
            if self.execute(argv, env=env, cwd=scratch, title=title) != 0:
                raise Refused(f'{title} failed; see the console')
            self.state['checkout_identity'] = identity(os.lstat(checkout))
            write_json(self.scratch_fd, 'state.json', self.state)
            clean.record(self.root, self.run, self.state)
        actual = gitops.git(checkout, 'rev-parse', '--absolute-git-dir', env=env).strip()
        common = gitops.git(checkout, 'rev-parse', '--path-format=absolute', '--git-common-dir', env=env).strip()
        if (Path(actual) != admin or common != actual or admin.resolve() != admin or not admin.is_dir()
                or (admin / 'objects/info/alternates').exists()):
            raise Refused('CI repository does not have its own plain Git common directory and object store')
        actual_history = gitops.history(checkout, target.head, env=env)
        if actual_history != ancestry:
            raise Refused('CI repository ancestry differs from the actual target history')
        return admin, {'common_dir': common, 'history': actual_history, 'target_history': ancestry,
                       'repository_kind': 'independent'}

    def refuse_submodules(self, paths) -> None:
        """A jailed checkout is not made when the commit records a submodule."""
        if not paths:
            return
        shown = ', '.join(paths)
        raise Refused(f'this commit records a submodule ({shown}); a jailed run stops before making a checkout')

    def setup_and_test(self, target, targets, scratch, checkout, env, result):
        if getattr(self.args, 'jail', False):
            # The target's own repository, before any checkout exists. The jail has nothing to write yet.
            self.submodule_paths = tuple(gitops.gitlinks(target.top, target.head))
            self.refuse_submodules(self.submodule_paths)
        repository = {}
        if self.ci_layout:
            admin, repository = self.independent_checkout(target, scratch, checkout, env)
        else:
            hooks = ['-c', 'core.hooksPath=/dev/null'] if getattr(self.args, 'jail', False) else []
            # Git derives the admin name from the checkout's basename. A run-specific basename avoids its
            # checkout/checkout1 suffix allocation, so recovery knows the intended entry even if add is stopped.
            admin = target.project / '.git' / 'worktrees' / checkout.name
            if os.path.lexists(admin):
                raise Refused(f'run checkout admin {admin} already exists; nothing started')
            self.state.update(checkout=str(checkout), admin=str(admin), checkout_intent=1)
            write_json(self.scratch_fd, 'state.json', self.state)
            clean.record(self.root, self.run, self.state)
            if self.execute(['git', *hooks, '-C', target.project, 'worktree', 'add', '--detach', checkout, target.head],
                            env=git_environment(), cwd=scratch, title='checkout') != 0:
                raise Refused('git worktree add failed; see the console')
            actual = gitops.git(checkout, 'rev-parse', '--absolute-git-dir').strip()
            if actual != str(admin):
                self.state['checkout_admin_mismatch'] = actual
                write_json(self.scratch_fd, 'state.json', self.state)
                clean.record(self.root, self.run, self.state)
                raise Refused(f'run checkout admin {actual} differs from intended {admin}; retained')
            # Kept in memory from this moment. Later outer git uses this string, never a commondir read back.
            self.common_dir = gitops.git(checkout, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
            self.state.update(checkout_identity=identity(os.lstat(checkout)))
            write_json(self.scratch_fd, 'state.json', self.state)
            clean.record(self.root, self.run, self.state)
        verify_options = {'env': env} if self.ci_layout else {}
        tree = gitops.git(checkout, 'rev-parse', 'HEAD^{tree}', **verify_options).strip()
        head = gitops.git(checkout, 'rev-parse', 'HEAD', **verify_options).strip()
        result['checkout'] = {'path': str(checkout), 'head': head, 'tree': tree, 'admin': str(admin), **repository}
        if getattr(self.args, 'jail', False):
            copy = jail.stage_admin(Path(admin), scratch)
            self.listed = jail.binds(scratch, user_site=self.user['site'] if self.user['exists'] else None,
                                     git_dir=target.project / '.git', admin=Path(admin), admin_copy=copy)
            result['jail'] = jail.statement(listed=self.listed, env=self.env, timeout=self.args.timeout,
                                            memory_mib=self.args.memory_mib, tool=result['runner'])
            self.arm_pin('pinned', git_dir=str(admin), common_dir=self.common_dir,
                         watch=(checkout / '.git', copy / 'commondir', Path(admin) / 'commondir',
                                *(checkout.joinpath(*Path(name).parts) / '.git' for name in self.submodule_paths)))
        elif self.ci_layout:
            source_git = gitops.git(target.top, 'rev-parse', '--absolute-git-dir').strip()
            source_common = gitops.git(target.top, 'rev-parse', '--path-format=absolute',
                                       '--git-common-dir').strip()
            self.arm_pin('ci', git_dir=source_git, common_dir=source_common, source=str(target.top),
                         index=str(scratch / 'manifest.index'),
                         watch=(checkout / '.git' / 'config', checkout / '.git' / 'commondir'))
        if tree != target.tree or head != target.head:
            raise Refused('run checkout HEAD/tree differs from the exact target')
        python = self.python
        venv = checkout / '.venv' if self.ci_layout else scratch / 'venv'
        if self.declared:
            declared.declaration(checkout)
            folder = declared.stage(self.root, scratch)
            result['declared_packages'] = {'pins': declared.WHEELS, 'verified_roles': []}
            for title, command in declared.steps(python, venv, checkout, folder):
                if self.execute(command, env=env, cwd=scratch, title=title) != 0:
                    raise Refused(f'declared setup failed during {title}, see the console')
        elif self.execute([python, '-m', 'venv', '--system-site-packages', '--without-pip', venv],
                        env=env, cwd=scratch, title='venv', jailed=True) != 0:
            raise Refused('making the run venv failed; see the console')
        vpython = venv / 'bin' / 'python'
        if self.ci_layout:
            env['PATH'] = str(venv / 'bin') + os.pathsep + env.get('PATH', '')
            env['VIRTUAL_ENV'] = str(venv)
            result['environment']['PATH'] = env['PATH']
            result['environment']['fixed']['VIRTUAL_ENV'] = str(venv)
        install = [vpython, '-I', '-m', 'pip', 'install', '--no-deps', '--no-build-isolation', '--no-index',
                   '-q', '-e', checkout]
        if not self.declared and self.execute(install, env=env, cwd=scratch, title='install', jailed=True) != 0:
            raise Refused('editable install of the run checkout failed (it needs pip and setuptools in the system '
                          'site-packages); see the console')
        user = dict(self.user, path_line=None)
        result['tools']['ordinary_python3'] = {'path': python, 'resolved': str(Path(python).resolve())}
        result['tools']['user_site'] = user
        if user['exists'] and not self.declared:
            purelib = Path(json.loads(subprocess.run(self.jailed(
                [vpython, '-I', '-c', 'import json, sysconfig; print(json.dumps(sysconfig.get_path("purelib")))'],
                scratch), capture_output=True, text=True, timeout=60, env=env, check=True).stdout))
            user['path_line'] = str(usersite.add_path_line(purelib, user['site']))
        packages = sorted(path.parent.name for path in (checkout / 'src').glob('*/__init__.py'))
        proof = subprocess.run(self.jailed([vpython, '-I', '-c', PREFLIGHT, str(checkout), *packages], scratch), cwd=scratch, env=env,
                               capture_output=True, text=True, timeout=60)
        if proof.returncode != 0:
            raise Refused(f'import proof failed: {proof.stderr.strip()[-2000:]}')
        found = json.loads(proof.stdout)
        for name in packages:
            file = found['imports'].get(name)
            expected = checkout / 'src'
            if not isinstance(file, str) or not Path(file).resolve().is_relative_to(expected):
                raise Refused(f'{name} imports from {file}, not from {expected}; refusing to test another tree')
        tests = found.get('tests_import', {})
        expected = checkout / 'tests'
        if (expected / '__init__.py').exists():
            valid_tests = (tests.get('form') == 'regular'
                           and all(isinstance(tests.get(key), str)
                                   and Path(tests[key]).resolve().is_relative_to(expected)
                                   for key in ('file', 'spec_origin')))
        else:
            paths = tests.get('paths')
            valid_tests = (tests.get('form') == 'absent' or
                           (tests.get('form') == 'namespace' and tests.get('file') is None
                            and tests.get('spec_origin') is None and isinstance(paths, list) and bool(paths)
                            and all(isinstance(path, str) and Path(path).resolve().is_relative_to(expected)
                                    for path in paths)))
        if not valid_tests:
            raise Refused(f'tests import {tests} does not prove the required package form under {expected}')
        for name in ('pytest', 'xdist', 'execnet', 'pip', 'setuptools'):
            if found.get(name):
                found[name]['origin'] = origin(found[name]['file'], venv, user)
        if not found.get('pytest'):
            raise Refused('the ordinary python3 provides no pytest')
        if self.args.workers and not found.get('xdist'):
            raise Refused('-n needs pytest-xdist, which neither the system nor the user site of the ordinary '
                          'python3 provides; pass -n 0. Nothing is installed.')
        from_user = [str(Path(found[name]['file']).parent) for name in ('pytest', 'xdist', 'execnet')
                     if found.get(name) and found[name]['origin'] == 'user site']
        stale = usersite.stale_bytecode(vpython, from_user, env, wrap=lambda argv: self.jailed(argv, scratch))
        if stale:
            raise Refused(f'{len(stale)} module(s) of the test tools in the user site lack current bytecode, so the '
                          f'run would write into the operator\'s user site; refusing. First: {stale[:3]}')
        result['tools']['run_venv'] = found
        purelib = Path(found['purelib'])
        if not purelib.resolve().is_relative_to(venv):
            raise Refused(f'the run venv\'s own site-packages {purelib} lies outside the run venv')
        if self.declared:
            for name in ('pytest', 'xdist', 'execnet', 'pip', 'setuptools'):
                if (found.get(name) or {}).get('origin') != 'run venv':
                    raise Refused(f'declared package {name} missing or borrowed')
            audit = Path(__file__).with_name('declared_origins.py')
            shutil.copyfile(audit, purelib / 'qd_declared_origins.py')
            result['declared_packages']['plugin'] = gitops.blob_sha(audit.read_bytes())
        plugin = Path(__file__).with_name('evidence_plugin.py')
        shutil.copyfile(plugin, purelib / 'qd_testrun_evidence.py')
        result['tools']['evidence_plugin'] = {'source': str(plugin), 'blob': gitops.blob_sha(plugin.read_bytes())}
        if (self.selection or {}).get('name') == 'map-measure':
            observer = plugin.with_name('source_map_plugin.py')
            shutil.copyfile(observer, purelib / 'qd_testrun_source_map.py')
            result['tools']['source_map_plugin'] = gitops.blob_sha(observer.read_bytes())
        if self.args.workers:  # one shared queue, longest known groups first; ci.yml installs the same (install-order)
            result['tools']['schedule'] = schedule.install(purelib)
        if self.ci_layout:
            support = purelib / '_qd_testrun_ci_support'
            support.mkdir()
            names = ('__init__.py', 'layout.py', 'owned.py', 'procs.py', 'resources.py', 'sessions.py',
                     'servers.py', 'socket_roots.py')
            for name in names:
                shutil.copyfile(plugin.with_name(name), support / name)
            result['tools']['ci_session_support'] = {name: gitops.blob_sha((support / name).read_bytes())
                                                     for name in names}
        # The startup policy: the run's own code is complete, bytecode included, before its first reader, and
        # its package folders cannot change while readers run. Only run-owned folders are compiled.
        self.execute([vpython, '-I', '-m', 'compileall', '-q', checkout / 'src', checkout / 'tests', purelib],
                     env=env, cwd=scratch, title='compile (a file that cannot compile is listed, not fatal)', jailed=True)
        readonly = 0
        for folder, _, _ in os.walk(checkout / 'src'):
            os.chmod(folder, 0o555)
            readonly += 1
        result['checkout']['readonly_package_dirs'] = readonly
        tracked, extra = self.read_checkout_manifest(checkout, target.head)
        self.checkout_before = {'tracked': tracked, 'extra': extra}
        if self.trial is None:
            argv = pytest_argv(vpython, scratch, self.args.workers, targets, ci_layout=self.ci_layout,
                               excluded=(self.selection or {}).get('excluded', ()))
            if (self.selection or {}).get('name') == 'map-measure':
                argv[3:3] = ['-p', 'qd_testrun_source_map']
            result['argv'] = [str(part) for part in argv]
        if self.ci_layout:
            result['ci_layout'] = {'pytest_cwd': str(checkout), 'testruns_run_present': 'TESTRUNS_RUN' in env,
                                   'registry_present': sessions.RECORD_ENV in env,
                                   'physical_storage': self.storage['kind'],
                                   'basetemp_override': False, 'expected_tmpdir': str(ci_plain_temp(scratch, checkout)),
                                   'socket_root': env['TMUX_TMPDIR'], 'disk_only': env.get(storage.CI_DISK_ENV) == '1',
                                   'instrumentation': ['-p qd_testrun_evidence', 'TESTRUN_EVIDENCE', storage.CI_DISK_ENV,
                                                       'TESTRUN_CI_SESSION_CONTEXT']}
            if 'TESTRUNS_RUN' in env or sessions.RECORD_ENV in env:
                raise Refused('CI pytest must not inherit normal run/registry variables')
        if self.trial is not None:
            # Charge the reservation recheck to setup, even on a late fallback.
            self.user_before = usersite.stamps(user['site']) if user['exists'] else None
            argv = self.trial_argv(result, vpython, scratch, targets)
        if self.declared:
            argv[3:3] = ['--disable-plugin-autoload', '-p', 'xdist.plugin', '-p', 'qd_declared_origins']
            result['argv'] = [str(part) for part in argv]
        self.state['stage'] = 'pytest'
        write_json(self.scratch_fd, 'state.json', self.state)
        self.bound(self.args.timeout, f'time limit of {self.args.timeout} s')  # pytest's own, from its start
        if self.trial is None:
            self.user_before = usersite.stamps(user['site']) if user['exists'] else None
        code = self.execute(argv, env=env, cwd=checkout, title='pytest', jailed=True)
        if self.declared and code == 0:
            result['declared_packages']['verified_roles'] = declared.verify_roles(scratch / 'evidence', self.args.workers)
        return code

    def trial_argv(self, result, vpython, scratch, targets):
        self.trial.prelaunch(self.slot, self.slot_note, self.args, result)
        argv = pytest_argv(vpython, scratch, self.args.workers, targets,
                           excluded=(self.selection or {}).get('excluded', ()))
        result['argv'] = [str(part) for part in argv]
        if self.trial.requested:
            print('testrun: ' + report.selection_label(self.selection), flush=True)
        return argv

    def arm_pin(self, mode: str, *, git_dir: str, common_dir: str, watch, source: str | None = None,
                index: str | None = None) -> None:
        """Record the git directories outer git may use, and the bytes the jail can change, before it runs."""
        self.pin = {'mode': mode, 'git_dir': git_dir, 'common_dir': common_dir, 'source': source,
                    'index': index, 'watch': [str(path) for path in watch]}
        self.pin['before'] = {path: gitops.file_fingerprint(Path(path)) for path in self.pin['watch']}

    def changed_git_files(self) -> list[str] | None:
        """Paths whose bytes changed since the pin. None when this run does not pin git."""
        if self.pin is None:
            return None
        changed = []
        for path, before in self.pin['before'].items():
            if gitops.file_fingerprint(Path(path)) != before:
                changed.append(path)
        return changed

    def read_checkout_manifest(self, checkout: Path, head: str) -> tuple[dict, dict]:
        """Tracked and extra manifests. After target code starts, never by discovering the checkout's git."""
        pin = self.pin
        if pin is None:
            return gitops.tracked_manifest(checkout, head), gitops.extra_manifest(checkout)
        if pin['mode'] == 'pinned':
            env = gitops.pinned_environment(pin['git_dir'], pin['common_dir'], checkout)
            config = gitops.PINNED_CONFIG
            # ls-tree reads the recorded tree and cannot take this flag. status is the call that would
            # enter a submodule, so it is the call that passes --ignore-submodules=all.
            return (gitops.tracked_manifest(checkout, head, env=env, config=config),
                    gitops.extra_manifest(checkout, env=env, config=config, ignore_submodules=True))
        index = Path(pin['index'])
        env = gitops.private_index_environment(pin['git_dir'], pin['common_dir'], checkout, index, head)
        try:
            # The committed tree is the target's. Disk is the checkout. The checkout's git directory is not read.
            tracked = gitops.tracked_manifest(checkout, head, git_at=Path(pin['source']))
            extra = gitops.extra_manifest(checkout, env=env, config=gitops.PINNED_CONFIG)
            return tracked, extra
        finally:
            if index.is_symlink() or index.exists():
                index.unlink()


def pytest_argv(vpython: Path, scratch: Path, workers: int, targets: list[str], *, ci_layout: bool = False,
                excluded=()) -> list:
    """The runner owns pytest's scheduling and forwards each selected target unchanged, in its order. With workers,
    both layouts hand out the tests from the shared queue; the CI layout's command is ci.yml's own, plus the
    evidence plugin and the targets (tests/unit/test_ci_workflow_command.py holds the two together). On a run from any
    program but Claude, each Claude-only standing file present is ignored, before the selectors (EXCLUDED)."""
    if ci_layout:
        argv = [vpython, '-m', 'pytest', '-q', '-rs', '-p', 'qd_testrun_evidence']
    else:
        argv = [vpython, '-m', 'pytest', '-q', '-rs', '-p', 'qd_testrun_evidence', '-p', 'no:cacheprovider',
                f'--basetemp={scratch / "tmp" / "b"}']
    if workers:
        argv += ['-n', str(workers), *schedule.ARGS]
    return argv + [f'--ignore={name}' for name in excluded] + targets


def origin(file: str, venv: Path, user: dict) -> str:
    path = Path(file).resolve()
    if path.is_relative_to(venv):
        return 'run venv'
    if user.get('exists') and path.is_relative_to(Path(user['site']).resolve()):
        return 'user site'
    return 'system'


def ci_plain_temp(scratch: Path, checkout: Path) -> Path:
    """Where the CI child's plain pytest keeps its working files: its drive fallback (the child models no memory)
    at the first base, the run's own TMPDIR, a sibling of the checkout retired with the run's scratch."""
    return environment.owned_paths(scratch)['TMPDIR'] / storage.project_name(checkout) / PLAIN_TEMP


def ci_layout_problems(found: dict, checkout: Path, workers: int, temp: Path) -> list[str]:
    """CI layout is a measured session property, never an inference from the requested mode. Every session's
    temporary folder is the expected one outside the checkout, never inside it."""
    layouts = found.get('session_layouts', [])
    roles = {item['role'] for item in layouts}
    expected = {'main', *(f'gw{number}' for number in range(workers))}
    problems = []
    if not expected.issubset(roles):
        problems.append('CI layout session observations missing')
    for item in layouts:
        tmpdir = item.get('TMPDIR')
        if isinstance(tmpdir, str) and Path(tmpdir).is_absolute() and storage.inside_any(tmpdir, [checkout]):
            problems.append(f'CI layout session {item["role"]} keeps its temporary folder inside the checkout')
        if (item.get('cwd') != str(checkout) or tmpdir != str(temp)
                or item.get('tempdir') != item.get('TMPDIR') or item.get('testruns_run_present') is not False
                or item.get('disk_only') is not True or item.get('registry_present') is not False
                or (item['role'] == 'main' and item.get('basetemp') is not None)):
            problems.append(f'CI layout session {item["role"]} differs from the requested checkout/temp/environment')
    return problems


def decide(found: dict, timed_out: bool, signalled, disk_stopped: bool = False) -> str:
    if disk_stopped:
        return 'stopped'
    if timed_out:
        return 'timeout'
    if signalled is not None:
        return 'interrupted'
    if not found['complete']:
        return 'incomplete'
    if not found['expected']:
        return 'no-tests'
    return 'failed' if (found['counts']['failed'] or found['counts']['error']) else 'passed'


def check_target(top: Path, item: str) -> str:
    path, _ = standing.split_target(item)
    if not (top / path).exists():
        raise Refused(f'target {item!r} does not exist in {top}')
    return item


def socket_entries(root: Root) -> list[str]:
    try:
        fd = root.child(SOCKETS)
    except Refused:
        return []
    try:
        return sorted(f'{name}:{os.stat(name, dir_fd=fd, follow_symlinks=False).st_ino}' for name in os.listdir(fd))
    finally:
        os.close(fd)


def manifests_target(target, before: dict) -> dict:
    tracked = gitops.tracked_manifest(target.top, target.head)
    extra = gitops.extra_manifest(target.top)
    head = gitops.git(target.top, 'rev-parse', 'HEAD').strip()
    return {'head_before': target.head, 'head_after': head,
            'tracked_before': before['tracked'], 'tracked_after': tracked,
            'extra_before': before['extra'], 'extra_after': extra,
            'extra_changes': gitops.compare(before['extra']['entries'], extra['entries']),
            'unchanged': (head == target.head and tracked == before['tracked'] and extra == before['extra'])}


def manifests_checkout(checkout: Path, head: str, before: dict, *, read) -> dict:
    tracked, extra = read(checkout, head)
    return {'tracked_before': before['tracked'], 'tracked_after': tracked,
            'extra_before': {'count': before['extra']['count'], 'digest': before['extra']['digest']},
            'extra_after': {'count': extra['count'], 'digest': extra['digest']},
            'mutations': {'tracked': gitops.compare(before['tracked']['differ'], tracked['differ']),
                          'extra': gitops.compare(before['extra']['entries'], extra['entries'])}}


def summary(found: dict) -> str:
    if found['complete']:
        return ', '.join(f'{value} {key}' for key, value in found['counts'].items() if value) or 'no tests'
    return 'evidence incomplete: ' + '; '.join(found['causes'][:3])
