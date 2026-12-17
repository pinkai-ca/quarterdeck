"""Shared fixtures: ship folders in temporary directories and a private tmux server."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import layout, owned, resources, sessions, scratch, servers, socket_paths, socket_roots
from tests.testrunner.socket_paths import SOCKET_LIMIT, SOCKET_MARGIN, SESSION_PREFIX

OPENBLAS_AT_IMPORT = os.environ.get('OPENBLAS_NUM_THREADS')
ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
MARK_PATIENCE = 5.0  # seconds another controller may take between creating its mark and writing it
TEST_TICK = 0.1  # seconds: every test ship's declared [ship] tick, so the service passes quickly (production: 1.0)


@pytest.fixture
def retirement_clock(monkeypatch):
    """Keep retirement work counts independent of the time taken by filesystem operations."""
    from quarterdeck import post_retirement

    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(post_retirement, 'time', SimpleNamespace(monotonic=lambda: clock.now, time=time.time))
    return clock


def socket_project():
    """The canonical Git common project, shared by all its linked worktrees."""
    common = Path(subprocess.check_output(
        ['git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        text=True, stderr=subprocess.PIPE).strip())
    if common.name != '.git' or common.is_symlink() or not common.is_dir():
        raise OSError(f'Git common directory {common} is not a plain .git folder')
    if common.parent.lstat().st_uid != os.getuid():
        raise OSError(f'Git common project {common.parent} is not this user\'s directory')
    if common.parent.resolve() != common.parent:
        raise OSError(f'Git common project {common.parent} is reached through a link')
    return common.parent


def socket_parent():
    """A short project-owned socket root; inside a jail use its declared private anchor."""
    if os.environ.get('TESTRUNS_JAILED') == '1' and os.environ.get('TESTRUNS_SOCKETS'):
        anchor = Path(os.environ['TESTRUNS_SOCKETS'])
        anchor.mkdir(mode=0o700, parents=True, exist_ok=True)
        return anchor
    try:
        return socket_roots.ensure(socket_project(), layout.SOCKETS)
    except (OSError, subprocess.CalledProcessError, layout.Refused) as error:
        raise pytest.UsageError(f'cannot verify the project-owned socket anchor for {ROOT}: {error}') from error


PLAIN_TEMP_INPUT = 'qd_plain_temp'  # the controller's plain folder, handed to each xdist worker in its workerinput


def plain_temp(*, given=None):
    """TMPDIR of plain pytest: owned memory storage, or the drive fallback outside the framework checkout
    (scratch.plain_disk), never inside it, where a jailed seat is refused. The controller chooses and marks it
    before any worker starts; each worker is handed the controller's folder (`given`) and only reopens it, so all
    agree whatever their own TMPDIR says."""
    project = socket_project()
    outside = (ROOT, project)
    try:
        if given is not None:
            return scratch.plain_given(project, given, outside)
        memory = scratch.plain(project)
        if memory is not None:
            own_plain_temp(memory, os.open(memory, layout.DIRECTORY))
            return memory
        folder, descriptor = scratch.plain_disk(project, outside)
    except (layout.Refused, OSError) as error:
        raise pytest.UsageError(f'pytest working files: {error}') from error
    own_plain_temp(folder, descriptor)
    return folder


def own_plain_temp(folder, descriptor):
    """Mark a plain run's folder once, as a tool run's scratch is marked: a ship inside a marked folder never opens the
    account's key file, whatever its environment (keyfile.path). A valid mark stays; anything else there ends the
    session, since an unmarked folder would read as a real ship's."""
    from quarterdeck import keyfile

    try:
        try:
            owned.mark(descriptor)
        except FileExistsError:
            deadline = time.monotonic() + MARK_PATIENCE  # another run's controller between creating and writing it
            while not keyfile.marked(Path(folder)) and time.monotonic() < deadline:
                time.sleep(0.01)
    finally:
        os.close(descriptor)
    if not keyfile.marked(Path(folder)):
        raise pytest.UsageError(f'{folder}: its {owned.MARKER} is not a valid owner mark; remove that file and run again')


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """Direct pytest uses owned memory storage, retaining at most three failed tmp_path sessions. A run of tests/testrun.py has
    already given the run its own TMPDIR, HOME and caches in its scratch, and is left as it is."""
    try:
        config._qd_memory_limit = resources.apply_from_environment()
    except (ValueError, RuntimeError) as error:
        raise pytest.UsageError(str(error)) from error
    from quarterdeck import keyfile
    os.environ[keyfile.TEST_CONFIG] = '/nonexistent/quarterdeck-test-config'  # never the account's key file
    # Native tmux must not infer the caller's live server or pane.
    os.environ.pop('TMUX', None)
    os.environ.pop('TMUX_PANE', None)
    config._qd_synthetic_memory_checks = set()
    config.addinivalue_line('markers', 'real_disks: this test reads disks through the real watch.disks, under its own '
                                       'synthetic statvfs or alert threshold (fixed_disk_readings stands aside)')
    if os.environ.get('TESTRUNS_RUN'):
        return
    workerinput = getattr(config, 'workerinput', None)
    if workerinput is None:
        folder = plain_temp()
    elif workerinput.get(PLAIN_TEMP_INPUT):
        folder = plain_temp(given=workerinput[PLAIN_TEMP_INPUT])
    else:
        raise pytest.UsageError('pytest working files: this xdist worker was handed no folder by its controller')
    os.environ['TMPDIR'] = str(folder)
    config._qd_scratch_path = folder
    extra = [Path(config.option.basetemp).absolute()] if config.option.basetemp else []
    extra = [path for path in extra if scratch.in_memory(path)]
    # pytest makes a given --basetemp only when a test first asks for tmp_path: it is deferred, never the session's
    # own folder, which plain_temp has just made.
    config._qd_scratch_monitor = (scratch.Monitor(folder, deferred=extra)
                                  if scratch.in_memory(folder) else None)
    tempfile.tempdir = None  # gettempdir() reads TMPDIR again


