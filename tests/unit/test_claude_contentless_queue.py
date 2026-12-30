"""A textless queued prompt measured on Claude Code 2.1.331, bound to its typed person row only where the record
alone proves the association (claude._textless_queue_bindings); every other textless enqueue stays the skip it was.

Generated rows only: no real record, seat, identity or text. The measured order: an enqueue with exactly the four
envelope keys, a textless dequeue a few rows on, one compaction (its boundary and summary, then restored attachments),
then the prompt written as an ordinary typed person row, answered by its own turn (the assistant row parented on it).
Each "disabled" reading is the same walk with no binding
proved, which is the reader as it was before the binding existed.
"""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude, handoff_prefix, json_record
from quarterdeck.harness.types import Input

AT = datetime(2033, 3, 4, 5, 6, tzinfo=timezone.utc)
SESSION = 'synthetic-textless-session'
VERSION = '2.1.331'
FIRST = 'Synthetic first input'
QUEUED = 'Synthetic queued prompt'
SUMMARY = 'Synthetic compaction summary.'
UNRECORDED = 'queued input text not recorded'
ENQUEUE_LINE = 4  # the enqueue's physical line in measured()


def stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat()


def moment(seconds):
    return AT + timedelta(seconds=seconds)


def linked(kind, seconds, **fields):
    return dict(type=kind, timestamp=stamp(seconds), version=VERSION, isSidechain=False, sessionId=SESSION, **fields)


def queue(operation, seconds, **fields):
    """A queue row in the measured textless shape: exactly type, operation, sessionId and timestamp, unless FIELDS."""
    return dict(type='queue-operation', operation=operation, sessionId=SESSION, timestamp=stamp(seconds), **fields)


def typed(seconds, text, prompt='synthetic-prompt'):
    return linked('user', seconds, uuid=f'{prompt}-row', origin=dict(kind='human'), promptSource='typed',
                  turnOrigin='human', promptId=prompt, turnPromptId=prompt, message=dict(role='user', content=text))


def answer(seconds, identity, prompt=None):
    """The assistant answer and its turn's end; with PROMPT, parented on that typed row (typed) as its own turn."""
    linked_to = dict(parentUuid=f'{prompt}-row') if prompt else {}
    return [linked('assistant', seconds, uuid=f'{identity}-row', **linked_to,
                   message=dict(role='assistant', id=identity, model='synthetic', stop_reason='end_turn',
                                content=[dict(type='text', text='Synthetic answer')])),
            linked('system', seconds + 0.5, subtype='turn_duration', durationMs=500)]


def snapshot_row():
    return dict(type='file-history-snapshot', messageId='synthetic-message',
                snapshot=dict(messageId='synthetic-message', trackedFileBackups={}, timestamp=stamp(10.2)),
                isSnapshotUpdate=False)


def boundary(seconds=12):
    return linked('system', seconds, subtype='compact_boundary',
                  compactMetadata=dict(trigger='auto', preTokens=1000, postTokens=100))


def summary(seconds=12.1):
    return linked('user', seconds, isCompactSummary=True, isVisibleInTranscriptOnly=True,
                  message=dict(role='user', content=SUMMARY))


def restored(seconds=12.2):
    return linked('attachment', seconds, attachment=dict(type='file', filename='/synthetic/file.py'))


def opening():
    return [typed(0, FIRST, 'synthetic-first'), *answer(1, 'msg_SyntheticFirst', 'synthetic-first')]


def measured(person=13):
    """Lines 1-3 the opening turn, 4 the enqueue, 5 bookkeeping, 6 the dequeue, 7-9 the compaction, 10 the person
    row, then its answer."""
    return [*opening(), queue('enqueue', 10), snapshot_row(), queue('dequeue', 11), boundary(), summary(),
            restored(), typed(person, QUEUED), *answer(person + 1, 'msg_SyntheticQueued', 'synthetic-prompt')]


def write(tmp_path, rows):
    record = tmp_path / f'{SESSION}.jsonl'
    record.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return record


def append(record, rows):
    with record.open('a') as stream:
        stream.write(''.join(json.dumps(row) + '\n' for row in rows))


def read(record, monkeypatch=None):
    """A cold reading; with MONKEYPATCH, the same walk with no binding proved (the reader before the binding)."""
    json_record._snapshots.clear()
    if monkeypatch is None:
        return claude.ClaudeHarness().inputs(record)
    with monkeypatch.context() as patch:
        patch.setattr(claude, '_textless_queue_bindings', lambda *args: {})
        result = claude.ClaudeHarness().inputs(record)
    json_record._snapshots.clear()
    return result


