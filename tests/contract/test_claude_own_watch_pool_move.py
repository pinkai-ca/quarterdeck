"""A person's seat moves between its pools while its own inbox watch is armed, or has completed with its notice waiting.

Both moves, by hand (qd set pool: select_request) and at a limit (failover: _wall_idle_hold), read one proof,
idle.move_reading. A watch still armed is infrastructure in every reading (idle.execution). A watch that completed
leaves the program's notice of it in the queue: the record must name that form exactly, measured on 2.1.331
(own_watch_completion), and the watch's own registration must prove it was this launch's latest arm, now ended
(inbox_watch.completed). Every other unknown still holds: a crew seat, a person's queued typing, a second shell, an
unrelated or ambiguous notice, another version, or a registration that does not prove the watch.

Generated records of the measured shapes, generated registrations and synthetic screens only.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import door, idle, inbox_watch, post, request_queue, service, trusted_files
from quarterdeck.harness import claude, claude_background

from tests.contract import test_claude_own_watch as forms
from tests.unit.test_idle_second_witness import NOTHING, Case, case, text  # noqa: F401 (the case fixture)

NEW, OLD = forms.NEW, forms.OLD
OTHER_CALL, OTHER_TASK, OTHER_OUT = 'toolu_OtherShell', 'othershell', '/synthetic/other.output'


def completion():
    return forms.queue('enqueue', 10, content=forms.completed_notice())


def with_other_shell(rows):
    """A second background shell started in the same turn as the watch, acknowledged in the same measured form."""
    call = copy.deepcopy(rows[1])
    call.update(uuid='other-call', timestamp=forms.stamp(1.5))
    call['message']['content'][0].update(id=OTHER_CALL, input=dict(command='sleep 600', description='Synthetic sleep',
                                                                    run_in_background=True))
    result = copy.deepcopy(rows[2])
    result.update(timestamp=forms.stamp(1.7), sourceToolAssistantUUID='other-call', parentUuid='other-call')
    result['toolUseResult']['backgroundTaskId'] = OTHER_TASK
    result['message']['content'][0].update(
        tool_use_id=OTHER_CALL, content=f'Command running in background with ID: {OTHER_TASK}. Output is being written '
                                        f'to: {OTHER_OUT}. ' + claude_background.BASH_ACK_GUIDANCE)
    return rows[:3] + [call, result] + rows[3:]


def other_notice():
    return (forms.completed_notice().replace(forms.TASK, OTHER_TASK).replace(forms.CALL, OTHER_CALL)
            .replace(forms.OUT, OTHER_OUT).replace(forms.DESC, 'Synthetic sleep'))


def failed_notice():
    return (forms.completed_notice().replace('<status>completed', '<status>failed')
            .replace('completed (exit code 0)', 'failed with exit code 1'))


ARMED = forms.started_watch()
COMPLETED = ARMED + [completion()]
CONTROLS = {
    'typed-before-notice': ARMED + [forms.queue('enqueue', 9, content='a typed line'), completion()],
    'typed-after-notice': COMPLETED + [forms.queue('enqueue', 11, content='a typed line')],
    'second-shell': with_other_shell(ARMED) + [completion()],
    'unrelated-notice': with_other_shell(ARMED) + [forms.queue('enqueue', 10, content=other_notice())],
    'two-notices': with_other_shell(ARMED) + [completion(), forms.queue('enqueue', 10.5, content=other_notice())],
    'same-notice-twice': COMPLETED + [forms.queue('enqueue', 10.5, content=forms.completed_notice())],
    'failed-watch': ARMED + [forms.queue('enqueue', 10, content=failed_notice())],
    'unmeasured-version': forms.origin(OLD) + [completion()],
}


def read(tmp_path, rows):
    state, _ = claude.read(forms.record(tmp_path, rows))
    return state


# -- the record names the form -----------------------------------------------------------------------------------

def test_the_record_names_its_own_completed_watch_with_its_notice_waiting(tmp_path):
    state = read(tmp_path, COMPLETED)
    assert state.queue_error == idle.OWN_WATCH_NOTICE and state.queued == ()
    assert state.own_watch_completion == forms.AT + timedelta(seconds=1), 'the watch call time, for its registration'
    assert idle.check(state).dimension == 'queue-unknown', 'every ordinary reading still holds'


@pytest.mark.parametrize('name', sorted(CONTROLS))
def test_no_other_queue_or_work_is_named_as_the_watch(tmp_path, name):
    state = read(tmp_path, CONTROLS[name])
    assert getattr(state, 'own_watch_completion', None) is None
    assert idle.check(state) is not None


def test_an_armed_watch_is_not_a_completion(tmp_path):
    state = read(tmp_path, ARMED)
    assert state.pending_tools == ('Bash',) and state.queue_error is None
    assert getattr(state, 'own_watch_completion', None) is None


# -- the registration proves the watch ended -----------------------------------------------------------------------

REGISTER = ("import sys; from pathlib import Path; from quarterdeck import inbox_watch as w; "
            "r = w.register(Path(sys.argv[1]), 'desk'); print(r['watch'].strip()); "
            "sys.argv[2] == 'retire' and w.retire(Path(sys.argv[1]), 'desk', r)")


class Registration:
    """The framework's own registration and retirement, run in a process of their own that then exits."""

    def __init__(self, tmp_path):
        self.runtime = tmp_path / 'runtime'
        (self.runtime / 'seats' / 'desk').mkdir(parents=True)
        self.launched = datetime.now(timezone.utc) - timedelta(seconds=60)
        self.launch(self.launched)
        self.seat = SimpleNamespace(name='desk', ship=SimpleNamespace(runtime=self.runtime))

    def launch(self, at):
        record = trusted_files.path(self.runtime, 'desk', trusted_files.LAUNCH)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(dict(pid=os.getpid(), at=at.isoformat(), pane='%pane-desk', pool='pool-willow',
                                          harness='claude')) + '\n')

    def register(self, then='retire'):
        source = str(Path(inbox_watch.__file__).parents[1])
        done = subprocess.run([sys.executable, '-I', '-c', f'import sys; sys.path.insert(0, {source!r}); ' + REGISTER,
                               str(self.runtime), then], capture_output=True, text=True, check=True)
        return datetime.fromisoformat(done.stdout.split()[1])


