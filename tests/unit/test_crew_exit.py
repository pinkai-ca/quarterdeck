"""A crew seat whose program ended with no act of the ship: one alarm bound to its launch, one relaunch charged before
any effect, a stop on a second loss of the automatic successor within ten minutes, and every hold respected.

Generated launches, observations and journals only. A real socket stands for the ship's server; the lifecycle locks,
the durable journal and seat_exit's own readings are the framework's. Seat._up and is_up are stood in, so nothing
launches, and process loss is a set of (pid, start) pairs: no actual process is consulted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest

from quarterdeck import (alarms, crew_exit, fresh_handoff, lifecycle, post, relaunch_intent, seat_exit,
                         server_recovery, watch)
from quarterdeck import seat as seatmod, ship as shipmod
from quarterdeck.harness import resume_target


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
NAME = 'worker-1'


class Server:
    def __init__(self, path: Path):
        self.socket = str(path)
        self.listener = None

    def answer(self):
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.socket)
        self.listener.listen(128)  # never accepts: room for each probe of one test (each pass, each claim)

    def close(self):
        if self.listener:
            self.listener.close()
            self.listener = None
        Path(self.socket).unlink(missing_ok=True)


def moment(minutes=0.0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


@pytest.fixture
def case(drydock, tmp_path, monkeypatch):
    ship = shipmod.load(drydock)
    ship.seats['sentry'] = shipmod.replace(ship.seat('captain'), name='sentry', role='systems', persona=None) \
        if hasattr(shipmod, 'replace') else ship.seats['captain']
    server = Server(Path(os.environ.get('TMUX_TMPDIR', str(tmp_path))) / f'w3x-{os.getpid()}-{id(ship)}.sock')
    server.answer()
    ended, upped, calls, counter = set(), set(), [], [1000]
    up_fails = []

    def up(self, resume=True, **kwargs):
        journal = crew_exit.read(self.ship.runtime, self.name)
        calls.append((self.name, resume, journal['state'] if journal else None))  # what was charged before the effect
        if up_fails:
            raise up_fails[0]
        counter[0] += 1
        launch = seatmod.Launched('%9', counter[0], moment(), 'fake', 'resumed-id' if resume else None,
                                  ['qd-fakeharness'], 'synthetic', harness='fake', start=str(counter[0]))
        launch.write(self.trusted / 'launch.json')
        if 'die' in after_start:
            ended.add((launch.pid, launch.start))  # it ended before anything read it up
        else:
            upped.add(self.name)
        if 'raise' in after_start:
            raise shipmod.ShipError('synthetic error after the start')
        return f'{self.name} up (synthetic)'

    monkeypatch.setattr(seatmod.Seat, '_up', up)
    monkeypatch.setattr(seatmod.Seat, '_require_resume', lambda self, *a, **kw: None)
    monkeypatch.setattr(seatmod.Seat, 'is_up', property(lambda self: self.name in upped))
    monkeypatch.setattr(seat_exit.shutdown, 'process_gone', lambda row: (row['pid'], row['start']) in ended)
    panes = {}  # a seat's window as tmux shows it: absent by default, the window gone
    monkeypatch.setattr(seatmod.Seat, 'pane', lambda self: panes.get(self.name))
    after_start = []  # what a start does once it has written its launch: 'die' at once, or 'raise'
    store = post.Store(ship.runtime)
    logs = []
    service = SimpleNamespace(ship=ship, tmux=server, store=store, _up=lambda name: name == 'sentry',
                              log=lambda event, **data: logs.append((event, data)),
                              source_status_changed=lambda: None)

    def seat(name=NAME):
        found = seatmod.Seat(ship, ship.seat(name), server)
        found.trusted.mkdir(parents=True, exist_ok=True)
        return found

    def alarm(name, identity, published=True):
        """seat_exit's alarm for this launch, as its journal records one published."""
        alarms.save(ship.runtime, name, seat_exit.CHANNEL,
                    dict(version=1, key=identity, body='synthetic alarm', reports=[], first_at=moment(), taken=None,
                         published=['rep-synthetic'] if published else [], escalations=[]))

    def lose(name=NAME, *, at=None, died=None, logged=True, intentional=False, pid=None, alarmed=True):
        """A launch whose process is proved gone, observed by seat_exit as not intentional, its alarm published."""
        target = seat(name)
        counter[0] += 1
        pid = pid or counter[0]
        launch = seatmod.Launched('%4', pid, at or moment(-30), 'fake', None, ['qd-fakeharness'], 'synthetic',
                                  harness='fake', start=str(pid))
        launch.write(target.trusted / 'launch.json')
        ended.add((pid, str(pid)))
        row = dict(identity=seat_exit._identity(launch), observed_at=moment(), logged=logged,
                   intentional=intentional, died=died, status=None, signal=None)
        (target.trusted / seat_exit.FILE).write_text(json.dumps(row) + '\n')
        if alarmed:
            alarm(name, row['identity'])
        return target, launch, row

    def die(name=NAME, *, died=None):
        """The current launch (the automatic successor, say) ends unexpectedly too, observed as seat_exit would."""
        target = seat(name)
        launch = target.launched()
        ended.add((launch.pid, launch.start))
        upped.discard(name)
        row = dict(identity=seat_exit._identity(launch), observed_at=moment(), logged=True, intentional=False,
                   died=died, status=None, signal=None)
        (target.trusted / seat_exit.FILE).write_text(json.dumps(row) + '\n')
        alarm(name, row['identity'])
        return target, launch, row

    def run(*names):
        return crew_exit.pass_once(service, [seat(name) for name in names or (NAME,)])

    def reports():
        return [m.body for m in store.all() if m.sender == 'ship' and m.kind == 'report']

    yield SimpleNamespace(ship=ship, server=server, service=service, seat=seat, lose=lose, die=die, run=run,
                          calls=calls, upped=upped, ended=ended, reports=reports, up_fails=up_fails, store=store,
                          runtime=ship.runtime, panes=panes, after_start=after_start, alarm=alarm)
    server.close()


