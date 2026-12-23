"""An Antigravity minimal check's first failed wait, explained on its failing row in fixed words.

Generated fixtures only: synthetic Antigravity records written by the shared shape helper, synthetic Screens, and
the real check.probe over a fake pane. No program, pane, network or home outside the test's folder is reached.
"""

import re
from types import SimpleNamespace as NS

import pytest

from quarterdeck import check, check_outcome, check_timeout, door as doormod, post
from quarterdeck.harness import antigravity_deadline, antigravity_record, capabilities
from quarterdeck.harness.antigravity import AntigravityHarness, LOGIN_QUESTION, SURVEY, TRUST_QUESTION
from quarterdeck.harness.types import Screen
from quarterdeck.harness.synthetic_record import now
from tests.antigravity_shapes import AntigravityShape, _pb_bytes, _pb_str, _pb_ts, _pb_uint
from .test_input_receipt import bind
from .test_pending_delivery import setup  # noqa: F401
from .test_screen_queue import CONFIRM

MODEL = 'gemini-3.8-flash-medium'
PAYLOAD = 'qd > order from ship · synthetic order · qd check minimal\nWrite the file SENTINEL-PATH containing one line'
SENTINELS = ('SENTINEL', 'synthetic order', 'gemini', 'Gemini', 'synthetic-check', '.db')


def opened(tmp_path, *, payload=PAYLOAD):
    shape = AntigravityShape(tmp_path / 'home', tmp_path, 'synthetic-check', MODEL)
    shape.begin('Synthetic opening brief', MODEL, 'medium')
    shape.end('Ready')
    if payload is not None:
        shape.begin(payload, MODEL, 'medium')
    return shape


def stage(shape, payload=PAYLOAD):
    return antigravity_deadline.record_stage(NS(record=lambda: shape.path), payload)


def planner_reply(shape, reply='SENTINEL-REPLY'):
    with shape._conn() as con:
        shape._planner_step(con, reply=reply)


# -- the record stage, on generated records --------------------------------------------------------

def test_the_original_shape_shows_only_the_confirmed_input(tmp_path):
    assert stage(opened(tmp_path)) == 'input-only'


def test_the_recheck_shape_shows_completed_tools_in_an_open_turn(tmp_path):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    assert stage(shape) == 'tool-completed'


def test_a_tool_step_in_error_is_not_a_completed_tool(tmp_path):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', True)
    assert stage(shape) == 'unknown'


@pytest.mark.parametrize('status', [6, 12, 4, 5])
def test_a_canceled_interrupted_or_otherwise_finished_tool_is_unknown(tmp_path, status):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    with shape._conn() as con:
        con.execute('UPDATE steps SET status = ? WHERE idx = ?', (status, shape.tool_idx))
    assert stage(shape) == 'unknown'


def test_a_tool_result_no_request_pairs_is_unknown(tmp_path):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    with shape._conn() as con:
        con.execute('DELETE FROM steps WHERE idx = ?', (shape.tool_idx - 1,))  # the planner step that asked for it
    assert stage(shape) == 'unknown'


@pytest.mark.parametrize('status', [8, 2, 6])
def test_an_incomplete_planner_reply_is_unknown(tmp_path, status):
    shape = opened(tmp_path)
    planner_reply(shape)
    with shape._conn() as con:
        con.execute('UPDATE steps SET status = ? WHERE idx = (SELECT MAX(idx) FROM steps)', (status,))
    assert stage(shape) == 'unknown'


def executor(shape, reason, through=None):
    with shape._conn() as con:
        last = con.execute('SELECT MAX(idx) FROM steps').fetchone()[0] if through is None else through
        data = _pb_uint(1, reason) + _pb_uint(2, 1) + _pb_uint(3, last) + _pb_str(9, shape.exec_id)
        con.execute('INSERT INTO executor_metadata VALUES (?, ?)', (shape._next_idx(con, 'executor_metadata'), data))


def test_an_executor_end_with_a_step_still_active_is_not_ended(tmp_path):
    shape = opened(tmp_path)
    shape.tool_start('SENTINEL-TOOL', 'SENTINEL-INPUT')
    executor(shape, 4)
    assert stage(shape) == 'unknown'