def memory_roots():
    """Read the shared-memory root names and identities; the census never removes anything."""
    prefix = f'qd-{os.getuid()}-'
    found = {}
    with os.scandir('/dev/shm') as entries:
        for entry in entries:
            if entry.name.startswith(prefix):
                try:
                    found[entry.name] = layout.identity(entry.stat(follow_symlinks=False))
                except FileNotFoundError:
                    pass  # a concurrent test finished its own teardown
    return found


def pytest_sessionstart(session):
    config = session.config
    if not hasattr(config, 'workerinput'):
        config._qd_memory_roots_before = memory_roots()
    monitor = getattr(config, '_qd_scratch_monitor', None)
    if monitor is not None and not hasattr(config, 'workerinput'):
        config._qd_scratch_observer = scratch.PlainMonitor(
            monitor.paths[0], [path for path in monitor.paths[1:] if path not in monitor.deferred],
            [path for path in monitor.paths[1:] if path in monitor.deferred])


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, 'workerinput'):
        session.config.workeroutput['qd_synthetic_memory_checks'] = sorted(
            session.config._qd_synthetic_memory_checks)
        return
    observer = getattr(session.config, '_qd_scratch_observer', None)
    refusals = []
    if observer is not None:
        try:
            refusal = observer.finish()['refusal']
        except (layout.Refused, OSError, ValueError, subprocess.TimeoutExpired) as error:
            refusal = str(error)
        if refusal:
            refusals.append(refusal)
    before = getattr(session.config, '_qd_memory_roots_before', None)
    if before is not None:
        try:
            after = memory_roots()
            reporter = session.config.pluginmanager.get_plugin('terminalreporter')
            if reporter:
                reporter.write_line(f'pytest shared-memory roots: before={len(before)}, after={len(after)}; '
                                    'synthetic projects checked separately; census removes nothing')
            remaining = []
            for value in sorted(session.config._qd_synthetic_memory_checks):
                path = Path(value)
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                remaining.append(value)
            if remaining:
                refusals.append('synthetic project memory roots remain after the suite: '
                                + ', '.join(remaining) + '; reported only, nothing removed')
        except OSError as error:
            refusals.append(f'cannot complete shared-memory root census: {error}')
    if refusals:
        session.exitstatus = pytest.ExitCode.USAGE_ERROR
        reporter = session.config.pluginmanager.get_plugin('terminalreporter')
        if reporter:
            for refusal in refusals:
                reporter.write_line('pytest: refused: ' + refusal, red=True)


