"""A person's move at a wall past background notices (Service._background_notices_proved, process_tree).

The service's rule, by parts, with stand-ins for the reader's proof, the seat and the process table (the production
reader and wall decision are exercised in tests/contract/test_claude_wall_background_move.py):
- an item every row of which lies in the launch's proved physical prefix is prior history and moves; a missing,
  failed or changing prefix proof, or an item that cannot be placed, is current, and a current item moves only on
  its own native link; an item still open always holds; each hold is named;
- a prior background task needs the joined launches to show it of the launch just before this one and qd's teardown
  record of that launch; a current one needs its registration inside this launch's proved part, holds as live work
  where the record shows it pending, needs a pending watch to be this launch's registered one, and needs the
  final-boundary process proof;
- the turn is closed, or open only in the reader's own checked limit refusal on this launch; queued typing, any input
  of the record after the last proved turn end, an unreadable input reading and a box that is not empty each hold;
- the record and launch evidence read the same around the whole proof;
- the move's notice names fixed kinds and counts, nothing else.
Nothing here reads a real record or a real process.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import idle, inbox_watch, launch_teardown, process_tree, quota, service
from quarterdeck.harness import claude
from quarterdeck.harness.types import State, Tokens, Turn
from quarterdeck.service import BACKGROUND_NOTICES, Service

AT = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
UNRESOLVED = 'task notification queue unresolved'
Item = claude.BackgroundItem
PREVIOUS = AT + timedelta(seconds=-600)
SECRET = 'synthetic private words that must never reach a notice'


def task(call_line=12, ack_line=13, *, watch=False, phase='unknown', of_previous=False, held_only=True):
    return claude.BackgroundTask(call_line, ack_line, watch, phase, AT + timedelta(seconds=-30), of_previous,
                                 held_only=held_only)


def turn(started=-20, ended=-10):
    return Turn(index=0, started=AT + timedelta(seconds=started), ended=AT + timedelta(seconds=ended), input=SECRET,
                reply=SECRET, model=None, tokens=Tokens())


def reading(**changes):
    values = dict(turn_open=False, queue_error=UNRESOLVED, queued=(), pending_tools=None, active_tools=(),
                  last_input=SECRET, last_input_at=AT + timedelta(seconds=-15), completed_turns=(turn(),))
    values.update(changes)
    return State(**values)


def screen(box=''):
    return SimpleNamespace(box=box, working=False, queued=0, unknown=None, interruption=None, starting=False,
                           fresh=None)


def judged(monkeypatch, items=(), tasks=(), *, previous=PREVIOUS, refused=None, wall_refused=None,
           reason=UNRESOLVED, old=10, state=None, dimension='queue-unknown', human=True, walled=True, box='',
           sole=True, teardown=True, inputs=(AT + timedelta(seconds=-15),), registered_watch=True,
           evidence=('stable', 'stable'), blocker=None, proof=True):
    made = claude.BackgroundNotices(tuple(items), tuple(tasks), previous, reason) if proof else None
    launched = SimpleNamespace(at=(AT + timedelta(seconds=-60)).isoformat(), pool='synthetic', pid=101, start='77',
                               pane='%1')

    def person_inputs(record, excluded):
        if isinstance(inputs, Exception):
            raise inputs
        return list(inputs)

    harness = SimpleNamespace(background_notice_turn=lambda record: made,
                              background_notice_blocker=lambda record: blocker,
                              limit_refused_turn=lambda record: refused,
                              wall_limit_refused_turn=lambda record: wall_refused, person_inputs=person_inputs)
    seat = SimpleNamespace(name='quill', session=SimpleNamespace(human=human), launched=lambda: launched,
                           record=lambda: Path('/synthetic/record.jsonl'), pool=SimpleNamespace(name='synthetic'),
                           trusted=Path('/synthetic/trusted'), harness=harness)
    svc = Service.__new__(Service)
    svc.ledger = object()
    taken = state if state is not None else reading(queue_error=reason)
    if reason is None and state is None:
        taken = reading(queue_error=None)
    stamps = iter(evidence)
    monkeypatch.setattr(quota, 'current_walled', lambda *args: walled)
    monkeypatch.setattr(Service, '_proved_prefix_rows', staticmethod(lambda *args: old))
    monkeypatch.setattr(Service, '_wall_evidence', staticmethod(lambda *args: next(stamps, 'moved')))
    monkeypatch.setattr(idle, 'move_reading', lambda target: (taken, idle.Hold(dimension, 'synthetic hold')))
    monkeypatch.setattr(service, 'Door', lambda target: SimpleNamespace(screen=lambda: screen(box)))
    monkeypatch.setattr(process_tree, 'sole_watch', lambda target, launch: sole)
    monkeypatch.setattr(launch_teardown, 'proved', lambda trusted, at: teardown and at == previous)
    monkeypatch.setattr(inbox_watch, 'current', lambda target, called_at, watch_calls=None: registered_watch)
    return Service._background_notices_proved(svc, seat)


def passes(monkeypatch, *args, **kwargs):
    risk, reason = judged(monkeypatch, *args, **kwargs)
    assert reason is None, reason
    return risk


def held(monkeypatch, *args, **kwargs):
    risk, reason = judged(monkeypatch, *args, **kwargs)
    assert risk is None and reason, 'a hold always names itself'
    assert SECRET not in reason
    return reason


# -- the partition by the proved physical prefix ----------------------------------------------------------------

def test_items_wholly_in_the_proved_prefix_are_prior_and_move(monkeypatch):
    risk = passes(monkeypatch, [Item('stopped', (3,)), Item('held', (4, 5, 6)), Item('relaunch', (7, 8))], old=10)
    assert risk == 'prior held 1, prior relaunch 1, prior stopped 1'


@pytest.mark.parametrize('old', [0, 4], ids=['no-proved-prefix', 'prefix-ends-inside-the-item'])
def test_an_item_not_wholly_in_a_proved_prefix_is_current_and_holds(monkeypatch, old):
    assert held(monkeypatch, [Item('held', (4, 5, 6))], old=old) == 'a current held item without its own native link'


def test_an_item_that_cannot_be_placed_is_current(monkeypatch):
    assert held(monkeypatch, [Item('stopped', None)], old=10)
    assert held(monkeypatch, [Item('stopped', ())], old=10)


def test_a_current_item_moves_only_on_its_own_native_link(monkeypatch):
    assert passes(monkeypatch, [Item('held', (12, 13), proved=True)], old=10) == 'held 1'
    assert held(monkeypatch, [Item('held', (12, 13), proved=False)], old=10)
    assert passes(monkeypatch, [Item('stopped', (3,)), Item('held', (12,), proved=True)], old=10) == \
        'held 1, prior stopped 1'


def test_an_open_item_holds_wherever_it_lies(monkeypatch):
    assert held(monkeypatch, [Item('pending', (3,), open=True)], old=10) == 'a pending item still open'
    assert held(monkeypatch, [Item('completion', None, proved=True, open=True)], old=10)


def test_no_item_and_no_queue_doubt_is_no_part_of_this_allowance(monkeypatch):
    assert judged(monkeypatch, proof=False) == (None, None)
    assert judged(monkeypatch, proof=False, blocker='queued input') == (None, 'queued input')
    assert held(monkeypatch, [], old=10) == 'the reading changed'


# -- background tasks: the launch, the place, the phase and the process proof -----------------------------------

def test_a_current_registered_task_of_unknown_phase_needs_the_final_boundary_process_proof(monkeypatch):
    items = [Item('stopped', (3,))]
    assert passes(monkeypatch, items, [task(12, 13)], sole=True) == 'background task 1, prior stopped 1'
    assert held(monkeypatch, items, [task(12, 13)], sole=False) == 'live processes under the program'


@pytest.mark.parametrize(('lines', 'old'), [((None, 13), 10), ((12, None), 10), ((9, 13), 10), ((12, 13), 0)],
                         ids=['call-unplaced', 'acknowledgement-unplaced', 'across-the-prefix', 'no-proved-prefix'])
def test_a_task_without_a_proved_place_holds(monkeypatch, lines, old):
    assert held(monkeypatch, [Item('held', (12,), proved=True)], [task(*lines)], old=old) == \
        'a background task without a proved place'


def test_live_work_by_the_record_holds_and_only_the_registered_watch_is_infrastructure(monkeypatch):
    items = [Item('stopped', (3,))]
    assert held(monkeypatch, items, [task(phase='pending')]) == 'live background work'
    assert passes(monkeypatch, items, [task(phase='pending', watch=True)]) == 'background task 1, prior stopped 1'
    assert held(monkeypatch, items, [task(phase='pending', watch=True)], registered_watch=False) == \
        "a watch that is not this launch's registered one"


def test_an_earlier_task_needs_its_own_launchs_teardown(monkeypatch):
    items = [Item('stopped', (3,))]
    assert passes(monkeypatch, items, [task(2, 3, of_previous=True)]) == 'prior background task 1, prior stopped 1'
    for change in (dict(of_previous=False), dict(teardown=False), dict(previous=None)):
        made = task(2, 3, of_previous=change.get('of_previous', True))
        options = {key: value for key, value in change.items() if key != 'of_previous'}
        assert held(monkeypatch, items, [made], **options) == \
            "an earlier background task without its own launch's teardown"


def test_a_current_task_invalidated_by_other_evidence_holds_and_a_prior_one_keeps_its_own_proof(monkeypatch):
    items = [Item('stopped', (3,))]
    assert held(monkeypatch, items, [task(12, 13, held_only=False)]) == 'a task invalidated by other evidence'
    assert passes(monkeypatch, items, [task(2, 3, of_previous=True, held_only=False)]) == \
        'prior background task 1, prior stopped 1', 'the ended launch\'s teardown ends it, whatever else it held'


def test_no_task_needs_no_process_reading(monkeypatch):
    assert passes(monkeypatch, [Item('stopped', (3,))], sole=False) == 'prior stopped 1'


# -- the closed turn's tools: discharged notices and their own tasks alone ----------------------------------------

def test_a_discharged_notice_of_proved_link_settles_its_own_task_of_unknown_phase(monkeypatch):
    consumed = [Item('consumed', (12, 13, 14), proved=True)]
    assert passes(monkeypatch, consumed, [task(12, 13)], reason=None, dimension='tools-unknown') == \
        'background task 1, consumed 1'
    assert held(monkeypatch, consumed, [task(12, 13)], reason=None, dimension='tools-unknown', sole=False) == \
        'live processes under the program'


@pytest.mark.parametrize('change', ['queue-dimension', 'no-task', 'tools-known', 'queue-reason'])
def test_the_tools_reading_admits_only_its_own_shape(monkeypatch, change):
    consumed, tasks = [Item('consumed', (12, 13), proved=True)], [task(12, 13)]
    if change == 'queue-dimension':
        assert held(monkeypatch, consumed, tasks, reason=None) == 'the reading changed'
    elif change == 'no-task':
        assert held(monkeypatch, consumed, [], reason=None, dimension='tools-unknown') == 'the reading changed'
    elif change == 'tools-known':
        assert held(monkeypatch, consumed, tasks, reason=None, dimension='tools-unknown',
                    state=reading(queue_error=None, pending_tools=('Bash',))) == 'the reading changed'
    else:
        assert held(monkeypatch, consumed, tasks, reason=None, dimension='tools-unknown',
                    state=reading(queue_error=UNRESOLVED)) == 'the reading changed'


# -- the turn, a person's input, the box and the evidence --------------------------------------------------------

def test_an_open_turn_takes_the_wall_only_candidate_as_it_takes_the_ordinary_mark(monkeypatch):
    open_turn = reading(turn_open=True, completed_turns=(), last_input_at=AT + timedelta(seconds=-5))
    items, refused = [Item('stopped', (3,))], claude.LimitRefused(AT, 'limit:synthetic')
    assert passes(monkeypatch, items, state=open_turn, dimension='turn-open', wall_refused=refused,
                  inputs=(AT + timedelta(seconds=-5),)) == 'prior stopped 1'
    unread = reading(turn_open=True, completed_turns=(), last_input_at=None)
    assert held(monkeypatch, items, state=unread, dimension='turn-open', wall_refused=refused, inputs=()), \
        'the completion exception needs a last input at or before the refusal'

def test_an_open_turn_moves_only_in_the_readers_checked_limit_refusal_on_this_launch(monkeypatch):
    open_turn = reading(turn_open=True, completed_turns=(), last_input_at=AT + timedelta(seconds=-5))
    items, refused = [Item('stopped', (3,))], claude.LimitRefused(AT, 'limit:synthetic')
    assert held(monkeypatch, items, state=open_turn, dimension='turn-open') == \
        'an open turn without its proved limit refusal'
    assert passes(monkeypatch, items, state=open_turn, dimension='turn-open', refused=refused,
                  inputs=(AT + timedelta(seconds=-5),)) == 'prior stopped 1'
    early = claude.LimitRefused(AT + timedelta(seconds=-120), 'limit:synthetic')
    assert held(monkeypatch, items, state=open_turn, dimension='turn-open', refused=early)


@pytest.mark.parametrize('form', ['queued-typing', 'input-after-the-last-end', 'input-after-the-refusal',
                                  'unreadable-inputs', 'no-proved-end', 'unknown-turn', 'box-not-empty'])
def test_every_possible_input_of_a_person_holds_by_name(monkeypatch, form):
    items, refused = [Item('stopped', (3,))], claude.LimitRefused(AT, 'limit:synthetic')
    later = (AT + timedelta(seconds=-5),)
    if form == 'queued-typing':
        assert held(monkeypatch, items, state=reading(queued=('a typed line',)))
    elif form == 'input-after-the-last-end':
        assert held(monkeypatch, items, inputs=later) == 'input after the last proved turn end'
    elif form == 'input-after-the-refusal':
        open_turn = reading(turn_open=True, completed_turns=(), last_input_at=AT + timedelta(seconds=-5))
        assert held(monkeypatch, items, state=open_turn, dimension='turn-open', refused=refused,
                    inputs=(AT + timedelta(seconds=5),)) == 'input after the last proved turn end'
    elif form == 'unreadable-inputs':
        assert held(monkeypatch, items, inputs=ValueError('unreadable')) == "the record's inputs cannot be read"
    elif form == 'no-proved-end':
        assert held(monkeypatch, items, state=reading(completed_turns=()))
    elif form == 'unknown-turn':
        assert held(monkeypatch, items, state=reading(turn_open=None), dimension='turn-open') == 'an unknown turn'
    else:
        assert held(monkeypatch, items, box='❯\xa0synthetic typing') == 'a box not proved empty'


def test_the_record_and_launch_evidence_must_read_the_same_around_the_whole_proof(monkeypatch):
    items = [Item('stopped', (3,))]
    assert held(monkeypatch, items, evidence=('stable', 'moved')) == 'the record or launch changed during the proof'
    assert held(monkeypatch, items, evidence=(None, None)) == 'the record or launch evidence cannot be read'


@pytest.mark.parametrize('change', ['crew', 'not-walled', 'other-reason', 'other-dimension'])
def test_everything_else_holds_or_does_not_apply(monkeypatch, change):
    items = [Item('stopped', (3,))]
    if change == 'crew':
        assert judged(monkeypatch, items, human=False) == (None, None)
    elif change == 'not-walled':
        assert judged(monkeypatch, items, walled=False) == (None, None)
    elif change == 'other-reason':
        assert held(monkeypatch, items, state=reading(queue_error='unknown queue operation')) == 'the reading changed'
    else:
        assert held(monkeypatch, items, dimension='tools-unknown') == 'the reading changed'


def test_the_wall_reading_names_the_allowance_or_what_holds_it(monkeypatch):
    seat = SimpleNamespace(name='quill')
    svc = Service.__new__(Service)
    monkeypatch.setattr(Service, '_wall_idle_hold', lambda self, target: idle.Hold('queue-unknown', 'synthetic'))
    monkeypatch.setattr(Service, '_limit_refused_proved', lambda self, target: False)
    monkeypatch.setattr(Service, '_closed_history_proved', lambda self, target: False)
    monkeypatch.setattr(Service, '_background_notices_proved', lambda self, target: ('prior stopped 2', None))
    assert Service._wall_move_reading(svc, seat) == (None, f'{BACKGROUND_NOTICES}: prior stopped 2')
    monkeypatch.setattr(Service, '_background_notices_proved', lambda self, target: (None, 'live background work'))
    assert Service._wall_move_reading(svc, seat) == (
        idle.Hold('queue-unknown', 'synthetic; background notices held: live background work'), None)
    monkeypatch.setattr(Service, '_background_notices_proved', lambda self, target: (None, None))
    assert Service._wall_move_reading(svc, seat) == (idle.Hold('queue-unknown', 'synthetic'), None)
    monkeypatch.setattr(Service, '_closed_history_proved', lambda self, target: True)
    assert Service._wall_move_reading(svc, seat) == (None, service.CLOSED_HISTORY), 'the earlier allowances first'


@pytest.mark.parametrize('where', ['launch', 'reader', 'screen'])
def test_any_unexpected_failure_of_the_proof_holds_in_one_fixed_reason(monkeypatch, where):
    items = [Item('stopped', (3,))]
    if where == 'screen':
        monkeypatch.setattr(idle, 'at_rest', lambda shown: (_ for _ in ()).throw(LookupError('synthetic')))
        assert held(monkeypatch, items) == 'a box not proved empty', 'the screen keeps its own fixed reason'
        return
    seat = SimpleNamespace(name='quill', session=SimpleNamespace(human=True), pool=SimpleNamespace(name='synthetic'),
                           launched=lambda: SimpleNamespace(at=AT.isoformat(), pool='synthetic'),
                           record=lambda: Path('/synthetic/record.jsonl'),
                           harness=SimpleNamespace(background_notice_turn=lambda record: object()))
    if where == 'launch':
        seat.launched = lambda: (_ for _ in ()).throw(LookupError('synthetic'))  # raised inside the reading's try
    svc = Service.__new__(Service)
    svc.ledger = object()
    monkeypatch.setattr(quota, 'current_walled', lambda *args: True)
    monkeypatch.setattr(Service, '_wall_evidence', staticmethod(lambda *args: 'stable'))
    monkeypatch.setattr(Service, '_proved_prefix_rows', staticmethod(lambda *args: 10))
    monkeypatch.setattr(idle, 'move_reading', lambda target: (reading(), idle.Hold('queue-unknown', 'synthetic')))
    # 'reader': a proof of no measured shape fails after the reading's try, where it reads the proof's reason
    assert Service._background_notices_proved(svc, seat) == (None, 'the proof failed')


def test_the_evidence_refuses_another_launch_and_names_a_missing_companion(tmp_path):
    from quarterdeck import trusted_files
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    for name in (trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.LAUNCHES):
        (trusted / name).write_text('synthetic')
    record = tmp_path / 'record.jsonl'
    record.write_text('{}\n')
    launched = SimpleNamespace(pane='%1', pid=101, start='77', at=AT.isoformat(), harness='claude', pool='synthetic')
    seat = SimpleNamespace(trusted=trusted, launched=lambda: launched)
    stamps, companion = Service._wall_evidence(seat, launched, record)
    assert companion == 'no companion' and len(stamps) == 4
    other = SimpleNamespace(**{**vars(launched), 'pid': 102})
    assert Service._wall_evidence(SimpleNamespace(trusted=trusted, launched=lambda: other), launched, record) is None
    assert Service._wall_evidence(SimpleNamespace(trusted=trusted, launched=lambda: None), launched, record) is None


def test_tools_are_compared_by_identity_never_by_count():
    started, other = AT + timedelta(seconds=-30), AT + timedelta(seconds=-29)
    from quarterdeck.harness.types import ActiveTool
    made = claude.BackgroundTask(12, 13, False, 'unknown', started, False, started, None)
    assert claude._tools_are_tasks(reading(active_tools=(ActiveTool('Bash', started),)), (made,))
    assert not claude._tools_are_tasks(reading(active_tools=(ActiveTool('Bash', other),)), (made,))
    assert not claude._tools_are_tasks(reading(active_tools=(ActiveTool('Agent', started),)), (made,))
    assert not claude._tools_are_tasks(reading(active_tools=(ActiveTool('Bash', started),), pending_tools=()), (made,))


def test_the_notice_names_fixed_kinds_and_counts_alone(monkeypatch):
    posts = []
    svc = Service.__new__(Service)
    svc.store = SimpleNamespace(new=lambda *args: posts.append(args))
    svc.log = lambda *args, **kwargs: None
    seat = SimpleNamespace(name='quill', launched=lambda: SimpleNamespace(resume='synthetic-session'))
    svc._report_failover(seat, 'pool-oak', 'synthetic', 'synthetic proof', returning=False,
                         allowance=f'{BACKGROUND_NOTICES}: background task 1, prior stopped 2')
    (kind, sender, to, notice), = posts
    assert notice == ('moved to pool pool-oak from synthetic at its wall; background notices that may not reach the '
                      'new process, kept in the old conversation: background task 1, prior stopped 2')
    svc._report_failover(seat, 'pool-oak', 'synthetic', 'synthetic proof', returning=False, allowance='limit-refused')
    assert posts[-1][3] == 'moved to pool pool-oak from synthetic at its wall', 'every other move as before'


# -- the process table -------------------------------------------------------------------------------------------

def table(*entries):
    return {pid: (parent, start) for pid, parent, start in entries}


ROOT, SHELL, WATCH = 101, 202, 303


@pytest.mark.parametrize(('entries', 'watch', 'expected'), [
    ([(ROOT, 1, '77')], None, True),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81')], (WATCH, '81'), True),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'), (404, ROOT, '82')], (WATCH, '81'), False),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'), (404, SHELL, '82')], (WATCH, '81'), False),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'), (404, WATCH, '82')], (WATCH, '81'), False),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81')], (WATCH, '99'), False),
    ([(ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81')], None, False),
    ([(ROOT, 1, '77'), (WATCH, ROOT, '81')], (WATCH, '81'), False),
    ([(ROOT, 1, '77'), (404, ROOT, '82')], None, False),
], ids=['nothing-under-the-program', 'the-watch-and-its-shell', 'a-sibling-at-the-program-root',
        'a-second-child-of-the-shell', 'a-child-of-the-watch', 'another-start', 'no-registration',
        'the-watch-straight-under-the-program', 'other-work'])
def test_only_the_registered_watch_and_its_shell_may_live_under_the_program(entries, watch, expected):
    assert process_tree.allowed(table(*entries), ROOT, watch) is expected


def stat(pid, parent, start, state='S'):
    return f'{pid} (synthetic name) {state} {parent} ' + ' '.join(['0'] * 17) + f' {start} 0 0\n'


def proc(tmp_path, entries, *, broken=None):
    root = tmp_path / 'proc'
    root.mkdir(parents=True)
    for pid, parent, start, state in entries:
        (root / str(pid)).mkdir()
        (root / str(pid) / 'stat').write_text(stat(pid, parent, start, state))
    (root / 'self').mkdir()  # not a pid: passed over
    if broken == 'gone':
        (root / '999').mkdir()  # its stat has gone: the process ended between the listing and the read
    elif broken == 'unreadable':
        (root / '999').mkdir()
        (root / '999' / 'stat').mkdir()  # cannot be read as a file
    elif broken == 'garbled':
        (root / '999').mkdir()
        (root / '999' / 'stat').write_text('999 (cut short')
    return root


def test_the_table_reads_each_stat_alone_and_never_takes_unreadable_for_gone(tmp_path):
    entries = [(ROOT, 1, '77', 'S'), (SHELL, ROOT, '80', 'S'), (WATCH, SHELL, '81', 'S'), (505, ROOT, '90', 'Z')]
    assert process_tree.observe(proc(tmp_path / 'a', entries)) == table((ROOT, 1, '77'), (SHELL, ROOT, '80'),
                                                                     (WATCH, SHELL, '81'))
    assert process_tree.observe(proc(tmp_path / 'b', entries, broken='gone')) is not None
    assert process_tree.observe(proc(tmp_path / 'c', entries, broken='unreadable')) is None
    assert process_tree.observe(proc(tmp_path / 'd', entries, broken='garbled')) is None
    assert process_tree.observe(tmp_path / 'missing') is None


def seat_and_launch(live=True):
    launched = SimpleNamespace(pid=ROOT, start='77', at=AT.isoformat(), pane='%1', pool='synthetic')
    return SimpleNamespace(_launch_is_live=lambda launch: live, launched=lambda: launched), launched


def test_two_agreeing_observations_and_an_unchanged_registration_prove_nothing_else_runs():
    seat, launched = seat_and_launch()
    good = table((ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'), (9, 1, '5'))
    assert process_tree.sole_watch(seat, launched, observe=lambda: good, registered=lambda s, l: (WATCH, '81'))


@pytest.mark.parametrize('change', ['changed-between', 'unreadable', 'root-restarted', 'registration-moved',
                                    'not-live', 'no-start', 'other-work'])
def test_any_doubt_in_the_process_proof_holds(change):
    seat, launched = seat_and_launch(live=change != 'not-live')
    good = table((ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'))
    readings = iter({'changed-between': [good, table((ROOT, 1, '77'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'),
                                                     (404, ROOT, '82'))],
                     'unreadable': [good, None],
                     'root-restarted': [table((ROOT, 1, '78'), (SHELL, ROOT, '80'), (WATCH, SHELL, '81'))] * 2,
                     'other-work': [table((ROOT, 1, '77'), (404, ROOT, '82'))] * 2}.get(change, [good, good]))
    registrations = iter([(WATCH, '81'), (WATCH, '99')] if change == 'registration-moved' else [(WATCH, '81')] * 2)
    if change == 'no-start':
        launched.start = None
    assert process_tree.sole_watch(seat, launched, observe=lambda: next(readings),
                                   registered=lambda s, l: next(registrations)) is False
