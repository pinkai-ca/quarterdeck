"""A seat at a spent subscription moves to the next subscription it names, keeping its conversation, in two shapes the
ordinary idle reading holds: a turn the provider's limit refusal ended after its earlier work (LIMIT_REFUSED), and
the stopped notices of tasks the ended launch left running, with qd's own record that launch's processes ended
(CLOSED_HISTORY). Every other queue cause holds, each named. qd recover at a spent subscription takes the same move
first, and never a restart or a fresh start after it.

Each shape is read by the production reader from generated records of the measured 2.1.331 forms; the seat, its
screen and the ledger's wall are stand-ins, and the teardown record is the module's own. The turn stays open, and the
stopped notice holds, in every reading but the move's.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import door, idle, launch_teardown, pending as pending_delivery, quota, service, trusted_files
from quarterdeck.harness import claude, resume_target
from quarterdeck.harness.claude_background import STOPPED_RESUME

from tests.contract import test_claude_own_watch as forms
from tests.contract.test_claude_own_watch import AT, NEW, OLD, SESSION, queue, record, row, stamp, tool, typed
from tests.contract.test_claude_watch_resume_binding import append, launch
from tests.unit.test_idle_second_witness import NOTHING, Case, case, text  # noqa: F401 (the case fixture)
from tests.unit.test_spent_only_walls import terminal_refusal_rows
from tests.contract import test_claude_monitor_callback as callback_forms
from tests.contract import test_claude_remaining_task_notices as cause_forms

TYPED_BOX = '❯\xa0synthetic typing'


# -- the generated records ---------------------------------------------------------------------------------------

def refusal(seconds=3, parent='result-a', **changes):
    row_ = terminal_refusal_rows(at=AT + timedelta(seconds=seconds), session=SESSION)[-1]
    row_.update(parentUuid=parent, version=NEW, uuid=f'refusal-{seconds}')
    row_.update(changes)
    return row_


def worked_turn(*, answered=True):
    """A typed input, one tool round, and (when answered) the tool's result: the turn's earlier work."""
    first = typed(0, 'prompt-a', 'Synthetic task.')
    first['uuid'] = 'input-a'
    call = tool(1, NEW, 'toolu_ReadA', 'Read', file_path='/synthetic/a')
    call.update(uuid='call-a', parentUuid='input-a')
    result = row('user', 2, NEW, uuid='result-a', parentUuid='call-a', promptId='prompt-a',
                 sourceToolAssistantUUID='call-a', toolUseResult=dict(type='text'),
                 message=dict(role='user', content=[dict(type='tool_result', tool_use_id='toolu_ReadA',
                                                         content='synthetic', is_error=False)]))
    return [first, call, result] if answered else [first, call]


def refused_mid_turn():
    return worked_turn() + [refusal()]


def info(row_):
    return row_['apiErrorParams']['rate_limit_info']


def nearby(change):
    """The same refusal, one field out of its measured form."""
    rows = refused_mid_turn()
    last = rows[-1]
    if change == 'overage':
        info(last)['isUsingOverage'] = True
    elif change == 'daily-cap-paused':
        info(last)['dailyCapPaused'] = True
    elif change == 'unrefused-window':
        info(last)['rateLimitType'] = 'synthetic_window'
    elif change == 'untimed-reset':
        info(last)['resetsAt'] = 'later'
    elif change == 'overloaded':
        last['apiErrorStatus'] = 529
    elif change == 'unmeasured-version':
        last['version'] = OLD
    elif change == 'sidechain':
        last['isSidechain'] = True
    elif change == 'other-session':
        last['sessionId'] = 'synthetic-other-session'
    elif change == 'tool-call-in-response':
        last['failedResponseHadNoToolCall'] = False
    return rows


NEARBY = ('overage', 'daily-cap-paused', 'unrefused-window', 'untimed-reset', 'overloaded', 'unmeasured-version',
          'sidechain', 'other-session', 'tool-call-in-response')

LATER = {
    'typed-input': lambda: typed(4, 'prompt-b', 'Synthetic follow-up.'),
    'assistant-reply': lambda: row('assistant', 4, NEW, uuid='reply-b', parentUuid='refusal-3',
                                   message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                                content=[dict(type='text', text='Synthetic reply.')])),
    'queued-typing': lambda: queue('enqueue', 4, content='a typed line'),
    'system-row': lambda: row('system', 4, NEW, subtype='synthetic', uuid='system-b'),
    'queued-attachment': lambda: row('attachment', 4, NEW, uuid='attachment-b', parentUuid='refusal-3',
                                     attachment=dict(type='queued_command', prompt='a typed line')),
    'unknown-kind': lambda: dict(type='synthetic-unknown', sessionId=SESSION),
}


WAKE = 'synthetic wake line'


def carried(seconds, parent):
    """The measured 2.1.331 carrier of a queued input dequeued into the next request: a root user row of its text."""
    return row('user', seconds, NEW, parentUuid=parent, uuid='queued-w', promptId='prompt-w', turnPromptId='prompt-w',
               origin=dict(kind='human'), promptSource='queued', turnOrigin='human',
               message=dict(role='user', content=WAKE))


FINAL = {  # after the turn's work and its refusal: the ship's wake line queued, then a second refused request
    'measured': lambda: [queue('enqueue', 10, content=WAKE), queue('dequeue', 10.01), carried(10.02, 'refusal-3'),
                         refusal(11, parent='queued-w')],
    'no-carrier': lambda: [queue('enqueue', 10, content=WAKE), queue('dequeue', 10.01), refusal(11, parent='refusal-3')],
    'contested': lambda: [queue('enqueue', 10, content=WAKE), queue('enqueue', 10.005, content='a typed line'),
                          queue('dequeue', 10.01), carried(10.02, 'refusal-3'), refusal(11, parent='queued-w')],
    'still-queued': lambda: [queue('enqueue', 10, content=WAKE)],
}


# Pike's measured topology of a refused turn after completed work (his boolean check on 2.1.331): each refusal's parent
# is the row before it of this session's main chain that carries a uuid; between them only rows with no uuid.
MEASURED_FORMS = Path(__file__).parents[1] / 'fixtures/claude/2.1.331/notice-queued-input-ahead.jsonl'
UUIDLESS = ('agent-name', 'api-request', 'api-request-blob', 'atis-latch', 'bridge-session', 'custom-title', 'last-prompt',
            'mode', 'permission-mode', 'session-owner')


def uuidless(kind, seconds):
    """One measured row of KIND, which carries no uuid, moved to this record's session and time."""
    if kind == 'bridge-session':
        return dict(type='bridge-session', sessionId=SESSION, bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
                    ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization')
    found = next(entry for entry in map(json.loads, MEASURED_FORMS.read_text().splitlines()) if entry['type'] == kind)
    found = dict(found, sessionId=SESSION)
    if 'timestamp' in found:
        found['timestamp'] = stamp(seconds)
    assert 'uuid' not in found
    return found


def tool_rounds(count=3):
    """A typed input and COUNT answered tool rounds, its last row a user tool_result."""
    rows, parent = [dict(typed(0, 'prompt-a', 'Synthetic task.'), uuid='input-a')], 'input-a'
    for index in range(count):
        name = 'abc'[index]
        call = tool(1 + index, NEW, f'toolu_Read{name}', 'Read', file_path=f'/synthetic/{name}')
        call.update(uuid=f'call-{name}', parentUuid=parent)
        result = row('user', 1.5 + index, NEW, uuid=f'result-{name}', parentUuid=f'call-{name}', promptId='prompt-a',
                     sourceToolAssistantUUID=f'call-{name}', toolUseResult=dict(type='text'),
                     message=dict(role='user', content=[dict(type='tool_result', tool_use_id=f'toolu_Read{name}',
                                                             content='synthetic', is_error=False)]))
        rows += [call, result]
        parent = f'result-{name}'
    return rows


def topology(*, through_second=True, between_first=(), between_second=()):
    """The measured sequence: the rounds; every uuid-less kind; the first refusal on the last tool_result; the ship's
    wake line enqueued and dequeued; its user text row; a request blob and a request; the second refusal on that row."""
    first = refusal(5, parent='result-c')
    rows = [*tool_rounds(), *(uuidless(kind, 4.9) for kind in UUIDLESS), *between_first, first]
    if through_second:
        wake = dict(carried(20.02, first['uuid']), uuid='wake-row')
        rows += [queue('enqueue', 20, content=WAKE), queue('dequeue', 20.01), wake,
                 uuidless('api-request-blob', 20.5), uuidless('api-request', 20.6), *between_second,
                 refusal(21, parent='wake-row')]
    return rows


UUID_BETWEEN = {  # a row that carries a uuid between the chain's row and the refusal: each holds the allowance
    'sidechain-user': lambda: dict(row('user', 4.95, NEW, uuid='side-a', parentUuid='side-0',
                                       message=dict(role='user', content='x')), isSidechain=True),
    'progress': lambda: dict(type='progress', uuid='progress-a', parentUuid='result-c', isSidechain=False,
                             sessionId=SESSION, timestamp=stamp(4.95)),
    'other-session': lambda: dict(row('user', 4.95, NEW, uuid='other-a', message=dict(role='user', content='x')),
                                  sessionId='synthetic-other-session'),
}


def stopped_history(tmp_path):
    """A background shell of the launch before this one, its program gone, and this launch's resume notice of it."""
    path = record(tmp_path, forms.started_watch())
    launch(path, -1)
    current = launch(path, 5, resume=True)
    append(path, forms.resume_notice())
    return path, current


# -- the reader: the turn a limit refusal ended ---------------------------------------------------------------------

def test_a_refusal_after_the_turns_work_is_named_for_the_move_alone(tmp_path):
    state = claude.state(record(tmp_path, refused_mid_turn()))
    refused = getattr(state, '_limit_refused', None)
    assert refused == claude.LimitRefused(AT + timedelta(seconds=3), 'limit:refusal-3')
    assert state.turn_open is True and state.completed_turns == (), 'the turn stays open, and uncounted'
    assert idle.check(state) == idle.Hold('turn-open', 'a turn is open'), 'the generic reading is unchanged'
    rest = idle.check(replace(state, turn_open=False))
    assert rest.dimension == 'completion', 'nothing but the uncounted turn itself is left'
    assert claude.ClaudeHarness().limit_refused_turn(record(tmp_path, refused_mid_turn())) == refused


@pytest.mark.parametrize('later', sorted(LATER))
def test_any_later_row_of_the_turn_withdraws_it(tmp_path, later):
    state = claude.state(record(tmp_path, refused_mid_turn() + [LATER[later]()]))
    assert getattr(state, '_limit_refused', None) is None


def test_a_tool_still_unanswered_is_never_ended_by_a_refusal(tmp_path):
    state = claude.state(record(tmp_path, worked_turn(answered=False) + [refusal(parent='call-a')]))
    assert getattr(state, '_limit_refused', None) is None and state.turn_open is not False


@pytest.mark.parametrize('change', NEARBY)
def test_a_nearby_form_is_no_refusal(tmp_path, change):
    state = claude.state(record(tmp_path, nearby(change)))
    assert getattr(state, '_limit_refused', None) is None


def measured_attachments(parent):
    """Context attachments chained after the turn's last row, as the measured loopback writes them before a request."""
    rows = []
    for name in ('environment', 'date', 'prompt_snapshot'):
        rows.append(row('attachment', 2.5, NEW, uuid=f'attachment-{name}', parentUuid=parent,
                        attachment=dict(type=name)))
        parent = rows[-1]['uuid']
    return rows


SKIPPED = {  # rows between the turn's last chain row and its refusal that the chain passes over
    'attachments': lambda: measured_attachments('result-a'),
    'request-metadata': lambda: [dict(type='api-request', sessionId=SESSION, id='synthetic-request',
                                      timestamp=(AT + timedelta(seconds=2.6)).isoformat())],
}

UNCHAINED = {  # a refusal that does not continue the turn's own proved chain
    'earlier-parent': lambda: worked_turn() + [refusal(parent='input-a')],
    'unanswered-call-parent': lambda: worked_turn() + [refusal(parent='call-a')],
    'unknown-uuid-row-between': lambda: worked_turn() + [dict(type='progress', uuid='progress-a', parentUuid='result-a',
                                                             isSidechain=False, sessionId=SESSION,
                                                             timestamp=(AT + timedelta(seconds=2.6)).isoformat()),
                                                        refusal()],
    'other-session-row-between': lambda: worked_turn() + [dict(row('user', 2.6, NEW, uuid='other-a',
                                                                   message=dict(role='user', content='x')),
                                                               sessionId='synthetic-other-session'), refusal()],
    'parent-before-the-turn': lambda: [row('user', -5, NEW, uuid='before-a', message=dict(role='user', content='x')),
                                       *worked_turn()[:1], refusal(parent='before-a')],
}


@pytest.mark.parametrize('between', sorted(SKIPPED))
def test_rows_without_a_place_in_the_chain_are_passed_over(tmp_path, between):
    rows = SKIPPED[between]()
    parent = rows[-1]['uuid'] if 'uuid' in rows[-1] else 'result-a'
    state = claude.state(record(tmp_path, worked_turn() + rows + [refusal(parent=parent)]))
    assert getattr(state, '_limit_refused', None) is not None


@pytest.mark.parametrize('shape', sorted(UNCHAINED))
def test_a_refusal_outside_the_turns_own_chain_is_no_refusal(tmp_path, shape):
    state = claude.state(record(tmp_path, UNCHAINED[shape]()))
    assert getattr(state, '_limit_refused', None) is None and state.turn_open is not False


def test_an_unread_line_before_the_refusal_ends_the_chain(tmp_path):
    path = record(tmp_path, refused_mid_turn())
    lines = path.read_text().splitlines(keepends=True)
    path.write_text(''.join(lines[:-1]) + 'not a row\n' + lines[-1])
    assert getattr(claude.state(path), '_limit_refused', None) is None


def test_the_measured_topology_names_the_first_refusal_across_every_uuidless_kind(tmp_path):
    state = claude.state(record(tmp_path, topology(through_second=False)))
    assert state.turn_open is True and state.queued == () and state.pending_tools == ()
    assert getattr(state, '_limit_refused', None) == claude.LimitRefused(AT + timedelta(seconds=5), 'limit:refusal-5')


def test_the_measured_topology_reads_idle_after_the_second_refused_request(tmp_path):
    """The wake line's own request, refused at once, is ended by the reader's own terminal path: no allowance."""
    state = claude.state(record(tmp_path, topology()))
    assert state.turn_open is False and state.queued == () and state.queue_error is None and idle.check(state) is None


@pytest.mark.parametrize('kind', sorted(UUID_BETWEEN))
def test_a_row_with_a_uuid_between_holds_the_allowance(tmp_path, kind):
    state = claude.state(record(tmp_path, topology(through_second=False, between_first=[UUID_BETWEEN[kind]()])))
    assert getattr(state, '_limit_refused', None) is None and state.turn_open is not False


def test_a_refusal_with_no_earlier_work_keeps_its_own_end(tmp_path):
    rows = terminal_refusal_rows(at=AT + timedelta(seconds=3), session=SESSION)
    state = claude.state(record(tmp_path, [dict(entry, version=NEW) for entry in rows]))
    assert state.turn_open is False and getattr(state, '_limit_refused', None) is None


def test_a_running_background_shell_keeps_the_fact_away(tmp_path):
    rows = forms.started_watch()[:3] + [refusal(seconds=4, parent=forms.started_watch()[2].get('uuid', 'x'))]
    state = claude.state(record(tmp_path, rows))
    assert getattr(state, '_limit_refused', None) is None


# -- the reader: an ended launch's stopped notices ------------------------------------------------------------------

def test_the_ended_launchs_stopped_notice_is_proved_task_by_task(tmp_path):
    path, current = stopped_history(tmp_path)
    state = claude.state(path)
    closed = getattr(state, '_closed_history', None)
    assert state.queue_error == STOPPED_RESUME and state.queue_holds == ('stopped notice: carrier-unsettled (1)',)
    assert closed == claude.ClosedHistory((current.when, current.pid, current.pool), AT + timedelta(seconds=-1), 1,
                                          True, (), (), STOPPED_RESUME)
    assert closed.teardown, 'on 2.1.331 the record cannot end the task with its program'
    assert idle.check(state).dimension == 'queue-unknown', 'every ordinary reading still holds'
    assert claude.ClaudeHarness().closed_history_turn(path) == closed


def test_without_a_proved_launch_history_nothing_is_proved(tmp_path):
    path = record(tmp_path, forms.started_watch())
    launch(path, -1)
    launch(path, 5, resume=True, proved=False)
    append(path, forms.resume_notice())
    state = claude.state(path)
    assert state.queue_error == STOPPED_RESUME and getattr(state, '_closed_history', None) is None


def test_a_single_launch_proves_no_ended_one(tmp_path):
    path = record(tmp_path, forms.started_watch())
    launch(path, 5, resume=True)
    append(path, forms.resume_notice())
    assert getattr(claude.state(path), '_closed_history', None) is None


def test_a_notice_dated_before_this_launch_is_not_its_resume(tmp_path):
    path = record(tmp_path, forms.started_watch())
    launch(path, -1)
    launch(path, 7, resume=True)
    append(path, forms.resume_notice())  # dated 6.02: before the launch at 7
    assert getattr(claude.state(path), '_closed_history', None) is None


def test_a_task_seen_in_this_launch_is_not_closed_history(tmp_path):
    path = record(tmp_path, forms.started_watch())
    launch(path, -1)
    launch(path, 1.5, resume=True)  # the shell's acknowledgement (2) comes after this launch began
    append(path, forms.resume_notice())
    assert getattr(claude.state(path), '_closed_history', None) is None


@pytest.mark.parametrize('extra', ['queued-typing', 'second-notice', 'other-notice'])
def test_a_mixed_queue_holds(tmp_path, extra):
    path, _ = stopped_history(tmp_path)
    if extra == 'queued-typing':
        append(path, queue('enqueue', 7, content='a typed line'))
    elif extra == 'second-notice':
        again = forms.resume_notice()
        again.update(uuid='synthetic-second', promptId='synthetic-second-prompt', timestamp=forms.stamp(6.5))
        append(path, again)
    else:
        append(path, queue('enqueue', 7, content=forms.completed_notice()))
    state = claude.state(path)
    assert idle.check(state) is not None and getattr(state, '_closed_history', None) is None


def test_another_task_of_the_ended_launch_that_no_notice_names_holds(tmp_path):
    from tests.contract.test_claude_own_watch_pool_move import with_other_shell
    path = record(tmp_path, with_other_shell(forms.started_watch()))
    launch(path, -1)
    launch(path, 5, resume=True)
    append(path, forms.resume_notice())
    assert getattr(claude.state(path), '_closed_history', None) is None


CAUSE_FORMS = ('carrier-unsettled', 'dequeued-bash-owner-unproved', 'early-watch-binding-unproved', 'enqueue-unproved',
               'failed-bash-queue-carrier-unproved', 'intervening-turn', 'queue-disposition-unproved',
               'recorded-carrier-unmatched')


@pytest.mark.parametrize('form', CAUSE_FORMS)
def test_every_other_queue_cause_holds_even_wholly_in_the_ended_launch(tmp_path, form):
    """The measured forms of each cause, every row of them before a later launch. A notice held under any cause leaves
    the task it names unknown, so none is ended history; a stopped notice whose task the record does not show holds."""
    path = callback_forms.seat_record(tmp_path, cause_forms.held_rows(form))
    callback_forms.launch(path, -1, 100)
    state = claude.state(path)
    assert any(form in line for line in state.queue_holds), 'the reader names the cause'
    assert idle.check(state) is not None and getattr(state, '_closed_history', None) is None


def test_the_ended_launchs_stops_beside_a_counsel_shaped_queue_hold(tmp_path):
    path, _ = stopped_history(tmp_path)
    append(path, queue('enqueue', 7, content='a typed line'), queue('dequeue', 7.01))  # an unmatched disposition
    state = claude.state(path)
    assert idle.check(state) is not None and getattr(state, '_closed_history', None) is None


# -- the reader: the final sequence, a second refusal after the ship's wake line ------------------------------------

def test_the_measured_disposition_reads_idle_with_no_allowance(tmp_path):
    state = claude.state(record(tmp_path, refused_mid_turn() + FINAL['measured']()))
    assert state.turn_open is False and state.queued == () and state.queue_error is None
    assert idle.check(state) is None and getattr(state, '_limit_refused', None) is None


@pytest.mark.parametrize('form', ['no-carrier', 'contested', 'still-queued'])
def test_an_ambiguous_or_queued_wake_line_holds(tmp_path, form):
    state = claude.state(record(tmp_path, refused_mid_turn() + FINAL[form]()))
    assert state.queued, 'the line stays queued in the reading'
    assert idle.check(replace(state, turn_open=False)).dimension == 'queue-pending'


# -- the service: the move, its allowances and its last boundary ------------------------------------------------------

PREVIOUS = AT + timedelta(seconds=-1)  # the ended launch of stopped_history


def teardown_record(trusted, form):
    """qd's own teardown record, as launch_teardown writes it, for the ended launch or another; or a damaged one."""
    trusted.mkdir(parents=True, exist_ok=True)
    if form in ('previous', 'other'):
        at = PREVIOUS if form == 'previous' else PREVIOUS - timedelta(seconds=30)
        assert launch_teardown.record(trusted, SimpleNamespace(at=at.isoformat(), pid=52344, start='4242'))
    elif form == 'garbled':
        (trusted / 'ended-launch.json').write_text('{"format": 1, "launch": ')
    elif form == 'oversized':
        (trusted / 'ended-launch.json').write_text(' ' * (launch_teardown.BOUND + 1))


@pytest.fixture
def walled(case, tmp_path, monkeypatch):
    """A seat on a walled pool, read by the production reader from PATH; returns (service, seat, moves, made)."""
    def make(path, *, human=False, shown=text(NOTHING), at=None, pid=None, pool='synthetic', teardown='previous',
             resume=True):
        made = case(None, shown, human=human, version=NEW)
        seat = made.seat
        if at is not None:
            made.launch.at, made.launch.pid = at, pid
        made.launch.pool = pool
        seat.pool = SimpleNamespace(name=pool)
        seat.spec = SimpleNamespace(pools=(pool, 'pool-oak'), pool_choices=True)
        seat.ship.folder = tmp_path / 'ship'
        seat.harness = claude.ClaudeHarness()
        seat.record = lambda: path
        seat.trusted = trusted_files.folder(path.parents[5], 'quill')  # the record's own: its launch journal is there
        moves, readies = [], []

        def failover_to(target, *, ready=None, key_rule=False):
            if ready is not None:
                readies.append(target)
                if not ready():
                    return None
            if not resume:
                raise resume_target.Unproved(seat.name, 'synthetic unproved', launch=made.launch, pool=target)
            moves.append(target)
            seat.pool = SimpleNamespace(name=target)
            made.launch = SimpleNamespace(**{**vars(made.launch), 'pid': made.launch.pid + 1, 'pool': target})
            return 'synthetic move proof'

        seat.failover_to = failover_to
        svc = made.service(monkeypatch)
        svc.ship = SimpleNamespace(pools={})
        monkeypatch.setattr(service, 'Door', door.Door)
        teardown_record(seat.trusted, teardown)
        monkeypatch.setattr(pending_delivery, 'active', lambda target: [])
        fresh = []
        monkeypatch.setattr(service.Service, '_fresh_unproved_move',
                            lambda self, target, error, pool: fresh.append(pool))
        return SimpleNamespace(svc=svc, seat=seat, moves=moves, readies=readies, made=made, fresh=fresh)
    return make


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_a_turn_ended_by_its_refusal_moves_keeping_its_conversation(walled, tmp_path, human):
    move = walled(record(tmp_path, refused_mid_turn()), human=human)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.LIMIT_REFUSED)
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak'], 'proved again at its last boundary'


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_an_idle_seat_at_its_wall_needs_no_refusal(walled, tmp_path, human):
    rows = forms.started_watch()[:1] + [row('assistant', 1, NEW, uuid='reply-a', parentUuid=None,
                                            message=dict(role='assistant', model='synthetic-model',
                                                         stop_reason='end_turn',
                                                         content=[dict(type='text', text='Synthetic reply.')])),
                                        row('system', 2, NEW, subtype='turn_duration', uuid='duration-a')]
    move = walled(record(tmp_path, rows), human=human)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is None
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == [], 'the ordinary move, unchanged'


