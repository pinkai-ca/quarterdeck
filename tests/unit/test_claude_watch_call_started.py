"""A 2.1.358 watch callback turn whose Bash call the program first records as a tool start (call-started).

Generated records only. The measured 2.1.331 inbox watch and its dequeued callback (test_claude_own_watch,
test_claude_watch_parallel_calls) are relabelled: every 2.1.331 row is given the bound release, and nothing else
changes. They are read under a binding that admits the audited gates. Each start is in the measured 2.1.358 form,
dated before its tool call. The reader's own call_started decides. A start it takes is no link in the watch turn's
lineage and does not break it. Any other start breaks the lineage as before. Every case beside a negative one reads
its control, the same turn without the start, as proved."""
from copy import deepcopy
import uuid

import pytest

from quarterdeck.harness import claude, claude_background, claude_eligibility
from tests.contract import test_claude_own_watch as own

VERSION = '2.1.358'
PROMPT = 'prompt-callback'
POST, ARM, OTHER = 'toolu_SyntheticPost', own.CALL, 'toolu_SyntheticOther'
COMMAND = 'qd post report --to ship Synthetic.'
GATES = frozenset(claude_eligibility.GATES) - {'remote-resume', 'remote-wake', *claude_eligibility.HELD_GATES}


def binding(version=VERSION):
    return claude_eligibility.Binding(version, '0' * 64, GATES)


def start(second, *, call=POST, name='Bash', command=COMMAND, **change):
    """The measured 2.1.358 tool start: eight keys, no uuid, parent or version; both of its row ids generated."""
    row = dict(type='call-started', sessionId=own.SESSION, timestamp=own.stamp(second), toolUseId=call, name=name,
               input=dict(command=command, description='Report'), promptUuid=str(uuid.UUID(int=1)),
               lastRowUuid=str(uuid.UUID(int=2)))
    row.update(change)
    return row


def post_call(second):
    return own.row('assistant', second, own.NEW, uuid='call-post', parentUuid='callback-context', message=dict(
        id='message-post', role='assistant', stop_reason='tool_use',
        content=[dict(type='tool_use', id=POST, name='Bash', input=dict(command=COMMAND, description='Report'))]))


def post_result(second):
    return own.row('user', second, own.NEW, uuid='result-post', parentUuid='call-post', promptId=PROMPT,
                   sourceToolAssistantUUID='call-post', message=dict(role='user', content=[
                       dict(type='tool_result', tool_use_id=POST, content='Posted.', is_error=False)]))


def relabel(rows, version):
    rows = deepcopy(rows)
    for entry in rows:
        if entry.get('version') == claude_background.LINKED_VERSION:
            entry['version'] = version
    return rows


def turn(*, notice=None, arm_notice=None, version=VERSION):
    """The armed watch, then its dequeued callback turn: one Bash post, its result, the answer and the duration row.
    NOTICE is put just before the post's call, ARM_NOTICE just before the watch's own arm call."""
    prefix, delivery = own.started_watch(), own.standalone_watch_callback()
    callback_rows, final, ending = delivery[:-2], delivery[-2], delivery[-1]
    final.update(parentUuid='result-post', timestamp=own.stamp(4.8))
    final['message']['id'] = 'message-answer'
    ending.update(parentUuid=final['uuid'])
    rows = relabel(prefix + callback_rows + [post_call(4.2), post_result(4.4), final, ending], version)
    if notice is not None:
        rows.insert(next(i for i, entry in enumerate(rows) if entry.get('uuid') == 'call-post'), notice)
    if arm_notice is not None:
        rows.insert(next(i for i, entry in enumerate(rows) if entry.get('uuid') == 'watch-call'), arm_notice)
    return rows


def reading(tmp_path, rows, version=VERSION):
    path = own.record(tmp_path, rows)
    state, turns = claude.read_bound(path, binding(version))
    return path, state, turns


def proved(tmp_path, rows, version=VERSION):
    """The callback turn closed, owned by its own input, with an end the record states."""
    _, state, _ = reading(tmp_path, rows, version)
    assert state.turn_open is False and state.input_id == PROMPT
    ending = state.completed_turns[-1]
    return ending.started == state.last_input_at and ending.timed


def test_a_turn_without_a_start_is_proved_as_before(tmp_path):
    assert proved(tmp_path, turn())