def pytest_report_header(config):
    startup = (f'OPENBLAS_NUM_THREADS={OPENBLAS_AT_IMPORT!r} observed at conftest import; '
               'earlier plugin-import timing is unverified')
    if OPENBLAS_AT_IMPORT != '1':
        startup += '; required: set OPENBLAS_NUM_THREADS=1 before starting pytest; setting it now is too late'
    working = f'pytest working files: {getattr(config, "_qd_scratch_path", os.environ.get("TMPDIR"))}'
    return [working, f'test memory limit: RLIMIT_AS soft=hard={config._qd_memory_limit} bytes (children inherit)', startup]


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    # The controller's own plain folder, chosen and marked before any worker starts (a tool run gives none).
    folder = getattr(node.config, '_qd_scratch_path', None)
    if folder is not None:
        node.workerinput[PLAIN_TEMP_INPUT] = str(folder)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    # xdist only receives workeroutput when the worker reaches session finish.
    output = getattr(node, 'workeroutput', None)
    if output is not None:
        node.config._qd_synthetic_memory_checks.update(output.get('qd_synthetic_memory_checks', []))


class SyntheticMemoryRoots:
    """Derived roots of this test's temporary projects, never roots found by a shared-folder scan."""

    def __init__(self, tmp_path, checks):
        self.tmp_path = tmp_path
        self.checks = checks
        self.bases = set(scratch.candidates()) | {tmp_path}
        self.named = {}  # project path -> (its folder identity, its frozen root name), fixed when it is named

    def name(self, project):
        """A synthetic project this test made under its own tmp_path whose inner pytest may take memory storage
        without ever making .testruns there. Its root at every base is in the census from now on, so a teardown
        that is refused, cut short or never reached is still reported; its exact name is all teardown removes.

        The path must be absolute, already normal (no '.', '..', doubled or trailing separator), and exactly its own
        real path: no linked component anywhere. It must lie strictly inside this test's real tmp_path, on its
        device, every component a plain folder. Its identity and root name are fixed now; nothing is recorded
        unless every check passes."""
        raw = os.fspath(project)
        refused = f"{raw}: a synthetic project must be a plain folder strictly inside this test's tmp_path"
        if not os.path.isabs(raw) or os.path.normpath(raw) != raw or raw.startswith('//'):
            raise layout.Refused(refused + ' (an absolute, normal path)')
        given, home = Path(raw), Path(self.tmp_path)
        try:
            real, real_home = given.resolve(strict=True), home.resolve(strict=True)
        except (OSError, RuntimeError):
            raise layout.Refused(refused + ' (it does not resolve)') from None
        if real != given or real_home != home or real == home or not real.is_relative_to(home):
            raise layout.Refused(refused + ' (no link, no way out, and not tmp_path itself)')
        device = os.lstat(home).st_dev
        for folder in [*reversed(real.parents[:len(real.parents) - len(home.parents) - 1]), real]:
            info = os.lstat(folder)
            if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
                raise layout.Refused(refused + f' ({folder} is not a plain folder on its device)')
        frozen = (layout.identity(os.lstat(real)), scratch.project_name(real))
        self.named[real] = frozen
        for base in self.bases:
            self.checks.add(str(base / frozen[1]))
        return real

    def unchanged(self, project):
        """Whether a named project still stands at its exact path with the identity it had when it was named."""
        identity, _ = self.named[project]
        try:
            info = os.lstat(project)
            return (stat.S_ISDIR(info.st_mode) and layout.identity(info) == identity
                    and project.resolve(strict=True) == project)
        except (OSError, RuntimeError):
            return False

    def projects(self):
        projects, local_roots = set(self.named), []
        primary = self.tmp_path / 'p'
        if primary.is_dir() and not primary.is_symlink():
            projects.add(primary)
        for folder, dirs, files in os.walk(self.tmp_path, followlinks=False):
            path = Path(folder)
            if '.testruns' in dirs:
                projects.add(path)
            if 'pyvenv.cfg' in files:
                dirs[:] = []  # installed environments contain no separate synthetic projects
                continue
            for name in dirs:
                if name.startswith(f'qd-{os.getuid()}-'):
                    local_roots.append(path / name)
            dirs[:] = [name for name in dirs if name not in ('.git', '.testruns')
                       and not name.startswith(f'qd-{os.getuid()}-')]
        names = {scratch.project_name(project) for project in projects}
        for root in local_roots:
            if root.name in names:
                self.bases.add(root.parent)
        return projects

    def open_root(self, project, base):
        """Open the derived root by name, never following a link; a shared base must be tmpfs or ramfs.

        A base inside this test's own tmp_path stands in for memory. Where it is memory it opens through the
        tool's own scratch.memory_root, as every base does. Where the basetemp is on disk, as on a runner
        without a large tmpfs, it opens the same way without asking the mount, since the test made it there.
        Every other check of the teardown is the same for both."""
        if not base.is_relative_to(self.tmp_path):
            # A nested CI-layout controller can create real memory scratch even when its parent models disk only.
            return scratch.memory_root(project, base, create=False, physical=True)
        if not base.is_absolute() or base.resolve() != base:
            raise layout.Refused(f'{base}: memory storage base is not an absolute plain path')
        fd = os.open(base, layout.DIRECTORY)
        try:
            if not scratch.filesystem(fd):
                path = base / scratch.project_name(project)
                return path, layout.open_child(fd, path.name, path, create=False, device=os.fstat(fd).st_dev)
        finally:
            os.close(fd)
        return scratch.memory_root(project, base, create=False)

    def finish(self):
        failures = []
        for project in sorted(self.projects()):
            if project in self.named:
                name = self.named[project][1]  # frozen when named; never worked out again
                if not self.unchanged(project):
                    failures.append(f'{project}: named project missing, replaced or linked since it was named; '
                                    f'its root {name} is held for the census')
                    continue
            else:
                name = scratch.project_name(project)
            for base in sorted(self.bases):
                path = base / name
                self.checks.add(str(path))
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                try:
                    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                            or stat.S_IMODE(info.st_mode) != 0o700):
                        raise layout.Refused(f'{path}: synthetic memory root is not our private plain directory')
                    where, descriptor = self.open_root(project, base)
                    try:
                        expected = layout.identity(os.fstat(descriptor))
                        if layout.identity(info) != expected:
                            raise layout.Refused(f'{path}: synthetic memory root changed before teardown')
                        parent = os.open(base, layout.DIRECTORY)
                        try:
                            owned.remove(parent, name, expected, where)
                        finally:
                            os.close(parent)
                    finally:
                        os.close(descriptor)
                except (OSError, layout.Refused) as error:
                    failures.append(str(error))
        if failures:
            pytest.fail('synthetic memory cleanup held: ' + '; '.join(failures))


