"""A restart opening's own Remote Control input, on 2.1.331's measured forms (generated records and launch evidence
only; nothing is launched).

At a restart the ship's opening is the launch's own last argument, written by qd into the seat's trusted launch
evidence. With Remote Control on, the program mirrors that opening as one Remote Control input event: no text, by its
form. The record alone cannot tell that event from a person's input at the phone; the launch can. The reader binds
the event to the opening only where every link is proved at the reading: the trusted restart launch and its opening,
the one root since the launch carrying it, a parent-linked run of the measured context attachments, the event in its
exact form as the first Remote Control input since the launch, and its own request write right after it whose user
part is the opening and nothing else. Anything else reads as before: unknown, which holds.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import idle, trusted_files
from quarterdeck.harness import claude
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.ship import Pool, SeatSpec

from tests.contract import test_claude_own_watch as forms

OPENING = 'qd > you were restarted; your open messages follow.'
LAUNCH_AT = forms.AT + timedelta(seconds=8)
EARLIER_AT = forms.AT - timedelta(seconds=30)
UNKNOWN = ('data-flow-records', 'unknown native data-flow metadata')
KINDS = ('deferred_tools_delta', 'agent_listing_delta', 'mcp_instructions_delta',
         'skill_listing', 'total_tokens_reminder', 'session_context')


def prefix():
    return forms.remote_origin(forms.OLD) + forms.remote_resume(forms.OLD)


def opening_rows(seconds=9, *, text=OPENING, kinds=('skill_listing', 'session_context'), typed=False,
                 user_texts=None, extra_blob=False):
    """The opening's root (not in the typed form unless TYPED), a parent-linked run of KINDS, the event, then its
    request write: a user blob holding USER_TEXTS (the opening alone by default) and a system blob."""
    root = forms.row('user', seconds, forms.NEW, uuid='opening-root', parentUuid=None, promptId='opening-prompt',
                     dataFlowOn=True, message=dict(role='user', content=text))
    if typed:
        root.update(turnPromptId='opening-prompt', turnOrigin='human', promptSource='typed',
                    origin=dict(kind='human'))
    chain = [root]
    for kind in kinds:
        chain.append(forms.row('attachment', seconds, forms.NEW, uuid=f'opening-{kind}', parentUuid=chain[-1]['uuid'],
                               dataFlowOn=True, attachment={'type': kind}))
        if kind == 'session_context':
            chain[-1]['session_id'] = forms.SESSION
    event = forms.flow('data-flow-records', records=[dict(tool_name='RemoteControlInput', event_id=forms.TYPED_EVENT)])
    texts = [OPENING if text is None else text] if user_texts is None else user_texts
    blobs = [dict(type='api-request-blob', sessionId=forms.SESSION, hash='1' * 64,
                  message={'role': 'user', 'content': [{'type': 'text', 'text': item} for item in texts]}),
             dict(type='api-request-blob', sessionId=forms.SESSION, hash='2' * 64,
                  message={'role': 'system', 'content': [{'type': 'text', 'text': 'Synthetic context.'}]})]
    tail = ['0' * 64, '1' * 64, '2' * 64]
    if extra_blob:
        blobs.append(dict(type='api-request-blob', sessionId=forms.SESSION, hash='5' * 64,
                          message={'role': 'user', 'content': [{'type': 'text', 'text': 'Another input.'}]}))
        tail.append('5' * 64)
    request = dict(type='api-request', sessionId=forms.SESSION, id='opening-request',
                   timestamp=forms.stamp(seconds + 1), version=forms.NEW, querySource='repl_main_thread',
                   shapeHash='3' * 64, params={}, keep=0, tail=tail, cacheControl=[], requestDigest='4' * 64)
    return [*chain, event, *blobs, request]


def adapter_argv(tmp_path, *, resume=forms.SESSION, first=OPENING):
    """The launch's words as the adapter itself writes them (ClaudeHarness.launch), behind a stand-in sandbox."""
    seat = replace(SeatSpec('quill', 'crew', 'worker', 'claude', ('pool-elm',)), remote_control=True)
    words = ClaudeHarness().launch(seat, Pool('pool-elm', 'claude'), tmp_path / 'home', tmp_path / 'brief.md',
                                   resume, first).argv
    return ['/synthetic/sandbox', '--', *words]


