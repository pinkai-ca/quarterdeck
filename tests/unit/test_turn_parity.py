"""The offline turn parity tool in tests/: one pinned snapshot without sign-ins or keys, each code's reader and order
attribution, numbers and identifiers only, the same for every seat. Generated ledger, records and post only."""
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from quarterdeck import harness
from tests import turn_parity

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures/claude/2.1.331/notice-forms-and-resume.jsonl'
ORDER = '-'.join(('ord', '20260101', '0000', 'synthetic', 'a1b2c3'))  # generated message ids, made at run time
REPORT = '-'.join(('rep', '20260101', '0001', 'seat-one', 'd4e5f6'))
INTERNAL = '-'.join(('ord', '20260101', '0002', 'seat-two', 'e5f6a7'))  # between people alone
SHIP = """[ship]
name = "Synthetic parity"
operator = "issuer"
[pools.fake]
provider = "synthetic"
[sessions.crew]
title = "Synthetic crew"
[sessions.office]
title = "Synthetic office"
human = true
""" + ''.join(f"""[seats.{seat}]
session = "{session}"
role = "{role}"
harness = "fake"
pool = "fake"
model = "fake-1"
""" for seat, session, role in (('seat-one', 'crew', 'worker'), ('seat-two', 'office', 'desk'),
                                 ('seat-four', 'crew', 'worker'), ('seat-five', 'crew', 'worker')))


def session(n):
    return '-'.join(('0' * 8, '0' * 4, '4000', '8000', format(n, '012x')))  # a generated record name


def message(folder, id, kind, sender, to, at, re=None):
    (folder / f'{id}.json').write_text(json.dumps(dict(
        id=id, kind=kind, to=to, at=at.isoformat(), body='synthetic body, never copied', re=re,
        subject='synthetic subject, never copied', due=None, speed=None, **{'from': sender})))


