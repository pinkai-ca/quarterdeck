"""Generated input and a stand-in terminal at the ordinary submit boundary."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import drill, idle, paste_refusal, pending, post, turn_failure
from quarterdeck.door import Door, Reading
from quarterdeck.harness.pi import PiHarness
from quarterdeck.harness.types import Screen
from quarterdeck.tmux import TmuxError


@pytest.fixture
def transport(tmp_path, monkeypatch):
    ship = SimpleNamespace(runtime=tmp_path)
    exercise = drill.Drill(ship, Mock())
    order = exercise.store.new('order', 'ship', 'worker', 'Read the synthetic message.')
    payload = post.delivered_forms(order)[0]
    pane = SimpleNamespace(id='%1', pid=123, width=120, height=40, in_mode=False)
    launch = SimpleNamespace(at=post.now().isoformat())
    record = tmp_path / 'generated.jsonl'
    frame = SimpleNamespace(box=payload)
    calls = []

    def read_screen(door):
        calls.append('screen')
        door.captured_pane = pane
        return Screen(frame.box or '', box=frame.box, working=False)

    def owned_record():
        calls.append('record')
        return record if record.is_file() else None

    def accept(text):
        row = dict(type='message', timestamp=post.now().isoformat(),
                   message=dict(role='user', content=[dict(type='text', text=text)]))
        with record.open('a') as stream:
            stream.write(json.dumps(row) + '\n')
        frame.box = ''

    tmux = SimpleNamespace(pane=lambda name: pane, keys=Mock())
    seat = SimpleNamespace(ship=ship, name='worker', session=SimpleNamespace(human=False), is_up=True,
                           spec=SimpleNamespace(), pane=lambda: pane, launched=lambda: launch,
                           harness=PiHarness(), tmux=tmux, record=owned_record,
                           fresh=Mock(return_value='worker · fresh · 1 thread indexed'))
    attempt = exercise.attempts.open(order, seat.name, pane.id, pane.pid, launch.at)
    proof = pending.Proof.begin(seat, attempt, payload)
    proof.save(phase='pasting', shown=payload)
    exercise.attempts.close(attempt, 'blind', 'synthetic unsettled delivery')
    service = SimpleNamespace(runtime=tmp_path, store=exercise.store, attempts=exercise.attempts,
                              _deliver_claimed=Mock(side_effect=AssertionError('unexpected repeat')))
    monkeypatch.setattr(Door, 'screen', read_screen)
    monkeypatch.setattr(Door, 'activity_screen', read_screen)
    return SimpleNamespace(seat=seat, service=service, proof=proof, pane=pane, tmux=tmux, frame=frame,
                           payload=payload, order=order, record=record, calls=calls, accept=accept,
                           exercise=exercise)


def saved(transport):
    return json.loads(transport.proof.path.read_text())


@pytest.mark.parametrize('failure', ['before Enter', 'after Enter', 'both submits'])
def test_submit_error_reaches_one_record_first_settlement(transport, failure):
    trial = transport
    enters = []

    def keys(pane_id, key):
        assert (pane_id, key) == (trial.pane.id, 'Enter')
        first = trial.tmux.keys.call_count == 1
        if (failure == 'before Enter' and first) or failure == 'both submits':
            raise TmuxError('ordinary generated diagnostic output')
        enters.append(key)
        trial.accept(trial.frame.box)
        if first:
            raise TmuxError('ordinary generated diagnostic output')

    trial.tmux.keys.side_effect = keys
    assert 'submit outcome uncertain' in pending.submit(trial.service, trial.seat)
    raised = saved(trial)
    assert raised['phase'] == 'pasting' and raised['look']['outcome'] == pending.SUBMIT_RAISED
    assert raised['submit_raise']['cause'] == 'TmuxError'
    assert 'ordinary generated diagnostic output' not in trial.proof.path.read_text()

    trial.calls.clear()
    pending.one_look(trial.service, trial.seat)
    assert trial.calls[0] == 'record'
    if failure == 'after Enter':
        assert trial.calls == ['record'] and trial.tmux.keys.call_count == 1
        assert saved(trial)['phase'] == 'delivered'
    else:
        assert trial.tmux.keys.call_count == 2
        assert saved(trial)['look']['outcome'] == ('held' if failure == 'both submits' else 'submitted')
    before = trial.tmux.keys.call_count
    assert pending.one_look(trial.service, trial.seat) == []
    assert trial.tmux.keys.call_count == before
    trial.service._deliver_claimed.assert_not_called()
    assert len(enters) == (0 if failure == 'both submits' else 1)
    if enters:
        assert len(trial.record.read_text().splitlines()) == 1


def test_empty_idle_composer_with_no_record_holds_and_never_repeats(transport, monkeypatch):
    """No record joined: the message's absence is not proved, so the one look holds with what to do."""
    trial = transport

    def interrupted(pane_id, key):
        trial.frame.box = ''
        raise TmuxError('ordinary generated diagnostic output')

    trial.tmux.keys.side_effect = interrupted
    monkeypatch.setattr(idle, 'reading', lambda seat: (None, None))
    pending.submit(trial.service, trial.seat)
    pending.one_look(trial.service, trial.seat)
    pending.one_look(trial.service, trial.seat)
    trial.service._deliver_claimed.assert_not_called()
    look = saved(trial)['look']
    assert look['outcome'] == 'held' and 'no record is joined to this launch' in look['saw']
    assert not trial.record.exists()


