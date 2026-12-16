"""A person's seat at its compaction mark is asked for its handoff, its handoff turn is proved and its start applied,
on the rows a normal Claude Code 2.1.331 handoff turn carries (generated rows only; no row of a real seat is copied).

Three rows, measured in one handoff turn, in this order, before the handoff:
- the program's note of thinking it dropped (attachment thinking_drop), linked into the turn like any context;
- a plain data-flow row of the seat's own sent response beside its memory write of 42 (_data_flow_sent_pair's
  memory form), written when the seat updates its notes;
- a completed tool call's hook message (attachment hook_system_message), linked by its own toolUseID to exactly one
  earlier call of the same turn, whose one result directly precedes it; hookEvent PostToolUse and hookName naming
  that call's tool. Its text is never read.
Each is admitted only in that measured place and form. Every typing hold, every Remote Control join, every queue
reading and the receipt check are as before: a record whose receipt reader still skips an older row stays held at
the ship's delivery check, in its own words.
"""
from contextlib import nullcontext
import dataclasses
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import (auto_refresh, compaction, delivery_hold, door, handoff_refresh, inbox_watch, person_quiet,
                         post, relaunch_intent, trusted_files)
from quarterdeck.harness import claude
from tests.contract import test_claude_own_watch as forms
from tests.unit.test_refresh_own_watch import receipt, refresh  # noqa: F401 (fixture)

from .test_claude_quiet_flagged_bookkeeping import READ_EVENT

EVENT = 'event_00000000-0000-4000-8000-{:012d}'
MEMORY_42 = ('synthetic_memory_' * 3)[:42]
MEMORY_55 = ('synthetic_memory_' * 4)[:55]
ENVELOPE = dict(cwd='/synthetic/workspace', dataFlowOn=True, entrypoint='cli', gitBranch='',
                session_id=forms.SESSION, slug='synthetic-slug', userType='external')
WALK_REFUSAL = 'unclassified physical row in the handoff turn'
DELIVERY_UNREAD = 'its ship delivery evidence cannot be read'


def linked_attachment(seconds, uuid, parent, value, **changes):
    """A linked attachment in the measured envelope: the eight keys every linked row has and its seven others."""
    row = forms.row('attachment', seconds, forms.NEW, uuid=uuid, parentUuid=parent, attachment=value, **ENVELOPE)
    row.update(changes)
    return row


def thinking_drop(seconds=0.2, parent='prompt-refresh', uuid='thinking-drop', **changes):
    value = dict(type='thinking_drop', blockHashes=['synthetichash1'],
                 clientChange=dict(baseline='synthe', callNumber=2, firstChangedMessageIndex=1, kinds='synthetic'),
                 firstReportForThreadInProcess=False, model='synthetic-model',
                 newlyDropped=dict(blockCount=1, first=dict(blockIndex=0, messageIndex=1),
                                   last=dict(blockIndex=0, messageIndex=1), reason='synthetic_reason',
                                   reasonCounts=dict(synthetic_reason=1), turnCount=1),
                 querySource='synthetic_source', requestId='req_synthetic', thinkingBlocksSent=1,
                 thinkingTurnsSent=1)
    value.update(changes)
    return linked_attachment(seconds, uuid, parent, value)


def sent_response(**changes):
    return dict(dict(listed=[], mark_sent_by=forms.SESSION, response_id='msg_SyntheticNotes'), **changes)


def memory_write(length_id=MEMORY_42):
    return dict(event_id=EVENT.format(42), touched=dict(action='write', kind='memory', id=length_id))


def notes_update(*items, **changes):
    row = dict(type='data-flow-records', v=1, sessionId=forms.SESSION,
               records=list(items) or [sent_response(), memory_write()])
    row.update(changes)
    return row


def hook(seconds=1.7, parent='notesB-result', call='toolu_notesB', tool='Read', **changes):
    value = dict(type='hook_system_message', content='Synthetic hook output', hookEvent='PostToolUse',
                 hookName=f'PostToolUse:{tool}', toolUseID=call)
    value.update(changes)
    return linked_attachment(seconds, 'hook-message', parent, value)


