"""The two-watch matrix through the real entry points, on measured synthetic rows (test_claude_own_watch's started
watch, its identities and clock moved): both writers (the service's retention, Service.jailed_watches' own call, and
the seat's waiter at its offer, inbox_watch.retain_offered), every order of two calls and their acknowledgements, a tie,
a late call over a saved binding, a historical binding on a tie, the job of an overwritten registration ending after
the newest retired, and one watch alone as before. Each consumer is asked through its own entry point: the stop
proof of a resumed launch (claude.state over scoped_stops), the refresh's post-report rest (_refresh_watch_rest), the
request root's gate (binding_rivalled), and the registration's time-only checks (inbox_watch.current and completed).
The service's first pass keeps the conflict from the record (observe_conflict), the status line names it and no
waking line is typed.

Generated stand-ins only: no live seat, watch, record or service.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, handoff_refresh, human_wake, idle, inbox_watch, install, post, trusted_files, watch
from quarterdeck.harness import claude, claude_watch, json_record
from quarterdeck.harness.claude_background import STOPPED_RESUME
from tests.contract.test_claude_own_watch import (AT, CALL, END, NEW, TASK, completed_notice, immediate, queue,
                                                  record, resume_notice, row, stamp, started_watch, tool)
from tests.contract.test_claude_watch_resume_binding import append, bind, current_seat, launch, next_watch, register
from tests.unit.test_human_wake_claude_validation import desk  # noqa: F401 (the desk fixture)
from tests.unit.test_watch_rivals import OTHER_CALL, OTHER_TASK, watch_rows

WRITERS = ('service', 'offer')


def one_turn(acknowledged, *, called='a-b', tie=False):
    """Two exact watch calls in one turn, as parallel calls are written (one row per call, each result parented to its
    own call: claude._WatchTurn): the typed prompt, the two calls in CALLED order ('a-b' or 'b-a'), their two
    acknowledgements in ACKNOWLEDGED order, the turn's end. TIE: both calls at one moment."""
    prompt, call_a, ack_a, end = watch_rows()
    _, call_b, ack_b, _ = watch_rows(OTHER_CALL, OTHER_TASK)
    calls = [call_a, call_b] if called == 'a-b' else [call_b, call_a]
    calls[0]['timestamp'], calls[1]['timestamp'] = stamp(1), stamp(1 if tie else 1.5)
    acks = [ack_a, ack_b] if acknowledged == 'a-b' else [ack_b, ack_a]
    acks[0]['timestamp'], acks[1]['timestamp'] = stamp(2), stamp(2.5)
    end['timestamp'] = stamp(3)
    return [prompt, *calls, *acks, end]


def sequential(first):
    """Two complete turns, each arming one exact watch: A then B, or B then A."""
    a, b = (CALL, TASK), (OTHER_CALL, OTHER_TASK)
    one, two = (a, b) if first == 'a' else (b, a)
    return watch_rows(*one) + watch_rows(*two, second=4, prompt='prompt-second')


SHAPES = {
    'a-then-b': (lambda: sequential('a'), 7.5),
    'b-then-a': (lambda: sequential('b'), 7.5),
    **{f'one turn, calls {called}, acks {acks}': (lambda called=called, acks=acks: one_turn(acks, called=called), 3.5)
       for called in ('a-b', 'b-a') for acks in ('a-b', 'b-a')},
    **{f'tie, calls {called}, acks {acks}': (lambda called=called, acks=acks: one_turn(acks, called=called, tie=True),
                                            3.5)
       for called in ('a-b', 'b-a') for acks in ('a-b', 'b-a')},
}
ONE_TURN = [shape for shape in SHAPES if shape.startswith(('one turn', 'tie'))]


def foreground(call, called, answered):
    """An exact watch call run in the foreground, its own result ending it: gone at that result."""
    return [tool(called, NEW, call, 'Bash', command='qd inbox --wait', description='Wait for the inbox'),
            row('user', answered, NEW, message=dict(role='user', content=[
                dict(type='tool_result', tool_use_id=call, content='synthetic output', is_error=False)]),
                toolUseResult=dict(stdout='synthetic output', stderr='', interrupted=False, isImage=False))]


