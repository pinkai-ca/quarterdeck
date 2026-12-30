"""Generated stand-ins for the restart of a seat whose turn has stalled. Nothing is launched, typed or ended.

Every reading the route takes is a stand-in: the record's state (with the reader's measured step), the door's two
captures, the delivery inventory, the launch and its history, the human conditions and the relaunch itself, which
calls the stop boundary's own checks (end_proof.stalled and end_proof.last_check) as the real stop does.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import desk_hearing as dh, end_proof, idle, pending, post, request_queue, stalled_restart as sr
from quarterdeck.harness import resume_target
from quarterdeck.harness.claude import Progress, progress as progress_of  # the reader's own interface, not a stand-in
from quarterdeck.harness.types import ActiveTool, State
from quarterdeck.ship import ShipError

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
LAUNCHED = '2026-12-14T08:00:00+00:00'
L1 = dict(pane='%7', pid=101, at=LAUNCHED, harness='claude')
THRESHOLD = 900.0


@dataclass(frozen=True)
class Stalled(State):
    """A reader's state carrying the measured step the reader marks on its own reading (marked)."""

    progress_at: datetime | None = None
    progress_turn: int | str | None = 'turn-1'
    progress_sequence: int | str | None = None
    progress_line: int | str | None = 42
    progress_tail_known: bool | None = None
    progress_time_trusted: bool | None = None
    input_hold: str | None = None
    error_hold: str | None = None
    queue_holds: tuple = ()


def marked(state):
    """The reader's own reading: a copy with the measured step marked privately with the reader's own Progress, as
    the reader marks it (outside the fields, so a state rebuilt by dataclasses.replace carries none)."""
    copy = replace(state)
    if isinstance(state, Stalled) and state.progress_at is not None and state.turn_open is True:
        object.__setattr__(copy, '_progress', Progress(state.progress_at, state.progress_turn, state.progress_sequence,
                                                       state.progress_line, state.progress_time_trusted,
                                                       state.progress_tail_known))
    return copy


@dataclass(frozen=True)
class Screen:
    box: str | None = ''
    working: bool | None = True
    queued: int = 0
    unknown: bool = False
    interruption: bool = False
    starting: bool = False
    fresh: bool = False