def call_and_result(name, call_at, result_at, parent, tool='Read'):
    call, result = receipt(name, 0, parent, tool=tool)
    call['timestamp'], result['timestamp'] = forms.stamp(call_at), forms.stamp(result_at)
    return [call, result]


def tonight(rows, *, drop=True, update=True, hook_row=True):
    """Before the handoff call, in the measured order: the thinking note, a first call, the notes update, a second
    call, and its hook message right after its result. ROWS is the refresh fixture's closed handoff turn."""
    given = rows[0]
    inserted, parent = [], given['uuid']
    if drop:
        inserted.append(thinking_drop(parent=parent))
        parent = 'thinking-drop'
    inserted += call_and_result('notesA', 0.4, 0.8, parent)
    if update:
        inserted.append(notes_update())
    inserted += call_and_result('notesB', 1.2, 1.6, 'notesA-result')
    parent = 'notesB-result'
    if hook_row:
        inserted.append(hook())
        parent = 'hook-message'
    rows[1]['parentUuid'] = parent
    rows[1:1] = inserted


def refused(result):
    (actual, why), _ = result
    assert actual is None
    return why


# The three rows, in the walk

def test_tonights_three_rows_in_sequence_are_proved_in_the_handoff_turn(refresh):
    actual, handoff = refresh('closed', edit=tonight)
    assert actual == (handoff, None)


@pytest.mark.parametrize('alone', ['drop', 'update', 'hook'])
def test_each_measured_row_alone_is_proved(refresh, alone):
    actual, handoff = refresh('closed', edit=lambda rows: tonight(
        rows, drop=alone == 'drop', update=alone == 'update', hook_row=alone == 'hook'))
    assert actual == (handoff, None)


def without(mapping, key):
    return {name: value for name, value in mapping.items() if name != key}


def edit_hook(change):
    def edit(rows):
        tonight(rows)
        index = next(i for i, row in enumerate(rows) if row.get('uuid') == 'hook-message')
        change(rows, index)
    return edit


def replace_hook(**fields):
    def change(rows, index):
        rows[index]['attachment'].update(fields)
    return change


def hook_after_handoff(rows, index):
    del rows[index]
    rows[index]['parentUuid'] = 'notesB-result'
    result = next(i for i, row in enumerate(rows) if row.get('uuid') == 'report-result')
    late = hook(7.5, 'report-result', 'toolu_report', 'Read')
    rows[result + 1]['parentUuid'] = late['uuid']
    rows.insert(result + 1, late)


def hook_missing(key):
    def change(rows, index):
        rows[index]['attachment'] = without(rows[index]['attachment'], key)
    return change


def hook_envelope_missing(key):
    def change(rows, index):
        rows[index] = without(rows[index], key)
    return change


def hook_earlier_turn_call(rows, index):
    given = forms.typed(-30, 'prompt-earlier', 'Synthetic earlier input')
    given.update(uuid='earlier-input', parentUuid=None)
    call, result = receipt('earlier', -28, 'earlier-input', tool='Read', prompt='prompt-earlier')
    answer = forms.row('assistant', -26, forms.NEW, uuid='earlier-answer', parentUuid=result['uuid'],
                       message=dict(role='assistant', id='response-earlier-end', stop_reason='end_turn',
                                    content=[dict(type='text', text='Synthetic answer')]))
    duration = forms.row('system', -25, forms.NEW, uuid='earlier-duration', parentUuid='earlier-answer',
                         subtype='turn_duration', durationMs=5000)
    rows[index]['attachment'].update(toolUseID='toolu_earlier')
    rows[0:0] = [given, call, result, answer, duration]


def hook_two_calls(rows, index):
    second = next(i for i, row in enumerate(rows) if row.get('uuid') == 'notesB-call')
    rows[second]['message']['content'].append(dict(rows[second]['message']['content'][0]))


def hook_not_after_its_result(rows, index):
    note = thinking_drop(1.65, 'notesB-result', uuid='thinking-drop-second')
    rows[index]['parentUuid'] = note['uuid']
    rows.insert(index, note)


def hook_for_the_first_call(rows, index):
    rows[index]['attachment'].update(toolUseID='toolu_notesA')


