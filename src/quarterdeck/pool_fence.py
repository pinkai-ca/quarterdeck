"""Disposable ships' private pools: every subscription pool of a throwaway staged under its own scratch.

A framework-created disposable ship (a drill copy, the daily live check's copy, or a ship that ``qd init
--disposable`` and ``qd setup`` raise in a marked project) is bound to one owned scratch root by one record,
``<root>/.qd-disposable/scratch.json``. The record is the source/target identity contract:

- ``root``: the scratch root's path, device and inode, and its owner. Nothing outside it is the throwaway's.
- ``ships``: each bound ship folder, relative to the root, with its device and inode and its tmux socket.
- each ship's ``pools``: the pool's name and provider as both declarations name them (target), the staged
  directory relative to the root with its device and inode, the credential file's name, and the source: the
  canonical credential path the staged link names and the device and inode of the source's sign-in directory.

The staged directory is the pool's ``config_dir`` in the throwaway's declaration. It holds one approved link,
its credential name pointing at the source credential. The account is shared, and a renewal retires the token
the other holders still have, so a strictly newer renewal of a throwaway seat is carried into that one source
file (``approved_source``; credential._carry_pool): under the source directory's own flock, judged against the
source by the adapter's freshness, and installed by one checked atomic rename in that directory. The staged
link stays; no other file of the source directory is written, no backup is kept, nothing is relinked there and
no live seat is touched. A target or freshness that cannot be proved is refused and the renewal stays in the
throwaway seat's home. A pool staged with a link stays linked: a missing link or a plain file in its place is
refused like a retargeted one. Only a standalone staged pool, whose program keeps no credential file and so was
staged with no source, keeps what it has in the staged directory. Staging reads metadata only; no credential is
opened.

At runtime every credential action, usage read, seat home and service start asks ``refusal`` first. A ship
found beside or under a scratch root that does not bind it, and a pool of a bound ship whose declared directory
is not its staged one, whose staged directory is reached through a link or has another identity, or which
holds a link other than the approved one, is refused: a mutated declaration never falls back to ordinary
behavior. A ship with no scratch record beside it is ordinary, and nothing here changes it.

A release qualification's private ship, made in the runtime of a bound ship, is bound in the same record with that
ship's own staged pools (``bind_nested``): its renewals carry to the same live file and its server and seats end with
the same lease. A ship anywhere in a bound ship's runtime without that binding is refused like any unbound ship, and
no ordinary reseed writes over a staged link (credential._reseed_pool).

The lifetime bound (disposable_lease) keeps its lease in the same record and reads the root, each ship and its
socket as written here.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
import secrets
from pathlib import Path
import stat
import tomllib
from urllib.parse import quote

from . import durable
from .ship import ShipError

SCRATCH = ".qd-disposable"
RECORD = "scratch.json"
POOLS = "pools"
VERSION = 1
LIMIT = 256 * 1024
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _component(name: str) -> str:
    return quote(name, safe="").replace(".", "%2E")


def _identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def _direct_root(folder: Path) -> Path | None:
    for candidate in (folder.parent, folder.parent.parent):
        if os.path.lexists(candidate / SCRATCH):
            return candidate
    return None


def root_of(folder: Path) -> Path | None:
    """The scratch root a ship folder sits beside (a drill copy) or under (a marked project's ships/), if any.

    A ship folder nested anywhere in the runtime of such a ship (a release qualification's private ship) belongs to
    the same root: it is fenced as the ship that holds it, bound by ``bind_nested`` or refused, never ordinary."""
    folder = _absolute(folder)
    if (root := _direct_root(folder)) is not None:
        return root
    for holder in folder.parents:
        if holder.name == "runtime" and (root := _direct_root(holder.parent)) is not None:
            return root
    return None


def inside_staging(path: Path) -> bool:
    """Whether a path lies in some marked scratch's own record folder, where every staged pool lives."""
    for holder in _absolute(path).parents:
        if holder.name == SCRATCH and os.path.lexists(holder / RECORD):
            return True
    return False


def _owned_directory(path: Path, *, private: bool) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ShipError(f"{path} is not a directory of this user's own")
    if private and stat.S_IMODE(info.st_mode) != 0o700:
        raise ShipError(f"{path} is not private (mode 0700)")
    if not private and stat.S_IMODE(info.st_mode) & 0o022:
        raise ShipError(f"{path} is writable by others")
    return info


@dataclass(frozen=True)
class Scratch:
    root: Path
    data: dict


def _read(root: Path) -> Scratch:
    """The record, read without following a link, after the root and scratch folder prove their identity."""
    root = _absolute(root)
    try:
        _owned_directory(root / SCRATCH, private=True)
        fd = os.open(root / SCRATCH / RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > LIMIT:
                raise ShipError("the disposable scratch record is not a small file of this user's own")
            data = json.loads(os.read(fd, LIMIT + 1))
        finally:
            os.close(fd)
        rooted = root.stat()
    except FileNotFoundError:
        raise ShipError(f"the disposable scratch at {root} has no readable record") from None
    except (OSError, ValueError, UnicodeError):
        raise ShipError(f"the disposable scratch record at {root} is unreadable") from None
    if (not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("root"), dict)
            or not isinstance(data.get("ships"), dict)):
        raise ShipError(f"the disposable scratch record at {root} has an unknown form")
    if (data["root"].get("path") != str(root) or data["root"].get("identity") != _identity(rooted)
            or data["root"].get("uid") != os.getuid()):
        raise ShipError(f"the disposable scratch at {root} is not the root its record names")
    return Scratch(root, data)


@contextmanager
def _locked(root: Path):
    fd = os.open(root / SCRATCH, _DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write(scratch: Scratch) -> None:
    durable.replace_file(scratch.root / SCRATCH / RECORD, json.dumps(scratch.data, indent=1, sort_keys=True) + "\n")


CREATORS = ("daily-live", "drill", "drill-drydock", "captain-raise")  # the framework's own scratch, removed at its lease's end


def creation(by: str, origin: Path | None) -> dict:
    """The creation evidence a framework creator passes to ``mark`` for a root it has just made itself: which
    creator, a token of this root's own (kept by the creator to bind its removal), and the creating ship's runtime
    by path and identity. None stands for no creating ship: a drill with
    none, or a runtime that is not a folder of this user's own now (its decisions then stay in the root's receipt)."""
    if by not in CREATORS:
        raise ShipError(f"{by!r} is not a framework creator of scratch")
    token = secrets.token_hex(16)  # this root's own: a later folder at the same device and inode never has it
    if origin is None:
        return dict(by=by, origin=None, token=token)
    origin = _absolute(origin)
    try:
        info = origin.lstat()
    except OSError:
        return dict(by=by, origin=None, token=token)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return dict(by=by, origin=None, token=token)
    return dict(by=by, origin=dict(runtime=str(origin), identity=_identity(info)), token=token)


def created(scratch: Scratch) -> dict | None:
    """The record's creation evidence, proved for this root: a framework creator, the root's own identity and owner
    as written at creation, and a creating runtime named by path and identity or none. None for anything else: a
    project a user marked, a record older than the evidence, or evidence that does not prove this root."""
    found = scratch.data.get("created")
    root = scratch.data["root"]
    if (not isinstance(found, dict) or found.get("by") not in CREATORS or found.get("identity") != root.get("identity")
            or found.get("uid") != os.getuid() or found.get("uid") != root.get("uid")
            or not isinstance(found.get("token"), str) or len(found["token"]) != 32):
        return None
    origin = found.get("origin")
    if origin is not None and (not isinstance(origin, dict) or not isinstance(origin.get("runtime"), str)
                               or not Path(origin["runtime"]).is_absolute()
                               or not (isinstance(origin.get("identity"), list) and len(origin["identity"]) == 2
                                       and all(isinstance(n, int) and not isinstance(n, bool)
                                               for n in origin["identity"]))):
        return None
    return found


def mark(root: Path, *, life: int | None = None, created: dict | None = None) -> Path:
    """Declare ``root`` an owned disposable scratch. It must already exist, be this user's own and writable by
    no one else; the scratch folder is made private. Its lease (disposable_lease) is written with it: ``life``
    seconds, 30 minutes unless chosen. Marking twice keeps the first record; a life given again is chosen only
    while nothing of the scratch has started (disposable_lease.set_life).

    ``created`` (from ``creation``) is passed only by a framework creator that made ``root`` itself; it is written
    with the root's identity and owner, and only by the call that makes the record, never added to one that exists.
    It is what lets the lease's end remove the root (disposable_lease); a root marked without it is never removed."""
    from . import disposable_lease

    root = _absolute(root)
    lease = disposable_lease.initial(life)
    if created is not None and (not isinstance(created, dict) or created.get("by") not in CREATORS
                                or not isinstance(created.get("token"), str)):
        raise ShipError(f"{created!r} is not a framework creator's evidence; nothing was marked")
    info = _owned_directory(root, private=False)
    scratch = root / SCRATCH
    try:
        os.mkdir(scratch, 0o700)
    except FileExistsError:
        _read(root)
        if life is not None:
            disposable_lease.set_life(root, life)
        return scratch
    os.chmod(scratch, 0o700)
    data = dict(version=VERSION, root=dict(path=str(root), identity=_identity(info), uid=os.getuid()), ships={},
                lease=lease)
    if created is not None:
        data["created"] = dict(created, identity=_identity(info), uid=os.getuid(), at=disposable_lease.clock())
    with _locked(root):
        _write(Scratch(root, data))
    return scratch


def marked(root: Path) -> bool:
    return os.path.lexists(_absolute(root) / SCRATCH)


def require_scratch(root: Path) -> None:
    """A marked root whose record does not prove it is refused, never treated as ordinary."""
    _read(root)


@dataclass(frozen=True)
class Staged:
    """One pool staged for a ship not yet bound: what ``bind`` records."""

    name: str
    provider: str
    staged: str
    identity: list[int]
    credential: str | None
    source: str | None
    source_home: list[int] | None


def _relative(root: Path, folder: Path) -> str:
    folder = _absolute(folder)
    if not folder.is_relative_to(root) or folder == root:
        raise ShipError(f"{folder} is not inside the disposable scratch {root}")
    relative = folder.relative_to(root)
    if relative.parts[0] == SCRATCH:
        raise ShipError(f"{folder} is inside the scratch's own record folder")
    return relative.as_posix()


def stage(root: Path, folder: Path, text: str, anchor: Path) -> tuple[str, list[Staged]]:
    """Stage each subscription pool of a declaration under the scratch, before any program, usage reader or
    service of the ship at ``folder`` can start, and return the declaration naming the staged directories.

    ``anchor`` is the folder the declaration's relative homes were written against (the origin ship's folder for
    a copy). Only directory metadata is read: the source credential is linked by name and never opened.
    """
    from . import harness as harnesses
    from . import ship as shipmod

    root = _absolute(root)
    scratch = _read(root)
    relative = _relative(root, folder)
    if relative in scratch.data["ships"]:
        raise ShipError(f"{relative} is already bound to the disposable scratch {root}")
    try:
        tables = tomllib.loads(text).get("pools", {})
    except tomllib.TOMLDecodeError as error:
        raise ShipError(f"cannot read the declaration to stage its pools: {error}") from None
    staged: list[Staged] = []
    base = root / SCRATCH / POOLS / _component(relative)
    for name, table in tables.items():
        pool = shipmod._pool(name, table, _absolute(anchor))
        if pool.kind != "subscription" or pool.config_dir is None:
            continue
        try:
            home = pool.config_dir.resolve()
        except (OSError, RuntimeError):
            raise ShipError(f"pool {name}: its sign-in directory {pool.config_dir} cannot be resolved; "
                            "nothing was staged") from None
        try:
            info = home.stat()
        except FileNotFoundError:
            info = None  # not signed in there yet: the link names the place, and readiness says so
        except OSError:
            raise ShipError(f"pool {name}: its sign-in directory {pool.config_dir} is unreadable; "
                            "nothing was staged") from None
        if info is not None and not stat.S_ISDIR(info.st_mode):
            raise ShipError(f"pool {name}: {pool.config_dir} is not a directory; nothing was staged")
        if home.is_relative_to(root / SCRATCH):
            raise ShipError(f"pool {name}: its sign-in directory is inside the scratch's own record folder")
        credential = harnesses.native_for(pool.provider).credential_file
        target = base / _component(name)
        os.makedirs(target.parent, mode=0o700, exist_ok=True)
        os.mkdir(target, 0o700)
        source = str(home / credential) if credential else None
        if source is not None:
            os.symlink(source, target / credential)
        staged.append(Staged(name, pool.provider, target.relative_to(root).as_posix(), _identity(target.lstat()),
                             credential, source, _identity(info) if info is not None else None))
        for key in ("config_dir", "home"):
            if key in table or (key == "config_dir" and "home" not in table):
                text = shipmod.edit(text, f"pools.{name}", key, str(target))
    return text, staged


def bind(root: Path, folder: Path, staged: list[Staged], *, socket: str | None) -> None:
    """Record a created ship folder, its socket and its staged pools in the scratch: from now on its pools are
    fenced. Bind before the ship's service or any seat starts."""
    root = _absolute(root)
    relative = _relative(root, folder)
    info = _absolute(folder).lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ShipError(f"{folder} is not a ship folder of this user's own")
    with _locked(root):
        scratch = _read(root)
        if relative in scratch.data["ships"]:
            raise ShipError(f"{relative} is already bound to the disposable scratch {root}")
        scratch.data["ships"][relative] = dict(
            identity=_identity(info), socket=socket,
            pools={item.name: dict(provider=item.provider, staged=item.staged, identity=item.identity,
                                   credential=item.credential, source=item.source, source_home=item.source_home)
                   for item in staged})
        _write(scratch)


def bind_socket(root: Path, folder: Path, socket: str) -> None:
    """Record the tmux socket of a ship bound before its private server existed, before anything starts on it."""
    root = _absolute(root)
    relative = _relative(root, folder)
    with _locked(root):
        scratch = _read(root)
        entry = scratch.data["ships"].get(relative)
        if not isinstance(entry, dict) or entry.get("socket") not in (None, socket):
            raise ShipError(f"{relative} is not bound to the disposable scratch {root} without a socket")
        entry["socket"] = socket
        _write(scratch)


def bind_nested(origin: Path, folder: Path, pools: list[str], *, socket: str | None) -> bool:
    """Bind a private ship created in a bound ship's runtime to the origin's own staged pools: its named pools share
    the origin's staged folders and approved links, so every renewal is carried to the same live sign-in, and its
    server and seats are inside the same lease. False for an ordinary origin, where nothing is fenced."""
    found = ship_entry(origin)
    if found is None:
        return False
    scratch, entry = found
    origin, folder = _absolute(origin), _absolute(folder)
    if not folder.is_relative_to(origin / "runtime") or root_of(folder) != scratch.root:
        raise ShipError(f"{folder} is not inside the runtime of its fenced origin {origin}")
    staged = []
    for name in pools:
        item = entry["pools"].get(name)
        if not isinstance(item, dict):
            raise ShipError(f"pool {name} was never staged for {origin.name}; nothing was bound")
        staged.append(Staged(name, item.get("provider"), item.get("staged"), item.get("identity"),
                             item.get("credential"), item.get("source"), item.get("source_home")))
    bind(scratch.root, folder, staged, socket=socket)
    return True


def release_nested(folder: Path) -> None:
    """Drop the binding of a nested private ship once its folder is gone; a standing folder stays bound."""
    folder = _absolute(folder)
    root = root_of(folder)
    if root is None or os.path.lexists(folder):
        return
    relative = _relative(root, folder)
    with _locked(root):
        scratch = _read(root)
        if scratch.data["ships"].pop(relative, None) is not None:
            _write(scratch)


def stage_copy(root: Path, folder: Path, anchor: Path, *, socket: str | None) -> None:
    """A copied declaration at ``folder``: stage its pools from ``anchor`` (the origin) and bind it, in one step."""
    declaration = folder / "ship.toml"
    text, staged = stage(root, folder, declaration.read_text(), anchor)
    durable.replace_file(declaration, text)
    bind(root, folder, staged, socket=socket)


def ship_entry(folder: Path) -> tuple[Scratch, dict] | None:
    """The scratch and this ship's entry; None for an ordinary ship. Raises ShipError for a refused one."""
    root = root_of(folder)
    if root is None:
        return None
    scratch = _read(root)
    relative = _relative(root, folder)
    entry = scratch.data["ships"].get(relative)
    if not isinstance(entry, dict) or not isinstance(entry.get("pools"), dict):
        raise ShipError(f"ship {relative} sits in the disposable scratch {root} but is not bound to it")
    try:
        info = _absolute(folder).lstat()
    except OSError:
        raise ShipError(f"ship {relative} of the disposable scratch is missing") from None
    if not stat.S_ISDIR(info.st_mode) or entry.get("identity") != _identity(info):
        raise ShipError(f"ship {relative} is not the folder its disposable scratch bound")
    return scratch, entry


def _pool_refusal(scratch: Scratch, entry: dict, pool) -> str | None:
    if pool.kind != "subscription" or pool.config_dir is None:
        return None
    staged = entry["pools"].get(pool.name)
    if not isinstance(staged, dict):
        return f"pool {pool.name} was never staged in its disposable scratch"
    if staged.get("provider") != pool.provider:
        return f"pool {pool.name} names provider {pool.provider}, not the staged {staged.get('provider')}"
    target = scratch.root / str(staged.get("staged"))
    if _absolute(pool.config_dir) != _absolute(target):
        return f"pool {pool.name}'s directory {pool.config_dir} is outside its staged folder"
    try:
        walk = scratch.root
        for part in target.relative_to(scratch.root).parts:
            walk = walk / part
            info = walk.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                return f"pool {pool.name}'s staged folder is reached through a link or a foreign entry"
        if _identity(info) != staged.get("identity"):
            return f"pool {pool.name}'s staged folder is not the one staged"
        if staged.get("source") is not None:
            # Linked once, linked for good: a pool staged with a link to a proved source never becomes standalone.
            # A missing link, or a plain file in its place, is refused as a retargeted link is.
            name = target / str(staged.get("credential"))
            try:
                kept = name.lstat()
            except FileNotFoundError:
                return f"pool {pool.name}'s approved link is missing from its staged folder"
            if not stat.S_ISLNK(kept.st_mode) or os.readlink(name) != staged.get("source"):
                return f"pool {pool.name}'s staged credential is not its approved link"
        with os.scandir(target) as entries:
            for item in entries:
                if item.is_symlink() and not (item.name == staged.get("credential")
                                              and os.readlink(item.path) == staged.get("source")):
                    return f"pool {pool.name}'s staged folder holds a link that was not approved: {item.name}"
    except (OSError, ValueError):
        return f"pool {pool.name}'s staged folder is unreadable"
    return None


def refusal(pool) -> str | None:
    """Why this pool may take no part in a credential action, usage read, seat home or service start; None for an
    ordinary ship's pool and for a disposable ship's pool that is its staged one."""
    folder = getattr(pool, "ship_folder", None)
    if folder is None:
        return None
    try:
        found = ship_entry(folder)
    except ShipError as error:
        return str(error)
    if found is None:
        return None
    return _pool_refusal(*found, pool)


def refusals(ship) -> list[str]:
    """Every refused pool of a ship, and a refused ship's own reason, once. A stand-in with no folder is ordinary."""
    folder = getattr(ship, "folder", None)
    if folder is None:
        return []
    try:
        found = ship_entry(folder)
    except ShipError as error:
        return [str(error)]
    if found is None:
        return []
    return [reason for pool in getattr(ship, "pools", {}).values()
            if (reason := _pool_refusal(*found, pool)) is not None]


def require(ship, action: str) -> None:
    if found := refusals(ship):
        raise ShipError(f"{action} refused: " + "; ".join(found) + "; restore the staged pools or remove the throwaway")


def fenced(pool) -> bool:
    """A pool staged in a disposable scratch (and accepted by ``refusal``)."""
    folder = getattr(pool, "ship_folder", None)
    return folder is not None and root_of(folder) is not None and refusal(pool) is None


@dataclass(frozen=True)
class Approved:
    """The live credential a staged pool's approved link names: its sign-in directory as staged, and the leaf."""

    directory: Path
    leaf: str
    identity: list[int]


def approved_source(pool) -> Approved | str | None:
    """Where a renewal of a staged pool is carried: the live credential its approved link names, proved again.

    None for a pool that is not staged with a link: an ordinary pool, or a standalone staged pool, whose record names
    no source because its program keeps no credential file; it keeps its refresh where it is. A pool staged with a
    link never becomes standalone later: a missing link, a plain file or another link in its place is refused at
    every entry (``refusal``). A reason, never a guess, when the link stands but its target cannot be proved: the
    source's directory was not there when staged, is reached through a link now, or is no longer the one staged.
    """
    folder = getattr(pool, "ship_folder", None)
    if folder is None or root_of(folder) is None:
        return None
    try:
        found = ship_entry(folder)
    except ShipError as error:
        return str(error)
    if found is None:
        return None
    scratch, entry = found
    if (reason := _pool_refusal(scratch, entry, pool)) is not None:
        return reason
    staged = entry["pools"].get(pool.name)
    if not isinstance(staged, dict) or not staged.get("source") or not staged.get("credential"):
        return None  # standalone: nothing was linked when it was staged
    source = Path(str(staged["source"]))  # the approved link to it was proved by _pool_refusal just above
    if (source.name != staged["credential"] or not source.is_absolute()
            or not isinstance(staged.get("source_home"), list)):
        return f"pool {pool.name}'s live sign-in directory was not proved when it was staged"
    directory = source.parent
    try:
        if os.path.realpath(directory) != str(directory):
            return f"pool {pool.name}'s live sign-in directory is reached through a link now"
        if _identity(directory.lstat()) != staged["source_home"]:
            return f"pool {pool.name}'s live sign-in directory is not the one staged"
    except OSError:
        return f"pool {pool.name}'s live sign-in directory is unavailable"
    return Approved(directory, source.name, list(staged["source_home"]))


def opened_refusal(pool, info: os.stat_result) -> str | None:
    """The directory a reseed opened must be the staged one itself, whatever happened to the path since."""
    folder = getattr(pool, "ship_folder", None)
    if folder is None or root_of(folder) is None:
        return None
    try:
        found = ship_entry(folder)
    except ShipError as error:
        return str(error)
    staged = found[1]["pools"].get(pool.name) if found else None
    if not isinstance(staged, dict) or staged.get("identity") != _identity(info):
        return f"pool {pool.name}'s opened directory is not its staged folder"
    return None