def test_a_canceled_executor_ends_even_an_active_step(tmp_path):
    shape = opened(tmp_path)
    shape.tool_start('SENTINEL-TOOL', 'SENTINEL-INPUT')
    executor(shape, 2)
    assert stage(shape) == 'ended'


@pytest.mark.parametrize('reason,through', [(5, None), (0, None), (4, 0)])
def test_an_execution_whose_end_the_reader_would_not_accept_is_unknown(tmp_path, reason, through):
    shape = opened(tmp_path)
    planner_reply(shape)
    executor(shape, reason, through)
    assert stage(shape) == 'unknown'


@pytest.mark.parametrize('second', [(5, None), (4, 0)], ids=['then-an-unknown-reason', 'then-a-short-boundary'])
def test_a_valid_executor_row_followed_by_one_the_reader_rejects_is_unknown(tmp_path, second):
    shape = opened(tmp_path)
    planner_reply(shape)
    executor(shape, 4)
    executor(shape, *second)
    assert stage(shape) == 'unknown'  # the reader keeps the last row: the earlier valid one cannot say ended


def test_the_last_executor_row_decides_as_in_the_reader(tmp_path):
    shape = opened(tmp_path)
    planner_reply(shape)
    executor(shape, 5)
    executor(shape, 4)
    assert stage(shape) == 'ended'


def test_the_input_taken_into_a_running_execution_is_not_its_turns_opening(tmp_path):
    shape = AntigravityShape(tmp_path / 'home', tmp_path, 'synthetic-check', MODEL)
    shape.begin('Synthetic opening brief', MODEL, 'medium')
    shape.consumed(PAYLOAD)  # the same execution as the opening: no turn of its own
    planner_reply(shape)
    assert stage(shape) == 'unknown'
    shape.end('SENTINEL-REPLY')
    assert stage(shape) == 'unknown'  # nor an end of its own


def planner_with_calls(shape, *calls):
    """One done planner step asking for the given calls, each by its id, in one step."""
    with shape._conn() as con:
        idx, stamp = shape._next_idx(con), now()
        meta = _pb_ts(1, stamp) + _pb_ts(6, stamp) + _pb_ts(8, stamp) + _pb_bytes(12, shape.exec_id.encode())
        requested = b''.join(_pb_bytes(7, _pb_str(1, call) + _pb_str(2, 'SENTINEL-TOOL')) for call in calls)
        con.execute('INSERT INTO steps VALUES (?, 15, 3, 0, ?, ?, ?)',
                    (idx, meta, b'', _pb_bytes(5, meta) + _pb_bytes(20, requested)))


def tool_result(shape, call, status=3):
    with shape._conn() as con:
        idx, stamp = shape._next_idx(con), now()
        meta = (_pb_ts(1, stamp) + _pb_bytes(4, _pb_str(1, call) + _pb_str(2, 'SENTINEL-TOOL')) + _pb_ts(8, stamp)
                + _pb_str(12, shape.exec_id))
        con.execute('INSERT INTO steps VALUES (?, 132, ?, 0, ?, ?, ?)', (idx, status, meta, b'', _pb_bytes(5, meta)))


def test_two_identical_calls_in_one_step_and_one_result_prove_nothing(tmp_path):
    shape = opened(tmp_path)
    planner_with_calls(shape, 'call_same', 'call_same')
    tool_result(shape, 'call_same')
    assert stage(shape) == 'unknown'


def test_two_distinct_calls_with_one_result_leave_a_tool_pending(tmp_path):
    shape = opened(tmp_path)
    planner_with_calls(shape, 'call_first', 'call_second')
    tool_result(shape, 'call_first')
    assert stage(shape) == 'tool-pending'
    tool_result(shape, 'call_second')
    assert stage(shape) == 'tool-completed'


def test_a_done_planner_step_without_a_call_or_a_readable_reply_is_not_a_reply(tmp_path):
    shape = opened(tmp_path)
    planner_reply(shape, reply='')
    assert stage(shape) == 'unknown'


