"""A launch names its earlier records by a fixed-size reference to the beginning of the seat's record-reader journal.

Fabricated records and journals only, in throwaway folders: no live record, credential or service. The reference is
written only where the journal's whole bytes name exactly the launch's earlier records; every reader takes the
records from launch_records.members, the old inline list as it stands; a replaced, cut or rewritten journal, a
differing count, a malformed reference or one beside an inline list is refused whole.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from quarterdeck import launch_records, record_owner, seat as seatmod, seat_migration, trusted_files
from quarterdeck.harness import pi, reader_stamp
from quarterdeck.seat import LaunchUnreadable, Launched, Seat, parse_launch
from .test_seat_migration import evidence, old_folder, old_window, ship  # noqa: F401  (the fixture)

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'launch-shapes'
BASE = '8b9204ee1bfcb5ac4a243f0434873a698113e915'  # the parent this stored-format change is built on
AT = '2030-01-01T00:00:00+00:00'


def journal(trusted: Path, *rows: tuple[str, str | None]) -> Path:
    trusted.mkdir(parents=True, exist_ok=True)
    path = trusted / trusted_files.READERS
    with path.open('a') as stream:
        for record, name in rows:
            stream.write(json.dumps({'record': record, 'harness': name}) + '\n')
    return path


def holder(trusted: Path) -> SimpleNamespace:
    return SimpleNamespace(folder=trusted, trusted=trusted)


def launch(prior, **fields) -> Launched:
    return Launched('%1', 10, AT, 'synthetic', None, ['fake'], None, 'fake', sorted(map(str, prior)), **fields)


@pytest.fixture(autouse=True)
def fresh_cache():
    seatmod._LAUNCHES.clear()
    yield
    seatmod._LAUNCHES.clear()


# -- the writer ------------------------------------------------------------------------------------------------------


def test_the_reference_is_written_only_where_the_journal_names_exactly_the_earlier_records(tmp_path):
    home = tmp_path / 'home'
    a, b, gone = home / 'a.jsonl', home / 'b.jsonl', home / 'gone.jsonl'
    path = journal(tmp_path / 'trusted', (str(a), 'pi'), (str(b), None), (str(a), None), (str(gone), 'pi'))
    raw = path.read_bytes()
    made = launch_records.reference(raw, {a, b, gone})
    assert made == {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'count': 3}
    assert launch_records.valid_reference(made)
    # Another record, one missing, an empty prior, a cut row, a row with no record: the inline list stays.
    assert launch_records.reference(raw, {a, b}) is None
    assert launch_records.reference(raw, {a, b, gone, home / 'other.jsonl'}) is None
    assert launch_records.reference(raw, set()) is None
    assert launch_records.reference(raw[:-1], {a, b, gone}) is None
    assert launch_records.reference(raw + b'{"harness": "pi"}\n', {a, b, gone}) is None
    assert launch_records.reference(None, {a}) is None
    assert launch_records.reference(b'', {a}) is None


def test_the_writer_stays_off_until_its_own_change_turns_it_on(tmp_path):
    """Compatibility first: with the writer off, a launch whose reference would be proved keeps its inline list."""
    assert seatmod.WRITE_RECORDS_REFERENCE is False
    trusted = tmp_path / 'trusted'
    record = tmp_path / 'home' / 'a.jsonl'
    record_owner.register(trusted, record, None)
    assert launch_records.reference(launch_records.journal(trusted), {record}) is not None
    assert seatmod._records_reference(trusted, {record}) is None


def test_the_writer_proves_the_reference_under_the_journals_own_lock(tmp_path, monkeypatch):
    from quarterdeck import ship_locks
    monkeypatch.setattr(seatmod, 'WRITE_RECORDS_REFERENCE', True)
    trusted = tmp_path / 'runtime' / 'trusted' / 'seat'
    home = tmp_path / 'runtime' / 'seats' / 'seat' / 'home'
    record = home / 'a.jsonl'
    record_owner.register(trusted, record, None)
    held = []
    real = ship_locks.held

    def watched(lock, what, **options):
        held.append(Path(lock).name)
        return real(lock, what, **options)
    monkeypatch.setattr(ship_locks, 'held', watched)
    made = seatmod._records_reference(trusted, {record})
    assert held == [ship_locks.for_seat_file(trusted, trusted_files.READERS).name]
    assert launch_records.resolve(trusted, made) == [str(record)]

    def busy(lock, what, **options):
        raise ship_locks.Busy(f'{lock}: busy')
    monkeypatch.setattr(ship_locks, 'held', busy)
    assert seatmod._records_reference(trusted, {record}) is None, 'a busy lock keeps the inline list'


# -- round trips -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('name', ['claude', 'opencode', 'pi'])
def test_the_old_inline_fixtures_still_read_whole(tmp_path, name):
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    text = (FIXTURES / f'{name}-launch.json').read_text()
    data = json.loads(text)
    assert launch_records.FIELD not in data
    # Its text-stripped recovery evidence is not the subject here, and the reader refuses it for its own reason.
    (trusted / trusted_files.LAUNCH).write_text(json.dumps({k: v for k, v in data.items() if k != 'recovery'}))
    read = Seat.launched(holder(trusted))
    assert read.records_before == data['records_before'] and read.records_prefix is None
    assert launch_records.members(trusted, data) == data['records_before']
    assert parse_launch(text, name) == data


def test_a_new_launch_round_trips_and_a_rewrite_keeps_its_reference(tmp_path):
    trusted = tmp_path / 'trusted'
    home = tmp_path / 'home'
    prior = {home / 'a.jsonl', home / 'b.jsonl', home / 'gone.jsonl'}
    journal(trusted, *[(str(path), None) for path in sorted(prior)])
    made = launch_records.reference((trusted / trusted_files.READERS).read_bytes(), prior)
    path = trusted / trusted_files.LAUNCH
    launch(prior, records_prefix=made).write(path)
    saved = json.loads(path.read_text())
    assert saved[launch_records.FIELD] == made and launch_records.INLINE not in saved
    read = Seat.launched(holder(trusted))
    assert read.records_before == sorted(map(str, prior)) and read.records_prefix == made
    # A rewrite of the launch (a question it answered) carries the same reference, and reads the same.
    replace(read, answered=[{'question': 'synthetic'}]).write(path)
    seatmod._LAUNCHES.clear()
    again = Seat.launched(holder(trusted))
    assert json.loads(path.read_text())[launch_records.FIELD] == made
    assert again.records_before == read.records_before and again.answered == [{'question': 'synthetic'}]
    # The inline form round trips as before, with no reference field written.
    launch(prior).write(path)
    seatmod._LAUNCHES.clear()
    assert launch_records.FIELD not in json.loads(path.read_text())
    assert Seat.launched(holder(trusted)).records_before == sorted(map(str, prior))


def test_a_later_append_and_a_path_that_comes_back_leave_the_membership_as_it_was(tmp_path):
    trusted = tmp_path / 'trusted'
    home = tmp_path / 'home'
    earlier, gone, later = home / 'a.jsonl', home / 'gone.jsonl', home / 'new.jsonl'
    journal(trusted, (str(earlier), 'pi'), (str(gone), None))
    made = launch_records.reference((trusted / trusted_files.READERS).read_bytes(), {earlier, gone})
    launch({earlier, gone}, records_prefix=made).write(trusted / trusted_files.LAUNCH)
    assert not gone.exists(), 'an owned record whose file is gone stays a member'
    assert Seat.launched(holder(trusted)).records_before == sorted([str(earlier), str(gone)])
    # The launch's own record is registered after it, and an earlier one is named again: neither changes the
    # beginning the launch names, and the path whose file comes back stays a member.
    journal(trusted, (str(later), 'pi'), (str(gone), 'pi'))
    gone.parent.mkdir(parents=True, exist_ok=True)
    gone.write_text('{}\n')
    read = Seat.launched(holder(trusted))
    assert read.records_before == sorted([str(earlier), str(gone)]) and str(later) not in read.records_before


# -- refused whole ---------------------------------------------------------------------------------------------------


def _referenced(tmp_path):
    trusted = tmp_path / 'trusted'
    home = tmp_path / 'home'
    prior = {home / 'a.jsonl', home / 'b.jsonl'}
    journal(trusted, *[(str(path), None) for path in sorted(prior)])
    made = launch_records.reference((trusted / trusted_files.READERS).read_bytes(), prior)
    launch(prior, records_prefix=made).write(trusted / trusted_files.LAUNCH)
    assert Seat.launched(holder(trusted)).records_before == sorted(map(str, prior))
    return trusted, made


@pytest.mark.parametrize('damage', ['truncated', 'replaced', 'rewritten', 'removed', 'linked', 'recounted'])
def test_a_journal_that_no_longer_holds_the_reference_holds_the_seat(tmp_path, damage):
    trusted, made = _referenced(tmp_path)
    registry = trusted / trusted_files.READERS
    raw = registry.read_bytes()
    if damage == 'truncated':
        registry.write_bytes(raw[:len(raw) // 2])
    elif damage == 'replaced':  # the same length, another record
        registry.write_bytes(raw.replace(b'a.jsonl', b'z.jsonl'))
    elif damage == 'rewritten':  # the rows a filter would keep, in another order
        lines = raw.splitlines(keepends=True)
        registry.write_bytes(b''.join(reversed(lines)))
    elif damage == 'removed':
        registry.unlink()
    elif damage == 'linked':
        (trusted / 'elsewhere').write_bytes(raw)
        registry.unlink()
        registry.symlink_to(trusted / 'elsewhere')
    else:  # a reference whose count differs from the beginning it names
        path = trusted / trusted_files.LAUNCH
        data = json.loads(path.read_text())
        data[launch_records.FIELD] = {**made, 'count': made['count'] + 1}
        path.write_text(json.dumps(data))
    with pytest.raises(LaunchUnreadable, match='its earlier records: .*this seat is held, no other'):
        Seat.launched(holder(trusted))
    with pytest.raises(launch_records.Unproved):
        launch_records.members(trusted, json.loads((trusted / trusted_files.LAUNCH).read_text()))


def test_a_replaced_journal_is_never_answered_from_the_kept_launch(tmp_path, monkeypatch):
    from quarterdeck import trusted_cache
    monkeypatch.setattr(trusted_cache, '_now', lambda: 1 << 62)  # every file old enough to keep
    trusted, _ = _referenced(tmp_path)
    assert Seat.launched(holder(trusted)) is not None
    assert str(trusted / trusted_files.LAUNCH) in seatmod._LAUNCHES._entries, 'the launch is kept'
    registry = trusted / trusted_files.READERS
    registry.write_bytes(registry.read_bytes()[:-3] + b'\n\n\n')
    with pytest.raises(LaunchUnreadable, match='its earlier records'):
        Seat.launched(holder(trusted))


def _at_read(monkeypatch, act, *, read: int = 1, when: str = 'during'):
    """Run ``act`` once at the ``read``-th read of the journal's beginning (one pread for a small journal): before
    its bytes are taken (``during``) or as the read returns them, before anything after it is observed (``end``)."""
    real, calls, done = os.pread, [], []

    def pread(descriptor, size, offset):
        calls.append(offset)
        hit = len(calls) == read and not done
        if hit and when == 'during':
            done.append(True)
            act()
        part = real(descriptor, size, offset)
        if hit and when == 'end':
            done.append(True)
            act()
        return part
    monkeypatch.setattr(os, 'pread', pread)
    return done, calls


def _rewrite_in_place(registry: Path) -> None:
    """The same file, the same size, another record in its beginning."""
    raw = registry.read_bytes()
    changed = raw.replace(b'a.jsonl', b'z.jsonl')
    assert len(changed) == len(raw) and changed != raw
    with registry.open('r+b') as stream:
        stream.write(changed)
    assert registry.read_bytes() == changed


def _change(trusted: Path, registry: Path, change: str, size: int):
    def act():
        if change == 'same-size rewrite':
            _rewrite_in_place(registry)
        elif change == 'cut':
            os.truncate(registry, size - 1)
        elif change == 'append':
            journal(trusted, (str(trusted.parent / 'home' / 'new.jsonl'), 'pi'))
        else:  # a writer that put a whole new journal in the name's place
            raw = registry.read_bytes()
            other = raw if change == 'same bytes, another file' else raw.replace(b'a.jsonl', b'z.jsonl')
            (trusted / 'swap').write_bytes(other)
            os.replace(trusted / 'swap', registry)
    return act


EARLIER = ['a.jsonl', 'b.jsonl']


@pytest.mark.parametrize('when', ['during', 'end'])
@pytest.mark.parametrize('change', ['same-size rewrite', 'same bytes, another file', 'another file', 'cut'])
def test_a_journal_changed_while_its_beginning_is_read_holds_the_seat_at_once(tmp_path, monkeypatch, change, when):
    trusted, made = _referenced(tmp_path)
    seatmod._LAUNCHES.clear()
    registry = trusted / trusted_files.READERS
    inode, size = registry.stat().st_ino, registry.stat().st_size
    done, _ = _at_read(monkeypatch, _change(trusted, registry, change, size), when=when)
    with pytest.raises(LaunchUnreadable, match='its earlier records: .*this seat is held, no other'):
        Seat.launched(holder(trusted))
    assert done
    if change == 'same-size rewrite':
        assert (registry.stat().st_ino, registry.stat().st_size) == (inode, size), 'the same file, the same size'


@pytest.mark.parametrize('when', ['during', 'end'])
def test_an_append_while_the_beginning_is_read_is_accepted_from_one_re_observation(tmp_path, monkeypatch, when):
    trusted, made = _referenced(tmp_path)
    seatmod._LAUNCHES.clear()
    registry = trusted / trusted_files.READERS
    done, calls = _at_read(monkeypatch, _change(trusted, registry, 'append', registry.stat().st_size), when=when)
    read = Seat.launched(holder(trusted))
    assert done and len(calls) == 2, 'the beginning read again inside the re-observation'
    assert read.records_before == sorted(str(tmp_path / 'home' / name) for name in EARLIER)


@pytest.mark.parametrize('change', ['append', 'same-size rewrite', 'same bytes, another file', 'cut'])
def test_a_re_observation_that_is_not_stable_holds_the_seat(tmp_path, monkeypatch, change):
    """The first read grows by an append; at the end of the re-observation's read, anything at all holds."""
    trusted, made = _referenced(tmp_path)
    seatmod._LAUNCHES.clear()
    registry = trusted / trusted_files.READERS
    size = registry.stat().st_size
    first = _change(trusted, registry, 'append', size)
    second = _change(trusted, registry, change, size)
    real, calls = os.pread, []

    def pread(descriptor, length, offset):
        calls.append(offset)
        part = real(descriptor, length, offset)
        (first if len(calls) == 1 else second if len(calls) == 2 else (lambda: None))()
        return part
    monkeypatch.setattr(os, 'pread', pread)
    with pytest.raises(LaunchUnreadable, match='its earlier records'):
        Seat.launched(holder(trusted))
    assert len(calls) == 2, 'one re-observation, never a third reading'


