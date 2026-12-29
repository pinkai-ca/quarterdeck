"""The refresh rule's one act, on stand-ins: a drydock copy, the fake harness, a private tmux server.

The record's turns are a stand-in State, so each case sets exactly the turn, queue and tool facts it needs. No real
seat, post, record or service is used.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import cli, handoff_refresh, post, relaunch_intent, seat as seatmod, service as svcmod, ship as shipmod
from quarterdeck import write_bound
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.harness.types import State, Turn
from quarterdeck.service import Service
from tests.compaction_shapes import claude_reminder_turn

from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
CREW = 'Protected work: none open\nHanded on: none'
OFFICE = '\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE)


@pytest.fixture
def ship(drydock, tmux, monkeypatch):
    text = (drydock / 'ship.toml').read_text()
    for name in ('worker-1', 'desk'):
        text = text.replace(f'[seats.{name}]\n', f'[seats.{name}]\nrefresh = true\n', 1)
    (drydock / 'ship.toml').write_text(text)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    monkeypatch.delenv('QD_SEAT', raising=False)
    return shipmod.load(drydock)


class Case:
    """One seat with its request, handoff and report, and a stand-in record whose last turn covers the report."""

    def __init__(self, ship, tmux, monkeypatch, name='worker-1', statement=None, why='compactions', written=None,
                 request_sender='operator', **state):
        self.ship, self.name, self.why = ship, name, why
        self.seat = seatmod.Seat(ship, ship.seat(name), tmux)
        self.seat.up()
        wait_for(lambda: self.seat.is_working() is False)
        self.service = Service(ship, tmux)
        self.store = self.service.store
        person = self.seat.session.human
        self.order = self.store.new('order', request_sender, name, handoff_refresh.request_text(person),
                                    subject=handoff_refresh.SUBJECT)
        self.handoff = self.store.new('order', name, name, 'synthetic handoff: next steps', re=self.order.id)
        statement = statement if statement is not None else (OFFICE if person else CREW)
        written = written(self) if written is not None else self.handoff.id  # the id as the seat wrote it
        self.report = self.store.new('report', name, post.SHIP, f'Handoff: {written}\n{statement}',
                                     re=self.order.id)
        turn = Turn(index=1, started=self.order.at, ended=self.report.at + timedelta(milliseconds=50),
                    input='synthetic', reply='', model=None, tokens=None, timed=True)
        self.state = State(turn_open=False, completed_turns=(turn,), pending_tools=(), last_input_at=self.order.at,
                           **state)
        monkeypatch.setattr(FakeHarness, 'state', lambda harness, record: self.state)
        monkeypatch.setattr(FakeHarness, 'read', lambda harness, record: (self.state, list(self.state.completed_turns)))
        from quarterdeck.harness import after_turn  # the fake program has no after-turn form: tested on its own
        monkeypatch.setattr(after_turn, 'later_work', lambda program, record, ended: None)
        stand_in = ship.runtime / f'stand-in-record-{name}.jsonl'
        stand_in.write_text('')
        monkeypatch.setattr(seatmod.Seat, 'record', lambda seat: stand_in)  # the joined record, read as self.state
        self.pid = self.seat.launched().pid

    def act(self, *, late=False, ahead=False):
        asked = post.now() - timedelta(seconds=handoff_refresh.WAIT_SECONDS + 30 if late else -30 if ahead else 0)
        self.service.request_metadata = {'created_at': asked.isoformat()}
        return handoff_refresh.act(self.service, {'seat': self.name, 'order': self.order.id, 'why': self.why})

    def now(self):
        return seatmod.Seat(self.ship, self.ship.seat(self.name), self.seat.tmux)

    def uses(self):
        return handoff_refresh.records(self.ship.runtime)


def refused(case, said, words):
    assert said.startswith('refused: ') and words in said, said
    assert case.now().launched().pid == case.pid and case.uses() == [], 'nothing ended, nothing used'


@pytest.mark.parametrize('name', ['worker-1', 'desk'])
def test_a_counting_handoff_starts_the_seat_fresh_once_with_that_handoff(ship, tmux, monkeypatch, name):
    case = Case(ship, tmux, monkeypatch, name)
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line(name, case.order.id)
    assert said.splitlines()[-1] == (f'{name}: started fresh on its handoff {case.handoff.id} without checking what '
                                     'waited in its program; any input in its window or queued in its program, and '
                                     'any draft in its box, was not kept')
    after = case.now()
    assert after.launched().pid != case.pid and 'refused' not in said
    [use] = case.uses()
    assert (use['phase'], use['handoff'], use['order']) == ('done', case.handoff.id, case.order.id)
    assert case.store.is_open(case.handoff), 'only the seat closes its own handoff, from its new conversation'
    assert [m.id for m in case.store.all() if m.sender == name and m.kind == 'report'] == [case.report.id]
    launch = json.loads((after.trusted / 'launch.json').read_text())
    carried = json.dumps(launch)
    assert case.handoff.id in carried and 'your handoff, in full' in carried
    desk = [m.body for m in case.store.all() if m.sender == post.SHIP and m.to == 'desk']
    if name == 'desk':  # its own start: no post to its old conversation; the opening and the status line carry it
        assert not any('starts fresh now' in body for body in desk)
        assert 'starts fresh now' in carried and 'not yet confirmed' in carried
    else:
        assert any('starts fresh now' in body and case.handoff.id in body and 'may be lost' in body for body in desk)
        assert any('started fresh (its fresh start began at ' in body and '; its handoff is not yet confirmed' in body for body in desk)
    assert all('synthetic handoff' not in body for body in desk), 'no handoff content in a notice'
    again = case.act()  # another submission on the same order, already started: its outcome is that start
    lines = again.split('\n')
    assert lines[0] == handoff_refresh.taken_line(name, case.order.id), again
    assert lines[-1].startswith(handoff_refresh.SUBMISSION_REFUSED) and 'already used' in lines[-1], again
    assert len(case.uses()) == 1, 'one use: the same request never starts it again'
    monkeypatch.setattr(cli.service, 'alive', lambda runtime: True)
    monkeypatch.setattr(cli.service, 'request', lambda *args, **kwargs: again)
    args = cli.argparse.Namespace(ship=str(ship.folder), seat=name, order=case.order.id, why='compactions',
                                  request_text=False)
    assert cli.cmd_refresh(args) == again and args.exit_code == 0, 'the order started; this submission did nothing'


@pytest.mark.parametrize('lifted', ['queue unknown', 'queued input', 'tools unknown', 'own watch running', 'box text'])
def test_each_lifted_check_does_not_hold_it(ship, tmux, monkeypatch, lifted):
    state = {'queue unknown': dict(queue_error='unresolved'), 'queued input': dict(queued=('typed by him',)),
             'tools unknown': {}, 'own watch running': {}, 'box text': {}}[lifted]
    case = Case(ship, tmux, monkeypatch, 'desk', **state)
    if lifted == 'tools unknown':
        case.state = replace(case.state, pending_tools=None)
    if lifted == 'own watch running':
        case.state = replace(case.state, pending_tools=('Bash',))
    if lifted == 'box text':
        from quarterdeck import door
        real = door.Door.screen
        monkeypatch.setattr(door.Door, 'screen', lambda self: replace(real(self), box='a draft of his'))
    assert 'refused' not in case.act() and case.now().launched().pid != case.pid


def test_the_setting_absent_refuses(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, 'captain')
    refused(case, case.act(), 'its declaration does not set refresh = true')


@pytest.mark.parametrize('kept', ['turn open', 'turn after the report', 'turn untimed', 'no record turns',
                                  'screen working', 'delivery unconfirmed', 'write bound', 'relaunch pending',
                                  'request it filed', 'late', 'ahead', 'wrong subject', 'request closed',
                                  'input after the handoff', 'newer self-order', 'typed', 'uncertain',
                                  'handoff before request', 'two reports', 'handoff closed'])
def test_each_kept_check_refuses_and_ends_nothing(ship, tmux, monkeypatch, kept):
    case = Case(ship, tmux, monkeypatch)
    words = {'turn open': 'turn is open', 'turn after the report': 'stale', 'turn untimed': 'stale', 'input after the handoff': 'stale',
             'no record turns': 'turn is open', 'screen working': 'screen', 'delivery unconfirmed': 'delivery',
             'write bound': 'write bound', 'relaunch pending': 'relaunch of it is pending',
             'request it filed': 'request it filed', 'late': 'within 180 s', 'ahead': 'within 180 s',
             'newer self-order': 'newest open order', 'typed': 'delivery', 'uncertain': 'delivery',
             'wrong subject': 'subject',
             'request closed': 'reports', 'handoff before request': 'not its open handoff', 'two reports': 'reports',
             'handoff closed': 'not its open handoff'}[kept]
    last = case.state.completed_turns[-1]
    if kept == 'turn open':
        case.state = replace(case.state, turn_open=True)
    elif kept == 'turn after the report':
        later = replace(last, index=2, started=case.report.at + timedelta(seconds=5),
                        ended=case.report.at + timedelta(seconds=9))
        case.state = replace(case.state, completed_turns=(last, later))
    elif kept == 'input after the handoff':
        case.state = replace(case.state, last_input_at=case.handoff.at + timedelta(milliseconds=1))
    elif kept == 'turn untimed':
        case.state = replace(case.state, completed_turns=(replace(last, timed=False),))
    elif kept == 'no record turns':
        case.state = replace(case.state, completed_turns=())
    elif kept == 'screen working':
        from quarterdeck import door
        real = door.Door.screen
        monkeypatch.setattr(door.Door, 'screen', lambda self: replace(real(self), working=True))
    elif kept == 'newer self-order':
        case.store.new('order', 'worker-1', 'worker-1', 'a newer order to itself')
    elif kept in ('typed', 'uncertain'):
        message = case.store.new('order', 'operator', 'worker-1', 'synthetic order')
        case.service.attempts.close(case.service.attempts.open(message, 'worker-1', None, None, None), kept)
    elif kept == 'delivery unconfirmed':
        message = case.store.new('order', 'operator', 'worker-1', 'synthetic order')
        case.service.attempts.open(message, 'worker-1', None, None, None)
    elif kept == 'write bound':
        write_bound.record(ship.runtime, dict(version=1, seat='worker-1', at=post.now().isoformat(), group='seat',
                                              held=2, bound=1, why='synthetic', by='a stand-in'))
        case.pid = case.now().launched().pid
    elif kept == 'relaunch pending':
        monkeypatch.setattr(relaunch_intent, 'pending', lambda seat: True)
    elif kept == 'request it filed':
        from quarterdeck import request_queue
        request_queue.enqueue(ship.runtime, 'stop', {'seat': 'captain', 'caller': 'worker-1'}, name='120000-stop-1')
    elif kept == 'wrong subject':
        case.order = case.store.new('order', 'operator', 'worker-1', 'x', subject='something else')
    elif kept == 'request closed':
        case.store.new('report', 'worker-1', 'operator', 'closing it', re=case.order.id)
    elif kept == 'handoff before request':
        early = case.store.new('order', 'worker-1', 'worker-1', 'an old handoff')
        case.order = case.store.new('order', 'operator', 'worker-1', 'x', subject=handoff_refresh.SUBJECT)
        case.store.new('report', 'worker-1', post.SHIP, f'Handoff: {early.id}\n{CREW}', re=case.order.id)
    elif kept == 'two reports':
        case.store.new('report', 'worker-1', post.SHIP, f'Handoff: {case.handoff.id}\n{CREW}', re=case.order.id)
    elif kept == 'handoff closed':
        case.store.new('report', 'worker-1', post.SHIP, 'closing my handoff', re=case.handoff.id)
    refused(case, case.act(late=kept == 'late', ahead=kept == 'ahead'), words)


@pytest.mark.parametrize('statement, words', [
    ('', 'Protected work'), ('Protected work: maybe\nHanded on: none', 'Protected work'),
    ('Protected work: none open', 'Handed on'), ('Protected work: none open\nHanded on: somebody', 'fixed form'),
    ('Protected work: none open\nHanded on: ord-no-such-order to captain', 'does not exist'),
])
def test_a_crew_statement_that_does_not_count_refuses(ship, tmux, monkeypatch, statement, words):
    case = Case(ship, tmux, monkeypatch, statement=statement)
    refused(case, case.act(), words)


def test_handed_on_counts_only_when_acknowledged_by_a_seat_that_is_up(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    work = case.store.new('order', 'worker-1', 'captain', 'synthetic work handed on')
    case.report = case.store.new('report', 'worker-1', post.SHIP, f'Handoff: {case.handoff.id}\n'
                                 f'Protected work: none open\nHanded on: {work.id} to captain', re=case.order.id)
    refused(case, case.act(), 'reports')  # a second report on one request never counts


def test_an_office_statement_has_four_fixed_lines(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, 'desk', statement='Public release: none open')
    refused(case, case.act(), 'four office lines')


def test_a_notice_that_cannot_be_posted_ends_nothing(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real = case.store.new

    def failing(kind, sender, to, body, **fields):
        if sender == post.SHIP and to == 'desk':
            raise OSError('synthetic: the post cannot be written')
        return real(kind, sender, to, body, **fields)
    monkeypatch.setattr(case.store, 'new', failing)
    said = case.act()
    assert said.startswith('refused: ') and 'nothing was ended' in said
    assert case.now().launched().pid == case.pid and case.uses()[0]['phase'] == 'refused'


def test_a_start_that_fails_after_the_stop_says_its_state_and_is_never_retried(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(
        cli.ShipError('synthetic launch refusal')))
    said = case.act()
    assert said.startswith('failed: worker-1: its fresh start on request ') and 'failed after it began' in said
    # This stand-in never pinned a record, so nothing proves that no new window opened: its state is not known.
    assert said.endswith('Its state cannot be read. Do not start it until its state has been checked.')
    [use] = case.uses()
    assert use['phase'] == 'failed' and case.store.is_open(case.handoff) and 'qd up' not in said
    assert any('worker-1 fresh start on request' in line for line in handoff_refresh.status(ship, case_seat(ship, tmux)))
    case.service.request_metadata = {'created_at': post.now().isoformat()}
    assert 'already used' in handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id, 'why': 'compactions'})
    second = case.store.new('order', 'operator', 'worker-1', 'x', subject=handoff_refresh.SUBJECT)
    case.service.request_metadata = {'created_at': post.now().isoformat()}
    assert 'failed or is unsettled' in handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': second.id, 'why': 'plan-spent'})


def test_a_start_left_unsettled_by_a_crash_holds_every_later_act(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    from quarterdeck import compaction
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-older', handoff='ord-x',
                                             phase='starting', at=post.now().isoformat(),
                                             launch=compaction.key_for(case.seat.launched())))
    said = case.act()
    assert 'unsettled' in said and case.now().launched().pid == case.pid
    assert any('starting fresh on handoff ord-x' in line for line in handoff_refresh.status(ship, case_seat(ship, tmux)))


def test_the_cli_never_acts_directly_and_ends_nothing_with_the_service_down(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: False)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 2
    assert ('worker-1 was not started fresh. The service must decide, and it is not running. Nothing was ended.'
            in capsys.readouterr().err)
    assert case.now().launched().pid == case.pid and case.uses() == []


def test_the_cli_time_out_words_promise_nothing(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: 'pending: the service has not answered within 8s '
                                                           '(request 120000-refresh-9); it applies when it can')
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 3
    out = capsys.readouterr().out
    # Its records, read once more at the caller's boundary, show nothing yet: unknown, with the read-only lookup named.
    assert out.strip() == ('qd stopped waiting for the service to decide about worker-1 (request 120000-refresh-9), so '
                           'the result is unknown. The service may have started it fresh, may have refused it, or may '
                           f'still be at it. Its records now: no fresh start on request {case.order.id} is on record, '
                           'and no request for it is queued. Read its outcome with qd refresh worker-1 '
                           f'{case.order.id} --outcome --request 120000-refresh-9 before any other step; that reading '
                           'files and ends nothing.')


@pytest.mark.parametrize('name', ['worker-1', 'desk'])
def test_the_request_words_are_fixed_and_short(ship, tmux, capsys, name):
    assert cli.main(['refresh', name, '--request-text']) == 0
    subject, body = capsys.readouterr().out.split('\n', 1)
    assert subject == 'subject: Prepare your handoff for a fresh start'
    assert len(body.split()) <= 260
    assert 'nothing private' in body


def journal(case, *stages, quarantined=()):
    """The seat's refusal journal, one generated event per stage under its current launch, as refusal.step writes it."""
    from quarterdeck import refusal
    launch = refusal.launch_key(case.now())
    refusal.save(case.ship.runtime, case.name, [
        dict(launch=launch, record='stand-in', turn=f'2026-12-07T0{index}:00:00+00:00', code='cyber_policy',
             words='synthetic', quarantined=[dict(message=m.id, sender=m.sender, kind=m.kind) for m in quarantined],
             notices=[], stage=stage, reason=None, successor=None)
        for index, stage in enumerate(stages)])


