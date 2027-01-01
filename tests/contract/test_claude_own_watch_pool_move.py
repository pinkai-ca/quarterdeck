"""A person's seat moves between its pools while its own inbox watch is armed, or has completed with its notice waiting.

Both moves, by hand (qd set pool: select_request) and at a limit (failover: _wall_idle_hold), read one proof,
idle.move_reading. A registered watch can be set aside by idle.execution. An automatic subscription switch also checks the original tools. A watch that completed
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
from tests.unit.test_claude_marked_read_tools import conversation, plain_marked_read, restating_snapshot
from tests.unit.test_idle_second_witness import NOTHING, ONE_SHELL, Case, case, text  # noqa: F401 (the case fixture)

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
        monkeypatch.setattr(inbox_watch, 'completed',
                            lambda seat, called, watch_calls=None: asked.append(called) or completed)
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
    monkeypatch.setattr(inbox_watch, 'completed', lambda seat, called, watch_calls=None: True)
    assert idle.reading(made.seat).hold.dimension == 'queue-unknown', 'relaunch, compaction and the rest are unchanged'
    assert idle.move_reading(made.seat).hold is None


def test_the_move_leaves_the_ship_message_a_file_in_the_seats_inbox(case, tmp_path, monkeypatch):
    """The completion's text is the program's own notice; what the watch printed stays the ship's post, open for the
    seat and read again by qd inbox and its index once it is moved."""
    made = case(read(tmp_path, COMPLETED), text(NOTHING), human=True, version=NEW)
    monkeypatch.setattr(inbox_watch, 'completed', lambda seat, called, watch_calls=None: True)
    store = post.Store(made.seat.ship.runtime)
    message = store.new('order', 'pike', made.seat.name, 'Synthetic order for the moved seat.')
    before = sorted(path.name for path in (made.seat.ship.runtime / 'post').rglob('*') if path.is_file())
    svc = made.service(monkeypatch)
    svc.failover()
    assert made.moved == ['pool-oak']
    assert [entry.id for entry in store.open_for(made.seat.name)] == [message.id]
    assert sorted(path.name for path in (made.seat.ship.runtime / 'post').rglob('*') if path.is_file()) == before


# The same synthetic launch with the real execution reader, including its unknown-tool projection.
SINGLE = ONE_SHELL + ' · ↓ to manage'
LINKED = [forms.bridge_pointer(), forms.bridge_status(-1, None, 'synthetic-bridge-status'),
          forms.flow('data-flow-records', snapshot=True,
                     records=[dict(tool_name='RemoteControlLinked', event_id=forms.REMOTE_EVENT)])]
NOTE = dict(type=claude.HISTORY_SUPPRESSION, sessionId=forms.SESSION, ts=forms.stamp(4), cause='migration')
BOOKKEEPING = [plain_marked_read(), restating_snapshot(), NOTE]


def inbox_case(case, path, *, bottom=NOTHING, **options):
    made = case(None, text(bottom), **dict(dict(version=NEW, human=True, alone=True), **options))
    seat = made.seat
    seat.record = lambda: path
    native = claude.ClaudeHarness()
    for name in ('state', 'inbox_view', 'inbox_version', 'reading_fingerprint', 'extra_shells'):
        setattr(seat.harness, name, getattr(native, name))
    return made


def dispatch(made, monkeypatch, entry, *, resume=True, change=None):
    svc = made.service(monkeypatch)
    made.svc = svc
    seat = made.seat
    seat.spec.harness = 'claude'
    seat.resumable = lambda: resume
    seat.declaration = SimpleNamespace(pools=seat.spec.pools, for_pool=lambda pool: seat.spec)
    seat._accept_pool = lambda declaration, pool: None
    seat.retiring = lambda: None
    svc.ship = SimpleNamespace(pool=lambda pool: pool, pools=seat.ship.pools)
    svc.request_metadata = {}
    monkeypatch.setattr(service, 'Door', door.Door)

    def failover_to(pool, *, ready, recheck):
        assert recheck
        if change:
            change()
        if not ready():
            return None
        assert svc.resumes_on(seat, pool)
        made.moved.append(pool)
        seat.pool = SimpleNamespace(name=pool)
        made.launch.pid += 1
        return 'synthetic resume'

    seat.failover_to = failover_to
    if entry == 'select':
        svc.select_request(seat, 'pool-oak', {'origin': request_queue.launch_binding(seat)})
    else:
        svc.failover()
    return made.moved


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('form', ['empty', 'armed', 'notice', 'known-armed', 'known-notice'])
def test_inbox_move_proves_the_same_conversation_at_both_boundaries(tmp_path, case, monkeypatch, entry, form):
    rows = conversation() if form == 'empty' else ARMED
    if not form.startswith('known'):
        rows = rows + BOOKKEEPING
    if form.endswith('notice'):
        rows = rows + [completion()]
    path = forms.record(tmp_path, LINKED + rows)
    assert claude._Reader(path).remote_control_startup.linked
    made = inbox_case(case, path, bottom=SINGLE if form.endswith('armed') else NOTHING)
    monkeypatch.setattr(inbox_watch, 'completed',
                        lambda seat, called, watch_calls=None: called == forms.AT + timedelta(seconds=1))
    if not form.startswith('known'):
        state = claude.state(path)
        assert state.pending_tools is None and len(state.active_tools) == int(form != 'empty')
        assert idle.reading(made.seat).hold
    assert dispatch(made, monkeypatch, entry) == ['pool-oak']


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('difference', [
    'crew', 'other-shell', 'older-shell', 'another-tool', 'queued', 'typed', 'other-notice', 'unregistered',
    'not-alone', 'wrong-footer', 'unknown-row', 'unmeasured', 'no-resume', 'changed-record', 'changed-watch',
    'changed-child', 'unread-child', 'no-completion', 'late-input', 'pending-remote', 'linked-mismatch',
])
def test_each_independent_doubt_still_holds(tmp_path, case, monkeypatch, entry, difference):
    rows = ARMED + BOOKKEEPING
    if difference in ('other-shell', 'older-shell'):
        rows = with_other_shell(rows)
        if difference == 'older-shell':
            rows[3].update(timestamp=forms.stamp(.5))
            rows[4].update(timestamp=forms.stamp(.7))
            rows = [rows[0], *rows[3:5], *rows[1:3], *rows[5:]]
    if difference == 'another-tool':
        rows = [*rows[:3], forms.tool(2.5, NEW, 'other', 'Read', file_path='/synthetic'), *rows[3:]]
    if difference == 'queued':
        rows += [forms.queue('enqueue', 7, content='Synthetic follow-up')]
    if difference == 'other-notice':
        rows += [forms.queue('enqueue', 7, content=other_notice())]
    if difference == 'unknown-row':
        rows += [dict(type='unmeasured-native-row')]
    if difference == 'no-completion':
        rows = rows[:3] + BOOKKEEPING
    if difference == 'late-input':
        rows += [forms.typed(8, 'another', 'Synthetic later input')]
    if difference == 'pending-remote':
        rows += forms.remote_typed(8, 'Synthetic remote input')[:-1]
    if difference == 'linked-mismatch':
        rows[0] = dict(rows[0], sessionId='different-session')
    path = forms.record(tmp_path, LINKED + rows)
    made = inbox_case(case, path, bottom=NOTHING if difference == 'wrong-footer' else SINGLE,
                      version='2.1.357' if difference == 'unmeasured' else NEW,
                      human=difference != 'crew', alone=difference != 'not-alone',
                      registered=difference != 'unregistered')
    if difference == 'typed':
        made.shown = text(SINGLE, box='❯ Synthetic draft')
    if difference == 'pending-remote':
        assert claude._Reader(path).remote_input.pending
    if difference == 'unread-child':
        child = path.with_suffix('') / 'subagents' / 'agent-unread.jsonl'
        child.parent.mkdir(parents=True)
        child.write_text('incomplete')
    if difference.startswith('changed-'):
        def change():
            if difference == 'changed-record':
                path.write_bytes(path.read_bytes() + (json.dumps(NOTE) + '\n').encode())
            elif difference == 'changed-watch':
                marker = inbox_watch.generation_path(made.seat.ship.runtime, made.seat.name)
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text('1' * 32)
            else:
                (path.with_suffix('') / 'subagents').mkdir(parents=True)
    else:
        change = None
    assert dispatch(made, monkeypatch, entry, resume=difference != 'no-resume', change=change) == []


@pytest.mark.parametrize('rows, reason', [
    (ARMED, idle.WATCH_VERSION), (COMPLETED, idle.NOTICE_VERSION),
    (conversation(plain_marked_read()), idle.EMPTY_VERSION),
])
def test_unmeasured_move_names_the_missing_proof(tmp_path, case, rows, reason):
    from quarterdeck import move_hold
    made = inbox_case(case, forms.record(tmp_path, rows), version='2.1.357')
    assert idle.move_reading(made.seat).hold.reason == reason
    assert move_hold.reading(made.seat) == reason


def test_inbox_reread_still_requires_the_linked_child_and_its_terminal_notice(tmp_path, case):
    from tests.contract import test_claude_2331_background as child
    marked = dict(plain_marked_read(), sessionId=child.SESSION)
    root = [child.prompt(0), *child.agent_rows(), child.duration(6), *child.agent_notice(7), child.duration(8), marked]
    path = child.fixture(tmp_path, root, child.child_rows())
    made = inbox_case(case, path)
    assert idle.move_reading(made.seat).hold is None
    child.child_path(path).unlink()
    assert idle.move_reading(made.seat).hold is not None


@pytest.mark.parametrize('rows, base_pending', [([NOTE], ()), ([plain_marked_read()], None)])
def test_linked_zero_watch_distinguishes_the_initial_projection_from_the_later_hold(tmp_path, rows, base_pending):
    path = forms.record(tmp_path, LINKED + conversation(*rows))
    reader = claude._Reader(path)
    assert reader.remote_control_startup.linked and not reader.remote_input.pending
    assert reader.children.sessions == {forms.SESSION}
    base = reader.children.project(claude.JsonLinesReader.state(reader), reader.background,
                                   claude.INPUT_IGNORED, claude.ai_title)
    assert base.pending_tools == base_pending and base.active_tools == ()
    held = reader.state()
    assert held.pending_tools is None and held.active_tools == () and held.queue_error is None
    view, reason = claude.ClaudeHarness().inbox_view(path, SimpleNamespace(version=NEW), held, receipts=True)
    assert reason is None and idle.check(view) is None
    assert claude.state(path).pending_tools is None and claude.inputs(path).skip_counts


@pytest.mark.parametrize('difference, label', [
    ('foreign-session', 'linked session mismatch'), ('metadata', 'metadata session mismatch'),
    ('remote', 'remote input request unproved'), ('child', 'child doubt'),
])
def test_inbox_reread_names_independent_doubts_without_input_text(tmp_path, difference, label):
    rows = LINKED + conversation(NOTE)
    if difference == 'foreign-session':
        rows[3] = dict(rows[3], sessionId='other-session')
    if difference == 'metadata':
        rows += [dict(forms.flow('data-flow-records', records=[]), sessionId='other-session')]
    if difference == 'remote':
        rows += forms.remote_typed(8, 'Synthetic remote input')[:-1]
    path = forms.record(tmp_path, rows)
    if difference == 'child':
        child = path.with_suffix('') / 'subagents' / 'agent-unread.jsonl'
        child.parent.mkdir(parents=True)
        child.write_text('incomplete')
    assert claude.ClaudeHarness().inbox_view(path, SimpleNamespace(version=NEW), claude.state(path)) == (None, label)


def test_changed_registration_during_completion_never_publishes_a_clear_move(tmp_path, case, monkeypatch):
    made = inbox_case(case, forms.record(tmp_path, COMPLETED))

    def changed(seat, called, watch_calls=None):
        marker = inbox_watch.generation_path(seat.ship.runtime, seat.name)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text('2' * 32)
        return True

    monkeypatch.setattr(inbox_watch, 'completed', changed)
    assert idle.move_reading(made.seat).hold.dimension == 'identity'


def test_the_wall_keeps_the_fixed_watch_refusal(tmp_path, case, monkeypatch):
    from quarterdeck import move_hold
    made = inbox_case(case, forms.record(tmp_path, ARMED + BOOKKEEPING), bottom=SINGLE, alone=False)
    made.service(monkeypatch).failover()
    reason, observed = move_hold.wall_reading(made.seat)
    assert observed and idle.WATCH_PROCESS in reason


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('difference', ['unproved-retirement', 'other-notice', 'unrecorded', 'typed'])
def test_an_inbox_reread_cannot_set_aside_any_other_notice_or_input(tmp_path, case, monkeypatch, entry, difference):
    rows = ARMED + BOOKKEEPING + [completion()]
    if difference == 'other-notice':
        rows += [completion()]
    if difference == 'unrecorded':
        rows += [forms.queue('enqueue', 11)]
    if difference == 'typed':
        rows += [forms.queue('enqueue', 11, content='Synthetic follow-up')]
    made = inbox_case(case, forms.record(tmp_path, rows))
    monkeypatch.setattr(inbox_watch, 'completed', lambda *args: difference != 'unproved-retirement')
    held = idle.move_reading(made.seat).hold
    assert held is not None
    if difference == 'unproved-retirement':
        assert held.reason == idle.WATCH_ENDED
    assert dispatch(made, monkeypatch, entry) == []


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('difference, label', [
    ('no-notes', 'no measured bookkeeping explains the tool doubt'),
    ('footer', idle.WATCH_SCREEN), ('shell', idle.WATCH_EXTRA),
    ('composer', 'the composer could not be read'),
    ('process', idle.WATCH_PROCESS), ('crew', 'inbox move exception requires a human seat'),
    ('version', idle.WATCH_VERSION), ('notice-version', idle.NOTICE_VERSION),
    ('empty-version', idle.EMPTY_VERSION), ('child', idle.WATCH_NOTICE + ': child doubt'),
    ('remote', idle.WATCH_NOTICE + ': remote input request unproved'),
])
def test_inbox_refusal_is_published_without_wall_fallback(tmp_path, case, monkeypatch, entry, difference, label):
    from quarterdeck import move_hold
    rows = ARMED + BOOKKEEPING
    if difference == 'no-notes':
        rows = ARMED
    if difference == 'empty-version':
        rows = conversation(NOTE)
    if difference in ('notice-version', 'child', 'remote'):
        rows += [completion()]
    path = forms.record(tmp_path, rows)
    if difference == 'child':
        child = path.with_suffix('') / 'subagents' / 'agent-unread.jsonl'
        child.parent.mkdir(parents=True)
        child.write_text('incomplete')
    footer = {'footer': '  unrecognized footer', 'shell': SINGLE.replace('1 shell', '2 shells')}.get(difference, SINGLE)
    made = inbox_case(case, path, bottom=footer, version='2.1.357' if difference.endswith('version') else NEW,
                      human=difference != 'crew', alone=difference != 'process')
    if difference == 'no-notes':
        from dataclasses import replace
        made.seat.harness.state = lambda record: replace(claude.state(record), pending_tools=None)
    if difference == 'composer':
        made.shown = None
    if difference == 'remote':
        # Exercise forwarding independently. An actual new remote turn can hold earlier.
        made.seat.harness.inbox_view = lambda *args: (None, 'remote input request unproved')

    def forbidden(*args):
        pytest.fail('an inbox refusal reached another wall allowance')

    monkeypatch.setattr(service.Service, '_background_notices_proved', forbidden)
    monkeypatch.setattr(service.Service, '_closed_history_proved', forbidden)
    assert dispatch(made, monkeypatch, entry) == []
    seat = made.seat
    assert move_hold.reading(seat) == label
    if entry == 'select':
        runtime = seat.ship.runtime
        request = request_queue.enqueue(runtime, 'select', dict(seat=seat.name, pool='pool-oak',
                                                              origin=request_queue.launch_binding(seat)))
        request_queue.hold(request, request_queue.metadata(request), *made.svc.request_wait)
        row, = request_queue.pending(runtime, seat.name)
        assert label in request_queue.describe(row)
    else:
        reason, observed = move_hold.wall_reading(seat)
        assert observed and label in reason


def test_the_watch_alone_cannot_explain_an_unknown_tool_reading(tmp_path):
    from dataclasses import replace
    path = forms.record(tmp_path, ARMED)
    held = replace(claude.state(path), pending_tools=None)
    assert claude.ClaudeHarness().inbox_view(path, SimpleNamespace(version=NEW), held) == (
        None, 'no measured bookkeeping explains the tool doubt')


@pytest.mark.parametrize('notes', [[plain_marked_read()], [NOTE]])
def test_completion_was_vetoed_before_the_queue_override(tmp_path, notes):
    path = forms.record(tmp_path, ARMED + notes)
    assert claude.state(path).pending_tools is None
    forms.record(tmp_path, ARMED + notes + [completion()])
    state = claude.state(path)
    assert state.queue_error == idle.OWN_WATCH_NOTICE and state.own_watch_completion is None
    view, reason = claude.ClaudeHarness().inbox_view(path, SimpleNamespace(version=NEW), state)
    assert reason is None and view.own_watch_completion == forms.AT + timedelta(seconds=1)


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('form', ['armed', 'notice', 'empty', 'known-armed'])
@pytest.mark.parametrize('changed', [False, True])
def test_inbox_move_rechecks_before_retirement_and_resumes_the_joined_record(
        tmp_path, monkeypatch, entry, form, changed):
    """Real request, wall, Seat.failover_to and down. Only the terminal, process, provider and startup are inert."""
    from dataclasses import replace
    from quarterdeck import credential, provenance, quota, record_owner, seat as seatmod
    from quarterdeck.seat import Launched, Seat
    from quarterdeck.ship import Pool, SeatSpec, Session, Ship
    from quarterdeck.tmux import Pane

    names = ('first', 'second')
    pools = {name: Pool(name, 'anthropic') for name in names}
    spec = SeatSpec('quill', 'office', 'worker', 'claude', names, model='synthetic',
                    sandbox=False, pool_choices={name: {} for name in names})
    ship = Ship(tmp_path / 'ship', 'synthetic', 'operator', tmp_path, pools,
                {'office': Session('office', 'Synthetic', human=True)}, {spec.name: spec})
    pane = Pane('%1', 'Synthetic', spec.name, 1201, 100, 40, False, False, None)
    footer = SINGLE if form.endswith('armed') else NOTHING
    live = SimpleNamespace(pane=pane, shown=text(footer))
    actions = []

    def retire(ident, *, expected_pid):
        assert (ident, expected_pid) == (pane.id, pane.pid)
        actions.append('retire')
        live.pane = None

    tmux = SimpleNamespace(pane=lambda ident: live.pane if live.pane and live.pane.id == ident else None,
                           capture=lambda *args, **kwargs: live.shown, kill_window=retire)
    seat = Seat(ship, spec, tmux)
    seat.home.mkdir(parents=True)
    seat.move_to('first')
    path = seat.home / 'projects' / 'workspace' / f'{forms.SESSION}.jsonl'
    path.parent.mkdir(parents=True)
    rows = conversation(NOTE) if form == 'empty' else ARMED + BOOKKEEPING
    if form == 'known-armed':
        rows = ARMED
    if form == 'notice':
        rows += [completion()]
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    when = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    before = Launched(pane.id, pane.pid, when, 'first', None, [seat.harness.program], NEW, 'claude',
                      start=str(pane.pid), provider_route=provenance.provider_route(seat.pool))
    before.write(seat.trusted / trusted_files.LAUNCH)
    (seat.trusted / trusted_files.RECORD).write_text(str(path))
    record_owner.register(seat.trusted, path, 'claude')
    assert seat.record() == path
    original = seat._final_down_binding

    def final(launched):
        assert post.admission_owner(ship.runtime, seat.name) is not None
        assert callable(seat._pool_recheck)
        actions.append('check')
        if changed:
            live.shown = (text(SINGLE.replace('1 shell', '2 shells')) if form == 'known-armed'
                          else text(footer, box='❯ Synthetic draft'))
        original(launched)

    def start(resume, *, observation=None, target=None):
        assert resume and target.id == forms.SESSION and target.record == path
        actions.append('resume')
        live.pane = replace(pane, id='%2', pid=1202)
        replace(before, pane=live.pane.id, pid=live.pane.pid, pool=seat.pool.name, resume=target.id).write(
            seat.trusted / trusted_files.LAUNCH)
        return 'synthetic resume'

    monkeypatch.setattr(seat, '_final_down_binding', final)
    monkeypatch.setattr(seat, '_up', start)
    monkeypatch.setattr(seat, '_observe_selection', lambda *_: ('synthetic', None))
    monkeypatch.setattr(credential, 'reseed', lambda *args, **kwargs: [])
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: str(pid))
    monkeypatch.setattr(seatmod, 'process_alive', lambda *args: False)
    monkeypatch.setattr(service.machine, 'processes', lambda: {})
    monkeypatch.setattr(service, 'seats', lambda *args: [seat])
    monkeypatch.setattr(quota, 'current_walled', lambda *args: True)
    monkeypatch.setattr(quota, 'candidate_pools', lambda target: ['second'])
    for method in ('current', 'alone', 'completed'):
        monkeypatch.setattr(inbox_watch, method, lambda *args: True)
    svc = service.Service(ship, tmux)
    monkeypatch.setattr(svc, 'seat', lambda name: seat)
    monkeypatch.setattr(svc, 'resolved_seats', lambda **kwargs: [seat])
    monkeypatch.setattr(svc, 'known_open', lambda *_: True)
    from tests.unit.test_cross_program_failover import usage
    usage(svc, 'second', 0.1)  # the final admission rereads room from the ledger
    try:
        if entry == 'select':
            request = request_queue.enqueue(ship.runtime, 'select', dict(
                seat=seat.name, pool='second', origin=request_queue.launch_binding(seat)))
            svc.requests()
            if changed:
                assert request.exists() and request_queue.metadata(request)['select_wait']
        else:
            svc.failover()
        assert not hasattr(seat, '_pool_recheck')
        if entry == 'failover' and form.endswith('armed'):
            assert not actions and live.pane == pane
            assert seat.pool.name == 'first' and seat.launched() == before
        elif changed:
            assert actions == ['check'] and live.pane == pane
            assert seat.pool.name == 'first' and seat.launched().pid == pane.pid
        else:
            assert actions == ['check', 'retire', 'resume']
            assert seat.pool.name == 'second' and seat.launched().resume == forms.SESSION
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('entry', ENTRIES)
def test_visible_extra_shell_vetoes_an_otherwise_registered_watch(tmp_path, case, monkeypatch, entry):
    from quarterdeck import move_hold
    made = inbox_case(case, forms.record(tmp_path, ARMED), bottom=SINGLE)
    proof = idle.move_reading(made.seat).witness
    assert proof.form == 'registered watch'
    made.shown = text(SINGLE.replace('1 shell', '2 shells'))
    assert not idle.same_inbox(made.seat, proof, door.Door(made.seat).screen())
    assert dispatch(made, monkeypatch, entry) == []
    assert move_hold.reading(made.seat) == idle.WATCH_EXTRA


@pytest.mark.parametrize('entry', ENTRIES)
def test_registered_watch_with_no_launch_version_holds_both_moves(tmp_path, case, monkeypatch, entry):
    from quarterdeck import move_hold
    made = inbox_case(case, forms.record(tmp_path, ARMED), bottom=SINGLE, version=None)
    assert idle.reading(made.seat).hold is None
    assert dispatch(made, monkeypatch, entry) == []
    assert move_hold.reading(made.seat) == idle.WATCH_VERSION


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('watch', [False, True])
@pytest.mark.parametrize('earlier', ['turn', 'typed', 'unknown-input', 'queue'])
def test_unmeasured_launch_preserves_earlier_holds(tmp_path, case, monkeypatch, entry, watch, earlier):
    from dataclasses import replace
    from quarterdeck import move_hold
    rows = copy.deepcopy(ARMED)
    if not watch:
        rows[1]['message']['content'][0]['input']['command'] = 'sleep 600'
    path = forms.record(tmp_path, rows)
    made = inbox_case(case, path, bottom=SINGLE, version='2.1.357')
    native = claude.state(path)
    assert native.pending_tools == ('Bash',)
    assert bool(native.active_tools[0].inbox_watch_started) == watch
    if earlier == 'unknown-input':
        # Only the Claude reader's extended state carries input_hold. Keep the
        # actual reader through dispatch, with the same task still present.
        mixed = forms.plain_repeat()
        mixed['records'].append(dict(mark_sent_by=forms.SESSION, response_id='msg_SyntheticNew'))
        forms.record(tmp_path, [*rows, mixed])
        state = claude.state(path)
        assert bool(state.active_tools[0].inbox_watch_started) == watch
        expected = idle.Hold('input-unknown', claude.MIXED_REMOTE_INPUT)
        assert idle.check(state) == expected
    else:
        change = {'turn': dict(turn_open=True), 'typed': dict(queued=('synthetic',)),
                  'queue': dict(queue_error='unknown queue operation')}[earlier]
        state = replace(native, **change)
        made.seat.harness.state = lambda record: state
        expected = idle.check(state)
    assert idle.move_reading(made.seat).hold == expected
    assert dispatch(made, monkeypatch, entry) == []
    if earlier == 'unknown-input':
        assert move_hold.reading(made.seat) == claude.MIXED_REMOTE_INPUT


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('kind', ['unrelated', 'missing-call', 'unknown-bash', 'other-tool', 'other-notice'])
def test_work_without_a_watch_candidate_never_identifies_a_watch(tmp_path, case, monkeypatch, entry, kind):
    from dataclasses import replace
    from quarterdeck import move_hold
    from quarterdeck.harness.types import ActiveTool
    rows = copy.deepcopy(ARMED)
    rows[1]['message']['content'][0]['input']['command'] = 'sleep 600'
    path = forms.record(tmp_path, rows)
    made = inbox_case(case, path, bottom=SINGLE, version='2.1.357')
    state = claude.state(path)
    assert state.pending_tools == ('Bash',) and state.active_tools[0].inbox_watch_started is None
    expected = idle.tool_reason(state)
    if kind == 'missing-call':
        state = replace(state, active_tools=())
        expected = idle.BASH_UNKNOWN
    elif kind == 'unknown-bash':
        state = replace(state, pending_tools=None)
        expected = idle.BASH_UNKNOWN
    elif kind == 'other-tool':
        state = replace(state, pending_tools=None, active_tools=(ActiveTool('Read', forms.AT),))
        expected = 'other tools are active'
    elif kind == 'other-notice':
        state = replace(state, pending_tools=None, queue_error=idle.OWN_WATCH_NOTICE)
        expected = idle.NOTICE_UNKNOWN
    made.seat.harness.state = lambda record: state
    hold = idle.move_reading(made.seat).hold
    assert hold.reason == expected and 'watch' not in hold.reason
    assert dispatch(made, monkeypatch, entry) == []
    assert 'watch' not in move_hold.reading(made.seat)
    if entry == 'select':
        assert expected in made.svc.request_wait[1]
    else:
        reason, observed = move_hold.wall_reading(made.seat)
        assert observed and 'watch' not in reason
