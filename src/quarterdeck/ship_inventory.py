"""Read-only, same-user ship inventory from positive Quarterdeck evidence.

A process outside a qd scope, with no qd service or timer arguments, no qd socket
and no pair of QD_SHIP and QD_SEAT markers is outside this inventory. Missing or
unreadable evidence stays unknown. This reading opens no seat record or home.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
import re
from pathlib import Path
import stat
import sys
import time
import tomllib

from . import inventory_processes as process, pool_fence, ship, standing
from .inventory_processes import Process
from .output import Reading
from .tmux import SHIP_SOCKET, Tmux, TmuxError, _check_socket_path, _session
from .tmux_socket import private_endpoint

TABLE_LIMIT = 512 * 1024
MISSING = 'missing'
UNREADABLE = 'unreadable'
MALFORMED = 'malformed'


def read_table(folder: Path, name: str, uid: int, *, parse=tomllib.loads) -> dict | str:
    try:
        with os.fdopen(os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_size > TABLE_LIMIT:
                return UNREADABLE
            raw = stream.read(TABLE_LIMIT + 1)
            if len(raw) > TABLE_LIMIT:
                return UNREADABLE
            return parse(raw.decode())
    except FileNotFoundError:
        return MISSING
    except OSError:
        return UNREADABLE
    except (ValueError, RecursionError):
        return MALFORMED


def _project_of(folder: Path) -> Path:
    return folder.parent.parent if folder.parent.name == 'ships' else folder.parent


def anchors(named: str | None, from_ship: str | None) -> tuple[Path | None, Path | None]:
    """An installed ship's venv supplies its own folder when neither the caller nor cwd names a project."""
    if selected := named or from_ship:
        candidate = Path(selected)
        try:
            folder = candidate.expanduser().resolve()
        except (OSError, RuntimeError):
            folder = Path(os.path.abspath(candidate))
        return _project_of(folder), folder
    project = project_anchor(allow_standalone=True)
    return project, _selection(project)


def enclosing_checkout() -> Path | None:
    here = Path.cwd()
    return next((candidate for candidate in (here, *here.parents)
                 if (candidate / '.git').exists() and (candidate / 'src/quarterdeck/install.py').is_file()
                 and (candidate / 'pyproject.toml').is_file()), None)


def project_anchor(*, allow_standalone: bool = False) -> Path | None:
    """Find the source checkout, the nearest checkout at or above cwd, or the project of the installed copy."""
    project = standing.checkout_dir() or enclosing_checkout()
    if project is not None:
        return project
    installed = Path(sys.prefix)
    if installed.name == 'venv' and installed.parent.name == ship.RUNTIME:
        own = installed.parent.parent
        if allow_standalone or own.parent.name == 'ships':
            return _project_of(own)
    return None


def _selection(project: Path | None) -> Path | None:
    if project is None:
        return None
    fleet = project / 'ships'
    try:
        if name := ship.read_default_mark(fleet):
            folder = fleet / name
            return folder if name not in ship.TEMPLATES and (folder / 'ship.toml').is_file() else None
        names = ship.candidates(project)
    except (ship.ShipError, OSError):
        return None
    return fleet / names[0] if len(names) == 1 else None


@dataclass(frozen=True)
class LivePane:
    server_pid: int
    session: str
    pane_id: str
    pane_pid: int


@dataclass(frozen=True)
class ServerView:
    sessions: set[str] | None = None
    panes: tuple[LivePane, ...] | None = None