@pytest.mark.parametrize('stages', [('held',), ('claimed',), ('launched',), ('noted', 'held'), ('held', 'noted')])
def test_a_refused_conversation_holds(ship, tmux, monkeypatch, stages):
    case = Case(ship, tmux, monkeypatch)
    journal(case, *stages)
    assert handoff_refresh.lifecycle_hold(case.now()) == 'its provider refused this conversation'
    refused(case, case.act(), 'provider refused this conversation')


@pytest.mark.parametrize('turns', [1, 2])
def test_a_refused_turn_alone_never_holds_the_handoff_fresh_start(ship, tmux, monkeypatch, turns):
    """One refused turn is noted: the seat is still up in its conversation, so its refresh proceeds, before the launch
    (lifecycle_hold, as the automatic refresh reads it) and at it (the act's own check)."""
    case = Case(ship, tmux, monkeypatch)
    journal(case, *('noted',) * turns)
    assert not handoff_refresh.lifecycle_hold(case.now())
    said = case.act()
    assert 'refused' not in said and case.now().launched().pid != case.pid, said
    [use] = case.uses()
    assert (use['phase'], use['handoff']) == ('done', case.handoff.id)


def test_a_handoff_a_refused_turn_took_is_withheld_and_never_carried(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    journal(case, 'noted', quarantined=[case.handoff])
    said = case.act()
    refused(case, said, f'{case.handoff.id} is not its newest open order to itself')  # the carriage's refused rule
    assert 'conversation' not in said


def test_a_second_caller_during_the_start_never_starts_it_again(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real, second = seatmod.Seat._up, []

    def during(self, *args, **kwargs):
        try:
            second.append(case.act())
        except cli.ShipError as error:
            second.append(f'raised: {error}')
        return real(self, *args, **kwargs)
    monkeypatch.setattr(seatmod.Seat, '_up', during)
    first = case.act()
    assert 'refused' not in first and len(second) == 1
    assert second[0].startswith(('refused: ', 'raised: ')), second
    assert [use['phase'] for use in case.uses()] == ['done']


def test_a_start_cut_short_with_no_intent_reads_as_not_known_after_two_minutes(ship):
    from quarterdeck import relaunch_intent
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-a', handoff='ord-b',
                                             phase='starting', at=(post.now() - timedelta(minutes=5)).isoformat()))
    [line] = handoff_refresh.status(ship, lambda name: seatmod.Seat(ship, ship.seat(name), None))
    assert line == relaunch_intent.CUT_SHORT.format(seat='worker-1')