def journal(case, name=NAME):
    return crew_exit.read(case.runtime, name)


# -- scope ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('name, change, served', [
    ('worker-1', {}, True),
    ('captain', {}, True),
    ('worker-1', {'up': False}, False),
    ('worker-1', {'role': 'hand'}, False),
    ('worker-1', {'role': 'desk'}, False),
    ('worker-1', {'temporary': True}, False),
    ('worker-1', {'session': 'office'}, False),  # a session the person owns
    ('desk', {}, False),
])
def test_only_crew_seats_declared_up_are_served(case, name, change, served):
    seat = case.seat(name)
    seat.spec = shipmod.replace(seat.spec, **change)
    assert crew_exit.scope(seat) is served


# -- the one attempt --------------------------------------------------------------------------------------------------

def test_an_unplanned_loss_with_no_order_is_relaunched_once_charged_before_its_effect(case):
    _, dead, _ = case.lose()
    assert case.run() == [f'{NAME}: relaunched']
    assert case.calls == [(NAME, True, crew_exit.ATTEMPTING)], 'charged before any effect, resuming'
    data = journal(case)
    assert data['state'] == crew_exit.RELAUNCHED and data['dead'] == seat_exit._identity(dead)
    assert data['successor'] == seat_exit._identity(case.seat().launched())
    assert len(case.reports()) == 1 and 'relaunched it once' in case.reports()[0]
    assert case.run() == [] and len(case.calls) == 1 and len(case.reports()) == 1, 'never a second attempt or report'


def test_a_service_restart_after_the_charge_never_repeats_and_reports_once(case):
    _, dead, _ = case.lose()
    crew_exit.save(case.runtime, NAME, crew_exit._new(seat_exit._identity(dead), crew_exit.ATTEMPTING))
    assert case.run() == [f'{NAME}: unconfirmed']
    assert case.calls == [] and journal(case)['state'] == crew_exit.UNCONFIRMED
    assert len(case.reports()) == 1 and 'never confirmed' in case.reports()[0]
    for _ in range(2):
        assert case.run() == [] and case.calls == [] and len(case.reports()) == 1