def stalled_state(seconds=THRESHOLD, **changes) -> Stalled:
    """An open turn whose last step was SECONDS before T0, everything else proved quiet."""
    base = Stalled(turn_open=True, queued=(), pending_tools=(), active_tools=(), conversation='conv-1',
                   input_id='input-1', last_input_at=T0 - timedelta(hours=1), turns=3, completed_turns=(),
                   progress_at=T0 - timedelta(seconds=seconds), progress_sequence=7, progress_tail_known=True,
                   progress_time_trusted=True)
    return replace(base, **changes)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A crew worker, an office seat, the desk and a systems seat, with every reading as a stand-in."""
    runtime = tmp_path / 'runtime'
    record = tmp_path / 'conv-1.jsonl'
    record.write_text('{}\n')
    w = SimpleNamespace(now=T0, state=stalled_state(), screens=[Screen(), Screen()], texts=['frame', 'frame'],
                        results={}, complete=True, journals=[], conditions=None, launch=dict(L1), history=[LAUNCHED],
                        question=False, relaunch=None, stop_changes=None, early_changes=None, intent=None,
                        stopped=[], resumed=[],
                        record=record, alive=True, fresh_called=False)

    def seat_of(name, role, human):
        trusted = runtime / 'trusted' / name
        trusted.mkdir(parents=True, exist_ok=True)

        def launched():
            key = w.launch
            return SimpleNamespace(pane=key['pane'], pid=key['pid'], at=key['at'], harness=key['harness'],
                                   resume=w.resumed[-1] if w.resumed else 'conv-1', start='1')

        def pane():
            return SimpleNamespace(id=w.launch['pane'], pid=w.launch['pid'], dead=not w.alive)

        return SimpleNamespace(name=name, trusted=trusted, ship=ship, spec=SimpleNamespace(role=role),
                               session=SimpleNamespace(human=human), launched=launched, pane=pane,
                               join=lambda: SimpleNamespace(record=w.record),
                               record=lambda: w.record,
                               harness=SimpleNamespace(waiting_for_human=lambda state: w.question, name='claude',
                                                       state=lambda record: marked(w.state)))

    ship = SimpleNamespace(runtime=runtime, stalled_turn=THRESHOLD)
    seats = {'crew-a': seat_of('crew-a', 'worker', False), 'office-a': seat_of('office-a', 'office', True),
             'desk-a': seat_of('desk-a', 'desk', True), 'systems-a': seat_of('systems-a', 'systems', False)}
    ship.seats = {name: SimpleNamespace(name=name, role=seat.spec.role) for name, seat in seats.items()}
    w.seats = seats

    monkeypatch.setattr(sr, '_now', lambda: w.now)
    monkeypatch.setattr(dh, '_now', lambda: w.now)
    monkeypatch.setattr(dh, 'launch_key', lambda seat: dict(w.launch))
    monkeypatch.setattr(idle, 'reading', lambda seat, **kw: idle.Reading(w.state, None))

    class Door:
        def __init__(self, seat):
            self.reads = 0
            self.captured_text = None

        def screen(self):
            index = min(self.reads, len(w.screens) - 1)
            self.reads += 1
            self.captured_text = w.texts[index]
            return w.screens[index]

    from quarterdeck import door as doormod
    monkeypatch.setattr(doormod, 'Door', Door)

    class Attempts:
        def __init__(self, runtime_):
            pass

        def latest(self, seat=None):
            return dict(w.results)

        def inventory_complete(self):
            return w.complete

    monkeypatch.setattr(post, 'Attempts', Attempts)
    monkeypatch.setattr(pending, 'active', lambda seat, include_terminal=False: list(w.journals))

    def conditions(service, seat, *, now=None, launch=None):
        if w.conditions is not None:
            raise dh.Unproved(w.conditions)
        return dict(launch=launch)

    monkeypatch.setattr(dh, 'conditions', conditions)
    monkeypatch.setattr(dh, 'launches', lambda seat: list(w.history))
    monkeypatch.setattr(dh, 'pre_act_identity', lambda *a, **k: None)
    monkeypatch.setattr(dh, '_record_name', lambda seat: w.record.name)

    def destination(seat, step, conversation):
        intent = w.intent or {}
        target = intent.get('target')
        if intent.get('resume') is not True or not isinstance(target, dict) or target.get('id') != conversation:
            raise dh.StopRefused('its recorded destination is not a resume of its joined conversation')

    monkeypatch.setattr(dh, 'destination', destination)
    from quarterdeck import seat as seatmod
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: w.alive)

    def relaunch(service, seat, resume, *, reading=None, **kw):
        assert resume is True, 'a stall restart resumes, never starts fresh'
        assert sr.episode(seat)['phase'] == sr.ACTING, 'the act is recorded before anything ends'
        if isinstance(w.relaunch, resume_target.Unproved):
            raise w.relaunch
        if w.relaunch == 'refuse':
            service.request_wait = ('recovery', 'a recovery holds it')
            return None
        w.intent = dict(resume=True, target=dict(id='conv-1'), destination=dict(pool='fake', harness='claude'))
        if w.early_changes is not None:
            w.early_changes(w)  # before the stop's first reading
        # The stop boundary in end_proof.require's own order: a first reading, in which the open turn passes only for
        # the bound stall; the route's own check (last_check); a second reading. Nothing has ended yet.
        if not end_proof._stall_passes(seat, marked(w.state)):
            raise end_proof.Held(f'{seat.name}: not restarted; it is busy with a turn')
        if w.stop_changes is not None:
            w.stop_changes(w)  # between the first reading and the route's own check
        end_proof._LAST.get()(seat, 'restart')
        if not end_proof._stall_passes(seat, marked(w.state)):
            raise end_proof.Held(f'{seat.name}: not restarted; it is busy with a turn')
        w.stopped.append(seat.name)
        if isinstance(w.relaunch, ShipError):
            raise w.relaunch  # after the stop: the old program may have ended
        if w.relaunch != 'no-launch':
            w.launch = dict(L1, pane='%8', pid=102, at='2026-12-14T09:01:00+00:00')
            w.history.append(w.launch['at'])
            w.resumed.append('conv-9' if w.relaunch == 'wrong-conversation' else 'conv-1')
        return f'{seat.name} restarted'

    from quarterdeck import service as servicemod
    monkeypatch.setattr(servicemod.Service, '_relaunch', staticmethod(relaunch))
    from quarterdeck import fresh_handoff

    def no_fresh(*a, **k):
        w.fresh_called = True
        raise AssertionError('a stall restart never falls back to a fresh start')

    monkeypatch.setattr(fresh_handoff, 'resume_unproved', no_fresh)
    w.service = SimpleNamespace(request_wait=None, store=None, attempts=None, ship=ship)
    return w


def meta_for(w, seat, *, caller=None, asked=None, binding=None):
    """The metadata enqueue writes, with the binding read as the cli reads it at filing."""
    meta = dict(version=1, created_at=(asked or w.now - timedelta(seconds=1)).isoformat(), target=seat.name,
                target_launch=dict(w.launch),
                binding=binding if binding is not None else sr.qualify(seat, marked(w.state), now=w.now))
    if caller is not None:
        meta['caller'] = caller
    return meta


def act(w, name='crew-a', **kw):
    seat = w.seats[name]
    return sr.act(w.service, seat, meta_for(w, seat, **kw)), seat


# --- the measured step and its boundaries ----------------------------------------------------------------------------

def test_a_crew_turn_stalled_exactly_the_threshold_restarts_once_keeping_its_conversation(world):
    answer, seat = act(world)
    assert answer.startswith('crew-a: restarted as stalled, keeping its conversation; read back on its new launch.')
    assert world.stopped == ['crew-a'] and world.resumed == ['conv-1'] and not world.fresh_called
    data = sr.episode(seat)
    assert data['phase'] == sr.PROVED and data['binding']['step'] == [(T0 - timedelta(seconds=900)).isoformat(), 'turn-1', 7, 42]
    assert world.service.request_wait is None


def test_a_step_one_second_inside_the_threshold_is_refused_and_nothing_waits(world):
    world.state = stalled_state(899)
    seat = world.seats['crew-a']
    with pytest.raises(sr.Refused, match='made a step 899 s ago; a stall needs 900 s'):
        sr.qualify(seat, marked(world.state), now=world.now)
    answer = sr.act(world.service, seat, meta_for(world, seat, binding={'filed': 'earlier'}))
    assert answer.startswith('refused: crew-a: not restarted as stalled: its turn made a step 899 s ago')
    assert world.stopped == [] and world.service.request_wait is None and sr.episode(seat) is None


@pytest.mark.parametrize('changes, words', [
    (dict(progress_at=None), 'its stall mark is unknown'),
    (dict(progress_at=T0 + timedelta(seconds=1)), 'its stall mark is ahead of the clock'),
    (dict(progress_at=datetime.fromisoformat(LAUNCHED) - timedelta(seconds=1)), 'its stall mark predates its launch'),
    (dict(progress_sequence=None), 'its last step cannot be identified'),
    (dict(progress_sequence=True), 'its last step cannot be identified'),
    (dict(progress_turn=None), 'its last step cannot be identified'),
    (dict(progress_line=1.5), 'its last step cannot be identified'),
    (dict(progress_time_trusted=False), "its last step's time cannot be trusted"),
    (dict(progress_time_trusted=None), "its last step's time cannot be trusted"),
    (dict(progress_tail_known=False), 'an item the ship cannot read since its last step'),
    (dict(progress_tail_known=None), "items since its last step are unmeasured"),
    (dict(turn_open=False), 'its turn is not open; an ordinary restart applies'),
    (dict(turn_open=None), 'its turn state is unknown'),
    (dict(error_hold=None, open_tool='Bash'), 'a tool or background item it started is still running'),
    (dict(active_tools=(ActiveTool('Task', T0),)), 'a tool or background item it started is still running'),
    (dict(pending_tools=None), 'its tool state is unknown'),
    (dict(pending_tools=('Bash',)), 'a tool or background item it started is still running'),
    (dict(queued=('typed',)), 'input is queued in its program'),
    (dict(queued=None), 'what waits in its program cannot be read'),
    (dict(queue_error='unresolved'), 'what waits in its program cannot be settled'),
    (dict(conversation=None), 'its conversation is unknown'),
])
def test_each_unproved_part_of_the_stall_refuses_in_its_own_words(world, changes, words):
    with pytest.raises(sr.Refused, match=words.replace('(', r'\(').replace(')', r'\)')):
        sr.qualify(world.seats['crew-a'], marked(replace(world.state, **changes)), now=world.now)


def test_a_program_that_keeps_no_mark_and_holds_of_its_record_refuse(world):
    seat = world.seats['crew-a']
    with pytest.raises(sr.Refused, match='unknown'):
        sr.qualify(seat, State(turn_open=True, queued=(), pending_tools=()), now=world.now)
    other = SimpleNamespace(**{**vars(seat), 'harness': SimpleNamespace(name='codex', waiting_for_human=lambda s: False)})
    with pytest.raises(sr.Refused, match='keeps no stall mark'):
        sr.qualify(other, marked(world.state), now=world.now)
    for extra, words in ((dict(input_hold='unknown input'), 'an input of unknown standing'),
                         (dict(error_hold='unmeasured error'), 'a provider error'),
                         (dict(queue_holds=('task queue: held',)), 'what waits in its program cannot be settled')):
        with pytest.raises(sr.Refused, match=words):
            sr.qualify(seat, marked(replace(world.state, **extra)), now=world.now)


def test_a_question_waiting_for_a_person_is_not_a_stalled_turn(world):
    world.question = True
    with pytest.raises(sr.Refused, match='a question waits for a person'):
        sr.qualify(world.seats['crew-a'], marked(world.state), now=world.now)


# --- the stop boundary: the whole binding again ----------------------------------------------------------------------

@pytest.mark.parametrize('change, words', [
    (lambda w: setattr(w, 'state', replace(w.state, progress_sequence=8)), 'a newer step'),
    (lambda w: setattr(w, 'state', replace(w.state, progress_at=w.state.progress_at + timedelta(seconds=5),
                                           progress_sequence=8)), 'its turn made a step 895 s ago'),  # its own reason
    (lambda w: setattr(w, 'state', replace(w.state, conversation='conv-2')), 'a newer step'),
    (lambda w: setattr(w, 'state', replace(w.state, turns=4)), 'a newer step'),
    (lambda w: setattr(w, 'intent', dict(resume=False, target=None, destination={})), 'not a resume of its joined'),
])
def test_a_change_before_the_stop_refuses_with_nothing_ended(world, change, words):
    world.stop_changes = change
    answer, seat = act(world)
    assert answer.startswith('refused: crew-a: not restarted as stalled:') and words in answer
    assert world.stopped == [] and sr.episode(seat)['phase'] == sr.REFUSED


@pytest.mark.parametrize('field, value', [('progress_sequence', 8), ('progress_turn', 'turn-2'), ('progress_line', 43)])
def test_a_step_at_the_same_time_with_a_new_identity_is_a_new_step(world, field, value):
    seat = world.seats['crew-a']
    first = sr.qualify(seat, marked(world.state), now=world.now)
    later = sr.qualify(seat, marked(replace(world.state, **{field: value})), now=world.now)
    assert first['step'][0] == later['step'][0] and first != later
    assert json.loads(json.dumps(first)) == first  # the identity keeps across JSON
    assert sr.matcher(first)(seat, marked(replace(world.state, **{field: value}))) is False
    assert sr.matcher(first)(seat, marked(world.state)) is True


def test_a_first_reading_that_does_not_pass_is_uncertain_not_a_proved_cause(world):
    world.early_changes = lambda w: setattr(w, 'state', replace(w.state, progress_sequence=8))
    answer, seat = act(world)
    assert answer.startswith('refused:') and sr.HELD_AT_STOP in answer and world.stopped == []
    assert 'input waits' not in answer and sr.episode(seat)['refusal'] == sr.HELD_AT_STOP


def test_a_record_replaced_under_the_same_name_refuses_at_the_stop(world):
    def replace_record(w):
        newer = w.record.with_suffix('.new')
        newer.write_text('{}\n')  # made while the old file still stands, so it cannot share its inode
        os.replace(newer, w.record)
    world.stop_changes = replace_record
    answer, _ = act(world)
    assert 'a newer step, or its record changed' in answer and world.stopped == []


def test_a_binding_filed_earlier_that_no_longer_holds_is_refused_never_deferred(world):
    seat = world.seats['crew-a']
    filed = sr.qualify(seat, marked(world.state), now=world.now)
    world.state = replace(world.state, progress_sequence=8, progress_at=T0 - timedelta(seconds=950))
    answer = sr.act(world.service, seat, meta_for(world, seat, binding=filed))
    assert 'changed since the request was filed' in answer and world.stopped == []


def test_a_request_read_after_its_answer_time_is_refused(world):
    answer, seat = act(world, asked=T0 - timedelta(seconds=30))
    assert 'expired before the service read it; no deferred restart' in answer and world.stopped == []
    answer, _ = act(world, asked=T0 + timedelta(seconds=5))
    assert 'expired' in answer


def test_a_launch_other_than_the_one_filed_against_is_refused(world):
    seat = world.seats['crew-a']
    meta = meta_for(world, seat)
    meta['target_launch'] = dict(L1, pid=999)
    assert 'not the one the request was filed against' in sr.act(world.service, seat, meta)


# --- what waits in the program and in the ship's deliveries ----------------------------------------------------------

@pytest.mark.parametrize('result, words', [
    (None, 'not settled'), ('pending', 'not settled'), ('blind', 'not settled'), ('queued', 'not settled'),
    ('uncertain', 'not settled'), ('unacted', 'not settled'), ('typed', 'not settled'),
    ('mystery', 'a result the ship does not know'),
])
def test_every_unsettled_or_unknown_delivery_refuses(world, result, words):
    world.results = {'msg-a': 'delivered', 'msg-b': result}
    with pytest.raises(sr.Refused, match=words):
        sr.deliveries_settled(world.seats['crew-a'])


def test_an_incomplete_delivery_inventory_or_an_open_journal_refuses(world):
    seat = world.seats['crew-a']
    world.complete = False
    with pytest.raises(sr.Refused, match='inventory is incomplete'):
        sr.deliveries_settled(seat)
    world.complete = True
    world.journals = [SimpleNamespace(same_launch=lambda seat: True)]
    with pytest.raises(sr.Refused, match='not yet settled'):
        sr.deliveries_settled(seat)
    world.journals = [SimpleNamespace(same_launch=lambda seat: False)]
    sr.deliveries_settled(seat)


def test_settled_deliveries_and_a_post_still_waiting_in_the_store_do_not_hold(world):
    world.results = {name: name for name in sr.SETTLED}
    sr.deliveries_settled(world.seats['crew-a'])  # an undelivered message has no attempt: it waits, and is carried


def test_a_queued_delivery_beside_a_waiting_post_holds(world):
    world.results = {'msg-a': 'queued'}
    answer, _ = act(world)
    assert 'a delivery to it is not settled' in answer and world.stopped == []


@pytest.mark.parametrize('screens, texts, words', [
    ([Screen(box='draft'), Screen(box='draft')], ['f', 'f'], 'a draft is in its box'),
    ([Screen(box=None), Screen(box=None)], ['f', 'f'], 'its box cannot be read'),
    ([Screen(unknown=True), Screen(unknown=True)], ['f', 'f'], 'more than a stalled turn'),
    ([Screen(queued=1), Screen(queued=1)], ['f', 'f'], 'more than a stalled turn'),
    ([Screen(), Screen()], ['f', 'g'], 'changed while it was read'),
    ([None, None], [None, None], 'its screen cannot be read'),
])
def test_the_box_must_read_empty_twice_alike(world, screens, texts, words):
    world.screens, world.texts = screens, texts
    with pytest.raises(sr.Refused, match=words):
        sr.box(world.seats['crew-a'])


def test_the_working_sign_of_a_stalled_turn_does_not_refuse(world):
    world.screens = [Screen(working=True), Screen(working=True)]
    sr.box(world.seats['crew-a'])


# --- callers and person seats ------------------------------------------------------------------------------------

def test_the_desk_is_refused_here_and_kept_on_its_own_route(world):
    answer, _ = act(world, 'desk-a')
    assert "the desk's stall restart is qd recover desk" in answer and world.stopped == []


def test_an_office_seat_asked_by_a_systems_seat_is_refused(world):
    answer, _ = act(world, 'office-a', caller='systems-a')
    assert "the desk's or the operator's to ask" in answer and world.stopped == []


@pytest.mark.parametrize('missing', ['no message has waited ten minutes', 'its watch has not been absent ten minutes',
                                     'the Admiral has not been quiet twenty minutes', "its watch state is unknown"])
def test_each_human_condition_alone_refuses_an_office_seat(world, missing):
    world.conditions = missing
    answer, _ = act(world, 'office-a')
    assert missing in answer and world.stopped == []


def test_an_office_seat_with_all_three_conditions_restarts_from_the_operator_terminal(world):
    answer, _ = act(world, 'office-a')
    assert answer.startswith('office-a: restarted as stalled') and world.stopped == ['office-a']


def test_an_office_seat_asked_by_the_desk_needs_the_desk_proved_on_its_own_launch(world, monkeypatch):
    calls = []
    monkeypatch.setattr(dh, 'caller_proved', lambda service, ship, meta, role='systems': calls.append(role) or None)
    answer, _ = act(world, 'office-a', caller='desk-a')
    assert calls == ['desk'] and answer.startswith('office-a: restarted as stalled')  # proved as the desk's role
    monkeypatch.setattr(dh, 'caller_proved', lambda service, ship, meta, role='systems': "the caller's launch is not proved")
    world.launch = dict(L1)
    world.history = [LAUNCHED]
    answer, _ = act(world, 'office-a', caller='desk-a')
    assert "the caller's launch is not proved" in answer


def test_a_crew_seat_without_human_conditions(world):
    world.conditions = 'no message has waited ten minutes'
    answer, _ = act(world, 'crew-a')
    assert answer.startswith('crew-a: restarted as stalled')


# --- once only, uncertain, and every other hold ------------------------------------------------------------------

def test_an_unproved_resume_refuses_and_never_starts_fresh(world):
    world.relaunch = resume_target.Unproved('crew-a')
    answer, seat = act(world)
    assert 'its conversation cannot be resumed' in answer and not world.fresh_called
    assert sr.episode(seat)['phase'] == sr.REFUSED


def test_a_hold_met_on_the_way_refuses_once_and_leaves_nothing_waiting(world):
    world.relaunch = 'refuse'
    answer, seat = act(world)
    assert 'a recovery holds it' in answer and world.service.request_wait is None
    assert sr.episode(seat)['phase'] == sr.REFUSED


def test_a_fault_after_the_stop_is_uncertain_and_never_repeated_across_a_service_restart(world):
    world.relaunch = ShipError('the new launch failed')
    answer, seat = act(world)
    assert 'is uncertain' in answer and sr.episode(seat)['phase'] == sr.UNCERTAIN
    assert sr.status_words(seat) == 'crew-a: stall restart uncertain; not repeated'
    world.relaunch = None
    stopped = list(world.stopped)
    again = sr.act(SimpleNamespace(request_wait=None), seat, meta_for(world, seat))  # a new service: the file stands
    assert 'its last stall restart is uncertain; nothing more is done by itself' in again
    assert world.stopped == stopped


def test_a_launch_that_does_not_read_back_is_uncertain(world):
    world.relaunch = 'no-launch'
    answer, seat = act(world)
    assert 'no new launch reads back' in answer and sr.episode(seat)['phase'] == sr.UNCERTAIN


def test_a_new_launch_on_another_conversation_is_uncertain(world):
    world.relaunch = 'wrong-conversation'
    answer, seat = act(world)
    assert 'not on the same conversation' in answer and sr.episode(seat)['phase'] == sr.UNCERTAIN


def test_the_same_stall_acted_on_is_refused_and_a_new_one_opens_a_new_act(world):
    seat = world.seats['crew-a']
    binding = sr.qualify(seat, marked(world.state), now=world.now)
    sr._save(seat, dict(format=sr.VERSION, phase=sr.PROVED, binding=binding))
    with pytest.raises(sr.Refused, match='this stall was already acted on'):
        sr.bound(seat, binding)
    assert sr.bound(seat, {**binding, 'step': ['later', 8]})['phase'] == sr.PROVED
    sr._save(seat, dict(format=sr.VERSION, phase=sr.REFUSED, binding=binding))
    assert sr.bound(seat, binding)['phase'] == sr.REFUSED  # a refusal ended nothing: it may be asked again


def test_an_unreadable_act_record_is_never_taken_as_none(world):
    seat = world.seats['crew-a']
    sr.episode_path(seat).write_text('not json')
    with pytest.raises(sr.Refused, match='cannot be read'):
        sr.episode(seat)
    assert sr.status_words(seat) == 'crew-a: stall restart record unreadable'


def test_a_pending_readback_is_finished_without_replaying(world):
    seat = world.seats['crew-a']
    world.relaunch = None
    answer, _ = act(world)
    data = sr.episode(seat)
    sr._save(seat, {**data, 'phase': sr.PENDING})
    stopped = list(world.stopped)
    sr.complete(seat)
    assert sr.episode(seat)['phase'] == sr.PROVED and world.stopped == stopped


# --- end_proof's named exception ---------------------------------------------------------------------------------

def test_end_proof_admits_an_open_turn_only_for_the_named_binding(world):
    seat = world.seats['crew-a']
    assert end_proof._stall_passes(seat, marked(world.state)) is False  # never inferred
    binding = sr.qualify(seat, marked(world.state), now=world.now)
    with end_proof.stalled(sr.matcher(binding)):
        assert end_proof._stall_passes(seat, marked(world.state)) is True
        assert end_proof._stall_passes(seat, marked(replace(world.state, progress_sequence=8))) is False
    assert end_proof._stall_passes(seat, marked(world.state)) is False


def test_end_proofs_two_readings_compare_the_measured_step(world):
    one = end_proof._stamp(marked(world.state), 'claude')
    assert one != end_proof._stamp(marked(replace(world.state, progress_sequence=8)), 'claude')
    assert end_proof._stamp(State()) == end_proof._stamp(State())  # a reader without the mark compares as before


def test_a_stalled_screen_may_show_its_working_sign_but_nothing_else(world):
    assert end_proof._stalled_screen(Screen(working=True))
    assert not end_proof._stalled_screen(Screen(box='draft'))
    assert not end_proof._stalled_screen(Screen(queued=1))


# --- filing and the desk's own route -----------------------------------------------------------------------------

def test_the_binding_rides_in_the_metadata_alone(world, tmp_path):
    runtime = tmp_path / 'filed'
    path = request_queue.enqueue(runtime, 'stall-restart', dict(seat='crew-a', target='crew-a', target_launch=dict(L1),
                                                                binding={'step': ['x', 1]}))
    body = json.loads(path.read_text())
    meta = request_queue.metadata(path)
    assert body == dict(kind='stall-restart', seat='crew-a')
    assert meta['binding'] == {'step': ['x', 1]} and meta['target'] == 'crew-a' and 'caller_proof' not in meta


def test_the_desks_restart_step_admits_only_a_stall_bound_at_filing(world):
    seat = world.seats['desk-a']
    bound_now = sr.qualify(seat, marked(world.state), now=world.now)
    meta = dict(created_at=(world.now - timedelta(seconds=1)).isoformat(), stall=bound_now)
    assert dh._stall(world.service, seat, meta) == bound_now  # on the reader's own reading, not the idle one
    assert dh._stall(world.service, seat, {**meta, 'stall': {**bound_now, 'step': ['x', 1]}}) == \
        'its stall changed since the request was filed'
    late = {**meta, 'created_at': (world.now - timedelta(seconds=30)).isoformat()}
    assert dh._stall(world.service, seat, late) == 'its stall was not read within its answer time'
    world.state = stalled_state(100)
    assert dh._stall(world.service, seat, meta).startswith('it is not proved stalled')


def test_the_watch_absence_is_observed_for_every_person_seat_and_no_crew_seat(world):
    assert dh.is_person(world.seats['office-a']) and dh.is_person(world.seats['desk-a'])
    assert not dh.is_person(world.seats['crew-a'])
    assert Path(sr.episode_path(world.seats['crew-a'])).name == 'stall-restart.json'


# --- the reader's own reading, never a rebuilt one -------------------------------------------------------------------

def own_watch_state():
    """A stalled turn whose only running tool is the seat's own registered inbox watch."""
    return stalled_state(pending_tools=('Bash',), active_tools=(ActiveTool('Bash', T0 - timedelta(hours=1),
                                                                           T0 - timedelta(hours=1)),))


