"""Ordinary drop filing holds, using synthetic publication and I/O outcomes."""

import json
from types import SimpleNamespace

import pytest

import quarterdeck
from quarterdeck import cli, post, ship as shipmod
from quarterdeck.ship import ShipError


REFUSAL = 'the reserved handoff stays open for the successor; cancel readiness first'
READINESS_STATUS = (
    "it would close the handoff reserved for the seat's fresh start; "
    "filed by itself after that start, or after qd fresh-ready worker-1 --cancel"
)


def queue(store, sender='worker', body='synthetic message'):
    message = store.prepare('order', sender, 'captain', body)
    return message, post.write_drop(store.dir.parent.parent, message)


@pytest.mark.parametrize(('failure', 'reason'), [
    (OSError('/synthetic/private/file'), 'drop filing failed: I/O error'),
    (ShipError('synthetic private message text'), 'drop filing failed'),
    (ShipError(REFUSAL), 'drop filing failed'),  # this call is outside admission
    (ValueError('synthetic private message text'), 'drop filing failed'),
    (TypeError('synthetic private message text'), 'drop filing failed'),
])
def test_publication_fault_uses_a_fixed_reason(drydock, monkeypatch, capsys, failure, reason):
    runtime = shipmod.load(drydock).runtime
    store = post.Store(runtime)
    _, path = queue(store)
    original = path.read_bytes()

    def fail(*args):
        raise failure

    monkeypatch.setattr(store, 'publish_text', fail)
    assert post.file_drops(store) == [('drop/worker', reason)]
    assert path.read_bytes() == original
    assert not (store.dir / path.name).exists()
    hold, = (runtime / 'post' / 'drop-holds').glob('*.json')
    assert json.loads(hold.read_text())['reason'] == reason
    assert str(failure) not in hold.read_text()
    assert cli.main(['--ship', str(drydock), 'status']) == 0
    output = capsys.readouterr().out
    assert f'post drop held: drop/worker: {reason}' in output
    assert str(failure) not in output
    assert 'qd fresh-ready' not in output


@pytest.mark.parametrize(('refusal', 'reason', 'status'), [
    (REFUSAL, REFUSAL, READINESS_STATUS),
    ('synthetic publication refused with private detail', 'drop filing failed', 'drop filing failed'),
])
def test_admission_refusal_reaches_status_and_the_original_retries(drydock, monkeypatch, capsys, refusal, reason, status):
    runtime = shipmod.load(drydock).runtime
    store = post.Store(runtime)
    message, path = queue(store, sender='worker-1')
    same_folder, other = queue(store, sender='worker-1', body='another message from the same sender')
    next_folder, later = queue(store, sender='worker-later')
    raw = path.read_bytes()
    refused = True
    reads = []
    writes = []
    read_text = post.post_dir.read_text
    write_text = store._write_text

    def admission(runtime, candidate):
        if refused and candidate.id == message.id:
            raise ShipError(refusal)

    def observed_read(candidate, **kwargs):
        if candidate == path:
            reads.append(candidate)
        return read_text(candidate, **kwargs)

    def observed_write(candidate, text):
        writes.append(candidate.id)
        return write_text(candidate, text)

    stand_in = SimpleNamespace(protect_closure=lambda *args: None, admitting=admission)
    monkeypatch.setattr(post.post_dir, 'read_text', observed_read)
    monkeypatch.setattr(store, '_write_text', observed_write)

    def file_drops():
        with monkeypatch.context() as filing:
            filing.setattr(quarterdeck, 'compaction', stand_in, raising=False)
            return post.file_drops(store)

    with monkeypatch.context() as filing:
        filing.setattr(quarterdeck, 'compaction', stand_in, raising=False)
        with pytest.raises(ShipError) as error:
            store.write(message)
    assert str(error.value) == refusal

    assert file_drops() == [('drop/worker-1', reason)]
    assert path.read_bytes() == raw
    assert not other.exists() and not later.exists()
    assert set(writes) == {same_folder.id, next_folder.id}
    hold, = (runtime / 'post' / 'drop-holds').glob('*.json')
    assert json.loads(hold.read_text())['reason'] == reason
    assert cli.main(['--ship', str(drydock), 'status']) == 0
    output = capsys.readouterr().out
    assert f'post drop held: drop/worker-1: {status}' in [line.lstrip() for line in output.splitlines()]
    assert refusal not in output
    if refusal != reason:
        assert refusal not in hold.read_text()
        assert 'qd fresh-ready' not in output

    assert file_drops() == []  # repeat refusal keeps the hold without logging it twice
    assert hold.exists() and path.read_bytes() == raw and len(reads) == 2
    assert message.id not in writes

    refused = False
    assert file_drops() == []
    assert len(reads) == 3 and not path.exists()
    assert (store.dir / path.name).read_bytes() == raw
    assert not hold.exists()
    assert cli.main(['--ship', str(drydock), 'status']) == 0
    assert f'post drop held: drop/worker-1: {status}' not in capsys.readouterr().out
    assert file_drops() == []
    assert len(reads) == 3 and len(writes) == 3 and writes.count(message.id) == 1
    assert {item.id for item in store.all()} == {message.id, same_folder.id, next_folder.id}


