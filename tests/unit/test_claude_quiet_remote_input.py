"""The person's input from Remote Control counts in their quiet time, at its own time.

On Claude Code 2.1.331 an input sent from Remote Control is written as a data-flow row that holds one
RemoteControlInput event and nothing else, with no time, and right after it the queued input with its time. The
quiet reader takes that event as the person's own input at the queued row's time, so it makes the person less
quiet, never more. A compaction snapshot that restates only inputs counted so is no new input. Every other form
(mixed with response entries, two events, another session or field, no queued row right after it, a restated input
never counted) still reads unknown. The receipt reader is unchanged. Generated records only; no row of a real
seat is copied.
"""

from datetime import timedelta

import pytest

from quarterdeck import person_quiet
from quarterdeck.harness import claude, json_record
from quarterdeck.harness.claude import ClaudeHarness
from tests.compaction_shapes import AT, Native

from .test_claude_data_flow_metadata import remote_control_startup
from .test_person_quiet import desk  # noqa: F401 (fixture)

SESSION = 'synthetic-conversation'
VERSION = '2.1.331'
EVENT = 'event_00000000-0000-4000-8000-{:012d}'
LINE = 'qd > ship: synthetic waking line.'
UNJOINED = 'unknown native data-flow metadata'
ROW_WORDS = claude.UNKNOWN_ROW + ' [data-flow-records: RemoteControlInput]'


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    json_record._snapshots.clear()
    yield
    json_record._snapshots.clear()


def at(seconds):
    return AT + timedelta(seconds=seconds)


def event(n=1):
    return dict(tool_name='RemoteControlInput', event_id=EVENT.format(n))


def flow(items, **extra):
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=items, **extra)


def enqueue(seconds, content='Synthetic phone input', **extra):
    row = dict(type='queue-operation', operation='enqueue', sessionId=SESSION, timestamp=at(seconds).isoformat(),
               content=content)
    row.update(extra)
    return row


def dequeue(seconds):
    return dict(type='queue-operation', operation='dequeue', sessionId=SESSION, timestamp=at(seconds).isoformat())


def phone(native, seconds, n=1, content='Synthetic phone input'):
    """The measured order from the plain event through the queued turn written as the person's own."""
    native.rows.extend([flow([event(n)]), enqueue(seconds, content), dequeue(seconds)])
    native.serial = max(native.serial, seconds)
    turn = native.add('user', message=dict(role='user', content=content), promptSource='queued', turnOrigin='human',
                      origin=dict(kind='human'), version=VERSION)
    native.rows.insert(-1, dict(type='file-history-snapshot', messageId=turn['uuid'], snapshot={},
                               isSnapshotUpdate=False))
    native.rows[-1]['timestamp'] = at(seconds).isoformat()
    native.finish()


def typed(native, seconds, text='Synthetic typed input'):
    native.serial = max(native.serial, seconds - 1)
    native.add('user', message=dict(role='user', content=text), version=VERSION)
    native.finish()


def record(tmp_path, *, remote_only=False):
    """A record named for its session, starting with a typed turn or only the Remote Control startup."""
    native = Native(tmp_path / f'{SESSION}.jsonl', 'claude', conversation=SESSION)
    if remote_only:
        native.rows = remote_control_startup(SESSION)
        native.rows[-1]['records'][0]['event_id'] = EVENT.format(90)
        native.previous = native.rows[-2]['uuid']  # the bridge status is the parent of the first prompt
        return native
    native.rows[0]['version'] = VERSION
    native.finish()
    return native


def read(native, excluded=()):
    native.flush()
    json_record._snapshots.clear()
    return ClaudeHarness().person_inputs(native.path, excluded)


def snapshot(*remote):
    return flow([dict(tool_name='RemoteControlLinked', event_id=EVENT.format(90)),
                 dict(tool_name='Read', tool_use_id='toolu_synthetic1'), *remote,
                 dict(tool_name='Bash', tool_use_id='toolu_synthetic2')], snapshot=True)


