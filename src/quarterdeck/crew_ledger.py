"""``qd ledger --crews``: an office's read of what its project's crews have spent, and nothing beyond it.

Read on the office's own ship, by its desk or the operator's own shell. Each crew's ``ledger.sqlite`` is opened
read-only and never through a link; nothing else of a crew is opened but its declaration, read for its name. No
crew's service, heartbeat, post, records, panes or pools are read, so whether a crew is running is not read.

Only a ship that declares itself a crew is shown. A crew whose files cannot be inspected, or whose book cannot be
read, is shown unavailable in fixed words, and every other crew is still shown. A tool count the rollup sums to null is
printed 'unknown' in the table, never zero, and the JSON keeps it as the rollup gives it. The last full pass with
accounting changes is shown with its time as the ledger recorded it (Ledger.record_completion), in the words doctor
uses too; an unchanged pass records no time, and one recorded under a different epoch is said to be so, nothing more.

Rows and gaps are built from named fields alone: a column the ledger gains later stays out until it is named here.
A row is labelled with a subject only for an order the desk itself sent, read from the office's own store. Outside a
jail this narrows what is printed and is no wall: the full ``qd --ship <crew> ledger`` is unchanged.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from datetime import datetime
from pathlib import Path

from . import fleet, ledger_reading, post, ship as shipmod
from .ledger import COMPLETION_BAD, COMPLETION_NONE, Completion, Ledger, Row, completion_words
from .provenance import UNKNOWN
from .ship import ShipError
from .tended_access import inside_jail

BOOK = 'ledger.sqlite'
JOURNAL = BOOK + '-journal'
READ_TIMEOUT = 2.0  # seconds a busy book is waited for before its crew is reported busy
ROLLUPS = ('order', 'seat')
# The rollup figures a row carries, by name. Every other part of the ledger stays out.
ROW_FIELDS = ('key', 'turns', 'read_cached', 'read_uncached', 'cache_written', 'written', 'cost', 'tool_calls',
              'tool_failures', 'minutes', 'cpu_seconds', 'cpu_measured_turns', 'write_bytes', 'unmeasured', 'untimed',
              'unjudged', 'unpriced', 'outside')
ATTRIBUTION_COUNTED = ('shared', 'unresolved', 'pending', 'unassociated')
NOT_RUNNING = "whether the crew is running is not read"
NO_TIME = COMPLETION_NONE
BAD_TIME = COMPLETION_BAD
PENDING = "Accounting pending"
NEWEST = "Newest turn ended at {at}: the end of a turn, not an accounting time"
NO_NEWEST = "Newest turn end unavailable: {why}"

NOT_OFFICE = "qd ledger --crews is read from a project's office; {ship} is not one"
JAILED = ("a jailed desk is shown no crew's ledger until the office's ledger view lands; "
          "the operator's shell can run qd ledger --crews")
OTHER_SHIP = "qd ledger --crews is for the office's desk and the operator's own shell; {seat} is a seat of another ship"
NOT_DESK = "qd ledger --crews is for the office's desk and the operator's own shell; {seat} is {what}"
NO_CREW = "{name} names no crew of this project"
NO_POOL = "qd ledger --crews rolls up by order or seat only: a rollup by pool names pools"
ALONE = "qd ledger --crew is read with --crews, which takes only --by, --crew and --json"

# Fixed words for a book that could not be read: never SQLite's message, which can carry a path.
UNREADABLE_DECLARATION = "declaration unreadable"
LINKED = "ledger is a link: not read"
MISSING = "no ledger yet: the service writes it once the ship is up"
BUSY = "ledger busy: not read now"
CHANGED = "ledger changed while read: not read now"
MALFORMED = "ledger unreadable: malformed"
UNREADABLE = "ledger unreadable"
METADATA_UNREADABLE = "ledger metadata unreadable: not read"


def _caller(office: shipmod.Ship) -> set[str]:
    """The desk seats whose orders may be labelled; a seat other than the office's desk is refused by name."""
    seat = os.environ.get('QD_SEAT')
    desks = {spec.name for spec in office.seats.values() if spec.role == 'desk'}
    if not seat:
        return desks  # the operator's own shell
    home = os.environ.get('QD_SHIP')
    if not home or Path(home).expanduser().resolve() != office.folder.resolve():
        raise ShipError(OTHER_SHIP.format(seat=seat))
    spec = office.seats.get(seat)
    if spec is None or spec.role != 'desk':
        raise ShipError(NOT_DESK.format(seat=seat, what='no declared seat of the office' if spec is None
                                        else f'a {spec.role} seat'))
    return {seat}


