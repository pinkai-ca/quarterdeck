"""The release check's same-version restart stage: each of its waits is bounded and named on its own, and only the
probe's exact acknowledged job and its closed turn admit the restart; the checkpoint is bash-restart's to judge.
Beside it, every reserved input keeps a receipt of what its transport really did, so that six reservations are never
read as six submissions.

Generated records and stand-in seats only: no program, server, credential, network or saved record.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from quarterdeck import door as doormod
from quarterdeck.door import Delivery, Door
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_evidence as native
from quarterdeck.harness import claude_qualification_seat as collector_module
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_release as releases
from quarterdeck.harness.claude_qualification import Stop
from tests.contract import test_claude_331_bash_resume as bash_resume
from tests.contract import test_claude_own_watch as own_watch
from tests.unit.test_claude_qualification import jsonl, measured_launch

FRAME = dict(pane='%2', pid=101, width=120, height=50, text='')


class Ticket:
    step = forms.Step.CANDIDATE_RESTART

    def __init__(self):
        self.guards = 0

    def guard(self):
        self.guards += 1


@pytest.fixture
def stage(tmp_path, monkeypatch):
    """A collector at the restart stage whose record the test grows: ``state.rows`` is what each record read
    returns, ``state.ready`` whether the composer reads as ready, ``state.key`` the door's submit key."""
    monkeypatch.setattr(collector_module, 'Door', lambda seat: None)
    monkeypatch.setattr(collector_module, 'TAKE_SECONDS', 0.3)
    monkeypatch.setattr(collector_module, 'RESTART_CHECKPOINT_SECONDS', 0.3)
    monkeypatch.setattr(collector_module.Collector, 'require_launch', lambda self: None)

    @contextmanager
    def held(seat):
        yield

    monkeypatch.setattr(qualification, 'held_session', held)
    c = collector_module.Collector(None, None, forms.Artifact('2.1.331', 'a' * 64), forms.Artifact('2.1.333', 'b' * 64))
    state = SimpleNamespace(rows=[], ready=True, key='sent', pressed=0, restarted=0, grow=None, press=None)
    c.launch = measured_launch(-1)
    c.seat = SimpleNamespace(ship=SimpleNamespace(workspace=tmp_path),
                             restart=lambda strict: setattr(state, 'restarted', state.restarted + 1),
                             # the restart's preview (require_no_opening): its conversation resumes with no opening
                             record=lambda: tmp_path / 'record.jsonl',
                             harness=SimpleNamespace(session_id=lambda record: own_watch.SESSION),
                             first_message=lambda resume_id=None: (None, []))
    c.door = SimpleNamespace(submit_key=None)

    def press(ticket):  # the transport began: the door's key, then the ticket's own reading of it
        state.pressed += 1
        c.door.submit_key = state.key
        c.submitted_now()
        if state.press is not None:
            state.press()

    def record():
        if state.grow is not None:
            state.grow(state)
        return (None, dict(launch=c.launch, session=own_watch.SESSION, record=jsonl(state.rows)))

    c.ready = lambda context='idle before input': FRAME if state.ready else None
    c.press_input = press
    c.record = record
    c.started = lambda seat, artifact, resumed: None
    c.record_capture = lambda name, **extra: ('proof', name, extra['before'])
    return c, state, tmp_path


def run(c):
    return list(c.restart(Ticket()))


def probe():
    """The probe's turn as 2.1.331 records it: typed input, the background job, its acknowledgement, the close, the
    last prompt and the cost checkpoint."""
    return bash_resume.before_restart(native.RESTART_COMMAND)


def test_a_composer_that_never_reads_as_ready_stops_with_its_own_word_before_any_input(stage):
    c, state, workspace = stage
    state.ready = False
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == qualification.RESTART_COMPOSER_UNPROVED
    assert state.pressed == 0 and not (workspace / '.qualification-restart').exists()
    assert c.waits['composer']['outcome'] == 'expired' and c.waits['composer']['polls'] >= 1
    assert c.waits.keys() == {'composer'}


def test_no_acknowledged_job_stops_before_the_restart_with_its_own_word(stage):
    c, state, _ = stage
    state.rows = probe()[:2]  # the input and the job's call, never acknowledged
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == qualification.RESTART_UNACKNOWLEDGED
    assert state.restarted == 0
    assert c.waits['submission']['outcome'] == qualification.INPUT_SUBMITTED
    assert c.waits['acknowledgement']['outcome'] == 'expired'
    assert 'close' not in c.waits and 'checkpoint' not in c.waits