def test_an_unconfirmed_attempt_whose_successor_came_up_settles_without_a_new_attempt(case):
    _, dead, _ = case.lose()
    crew_exit.save(case.runtime, NAME, crew_exit._new(seat_exit._identity(dead), crew_exit.ATTEMPTING))
    seatmod.Launched('%9', 4242, moment(), 'fake', None, ['qd-fakeharness'], 'synthetic', harness='fake',
                     start='4242').write(case.seat().trusted / 'launch.json')  # the successor the crash left running
    assert case.run() == [f'{NAME}: unconfirmed'] and case.calls == []
    case.die()  # that successor ends within ten minutes of the charge: stopped, never relaunched
    assert case.run() == [f'{NAME}: stopped'] and case.calls == []


def test_a_launch_started_before_an_unconfirmed_charge_is_not_its_successor(case):
    _, dead, _ = case.lose()
    crew_exit.save(case.runtime, NAME, crew_exit._new(seat_exit._identity(dead), crew_exit.UNCONFIRMED))
    case.lose(at=moment(-60))  # a launch older than the charge, read from a stale launch file
    assert case.run() == [f'{NAME}: relaunched']


@pytest.mark.parametrize('error, state', [
    (shipmod.ShipError('synthetic launch failure'), crew_exit.FAILED),
    (resume_target.Refused(f'{NAME}: its conversation was refused'), crew_exit.REFUSED),
])
def test_a_failed_or_refused_attempt_is_spent_and_never_repeated(case, error, state):
    case.lose()
    case.up_fails.append(error)
    assert case.run() == [f'{NAME}: {state}']
    assert journal(case)['state'] == state and len(case.calls) == 1 and len(case.reports()) == 1
    case.up_fails.clear()
    assert case.run() == [] and len(case.calls) == 1 and len(case.reports()) == 1


def test_a_successor_that_dies_at_once_is_still_the_successor_and_its_loss_stops(case):
    case.lose()
    case.after_start.append('die')
    assert case.run() == [f'{NAME}: relaunched']
    data, successor = journal(case), case.seat().launched()
    assert data['successor'] == seat_exit._identity(successor) and data['successor_proved'] is True
    _, _, row = case.die()  # observed on the next pass, before anything read it up
    assert case.run() == [f'{NAME}: stopped'] and len(case.calls) == 1
    assert 'ended again' in crew_exit.words(case.seat(), row, journal(case))


def test_an_error_after_a_start_keeps_its_launch_as_the_successor(case):
    case.lose()
    case.after_start.append('raise')
    assert case.run() == [f'{NAME}: failed']
    data = journal(case)
    assert data['successor'] == seat_exit._identity(case.seat().launched()) and data['successor_proved'] is True
    case.after_start.clear()
    case.die()
    assert case.run() == [f'{NAME}: stopped'] and len(case.calls) == 1, "never relaunched again"


def test_no_new_launch_after_the_start_is_a_failure_with_no_successor(case, monkeypatch):
    case.lose()
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: 'nothing launched (synthetic)')
    assert case.run() == [f'{NAME}: failed']
    data = journal(case)
    assert data['successor'] is None and 'no new launch' in data['reason']
    assert case.run() == [], "the same identity is never tried again"


def test_a_later_manual_replacement_is_never_mistaken_for_the_successor(case):
    case.lose()
    case.run()
    ours = journal(case)['successor']
    case.lose(at=moment())  # a person's restart after the claim was left, then its unplanned loss
    assert journal(case)['successor'] == ours
    assert case.run() == [f'{NAME}: relaunched'] and len(case.calls) == 2, "a later act's loss is a new first exit"