def test_a_remote_input_alone_sets_the_quiet_time_to_its_own_time(tmp_path):
    native = record(tmp_path, remote_only=True)
    phone(native, 60)
    assert max(read(native)) == at(60)


def test_the_event_alone_dates_the_input_whatever_its_text(tmp_path):
    native = record(tmp_path, remote_only=True)
    phone(native, 60, content=LINE)  # every row with the text is left out; the event still counts
    assert read(native, (LINE,)) == [at(60)]


def test_a_remote_input_after_typing_moves_the_quiet_time_later(tmp_path):
    native = record(tmp_path)
    typed(native, 30)
    before = read(native)
    assert max(before) == at(30)
    phone(native, 600)
    after = read(native)
    assert max(after) == at(600) and set(before) <= set(after)


def test_typing_after_a_remote_input_moves_it_later_again(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    typed(native, 900)
    assert max(read(native)) == at(900)


def test_a_snapshot_restating_a_counted_input_adds_nothing(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    before = read(native)
    native.compact()
    native.rows.append(snapshot(event(1)))
    native.flush()
    assert read(native) == before


def test_a_later_remote_input_after_a_compaction_still_counts(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    native.compact()
    native.rows.append(snapshot(event(1)))
    phone(native, 1200, n=2)
    assert max(read(native)) == at(1200)


def test_startup_phone_turn_and_compaction_snapshot_count_the_phone_time(tmp_path):
    native = record(tmp_path, remote_only=True)
    typed(native, 30)
    phone(native, 600)
    before = read(native)
    native.compact()
    native.rows[-1]['version'] = VERSION
    native.rows.append(snapshot(event(1), dict(response_id='msg_Synthetic1')))
    assert read(native) == before
    assert max(before) == at(600)


@pytest.mark.parametrize('version', ['2.1.330', None])
def test_a_plain_phone_event_requires_prior_linked_version(tmp_path, version):
    native = record(tmp_path)
    del native.rows[0]['version']
    if version is not None:
        native.rows[-1]['version'] = version
    phone(native, 60)  # the measured version on the later queued user row cannot establish provenance retroactively
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == ROW_WORDS


@pytest.mark.parametrize('version, session', [('2.1.330', SESSION), (VERSION, 'other-session')])
def test_a_restating_snapshot_requires_linked_version_and_own_session(tmp_path, version, session):
    native = record(tmp_path)
    phone(native, 60)
    native.compact()
    native.rows[-1]['version'] = version
    native.rows.append(dict(snapshot(event(1)), sessionId=session))
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == claude.UNKNOWN_ROW + ' [data-flow-records]'


def unjoined(native):
    native.rows.extend([flow([event()]), dict(type='file-history-snapshot', messageId='m', snapshot={},
                                              isSnapshotUpdate=False), enqueue(60)])


def other_session(native):
    native.rows.extend([flow([event()]), enqueue(60, sessionId='other-session')])


def queued_without_time(native):
    row = enqueue(60)
    del row['timestamp']
    native.rows.extend([flow([event()]), row])


def queued_with_more(native):
    native.rows.extend([flow([event()]), enqueue(60, deliveryId='synthetic')])


def queued_not_text(native):
    native.rows.extend([flow([event()]), enqueue(60, content=['Synthetic'])])


def dequeued_first(native):
    native.rows.extend([flow([event()]), dequeue(60), enqueue(60)])


def event_of_other_session(native):
    native.rows.extend([dict(flow([event()]), sessionId='other-session'), enqueue(60)])


def event_with_more(native):
    native.rows.extend([flow([dict(event(), source='synthetic')]), enqueue(60)])


def event_row_with_more(native):
    native.rows.extend([flow([event()], agentId='synthetic-child'), enqueue(60)])


def two_events(native):
    native.rows.extend([flow([event(1), event(2)]), enqueue(60)])


def another_data_flow_version(native):
    native.rows.extend([dict(flow([event()]), v=2), enqueue(60)])


UNKNOWN = {
    'not-right-after': (unjoined, ROW_WORDS),
    'queued-other-session': (other_session, ROW_WORDS),
    'queued-without-time': (queued_without_time, ROW_WORDS),
    'queued-with-another-field': (queued_with_more, ROW_WORDS),
    'queued-not-text': (queued_not_text, ROW_WORDS),
    'dequeue-first': (dequeued_first, ROW_WORDS),
    'event-of-another-session': (event_of_other_session, ROW_WORDS),
    'event-with-another-field': (event_with_more, ROW_WORDS),
    'row-with-another-field': (event_row_with_more, ROW_WORDS),
    'two-events': (two_events, ROW_WORDS),
    'another-data-flow-version': (another_data_flow_version, ROW_WORDS),
}


@pytest.mark.parametrize('case', UNKNOWN)
def test_every_other_form_stays_unknown(tmp_path, case):
    build, words = UNKNOWN[case]
    native = record(tmp_path)
    build(native)
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == words


def test_a_remote_input_beside_response_entries_stays_mixed(tmp_path):
    native = record(tmp_path)
    native.rows.extend([flow([event(), dict(response_id='msg_Synthetic1')]), enqueue(60)])
    with pytest.raises(ValueError, match=claude.MIXED_REMOTE_INPUT):
        read(native)


def test_an_input_whose_queued_row_is_not_written_yet_stays_unknown(tmp_path):
    native = record(tmp_path)
    native.rows.append(flow([event()]))
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == ROW_WORDS  # the words it had before the change
    native.rows.append(enqueue(60))  # the program writes it: the same record now reads
    assert max(read(native)) == at(60)


def test_a_snapshot_restating_an_input_never_counted_stays_unknown(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    native.compact()
    native.rows.append(snapshot(event(2)))  # restates an input this record never dated
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == claude.UNKNOWN_ROW + ' [data-flow-records]'


def test_a_snapshot_before_its_input_is_counted_stays_unknown(tmp_path):
    native = record(tmp_path)
    native.compact()
    native.rows.append(snapshot(event(1)))
    phone(native, 60)
    with pytest.raises(ValueError):
        read(native)


def test_every_new_reason_is_one_the_reading_holds_by_name():
    for words in (ROW_WORDS, claude.UNKNOWN_ROW + ' [data-flow-records]', claude.MIXED_REMOTE_INPUT):
        assert words in ClaudeHarness.person_quiet_reasons


def test_the_receipt_reader_is_unchanged(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    native.flush()
    line = next(n for n, row in enumerate(native.rows, 1) if row.get('type') == 'data-flow-records')
    assert dict(line=line, kind='data-flow-records', reason=UNJOINED) in claude.inputs(native.path).skipped


def test_read_through_appends_equals_a_whole_reading(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    typed(native, 300)
    phone(native, 900, n=2)
    rows, native.rows = native.rows, []
    readings = []
    for row in rows:  # appended row by row, as the program writes them
        native.rows.append(row)
        native.flush()
        try:
            readings.append(max(ClaudeHarness().person_inputs(native.path, ())))
        except ValueError as error:
            readings.append(str(error))
    whole = read(native)
    assert readings[-1] == max(whole) == at(900)
    times = [item for item in readings if not isinstance(item, str)]
    assert times == sorted(times), 'an append never makes the person seem quieter'


def test_the_status_reads_the_remote_input_through_the_service(desk, tmp_path):  # noqa: F811
    w = desk()
    native = record(tmp_path)
    typed(native, 30)
    phone(native, 600)
    native.flush()
    w.seat.record = lambda: native.path
    fact = person_quiet.observe(w.seat, at(600 + 25 * 60))
    assert fact['at'] == at(600).isoformat() and fact['reason'] is None
    assert person_quiet.summary(w.seat, at(600 + 25 * 60))['text'] == 'person quiet for 25m'
    native.rows.append(flow([event(5)]))  # an input from the phone whose time is not yet written
    native.flush()
    json_record._snapshots.clear()
    fact = person_quiet.observe(w.seat, at(600 + 25 * 60))
    assert fact['at'] is None and fact['reason'] == ROW_WORDS