def fresh_launch(record):
    """A fresh launch (no resume): handoff_prefix._old_rows is 0, so no physical skip may stand anywhere."""
    seat = SimpleNamespace(harness=claude.ClaudeHarness())
    launched = SimpleNamespace(harness='claude', start='123', resume=None, route_unproved=False,
                               handoff_prefix=None, program_evidence=None)
    assert handoff_prefix._old_rows(seat, launched, record) == 0
    return handoff_prefix.receipt_inputs(seat, launched, record)


def skip(line):
    return dict(line=line, kind='queue-operation', reason=UNRECORDED)


def consumed(enqueued=10, written=13):
    return Input(QUEUED, moment(enqueued), 'consumed', moment(written))


def test_the_measured_shape_binds_once_and_a_fresh_launch_reads_its_receipts(tmp_path, monkeypatch):
    """The whole measured sequence binds: the enqueue is no longer skipped, the person row's text is one consumed input
    accepted at the enqueue and taken at the person row, never also an accepted input of that row, and receipt_inputs
    reads the record for a fresh launch (it returned None before)."""
    record = write(tmp_path, measured())
    before = read(record, monkeypatch)
    assert skip(ENQUEUE_LINE) in before.skipped and Input(QUEUED, moment(13)) in before
    inputs = read(record)
    assert list(inputs) == [consumed() if item == Input(QUEUED, moment(13)) else item for item in before]
    assert [item.text for item in inputs].count(QUEUED) == 1
    assert inputs.skipped == [item for item in before.skipped if item != skip(ENQUEUE_LINE)]
    assert not any(item['line'] for item in inputs.skipped)
    assert SUMMARY not in [item.text for item in inputs]
    json_record._snapshots.clear()
    received = fresh_launch(record)
    assert received is not None and consumed() in received


def test_the_disabled_reading_refuses_the_same_fresh_launch(tmp_path, monkeypatch):
    """Before the binding the same record's fresh launch could not read its receipts: the skip at the enqueue made
    receipt_inputs return None. This is the refusal the binding removes, and only for this shape."""
    record = write(tmp_path, measured())
    with monkeypatch.context() as patch:
        patch.setattr(claude, '_textless_queue_bindings', lambda *args: {})
        json_record._snapshots.clear()
        assert fresh_launch(record) is None
    json_record._snapshots.clear()


def test_the_binding_holds_across_appends_and_a_restart(tmp_path):
    """Read while the person row is still unwritten, the enqueue is skipped and a fresh launch refuses; once the row is
    appended the cached reader binds it, and a fresh reader on the same file after a restart (every cache dropped)
    reads exactly the same inputs and receipts."""
    rows = measured()
    record = write(tmp_path, rows[:9])
    waiting = read(record)
    assert skip(ENQUEUE_LINE) in waiting.skipped and QUEUED not in [item.text for item in waiting]
    assert fresh_launch(record) is None
    append(record, rows[9:])
    live = claude.ClaudeHarness().inputs(record)  # the cached reader, given the append
    assert consumed() in live and skip(ENQUEUE_LINE) not in live.skipped
    live_receipts = fresh_launch(record)
    json_record._snapshots.clear()  # the restart: a fresh reader instance on the same file
    restarted = claude.ClaudeHarness().inputs(record)
    assert list(restarted) == list(live) and restarted.skipped == live.skipped
    assert restarted.skip_counts == live.skip_counts
    json_record._snapshots.clear()
    again = fresh_launch(record)
    assert live_receipts is not None and again is not None and list(again) == list(live_receipts)


def extra_key(rows):
    rows[3]['version'] = VERSION


def other_session(rows):
    rows[3]['sessionId'] = 'synthetic-other-session'


def waiting_queue(rows):
    rows[3:3] = [queue('enqueue', 5, content='Synthetic input already waiting')]


def two_enqueues(rows):
    rows[4:4] = [queue('enqueue', 10.1)]


def no_dequeue(rows):
    del rows[5]


def dequeue_with_content(rows):
    rows[5]['content'] = QUEUED


def foreign_typed(rows):
    rows[6:6] = [typed(11.5, 'Synthetic other input', 'synthetic-other')]


def tool_result_between(rows):
    rows[6:6] = [linked('user', 11.5, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id='toolu_SyntheticBetween', content='Synthetic result', is_error=False)]))]


