"""Generated observations of the hour alarm for a person's seat. The ship, its service, post and alarm journal are
real; the watch, the wake, the quiet fact and the clock are stand-ins. Nothing is typed, woken or restarted."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, human_wake, overdue_mail as om, person_quiet, post, service, service_wait
from quarterdeck import ship as shipmod
from quarterdeck.seat import Seat

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def at(minutes, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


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

[seats.writer]
session = "office"
role = "writer"
harness = "fake"
pool = "fake"
model = "fake-1"
""")
    ship = shipmod.load(drydock)
    tmux = SimpleNamespace(pane=lambda pane: None)
    svc = service.Service(ship, tmux)
    y = SimpleNamespace(ship=ship, svc=svc, armed={}, reasons={}, quiet={}, deferred=[], clock=[T0])
    monkeypatch.setattr(post, 'watch_reading', lambda runtime, name: post.WatchReading(y.armed.get(name, False)))
    monkeypatch.setattr(human_wake, 'status', lambda seat: y.reasons.get(seat.name))
    monkeypatch.setattr(person_quiet, 'fact', lambda seat: dict(at=y.quiet.get(seat.name), reason=None))
    monkeypatch.setattr(service_wait, 'defer', lambda service, at=None: y.deferred.append(at))
    monkeypatch.setattr(post, 'now', lambda: y.clock[0])
    for name in ('desk', 'writer', 'sentry'):
        seat = Seat(ship, ship.seat(name), tmux)
        seat.folder.mkdir(parents=True, exist_ok=True)
        seat.trusted.mkdir(parents=True, exist_ok=True)
    y.seat = lambda name: Seat(ship, ship.seat(name), tmux)

    def send(name, when, kind='question'):
        y.clock[0] = when
        return svc.store.new(kind, 'operator', name, 'Synthetic private words 7f3a')

    def deliver(message, name='desk'):
        svc.attempts.close(svc.attempts.open(message, name, None, None, None), 'watch')

    def step(name, when):
        y.clock[0] = when
        om.step(svc, y.seat(name), now=when)

    def notices():
        return sorted((m.to, m.body) for m in y.svc.store.all() if m.sender == 'ship' and m.body.startswith(om.PREFIX))

    y.send, y.deliver, y.step, y.notices = send, deliver, step, notices
    yield y
    svc.ledger.close()


def test_nothing_before_the_hour_and_both_told_at_it(yard):
    message = yard.send('desk', at(0))
    yard.step('desk', at(59, 59))
    assert yard.notices() == [] and yard.deferred and yard.deferred[-1] is not None
    yard.step('desk', at(60))
    told = yard.notices()
    assert [to for to, _ in told] == ['desk', 'sentry']  # the desk too, though it is the subject
    assert all('desk has a message waiting over an hour, since 2026-12-14 09:00 UTC' in body for _, body in told)
    assert all('Synthetic private words' not in body and message.id not in body and message.short not in body
               for _, body in told)


def test_a_restart_after_the_hour_reports_at_once_and_only_once(yard):
    yard.send('desk', at(0))
    yard.step('desk', at(90))  # first sight is long after the hour
    assert len(yard.notices()) == 2
    old = yard.svc
    yard.svc = service.Service(yard.ship, SimpleNamespace(pane=lambda pane: None))  # a new service, same files
    old.ledger.close()
    for minute in (91, 120, 400):
        om.step(yard.svc, yard.seat('desk'), now=at(minute))
    assert len(yard.notices()) == 2


def test_no_new_report_on_state_count_or_oldest_changing(yard):
    first = yard.send('desk', at(0))
    yard.step('desk', at(61))
    yard.send('desk', at(62))
    yard.reasons['desk'] = 'human wake held: record activity unknown (tools)'
    yard.step('desk', at(63))
    yard.armed['desk'] = True
    yard.step('desk', at(64))
    yard.deliver(first)  # the oldest is delivered; a younger one still waits
    yard.step('desk', at(65))
    assert len(yard.notices()) == 2