@pytest.fixture
def ship(tmp_path):
    tmp_path = tmp_path.resolve()  # the copy walks every folder of a record's path without following a link
    (tmp_path / 'ship.toml').write_text(SHIP)
    runtime = tmp_path / 'runtime'
    home = runtime / 'seats' / 'seat-one' / 'home'
    first = home / 'a' / f'{session(1)}.jsonl'
    second = runtime / 'seats' / 'seat-two' / 'home' / 'b' / f'{session(2)}.jsonl'  # the desk's: a person's
    other = home / 'e' / f'{session(4)}.jsonl'  # proved written by another program: never read as Claude
    unproved = home / 'f' / f'{session(5)}.jsonl'  # no program proved for it
    for record in (first, second, other, unproved):
        record.parent.mkdir(parents=True)
        shutil.copy(FIXTURE, record)
    companion = first.with_suffix('')
    (companion / 'subagents').mkdir(parents=True)
    (companion / 'subagents' / 'agent-synthetic.jsonl').write_text('{}\n')
    for name in ('.credentials.json', 'auth.json', 'service.key'):
        (companion / name).write_text('synthetic secret, never copied')
    outside = tmp_path / 'outside.txt'
    outside.write_text('synthetic file outside the ship, never copied')
    (companion / 'linked.txt').symlink_to(outside)
    (companion / 'linked-folder').symlink_to(tmp_path)
    turns = harness.get('claude').turns(first)
    store = runtime / 'post' / 'store'
    store.mkdir(parents=True)
    # An order open before the first turn, closed by a report sent inside the second turn.
    message(store, ORDER, 'order', 'desk', 'seat-one', turns[0].started - timedelta(minutes=1))
    message(store, REPORT, 'report', 'seat-one', 'desk', turns[1].started + (turns[1].ended - turns[1].started) / 2,
            re=ORDER)
    message(store, INTERNAL, 'order', 'seat-two', 'seat-two', turns[0].started)
    quiet = home / 'g' / f'{session(6)}.jsonl'  # launched, with no turn yet: known only to its launch
    broken = home / 'h' / f'{session(7)}.jsonl'  # one the ledger could not read: known only to its records row
    for record, text in ((quiet, ''), (broken, 'not a record of any program\n')):
        record.parent.mkdir(parents=True)
        record.write_text(text)
    db = sqlite3.connect(runtime / 'ledger.sqlite')
    db.execute('CREATE TABLE turns (record TEXT, turn INTEGER, seat TEXT, pool TEXT, model TEXT)')
    db.execute('CREATE TABLE launch_harnesses (record TEXT, at TEXT, seat TEXT, pool TEXT, harness TEXT)')
    db.execute('CREATE TABLE record_launches (record TEXT, at TEXT, seat TEXT, pool TEXT)')
    db.execute('CREATE TABLE records (record TEXT, seat TEXT, pool TEXT, error TEXT, evidence TEXT)')
    db.execute('INSERT INTO record_launches VALUES (?, ?, ?, ?)', (str(quiet), 'a', 'seat-one', 'pool-one'))
    db.execute('INSERT INTO records VALUES (?, ?, ?, ?, ?)', (str(broken), 'seat-one', 'pool-one', 'synthetic', None))
    absent = home / 'c' / f'{session(3)}.jsonl'
    db.executemany('INSERT INTO turns VALUES (?, ?, ?, ?, ?)', [
        (str(first), 0, 'seat-one', 'pool-one', 'claude-synthetic'),
        (str(second), 0, 'seat-two', 'pool-one', 'claude-synthetic'),
        (str(absent), 0, 'seat-one', 'pool-one', 'claude-synthetic'),
        (str(other), 0, 'seat-four', 'pool-one', 'claude-synthetic'),
        (str(unproved), 0, 'seat-five', 'pool-one', 'claude-synthetic'),
        (str(home / 'd.jsonl'), 0, 'seat-three', 'pool-two', 'other-model')])
    db.executemany('INSERT INTO launch_harnesses VALUES (?, ?, ?, ?, ?)', [
        (str(first), 'a', 'seat-one', 'pool-one', 'claude'), (str(first), 'b', 'seat-one', 'pool-one', 'claude'),
        (str(second), 'a', 'seat-two', 'pool-one', 'claude'), (str(absent), 'a', 'seat-one', 'pool-one', 'claude'),
        (str(other), 'a', 'seat-four', 'pool-one', 'codex'), (str(quiet), 'a', 'seat-one', 'pool-one', 'claude'),
        (str(broken), 'a', 'seat-one', 'pool-one', 'claude')])
    db.commit()
    db.close()
    return runtime / 'ledger.sqlite', first, turns


def test_copy_leaves_out_every_sign_in_key_and_message_content(tmp_path, ship):
    db, first, _ = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'claude', people=True)
    index = json.loads((root / 'index.json').read_text())
    assert [(item['seat'], item.get('harness'), item.get('unavailable')) for item in index] == [
        ('seat-five', None, 'reader unproved'), ('seat-four', 'codex', None), ('seat-one', 'claude', None),
        ('seat-one', None, None), ('seat-one', 'claude', None), ('seat-one', 'claude', None),
        ('seat-two', 'claude', None)]
    copied = {path.name for path in root.rglob('*') if path.is_file()}
    assert not any(path.is_symlink() for path in root.rglob('*'))
    assert not copied & {'linked.txt', 'outside.txt'} and not (root / 'records' / '0002' / first.stem / 'linked-folder').exists()
    assert sorted(path.name for path in db.parent.iterdir() if path.name.startswith('ledger')) == ['ledger.sqlite']
    assert {'agent-synthetic.jsonl', first.name, 'index.json', f'{ORDER}.json', f'{REPORT}.json'} <= copied
    assert not copied & {'.credentials.json', 'auth.json', 'service.key'}
    assert not any(str(db.parent) in json.dumps(item) for item in index)  # named by number alone
    posted = [json.loads(path.read_text()) for path in (root / turn_parity.POST).iterdir()]
    assert {(m['body'], m['subject']) for m in posted} == {('', None)}
    assert not any('synthetic body' in path.read_text() for path in root.rglob('*.json'))