@pytest.mark.parametrize('change', [
    hook_after_handoff,
    replace_hook(extra=True),
    hook_missing('content'),
    hook_missing('toolUseID'),
    replace_hook(toolUseID='toolu_Nomatch'),
    hook_earlier_turn_call,
    hook_two_calls,
    hook_for_the_first_call,
    hook_not_after_its_result,
    replace_hook(hookEvent='UserPromptSubmit', hookName='UserPromptSubmit:Read'),
    replace_hook(hookEvent='PreToolUse', hookName='PreToolUse:Read'),
    replace_hook(hookName='PostToolUse:Bash'),
    replace_hook(hookName='PostToolUse'),
    replace_hook(content=['Synthetic']),
    replace_hook(toolUseID=None),
    lambda rows, index: rows[index].update(parentUuid='notesA-result'),
    lambda rows, index: rows[index].update(extra=True),
    hook_envelope_missing('slug'),
    lambda rows, index: rows[index].update(isMeta=True),
    lambda rows, index: rows[index].update(version='2.1.330'),
], ids=lambda change: getattr(change, '__name__', 'edit'))
def test_every_other_hook_message_is_refused(refresh, change):
    why = refused(refresh('closed', edit=edit_hook(change)))
    assert any(words in why for words in ('physical row', 'duplicate', 'another turn', 'later turn'))


def edit_drop(change):
    def edit(rows):
        tonight(rows, update=False, hook_row=False)
        index = next(i for i, row in enumerate(rows) if row.get('uuid') == 'thinking-drop')
        change(rows, index)
    return edit


def replace_drop(**fields):
    def change(rows, index):
        rows[index]['attachment'].update(fields)
    return change


def drop_after_handoff(rows, index):
    rows[index + 1]['parentUuid'] = rows[index]['parentUuid']
    del rows[index]
    result = next(i for i, row in enumerate(rows) if row.get('uuid') == 'handoff-result')
    late = thinking_drop(4.5, 'handoff-result')
    rows[result + 1]['parentUuid'] = late['uuid']
    rows.insert(result + 1, late)


def drop_missing(key):
    def change(rows, index):
        rows[index]['attachment'] = without(rows[index]['attachment'], key)
    return change


def drop_dropped(**fields):
    def change(rows, index):
        rows[index]['attachment']['newlyDropped'].update(fields)
    return change


@pytest.mark.parametrize('change', [
    drop_after_handoff,
    lambda rows, index: rows[index].update(parentUuid='unlinked'),
    replace_drop(extra=True),
    drop_missing('requestId'),
    drop_missing('newlyDropped'),
    replace_drop(firstReportForThreadInProcess='false'),
    replace_drop(thinkingBlocksSent=-1),
    replace_drop(thinkingTurnsSent=True),
    replace_drop(blockHashes=[]),
    replace_drop(clientChange=dict(baseline='synthe', callNumber=2, firstChangedMessageIndex=1)),
    drop_dropped(reasonCounts=dict(other_reason=1)),
    drop_dropped(reasonCounts=dict(synthetic_reason=1, other_reason=1)),
    drop_dropped(first=dict(blockIndex=0)),
    lambda rows, index: rows[index].update(extra=True),
    lambda rows, index: rows[index].update(isMeta=True),
    lambda rows, index: rows[index].update(version='2.1.330'),
], ids=lambda change: getattr(change, '__name__', 'edit'))
def test_every_other_thinking_note_is_refused(refresh, change):
    why = refused(refresh('closed', edit=edit_drop(change)))
    assert 'physical row' in why or 'later turn' in why


def edit_update(row=None, *, after_handoff=False):
    def edit(rows):
        tonight(rows, drop=False, hook_row=False)
        index = next(i for i, item in enumerate(rows) if item.get('type') == 'data-flow-records')
        update = rows.pop(index)
        if after_handoff:
            index = next(i for i, item in enumerate(rows) if item.get('uuid') == 'handoff-result') + 1
        rows.insert(index, row if row is not None else update)
    return edit