def test_a_launch_read_under_a_later_claim_is_not_proved_ours_and_its_loss_stops(case, monkeypatch):
    case.lose()

    def request(seat, **kwargs):  # the fresh start launches, then another act replaces it before the claim is retaken
        for pid in (5151, 6161):
            seatmod.Launched('%9', pid, moment(), 'fake', None, ['qd-fakeharness'], 'synthetic', harness='fake',
                             start=str(pid)).write(seat.trusted / 'launch.json')
        case.upped.add(seat.name)
        return fresh_handoff.FreshHandoffResult('started', 'synthetic')

    case.up_fails.append(resume_target.Unproved(NAME, 'its resume target is unproved'))
    monkeypatch.setattr(fresh_handoff, 'request', request)
    assert case.run() == [f'{NAME}: relaunched']
    data = journal(case)
    assert data['successor_proved'] is False and data['successor'][1] == 6161
    case.die()
    assert case.run() == [f'{NAME}: stopped'], "an ambiguous successor's loss within the window stops"


@pytest.mark.parametrize('disposition, outcome', [('started', 'relaunched'), ('held', 'failed')])
def test_an_unproved_resume_becomes_one_fresh_start_on_its_own_claim(case, monkeypatch, disposition, outcome):
    _, dead, _ = case.lose()
    asked = []

    def request(seat, **kwargs):
        with seat._lifecycle(automatic=True):  # its own claim: free, since the attempt's has been left
            asked.append(kwargs)
        if disposition == 'started':
            seatmod.Launched('%9', 5151, moment(), 'fake', None, ['qd-fakeharness'], 'synthetic', harness='fake',
                             start='5151').write(seat.trusted / 'launch.json')
            case.upped.add(seat.name)
        return fresh_handoff.FreshHandoffResult(disposition, 'synthetic')

    case.up_fails.append(resume_target.Unproved(NAME, 'its resume target is unproved'))
    monkeypatch.setattr(fresh_handoff, 'request', request)
    assert case.run() == [f'{NAME}: {outcome}']
    assert len(asked) == 1 and asked[0]['restart'] is True and asked[0]['expected_launch'] == dead
    data = journal(case)
    assert data['state'] == (crew_exit.RELAUNCHED if outcome == 'relaunched' else crew_exit.FAILED)
    assert data['successor_proved'] is False, "read under a later claim: never proved ours"


# -- the second loss --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('after, stops', [(0.5, True), (9.9, True), (10.5, False)])
def test_a_second_loss_of_the_automatic_successor_within_ten_minutes_stops(case, after, stops):
    case.lose()
    assert case.run() == [f'{NAME}: relaunched']
    successor = case.seat().launched()
    started = datetime.fromisoformat(successor.at)
    _, _, row = case.die(died=(started + timedelta(minutes=after)).isoformat())
    words = crew_exit.words(case.seat(), row, journal(case))
    if stops:
        assert case.run() == [f'{NAME}: stopped'] and len(case.calls) == 1
        assert journal(case)['stopped'] == row['identity'] and 'ended again' in words
        assert len(case.reports()) == 1, 'the stop is said by the alarm for the new identity, not a second report'
    else:
        assert case.run() == [f'{NAME}: relaunched'] and len(case.calls) == 2 and 'ended again' not in words


def test_the_stop_holds_across_a_service_restart(case):
    case.lose()
    case.run()
    case.die(died=moment())
    assert case.run() == [f'{NAME}: stopped']
    fresh = SimpleNamespace(**vars(case.service))  # a new service reads only the durable journal
    for _ in range(3):
        assert crew_exit.pass_once(fresh, [case.seat()]) == [] and len(case.calls) == 1


def test_an_unreadable_end_of_the_successor_counts_as_within_and_stops(case):
    case.lose()
    case.run()
    _, _, row = case.die()
    row['observed_at'] = 'not a moment'
    (case.seat().trusted / seat_exit.FILE).write_text(json.dumps(row) + '\n')
    assert case.run() == [f'{NAME}: stopped']


def test_a_seat_a_person_brought_up_after_a_stop_gets_a_new_first_attempt(case):
    case.lose()
    case.run()
    case.die(died=moment())
    case.run()
    case.lose()  # qd up by a person, then a later unplanned loss of that launch
    assert case.run() == [f'{NAME}: relaunched'] and len(case.calls) == 2