def test_a_seat_list_scope_selects_those_seats_alone(tmp_path, ship):
    db, _, _ = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-two')
    assert [item['seat'] for item in json.loads((root / 'index.json').read_text())] == ['seat-two']
    with pytest.raises(SystemExit):
        turn_parity.records(db, ',')


def test_read_charges_each_turn_by_the_ledgers_own_attribution(tmp_path, ship):
    db, _, turns = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'claude', people=True)
    turn_parity.read(root, tmp_path / 'a.json')
    turn_parity.read(root, tmp_path / 'b.json')
    reading = json.loads((tmp_path / 'a.json').read_text())
    assert reading == json.loads((tmp_path / 'b.json').read_text())
    assert reading['0'] == {'seat': 'seat-five', 'error': 'reader unproved'}
    assert reading['3'] == {'seat': 'seat-one', 'error': 'absent', 'file': f'{session(3)}.jsonl'}
    read = reading['2']['turns']
    assert [turn[0] for turn in read] == [turn.index for turn in turns]
    assert [turn[5] for turn in read[:2]] == [ORDER, ORDER]  # open, then closed by the report inside turn 1
    assert {turn[5] for turn in read[2:]} == {'-'}  # closed before each later turn: unattributed
    assert all(len(turn) == 6 and type(turn[0]) is int for turn in read)
    assert all(isinstance(value, int) for turn in read if turn[3] for value in turn[3])
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'b.json') == 3  # the absent record is never equal


def test_each_record_is_read_by_its_own_proved_program(tmp_path, ship):
    """The non-Claude control: a record proved written by Codex is read by the Codex reader, never as Claude."""
    db, _, _ = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'claude', people=True)
    turn_parity.read(root, tmp_path / 'a.json')
    reading = json.loads((tmp_path / 'a.json').read_text())
    item = next(item for item in json.loads((root / 'index.json').read_text()) if item.get('harness') == 'codex')
    record = root / item['record']
    assert reading['1'] == {'seat': 'seat-four', 'error': 'RecordError'}  # Codex's reader refuses the file
    with pytest.raises(Exception) as refused:
        harness.get('codex').turns(record)
    assert type(refused.value).__name__ == 'RecordError'
    assert harness.get('claude').turns(record)  # the Claude reader would have read turns from it
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'a.json') == 3  # unavailable, never equal


@pytest.mark.parametrize('when', ['its own copy', 'its companion\'s copy'])
def test_a_record_that_changes_while_copied_is_held(tmp_path, ship, monkeypatch, when):
    """Identity, size, mtime and ctime are read again after the record's own copy and after its companion's."""
    db, first, _ = ship
    grow = lambda: first.open('a').write('{}\n')
    if when == 'its own copy':
        original = turn_parity._unchanged
        def changing(folder, name, descriptor, identity):
            if name == first.name:
                grow()
            return original(folder, name, descriptor, identity)
        monkeypatch.setattr(turn_parity, '_unchanged', changing)
        expected = 'changed while copied'
    else:
        original = turn_parity._copy_tree
        def changing(folder, dest):
            links = original(folder, dest)
            grow()
            return links
        monkeypatch.setattr(turn_parity, '_copy_tree', changing)
        expected = 'changed while its companion was copied'
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-one')
    index = json.loads((root / 'index.json').read_text())
    assert index[0] == {'n': 0, 'seat': 'seat-one', 'unavailable': expected}
    assert not (root / 'records' / '0000').exists()


def test_a_record_with_no_turn_or_an_unread_one_stays_in_the_comparison(tmp_path, ship, capsys):
    """Selection starts from every record the ledger names with a seat, not from its turns alone."""
    db, _, _ = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-one')
    turn_parity.read(root, tmp_path / 'a.json')
    reading = json.loads((tmp_path / 'a.json').read_text())
    assert reading['2'] == {'seat': 'seat-one', 'turns': []}  # launched, no turn: read and kept
    assert reading['3']['seat'] == 'seat-one' and 'error' in reading['3']  # the ledger's unread record: its error kind
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'a.json') == 3
    out = capsys.readouterr().out
    assert 'identical 2,' in out and 'UNAVAILABLE record 3 seat seat-one' in out