@pytest.mark.parametrize('row', [
    notes_update(sent_response(), dict(tool_name='Read', event_id=READ_EVENT)),  # the pair's Read form
    notes_update(sent_response(), memory_write(MEMORY_55)),
    notes_update(sent_response(mark_sent_by='another-session'), memory_write()),
    notes_update(sent_response(listed=['msg_Synthetic2'], extra=True), memory_write()),
    notes_update(memory_write()),
    notes_update(sent_response(), memory_write(), memory_write()),
    notes_update(sent_response(), memory_write(), sessionId='another-session'),
    notes_update(sent_response(), memory_write(), snapshot=True),
    notes_update(sent_response(), memory_write(), timestamp=forms.stamp(1)),
    notes_update(sent_response(), dict(memory_write(), touched=dict(action='read', kind='memory', id=MEMORY_42))),
], ids=['read-form', 'memory-55', 'not-sent-by-it', 'other-response', 'no-response', 'two-writes',
        'another-session', 'snapshot', 'dated', 'memory-read'])
def test_every_other_notes_update_is_refused(refresh, row):
    why = refused(refresh('closed', edit=edit_update(row)))
    assert 'physical row' in why or 'later turn' in why


def test_the_notes_update_after_the_handoff_is_refused(refresh):
    why = refused(refresh('closed', edit=edit_update(after_handoff=True)))
    assert 'physical row' in why or 'later turn' in why


# What the three rows never cover

def with_tonight(extra, position_of):
    def edit(rows):
        tonight(rows)
        rows.insert(position_of(rows), extra)
    return edit


def after(uuid):
    return lambda rows: next(i for i, row in enumerate(rows) if row.get('uuid') == uuid) + 1


REQUEST_UNBOUND = ('The native fallback refused because the request is not proved taken on this launch '
                   'before the handoff')
TYPED_REFUSAL = 'The native fallback refused because non-tool-result user row in the handoff turn or its tail'


@pytest.fixture
def fallback(monkeypatch):
    """The fallback's two steps, as refresh_handoff_turn takes them: the request root first, then the walk."""
    seen = SimpleNamespace(roots=[], walks=[], find_root=claude._refresh_request_root)
    walk = claude._refresh_native_turn

    def root(*args):
        seen.roots.append((args, result := seen.find_root(*args)))
        return result

    def walked(*args, **kwargs):
        seen.walks.append(result := walk(*args, **kwargs))
        return result

    monkeypatch.setattr(claude, '_refresh_request_root', root)
    monkeypatch.setattr(claude, '_refresh_native_turn', walked)
    return seen


def latest_root_input(snapshot, session, handoff_at):
    """The row _refresh_request_root binds the request to: the latest dated root input at or before the handoff that
    is not a tool's result (its own selection, by its own helpers)."""
    return [row for _, row in snapshot.rows
            if row.get('type') == 'user' and (at := claude._refresh_root_at(row, session)) is not None
            and at <= handoff_at and row.get('isMeta', False) is False
            and not any(block.get('type') == 'tool_result' for block in claude._refresh_blocks(row, 'user'))][-1]


def test_typed_input_before_the_handoff_unbinds_the_request_before_any_row_is_walked(refresh, fallback):
    # The fallback binds the request to the latest root input before the handoff, and walks only from a root so
    # bound. Typing before the handoff is that latest root and is not the request, so the proof ends there, before
    # the walk and its own typing hold are reached.
    typed = forms.row('user', 1.65, forms.NEW, uuid='typed-input', parentUuid='notesB-result',
                      message=dict(role='user', content='Synthetic typed input'))
    why = refused(refresh('closed', edit=with_tonight(typed, after('notesB-result'))))
    assert why.endswith(REQUEST_UNBOUND), why
    (args, result), = fallback.roots
    snapshot, record, _, handoff_at = args[:4]
    assert result is None and fallback.walks == []
    assert latest_root_input(snapshot, record.stem, handoff_at)['uuid'] == 'typed-input'
    # Everything else is valid: without that one row the same search binds the request to its own root.
    rows = [(line, row) for line, row in snapshot.rows if row.get('uuid') != 'typed-input']
    index, _ = fallback.find_root(dataclasses.replace(snapshot, rows=rows, readers={}, inputs={}), *args[1:])
    assert rows[index][1]['uuid'] == 'prompt-refresh'


