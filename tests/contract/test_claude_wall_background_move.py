"""A person's seat at a spent subscription moves past the program's background notices, keeping its conversation, only
where each is proved: history wholly before the launch's proved physical prefix, or a current item with its own
native link (BACKGROUND_NOTICES). Every possible input of the person holds, by name: queued typing, an enqueue with no
text, an unbound Remote Control input, typing after the last proved turn end, and a box that is not empty. With no
proved prefix everything is current, and the move holds, naming why. Its notice names fixed kinds and counts alone.

Each measured family is read by the production reader from generated records of its 2.1.331 form, and decided by the
production wall reading: the ended launch's stopped notices (twice over, which closed history does not pass), a Bash
relaunch broken before its stopped carrier, a watch completion left absorbed at its turn's end, and the task queue's
held forms (enqueue-unproved, queue-disposition-unproved, intervening-turn, recorded-carrier-unmatched). The seat, its
screen, the wall, the teardown record and the prefix proof are stand-ins; the prefix proof alone is set by each test,
as the launch's companion would give it. No record of any seat, and no process, is read.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck import launch_teardown, process_tree, service, trusted_files
from quarterdeck.harness import claude

from tests.contract import test_claude_2331_background as base_forms
from tests.contract import test_claude_monitor_callback as callback_forms
from tests.contract import test_claude_own_watch as forms
from tests.contract import test_claude_remaining_task_notices as cause_forms
from tests.contract.test_claude_331_bash_resume import before_restart, resume_rows
from tests.contract.test_claude_spent_turn_move import TYPED_BOX, stopped_history, walled  # noqa: F401 (the fixture)
from tests.contract.test_claude_watch_resume_binding import append, launch
from tests.unit.test_idle_second_witness import NOTHING, case, text  # noqa: F401 (the case fixture)

UNBOUND_EVENT = 'event_00000000-0000-4000-8000-0000000000f1'
NOTICE = ('moved to pool pool-oak from synthetic at its wall; background notices that may not reach the new process, '
          'kept in the old conversation: ')
HELD = 'background notices held: '
QUEUE_FORMS = ('enqueue-unproved', 'queue-disposition-unproved', 'intervening-turn', 'recorded-carrier-unmatched')
ALL = 10_000  # a proved prefix past every row of the generated record


# -- the generated families ---------------------------------------------------------------------------------------

def two_stops(tmp_path):
    """The ended launch's stopped notice of its shell, and a second one: closed history cannot pass them."""
    path, current = stopped_history(tmp_path)
    again = forms.resume_notice()
    again.update(uuid='synthetic-second', promptId='synthetic-second-prompt', timestamp=forms.stamp(6.5))
    append(path, again)
    return path, dict(at=current.at, pid=current.pid)


def relaunch(tmp_path):
    """A crew restart's ordinary Bash exit, broken before its stopped carrier, then a closed turn of the new launch."""
    path = forms.record(tmp_path, before_restart() + resume_rows()[:1]
                        + [forms.row('system', 5.5, forms.NEW, subtype='synthetic-interruption')] + closing_own(8))
    launch(path, -1)
    current = launch(path, 7, resume=True)
    return path, dict(at=current.at, pid=current.pid)


def completion(tmp_path):
    """The seat's own watch completion absorbed into its turn, and that turn's end before its proof."""
    rows = forms.started_watch()[:-1] + forms.immediate()[:1] + [forms.row('system', 6, forms.NEW,
                                                                            subtype='turn_duration', uuid='end-c')]
    path = forms.record(tmp_path, rows)
    launch(path, -1)
    current = launch(path, 20, resume=True)
    return path, dict(at=current.at, pid=current.pid)


def closing_own(second):
    """A typed turn of the new launch, ended (the own-watch forms' session and time)."""
    first = forms.typed(second, 'prompt-close', 'Synthetic closing turn.')
    first['uuid'] = 'close-input'
    reply = forms.row('assistant', second + 0.5, forms.NEW, uuid='close-reply', parentUuid='close-input',
                      message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                   content=[dict(type='text', text='Synthetic reply.')]))
    return [first, reply, forms.row('system', second + 1, forms.NEW, subtype='turn_duration', uuid='close-end')]


def closing_queue(second):
    """The same closing turn in the queue forms' own session and time."""
    first = base_forms.row('user', second, uuid='close-input', promptId='prompt-close', turnPromptId='prompt-close',
                           origin=dict(kind='human'), promptSource='typed', turnOrigin='human',
                           message=dict(role='user', content='Synthetic closing turn.'))
    reply = base_forms.row('assistant', second + 0.5, uuid='close-reply', parentUuid='close-input',
                           message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                        content=[dict(type='text', text='Synthetic reply.')]))
    return [first, reply, base_forms.native_end(second + 1, 'close-end', 'close-reply')]


def queue_form(tmp_path, form):
    """One measured task-queue hold, every row of it in the launch before this one, then a closed turn of this one;
    qd's teardown record of that launch, as launch_teardown writes it."""
    path = callback_forms.seat_record(tmp_path, cause_forms.held_rows(form) + closing_queue(90))
    callback_forms.launch(path, -1, 100)
    trusted = trusted_files.folder(path.parents[5], 'quill')
    assert launch_teardown.record(trusted, SimpleNamespace(at=callback_forms.stamp(-1), pid=52344, start='4242'))
    return path, dict(at=callback_forms.stamp(100), pid=52345, teardown=None)


