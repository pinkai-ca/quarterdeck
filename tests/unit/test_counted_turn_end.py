"""A counted handoff's own turn end, proved from its Claude Code record alone (claude_turn_end, handoff_refresh._check).

The lapsed-hold shape: rows the reader does not place, some with no time of their own, before the handoff's prompt and
inside its turn; the turn closed twice by turn_duration rows that descend from its prompt, the handoff posted between
them; and after the last end only that turn's own last-prompt, bound to the end's leaf, then its cost-state. That turn
end is proved; anything else after the end, a later typed prompt, an end that does not descend, a prompt that is not
there exactly once, or a record that changes during the proof holds. In _check the proof stands only where the counted
handoff stands (its publication's posting turn) and the ordinary close proof cannot say; every other hold stays.
Generated records only.
"""

import json
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, post, recovery, write_bound
from quarterdeck.door import Door
from quarterdeck.harness import capabilities, claude, claude_record, claude_turn_end, compactions
from tests.unit.test_claude_task_notice_consumption import SESSION, VERSION, root, stamp, write_rows
from tests.unit.test_refresh_task_notice import at

COST = dict(type='cost-state', sessionId=SESSION, totalCostUSD=0.5, totalAPIDuration=1,
            totalAPIDurationWithoutRetries=1, totalToolDuration=0, totalLinesAdded=0, totalLinesRemoved=0,
            totalDuration=2, startTime=1, modelUsage={}, hasUnknownModelCost=False)


def unplaced(**fields):
    """A row the reader does not place, with no time of its own."""
    return dict(type='data-flow-records', sessionId=SESSION, v=1,
                records=[dict(tool_name='Bash', tool_use_id='toolu_Synthetic')], **fields)


def user_prompt(second, uuid, parent):
    return root('user', second, uuid, parent, promptId=f'{uuid}-prompt',
                message=dict(role='user', content='Synthetic prompt'))


def assistant(second, uuid, parent):
    return root('assistant', second, uuid, parent, message=dict(
        role='assistant', model='synthetic-model', stop_reason='end_turn',
        content=[dict(type='text', text='Synthetic answer.')]))


def tool_result(second, uuid, parent):
    return root('user', second, uuid, parent, message=dict(
        role='user', content=[dict(type='tool_result', tool_use_id='toolu_Synthetic', content='done')]))


def end(second, uuid, parent):
    return root('system', second, uuid, parent, subtype='turn_duration', durationMs=1000)


def last_prompt(leaf, session=SESSION):
    return dict(type='last-prompt', sessionId=session, leafUuid=leaf, lastPrompt='Synthetic earlier text.')


def lapsed_hold_shape():
    """Unplaced and untimed rows before the prompt and inside the turn, two ends descending from the prompt, the
    handoff's posting between them, and after the last end its own last-prompt and cost-state."""
    return [unplaced(), user_prompt(50, 'handoff', None), assistant(51, 'answer', 'handoff'), unplaced(),
            end(52, 'first-end', 'answer'), tool_result(53, 'continued', 'first-end'),
            assistant(58, 'closing', 'continued'), end(60, 'handoff-end', 'closing'),
            last_prompt('handoff-end'), dict(COST)]


def publication(record):
    """The delivery hold's posting turn for the prompt 'handoff', with the identity the compaction history gives it."""
    rows = [row for _, row in claude_record.parse(record).rows]
    prompt = next(row for row in rows if row.get('uuid') == 'handoff')
    info = record.stat()
    return dict(record=str(record), file=[info.st_dev, info.st_ino],
                turn=getattr(prompt, 'identity', None) or compactions.identity(prompt), input_at=stamp(50))


def proved(tmp_path, rows):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, rows)
    return claude_turn_end.counted_turn_end(record, publication(record))


def test_the_lapsed_hold_shape_proves_its_turn_end(tmp_path):
    found, why = proved(tmp_path, lapsed_hold_shape())
    assert why is None and found.leaf == 'handoff-end' and found.position == 7
    assert found.started == at(50) and found.ended == at(60)