def test_typed_input_after_the_handoff_is_the_walks_own_hold(refresh, fallback):
    def edit(rows):
        tonight(rows)
        index = after('handoff-result')(rows)
        rows[index]['parentUuid'] = 'typed-later'  # the report's call follows the typing: nothing else is out of place
        rows.insert(index, forms.row('user', 4.5, forms.NEW, uuid='typed-later', parentUuid='handoff-result',
                                     message=dict(role='user', content='Synthetic typed input')))

    why = refused(refresh('closed', edit=edit))
    assert why.endswith(TYPED_REFUSAL), why
    (args, result), = fallback.roots
    assert result is not None and args[0].rows[result[0]][1]['uuid'] == 'prompt-refresh'
    assert fallback.walks == [(None, 'non-tool-result user row in the handoff turn or its tail')]


@pytest.mark.parametrize('content', ['Synthetic queued input', None])
def test_possible_input_in_the_tail_still_refuses(refresh, content):
    fields = {} if content is None else dict(content=content)
    queued = forms.queue('enqueue', 12, **fields)
    why = refused(refresh('closed', edit=lambda rows: (tonight(rows), rows.append(queued))))
    assert 'queue operation' in why


def test_an_unjoined_remote_input_before_the_handoff_still_refuses(refresh):
    mixed = dict(type='data-flow-records', sessionId=forms.SESSION, v=1, records=[
        dict(tool_name='RemoteControlInput', event_id=EVENT.format(5)), dict(response_id='msg_Synthetic')])
    why = refused(refresh('closed', edit=with_tonight(mixed, after('notesB-result'))))
    assert why.endswith(claude.MIXED_REMOTE_INPUT)


@pytest.mark.parametrize('value', [
    dict(type='unmeasured_synthetic_note'),
    dict(type='hook_additional_context', content='Synthetic', hookEvent='PostToolUse', hookName='PostToolUse:Read',
         toolUseID='toolu_notesB'),
])
def test_an_unknown_form_still_refuses(refresh, value):
    note = linked_attachment(1.65, 'unknown-note', 'notesB-result', value)

    def edit(rows):
        tonight(rows, hook_row=False)
        index = after('notesB-result')(rows)
        rows[index]['parentUuid'] = note['uuid']
        rows.insert(index, note)

    why = refused(refresh('closed', edit=edit))
    assert WALK_REFUSAL in why


def test_its_start_is_applied_with_the_three_rows(refresh):
    answer, use, staged, _, _, _ = refresh('closed', edit=tonight, act_as='synthetic-desk')
    assert answer.startswith('quill started fresh') and staged
    assert use['phase'] != 'refused'


# Tonight's case, end to end: asked at 2/2, its handoff turn proved, its start applied, or held at the receipt check

def plain_marked_read():
    return dict(type='data-flow-records', v=1, sessionId=forms.SESSION,
                records=[dict(tool_name='Read', event_id=READ_EVENT, no_message=True)])


def restating_snapshot():
    return dict(type='data-flow-records', v=1, sessionId=forms.SESSION, snapshot=True, records=[
        dict(response_id='msg_Synthetic1', mark_sent_by=forms.SESSION, listed=[]),
        dict(event_id=EVENT.format(55), touched=dict(action='write', kind='memory', id=MEMORY_55)),
        dict(tool_name='RemoteControlLinked', event_id=EVENT.format(90)),
        dict(tool_name='Read', tool_use_id='toolu_synthetic1'),
        dict(tool_name='Read', event_id=READ_EVENT, no_message=True)])


def earlier_conversation():
    """The person's last input half an hour before the request, then the program's plain marked Read row, read as
    bookkeeping, and the compaction snapshot that restates it."""
    given = forms.typed(-1800, 'prompt-earlier', 'Synthetic earlier input')
    given.update(uuid='earlier-input', parentUuid=None)
    answer = forms.row('assistant', -1799, forms.NEW, uuid='earlier-answer', parentUuid='earlier-input',
                       message=dict(role='assistant', id='response-earlier', stop_reason='end_turn',
                                    content=[dict(type='text', text='Synthetic answer')]))
    duration = forms.row('system', -1798, forms.NEW, uuid='earlier-duration', parentUuid='earlier-answer',
                         subtype='turn_duration', durationMs=2000)
    return [given, answer, duration, plain_marked_read(), restating_snapshot()]


