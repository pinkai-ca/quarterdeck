"""An unread line in a record whose turn a subscription refusal then meets: the seat is held at its wall, visibly,
and never moved silently (Pike's ruling on the ledger change's edge cases).

Generated records of the measured 2.1.331 forms, read by the production reader, decided by the real Service's
failover, and shown by the human status reading (move_hold.wall_reading and watch.limit_state, which the status line
renders as a move alert). The door's screen is the measured empty composer at rest throughout. A clean control
moves, through its last boundary's own ready(); every unread shape holds, named. Three effects are kept apart:

- the lost chain: an unread line immediately before the refusal clears the chain tip, so the mid-turn refusal is not
  proved (_limit_refused_mid_turn returns None);
- unknown tools: any unread line makes the record's tools unknown for the rest of the record, so even a proved
  mid-turn refusal grants no allowance (the reader's mark needs every tool known), a watch turn's plan limit cannot
  close its turn (that closure needs every tool known too), and a later turn, after a gap, is held the same;
- the unknown usage step (548f4fd9): it keeps an ordinary turn with no earlier work open past the refusal, where the
  older reading's terminal path ended it. Read with that step taken out again (premend), each seat is held all the
  same, under the name pinned for it: the step changes one hold's name, never a move.

The provider's wall is recorded in every shape.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck import idle, lifecycle, move_hold, post, quota, subscription_choice, watch
from quarterdeck.door import Door
from quarterdeck.harness import claude
from quarterdeck.harness.limits import Usage
from quarterdeck.service import LIMIT_REFUSED

from tests.contract.test_claude_own_watch import AT, NEW, SESSION, row, tool, typed
from tests.unit.test_claude_plan_limit_turn import generated_rows, running  # noqa: F401 (the running fixture)
from tests.unit.test_idle_second_witness import NOTHING, text
from tests.unit.test_spent_only_walls import terminal_refusal_rows

UNREAD = 'not a row'
USAGE = dict(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0)
TURN_OPEN = f"{idle.REASONS['turn-open']}: no move weighed"
TOOLS_UNKNOWN = f"{idle.REASONS['tools-unknown']}: no move weighed"
REASON = {'turn-open': TURN_OPEN, 'tools-unknown': TOOLS_UNKNOWN}


def refusal(seconds=3, parent='result-a'):
    entry = terminal_refusal_rows(at=AT + timedelta(seconds=seconds), session=SESSION)[-1]
    entry.update(parentUuid=parent, version=NEW, uuid=f'refusal-{seconds}')
    return entry


def input_row(seconds=0, name='a', words='Synthetic task.'):
    return dict(typed(seconds, f'prompt-{name}', words), uuid=f'input-{name}')


def work(seconds=1, name='a'):
    """One answered tool round of turn NAME, its call measured."""
    call = tool(seconds, NEW, f'toolu_Read{name}', 'Read', file_path=f'/synthetic/{name}')
    call.update(uuid=f'call-{name}', parentUuid=f'input-{name}')
    call['message']['usage'] = dict(USAGE)
    result = row('user', seconds + 1, NEW, uuid=f'result-{name}', parentUuid=f'call-{name}', promptId=f'prompt-{name}',
                 sourceToolAssistantUUID=f'call-{name}', toolUseResult=dict(type='text'),
                 message=dict(role='user', content=[dict(type='tool_result', tool_use_id=f'toolu_Read{name}',
                                                         content='synthetic', is_error=False)]))
    return [call, result]


def answered(seconds, name):
    """Turn NAME's answer and its end."""
    return [row('assistant', seconds, NEW, uuid=f'reply-{name}', parentUuid=f'input-{name}',
                message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn', usage=dict(USAGE),
                             content=[dict(type='text', text='Synthetic reply.')])),
            row('system', seconds + 1, NEW, subtype='turn_duration', uuid=f'duration-{name}')]


def next_input():
    return input_row(4, 'b', 'Synthetic follow-up.')


