"""Generated observations of the closed-door bound (door_wait). The ship, its service, post and alarm journal are real;
the clock, the door's readings and which seat is up are stand-ins. Nothing is typed, woken or restarted."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, door_wait as dw, post, service, service_wait
from quarterdeck.door import CAPTURE_BUSY, Reading
from quarterdeck.seat import Seat

T0 = datetime(2026, 12, 23, 18, 10, tzinfo=timezone.utc)
UNKNOWN_ACTIVITY = Reading(False, 'current activity unknown', 'time')
BLANK = Reading(False, 'blank screen, the program is starting or drawing', 'time')
STARTING = Reading(False, 'starting, waiting for the input box', 'time')
OPEN = Reading(True, working=False)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


@pytest.fixture
def yard(drydock, monkeypatch):
    path = drydock / 'ship.toml'
    path.write_text(path.read_text() + """
[seats.sentry]
session = "crew"
role = "systems"
harness = "fake"
pool = "fake"
model = "fake-1"
""")
    from quarterdeck import ship as shipmod
    ship = shipmod.load(drydock)
    tmux = SimpleNamespace(pane=lambda pane: None)
    svc = service.Service(ship, tmux)
    y = SimpleNamespace(ship=ship, svc=svc, deferred=[], clock=[T0], up={'sentry'})
    monkeypatch.setattr(service_wait, 'defer', lambda service, at=None: y.deferred.append(at))
    monkeypatch.setattr(post, 'now', lambda: y.clock[0])
    monkeypatch.setattr(alarms, 'now', lambda: y.clock[0])
    for name in ('worker-1', 'desk', 'sentry', 'captain'):
        seat = Seat(ship, ship.seat(name), tmux)
        seat.folder.mkdir(parents=True, exist_ok=True)
        seat.trusted.mkdir(parents=True, exist_ok=True)

    def bind(svc):
        svc._up = lambda name: name in y.up
    bind(svc)
    y.bind = bind
    y.seat = lambda name='worker-1': Seat(ship, ship.seat(name), tmux)

    def send(seconds, name='worker-1'):
        y.clock[0] = at(seconds)
        return y.svc.store.new('question', 'captain', name, 'Synthetic private words 4b1e')

    def step(seconds, reading, waiting, *, complete=True, busy=False, name='worker-1'):
        y.clock[0] = at(seconds)
        dw.step(y.svc, y.seat(name), reading, waiting, complete=complete, busy=busy)

    def reports():
        return sorted((m.to, m.body) for m in y.svc.store.all()
                      if m.sender == 'ship' and m.body.startswith(dw.PREFIX))

    def journal(name='worker-1'):
        return alarms.load(ship.runtime, name, dw.CHANNEL)

    y.send, y.step, y.reports, y.journal = send, step, reports, journal
    yield y
    y.svc.ledger.close()


# -- the reading -------------------------------------------------------------------------------------------------------

WAITING = [SimpleNamespace(at=T0)]


@pytest.mark.parametrize('reading, waiting, complete, busy, expected', [
    (UNKNOWN_ACTIVITY, WAITING, True, False, dw.KEY),
    (BLANK, WAITING, True, False, dw.KEY),
    (STARTING, WAITING, False, False, dw.KEY),  # what waits is read; completeness only matters for an empty list
    (Reading(False, "starting, waiting for the program's startup choice", 'time'), WAITING, True, False, dw.KEY),
    (OPEN, WAITING, True, False, None),
    (Reading(True, working=True), WAITING, True, False, None),
    (UNKNOWN_ACTIVITY, [], True, False, None),
    (UNKNOWN_ACTIVITY, [], False, False, alarms.UNKNOWN),
    (None, [], True, False, None),  # a proved empty queue clears whether or not the door was read
    (Reading(False, CAPTURE_BUSY, 'time'), [], True, True, None),
    (None, [], False, False, alarms.UNKNOWN),
    (Reading(False, CAPTURE_BUSY, 'time'), [], False, True, alarms.UNKNOWN),
    (OPEN, [], False, False, None),  # an incomplete empty list, but the door read open
    (Reading(False, CAPTURE_BUSY, 'time'), WAITING, True, True, alarms.UNKNOWN),
    (UNKNOWN_ACTIVITY, WAITING, True, True, alarms.UNKNOWN),
    (None, WAITING, True, False, alarms.UNKNOWN),
    (Reading(False, 'working, program does not queue', 'time', working=True), WAITING, True, False, alarms.UNKNOWN),
    (Reading(False, 'text in the box', 'needs a human'), WAITING, True, False, alarms.UNKNOWN),
    (Reading(False, 'no program in the pane', 'qd up'), WAITING, True, False, alarms.UNKNOWN),
    (Reading(False, 'synthetic wall', 'quota reset or another pool'), WAITING, True, False, alarms.UNKNOWN),
    (Reading(False, 'synthetic question', 'dismissable'), WAITING, True, False, alarms.UNKNOWN),
], ids=['activity-unknown', 'blank', 'starting-incomplete', 'startup-choice', 'open', 'open-working', 'none-waiting',
        'none-waiting-incomplete', 'none-waiting-door-not-read', 'none-waiting-busy', 'incomplete-door-not-read',
        'incomplete-busy', 'incomplete-open', 'capture-busy', 'busy-flag', 'door-not-read', 'working-no-queue',
        'needs-a-human', 'no-program', 'pool-walled', 'dismissable'])
def test_only_a_time_reason_with_mail_waiting_stands_and_only_an_observed_clear_clears(reading, waiting, complete,
                                                                                         busy, expected):
    found = dw.classify(reading, waiting, complete, busy=busy)
    assert found is expected if expected is alarms.UNKNOWN or expected is None else found == expected


def test_the_words_name_the_seat_the_reason_the_count_and_the_oldest_age():
    waiting = [SimpleNamespace(at=at(0)), SimpleNamespace(at=at(300))]
    words = dw.words('worker-1', 'current activity unknown', waiting, at(199 * 60 + 59))
    assert words == ('door closed: worker-1 over 15 minutes, for reasons that clear by time; '
                     'now current activity unknown; 2 messages waiting, the oldest 199 minutes old')
    assert dw.words('w', 'blank screen', waiting[:1], at(60)).endswith('1 message waiting, the oldest 1 minute old')
    assert dw.words('w', 'x', [SimpleNamespace(at=datetime(2026, 1, 1))], at(0)).endswith('the oldest of unknown age')


# -- the bound ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('seconds, told', [(0, False), (1, False), (600, False), (899, False), (900, True),
                                           (901, True), (3600, True)])
def test_it_fires_at_the_bound_and_not_before(yard, seconds, told):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(seconds, UNKNOWN_ACTIVITY, [message])
    found = dict(yard.reports())
    # Told at its first pass past the bound; one that comes past the escalation as well tells the desk with it.
    assert sorted(found) == (['desk', 'sentry'] if seconds >= 1500 else ['sentry'] if told else [])
    if told:
        body = found['sentry']
        assert 'worker-1' in body and 'current activity unknown' in body and '1 message waiting' in body
        assert f'the oldest {seconds // 60} minutes old' in body
        assert 'Synthetic private words' not in body and message.id not in body and message.short not in body
    else:
        assert yard.deferred and yard.deferred[-1] is not None  # woken at the bound, not on a clock tick


def test_once_told_it_files_nothing_more_while_it_stands(yard):
    message = yard.send(0)
    for seconds in (0, 450, 900, 901, 960, 1200, 1499):
        yard.step(seconds, UNKNOWN_ACTIVITY, [message, *([yard.send(seconds)] if seconds == 960 else [])])
    assert len(yard.reports()) == 1


def test_before_the_bound_a_pass_takes_no_post_admission_and_writes_nothing(yard, monkeypatch):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])  # the first observation is saved, under the seat's admission
    journal = alarms.path(yard.ship.runtime, 'worker-1', dw.CHANNEL)
    saved, taken = journal.read_bytes(), []
    real = post.admission

    def admission(runtime, seat, **kw):
        taken.append(seat)
        return real(runtime, seat, **kw)
    monkeypatch.setattr(post, 'admission', admission)
    for seconds in (1, 300, 899):
        yard.step(seconds, BLANK, [message])
    assert taken == [] and journal.read_bytes() == saved and yard.deferred[-1] is not None
    yard.step(900, BLANK, [message])
    assert 'worker-1' in taken and len(yard.reports()) == 1


def test_a_reason_that_clears_before_the_bound_raises_nothing(yard):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(899, OPEN, [message])
    assert yard.journal()['key'] is None
    for seconds in (900, 1000, 1798):
        yard.step(seconds, UNKNOWN_ACTIVITY, [message])
    assert yard.reports() == []  # the clock started over at 900: 1798 is 898 seconds in
    yard.step(1800, UNKNOWN_ACTIVITY, [message])
    assert len(yard.reports()) == 1


def test_nothing_waiting_is_a_clear_only_from_a_complete_reading(yard):
    message = yard.send(0)
    yard.step(0, BLANK, [message])
    yard.step(300, BLANK, [], complete=False)  # unknown: the clock runs on
    yard.step(900, BLANK, [message])
    assert len(yard.reports()) == 1
    yard.step(901, BLANK, [], complete=True)  # proved: nothing waits
    assert yard.journal()['key'] is None


@pytest.mark.parametrize('unread', [(None, False), (Reading(False, CAPTURE_BUSY, 'time'), True)],
                         ids=['door-not-read', 'capture-busy'])
def test_a_proved_empty_queue_clears_without_a_door_reading_and_a_new_wait_starts_from_zero(yard, unread):
    reading, busy = unread
    first = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [first])
    yard.step(600, reading, [], complete=True, busy=busy)  # delivered meanwhile: nothing waits, proved
    assert yard.journal()['key'] is None
    later = yard.send(700)
    yard.step(700, UNKNOWN_ACTIVITY, [later])
    yard.step(900, UNKNOWN_ACTIVITY, [later])  # 900 s after the first wait began, but 200 s into this one
    yard.step(1599, BLANK, [later])
    assert yard.reports() == []
    yard.step(1600, BLANK, [later])
    (to, body), = yard.reports()
    assert to == 'sentry' and 'the oldest 15 minutes old' in body


@pytest.mark.parametrize('unread', [(None, False), (Reading(False, CAPTURE_BUSY, 'time'), True)],
                         ids=['door-not-read', 'capture-busy'])
def test_an_incomplete_empty_reading_without_an_open_door_clears_nothing(yard, unread):
    reading, busy = unread
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(600, reading, [], complete=False, busy=busy)
    assert yard.journal()['key'] == dw.KEY
    yard.step(900, UNKNOWN_ACTIVITY, [message])
    assert len(yard.reports()) == 1  # the time counted on


def test_flipping_between_time_reasons_does_not_restart_the_clock(yard):
    message = yard.send(0)
    readings = [UNKNOWN_ACTIVITY, BLANK, STARTING]
    for tick, seconds in enumerate(range(0, 900, 60)):
        yard.step(seconds, readings[tick % 3], [message])
    assert yard.reports() == []
    yard.step(900, BLANK, [message])
    (to, body), = yard.reports()
    assert to == 'sentry' and '; now blank screen, the program is starting or drawing;' in body  # the reason standing


@pytest.mark.parametrize('between', [
    (None, False), (Reading(False, CAPTURE_BUSY, 'time'), True),
    (Reading(False, 'text in the box', 'needs a human'), False),
    (Reading(False, 'working, program does not queue', 'time', working=True), False)],
    ids=['door-not-read', 'capture-busy', 'needs-a-human', 'working'])
def test_an_unknown_reading_neither_clears_nor_restarts(yard, between):
    reading, busy = between
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    for seconds in (300, 600, 900, 1000):
        yard.step(seconds, reading, [message], busy=busy)
    assert yard.reports() == [] and yard.journal()['key'] == dw.KEY  # unknown files nothing, even past the bound
    yard.step(1001, UNKNOWN_ACTIVITY, [message])
    assert len(yard.reports()) == 1  # its time counted: the door was never seen open


def test_after_a_clear_it_rearms_and_tells_again(yard):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(900, UNKNOWN_ACTIVITY, [message])
    assert len(yard.reports()) == 1
    yard.step(1000, OPEN, [message])
    assert yard.journal()['key'] is None
    yard.step(1100, BLANK, [message])
    yard.step(1999, BLANK, [message])
    assert len(yard.reports()) == 1
    yard.step(2000, BLANK, [message])
    found = yard.reports()
    assert len(found) == 2 and sum('now blank screen' in body for _, body in found) == 1


def test_a_later_reason_change_keeps_the_clock_and_the_words_follow_in_a_later_report(yard):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(900, UNKNOWN_ACTIVITY, [message])
    first = yard.journal()['first_at']
    yard.step(1000, BLANK, [message])
    assert yard.journal()['first_at'] == first and len(yard.reports()) == 1  # no restart, nothing new filed
    yard.step(1500, BLANK, [message])  # untaken past the escalation: the desk is told, in the words of now
    found = dict(yard.reports())
    assert set(found) == {'sentry', 'desk'}
    assert 'now current activity unknown' in found['sentry']  # a filed report is never rewritten
    assert 'now blank screen' in found['desk'] and 'the oldest 25 minutes old' in found['desk']


def test_a_restart_keeps_the_clock(yard):
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(500, UNKNOWN_ACTIVITY, [message])
    old = yard.svc
    yard.svc = service.Service(yard.ship, SimpleNamespace(pane=lambda pane: None))  # a new service, same files
    old.ledger.close()
    yard.bind(yard.svc)
    yard.step(899, BLANK, [message])
    assert yard.reports() == []
    yard.step(900, BLANK, [message])
    assert len(yard.reports()) == 1


def test_no_systems_seat_up_tells_the_desk_as_the_doors_own_alarm_does(yard):
    yard.up.clear()
    message = yard.send(0)
    yard.step(0, UNKNOWN_ACTIVITY, [message])
    yard.step(900, UNKNOWN_ACTIVITY, [message])
    assert [to for to, _ in yard.reports()] == ['desk']


def test_a_persons_seat_is_not_read_here(yard):
    message = yard.send(0, name='desk')
    for seconds in (0, 900, 2000):
        yard.step(seconds, UNKNOWN_ACTIVITY, [message], name='desk')
    assert yard.reports() == [] and yard.journal('desk')['key'] is None
    assert not alarms.path(yard.ship.runtime, 'desk', dw.CHANNEL).exists()


def test_the_journal_is_service_owned_and_a_named_status_input(yard):
    from quarterdeck import compaction, service_status, trusted_files
    runtime = yard.ship.runtime
    assert alarms.path(runtime, 'worker-1', dw.CHANNEL) == compaction.path(runtime, 'worker-1').with_name(
        alarms.DOOR_WAIT_FILE)
    assert alarms.DOOR_WAIT_FILE not in trusted_files.MOVED and alarms.DOOR_WAIT_FILE not in alarms.FILES.values()
    assert alarms.DOOR_WAIT_FILE in service_status.TRUSTED_ALARM_OR_HOLD_INPUTS


# -- the service's hook ------------------------------------------------------------------------------------------------

def test_the_hook_is_the_crew_delivery_pass_and_never_stops_it(yard, monkeypatch):
    calls, logged = [], []
    monkeypatch.setattr(dw, 'step', lambda service, seat, reading, waiting, **kw: calls.append((reading, waiting, kw)))
    monkeypatch.setattr(yard.svc, 'log', lambda *a, **kw: logged.append((a, kw)))
    seat = yard.seat()
    service.Service.door_wait(yard.svc, seat, UNKNOWN_ACTIVITY, ['m'], busy=True)
    (reading, waiting, kw), = calls
    assert reading is UNKNOWN_ACTIVITY and waiting == ['m'] and kw['busy'] is True and type(kw['complete']) is bool

    def fail(error):
        def step(*a, **kw):
            raise error
        return step
    monkeypatch.setattr(dw, 'step', fail(alarms.JournalError('unreadable')))
    service.Service.door_wait(yard.svc, seat, UNKNOWN_ACTIVITY, ['m'], busy=False)
    monkeypatch.setattr(dw, 'step', fail(RuntimeError('synthetic')))
    service.Service.door_wait(yard.svc, seat, UNKNOWN_ACTIVITY, ['m'], busy=False)
    assert [(a[0], kw['step'], kw.get('reason'), kw.get('error')) for a, kw in logged] == [
        ('held', 'door-wait', 'alarm journal unreadable; reports held', None),
        ('error', 'door-wait', None, 'RuntimeError')]


def test_needs_human_hands_its_own_door_reading_to_the_bound_only_from_the_delivery_pass(monkeypatch):
    from quarterdeck import (auth_failure, box_text_frames, pending, program_rollout, signed_out, turn_failure,
                             unconfirmed_alert)
    w = SimpleNamespace(door=UNKNOWN_ACTIVITY, busy=False, calls=[], notified=[], deferred=0)

    class FakeDoor:
        def __init__(self, seat):
            self.capture_failed = self.capture_busy = False

        def human_obstruction(self):
            self.capture_failed = self.capture_busy = w.busy
            return w.door, None

    monkeypatch.setattr(service, 'Door', FakeDoor)
    monkeypatch.setattr(program_rollout, 'fresh_start_hold', lambda seat: None)
    monkeypatch.setattr(turn_failure, 'error_hold', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'status', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'waiting', lambda authentication: False)
    monkeypatch.setattr(pending, 'detached', lambda seat: {})
    monkeypatch.setattr(unconfirmed_alert, 'step', lambda service, seat, detached: None)
    monkeypatch.setattr(signed_out, 'observe', lambda service, seat, why: None)
    monkeypatch.setattr(box_text_frames, 'keep', lambda *a: None)
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **kw: w.notified.append(key))
    monkeypatch.setattr(service_wait, 'defer', lambda service, **kw: setattr(w, 'deferred', w.deferred + 1))
    monkeypatch.setattr(service.Service, 'door_wait',
                        lambda self, seat, reading, waiting, *, busy: w.calls.append((reading, waiting, busy)))
    svc = SimpleNamespace(told={}, store=None, attempts=None, alarm_recipients=lambda seat, reason: ['sentry'])
    seat = SimpleNamespace(name='worker-1', session=SimpleNamespace(human=False), harness=SimpleNamespace(name='fake'),
                           ship=SimpleNamespace())

    service.Service.needs_human(svc, seat)  # any other caller: the bound is not observed
    assert w.calls == [] and w.notified == [None]
    service.Service.needs_human(svc, seat, waiting=['m'])
    assert w.calls == [(UNKNOWN_ACTIVITY, ['m'], False)] and w.notified == [None, None]  # the door's own alarm as ever
    w.busy, w.door = True, Reading(False, CAPTURE_BUSY, 'time')
    service.Service.needs_human(svc, seat, waiting=['m'])
    assert w.calls[-1] == (w.door, ['m'], True) and w.notified == [None, None]  # a busy capture still returns early
    monkeypatch.setattr(turn_failure, 'error_hold', lambda seat: 'synthetic error hold')
    service.Service.needs_human(svc, seat, waiting=['m'])
    assert w.calls[-1] == (None, ['m'], False)  # a hold that comes first: the door is not read, so unknown


def test_the_crew_delivery_pass_is_the_one_caller_that_hands_its_waiting_list():
    import inspect
    source = inspect.getsource(service.Service.deliveries)
    assert source.count('self.needs_human(seat, waiting=waiting)') == 1
    assert inspect.getsource(service).count('waiting=waiting)') == 1


def test_the_service_pass_tells_at_the_bound_with_no_new_wait_logged_and_nothing_arriving(yard, monkeypatch):
    """Through the crew delivery pass itself, as on the day that asked for this case: each message's wait is logged
    once, when it is first withheld; the door stays closed for a reason that clears by time; nothing new arrives and
    no further wait is logged; and the bound still tells the systems seat once, on an ordinary pass."""
    from quarterdeck import (auth_failure, box_text_frames, delivery_hold, delivery_wait, pending, program_rollout,
                             seat_exit, signed_out, turn_failure, unconfirmed_alert)
    frame = 'a generated closed frame'

    class FakeDoor:  # the same closed screen on every pass: nothing changes, so no withheld message is due again
        def __init__(self, seat):
            self.capture_failed = self.capture_busy = False

        def human_obstruction(self):
            return UNKNOWN_ACTIVITY, None

        def screen(self):
            return SimpleNamespace(text=frame)

    seat, logged, delivered = yard.seat(), [], []

    def withhold(seat, pending):  # the door's withholding, as the delivery records it
        for message in pending:
            delivered.append(message.id)
            yard.svc.withheld[(message.id, seat.name)] = frame
            delivery_wait.note(yard.svc, seat.name, message, 'activity unknown')

    monkeypatch.setattr(service, 'seats', lambda *a: [seat])
    monkeypatch.setattr(service, 'Door', FakeDoor)
    monkeypatch.setattr(Seat, 'is_up', property(lambda self: True))  # the seat is up, so the door is what holds it
    monkeypatch.setattr(yard.svc, 'deliver', withhold)
    monkeypatch.setattr(yard.svc, 'log', lambda event, *a, **fields: logged.append((event, fields.get('seat'))))
    monkeypatch.setattr(seat_exit, 'observe', lambda service, seat: None)
    monkeypatch.setattr(delivery_hold, 'settle_expiry', lambda service, name: None)
    monkeypatch.setattr(program_rollout, 'launch_held', lambda seat, **kw: None)
    monkeypatch.setattr(program_rollout, 'fresh_start_hold', lambda seat: None)
    monkeypatch.setattr(turn_failure, 'error_hold', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'status', lambda seat: None)
    monkeypatch.setattr(auth_failure, 'waiting', lambda authentication: False)
    monkeypatch.setattr(pending, 'detached', lambda seat: {})
    monkeypatch.setattr(unconfirmed_alert, 'step', lambda service, seat, detached: None)
    monkeypatch.setattr(signed_out, 'observe', lambda service, seat, why: None)
    monkeypatch.setattr(box_text_frames, 'keep', lambda *a: None)

    def walk(seconds):
        yard.clock[0] = at(seconds)
        yard.deferred.clear()
        service.Service.deliveries(yard.svc)

    first = yard.send(0)
    walk(0)
    second = yard.send(30)
    walk(30)  # the second message's wait: the last one ever logged here
    waits = [entry for entry in logged if entry == ('delivery-wait', 'worker-1')]
    assert delivered == [first.id, second.id] and len(waits) == 2
    for seconds in (31, 120, 450, 899):  # nothing arrives, nothing is typed and no wait is logged again
        walk(seconds)
        assert yard.reports() == [] and any(due is not None for due in yard.deferred)  # woken at the bound
    walk(900)
    walk(960)
    walk(1200)
    (to, body), = yard.reports()
    assert to == 'sentry' and body.startswith(dw.PREFIX + 'worker-1 over 15 minutes')
    assert 'current activity unknown' in body and '2 messages waiting, the oldest 15 minutes old' in body
    assert delivered == [first.id, second.id] and [e for e in logged if e[0] == 'delivery-wait'] == waits
    assert {m.id for m in yard.svc.store.all() if m.sender == 'captain'} == {first.id, second.id}  # nothing arrived