def test_empty_idle_composer_with_a_proved_absence_can_repeat_once(transport, monkeypatch):
    trial = transport
    # Joined before the delivery, which journalled its window: one earlier input of another text, read whole.
    seed = json.dumps(dict(type='message', timestamp=post.now().isoformat(), message=dict(
        role='user', content=[dict(type='text', text='An earlier synthetic input.')])))
    trial.record.write_text(seed + '\n')
    trial.proof.save(record=str(trial.record), record_window=pending.record_window(trial.record))
    monkeypatch.setattr(trial.seat.harness, 'append_only_record', 'synthetic: this stand-in record is only appended to',
                        raising=False)  # the explicit argument a retype needs

    def interrupted(pane_id, key):
        trial.frame.box = ''
        raise TmuxError('ordinary generated diagnostic output')

    def repeat(seat, messages, *, resend, carried_head):
        assert (seat, messages, resend) == (trial.seat, [trial.order], True)
        attempt = trial.service.attempts.open(trial.order, seat.name, trial.pane.id, trial.pane.pid,
                                              seat.launched().at)
        payload = post.delivered_forms(trial.order)[1]
        proof = pending.Proof.begin(seat, attempt, payload)
        proof.save(phase='pasting')
        trial.accept(payload)
        proof.finish('delivered')
        trial.service.attempts.close(attempt, 'delivered', 'generated repeat accepted')
        return 'generated repeat accepted'

    trial.tmux.keys.side_effect = interrupted
    trial.service._deliver_claimed.side_effect = repeat
    monkeypatch.setattr(idle, 'reading', lambda seat: (None, None))
    pending.submit(trial.service, trial.seat)
    pending.one_look(trial.service, trial.seat)
    pending.one_look(trial.service, trial.seat)
    trial.service._deliver_claimed.assert_called_once()
    assert saved(trial)['look']['outcome'] == 'retyped'
    lines = trial.record.read_text().splitlines()
    assert len(lines) == 2 and lines[0] == seed, 'the seed survives unchanged'
    repeated = json.loads(lines[1])
    assert repeated['message']['role'] == 'user'
    assert repeated['message']['content'] == [dict(type='text', text=post.delivered_forms(trial.order)[1])], \
        'exactly one new input: the order once more, in its second-delivery form'


