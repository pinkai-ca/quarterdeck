"""A requested fresh start can read past its own same-response inbox watch (generated Claude rows only)."""
from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import delivery_hold, door, handoff_refresh, inbox_watch, post, trusted_files
from quarterdeck.harness import claude
from tests.contract import test_claude_own_watch as forms
from tests.contract.test_claude_watch_absorbed_mid_turn import worked_on
from tests.unit.test_claude_bottom_line import MODE, drawn


def receipt(name, at, parent, *, tool='Bash', prompt='prompt-refresh'):
    call_id = f'toolu_{name}'
    # No QD invocation or success wording is required. Both payloads are opaque to the native gate.
    arguments = (dict(command="printf arbitrary; printf 'more output'") if tool == 'Bash'
                 else dict(file_path='/synthetic/context'))
    call = forms.tool(at - 1, forms.NEW, call_id, tool, **arguments)
    call.update(uuid=f'{name}-call', parentUuid=parent)
    call['message']['id'] = f'response-{name}'
    result = forms.row('user', at + 1, forms.NEW, uuid=f'{name}-result', parentUuid=call['uuid'],
                       sourceToolAssistantUUID=call['uuid'], promptId=prompt, message=dict(
                           role='user', content=[dict(type='tool_result', tool_use_id=call_id,
                                                      content='Arbitrary text\nDifferent from stdout', is_error=False)]))
    if tool == 'Bash':
        result['toolUseResult'] = dict(stdout='Unrelated line\nMore arbitrary output', stderr='',
                                       interrupted=False, isImage=False, noOutputExpected=False)
    return [call, result]