# -- holds and the server ---------------------------------------------------------------------------------------------

HOLDS = [
    # relaunch_intent.pending is left out here: seat_exit._planned reads a pending intent first, and one that is not
    # this launch's own reads as uncertain, so no candidate stands (test_stale_or_contrary_evidence_does_nothing).
    ('server_recovery', 'down_hold'), ('server_recovery', 'refused_hold'), ('relaunch_intent', 'held'),
    ('relaunch_intent', 'pending_server_choice'), ('crew_exit', '_handoff_hold'),
    ('compaction', 'lifecycle_pending'), ('write_bound', 'reason'), ('refused_fresh', 'words'),
    ('program_rollout', 'launch_held'), ('seat', 'local_endpoint_hold'), ('seat', 'route_resume_hold'),
    ('resting_failover', 'hold_state'),
]


def _hold(monkeypatch, module, name, value):
    import importlib
    if module == 'seat':
        monkeypatch.setattr(seatmod.Seat, name, value)
        return
    target = importlib.import_module(f'quarterdeck.{module}')
    monkeypatch.setattr(target, name, value)


@pytest.mark.parametrize('module, name', HOLDS)
@pytest.mark.parametrize('how', ['holds', 'unreadable'])
def test_every_hold_leaves_the_seat_down_says_so_once_and_uses_no_attempt(case, monkeypatch, module, name, how):
    case.lose()
    lifted = {}

    def reading(*args, **kwargs):
        if lifted:
            return lifted['value']
        if how == 'unreadable':
            raise OSError('synthetic unreadable reading')
        return 'Hold.PENDING' if name == 'hold_state' else (True if name in ('pending', 'pending_server_choice',
                                                                             'lifecycle_pending') else
                                                           'held: synthetic')
    _hold(monkeypatch, module, name, reading)
    assert case.run() == [f'{NAME}: waiting'] and case.calls == []
    assert journal(case)['state'] == crew_exit.WAITING and len(case.reports()) == 1
    assert case.run() == [] and case.calls == [] and len(case.reports()) == 1, 'said once for this identity'
    from quarterdeck import resting_failover
    lifted['value'] = (resting_failover.Hold.CLEAR if name == 'hold_state' else
                       False if name in ('pending', 'pending_server_choice', 'lifecycle_pending') else None)
    assert case.run() == [f'{NAME}: relaunched'] and len(case.calls) == 1, 'a lifted hold used no attempt'


@pytest.mark.parametrize('state', ['refused', 'stopped', 'unknown', 'unreadable'])
def test_the_whole_server_is_server_recoverys_alone(case, monkeypatch, state):
    case.lose()
    if state == 'refused':
        case.server.close()
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(case.server.socket)
        stale.close()
    elif state == 'unreadable':
        monkeypatch.setattr(server_recovery, 'read', lambda runtime: (_ for _ in ()).throw(shipmod.ShipError('x')))
    else:
        data = server_recovery.read(case.runtime)
        data['stopped' if state == 'stopped' else 'unknown'] = 'synthetic'
        server_recovery.save(case.runtime, data)
    assert case.run() == [] and case.calls == [] and journal(case) is None and case.reports() == []


def test_a_gone_socket_is_server_recoverys_too(case):
    case.lose()
    case.server.close()
    assert case.run() == [] and case.calls == [] and journal(case) is None


# -- stale evidence and races ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('stale', ['intentional', 'not-logged', 'other-identity', 'alive', 'down', 'planned',
                                   'uncertain', 'no-row'])
def test_stale_or_contrary_evidence_does_nothing(case, monkeypatch, stale):
    seat, launch, row = case.lose(logged=stale != 'not-logged', intentional=stale == 'intentional')
    if stale == 'other-identity':
        row['identity'] = ['%1', 1, '1', moment(-90)]
        (seat.trusted / seat_exit.FILE).write_text(json.dumps(row) + '\n')
    elif stale == 'alive':
        case.ended.discard((launch.pid, launch.start))
    elif stale == 'down':
        (seat.trusted / 'launch.json').unlink()
    elif stale in ('planned', 'uncertain'):
        monkeypatch.setattr(seat_exit, '_planned', lambda *a: True if stale == 'planned' else None)
    elif stale == 'no-row':
        (seat.trusted / seat_exit.FILE).unlink()
    assert case.run() == [] and case.calls == [] and journal(case) is None and case.reports() == []