def same_accounting(state, turns, control, control_turns):
    """The start accounts for nothing: the turns, the completed turns and the tools read as without it."""
    assert turns == control_turns
    assert (state.turn_open, state.input_id, state.last_input_at, state.pending_tools, state.queue_error,
            state.completed_turns) == (control.turn_open, control.input_id, control.last_input_at,
                                       control.pending_tools, control.queue_error, control.completed_turns)


def test_a_bash_post_with_its_accepted_start_proves_the_close(tmp_path):
    rows = turn(notice=start(4.18))
    path, state, turns = reading(tmp_path, rows)
    assert proved(tmp_path / 'again', rows)
    same_accounting(state, turns, *reading(tmp_path / 'control', turn())[1:])
    assert state.pending_tools == ()
    reader = claude._Reader(path, binding=binding())
    assert POST in reader.started_calls  # the reader itself took the start
    assert claude.read_bound(own.record(tmp_path / 'cold', rows), binding())[1] == turns


def test_the_r5_shape_two_ends_and_the_start_inside_the_watch_turn(tmp_path):
    """The opening turn arms the watch with its own start and rests; the callback turn posts with its start."""
    rows = turn(notice=start(4.18), arm_notice=start(0.5, call=ARM, command='qd inbox --wait',
                                                     promptUuid=str(uuid.UUID(int=3)),
                                                     lastRowUuid=str(uuid.UUID(int=4))))
    _, state, turns = reading(tmp_path, rows)
    assert len(turns) == 2 and sum(row.get('subtype') == 'turn_duration' for row in rows) == 2
    assert proved(tmp_path / 'again', rows)
    same_accounting(state, turns, *reading(tmp_path / 'control', turn())[1:])
    assert state.pending_tools == ()


@pytest.mark.parametrize('change', [
    dict(extra=True), dict(version=VERSION), dict(uuid=str(uuid.UUID(int=5))), dict(isSidechain=False),
    dict(timestamp='bad'), dict(timestamp=1), dict(toolUseId='other'), dict(name=''), dict(name='?'), dict(input=[]),
    dict(promptUuid='invalid'), dict(lastRowUuid=None),
], ids=lambda change: next(iter(change)))
def test_a_malformed_start_still_breaks_the_lineage(tmp_path, change):
    assert proved(tmp_path / 'control', turn())
    assert not proved(tmp_path, turn(notice=start(4.18, **change)))


@pytest.mark.parametrize('key', ['sessionId', 'timestamp', 'toolUseId', 'name', 'input', 'promptUuid', 'lastRowUuid'])
def test_a_start_missing_a_key_still_breaks_the_lineage(tmp_path, key):
    notice = start(4.18)
    del notice[key]
    assert not proved(tmp_path, turn(notice=notice))


def test_a_start_of_another_session_still_breaks_the_lineage(tmp_path):
    assert proved(tmp_path / 'control', turn())
    assert not proved(tmp_path, turn(notice=start(4.18, sessionId='synthetic-session-other')))


def test_a_repeated_start_is_refused_and_still_breaks_the_lineage(tmp_path):
    rows = turn(notice=start(4.18))
    rows.insert(rows.index(next(entry for entry in rows if entry.get('uuid') == 'call-post')), start(4.19))
    assert not proved(tmp_path, rows)


def test_a_start_after_its_own_call_is_refused_and_still_breaks_the_lineage(tmp_path):
    rows = turn()
    rows.insert(rows.index(next(entry for entry in rows if entry.get('uuid') == 'result-post')), start(4.3))
    assert not proved(tmp_path, rows)


@pytest.mark.parametrize('version', ['2.1.357', '2.1.359'])
def test_another_release_bound_alike_still_breaks_on_a_start(tmp_path, version):
    """The start takes its release from the open turn's 2.1.358 root alone: on any other bound release it is refused."""
    assert proved(tmp_path / 'control', turn(version=version), version)
    assert not proved(tmp_path, turn(notice=start(4.18), version=version), version)


def test_an_accepted_start_that_no_call_matches_keeps_the_tools_unknown(tmp_path):
    """Transparent to the lineage, never a match: the start of another id is still owed its own call at the end."""
    rows = turn(notice=start(4.18, call=OTHER))
    _, state, _ = reading(tmp_path, rows)
    assert proved(tmp_path / 'again', rows)
    assert state.pending_tools is None


def test_an_accepted_start_whose_call_names_another_tool_keeps_the_tools_unknown(tmp_path):
    rows = turn(notice=start(4.18, name='Write'))
    _, state, _ = reading(tmp_path, rows)
    assert state.pending_tools is None