def case_seat(ship, tmux):
    return lambda name: seatmod.Seat(ship, ship.seat(name), tmux)


@pytest.mark.parametrize('arrives', ['a turn', 'a delivery', 'a new hold'])
def test_anything_arriving_between_the_notice_and_the_stop_ends_nothing_and_the_desk_is_told(
        ship, tmux, monkeypatch, arrives):
    case = Case(ship, tmux, monkeypatch)
    real = case.store.new

    def notice_then_change(kind, sender, to, body, **fields):
        message = real(kind, sender, to, body, **fields)
        if to == 'desk' and 'starts fresh now' in body:
            if arrives == 'a turn':
                case.state = replace(case.state, turn_open=True)
            elif arrives == 'a delivery':
                late = real('order', 'operator', 'worker-1', 'synthetic late order')
                case.service.attempts.open(late, 'worker-1', None, None, None)
            else:
                monkeypatch.setattr(relaunch_intent, 'pending', lambda seat: True)
        return message
    monkeypatch.setattr(case.store, 'new', notice_then_change)
    said = case.act()
    assert said.startswith('refused: ') and case.now().launched().pid == case.pid
    assert case.uses()[0]['phase'] == 'refused'
    assert any(m.to == 'desk' and 'stayed on its current conversation' in m.body for m in case.store.all())