def test_a_quiet_journal_is_read_once(tmp_path, monkeypatch):
    trusted, made = _referenced(tmp_path)
    seatmod._LAUNCHES.clear()
    _, calls = _at_read(monkeypatch, lambda: None)
    assert Seat.launched(holder(trusted)).records_before == sorted(str(tmp_path / 'home' / n) for n in EARLIER)
    assert calls == [0]


@pytest.mark.parametrize('change', ['same-size rewrite', 'same bytes, another file'])
def test_pi_claims_no_ending_from_a_journal_changed_at_the_end_of_its_read(tmp_path, monkeypatch, change):
    home, trusted = _pi_seat(tmp_path)
    earlier = home / 'sessions' / 'a.jsonl'
    record_owner.register(trusted, earlier, 'pi')
    registry = trusted / trusted_files.READERS
    launch({earlier}, records_prefix=launch_records.reference(registry.read_bytes(), {earlier})).write(
        trusted / trusted_files.LAUNCH)
    assert pi.launch_ended(earlier) is True
    done, _ = _at_read(monkeypatch, _change(trusted, registry, change, registry.stat().st_size), when='end')
    assert pi.launch_ended(earlier) is False and done


def _during_read(monkeypatch, act):
    """Run ``act`` once, on the writer's first read of the whole journal."""
    real, done = os.read, []

    def read(descriptor, size):
        if not done:
            done.append(True)
            act()
        return real(descriptor, size)
    monkeypatch.setattr(os, 'read', read)
    return done


