"""A seat's own relaunch request is decided between duties, in the quick lane, as a refresh request is.

Decided only once a pass, the desk's own 'qd fresh --release' was superseded by a crew message that opened a turn two
seconds after its asking turn ended. Taken at the first pause between duties, it is decided at that turn's proved end,
by every check of the full step: the person's input that comes first still retires it, an earlier request for its seat
still goes first, and another caller's request still waits for the full step. The seat, its readings and the clock are
stood in, as in test_request_human_claude_validation; the service's own request path runs. Names are synthetic."""

from __future__ import annotations

from quarterdeck import request_queue
from tests.unit.test_request_human_claude_validation import SEAT, desk, state, turn  # noqa: F401 (fixture)

PEER = 'engineer-larch'


def quick(desk, seconds):
    """One pause between duties at ``seconds``: the quick lane, never the full request step."""
    desk.now = desk.at(seconds)
    service = desk.service
    service.quick_request_scan = service.quick_request_retry = None
    service.drain_requests()


def test_an_own_request_is_decided_at_its_asking_turns_end_before_a_later_messages_turn(desk):
    desk.state = state(open_=True, input_at=-5)
    path = desk.ask(seconds=0)
    quick(desk, 1)
    assert desk.applied == [] and path.exists(), 'its asking turn is still open: it waits'
    desk.state = state(open_=False, input_at=-5, turns=[turn(-5, 3)])  # the asking turn ends, proved, at 3
    quick(desk, 3.2)  # the next pause between duties, before any message opens a turn at 5
    assert desk.applied == ['fresh'] and desk.answer(path) == f'{SEAT} fresh (synthetic proof)'
    desk.state = state(open_=True, input_at=5, input_id='input-larch-message', turns=[turn(-5, 3)])
    desk.tick(6)  # the full step, once a pass, after the message's turn began
    assert desk.applied == ['fresh'], 'decided once, already'


def test_left_to_the_full_step_the_later_messages_turn_supersedes_it(desk):
    """The case the quick lane mends: decided once a pass, after a message opened a later turn, it never applies."""
    desk.state = state(open_=True, input_at=-5)
    path = desk.ask(seconds=0)
    desk.tick(1)
    desk.state = state(open_=True, input_at=5, input_id='input-larch-message', turns=[turn(-5, 3)])
    desk.tick(6)
    assert desk.applied == []
    assert 'superseded by later input' in desk.answer(path) and not path.exists()


def test_in_the_quick_lane_the_persons_input_that_comes_first_still_retires_it(desk):
    desk.state = state(open_=True, input_at=-5)
    path = desk.ask(seconds=0)
    quick(desk, 1)
    desk.state = state(open_=True, input_at=6, input_id='input-larch-later')  # the person typed again
    quick(desk, 7)
    assert desk.applied == [] and 'superseded by later input' in desk.answer(path)
    assert not path.exists(), 'retired: it can never apply at a later turn'


def test_in_the_quick_lane_a_request_filed_after_its_turn_ended_is_still_refused(desk):
    desk.state = state(open_=True, input_at=-5, turns=[turn(-9, 0.5, index=0)])
    path = desk.ask(seconds=0)
    quick(desk, 1)
    assert desk.applied == [] and 'asking turn already ended' in desk.answer(path)


def test_behind_an_earlier_request_for_its_seat_it_waits_for_the_full_step_which_keeps_their_order(desk):
    calls = []
    answer = desk.service.answer

    def ordered(data):
        calls.append(data['kind'])
        return 'answered stop' if data['kind'] == 'stop' else answer(data)
    desk.service.answer = ordered
    desk.now = desk.at(-1)
    stop = request_queue.enqueue(desk.runtime, 'stop', dict(seat=SEAT, caller=PEER), name='r00000-stop')
    desk.state = state(open_=True, input_at=-5)
    path = desk.ask(seconds=0)
    quick(desk, 1)
    assert calls == [] and path.exists() and stop.exists(), 'the quick lane does not overtake the earlier request'
    desk.state = state(open_=False, input_at=-5, turns=[turn(-5, 3)])
    desk.tick(4)
    assert calls == ['stop', 'relaunch'] and desk.answer(stop) == 'answered stop'
    assert desk.applied == ['fresh']


def test_another_callers_relaunch_request_still_waits_for_the_full_step(desk):
    desk.state = state(open_=False, input_at=-5, turns=[turn(-5, 3)])
    path = desk.ask(caller=PEER, seconds=4)
    quick(desk, 4.5)
    assert desk.applied == [] and path.exists() and desk.answer(path) is None
    assert not request_queue.quick(request_queue.load(path), request_queue.metadata(path))


def test_only_a_claimed_own_relaunch_without_a_program_pin_is_quick():
    own = dict(caller=SEAT, own=dict(pane=1, pane_start='synthetic'))
    assert request_queue.quick(dict(kind='relaunch', seat=SEAT), own)
    assert not request_queue.quick(dict(kind='relaunch', seat=SEAT, program_pin={}), own)
    assert not request_queue.quick(dict(kind='relaunch', seat=SEAT), dict(own, caller=PEER))
    assert not request_queue.quick(dict(kind='relaunch', seat=SEAT), dict(caller=SEAT))
    assert not request_queue.quick(dict(kind='relaunch', seat=SEAT), dict(caller=SEAT, own=None))
    assert not request_queue.quick(dict(kind='stop', seat=SEAT), own)
    assert all(request_queue.quick(dict(kind=kind, seat=SEAT), {}) for kind in request_queue.QUICK_KINDS)