def test_a_recovery_that_knows_no_binding_carries_the_same_handoff(ship, tmux, monkeypatch):
    """The bound handoff must be the newest open order to itself, so a plain fresh start carries it too."""
    case = Case(ship, tmux, monkeypatch)
    assert handoff_refresh.check(case.service, case.seat, case.order.id, case.store)[1] is None
    case.seat.fresh()  # what relaunch_intent's own recovery would do: a fresh start with no binding
    launch = json.loads((case.now().trusted / 'launch.json').read_text())
    assert case.handoff.id in json.dumps(launch)


def test_a_spent_plan_moves_it_with_the_same_handoff(drydock, tmux, monkeypatch):
    text = (drydock / 'ship.toml').read_text().replace('[seats.worker-1]\n', '[seats.worker-1]\nrefresh = true\n', 1)
    text = text.replace('[pools.fake]\n', '[pools.fake2]\nprovider = "synthetic"\n\n[pools.fake]\n', 1)
    head, worker = text.split('[seats.worker-1]', 1)
    worker = worker.replace('pool = "fake"', 'pool = ["fake", "fake2"]', 1)
    (drydock / 'ship.toml').write_text(head + '[seats.worker-1]' + worker)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    ship = shipmod.load(drydock)
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_off_wall_destination', lambda self: ('fake2', 'synthetic: fake is spent'))
    said = case.act()
    after = case.now().launched()
    assert 'refused' not in said and after.pool == 'fake2' and case.handoff.id in json.dumps(
        json.loads((case.now().trusted / 'launch.json').read_text()))