def test_the_writer_takes_no_reference_from_a_journal_replaced_while_it_is_read(tmp_path, monkeypatch):
    trusted = tmp_path / 'trusted'
    record = tmp_path / 'home' / 'a.jsonl'
    registry = journal(trusted, (str(record), None))
    raw = registry.read_bytes()

    def act():
        (trusted / 'swap').write_bytes(raw)
        os.replace(trusted / 'swap', registry)
    done = _during_read(monkeypatch, act)
    assert launch_records.journal(trusted) is None and done
    assert launch_records.reference(launch_records.journal(trusted), {record}) is not None


def test_each_nonblank_line_is_exactly_one_row_as_the_registry_reads_it(tmp_path):
    """Two broken halves that join into one object, beside one line holding two: as many values as lines when the
    lines are joined, yet no line of the three is one row. The registry's own reader refuses it, and so does this."""
    lines = [b'{"record": "/h/a.jsonl"', b'"harness": null}', b'{"record": "/h/b.jsonl"}, {"record": "/h/c.jsonl"}']
    raw = b'\n'.join(lines) + b'\n'
    joined = json.loads('[' + ','.join(line.decode() for line in lines) + ']')
    assert len(joined) == len(lines), 'the counterexample: joining keeps the count'
    registry = journal(tmp_path / 'trusted')
    registry.write_bytes(raw)
    with pytest.raises(record_owner.RecordError):
        record_owner.events(registry)
    with pytest.raises(launch_records.Unproved, match='unreadable'):
        launch_records._paths(raw)
    assert launch_records.reference(raw, {'/h/a.jsonl', '/h/b.jsonl', '/h/c.jsonl'}) is None