def listing(folder):
    return sorted((path.name, path.stat().st_size, path.stat().st_mtime_ns) for path in folder.iterdir())


def wal_database(path):
    """A database in write-ahead mode whose last rows are committed in its log alone, its writer still open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA wal_autocheckpoint=0')
    return db


def test_the_ledger_is_pinned_with_its_committed_log_and_its_folder_left_as_it_was(tmp_path, ship):
    db, first, _ = ship
    live = sqlite3.connect(db)
    live.execute('PRAGMA journal_mode=WAL')
    live.execute('PRAGMA wal_autocheckpoint=0')
    later = first.with_name('late.jsonl')
    shutil.copy(first, later)
    live.execute('INSERT INTO turns VALUES (?, 0, ?, ?, ?)', (str(later), 'seat-one', 'pool-one', 'claude-synthetic'))
    live.execute('INSERT INTO launch_harnesses VALUES (?, ?, ?, ?, ?)',
                 (str(later), 'a', 'seat-one', 'pool-one', 'claude'))
    live.commit()  # committed in the log alone: no checkpoint while the writer stays open
    assert (db.parent / 'ledger.sqlite-wal').stat().st_size > 0
    before = listing(db.parent)
    turn_parity.copy(db, tmp_path / 'snapshot', 'seat-one')
    assert listing(db.parent) == before, 'the live ledger was read without a write beside it'
    copied = sqlite3.connect(tmp_path / 'snapshot' / 'ledger.sqlite')
    assert copied.execute('select count(*) from turns where record = ?', (str(later),)).fetchone() == (1,)
    assert [item['record'].endswith('late.jsonl') for item in json.loads(
        (tmp_path / 'snapshot' / 'index.json').read_text()) if 'record' in item].count(True) == 1
    live.close()


def test_a_native_sqlite_record_is_pinned_with_its_committed_log(tmp_path, ship):
    db, _, _ = ship
    record = db.parent / 'seats' / 'seat-four' / 'home' / 'native' / 'synthetic.db'
    native = wal_database(record)
    native.execute('CREATE TABLE synthetic (n INTEGER)')
    native.execute('INSERT INTO synthetic VALUES (1)')
    native.commit()
    native.execute('INSERT INTO synthetic VALUES (2)')
    native.commit()  # its writer stays open: the second row lies in the log alone
    ledger = sqlite3.connect(db)
    ledger.execute('INSERT INTO record_launches VALUES (?, ?, ?, ?)', (str(record), 'a', 'seat-four', 'pool-one'))
    ledger.execute('INSERT INTO launch_harnesses VALUES (?, ?, ?, ?, ?)',
                   (str(record), 'a', 'seat-four', 'pool-one', 'opencode'))
    ledger.commit()
    ledger.close()
    before = listing(record.parent)
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-four')
    assert listing(record.parent) == before, 'the native database was read without a write beside it'
    [item] = [item for item in json.loads((root / 'index.json').read_text()) if item.get('harness') == 'opencode']
    pinned = root / item['record']
    assert not pinned.with_name(pinned.name + '-wal').exists()
    assert sqlite3.connect(pinned).execute('select n from synthetic order by n').fetchall() == [(1,), (2,)]
    native.close()


def test_the_documented_isolated_commands_run_as_written(tmp_path, ship):
    """copy and read under the code's own interpreter with -I, compare with the standard library alone (-I -S)."""
    db, _, _ = ship
    script = Path(turn_parity.__file__)
    run = lambda *argv: subprocess.run([*argv], capture_output=True, text=True, cwd=tmp_path, timeout=300)
    copied = run(sys.executable, '-I', script, 'copy', db, tmp_path / 'snapshot', 'claude')
    assert copied.returncode == 0, copied.stderr
    assert "left out 1 of the people's records" in copied.stdout
    for out in ('a.json', 'b.json'):
        read = run(sys.executable, '-I', script, 'read', tmp_path / 'snapshot', tmp_path / out)
        assert read.returncode == 0, read.stderr
    label = turn_parity.reader_label()
    assert json.loads((tmp_path / 'a.json').read_text())[turn_parity.READER] == label
    compared = run(sys.executable, '-I', '-S', script, 'compare', tmp_path / 'a.json', tmp_path / 'b.json')
    assert compared.returncode == 3, compared.stderr  # the absent, unproved and left-out records are never equal
    out = compared.stdout
    assert f'  ABSENT record 3 seat seat-one: file {session(3)}.jsonl' in out and str(db.parent) not in out
    assert 'identical 2, differ 0, absent 1, unavailable 3, left out 1' in out, out  # the rest still compared
    assert (f"readers: old quarterdeck {label['quarterdeck']} package {label['package']}; "
            f"new quarterdeck {label['quarterdeck']} package {label['package']}") in compared.stdout
    helped = run(sys.executable, '-I', '-S', script)
    assert helped.returncode == 2 and 'Witness that two copies' in helped.stdout