@pytest.mark.parametrize('desks', [0, 2])
def test_exactly_one_desk_seat_or_nothing(drydock, tmux, monkeypatch, desks):
    text = (drydock / 'ship.toml').read_text().replace('[seats.worker-1]\n', '[seats.worker-1]\nrefresh = true\n', 1)
    text = text.replace('role = "desk"', 'role = "office"') if desks == 0 else text.replace(
        'role = "captain"', 'role = "desk"')
    (drydock / 'ship.toml').write_text(text)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    case = Case(shipmod.load(drydock), tmux, monkeypatch)
    refused(case, case.act(), f'the ship has {desks} desk seats')


def test_an_unreadable_use_record_refuses_every_refresh(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh.folder(ship.runtime).mkdir(parents=True, exist_ok=True)
    (handoff_refresh.folder(ship.runtime) / 'ord-broken.json').write_text('{not json')
    said = case.act()
    assert 'cannot be read' in said and case.now().launched().pid == case.pid
    assert any('cannot be read' in line for line in handoff_refresh.status(ship, case_seat(ship, tmux)))


def test_a_failed_use_stops_holding_once_a_later_launch_is_up(ship, tmux, monkeypatch):
    from quarterdeck import compaction
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-old', handoff='ord-old-h',
                                             phase='failed', at=post.now().isoformat(),
                                             launch={'pane': '%0', 'pid': 1, 'at': 'an earlier launch'},
                                             state='synthetic'))
    assert handoff_refresh.status(ship, case_seat(ship, tmux)) == []
    assert 'refused' not in case.act()


@pytest.mark.parametrize('answer, code', [
    ('START\nworker-1 down · worker-1 up in %9', 0), ('refused: worker-1: synthetic', 2),
    ('failed: worker-1: synthetic', 4), ("unknown request 'refresh'", 2), ('unknown: worker-1: synthetic', 3),
    ('accepted: worker-1 waits: synthetic', 3), ('pending-shaped service words', 3), ('', 3),
    ('START-OTHER-SEAT', 3), ("failed: RuntimeError('synthetic'); the request is kept", 4)])
def test_only_a_proved_start_exits_zero(ship, tmux, monkeypatch, capsys, answer, code):
    case = Case(ship, tmux, monkeypatch)
    answer = answer.replace('START-OTHER-SEAT', handoff_refresh.started_line('captain', case.order.id)).replace(
        'START', handoff_refresh.started_line('worker-1', case.order.id))
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: answer)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == code


@pytest.mark.parametrize('stage', ['first check', 'second check'])
@pytest.mark.parametrize('error', ['tmux', 'resting hold', 'os', 'unexpected'])
def test_an_error_from_a_check_ends_nothing(ship, tmux, monkeypatch, stage, error):
    from quarterdeck import resting_failover
    from quarterdeck.tmux import TmuxError
    case = Case(ship, tmux, monkeypatch)
    raised = {'tmux': TmuxError('synthetic'), 'resting hold': cli.ShipError('synthetic resting hold'),
              'os': OSError('synthetic'), 'unexpected': RuntimeError('synthetic')}[error]
    calls = []
    real = resting_failover.require_clear

    def failing(seat):
        calls.append(1)
        if stage == 'first check' or len(calls) > 1:
            raise raised
        return real(seat)
    monkeypatch.setattr(resting_failover, 'require_clear', failing)
    said = case.act()
    assert said.startswith('refused: ') and 'a check could not be made' in said and case.now().launched().pid == case.pid
    if stage == 'second check':
        assert case.uses()[0]['phase'] == 'refused'
        assert any(m.to == 'desk' and 'stayed on its current conversation' in m.body for m in case.store.all())
    else:
        assert case.uses() == []


@pytest.mark.parametrize('content', ['[1, 2]', '{}', '{"version": 1, "seat": "worker-1"}', '"text"',
                                     '{"version": 1, "seat": "worker-1", "order": "ord-x", "handoff": "ord-y", '
                                     '"phase": "done", "at": "not a time", "launch": null}'])
def test_a_use_record_of_the_wrong_shape_is_unreadable_and_status_never_fails(ship, tmux, monkeypatch, content):
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh.folder(ship.runtime).mkdir(parents=True, exist_ok=True)
    (handoff_refresh.folder(ship.runtime) / 'ord-shape.json').write_text(content)
    assert any('cannot be read' in line for line in handoff_refresh.status(ship, case_seat(ship, tmux)))
    said = case.act()
    assert said.startswith('refused: ') and 'cannot be read' in said and case.now().launched().pid == case.pid


@pytest.mark.parametrize('phase', ['done', 'refused', 'failed', 'starting'])
def test_a_use_for_a_removed_seat_never_blocks_another_seat(ship, tmux, monkeypatch, phase):
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='retired-seat', order='ord-r', handoff='ord-rh',
                                             phase=phase, at=post.now().isoformat(), launch=None, state='synthetic'))
    lines = handoff_refresh.status(ship, case_seat(ship, tmux))
    assert bool([line for line in lines if 'retired-seat' in line]) == (phase in ('failed', 'starting'))
    assert 'refused' not in case.act(), 'another seat is not held by it'