@pytest.fixture
def person(tmp_path, monkeypatch):
    """A person's seat set for refresh, at its mark of 2, with the refresh fixture's request turn evidence."""
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    here, name = forms.AT, 'quill'
    launch = SimpleNamespace(version=forms.NEW, pane='%3456', pid=3456, at=forms.stamp(-5), pool='synthetic')
    trusted = trusted_files.path(runtime, name, trusted_files.LAUNCH)
    trusted.parent.mkdir(parents=True)
    trusted.write_text(json.dumps(dict(vars(launch), harness='claude')))
    earlier = earlier_conversation()
    record = forms.record(tmp_path, earlier)
    seat = SimpleNamespace(name=name, ship=SimpleNamespace(runtime=runtime, operator='operator'), tmux=None,
                           spec=SimpleNamespace(refresh=True, up=True, fresh_after_compactions=2, role='media'),
                           session=SimpleNamespace(human=True), harness=claude.ClaudeHarness(), is_up=True,
                           trusted=trusted.parent, launched=lambda: launch, record=lambda: record)
    monkeypatch.setattr(door.Door, 'screen', lambda _: SimpleNamespace(working=False))
    world = SimpleNamespace(seat=seat, store=store, attempts=attempts, record=record, earlier=earlier,
                            tmp_path=tmp_path,
                            service=SimpleNamespace(runtime=runtime, attempts=attempts))

    def ask():
        """The compactions duty's look at the mark: the quiet reading kept, then the ship's own request."""
        forms.record(tmp_path, world.earlier)
        now = here - timedelta(seconds=1)
        monkeypatch.setattr(post, 'now', lambda: now)
        world.quiet = person_quiet.observe(seat, now)
        world.data = dict(compaction.new(), count=2, generation='a' * 32,
                          source_launch=dict(pid=launch.pid, at=launch.at),
                          source=dict(record=str(record), harness='claude', conversation=forms.SESSION), reason='')
        world.act = auto_refresh.step(seat, world.data, None, now=now, store=store)
        requests = world.data['auto']['requests']
        if not requests:
            return None
        order = store.get(requests[-1]['id'])
        housekeeping(order)
        return order

    def housekeeping(order):
        """The step saved its request as an intent and published it; until the journal's own housekeeping runs, that
        intent holds a refresh. Then the duty's next pass under the seat's admission: load, recover, save."""
        intent = order.to_json()
        assert world.data['auto']['requests'][-1]['message'] == intent
        assert compaction.load(runtime, name)['intents'] == [intent]
        assert handoff_refresh.compaction_hold(runtime, name) == 'its compaction record holds unfinished work'
        with post.admission(runtime, name):
            journal = compaction.load(runtime, name)
            compaction.recover(runtime, journal, name)
            compaction.save(runtime, name, journal)
        assert compaction.load(runtime, name)['intents'] == []
        assert (store.dir / f'{order.id}.json').read_text() == intent  # the same immutable request, published once
        assert handoff_refresh.compaction_hold(runtime, name) is None

    def answer(order, *, ordinary, edit=tonight):
        """The request delivered, the seat's handoff turn with the measured rows, its handoff and report."""
        monkeypatch.setattr(post, 'now', lambda: here - timedelta(milliseconds=500))
        attempts.close(attempts.open(order, name, launch.pane, launch.pid, launch.at), 'delivered')
        monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=3))
        handoff = store.new('order', name, name, 'synthetic handoff', re=order.id)
        monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=6))
        statement = '\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE)
        store.new('report', name, post.SHIP, f'Handoff: {handoff.id}\n{statement}', re=order.id)
        monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=20))
        given = forms.typed(0, 'prompt-refresh', post.typed([order]).rstrip('\n'))
        given.update(uuid='prompt-refresh', parentUuid=None)
        rows = [given, *receipt('handoff', 3, given['uuid']), *receipt('report', 6, 'handoff-result', tool='Read')]
        final = forms.row('assistant', 10, forms.NEW, parentUuid='report-result', uuid='refresh-answer',
                          message=dict(role='assistant', stop_reason='end_turn',
                                       content=[dict(type='text', text='Done')]))
        duration = forms.row('system', 11, forms.NEW, parentUuid='refresh-answer', uuid='refresh-duration',
                             subtype='turn_duration', durationMs=11000)
        rows += [final, duration]
        edit(rows)
        forms.record(tmp_path, [*world.earlier, *rows])
        source = inbox_watch.launch(runtime, name)
        token = 'a' * 32
        post.watch_file(runtime, name).parent.mkdir(parents=True, exist_ok=True)
        inbox_watch.generation_path(runtime, name).write_text(token + '\n')
        evidence = inbox_watch._generation_evidence(name, token, source, f'197 {forms.stamp(8.5)}\n', '732')
        inbox_watch.unoffered_path(runtime, token).write_text(json.dumps(dict(evidence, previous=launch.at)))
        assert delivery_hold.arm(runtime, store, handoff, order, owner='refresh', operator='operator',
                                 now=here + timedelta(seconds=3))
        seat.newest_handoff = lambda *_: handoff
        if not ordinary:
            monkeypatch.setattr(seat.harness, 'closed_for_refresh', lambda *_: None)
        assert handoff_refresh.compaction_hold(runtime, name) is None  # the handoff and report leave it clear
        return handoff

    def act(order):
        seat.ship.seats = {'synthetic-desk': SimpleNamespace(role='desk')}
        staged = []
        seat._fresh = lambda: staged.append(()) or 'Synthetic start'
        monkeypatch.setattr(relaunch_intent, 'section', lambda *_args, **_kwargs: nullcontext())
        reply = handoff_refresh._claimed(world.service, seat, store, 'synthetic-desk', name, order.id, 'asked')
        use, = handoff_refresh.records(runtime)
        return reply, use, staged

    world.ask, world.answer, world.act_on = ask, answer, act
    return world