@pytest.mark.parametrize('shape', ['tool-open', 'queued-typing', 'later-input', 'nearby'])
def test_every_other_open_turn_still_holds(walled, tmp_path, shape):
    rows = {'tool-open': worked_turn(answered=False) + [refusal(parent='call-a')],
            'queued-typing': refused_mid_turn() + [queue('enqueue', 4, content='a typed line')],
            'later-input': refused_mid_turn() + [LATER['typed-input']()],
            'nearby': nearby('overage')}[shape]
    move = walled(record(tmp_path, rows), human=True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_the_measured_final_sequence_moves_as_ever(walled, tmp_path, human):
    move = walled(record(tmp_path, refused_mid_turn() + FINAL['measured']()), human=human)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, None)
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == []


@pytest.mark.parametrize('form', ['no-carrier', 'contested', 'still-queued'])
def test_an_ambiguous_final_sequence_holds(walled, tmp_path, form):
    move = walled(record(tmp_path, refused_mid_turn() + FINAL[form]()), human=True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None, 'the open turn or the queued line holds, and no allowance passes it'
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
@pytest.mark.parametrize('shape', ['earlier-parent', 'parent-before-the-turn'])
def test_a_refusal_outside_the_turns_chain_moves_nothing(walled, tmp_path, human, shape):
    move = walled(record(tmp_path, UNCHAINED[shape]()), human=human)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_the_measured_topology_moves_automatically_at_either_refusal(walled, tmp_path, human):
    """Before the wake line: by the allowance, proved again at the last boundary. After its refused request: as any
    idle seat at its wall. Either way once, to the next subscription, keeping the conversation; never fresh."""
    for through_second, expected in ((False, service.LIMIT_REFUSED), (True, None)):
        move = walled(record(tmp_path / str(through_second), topology(through_second=through_second)), human=human)
        assert service.Service._wall_move_reading(move.svc, move.seat) == (None, expected)
        move.svc.failover()
        assert move.moves == ['pool-oak'] and move.fresh == []
        assert move.readies == (['pool-oak'] if expected else [])


@pytest.mark.parametrize('kind', sorted(UUID_BETWEEN))
def test_a_row_with_a_uuid_between_moves_nothing(walled, tmp_path, kind):
    move = walled(record(tmp_path, topology(through_second=False, between_first=[UUID_BETWEEN[kind]()])), human=True)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0] is not None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_a_refusal_before_this_launch_is_another_launchs(walled, tmp_path):
    move = walled(record(tmp_path, refused_mid_turn()), at=(AT + timedelta(seconds=10)).isoformat(), pid=101001)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0] is not None


