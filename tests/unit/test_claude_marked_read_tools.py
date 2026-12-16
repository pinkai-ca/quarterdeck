"""A requested refresh's fallback proves a person's tools at rest past the measured marked Read rows, by its own reread.

Measured on Claude Code 2.1.331 and already proved by the quiet-time reader: the program writes a native Read event
marked no_message: true alone in a plain data-flow row of the record's own session, and a later compaction snapshot
restates it. The ordinary reading knows neither row, so its tools stay unknown on every reading of such a record.
Only the fallback's tools proof (ClaudeHarness.refresh_tools_at_rest) rereads execution once more, uncached, with a
reader that knows these two rows, with or without a history note. It counts only where it knew at least one of them
and proves the same rest by itself. Every other unknown row stays unknown, and so does an unknown already set; the
ordinary reading, data_flow_metadata and the receipt reader read these rows as before. The ordinary path never uses
this reread: its applied case stands on its own evidence. Generated records only; no row of a real seat is copied.
"""
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh
from quarterdeck.harness import claude, claude_record
from tests.contract import test_claude_own_watch as forms

from .test_claude_handoff_turn_rows import (  # noqa: F401 (fixture)
    EVENT, WALK_REFUSAL, person, plain_marked_read, restating_snapshot)
from .test_claude_quiet_flagged_bookkeeping import marked_read, marked_send
from .test_handoff_prefix import answer, applied, join

LAUNCH = SimpleNamespace(version=forms.NEW)
OTHER_READ = EVENT.format(43)


def conversation(*rows, closed=True, version=forms.NEW):
    """The person's input and the program's answer, closed by its duration, then ROWS."""
    given = forms.typed(-1800, 'prompt-earlier', 'Synthetic earlier input')
    given.update(uuid='earlier-input', parentUuid=None, version=version)
    answer_row = forms.row('assistant', -1799, version, uuid='earlier-answer', parentUuid='earlier-input',
                           message=dict(role='assistant', id='response-earlier', stop_reason='end_turn',
                                        content=[dict(type='text', text='Synthetic answer')]))
    duration = forms.row('system', -1798, version, uuid='earlier-duration', parentUuid='earlier-answer',
                         subtype='turn_duration', durationMs=2000)
    return [given, answer_row, *([duration] if closed else []), *rows]


def at_rest(tmp_path, rows):
    return claude.ClaudeHarness.refresh_tools_at_rest(forms.record(tmp_path, rows), LAUNCH)


def ordinary_tools(record):
    return claude.ClaudeHarness().state(record).pending_tools


def snapshot_with(*items):
    row = restating_snapshot()
    row['records'] = [*row['records'][:-1], *items]
    return row


def flow(*items, **changes):
    return dict(dict(type='data-flow-records', v=1, sessionId=forms.SESSION, records=list(items)), **changes)


# The measured forms

def test_the_plain_marked_read_alone_proves_rest_without_a_history_note(tmp_path):
    rows = conversation(plain_marked_read())
    record = forms.record(tmp_path, rows)
    assert ordinary_tools(record) is None  # the ordinary reading is unchanged
    assert claude.ClaudeHarness.refresh_tools_at_rest(record, LAUNCH)


@pytest.mark.parametrize('restatements', [1, 2])
def test_its_restating_snapshots_prove_rest_too(tmp_path, restatements):
    rows = conversation(plain_marked_read(), *[restating_snapshot() for _ in range(restatements)])
    record = forms.record(tmp_path, rows)
    assert ordinary_tools(record) is None
    assert claude.ClaudeHarness.refresh_tools_at_rest(record, LAUNCH)


# Near forms and every other unknown stay unknown

NEAR = {
    'beside-a-response': lambda: [flow(marked_read(), dict(response_id='msg_Synthetic1', listed=[]))],
    'another-session': lambda: [dict(plain_marked_read(), sessionId='other-session')],
    'mark-false': lambda: [flow(marked_read(no_message=False))],
    'mark-text': lambda: [flow(marked_read(no_message='true'))],
    'marked-bash': lambda: [flow(marked_read(tool_name='Bash'))],
    'marked-with-another-field': lambda: [flow(marked_read(source='synthetic'))],
    'marked-send-alone': lambda: [flow(marked_send())],
    'row-with-another-field': lambda: [dict(plain_marked_read(), agentId='synthetic-child')],
    'another-data-flow-version': lambda: [dict(plain_marked_read(), v=2)],
    'snapshot-of-a-never-read-one': lambda: [restating_snapshot()],
    'snapshot-before-its-plain-row': lambda: [restating_snapshot(), plain_marked_read()],
    'snapshot-of-another-read': lambda: [plain_marked_read(), snapshot_with(marked_read(event_id=OTHER_READ))],
    'snapshot-with-a-marked-send': lambda: [plain_marked_read(), snapshot_with(marked_read(), marked_send())],
    'snapshot-with-a-remote-input': lambda: [plain_marked_read(), snapshot_with(
        marked_read(), dict(tool_name='RemoteControlInput', event_id=EVENT.format(7)))],
    'snapshot-with-an-unmeasured-item': lambda: [plain_marked_read(), snapshot_with(marked_read(),
                                                                                    dict(synthetic=True))],
    'another-unknown-after-it': lambda: [plain_marked_read(), flow(dict(synthetic=True))],
    'another-unknown-before-it': lambda: [flow(dict(synthetic=True)), plain_marked_read()],
}