def test_the_journal_rows_agree_with_the_registry_read(tmp_path):
    """Whatever the registry reads as rows, this reads as the same rows, first appearance first."""
    trusted = tmp_path / 'trusted'
    for record, name in [('/h/a.jsonl', 'pi'), ('/h/b.jsonl', None), ('/h/a.jsonl', None), ('/h/c.jsonl', 'codex')]:
        record_owner.register(trusted, Path(record), name)
    registry = trusted / trusted_files.READERS
    registry.write_bytes(registry.read_bytes() + b'\n   \n')  # blank lines count for neither
    seen = list(dict.fromkeys(row['record'] for row in record_owner.events(registry)))
    assert launch_records._paths(registry.read_bytes()) == seen == ['/h/a.jsonl', '/h/b.jsonl', '/h/c.jsonl']


@pytest.mark.parametrize('reference', [
    {'bytes': 0, 'sha256': '0' * 64, 'count': 0},
    {'bytes': 10, 'sha256': '0' * 64},
    {'bytes': 10, 'sha256': '0' * 64, 'count': 1, 'extra': 1},
    {'bytes': 10, 'sha256': 'A' * 64, 'count': 1},
    {'bytes': True, 'sha256': '0' * 64, 'count': 1},
    {'bytes': launch_records.PREFIX_BOUND + 1, 'sha256': '0' * 64, 'count': 1},
    {'bytes': 10, 'sha256': '0' * 64, 'count': 11},
])
def test_a_malformed_reference_is_refused_whole(tmp_path, reference):
    data = dict(pane='%1', pid=10, at=AT, pool='synthetic', resume=None, argv=['fake'], version=None,
                harness='fake', records_prefix=reference)
    with pytest.raises(LaunchUnreadable, match='earlier records named ambiguously or malformed'):
        parse_launch(json.dumps(data), 'seat')


