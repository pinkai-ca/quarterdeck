"""Where the orders start or move a seat whatever waits, the unrecorded-queue hold does not stop it (the captain's
order of 6 December, with the desk's conditions): a fresh start on the seat's counting handoff, and a crew seat's move
at a spent subscription. A person's seat at its limit stays, named on the line; a hand restart or a fresh start without
a counting handoff stays held. Stand-in seats only (test_restart_input_proof's), no live program."""
from types import SimpleNamespace

import pytest

from quarterdeck import idle, post, quota, record_follow, watch
from quarterdeck.harness import claude
from quarterdeck.service import Service

from .test_restart_input_proof import SESSION, direct_fresh, handed_off, queue_own_fresh, stand_in, went_ahead


@pytest.fixture(autouse=True)
def no_caller(monkeypatch):
    monkeypatch.delenv('QD_SEAT', raising=False)  # a seat of another ship running these tests is no caller here


def unrecorded_waits(r):
    """The program queued input whose text the record does not hold, and a textless dequeue followed. The stand-in's
    program version is not one the queue was measured on, so the hold stays open whatever turns follow."""
    for operation in ('enqueue', 'dequeue'):
        r.source.write(dict(type='queue-operation', operation=operation, sessionId=SESSION,
                            timestamp=post.now().isoformat()))
    state, hold = idle.reading(r.seat)
    assert hold is not None and hold.dimension == 'queue-unrecorded', (hold, state and state.queued)
    return state


@pytest.mark.parametrize('route', ['qd fresh', "the service's relaunch"])
@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_a_counting_handoff_starts_fresh_with_the_hold_open(tmp_path, monkeypatch, human, route):
    r = stand_in(tmp_path, monkeypatch, human=human, refresh=True)
    unrecorded_waits(r)  # before the refresh was asked: input after a handoff makes it stale
    handoff = handed_off(r)
    assert idle.reading(r.seat)[1].dimension == 'queue-unrecorded', 'the hold is still open at the fresh start'
    if route == 'qd fresh':
        proof = direct_fresh(r)()
    else:
        svc = Service(r.ship, r.seat.tmux)
        try:
            monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
            request = queue_own_fresh(r, monkeypatch)
            svc.requests()
            proof = request.with_suffix('.done').read_text()
        finally:
            svc.ledger.close()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    assert went_ahead(handoff) in proof.splitlines()


def test_without_a_counting_handoff_a_fresh_start_stays_held(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, refresh=True)
    unrecorded_waits(r)
    handed_off(r, stale=True)
    with pytest.raises(Exception):
        direct_fresh(r)()
    assert r.live['killed'] == [] and r.launches == []


def at_its_limit(tmp_path, monkeypatch, human):
    r = stand_in(tmp_path, monkeypatch, human=human)
    unrecorded_waits(r)
    monkeypatch.setattr(quota, 'current_walled', lambda seat, ledger: True)
    return r, SimpleNamespace(ledger=None)


def test_a_crew_seat_at_its_limit_moves_with_the_hold_open(tmp_path, monkeypatch):
    r, service = at_its_limit(tmp_path, monkeypatch, human=False)
    assert Service._wall_idle_hold(service, r.seat) is None


def test_a_persons_seat_at_its_limit_stays_and_is_named_on_the_line(tmp_path, monkeypatch):
    r, service = at_its_limit(tmp_path, monkeypatch, human=True)
    hold = Service._wall_idle_hold(service, r.seat)
    assert hold is not None and hold.dimension == 'queue-unrecorded'
    state = r.seat.harness.state(r.seat.record())
    monkeypatch.setattr(record_follow, 'state', lambda actual, path: state)
    step = watch._run_step('queue', r.seat, {}, None, None, None)
    assert ('seat_holds', f'worker: {claude.UNRECORDED_HOLD}', 'append') in step.ops


def test_the_quiet_check_lets_only_unrecorded_input_pass_and_only_for_a_handoff(tmp_path, monkeypatch):
    """The ship's own fresh start on a seat's handoff (fresh_handoff, Service.handoff_fresh) waits for its quiet
    moment: unrecorded queued input does not hold it there, other queued input does, and other acts keep waiting."""
    from dataclasses import replace
    r = stand_in(tmp_path, monkeypatch)
    state = unrecorded_waits(r)
    svc = Service(r.ship, r.seat.tmux)
    try:
        monkeypatch.setattr(svc, 'runtime', r.ship.runtime)
        quiet = lambda reading, **kw: svc.handoff_quiet(r.seat, reading, None, **kw)
        assert quiet(state, unrecorded=True) is None
        assert quiet(state) == ('queued', 'an input is queued in the seat'), 'any other act keeps waiting'
        mixed = replace(state, queued=(*state.queued, 'Synthetic typed'))
        assert quiet(mixed, unrecorded=True) == ('queued', 'an input is queued in the seat')
    finally:
        svc.ledger.close()