def world(tmp_path, monkeypatch, rows, registered):
    """A declared seat whose record holds ROWS, registered at REGISTERED by its own unjailed waiter, run by the ship's
    own installed copy (test_claude_watch_binding_at_offer's waiter), with no binding yet."""
    path = record(tmp_path, rows)
    current = [launch(path, -1)]
    seat = current_seat(path, current)
    seat.ship = SimpleNamespace(runtime=seat.ship.runtime, seats={'quill': object()}, folder=tmp_path / 'ship')
    seat.trusted = trusted_files.make(seat.ship.runtime, 'quill')
    venv = tmp_path / 'ship' / 'runtime' / 'venv'
    monkeypatch.setattr(copy_state, 'select', lambda folder: copy_state.Selection(venv / 'bin' / 'qd'))
    monkeypatch.setattr(install, 'running_from', lambda bin_dir: bin_dir == venv / 'bin')
    monkeypatch.setattr(inbox_watch, '__file__', str(venv / 'lib/python3/site-packages/quarterdeck/inbox_watch.py'))
    registration = register(seat, registered, monkeypatch)
    folder = claude_watch.bindings_path(path)
    return SimpleNamespace(seat=seat, path=path, current=current, registration=registration, folder=folder,
                           saved=folder / f"{registration['generation']}.json")


def write(w, writer, registration=None):
    if writer == 'service':
        bind(w.seat)  # Service.jailed_watches' own call
    else:
        with post.admission(w.seat.ship.runtime, w.seat.name):
            inbox_watch.retain_offered(w.seat, registration or w.registration)


def selected(w):
    registration = w.registration
    registered = claude_watch._timestamp(registration['watch'].split()[1])
    # The earlier registration rides on the generation's own evidence, as retain_binding reads it.
    return w.seat.harness.inbox_watch_acknowledgement(w.path, w.current[0], registered, marker(w)['previous'])


def inventory(w):
    return w.seat.harness.inbox_watch_inventory(w.path, w.current[0])


def marker(w, registration=None):
    return inbox_watch._attempt_marker(w.seat.ship.runtime, (registration or w.registration)['generation'])


# -- both writers, every order, the tie, and one watch alone -------------------------------------------------------


@pytest.mark.parametrize('writer', WRITERS)
def test_one_watch_alone_binds_for_each_writer_exactly_as_before(tmp_path, monkeypatch, writer):
    w = world(tmp_path, monkeypatch, started_watch(), 2.5)
    assert [entry.call for entry in inventory(w)] == [CALL]
    assert selected(w)['call'] == CALL
    write(w, writer)
    binding = json.loads(w.saved.read_text())
    assert (binding['call'], binding['task']) == (CALL, TASK)
    assert not claude_watch.binding_rivalled(claude_watch.retained_binding(w.path, marker(w)), marker(w), inventory(w))


@pytest.mark.parametrize('writer', WRITERS)
@pytest.mark.parametrize('shape', SHAPES)
def test_two_calls_before_the_registration_are_left_unbound_by_either_writer(tmp_path, monkeypatch, writer, shape):
    rows, registered = SHAPES[shape]
    w = world(tmp_path, monkeypatch, rows(), registered)
    assert {entry.call for entry in inventory(w)} == {CALL, OTHER_CALL}
    assert selected(w) is None, 'never the latest by time, never the earlier in its place'
    write(w, writer)
    write(w, 'offer' if writer == 'service' else 'service')
    assert not w.saved.exists(), 'neither writer binds a registration two calls could own'


@pytest.mark.parametrize('shape', ONE_TURN)
def test_both_acknowledgements_in_one_turn_read_as_exact_in_every_order(tmp_path, shape):
    """Each call's result is parented to its own call row, as the measured parallel form writes it: both read as the
    exact acknowledgement of a pending watch, so the registration is left unbound by the rival rule, not by doubt."""
    rows, _ = SHAPES[shape]
    background = claude._Reader(record(tmp_path, rows())).background
    for call, task in ((CALL, TASK), (OTHER_CALL, OTHER_TASK)):
        found = background.tasks.get(call)
        assert found is not None and found.task == task and found.phase == 'pending', (shape, call)
        assert found.watch is not None and found.watch.exact_acknowledgement, (shape, call)