def test_a_reference_beside_an_inline_list_is_ambiguous(tmp_path):
    trusted, made = _referenced(tmp_path)
    path = trusted / trusted_files.LAUNCH
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, launch_records.INLINE: []}))
    with pytest.raises(LaunchUnreadable, match='ambiguously'):
        Seat.launched(holder(trusted))
    with pytest.raises(launch_records.Unproved, match='twice'):
        launch_records.members(trusted, {**data, launch_records.INLINE: []})


# -- pi's ending of a launch -----------------------------------------------------------------------------------------


def _pi_seat(tmp_path):
    runtime = tmp_path / 'runtime'
    home = runtime / 'seats' / 'bert' / 'home'
    (home / 'sessions').mkdir(parents=True)
    trusted = trusted_files.make(runtime, 'bert')
    return home, trusted


@pytest.mark.parametrize('form', ['inline', 'reference'])
def test_pi_ends_an_earlier_launch_from_either_form_and_never_from_a_broken_journal(tmp_path, form):
    home, trusted = _pi_seat(tmp_path)
    earlier, current = home / 'sessions' / 'earlier.jsonl', home / 'sessions' / 'current.jsonl'
    record_owner.register(trusted, earlier, 'pi')
    made = launch_records.reference((trusted / trusted_files.READERS).read_bytes(), {earlier})
    assert made is not None
    launch({earlier}, records_prefix=made if form == 'reference' else None).write(trusted / trusted_files.LAUNCH)
    record_owner.register(trusted, current, 'pi')  # the launch's own record, registered after it
    assert pi.launch_ended(earlier) is True
    assert pi.launch_ended(current) is False
    (trusted / trusted_files.READERS).write_text('')
    assert pi.launch_ended(earlier) is (form == 'inline'), 'a broken reference claims no ending'