def enqueue_between(rows):
    rows[8:8] = [queue('enqueue', 12.15, content='Synthetic later input')]


def person_earlier(rows):
    rows[9] = typed(9, QUEUED)


def two_candidates(rows):
    rows[10:10] = [typed(13, 'Synthetic rival input', 'synthetic-rival')]


def no_compaction(rows):
    del rows[6:9]


@pytest.mark.parametrize('change', [extra_key, other_session, waiting_queue, two_enqueues, no_dequeue,
                                    dequeue_with_content, foreign_typed, tool_result_between, enqueue_between,
                                    person_earlier, two_candidates, no_compaction],
                         ids=lambda change: change.__name__)
def test_every_other_shape_keeps_the_skip(tmp_path, monkeypatch, change):
    """Each departure from the measured sequence (an extra key, another session, a queue not empty, a second textless
    enqueue, no dequeue, a dequeue with content, a foreign typed row or tool result in the span, another enqueue in the
    span, the person row earlier than the enqueue, two candidate person rows at one time, no compaction) proves
    nothing: the reading is exactly the disabled one, the textless enqueue stays skipped and a fresh launch's
    receipt_inputs returns None."""
    rows = measured()
    change(rows)
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) and inputs.skipped == before.skipped
    assert inputs.skip_counts == before.skip_counts
    assert inputs.skip_counts['queue-operation', UNRECORDED] >= 1
    assert not any(item.kind == 'consumed' and item.text == QUEUED for item in inputs)
    json_record._snapshots.clear()
    assert fresh_launch(record) is None


def test_an_enqueue_and_dequeue_with_content_read_as_before(tmp_path, monkeypatch):
    """A queued prompt whose enqueue and dequeue both carry its text is untouched: the same inputs and skips as the
    disabled reading, the text consumed at its own enqueue time, no queue skip."""
    rows = [*opening(), queue('enqueue', 10, content=QUEUED), queue('dequeue', 11, content=QUEUED),
            typed(13, QUEUED), *answer(14, 'msg_SyntheticQueued', 'synthetic-prompt')]
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) and inputs.skipped == before.skipped
    assert any(item.kind == 'consumed' and item.text == QUEUED and item.at == moment(10) for item in inputs)
    assert not inputs.skip_counts['queue-operation', UNRECORDED]


def test_a_record_without_textless_queue_rows_reads_unchanged(tmp_path, monkeypatch):
    """A record with no textless queue row has nothing to bind: its inputs are the same list, with the same skips."""
    rows = [*opening(), typed(10, QUEUED, 'synthetic-second'), *answer(11, 'msg_SyntheticSecond', 'synthetic-second')]
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) == [Input(FIRST, moment(0)), Input(QUEUED, moment(10))]
    assert inputs.skipped == before.skipped and inputs.skip_counts == before.skip_counts


def test_a_compaction_alone_is_unaffected(tmp_path, monkeypatch):
    """A compaction's boundary, summary and restored attachment with no queue rows read as before: the summary is no
    input, and the typed row after it is an ordinary accepted input."""
    rows = [*opening(), boundary(), summary(), restored(), typed(13, QUEUED, 'synthetic-second'),
            *answer(14, 'msg_SyntheticSecond', 'synthetic-second')]
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) and inputs.skipped == before.skipped
    assert SUMMARY not in [item.text for item in inputs] and Input(QUEUED, moment(13)) in inputs


# The real record's measured kind sequence, from the enqueue to the person row (structure only; every value here is
# generated): seven bookkeeping rows, the dequeue, the boundary, a data-flow snapshot, the summary, eleven restored
# attachments, an informational system row and a file-history-snapshot. Before the enqueue, a turn end and a
# data-flow row.
BOOKKEEPING = [dict(type='last-prompt', lastPrompt='Synthetic last prompt', leafUuid='synthetic-leaf', sessionId=SESSION),
               dict(type='custom-title', customTitle='Synthetic title', sessionId=SESSION),
               dict(type='agent-name', agentName='Synthetic agent', sessionId=SESSION),
               dict(type='mode', mode='normal', sessionId=SESSION),
               dict(type='permission-mode', permissionMode='default', sessionId=SESSION),
               dict(type='session-owner', accountUuid='synthetic-account', organizationUuid='synthetic-organization',
                    sessionId=SESSION),
               dict(type='atis-latch', atis='', sessionId=SESSION)]
RESTORED = ('file', 'compact_file_reference', 'file', 'file', 'file', 'deferred_tools_delta', 'agent_listing_delta',
            'skill_listing', 'mcp_instructions_delta', 'environment', 'model')