def test_a_later_input_taken_into_the_turn_never_lets_it_read_ended(tmp_path):
    shape = opened(tmp_path)
    shape.tool_start('SENTINEL-TOOL', 'SENTINEL-INPUT')  # a tool still active
    shape.consumed('SENTINEL-OTHER')
    with shape._conn() as con:  # the taken input canceled, and the executor ended through it
        con.execute('UPDATE steps SET status = 6 WHERE idx = (SELECT MAX(idx) FROM steps)')
    executor(shape, 4)
    assert antigravity_record.state(shape.path).turn_open is True  # the reader keeps the turn open
    assert stage(shape) == 'unknown'


def test_a_done_tool_with_error_details_is_not_a_completed_tool(tmp_path):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    with shape._conn() as con:
        con.execute('UPDATE steps SET error_details = ? WHERE idx = ?', (_pb_str(1, 'SENTINEL-ERROR'), shape.tool_idx))
    assert stage(shape) == 'unknown'
    shape.end('SENTINEL-REPLY')
    assert antigravity_record.turns(shape.path)[-1].tools[-1].failed is True  # the reader reads it failed


def test_a_done_tool_whose_command_failed_is_not_a_completed_tool(tmp_path):
    shape = opened(tmp_path)
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', True)
    with shape._conn() as con:  # status done, its command's own outcome a failure
        con.execute('UPDATE steps SET status = 3 WHERE idx = ?', (shape.tool_idx,))
    assert stage(shape) == 'unknown'
    shape.end('SENTINEL-REPLY')
    assert antigravity_record.turns(shape.path)[-1].tools[-1].failed is True


def test_a_done_tool_without_proof_of_success_is_still_completed(tmp_path):
    shape = opened(tmp_path)
    planner_with_calls(shape, 'call_plain')
    tool_result(shape, 'call_plain')  # a done step with no result payload: neither failure nor success proved
    assert stage(shape) == 'tool-completed'
    shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)  # a command that exited 0
    assert stage(shape) == 'tool-completed'


def test_a_tool_still_running_is_pending(tmp_path):
    shape = opened(tmp_path)
    shape.tool_start('SENTINEL-TOOL', 'SENTINEL-INPUT')
    assert stage(shape) == 'tool-pending'


def test_a_planner_reply_without_a_tool(tmp_path):
    shape = opened(tmp_path)
    planner_reply(shape)
    assert stage(shape) == 'planner-reply'


@pytest.mark.parametrize('ending', ['end', 'abort'])
def test_an_ended_turn_is_named_ended_by_its_executor(tmp_path, ending):
    shape = opened(tmp_path)
    shape.end('SENTINEL-REPLY') if ending == 'end' else shape.abort()
    assert stage(shape) == 'ended'


def unknown_status(shape):
    planner_reply(shape)
    with shape._conn() as con:
        con.execute('UPDATE steps SET status = 99 WHERE idx = (SELECT MAX(idx) FROM steps)')


def test_an_absent_input_is_unknown(tmp_path):
    assert stage(opened(tmp_path), 'qd > an input never typed') == 'unknown'


@pytest.mark.parametrize('change', [
    lambda shape: shape.begin(PAYLOAD, MODEL, 'medium'),
    lambda shape: shape.consumed('SENTINEL-OTHER'),
    unknown_status,
    lambda shape: (shape.end('Done'), shape.begin('SENTINEL-NEWER', MODEL, 'medium')),
])
def test_a_step_the_classifier_cannot_place_is_unknown(tmp_path, change):
    shape = opened(tmp_path)
    change(shape)
    assert stage(shape) == 'unknown'


def test_no_record_an_unreadable_record_or_drift_is_unknown(tmp_path, monkeypatch):
    shape = opened(tmp_path)
    assert antigravity_deadline.record_stage(NS(record=lambda: None), PAYLOAD) == 'unknown'
    assert antigravity_deadline.record_stage(NS(record=lambda: tmp_path / 'absent.db'), PAYLOAD) == 'unknown'
    def refuse(record):
        raise OSError('SENTINEL-PATH')
    assert antigravity_deadline.record_stage(NS(record=refuse), PAYLOAD) == 'unknown'
    fingerprints = iter([('before',), ('moved',)])
    monkeypatch.setattr(antigravity_deadline, 'record_fingerprint', lambda record: next(fingerprints))
    assert stage(shape) == 'unknown'


