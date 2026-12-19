"""A refresh cut short by a service that dies inside its act: the next service never finishes it, never starts the
seat, never calls its intent forged, and removes it only when the records prove the act over.

Real launches of the fake program on the drydock, on a private tmux server; the service's own stop controller
(shutdown.Stop) and its own section write the intent; a hard stop is stood in for by an exception no handler catches,
with the section's cleanup skipped, as a kill skips it. No live seat, record or service is used.
"""
from __future__ import annotations

import json
import os

import pytest

from quarterdeck import (brief_change, handoff_refresh, post, recovery, relaunch_intent, seat as seatmod, shutdown,
                         start_attempt, trusted_files, write_bound)
from quarterdeck.service import Service

from .test_handoff_refresh import Case, ship  # noqa: F401  (the fixture: refresh = true for worker-1 and desk)
from .test_launch_lifecycle import windows

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class ServiceEnded(BaseException):
    """The service killed: nothing in the act or its section handles it."""


def _before(owner, name):
    real, fired = getattr(owner, name), []

    def cut(*args, **kwargs):
        fired.append(name)
        raise ServiceEnded(name)
    return real, cut, fired


def _after_the_stop(owner, name):
    """Cut at ``name(seat)`` once the old launch is gone. A fresh start's preflight reads the same check before the
    stop; that call passes through, so the cut still falls after the stop, where its launch reads it again."""
    real, fired = getattr(owner, name), []

    def cut(seat, *args, **kwargs):
        if seat.launched() is not None:
            return real(seat, *args, **kwargs)
        fired.append(name)
        raise ServiceEnded(name)
    return real, cut, fired


def _after(owner, name):
    real, fired = getattr(owner, name), []

    def cut(*args, **kwargs):
        result = real(*args, **kwargs)
        fired.append(name)
        raise ServiceEnded(name)
    return real, cut, fired


RI = relaunch_intent
POINTS = {
    # point: (where the kill falls, the seat's state the next service finds, whether it may remove the intent,
    #         the one status line while it is kept)
    'before the stop': ((seatmod.Seat, '_observe_selection', _before), 'old launch runs', True, RI.CUT_SHORT_RUNS),
    'in the wait for the old program to end': ((seatmod, 'wait_for_end', _before), 'ending', False, RI.CUT_SHORT),
    'after the stop, before the record pin goes': ((write_bound, 'require_clear', _after_the_stop), 'down', False,
                                                   RI.CUT_SHORT_ENDED),
    # Cut after its window opened and before its 'go': the gate waits and no program of it runs; the next service's
    # claim cancels that start, and the old launch's line, as the records then prove it, stands.
    'just after the new window opens': ((seatmod.Seat, '_open_window', _after), 'starting', False,
                                        RI.CUT_SHORT_STARTING),
    'before the new launch is recorded': ((seatmod.Launched, 'write', _before), 'starting', False,
                                          RI.CUT_SHORT_STARTING),
    'after the new launch is recorded, before its go': ((seatmod.Seat, '_go', _before), 'starting', False,
                                                        RI.CUT_SHORT_STARTING),
    'after the new launch is recorded': ((brief_change, 'mark', _before), 'later launch up', True, None),
    'after the start, before the intent goes': ((seatmod.Seat, '_fresh', _after), 'later launch up', True, None),
}
LINES = (RI.CUT_SHORT, RI.CUT_SHORT_RUNS, RI.CUT_SHORT_ENDED, RI.CUT_SHORT_ENDED_NO_PIN, RI.CUT_SHORT_STARTING,
         RI.CUT_SHORT_NEW_DOWN)


def before_pin(case):
    return (case.now().trusted / trusted_files.RECORD).exists()


def shown_lines(case, name):
    return [line for line in status(case) if any(line == words.format(seat=name) for words in LINES)]