def test_no_allowance_off_a_pool_that_is_not_walled(walled, tmp_path, monkeypatch):
    move = walled(record(tmp_path, refused_mid_turn()))
    monkeypatch.setattr(quota, 'current_walled', lambda *args: False)
    assert not service.Service._limit_refused_proved(move.svc, move.seat)


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_closed_stopped_history_moves_keeping_its_conversation(walled, tmp_path, human):
    path, current = stopped_history(tmp_path)
    move = walled(path, human=human, at=current.at, pid=current.pid)
    reading = idle.move_reading(move.seat)
    assert reading.hold == idle.Hold('queue-unknown', f'queue unknown: {STOPPED_RESUME}')
    assert reading.witness == idle.RECORD
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.CLOSED_HISTORY)
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak']


@pytest.mark.parametrize('teardown', [None, 'other', 'garbled', 'oversized'])
def test_without_the_ended_launchs_own_teardown_record_the_move_holds(walled, tmp_path, teardown):
    path, current = stopped_history(tmp_path)
    move = walled(path, at=current.at, pid=current.pid, teardown=teardown)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0].dimension == 'queue-unknown'
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('joined', ['another-record', 'same-record'])
def test_two_launches_at_the_ended_launchs_time_hold(walled, tmp_path, joined):
    """The record names a launch by its time: where the journal holds two at it, the record cannot say which ended."""
    path, current = stopped_history(tmp_path)
    folder = trusted_files.folder(path.parents[5], 'quill')
    record_name = str(path) if joined == 'same-record' else str(path.with_name('synthetic-other.jsonl'))
    with (folder / trusted_files.LAUNCHES).open('a') as stream:
        stream.write(json.dumps(dict(record=record_name, at=PREVIOUS.isoformat(), pool='synthetic',
                                     harness='claude')) + '\n')
    move = walled(path, at=current.at, pid=current.pid)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0].dimension == 'queue-unknown'
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_a_delivery_in_flight_holds_the_last_boundary(walled, tmp_path, monkeypatch):
    path, current = stopped_history(tmp_path)
    move = walled(path, at=current.at, pid=current.pid)
    checked = []

    def active(target):
        checked.append(target)
        return ['synthetic delivery in flight']

    monkeypatch.setattr(pending_delivery, 'active', active)
    move.svc.failover()
    assert checked == [move.seat]
    assert move.readies == ['pool-oak'] and move.moves == []