def test_a_registered_own_watch_is_set_aside_without_losing_the_readers_mark(world, monkeypatch):
    from quarterdeck import inbox_watch
    monkeypatch.setattr(inbox_watch, 'current', lambda seat, started, watch_calls=None: True)
    seat = world.seats['crew-a']
    reading = marked(own_watch_state())
    rebuilt = idle.execution(seat, reading)
    assert rebuilt.pending_tools == () and progress_of(rebuilt) is None  # replace() drops the private mark
    with pytest.raises(sr.Refused, match='unknown'):
        sr.qualify(seat, rebuilt, now=world.now)  # a rebuilt state never stands in for the reader's reading
    assert sr.qualify(seat, reading, now=world.now)['step'][1:] == ['turn-1', 7, 42]
    world.state = own_watch_state()
    answer, _ = act(world)
    assert answer.startswith('crew-a: restarted as stalled') and world.stopped == ['crew-a']


def test_an_unregistered_watch_is_still_a_running_tool(world, monkeypatch):
    from quarterdeck import inbox_watch
    monkeypatch.setattr(inbox_watch, 'current', lambda seat, started, watch_calls=None: False)
    with pytest.raises(sr.Refused, match='still running'):
        sr.qualify(world.seats['crew-a'], marked(own_watch_state()), now=world.now)