def test_a_seat_removed_and_added_again_is_held_until_its_records_settle_it(ship, tmux, monkeypatch):
    from quarterdeck import compaction
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-old', handoff='ord-oh',
                                             phase='failed', at=post.now().isoformat(), state='synthetic',
                                             launch=compaction.key_for(case.seat.launched())))
    said = case.act()
    assert said.startswith('refused: ') and 'failed or is unsettled' in said and case.now().launched().pid == case.pid


def test_status_shows_the_local_time_and_survives_a_seat_that_cannot_be_built(ship, tmux, monkeypatch):
    at = post.now() - timedelta(minutes=5)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-a', handoff='ord-b',
                                             phase='starting', at=at.isoformat(), launch={'pane': '%0'}))
    def broken(name):
        raise OSError('synthetic: no seat')
    [line] = handoff_refresh.status(ship, broken)
    from quarterdeck import relaunch_intent
    assert line == relaunch_intent.CUT_SHORT.format(seat='worker-1')


def test_after_a_start_nothing_turns_it_into_a_failure(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real = handoff_refresh._save

    def failing(runtime, data):
        if data['phase'] == 'done':
            raise OSError('synthetic: cannot save')
        return real(runtime, data)
    monkeypatch.setattr(handoff_refresh, '_save', failing)
    monkeypatch.setattr(seatmod.Seat, '_fresh', lambda self: (FakeHarness and real_fresh(self)) and '')
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    assert case.now().launched().pid != case.pid
    assert handoff_refresh.status(ship, case_seat(ship, tmux)) == [], 'the later launch settles the use'


real_fresh = seatmod.Seat._fresh


def test_a_failure_whose_result_cannot_be_saved_is_unknown(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(cli.ShipError('synthetic')))
    real = handoff_refresh._save

    def failing(runtime, data):
        if data['phase'] == 'failed':
            raise OSError('synthetic: cannot save')
        return real(runtime, data)
    monkeypatch.setattr(handoff_refresh, '_save', failing)
    said = case.act()
    assert said.startswith('unknown: worker-1: ') and 'its result is unknown' in said
    assert case.uses()[0]['phase'] == 'starting', 'kept unsettled'
    assert any("The outcome of worker-1's fresh start, begun at " in m.body and 'is unknown; check its state' in m.body
               for m in case.store.all() if m.to == 'desk')


def test_an_error_that_leaves_the_old_launch_running_ended_nothing(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_fresh', lambda self: (_ for _ in ()).throw(cli.ShipError('synthetic busy')))
    said = case.act()
    assert said.startswith('refused: ') and 'its start was refused before the stop' in said
    assert case.now().launched().pid == case.pid and case.uses()[0]['phase'] == 'refused'
    assert any(m.to == 'desk' and 'stayed on its current conversation' in m.body for m in case.store.all())


def test_a_newer_refused_self_order_does_not_count_as_newest(ship, tmux, monkeypatch):
    from quarterdeck import refusal
    case = Case(ship, tmux, monkeypatch)
    newer = case.store.new('order', 'worker-1', 'worker-1', 'a newer order its provider refused')
    real = refusal.excluded
    monkeypatch.setattr(refusal, 'excluded', lambda runtime, seat: real(runtime, seat) | {newer.id})
    assert case.seat.newest_handoff().id == case.handoff.id
    assert 'refused' not in case.act()


@pytest.mark.parametrize('result', ['withheld', 'queued'])
def test_a_withheld_or_queued_delivery_does_not_hold_and_is_carried(ship, tmux, monkeypatch, result):
    case = Case(ship, tmux, monkeypatch)
    message = case.store.new('report', 'captain', 'worker-1', 'synthetic report')
    case.service.attempts.close(case.service.attempts.open(message, 'worker-1', None, None, None), result)
    assert case.act().splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    assert post.Attempts(ship.runtime).latest('worker-1').get(message.id) == 'launch'


def through_the_service(case, monkeypatch, change=None):
    """The CLI's request fields, as the service takes them up, to the real Service.answer."""
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)

    def request(runtime, kind, **fields):
        data = {'kind': kind, **fields}
        if change:
            change(data)
        case.service.request_metadata = {'created_at': post.now().isoformat()}  # filed now, as the service reads it
        return case.service.answer(data)
    monkeypatch.setattr(svcmod, 'request', request)


def claims_no_fact(text):
    for words in ('two or more compactions', 'its plan is spent', 'its operator asked for it'):
        assert text.count(words) == text.count(f'reason given: {words}'), text


@pytest.mark.parametrize('why, words', [('compactions', 'reason given: two or more compactions'),
                                        ('plan-spent', 'reason given: its plan is spent'),
                                        ('asked', 'reason given: its operator asked for it')])
def test_each_reason_goes_from_the_cli_to_the_start_as_given(ship, tmux, monkeypatch, capsys, why, words):
    case = Case(ship, tmux, monkeypatch)
    through_the_service(case, monkeypatch)
    lines = []
    real = handoff_refresh._claimed

    def seen(service, seat, store, desk, name, order_id, reason):  # the starting status line, during the act
        if reason:
            lines.extend(handoff_refresh.status(ship, case_seat(ship, tmux)))
        return real(service, seat, store, desk, name, order_id, reason)
    monkeypatch.setattr(handoff_refresh, '_claimed', seen)
    real_fresh = seatmod.Seat._fresh

    def fresh(self, *a, **k):
        lines.extend(handoff_refresh.status(ship, case_seat(ship, tmux)))
        return real_fresh(self, *a, **k)
    monkeypatch.setattr(seatmod.Seat, '_fresh', fresh)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', why]) == 0
    assert case.uses()[0]['why'] == why
    notices = [m.body for m in post.Store(ship.runtime).all() if m.to == 'desk' and m.sender == post.SHIP]
    # The one 'before' line names the asker alone (the approved short form); the reason given stands in the after line.
    assert any(body.startswith('worker-1 starts fresh now, at ') and ', on request ' in body for body in notices), notices
    assert any(words in body and 'started fresh (its fresh start began at ' in body and '; its handoff' in body for body in notices), notices
    assert any(words in body and 'started fresh' in body for body in notices), notices
    assert any(words in line and 'starting fresh' in line for line in lines), lines
    for text in [*notices, *lines, capsys.readouterr().out]:
        claims_no_fact(text)


@pytest.mark.parametrize('argv', [[], ['--why', 'tired'], ['--why', '']])
def test_a_missing_or_unknown_reason_refuses_at_the_cli_before_anything_is_filed(ship, tmux, monkeypatch, argv):
    case = Case(ship, tmux, monkeypatch)
    filed = []
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: filed.append(k) or 'synthetic')
    try:
        code = cli.main(['refresh', 'worker-1', case.order.id, *argv])
    except SystemExit as error:  # argparse refuses an unknown choice
        code = error.code
    assert code == 2 and filed == [] and case.uses() == [] and case.now().launched().pid == case.pid