FAMILIES = {'stopped': two_stops, 'relaunch': relaunch, 'completion': completion,
            **{form: (lambda tmp_path, form=form: queue_form(tmp_path, form)) for form in QUEUE_FORMS}}


def texts(path):
    """Every string a row of the record carries in its message: none may reach a notice."""
    found = set()
    for line in path.read_text().splitlines():
        message = json.loads(line).get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            found.add(content)
        for block in content if isinstance(content, list) else ():
            for value in block.values() if isinstance(block, dict) else ():
                if isinstance(value, str) and len(value) > 12:
                    found.add(value)
    return found


def prefix(monkeypatch, *rows):
    answers = iter(rows)
    monkeypatch.setattr(service.Service, '_proved_prefix_rows', staticmethod(lambda *args: next(answers, rows[-1])))


def seated(walled, path, launch_fields, **options):
    fields = {key: value for key, value in launch_fields.items() if key in ('at', 'pid', 'teardown')}
    return walled(path, human=options.pop('human', True), **fields, **options)


# -- the reader ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_the_reader_places_every_item_of_each_measured_family(tmp_path, family):
    path, _ = FAMILIES[family](tmp_path)
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert proof is not None, claude.ClaudeHarness().background_notice_blocker(path)
    assert proof.items and all(item.lines and all(type(line) is int and line > 0 for line in item.lines)
                               for item in proof.items if not item.open)
    assert not any(item.proved for item in proof.items if item.kind in ('stopped', 'relaunch', 'completion'))
    assert all(isinstance(task, claude.BackgroundTask) and task.phase in ('pending', 'unknown') for task in proof.tasks)


@pytest.mark.parametrize('form', ['queued-typing', 'missing-text', 'unbound-remote'])
def test_the_reader_names_what_holds_beside_a_possible_input(tmp_path, form):
    path, _ = two_stops(tmp_path)
    append(path, {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
                  'missing-text': lambda: forms.queue('enqueue', 7),
                  'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT)}[form]())
    harness = claude.ClaudeHarness()
    assert harness.background_notice_turn(path) is None
    assert harness.background_notice_blocker(path) in claude.BACKGROUND_BLOCKERS


# -- the wall decision: each family wholly before the prefix moves; current without its own link holds -------------

@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_each_family_wholly_before_the_proved_prefix_moves_naming_only_kinds_and_counts(walled, tmp_path,
                                                                                      monkeypatch, family):
    path, launch_fields = FAMILIES[family](tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    posts = []
    move.svc.store = SimpleNamespace(new=lambda *args: posts.append(args))
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance.startswith(f'{service.BACKGROUND_NOTICES}: '), hold
    assert all(part.startswith('prior ') for part in allowance.removeprefix(f'{service.BACKGROUND_NOTICES}: ')
               .split(', ')), 'everything lies before the proved prefix'
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak'], 'proved again at its last boundary'
    notice = posts[-1][3]
    assert notice.startswith(NOTICE + allowance.removeprefix(f'{service.BACKGROUND_NOTICES}: '))
    assert not any(value in notice for value in texts(path)), 'no text of the record reaches the notice'


@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_each_family_current_without_its_own_native_link_holds_by_name(walled, tmp_path, monkeypatch, family):
    path, launch_fields = FAMILIES[family](tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, 0)  # no proved prefix: every item is current
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and HELD in hold.reason, hold
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('form', ['queued-typing', 'missing-text', 'unbound-remote', 'typing-after-the-last-end',
                                  'box-not-empty', 'crew'])
def test_every_possible_input_holds_even_wholly_before_the_prefix(walled, tmp_path, monkeypatch, form):
    path, launch_fields = two_stops(tmp_path)
    later = {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
             'missing-text': lambda: forms.queue('enqueue', 7),
             'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT),
             'typing-after-the-last-end': lambda: forms.typed(7, 'prompt-late', 'Synthetic late typing.')}.get(form)
    if later is not None:
        append(path, later())
    move = seated(walled, path, launch_fields, human=form != 'crew',
                  shown=text(NOTHING, box=TYPED_BOX) if form == 'box-not-empty' else text(NOTHING))
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    assert (HELD in hold.reason) is (form != 'crew'), 'a person\'s seat names what holds; a crew seat as before'
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_a_current_task_needs_the_final_boundary_process_proof(walled, tmp_path, monkeypatch):
    path, launch_fields = completion(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, 1)  # the prefix ends before the watch's call: its registration is current
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: False)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and HELD in hold.reason


# -- the last boundary -------------------------------------------------------------------------------------------

def test_the_last_boundary_reads_the_partition_again(walled, tmp_path, monkeypatch):
    path, launch_fields = two_stops(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL, 0)  # the prefix proof fails between the decision and the boundary
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_last_boundary_reads_the_box_again(walled, tmp_path, monkeypatch):
    path, launch_fields = two_stops(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    move.made.shown = text(NOTHING, box=TYPED_BOX)  # typing arrives between the decision and the boundary
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_closed_history_shape_keeps_its_own_allowance(walled, tmp_path, monkeypatch):
    path, current = stopped_history(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, ALL)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.CLOSED_HISTORY)