CURRENT_SYNTHETIC_ROOTS: list = []  # this test's teardown, for helpers that make a project and hold no fixture


def synthetic_project(project):
    """Name a project a test made, for the running test's own teardown and census (SyntheticMemoryRoots.name)."""
    if not CURRENT_SYNTHETIC_ROOTS:
        raise layout.Refused(f'{project}: no running test to name this synthetic project to')
    return CURRENT_SYNTHETIC_ROOTS[-1].name(project)


def _synthetic_roots_lifecycle(tmp_path, checks):
    """One test's teardown: current while the test runs, removed from the current list even if the test raises,
    and finished once the test has ended."""
    roots = SyntheticMemoryRoots(tmp_path, checks)
    CURRENT_SYNTHETIC_ROOTS.append(roots)
    try:
        yield roots
    finally:
        CURRENT_SYNTHETIC_ROOTS.remove(roots)
    roots.finish()


@pytest.fixture(autouse=True)
def synthetic_memory_roots(tmp_path, request):
    yield from _synthetic_roots_lifecycle(tmp_path, request.config._qd_synthetic_memory_checks)


@pytest.fixture
def monkeypatch(synthetic_memory_roots):
    """Undo test patches before exact-root teardown uses filesystem and scratch functions."""
    with pytest.MonkeyPatch.context() as patch:
        yield patch