def launched(tmp_path, *, argv=None, version=forms.NEW, earlier=True, resume=forms.SESSION, at=LAUNCH_AT):
    """The seat's trusted launch evidence, joined to the record, as qd writes it at a restart."""
    path = forms.record_path(tmp_path)
    folder = tmp_path / 'runtime' / 'trusted' / 'quill'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(
        pane='%7', pid=4242, at=at.isoformat(), pool='pool-elm', resume=resume,
        argv=adapter_argv(tmp_path) if argv is None else argv, version=version, harness='claude')))
    (folder / trusted_files.RECORD).write_text(f'{path}\n')
    joins = ([EARLIER_AT] if earlier else []) + [at]
    (folder / trusted_files.LAUNCHES).write_text(''.join(json.dumps(dict(
        record=str(path), at=stamp.isoformat(), harness='claude', pool='pool-elm')) + '\n' for stamp in joins))
    return folder


def event_line(rows):
    lines = [number for number, entry in enumerate(rows, 1) if entry.get('type') == 'data-flow-records'
             and any(item.get('tool_name') == 'RemoteControlInput' for item in entry.get('records', ()))]
    assert len(lines) >= 1
    return lines[0]


def reading(tmp_path, rows):
    """Every reader that the event reaches: the receipts, quiet time, the state and the move check over it."""
    path = forms.record(tmp_path, rows)
    found = claude.inputs(path)
    try:
        quiet = claude.person_inputs(path, ())
    except ValueError as error:
        quiet = type(error).__name__
    state = claude.state(path)
    return SimpleNamespace(path=path, found=found, quiet=quiet, state=state, hold=idle.check(state),
                           verdict=claude.restart_opening_verdict(path))


def assert_bound(tmp_path, rows, *, inputs_at=(9,)):
    read = reading(tmp_path, rows)
    line = event_line(rows)
    assert read.verdict == ('bound', line)
    assert read.found.skip_counts[UNKNOWN] == 0 and read.found.remote_events[line] is False
    assert read.state.pending_tools == (), 'the event is no unknown tool row'
    assert read.hold is None or read.hold.dimension != 'tools-unknown'
    expected = [forms.AT, *(forms.AT + timedelta(seconds=at) for at in inputs_at)]
    assert read.quiet == expected, 'no input beside the opening'
    projected = json.loads(read.path.read_text().splitlines()[line - 1])
    assert projected == dict(type='data-flow-records', v=1, sessionId=forms.SESSION,
                             records=[dict(tool_name='RemoteControlInput', event_id=forms.TYPED_EVENT)])
    return read


def assert_held(tmp_path, rows, *, verdict=None):
    read = reading(tmp_path, rows)
    assert read.verdict[0] != 'bound' and read.verdict[1] is None
    if verdict is not None:
        assert read.verdict[0] == verdict
    assert read.found.skip_counts[UNKNOWN] >= 1 or isinstance(read.quiet, list) and len(read.quiet) > 2
    assert read.state.pending_tools is None, 'unknown tools, as before'
    assert read.hold is not None
    return read


# -- the generated case held today, and its proof -----------------------------------------------------------------

def test_the_generated_case_held_today_is_bound_by_its_restart_launch(tmp_path):
    rows = prefix() + opening_rows()
    held = assert_held(tmp_path, rows, verdict='no restart opening')
    assert held.found.skip_counts[UNKNOWN] == 1 and held.quiet == 'UnknownDataFlow'
    launched(tmp_path)
    assert_bound(tmp_path, rows)


