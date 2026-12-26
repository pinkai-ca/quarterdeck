"""A refresh holds for a compaction that could start or recover its seat, and leaves that journal exactly as it was;
it never clears a compaction made ready or claimed after its checks. Stand-in journals, written by compaction's own
new() and save() and read by its own load(); the real act on the fake program, on a private tmux server."""
from __future__ import annotations

import pytest

from quarterdeck import compaction, handoff_refresh, seat as seatmod
from quarterdeck.service import Service

from .test_handoff_refresh import Case, ship  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def intent_text(case):
    message = case.store.new('report', 'worker-1', 'ship', 'synthetic attestation')
    return message.to_json() if isinstance(message.to_json(), str) else __import__('json').dumps(message.to_json())


def journal(case, state):
    data = compaction.new()
    data.update(count=3, reason='synthetic')
    if state == 'ready':
        data['ready'] = dict(binding='synthetic')
    elif state == 'automatic attestation':
        data['attestation'] = dict(revision='r1', report=intent_text(case), binding=dict(turn='synthetic'))
    elif state == 'a claimed transition':
        data['transition'] = dict(source=compaction.launch_key(case.now()), generation=data['generation'],
                                  handoff='ord-synthetic', witness=None)
    elif state == 'unpublished intents':
        data['intents'] = [intent_text(case)]
    elif state == 'an unresolved error':
        data['error'] = 'immutable intent publication unresolved; automatic fresh held'
    elif state == 'an open compaction request':
        data['request'] = intent_text(case)
    elif state == 'a reserved handoff':
        data['reserved'] = 'ord-synthetic-reserved'
    elif state == 'a manual attestation':
        data['manual_attestation'] = dict(launch=compaction.launch_key(case.now()), handoff='ord-x', digest='d',
                                          at='2026-12-01T00:00:00+00:00')
    elif state == 'a finished, disabled journal':
        data['disabled'] = True
    compaction.save(case.ship.runtime, 'worker-1', data)
    return compaction.path(case.ship.runtime, 'worker-1').read_bytes()


HOLDING = {'ready': 'a compaction fresh start of it is armed; the ship starts it on the first pass on which its checks '
                    'hold nothing',
           'automatic attestation': 'a compaction readiness of it is attested and not yet armed; its own arming '
                                    'request decides it',
           'a claimed transition': 'a compaction fresh start of it is claimed or unresolved',
           'unpublished intents': 'its compaction record holds unfinished work',
           'an unresolved error': 'its compaction record holds unfinished work',
           'unreadable': 'its compaction record cannot be read',
           'malformed': 'its compaction record cannot be read'}
FREE = ['an open compaction request', 'a reserved handoff', 'a manual attestation', 'a finished, disabled journal']


def damaged(case, state):
    target = compaction.path(case.ship.runtime, 'worker-1')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('{not json' if state == 'unreadable' else '{"version": 1, "generation": "g"}\n')
    return target.read_bytes()


@pytest.mark.parametrize('state', list(HOLDING))
@pytest.mark.parametrize('when', ['before the first check', 'before the second check',
                                  'between the second check and the disarm'])
def test_a_holding_compaction_refuses_the_act_and_is_left_exactly_as_it_was(ship, tmux, monkeypatch, state, when):
    case = Case(ship, tmux, monkeypatch)
    write = (lambda: damaged(case, state)) if state in ('unreadable', 'malformed') else (lambda: journal(case, state))
    saved = []
    if when == 'before the first check':
        saved.append(write())
    else:
        real, calls = handoff_refresh.check, []

        def then_write(*args, **kwargs):
            answer = real(*args, **kwargs)
            calls.append(1)
            if (when == 'before the second check' and len(calls) == 1) or (
                    when == 'between the second check and the disarm' and len(calls) == 2):
                saved.append(write())
            return answer
        monkeypatch.setattr(handoff_refresh, 'check', then_write)
    said = case.act()
    assert said.startswith('refused: ') and HOLDING[state] in said, said
    assert compaction.path(ship.runtime, 'worker-1').read_bytes() == saved[0], 'left exactly as it was'
    assert case.now().launched().pid == case.pid, 'nothing was ended'


@pytest.mark.parametrize('state', FREE + ['none'])
def test_what_starts_nothing_does_not_hold(ship, tmux, monkeypatch, state):
    case = Case(ship, tmux, monkeypatch)
    if state != 'none':
        journal(case, state)
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id), said
    data = compaction.load(ship.runtime, 'worker-1')
    assert data is None or (data['ready'] is None and data['transition'] is None and data['attestation'] is None)


def test_the_tick_cannot_start_the_seat_while_the_act_holds_it(ship, tmux, monkeypatch):
    """compaction.tick starts a seat only inside seat._lifecycle(automatic=True) (compaction.py, tick): during the act,
    after its disarm, that claim is refused, so a compaction made ready then cannot start the seat beside it."""
    from quarterdeck import lifecycle
    case = Case(ship, tmux, monkeypatch)
    real, refused = seatmod.Seat._fresh, []

    def during(seat, *args, **kwargs):
        journal(case, 'ready')  # made ready after the disarm, during the act
        try:
            with case.now()._lifecycle(automatic=True):
                pytest.fail('the tick could claim the seat during the act')
        except lifecycle.Busy:
            refused.append(1)
        return real(seat, *args, **kwargs)
    monkeypatch.setattr(seatmod.Seat, '_fresh', during)
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id) and refused == [1]