@dataclass
class Row:
    folder: Path | None
    name: str
    identity: tuple[int, int] | None = None
    problem: str | None = None
    declared: dict[str, str] | None = None
    titles: set[str] = field(default_factory=set)
    retired: list[str] | str | None = None
    services: list[dict] = field(default_factory=list)
    servers: list[dict] = field(default_factory=list)
    trees: list[Process] = field(default_factory=list)
    panes: list[LivePane] = field(default_factory=list)
    panes_complete: bool = True
    socket_uncertain: bool = False
    sessions_complete: bool = True
    scopes: list[dict] = field(default_factory=list)
    sessions: set[str] | None = None
    disposable: dict | None = None
    tended_by: str | None = None

    def running(self) -> bool:
        return bool(self.services or self.servers or self.trees or self.scopes)

    def document(self, *, processes_known: bool, sockets_known: bool,
                 items: dict[int, Process], proc: Path, uid: int) -> dict:
        if self.running():
            state = 'orphan' if self.problem else 'running'
        else:
            state = 'broken' if self.problem else 'down'
        service = 'running' if self.services else 'unavailable'
        if not self.services and processes_known and self.problem is None:
            service = 'down'
        server = 'running' if self.servers else 'unavailable'
        if not self.servers and sockets_known and not self.socket_uncertain and self.problem is None:
            server = 'down'
        primary, panes_known = _primary_panes(self, items, proc, uid)
        seats_known = self.declared is not None and (server == 'down' or server == 'running' and panes_known and not self.socket_uncertain)
        up = {seat['name'] for seat in primary}
        down = sorted(self.declared.keys() - up) if seats_known else None
        seen = {seat['pid'] for seat in primary}
        extra = [_tree_details(tree) for tree in self.trees if tree.pid not in seen]
        sessions = self.sessions if self.sessions_complete and not self.socket_uncertain else None
        if server == 'down':
            sessions = set()
        result = dict(name=self.name, folder=self.folder, state=state,
                      root_identity=list(self.identity) if self.identity is not None else None,
                      declared_seats=len(self.declared) if self.declared is not None else None,
                      running_seats=len(up) if seats_known else None, down_seats=down,
                      sessions=len(sessions) if sessions is not None else None,
                      session_names=sorted(sessions) if sessions is not None else None,
                      service_state=service, server_state=server, services=self.services, servers=self.servers,
                      panes=self.panes, seats=primary, detached_seats=extra if seats_known else [],
                      unresolved_seat_trees=extra if not seats_known else [], scopes=self.scopes)
        if self.problem is not None:
            result['problem'] = self.problem
        if self.declared is not None:
            result['tended_by'] = self.tended_by
        if isinstance(self.retired, list):
            result['retired_seats'] = self.retired
        elif self.retired is not None:
            result['retired_seats_error'] = self.retired
        if self.disposable is not None:
            result['disposable'] = self.disposable
        return result