def _crews(office: shipmod.Ship, project: Path, named: str | None) -> list[Path]:
    folders = [file.parent for file in fleet.declaration_files(office, include_office=False)]
    if named is None:
        return folders
    refused = ShipError(NO_CREW.format(name=named or 'an empty --crew'))
    if not shipmod.valid_name(named) or '@' in named or named == 'office':
        raise refused
    if fleet.address_folder(project, named) not in folders:
        raise refused
    folder = fleet.address_folder(project, named)
    return [folder]


def _no_link(path: Path, *, directory: bool = False, allow_missing: bool = False) -> bool | None:
    """True for a plain file or folder, False for a link (or a hard-linked file), None where nothing is there."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None if not allow_missing else True
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _pending(book: Ledger) -> bool | None:
    """The book's own pending flag, literally: True for the writer's 1, False for its 0, and None where the book holds
    no flag or any other value. Neither False nor None says the figures are current."""
    if not book.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounting_progress'").fetchone():
        return None
    row = book.db.execute('SELECT pending FROM accounting_progress WHERE singleton=1').fetchone()
    value = row[0] if row is not None else None
    if type(value) is not int or value not in (0, 1):
        return None
    return value == 1


def _newest(book: Ledger) -> tuple[str | None, str | None]:
    """The latest end of a closed turn, compared as an instant across offsets; an open turn has no end and is left out.
    Any end that is not a time with an offset leaves the latest unknown, so it is unavailable rather than guessed."""
    latest = None
    for (ended,) in book.db.execute("SELECT ended FROM turns WHERE ended IS NOT NULL AND turn >= 0"):  # a turn of a conversation
        try:
            at = datetime.fromisoformat(ended) if isinstance(ended, str) else None
        except ValueError:
            at = None
        if at is None or at.utcoffset() is None:
            return None, "a turn's end is not a time with an offset"
        latest = at if latest is None or at > latest else latest
    if latest is None:
        return None, "no turn has ended"
    return latest.isoformat(), None


def _order_of(key) -> str | None:
    if not isinstance(key, str):
        return None  # a NULL key, as an old book without attribution can give: no subject, never a failure
    key = key.removeprefix('pending: ')
    return key if key.startswith('ord-') else None


def _subjects(office: shipmod.Ship, desks: set[str], keys) -> dict[str, str]:
    """Subjects of the orders among ``keys`` that one of ``desks`` sent, from the office's store alone."""
    wanted = {key: order for key in keys if (order := _order_of(key))}
    if not wanted or not desks:
        return {}
    store = post.Store(office.runtime)
    found = {}
    for key, order in wanted.items():
        try:
            message = store.get(order)
        except (ShipError, OSError, ValueError):
            continue
        if message.id == order and message.kind == 'order' and message.sender in desks and message.subject:
            found[key] = message.subject
    return found


def _row(row, subject: str | None) -> dict:
    item = {name: getattr(row, name) for name in ROW_FIELDS}
    if subject:
        item['subject'] = subject
    return item