@pytest.mark.parametrize('shown', ['typed-box', 'unreadable'])
def test_a_box_not_proved_empty_holds_the_stopped_history(walled, tmp_path, shown):
    path, current = stopped_history(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid,
                  shown=text(NOTHING, box=TYPED_BOX) if shown == 'typed-box' else None)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0] is not None
    move.svc.failover()
    assert move.moves == []


def test_a_proof_read_against_another_launch_holds(walled, tmp_path):
    path, current = stopped_history(tmp_path)
    move = walled(path, at=current.at, pid=current.pid + 1)
    assert service.Service._wall_move_reading(move.svc, move.seat)[0] is not None


def test_the_last_boundary_reads_the_box_again(walled, tmp_path):
    move = walled(record(tmp_path, refused_mid_turn()), human=True)
    assert service.Service._wall_move_reading(move.svc, move.seat)[1] == service.LIMIT_REFUSED
    move.made.shown = text(NOTHING, box=TYPED_BOX)  # typing arrives between the decision and the boundary
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=service.LIMIT_REFUSED)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_last_boundary_reads_the_record_again(walled, tmp_path):
    path = record(tmp_path, refused_mid_turn())
    move = walled(path)
    original = move.seat.failover_to

    def late_row(target, **options):
        append(path, LATER['typed-input']())
        return original(target, **options)

    move.seat.failover_to = late_row
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=service.LIMIT_REFUSED)
    assert move.moves == []


