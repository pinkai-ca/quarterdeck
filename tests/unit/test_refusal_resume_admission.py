"""No route continues a conversation its provider refused (refusal.resume_hold, resume_target.Refused).

Real lifecycle and record adapters, synthetic processes and invented Codex records, as test_cross_program_failover
stands them in. A refusal is the measured Codex form written into the stand-in record; the journal events are written
as the service writes them. Nothing of a real seat is read, and no provider is asked anything.
"""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from quarterdeck import cli, move_hold, record_follow, refusal, relaunch_intent, server_recovery
from quarterdeck import seat as seatmod
from quarterdeck.harness import resume_target
from quarterdeck.ship import load

from . import test_cross_program_failover as cross
from .refusal_ship import REFUSED
from .test_cross_program_failover import running, usage  # noqa: F401  (the fixture is used by name)
from .test_restart_resume_target import single_pool
from .test_ship_server_recovery import launch, reports, ship  # noqa: F401  (the fixture is used by name)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

CREW_AND_HUMAN = pytest.mark.parametrize('running', [False, True], indirect=True, ids=['crew', 'human'])


def refuse(shape, *, times=2):
    """The measured Codex form: refused turns in a row, the second of which reads as a refusal of the conversation."""
    for _ in range(times):
        turn = str(uuid4())
        shape.line('event_msg', {'type': 'task_started', 'turn_id': turn})
        shape.line('event_msg', {'type': 'task_complete', 'turn_id': turn, 'error': REFUSED,
                                 'last_agent_message': None})


def event(seat, record, stage, **extra):
    launch = refusal.launch_key(seat)
    return dict({'launch': launch, 'record': str(record), 'turn': launch['at'], 'code': 'cyber_policy',
                 'stage': stage, 'reason': None, 'successor': None, 'quarantined': [], 'notices': []}, **extra)


def settlement(held, later_record):
    at = held['launch']['at']
    from datetime import datetime, timedelta
    base = datetime.fromisoformat(at)
    return {'stage': refusal.SETTLED, 'launch': held['launch'], 'record': held['record'], 'turn': None,
            'quarantined': [], 'notices': [],
            'later': {'at': (base + timedelta(seconds=10)).isoformat(), 'record': str(later_record), 'harness': 'codex',
                      'started': (base + timedelta(seconds=11)).isoformat(),
                      'ended': (base + timedelta(seconds=12)).isoformat(), 'before': None}}


def conversation(r, case, monkeypatch):
    """Put the seat's one joined conversation into ``case``; return whether a resume of it must be held."""
    seat, record = r.seat, r.source.path
    runtime = seat.ship.runtime
    if case == 'clean':
        return False
    if case == 'refused':
        refuse(r.source)
        return True
    if case == 'turn-refused':  # one refused turn: the conversation goes on (refusal.NOTED), nothing holds it
        refuse(r.source, times=1)
        return False
    if case == 'journal-held':  # the record shows nothing now; the journal names this very conversation as refused
        refusal.save(runtime, seat.name, [event(seat, record, 'held', reason='synthetic hold')])
        return True
    if case == 'journal-claimed':
        refuse(r.source)
        refusal.save(runtime, seat.name, [event(seat, record, 'claimed')])
        return True
    if case == 'other-conversation':  # a refusal of another conversation of the same seat holds nothing here
        refusal.save(runtime, seat.name, [event(seat, record.with_name('synthetic-other.jsonl'), 'held',
                                                reason='synthetic hold')])
        return False
    if case == 'settled':  # this conversation's own held refusal, settled by a later completed turn
        held = event(seat, record, 'held', reason='synthetic hold', turn=None)
        refusal.save(runtime, seat.name, [held, settlement(held, record)])
        return False
    if case == 'unreadable-journal':
        refusal.path(runtime, seat.name).parent.mkdir(parents=True, exist_ok=True)
        refusal.path(runtime, seat.name).write_text('{not json')
        return True
    if case == 'unreadable-record':  # the identity reads; the turns do not: whether it was refused cannot be told
        def unreadable(member, path):
            raise OSError('synthetic unreadable record')
        monkeypatch.setattr(record_follow, 'state', unreadable)
        return True
    raise AssertionError(case)


CASES = ['clean', 'refused', 'turn-refused', 'journal-held', 'journal-claimed', 'other-conversation', 'settled',
         'unreadable-journal', 'unreadable-record']


def unchanged(r, before, launches):
    assert r.seat.is_up and r.seat.launched() == before and r.launches == launches, 'the seat is left as it was'
    assert not relaunch_intent.pending(r.seat), 'no destination was recorded'