# -- the move of a seat's old files ----------------------------------------------------------------------------------


def test_the_move_never_takes_an_old_launch_that_names_a_reference(ship, tmux):  # noqa: F811
    pane = old_window(ship, tmux, 'worker-1')
    folder = old_folder(ship, 'worker-1')
    record = folder / 'home' / 'a.jsonl'
    (folder / trusted_files.READERS).write_text(json.dumps({'record': str(record), 'harness': 'fake'}) + '\n')
    raw = (folder / trusted_files.READERS).read_bytes()
    data = dict(pane=pane.id, pid=pane.pid, at=datetime.now(timezone.utc).isoformat(), pool='fake', resume=None,
                argv=['fake'], version=None, harness='fake',
                records_prefix=launch_records.reference(raw, {record}))
    (folder / 'launch.json').write_text(json.dumps(data))

    outcome = seat_migration.migrate(ship, ship.seat('worker-1'), tmux)

    assert outcome['launch.json'].startswith('held: its old launch record names its earlier records by a journal')
    assert outcome[trusted_files.READERS].startswith('taken')
    seat = Seat(ship, ship.seat('worker-1'), tmux)
    assert not (seat.trusted / trusted_files.LAUNCH).exists(), 'no reference is carried into the trusted folder'
    with pytest.raises(LaunchUnreadable, match='this seat is held, no other'):
        seat.launched()
    seat.down()
    assert tmux.pane(pane.id) is None


# -- the stored format, against the reader it is built on ------------------------------------------------------------


