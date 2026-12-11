"""Witness that two copies of the code read a ship's records into the same turns and charge each turn to the same
order: offline, on one pinned snapshot, the same for every seat.

Four steps. Each read is made by the code under test, on its own interpreter, from the same snapshot:
  <python of either code> -I tests/turn_parity.py copy LEDGER SNAPSHOT SCOPE [--people]
  <python of code A> -I tests/turn_parity.py read SNAPSHOT A.json
  <python of code B> -I tests/turn_parity.py read SNAPSHOT B.json
  python3 -I tests/turn_parity.py compare A.json B.json

copy and read need an interpreter whose quarterdeck is a copy of the code; compare needs the standard library alone.

LEDGER is a ship's runtime/ledger.sqlite. `copy` takes it into the snapshot by the project's no-write SQLite snapshot
(quarterdeck.harness.sqlite_snapshot: the database's bytes with its committed log applied, the source never opened
through SQLite), and reads only that copy. SCOPE is 'claude', every record whose proved program is Claude or that the
ledger accounts to Claude, or a comma-separated list of seat names. A record is selected from everything the ledger
names with a seat: its turns, its launches and its records rows, so a record with no turn, or one the ledger could not
read, stays in the comparison.

Each record is read by the program the ledger proves wrote it: one harness across all its launch_harnesses rows. A
record with none, or with two, has no proved reader and is unavailable, as is a record whose file is gone, that lies
behind a link anywhere on its path, that is not this user's single-named regular file, or that changed while it or its
companion was copied (device, inode, size, mtime and ctime, read again at the end). A SQLite record is pinned with its
committed log by the same snapshot, or is unavailable. Only regular files go into the snapshot, opened without
following a link: no link is kept, and no sign-in or key file is copied. The ship's post store is copied with every
message's body and subject emptied.

By the rule every copying tool in tests/ keeps (tests/runtime_copy.py), `copy` leaves out the people's records, the
desk's and every seat's of a human session, read from the ship file, in every scope, and their office-internal
messages. It says how many it left out, even when that is every record a named scope asked for. --people includes
them, the one exception to that rule: for an approved parity procedure or measurement that must read the office. The
key, sign-in, no-link and metadata-only post rules hold in both modes.

`read` labels its reading with the reader's quarterdeck version and package digest, and keeps, per record, each turn's
ordinal, start, end, token figures, end reason and the order the code's own ledger attribution (ledger.attribution,
the turns table's order_id) charges it to; a record it cannot read is kept as the error's kind alone. The effective
attribution the ledger derives from delivery receipts (turn_attribution) is not read, so the tool never calls it
equal: compare says it is unproved. `compare` prints counts and identifiers only: record numbers, seats, turn
ordinals, order ids and the two readers' labels.

A record the ledger names whose file is gone is ABSENT, shown by its file name alone; one unreadable by a reader keeps
its error's kind; one unproved or unstable keeps its reason; one left out is LEFT OUT. None of these is ever equal,
and none stops the comparison of the rest. compare exits 0 when every record reads identically under both and none is
absent, unavailable or left out, 1 when any record differs, and 3 when none differs but some record is absent,
unavailable or left out.
"""
import hashlib
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

# Names a copy never carries, wherever they lie in a companion folder: sign-ins and keys.
SECRET_NAMES = ('.credentials.json', 'credentials.json', 'auth.json', 'keys.json')
SECRET_SUFFIXES = ('.key', '.pem')
POST = Path('runtime') / 'post' / 'store'  # the snapshot's post store, where the ledger's Store reads it
BLANKED = {'body': '', 'subject': None}  # the content of a message; attribution never reads it
LIMIT = 40  # entries of one kind printed per record; the rest are counted
READER = '_reader'  # the reading's own label, beside its records
SQLITE = b'SQLite format 3\x00'
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class Unstable(Exception):
    """A source file that is not one stable, single-named regular file of this user's: never copied."""