@pytest.mark.parametrize('writer', WRITERS)
def test_a_later_call_after_the_registration_leaves_the_first_bound(tmp_path, monkeypatch, writer):
    w = world(tmp_path, monkeypatch, started_watch(), 2.5)
    append(w.path, *watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second'))
    assert selected(w)['call'] == CALL
    write(w, writer)
    assert json.loads(w.saved.read_text())['call'] == CALL


# -- a late call over a saved binding: kept on disk, relied on by no consumer ---------------------------------------


@pytest.mark.parametrize('writer', WRITERS)
def test_a_late_call_over_a_saved_binding_keeps_the_file_and_no_consumer_relies_on_it(tmp_path, monkeypatch, writer):
    w = world(tmp_path, monkeypatch, started_watch(), 2.5)
    write(w, writer)
    saved = w.saved.read_bytes()
    called_at = AT + timedelta(seconds=1)
    alone = inventory(w)
    assert inbox_watch.current(w.seat, called_at, alone), 'the one watch is current before the late call'
    late = watch_rows(OTHER_CALL, OTHER_TASK, prompt='prompt-late')  # dated before the registration, appended after
    for number, entry in enumerate(late):
        entry['timestamp'] = stamp(1.2 + number * 0.3)
    append(w.path, *late)
    json_record.release(w.path)
    found = inventory(w)
    assert {entry.call for entry in found} == {CALL, OTHER_CALL}
    for again in WRITERS:
        write(w, again)
    assert w.saved.read_bytes() == saved, 'the saved binding stands as it was written'
    assert selected(w) is None
    reading = claude_watch.retained_binding(w.path, marker(w))
    assert reading is not None and reading[0] == CALL, 'preserving it is not relying on it'
    assert claude_watch.binding_rivalled(reading, marker(w), found), 'the request root does not rely on it'
    assert not inbox_watch.current(w.seat, called_at, found), 'the time-only check holds'
    background = claude._Reader(w.path).background
    refused = handoff_refresh._refresh_watch_rest(w.seat, w.current[0], None, None, background,
                                                  SimpleNamespace(call=CALL, called_at=called_at),
                                                  handoff_closed_at=None, record=w.path)
    assert refused == "its post-report inbox watch does not have this launch's exact acknowledgement"


# -- a historical binding on a tie: every consumer refuses it ---------------------------------------------------------


def historical_tie(tmp_path, monkeypatch):
    """B alone was bound (as an earlier reader bound it); the record then reads A at the very same moment."""
    w = world(tmp_path, monkeypatch, watch_rows(OTHER_CALL, OTHER_TASK), 2.5)
    bind(w.seat)
    assert json.loads(w.saved.read_text())['call'] == OTHER_CALL
    rows = one_turn('b-a', tie=True)
    w.path.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    json_record.release(w.path)
    return w


def test_a_historical_binding_on_a_tie_is_refused_by_every_consumer(tmp_path, monkeypatch):
    w = historical_tie(tmp_path, monkeypatch)
    saved = w.saved.read_bytes()
    found = inventory(w)
    called_at = AT + timedelta(seconds=1)
    assert [entry.called_at for entry in found] == [called_at, called_at]
    reading = claude_watch.retained_binding(w.path, marker(w))
    assert reading is not None and reading[0] == OTHER_CALL
    assert claude_watch.binding_rivalled(reading, marker(w), found), 'the request root'
    assert not inbox_watch.current(w.seat, called_at, found), 'the time-only check: a shared call time proves nothing'
    background = claude._Reader(w.path).background
    for call in (OTHER_CALL, CALL):
        refused = handoff_refresh._refresh_watch_rest(w.seat, w.current[0], None, None, background,
                                                      SimpleNamespace(call=call, called_at=called_at),
                                                      handoff_closed_at=None, record=w.path)
        assert refused is not None, call
    assert handoff_refresh._refresh_watch_rest(
        w.seat, w.current[0], None, None, background, SimpleNamespace(call=CALL, called_at=called_at),
        handoff_closed_at=None, record=w.path) == 'its post-report inbox watch cannot be told apart from another watch call'
    for writer in WRITERS:
        write(w, writer)
    assert w.saved.read_bytes() == saved


@pytest.mark.parametrize('rival, settled', [('none', True), ('gone before', True), ('gone at or after', False)])
def test_the_resumed_stop_proof_relies_on_a_saved_binding_only_with_no_rival(tmp_path, monkeypatch, rival, settled):
    """The stop of a resumed launch (claude.state over scoped_stops): settled on its saved binding alone, and held
    where another watch call, here one run in the foreground, could own its registration."""
    w = world(tmp_path, monkeypatch, started_watch(), 2.5)
    bind(w.seat)
    assert json.loads(w.saved.read_text())['call'] == CALL, 'bound while it was the only call'
    if rival != 'none':  # the record then reads another call inside that turn, as a late write of it would
        prompt, call, ack, end = started_watch()
        rows = [prompt, call, ack, *foreground(OTHER_CALL, 2.2, 2.4 if rival == 'gone before' else 2.6), end]
        w.path.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
        json_record.release(w.path)
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, w.registration)
    append(w.path, resume_notice())
    w.current[0] = launch(w.path, 5, resume=True)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda pid, start: True)
    json_record.release(w.path)
    if settled:
        assert claude.state(w.path).queue_error is None
    else:
        assert claude.state(w.path).queue_error == STOPPED_RESUME, 'the stop stays held'


