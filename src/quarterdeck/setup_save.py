"""Freeze and save a new office and crew without choosing or loading a ship again."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import select
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import ship as ships
from .setup_answers import PROPOSAL_VERSION
from .ship import ShipError


class UnsupportedPlan(ShipError):
    """The ordinary wizard can still run here, but it cannot offer a proposal code."""


class SaveRefused(ShipError):
    """A fixed diagnostic from the coded path, safe to include in the stop report."""


@contextmanager
def open_folder(path: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(path.anchor, flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def identity_of(info):
    return info.st_dev, info.st_ino


def owned_folder(descriptor, path):
    info = os.fstat(descriptor)
    if info.st_uid != os.getuid():
        raise UnsupportedPlan(f"proposal codes require a folder owned by you: {str(path)!r}")
    return identity_of(info)


def require_absent(descriptor, path):
    try:
        os.stat(path.name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise UnsupportedPlan(f"proposal codes require this target to be absent: {str(path)!r}")


def write_line(line, stream_name):
    try:
        stream = getattr(sys, stream_name)
        text = line + "\n"
        if stream.write(text) != len(text):
            raise OSError("short output")
        stream.flush()
    except (AttributeError, OSError, UnicodeError, ValueError):
        raise ShipError(f"setup could not finish writing {stream_name}; nothing was saved") from None


def check_output():
    """Flush both streams and detect a disconnected pipe even on the unused stream."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        try:
            stream.flush()
            try:
                descriptor = stream.fileno()
            except (AttributeError, OSError) as error:
                # StringIO and other in-process streams need no descriptor check.
                if isinstance(error, OSError) and error.errno is not None:
                    raise
                continue
            poller = select.poll()
            poller.register(descriptor, 0)
            if poller.poll(0):
                raise OSError("output descriptor unavailable")
            os.write(descriptor, b"")
        except (AttributeError, OSError, ValueError):
            raise SaveRefused(f"setup could not finish writing {name}") from None


def write_failure(failure):
    """A second missing stream still leaves the caller with a failure exit status."""
    try:
        write_line(f"qd: {failure}", "stderr")
    except (Exception, KeyboardInterrupt):
        pass


OFFICE_TEMPLATES = ("ship.toml", "orders.md", "README.md", "roles/desk.md")


def coded_templates(resources: Path, *, read_companions: bool = True) -> dict[str, str]:
    """Check the proposal templates and capture companion text without following a link."""
    files = {}
    for kind, names in (("default", ("ship.toml", "orders.md")), ("office", OFFICE_TEMPLATES)):
        for name in names:
            path = resources / "ships" / kind / name
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
            try:
                with open_folder(path.parent) as parent:
                    with os.fdopen(os.open(path.name, flags, dir_fd=parent)) as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            raise OSError("template is not a regular file")
                        if read_companions and kind == "office" and name != "ship.toml":
                            files[name] = stream.read()
            except (OSError, UnicodeError):
                raise UnsupportedPlan(f"proposal codes require a readable real template at {str(path)!r}") from None
    return files


@dataclass(frozen=True)
class Repository:
    folder: Path
    files: tuple[tuple[str, bytes], ...]
    message: str


@dataclass(frozen=True)
class Plan:
    office: Repository
    crew: Repository
    mark: Path
    mark_bytes: bytes
    parents: tuple

    def code(self, summary, notes):
        canonical = {
            "version": PROPOSAL_VERSION,
            "proposal": summary,
            "notes": notes,
            "actions": {"check": "no", "start": "no"},
            "repositories": {
                str(repo.folder): {
                    "before": "absent",
                    "files": {name: content.hex() for name, content in repo.files},
                    "commit_message": repo.message,
                }
                for repo in (self.office, self.crew)
            },
            "default": {"path": str(self.mark), "before": "absent", "bytes": self.mark_bytes.hex()},
        }
        data = json.dumps(canonical, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return f"{PROPOSAL_VERSION}:{hashlib.sha256(data.encode('ascii')).hexdigest()}"


def targets(project, crew):
    office, ships_folder = project / "office", project / "ships"
    if crew.parent != ships_folder or crew.name in ships.TEMPLATES:
        raise UnsupportedPlan("proposal codes require a new crew folder directly under the project's ships folder")
    mark = ships_folder / ships.MARK
    parents = []
    for folder, paths in ((project, (office,)), (ships_folder, (crew, mark))):
        try:
            with open_folder(folder) as descriptor:
                parents.append((folder, owned_folder(descriptor, folder)))
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=descriptor, effective_ids=True):
                    raise UnsupportedPlan(f"proposal codes require a writable folder at {str(folder)!r}")
                for path in paths:
                    require_absent(descriptor, path)
        except OSError:
            raise UnsupportedPlan(f"proposal codes require a readable real folder at {str(folder)!r}") from None
    return office, mark, tuple(parents)