def test_clears_only_on_verified_catch_up_and_its_own_notices_never_hold_it(yard):
    message = yard.send('desk', at(0))
    yard.step('desk', at(61))
    assert len(yard.notices()) == 2  # one of them now waits for the desk itself
    yard.deliver(message)
    yard.step('desk', at(62))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] is None
    # After the clearing, the old notice still waits, and still does not count.
    yard.step('desk', at(200))
    assert len(yard.notices()) == 2
    fresh = yard.send('desk', at(201))
    yard.step('desk', at(261))
    assert len(yard.notices()) == 4
    assert fresh.id not in ' '.join(body for _, body in yard.notices())


def test_an_interrupted_filing_files_one_per_recipient_later(yard, monkeypatch):
    yard.send('desk', at(0))
    original = alarms.publish
    calls = []

    def cut(*args, **kwargs):
        calls.append(1)
        raise OSError('cut before publish')

    monkeypatch.setattr(alarms, 'publish', cut)
    with pytest.raises(OSError):
        yard.step('desk', at(61))
    assert yard.notices() == []
    words = om.status(yard.seat('desk'), yard.svc.store, yard.svc.attempts, now=at(61))
    assert 'notice prepared, not yet filed, for' in words and 'told' not in words
    monkeypatch.setattr(alarms, 'publish', original)
    yard.step('desk', at(62))
    yard.step('desk', at(63))
    assert [to for to, _ in yard.notices()] == ['desk', 'sentry']
    words = om.status(yard.seat('desk'), yard.svc.store, yard.svc.attempts, now=at(63))
    assert 'told desk, sentry' in words and 'prepared' not in words


def test_a_younger_message_is_never_called_an_hour_old(yard, monkeypatch):
    oldest = yard.send('desk', at(0))
    yard.send('desk', at(50))
    original = alarms.publish
    monkeypatch.setattr(alarms, 'publish', lambda *a, **k: (_ for _ in ()).throw(OSError('cut')))
    with pytest.raises(OSError):
        yard.step('desk', at(61))
    yard.deliver(oldest)  # the hour-old one is read before the unfinished notices are filed
    monkeypatch.setattr(alarms, 'publish', original)
    yard.step('desk', at(70))
    for _, body in yard.notices():
        assert 'had a message waiting over an hour; messages still wait, the oldest since 2026-12-14 09:50 UTC' in body
        assert 'has a message waiting over an hour' not in body
    words = om.status(yard.seat('desk'), yard.svc.store, yard.svc.attempts, now=at(70))
    assert 'had a message waiting over an hour' in words


@pytest.mark.parametrize('bad', [
    datetime(2026, 12, 14, 9, 0),  # no zone
    datetime.min.replace(tzinfo=timezone(timedelta(hours=1))),  # cannot be shown in UTC
])
def test_unreadable_or_unrepresentable_times_are_unknown_never_a_recovery(yard, monkeypatch, bad):
    message = yard.send('desk', at(0))
    yard.step('desk', at(61))
    for_seat = yard.svc.store.for_seat
    monkeypatch.setattr(yard.svc.store, 'for_seat', lambda name: [
        replace(m, at=bad) if m.id == message.id else m for m in for_seat(name)])
    yard.step('desk', at(62))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] == om.KEY  # not cleared
    words = om.status(yard.seat('desk'), yard.svc.store, yard.svc.attempts, now=at(62))
    assert 'overdue mail reading unknown' in words


def test_unknown_before_the_hour_files_nothing(yard, monkeypatch):
    yard.send('desk', at(0))
    monkeypatch.setattr(yard.svc.store, 'for_seat', lambda *a, **k: (_ for _ in ()).throw(OSError('x')))
    yard.step('desk', at(120))
    assert yard.notices() == []