# -- the job of an overwritten registration: no credit to the current generation -----------------------------------


def overwritten(tmp_path, monkeypatch):
    """A arms and registers; B arms and registers over it, A's registration never retired; B's generation then
    retires and its process is gone, while A's job still runs."""
    w = world(tmp_path, monkeypatch, started_watch(), 2.5)
    append(w.path, *watch_rows(OTHER_CALL, OTHER_TASK, second=8, prompt='prompt-second'))
    newest = register(w.seat, 11.5, monkeypatch)
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, newest)
    monkeypatch.setattr(inbox_watch, 'process', lambda pid: None)
    json_record.release(w.path)
    return w, newest


def test_an_overwritten_job_still_running_is_never_credited_to_the_newest_generation(tmp_path, monkeypatch):
    w, newest = overwritten(tmp_path, monkeypatch)
    found = inventory(w)
    assert {entry.call for entry in found if entry.gone_at is None} == {CALL, OTHER_CALL}
    assert not inbox_watch.completed(w.seat, AT + timedelta(seconds=9), found), "B's completion with A still running"
    assert not inbox_watch.completed(w.seat, AT + timedelta(seconds=1), found), "A's job, never B's generation's"


def test_the_newest_generation_alone_completes_as_before(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, watch_rows(OTHER_CALL, OTHER_TASK, second=8, prompt='prompt-second'), 11.5)
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, w.registration)
    monkeypatch.setattr(inbox_watch, 'process', lambda pid: None)
    assert inbox_watch.completed(w.seat, AT + timedelta(seconds=9), inventory(w))


def completed_watch(call, task, shift, *, after=None):
    """The measured immediate completion of a watch (test_claude_own_watch.immediate): the watch turn's own answer and
    end, the notice's enqueue and dequeue, and its callback turn, with identities and clock moved by SHIFT seconds.
    AFTER, the uuid of a turn end already in the record: the completion of a watch armed in an earlier turn, its notice
    and callback alone, the callback parented to that end as the measured callback is to the turn before it."""
    text = json.dumps(immediate())
    for old, new in ((CALL, call), (TASK, task), (END, after or f'end-{call}')):
        text = text.replace(old, new)
    if after is not None:
        rows = [entry for entry in json.loads(text) if entry.get('uuid') not in ('synthetic-first-answer', after)]
        text = json.dumps(rows)
    rows = json.loads(text)
    for entry in rows:
        if 'timestamp' in entry:
            entry['timestamp'] = (datetime.fromisoformat(entry['timestamp']) + timedelta(seconds=shift)).isoformat()
    return rows


def drained(tmp_path, monkeypatch, *, overwritten):
    """A arms and registers. OVERWRITTEN: B then arms, registers over it, completes and its waiter retires; A, still
    running, then drains to its own completion, whose notice waits in the queue. Otherwise A alone, retired."""
    w = world(tmp_path, monkeypatch, watch_rows(), 2.5)
    if overwritten:
        append(w.path, *watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second')[:-1],
               *completed_watch(OTHER_CALL, OTHER_TASK, 4))
        registration = register(w.seat, 6.6, monkeypatch)
    else:
        registration = w.registration
    append(w.path, queue('enqueue', 11, content=completed_notice()))  # A's own terminal notice, waiting
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(seconds=12))
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, registration)
    monkeypatch.setattr(inbox_watch, 'process', lambda pid: None)  # the newest generation's process is gone
    json_record.release(w.path)
    return w, registration