def test_the_adapter_writes_the_opening_as_the_launchs_last_word_after_its_resume():
    words = ClaudeHarness().launch(replace(SeatSpec('quill', 'crew', 'worker', 'claude', ('pool-elm',)),
                                           remote_control=True), Pool('pool-elm', 'claude'), Path('/h'), Path('/b'),
                                   forms.SESSION, OPENING).argv
    assert list(words[-3:]) == ['--resume', forms.SESSION, OPENING] and '--remote-control' in words


@pytest.mark.parametrize('kinds', [(), ('skill_listing',), ('session_context',), KINDS,
                                   ('deferred_tools_delta', 'total_tokens_reminder', 'session_context')])
def test_any_parent_linked_run_of_the_measured_attachments_in_order_is_bound(tmp_path, kinds):
    launched(tmp_path)
    assert_bound(tmp_path, prefix() + opening_rows(kinds=kinds))


@pytest.mark.parametrize('kinds', [('session_context',), ('skill_listing', 'session_context')])
def test_a_typed_form_opening_with_a_shorter_chain_is_bound_by_its_launch(tmp_path, kinds):
    rows = prefix() + opening_rows(kinds=kinds, typed=True)
    assert_held(tmp_path, rows, verdict='no restart opening')
    launched(tmp_path)
    assert_bound(tmp_path, rows)


def test_the_full_typed_join_is_unchanged_with_or_without_the_launch(tmp_path):
    rows = prefix() + opening_rows(kinds=KINDS, typed=True)
    read = reading(tmp_path, rows)
    assert read.found.skip_counts[UNKNOWN] == 0 and read.state.pending_tools == ()
    launched(tmp_path)
    assert_bound(tmp_path, rows)


def test_the_openings_own_passage_through_the_queue_is_its_bookkeeping(tmp_path):
    launched(tmp_path)
    passage = [forms.queue('enqueue', 8.5, content=OPENING), forms.queue('dequeue', 8.6)]
    assert_bound(tmp_path, prefix() + passage + opening_rows(), inputs_at=(8.5, 9))


# -- appended a row at a time, before and after the restart ------------------------------------------------------

def test_each_split_reads_held_until_the_request_write_proves_it(tmp_path):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    line = event_line(rows)
    for end in range(line, len(rows)):  # the event itself, then each part of its request write
        assert_held(tmp_path, rows[:end])
    assert_bound(tmp_path, rows)


def test_an_unterminated_request_after_the_event_still_holds(tmp_path):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    path = forms.record(tmp_path, rows[:-1])
    with path.open('a') as stream:
        stream.write(json.dumps(rows[-1]))
    assert claude.restart_opening_verdict(path)[0] != 'bound'
    assert claude.state(path).pending_tools is None
    with path.open('a') as stream:
        stream.write('\n')
    assert claude.restart_opening_verdict(path) == ('bound', event_line(rows))


def test_before_the_restart_launch_is_written_the_event_holds_and_after_it_is_bound(tmp_path):
    rows = prefix() + opening_rows()
    launched(tmp_path, earlier=False, resume=None, argv=adapter_argv(tmp_path, resume=None))
    assert_held(tmp_path, rows, verdict='no restart opening')
    launched(tmp_path)
    assert_bound(tmp_path, rows)


# -- everything else holds, as before ----------------------------------------------------------------------------

def test_a_phone_enqueue_after_the_event_is_input_with_or_without_text(tmp_path):
    launched(tmp_path)
    for content in ({'content': 'typed at the phone'}, {}):
        rows = prefix() + opening_rows()
        rows.insert(event_line(rows), forms.queue('enqueue', 9.5, **content))
        read = reading(tmp_path, rows)
        assert read.verdict[0] != 'bound' and read.state.pending_tools is None
        assert read.found.remote_events.get(event_line(rows)) is not False


def test_the_record_ending_at_the_event_holds(tmp_path):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    assert_held(tmp_path, rows[:event_line(rows)], verdict='no candidate')