def test_a_foreground_call_of_the_same_command_is_not_the_exact_job(stage):
    c, state, _ = stage
    rows = probe()
    rows[1]['message']['content'][0]['input']['run_in_background'] = False
    state.rows = rows
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == qualification.RESTART_UNACKNOWLEDGED and state.restarted == 0


def test_an_acknowledged_job_whose_turn_never_closes_stops_with_its_own_word(stage):
    c, state, _ = stage
    state.rows = probe()[:3]
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == qualification.RESTART_UNCLOSED
    assert state.restarted == 0
    assert c.waits['acknowledgement']['outcome'] == 'proved'
    assert c.waits['close']['outcome'] == 'expired' and c.waits['close']['read'] == (1, 2)


def test_a_closed_turn_without_a_checkpoint_restarts_and_leaves_the_checkpoint_to_bash_restart(stage):
    """2.1.333's retained shape: the turn closed and no cost checkpoint followed it. The stage no longer stops."""
    c, state, _ = stage
    state.rows = [row for row in probe() if row.get('type') != 'cost-state']
    before = dict(c.launch)
    assert run(c) == [('proof', 'bash-restart', before)]
    assert state.restarted == 1
    assert [c.waits[name]['outcome'] for name in native.RESTART_WAITS] == [
        'proved', qualification.INPUT_SUBMITTED, 'proved', 'proved', 'expired']
    assert c.waits['checkpoint']['read'] == (1, 2, 3)


def test_a_checkpoint_after_the_close_is_waited_for_and_kept(stage):
    c, state, _ = stage
    rows = probe()
    state.rows = rows[:4]

    def grow(state):  # the acknowledgement and close at once, the checkpoint only on the checkpoint wait's second read
        grow.reads += 1
        if grow.reads >= 4:
            state.rows = rows

    grow.reads = 0
    state.grow = grow
    assert len(run(c)) == 1 and state.restarted == 1
    assert c.waits['checkpoint']['outcome'] == 'proved' and c.waits['checkpoint']['read'] == (1, 2, 3, 5)
    assert c.waits['checkpoint']['polls'] >= 2


def test_an_unconfirmed_submission_stops_with_its_own_word_and_keeps_what_the_door_did(stage):
    c, state, _ = stage
    state.key = 'sending'

    def unconfirmed():
        raise Stop('exact submission unconfirmed')

    state.press = unconfirmed
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == 'exact submission unconfirmed'
    assert c.waits['submission']['outcome'] == qualification.INPUT_UNCERTAIN
    assert 'acknowledgement' not in c.waits


@pytest.mark.parametrize('began', [False, True])
def test_a_key_an_earlier_delivery_sent_is_never_read_for_an_input_stopped_before_its_transport(stage, began):
    """The real press_input and a ticket whose guard stops before the door is reached: the door still holds the key a
    previous delivery sent, and this input's trace reads not submitted. With the transport begun, the door's
    delivery resets the key first and this input's own key decides."""
    c, state, _ = stage
    del c.press_input  # the collector's own
    c.door = SimpleNamespace(submit_key='sent')  # left by the previous stage's delivery

    def deliver(payload, verify=None):
        c.door.submit_key = None  # Door.deliver's own reset
        return Delivery('withheld', 'synthetic')

    c.door.deliver = deliver
    ticket = Ticket()

    def send_once(action, outcome=None):
        if not began:
            raise Stop('service stopping')  # Attempt.reserve's guard, before any action
        try:
            return action()
        finally:
            outcome()

    ticket.input = send_once
    with pytest.raises(Stop) as stopped:
        list(c.restart(ticket))
    assert str(stopped.value) == ('exact submission unconfirmed' if began else 'service stopping')
    assert c.waits['submission']['outcome'] == qualification.INPUT_NOT_SUBMITTED
    assert 'acknowledgement' not in c.waits


def test_every_new_stop_word_is_a_safe_stop():
    for word in (qualification.RESTART_COMPOSER_UNPROVED, qualification.RESTART_UNACKNOWLEDGED,
                 qualification.RESTART_UNCLOSED):
        assert word in qualification.SAFE_STOPS
    assert 'working tool unconfirmed' in qualification.SAFE_STOPS  # still the other stages' word


def test_the_trace_keeps_which_wait_expired_by_shape_and_never_a_value(stage):
    c, state, _ = stage
    state.rows = probe()[:3]
    with pytest.raises(Stop):
        run(c)
    kept = shapes.diagnostics(waits=c.waits)['restart_waits']
    assert list(kept) == ['composer', 'submission', 'acknowledgement', 'close']
    assert kept['close']['outcome'] == 'expired' and kept['close']['read_rows'] == [2, 3]
    assert [row['row'] for row in kept['close']['rows']] == [2, 3]
    text = json.dumps(kept)
    assert native.RESTART_COMMAND not in text and own_watch.SESSION not in text
    assert 'restart_waits' not in shapes.diagnostics()


