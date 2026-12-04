"""Ordinary process observation for retired hand transcripts."""

from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import hand_transcripts, ledger, record_owner, trusted_files
from quarterdeck.harness import get, reader_stamp
from quarterdeck.provenance import owning_launch_evidence


@pytest.fixture
def retirement_walk(tmp_path):
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    old = now - timedelta(days=9)
    runtime = tmp_path / 'runtime'
    home = runtime / 'seats' / 'hand' / 'home'
    sessions = home / 'sessions'
    sessions.mkdir(parents=True)
    record = sessions / 'old.jsonl'
    current = sessions / 'current.jsonl'
    for path, at in ((record, old), (current, now)):
        path.write_text(json.dumps({'type': 'session', 'id': path.stem, 'timestamp': at.isoformat()}) + '\n')
        os.utime(path, (at.timestamp(), at.timestamp()))
    trusted = trusted_files.folder(runtime, 'hand')
    event = {'record': str(record), 'at': old.isoformat(), 'pool': 'local', 'harness': 'pi'}
    record_owner.register(trusted, record, 'pi')
    (trusted / trusted_files.LAUNCHES).write_text(json.dumps(event) + '\n')
    launched = SimpleNamespace(at=now.isoformat(), harness='pi')
    seat = SimpleNamespace(name='hand', home=home, trusted=trusted, harness=get('pi'),
                           session=SimpleNamespace(human=False), spec=SimpleNamespace(role='hand', harness='pi'),
                           record=lambda: current, launched=lambda: launched)
    owned = record_owner.Owned(record, 'pi', seat.harness)
    with ledger.Ledger(runtime / 'ledger.sqlite') as book:
        checkpoint = book.accounting_evidence(seat.name, ledger.record_stamp(owned), owned.reason,
            owning_launch_evidence([event], str(record)), reader_stamp.readers()['pi'])
        book.mark_accounted(record, checkpoint)
        book.db.commit()
        service = SimpleNamespace(ledger=book, runtime=runtime, resolved_seats=lambda: [seat], log=lambda *_a, **_kw: None)
        yield service, record, old.timestamp(), now.timestamp()


@pytest.mark.parametrize(('observation', 'guard'), [
    ('reaped', None),
    ('live', 'a process may hold its files'),
    ('unknown', 'a process may hold its files'),
    ('changed before walk', 'not accounted at its checkpoint'),
    ('changed during walk', 'changed since it was accounted'),
])
def test_retirement_reports_the_first_guard_for_each_pass(tmp_path, monkeypatch, retirement_walk, observation, guard):
    service, record, old, now = retirement_walk
    proc = tmp_path / 'proc'
    process = proc / '123'
    task = process / 'task' / process.name
    task.mkdir(parents=True)
    (task / 'stat').write_text('123 (pi) S\n')
    monkeypatch.setattr(hand_transcripts, 'Path', lambda name: proc)

    iterdir, read_text = Path.iterdir, Path.read_text

    def change_record():
        with record.open('a') as stream:
            stream.write('\n')
        os.utime(record, (old, old))

    def inspect_directory(path):
        if path == process / 'fd':
            raise PermissionError(errno.EACCES, 'descriptor list unavailable')
        return iterdir(path)

    def read_name(path, *args, **kwargs):
        if path != process / 'comm':
            return read_text(path, *args, **kwargs)
        if observation == 'reaped':
            raise ProcessLookupError(errno.ESRCH, 'process vanished')
        if observation == 'unknown':
            raise PermissionError(errno.EACCES, 'program name unavailable')
        if observation == 'changed during walk':
            change_record()
        return 'pi\n' if observation == 'live' else 'unrelated\n'

    if observation == 'changed before walk':
        change_record()
    monkeypatch.setattr(Path, 'iterdir', inspect_directory)
    monkeypatch.setattr(Path, 'read_text', read_name)
    declined = []
    moved = hand_transcripts.run(service, now=now, declined=declined)
    guards = [reason for _, path, reason in declined if path == str(record)]
    assert guards == ([guard] if guard else [])
    assert moved == (0 if guard else 1)
