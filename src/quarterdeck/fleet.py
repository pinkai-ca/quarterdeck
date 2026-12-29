"""The fleet is an index of project declarations, never another configuration."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import stat

from . import ship as shipmod
from .ship import ShipError


class _PeerDeclarations:
    def __init__(self):
        self.projects = {}
        self.files = {}


_TRANSPORT_DECLARATIONS = ContextVar('fleet_transport_declarations', default=None)


@contextmanager
def transport_declarations():
    """Observe full peer declarations for one transport pass, including its nested reads."""
    token = _TRANSPORT_DECLARATIONS.set(_PeerDeclarations())
    try:
        yield
    finally:
        _TRANSPORT_DECLARATIONS.reset(token)


def load_declaration(folder: Path) -> shipmod.Ship:
    """Load a transport party using the same full declaration as peer discovery."""
    observed = _TRANSPORT_DECLARATIONS.get()
    if observed is None:
        return shipmod.load(folder)
    if folder not in observed.files:
        try:
            observed.files[folder] = shipmod.load(folder)
        except (ShipError, OSError) as error:
            observed.files[folder] = error.with_traceback(None)
    result = observed.files[folder]
    if isinstance(result, Exception):
        raise result.with_traceback(None)
    return result


def project_of(ship: shipmod.Ship) -> Path | None:
    """The project owning this office or non-template ship, when it has one."""
    folder = ship.folder
    if getattr(ship, 'kind', None) == 'office' and folder.name == 'office':
        return folder.parent
    if folder.parent.name == 'ships' and folder.name not in shipmod.TEMPLATES:
        return folder.parent.parent
    return None


def declaration_files(ship: shipmod.Ship, *, include_office: bool = True) -> tuple:
    """Canonical peer declaration files; never a peer runtime or home."""
    project = project_of(ship)
    if project is None:
        return (ship.folder / 'ship.toml',)
    folders = [project / 'office'] if include_office else []
    ships = project / 'ships'
    if ships.is_dir() and not ships.is_symlink():
        folders += [folder for folder in sorted(ships.iterdir())
                    if folder.name not in shipmod.TEMPLATES and folder.name != 'office']
    files = []
    for folder in folders:
        if not shipmod.valid_name(folder.name) or '@' in folder.name or folder.is_symlink():
            continue
        file = folder / 'ship.toml'
        if folder.is_dir() and file.is_file() and not file.is_symlink():
            files.append(file)
    return tuple(files)


def address_folder(project: Path, name: str) -> Path:
    """The lexical location for a fleet address in this project."""
    return project / "office" if name == "office" else project / "ships" / name


def _plain_file(path: Path, *, allow_missing: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return allow_missing
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _read_declaration(folder: Path) -> shipmod.Ship:
    """Read only a canonical declaration, checking its own fields without following a relationship."""
    from . import seat_files

    if folder.resolve() != folder or not _plain_file(folder / "ship.toml"):
        raise ShipError("linked fleet declaration")
    text = seat_files.read_text(folder / "ship.toml")
    if text is None:
        raise ShipError("missing fleet declaration")
    current = shipmod._from_text(text, folder, resolve_paths=False)
    if not isinstance(current.name, str) or not shipmod.valid_name(current.name):
        raise ShipError("invalid ship name")
    if folder.name == "office" and current.kind != "office":
        raise ShipError("the project office must declare kind = \"office\"")
    shipmod._validate(current, read_homes=False)
    return current


def tender_for(folder: Path, name: str) -> shipmod.Ship:
    """Prove the direct relationship for an existing ship or a proposed folder under project/ships."""
    from . import pool_fence

    shipmod._tender_name(name, folder)
    if (folder.parent.name != "ships" or folder.name in shipmod.TEMPLATES
            or not shipmod.valid_name(folder.name) or "@" in folder.name or folder.resolve() != folder):
        raise ShipError("ship.tended_by requires a canonical folder under the project's ships directory")
    if not _plain_file(folder / "ship.toml", allow_missing=True):
        raise ShipError("ship.tended_by requires a real ship.toml")
    target = address_folder(folder.parent.parent, name)
    try:
        tender = _read_declaration(target)
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        raise ShipError(f"ship.tended_by: {name!r} has no usable canonical declaration in this project") from None
    try:
        child, tender_binding = pool_fence.ship_entry(folder), pool_fence.ship_entry(tender.folder)
    except (ShipError, OSError, ValueError, TypeError):
        raise ShipError("ship.tended_by requires both disposable ships to be bound to their owned scratch") from None
    child_root = child[0].root if child else None
    tender_root = tender_binding[0].root if tender_binding else None
    if child_root != tender_root:
        raise ShipError("ship.tended_by requires two ordinary ships or two ships bound to the same owned scratch")
    return tender


def declared_tender(ship: shipmod.Ship) -> shipmod.Ship | None:
    """Prove a declared tender when using the relation, leaving an unproved ship independent."""
    name = getattr(ship, 'tended_by', None)
    if name is None:
        return None
    try:
        return tender_for(ship.folder, name)
    except (ShipError, OSError, ValueError, TypeError, RuntimeError):
        return None


def declared_rest(ship: shipmod.Ship) -> bool:
    """A stopped service can be reported at rest only on a proved direct relationship."""
    return getattr(ship, 'at_rest', False) is True and declared_tender(ship) is not None


def tended_ships(tender: shipmod.Ship) -> dict[str, shipmod.Ship]:
    """Current direct declarations under project/ships that name this tender, by fleet address."""
    project = project_of(tender)
    if project is None or tender.folder != address_folder(project, tender.folder.name):
        return {}
    found = {}
    for file in declaration_files(tender, include_office=False):
        if file.parent == tender.folder:
            continue
        try:
            candidate = _read_declaration(file.parent)
            if candidate.tended_by == tender.folder.name:
                tender_for(candidate.folder, candidate.tended_by)
                found[candidate.folder.name] = candidate
        except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            continue  # an unusable declaration cannot establish a relationship
    return found


def peers(ship: shipmod.Ship) -> dict[str, shipmod.Ship]:
    """Fixed project office and direct non-template ships, keyed by address name."""
    if ship.folder.parent.name != 'ships' and getattr(ship, 'kind', None) != 'office':
        return {ship.folder.name: ship}
    observed = _TRANSPORT_DECLARATIONS.get()
    project = project_of(ship) if observed is not None else None
    if project is None:
        return _discover_peers(ship)
    if project not in observed.projects:
        observed.projects[project] = _discover_peers(ship)
    return observed.projects[project]


def _discover_peers(ship: shipmod.Ship) -> dict[str, shipmod.Ship]:
    found = {}
    for file in declaration_files(ship):
        folder = file.parent
        try:
            candidate = load_declaration(folder)
            if folder.name == 'office' and folder.parent.name != 'ships' and getattr(candidate, 'kind', None) != 'office':
                continue
            found[folder.name] = candidate
        except (ShipError, OSError):
            continue  # an unavailable destination remains waiting, never guessed
    return found


def subscription_homes(ship: shipmod.Ship):
    """Inspect fleet declarations alone, without validating peers' programs, seats or homes."""
    for file in declaration_files(ship):
        folder = file.parent
        if folder == ship.folder:
            continue
        try:
            data, _ = shipmod.toml_table(file.read_text())
        except (OSError, UnicodeError):
            continue
        if data is None:
            continue
        head = data.get("ship", {})
        if folder.name == "office" and (not isinstance(head, dict) or head.get("kind") != "office"):
            continue
        pools = data.get("pools", {})
        if not isinstance(pools, dict):
            continue
        for name, table in pools.items():
            if not isinstance(table, dict) or not name.isprintable() or "api_key" in table or "endpoint" in table:
                continue
            try:
                home = shipmod.pool_config_dir(table, folder)
                if home is not None:
                    yield folder.name, shipmod.Pool(name, table["provider"], config_dir=home)
            except (ShipError, KeyError, TypeError, ValueError, RuntimeError):
                continue