@pytest.fixture(autouse=True)
def lease_timer(monkeypatch):
    """A throwaway's lifetime timer, stood in within the test's process: it takes the scratch's timer lock as the real
    timer would, so a gate sees it running, and gives it back when the test ends. A test that proves the real timer
    puts disposable_lease._spawn back itself."""
    from quarterdeck import disposable_lease

    held = []

    def spawn(root):
        descriptor = disposable_lease.take(root)
        if descriptor is not None:
            held.append(descriptor)
            disposable_lease.record_owner(root)  # as the real timer names itself once its lock is held
        return None

    monkeypatch.setattr(disposable_lease, 'spawn', spawn)
    yield SimpleNamespace(held=held)
    for descriptor in held:
        os.close(descriptor)


@pytest.fixture(autouse=True)
def drill_evidence(tmp_path, monkeypatch):
    """Where a drill this test runs copies its scratch before removing it (drill.EVIDENCE_VARIABLE). The copy stays in
    the test's own tmp_path and goes with it; only a failed test's copy is moved out, and only where the workflow
    names a folder for it (DRILL_RETAINED)."""
    folder = tmp_path / 'drill-evidence'
    monkeypatch.setenv('QD_DRILL_EVIDENCE', str(folder))
    yield folder


@pytest.fixture(autouse=True)
def local_drill_evidence(tmp_path, monkeypatch):
    """Stage the generated drydock's diagnostics until pytest has the test result."""
    if not os.environ.get('TESTRUN_EVIDENCE'):
        return None
    folder = tmp_path / 'synthetic-drill-evidence'
    monkeypatch.setenv('QD_DRILL_FAILURE_EVIDENCE', str(folder))
    return folder


@pytest.fixture(autouse=True)
def per_test_tmpdir(tmp_path, monkeypatch):
    """Every child starts with temporary files inside this test's lifetime, including tool runs."""
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    if call.excinfo is not None and call.excinfo.errisinstance(MemoryError):
        call.excinfo.value.add_note(f'test memory limit: RLIMIT_AS {item.config._qd_memory_limit} bytes; '
                                  'allocation refused within this test process')
    outcome = yield
    report = outcome.get_result()
    retain_drill_evidence(item, report)
    if evidence := os.environ.get('TESTRUN_EVIDENCE'):
        retain_drill_evidence(item, report, source='local_drill_evidence',
                              destination=Path(evidence) / 'failed-drills')


# A failed drill-backed test's scratch, kept for the workflow's screened upload. Every test is given a folder of its
# own, in its tmp_path, where a drill it runs copies its scratch before removing it (drill_evidence,
# drill.EVIDENCE_VARIABLE). When a phase of a test fails and the workflow names a retention folder in DRILL_RETAINED,
# that copy is moved there under the test's name; a passing test's copy, a failed test that ran no drill, and every run
# without DRILL_RETAINED move no whole-scratch copy. The workflow screens that copy before upload. The local test
# tool stages only the generated drydock's selected diagnostics with local_drill_evidence.
DRILL_RETAINED = "QD_CI_DRILL_EVIDENCE"  # the workflow's folder for a failed drill-backed test's scratch


def _retained_name(nodeid: str, when: str) -> str:
    return (re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid).strip("_")[:160] or "test") + f"-{when}"


def retain_drill_evidence(item, report, *, source='drill_evidence', destination: Path | None = None) -> Path | None:
    """Move this failed test phase's drill evidence into the workflow or test tool's staging folder.
    Never raises: a test's own result stands whatever happens here."""
    if not report.failed:
        return None
    if destination is None:
        if not (retained := os.environ.get(DRILL_RETAINED)):
            return None
        destination = Path(retained)
    folder = getattr(item, "funcargs", {}).get(source)
    try:
        if not isinstance(folder, Path) or folder.is_symlink() or not folder.is_dir() or not any(folder.iterdir()):
            return None
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = destination / _retained_name(item.nodeid, report.when)
        for number in range(2, 100):
            if not os.path.lexists(target):
                break
            target = destination / f"{_retained_name(item.nodeid, report.when)}-{number}"
        shutil.move(str(folder), str(target))
        return target
    except OSError as error:
        print(f"drill scratch of {item.nodeid} not retained: {type(error).__name__}", file=sys.stderr)
        return None