def _secret(name):
    return name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES)


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _folder(path):
    """A descriptor for ``path``, every component from the root opened without following a link."""
    path = Path(path)
    descriptor = os.open('/', FOLDER)
    try:
        for part in path.parts[1:]:
            child = os.open(part, FOLDER, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except FileNotFoundError:
        os.close(descriptor)
        raise
    except OSError:
        os.close(descriptor)
        raise Unstable('a link or no folder on the way') from None
    return descriptor


def _open_file(folder, name):
    """A regular file of this user's with one name, opened without following a link: (descriptor, its identity)."""
    try:
        named = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(named.st_mode):
            raise Unstable('not a regular file')
        descriptor = os.open(name, FILE, dir_fd=folder)
    except FileNotFoundError:
        raise
    except OSError:
        raise Unstable('not opened') from None
    opened = os.fstat(descriptor)
    if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.getuid() or opened.st_nlink != 1
            or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)):
        os.close(descriptor)
        raise Unstable('not a single-named regular file of this user\'s')
    return descriptor, _identity(opened)


def _unchanged(folder, name, descriptor, identity):
    """Whether the open file and the name both still show exactly the identity it was opened with."""
    try:
        return (_identity(os.fstat(descriptor)) == identity
                and _identity(os.stat(name, dir_fd=folder, follow_symlinks=False)) == identity)
    except OSError:
        return False


def _copy_open(folder, name, dest):
    """Copy one file read through its own descriptor; Unstable when it changed while copied."""
    descriptor, identity = _open_file(folder, name)
    try:
        with os.fdopen(os.dup(descriptor), 'rb') as source, open(dest, 'xb') as sink:
            while chunk := source.read(1 << 20):
                sink.write(chunk)
        if not _unchanged(folder, name, descriptor, identity):
            dest.unlink()
            raise Unstable('changed while copied')
    finally:
        os.close(descriptor)


def _copy_tree(folder, dest):
    """The regular files under an open folder, no link kept or followed and no sign-in or key: the links left out."""
    links = 0
    dest.mkdir()
    with os.scandir(folder) as entries:
        found = sorted((entry.name, entry.is_symlink(), entry.is_dir(follow_symlinks=False)) for entry in entries)
    for name, link, is_folder in found:
        if link:
            links += 1
        elif is_folder:
            try:
                child = os.open(name, FOLDER, dir_fd=folder)
            except OSError:
                links += 1  # swapped for a link since it was listed: left out
                continue
            try:
                links += _copy_tree(child, dest / name)
            finally:
                os.close(child)
        elif not _secret(name):
            try:
                _copy_open(folder, name, dest / name)
            except FileNotFoundError:
                continue  # gone since it was listed: nothing of it is kept
    return links


def snapshot_ledger(ledger, destination):
    """The ledger with its committed log applied, by the project's no-write snapshot; later queries read the copy."""
    from quarterdeck.harness import sqlite_snapshot

    _, merged = sqlite_snapshot.snapshot(Path(ledger), bound=None)  # the ship's own ledger: no seat's bound
    Path(destination).write_bytes(merged)
    return destination


def records(ledger, scope):
    """(seat, record, harness) for the scope, from every record the ledger names with a seat; harness is None when no
    single program is proved for the record."""
    db = sqlite3.connect(ledger)
    try:
        tables = {row[0] for row in db.execute("select name from sqlite_master where type='table'")}
        programs = {}
        if 'launch_harnesses' in tables:
            for record, harness in db.execute('select distinct record, harness from launch_harnesses'):
                programs.setdefault(record, set()).add(harness)
        seat_of = dict(db.execute('select record, min(seat) from turns group by record'))
        for table in ('record_launches', 'records'):
            if table in tables:
                for record, seat in db.execute(f'select record, min(seat) from {table} group by record'):
                    seat_of.setdefault(record, seat)
        if scope == 'claude':
            accounted = {row[0] for row in db.execute("select distinct record from turns where model like 'claude%' "
                                                      "or pool like 'claude%'")}
            chosen = {record for record in seat_of if record in accounted or programs.get(record) == {'claude'}}
        else:
            seats = {seat for seat in scope.split(',') if seat}
            if not seats:
                raise SystemExit('scope: claude, or a comma-separated list of seats')
            chosen = {record for record, seat in seat_of.items() if seat in seats}
        return [(seat_of[record], record, next(iter(programs[record])) if len(programs.get(record, ())) == 1 else None)
                for record in sorted(chosen, key=lambda record: (seat_of[record], record))]
    finally:
        db.close()