def test_no_stall_decision_reads_the_idle_reading(world, monkeypatch):
    def refused(seat, **kw):
        raise AssertionError('the idle reading rebuilds the state and drops the mark')
    monkeypatch.setattr(idle, 'reading', refused)
    answer, _ = act(world)
    assert answer.startswith('crew-a: restarted as stalled')
    world.launch, world.history = dict(L1), [LAUNCHED]  # the desk on its own launch, not the one the crew act made
    seat = world.seats['desk-a']
    meta = dict(created_at=(world.now - timedelta(seconds=1)).isoformat(),
                stall=sr.qualify(seat, marked(world.state), now=world.now))
    assert isinstance(dh._stall(world.service, seat, meta), dict)


def test_an_unreadable_record_refuses_in_words(world):
    seat = world.seats['crew-a']
    broken = SimpleNamespace(**{**vars(seat), 'record': lambda: (_ for _ in ()).throw(OSError('gone'))})
    with pytest.raises(sr.Refused, match='its record cannot be read'):
        sr.record_now(broken)


def test_a_pending_readback_shows_on_the_status_line(world):
    seat = world.seats['crew-a']
    sr._save(seat, dict(format=sr.VERSION, phase=sr.PENDING))
    assert sr.status_words(seat) == 'crew-a: stall restart readback pending; finished by the service, never repeated'