def test_a_second_remote_input_after_the_openings_holds(tmp_path):
    launched(tmp_path)
    second = forms.flow('data-flow-records', records=[dict(tool_name='RemoteControlInput',
                                                           event_id='event_00000000-0000-4000-8000-000000000060')])
    rows = prefix() + opening_rows() + [second]
    read = reading(tmp_path, rows)
    assert read.verdict == ('bound', event_line(rows)), 'the first is the opening\'s own'
    assert read.found.skip_counts[UNKNOWN] == 1 and read.state.pending_tools is None and read.quiet == 'UnknownDataFlow'


def test_the_same_event_repeated_holds(tmp_path):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    rows.append(copy.deepcopy(rows[event_line(rows) - 1]))
    read = reading(tmp_path, rows)
    assert read.state.pending_tools is None and read.found.skip_counts[UNKNOWN] == 1


def mutate(rows, fault):
    line = event_line(rows)
    root = next(entry for entry in rows if entry.get('uuid') == 'opening-root')
    attachments = [entry for entry in rows if str(entry.get('uuid', '')).startswith('opening-') and entry is not root]
    event = rows[line - 1]
    request = rows[-1]
    if fault == 'mixed-event':
        event['records'].append(dict(tool_name='Read', event_id='event_00000000-0000-4000-8000-000000000061'))
    elif fault == 'event-extra-field':
        event['records'][0]['no_message'] = False
    elif fault == 'event-snapshot':
        event['snapshot'] = True
    elif fault == 'event-foreign':
        event['sessionId'] = 'foreign'
    elif fault == 'event-version':
        event['v'] = 2
    elif fault == 'unknown-attachment':
        attachments[0]['attachment']['type'] = 'synthetic_unmeasured_kind'
    elif fault == 'attachment-order':
        first, second = attachments[0]['attachment'], attachments[1]['attachment']
        attachments[0]['attachment'], attachments[1]['attachment'] = second, first
    elif fault == 'attachment-parent':
        attachments[1]['parentUuid'] = root['uuid']
    elif fault == 'attachment-flow':
        attachments[0]['dataFlowOn'] = False
    elif fault == 'context-session':
        attachments[-1]['session_id'] = 'foreign'
    elif fault == 'row-between':
        rows.insert(line - 1, forms.flow('data-flow-records', records=[]))
    elif fault == 'answer-between':
        rows.insert(line - 1, forms.row('assistant', 9, forms.NEW, message=dict(role='assistant', content=[])))
    elif fault == 'root-meta':
        root['isMeta'] = True
    elif fault == 'root-sidechain':
        root['isSidechain'] = True
    elif fault == 'root-version':
        root['version'] = '2.1.351'
    elif fault == 'root-before-launch':
        root['timestamp'] = forms.stamp(7.5)
    elif fault == 'other-text':
        root['message']['content'] = 'Another opening.'
        rows[line]['message']['content'][0]['text'] = 'Another opening.'
    elif fault == 'blob-other-input':
        rows[line]['message']['content'].append({'type': 'text', 'text': 'Another input.'})
    elif fault == 'blob-tool-result':
        rows[line]['message']['content'] = [{'type': 'tool_result', 'tool_use_id': 'toolu_x', 'content': OPENING}]
    elif fault == 'blob-missing-opening':
        rows[line]['message']['content'][0]['text'] = 'Not the opening.'
    elif fault == 'request-version':
        request['version'] = '2.1.351'
    elif fault == 'request-source':
        request['querySource'] = 'sdk'
    elif fault == 'request-untailed':
        request['tail'] = ['0' * 64]
    elif fault == 'request-early':
        request['timestamp'] = forms.stamp(8.5)
    elif fault == 'attachment-version':
        attachments[0]['version'] = '2.1.351'
    elif fault == 'tail-unknown-after-opening':
        request['tail'].append('6' * 64)
    elif fault == 'tail-prior-after-opening':
        request['tail'] = ['1' * 64, '0' * 64, '2' * 64]
    elif fault == 'second-user-blob':
        rows.insert(line + 1, dict(type='api-request-blob', sessionId=forms.SESSION, hash='7' * 64,
                                   message={'role': 'user', 'content': []}))
        request['tail'].insert(2, '7' * 64)
    elif fault == 'blob-text-extra-key':
        rows[line]['message']['content'][0]['cache_control'] = {'type': 'ephemeral'}
    else:
        raise AssertionError(fault)
    return rows