@CREW_AND_HUMAN
@pytest.mark.parametrize('case', CASES)
@pytest.mark.usefixtures('program_at_rest')
def test_restart_holds_a_refused_conversation_before_anything_ends(running, case, monkeypatch):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)  # no wall: the restart stays on its own program
    held = conversation(r, case, monkeypatch)
    before, launches = seat.launched(), list(r.launches)
    if not held:
        assert 'resumed' in seat.restart()
        assert seat.launched().resume == 'synthetic-source'
        return
    with pytest.raises(resume_target.Refused) as raised:
        seat.restart()
    assert f'qd fresh {seat.name}' in str(raised.value)
    assert not isinstance(raised.value, resume_target.Unproved), 'no route falls back to a new conversation by itself'
    unchanged(r, before, launches)


def down(r):
    """As qd down leaves a seat whose program ended: its selection saved, its launch retired, its record retained."""
    r.seat.move_to(r.seat.pool.name)
    r.live['pane'] = None
    (r.seat.trusted / 'launch.json').unlink()
    assert not r.seat.is_up and r.seat.launched() is None


@CREW_AND_HUMAN
@pytest.mark.parametrize('pools', ['one', 'choices'])
@pytest.mark.parametrize('case', ['clean', 'refused', 'journal-held', 'other-conversation', 'settled',
                                  'unreadable-record'])
def test_up_of_a_down_seat_never_resumes_a_refused_conversation(running, case, pools, monkeypatch):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)  # its first choice has room: a resume on the same program
    if pools == 'one':
        single_pool(seat)
    held = conversation(r, case, monkeypatch)
    down(r)
    pool = seat.pool.name
    if not held:
        assert 'resumed' in seat.up()
        assert seat.launched().resume == 'synthetic-source'
        return
    with pytest.raises(resume_target.Refused, match=f'qd fresh {seat.name}'):
        seat.up()
    assert not seat.is_up and seat.launched() is None and r.launches == [], 'left down, nothing started'
    assert seat.pool.name == pool and not relaunch_intent.pending(seat), 'no selection or destination moved'


@CREW_AND_HUMAN
def test_a_down_seat_keeps_its_saved_pool_choice_and_a_fresh_start_carries_the_quarantine(running, monkeypatch):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)
    withheld = r.svc.store.new('order', 'issuer', seat.name, 'An invented order the provider refused.')
    kept = r.svc.store.new('order', 'issuer', seat.name, 'An invented order that stays open.')
    refuse(r.source)
    refusal.save(seat.ship.runtime, seat.name, [event(
        seat, r.source.path, 'held', reason='synthetic hold',
        quarantined=[{'message': withheld.id, 'sender': 'issuer', 'kind': 'order'}])])
    down(r)

    # Saving a pool choice only records a destination: it is open whatever the conversation.
    assert 'chosen for its next launch' in cli.choose_for_launch(seat, 'first')
    with pytest.raises(resume_target.Refused):
        seat.up()  # the saved choice runs the same program, so its launch would resume: held
    assert not seat.is_up

    proof = seat.up(resume=False)  # the explicit fresh start: a new conversation on the saved choice
    assert seat.is_up and seat.launched().resume is None and 'resumed' not in proof
    opening = r.launches[-1][-1]
    assert kept.id in opening and withheld.body not in opening, 'every open message but the refused one is carried'
    assert refusal.excluded(seat.ship.runtime, seat.name) == {withheld.id}, 'the quarantine stands'
    [kept_event] = refusal.load(seat.ship.runtime, seat.name)
    assert kept_event['stage'] == 'held', 'the evidence stays in the journal'


@pytest.mark.usefixtures('program_at_rest')
def test_an_explicit_fresh_start_proceeds_past_a_refused_conversation(running):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)
    refuse(r.source)
    refusal.save(seat.ship.runtime, seat.name, [event(seat, r.source.path, 'held', reason='synthetic hold')])
    proof = seat.fresh(explicit=True)
    assert seat.is_up and seat.launched().resume is None and 'resumed' not in proof
    assert [e['stage'] for e in refusal.load(seat.ship.runtime, seat.name)] == ['held']


@CREW_AND_HUMAN
@pytest.mark.parametrize('case', ['refused', 'clean'])
@pytest.mark.usefixtures('program_at_rest')
def test_a_service_relaunch_holds_a_refused_conversation(running, case, monkeypatch):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)
    held = conversation(r, case, monkeypatch)
    before, launches = seat.launched(), list(r.launches)
    if not held:
        assert 'resumed' in r.svc.relaunch(seat, True)
        return
    with pytest.raises(resume_target.Refused):
        r.svc.relaunch(seat, True)
    unchanged(r, before, launches)


# -- failover at a wall, to a pool of the same program ------------------------------------------------------------