def test_first_delivery_submit_raise_goes_through_the_same_settlement(transport, monkeypatch):
    trial = transport
    trial.frame.box = ''
    trial.proof.save(phase='prepared')

    def paste(pane_id, text):
        trial.frame.box = text

    def interrupted(pane_id, key):
        trial.accept(trial.frame.box)
        raise TmuxError('ordinary generated diagnostic output')

    trial.tmux.paste = Mock(side_effect=paste)
    trial.tmux.keys.side_effect = interrupted
    monkeypatch.setattr(turn_failure, 'obstruction', lambda seat: None)
    monkeypatch.setattr(paste_refusal, 'refused', lambda *args: None)
    monkeypatch.setattr(paste_refusal, 'owner', lambda *args: None)
    monkeypatch.setattr(Door, 'initial_obstruction', lambda self, screen: None)
    monkeypatch.setattr(Door, 'clear_known', lambda self, screen: screen)
    monkeypatch.setattr(Door, 'wall', lambda self, screen: None)
    monkeypatch.setattr(Door, 'reading', lambda self, screen: Reading(True))
    monkeypatch.setattr(Door, '_reading', lambda self, screen: Reading(True))
    monkeypatch.setattr(Door, 'box_shows', lambda self, box: self.screen())

    delivery = Door(trial.seat).deliver(trial.payload, proof=trial.proof)
    assert delivery.result == 'blind' and saved(trial)['phase'] == 'pasting'
    pending.one_look(trial.service, trial.seat)
    assert saved(trial)['phase'] == 'delivered'
    trial.tmux.paste.assert_called_once()
    trial.tmux.keys.assert_called_once()
    trial.service._deliver_claimed.assert_not_called()


def test_drill_can_finish_its_fresh_transition_after_an_interrupted_submit(transport):
    trial = transport

    def interrupted(pane_id, key):
        trial.accept(trial.frame.box)
        raise TmuxError('ordinary generated diagnostic output')

    def fresh():
        trial.seat.launched().at = '2099-01-01T00:00:00+00:00'
        return 'worker · fresh · 1 thread indexed'

    trial.tmux.keys.side_effect = interrupted
    trial.seat.fresh.side_effect = fresh
    pending.submit(trial.service, trial.seat)
    pending.one_look(trial.service, trial.seat)
    assert trial.exercise.fresh_after_delivery(trial.seat, trial.order) == (
        'worker · fresh · 1 thread indexed', 'delivered first')
    trial.seat.fresh.assert_called_once_with()
    trial.tmux.keys.assert_called_once()


@pytest.mark.parametrize('claim', [
    {'recovery': {'mode': 'off'}},
    {'receipt_refresh': {'outcome': 'pending'}},
    {'paste_clear': {'stage': 'claimed'}},
    {'screen_queue': True},
    {'generation': None},
])
def test_raised_submit_retains_existing_claim(transport, monkeypatch, claim):
    trial = transport
    at = post.now().isoformat()
    look = dict(at=at, outcome='submitting', saw='generated prior decision')
    trial.proof.save(phase='submitting', look=look, **claim)

    assert not pending.record_submit_raise(trial.proof, TmuxError('generated diagnostic'), at=at)
    state = saved(trial)
    assert state['phase'] == 'submitting'
    assert state['look'] == look
    assert state['submit_raise'] == dict(at=at, cause='TmuxError')
    assert {key: state[key] for key in claim} == claim

    # These claim-specific metadata shapes stand in for the outputs of their own readers.
    monkeypatch.setattr(pending, '_named', lambda *args: [pending.Proof(trial.proof.path, saved(trial))])
    trial.calls.clear()
    for _ in range(2):
        assert pending.one_look(trial.service, trial.seat) == []
    assert trial.calls == []
    assert saved(trial) == state
    trial.tmux.keys.assert_not_called()
    trial.service._deliver_claimed.assert_not_called()