@pytest.mark.parametrize('overwritten', [False, True], ids=['alone', 'overwritten'])
def test_an_overwritten_watch_drains_to_its_own_completion_with_no_credit_to_the_newest(tmp_path, monkeypatch,
                                                                                    overwritten):
    """The receipt consumer (idle.own_watch_rest, over inbox_watch.completed): A's own completion, its notice waiting,
    is credited to A's own generation alone; after B registered over it, never to B's."""
    w, registration = drained(tmp_path, monkeypatch, overwritten=overwritten)
    state = claude.state(w.path)
    assert state.queue_error == idle.OWN_WATCH_NOTICE and state.own_watch_completion == AT + timedelta(seconds=1)
    calls = {entry.call: entry for entry in state.watch_calls}
    if overwritten:
        registered = claude_watch._timestamp(registration['watch'].split()[1])
        assert calls[OTHER_CALL].gone_at is not None and calls[OTHER_CALL].gone_at >= registered, (
            'B ended after its registration: it could have made it')
    rest = idle.own_watch_rest(w.seat, state, idle.check(state))
    assert (rest is None) is overwritten, 'credited to its own generation alone'


# -- the overwritten watch's own attempt and receipt, under its own generation --------------------------------------


def evidence(w, registration, attempt):
    path = inbox_watch._evidence_folder(w.seat.ship.runtime, registration['generation']) / attempt.path.name
    return path.read_bytes() if path.exists() else None


def attempt_result(w, attempt):
    return json.loads(post.attempt_path(w.seat.ship.runtime, attempt.path.name).read_text()).get('result')


def test_an_overwritten_watchs_own_attempt_closes_under_its_own_generation_and_settles_on_its_own_record(
        tmp_path, monkeypatch):
    """A registers and its waiter opens an attempt under A's generation, exactly as post.wait_batch opens it; B arms,
    registers over A and its waiter opens its own distinct attempt under B's generation; A's waiter then prints and
    closes its attempt (post.printed, the ordinary reconciliation). Only A's attempt closes, under A; B's generation,
    binding, marker, attempt and evidence stand as they were. A's own completion then ends A's task on A's own record
    path (its callback), and neither generation is credited with A's job."""
    w = world(tmp_path, monkeypatch, watch_rows(), 2.5)
    runtime = w.seat.ship.runtime
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    first = store.new('order', 'captain', w.seat.name, 'Synthetic first order')
    opened_a = attempts.open(first, w.seat.name, None, None, None, watch_generation=w.registration['generation'])
    append(w.path, *watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second'))
    newest = register(w.seat, 7.5, monkeypatch)
    bind(w.seat)  # B's own retention: A still runs, so B's registration is left unbound
    saved_b = w.folder / f"{newest['generation']}.json"
    second = store.new('order', 'captain', w.seat.name, 'Synthetic second order')
    opened_b = attempts.open(second, w.seat.name, None, None, None, watch_generation=newest['generation'])
    marker_b = inbox_watch._attempt_marker(runtime, newest['generation'])
    before_b = (evidence(w, newest, opened_b), saved_b.exists(), inbox_watch.generation(runtime, w.seat.name))
    assert evidence(w, w.registration, opened_a) is not None and evidence(w, newest, opened_a) is None
    assert attempt_result(w, opened_a) is None and attempt_result(w, opened_b) is None
    assert before_b[2] == newest['generation'] and not before_b[1]

    post.printed(runtime, [opened_a])  # A's waiter: its text reached the seat
    assert attempt_result(w, opened_a) == 'watch', 'A closes its own attempt'
    assert evidence(w, w.registration, opened_a) is not None and evidence(w, newest, opened_a) is None, (
        "A's receipt stays under A's generation")
    assert attempt_result(w, opened_b) is None, "B's distinct attempt is untouched"
    assert (evidence(w, newest, opened_b), saved_b.exists(),
            inbox_watch.generation(runtime, w.seat.name)) == before_b, "B's generation, binding and evidence stand"
    assert inbox_watch._attempt_marker(runtime, newest['generation']) == marker_b

    # A's own completion: its notice's enqueue and dequeue, then its callback turn after B's turn end.
    append(w.path, *completed_watch(CALL, TASK, 9, after=f'end-{OTHER_CALL}'))
    json_record.release(w.path)
    background = claude._Reader(w.path).background
    assert background.tasks[CALL].phase == 'ended', "A's task ends on its own record path"
    assert background.tasks[OTHER_CALL].phase == 'pending', 'B still runs'
    found = inventory(w)
    inbox_watch.retire(runtime, w.seat.name, newest)
    monkeypatch.setattr(inbox_watch, 'process', lambda pid: None)
    assert not inbox_watch.completed(w.seat, AT + timedelta(seconds=1), found), "A's job is not B's generation's"
    assert not inbox_watch.completed(w.seat, AT + timedelta(seconds=5), found), "nor is B's, while A could own it"


# -- the historical binding on a tie, at the resumed stop and at the completion ------------------------------------


@pytest.mark.parametrize('tie', [False, True], ids=['alone', 'tie'])
def test_a_historical_binding_on_a_tie_proves_neither_its_stop_nor_its_completion(tmp_path, monkeypatch, tie):
    if tie:
        w = historical_tie(tmp_path, monkeypatch)
    else:
        w = world(tmp_path, monkeypatch, watch_rows(OTHER_CALL, OTHER_TASK), 2.5)
        bind(w.seat)
    assert json.loads(w.saved.read_text())['call'] == OTHER_CALL
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, w.registration)
    monkeypatch.setattr(inbox_watch, 'process', lambda pid: None)
    called_at = AT + timedelta(seconds=1)
    # The completion consumer, on this launch: B's own completion is proved only with no rival.
    assert inbox_watch.completed(w.seat, called_at, inventory(w)) is not tie
    # The resumed stop path: B's stopped notice after the relaunch, settled on its saved binding only with no rival.
    append(w.path, resume_notice(task=OTHER_TASK, call=OTHER_CALL))
    w.current[0] = launch(w.path, 5, resume=True)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda pid, start: True)
    json_record.release(w.path)
    reader = claude._Reader(w.path)
    reader.state()
    launched, history = claude_watch.joined_launches(w.path)
    found = reader.background.watch_inventory(history[-1][0])
    _, settled_calls = claude_watch.scoped_stops(w.path, reader.background, reader.task_queue.stopped, history,
                                                 inventory=found)
    assert (OTHER_CALL in settled_calls) is not tie