# --- an act its service left acting ------------------------------------------------------------------------------------

def acting(world, name='crew-a', **actor):
    """An act recorded acting, by the actor given (by default this very process, as the service records it)."""
    seat = world.seats[name]
    binding = sr.qualify(seat, marked(world.state), now=world.now)
    data = dict(format=sr.VERSION, phase=sr.ACTING, caller=None, launch=dict(L1), binding=binding,
                at=world.now.isoformat(), before=dict(at=LAUNCHED, record='conv-1.jsonl', conversation='conv-1'),
                result_launch=None, history=[], actor={**sr.actor(), **actor})
    sr._save(seat, data)
    return seat, data


def test_the_act_records_its_service_before_anything_ends(world):
    answer, seat = act(world)
    assert answer.startswith('crew-a: restarted as stalled')
    assert sr.episode(seat)['actor']['pid'] == os.getpid() and sr.episode(seat)['phase'] == sr.PROVED


@pytest.mark.parametrize('actor', [dict(boot='another boot'), dict(pid=0), dict(start=None), 'unrecorded', 'gone'])
def test_an_interrupted_act_is_made_uncertain_once_and_kept(world, monkeypatch, actor):
    if actor == 'gone':
        seat, data = acting(world)
        world.alive = False  # its service process no longer runs
    elif actor == 'unrecorded':
        seat, data = acting(world)
        data = {k: v for k, v in data.items() if k != 'actor'}
        sr._save(seat, data)
    else:
        seat, data = acting(world, **actor)
        data = sr.episode(seat)
    from quarterdeck import alarms
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: told.append((key, body, kw)))
    assert sr.status_words(seat) == 'crew-a: stall restart interrupted; uncertain; not repeated'
    sr.alarm(world.service, seat)  # told already, before the service records it as uncertain
    sr.complete(seat)
    after = sr.episode(seat)
    assert after['phase'] == sr.UNCERTAIN and after['interrupted'] is True and after['uncertain'] == sr.INTERRUPTED
    assert {k: v for k, v in after.items() if k not in ('phase', 'interrupted', 'uncertain')} == \
        {k: v for k, v in data.items() if k != 'phase'}  # every binding and outcome it recorded is kept
    sr.alarm(world.service, seat)
    assert told[0][0] == told[1][0] == [data['at'], 'uncertain', 'interrupted']  # one uncertainty: one report
    assert 'interrupted' in told[0][1] and told[0][2]['initial'] == ['systems-a']
    assert sr.status_words(seat) == 'crew-a: stall restart uncertain; not repeated'
    with pytest.raises(sr.Refused, match='uncertain'):
        sr.bound(seat, data['binding'])  # never retried by itself
    sr.complete(seat)
    assert sr.episode(seat) == after  # nothing more is done