def _present(src):
    """Whether the record's name is there, read without following a link and without opening it: False when it or a
    folder on its way is gone; Unstable when a link stands on the way."""
    try:
        parent = _folder(src.parent)
    except FileNotFoundError:
        return False
    try:
        os.stat(src.name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        raise Unstable('not read') from None
    finally:
        os.close(parent)


def _copy_record(src, folder):
    """The record and its companion folder into ``folder``; Unstable or FileNotFoundError when it cannot be pinned."""
    parent = _folder(src.parent)
    try:
        descriptor, identity = _open_file(parent, src.name)
        try:
            head = os.pread(descriptor, len(SQLITE), 0)
        finally:
            os.close(descriptor)
        if head == SQLITE:  # a native SQLite record: pinned with its committed log, never opened through SQLite
            from quarterdeck.harness import sqlite_snapshot
            try:
                _, merged = sqlite_snapshot.snapshot(src)
            except Exception:
                raise Unstable('its SQLite state could not be pinned') from None
            (folder / src.name).write_bytes(merged)
            return 0
        _copy_open(parent, src.name, folder / src.name)
        links = 0
        try:
            companion = os.open(src.stem, FOLDER, dir_fd=parent)
        except FileNotFoundError:
            companion = None
        except OSError:
            companion, links = None, 1  # a link where its companion folder lies: left out
        if companion is not None:
            try:
                links += _copy_tree(companion, folder / src.stem)
            finally:
                os.close(companion)
        again, now = _open_file(parent, src.name)  # the record once more, after its companion
        os.close(again)
        if now != identity:
            raise Unstable('changed while its companion was copied')
        return links
    finally:
        os.close(parent)


def copy_post(source, destination, internal=frozenset()):
    """Every message's metadata, its body and subject emptied, but the ``internal`` ones. Returns the count copied."""
    destination.mkdir(parents=True)
    count = 0
    for path in sorted(source.glob('*.json')) if source.is_dir() else ():
        if path.name.startswith('.') or path.is_symlink() or not path.is_file() or path.stem in internal:
            continue
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            continue
        data.update({key: value for key, value in BLANKED.items() if key in data})
        (destination / path.name).write_text(json.dumps(data))
        count += 1
    return count


def copy(ledger, root, scope, people=False):
    root = Path(root)
    runtime = Path(ledger).parent
    runtime_copy = None
    names = frozenset()
    if not people:
        try:
            from tests import runtime_copy
        except ImportError:  # run as a script: its own folder is on the path (see the end of this file)
            import runtime_copy
        names = runtime_copy.people(runtime.parent)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    copied_ledger = snapshot_ledger(ledger, root / 'ledger.sqlite')
    index, links = [], 0
    for n, (seat, record, harness) in enumerate(records(copied_ledger, scope)):
        src = Path(record)
        item = {'n': n, 'seat': seat}
        if names and (seat in names or runtime_copy.theirs(src, runtime, names)):
            index.append({**item, 'excluded': 'a person\'s record'})
            continue
        if _secret(src.name) or not src.is_absolute():
            index.append({**item, 'unavailable': 'not a record'})
            continue
        try:  # presence first, so a missing record is absent whatever its reader; nothing is copied yet
            present = _present(src)
        except Unstable as why:
            index.append({**item, 'unavailable': str(why)})
            continue
        if not present:
            index.append({**item, 'absent': src.name})  # its name alone: never the path it was named at
            continue
        if harness is None:
            index.append({**item, 'unavailable': 'reader unproved'})
            continue
        folder = root / 'records' / f'{n:04d}'
        folder.mkdir(parents=True)
        try:
            links += _copy_record(src, folder)
        except FileNotFoundError:
            _remove(folder)
            index.append({**item, 'absent': src.name})  # its name alone: never the path it was named at
            continue
        except Unstable as why:
            _remove(folder)
            index.append({**item, 'unavailable': str(why)})
            continue
        index.append({**item, 'harness': harness, 'record': str((folder / src.name).relative_to(root))})
    store = runtime / 'post' / 'store'
    internal = runtime_copy.office_internal(store, runtime.parent, names) if names else frozenset()
    messages = copy_post(store, root / POST, internal)
    (root / 'index.json').write_text(json.dumps(index))
    left = sum('excluded' in item for item in index)
    print(f'copied {sum("record" in item for item in index)} records, {sum("absent" in item for item in index)} '
          f'absent, {sum("unavailable" in item for item in index)} unavailable, {messages} messages, '
          f'{links} links left out')
    if left:
        print(f'left out {left} of the people\'s records' + (' (every record of this scope)' if left == len(index) else '')
              + ' and their office-internal messages; --people includes them')


def _remove(folder):
    for path in sorted(folder.rglob('*'), reverse=True):
        path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()
    folder.rmdir()


def reader_label():
    """The reading code's own witness: its quarterdeck version and a digest of its package's sources."""
    import quarterdeck
    from importlib import metadata
    try:
        version = metadata.version('quarterdeck')
    except metadata.PackageNotFoundError:
        version = 'unknown'
    package = Path(quarterdeck.__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(package.rglob('*.py')):
        digest.update(path.relative_to(package).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return {'quarterdeck': version, 'package': digest.hexdigest()[:16]}


def read(root, out):
    from quarterdeck import harness as harnesses
    from quarterdeck.ledger import attribution
    from quarterdeck.post import Store

    root = Path(root)
    store = Store(root / POST.parents[1])
    index = json.loads((root / 'index.json').read_text())
    result = {READER: reader_label()}
    for item in index:
        if 'excluded' in item:
            result[item['n']] = {'seat': item['seat'], 'error': 'excluded'}
            continue
        if 'absent' in item:
            result[item['n']] = {'seat': item['seat'], 'error': 'absent', 'file': item['absent']}
            continue
        if 'record' not in item:
            result[item['n']] = {'seat': item['seat'], 'error': item.get('unavailable', 'unavailable')}
            continue
        try:
            adapter = harnesses._adapter_class(item['harness'])
        except Exception:  # this code has no reader for the proved program
            result[item['n']] = {'seat': item['seat'], 'error': 'reader unproved'}
            continue
        try:
            turns = adapter.turns(root / item['record'])
            result[item['n']] = {'seat': item['seat'], 'turns': [
                [t.index, t.started.isoformat() if t.started else None, t.ended.isoformat() if t.ended else None,
                 [t.tokens.read_cached, t.tokens.read_uncached, t.tokens.cache_written, t.tokens.written,
                  t.tokens.unmeasured] if t.tokens is not None else None,
                 t.end_reason, attribution(store, item['seat'], t)]
                for t in turns]}
        except Exception as error:  # the error's kind only, never its text
            result[item['n']] = {'seat': item['seat'], 'error': type(error).__name__}
    Path(out).write_text(json.dumps(result))
    label = result[READER]
    print(f"read {len(result) - 1} records with quarterdeck {label['quarterdeck']} package {label['package']}")


def differences(old, new):
    """What changed between two readings of one record, by each turn's own start and end."""
    def keyed(turns):
        found = {}
        for turn in turns:
            found.setdefault((turn[1], turn[2]), []).append(turn)
        return found
    a, b = keyed(old), keyed(new)
    ambiguous = sorted({turn[0] for key in a.keys() | b.keys() if len(a.get(key, ())) > 1 or len(b.get(key, ())) > 1
                        for turn in a.get(key, []) + b.get(key, [])})
    single = lambda found: {key: turns[0] for key, turns in found.items() if len(turns) == 1}
    a, b = single(a), single(b)
    return dict(
        dropped=sorted(a[key][0] for key in a.keys() - b.keys()),
        added=sorted(b[key][0] for key in b.keys() - a.keys()),
        moved=sorted((a[key][0], b[key][0]) for key in a.keys() & b.keys() if a[key][0] != b[key][0]),
        attribution=sorted((b[key][0], a[key][5], b[key][5]) for key in a.keys() & b.keys() if a[key][5] != b[key][5]),
        figures=sorted(b[key][0] for key in a.keys() & b.keys() if a[key][3:5] != b[key][3:5]),
        ambiguous=ambiguous)


def compare(old, new):
    a, b = json.loads(Path(old).read_text()), json.loads(Path(new).read_text())
    labels = a.pop(READER, None), b.pop(READER, None)
    same, differ, unavailable, excluded, absent = 0, [], [], [], []
    for n in sorted(set(a) | set(b), key=int):
        x, y = a.get(n), b.get(n)
        if x is not None and y is not None and x.get('error') == y.get('error') == 'excluded':
            excluded.append((n, x['seat']))
            continue
        if x is not None and y is not None and x.get('error') == y.get('error') == 'absent':
            absent.append((n, x['seat'], x.get('file') if x.get('file') == y.get('file') else 'two names'))
            continue
        if x is None or y is None or 'error' in x or 'error' in y:
            unavailable.append((n, (x or y)['seat'], (x or {}).get('error', 'not in the reading'),
                                (y or {}).get('error', 'not in the reading')))
            continue
        if x['turns'] == y['turns']:
            same += 1
            continue
        differ.append((n, x['seat'], len(x['turns']), len(y['turns']), differences(x['turns'], y['turns'])))
    print('readers: ' + '; '.join(f"{side} quarterdeck {label['quarterdeck']} package {label['package']}"
                                  if label else f'{side} unlabelled' for side, label in zip(('old', 'new'), labels)))
    print(f'records: {len(set(a) | set(b))}, identical {same}, differ {len(differ)}, absent {len(absent)}, '
          f'unavailable {len(unavailable)}, left out {len(excluded)}')
    seats = {}
    for n in a:
        seats.setdefault(a[n]['seat'], [0, 0])[0] += 1
        seats[a[n]['seat']][1] += len(a[n].get('turns') or [])
    print('coverage by seat (records, turns): ' + ', '.join(f'{k} {v[0]}/{v[1]}' for k, v in sorted(seats.items())))
    print('attribution compared: the ledger order_id (ledger.attribution); effective attribution from delivery '
          'receipts (turn_attribution): not read, unproved')
    for n, seat, ca, cb, found in differ:
        parts = [f'{name} {value[:LIMIT]}' + (f' (+{len(value) - LIMIT} more)' if len(value) > LIMIT else '')
                 for name, value in found.items() if value]
        print(f'  DIFFERS record {n} seat {seat}: turns {ca} -> {cb}; ' + '; '.join(parts))
    for n, seat, name in absent:
        print(f'  ABSENT record {n} seat {seat}: file {name}')
    for n, seat, ea, eb in unavailable:
        print(f'  UNAVAILABLE record {n} seat {seat}: old {ea}, new {eb}')
    if excluded:
        counts = {}
        for _, seat in excluded:
            counts[seat] = counts.get(seat, 0) + 1
        print(f'  LEFT OUT {len(excluded)} of the people\'s records, by seat: '
              + ', '.join(f'{seat} {count}' for seat, count in sorted(counts.items())))
    return 1 if differ else 3 if absent or unavailable or excluded else 0


if __name__ == '__main__':
    sys.dont_write_bytecode = True  # nothing left beside this file, as testrun.py leaves nothing
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script's own folder off the path
    command, *args = sys.argv[1:] or ['help']
    if command == 'copy' and len(args) in (3, 4) and args[3:] in ([], ['--people']):
        copy(*args[:3], people=args[3:] == ['--people'])
    elif command == 'read' and len(args) == 2:
        read(*args)
    elif command == 'compare' and len(args) == 2:
        sys.exit(compare(*args))
    else:
        print(__doc__)
        sys.exit(2)