def data_flow(snapshot=False):
    if snapshot:
        return dict(type='data-flow-records', v=1, sessionId=SESSION, snapshot=True,
                    records=[dict(tool_name='Read', tool_use_id='toolu_SyntheticRestated')])
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=[])


def attachment(kind, seconds):
    detail = dict(type=kind, filename='/synthetic/file.py') if kind == 'file' else dict(type=kind)
    return linked('attachment', seconds, attachment=detail)


def informational(seconds=12.3):
    return linked('system', seconds, subtype='informational', content='Synthetic informational note', level='info',
                  isMeta=False)


def measured_kinds():
    """The rows, and the index of each part of the measured sequence among them."""
    parts = dict(
        lead=[*opening(), data_flow()],
        enqueue=[queue('enqueue', 10)],
        queued=[dict(row) for row in BOOKKEEPING],
        dequeue=[queue('dequeue', 11)],
        boundary=[boundary()],
        flow=[data_flow(snapshot=True)],
        summary=[summary()],
        restored=[attachment(kind, 12.2) for kind in RESTORED],
        informational=[informational()],
        snapshot=[snapshot_row()],
        person=[typed(13, QUEUED)],
        tail=answer(14, 'msg_SyntheticQueued', 'synthetic-prompt'))
    rows, at = [], {}
    for name, part in parts.items():
        at[name] = len(rows)
        rows.extend(part)
    return rows, at


def test_the_real_records_kind_sequence_binds(tmp_path, monkeypatch):
    """Exactly the measured kind sequence binds: the seven bookkeeping rows between enqueue and dequeue, the data-flow
    snapshot between the boundary and the summary, the eleven restored attachments, the informational system row and
    the file-history-snapshot before the person row all carry no input. The enqueue's skip is gone, the person row is
    one consumed input, and a fresh launch reads its receipts, where the disabled reading refused them."""
    rows, at = measured_kinds()
    record = write(tmp_path, rows)
    enqueue_line = at['enqueue'] + 1
    before = read(record, monkeypatch)
    assert skip(enqueue_line) in before.skipped and Input(QUEUED, moment(13)) in before
    inputs = read(record)
    assert list(inputs) == [consumed() if item == Input(QUEUED, moment(13)) else item for item in before]
    assert inputs.skipped == [item for item in before.skipped if item != skip(enqueue_line)]
    assert not any(item['line'] for item in inputs.skipped)
    json_record._snapshots.clear()
    received = fresh_launch(record)
    assert received is not None and consumed() in received


def insert(name, row):
    """Put ROW just before the part NAME of the measured sequence."""
    def change(rows, at):
        rows.insert(at[name], row)
    change.__name__ = f'{row["type"]}-before-{name}'
    return change


def move_flow_before_boundary(rows, at):
    rows.insert(at['boundary'], rows.pop(at['flow']))


def second_flow(rows, at):
    rows.insert(at['summary'], data_flow(snapshot=True))


def informational_before_summary(rows, at):
    rows.insert(at['summary'], informational(12.05))


TYPED_ROW = typed(12.5, 'Synthetic other input', 'synthetic-other')
ASSISTANT_ROW = answer(12.5, 'msg_SyntheticBetween')[0]


@pytest.mark.parametrize('change', [
    *(insert(name, row) for row in (TYPED_ROW, ASSISTANT_ROW)
      for name in ('queued', 'dequeue', 'boundary', 'summary', 'restored', 'snapshot', 'person')),
    move_flow_before_boundary, second_flow, informational_before_summary,
], ids=lambda change: change.__name__)
def test_the_real_kind_sequence_with_any_other_row_keeps_the_skip(tmp_path, monkeypatch, change):
    """The measured kind sequence with a typed row or an assistant row inserted anywhere in its span (between the
    enqueue and the dequeue, before the boundary, between boundary and summary, among or after the restored
    attachments, just before the person row), or with its data-flow row or informational row anywhere but where it
    was measured, or a second data-flow row, proves nothing: the reading is exactly the disabled one, the enqueue
    stays skipped and a fresh launch's receipt_inputs returns None."""
    rows, at = measured_kinds()
    change(rows, at)
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) and inputs.skipped == before.skipped
    assert inputs.skip_counts['queue-operation', UNRECORDED] >= 1
    assert not any(item.kind == 'consumed' and item.text == QUEUED for item in inputs)
    json_record._snapshots.clear()
    assert fresh_launch(record) is None