@pytest.mark.parametrize('trailing', [0, 1], ids=['nothing after the end', 'last-prompt alone'])
def test_less_bookkeeping_after_the_end_still_proves(tmp_path, trailing):
    rows = lapsed_hold_shape()[:8 + trailing]
    assert proved(tmp_path, rows)[1] is None


def held(case):
    rows = lapsed_hold_shape()
    if case == 'wrong leaf':
        rows[8] = last_prompt('first-end')
    elif case == 'foreign session':
        rows[8] = last_prompt('handoff-end', session='synthetic-other-session')
    elif case == 'cost alone':
        del rows[8]
    elif case == 'cost first':
        rows[8], rows[9] = rows[9], rows[8]
    elif case == 'unplaced after':
        rows.append(unplaced())
    elif case == 'untimed after':
        rows.append(dict(type='mode', sessionId=SESSION, mode='normal'))  # known bookkeeping, no time, not its own
    elif case == 'queue after':
        rows.append(dict(type='queue-operation', operation='enqueue', sessionId=SESSION, timestamp=stamp(61),
                         content='Synthetic later input'))
    elif case == 'later prompt':
        rows[5] = user_prompt(53, 'continued', 'first-end')
    elif case == 'prompt twice':
        rows.insert(2, json.loads(json.dumps(rows[1])))
    elif case == 'no end':
        rows = [row for row in rows if row.get('subtype') != 'turn_duration']
    elif case == 'untimed end':
        rows[7].pop('timestamp')
    return rows


CASES = {'wrong leaf': claude_turn_end.AFTER_END, 'foreign session': claude_turn_end.AFTER_END,
         'cost alone': claude_turn_end.AFTER_END, 'cost first': claude_turn_end.AFTER_END,
         'unplaced after': claude_turn_end.AFTER_END, 'untimed after': claude_turn_end.AFTER_END,
         'queue after': claude_turn_end.AFTER_END, 'later prompt': claude_turn_end.LATER_TURN,
         'prompt twice': claude_turn_end.NO_PROMPT, 'no end': claude_turn_end.NO_END,
         'untimed end': claude_turn_end.UNTIMED}


@pytest.mark.parametrize('case', sorted(CASES))
def test_anything_else_holds(tmp_path, case):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, lapsed_hold_shape())
    seen = publication(record)  # the posting turn of the shape as posted
    write_rows(record, held(case))
    if case != 'prompt twice':
        seen = dict(seen, file=[record.stat().st_dev, record.stat().st_ino])
    found, why = claude_turn_end.counted_turn_end(record, seen)
    assert found is None and why == CASES[case]


def test_a_record_that_changes_during_the_proof_holds(tmp_path, monkeypatch):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, lapsed_hold_shape())
    seen = publication(record)
    real = claude_record.parse

    def parse(path, **options):
        parsed = real(path, **options)
        write_rows(record, [dict(COST)], mode='a')  # a row written while the turn end is proved
        return parsed

    monkeypatch.setattr(claude_record, 'parse', parse)
    assert claude_turn_end.counted_turn_end(record, seen) == (None, claude_turn_end.CHANGED)


def test_another_file_holds(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, lapsed_hold_shape())
    seen = publication(record)
    assert claude_turn_end.counted_turn_end(record, dict(seen, file=[0, 0]))[1] == claude_turn_end.OTHER_FILE
    other = tmp_path / 'other.jsonl'
    write_rows(other, lapsed_hold_shape())
    assert claude_turn_end.counted_turn_end(other, seen)[1] == claude_turn_end.OTHER_FILE


def test_only_claude_has_the_reader():
    assert capabilities.counted_turn_end_reader('claude') is claude_turn_end.counted_turn_end
    assert capabilities.counted_turn_end_reader('codex') is None


# -- in the refresh gate ---------------------------------------------------------------------------------------------

def single_turn():
    """One closed turn, and after its end its own last-prompt and cost-state: the ordinary close proof's tail cannot
    say, since its measured bookkeeping does not take the cost-state."""
    return [user_prompt(50, 'handoff', None), assistant(51, 'answer', 'handoff'),
            end(60, 'handoff-end', 'answer'), last_prompt('handoff-end'), dict(COST)]