@pytest.fixture
def refresh(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    here = forms.AT
    name = 'quill'
    launch = SimpleNamespace(version=forms.NEW, pane='%3456', pid=3456, at=forms.stamp(-5), pool='synthetic')
    trusted = trusted_files.path(runtime, name, trusted_files.LAUNCH)
    trusted.parent.mkdir(parents=True)
    trusted.write_text(json.dumps(dict(vars(launch), harness='claude')))
    monkeypatch.setattr(post, 'now', lambda: here - timedelta(seconds=1))
    order = store.new('order', 'operator', name, handoff_refresh.request_text(True), subject=handoff_refresh.SUBJECT)
    monkeypatch.setattr(post, 'now', lambda: here - timedelta(milliseconds=500))
    attempt = attempts.open(order, name, launch.pane, launch.pid, launch.at)
    attempts.close(attempt, 'delivered')
    monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=3))
    handoff = store.new('order', name, name, 'synthetic handoff', re=order.id)
    monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=6))
    statement = '\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE)
    report = store.new('report', name, post.SHIP, f'Handoff: {handoff.id}\n{statement}', re=order.id)
    monkeypatch.setattr(post, 'now', lambda: here + timedelta(seconds=20))

    command = str(runtime / 'bin' / 'qd')
    given = forms.typed(0, 'prompt-refresh', post.typed([order]).rstrip('\n'))
    given.update(uuid='prompt-refresh', parentUuid=None)
    rows = [given, *receipt('handoff', 3, given['uuid']), *receipt('report', 6, 'handoff-result', tool='Read')]
    _, watch_call, watch_ack, _ = forms.started_watch()
    watch_call.update(timestamp=forms.stamp(8), parentUuid='report-result')
    watch_call['message']['content'][0]['input']['command'] = f'{command} inbox --wait'
    watch_ack.update(timestamp=forms.stamp(9), uuid='watch-result', promptId='prompt-refresh')
    final = forms.row('assistant', 10, forms.NEW, parentUuid='watch-result', uuid='refresh-answer',
                      message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done')]))
    duration = forms.row('system', 11, forms.NEW, parentUuid='refresh-answer', uuid='refresh-duration',
                         subtype='turn_duration', durationMs=11000)
    rows += [watch_call, watch_ack, final, duration]
    source = inbox_watch.launch(runtime, name)
    token, pid = 'a' * 32, 197
    marker = post.watch_file(runtime, name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    inbox_watch.generation_path(runtime, name).write_text(token + '\n')
    text = f'{pid} {forms.stamp(8.5)}\n'
    evidence = inbox_watch._generation_evidence(name, token, source, text, '732')
    unoffered = inbox_watch.unoffered_path(runtime, token)
    unoffered.write_text(json.dumps(dict(evidence, previous=launch.at)))
    record = forms.record(tmp_path, rows)
    seat = SimpleNamespace(name=name, ship=SimpleNamespace(runtime=runtime), spec=SimpleNamespace(refresh=True),
                           tmux=None, session=SimpleNamespace(human=True), harness=claude.ClaudeHarness(), is_up=True,
                           launched=lambda: launch, record=lambda: record, newest_handoff=lambda *_: handoff)
    service = SimpleNamespace(runtime=runtime, attempts=attempts)
    monkeypatch.setattr(door.Door, 'screen', lambda _: SimpleNamespace(working=False))

    def run(form='armed', *, edit=lambda _: None, offered=False, missing_registration=False, delivery=False,
            unknown_tools=False, footer=' · 1 shell · ↓ to manage', alone=True, request_bound=True, held=False,
            watched_request=False, wrong_binding=False, advertised=True, wrong_origin=False, unknown_waiting=False,
            ordinary=False):
        if not ordinary:
            monkeypatch.setattr(seat.harness, 'closed_for_refresh', lambda *_: None)
        if advertised:
            advertised_handoff = replace(handoff, body='Another handoff body') if wrong_origin else handoff
            assert delivery_hold.arm(runtime, store, advertised_handoff, order, owner='refresh', operator='operator',
                                     now=forms.AT + timedelta(seconds=3))
        if not request_bound:
            attempts._write(replace(attempt, result='delivered', launched_at=forms.stamp(-10)))
        if held:
            from quarterdeck import write_bound
            bound = write_bound.path(runtime, name)
            bound.parent.mkdir(parents=True, exist_ok=True)
            bound.touch()
        if unknown_tools or unknown_waiting:
            native_read = seat.harness.read

            def unknown(record):
                state, turns = native_read(record)
                if unknown_waiting:
                    state = replace(state, queued=None, queue_error='unreadable earlier waiting input')
                if unknown_tools:
                    state = replace(state, pending_tools=None)
                return state, turns

            monkeypatch.setattr(seat.harness, 'read', unknown)
        if unknown_tools:
            monkeypatch.setattr(door.Door, 'screen', lambda _: drawn(MODE + footer))
            monkeypatch.setattr(inbox_watch, 'alone', lambda _: alone)
        if form == 'closed':
            del rows[5:7]
            rows[5]['parentUuid'] = 'report-result'
        else:
            marker.write_text(text)
            inbox_watch.proof_path(runtime, name).write_text(json.dumps(dict(
                version=1, generation=token, watch=text, stamp=inbox_watch.stamp(marker), launch=source[2],
                process_start='732')))
            processes = {pid: (launch.pid, '732'), launch.pid: (1, '733')}
            monkeypatch.setattr(inbox_watch, 'process', processes.get)
        if form == 'completed':
            rows.append(forms.queue('enqueue', 12, content=forms.completed_notice()))
            monkeypatch.setattr(inbox_watch, 'process', lambda _: None)
        if offered:
            inbox_watch.begin_attempt(runtime, token)
        if missing_registration:
            inbox_watch.generation_path(runtime, name).unlink()
        if delivery:
            later = store.new('order', 'operator', name, 'synthetic later delivery')
            attempts.close(attempts.open(later, name, None, None, None), 'watch')
        if watched_request:
            attempts._write(replace(attempt, result='withheld'))
            prior_generation = 'b' * 32
            registered = f'298 {forms.stamp(-2.9)}\n'
            prior = inbox_watch._generation_evidence(name, prior_generation, source, registered, '733')
            prior['previous'] = launch.at
            inbox_watch.unoffered_path(runtime, prior_generation).write_text(json.dumps(prior))
            with monkeypatch.context() as timing:
                timing.setattr(post, 'now', lambda: here - timedelta(milliseconds=500))
                sent = attempts.open(order, name, None, None, None, watch_generation=prior_generation)
                attempts.close(sent, 'watch', watch_print=dict(
                    generation=prior_generation, batch=inbox_watch.batch_digest([sent.path.name]),
                    size=80, sha256='f' * 64))
            bound = claude.claude_watch.bindings_path(record)
            bound.mkdir(parents=True, exist_ok=True)
            (bound / f'{prior_generation}.json').write_text(json.dumps(dict(
                prior, format=1, call=forms.CALL if not wrong_binding else 'toolu_OtherGeneration',
                task=forms.TASK, called_at=forms.stamp(-3), acknowledged_at=forms.stamp(-2.75))))
            opening = forms.started_watch()
            if watched_request == 'absorbed':
                body = worked_on()[:-2]
                prompt = 'prompt-busy'
                body[0]['uuid'] = prompt
                body[2]['parentUuid'] = prompt
                body[3]['parentUuid'] = body[2]['uuid']
                body[-1]['attachment']['timestamp'] = forms.stamp(-.2)
                moments = (-.8, -.2, .1, .2, .5, .6, -.2)
            else:
                body = forms.standalone_watch_callback()[:-2]
                prompt = 'prompt-callback'
                moments = (-.25, -.1, 0, .25)
            opening += body
            for row, seconds in zip(opening, (-4, -3, -2.75, -2, *moments), strict=True):
                row['timestamp'] = forms.stamp(seconds)
            for row in rows[1:]:
                if row.get('promptId') == 'prompt-refresh':
                    row['promptId'] = prompt
            rows[1]['parentUuid'] = opening[-1]['uuid']
            rows[:1] = opening
        edit(rows)
        forms.record(tmp_path, rows)
        return handoff_refresh.check(service, seat, order.id, store), handoff

    return run


@pytest.mark.parametrize('form', ['armed', 'closed'])
def test_the_native_handoff_counts_without_stdout_or_command_matching(refresh, form):
    actual, handoff = refresh(form)
    assert actual == (handoff, None)


def test_multiple_same_response_calls_each_own_a_result(refresh):
    def parallel(rows):
        call, result = receipt('parallel', 3, rows[1]['uuid'], tool='Read')
        call['timestamp'] = forms.stamp(2.5)
        call['message']['id'] = rows[1]['message']['id']
        result['timestamp'] = forms.stamp(4.5)
        rows[3]['parentUuid'] = result['uuid']
        rows[1:3] = [rows[1], call, rows[2], result]

    actual, handoff = refresh(edit=parallel)
    assert actual == (handoff, None)


def test_an_ordinary_native_close_can_end_in_thinking_without_a_wording_requirement(refresh):
    def thinking(rows):
        rows[-2]['message']['content'] = [dict(type='thinking', thinking='Synthetic')]

    actual, handoff = refresh('closed', edit=thinking)
    assert actual == (handoff, None)


@pytest.mark.parametrize('form', ['closed', 'armed'])
def test_queue_input_already_waiting_before_the_handoff_can_still_wait(refresh, form):
    actual, handoff = refresh(form, edit=lambda rows: rows.insert(1, forms.queue('enqueue', 1, content='Earlier')))
    assert actual == (handoff, None)


@pytest.mark.parametrize('form', ['closed', 'armed'])
def test_a_later_queue_operation_refuses_on_the_native_fallback(refresh, form):
    (actual, reason), _ = refresh(form, edit=lambda rows: rows.append(forms.queue('enqueue', 12, content='Later')))
    assert actual is None and 'queue operation' in reason


def test_a_completed_watch_notice_is_also_a_queue_operation(refresh):
    (actual, reason), _ = refresh('completed')
    assert actual is None and 'queue operation' in reason


def test_offered_watch_does_not_count_even_without_a_recorded_callback(refresh):
    (actual, reason), _ = refresh(offered=True)
    assert actual is None and 'unoffered registration' in reason


def test_a_watch_without_the_current_registration_does_not_count(refresh):
    (actual, reason), _ = refresh(missing_registration=True)
    assert actual is None and 'unoffered registration' in reason


def test_a_later_ship_attempt_refuses_even_without_a_native_input(refresh):
    (actual, reason), _ = refresh(delivery=True)
    assert actual is None and 'ship delivered or queued input after the handoff' in reason


def test_exact_current_launch_request_delivery_is_required(refresh):
    (actual, reason), _ = refresh(request_bound=False)
    assert actual is None and 'request is not proved taken on this launch' in reason


def test_a_lifecycle_write_hold_still_refuses(refresh):
    (actual, reason), _ = refresh(held=True)
    assert actual is None and 'write bound' in reason


def change_response(rows):
    rows[4]['promptId'] = 'another-prompt'


def orphan_result(rows):
    rows[4]['message']['content'][0]['tool_use_id'] = 'toolu_Orphan'


def duplicate_result(rows):
    duplicate = dict(rows[4], uuid='duplicate-native-result')
    rows.insert(5, duplicate)


def another_turn(rows):
    rows.insert(5, forms.row('user', 7.5, forms.NEW, uuid='next-input', parentUuid='report-result',
                             message=dict(role='user', content='new input')))


def reminder_after_handoff(rows):
    rows.insert(-1, forms.row('user', 10.5, forms.NEW, uuid='system-reminder', parentUuid='refresh-answer',
                              isMeta=True, message=dict(role='user', content='<system-reminder>Native</system-reminder>')))


def wrong_end(rows):
    rows[-1]['parentUuid'] = 'report-result'


def other_shell(rows):
    rows[5]['message']['content'][0]['input']['command'] = 'sleep 30'


@pytest.mark.parametrize(('edit', 'reason'), [
    (change_response, 'wrong-turn or orphan'),
    (orphan_result, 'wrong-turn or orphan'),
    (duplicate_result, 'duplicate, wrong-turn or orphan'),
    (another_turn, 'non-tool-result user row'),
    (reminder_after_handoff, 'non-tool-result user row'),
    (wrong_end, 'unclassified or unlinked'),
    (other_shell, 'tools are open or cannot all be read'),
])
def test_native_mismatches_and_other_work_hold(refresh, edit, reason):
    (actual, why), _ = refresh(edit=edit)
    assert actual is None and reason in why


@pytest.mark.parametrize('position', [2, 4, 5, 6, 7, 9])
@pytest.mark.parametrize('row', [None, {'type': 'unknown-native-form'}])
def test_every_physical_row_in_and_after_the_handoff_turn_is_classified(refresh, position, row):
    (actual, reason), _ = refresh(edit=lambda rows: rows.insert(position, row))
    assert actual is None and ('physical row' in reason or 'later turn or unclassified' in reason)


def test_unknown_tools_need_the_measured_single_watch_and_its_process(refresh):
    actual, handoff = refresh(unknown_tools=True)
    assert actual == (handoff, None)


def test_unknown_tools_can_be_proved_with_unresolved_earlier_waiting_input(refresh):
    actual, handoff = refresh(unknown_tools=True, unknown_waiting=True)
    assert actual == (handoff, None)


def test_unresolved_earlier_waiting_input_still_needs_the_own_watch_process(refresh):
    (actual, reason), _ = refresh(unknown_tools=True, unknown_waiting=True, alone=False)
    assert actual is None and 'not proved to be its inbox watch alone' in reason


@pytest.mark.parametrize(('footer', 'alone'), [
    (' (shift+tab to cycle)', True),
    (' · 1 shell · ↓ to manage', False),
    (' · 2 shells · ↓ to manage', True),
])
def test_other_screens_or_processes_do_not_settle_unknown_tools(refresh, footer, alone):
    (actual, reason), _ = refresh(unknown_tools=True, footer=footer, alone=alone)
    assert actual is None and 'unproved tool state' in reason


def test_an_accepted_watch_request_joins_its_retained_generation_and_native_callback(refresh):
    actual, handoff = refresh('closed', watched_request=True)
    assert actual == (handoff, None)


def test_an_accepted_generation_for_a_different_call_does_not_bind_the_request(refresh):
    (actual, reason), _ = refresh('closed', watched_request=True, wrong_binding=True)
    assert actual is None and 'request is not proved taken on this launch' in reason


@pytest.mark.parametrize(('options', 'reason'), [
    (dict(advertised=False), 'no durable posting-launch proof'),
    (dict(wrong_origin=True), 'bound to another handoff or launch'),
])
def test_the_canonical_handoff_needs_its_exact_posting_launch(refresh, options, reason):
    (actual, why), _ = refresh('closed', **options)
    assert actual is None and reason in why


@pytest.mark.parametrize(('skew', 'valid'), [(0.001, True), (0.002, False)])
def test_deferred_tools_attachment_keeps_only_its_measured_assistant_child(refresh, skew, valid):
    def link_deferred(rows):
        call = rows[1]
        deferred = forms.row('attachment', 2 + skew, forms.NEW, uuid='deferred',
                             parentUuid=call['parentUuid'], attachment=dict(
                                 type='deferred_tools_record', entries=[], toolInputCopies=[{}]))
        call['parentUuid'] = deferred['uuid']
        rows.insert(1, deferred)

    actual, handoff = refresh('closed', edit=link_deferred)
    if valid:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'unclassified or unlinked' in actual[1]


@pytest.mark.parametrize('wrong_binding', [False, True])
def test_an_absorbed_request_needs_its_own_generation_in_the_same_turn(refresh, wrong_binding):
    actual, handoff = refresh('closed', watched_request='absorbed', wrong_binding=wrong_binding)
    if wrong_binding:
        assert actual[0] is None and 'request is not proved taken on this launch' in actual[1]
    else:
        assert actual == (handoff, None)


@pytest.mark.parametrize('form', ['closed', 'armed'])
def test_waiting_input_of_unknown_text_does_not_reopen_the_queue_check(refresh, form):
    actual, handoff = refresh(form, unknown_waiting=True)
    assert actual == (handoff, None)


@pytest.mark.parametrize('fault', [None, 'unknown-field', 'wrong-parent'])
def test_linked_remote_session_context_is_bookkeeping_only_in_the_measured_envelope(refresh, fault):
    def remote_context(rows):
        call = rows[1]
        context = forms.row('attachment', 1, forms.NEW, uuid='remote-context',
                            parentUuid='wrong-parent' if fault == 'wrong-parent' else call['parentUuid'],
                            attachment=dict(type='remote_session_change', url='synthetic', commit=None, pr=None,
                                            sendUserFileHint=False, managedCommit=None, managedPr=None))
        if fault == 'unknown-field':
            context['attachment']['unknown'] = True
        call['parentUuid'] = context['uuid']
        rows.insert(1, context)

    actual, handoff = refresh('closed', edit=remote_context)
    if fault is None:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'physical row' in actual[1]


@pytest.mark.parametrize('fault', [None, 'wrong-session', 'bad-hash', 'extra-key', 'after-end'])
def test_only_the_measured_api_request_shape_is_inert_in_the_open_turn(refresh, fault):
    def capture_shape(rows):
        shape = dict(type='api-request-shape', sessionId=forms.SESSION, timestamp=forms.stamp(1),
                     version=forms.NEW, shapeHash='e' * 64, shape={'opaque': 'synthetic'})
        if fault == 'wrong-session':
            shape['sessionId'] = 'unjoined'
        elif fault == 'bad-hash':
            shape['shapeHash'] = 'unproved'
        elif fault == 'extra-key':
            shape['unknown'] = True
        rows.insert(len(rows) if fault == 'after-end' else 1, shape)

    actual, handoff = refresh('closed', edit=capture_shape)
    if fault is None:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and ('unclassified' in actual[1] or 'later turn' in actual[1])


@pytest.mark.parametrize('payload', ['Synthetic provider message', [{'type': 'text', 'text': 'Synthetic'}]])
def test_root_api_request_blobs_keep_the_provider_message_opaque(refresh, payload):
    def capture_blob(rows):
        rows.insert(1, dict(type='api-request-blob', sessionId=forms.SESSION, hash='b' * 64,
                            message=dict(role='user', content=payload)))

    actual, handoff = refresh('closed', edit=capture_blob)
    assert actual == (handoff, None)


def test_a_foreign_agent_blob_is_not_root_bookkeeping(refresh):
    def capture_blob(rows):
        rows.insert(1, dict(type='api-request-blob', sessionId=forms.SESSION, hash='b' * 64,
                            agentId='unjoined', message=dict(role='user', content='Synthetic')))

    (actual, reason), _ = refresh('closed', edit=capture_blob)
    assert actual is None and 'physical row' in reason


@pytest.mark.parametrize(('entries', 'optional', 'valid'), [
    ([{}], {}, True),
    ([], {'nameOnlyAnnouncements': ['Synthetic']}, True),
    ([], {'strippedReferences': [{}], 'toolInputCopies': [{}]}, True),
    ([], {}, False),
    ([{}], {'nameOnlyAnnouncements': []}, False),
    ([{}], {'anotherList': [{}]}, False),
])
def test_native_deferred_tools_writer_shape_has_only_its_nonempty_lists(refresh, entries, optional, valid):
    def attach(rows):
        call = rows[1]
        rows.insert(1, forms.row('attachment', 1.5, forms.NEW, uuid='deferred', parentUuid=call['parentUuid'],
                                 attachment=dict(type='deferred_tools_record', entries=entries, **optional)))
        call['parentUuid'] = 'deferred'

    actual, handoff = refresh('closed', edit=attach)
    if valid:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'physical row' in actual[1]


_AUTO_MODE = dict(type='auto_mode', autoModeConsentFlow=False, finishExposedWork=True,
                  bashFirst=False, steerOnly=False, bypass=False)


@pytest.mark.parametrize(('attachment', 'later', 'valid'), [
    (dict(type='silent_turn_reminder', text='Opaque synthetic reminder'), False, True),
    (dict(type='silent_turn_reminder', text='Opaque synthetic reminder'), True, True),
    (dict(type='silent_turn_reminder', text='Opaque synthetic reminder', extra=True), False, False),
    (_AUTO_MODE, False, True),
    (dict(_AUTO_MODE, bashFirst=True, bashFirstSteer=True), False, True),
    (dict(_AUTO_MODE, bashFirstSteer=True), False, False),
    (dict(_AUTO_MODE, steerOnly='not a Boolean'), False, False),
    (_AUTO_MODE, True, False),
])
def test_only_measured_linked_reminder_and_pre_handoff_auto_mode_contexts_count(refresh, attachment, later, valid):
    def context(rows):
        index = 3 if later else 1
        native = forms.row('attachment', 4.5 if later else 1, forms.NEW, uuid='early-context',
                           parentUuid=rows[index]['parentUuid'], attachment=attachment)
        rows[index]['parentUuid'] = native['uuid']
        rows.insert(index, native)

    actual, handoff = refresh('closed', edit=context)
    if valid:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'physical row' in actual[1]


@pytest.mark.parametrize('fault', [None, 'forward', 'later-message', 'message', 'snapshot', 'keys'])
def test_file_history_writer_records_require_the_joined_message_and_opaque_snapshot_id(refresh, fault):
    def history(rows):
        identifier = 'prompt-refresh'
        snapshot = dict(type='file-history-snapshot', messageId=identifier, isSnapshotUpdate=False,
                        snapshot=dict(messageId=identifier, trackedFileBackups={}, timestamp=forms.stamp(1)))
        delta = dict(type='file-history-delta', messageId='handoff-call', snapshotMessageId='opaque-native-snapshot-id',
                     trackingPath='Opaque synthetic path', backup={'opaque': True}, timestamp=forms.stamp(2.5))
        if fault == 'message':
            delta['messageId'] = 'other-message'
        elif fault == 'later-message':
            delta['messageId'] = 'report-call'
        elif fault == 'snapshot':
            delta['snapshotMessageId'] = 'invalid native id'
        elif fault == 'keys':
            delta['extra'] = True
        rows.insert(1, snapshot)
        rows.insert(2 if fault == 'forward' else 3, delta)

    actual, handoff = refresh('closed', edit=history)
    if fault in (None, 'forward'):
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'physical file-history row' in actual[1]


@pytest.mark.parametrize(('reread', 'later', 'valid'), [
    (None, False, True),
    (dict(timestamp=1, contentHash='opaque', contentLength=2, isPartialView=False), False, True),
    (dict(contentHash='opaque', contentLength=2), False, False),
    (None, True, False),
])
def test_the_edited_file_context_is_linked_before_the_handoff_with_opaque_fields(refresh, reread, later, valid):
    def attach(rows):
        index = 3 if later else 1
        value = dict(type='edited_text_file', filename='Opaque path', snippet='Opaque text')
        if reread is not None:
            value['rereadEntry'] = reread
        native = forms.row('attachment', 4.5 if later else 1, forms.NEW, uuid='edit-context',
                           parentUuid=rows[index]['parentUuid'], attachment=value)
        rows[index]['parentUuid'] = native['uuid']
        rows.insert(index, native)

    actual, handoff = refresh('closed', edit=attach)
    if valid:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and 'physical row' in actual[1]


def test_a_linked_reminder_attachment_does_not_cover_a_later_user_reminder(refresh):
    def reminder(rows):
        leaf, end = rows[-2:]
        attachment = forms.row('attachment', 10.2, forms.NEW, uuid='reminder-context',
                               parentUuid=leaf['uuid'], attachment=dict(type='silent_turn_reminder', text='Opaque'))
        user = forms.row('user', 10.4, forms.NEW, uuid='real-reminder', parentUuid=attachment['uuid'],
                         isMeta=True, message=dict(role='user', content='<system-reminder>Native</system-reminder>'))
        end['parentUuid'] = user['uuid']
        rows[-1:-1] = [attachment, user]

    (actual, reason), _ = refresh('closed', edit=reminder)
    assert actual is None and 'non-tool-result user row' in reason


@pytest.mark.parametrize(('variant', 'valid'), [
    ('base', True), ('optional-cost', True), ('wrong-session', False), ('unexpected-clock', False),
    ('wrong-counter-type', False), ('before-end', False),
])
def test_cost_state_is_exact_same_session_post_end_bookkeeping(refresh, variant, valid):
    def cost(rows):
        state = dict(type='cost-state', sessionId=forms.SESSION, totalCostUSD=0,
                     totalAPIDuration=1, totalAPIDurationWithoutRetries=1, totalToolDuration=1,
                     totalLinesAdded=0, totalLinesRemoved=0, totalDuration=2, startTime=3,
                     modelUsage={'synthetic': {}}, hasUnknownModelCost=False)
        if variant == 'optional-cost':
            state['modelCallCostUSD'] = 0.5
        elif variant == 'wrong-session':
            state['sessionId'] = 'unjoined'
        elif variant == 'unexpected-clock':
            state['timestamp'] = forms.stamp(12)
        elif variant == 'wrong-counter-type':
            state['totalDuration'] = True
        rows.insert(len(rows) - 1 if variant == 'before-end' else len(rows), state)

    actual, handoff = refresh('closed', edit=cost)
    if valid:
        assert actual == (handoff, None)
    else:
        assert actual[0] is None and ('physical row' in actual[1] or 'later turn' in actual[1])


def ordinary_reminder(rows):
    leaf, duration = rows[-2:]
    reminder = forms.row('user', 10.2, forms.NEW, uuid='linked-program-reminder', parentUuid=leaf['uuid'],
                         isMeta=True, message=dict(role='user', content='<system-reminder>Synthetic</system-reminder>'))
    reply = forms.row('assistant', 10.5, forms.NEW, uuid='answer-to-reminder', parentUuid=reminder['uuid'],
                      message=dict(role='assistant', stop_reason='end_turn',
                                   content=[dict(type='text', text='Synthetic answer')]))
    duration['parentUuid'] = reply['uuid']
    rows[-1:-1] = [reminder, reply]


def test_an_ordinary_linked_close_with_its_reminder_precedes_native_refresh_proof(refresh, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('a proved ordinary close must not invoke the native turn proof')

    monkeypatch.setattr(claude.ClaudeHarness, 'refresh_handoff_turn', unexpected)
    actual, handoff = refresh('closed', ordinary=True, advertised=False, edit=ordinary_reminder)
    assert actual == (handoff, None)


def test_the_same_user_row_refuses_when_the_ordinary_close_is_unavailable(refresh):
    (actual, reason), _ = refresh('closed', edit=ordinary_reminder)
    assert actual is None and 'non-tool-result user row' in reason


def test_a_proved_stale_ordinary_close_does_not_try_the_fallback(refresh, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('an ordinary stale-turn refusal must not invoke the alternate proof')

    def next_turn(rows):
        root = forms.typed(13, 'new-prompt', 'Synthetic later personal input')
        root.update(uuid='new-prompt', parentUuid=rows[-1]['uuid'])
        answer = forms.row('assistant', 14, forms.NEW, uuid='new-answer', parentUuid=root['uuid'],
                           message=dict(role='assistant', stop_reason='end_turn',
                                        content=[dict(type='text', text='Synthetic later answer')]))
        end = forms.row('system', 15, forms.NEW, uuid='new-end', parentUuid=answer['uuid'],
                        subtype='turn_duration', durationMs=2000)
        rows.extend([root, answer, end])

    monkeypatch.setattr(claude.ClaudeHarness, 'refresh_handoff_turn', unexpected)
    (actual, reason), _ = refresh('closed', ordinary=True, edit=next_turn)
    assert actual is None and reason == handoff_refresh.STALE_HANDOFF


def test_an_ordinary_later_input_refusal_preserves_its_reason(refresh, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('the ordinary later-input refusal must not invoke the alternate proof')

    captured = []
    expected = 'its handoff is stale: the record shows the person typed after it'

    def later(*args):
        captured.append(args)
        return expected

    monkeypatch.setattr(claude.ClaudeHarness, 'refresh_handoff_turn', unexpected)
    monkeypatch.setattr(handoff_refresh, '_later_input', later)
    (actual, reason), _ = refresh('closed', ordinary=True)
    assert actual is None and len(captured) == 1 and reason == expected


def test_ordinary_close_keeps_its_existing_delivery_evidence_check(refresh):
    actual, handoff = refresh('closed', ordinary=True, delivery=True)
    assert actual == (handoff, None)


def test_an_ordinary_close_with_a_named_lifecycle_hold_still_refuses(refresh):
    (actual, reason), _ = refresh('closed', ordinary=True, held=True)
    assert actual is None and 'write bound' in reason