def test_an_allowed_crew_move_whose_resume_is_unproved_holds_and_never_starts_fresh(walled, tmp_path):
    move = walled(record(tmp_path, refused_mid_turn()), resume=False)
    with pytest.raises(resume_target.Unproved):
        service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=service.LIMIT_REFUSED)
    assert move.fresh == [] and move.moves == []


# -- qd recover at a spent subscription --------------------------------------------------------------------------

@pytest.fixture
def recover(walled, monkeypatch):
    from quarterdeck import desk_hearing, recovery, relaunch_intent, resting_failover

    def run(path, **options):
        move = walled(path, human=True, **options)
        move.seat.is_up = True
        steps = []
        move.seat.restart = lambda: steps.append('restart')
        move.seat.fresh = lambda: steps.append('fresh')
        move.svc.known_open = lambda target, pool: True
        monkeypatch.setattr(desk_hearing, 'conditions', lambda svc, target, **kw: {})
        monkeypatch.setattr(recovery, 'held', lambda target: None)
        monkeypatch.setattr(relaunch_intent, 'pending', lambda target: False)
        monkeypatch.setattr(resting_failover, 'hold_state', lambda target: resting_failover.Hold.CLEAR)
        spent = desk_hearing._spent(move.svc, move.seat, {'target_launch': {'synthetic': 'launch'}})
        answer = desk_hearing._move_first(move.svc, move.seat) if spent is True else spent
        return answer, move, steps
    return run