def test_an_act_still_in_progress_is_shown_and_left_alone(world, monkeypatch):
    seat, data = acting(world)  # this very process, alive on this boot
    from quarterdeck import alarms
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: told.append(key))
    assert sr.in_progress(data) and sr.status_words(seat) == 'crew-a: stall restart in progress'
    sr.complete(seat)
    sr.alarm(world.service, seat)
    assert sr.episode(seat) == data and told == [None]
    with pytest.raises(sr.Refused, match='acting'):
        sr.bound(seat, data['binding'])


def test_the_stop_refuses_a_joined_conversation_that_is_not_the_bound_one(world, monkeypatch):
    monkeypatch.setattr(dh, '_record_name', lambda seat: 'conv-other.jsonl')
    answer, seat = act(world)
    assert answer.startswith('refused:') and 'joined conversation changed' in answer and world.stopped == []


# --- the desk's restart step with a bound stall ---------------------------------------------------------------------

@pytest.fixture
def desk(world, monkeypatch):
    monkeypatch.setattr(dh, 'caller_proved', lambda *a, **k: None)
    monkeypatch.setattr(dh, '_spent', lambda *a, **k: None)
    monkeypatch.setattr(dh, '_bound', lambda seat, step, identifier: (None, None))
    seat = world.seats['desk-a']
    meta = dict(target='desk-a', caller='systems-a', step=dh.RESTART, episode='e1', target_launch=dict(L1),
                created_at=(world.now - timedelta(seconds=1)).isoformat(),
                stall=sr.qualify(seat, marked(world.state), now=world.now))
    return seat, meta