def test_a_busy_lifecycle_charges_nothing_and_a_later_pass_relaunches(case):
    case.lose()
    with lifecycle.claim(case.runtime, NAME):
        assert case.run() == [] and case.calls == [] and journal(case) is None
    assert case.run() == [f'{NAME}: relaunched']


@pytest.mark.parametrize('race', ['taken-down', 'relaunched', 'held'])
def test_a_change_between_the_readings_wins_and_charges_nothing(case, monkeypatch, race):
    seat, launch, _ = case.lose()
    readings = []
    real_candidate, real_holds = crew_exit._candidate, crew_exit.holds

    def candidate(target):
        readings.append('candidate')
        if len(readings) == 2:  # under the claim, as a deliberate act that finished first leaves it
            if race == 'taken-down':
                (target.trusted / 'launch.json').unlink()
            elif race == 'relaunched':
                seatmod.Launched('%9', 7777, moment(), 'fake', None, ['qd-fakeharness'], 'synthetic',
                                 harness='fake', start='7777').write(target.trusted / 'launch.json')
        return real_candidate(target)

    def holds(target):
        held = race == 'held' and readings.count('candidate') == 2
        return f'{target.name} stays down: synthetic' if held else real_holds(target)

    monkeypatch.setattr(crew_exit, '_candidate', candidate)
    monkeypatch.setattr(crew_exit, 'holds', holds)
    assert case.run() == [] and case.calls == [] and journal(case) is None


def test_a_malformed_journal_holds_and_is_named(case):
    case.lose()
    crew_exit.path(case.runtime, NAME).parent.mkdir(parents=True, exist_ok=True)
    crew_exit.path(case.runtime, NAME).write_text('{"format": 1, "state": "nonsense"}\n')
    outcome, = case.run()
    assert 'crew exit recovery journal unreadable' in outcome and case.calls == []


@pytest.mark.parametrize('broken', ['seat-exit', 'journal', 'alarm'])
def test_one_seats_malformed_reading_never_keeps_another_from_its_recovery(case, broken):
    other, _, _ = case.lose('captain')
    if broken == 'seat-exit':
        (other.trusted / seat_exit.FILE).write_text('{not json\n')
    elif broken == 'journal':
        crew_exit.path(case.runtime, 'captain').parent.mkdir(parents=True, exist_ok=True)
        crew_exit.path(case.runtime, 'captain').write_text('{not json\n')
    else:
        alarms.path(case.runtime, 'captain', seat_exit.CHANNEL).write_text('{not json\n')
    case.lose()
    done = case.run('captain', NAME)
    assert f'{NAME}: relaunched' in done and [name for name, *_ in case.calls] == [NAME]


@pytest.mark.parametrize('evidence', ['none', 'other-launch', 'unpublished'])
def test_no_attempt_without_a_published_alarm_for_this_launch(case, evidence):
    _, launch, row = case.lose(alarmed=evidence != 'none')
    if evidence == 'other-launch':
        case.alarm(NAME, ['%1', 1, '1', moment(-90)])
    elif evidence == 'unpublished':
        case.alarm(NAME, row['identity'], published=False)
    assert case.run() == [] and case.calls == [] and journal(case) is None
    case.alarm(NAME, row['identity'])
    assert case.run() == [f'{NAME}: relaunched']


def test_a_live_pane_of_the_launch_contradicts_the_loss_at_the_effect(case):
    _, launch, _ = case.lose()
    from quarterdeck.tmux import Pane
    case.panes[NAME] = Pane(launch.pane, 'Crew', NAME, launch.pid, 80, 24, False, False, None)
    assert case.run() == [] and case.calls == [] and journal(case) is None
    case.panes[NAME] = Pane(launch.pane, 'Crew', NAME, launch.pid, 80, 24, False, True, 1)  # dead: a retained window
    assert case.run() == [f'{NAME}: relaunched']