@pytest.mark.parametrize('armed, reason, label', [
    (True, None, om.ARMED),
    (None, None, om.WATCH_UNKNOWN),
    (False, 'human wake held: record activity unknown (tools)', om.HELD),
    (False, human_wake.WAITING, om.UNARMED),
])
def test_the_three_states_and_unknown_are_named(yard, armed, reason, label):
    yard.armed['desk'], yard.reasons['desk'] = armed, reason
    yard.send('desk', at(0))
    yard.step('desk', at(61))
    assert all(f'; {label}; ' in body for _, body in yard.notices())


def test_the_desk_quiet_time_is_its_fact_or_unknown(yard):
    yard.quiet['desk'] = at(-30).isoformat()
    yard.send('writer', at(0))
    yard.step('writer', at(61))
    bodies = [body for _, body in yard.notices()]
    assert bodies and all(body.endswith('desk quiet since 2026-12-14 08:30 UTC') for body in bodies)
    assert sorted(to for to, _ in yard.notices()) == ['desk', 'sentry']  # an office seat: Systems and the desk


def test_unknown_quiet_is_said(yard):
    yard.send('desk', at(0))
    yard.step('desk', at(61))
    assert all(body.endswith('desk quiet unknown') for _, body in yard.notices())


def test_status_names_a_standing_alarm_and_an_unreadable_journal(yard):
    message = yard.send('desk', at(0))
    seat = yard.seat('desk')
    store, attempts = yard.svc.store, yard.svc.attempts
    assert om.status(seat, store, attempts, now=at(30)) is None
    yard.step('desk', at(61))
    assert om.status(seat, store, attempts, now=at(61)).startswith('desk has a message waiting over an hour')
    alarms.path(yard.ship.runtime, 'desk', om.CHANNEL).write_text('{')
    assert om.status(seat, store, attempts, now=at(62)) == 'desk: overdue mail alarm journal unreadable; reports held'


def test_a_delivery_only_view_is_left_alone_and_a_full_seat_still_logs_by_kind(yard, monkeypatch):
    logged, stepped = [], []
    monkeypatch.setattr(yard.svc, 'log', lambda event, **data: logged.append((event, data)))
    monkeypatch.setattr(om, 'step', lambda svc, seat: stepped.append(seat.name))
    view = SimpleNamespace(name='desk', session=SimpleNamespace(human=True))  # no trusted launch evidence
    service.Service.overdue_mail(yard.svc, view)
    assert stepped == [] and logged == []  # as seat_exit.observe leaves such a view: no step, no error
    full = yard.seat('desk')
    assert hasattr(full, 'trusted')
    service.Service.overdue_mail(yard.svc, full)
    assert stepped == ['desk']


def test_both_paths_reach_the_step_only_through_the_guarded_hook():
    import inspect
    source = inspect.getsource(service.Service.deliveries)
    held = source.index('if launch_held:')
    assert source.count('Service.overdue_mail(self, seat)') == 2 and 'overdue_mail.step(' not in source
    assert held < source.index('Service.overdue_mail(self, seat)', held)  # the held launch's, and the ordinary pass's


def test_the_service_hook_logs_by_kind_and_keeps_going(yard, monkeypatch):
    assert hasattr(yard.seat('desk'), 'trusted')  # a full seat: its genuine errors are logged
    logged = []
    monkeypatch.setattr(yard.svc, 'log', lambda event, **data: logged.append((event, data)))
    monkeypatch.setattr(om, 'step', lambda svc, seat: (_ for _ in ()).throw(ValueError('private words')))
    service.Service.overdue_mail(yard.svc, yard.seat('desk'))
    assert logged == [('error', dict(step='overdue-mail', seat='desk', error='ValueError'))]
    monkeypatch.setattr(om, 'step', lambda svc, seat: (_ for _ in ()).throw(alarms.JournalError('x')))
    service.Service.overdue_mail(yard.svc, yard.seat('desk'))
    assert logged[-1] == ('held', dict(step='overdue-mail', seat='desk', reason='alarm journal unreadable; reports held'))