@pytest.mark.parametrize('case', NEAR)
def test_every_near_form_or_other_unknown_stays_unknown(tmp_path, case):
    assert not at_rest(tmp_path, conversation(*NEAR[case]()))


def test_another_writer_stays_unknown(tmp_path):
    assert not at_rest(tmp_path, conversation(plain_marked_read(), version='2.1.330'))


def test_the_launch_must_be_the_measured_writer(tmp_path):
    record = forms.record(tmp_path, conversation(plain_marked_read()))
    assert not claude.ClaudeHarness.refresh_tools_at_rest(record, SimpleNamespace(version='2.1.330'))


# The rest is still proved by the reread itself

def test_an_open_turn_is_not_at_rest(tmp_path):
    assert not at_rest(tmp_path, conversation(plain_marked_read(), closed=False))


def test_an_unanswered_call_is_not_at_rest(tmp_path):
    call = forms.tool(-1797, forms.NEW, 'toolu_Unanswered', 'Read', file_path='/synthetic/context')
    call.update(uuid='open-call', parentUuid='earlier-duration')
    assert not at_rest(tmp_path, conversation(plain_marked_read(), call))


def test_an_incomplete_record_is_not_at_rest(tmp_path):
    record = forms.record(tmp_path, conversation(plain_marked_read()))
    with record.open('a') as handle:
        handle.write('{"type": "data-flow-records"')
    assert not claude.ClaudeHarness.refresh_tools_at_rest(record, LAUNCH)


def test_without_a_measured_row_the_reread_proves_nothing_new(tmp_path):
    # No history note, no projection and no marked row: the tools proof is refused as before.
    assert not at_rest(tmp_path, conversation())


# What it never changes

def test_the_shared_readers_and_the_cache_are_unchanged(tmp_path):
    assert not claude.data_flow_metadata(plain_marked_read())
    assert not claude.data_flow_metadata(restating_snapshot())
    record = forms.record(tmp_path, conversation(plain_marked_read(), restating_snapshot()))
    assert claude.ClaudeHarness.refresh_tools_at_rest(record, LAUNCH)
    assert ordinary_tools(record) is None
    skipped = {item['line'] for item in claude.inputs(record).skipped
               if item['reason'] == 'unknown native data-flow metadata'}
    assert {4, 5} <= skipped
    kept = claude_record.parse(record).readers.values()
    assert not any(isinstance(value[0], claude._MarkedReadExecution) for value in kept)


# Tonight's three rows, end to end: the fallback and the ordinary path, each applied by its own evidence

@pytest.fixture
def rereads(monkeypatch):
    calls = []
    original = claude._MarkedReadExecution.__init__

    def counting(self, *args, **kwargs):
        calls.append(())
        original(self, *args, **kwargs)

    monkeypatch.setattr(claude._MarkedReadExecution, '__init__', counting)
    return calls


def test_on_the_fallback_the_three_rows_and_the_reread_apply_its_start(person, rereads):
    order = person.ask()
    assert order is not None, person.data.get('reason')
    handoff = person.answer(order, ordinary=False)
    assert ordinary_tools(person.record) is None
    actual, why = handoff_refresh.check(person.service, person.seat, order.id, person.store)
    assert (actual, why) == (handoff, None), why
    assert rereads
    reply, use, staged = person.act_on(order)
    assert reply.startswith('quill started fresh'), reply
    assert staged and use['phase'] != 'refused'


def test_on_the_fallback_without_the_reread_it_is_still_held_at_its_tools(person, monkeypatch):
    # The reread knowing none of the rows: the walk still proves the three rows, and the tools hold as before.
    monkeypatch.setattr(claude._MarkedReadExecution, 'marked_read_bookkeeping', lambda self, entry: False)
    order = person.ask()
    assert order is not None, person.data.get('reason')
    person.answer(order, ordinary=False)
    actual, why = handoff_refresh.check(person.service, person.seat, order.id, person.store)
    assert actual is None and WALK_REFUSAL not in why
    assert 'The native fallback refused because its tools are open or cannot all be read' in why, why


def test_on_the_ordinary_path_its_start_is_applied_without_the_reread(person, rereads):
    join(person, person.earlier)
    order, handoff = answer(person)
    applied(person, order, handoff)
    assert not rereads