def _base_reader(monkeypatch):
    """Execute only the parent's own launch parser and its field table, not its framework or any runtime."""
    source = subprocess.check_output(['git', 'show', f'{BASE}:src/quarterdeck/seat.py'], text=True,
                                     cwd=Path(__file__).resolve().parents[2])
    tree = ast.parse(source)
    wanted = {'LaunchUnreadable', 'parse_launch'}
    nodes = [n for n in tree.body if (isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in wanted)
             or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') in ('_LAUNCH_FIELDS', '_LAUNCH_REQUIRED')
                                                   for t in n.targets))]
    assert len(nodes) == 4
    module = ModuleType('synthetic_base_launch_reader')
    monkeypatch.setitem(sys.modules, module.__name__, module)
    module.__dict__.update(json=json, datetime=datetime, ShipError=type('ShipError', (Exception,), {}))
    exec('from __future__ import annotations\n' + '\n'.join(ast.unparse(n) for n in nodes), module.__dict__)
    return module


def test_the_reader_this_change_is_built_on_refuses_the_reference_and_both_read_the_old_form(tmp_path, monkeypatch):
    base = _base_reader(monkeypatch)
    trusted, made = _referenced(tmp_path)
    text = (trusted / trusted_files.LAUNCH).read_text()
    # An older qd holds the seat for the unknown field; it never reads the launch as one with no earlier records.
    with pytest.raises(base.LaunchUnreadable, match="unknown field 'records_prefix'"):
        base.parse_launch(text, 'seat')
    for name in ('claude', 'opencode', 'pi'):
        old = (FIXTURES / f'{name}-launch.json').read_text()
        assert base.parse_launch(old, name) == parse_launch(old, name)


def test_a_copy_recovers_the_exact_membership_and_the_old_form_the_base_reader_accepts(tmp_path, monkeypatch):
    """Evidence for a recovery path, on a copy only: the trusted folder's launch and journal alone prove the exact
    list, and the inline form written from it is the one the base writer would have saved, which base reads whole.
    The original is never rewritten; nothing an older reader does to it changes its launch or its journal's beginning."""
    import shutil
    base = _base_reader(monkeypatch)
    trusted, made = _referenced(tmp_path)
    original = {name: (trusted / name).read_bytes() for name in (trusted_files.LAUNCH, trusted_files.READERS)}
    with pytest.raises(base.LaunchUnreadable):
        base.parse_launch(original[trusted_files.LAUNCH].decode(), 'seat')
    journal(trusted, (str(tmp_path / 'home' / 'later.jsonl'), 'pi'))  # an older service still appends
    copy = tmp_path / 'copy'
    shutil.copytree(trusted, copy)
    expected = sorted([str(tmp_path / 'home' / 'a.jsonl'), str(tmp_path / 'home' / 'b.jsonl')])
    assert launch_records.members(copy, json.loads((copy / trusted_files.LAUNCH).read_text())) == expected
    recovered = Seat.launched(holder(copy))
    replace(recovered, records_prefix=None).write(copy / trusted_files.LAUNCH)
    old = base.parse_launch((copy / trusted_files.LAUNCH).read_text(), 'seat')
    assert old['records_before'] == expected and 'records_prefix' not in old
    assert (trusted / trusted_files.LAUNCH).read_bytes() == original[trusted_files.LAUNCH]
    assert (trusted / trusted_files.READERS).read_bytes().startswith(original[trusted_files.READERS])
    seatmod._LAUNCHES.clear()
    assert Seat.launched(holder(trusted)).records_before == expected, 'the original still reads forward'


# -- the reader stamps -----------------------------------------------------------------------------------------------


def test_the_shared_reader_is_stamped_with_pi_and_the_synthetic_adapter_alone():
    owners = {name for name, modules in reader_stamp.MODULES.items() if 'launch_records.py' in modules}
    assert owners == {'pi', 'fake'}
    assert 'launch_records.py' not in reader_stamp.COMMON and 'launch_records.py' not in reader_stamp.ATTRIBUTION