def test_an_unreadable_pane_contradicts_the_loss_too(case, monkeypatch):
    case.lose()
    monkeypatch.setattr(seatmod.Seat, 'pane', lambda self: (_ for _ in ()).throw(OSError('synthetic')))
    assert case.run() == [] and case.calls == [] and journal(case) is None


def test_a_server_taken_over_between_the_readings_charges_nothing(case, monkeypatch):
    case.lose()
    readings = []

    def owns(service):
        readings.append(True)
        return None if len(readings) == 1 else 'the ship server socket is gone'
    monkeypatch.setattr(crew_exit, 'server_owns', owns)
    assert case.run() == [] and case.calls == [] and journal(case) is None and len(readings) == 2


@pytest.mark.parametrize('kind', ['server-recovery', 'exit-recovery'])
def test_an_interrupted_exit_recovery_choice_defers_like_a_server_one(case, monkeypatch, kind):
    from quarterdeck import post_dir
    monkeypatch.setattr(post_dir, 'mode', lambda path: 0o600)
    monkeypatch.setattr(relaunch_intent, 'read', lambda runtime, name, seats: dict(
        kind=kind, phase='started', destination=dict(pool='fake', harness='fake')))
    assert relaunch_intent.pending_server_choice(case.ship, NAME) is True


# -- the record-size renewal's handoff ------------------------------------------------------------------------------

def _handoff(case, **fields):
    data = dict(version=1, seat=NAME, phase='done', reason='synthetic', callers=[], order=None, restart=False,
                launch=None, record=None)
    data.update(fields)
    fresh_handoff.folder(case.runtime).mkdir(parents=True, exist_ok=True)
    fresh_handoff.path(case.runtime, NAME).write_text(json.dumps(data) + '\n')


CLAIM = dict(handoff='ord-synthetic', by='the automatic fresh start', at='2026-01-01T00:00:00+00:00')
RENEWAL = dict(handoff='ord-synthetic', digest='0' * 64, proved=False, seq=1)


@pytest.mark.parametrize('fields, held', [
    (dict(phase='starting'), True),
    (dict(phase='starting', claim=CLAIM), True),
    (dict(phase='failed', claim=CLAIM), True),
    (dict(phase='superseded', claim=CLAIM), True),
    (dict(phase='superseded', renewal=RENEWAL), True),
    (dict(phase='superseded'), False),
    (dict(phase='done', claim=CLAIM), False),
    (dict(phase='done'), False),
    (dict(phase='nonsense'), True),  # unreadable: holds
])
def test_a_size_renewal_claim_or_undecided_renewal_holds_the_seat(case, fields, held):
    case.lose()
    _handoff(case, **fields)
    if held:
        assert case.run() == [f'{NAME}: waiting'] and case.calls == []
    else:
        assert case.run() == [f'{NAME}: relaunched']


def test_the_relaunch_runs_through_the_ordinary_relaunch_section(case, monkeypatch):
    case.lose()
    kinds = []
    real = relaunch_intent.section

    def section(service, seat, kind, **kwargs):
        kinds.append((kind, kwargs.get('resume')))
        return real(service, seat, kind, **kwargs)
    monkeypatch.setattr(relaunch_intent, 'section', section)
    case.run()
    assert kinds == [(crew_exit.KIND, True)] and crew_exit.KIND in relaunch_intent.KINDS


# -- the one alarm ----------------------------------------------------------------------------------------------------

@pytest.fixture
def alarm(case, monkeypatch):
    """The service's own alarm path, on a real Service over the same ship and socket."""
    from quarterdeck import service as servicemod
    svc = servicemod.Service(case.ship, case.server)
    svc._up = lambda name: name == 'sentry'
    monkeypatch.setattr(seatmod.Seat, 'pane', lambda self: None)  # the window is gone: no pane to read
    case.service = svc
    case.store = svc.store
    yield case
    svc.ledger.close()