def without_work(unread):
    rows = [dict(entry, version=NEW) for entry in terminal_refusal_rows(at=AT + timedelta(seconds=3), session=SESSION)]
    return [*rows[:-1], UNREAD, rows[-1]] if unread else rows


def watch_turn(unread):
    rows = generated_rows()
    return [*rows[:-1], UNREAD, rows[-1]] if unread else rows


def after_a_gap():
    """A first turn answered and ended; an unread line between the turns; then a clean second turn with its own work
    and its own refusal, in its own proved chain."""
    return [input_row(), *answered(1, 'a'), UNREAD, input_row(3, 'c', 'Synthetic second task.'), *work(4, 'c'),
            refusal(6, parent='result-c')]


SHAPES = {
    # ordinary turns after earlier work: the refusal is the open turn's own, for the move alone (LIMIT_REFUSED)
    'clean-after-work': lambda: [input_row(), *work(), refusal()],
    'unread-just-before': lambda: [input_row(), *work(), UNREAD, refusal()],
    'unread-early': lambda: [input_row(), UNREAD, *work(), refusal()],
    'unread-just-before-then-input': lambda: [input_row(), *work(), UNREAD, refusal(), next_input()],
    'unread-just-before-then-answered': lambda: [input_row(), *work(), UNREAD, refusal(), next_input(),
                                                 *answered(5, 'b')],
    'unread-gap-before-clean-turn': after_a_gap,
    # an ordinary turn with no earlier work, which the terminal path ends at the refusal
    'clean-without-work': lambda: without_work(False),
    'unread-without-work': lambda: without_work(True),
    # an inbox-watch turn, which the plan-limit path ends at the refusal
    'clean-watch': lambda: watch_turn(False),
    'unread-watch': lambda: watch_turn(True),
}

# Each shape's wall reading: (hold dimension or None, allowance or None), now and before the step (premend)
EXPECTED = {
    'clean-after-work': (None, LIMIT_REFUSED),
    'unread-just-before': ('turn-open', None),
    'unread-early': ('turn-open', None),
    'unread-just-before-then-input': ('turn-open', None),
    'unread-just-before-then-answered': ('tools-unknown', None),
    'unread-gap-before-clean-turn': ('turn-open', None),
    'clean-without-work': (None, None),
    'unread-without-work': ('turn-open', None),
    'clean-watch': (None, None),
    'unread-watch': ('turn-open', None),
}
HELD = sorted(name for name, (dimension, _) in EXPECTED.items() if dimension is not None)
PREMEND = {**{name: EXPECTED[name][0] for name in HELD}, 'unread-without-work': 'tools-unknown'}


def write(path, rows):
    path.write_text(''.join((entry if isinstance(entry, str) else json.dumps(entry)) + '\n' for entry in rows))


def before_the_step(monkeypatch):
    """The reader as it was before the unknown usage step: everything else of an unread line kept."""
    original = claude._Reader.unknown_tools

    def unknown_tools(self, *diagnostic):
        original(self, *diagnostic)
        if self.open is not None:
            self.open['usage'].pop(('unread', self.unread_steps - 1), None)
    monkeypatch.setattr(claude._Reader, 'unknown_tools', unknown_tools)


@pytest.fixture
def premend(monkeypatch):
    before_the_step(monkeypatch)


def proofs(monkeypatch):
    """What _limit_refused_mid_turn returned for each refusal row: the chain's own proof, before the tools clause."""
    seen = []
    original = claude._Reader._limit_refused_mid_turn

    def spy(self, entry, message):
        found = original(self, entry, message)
        seen.append(found)
        return found
    monkeypatch.setattr(claude._Reader, '_limit_refused_mid_turn', spy)
    return seen


def read(tmp_path, shape):
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / f'{SESSION}.jsonl'
    write(path, SHAPES[shape]())
    return path


# -- the reader: which effect stops the allowance ----------------------------------------------------------------