def cut_short(case, monkeypatch, point):
    """Run the act under a real stop controller and kill it at ``point``; the intent the section left."""
    (owner, name, how), *_ = POINTS[point]
    _, cut, fired = how(owner, name)
    with monkeypatch.context() as hard:
        hard.setattr(owner, name, cut)
        hard.setattr(relaunch_intent, '_remove', lambda *_: None)  # a kill skips the section's cleanup
        no_cleanup(hard)  # and the start's own cancel
        with shutdown.Stop(case.ship.runtime).installed(), pytest.raises(ServiceEnded):
            case.act()
    assert fired, f'the kill at {point} was reached'
    target = relaunch_intent.path(case.ship.runtime, case.name)
    data = json.loads(target.read_bytes())
    assert data['kind'] == 'refresh' and data['phase'] == relaunch_intent.RELAUNCHING
    dead = data['owner']
    real_gone = relaunch_intent._gone
    monkeypatch.setattr(relaunch_intent, '_gone', lambda owner: owner == dead or real_gone(owner))
    return data


def no_cleanup(patch):
    """A kill runs no cleanup: the start's own 'cancel' of its attempt never comes (its 'go' does, if reached)."""
    real = start_attempt.Attempt.decide

    def decide(self, word, facts=None):
        if word == start_attempt.CANCEL:
            raise ServiceEnded('a kill runs no cleanup')
        return real(self, word, facts)
    patch.setattr(start_attempt.Attempt, 'decide', decide)


def launch_reading(seat):
    """The seat's launch as launched() reads it, or the line of its refusal (a start not yet given its go)."""
    try:
        return seat.launched()
    except seatmod.LaunchUnreadable as refused:
        return str(refused)


def next_service(case, passes=2):
    """A new service, with its own controller, makes ``passes`` passes of its intent step; its log lines."""
    log = case.ship.runtime / 'log' / 'service.jsonl'
    before = len(log.read_text().splitlines()) if log.exists() else 0
    with shutdown.Stop(case.ship.runtime).installed():
        successor = Service(case.ship, case.seat.tmux)
        try:
            for _ in range(passes):
                relaunch_intent.finish(successor)
        finally:
            successor.ledger.close()
    lines = [json.loads(line) for line in log.read_text().splitlines()[before:]] if log.exists() else []
    return [line for line in lines if line.get('event') in ('relaunch-intent', 'relaunch')]


def status(case):
    seats = {name: seatmod.Seat(case.ship, case.ship.seat(name), case.seat.tmux) for name in case.ship.seats}
    return relaunch_intent.status(case.ship, seats)


def snapshot(case):
    seat = case.now()
    launch = launch_reading(seat)
    return dict(launch=launch, windows=windows(seat.tmux), up=isinstance(launch, seatmod.Launched) and seat.is_up,
                pin=(seat.trusted / trusted_files.RECORD).exists(), messages=len(post.Store(case.ship.runtime).all()))


@pytest.mark.parametrize('point', list(POINTS))
@pytest.mark.parametrize('name', ['worker-1', 'desk'])
def test_a_cut_short_refresh_is_never_finished_and_never_called_forged(ship, tmux, monkeypatch, point, name):
    case = Case(ship, tmux, monkeypatch, name=name)
    data = cut_short(case, monkeypatch, point)
    _, state, may_clear, expected = POINTS[point]
    if expected is RI.CUT_SHORT_ENDED and not before_pin(case):
        expected = RI.CUT_SHORT_ENDED_NO_PIN  # no pin: nothing to resume, and no start of its own ran a program
    assert shown_lines(case, name) == [(expected or RI.CUT_SHORT_RUNS).format(seat=name)] if state != 'later launch up' \
        else shown_lines(case, name) == [], 'the one true line before the next service looks'
    before = snapshot(case)
    if state == 'starting':
        own = start_attempt.latest(case.now().trusted)
        assert own.decision() is None and len(before['windows']) > 0, 'its gate waits, with its start not decided'
        assert not isinstance(before['launch'], seatmod.Launched), 'no launch is read as live before its go'
    lines = next_service(case)
    after = snapshot(case)
    if state == 'starting':
        # The next service's claim settles the cut start: 'cancel' wins, so no program of it ever starts, and its gate
        # ends. Nothing else is started, stopped or posted, and the old launch's line now stands.
        assert own.decision()['word'] == start_attempt.CANCEL
        assert after['launch'] is None and not after['up'] and after['messages'] == before['messages']
        expected = RI.CUT_SHORT_ENDED if before_pin(case) else RI.CUT_SHORT_ENDED_NO_PIN
    else:
        assert after == before, 'the next service started, stopped or posted nothing'
    assert not any(line.get('phase', '').startswith('finish') for line in lines), 'never finished'
    assert not any(line.get('outcome') == 'refused' for line in lines), 'never refused as not its own'
    shown = status(case)
    assert not any('not an intent this service wrote' in line for line in shown)
    kept = relaunch_intent.path(ship.runtime, name).exists()
    cleared = [line for line in lines if line.get('outcome') == 'cleared']
    if may_clear:
        assert not kept and len(cleared) == 1, (point, lines)
        assert shown_lines(case, name) == []
    else:
        assert kept and json.loads(relaunch_intent.path(ship.runtime, name).read_bytes()) == data
        assert shown_lines(case, name) == [expected.format(seat=name)]
        assert [line['outcome'] for line in lines] == ['kept'], 'said once, over two passes'
        with pytest.raises(relaunch_intent.Pending):  # no automatic act takes the seat meanwhile
            with relaunch_intent.section(None, case.now(), 'after-order', resume=False, automatic=True):
                pytest.fail('an automatic act ran')
        assert relaunch_intent.pending_server_choice(ship, name), 'server recovery leaves it alone'
    use = [use for use in handoff_refresh.records(ship.runtime) if use['seat'] == name][-1]
    assert use['phase'] in ('starting', 'failed'), 'a cleared intent makes nothing a success'