FAULTS = ('mixed-event', 'event-extra-field', 'event-snapshot', 'event-foreign', 'event-version',
          'unknown-attachment', 'attachment-order', 'attachment-parent', 'attachment-flow', 'context-session',
          'row-between', 'answer-between', 'root-meta', 'root-sidechain', 'root-version', 'root-before-launch',
          'other-text', 'blob-other-input', 'blob-tool-result', 'blob-missing-opening', 'request-version',
          'request-source', 'request-untailed', 'request-early', 'attachment-version', 'tail-unknown-after-opening',
          'tail-prior-after-opening', 'second-user-blob', 'blob-text-extra-key')


@pytest.mark.parametrize('fault', FAULTS)
def test_every_unproved_link_holds(tmp_path, fault):
    launched(tmp_path)
    rows = mutate(prefix() + opening_rows(), fault)
    read = reading(tmp_path, rows)
    assert read.verdict[0] != 'bound'
    assert read.state.pending_tools is None and read.hold is not None
    assert read.found.skip_counts[UNKNOWN] + read.found.skip_counts['data-flow-records', claude.MIXED_REMOTE_INPUT] >= 1


def test_an_unrelated_extra_input_in_the_request_holds(tmp_path):
    launched(tmp_path)
    assert_held(tmp_path, prefix() + opening_rows(extra_blob=True), verdict='no candidate')


def test_a_second_root_carrying_the_opening_holds(tmp_path):
    launched(tmp_path)
    again = forms.row('user', 8.7, forms.NEW, uuid='opening-again', parentUuid=None, promptId='again',
                      message=dict(role='user', content=OPENING))
    assert_held(tmp_path, prefix() + [again] + opening_rows(), verdict='opening not unique')


@pytest.mark.parametrize('before', ['person', 'other-queue', 'enqueue-alone', 'answer', 'remote-input',
                                    'dequeue-first', 'enqueue-twice', 'list-form-root'])
def test_activity_since_the_launch_before_the_opening_holds(tmp_path, before):
    launched(tmp_path)
    extra = {
        'person': [forms.typed(8.5, 'person-prompt', 'A person typed this.')],
        'other-queue': [forms.queue('enqueue', 8.5, content='a typed line'), forms.queue('dequeue', 8.6)],
        'enqueue-alone': [forms.queue('enqueue', 8.5, content=OPENING)],
        'answer': [forms.row('assistant', 8.5, forms.NEW, message=dict(role='assistant', content=[]))],
        'remote-input': [forms.flow('data-flow-records', records=[dict(
            tool_name='RemoteControlInput', event_id='event_00000000-0000-4000-8000-000000000062')])],
        'dequeue-first': [forms.queue('dequeue', 8.4), forms.queue('enqueue', 8.5, content=OPENING)],
        'enqueue-twice': [forms.queue('enqueue', 8.4, content=OPENING), forms.queue('enqueue', 8.5, content=OPENING),
                          forms.queue('dequeue', 8.6)],
        'list-form-root': [forms.row('user', 8.5, forms.NEW, uuid='opening-list', parentUuid=None, promptId='listed',
                                     message=dict(role='user', content=[{'type': 'text', 'text': OPENING}]))],
    }[before]
    read = reading(tmp_path, prefix() + extra + opening_rows())
    assert read.verdict[0] != 'bound' and read.state.pending_tools is None