def test_at_the_mark_the_person_is_asked_past_the_restated_marked_read(person):
    order = person.ask()
    assert person.quiet.get('reason') is None and person.quiet.get('at') == forms.stamp(-1800)
    assert person.act == ('publish', None) and order is not None
    assert (order.sender, order.to, order.subject) == (post.SHIP, 'quill', handoff_refresh.SUBJECT)
    assert order.body == handoff_refresh.request_text(True)


def test_tonights_case_with_its_ordinary_close_is_held_only_at_the_ships_delivery_check(person):
    order = person.ask()
    assert order is not None, person.data.get('reason')
    person.answer(order, ordinary=True)
    # Each mended reading passes: the quiet reading past the restated marked Read. The receipt reader still skips the
    # older plain marked Read row, so the ordinary path stops at the ship's delivery check, in its own words.
    assert claude.ClaudeHarness().person_inputs(person.record, ())
    assert any(item['line'] > 0 for item in claude.inputs(person.record).skipped)
    assert handoff_refresh.check(person.service, person.seat, order.id, person.store) == (None, DELIVERY_UNREAD)


def test_tonights_case_on_the_fallback_proves_all_three_rows_and_is_held_only_by_its_unread_tools(person):
    order = person.ask()
    assert order is not None, person.data.get('reason')
    person.answer(order, ordinary=False)
    actual, why = handoff_refresh.check(person.service, person.seat, order.id, person.store)
    # The walk proves the three rows; the main reader still cannot read the older plain marked Read row, so its
    # tools stay unproved and the start is not applied.
    assert actual is None and WALK_REFUSAL not in why and 'unlinked physical row' not in why
    assert 'The native fallback refused because its tools are open or cannot all be read' in why, why


def without_marked_rows(person):
    person.earlier[:] = [row for row in person.earlier if row.get('type') != 'data-flow-records']


@pytest.mark.parametrize('ordinary', [True, False])
def test_with_the_three_rows_and_clean_receipt_evidence_its_start_is_applied(person, ordinary):
    without_marked_rows(person)
    order = person.ask()
    assert order is not None, person.data.get('reason')
    person.answer(order, ordinary=ordinary)
    assert not any(item['line'] > 0 for item in claude.inputs(person.record).skipped)
    reply, use, staged = person.act_on(order)
    assert reply.startswith('quill started fresh'), reply
    assert staged and use['phase'] != 'refused'