def _read(folder: Path, by: str, timeout: float) -> dict:
    """One crew's book, by named fields; a failure gives its fixed words and no figures."""
    runtime = folder / shipmod.RUNTIME
    path = runtime / BOOK
    try:  # a crew whose files cannot be inspected is that crew unavailable, never the whole view
        shown = _no_link(runtime, directory=True)
        if shown is None:
            return dict(available=False, reason=MISSING)
        if not shown:
            return dict(available=False, reason=LINKED)
        plain = _no_link(path)
        if plain is None:
            return dict(available=False, reason=MISSING)
        if not plain or not _no_link(runtime / JOURNAL, allow_missing=True):
            return dict(available=False, reason=LINKED)
    except OSError:
        return dict(available=False, reason=METADATA_UNREADABLE)
    try:
        with Ledger.reading(path, timeout=timeout) as book:
            # No transaction spans the reads, which can be long (every turn, every attribution's evidence): each
            # statement still takes its own lock, so the service's writer may wait for one statement, never for the
            # whole read. The same connection's data_version, read before and after with every cursor finished, says
            # whether a commit landed between them: then the reads are taken once more, and a second change gives
            # this crew its fixed busy result. Nothing is paired across one.
            for _attempt in range(2):
                before = _version(book)
                reading = _readings(book, by)
                if _version(book) == before:
                    break
            else:
                return dict(available=False, reason=CHANGED)
    except sqlite3.OperationalError as error:
        words = str(error).lower()
        return dict(available=False, reason=BUSY if 'locked' in words or 'busy' in words else UNREADABLE)
    except sqlite3.DatabaseError as error:
        words = str(error).lower()
        return dict(available=False, reason=MALFORMED if 'malformed' in words or 'not a database' in words
                    else UNREADABLE)
    except (OSError, ValueError, TypeError, KeyError):
        return dict(available=False, reason=UNREADABLE)
    return dict(available=True, reason=None, **reading)


def _version(book: Ledger) -> int:
    return book.db.execute('PRAGMA data_version').fetchone()[0]


def _readings(book: Ledger, by: str) -> dict:
    """Every reading of one crew's book, each statement fetched whole."""
    rows = book.rollup(by)
    gaps = dict(unknown_pool_turns=book.db.execute("SELECT COUNT(*) FROM turns WHERE pool = ?",
                                                   (UNKNOWN,)).fetchone()[0],
                # of those, the entries of usage outside every turn (ledger.OUTSIDE_NOTE)
                unknown_pool_outside=book.db.execute("SELECT COUNT(*) FROM turns WHERE pool = ? AND turn < 0",
                                                     (UNKNOWN,)).fetchone()[0],
                unreadable_records=len(book.incomplete_records()),
                unread_spans=len(book.unread_spans()),
                stream_row_limits=len(book.projection_refusals()))
    attribution = attribution_outside = None
    if by == 'order':
        details = book.attributions.details()
        statuses = [item['status'] for item in details]
        attribution = {status: statuses.count(status) for status in ATTRIBUTION_COUNTED}
        # of those counted, the entries of usage outside every turn: no turn, so said apart
        attribution_outside = {status: sum(1 for item in details if item['status'] == status
                                           and isinstance(item.get('turn'), int) and item['turn'] < 0)
                               for status in ATTRIBUTION_COUNTED}
    return dict(rows=rows, gaps=gaps, attribution=attribution, attribution_outside=attribution_outside,
                pending=_pending(book), newest=_newest(book), completion=book.last_completion())