def test_the_shared_wake_predicate_is_the_status_lines(yard):
    for reason in (None, '', human_wake.WAITING, 'human wake held: record activity unknown (tools)',
                   human_wake.RECORD_MISSING, 'human wake box not empty; untouched'):
        assert human_wake.held(None, reason) == bool(reason and (
            human_wake.action_required(None, reason) or reason in human_wake.RECORD_HOLDS
            or reason in human_wake.FAILURE_REASONS
            or reason.startswith(('human wake held', 'human wake box ', 'human wake pending metadata hold'))
            or reason.endswith(('human wake held', 'person must intervene', 'no waking input'))))


@pytest.mark.parametrize('fact', ['not a time', '2026-12-14T08:30:00', datetime.min.replace(
    tzinfo=timezone(timedelta(hours=1))).isoformat(), 12])
def test_a_malformed_or_unrepresentable_quiet_fact_is_unknown_and_files(yard, fact):
    yard.quiet['desk'] = fact
    yard.send('desk', at(0))
    yard.step('desk', at(61))
    bodies = [body for _, body in yard.notices()]
    assert len(bodies) == 2 and all(body.endswith('desk quiet unknown') for body in bodies)



@pytest.mark.parametrize('hidden', ['transition', 'hold'])
def test_a_delivery_selection_that_hides_mail_never_proves_catch_up(yard, monkeypatch, hidden):
    yard.send('desk', at(0))
    yard.step('desk', at(61))
    # A compaction transition returns nothing, and a delivery hold or an unsettled attempt filters ordinary mail.
    monkeypatch.setattr(yard.svc.attempts, 'undelivered', lambda *a, **k: [])
    yard.step('desk', at(62))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] == om.KEY
    assert len(yard.notices()) == 2


def test_an_unsettled_attempt_still_counts(yard):
    message = yard.send('desk', at(0))
    yard.svc.attempts.open(message, 'desk', None, None, None)  # opened, never settled
    yard.step('desk', at(61))
    assert len(yard.notices()) == 2


def test_an_incomplete_inventory_never_clears(yard, monkeypatch):
    message = yard.send('desk', at(0))
    yard.step('desk', at(61))
    yard.deliver(message)
    monkeypatch.setattr(yard.svc.store, 'inventory_complete', lambda: False)
    yard.step('desk', at(62))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] == om.KEY
    words = om.status(yard.seat('desk'), yard.svc.store, yard.svc.attempts, now=at(62))
    assert 'inventory is incomplete' in words
    monkeypatch.undo()
    yard.step('desk', at(63))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] is None


def test_a_read_whole_or_closed_message_is_settled(yard):
    question = yard.send('desk', at(0))
    yard.step('desk', at(61))
    yard.clock[0] = at(62)
    yard.svc.store.new('answer', 'desk', 'operator', 'Synthetic reply', re=question.id)  # its obligation is answered
    yard.step('desk', at(62))
    assert alarms.load(yard.ship.runtime, 'desk', om.CHANNEL)['key'] is None


def test_the_alarm_runs_on_a_held_launch_and_before_other_journals():
    import inspect
    source = inspect.getsource(service.Service.deliveries)
    held = source.index('if launch_held:')
    human = source.index('if seat.session.human:\n                        from . import alarms, human_wake')
    assert held < source.index('Service.overdue_mail(self, seat)', held) < source.index('continue  # an unproved', held)
    assert (source.index('Service.overdue_mail(self, seat)', human)
            < source.index('self.needs_human(seat)  # genuine alarms', human))


def test_an_unavailable_desk_quiet_reading_says_unknown(yard, monkeypatch):
    monkeypatch.setattr(person_quiet, 'fact', lambda seat: dict(at=None, reason='record unreadable'))
    yard.send('writer', at(0))
    yard.step('writer', at(61))
    assert all(body.endswith('desk quiet unknown') for _, body in yard.notices())