@pytest.mark.parametrize('shape, at, chain, tools, marked', [
    ('clean-after-work', 3, True, (), True),
    ('unread-just-before', 3, False, None, False),  # the lost chain, and unknown tools beside it
    ('unread-early', 3, True, None, False),  # the chain proved again by the turn's later rows: unknown tools alone
    ('unread-gap-before-clean-turn', 6, True, None, False),  # a later turn's own chain: the tools still unknown
])
def test_the_lost_chain_and_unknown_tools_each_withhold_the_allowance(tmp_path, monkeypatch, shape, at, chain, tools,
                                                                       marked):
    seen = proofs(monkeypatch)
    state = claude.state(read(tmp_path, shape))
    assert state.turn_open is True and state.pending_tools == tools
    assert (seen[-1] == claude.LimitRefused(AT + timedelta(seconds=at), f'limit:refusal-{at}')) is chain
    assert (getattr(state, '_limit_refused', None) is not None) is marked
    assert len(state.walls) == 1


@pytest.mark.parametrize('shape', ['unread-just-before-then-input', 'unread-just-before-then-answered'])
def test_the_next_input_ends_the_held_turn_with_its_usage_unknown(tmp_path, shape):
    state, turns = claude.read(read(tmp_path, shape))
    held = turns[0]
    assert held.input == 'Synthetic task.' and held.tokens.complete is False and held.tokens.unmeasured >= 1
    assert state.pending_tools is None, 'an unread line leaves the tools unknown for the rest of the record'


def test_the_clean_control_ends_its_turn_with_its_usage_known(tmp_path):
    path = tmp_path / f'{SESSION}.jsonl'
    write(path, [*SHAPES['clean-after-work'](), next_input()])
    state, turns = claude.read(path)
    assert turns[0].tokens.complete is True and state.pending_tools == ()


@pytest.mark.parametrize('shape, open_now, open_before', [
    ('clean-without-work', False, False),
    ('unread-without-work', True, False),  # the step keeps it open; before it, the terminal path ended it
    ('clean-watch', False, False),
    ('unread-watch', True, True),  # the plan limit's closure needs every tool known, with or without the step
])
def test_what_the_step_changes_in_a_turn_without_earlier_work(tmp_path, monkeypatch, shape, open_now, open_before):
    now = claude.state(read(tmp_path / 'now', shape))
    before_the_step(monkeypatch)
    before = claude.state(read(tmp_path / 'before', shape))
    assert (now.turn_open, before.turn_open) == (open_now, open_before)
    assert len(now.walls) == len(before.walls) == 1
    if shape.startswith('unread'):
        assert now.pending_tools is None and before.pending_tools is None


# -- the service: the move, and what a person reads ----------------------------------------------------------------

def at_wall(running, monkeypatch, rows):
    """The seat's record written, its provider's wall observed in the ledger as the service observes it, and its
    screen the measured empty composer at rest."""
    service, seat, path = running
    write(path, rows)
    state = seat.harness.state(path)
    assert len(state.walls) >= 1, "the provider's wall itself is recognized"
    service.ledger.quota.observe(str(path), seat.name, seat.pool.name, state.walls[-1], AT + timedelta(seconds=8))
    screen = seat.harness.screen(text(NOTHING))
    assert idle.at_rest(screen), 'the measured empty composer reads at rest'
    monkeypatch.setattr(Door, 'screen', lambda *_: screen)
    return service, seat


def failover(service, seat, monkeypatch):
    """The real failover; the transition itself synthetic, after the supplied last-boundary ready() is asked."""
    moves, readies = [], []

    def failover_to(target, *, ready=None, key_rule=False, recheck=False):
        assert recheck and ready is not None and not key_rule
        for _ in range(2):  # Seat checks under the claim and again immediately before retirement
            readies.append(ready())
            if not readies[-1]:
                return None
        moves.append(target)
        return 'synthetic move proof'
    monkeypatch.setattr(seat, 'failover_to', failover_to)
    monkeypatch.setattr(service, 'resumes_on', lambda *_: True)
    service._failover_seat(seat)
    return moves, readies


