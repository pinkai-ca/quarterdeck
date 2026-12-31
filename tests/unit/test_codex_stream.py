"""Invented Codex JSONL, with both sides of the ordinary read boundary."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
import warnings
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import harness, input_receipt, post, record_follow, record_owner, watch
from quarterdeck.harness import codex, codex_rollout, codex_usage, record_file, resume_target
from quarterdeck.harness.service_scans import background_scans
from quarterdeck.ledger import Ledger
from tests.unit.test_codex_checkpoint_metadata import checkpoint

AT = datetime(2030, 1, 1, tzinfo=timezone.utc)
MIB = record_file.MiB


def line(kind, **payload):
    return (json.dumps(dict(type=kind, timestamp=AT.isoformat(), payload=payload)) + '\n').encode()


def turn(text, key):
    return (line('event_msg', type='task_started', turn_id=key)
            + line('response_item', type='message', role='user', content=[dict(type='input_text', text=text)])
            + line('event_msg', type='token_count', info=dict(last_token_usage=dict(
                input_tokens=5, output_tokens=2, total_tokens=7)), rate_limits=dict(
                    limit_id='codex', primary=dict(window_minutes=300, used_percent=14,
                                                  resets_at=int(AT.timestamp()) + 3600), secondary=None))
            + line('event_msg', type='task_complete', turn_id=key, last_agent_message='done'))


def seed(path):
    path.write_bytes(line('session_meta', id='session') + turn('first', 'one'))


def append(path, data):
    with path.open('ab') as out:
        out.write(data)


def receipt(path, text):
    return input_receipt.confirmed('codex', path, text, AT)


@pytest.fixture
def record(tmp_path, monkeypatch):
    path = tmp_path / 'rollout-test.jsonl'
    seed(path)
    monkeypatch.setattr(record_file, 'LINES_BOUND', 64)
    return path


def test_both_readers_agree(tmp_path, monkeypatch):
    path = tmp_path / 'rollout-test.jsonl'
    seed(path)
    append(path, json.dumps(checkpoint()).encode() + b'\n')
    append(path, line('event_msg', type='task_started', turn_id='two')
           + line('response_item', type='function_call', name='exec_command', call_id='call', arguments='{}')
           + line('response_item', type='function_call_output', call_id='call',
                  output='Wall time: 0.5 seconds\nProcess running with session ID 47\nOutput:\nstarted'))
    def facts():
        return (codex.read(path), codex.inputs(path), codex.compactions(path), codex.session_id(path),
                codex.first_timestamp(path), codex_usage.read([(path, AT)], AT))

    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size)
    expected = facts()
    assert path not in codex._checkpoints
    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size - 1)
    assert facts() == expected
    assert codex.state(path).pending_tools == ('exec_command',)
    append(path, line('response_item', type='function_call', name='write_stdin', call_id='close',
                      arguments='{"session_id":47}')
           + line('response_item', type='function_call_output', call_id='close',
                  output='Wall time: 1 seconds\nProcess exited with code 0\nOutput:\n'))
    assert codex.state(path).pending_tools == ()


def test_both_readers_name_the_open_turn_s_own_start(tmp_path, monkeypatch):
    """codex.open_turn: one reading's state and the instant of the task_started that opened its open turn, the same from
    the whole walk and the large stream; None once that turn ends."""
    path = tmp_path / 'rollout-test.jsonl'
    seed(path)
    append(path, line('event_msg', type='task_started', turn_id='two')
           + line('response_item', type='message', role='user', content=[dict(type='input_text', text='second')]))
    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size)
    whole = codex.open_turn(path)
    assert path not in codex._checkpoints
    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size - 1)
    streamed = codex.open_turn(path)
    assert whole == streamed and whole[0].turn_open is True and whole[1] == AT
    append(path, line('event_msg', type='task_complete', turn_id='two', last_agent_message='done'))
    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size)
    assert codex.open_turn(path)[1] is None
    monkeypatch.setattr(record_file, 'LINES_BOUND', path.stat().st_size - 1)
    assert codex.open_turn(path)[1] is None


def test_open_turn_reads_again_and_after_appends_as_the_ordinary_reading_does(tmp_path, monkeypatch):
    """Below the stream threshold, open_turn goes through json_record's own read_snapshot: repeated and appended
    readings agree with the ordinary state each time, and its start comes from the reader that made that state."""
    path = tmp_path / 'rollout-test.jsonl'
    seed(path)
    monkeypatch.setattr(record_file, 'LINES_BOUND', 1 << 20)
    assert codex.open_turn(path) == (codex.state(path), None)
    assert codex.open_turn(path) == (codex.state(path), None)  # read again, unchanged
    append(path, line('event_msg', type='task_started', turn_id='two'))
    state, started = codex.open_turn(path)
    assert state == codex.state(path) and state.turn_open is True and started == AT  # appended
    append(path, line('response_item', type='message', role='user', content=[dict(type='input_text', text='more')]))
    assert codex.open_turn(path) == (codex.state(path), AT)  # appended again, the same turn's own start
    append(path, line('event_msg', type='task_complete', turn_id='two', last_agent_message='done'))
    assert codex.open_turn(path) == (codex.state(path), None)
    assert codex._OPENED.get() is None, 'the capture never outlives its reading'


def test_open_turn_s_pair_is_the_reading_s_own_after_the_same_reader_advances_after_unlock(tmp_path, monkeypatch):
    """The start is captured as the reader gives its state, inside the read lock: advancing that very reader the moment
    the lock is released (as a concurrent appended reading of a cached reader would) leaves the pair as it was read."""
    from quarterdeck.harness import json_record
    path = tmp_path / 'rollout-test.jsonl'
    seed(path)
    append(path, line('event_msg', type='task_started', turn_id='two'))
    monkeypatch.setattr(record_file, 'LINES_BOUND', 1 << 20)
    later = datetime(2030, 1, 1, 0, 5, tzinfo=timezone.utc)
    givers = []
    original_state = codex._Reader.state

    def giving(self):
        givers.append(self)
        return original_state(self)
    monkeypatch.setattr(codex._Reader, 'state', giving)
    real = json_record._read_lock
    depth = [0]

    class Advancing:
        """The read lock, which advances every reader that gave a state the instant its outermost hold is released."""
        def __enter__(self):
            real.acquire()
            depth[0] += 1
            return self

        def __exit__(self, *exc):
            depth[0] -= 1
            real.release()
            if depth[0] == 0:
                for reader in givers:
                    reader.take(dict(type='event_msg', timestamp=later.isoformat(),
                                     payload=dict(type='task_started', turn_id='three')))
            return False
    monkeypatch.setattr(json_record, '_read_lock', Advancing())
    state, started = codex.open_turn(path)
    assert givers and all(reader.open_started() == later for reader in givers), 'the very reader advanced after unlock'
    assert state.turn_open is True and started == AT, 'the pair is the one read under the lock'


def test_partial_row_and_late_newline(record):
    before = record.stat().st_size
    data = turn('second', 'two')
    append(record, data[:-1])
    with pytest.raises(record_file.RecordError):
        receipt(record, 'second')
    saved = codex._checkpoints[record].projection
    assert before < saved.offset < record.stat().st_size
    assert saved.digest.hexdigest() == hashlib.sha256(record.read_bytes()[:saved.offset]).hexdigest()
    append(record, b'\n')
    assert receipt(record, 'second') == 'delivered'
    assert len(codex.turns(record)) == 2


@pytest.mark.parametrize('change', ['rewrite', 'rotate', 'truncate'])
def test_replaced_prefix_drops_old_inputs(record, change):
    assert receipt(record, 'first') == 'delivered'
    original = record.stat()
    changed = record.read_bytes().replace(b'first', b'other')
    if change == 'rotate':
        record.rename(record.with_suffix('.previous'))
    if change == 'truncate':
        changed = changed[:changed.rfind(b'\n', 0, -1) + 1]
    record.write_bytes(changed)
    os.utime(record, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert receipt(record, 'first') is None
    assert receipt(record, 'other') == 'delivered'


@pytest.mark.parametrize('change', ['replace', 'append'])
def test_change_during_read_never_publishes(record, change, monkeypatch):
    original = codex._extend
    def race(*args):
        original(*args)
        if change == 'replace':
            record.rename(record.with_suffix('.previous'))
            seed(record)
        else:
            append(record, b'\n')
    monkeypatch.setattr(codex, '_extend', race)
    with pytest.raises(record_file.RecordError, match='changed'):
        receipt(record, 'first')
    if change == 'append':
        assert codex._checkpoints[record].reading is None
    else:
        assert record not in codex._checkpoints


def test_unknown_on_budget_or_ambiguity(record, monkeypatch):
    with monkeypatch.context() as limits:
        limits.setattr(codex, 'ROW_BYTES', 64)
        with pytest.raises(record_file.RecordError, match='row'):
            receipt(record, 'first')
    with monkeypatch.context() as limits:
        limits.setattr(codex, 'STATE_BYTES', 256)
        with pytest.raises(record_file.RecordError, match='state'):
            receipt(record, 'first')
    append(record, line('session_meta', id='another'))
    with pytest.raises(record_file.RecordError, match='ambiguous'):
        receipt(record, 'first')
    assert codex.compactions(record).count is None


def large_output(out, index):
    out.write(line('response_item', type='custom_tool_call', call_id=str(index), name='echo', input=''))
    out.write(line('response_item', type='custom_tool_call_output', call_id=str(index), output='')[:-4])
    out.write(b'x' * (8 * MIB))
    out.write(b'"}}\n')


def test_large_rollout_consumers_and_burst(tmp_path, request):
    path = tmp_path / 'rollout-large.jsonl'
    seed(path)
    append(path, line('event_msg', type='task_started', turn_id='work'))
    with path.open('ab') as out:
        for index in range(16):
            large_output(out, index)
    append(path, line('event_msg', type='task_complete', turn_id='work'))
    cold_bytes = path.stat().st_size
    assert cold_bytes > 128 * MIB
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    start = time.monotonic()
    assert receipt(path, 'first') == 'delivered'
    cold = time.monotonic() - start
    adapter = harness.get('codex')
    target = resume_target.Target('session', path)
    proof = codex_rollout.history(target)
    history = adapter.compactions(path)
    assert history.digest == proof['digest'] and history.count == 0
    elapsed = []
    for index in range(3):
        text = f'after {index}'
        body, last, _ = turn(text, text).rsplit(b'\n', 2)
        with path.open('ab') as out:
            out.write(body + b'\n')
            large_output(out, 16 + index)
            out.write(last + b'\n')
        start = time.monotonic()
        assert receipt(path, text) == 'delivered'
        elapsed.append(time.monotonic() - start)
    assert codex_rollout.history(target, prefix=proof['span']) == proof
    assert codex_rollout._file_history(proof)
    assert adapter.compactions(path).matches_prefix(history.extent, history.digest)
    assert resume_target.identify(adapter, path) == 'session'
    assert codex_usage.read([(path, AT)], AT).windows[0].used == .14
    owned = record_owner.Owned(path, 'codex', adapter)
    state, turns = owned.read()
    assert len(turns) == 5 and len(turns[1].tools) == 16
    seat = SimpleNamespace(harness=adapter, name='sample', launched=lambda: None)
    assert record_follow.state(seat, path) == state
    with Ledger(tmp_path / 'ledger.sqlite') as book:
        store = post.Store(tmp_path)
        assert book.ingest('sample', 'test', path, turns, store) == 5
        assert book.ingest('sample', 'test', path, turns, store) == 0
    subprocess.run([sys.executable, '-I', '-c', '''
import sys
from pathlib import Path
from datetime import datetime
sys.path.insert(0, sys.argv[1])
from quarterdeck import input_receipt
for text in ('first', 'after 2'):
    assert input_receipt.confirmed('codex', Path(sys.argv[2]), text, datetime.fromisoformat(sys.argv[3])) == 'delivered'
''', str(Path(codex.__file__).parents[2]), str(path), AT.isoformat()], check=True, timeout=90)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if any('test_codex_stream.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex stream {cold_bytes}->{path.stat().st_size} bytes, peak KiB {before}->{peak}, cold {cold:.3f}s, append {elapsed}')


def test_service_coalesces_without_waiting_and_checks_the_append(record, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []
    extend = codex._extend

    def blocked(*args):
        calls.append(args[2].offset)
        started.set()
        assert release.wait(30)
        extend(*args)

    monkeypatch.setattr(codex, '_extend', blocked)
    deferred = []
    with background_scans(lambda: deferred.append(True)) as scans:
        try:
            with pytest.raises(record_file.RecordError, match='pending'):
                receipt(record, 'first')
            assert started.wait(30)
            for _ in range(30):
                with pytest.raises(record_file.RecordError, match='pending'):
                    receipt(record, 'first')
            assert calls == [0] and len(deferred) == 31 and not scans.queue
        finally:
            release.set()
        with scans.condition:
            assert scans.condition.wait_for(lambda: scans.active is None and not scans.queue, timeout=30)
        assert receipt(record, 'first') == 'delivered'
        append(record, turn('more', 'two'))
        with pytest.raises(record_file.RecordError, match='pending'):
            receipt(record, 'more')
        with scans.condition:
            assert scans.condition.wait_for(lambda: scans.active is None and not scans.queue, timeout=30)
        assert receipt(record, 'more') == 'delivered'
        assert calls[1] == len(line('session_meta', id='session') + turn('first', 'one'))
    assert not scans.worker.is_alive()


def test_service_scan_context_closes_on_error(record):
    with pytest.raises(RuntimeError, match='pass interrupted'):
        with background_scans(lambda: None) as scans:
            with pytest.raises(record_file.RecordError, match='pending'):
                receipt(record, 'first')
            raise RuntimeError('pass interrupted')
    assert not scans.worker.is_alive()
    assert receipt(record, 'first') == 'delivered'


@pytest.mark.parametrize('name', ['launch.json', 'record', 'record-readers.jsonl', 'record-launches.jsonl'])
def test_ownership_changes_drop_the_interpreter(record, name, monkeypatch):
    root = record.parent / 'runtime'
    trusted = root / 'trusted' / 'sample'
    trusted.mkdir(parents=True)
    path = root / 'seats' / 'sample' / 'home' / 'sessions' / record.name
    path.parent.mkdir(parents=True)
    record.rename(path)
    assert receipt(path, 'first') == 'delivered'
    previous = codex._checkpoints[path].projection
    (trusted / name).write_text('different')
    assert receipt(path, 'first') == 'delivered'
    assert codex._checkpoints[path].projection is not previous
    original = codex._extend
    def change(*args):
        original(*args)
        (trusted / name).write_text('successor')
    monkeypatch.setattr(codex, '_extend', change)
    append(path, b'\n')
    with pytest.raises(record_file.RecordError, match='changed'):
        receipt(path, 'first')


def test_own_reader_change_requires_a_new_cold_read(record, monkeypatch):
    assert receipt(record, 'first') == 'delivered'
    old = codex._checkpoints[record]
    monkeypatch.setattr(codex, '_reader_identity', lambda: 'new reader')
    assert receipt(record, 'first') == 'delivered'
    assert codex._checkpoints[record].projection is not old.projection


def test_large_status_is_metadata_only_and_the_limit_is_visible(record, monkeypatch):
    owner = SimpleNamespace(runtime=record.parent)
    seat = SimpleNamespace(name='sample', session=SimpleNamespace(human=False),
                           harness=harness.get('codex'), lookup_record=lambda: record)
    assert receipt(record, 'first') == 'delivered'
    with monkeypatch.context() as metadata:
        metadata.setattr(record_file, 'open_record', lambda path: pytest.fail('opened a record for its size'))
        alarm, = watch._record_bounds(owner, [seat])
    assert 'streamed' in alarm and 'unknown' not in alarm
    append(record, line('event_msg', type='agent_message', message='x' * 4096))
    monkeypatch.setattr(codex, 'ROW_BYTES', 2048)
    with codex.background_scans(lambda: None) as scans:
        with pytest.raises(record_file.RecordError, match='pending'):
            receipt(record, 'first')
        with scans.condition:
            assert scans.condition.wait_for(lambda: scans.active is None and not scans.queue, timeout=30)
        with pytest.raises(record_file.RecordError, match='exceeds'):
            receipt(record, 'first')
        alarm, = watch._record_bounds(owner, [seat])
        assert 'reading unknown' in alarm and 'exceeds' in alarm
        with pytest.raises(record_file.RecordError, match='exceeds'):
            codex_rollout.history(resume_target.Target('session', record))


def test_stream_row_budget_and_high_water(record, request):
    header = line('response_item', type='custom_tool_call_output', call_id='one', output='')[:-4]
    def result(plus):
        with record.open('ab') as out:
            out.write(header)
            for _ in range(15):
                out.write(b'x' * MIB)
            out.write(b'x' * (MIB - len(header) - 3 + plus))
            out.write(b'"}}\n')
    append(record, line('response_item', type='custom_tool_call', name='echo', call_id='one', input=''))
    result(0)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    start = time.monotonic()
    assert receipt(record, 'first') == 'delivered'
    seconds = time.monotonic() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if any('test_codex_stream.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex 16 MiB row, peak KiB {before}->{peak}, {seconds:.3f}s')
    result(1)
    with pytest.raises(record_file.RecordError, match='exceeds'):
        receipt(record, 'first')


def test_duplicate_native_key_cannot_confirm(record):
    append(record, b'{"type":"event_msg","type":"event_msg","payload":{}}\n')
    with pytest.raises(record_file.RecordError, match='ambiguous'):
        receipt(record, 'first')


def test_many_discarded_rows_use_constant_state(record, request):
    assert receipt(record, 'first') == 'delivered'
    start = codex._checkpoints[record].projection.charge
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    row = line('event_msg', type='agent_reasoning', text='x' * 1230)
    with record.open('ab') as out:
        for _ in range(100):
            out.write((row + b'\n') * 1024)
    assert record.stat().st_size > 128 * MIB
    began = time.monotonic()
    assert receipt(record, 'first') == 'delivered'
    seconds = time.monotonic() - began
    end = codex._checkpoints[record].projection.charge
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert end < start + 4096
    if any('test_codex_stream.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex 204800 lines {record.stat().st_size} bytes, peak KiB {before}->{peak}, '
                      f'kept bytes {start}->{end}, {seconds:.3f}s')


def test_same_tick_rechecks_positive_and_negative_even_after_aging(record, monkeypatch):
    fixed = codex.json_record._stamp(record.stat())
    original = record.read_bytes()
    now = max(fixed[-2:])
    monkeypatch.setattr(codex.json_record, '_stamp', lambda info: fixed)
    monkeypatch.setattr(codex, 'time_ns', lambda: now)
    assert receipt(record, 'first') == 'delivered'
    record.write_bytes(original.replace(b'first', b'other'))
    assert receipt(record, 'first') is None
    record.write_bytes(b'!' + original[1:])
    with pytest.raises(record_file.RecordError, match='malformed'):
        receipt(record, 'first')
    record.write_bytes(original)
    now += codex.json_record._TIMESTAMP_TICK_NS + 1
    assert receipt(record, 'first') == 'delivered'
    monkeypatch.setattr(codex, '_scan', lambda *a: pytest.fail('verified older result was not reused'))
    assert receipt(record, 'first') == 'delivered'


def collect(scans, path):
    with pytest.raises(record_file.RecordError, match='pending'):
        receipt(path, 'first')
    with scans.condition:
        assert scans.condition.wait_for(lambda: scans.active is None and not scans.queue, timeout=30)


def test_service_young_positive_and_negative_are_guarded(record, monkeypatch):
    fixed = codex.json_record._stamp(record.stat())
    original = record.read_bytes()
    monkeypatch.setattr(codex.json_record, '_stamp', lambda info: fixed)
    monkeypatch.setattr(codex, 'time_ns', lambda: max(fixed[-2:]))
    with codex.background_scans(lambda: None) as scans:
        collect(scans, record)
        assert receipt(record, 'first') == 'delivered'
        record.write_bytes(original.replace(b'first', b'other'))
        collect(scans, record)
        assert receipt(record, 'first') is None
        record.write_bytes(b'!' + original[1:])
        collect(scans, record)
        with pytest.raises(record_file.RecordError, match='malformed'):
            receipt(record, 'first')
        record.write_bytes(original)
        collect(scans, record)
        assert receipt(record, 'first') == 'delivered'
    assert not scans.watches


def test_service_without_change_watch_needs_a_certifying_scan(record, monkeypatch):
    now = record.stat().st_ctime_ns
    monkeypatch.setattr(codex, 'time_ns', lambda: now)
    monkeypatch.setattr(codex._Scans, 'observe', lambda *args: None)
    with codex.background_scans(lambda: None) as scans:
        collect(scans, record)
        now += codex.json_record._TIMESTAMP_TICK_NS + 1
        collect(scans, record)
        assert receipt(record, 'first') == 'delivered'


def test_growth_during_each_cold_scan_reuses_only_verified_bytes(record, monkeypatch):
    extend = codex._extend
    offsets = []
    def race(fd, end, projection, stop):
        offsets.append(projection.offset)
        extend(fd, end, projection, stop)
        if len(offsets) <= 3:
            append(record, turn('more', str(len(offsets))))
    monkeypatch.setattr(codex, '_extend', race)
    with codex.background_scans(lambda: None) as scans:
        for _ in range(4):
            collect(scans, record)
        assert receipt(record, 'first') == 'delivered'
        assert len(codex.turns(record)) == 4
    assert offsets[0] == 0 and len(set(offsets)) == 4 and offsets == sorted(offsets)


def test_interrupted_read_and_malformed_tail_do_not_confirm(record):
    assert receipt(record, 'first') == 'delivered'
    append(record, b'\x00')
    with pytest.raises(record_file.RecordError):
        receipt(record, 'first')
    with pytest.raises(record_file.RecordError):
        resume_target.identify(harness.get('codex'), record)
    seed(record)
    stop = threading.Event()
    stop.set()
    with pytest.raises(record_file.RecordError, match='stopped'):
        codex._stream(record, worker=SimpleNamespace(stop=stop, observe=lambda *args: None))
    assert record not in codex._checkpoints


def test_stop_during_final_block_withholds_publication(record, monkeypatch):
    extend = codex._extend
    def stop_before_finish(fd, end, projection, stop):
        extend(fd, end, projection, stop)
        stop.set()
    monkeypatch.setattr(codex, '_extend', stop_before_finish)
    with codex.background_scans(lambda: None) as scans:
        collect(scans, record)
    assert record not in codex._checkpoints
    assert not scans.worker.is_alive() and not scans.watches


def test_dense_row_refusal_leaves_worker_ready_for_another_record(record):
    append(record, b'{"type":"event_msg","payload":{"type":"warning","items":[' + b'0,' * 270000 + b'0]}}\n')
    other = record.with_name('rollout-other.jsonl')
    seed(other)
    with codex.background_scans(lambda: None) as scans:
        collect(scans, record)
        with pytest.raises(record_file.RecordError, match='structure'):
            receipt(record, 'first')
        collect(scans, other)
        assert receipt(other, 'first') == 'delivered'