@pytest.mark.parametrize('change', ['dropped', 'unknown', 'empty', 'not a word'])
def test_a_reason_lost_or_changed_on_the_way_refuses_at_the_service(ship, tmux, monkeypatch, capsys, change):
    case = Case(ship, tmux, monkeypatch)
    edit = {'dropped': lambda d: d.pop('why'), 'unknown': lambda d: d.update(why='tired'),
            'empty': lambda d: d.update(why=''), 'not a word': lambda d: d.update(why=['compactions'])}[change]
    through_the_service(case, monkeypatch, edit)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 2
    assert 'no reason was given with it' in capsys.readouterr().out
    assert case.uses() == [] and case.now().launched().pid == case.pid


def test_an_old_caller_without_a_reason_is_refused_and_an_old_service_does_not_know_the_request(ship, tmux,
                                                                                                monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    said = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id})  # a C3-era request
    assert said.startswith('refused: ') and 'no reason was given with it' in said
    assert case.uses() == [] and case.now().launched().pid == case.pid
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: "unknown request 'refresh'")  # main's service today
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 2
    assert case.uses() == [] and case.now().launched().pid == case.pid


@pytest.mark.parametrize('form', ['missing', 'unknown'])
def test_a_use_without_a_known_reason_is_unreadable(ship, tmux, monkeypatch, form):
    case = Case(ship, tmux, monkeypatch)
    use = dict(version=1, seat='worker-1', order='ord-a', handoff='ord-b', phase='done', at=post.now().isoformat(),
               launch=None, why='compactions')
    if form == 'missing':
        use.pop('why')
    else:
        use['why'] = 'tired'
    handoff_refresh._save(ship.runtime, use)
    said = case.act()
    assert said.startswith('refused: ') and 'cannot be read' in said and case.now().launched().pid == case.pid


@pytest.mark.parametrize('why', ['compactions', 'plan-spent', 'asked'])
def test_a_refusal_a_failure_and_an_unsettled_start_each_say_the_reason_given(ship, tmux, monkeypatch, why):
    from quarterdeck.ship import ShipError
    words = handoff_refresh.REASONS[why]
    refused = Case(ship, tmux, monkeypatch, why=why)
    monkeypatch.setattr(handoff_refresh, 'check', lambda *a, own=None, **k: (None, 'synthetic hold') if own else
                        (refused.handoff, None))
    assert refused.act().startswith('refused: ')
    notices = [m.body for m in post.Store(ship.runtime).all() if 'stayed on its current conversation' in m.body]
    assert notices and all(words in body for body in notices)
    monkeypatch.undo()
    case = Case(ship, tmux, monkeypatch, name='desk', why=why)
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    assert case.act().startswith('failed: ')
    failed = [line for line in handoff_refresh.status(ship, case_seat(ship, tmux)) if 'failed' in line]
    assert failed and all(words in line for line in failed), failed
    claims_no_fact('\n'.join(notices + failed))


@pytest.mark.parametrize('written', ['short', 'full'])
def test_a_handoff_given_by_its_short_or_full_id_starts_the_seat_fresh_on_its_full_id(ship, tmux, monkeypatch, written):
    """qd post prints the short id first: it names the same handoff, compared and recorded by its full id."""
    form = (lambda case: post.short_of(case.handoff.id)) if written == 'short' else None
    case = Case(ship, tmux, monkeypatch, written=form)
    if written == 'short':
        assert post.short_of(case.handoff.id) in case.report.body and case.handoff.id not in case.report.body
    said = case.act()
    assert 'refused' not in said, said
    [use] = case.uses()
    assert (use['phase'], use['handoff']) == ('done', case.handoff.id)