# The door's submit key: the one reading the input receipt takes.

def door_with(keys):
    tmux = SimpleNamespace(pane=lambda pane_id: SimpleNamespace(in_mode=False), keys=keys, paste=None)
    seat = SimpleNamespace(harness=SimpleNamespace(keys=SimpleNamespace(submit='Enter'),
                                                   queues_while_working=lambda spec: True),
                           tmux=tmux, spec=None)
    door = Door(seat)
    door.activity_screen = lambda: SimpleNamespace(working=False, box='x', draft_evidence=None)
    door.adapter_obstruction = lambda screen: None
    return door


def test_the_door_says_whether_its_one_submit_key_was_sent():
    sent = []
    door = door_with(lambda pane, key: sent.append(key))
    assert door.submit_key is None
    assert door.submit('%1') is None and sent == ['Enter'] and door.submit_key == 'sent'

    def broken(pane, key):
        raise OSError('synthetic')

    door = door_with(broken)
    with pytest.raises(OSError):
        door.submit('%1')
    assert door.submit_key == 'sending', 'a raise inside the key send leaves its outcome unknown'

    door = door_with(lambda pane, key: sent.append(key))
    door.adapter_obstruction = lambda screen: 'synthetic obstruction'
    assert door.submit('%1') == 'synthetic obstruction' and door.submit_key is None


def test_each_delivery_starts_with_no_submit_key(monkeypatch):
    door = door_with(lambda pane, key: None)
    door.submit_key = 'sent'
    monkeypatch.setattr(door, '_deliver', lambda *args, **kwargs: Delivery('withheld', 'synthetic'))
    door.seat.ship = None
    assert door.deliver('text').result == 'withheld' and door.submit_key is None


# The attempt's input receipts.

def attempt(tmp_path):
    folder = tmp_path / 'attempt'
    folder.mkdir(mode=0o700)
    directory = SimpleNamespace(path=folder, fd=None)
    return qualification.Attempt(directory, SimpleNamespace(sha256='c' * 64), SimpleNamespace(sha256='d' * 64),
                                 sweep=None, clock=lambda: 0), folder


@pytest.fixture
def published(monkeypatch):
    """_publish without a directory descriptor: the attempt's files as their own bytes, read-only."""
    def publish(folder, name, raw):
        path = folder.path / name
        path.write_bytes(raw)
        path.chmod(0o400)

    monkeypatch.setattr(qualification, '_publish', publish)
    monkeypatch.setattr(qualification.Attempt, 'guard', lambda self: None)


def test_a_reservation_is_charged_before_transport_and_its_receipt_says_what_was_sent(tmp_path, published):
    state, folder = attempt(tmp_path)
    steps = [(forms.Step.CANDIDATE_INPUT, lambda: qualification.INPUT_SUBMITTED, None),
             (forms.Step.CANDIDATE_QUEUE, lambda: qualification.INPUT_NOT_SUBMITTED, None),
             (forms.Step.CANDIDATE_TASK, lambda: 'sending', None),
             (forms.Step.CANDIDATE_COMPACT, lambda: qualification.INPUT_SUBMITTED, OSError('synthetic')),
             (forms.Step.CANDIDATE_RESTART, None, None)]
    for step, outcome, error in steps:
        cost = qualification.COSTS[step]
        with state.reserve(step, cost) as ticket:
            index = list(forms.Step).index(step)
            assert (folder / f'{index:02d}.json').exists(), 'reserved before any transport'
            assert not (folder / qualification.input_receipt_name(index)).exists()

            def action():
                if error is not None:
                    raise error
                return 'delivered'

            try:
                ticket.input(action, outcome=outcome)
            except OSError:
                pass
    # Never begun at all: reserved, never submitted.
    with state.reserve(forms.Step.BASELINE_INPUT, (1, 0, 0)):
        pass
    receipts = {path.name: json.loads(path.read_bytes())['input'] for path in folder.glob('*.input.json')}
    assert receipts == {'01.input.json': 'not submitted', '04.input.json': 'submitted',
                        '05.input.json': 'not submitted', '06.input.json': 'uncertain',
                        '07.input.json': 'submitted', '08.input.json': 'uncertain'}
    assert state.spent == (1, 5, 1), 'the ceiling is charged by reservation, as before'
    totals = qualification.spend(folder)
    assert totals['candidate_inputs'] == dict(reserved=5, submitted=2, **{'not submitted': 1}, uncertain=2)
    assert totals['baseline_inputs'] == dict(reserved=1, submitted=0, **{'not submitted': 1}, uncertain=0)
    assert totals['children'] == dict(reserved=1, submitted=0, **{'not submitted': 0}, uncertain=1)
    assert qualification.spend_sentence(totals) == (
        ' Inputs reserved 6: submitted 2, not submitted 2, uncertain 2.'
        ' Children reserved 1: with a submitted input 0, uncertain 1.')