# -- the screen class -----------------------------------------------------------------------------

def door_of(shown=None, *, raises=None, log=None):
    def capture():
        if log is not None:
            log.append('screen')
        if raises is not None:
            raise raises
        return shown
    return NS(screen=capture, harness=AntigravityHarness())


def screen(**fields):
    return Screen(**{**dict(text='SENTINEL-BOX', box=''), **fields})


@pytest.mark.parametrize('shown,kind', [
    (None, 'unreadable'),
    (screen(box='', working=True), 'working'),
    (screen(box=None, working=True), 'working'),
    (screen(box='', working=False), 'empty-idle'),
    (screen(box='SENTINEL-BOX', working=False), 'box-text'),
    (screen(box=None, interruption=LOGIN_QUESTION), 'question-login'),
    (screen(box=None, interruption=TRUST_QUESTION), 'question-trust'),
    (screen(box=None, interruption=SURVEY), 'known-prompt'),
    (screen(box=None, unknown='SENTINEL-CODE'), 'layout-unknown'),
    (screen(box=None, starting=True), 'starting'),
    (screen(box=None), 'no-box'),
    (screen(box='', fresh='SENTINEL-CODE'), 'unproved'),
])
def test_one_frame_is_classed_without_its_words(shown, kind):
    log = []
    assert check_timeout.screen_class(door_of(shown, log=log)) == kind and log == ['screen']
    assert 'SENTINEL' not in check_timeout.words('unknown', kind)


def test_the_real_antigravity_screen_classes_generated_frames():
    rule = '─' * 80
    def frame(working, box):
        return '\n'.join(['⣯ Generating...' if working else '', rule, '> ' + box, rule, '  Gemini 3.8 Flash · medium'])
    adapter = AntigravityHarness()
    assert check_timeout.screen_class(door_of(adapter.screen(frame(True, '')))) == 'working'
    assert check_timeout.screen_class(door_of(adapter.screen(frame(False, '')))) == 'empty-idle'
    assert check_timeout.screen_class(door_of(adapter.screen(frame(False, 'SENTINEL-BOX')))) == 'box-text'


@pytest.mark.parametrize('shown', [None, screen(box='', working=True)])
def test_the_account_question_helper_returns_before_touching_the_harness(shown):
    class Door:
        def screen(self):
            return shown

        @property
        def harness(self):
            raise AssertionError('the harness was read for a missing or uninterrupted frame')
    assert check.account_question(Door()) is None


def test_the_account_question_helper_still_reads_one_frame():
    log = []
    assert check.account_question(door_of(screen(box=None, interruption=LOGIN_QUESTION), log=log)) == 'account-login'
    assert check.account_question(door_of(screen(box='', working=True))) is None
    assert log == ['screen']


# -- once per check ------------------------------------------------------------------------------

def test_record_first_then_one_frame_and_never_again(tmp_path, monkeypatch):
    shape, log = opened(tmp_path), []
    query = antigravity_deadline._snapshot_query
    monkeypatch.setattr(antigravity_deadline, '_snapshot_query', lambda record: (log.append('record'), query(record))[1])
    diagnosis = check_timeout.Diagnosis(NS(record=lambda: shape.path), door_of(screen(working=True), log=log), PAYLOAD,
                                        antigravity_deadline.record_stage)
    assert diagnosis.at_deadline() == ' · at the deadline: record: only the confirmed input; screen: working sign shown'
    assert diagnosis.at_deadline() == ''
    assert log == ['record', 'screen']


def test_a_failed_reading_is_never_retried(tmp_path):
    log = []
    diagnosis = check_timeout.Diagnosis(NS(record=lambda: None), door_of(raises=RuntimeError('SENTINEL'), log=log),
                                        PAYLOAD, antigravity_deadline.record_stage)
    assert diagnosis.at_deadline() == ' · at the deadline: record: unknown; screen: unreadable'
    assert diagnosis.at_deadline() == '' and log == ['screen']


@pytest.mark.parametrize('name,minimal,expected', [('antigravity', True, True), ('antigravity', False, False),
                                                   ('codex', True, False), ('claude', True, False)])