def socket_container_entries(descriptor):
    """Failure diagnostics from the held directory: names and lstat metadata, never contents."""
    now = time.time_ns()
    labels = {stat.S_IFDIR: 'directory', stat.S_IFREG: 'regular', stat.S_IFSOCK: 'socket',
              stat.S_IFLNK: 'symlink', stat.S_IFIFO: 'fifo', stat.S_IFCHR: 'character', stat.S_IFBLK: 'block'}
    remaining = []
    with os.scandir(descriptor) as entries:
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
                remaining.append(dict(name=entry.name, lstat_type=labels.get(stat.S_IFMT(info.st_mode), 'unknown'),
                                      mtime_age_seconds=round((now - info.st_mtime_ns) / 1_000_000_000, 6)))
            except OSError as error:
                remaining.append(dict(name=entry.name, lstat_type='unavailable', mtime_age_seconds=None,
                                      error=type(error).__name__))
    return sorted(remaining, key=lambda entry: entry['name'])


@contextmanager
def socket_container(parent, prefix, *, record=False):
    """Own this exact empty container through setup failure; never erase a peer or replacement."""
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    failure = None
    token = None
    try:
        token = sessions.register(parent, folder, descriptor) if record else None
        yield folder
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            actual, original = folder.lstat(), os.fstat(descriptor)
            if (actual.st_dev, actual.st_ino) != (original.st_dev, original.st_ino):
                raise OSError('container identity changed')
            if token is not None:
                sessions.unmark_empty(descriptor, token)
            folder.rmdir()
        except OSError as error:
            detail = f'test socket container retained: {folder}: {error}'
            try:
                detail += f'; remaining entries: {socket_container_entries(descriptor)!r}'
            except OSError as unavailable:
                detail += f'; remaining entry metadata unavailable: {type(unavailable).__name__}'
            if failure is not None:
                failure.add_note(detail)
            else:
                pytest.fail(detail)
        finally:
            os.close(descriptor)


@pytest.fixture(scope='session', autouse=True)
def record_private_servers(private_socket_root):
    """Persist creator-verified births for interrupted-run cleanup, without changing production code."""
    from quarterdeck.tmux_socket import OwnedSocket

    original = OwnedSocket.record

    def record(owner, held, query):
        original(owner, held, query)
        servers.record(owner)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OwnedSocket, 'record', record)
        yield


@pytest.fixture(scope='session', autouse=True)
def private_socket_root():
    """Even legacy named no-server probes must stay outside the user's socket directory."""
    previous = os.environ.get('TMUX_TMPDIR')
    parent = Path(previous).expanduser().resolve() if previous else socket_parent()
    parent.mkdir(parents=True, exist_ok=True)
    try:
        socket_paths.check(parent)
    except layout.Refused as error:
        raise pytest.UsageError(str(error)) from error
    with socket_container(parent, SESSION_PREFIX, record=sessions.automatic(parent)) as folder:
        os.environ['TMUX_TMPDIR'] = str(folder)
        try:
            yield folder
        finally:
            if previous is None:
                os.environ.pop('TMUX_TMPDIR', None)
            else:
                os.environ['TMUX_TMPDIR'] = previous
            native = folder / f'tmux-{os.getuid()}'
            try:
                native.rmdir()  # only an empty directory in this fresh owned test root
            except FileNotFoundError:
                pass


@pytest.fixture(scope='session')
def short_folder_parent(private_socket_root):
    """Where short test folders are made: beside the session's container on its socket parent, which leaves room for
    nested socket paths. A parent inside the project's own fixed-length socket roots is kept as it is: this suite's own
    runs and the nested runs its tests start. So is a parent under the s or r anchor of another fixed-length root of
    this user that verifies strictly (socket_roots.verified_anchor): a nested run in an independent clone, as under the
    test tool's CI layout, inherits its outer run's anchor in the root derived from the tool's project, whose name it
    cannot derive itself. A parent from outside them (a hosted runner's long temp path, given as TMUX_TMPDIR) is kept
    only where a short folder there can still anchor one nested run within the same allowance; otherwise short folders
    go to the project's own socket root, the one a plain pytest run with no anchor inherited uses (socket_parent).
    Each folder is still the test's own and removed at its end."""
    parent = private_socket_root.parent
    if socket_paths.nested_fits(parent):
        return parent
    try:
        own = parent.is_relative_to(socket_roots.path(socket_project())) or socket_roots.verified_anchor(parent)
    except (OSError, subprocess.CalledProcessError) as error:
        raise pytest.UsageError(f'cannot name the project-owned socket root for {ROOT}: {error}') from error
    return parent if own else socket_parent()