TURNS = [[0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:01:00+00:00', [1, 2, 3, 4, 0], None, 'ord-a'],
         [1, '2026-01-01T00:10:00+00:00', '2026-01-01T00:11:00+00:00', [5, 6, 7, 8, 0], None, 'ord-a'],
         [2, '2026-01-01T00:20:00+00:00', '2026-01-01T00:21:00+00:00', [9, 9, 9, 9, 0], None, '-']]


def write(path, turns, error=None):
    path.write_text(json.dumps({'0': {'seat': 'seat-one', 'turns': turns} if error is None
                                else {'seat': 'seat-one', 'error': error}}))
    return path


@pytest.mark.parametrize(('how', 'expected'), [
    ('dropped', 'turns 3 -> 2; dropped [2]'),
    ('moved', 'turns 3 -> 3; moved [(2, 3)]'),
    ('attribution', "turns 3 -> 3; attribution [(1, 'ord-a', 'ord-b')]"),
])
def test_compare_reports_exactly_one_difference(tmp_path, capsys, how, expected):
    changed = json.loads(json.dumps(TURNS))
    if how == 'dropped':
        changed.pop()
    elif how == 'moved':
        changed[2][0] = 3
    else:
        changed[1][5] = 'ord-b'
    assert turn_parity.compare(write(tmp_path / 'a.json', TURNS), write(tmp_path / 'b.json', changed)) == 1
    out = capsys.readouterr().out
    assert 'records: 1, identical 0, differ 1, absent 0, unavailable 0' in out
    assert f'  DIFFERS record 0 seat seat-one: {expected}\n' in out


def test_identical_readings_pass(tmp_path, capsys):
    assert turn_parity.compare(write(tmp_path / 'a.json', TURNS), write(tmp_path / 'b.json', TURNS)) == 0
    assert 'records: 1, identical 1, differ 0, absent 0, unavailable 0' in capsys.readouterr().out


@pytest.mark.parametrize('errors', [('unavailable', None), (None, 'ValueError'), ('ValueError', 'ValueError')])
def test_an_unreadable_record_is_unavailable_never_equal(tmp_path, capsys, errors):
    a = write(tmp_path / 'a.json', TURNS, errors[0])
    b = write(tmp_path / 'b.json', TURNS, errors[1])
    assert turn_parity.compare(a, b) == 3
    out = capsys.readouterr().out
    assert 'identical 0, differ 0, absent 0, unavailable 1' in out and 'UNAVAILABLE record 0 seat seat-one' in out


def test_the_peoples_records_are_left_out_unless_explicitly_included(tmp_path, ship, capsys):
    """The default keeps runtime_copy's rule in every scope; --people is the approved exception."""
    db, _, _ = ship
    left, kept = tmp_path / 'left', tmp_path / 'kept'
    turn_parity.copy(db, left, 'claude')
    out = capsys.readouterr().out
    assert "left out 1 of the people's records and their office-internal messages; --people includes them" in out
    index = json.loads((left / 'index.json').read_text())
    assert [item['seat'] for item in index if 'excluded' in item] == ['seat-two']
    assert not (left / 'records' / '0006').exists() and not (left / turn_parity.POST / f'{INTERNAL}.json').exists()
    turn_parity.read(left, tmp_path / 'a.json')
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'a.json') == 3  # left out: never equal
    assert "LEFT OUT 1 of the people's records, by seat: seat-two 1" in capsys.readouterr().out
    turn_parity.copy(db, kept, 'claude', people=True)
    assert not any('excluded' in item for item in json.loads((kept / 'index.json').read_text()))
    assert (kept / 'records' / '0006').is_dir() and (kept / turn_parity.POST / f'{INTERNAL}.json').is_file()
    assert json.loads((kept / turn_parity.POST / f'{INTERNAL}.json').read_text())['body'] == ''