def gate(tmp_path, monkeypatch, rows, *, route='counted', human=False, pending=False, harness=None, working=False,
         hold=None):
    """_check itself, on a generated record, post and screen. ``route``: 'plain', with no counted handoff selected and
    no act; 'counted', the counted act on its selected publication; 'explicit', qd fresh naming that handoff.
    ``pending``: a ship delivery after the handoff that the record does not show taken, input still waiting."""
    record = tmp_path / f'{SESSION}.jsonl'
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    name = 'seat-orchid'
    monkeypatch.setattr(post, 'now', lambda: at(49))
    order = store.new('order', 'operator', name, 'Synthetic request.', subject=handoff_refresh.SUBJECT)
    monkeypatch.setattr(post, 'now', lambda: at(54))
    handoff = store.new('order', name, name, 'Synthetic handoff.', re=order.id)
    monkeypatch.setattr(post, 'now', lambda: at(55))
    statement = ('\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE) if human else
                 'Protected work: none open\nHanded on: none')
    store.new('report', name, post.SHIP, f'Handoff: {handoff.id}\n{statement}', re=order.id)
    write_rows(record, rows)
    launch = SimpleNamespace(at=stamp(-1), pane='%synthetic', pid=123456789, version=VERSION)
    seat = SimpleNamespace(name=name, spec=SimpleNamespace(refresh=True), session=SimpleNamespace(human=human),
                           ship=SimpleNamespace(runtime=runtime, seats={}), is_up=True, launched=lambda: launch,
                           newest_handoff=lambda *_: handoff, record=lambda: record, tmux=None,
                           harness=harness or claude.ClaudeHarness())
    service = SimpleNamespace(runtime=runtime, attempts=post.Attempts(runtime))
    if pending:
        monkeypatch.setattr(post, 'now', lambda: at(57))
        waiting = store.new('answer', 'operator', name, 'Synthetic waiting input.')
        attempt = service.attempts.open(waiting, name, launch.pane, launch.pid, launch.at)
        service.attempts.close(attempt, 'delivered')
    monkeypatch.setattr(Door, 'screen', lambda _: SimpleNamespace(working=working, starting=False, interruption=None))
    if hold == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda who: 'synthetic recovery' if who is seat else None)
    elif hold == 'write-bound':
        path = write_bound.path(runtime, name)
        path.parent.mkdir(parents=True)
        path.touch()
    selected = acting = explicit = None
    if route != 'plain':
        selected = (order, handoff, dict(owner='refresh', turn=publication(record), at=handoff.at.isoformat()))
        acting = SimpleNamespace(handoff=handoff.id) if route == 'explicit' else SimpleNamespace()
        explicit = handoff.id if route == 'explicit' else None
    return handoff, handoff_refresh._check(service, seat, order.id, store, own=None, acting=acting, evidence=None,
                                           explicit=explicit, selected=selected, inventory=[])


def measured(**fields):
    """A data-flow row of the measured metadata form, with no time of its own: bookkeeping every reader skips."""
    return dict(type='data-flow-records', sessionId=SESSION, v=1,
                records=[dict(listed=[], response_id='msg_staging_synthetic')], **fields)


def measured_turn():
    """Measured untimed data-flow rows before the prompt and inside the turn; after its end its last-prompt alone,
    which the ordinary close proof's tail takes."""
    return [measured(), user_prompt(50, 'handoff', None), measured(), assistant(51, 'answer', 'handoff'),
            end(60, 'handoff-end', 'answer'), last_prompt('handoff-end')]


def unmeasured_turn():
    """The same with one data-flow row of an unmeasured form inside the turn: the ordinary close proof gives no
    close, and the person-input reader cannot read every row."""
    rows = measured_turn()
    rows.insert(3, unplaced())
    return rows