@pytest.mark.parametrize(('folder', 'format_version', 'canonical_name'), [
    ('drop/worker', 1, True),  # the folder's seat is undeclared
    ('drop/worker-1/nested', 1, True),
    ('drop/worker-1@drydock', 1, True),
    ('worker-1', 1, True),
    ('drop/worker-1', True, True),
    ('drop/worker-1', 1, False),
])
def test_unproved_hold_has_no_readiness_reason(drydock, capsys, folder, format_version, canonical_name):
    runtime = shipmod.load(drydock).runtime
    holds = runtime / 'post' / 'drop-holds'
    holds.mkdir(parents=True)
    name = post._hold_name(folder, REFUSAL) if canonical_name else 'unexpected'
    (holds / f'{name}.json').write_text(json.dumps(dict(format=format_version, folder=folder, reason=REFUSAL)))

    assert cli.main(['--ship', str(drydock), 'status']) == 0
    output = capsys.readouterr().out
    assert 'post drop held: drop-holds' in output
    assert REFUSAL not in output
    assert 'qd fresh-ready' not in output
    assert 'handoff reserved' not in output


@pytest.mark.parametrize(('reading', 'reason'), [
    ('drop', 'drop unreadable'),
    ('store', 'drop filing failed: I/O error'),
])
def test_read_failure_keeps_the_drop_until_it_can_be_filed(tmp_path, monkeypatch, reading, reason):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    message, path = queue(store)
    original = path.read_bytes()
    stored = store.dir / path.name
    target = path
    if reading == 'store':
        store.publish_text(message, path.read_text())
        target = stored
    read_text = post.post_dir.read_text

    def failed_read(candidate, **kwargs):
        if candidate == target:
            raise PermissionError('/synthetic/private/file')
        return read_text(candidate, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(post.post_dir, 'read_text', failed_read)
        assert post.file_drops(store) == [('drop/worker', reason)]
        assert post.drop_alarms(runtime) == [f'post drop held: drop/worker: {reason}']
        assert path.read_bytes() == original

    assert post.file_drops(store) == []
    assert not path.exists() and stored.read_bytes() == original
    assert post.drop_alarms(runtime) == []


@pytest.mark.parametrize('invalid', [b'{', b'[]', b'null', b'\xff'])
def test_invalid_drop_stays_held_while_later_drop_files(tmp_path, invalid):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    _, malformed = queue(store, sender='first')
    malformed.write_bytes(invalid)
    message, other = queue(store, sender='later')

    assert post.file_drops(store) == [('drop/first', 'not a message')]
    assert malformed.read_bytes() == invalid
    assert not other.exists() and store.all() == [message]
    assert post.file_drops(store) == []
    assert post.drop_alarms(runtime) == ['post drop held: drop/first: not a message']