SAME_PROGRAM = '''[ship]
name="synthetic"
[pools.first]
provider="openai"
[pools.second]
provider="openai"
[sessions.crew]
[seats.worker]
session="crew"
harness="codex"
model="synthetic-source"
effort="high"
pool=["first", "second"]
'''


@pytest.fixture
def same_program(monkeypatch):
    def declaration(tmp_path, choices):
        (tmp_path / 'ship.toml').write_text(SAME_PROGRAM)
        return load(tmp_path)
    monkeypatch.setattr(cross, 'declaration', declaration)


@pytest.fixture
def pair(same_program, running):
    return running


@pytest.mark.parametrize('case', ['clean', 'refused', 'journal-held', 'settled', 'unreadable-record'])
def test_failover_to_the_same_program_holds_a_refused_conversation(pair, case, monkeypatch):
    r, seat = pair, pair.seat
    usage(r.svc, 'first', 1.0)
    usage(r.svc, 'second', 0.0)
    held = conversation(r, case, monkeypatch)
    before, launches = seat.launched(), list(r.launches)
    r.svc.failover()
    if not held:
        assert seat.pool.name == 'second' and seat.launched().resume == 'synthetic-source'
        return
    assert seat.pool.name == 'first'
    unchanged(r, before, launches)
    reading, observed = move_hold.wall_reading(seat)
    assert observed and reading == f"move held for second: {move_hold.SELECTED['refused-conversation']}"
    [shown] = [text for (name, step), text in r.svc.seat_holds.items() if name == seat.name]
    assert shown == "move to second held: its provider refused the conversation it would resume; qd fresh starts a new one"
    r.svc.failover()
    assert r.launches == launches and seat.pool.name == 'first', 'held on every pass, never moved'
    logged = [line for line in r.svc.log_path.read_text().splitlines() if 'move to second held' in line]
    assert len(logged) == 1, 'said once while it stands'


def test_a_refusal_found_at_the_move_itself_leaves_the_seat_as_it_was(pair, monkeypatch):
    """The refusal is read at the move's own resume proof, before the old program is ended or a destination recorded."""
    r, seat = pair, pair.seat
    usage(r.svc, 'first', 1.0)
    usage(r.svc, 'second', 0.0)
    refuse(r.source)
    before, launches = seat.launched(), list(r.launches)
    r.svc.failover()
    assert seat.pool.name == 'first'
    unchanged(r, before, launches)
    [text] = [text for (name, step), text in r.svc.seat_holds.items() if name == seat.name]
    assert 'refused the conversation' in text


# -- tmux server recovery ----------------------------------------------------------------------------------------

@CREW_AND_HUMAN
@pytest.mark.parametrize('case', ['refused', 'clean', 'unreadable-journal'])
def test_server_recovery_leaves_a_refused_seat_down_and_says_why(running, case, monkeypatch):
    r, seat = running, running.seat
    usage(r.svc, 'first', 0.2)
    held = conversation(r, case, monkeypatch)
    reason = server_recovery.refused_hold(seat)
    if not held:
        assert reason is None
        return
    assert reason.startswith(f'{seat.name} stays down: ') and f'qd fresh {seat.name}' in reason


@pytest.mark.parametrize('found', ['before', 'at-launch'])
def test_server_recovery_pass_leaves_a_refused_seat_down_and_brings_the_rest(ship, monkeypatch, found):
    """The pass's own fixture (test_ship_server_recovery): the refusal reading is stood in for one seat, read either
    in the pass's first reading or only at that seat's own resume proof."""
    words = 'captain: its record ends in a refusal of its conversation (synthetic); qd fresh captain starts a new one'
    launch(ship.ship, 'captain')
    launch(ship.ship, 'worker-1')
    if found == 'before':
        monkeypatch.setattr(seatmod.Seat, 'resume_refused', lambda self: words if self.name == 'captain' else None)
    else:
        def require(self, *a, **kw):
            if self.name == 'captain':
                raise resume_target.Refused(words)
        monkeypatch.setattr(seatmod.Seat, 'resume_refused', lambda self: None)
        monkeypatch.setattr(seatmod.Seat, '_require_resume', require)
    shown = 'captain stays down: its record ends in a refusal of its conversation (synthetic); qd fresh captain ' \
            'starts a new one'
    outcome = server_recovery.pass_once(ship.service)
    assert outcome == 'recovered', 'a refusal hold is a seat left down, never a failed recovery'
    assert [name for name, _, _ in ship.calls] == ['worker-1'], 'nothing of the refused seat was started'
    assert 'captain' not in ship.upped and 'worker-1' in ship.upped
    data = server_recovery.read(ship.runtime)
    assert data['stopped'] is None and shown in data['held']
    assert shown in server_recovery.status(ship.runtime), 'the status line says it'
    assert any(shown in body for body in reports(ship))