# -- the service's first pass: from the record to the status line, and no wake -----------------------------------


def measured(tmp_path, rows):
    """The inbox-watch calls the real reader gives for ROWS, launched just before them (BackgroundBash.watch_inventory,
    as the adapter's inbox_watch_inventory reads it for the joined launch)."""
    path = record(tmp_path / 'record', rows)
    return claude._Reader(path).background.watch_inventory(AT - timedelta(seconds=1))


@pytest.mark.parametrize('case, words', [
    ('both pending, newest retired', inbox_watch.RIVALS),
    ('both pending, armed', inbox_watch.RIVALS),
    ('one pending, unbound, not armed', inbox_watch.UNCERTAIN),
    ('one watch, armed', None),
])
def test_the_first_pass_keeps_the_fact_from_the_record_and_the_status_names_it_with_no_wake(
        desk, tmp_path, monkeypatch, case, words):  # noqa: F811
    rows = started_watch() if case == 'one watch, armed' else sequential('a')
    if case.startswith('one pending'):
        rows = foreground(CALL, 1, 2) + watch_rows(OTHER_CALL, OTHER_TASK, second=4, prompt='prompt-second')
    found = measured(tmp_path, rows)
    running = [entry for entry in found if entry.gone_at is None]
    assert len(running) == (2 if words == inbox_watch.RIVALS else 1)
    # The desk's own record is a stand-in shape, read by the stand-in program, which judges no watch calls of its
    # own: its adapter is given the calls the real reader read above, and no saved binding.
    harness = type(desk.seat.harness)
    monkeypatch.setattr(harness, 'inbox_watch_inventory', lambda self, record, launched: found, raising=False)
    monkeypatch.setattr(harness, 'inbox_watch_retained', lambda self, record, marker: None, raising=False)
    if case.endswith(', armed'):
        desk.watch(os.getpid(), 'a' * 32)
    elif case == 'both pending, newest retired':
        desk.watch(os.getpid(), 'a' * 32)
        post.watch_file(desk.runtime, 'desk').unlink()  # the newest retired; its generation stays, as retire leaves it
    else:
        desk.watch(os.getpid())  # one arm with no generation: no saved binding can name the running call
        post.watch_file(desk.runtime, 'desk').unlink()
    assert inbox_watch.observe_conflict(desk.seat) == words
    assert inbox_watch.conflict(desk.seat) == words
    message = desk.order()
    step = watch._run_step('unarmed', desk.seat, {'pending': [message]}, None, None, {})
    if words is None:
        assert not any(op[0] == 'seat_holds' for op in step.ops)
        return
    assert ('seat_holds', f'desk: {words}', 'append') in step.ops, step.ops
    assert not any(op[0] == 'unarmed' for op in step.ops), 'never no watch armed'
    for _ in range(3):
        human_wake.run(desk.seat)
    assert desk.pastes() == [] and desk.keys() == [], 'no waking line'
    assert human_wake.candidate_hold(desk.seat) == f'human wake held: {words}'
    assert not human_wake.action_required(desk.seat, human_wake.candidate_hold(desk.seat)), 'nothing asked'