def freeze(project, crew, office_files, crew_files):
    office, mark, parents = targets(project, crew)

    def repository(folder, files, message):
        return Repository(folder, tuple((name, content.encode("utf-8")) for name, content in files.items()), message)

    return Plan(repository(office, office_files, "qd init: declare office"),
                repository(crew, crew_files, "qd setup: declare crew"),
                mark, (crew.name + "\n").encode("utf-8"), parents)


class Save:
    """Track completed operations so a refusal reports the state this invocation reached."""

    def __init__(self, plan: Plan):
        self.plan = plan
        self.folders = dict(plan.parents)
        self.saved = {}
        self.committed = []
        self.temporary = {}
        self.attempted_folder = None
        self.began = False
        self.completed = False
        self.step = "initial target checks"

    @contextmanager
    def folder(self, path):
        with open_folder(path) as descriptor:
            if owned_folder(descriptor, path) != self.folders[path]:
                raise SaveRefused(f"folder changed: {str(path)!r}")
            yield descriptor

    def absent(self, path):
        with self.folder(path.parent) as descriptor:
            require_absent(descriptor, path)

    def mkdir(self, path):
        self.step = f"create folder {str(path)!r}"
        with self.folder(path.parent) as parent:
            self.began = True
            self.attempted_folder = path
            os.mkdir(path.name, dir_fd=parent)
            self.folders[path] = None  # Record creation even if opening the new folder fails.
            self.attempted_folder = None
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            descriptor = os.open(path.name, flags, dir_fd=parent)
            try:
                self.folders[path] = owned_folder(descriptor, path)
            finally:
                os.close(descriptor)

    def check_file_identity(self, parent, path, file_identity):
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (identity_of(current) != file_identity or not stat.S_ISREG(current.st_mode)
                or current.st_uid != os.getuid()):
            raise SaveRefused(f"file replaced or unsafe: {str(path)!r}")

    def unlink_temporary(self, parent, temporary, file_identity):
        self.check_file_identity(parent, temporary, file_identity)
        os.unlink(temporary.name, dir_fd=parent)

    def write(self, path, content):
        self.step = f"open folder for {str(path)!r}"
        with self.folder(path.parent) as parent:
            temporary = path.with_name(f".qd-setup-{secrets.token_hex(8)}.tmp")
            self.temporary[temporary] = path
            self.step = f"create temporary file for {str(path)!r}"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            self.began = True
            descriptor = os.open(temporary.name, flags, 0o666, dir_fd=parent)
            file_identity = None
            try:
                try:
                    file_identity = identity_of(os.fstat(descriptor))
                    self.step = f"write temporary file for {str(path)!r}"
                    remaining = memoryview(content)
                    while remaining:
                        count = os.write(descriptor, remaining)
                        if count <= 0:
                            raise SaveRefused("temporary file write made no progress")
                        remaining = remaining[count:]
                except (Exception, KeyboardInterrupt):
                    try:
                        os.close(descriptor)
                    except (Exception, KeyboardInterrupt):
                        pass  # Keep the original stop and inspect only the exact temporary name.
                    raise
                self.step = f"close temporary file for {str(path)!r}"
                os.close(descriptor)
                self.step = f"publish {str(path)!r}"
                self.check_file_identity(parent, temporary, file_identity)
                os.link(temporary.name, path.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                self.check_file_identity(parent, path, file_identity)
                self.saved[path] = (content, file_identity)
            except (Exception, KeyboardInterrupt):
                if file_identity is not None:
                    try:
                        self.unlink_temporary(parent, temporary, file_identity)
                    except (Exception, KeyboardInterrupt):
                        pass  # The stop report accounts for the name without retrying or searching.
                raise
            self.step = f"remove temporary link for {str(path)!r}"
            self.unlink_temporary(parent, temporary, file_identity)

    def verify(self, path):
        expected, file_identity = self.saved[path]
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            with self.folder(path.parent) as parent:
                with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                            or info.st_nlink != 1 or identity_of(info) != file_identity):
                        raise SaveRefused(f"saved file replaced or unsafe: {str(path)!r}")
                    if stream.read(len(expected) + 1) != expected:
                        raise SaveRefused(f"saved file changed: {str(path)!r}")
                    later = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    if (identity_of(later), later.st_ctime_ns) != (file_identity, info.st_ctime_ns):
                        raise SaveRefused(f"saved file changed while it was checked: {str(path)!r}")
        except OSError:
            raise SaveRefused(f"saved file missing, unreadable or unsafe: {str(path)!r}") from None

    def verify_before_next_step(self):
        for path in self.saved:
            self.verify(path)
        for path in (self.plan.office.folder, self.plan.crew.folder, self.plan.mark):
            if path not in self.folders and path not in self.saved:
                self.absent(path)

    def git(self, folder, *args):
        command = "commit" if args[0] == "-c" else args[0]
        self.step = f"Git {command} in {str(folder)!r}"
        self.verify_before_next_step()
        try:
            output = ships._git(folder, *args)
        except ShipError:
            # Git diagnostics can include private configuration and hook output.
            raise SaveRefused(f"Git {command} failed in {str(folder)!r}") from None
        if command == "commit":
            self.committed.append(folder)
        self.step = f"check saved files after {self.step}"
        self.verify_before_next_step()
        return output

    def repository(self, repo, identity):
        self.step = f"check targets before creating {str(repo.folder)!r}"
        self.verify_before_next_step()
        self.mkdir(repo.folder)
        for name, content in repo.files:
            path = repo.folder / name
            if path.parent not in self.folders:
                self.mkdir(path.parent)
            self.write(path, content)
        self.git(repo.folder, "init", "--quiet")
        if ships.commit(repo.folder, [name for name, _ in repo.files], repo.message,
                        identity=identity, git=self.git) == "nothing":
            raise SaveRefused(f"Git made no first commit in {str(repo.folder)!r}")
        if repo is self.plan.office:
            self.git(repo.folder, "rev-parse", "--verify", "HEAD")

    def presence(self, path):
        try:
            with self.folder(path.parent) as parent:
                try:
                    info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    return "absent", None
                return "present", info
        except (Exception, KeyboardInterrupt):
            return "unknown", None

    def temporary_states(self):
        states = []
        for temporary, planned in self.temporary.items():
            state, info = self.presence(temporary)
            state = {"absent": "proved gone", "present": "remains", "unknown": "unknown"}[state]
            planned_state, planned_info = self.presence(planned)
            if (info is not None and planned_info is not None and stat.S_ISREG(info.st_mode)
                    and identity_of(info) == identity_of(planned_info)):
                state += f"; extra hard link to {str(planned)!r}"
            elif planned not in self.saved:
                state += f"; planned path {str(planned)!r} is {planned_state}"
            states.append(f"{str(temporary)!r} ({state})")
        return ", ".join(states) or "none"

    def failure(self, error):
        created = self.folders.keys() - dict(self.plan.parents).keys()
        folders = ", ".join(repr(str(path)) for path in sorted(created)) or "none"
        files = ", ".join(repr(str(path)) for path in self.saved) or "none"
        commits = ", ".join(repr(str(path)) for path in self.committed) or "none"
        reason = str(error) if isinstance(error, (SaveRefused, UnsupportedPlan)) else type(error).__name__
        before_write = " Nothing was saved." if not self.began else ""
        pending_folder = ""
        if self.attempted_folder is not None:
            state, _ = self.presence(self.attempted_folder)
            pending_folder = f" Unconfirmed folder create: {str(self.attempted_folder)!r} ({state})."
        mark, _ = self.presence(self.plan.mark)
        outcome = ("The save checks completed before the output failed." if self.completed
                   else "This coded setup cannot continue from this state.")
        return (f"coded setup stopped at {self.step}: {reason}.{before_write} "
                f"Folders created: {folders}. Planned files written: {files}. "
                f"Git commit commands succeeded in: {commits}. Default mark: {mark}.{pending_folder} "
                f"Temporary paths: {self.temporary_states()}. {outcome}")

    def run(self, resolve_identity, emit_result):
        try:
            self.step = "resolve Git identity"
            identity = resolve_identity()
            self.step = "check output before saving"
            check_output()
            self.repository(self.plan.office, identity)
            self.repository(self.plan.crew, identity)
            self.step = "final target and file checks"
            self.verify_before_next_step()
            # law: one-folder
            self.write(self.plan.mark, self.plan.mark_bytes)
            self.step = "verify default mark"
            self.verify(self.plan.mark)
            self.step = "verify temporary paths were removed"
            for path in self.temporary:
                if self.presence(path)[0] != "absent":
                    raise SaveRefused(f"could not prove the temporary path is gone: {str(path)!r}")
            self.completed = True
            self.step = "write the result after saving"
            shown = emit_result([f"Setup saved the planned office files at {str(self.plan.office.folder)!r}, "
                                 f"the planned crew files at {str(self.plan.crew.folder)!r}, "
                                 f"and the default mark at {str(self.plan.mark)!r}. Readiness was not checked.",
                                 "Temporary paths created for this save were removed."])
            if not shown:
                # The output layer treats a closed pipe after a completed act as success.
                write_failure(self.failure(SaveRefused("stdout closed")))
        except (Exception, KeyboardInterrupt) as error:
            return self.failure(error)
        return None