@pytest.fixture
def short_test_folder(short_folder_parent, request):
    """Allocate on the socket anchor and clean up even if the caller's setup fails.

    The one exception is the write-bound deep-tree fixture. It deliberately
    exceeds PATH_MAX and must keep its memory placement outside the measured run.
    """
    def make():
        # Use a sibling of the session directory to leave room for nested socket paths.
        folder = tempfile.TemporaryDirectory(prefix='', dir=short_folder_parent)
        request.addfinalizer(folder.cleanup)
        return folder

    return make


@pytest.fixture(autouse=True)
def no_default_tmux_server(monkeypatch):
    """A ship's search for tmux's default server, where it ran before it had its own, finds none in a test:
    the person's own server, in /tmp, is never read. A test of that search names its own private stand-in."""
    from quarterdeck import tmux as tmuxmod

    monkeypatch.setattr(tmuxmod, '_default_sockets', lambda: [])


class KeyFile:
    """A scratch key file, the one this test's ships read (keyfile.TEST_CONFIG)."""

    def __init__(self, path):
        self.path = path

    def write(self, **keys):
        """Keys by name, an underscore in the argument standing for the name's hyphen."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        self.path.write_text(''.join(f'{name.replace("_", "-")} = "{value}"\n' for name, value in keys.items()))
        self.path.chmod(0o600)
        return self.path


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    from quarterdeck import keyfile

    config = tmp_path / 'scratch-config'
    monkeypatch.setenv(keyfile.TEST_CONFIG, str(config))
    return KeyFile(config / 'quarterdeck' / 'keys.toml')


@pytest.fixture
def program_at_rest(monkeypatch):
    """Opt in when a hand restart or fresh start of a stand-in program is in a test whose subject is not what waits in
    that program: the input proof (end_proof) reads one constant reading with nothing waiting, as a stand-in screen
    and record that model none of it cannot. Every reading is recorded, (seat, verb), so a test can show its route
    reached the proof. The proof itself is tested in test_restart_input_proof.py."""
    from quarterdeck import end_proof

    readings = []

    def read(seat, verb):
        readings.append((seat.name, verb))
        return end_proof.Reading(('stand-in program at rest',), False)

    monkeypatch.setattr(end_proof, 'read', read)
    return readings


@pytest.fixture(autouse=True)
def fixed_disk_readings(request, monkeypatch):
    """Every test reads a fixed disk reading: a fresh empty list, so no filesystem is nearly full. This machine's own
    disk never reaches a test's status line, whatever its room. A test of the disk reading itself is marked
    ``real_disks`` and reads through the real ``watch.disks``, under its own synthetic statvfs or threshold. A test
    that patches ``watch.disks`` with its own alert does so after this fixture, so its alert stands."""
    if request.node.get_closest_marker('real_disks') is not None:
        return
    from quarterdeck import watch

    monkeypatch.setattr(watch, 'disks', lambda paths: [])


# The ship's own qd, run with the fixed disk reading: the service a test starts with ``qd up`` is a process of its own,
# which no monkeypatch reaches. It runs the real console entry, unchanged, and the status collector the service execs
# (status_worker.COMMAND) under the same reading, as tests/integration/test_status_service_reading_ordinary.py does.
SERVICE_COLLECTOR = '''import os, sys
from unittest.mock import patch
from quarterdeck import status_worker, watch
with patch.object(watch, 'disks', lambda paths: []), os.fdopen(int(sys.argv[1]), 'r+b') as channel:
    status_worker._worker(channel, int(sys.argv[2]))
'''
SERVICE_QD = '''#!{python} -I
"""The ship's own qd under the tests' fixed disk reading (tests/conftest.py, service_disk_room)."""
import sys
from unittest.mock import patch

from quarterdeck import console_main, status_worker, watch

COLLECTOR = (sys.executable, '-I', '-c', {collector!r})
with patch.object(watch, 'disks', lambda paths: []), patch.object(status_worker, 'COMMAND', COLLECTOR):
    sys.exit(console_main())
'''


@pytest.fixture
def service_disk_room(tmp_path, monkeypatch):
    """Opt in where a test starts a ship's real service (qd up) and its reading must not carry this machine's disk:
    the service, and the status collector it execs, read the same fixed empty disk reading as the test. Only the qd
    the service is started with changes, to one that runs the real console entry under that reading; the seats' qd,
    the service's startup and its publications are the ship's own."""
    from quarterdeck import service, servicectl

    folder = tmp_path / 'service-disk-room'
    folder.mkdir()
    wrapper = folder / 'qd'
    wrapper.write_text(SERVICE_QD.format(python=sys.executable, collector=SERVICE_COLLECTOR))
    wrapper.chmod(0o700)
    original = servicectl.start

    def start(ship, qd=None, **options):
        return original(ship, wrapper if qd is None else qd, **options)

    monkeypatch.setattr(servicectl, 'start', start)
    monkeypatch.setattr(service, 'start', start)
    return wrapper


@pytest.fixture
def synthetic_disk_room(monkeypatch):
    """Opt in when disk pressure is outside the test's subject."""
    from quarterdeck import watch

    monkeypatch.setattr(watch, 'disks', lambda paths: [])