# --- the person row's own answer (_textless_answer) ------------------------------------------------------------------

PERSON, ANSWER = 9, 10  # the person row and its answer, as indices into measured()


def no_answer(rows):
    del rows[ANSWER:]


def answer_other_parent(rows):
    rows[ANSWER]['parentUuid'] = 'synthetic-other-row'


def answer_no_parent(rows):
    del rows[ANSWER]['parentUuid']


def answer_other_session(rows):
    rows[ANSWER]['sessionId'] = 'synthetic-other-session'


def answer_other_release(rows):
    rows[ANSWER]['version'] = '2.1.351'


def answer_sidechain(rows):
    rows[ANSWER]['isSidechain'] = True


def person_without_identity(rows):
    del rows[PERSON]['uuid']


def informational_before_answer(rows):
    rows[ANSWER:ANSWER] = [informational(13.5)]


def typed_before_answer(rows):
    rows[ANSWER:ANSWER] = [typed(13.5, 'Synthetic other input', 'synthetic-other')]


@pytest.mark.parametrize('change', [no_answer, answer_other_parent, answer_no_parent, answer_other_session,
                                    answer_other_release, answer_sidechain, person_without_identity,
                                    informational_before_answer, typed_before_answer],
                         ids=lambda change: change.__name__)
def test_a_person_row_without_its_own_answer_keeps_the_skip(tmp_path, monkeypatch, change):
    """The person row binds only when its own turn answers it: the next row other than known bookkeeping is the root
    assistant row of the same session and release, parented on it. No answer yet, an answer linked elsewhere, of
    another session, release or thread, a person row with no identity of its own, or any other row first (an
    informational system row, another typed row) proves nothing: the reading is exactly the disabled one."""
    rows = measured()
    change(rows)
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == list(before) and inputs.skipped == before.skipped
    assert inputs.skip_counts == before.skip_counts
    assert inputs.skip_counts['queue-operation', UNRECORDED] >= 1
    assert not any(item.kind == 'consumed' and item.text == QUEUED for item in inputs)
    json_record._snapshots.clear()
    assert fresh_launch(record) is None


def test_bookkeeping_between_the_person_row_and_its_answer_still_binds(tmp_path, monkeypatch):
    """Known bookkeeping (a file-history snapshot) between the person row and its answer carries no input: it binds."""
    rows = measured()
    rows[ANSWER:ANSWER] = [snapshot_row()]
    record = write(tmp_path, rows)
    before = read(record, monkeypatch)
    inputs = read(record)
    assert list(inputs) == [consumed() if item == Input(QUEUED, moment(13)) else item for item in before]
    assert skip(ENQUEUE_LINE) in before.skipped and skip(ENQUEUE_LINE) not in inputs.skipped


def test_a_reading_that_ends_before_the_answer_stays_conservative_and_an_append_agrees_with_a_fresh_read(
        tmp_path, monkeypatch):
    """Read when the record ends at the person row, the binding is unproved: the reading is exactly the disabled one
    and a fresh launch refuses. Appending bookkeeping alone changes nothing. Once the answer is appended, the cached
    reader binds (a root assistant row of the measured release is input-relevant, so the cache is refreshed), and a
    fresh reader after a restart reads exactly the same inputs, skips and receipts."""
    rows = measured()
    record = write(tmp_path, rows[:ANSWER])
    disabled = read(record, monkeypatch)
    waiting = claude.ClaudeHarness().inputs(record)
    assert list(waiting) == list(disabled) and waiting.skipped == disabled.skipped
    assert skip(ENQUEUE_LINE) in waiting.skipped and consumed() not in waiting
    assert fresh_launch(record) is None
    append(record, [snapshot_row()])
    still = claude.ClaudeHarness().inputs(record)
    json_record._snapshots.clear()
    cold = claude.ClaudeHarness().inputs(record)
    assert list(still) == list(cold) and still.skipped == cold.skipped and consumed() not in cold
    append(record, rows[ANSWER:])
    live = claude.ClaudeHarness().inputs(record)
    assert consumed() in live and skip(ENQUEUE_LINE) not in live.skipped
    live_receipts = fresh_launch(record)
    json_record._snapshots.clear()
    fresh = claude.ClaudeHarness().inputs(record)
    assert list(fresh) == list(live) and fresh.skipped == live.skipped and fresh.skip_counts == live.skip_counts
    json_record._snapshots.clear()
    again = fresh_launch(record)
    assert live_receipts is not None and again is not None and list(again) == list(live_receipts)