ROUTES = ('plain', 'counted', 'explicit')
@pytest.mark.parametrize('route', ['counted', 'explicit'])
def test_the_gate_takes_the_proved_turn_end_where_the_counted_handoff_stands(tmp_path, monkeypatch, route):
    handoff, (got, why) = gate(tmp_path, monkeypatch, single_turn(), route=route)
    assert (got, why) == (handoff, None)


def test_without_the_counted_handoff_the_ordinary_refusal_stands(tmp_path, monkeypatch):
    _, (got, why) = gate(tmp_path, monkeypatch, single_turn(), route='plain')
    assert got is None and why in (handoff_refresh.TAIL_UNPROVED,
                                   f'its last turn is not proved complete: {handoff_refresh.UNPROVED_END}')


def test_a_row_after_the_end_keeps_the_ordinary_refusal(tmp_path, monkeypatch):
    _, (got, why) = gate(tmp_path, monkeypatch, single_turn() + [unplaced()])
    assert got is None and why is not None


@pytest.mark.parametrize('human', [False, True], ids=['crew seat', "a person's session"])
@pytest.mark.parametrize('route', ROUTES)
def test_the_measured_shape_starts_on_every_route(tmp_path, monkeypatch, route, human):
    handoff, (got, why) = gate(tmp_path, monkeypatch, measured_turn(), route=route, human=human)
    assert (got, why) == (handoff, None)


@pytest.mark.parametrize('human', [False, True], ids=['crew seat', "a person's session"])
@pytest.mark.parametrize('route', ROUTES)
def test_the_unmeasured_shape_starts_where_the_counted_handoff_stands_and_holds_on_the_plain_route(
        tmp_path, monkeypatch, route, human):
    handoff, (got, why) = gate(tmp_path, monkeypatch, unmeasured_turn(), route=route, human=human)
    if route == 'plain':
        assert got is None and why is not None, 'the plain route keeps its proof and its input hold'
    else:
        assert (got, why) == (handoff, None), 'the waiting-input check is lifted; the turn end is proved'


@pytest.mark.parametrize('route', ROUTES)
def test_input_still_waiting_is_lifted_only_where_the_counted_handoff_stands(tmp_path, monkeypatch, route):
    handoff, (got, why) = gate(tmp_path, monkeypatch, measured_turn(), route=route, pending=True)
    if route == 'plain':
        assert got is None and 'ship delivery' in why
    else:
        assert (got, why) == (handoff, None)


@pytest.mark.parametrize('route', ['counted', 'explicit'])
def test_a_later_turn_is_never_lifted(tmp_path, monkeypatch, route):
    """Waiting input is lifted; a later turn is not: a typed prompt after the handoff's turn holds every route."""
    rows = measured_turn() + [user_prompt(62, 'later', 'handoff-end'), assistant(63, 'later-answer', 'later'),
                              end(64, 'later-end', 'later-answer')]
    _, (got, why) = gate(tmp_path, monkeypatch, rows, route=route)
    assert got is None and why is not None


@pytest.mark.parametrize('route', ['counted', 'explicit'])
@pytest.mark.parametrize('hold', ['working', 'recovery', 'write-bound'])
def test_every_other_hold_still_refuses_the_proved_shape(tmp_path, monkeypatch, hold, route):
    _, (got, why) = gate(tmp_path, monkeypatch, unmeasured_turn(), route=route, working=hold == 'working',
                         hold=None if hold == 'working' else hold)
    assert got is None and why is not None


def test_the_window_still_binds_the_proved_turn(tmp_path, monkeypatch):
    rows = single_turn()
    rows[2] = end(53, 'handoff-end', 'answer')  # the turn ended before the handoff was posted
    _, (got, why) = gate(tmp_path, monkeypatch, rows)
    assert got is None and why is not None


def test_another_program_keeps_its_ordinary_proof(tmp_path, monkeypatch):
    seat = SimpleNamespace(harness=SimpleNamespace(name='codex'))
    selected = (None, None, dict(turn=dict(record='x', input_at=stamp(50))))
    assert handoff_refresh._counted_end(seat, 'x', selected, at(0), SimpleNamespace(at=at(54)), at(55)) is False