def test_only_the_antigravity_minimal_check_is_diagnosed(name, minimal, expected):
    assert (check_timeout.reader_for(NS(harness=NS(name=name)), minimal) is not None) is expected


def test_only_the_antigravity_adapter_supplies_a_deadline_reading():
    from quarterdeck import harness
    assert capabilities.check_deadline_reader('antigravity') is antigravity_deadline.record_stage
    assert all(capabilities.check_deadline_reader(name) is None for name in harness.NAMES if name != 'antigravity')
    assert capabilities.check_deadline_reader(None) is None
    assert set(antigravity_deadline.STAGES) == set(check_timeout.STAGES)


@pytest.mark.parametrize('reading', [lambda seat, text: (_ for _ in ()).throw(RuntimeError('SENTINEL')),
                                     lambda seat, text: 'SENTINEL-STAGE', lambda seat, text: None],
                         ids=['raises', 'outside-the-stages', 'none'])
def test_the_generic_check_keeps_any_other_reading_unknown(reading):
    log = []
    diagnosis = check_timeout.Diagnosis(NS(), door_of(screen(box='', working=True), log=log), PAYLOAD, reading)
    assert diagnosis.at_deadline() == ' · at the deadline: record: unknown; screen: working sign shown'
    assert log == ['screen'] and diagnosis.at_deadline() == ''


# -- through the real probe, on generated Antigravity records -------------------------------------

def run_probe(setup, monkeypatch, *, after_input=(), minimal=True):  # noqa: F811
    """Waits, in order: the opening, the queued input, the report, the turn's end. Each failed predicate runs the
    next generated event; with none left, the wait returns at its deadline, as the real one would."""
    svc, original, live, _ = setup
    shape = AntigravityShape(original.home, svc.ship.workspace, 'synthetic-check', MODEL)
    shape.begin('Synthetic opening brief', MODEL, 'medium')
    seat = bind(svc, original, 'antigravity', shape.path)
    live.update(queue=None, working=True)
    monkeypatch.setattr(seat, 'up', lambda **kw: 'synthetic launch')
    log, window = [], []
    rule = '─' * 80

    def capture(*args, **kwargs):
        if window:
            log.append('screen')
        if live['queue'] is not None:
            return '\n'.join(['⣯ Running command...', f"▸ {live['queue'].splitlines()[0][:58]}... (alt+m to send immediately)",
                              rule, '> ', rule, '  Press up to edit queued messages  Gemini 3.8 Flash · medium'])
        return '\n'.join(['⣯ Running command...' if live['working'] else '', rule,
                          '> ' + live['box'].replace('\n', '\n  '), rule, '  Gemini 3.8 Flash · medium'])

    def keys(pane, key):
        assert key == 'Enter'
        live['submitted'] += 1
        live['queue'], live['box'] = live['box'], ''

    query = antigravity_deadline._snapshot_query

    def snapshot(record):
        if window:
            log.append('record')
        return query(record)

    monkeypatch.setattr(antigravity_deadline, '_snapshot_query', snapshot)
    monkeypatch.setattr(doormod.Door, 'confirm', lambda self, payload: CONFIRM(self, payload, seconds=0))
    monkeypatch.setattr(svc.tmux, 'capture', capture)
    monkeypatch.setattr(svc.tmux, 'keys', keys)

    def order():
        message, = [m for m in svc.store.all() if m.kind == 'order']
        return message

    def opening_ended():
        shape.end('Ready')
        live['working'] = False

    def take_input():
        shape.begin(post.typed([order()]), MODEL, 'medium')
        live.update(queue=None, working=True)

    context = NS(shape=shape, live=live, svc=svc, seat=seat, order=order)
    transitions = iter([opening_ended, take_input, *[(lambda step=step: step(context)) for step in after_input]])

    def wait(predicate, seconds):
        assert seconds > 0
        for _ in range(5):
            if value := predicate():
                return value
            event = next(transitions, None)
            if event is None:
                return None
            event()
        raise AssertionError('unexpected predicate loop')

    deadline = check_timeout.Diagnosis.at_deadline

    def watched(self):
        window.append(True)
        try:
            return deadline(self)
        finally:
            window.clear()
    monkeypatch.setattr(check_timeout.Diagnosis, 'at_deadline', watched)
    monkeypatch.setattr(check, 'wait_for', wait)
    result = check.probe(svc.ship, seat, [], minimal=minimal)
    return svc, live, result, log