@pytest.mark.parametrize('change', ['ended', 'new step', 'late', 'fresh step'])
def test_a_bound_stall_is_honoured_or_refused_never_an_ordinary_restart(world, monkeypatch, desk, change):
    seat, meta = desk
    monkeypatch.setattr(dh, 'admitted', lambda seat, reading: None)  # the ordinary reading would admit it now
    if change == 'ended':
        world.state = replace(world.state, turn_open=False)
        words = 'its turn is not open'
    elif change == 'new step':
        world.state = replace(world.state, progress_sequence=8)
        words = 'its stall changed since the request was filed'
    elif change == 'late':
        meta = {**meta, 'created_at': (world.now - timedelta(seconds=30)).isoformat()}
        words = 'its stall was not read within its answer time'
    else:
        meta = {**meta, 'step': dh.FRESH}
        from quarterdeck import refused_fresh
        monkeypatch.setattr(refused_fresh, 'record', lambda *a, **k: None)
        words = 'a stall binds its restart step alone'
    answer = dh.act(world.service, seat, meta)
    assert answer.startswith('refused:') and words in answer
    assert world.stopped == [] and dh.episode(seat) is None  # nothing recorded, nothing ended


def test_an_unbound_recovery_keeps_its_ordinary_admission(world, monkeypatch, desk):
    seat, meta = desk
    meta = {k: v for k, v in meta.items() if k != 'stall'}

    def no_stall(*a, **k):
        raise AssertionError('an unbound recovery never reads a stall')
    monkeypatch.setattr(dh, '_stall', no_stall)
    monkeypatch.setattr(dh, 'admitted', lambda seat, reading: 'its turn is open')
    assert dh.act(world.service, seat, meta) == dh._refusal(seat, 'its turn is open')


