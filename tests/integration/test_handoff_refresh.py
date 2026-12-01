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

    def __init__(self, ship, tmux, monkeypatch, name='worker-1', statement=None, **state):
        self.ship, self.name = ship, name
        self.seat = seatmod.Seat(ship, ship.seat(name), tmux)
        self.seat.up()
        wait_for(lambda: self.seat.is_working() is False)
        self.service = Service(ship, tmux)
        self.store = self.service.store
        person = self.seat.session.human
        self.order = self.store.new('order', 'operator', name, handoff_refresh.request_text(person),
                                    subject=handoff_refresh.SUBJECT)
        self.handoff = self.store.new('order', name, name, 'synthetic handoff: next steps', re=self.order.id)
        statement = statement if statement is not None else (OFFICE if person else CREW)
        self.report = self.store.new('report', name, post.SHIP, f'Handoff: {self.handoff.id}\n{statement}',
                                     re=self.order.id)
        turn = Turn(index=1, started=self.order.at, ended=self.report.at + timedelta(milliseconds=50),
                    input='synthetic', reply='', model=None, tokens=None, timed=True)
        self.state = State(turn_open=False, completed_turns=(turn,), pending_tools=(), **state)
        monkeypatch.setattr(FakeHarness, 'state', lambda harness, record: self.state)
        stand_in = ship.runtime / f'stand-in-record-{name}.jsonl'
        stand_in.write_text('')
        monkeypatch.setattr(seatmod.Seat, 'record', lambda seat: stand_in)  # the joined record, read as self.state
        self.pid = self.seat.launched().pid

    def act(self, *, late=False):
        asked = post.now() - timedelta(seconds=30 if late else 0)
        self.service.request_metadata = {'created_at': asked.isoformat()}
        return handoff_refresh.act(self.service, {'seat': self.name, 'order': self.order.id})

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
    newer = case.store.new('order', name, name, 'a newer self-order that is not the handoff')
    said = case.act()
    after = case.now()
    assert after.launched().pid != case.pid and 'refused' not in said
    [use] = case.uses()
    assert (use['phase'], use['handoff'], use['order']) == ('done', case.handoff.id, case.order.id)
    assert not case.store.is_open(case.order) and not case.store.is_open(case.handoff)
    assert case.store.is_open(newer), 'only the request and its handoff are closed'
    launch = json.loads((after.trusted / 'launch.json').read_text())
    carried = json.dumps(launch)
    assert case.handoff.id in carried and 'your handoff, in full' in carried
    desk = [m.body for m in case.store.all() if m.sender == post.SHIP and m.to == 'desk']
    assert any('starts fresh now' in body and case.handoff.id in body and 'may lose' in body for body in desk)
    assert any('started fresh on request' in body for body in desk)
    assert all('synthetic handoff' not in body for body in desk), 'no handoff content in a notice'
    assert 'refused' in case.act() and len(case.uses()) == 1, 'one use: the same request never starts it again'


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
                                  'request it filed', 'late', 'wrong subject', 'request closed',
                                  'handoff before request', 'two reports', 'handoff closed'])
def test_each_kept_check_refuses_and_ends_nothing(ship, tmux, monkeypatch, kept):
    case = Case(ship, tmux, monkeypatch)
    words = {'turn open': 'turn is open', 'turn after the report': 'stale', 'turn untimed': 'stale',
             'no record turns': 'turn is open', 'screen working': 'screen', 'delivery unconfirmed': 'delivery',
             'write bound': 'write bound', 'relaunch pending': 'relaunch of it is pending',
             'request it filed': 'request it filed', 'late': 'too late', 'wrong subject': 'subject',
             'request closed': 'reports', 'handoff before request': 'not its open handoff', 'two reports': 'reports',
             'handoff closed': 'not its open handoff'}[kept]
    last = case.state.completed_turns[-1]
    if kept == 'turn open':
        case.state = replace(case.state, turn_open=True)
    elif kept == 'turn after the report':
        later = replace(last, index=2, started=case.report.at + timedelta(seconds=5),
                        ended=case.report.at + timedelta(seconds=9))
        case.state = replace(case.state, completed_turns=(last, later))
    elif kept == 'turn untimed':
        case.state = replace(case.state, completed_turns=(replace(last, timed=False),))
    elif kept == 'no record turns':
        case.state = replace(case.state, completed_turns=())
    elif kept == 'screen working':
        from quarterdeck import door
        real = door.Door.screen
        monkeypatch.setattr(door.Door, 'screen', lambda self: replace(real(self), working=True))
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
    refused(case, case.act(late=kept == 'late'), words)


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
    assert 'fresh start failed after it was begun' in said and 'It is down and its handoff stays open. qd up worker-1 --fresh' in said
    [use] = case.uses()
    assert use['phase'] == 'failed' and case.store.is_open(case.handoff), 'its handoff stays open for qd up --fresh'
    assert any('worker-1 fresh start on request' in line for line in handoff_refresh.status(ship.runtime))
    second = case.store.new('order', 'operator', 'worker-1', 'x', subject=handoff_refresh.SUBJECT)
    case.service.request_metadata = {'created_at': post.now().isoformat()}
    assert 'already used' in handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id})
    assert second.id != case.order.id


def test_a_start_left_unsettled_by_a_crash_holds_every_later_act(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh._save(ship.runtime, dict(version=1, seat='worker-1', order='ord-older', handoff='ord-x',
                                             phase='starting', at=post.now().isoformat()))
    said = case.act()
    assert 'unsettled' in said and case.now().launched().pid == case.pid
    assert any('starting fresh on handoff ord-x' in line for line in handoff_refresh.status(ship.runtime))


def test_the_cli_never_acts_directly_and_ends_nothing_with_the_service_down(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: False)
    assert cli.main(['refresh', 'worker-1', case.order.id]) == 2
    assert 'the service is not running, so it cannot decide it now; nothing was ended' in capsys.readouterr().err
    assert case.now().launched().pid == case.pid and case.uses() == []


def test_the_cli_time_out_words_promise_nothing(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: 'pending: the service has not answered within 8s '
                                                           '(request 120000-refresh-9); it applies when it can')
    assert cli.main(['refresh', 'worker-1', case.order.id]) == 0
    out = capsys.readouterr().out
    assert 'its result is unknown' in out and 'applies when it can' not in out and 'never applied later' in out


@pytest.mark.parametrize('name', ['worker-1', 'desk'])
def test_the_request_words_are_fixed_and_short(ship, tmux, capsys, name):
    assert cli.main(['refresh', name, '--request-text']) == 0
    text = capsys.readouterr().out
    assert text.startswith(f'subject: {handoff_refresh.SUBJECT}\n') and len(text.split()) < 150
    assert 'nothing private' in text


def test_a_refused_conversation_holds(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    from quarterdeck import refusal
    monkeypatch.setattr(refusal, 'load', lambda runtime, name: [dict(launch=refusal.launch_key(case.now()), quarantined=[])])
    refused(case, case.act(), 'provider refused this conversation')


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


def test_an_unsettled_start_reads_as_unsettled_after_two_minutes(ship):
    handoff_refresh._save(ship.runtime, dict(version=1, seat='worker-1', order='ord-a', handoff='ord-b',
                                             phase='starting', at=(post.now() - timedelta(minutes=5)).isoformat()))
    [line] = handoff_refresh.status(ship.runtime)
    assert line.startswith('worker-1 fresh start on handoff ord-b unsettled since ') and 'qd watch worker-1' in line
