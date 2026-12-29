"""A restart after a completed notice resumes the bound conversation exactly, on the real restart path, or ends nothing.

Real lifecycle and record adapters, synthetic processes and invented records, as test_cross_program_failover stands
them in. Seat.restart(notice=...) proves its exact resume under the seat's own lifecycle claim, before anything of the
old launch ends or a destination is recorded: the bound launch, pane, joined record and conversation, on the seat's own
pool and program. Where an ordinary restart would start fresh (a walled pool's move to another program's choice, a
screened record, a hand) or continue another conversation, it holds and the seat is left as it was. A finish cut short
after the destination was recorded resumes that target or leaves the seat down. Nothing of a real seat is read.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from quarterdeck import relaunch_intent
from quarterdeck.harness import resume_target
from quarterdeck.seat import NoticeBinding, NoticeResumeHeld

from .test_cross_program_failover import running, usage  # noqa: F401  (the fixture is used by name)

pytestmark = [pytest.mark.usefixtures('synthetic_disk_room'), pytest.mark.usefixtures('program_at_rest')]

CREW_AND_HUMAN = pytest.mark.parametrize('running', [False, True], indirect=True, ids=['crew', 'human'])


def unchanged(r, before, launches):
    assert r.seat.is_up and r.seat.launched() == before and r.launches == launches, 'the seat is left as it was'
    assert not relaunch_intent.pending(r.seat), 'no destination was recorded'


def bound(r):
    usage(r.svc, 'first', 0.2)  # its own pool has room: an ordinary restart would resume on it
    binding = r.seat.notice_binding()
    assert isinstance(binding, NoticeBinding) and binding.target is not None
    assert binding.record == r.seat.record() and binding.target.record == binding.record
    return binding


@CREW_AND_HUMAN
def test_the_bound_conversation_resumes_on_its_own_pool_and_program(running):
    r, seat = running, running.seat
    binding = bound(r)
    proof = seat.restart(notice=binding)
    assert 'resumed' in proof
    assert seat.launched().resume == 'synthetic-source' and seat.pool.name == 'first'
    assert seat.launched().harness == 'codex' and len(r.launches) == 1 and 'resume' in r.launches[0]


@CREW_AND_HUMAN
def test_a_walled_pool_that_would_move_to_another_program_holds_where_an_ordinary_restart_goes_fresh(running):
    r, seat = running, running.seat
    binding = bound(r)
    usage(r.svc, 'first', 1.0)  # walled after the binding: its next choice runs another program
    before, launches = seat.launched(), list(r.launches)
    with pytest.raises(NoticeResumeHeld) as raised:
        seat.restart(notice=binding)
    assert raised.value.dimension == 'fallback' and 'never starts a new conversation' in str(raised.value)
    unchanged(r, before, launches)
    with pytest.raises(NoticeResumeHeld):
        seat.notice_binding()  # nor is a new binding given while the move stands
    if not seat.session.human:
        # The ordinary route is unchanged: the same restart without the binding moves a crew seat, fresh, onto the
        # other program's choice.
        seat.restart()
        assert seat.pool.name == 'second' and seat.launched().harness == 'claude' and seat.launched().resume is None


@CREW_AND_HUMAN
def test_a_record_that_would_start_fresh_holds(running, monkeypatch):
    r, seat = running, running.seat
    binding = bound(r)
    monkeypatch.setattr(seat, '_screened', lambda: True)  # an ordinary restart would start it fresh
    before, launches = seat.launched(), list(r.launches)
    with pytest.raises(NoticeResumeHeld) as raised:
        seat.restart(notice=binding)
    assert raised.value.dimension == 'fresh-only'
    unchanged(r, before, launches)


@CREW_AND_HUMAN
@pytest.mark.parametrize('drift', ['conversation', 'launch', 'pane', 'record', 'unbound'])
def test_a_binding_that_is_not_the_seats_own_holds_before_anything_ends(running, drift):
    r, seat = running, running.seat
    binding = bound(r)
    changed = {
        'conversation': replace(binding, target=resume_target.Target('synthetic-other-conversation',
                                                                     binding.target.record)),
        'launch': replace(binding, launch_at='2001-01-01T00:00:00+00:00'),
        'pane': replace(binding, pane='%9'),
        'record': replace(binding, record=Path(binding.record).with_name('synthetic-other.jsonl')),
        'unbound': replace(binding, target=None),
    }[drift]
    before, launches = seat.launched(), list(r.launches)
    with pytest.raises(NoticeResumeHeld) as raised:
        seat.restart(notice=changed)
    assert raised.value.dimension == {'conversation': 'continuity', 'launch': 'launch', 'pane': 'launch',
                                      'record': 'record', 'unbound': 'binding'}[drift]
    unchanged(r, before, launches)


@CREW_AND_HUMAN
def test_a_target_that_changes_at_the_last_boundary_holds(running, monkeypatch):
    r, seat = running, running.seat
    binding = bound(r)
    real, calls = seat.notice_resume, []

    def later(given):
        calls.append(given)
        target = real(given)
        return target if len(calls) == 1 else resume_target.Target('synthetic-later', target.record)
    monkeypatch.setattr(seat, 'notice_resume', later)
    before, launches = seat.launched(), list(r.launches)
    with pytest.raises(NoticeResumeHeld) as raised:
        seat.restart(notice=binding)
    assert raised.value.dimension == 'changed' and len(calls) == 2
    unchanged(r, before, launches)


def test_a_restart_takes_one_binding_never_both(running):
    with pytest.raises(Exception) as raised:
        running.seat.restart(strict=('codex', 'synthetic'), notice=bound(running))
    assert 'never both' in str(raised.value)


def down(r):
    """As a finish cut short after its destination was recorded leaves it: the old launch retired, the record kept."""
    r.seat.move_to(r.seat.pool.name)
    r.live['pane'] = None
    (r.seat.trusted / 'launch.json').unlink()
    assert not r.seat.is_up and r.seat.launched() is None


@CREW_AND_HUMAN
def test_a_finish_cut_short_resumes_the_recorded_target_or_leaves_the_seat_down(running, monkeypatch):
    """The route records its own pool, resume and target before retirement, so the intent's finisher reaches
    _up_on_recorded_pool with resume and the saved target: that conversation exactly, or nothing."""
    r, seat = running, running.seat
    binding = bound(r)
    target = binding.target
    down(r)
    monkeypatch.setattr(seat, '_screened', lambda: True)
    with pytest.raises(resume_target.Unproved):
        seat._up_on_recorded_pool('first', 'codex', resume=True, expected=target)
    assert not seat.is_up and r.launches == [], 'left down: never a new conversation'
    monkeypatch.setattr(seat, '_screened', lambda: False)
    with pytest.raises(resume_target.Unproved):
        seat._up_on_recorded_pool('first', 'codex', resume=True,
                                  expected=resume_target.Target('synthetic-other-conversation', target.record))
    assert not seat.is_up and r.launches == []
    assert 'resumed' in seat._up_on_recorded_pool('first', 'codex', resume=True, expected=target)
    assert seat.launched().resume == 'synthetic-source'