def desk_acting(seat, **changes):
    data = dict(format=dh.VERSION, reason=dh.REASON, episode='e1', step=dh.RESTART, phase=dh.ACTING, caller='systems-a',
                launch=dict(L1), at=T0.isoformat(), result_launch=None, history=[],
                before=dict(at=LAUNCHED, record='conv-1.jsonl', conversation='conv-1'),
                stall={'step': ['x', 1]}, actor={**sr.actor(), 'boot': 'another boot'})
    data.update(changes)
    dh._save(seat, data)
    return data


def test_an_interrupted_desk_stall_restart_is_made_uncertain_and_kept(world, desk):
    seat, _ = desk
    data = desk_acting(seat)
    assert dh.status_words(seat) == 'desk-a: recovery restart of a stall interrupted; uncertain; not repeated'
    dh.complete(seat)
    after = dh.episode(seat)
    assert after['phase'] == dh.UNCERTAIN and after['interrupted'] is True and after['stall'] == data['stall']
    assert dh.status_words(seat) == 'desk-a: recovery restart uncertain; not repeated'


def test_a_desk_stall_restart_in_progress_and_an_ordinary_step_are_left_alone(world, desk):
    seat, _ = desk
    data = desk_acting(seat, actor=sr.actor())
    assert dh.status_words(seat) == 'desk-a: recovery restart of a stall in progress'
    dh.complete(seat)
    assert dh.episode(seat) == data
    ordinary = desk_acting(seat, stall=None, actor=None)  # ordinary recovery is not widened
    dh.complete(seat)
    assert dh.episode(seat) == ordinary and dh.status_words(seat) is None


# --- the quick lane between duties ---------------------------------------------------------------------------------

def test_a_stall_request_is_taken_between_duties_and_a_plain_recovery_is_not():
    assert request_queue.STALL_KINDS <= request_queue.QUICK_SCAN
    assert request_queue.quick(dict(kind='stall-restart', seat='crew-a'), {})
    assert request_queue.quick(dict(kind='recover', seat='desk-a'), dict(stall={'step': ['x', 1]}))
    assert not request_queue.quick(dict(kind='recover', seat='desk-a'), dict(step='restart'))
    assert not request_queue.quick(dict(kind='recover', seat='desk-a'), dict(stall=None))
    assert not request_queue.quick(dict(kind='stall-restart'), {})


def test_between_duties_a_stall_request_never_overtakes_an_earlier_request_for_its_seat():
    import inspect
    from quarterdeck.service import Service
    source = inspect.getsource(Service._requests)
    assert "('refresh', 'relaunch', 'press', 'type', *request_queue.STALL_KINDS)" in source
    assert source.index('request_queue.STALL_KINDS') < source.index('request_queue.claim(path, raw, meta)')