def test_a_watch_registered_by_the_call_and_retired_is_completed(tmp_path):
    case = Registration(tmp_path)
    registered = case.register()
    assert inbox_watch.completed(case.seat, registered - timedelta(milliseconds=1))


def test_a_call_outside_its_launch_and_registration_proves_nothing(tmp_path):
    case = Registration(tmp_path)
    registered = case.register()
    assert not inbox_watch.completed(case.seat, case.launched - timedelta(seconds=1))
    assert not inbox_watch.completed(case.seat, registered + timedelta(seconds=1))
    assert not inbox_watch.completed(case.seat, None)


def test_a_registration_of_an_earlier_launch_proves_nothing(tmp_path):
    case = Registration(tmp_path)
    registered = case.register()
    case.launch(case.launched + timedelta(seconds=1))
    assert not inbox_watch.completed(case.seat, registered - timedelta(milliseconds=1))


def test_a_watch_still_running_is_not_completed(tmp_path):
    case = Registration(tmp_path)
    registration = inbox_watch.register(case.runtime, 'desk')  # this process registers it and still runs
    try:
        called = datetime.fromisoformat(registration['watch'].split()[1]) - timedelta(milliseconds=1)
        assert post.watch_reading(case.runtime, 'desk').armed is True
        assert not inbox_watch.completed(case.seat, called)
        post.watch_file(case.runtime, 'desk').unlink()  # not armed by its file, but its process still runs
        assert not inbox_watch.completed(case.seat, called)
    finally:
        post.watch_file(case.runtime, 'desk').unlink(missing_ok=True)


def test_an_unconfirmed_retirement_proves_nothing(tmp_path):
    case = Registration(tmp_path)
    registered = case.register(then='keep')  # its process exited without retiring its file
    assert inbox_watch.completed(case.seat, registered - timedelta(milliseconds=1)), 'an ended watch alone'
    post.watch_retirement_warning(post.watch_file(case.runtime, 'desk'), inbox_watch.generation(case.runtime, 'desk'))
    assert not inbox_watch.completed(case.seat, registered - timedelta(milliseconds=1))


# -- both moves --------------------------------------------------------------------------------------------------