def collect(office: shipmod.Ship, *, by: str | None = None, crew: str | None = None,
            timeout: float | None = None) -> dict:
    by = by or 'order'
    timeout = READ_TIMEOUT if timeout is None else timeout
    project = fleet.project_of(office)
    if office.kind != 'office' or project is None:
        raise ShipError(NOT_OFFICE.format(ship=office.name))
    if by not in ROLLUPS:
        raise ShipError(NO_POOL)
    desks = _caller(office)
    if inside_jail():
        raise ShipError(JAILED)
    crews = []
    for folder in _crews(office, project, crew):
        try:
            declaration = fleet._read_declaration(folder)
            name, kind = declaration.name, declaration.kind
        except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError):
            crews.append(dict(crew=folder.name, available=False, reason=UNREADABLE_DECLARATION,
                              last_accounting=None, running_read=False))
            continue
        if kind != 'crew':
            # Only a ship that declares itself a crew is shown, wherever its folder lies.
            if crew is not None:
                raise ShipError(NO_CREW.format(name=crew))
            continue
        read = _read(folder, by, timeout)
        item = dict(crew=name, available=read['available'], reason=read['reason'],
                    last_accounting=None, running_read=False)
        if read['available']:
            subjects = (_subjects(office, desks, [row.key for row in read['rows']]) if by == 'order'
                        else {})  # a seat rollup carries no order, so no subject is looked up
            completion = read['completion']
            item.update(last_accounting=completion.at,
                        last_accounting_unavailable=None if completion.at else completion_words(completion),
                        last_accounting_current_epoch=completion.current)
            item.update(accounting_pending=read['pending'], newest_turn_end=read['newest'][0],
                        newest_turn_end_unavailable=read['newest'][1], gaps=read['gaps'],
                        rows=[_row(row, subjects.get(row.key)) for row in read['rows']])
            if read['attribution'] is not None:
                item['attribution'] = read['attribution']
                item['attribution_outside'] = read['attribution_outside']
        crews.append(item)
    return dict(kind='crews', by=by, office=office.name, crews=crews)


def _gap_line(gaps: dict) -> str | None:
    outside = gaps.get('unknown_pool_outside', 0)
    unknown = gaps['unknown_pool_turns'] - outside
    parts = [f"{unknown} turns with unknown pool" if unknown else None,
             f"{outside} outside turns with unknown pool" if outside else None,
             f"{gaps['unreadable_records']} unreadable records" if gaps['unreadable_records'] else None,
             f"{gaps['unread_spans']} unread spans: their turns unknown" if gaps['unread_spans'] else None,
             f"{gaps['stream_row_limits']} rows past a stream limit" if gaps['stream_row_limits'] else None]
    shown = [part for part in parts if part]
    return 'gaps: ' + ' · '.join(shown) if shown else None


def render(data: dict) -> list[str]:
    lines = []
    if not data['crews']:
        return ["no crew in this project"]
    for item in data['crews']:
        if lines:
            lines.append('')
        heading = f"crew {item['crew']}"
        if not item['available']:
            lines.append(f"{heading} · {item['reason']}")
            continue
        if item.get('last_accounting'):
            said = completion_words(Completion(item['last_accounting'], None, item.get('last_accounting_current_epoch')))
        else:
            said = item.get('last_accounting_unavailable') or NO_TIME
        lines.append(f"{heading} · {said} · {NOT_RUNNING}")
        if item.get('accounting_pending') is True:
            lines.append(PENDING)
        lines.append(NEWEST.format(at=item['newest_turn_end']) if item['newest_turn_end']
                     else NO_NEWEST.format(why=item['newest_turn_end_unavailable']))
        rows = [_as_row(row) for row in item['rows']]
        lines += ledger_reading.render_rollup(dict(by=data['by'], rows=rows))
        lines += [f"{row['key']}: {row['subject']}" for row in item['rows'] if row.get('subject')]
        if gap := _gap_line(item['gaps']):
            lines.append(gap)
        if attribution := item.get('attribution'):
            outside = item.get('attribution_outside') or {}
            if counted := [f"{count - outside.get(status, 0)} {status}" for status, count in attribution.items()
                           if count - outside.get(status, 0)]:
                lines.append('attribution: ' + ' · '.join(counted) + ' (turns)')
            if apart := [f"{count} {status}" for status, count in outside.items() if count]:
                lines.append('attribution: ' + ' · '.join(apart) + ' (outside turns)')
    return lines


def _as_row(item: dict) -> Row:
    shown = {name: item.get(name, 0) if name == 'outside' else item[name] for name in ROW_FIELDS}
    if shown['key'] is None:
        shown['key'] = '[no key]'  # a NULL key from an old book; the JSON keeps it null, as the book does
    if shown['tool_calls'] is None:
        # ledger.rollup sums tool calls without COALESCE, so turns that hold none give null: the table says
        # 'unknown', never zero, and the JSON keeps the null as the rollup gives it.
        shown['tool_calls'] = 'unknown'
    return Row(**shown)