def test_a_named_scope_of_people_alone_says_every_record_was_left_out(tmp_path, ship, capsys):
    db, _, _ = ship
    turn_parity.copy(db, tmp_path / 'left', 'seat-two')
    assert "(every record of this scope)" in capsys.readouterr().out
    assert [item.get('excluded') for item in json.loads((tmp_path / 'left' / 'index.json').read_text())] == [
        "a person's record"]


def test_a_ledger_known_record_whose_file_is_gone_is_absent_beside_a_readable_one(tmp_path, ship, capsys):
    """Never equal, never aborting the rest, and named by its file alone, apart from unreadable and unproved ones."""
    db, first, _ = ship
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-one')
    index = json.loads((root / 'index.json').read_text())
    assert [('absent' in item, 'record' in item) for item in index] == [
        (False, True), (True, False), (False, True), (False, True)]
    assert index[1]['absent'] == f'{session(3)}.jsonl' and str(db.parent) not in json.dumps(index)
    turn_parity.read(root, tmp_path / 'a.json')
    turn_parity.read(root, tmp_path / 'b.json')
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'b.json') == 3
    out = capsys.readouterr().out
    assert 'identical 2, differ 0, absent 1, unavailable 1, left out 0' in out
    assert f'  ABSENT record 1 seat seat-one: file {session(3)}.jsonl' in out
    assert 'UNAVAILABLE record 3 seat seat-one' in out and 'UNAVAILABLE record 1' not in out


def test_a_missing_record_is_absent_even_when_its_reader_is_unproved(tmp_path, ship, capsys):
    """Presence is read before the reader is chosen; an existing record with no proved reader stays unproved, and
    nothing of either is copied."""
    db, _, _ = ship
    seat_five = db.parent / 'seats' / 'seat-five' / 'home'
    gone = seat_five / 'x' / f'{session(8)}.jsonl'  # named by the ledger, no file, no launch_harnesses row
    ledger = sqlite3.connect(db)
    ledger.execute('INSERT INTO turns VALUES (?, 0, ?, ?, ?)', (str(gone), 'seat-five', 'pool-one', 'claude-synthetic'))
    ledger.commit()
    ledger.close()
    root = tmp_path / 'snapshot'
    turn_parity.copy(db, root, 'seat-five')
    index = json.loads((root / 'index.json').read_text())
    assert [(item.get('absent'), item.get('unavailable')) for item in index] == [
        (f'{session(8)}.jsonl', None), (None, 'reader unproved')]
    assert not (root / 'records').exists(), 'nothing copied for either'
    turn_parity.read(root, tmp_path / 'a.json')
    assert turn_parity.compare(tmp_path / 'a.json', tmp_path / 'a.json') == 3
    out = capsys.readouterr().out
    assert 'absent 1, unavailable 1' in out and f'  ABSENT record 0 seat seat-five: file {session(8)}.jsonl' in out
    assert 'UNAVAILABLE record 1 seat seat-five: old reader unproved, new reader unproved' in out