def test_the_old_launch_settles_the_use_only_after_ten_minutes(ship, tmux, monkeypatch):
    from datetime import timedelta
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'before the stop')
    next_service(case)
    assert not relaunch_intent.path(ship.runtime, 'worker-1').exists()
    seat_of = lambda name: seatmod.Seat(ship, ship.seat(name), tmux)
    assert any('worker-1' in line for line in handoff_refresh.status(ship, seat_of)), 'still open: not 10 minutes'
    real = post.now
    monkeypatch.setattr(post, 'now', lambda: real() + timedelta(minutes=11))
    assert not any('worker-1' in line for line in handoff_refresh.status(ship, seat_of))


UNCERTAIN = ['a reused process number', 'a changed intent', 'a damaged use', 'a recovery hold', 'a pending request',
             'a later use']


@pytest.mark.parametrize('how', UNCERTAIN)
def test_anything_uncertain_keeps_the_intent_and_starts_nothing(ship, tmux, monkeypatch, how):
    case = Case(ship, tmux, monkeypatch)
    data = cut_short(case, monkeypatch, 'before the stop')  # the one point a proof could otherwise clear
    target = relaunch_intent.path(ship.runtime, 'worker-1')
    if how == 'a reused process number':
        monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: False)
    elif how == 'a changed intent':
        data = {**data, 'before': '2001-01-01T00:00:00+00:00'}
        target.write_text(json.dumps(data) + '\n')
    elif how == 'a damaged use':
        [use] = [path for path in handoff_refresh.folder(ship.runtime).iterdir()]
        use.write_text('{not json')
    elif how == 'a recovery hold':
        monkeypatch.setattr(recovery, 'held', lambda seat: 'synthetic recovery hold')
    elif how == 'a pending request':
        from quarterdeck import request_queue
        request_queue.enqueue(ship.runtime, 'stop', {'seat': 'worker-1'}, name='120000-stop-1')
    else:
        later = {**case.uses()[0], 'order': 'ord-later', 'at': post.now().isoformat()}
        handoff_refresh._save(ship.runtime, later)
    before = snapshot(case)
    lines = next_service(case)
    assert target.exists() and json.loads(target.read_bytes()) == data
    assert [line['outcome'] for line in lines] == ['kept'] and snapshot(case) == before
    expected = RI.CUT_SHORT if how in ('a reused process number', 'a changed intent') else RI.CUT_SHORT_RUNS
    assert shown_lines(case, 'worker-1') == [expected.format(seat='worker-1')]


@pytest.mark.parametrize('how', ['damaged', 'unreadable'])
def test_a_damaged_or_unreadable_intent_is_named_and_starts_nothing(ship, tmux, monkeypatch, how):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    target = relaunch_intent.path(ship.runtime, 'worker-1')
    if how == 'damaged':
        target.write_text('{not json')
    else:
        os.chmod(target, 0)
    try:
        before = snapshot(case)
        lines = next_service(case)
        assert snapshot(case) == before and not any(line.get('phase', '').startswith('finish') for line in lines)
        assert any('worker-1.json: unreadable' in line for line in status(case))
    finally:
        os.chmod(target, 0o600)