def _observe(case, name=NAME):
    seat = case.seat(name)
    seat_exit.observe(case.service, seat)
    return alarms.load(case.runtime, name, seat_exit.CHANNEL)


@pytest.mark.parametrize('with_order', [False, True])
def test_a_crew_loss_raises_one_alarm_bound_to_its_identity_with_or_without_an_order(alarm, with_order):
    seat, launch, _ = alarm.lose(logged=False, alarmed=False)
    (seat.trusted / seat_exit.FILE).unlink()  # observed fresh, as the service's pass does
    if with_order:
        alarm.store.new('order', 'captain', NAME, 'carried work')
    saved = _observe(alarm)
    assert saved['key'] == seat_exit._identity(launch)
    assert saved['body'] == crew_exit.words(seat, seat_exit._saved(seat), None)
    first = alarm.reports()
    assert len(first) == 1 and 'ended unexpectedly' in first[0]
    _observe(alarm)
    assert alarm.reports() == first, 'one alarm for the identity, never a second'


def test_a_whole_server_loss_keeps_the_open_order_route(alarm):
    seat, launch, _ = alarm.lose(logged=False, alarmed=False)
    (seat.trusted / seat_exit.FILE).unlink()
    alarm.server.close()
    assert _observe(alarm)['key'] is None and alarm.reports() == [], 'no order: server_recovery says it'


def test_a_raised_crew_alarm_is_kept_when_the_server_reading_changes(alarm):
    seat, launch, _ = alarm.lose(logged=False, alarmed=False)
    (seat.trusted / seat_exit.FILE).unlink()
    assert _observe(alarm)['key'] == seat_exit._identity(launch)
    alarm.server.close()
    assert _observe(alarm)['key'] == seat_exit._identity(launch) and len(alarm.reports()) == 1


def test_a_hand_keeps_its_open_order_route(alarm, monkeypatch):
    seat, launch, _ = alarm.lose(logged=False, alarmed=False)
    (seat.trusted / seat_exit.FILE).unlink()
    monkeypatch.setattr(crew_exit, 'scope', lambda target: False)
    assert _observe(alarm)['key'] is None and alarm.reports() == []


def test_the_second_loss_alarm_says_the_stop(alarm):
    alarm.lose()
    alarm.run()
    seat = alarm.seat()
    successor = seat.launched()
    alarm.ended.add((successor.pid, successor.start))
    alarm.upped.discard(NAME)
    saved = _observe(alarm)
    assert saved['key'] == seat_exit._identity(successor) and 'ended again within ten minutes' in saved['body']


# -- the vanished window --------------------------------------------------------------------------------------------

@pytest.mark.parametrize('evidence, shown', [('unplanned', True), ('intentional', False), ('other-launch', False),
                                             ('planned', False), ('uncertain', False), ('unreadable', False),
                                             ('none', False), ('not-crew', False)])
def test_a_vanished_window_shows_only_on_affirmative_unplanned_loss_of_the_same_launch(case, monkeypatch, evidence,
                                                                                         shown):
    seat, launch, row = case.lose(intentional=evidence == 'intentional', died=moment())
    if evidence == 'not-crew':
        seat.spec = shipmod.replace(seat.spec, role='hand')  # every other seat is as before
    if evidence == 'other-launch':
        row['identity'] = ['%1', 1, '1', moment(-90)]
        (seat.trusted / seat_exit.FILE).write_text(json.dumps(row) + '\n')
    elif evidence in ('planned', 'uncertain'):
        monkeypatch.setattr(seat_exit, '_planned', lambda *a: True if evidence == 'planned' else None)
    elif evidence == 'unreadable':
        (seat.trusted / seat_exit.FILE).write_text('{not json\n')
    elif evidence == 'none':
        (seat.trusted / seat_exit.FILE).unlink()
    found = watch._unplanned_exit(seat, launch)
    assert (found is not None) is shown
    if shown:
        assert found[0] == datetime.fromisoformat(row['died']) and found[1] is None