@pytest.mark.parametrize('launch', ['unmeasured-version', 'no-opening', 'other-opening', 'fresh', 'first-launch',
                                    'other-session', 'opening-not-last'])
def test_a_launch_that_does_not_prove_the_opening_holds(tmp_path, launch):
    options = {
        'unmeasured-version': dict(version='2.1.351'),
        'no-opening': dict(argv=adapter_argv(tmp_path, first=None)),
        'other-opening': dict(argv=adapter_argv(tmp_path, first='qd > another opening.')),
        'fresh': dict(resume=None, argv=adapter_argv(tmp_path, resume=None)),
        'first-launch': dict(earlier=False),
        'other-session': dict(argv=adapter_argv(tmp_path, resume='other-session')),
        'opening-not-last': dict(argv=[*adapter_argv(tmp_path), '--verbose']),
    }[launch]
    launched(tmp_path, **options)
    assert_held(tmp_path, prefix() + opening_rows())


def test_the_proof_is_read_fresh_at_each_reading(tmp_path):
    rows = prefix() + opening_rows()
    folder = launched(tmp_path)
    assert_bound(tmp_path, rows)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(
        json.loads((folder / trusted_files.LAUNCH).read_text()), argv=adapter_argv(tmp_path, first='qd > other.'))))
    path = forms.record_path(tmp_path)
    assert claude.restart_opening_verdict(path)[0] != 'bound'
    assert claude.inputs(path).skip_counts[UNKNOWN] == 1 and claude.state(path).pending_tools is None


def test_a_list_form_root_carrying_the_opening_makes_it_not_unique(tmp_path):
    launched(tmp_path)
    listed = forms.row('user', 9.5, forms.NEW, uuid='opening-list', parentUuid=None, promptId='listed',
                       message=dict(role='user', content=[{'type': 'text', 'text': OPENING}]))
    rows = prefix() + opening_rows() + [listed]
    assert reading(tmp_path, rows).verdict == ('opening not unique', None)


@pytest.mark.parametrize('stale', ['root', 'queue'])
def test_a_stale_time_after_an_input_of_this_launch_cannot_move_the_cut_past_it(tmp_path, stale):
    launched(tmp_path)
    person = forms.typed(8.5, 'person-prompt', 'A person typed this.')
    late = (forms.typed(7.9, 'stale-prompt', 'An old prompt placed later.') if stale == 'root'
            else forms.queue('enqueue', 7.9, content='an old queued line'))
    read = reading(tmp_path, prefix() + [person, late] + opening_rows())
    assert read.verdict == ('activity out of order at the launch', None)
    assert read.state.pending_tools is None


def write_lines(tmp_path, rows, raw_at):
    """The record with one unreadable physical line before row RAW_AT."""
    path = forms.record_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(entry) for entry in rows]
    lines.insert(raw_at, '{"type": "attachment", "unfinished')
    path.write_text(''.join(line + '\n' for line in lines))
    return path


@pytest.mark.parametrize('where', ['before-root', 'after-root', 'after-event', 'before-request'])
def test_no_unread_line_bridges_the_proof(tmp_path, where):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    line = event_line(rows)
    root = next(index for index, entry in enumerate(rows) if entry.get('uuid') == 'opening-root')
    raw_at = {'before-root': root, 'after-root': root + 1, 'after-event': line, 'before-request': len(rows) - 1}[where]
    path = write_lines(tmp_path, rows, raw_at)
    verdict, bound = claude.restart_opening_verdict(path)
    assert verdict != 'bound' and bound is None
    assert claude.state(path).pending_tools is None
    assert claude.inputs(path).skipped, 'held'


def test_the_tail_may_carry_earlier_history_before_the_opening_and_its_own_context_after(tmp_path):
    launched(tmp_path)
    rows = prefix() + opening_rows()
    rows[-1]['tail'] = ['8' * 64, '0' * 64, '1' * 64, '2' * 64]
    assert_bound(tmp_path, rows)