def test_a_foreign_order_given_by_its_short_id_still_refuses(ship, tmux, monkeypatch):
    foreign = []

    def written(case):
        foreign.append(case.store.new('order', 'captain', 'worker-1', 'an order from another seat', re=case.order.id))
        return post.short_of(foreign[0].id)
    case = Case(ship, tmux, monkeypatch, written=written)
    refused(case, case.act(), 'not its open handoff')


def test_a_used_handoff_given_by_its_short_id_is_still_caught(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, written=lambda case: post.short_of(case.handoff.id))
    earlier = case.store.new('order', 'operator', 'captain', 'an earlier request', subject=handoff_refresh.SUBJECT)
    used = dict(version=1, seat='captain', order=earlier.id, handoff=case.handoff.id, phase='done')
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [used])
    said = case.act()
    assert said.startswith('refused: ') and f'handoff {case.handoff.id} was already used' in said, said
    assert case.now().launched().pid == case.pid


def test_a_refused_handoff_given_by_its_short_id_is_still_caught(ship, tmux, monkeypatch):
    from quarterdeck import refusal
    case = Case(ship, tmux, monkeypatch, written=lambda case: post.short_of(case.handoff.id))
    real = refusal.excluded
    monkeypatch.setattr(refusal, 'excluded', lambda runtime, seat: real(runtime, seat) | {case.handoff.id})
    said = case.act()
    assert said.startswith('refused: ') and case.handoff.id in said, said
    assert case.now().launched().pid == case.pid and case.uses() == []


@pytest.mark.parametrize('queue_error, reason', [(None, handoff_refresh.UNPROVED_END),
                                                 ('task notification queue unresolved',
                                                  'task notification queue unresolved')])
def test_an_unproved_last_turn_is_refused_as_not_proved_complete_never_as_stale(ship, tmux, monkeypatch,
                                                                                 queue_error, reason):
    """The reading closed a later turn it could not prove complete: still refused, but named for what it is."""
    case = Case(ship, tmux, monkeypatch)
    last = case.state.completed_turns[-1]
    unproved = replace(last, index=last.index + 1, started=case.report.at + timedelta(seconds=5),
                       ended=case.report.at + timedelta(seconds=9))
    case.state = replace(case.state, queue_error=queue_error)
    monkeypatch.setattr(FakeHarness, 'read', lambda harness, record: (case.state, [last, unproved]))
    said = case.act()
    refused(case, said, f'its last turn is not proved complete: {reason}')
    assert 'stale' not in said


def test_a_proved_later_turn_is_still_a_stale_handoff(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    last = case.state.completed_turns[-1]
    later = replace(last, index=last.index + 1, started=case.report.at + timedelta(seconds=5),
                    ended=case.report.at + timedelta(seconds=9))
    case.state = replace(case.state, completed_turns=(last, later))
    said = case.act()
    refused(case, said, 'its handoff is stale')
    assert 'not proved complete' not in said


@pytest.mark.parametrize('later', [None, 'queue', 'open-turn', 'completed-turn', 'program-turn'])
def test_linked_reminder_turn_counts_and_ordinary_later_work_still_refuses(ship, tmux, monkeypatch, later):
    from quarterdeck import door
    from quarterdeck.harness import claude
    from quarterdeck.harness.claude_background import LINKED_VERSION

    case = Case(ship, tmux, monkeypatch)
    session = 'synthetic-linked-reminder'
    record = ship.runtime / f'{session}.jsonl'
    rows = claude_reminder_turn(case.order.at, session, blocks=True)
    if later == 'program-turn':
        rows.append(dict(rows[2], uuid='later-reminder', parentUuid=rows[-1]['uuid'],
                         timestamp=(case.order.at + timedelta(seconds=6)).isoformat()))
    elif later is not None:
        at = case.order.at + timedelta(seconds=6)
        rows.append(dict(type='queue-operation', operation='enqueue', content='Synthetic later task',
                         timestamp=at.isoformat(), sessionId=session))
        if later != 'queue':
            root = dict(version=LINKED_VERSION, isSidechain=False, sessionId=session)
            rows.append(dict(root, type='user', uuid='later-user', parentUuid=rows[-2]['uuid'],
                             timestamp=(at + timedelta(seconds=1)).isoformat(),
                             message=dict(role='user', content='Synthetic later task')))
            if later == 'completed-turn':
                rows.append(dict(root, type='assistant', uuid='later-answer', parentUuid='later-user',
                                 timestamp=(at + timedelta(seconds=2)).isoformat(), message=dict(
                                     role='assistant', model='synthetic', stop_reason='end_turn',
                                     content=[dict(type='text', text='Synthetic later answer')])))
                rows.append(dict(root, type='system', uuid='later-end', parentUuid='later-answer',
                                 timestamp=(at + timedelta(seconds=3)).isoformat(),
                                 subtype='turn_duration', durationMs=1000))
    record.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    case.seat.harness = claude.ClaudeHarness()
    launched = replace(case.seat.launched(), version=LINKED_VERSION)
    monkeypatch.setattr(case.seat, 'launched', lambda: launched)
    monkeypatch.setattr(case.seat, 'record', lambda: record)
    screen = door.Door(case.now()).screen()  # the private fake program supplies the same idle screen as Case
    monkeypatch.setattr(door.Door, 'screen', lambda self: screen)
    handoff, reason = handoff_refresh.check(case.service, case.seat, case.order.id, case.store)
    if later is None:
        assert handoff == case.handoff and reason is None
    else:
        expected = {'queue': 'later record row', 'open-turn': 'turn is open', 'completed-turn': 'handoff is stale',
                    'program-turn': 'turn is open'}
        assert handoff is None and expected[later] in reason, reason