def test_recover_at_a_spent_subscription_moves_an_idle_desk_first(recover, tmp_path):
    rows = forms.started_watch()[:1] + [row('assistant', 1, NEW, uuid='reply-a', parentUuid=None,
                                            message=dict(role='assistant', model='synthetic-model',
                                                         stop_reason='end_turn',
                                                         content=[dict(type='text', text='Synthetic reply.')])),
                                        row('system', 2, NEW, subtype='turn_duration', uuid='duration-a')]
    answer, move, steps = recover(record(tmp_path, rows))
    assert 'moved to pool pool-oak' in answer and move.moves == ['pool-oak'] and steps == []
    assert move.readies == ['pool-oak'], 'recover proves its last boundary as the service does'


def test_recover_moves_the_desk_after_the_measured_final_sequence(recover, tmp_path):
    answer, move, steps = recover(record(tmp_path, refused_mid_turn() + FINAL['measured']()))
    assert 'moved to pool pool-oak' in answer and move.moves == ['pool-oak'] and steps == []


def test_recover_moves_the_desk_past_its_ended_launchs_stops(recover, tmp_path):
    path, current = stopped_history(tmp_path)
    answer, move, steps = recover(path, at=current.at, pid=current.pid)
    assert 'moved to pool pool-oak' in answer and move.moves == ['pool-oak'] and steps == []