@pytest.fixture
def move(case, tmp_path, monkeypatch):
    """Each move of one seat by one entry point; returns the pools it moved to."""
    def run(rows, entry, *, human=True, completed=True, registered=True):
        made = case(read(tmp_path, rows), text(NOTHING), human=human, version=NEW, registered=registered)
        asked = []
        monkeypatch.setattr(inbox_watch, 'completed', lambda seat, called: asked.append(called) or completed)
        svc = made.service(monkeypatch)
        seat = made.seat
        if entry == 'failover':
            svc.failover()
            return made.moved, asked
        seat.declaration = SimpleNamespace(pools=seat.spec.pools, for_pool=lambda pool: pool)
        seat._accept_pool = lambda declaration, pool: None
        seat.retiring = lambda: None
        svc.ship = SimpleNamespace(pool=lambda pool: pool)
        svc.request_metadata = {}
        monkeypatch.setattr(service, 'Door', door.Door)

        def failover_to(pool, *, ready):
            if not ready():
                return None
            made.moved.append(pool)
            seat.pool = SimpleNamespace(name=pool)
            made.launch.pid += 1
            return 'synthetic move proof'

        seat.failover_to = failover_to
        svc.select_request(seat, 'pool-oak', {'origin': request_queue.launch_binding(seat)})
        return made.moved, asked
    return run


ENTRIES = ('select', 'failover')


@pytest.mark.parametrize('entry', ENTRIES)
def test_a_persons_seat_with_its_watch_armed_moves(move, entry):
    moved, _ = move(ARMED, entry)
    assert moved == ['pool-oak']


@pytest.mark.parametrize('entry', ENTRIES)
def test_a_persons_seat_whose_watch_completed_with_its_notice_waiting_moves(move, entry):
    moved, asked = move(COMPLETED, entry)
    assert moved == ['pool-oak']
    assert asked and set(asked) == {forms.AT + timedelta(seconds=1)}, 'its registration was asked by the call time'


@pytest.mark.parametrize('entry', ENTRIES)
def test_a_crew_seat_with_a_completed_watch_still_holds(move, entry):
    moved, _ = move(COMPLETED, entry, human=False)
    assert moved == []


@pytest.mark.parametrize('entry', ENTRIES)
def test_a_completion_its_registration_does_not_prove_still_holds(move, entry):
    moved, _ = move(COMPLETED, entry, completed=False)
    assert moved == []


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('name', sorted(CONTROLS))
def test_every_other_queue_or_work_still_holds_a_persons_seat(move, entry, name):
    moved, _ = move(CONTROLS[name], entry)
    assert moved == []


@pytest.mark.parametrize('entry', ENTRIES)
def test_an_armed_watch_whose_registration_is_not_current_still_holds(move, entry):
    moved, _ = move(ARMED, entry, registered=False)
    assert moved == []


def test_every_other_reading_still_holds_on_the_completed_watch(case, tmp_path, monkeypatch):
    made = case(read(tmp_path, COMPLETED), text(NOTHING), human=True, version=NEW)
    monkeypatch.setattr(inbox_watch, 'completed', lambda seat, called: True)
    assert idle.reading(made.seat).hold.dimension == 'queue-unknown', 'relaunch, compaction and the rest are unchanged'
    assert idle.move_reading(made.seat).hold is None


def test_the_move_leaves_the_ship_message_a_file_in_the_seats_inbox(case, tmp_path, monkeypatch):
    """The completion's text is the program's own notice; what the watch printed stays the ship's post, open for the
    seat and read again by qd inbox and its index once it is moved."""
    made = case(read(tmp_path, COMPLETED), text(NOTHING), human=True, version=NEW)
    monkeypatch.setattr(inbox_watch, 'completed', lambda seat, called: True)
    store = post.Store(made.seat.ship.runtime)
    message = store.new('order', 'pike', made.seat.name, 'Synthetic order for the moved seat.')
    before = sorted(path.name for path in (made.seat.ship.runtime / 'post').rglob('*') if path.is_file())
    svc = made.service(monkeypatch)
    svc.failover()
    assert made.moved == ['pool-oak']
    assert [entry.id for entry in store.open_for(made.seat.name)] == [message.id]
    assert sorted(path.name for path in (made.seat.ship.runtime / 'post').rglob('*') if path.is_file()) == before