def test_the_ceiling_still_refuses_a_reservation_past_it(tmp_path, published):
    state, folder = attempt(tmp_path)
    with state.reserve(forms.Step.BASELINE_INPUT, (1, 0, 0)) as ticket:
        ticket.input(lambda: None, outcome=lambda: qualification.INPUT_SUBMITTED)
    with pytest.raises(Stop) as stopped:
        with state.reserve(forms.Step.BASELINE_INPUT, (1, 0, 0)):
            pass
    assert str(stopped.value) == 'input or child budget exhausted'


def test_a_missing_or_foreign_receipt_reads_as_uncertain_never_submitted(tmp_path, published):
    state, folder = attempt(tmp_path)
    for step in (forms.Step.CANDIDATE_INPUT, forms.Step.CANDIDATE_QUEUE):
        with state.reserve(step, qualification.COSTS[step]) as ticket:
            ticket.input(lambda: None, outcome=lambda: qualification.INPUT_SUBMITTED)
    (folder / '04.input.json').chmod(0o600)
    (folder / '04.input.json').unlink()
    foreign = folder / '05.input.json'
    receipt = json.loads(foreign.read_bytes())
    foreign.chmod(0o600)
    foreign.write_bytes(forms.canonical(dict(receipt, reservation='e' * 64)))
    foreign.chmod(0o400)
    totals = qualification.spend(folder)
    assert totals['candidate_inputs'] == dict(reserved=2, submitted=0, **{'not submitted': 0}, uncertain=2)


@pytest.mark.parametrize('contract', [forms.CONTRACT - 1, forms.CONTRACT + 1, str(forms.CONTRACT), None, True])
def test_a_receipt_of_another_contract_reads_as_uncertain(tmp_path, published, contract):
    state, folder = attempt(tmp_path)
    with state.reserve(forms.Step.CANDIDATE_INPUT, (0, 1, 0)) as ticket:
        ticket.input(lambda: None, outcome=lambda: qualification.INPUT_SUBMITTED)
    path = folder / '04.input.json'
    receipt = json.loads(path.read_bytes())
    assert receipt['contract'] == forms.CONTRACT
    assert qualification.spend(folder)['candidate_inputs']['submitted'] == 1, 'the current contract is read'
    path.chmod(0o600)
    path.write_bytes(forms.canonical(dict(receipt, contract=contract)))
    path.chmod(0o400)
    totals = qualification.spend(folder)
    assert totals['candidate_inputs'] == dict(reserved=1, submitted=0, **{'not submitted': 0}, uncertain=1)


def test_the_hold_says_what_was_reserved_and_what_was_really_submitted(tmp_path, published, monkeypatch):
    state, folder = attempt(tmp_path)
    with state.reserve(forms.Step.BASELINE_INPUT, (1, 0, 0)) as ticket:
        ticket.input(lambda: None, outcome=lambda: qualification.INPUT_SUBMITTED)
    with state.reserve(forms.Step.CANDIDATE_INPUT, (0, 1, 0)):
        pass
    sent = []

    class Store:
        def __init__(self, runtime):
            self.dir = tmp_path / 'store'

        def get(self, ident):
            return SimpleNamespace(id=ident)

        def write(self, message):
            pass

    @contextmanager
    def directory(path, mode=None):
        yield SimpleNamespace(path=folder, fd=None)

    monkeypatch.setattr(qualification.forms, 'location', lambda runtime, digest, attempt: folder)
    monkeypatch.setattr(releases, '_directory', directory)
    from quarterdeck import post
    monkeypatch.setattr(post, 'Store', Store)
    monkeypatch.setattr(post.post_dir, 'exists', lambda path: True)
    monkeypatch.setattr(qualification, '_saved_message', lambda folder, label, store, to, body: (
        sent.append(body), SimpleNamespace(id=label))[1])
    config = SimpleNamespace(captain='captain', desk='desk')
    ship = SimpleNamespace(release_qualification=config, runtime=tmp_path)
    result = qualification.Result('held', forms.Step.CANDIDATE_INPUT.value, ('exact submission unconfirmed',))
    qualification.report_hold(ship, 'c' * 64, result)
    assert sent and all(' Inputs reserved 2: submitted 1, not submitted 1, uncertain 0.' in body for body in sent)