def test_recover_moves_the_desk_in_the_measured_topology(recover, tmp_path):
    for through_second in (False, True):
        answer, move, steps = recover(record(tmp_path / str(through_second), topology(through_second=through_second)))
        assert 'moved to pool pool-oak' in answer and move.moves == ['pool-oak'] and steps == []


def test_recover_moves_a_desk_whose_turn_its_refusal_ended(recover, tmp_path):
    answer, move, steps = recover(record(tmp_path, refused_mid_turn()))
    assert 'moved to pool pool-oak' in answer and move.moves == ['pool-oak'] and steps == []


@pytest.mark.parametrize('shape', ['tool-open', 'queued-typing'])
def test_a_blocked_move_is_answered_with_no_restart_or_fresh_after_it(recover, tmp_path, shape):
    rows = (worked_turn(answered=False) + [refusal(parent='call-a')] if shape == 'tool-open'
            else refused_mid_turn() + [queue('enqueue', 4, content='a typed line')])
    answer, move, steps = recover(record(tmp_path, rows))
    assert answer.startswith('refused:') and 'no restart or fresh start' in answer
    assert move.moves == [] and steps == [] and move.fresh == []


def test_a_move_that_fails_its_last_check_is_answered_and_nothing_follows(recover, tmp_path):
    rows = refused_mid_turn()
    answer, move, steps = recover(record(tmp_path, rows), shown=text(NOTHING, box=TYPED_BOX))
    assert answer.startswith('refused:') and move.moves == [] and steps == []


def test_recover_off_an_unspent_pool_goes_on_as_ever(monkeypatch):
    from quarterdeck import desk_hearing
    monkeypatch.setattr(quota, 'current_walled', lambda *args: False)
    seat = SimpleNamespace(name='desk', spec=SimpleNamespace(pools=('synthetic', 'pool-oak')))
    assert desk_hearing._spent(SimpleNamespace(ledger=object()), seat, {}) is None


def test_an_unbound_request_is_refused_at_a_spent_subscription(monkeypatch):
    from quarterdeck import desk_hearing
    monkeypatch.setattr(quota, 'current_walled', lambda *args: True)
    seat = SimpleNamespace(name='desk', spec=SimpleNamespace(pools=('synthetic', 'pool-oak')))
    assert desk_hearing._spent(SimpleNamespace(ledger=object()), seat, {}).startswith('refused:')