def _row(folder: Path, uid: int) -> Row:
    row = Row(folder, folder.name)
    try:
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or folder.resolve() != folder:
            row.problem = UNREADABLE
            return row
    except FileNotFoundError:
        row.problem = MISSING
        return row
    except (OSError, RuntimeError):
        row.problem = UNREADABLE
        return row
    row.identity = info.st_dev, info.st_ino
    table = read_table(folder, 'ship.toml', uid)
    if isinstance(table, str):
        row.problem = table
    else:
        header = table.get('ship', {})
        name = header.get('name') if isinstance(header, dict) else None
        if isinstance(name, str) and ship.valid_name(name):
            row.name = name
        try:
            declaration = ship._from_table(table, folder, resolve_paths=False)
            if not isinstance(declaration.name, str) or not ship.valid_name(declaration.name):
                raise ship.ShipError('invalid name')
            row.name = declaration.name
            ship._validate(declaration, read_homes=False)
            titles = {session.title for session in declaration.sessions.values()}
            if any(not isinstance(title, str) or not title.isprintable() for title in titles):
                raise ship.ShipError('invalid session name')
            row.declared = {seat.name: declaration.session_of(seat).title for seat in declaration.seats.values()}
            row.titles = titles
            row.tended_by = declaration.tended_by
        except (ship.ShipError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            row.problem = MALFORMED
    retired = read_table(folder, 'retired-seats.toml', uid)
    if isinstance(retired, dict):
        seats = retired.get('seats')
        row.retired = sorted(seats) if isinstance(seats, dict) and all(process.seat_name(n) for n in seats) else MALFORMED
    elif retired != MISSING:
        row.retired = retired
    return row


def _project_folders(project: Path, excluded: Path) -> set[Path]:
    fleet = project / 'ships'
    if project.is_relative_to(excluded) or fleet.is_symlink():
        return set()
    try:
        return {folder for folder in fleet.iterdir() if ship.valid_name(folder.name) and not folder.is_symlink()
                and os.path.lexists(folder / 'ship.toml')}
    except OSError:
        return set()


def _lineage(item: Process, items: dict[int, Process]):
    """The observed tree from this process upward, stopping at a missing or inconsistent parent."""
    seen = set()
    while item.pid not in seen:
        yield item
        seen.add(item.pid)
        parent = items.get(item.parent)
        if parent is None or parent.start > item.start:
            break
        item = parent


def _top(item: Process, items: dict[int, Process], evidence) -> bool:
    return not any(ancestor.pid != item.pid and evidence(ancestor) for ancestor in _lineage(item, items))


def _tree_details(tree: Process) -> dict:
    return {'name': tree.seat[1], **tree.details()}


def _primary_panes(row: Row, items: dict[int, Process], proc: Path, uid: int) -> tuple[list[dict], bool]:
    if row.declared is None:
        return [], False
    complete = row.panes_complete
    by_pid: dict[int, list[LivePane]] = defaultdict(list)
    for pane in row.panes:
        by_pid[pane.pane_pid].append(pane)
    linked: dict[LivePane, list[Process]] = defaultdict(list)

    def link(item: Process):
        chain = []
        for relative in _lineage(item, items):
            chain.append(relative)
            if relative.pid in by_pid:
                return by_pid[relative.pid], chain
        return (), chain

    checked: dict[int, bool] = {}

    def verified(item: Process) -> bool:
        if item.pid not in checked:
            checked[item.pid] = process.matches(proc, uid, item, parent=True)
        return checked[item.pid]

    leaders = {tree.pid: tree for tree in row.trees}
    for tree in row.trees:
        panes, chain = link(tree)
        for pane in panes:
            if row.declared.get(tree.seat[1]) != pane.session:
                continue
            if all(verified(item) for item in chain):
                linked[pane].append(tree)
            else:
                complete = False

    for pane in row.panes:
        # The exact pane may be marked even when an ancestor outside the pane has the same markers.
        item = items.get(pane.pane_pid)
        if item is None or item.seat is None or item.seat[0] != row.folder:
            continue
        if row.declared.get(item.seat[1]) != pane.session or any(tree.seat == item.seat for tree in linked[pane]):
            continue
        chain = []
        for ancestor in _lineage(item, items):
            chain.append(ancestor)
            if ancestor.pid in leaders and ancestor.seat == item.seat:
                if all(verified(relative) for relative in chain):
                    linked[pane].append(ancestor)
                else:
                    complete = False
                break

    primary = []
    for pane in row.panes:
        trees = linked.get(pane, [])
        if len({tree.seat[1] for tree in trees}) > 1:
            complete = False
            continue
        if not trees:
            leader = items.get(pane.pane_pid)
            if leader is None or not verified(leader) or leader.environment == process.UNREADABLE:
                complete = False
            continue
        for tree in trees:
            primary.append({**_tree_details(tree), 'server_pid': pane.server_pid,
                            'pane_id': pane.pane_id, 'pane_pid': pane.pane_pid})

    if row.panes:
        for item in items.values():
            if item.environment == process.UNREADABLE:
                panes, _ = link(item)
                if any(not linked.get(pane) for pane in panes):
                    complete = False
    return primary, complete


def _tmux_sources(sockets: dict[Path, int], items: dict[int, Process]):
    owners = defaultdict(list)
    for item in items.values():
        for inode in item.listeners:
            owners[inode].append(item)
    for path, inode in sockets.items():
        if len(owners[inode]) == 1:
            yield path, owners[inode][0]


def _ship_socket(path: Path) -> Path | None:
    if path.parts[-3:] == (ship.RUNTIME, *SHIP_SOCKET) and path.parents[2] != Path('/'):
        return path.parents[2]
    return None


def _own_socket(path: Path) -> bool:
    try:
        _check_socket_path(path, create=False)
        return path.resolve() == path and stat.S_ISSOCK(path.lstat().st_mode)
    except (OSError, RuntimeError, TmuxError):
        return False


def _missing_canonical_endpoint(path: Path) -> bool:
    """Require actual absence and an unaliased path. Unreadable and replaced endpoints stay unproved."""
    try:
        path.lstat()
    except FileNotFoundError:
        try:
            return path.resolve() == path
        except (OSError, RuntimeError):
            pass
    except OSError:
        pass
    return False


def _disposable_binding(folder: Path, identity: tuple[int, int] | None,
                        scratches: dict[Path, pool_fence.Scratch | None]) -> tuple[pool_fence.Scratch, dict] | None:
    if identity is None or (root := pool_fence.root_of(folder)) is None:
        return None
    if root not in scratches:
        try:
            scratches[root] = pool_fence._read(root)
        except (OSError, ship.ShipError):
            scratches[root] = None
    scratch = scratches[root]
    if scratch is not None:
        entry = scratch.data['ships'].get(str(folder.relative_to(root)))
        if isinstance(entry, dict) and entry.get('identity') == list(identity):
            return scratch, entry
    return None


def _disposable_status(scratch: pool_fence.Scratch, now: float) -> dict:
    from . import disposable_lease

    result = dict(status='unavailable', age_seconds=None, expires_at=None)
    try:
        lease = disposable_lease._lease(scratch)
        since, deadline = lease['armed_at'], lease['deadline']
        if since is None:
            return {**result, 'status': 'unarmed'}
        expires = datetime.fromtimestamp(deadline, timezone.utc)
        if math.isfinite(since):
            return dict(status='expired' if now >= deadline else 'active',
                        age_seconds=max(0, int(now - since)), expires_at=expires)
    except (OSError, OverflowError, ValueError, ship.ShipError):
        pass
    return result


def _pinned_server(entry: dict | None, path: Path, owner: Process) -> bool:
    if entry is None or not isinstance(entry.get('servers'), list):
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    return any(isinstance(pin, dict) and pin.get('socket') == str(path) and pin.get('pid') == owner.pid
               and pin.get('start') == str(owner.start) and pin.get('socket_identity') == [info.st_dev, info.st_ino]
               for pin in entry['servers'])


PANE_FORMAT = '#{pane_id}\t#{pane_pid}\t#{pane_dead}'


def _read_panes(tmux: Tmux, owner: Process, sessions: set[str]) -> tuple[LivePane, ...]:
    found = []
    for title in sorted(sessions):
        lines = tmux.run('list-panes', '-s', '-t', _session(title), '-F', PANE_FORMAT).splitlines()
        if not lines:
            raise TmuxError('pane metadata unavailable')
        ids = set()
        for line in lines:
            fields = line.split('\t')
            if (len(fields) != 3 or not re.fullmatch(r'%[0-9]+', fields[0]) or fields[0] in ids
                    or not re.fullmatch(r'[0-9]+', fields[1]) or fields[2] not in ('0', '1')):
                raise TmuxError('pane metadata unavailable')
            pane, pid, dead = fields
            ids.add(pane)
            if dead == '0':
                if int(pid) <= 1:
                    raise TmuxError('pane process unavailable')
                found.append(LivePane(owner.pid, title, pane, int(pid)))
    return tuple(found)


def _server_view(path: Path, owner: Process, row: Row, *, legacy: bool, proc: Path, uid: int) -> ServerView | bool:
    """Bind read-only metadata to the exact socket owner. A positive conflict rejects that ownership."""
    if not process.matches(proc, uid, owner):
        return False
    tmux = Tmux(str(path), ship=True, legacy=legacy, command_timeout=2)
    names = None
    panes = None
    try:
        seen = tmux.server_pid()
        if seen != owner.pid:
            return False if seen is not None else ServerView()
        sessions = tmux.session_details(row.titles, owner=str(row.folder))
        if sessions is not None:
            names = set(sessions)
            panes = _read_panes(tmux, owner, names)
    except (TmuxError, OSError, UnicodeError, ValueError):
        pass
    try:
        finally_seen = tmux.server_pid()
    except (TmuxError, OSError, UnicodeError):
        finally_seen = None
    if not process.matches(proc, uid, owner) or finally_seen not in (None, owner.pid):
        return False
    return ServerView(names, panes) if finally_seen == owner.pid else ServerView()


def _timer(item: Process, folder: Path, uid: int) -> tuple[dict, list[Path]]:
    from . import disposable_lease

    result = {**item.details(), 'folder': folder}
    try:
        if item.cwd is None or item.cwd[0] != Path('/') or folder.resolve() != folder:
            return result, []
        scratch = pool_fence._read(folder)
        record = read_table(folder / pool_fence.SCRATCH, disposable_lease.TIMER_RECORD, uid, parse=json.loads)
        if not isinstance(record, dict) or (record.get('pid'), record.get('start')) != (item.pid, str(item.start)):
            return result, []
        lease = disposable_lease._lease(scratch)
        if lease['deadline'] is not None:
            result['deadline'] = lease['deadline']
        result['root_identity'] = scratch.data['root']['identity']
        bound = []
        for relative in scratch.data['ships']:
            if isinstance(relative, str) and (path := process.path_marker(str(folder / relative))):
                if path != folder and path.is_relative_to(folder):
                    bound.append(path)
        return result, bound
    except (OSError, RuntimeError, ship.ShipError):
        return result, []


def _legacy_in_project(path: Path, folder: Path, uid: int) -> bool:
    """A global default socket has no Quarterdeck ownership proof."""
    project = _project_of(folder)
    broad = {Path('/'), Path('/tmp'), Path('/var/tmp'), Path('/run/user') / str(uid)}
    return project not in broad and path.is_relative_to(project)


def collect(project: Path | None, selected: Path | None, *, proc: Path = process.PROC,
            now: float | None = None) -> dict:
    now = time.time() if now is None else now
    uid = os.getuid()
    excluded = process.old_helm(uid)
    local = _project_folders(project, excluded) if project is not None else set()
    if selected is not None and not selected.is_relative_to(excluded):
        local.add(selected)
    rows = {folder: _row(folder, uid) for folder in local}
    detached: dict[tuple, Row] = {}
    timers = []
    bound_units: set[str] = set()
    covered_tmux_roots: set[int] = set()
    processes_known = sockets_known = True
    try:
        items = {item.pid: item for item in process.processes(proc, uid, excluded)}
    except OSError:
        items = {}
        processes_known = False
    try:
        sockets = process.listeners(proc, {inode for item in items.values() for inode in item.listeners})
    except OSError:
        sockets = {}
        sockets_known = False

    def row_for(folder: Path) -> Row:
        if folder not in rows:
            rows[folder] = _row(folder, uid)
        return rows[folder]

    def joined(item: Process) -> None:
        if item.unit is None:
            return
        if not item.unit.startswith('qd-tmux-server-'):
            bound_units.add(item.unit)
            return
        # For a serverless scope, one represented tree says nothing about another root in that unit.
        root = item
        for ancestor in _lineage(item, items):
            if ancestor.unit == item.unit:
                root = ancestor
        covered_tmux_roots.add(root.pid)

    for item in sorted(items.values(), key=lambda p: p.pid):
        if item.command is not None:
            kind, folder = item.command
            if kind == 'lifetime':
                timer, bound = _timer(item, folder, uid)
                timers.append(timer)
                for candidate in bound:
                    row_for(candidate)
                joined(item)
            else:
                row = row_for(folder)
                if item.cwd is not None and item.cwd[0] == folder and row.identity not in (None, item.cwd[1]):
                    # The argument named this spelling before its directory was replaced.
                    key = folder, item.cwd[1]
                    if key not in detached:
                        detached[key] = Row(folder, folder.name, item.cwd[1], 'root changed')
                    row = detached[key]
                if item.cwd is not None and item.cwd[0] == folder and row.identity is None:
                    row.identity = item.cwd[1]
                row.services.append(item.details())
                joined(item)
        elif item.seat is not None:
            joined(item)
            if _top(item, items, lambda ancestor: ancestor.seat == item.seat):
                folder, _ = item.seat
                row_for(folder).trees.append(item)

    sources = sorted((path, owner) for path, owner in _tmux_sources(sockets, items)
                     if not path.is_relative_to(excluded))
    own_sockets = {}
    missing_sockets = set()
    for path, _ in sources:
        if (folder := _ship_socket(path)) is None:
            continue
        if not _own_socket(path):
            if not _missing_canonical_endpoint(path):
                continue
            missing_sockets.add(path)
        own_sockets[path] = folder
        row_for(folder)

    private = defaultdict(dict)
    expected: dict[Path, set[Path]] = defaultdict(set)
    scratches: dict[Path, pool_fence.Scratch | None] = {}
    for folder, row in rows.items():
        expected[folder].add(folder.joinpath(ship.RUNTIME, *SHIP_SOCKET))
        if binding := _disposable_binding(folder, row.identity, scratches):
            scratch, entry = binding
            row.disposable = _disposable_status(scratch, now)
            value = entry.get('socket')
            if isinstance(value, str) and (path := process.path_marker(value)):
                private[path][folder] = entry
                expected[folder].add(path)

    for path, owner in sources:
        own = own_sockets.get(path)
        if own is not None:
            candidates = {own}
        elif path in private and private_endpoint(path) and path.resolve() == path:
            candidates = private[path]
        elif path.parent.name == f'tmux-{uid}' and _own_socket(path):
            # Older unscoped servers may have a tmux -L name under an already proved project's scratch.
            # The exact declared session and QD_SHIP must agree before that server is attributed.
            candidates = {folder for folder, row in rows.items() if row.running()
                          and _legacy_in_project(path, folder, uid)}
        else:
            continue
        for folder in sorted(candidates):
            row = row_for(folder)
            endpoint = {**owner.details(), 'socket': path}
            if path in missing_sockets:
                if not process.matches(proc, uid, owner):
                    continue
                # The listener's PID and kernel name outlive the pathname used to reach it.
                endpoint['endpoint'] = MISSING
                view = ServerView()
            else:
                view = _server_view(path, owner, row, legacy=folder != own, proc=proc, uid=uid)
            if view is False:
                continue
            if folder != own and not view.sessions and not _pinned_server(private.get(path, {}).get(folder), path, owner):
                continue
            row.servers.append(endpoint)
            if owner.unit is not None:
                bound_units.add(owner.unit)
            if view.sessions is None:
                row.sessions_complete = False
            elif row.problem is None:
                row.sessions = (row.sessions or set()) | view.sessions
            if view.panes is None:
                row.panes_complete = False
            else:
                row.panes.extend(view.panes)

    for folder, paths in expected.items():
        row = rows[folder]
        observed = {server['socket'] for server in row.servers}
        row.socket_uncertain = any(os.path.lexists(path) for path in paths - observed)

    for item in sorted(items.values(), key=lambda p: p.pid):
        if item.unit is None or item.unit in bound_units or item.pid in covered_tmux_roots:
            continue
        match = process.UNIT.fullmatch(item.unit)
        if match is not None and _top(item, items, lambda p: p.unit == item.unit):
            if item.unit not in detached:
                detached[item.unit] = Row(None, match[2], problem='root unproved')
            detached[item.unit].scopes.append(item.details())
    unreadable = sum(item.environment == process.UNREADABLE for item in items.values())
    visible = [row.document(processes_known=processes_known, sockets_known=processes_known and sockets_known,
                            items=items, proc=proc, uid=uid)
               for row in (*rows.values(), *detached.values()) if row.running() or row.folder in local]
    order = {'running': 0, 'orphan': 1, 'down': 2, 'broken': 2}
    visible.sort(key=lambda row: (order[row['state']], row['name'].casefold(), row['name'], str(row['folder'])))
    return dict(ships=visible, timers=timers, project=project, selected=selected,
                process_metadata='read' if processes_known and sockets_known else UNREADABLE,
                unreadable_environments=unreadable)


def _count(number: int | None, singular: str, plural: str) -> str:
    if number is None:
        return f'{plural} unavailable'
    return f'{number} {singular if number == 1 else plural}'


def _seat_groups(seats: list[dict]) -> str:
    groups = Counter(seat['name'] for seat in seats)
    return ', '.join(f'{name} {count}' for name, count in sorted(groups.items()))


def render(data: dict) -> list[str]:
    lines = []
    selected = next((row for row in data['ships'] if row['folder'] is not None and row['folder'] == data['selected']
                     and row.get('problem') != 'root changed'), None)
    for row in data['ships']:
        details = [row['state'], str(row['folder']) if row['folder'] is not None else 'folder unknown']
        if row is selected:
            details.append('selected')
        if row['state'] == 'down':
            details.append(_count(row['declared_seats'], 'declared seat', 'declared seats'))
        else:
            details += [f"service {row['service_state']}", f"server {row['server_state']}"]
            up, declared = row['running_seats'], row['declared_seats']
            if up is None:
                details.append('seats up unavailable')
            else:
                details.append(f"{up} of {declared} {'seat' if declared == 1 else 'seats'} up")
            if row['down_seats']:
                details.append('down: ' + ', '.join(row['down_seats']))
            sessions = _count(row['sessions'], 'session', 'sessions')
            if row['session_names']:
                sessions += ' (' + ', '.join(row['session_names']) + ')'
            details.append(sessions)
            if row['detached_seats']:
                details.append('detached processes: ' + _seat_groups(row['detached_seats']))
            if row['unresolved_seat_trees']:
                details.append('unplaced ' + _seat_groups(row['unresolved_seat_trees']))
            if row['state'] == 'orphan':
                for key, title in (('services', 'service'), ('servers', 'server'), ('scopes', 'scope'),
                                   ('detached_seats', 'seat'), ('unresolved_seat_trees', 'seat')):
                    for item in row[key]:
                        where = f" in {item['unit']}" if 'unit' in item else ''
                        details.append(f"{item.get('name', title)} pid {item['pid']}{where}")
        if lease := row.get('disposable'):
            details.append(f"disposable {lease['status']}")
            if lease['age_seconds'] is not None:
                details.append(f"age {lease['age_seconds']}s")
            if lease['expires_at'] is not None:
                details.append(f"expires {lease['expires_at'].isoformat()}")
        if 'problem' in row:
            details.append(row['problem'])
        if row.get('tended_by') is not None:
            details.append(f"tended by {row['tended_by']}")
        if 'retired_seats' in row:
            retired = row['retired_seats']
            details.append(('retired seat ' if len(retired) == 1 else 'retired seats ') + (', '.join(retired) or 'none'))
        if 'retired_seats_error' in row:
            details.append(f"retired-seats.toml {row['retired_seats_error']}")
        lines.append(f"{row['name']} · " + ' · '.join(details))
    for timer in data['timers']:
        unit = f" in {timer['unit']}" if 'unit' in timer else ''
        lines.append(f"lifetime timer pid {timer['pid']}{unit} · {timer['folder']}")
    if data['process_metadata'] == UNREADABLE:
        lines.append('some process metadata is unreadable')
    if count := data['unreadable_environments']:
        noun = 'process' if count == 1 else 'processes'
        lines.append(f'{count} {noun} could not be checked')
    return lines or ['no ships found']


def reading(named: str | None, from_ship: str | None) -> Reading:
    project, selected = anchors(named, from_ship)
    return Reading(collect(project, selected), render)