def test_a_stop_releases_it_with_true_words_and_a_restarted_service_still_keeps_it(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    data = cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    assert relaunch_intent.release(ship.runtime, data['owner']) == ['worker-1']
    log = [json.loads(line) for line in (ship.runtime / 'log' / 'service.jsonl').read_text().splitlines()]
    [released] = [line for line in log if line.get('event') == 'relaunch-released']
    assert 'no service finishes it' in released['detail'] and 'finishes its up' not in released['detail']
    before = snapshot(case)
    assert [line['outcome'] for line in next_service(case)] == ['kept']
    assert [line['outcome'] for line in next_service(case)] == ['kept'], 'a restarted service: said once again'
    assert snapshot(case) == before and relaunch_intent.path(ship.runtime, 'worker-1').exists()


def test_an_old_copy_reading_the_new_intent_refuses_it_and_starts_nothing(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    monkeypatch.setattr(relaunch_intent, 'KINDS', relaunch_intent.KINDS - {'refresh'})  # main 629db745's kinds
    before = snapshot(case)
    lines = next_service(case)
    assert snapshot(case) == before and [line['outcome'] for line in lines] == ['refused']
    assert any('not an intent this service wrote' in line for line in status(case)), 'an old copy says so'


def test_no_hold_and_no_command_clears_it_only_the_services_proof_does(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    for who in ('a relaunch refused while its program was ending', 'held: its old sandbox did not end',
                'its write-bound hold, placed by the write-bound alarm'):
        assert relaunch_intent.clear(ship.runtime, 'worker-1', who) is False
    assert relaunch_intent.clear_all(ship, 'ship server recovery stopped', keep_server_choices=True) == []
    assert relaunch_intent.path(ship.runtime, 'worker-1').exists()
    for who in ('qd down by sentry', 'qd fresh by sentry', 'qd stop by sentry', 'qd up'):
        assert relaunch_intent.clear(ship.runtime, 'worker-1', who) is False, who
    assert relaunch_intent.path(ship.runtime, 'worker-1').exists(), 'only the service\'s proof removes it'


@pytest.fixture
def person(ship, tmux, monkeypatch):
    """qd run from an ordinary terminal on this ship, on the test's private server."""
    import argparse
    from quarterdeck import cli
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setattr(cli, 'seat_of', lambda found, name, **_: seatmod.Seat(found, found.seat(name), tmux))
    no_service_process(monkeypatch, ship)
    return lambda verb, **extra: getattr(cli, f'cmd_{verb}')(argparse.Namespace(ship=str(ship.folder), **extra))


@pytest.mark.parametrize('point, words', [('after the stop, before the record pin goes', RI.CUT_SHORT_ENDED),
                                          ('just after the new window opens', RI.CUT_SHORT_STARTING)])
def test_a_pinned_conversation_tells_an_ended_program_from_a_possible_new_one(drydock, tmux, monkeypatch, point,
                                                                              words):
    """A conversation the fake program itself wrote and the seat pinned: the pin tells the two states apart."""
    from quarterdeck import ship as shipmod
    from .waiting import start_with_conversation
    ship = shipmod.load(drydock)
    text = (ship.folder / 'ship.toml').read_text().replace('[seats.worker-1]\n', '[seats.worker-1]\nrefresh = true\n', 1)
    (ship.folder / 'ship.toml').write_text(text)
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    start_with_conversation(seat)
    assert (seat.trusted / trusted_files.RECORD).exists(), 'its conversation is pinned'
    (owner, name, how), *_ = POINTS[point]
    _, cut, fired = how(owner, name)
    with monkeypatch.context() as hard:
        hard.setattr(owner, name, cut)
        hard.setattr(relaunch_intent, '_remove', lambda *_: None)
        no_cleanup(hard)
        with shutdown.Stop(ship.runtime).installed(), pytest.raises(ServiceEnded):
            with relaunch_intent.section(None, seat, 'refresh', resume=False):
                seat.fresh()
    assert fired
    dead = json.loads(relaunch_intent.path(ship.runtime, 'worker-1').read_bytes())['owner']
    monkeypatch.setattr(relaunch_intent, '_gone', lambda owner: owner == dead)
    seats = {member: seatmod.Seat(ship, ship.seat(member), tmux) for member in ship.seats}
    line = [line for line in relaunch_intent.status(ship, seats) if line.startswith('worker-1: its fresh start')]
    assert line == [words.format(seat='worker-1')]


def no_service_process(monkeypatch, ship):
    """qd up starts the ship's service as a detached process that outlives the test. Here it starts nothing: the call
    is recorded instead, so no test of this file can leave a service behind, even if it fails or is killed."""
    from quarterdeck import service as servicemod, servicectl
    started = []

    def recorded(found, *args, **kwargs):
        started.append(str(found.folder))
        return f'service start recorded for {found.folder.name}; no process (test)'
    monkeypatch.setattr(servicemod, 'start', recorded)
    monkeypatch.setattr(servicectl, 'start', recorded)
    return started


def pinned(drydock, tmux, name='worker-1', second_pool=False):
    """A seat with refresh = true and a conversation the fake program wrote; with ``second_pool``, worker-1 also
    declares fake-b, a second pool on the same program (as test_lock_first_admission's failover route)."""
    from quarterdeck import ship as shipmod
    from .waiting import start_with_conversation
    ship = shipmod.load(drydock)
    text = (ship.folder / 'ship.toml').read_text().replace(f'[seats.{name}]\n', f'[seats.{name}]\nrefresh = true\n', 1)
    if second_pool:
        text = shipmod.edit(text, 'pools.fake-b', 'provider', 'synthetic')
        text = shipmod.edit(text, f'seats.{name}', 'pool', ['fake', 'fake-b'])
    (ship.folder / 'ship.toml').write_text(text)
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat(name), tmux)
    start_with_conversation(seat)
    return ship, seat


ACTS = {'up': dict(seat='worker-1', fresh=False, pool=None), 'up --fresh': dict(seat='worker-1', fresh=True, pool=None),
        'restart': dict(seat='worker-1', cancel=None),
        'fresh': dict(seat='worker-1', cancel=None), 'down': dict(seat='worker-1'), 'stop': dict(seat='worker-1')}
# What each explicit act does after a refresh cut short at each point, on a conversation the fake program wrote:
# (conversation, intent). 'OLD' is the old conversation resumed; 'refused' starts nothing.
TABLE = {
    ('after the stop, before the record pin goes', 'up'): ('new', 'kept'),  # the next service clears it: (b)
    ('after the stop, before the record pin goes', 'restart'): ('OLD', 'kept'),
    ('after the stop, before the record pin goes', 'fresh'): ('new', 'kept'),
    ('after the stop, before the record pin goes', 'down'): ('down', 'kept'),
    ('just after the new window opens', 'up'): ('second program', 'kept'),
    ('just after the new window opens', 'up --fresh'): ('second program', 'kept'),
    ('after the stop, before the record pin goes', 'up --fresh'): ('new', 'kept'),
    ('just after the new window opens', 'restart'): ('second program', 'kept'),
    ('just after the new window opens', 'fresh'): ('second program', 'kept'),
    ('just after the new window opens', 'down'): ('down', 'kept'),
    ('after the stop, before the record pin goes', 'stop'): ('refused', 'kept'),  # no service to ask: refused
    ('just after the new window opens', 'stop'): ('refused', 'kept'),
}


@pytest.mark.parametrize('point, act', list(TABLE))
def test_what_each_explicit_act_does_after_a_cut(drydock, tmux, monkeypatch, point, act):
    conversation, intent = act_after_a_cut(drydock, tmux, monkeypatch, point, act)
    assert (conversation, intent) == TABLE[(point, act)]


def act_after_a_cut(drydock, tmux, monkeypatch, point, act, name='worker-1', second_pool=False, words=None):
    """A refresh cut short at ``point`` on ``name``'s conversation, then one explicit act through the CLI, then one
    in-process service pass: what the act did to the conversation and the intent. It also checks, for every act, that
    no service process starts, that the pass starts or ends nothing, and that a window the cut left stays."""
    from quarterdeck import cli
    from quarterdeck.ship import ShipError
    ship, seat = pinned(drydock, tmux, name, second_pool)
    old = seat.harness.session_id(seat.record())
    (owner, attribute, how), *_ = POINTS[point]  # never 'name': that is the seat's
    _, cut, fired = how(owner, attribute)
    with monkeypatch.context() as hard:
        hard.setattr(owner, attribute, cut)
        hard.setattr(relaunch_intent, '_remove', lambda *_: None)
        with shutdown.Stop(ship.runtime).installed(), pytest.raises(ServiceEnded):
            with relaunch_intent.section(None, seat, 'refresh', resume=False):
                seat.fresh()
    assert fired
    panes = lambda: set(tmux.run('list-panes', '-a', '-F', '#{pane_id}').splitlines()) if tmux.sessions() else set()
    stray = panes()  # the window the cut start left, if any
    import argparse
    from quarterdeck import servicectl
    no_service_process(monkeypatch, ship)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setattr(cli, 'seat_of', lambda found, named, **_: seatmod.Seat(found, found.seat(named), tmux))
    try:
        getattr(cli, f'cmd_{act.split()[0]}')(argparse.Namespace(ship=str(ship.folder), **{**(words or ACTS)[act],
                                                                                          'seat': name}))
        now = seatmod.Seat(ship, ship.seat(name), tmux)
        launched = now.launched()
        if launched is None:
            conversation = 'down'
        elif launched.resume == old:
            conversation = 'OLD'
        elif launched.pane not in stray and stray & panes():
            conversation = 'second program'  # a new launch beside the window the cut start left
        else:
            conversation = 'new'
    except ShipError:
        conversation = 'refused'
    if stray and stray <= panes() and panes() - stray:
        conversation = 'second program'  # a new window beside the stray one, whether the act then said refused
    assert not servicectl.alive(ship.runtime), 'no service process was started for this ship'
    intent = 'kept' if relaunch_intent.path(ship.runtime, name).exists() else 'cleared'
    # The service qd up would start is not started here (no_service_process). Its part is shown in process instead:
    # one pass of a service's intent step, with the act's result on file. It starts nothing, whatever it decides.
    seen = panes()
    launch = seatmod.Seat(ship, ship.seat(name), tmux).launched()
    with shutdown.Stop(ship.runtime).installed():
        inline = Service(ship, tmux)
        try:
            relaunch_intent.finish(inline)
        finally:
            inline.ledger.close()
    assert panes() == seen and seatmod.Seat(ship, ship.seat(name), tmux).launched() == launch
    later = 'kept' if relaunch_intent.path(ship.runtime, name).exists() else 'cleared'
    print(f'\n[table] {name} | {point} | qd {act}: {conversation}, intent {intent}, after a service pass {later}')
    # These tests drive the section directly, so no refresh use is on file: nothing can prove the act over, and the
    # pass leaves the intent as the act left it. Clearing by proof is shown with a use, in the Case tests above.
    assert later == intent
    if point == 'just after the new window opens':
        assert stray and stray <= panes(), 'the window the cut start left is still there, whatever the act'
    return conversation, intent


def test_a_later_launch_that_is_not_up_keeps_it_with_its_own_line(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    data = cut_short(case, monkeypatch, 'after the new launch is recorded')
    pane = case.now().launched().pane
    tmux.run('kill-pane', '-t', pane)  # the new program ends: the fixture's private server
    from .waiting import wait_for
    wait_for(lambda: not case.now().is_up)
    before = snapshot(case)
    lines = next_service(case)
    assert [line['outcome'] for line in lines] == ['kept'] and snapshot(case) == before
    assert json.loads(relaunch_intent.path(ship.runtime, 'worker-1').read_bytes()) == data
    assert shown_lines(case, 'worker-1') == [RI.CUT_SHORT_NEW_DOWN.format(seat='worker-1')]


def test_a_kill_after_done_leaves_nothing_for_the_next_service(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    with shutdown.Stop(ship.runtime).installed():
        said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    assert case.uses()[0]['phase'] == 'done' and not relaunch_intent.path(ship.runtime, 'worker-1').exists()
    before = snapshot(case)
    assert next_service(case) == [] and snapshot(case) == before and shown_lines(case, 'worker-1') == []


def test_a_deliberate_failure_after_the_service_start_point_leaves_nothing(drydock, tmux, monkeypatch, request):
    """Runs only when named exactly on the command line, for one checked run; skipped in every other run. It does what
    the explicit-act table does with qd up, with the stub, and then fails on purpose, after the point where qd up used
    to start a real service. It prints its own records first: the start the stub recorded, whether a service runs for
    its ship, and its private tmux server's socket, which the tmux fixture closes after this failure."""
    import argparse
    import json as json_
    from pathlib import Path
    from quarterdeck import cli, ship as shipmod, servicectl
    if not any(request.node.name in str(arg) for arg in request.config.args):
        pytest.skip('a deliberate failure: runs only when named exactly')
    ship = shipmod.load(drydock)
    started = no_service_process(monkeypatch, ship)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setattr(cli, 'seat_of', lambda found, name, **_: seatmod.Seat(found, found.seat(name), tmux))
    proof = cli.cmd_up(argparse.Namespace(ship=str(ship.folder), seat='worker-1', fresh=False, pool=None))
    records = dict(start_recorded=started, service_alive=servicectl.alive(ship.runtime), socket=tmux.socket,
                   ship=str(ship.folder), up=seatmod.Seat(ship, ship.seat('worker-1'), tmux).is_up, proof=proof)
    print('[deliberate] ' + json_.dumps(records, default=str))
    assert ([Path(folder).resolve() for folder in started] == [Path(ship.folder).resolve()]
            and records['service_alive'] is False and records['up'] is True)
    pytest.fail('deliberate failure, after the point where the old test started its service')


TWO_POINTS = ['after the stop, before the record pin goes', 'just after the new window opens']
POOL_ACT = {'up --pool fake-b': dict(fresh=False, pool='fake-b')}
# What a pool move (qd up --pool, to a second pool on the same program) does after a cut: (conversation, intent).
# worker-1's fresh = "after-order" with its order reported makes the move start a new conversation (seat.py
# _up_with_pool_choice: reported -> resume False); at the window, beside the stray one.
POOL_TABLE = {'after the stop, before the record pin goes': ('new', 'kept'),
              'just after the new window opens': ('second program', 'kept')}


@pytest.mark.parametrize('point', TWO_POINTS)
def test_a_pool_move_after_a_cut(drydock, tmux, monkeypatch, point):
    found = act_after_a_cut(drydock, tmux, monkeypatch, point, 'up --pool fake-b', second_pool=True, words=POOL_ACT)
    assert found == POOL_TABLE[point], found


PERSON_ACTS = ('up', 'up --fresh', 'restart', 'fresh', 'down', 'stop')
# What each explicit act does on a PERSON's seat (the desk, in the human's session) after a cut.
# The desk declares no fresh = "after-order", so a plain qd up resumes what its pin names; qd restart of a person's
# seat whose conversation is not proved refuses (cli.relaunch: no staged handoff for a human session); qd stop refuses
# every seat in a human's session.
PERSON_TABLE = {
    ('after the stop, before the record pin goes', 'up'): ('OLD', 'kept'),
    ('after the stop, before the record pin goes', 'up --fresh'): ('new', 'kept'),
    ('after the stop, before the record pin goes', 'restart'): ('OLD', 'kept'),
    ('after the stop, before the record pin goes', 'fresh'): ('new', 'kept'),
    ('after the stop, before the record pin goes', 'down'): ('down', 'kept'),
    ('after the stop, before the record pin goes', 'stop'): ('refused', 'kept'),
    ('just after the new window opens', 'up'): ('second program', 'kept'),
    ('just after the new window opens', 'up --fresh'): ('second program', 'kept'),
    ('just after the new window opens', 'restart'): ('refused', 'kept'),
    ('just after the new window opens', 'fresh'): ('second program', 'kept'),
    ('just after the new window opens', 'down'): ('down', 'kept'),
    ('just after the new window opens', 'stop'): ('refused', 'kept'),
}


@pytest.mark.parametrize('point, act', list(PERSON_TABLE))
def test_each_explicit_act_on_a_persons_seat_after_a_cut(drydock, tmux, monkeypatch, point, act):
    found = act_after_a_cut(drydock, tmux, monkeypatch, point, act, name='desk')
    assert found == PERSON_TABLE[(point, act)], found