def synthetic_grok(folder: Path, monkeypatch) -> Path:
    """A synthetic ``grok`` file, never executed, alone on the PATH a seat's program is looked for on: a grok
    launch names the one program it selects, so a test of its arguments must not depend on the machine's grok."""
    from quarterdeck import seat as seat_module

    bin_dir = folder / 'synthetic-grok-bin'
    bin_dir.mkdir(exist_ok=True)
    program = bin_dir / 'grok'
    program.write_text('Synthetic grok program; never executed.\n')
    program.chmod(0o700)
    monkeypatch.setattr(seat_module, 'program_path', lambda: str(bin_dir))
    return program


@pytest.fixture
def synthetic_grok_program(tmp_path, monkeypatch) -> Path:
    return synthetic_grok(tmp_path, monkeypatch)


@pytest.fixture
def drydock(tmp_path: Path) -> Path:
    """A copy of ships/drydock in a temporary folder, not a repository."""
    from quarterdeck import ship as shipmod

    folder = tmp_path / "ships" / "drydock"
    shutil.copytree(ROOT / "ships" / "drydock", folder)
    file = folder / "ship.toml"
    file.write_text(shipmod.edit(file.read_text(), "ship", "tick", TEST_TICK))  # the copy only; ships/ is unchanged
    return folder


@pytest.fixture
def enterprise_ship(tmp_path: Path) -> Path:
    """The design's example ship, as its own repository with one commit."""
    folder = tmp_path / "ships" / "enterprise"
    folder.mkdir(parents=True)
    shutil.copy(FIXTURES / "ships" / "enterprise.toml", folder / "ship.toml")
    (folder / "orders.md").write_text("# Ship's orders: enterprise\n")
    git(folder, "init", "--quiet")
    git(folder, "config", "user.name", "test")
    git(folder, "config", "user.email", "t@example.org")
    git(folder, "add", ".")
    git(folder, "commit", "--quiet", "-m", "declare the ship")
    return folder


@pytest.fixture
def tmux():
    """A private tmux server for one test, never the user's."""
    from quarterdeck.tmux import Tmux

    server = Tmux.private(socket_parent())
    try:
        yield server
    finally:
        if not server.close():
            pytest.fail(f'private tmux cleanup held: {server.held}')


def git(folder: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="t@example.org",
               GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="t@example.org")
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env=env, check=True)
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def no_real_antigravity_usage(monkeypatch):
    """Service tests may read synthetic Google usage; never spend the operator's sign-in."""
    from datetime import datetime, timezone
    from quarterdeck.harness import antigravity
    from quarterdeck.harness.antigravity_program import AntigravityProgram
    from quarterdeck.harness.antigravity_quota import unknown

    monkeypatch.setattr(antigravity, "fetch_usage", lambda: unknown("synthetic usage unavailable", datetime.now(timezone.utc)))
    # Keep both PATH routes on the same injected result. Only generated executables opt back in.
    original = AntigravityProgram._default_usage
    monkeypatch.setattr(AntigravityProgram, "_default_usage", lambda self: antigravity.fetch_usage())
    return original
