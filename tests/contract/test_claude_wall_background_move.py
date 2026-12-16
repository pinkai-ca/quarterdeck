"""A person's seat at a spent subscription moves past the program's background notices, keeping its conversation, only
where each is proved: history wholly before the launch's proved physical prefix, or a current item with its own
per-slot proof (BACKGROUND_NOTICES). Every possible input of the person holds by name: queued typing, an enqueue with
no text, an unbound Remote Control input, typing after the last proved turn end, and a box that is not empty. With no
proved prefix everything is current, and the move holds as before. Its notice names fixed kinds and counts alone.

Read by the production reader from generated records of the measured 2.1.331 forms (the ended launch's stopped
notices, twice over, which the closed-history proof does not pass); the seat, its screen, the wall and the prefix proof
are stand-ins. No record of any seat, and no process, is read.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck import process_tree, service
from quarterdeck.harness import claude

from tests.contract import test_claude_own_watch as forms
from tests.contract.test_claude_spent_turn_move import TYPED_BOX, stopped_history, walled  # noqa: F401 (the fixture)
from tests.contract.test_claude_watch_resume_binding import append
from tests.unit.test_idle_second_witness import NOTHING, case, text  # noqa: F401 (the case fixture)

UNBOUND_EVENT = 'event_00000000-0000-4000-8000-0000000000f1'
NOTICE = ('moved to pool pool-oak from synthetic at its wall; background notices that may not reach the new process, '
          'kept in the old conversation: ')


def two_stops(tmp_path):
    """The ended launch's stopped notice of its shell, and a second one: closed history cannot pass them."""
    path, current = stopped_history(tmp_path)
    again = forms.resume_notice()
    again.update(uuid='synthetic-second', promptId='synthetic-second-prompt', timestamp=forms.stamp(6.5))
    append(path, again)
    return path, current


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


# -- the reader ----------------------------------------------------------------------------------------------------

def test_the_reader_places_each_stopped_notice_and_each_task_for_the_move_alone(tmp_path):
    path, _ = two_stops(tmp_path)
    state = claude.state(path)
    assert getattr(state, '_closed_history', None) is None, 'closed history does not pass two notices of one task'
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert proof is not None and proof.reason == state.queue_error
    assert proof.items and {item.kind for item in proof.items} == {'stopped'}
    assert all(item.lines and all(type(line) is int and line > 0 for line in item.lines) for item in proof.items)
    assert not any(item.open or item.proved for item in proof.items), 'a stopped transcript has no consumption proof'
    assert all(isinstance(task, claude.BackgroundTask) for task in proof.tasks)


@pytest.mark.parametrize('form', ['queued-typing', 'missing-text', 'unbound-remote'])
def test_the_reader_names_no_background_notices_beside_a_possible_input(tmp_path, form):
    path, _ = two_stops(tmp_path)
    append(path, {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
                  'missing-text': lambda: forms.queue('enqueue', 7),
                  'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT)}[form]())
    assert claude.ClaudeHarness().background_notice_turn(path) is None


# -- the service: the move, its partition and its last boundary --------------------------------------------------

def test_history_wholly_before_the_proved_prefix_moves_naming_only_kinds_and_counts(walled, tmp_path, monkeypatch):
    path, current = two_stops(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, 10_000)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    posts = []
    move.svc.store = SimpleNamespace(new=lambda *args: posts.append(args))
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance.startswith(f'{service.BACKGROUND_NOTICES}: ') and 'prior stopped' in allowance
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak'], 'proved again at its last boundary'
    notice = posts[-1][3]
    assert notice.startswith(NOTICE + allowance.removeprefix(f'{service.BACKGROUND_NOTICES}: '))
    assert not any(value in notice for value in texts(path)), 'no text of the record reaches the notice'


@pytest.mark.parametrize('form', ['no-proved-prefix', 'queued-typing', 'missing-text', 'unbound-remote',
                                  'typing-after-the-last-end', 'box-not-empty', 'crew'])
def test_every_possible_input_and_a_missing_prefix_hold(walled, tmp_path, monkeypatch, form):
    path, current = two_stops(tmp_path)
    later = {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
             'missing-text': lambda: forms.queue('enqueue', 7),
             'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT),
             'typing-after-the-last-end': lambda: forms.typed(7, 'prompt-late', 'Synthetic late typing.')}.get(form)
    if later is not None:
        append(path, later())
    move = walled(path, human=form != 'crew', at=current.at, pid=current.pid,
                  shown=text(NOTHING, box=TYPED_BOX) if form == 'box-not-empty' else text(NOTHING))
    prefix(monkeypatch, 0 if form == 'no-proved-prefix' else 10_000)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_the_last_boundary_reads_the_partition_again(walled, tmp_path, monkeypatch):
    path, current = two_stops(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, 10_000, 0)  # the prefix proof fails between the decision and the boundary
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_last_boundary_reads_the_box_again(walled, tmp_path, monkeypatch):
    path, current = two_stops(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, 10_000)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    move.made.shown = text(NOTHING, box=TYPED_BOX)  # typing arrives between the decision and the boundary
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_closed_history_shape_keeps_its_own_allowance(walled, tmp_path, monkeypatch):
    path, current = stopped_history(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, 10_000)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.CLOSED_HISTORY)