def shown(service, seat, decision):
    """The published wall decision, and the status line's move alert for this seat."""
    assert move_hold.wall_reading(seat) == (decision, True)
    held, unknown, alerts = watch.limit_state(service.ship, [seat])
    assert unknown == []
    [alert] = [line for line in alerts if line.startswith(f'{seat.name} ')]
    assert alert.startswith(f'{seat.name} at limit (') and alert.endswith(f' · {decision}'), 'shown with its reason'


@pytest.mark.parametrize('shape', sorted(SHAPES))
def test_the_wall_move_moves_the_controls_and_holds_every_unread_shape_visibly(running, monkeypatch, shape):
    service, seat = at_wall(running, monkeypatch, SHAPES[shape]())
    dimension, allowance = EXPECTED[shape]
    hold, granted = service._wall_move_reading(seat)
    assert (hold.dimension if hold is not None else None, granted) == (dimension, allowance)
    moves, readies = failover(service, seat, monkeypatch)
    if dimension is None:
        assert moves == ['second']
        assert readies == [True, True], 'each move passes admission and its last boundary'
        return
    assert moves == readies == [] and seat.pool.name == 'first', 'nothing moves silently'
    shown(service, seat, REASON[dimension])


@pytest.mark.parametrize('change', ['unchanged', 'lost refusal', 'new input', 'missing usage'])
def test_the_limit_resume_needs_the_same_proof_at_retirement(running, monkeypatch, change, synthetic_disk_room):
    service, seat = at_wall(running, monkeypatch, SHAPES['clean-after-work']())
    launch = seat.launched()
    monkeypatch.setattr(service, 'resumes_on', lambda *_: True)
    assert idle.move_reading(seat).hold.dimension == 'turn-open'
    assert service._wall_move_reading(seat) == (None, LIMIT_REFUSED)
    assert not subscription_choice.at_limit(service, seat, 'second').ready(), 'no implicit idle exception'

    checks, moves = [], []
    wall = service._wall_move_reading

    def observe(target):
        result = wall(target)
        if lifecycle.held_here(seat.ship.runtime, seat.name):
            assert post.admission_owner(seat.ship.runtime, seat.name) is not None
            checks.append(result)
        return result

    def transition(pool, *, key_rule):
        # Inside Seat.failover_to, after its first check. Stand in for the stop and launch alone.
        assert pool == 'second' and not key_rule and seat.launched() == launch
        assert checks == [(None, LIMIT_REFUSED)]
        if change == 'lost refusal':
            monkeypatch.setattr(type(seat.harness), 'limit_refused_turn', lambda *_: None)
        elif change == 'new input':
            write(seat.record(), SHAPES['clean-after-work']() + [next_input()])
        elif change == 'missing usage':
            service.ledger.record_usage('second', Usage((), datetime.now(timezone.utc), 'reading unavailable'))
            assert not quota.cached_open(seat.ship, service.ledger, 'second', seat)

        seat._final_down_binding(launch)
        moves.append(pool)
        return 'synthetic move proof'

    monkeypatch.setattr(service, '_wall_move_reading', observe)
    monkeypatch.setattr(seat, '_failover_to', transition)
    service._failover_seat(seat)
    assert checks[0] == (None, LIMIT_REFUSED)
    if change == 'unchanged':
        assert checks == [(None, LIMIT_REFUSED)] * 2
        assert moves == ['second']
    else:
        assert moves == [] and seat.launched() == launch and seat.pool.name == 'first'
        if change == 'lost refusal':
            assert len(checks) == 2 and checks[-1][1] is None


@pytest.mark.parametrize('shape', HELD)
def test_before_the_step_every_unread_shape_was_held_under_its_own_name(running, monkeypatch, premend, shape):
    service, seat = at_wall(running, monkeypatch, SHAPES[shape]())
    hold, granted = service._wall_move_reading(seat)
    assert (hold.dimension if hold is not None else None, granted) == (PREMEND[shape], None)
    moves, readies = failover(service, seat, monkeypatch)
    assert moves == readies == [] and seat.pool.name == 'first'
    shown(service, seat, REASON[PREMEND[shape]])