def report_with_tools(context, end=False):
    message = context.order()
    match = re.search(r'Write the file (.+) containing exactly one line: (.+)\n', message.body)
    from pathlib import Path
    Path(match[1]).write_text(match[2] + '\n')
    context.shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    context.shape.tool('SENTINEL-TOOL', 'SENTINEL-INPUT', 'SENTINEL-OUTPUT', False)
    post.write_drop(context.svc.runtime, context.svc.store.prepare('report', context.seat.name, 'ship', 'written',
                                                                   re=message.id))
    if end:
        context.shape.end('SENTINEL-REPLY')
        context.live['working'] = False


def rows(result):
    return ({c.name: c for c in result}['task: the report closed the order'],
            {c.name: c for c in result}['record joined, the turn ended and read'])


def test_the_original_shape_explains_the_report_row_once(setup, monkeypatch):  # noqa: F811
    svc, live, result, log = run_probe(setup, monkeypatch)
    report, turn = rows(result)
    assert report.passed is False and report.reason == 'report'
    assert report.detail == ('no report within the patience · at the deadline: record: only the confirmed input; '
                             'screen: working sign shown')
    assert turn.passed is False and turn.reason == 'record' and 'at the deadline' not in turn.detail
    assert log == ['record', 'screen']  # one snapshot, then one frame, for the whole check
    assert live['submitted'] == live['pasted'] == 1 and len(svc.attempts.all()) == 1


def test_the_recheck_shape_explains_the_turn_row(setup, monkeypatch):  # noqa: F811
    svc, live, result, log = run_probe(setup, monkeypatch, after_input=[report_with_tools])
    report, turn = rows(result)
    assert report.passed is True and 'at the deadline' not in report.detail
    assert turn.passed is False and turn.reason == 'record'
    assert turn.detail.endswith(' · at the deadline: record: a tool completed; screen: working sign shown')
    assert log == ['record', 'screen']


def test_a_check_that_finishes_reads_nothing_more(setup, monkeypatch):  # noqa: F811
    svc, live, result, log = run_probe(setup, monkeypatch,
                                       after_input=[lambda context: report_with_tools(context, end=True)])
    report, turn = rows(result)
    assert report.passed is True and turn.passed is True
    assert not any('at the deadline' in (c.detail or '') for c in result)
    assert log == []


def test_the_full_check_is_not_diagnosed(setup, monkeypatch):  # noqa: F811
    svc, live, result, log = run_probe(setup, monkeypatch, minimal=False)
    assert not any('at the deadline' in (c.detail or '') for c in result) and log == []


def test_nothing_raw_reaches_the_rows(setup, monkeypatch):  # noqa: F811
    svc, live, result, log = run_probe(setup, monkeypatch, after_input=[report_with_tools])
    added = ''.join(c.detail.split(' · at the deadline: ', 1)[1] for c in result
                    if c.detail and ' · at the deadline: ' in c.detail)
    assert added and not any(s in added for s in SENTINELS + ('qd >', 'proof', 'written'))


@pytest.mark.usefixtures('synthetic_disk_room')
def test_the_stored_outcome_is_the_same_failure_with_or_without_the_words(tmp_path, monkeypatch):
    saved = []
    for detail in ('no report within the patience',
                   'no report within the patience · at the deadline: record: only the confirmed input; '
                   'screen: working sign shown'):
        row = check.ProbeCheck('task: the report closed the order', False, detail, 'report')
        monkeypatch.setattr(check, '_check', lambda *a, row=row, **k: ([row], 'synthetic-version'))
        check.check(NS(runtime=tmp_path), 'fake', None, minimal=True)
        data = check_outcome.read(tmp_path / 'minimal-checks', 'fake')
        saved.append({k: v for k, v in data['definitive'].items() if k not in ('at', 'sequence')})
    assert saved[0] == saved[1] == dict(outcome='failed', version='synthetic-version', step='report', reason='report')
    assert 'at the deadline' not in check_outcome.path(tmp_path / 'minimal-checks', 'fake').read_text()