# -- qd's own teardown record ------------------------------------------------------------------------------------------

def journal(trusted, *launches):
    """The seat's launch journal, as provenance.remember_launch writes it: (record, time) for each launch line."""
    (trusted / trusted_files.LAUNCHES).write_text(''.join(
        json.dumps(dict(record=record, at=at.isoformat(), pool='synthetic', harness='claude')) + '\n'
        for record, at in launches))


def test_the_teardown_record_names_one_launch_with_nothing_else(tmp_path):
    launched = SimpleNamespace(at=PREVIOUS.isoformat(), pid=52344, start=4242, pane='%9', pool='synthetic')
    assert launch_teardown.record(tmp_path, launched)
    journal(tmp_path, ('/synthetic/record.jsonl', PREVIOUS), ('/synthetic/record.jsonl', AT + timedelta(seconds=5)))
    written = (tmp_path / 'ended-launch.json').read_text()
    assert json.loads(written) == {'format': 2, 'launch': PREVIOUS.isoformat(), 'pid': 52344, 'start': '4242'}
    assert len(written) <= launch_teardown.BOUND
    assert launch_teardown.proved(tmp_path, PREVIOUS)
    assert not launch_teardown.proved(tmp_path, PREVIOUS + timedelta(microseconds=1)), 'another launch'


def test_a_later_teardown_writes_over_the_earlier_one(tmp_path):
    for second in (1, 2, 3):
        at = AT + timedelta(seconds=second)
        assert launch_teardown.record(tmp_path, SimpleNamespace(at=at.isoformat(), pid=52340 + second, start='1'))
    assert [path.name for path in tmp_path.iterdir()] == ['ended-launch.json']
    journal(tmp_path, *(('/synthetic/record.jsonl', AT + timedelta(seconds=second)) for second in (1, 2, 3, 4)))
    assert launch_teardown.proved(tmp_path, AT + timedelta(seconds=3))
    assert not launch_teardown.proved(tmp_path, AT + timedelta(seconds=2))


@pytest.mark.parametrize('damage', ['absent', 'garbled', 'oversized', 'extra-field', 'untimed', 'unread'])
def test_a_missing_or_damaged_teardown_record_proves_nothing(tmp_path, damage):
    journal(tmp_path, ('/synthetic/record.jsonl', PREVIOUS))  # the journal names the launch: the record alone fails
    data = dict(format=1, launch=PREVIOUS.isoformat(), pid=52344, start='4242')
    target = tmp_path / 'ended-launch.json'
    if damage == 'garbled':
        target.write_text('{"format": 1, ')
    elif damage == 'oversized':
        target.write_text(json.dumps(data) + ' ' * launch_teardown.BOUND)
    elif damage == 'extra-field':
        target.write_text(json.dumps(dict(data, pane='%9')))
    elif damage == 'untimed':
        target.write_text(json.dumps(dict(data, launch=PREVIOUS.replace(tzinfo=None).isoformat())))
    elif damage == 'unread':
        target.mkdir()
    assert not launch_teardown.proved(tmp_path, PREVIOUS)


JOURNALS = {  # each a seat's launch journal beside a sound teardown record of PREVIOUS
    'none': None,
    'two-launches-one-time': [('/synthetic/one.jsonl', PREVIOUS), ('/synthetic/two.jsonl', PREVIOUS)],
    'one-record-twice': [('/synthetic/one.jsonl', PREVIOUS), ('/synthetic/one.jsonl', PREVIOUS)],
    'another-time': [('/synthetic/one.jsonl', PREVIOUS + timedelta(seconds=1))],
    'a-line-out-of-form': '{"record": "/synthetic/one.jsonl", "at": "%s"}\n{"at": 1}\n' % PREVIOUS.isoformat(),
    'an-untimed-line': '{"record": "/synthetic/one.jsonl", "at": "%s"}\n' % PREVIOUS.replace(tzinfo=None).isoformat(),
    'over-its-bound': '{"record": "/synthetic/one.jsonl", "at": "%s"}\n' % PREVIOUS.isoformat()
                      + '\n' * launch_teardown.JOURNAL_BOUND,
}


@pytest.mark.parametrize('form', sorted(JOURNALS))
def test_a_time_the_journal_does_not_name_as_one_launch_proves_nothing(tmp_path, form):
    assert launch_teardown.record(tmp_path, SimpleNamespace(at=PREVIOUS.isoformat(), pid=52344, start='4242'))
    content = JOURNALS[form]
    if isinstance(content, str):
        (tmp_path / trusted_files.LAUNCHES).write_text(content)
    elif content is not None:
        journal(tmp_path, *content)
    assert not launch_teardown.proved(tmp_path, PREVIOUS)
    journal(tmp_path, ('/synthetic/one.jsonl', PREVIOUS))
    assert launch_teardown.proved(tmp_path, PREVIOUS), 'the same record, with one launch at its time'


def test_a_record_that_cannot_be_written_is_only_false(tmp_path):
    blocked = tmp_path / 'not-a-folder'
    blocked.write_text('')
    assert launch_teardown.record(blocked, SimpleNamespace(at=PREVIOUS.isoformat(), pid=1, start='1')) is False