# -- the ship's own proof that an earlier watch ended ---------------------------------------------------------------


def resumed_rearm(tmp_path, monkeypatch, proof):
    """Main's resume case (test_exact_binding_survives_retirement_rearm_and_reader_restart): watch A bound in launch
    one, its generation retired, a resume, A's stopped notice, then watch B called and registered in launch two. The
    record never proves A gone. PROOF says what the ship holds of A: 'gone' (its registering process, by its saved
    pid and start, is gone), 'alive' (that process still runs) or 'no-identity' (A's saved binding has no recorded
    start)."""
    path = record(tmp_path, started_watch())
    current = [launch(path, -1)]
    seat = current_seat(path, current)
    first = register(seat, 1.5, monkeypatch)
    bind(seat)
    folder = claude_watch.bindings_path(path)
    saved = folder / (first['generation'] + '.json')
    assert json.loads(saved.read_text())['call'] == CALL
    inbox_watch.retire(seat.ship.runtime, seat.name, first)
    append(path, resume_notice())
    current[0] = launch(path, 5, resume=True)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda pid, start: proof != 'alive'
                        and (pid, start) == (os.getpid(), '1000'))
    if proof == 'no-identity':
        kept = json.loads(saved.read_text())
        del kept['process_start']
        saved.write_text(json.dumps(kept) + '\n')
    append(path, *next_watch())
    second = register(seat, 9.5, monkeypatch)
    ended = claude_watch.ship_ended(path)
    bind(seat)
    return SimpleNamespace(path=path, seat=seat, first=first, second=second, ended=ended, saved=saved,
                           rearmed=folder / (second['generation'] + '.json'), current=current)


def test_a_retired_watch_whose_process_is_gone_is_no_rival_after_a_resume(tmp_path, monkeypatch):
    r = resumed_rearm(tmp_path, monkeypatch, 'gone')
    assert r.ended == frozenset({CALL})
    inventory = r.seat.harness.inbox_watch_inventory(r.path, r.current[0])
    assert [entry.call for entry in inventory if entry.gone_at is None] == [CALL, CALL + 'B'], 'the record alone'
    assert json.loads(r.rearmed.read_text())['call'] == CALL + 'B'
    registered = claude_watch._timestamp(r.second['watch'].split()[1])
    assert not claude.ClaudeHarness.inbox_watch_rivalled(None, inventory, AT + timedelta(seconds=9), registered,
                                                         record=r.path)
    assert claude.ClaudeHarness.inbox_watch_rivalled(None, inventory, AT + timedelta(seconds=9), registered), \
        'with no record, the reading alone rules'
    assert inbox_watch.observe_conflict(r.seat) is None
    # The generation A registered still the canonical one: never replaced, so never retired, and A no longer excluded.
    inbox_watch.generation_path(r.seat.ship.runtime, r.seat.name).write_text(r.first['generation'] + '\n')
    assert CALL not in claude_watch.ship_ended(r.path)


@pytest.mark.parametrize('proof', ['alive', 'no-identity'])
def test_anything_less_than_the_ships_whole_proof_keeps_the_earlier_watch_a_rival(tmp_path, monkeypatch, proof):
    r = resumed_rearm(tmp_path, monkeypatch, proof)
    assert r.ended == frozenset()
    assert not r.rearmed.exists(), 'B is left unbound: A may still own its registration'
    registered = claude_watch._timestamp(r.second['watch'].split()[1])
    assert claude.ClaudeHarness.inbox_watch_rivalled(None, r.seat.harness.inbox_watch_inventory(r.path, r.current[0]),
                                                     AT + timedelta(seconds=9), registered, record=r.path)
