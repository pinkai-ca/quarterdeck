"""Ordinary synthetic notification transitions; no delivery or native record actions."""

from dataclasses import replace
from datetime import datetime, timezone, timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, auth_failure, compaction_alert, post, service, ship as shipmod, unconfirmed_alert, watch
from quarterdeck.door import Reading
from quarterdeck.ship import ShipError


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


OLD = unconfirmed_alert.PREFIX + '; synthetic old submission (worker)'
OTHER = unconfirmed_alert.PREFIX + '; synthetic other submission (worker)'
UNKNOWN = 'pending delivery journal unreadable; never resent (worker)'
MENDABLE = 'synthetic mendable obstruction'
UNCERTAIN = 'paste/submit outcome uncertain; synthetic pending delivery'


@pytest.fixture
def alarm(tmp_path, monkeypatch):
    ship = SimpleNamespace(runtime=tmp_path / 'runtime', workspace=tmp_path,
                           seats={name: SimpleNamespace(name=name, role=role)
                                  for name, role in [('worker', 'worker'), ('desk', 'desk'),
                                                     ('systems', 'systems')]})
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    seat = SimpleNamespace(name='worker', ship=ship, session=SimpleNamespace(human=False),
                           trusted=trusted, spec=SimpleNamespace(harness='codex', pools=('pool',)),
                           harness=SimpleNamespace(reads_queue_error=False), launched=lambda: None,
                           pane=lambda: None)
    state = SimpleNamespace(detached=[OLD], door=None, up={'systems'}, counter=0,
                            when=datetime(2030, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(alarms, 'now', lambda: state.when)
    monkeypatch.setattr(auth_failure, 'status', lambda seat: None)

    def prepare(store, kind, sender, to, body, **fields):
        state.counter += 1
        return post.Message(f'rep-synthetic-noticeg{state.counter}', kind, sender, to,
                            datetime(2030, 1, 1, tzinfo=timezone.utc), body, **fields)

    monkeypatch.setattr(post.Store, 'prepare', prepare)
    monkeypatch.setattr(service.pending_delivery, 'detached', lambda seat: state.detached)
    monkeypatch.setattr(service, 'Door', lambda seat: SimpleNamespace(
        human_obstruction=lambda: (Reading(True), state.door)))

    def restart():
        actor = service.Service.__new__(service.Service)
        actor.runtime, actor.ship = ship.runtime, ship
        actor.store = post.Store(ship.runtime)
        actor.told, actor.alarmed = {}, {}
        actor._up = lambda name: name in state.up
        return actor

    state.seat, state.ship, state.restart = seat, ship, restart
    ship.session_of = lambda spec: seat.session
    state.actor = restart()
    return state


def notice(alarm):
    alarm.actor.needs_human(alarm.seat)
    marker = getattr(alarm, 'door_marker', unconfirmed_alert.PREFIX)
    return [message for message in alarm.actor.store.all() if marker in message.body and message.sender == post.SHIP]


def mendable(alarm, reason=MENDABLE):
    alarm.door_marker = alarm.door = reason
    alarm.detached = []


def reading_state(alarm):
    channel = 'human' if hasattr(alarm, 'door_marker') else 'detached'
    return alarms.load(alarm.ship.runtime, 'worker', channel)


def test_repeated_passes_restart_and_door_changes_keep_one_reading(alarm):
    first = notice(alarm)
    assert {message.to for message in first} == {'systems', 'desk'}
    path = unconfirmed_alert.path(alarm.ship.runtime, 'worker')
    before = path.stat()
    original = path.read_bytes()
    for obstruction in ['text in the box', None, 'login', None]:
        alarm.door = obstruction
        assert notice(alarm) == first
    alarm.actor = alarm.restart()
    assert notice(alarm) == first
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert all(message.re is None and message.sender == post.SHIP for message in first)


def test_new_recipient_gets_one_without_resending_to_returning_recipient(alarm):
    alarm.up.clear()
    assert [message.to for message in notice(alarm)] == ['desk']
    alarm.up.add('systems')
    first = notice(alarm)
    assert {message.to for message in first} == {'desk', 'systems'}
    alarm.up.clear()
    notice(alarm)
    alarm.actor = alarm.restart()
    alarm.up.add('systems')
    assert notice(alarm) == first


def test_changed_then_cleared_reading_rearms_even_after_restart(alarm):
    assert len(notice(alarm)) == 2
    alarm.detached = [OTHER]
    assert len(notice(alarm)) == 4
    alarm.actor = alarm.restart()
    assert len(notice(alarm)) == 4
    alarm.detached = []
    notice(alarm)
    alarm.actor = alarm.restart()
    alarm.detached = [OTHER]
    assert len(notice(alarm)) == 6


def test_unknown_evidence_does_not_clear_or_rearm(alarm):
    first = notice(alarm)
    alarm.detached = [UNKNOWN]
    notice(alarm)
    alarm.actor = alarm.restart()
    alarm.detached = [OLD]
    assert notice(alarm) == first


def test_masked_detached_reading_is_not_observed_or_cleared(alarm, monkeypatch):
    first = notice(alarm)
    alarm.door = 'login'
    monkeypatch.setattr(service.pending_delivery, 'detached', lambda seat: pytest.fail(
        'a door obstruction must retain the existing short-circuit'))
    assert notice(alarm) == first
    alarm.actor = alarm.restart()
    assert notice(alarm) == first
    monkeypatch.setattr(service.pending_delivery, 'detached', lambda seat: [OLD])
    alarm.door = None
    assert notice(alarm) == first


def test_initial_door_obstruction_keeps_existing_alarm_ownership(alarm, monkeypatch):
    alarm.door = 'login'
    monkeypatch.setattr(service.pending_delivery, 'detached', lambda seat: pytest.fail(
        'the existing door alarm must not read detached journals'))
    assert notice(alarm) == []
    assert {message.to for message in alarm.actor.store.all()} == {'systems'}
    assert not unconfirmed_alert.path(alarm.ship.runtime, 'worker').exists()


def test_reordering_and_duplicates_are_the_same_operational_reading(alarm):
    alarm.detached = [OLD, OTHER]
    first = notice(alarm)
    assert all(OLD in message.body and OTHER in message.body for message in first)
    alarm.actor = alarm.restart()
    alarm.detached = [OTHER, OLD, OTHER]
    assert notice(alarm) == first


@pytest.mark.parametrize('unfinished', [False, True])
def test_legacy_unconfirmed_reading_uses_current_words_and_preserves_exact_posts(alarm, unfinished):
    store = alarm.actor.store
    already = store.new('report', post.SHIP, 'desk', f'worker obstructed, {OLD}')
    plan = store.prepare('report', post.SHIP, 'systems', 'synthetic outdated words') if unfinished else None
    source = unconfirmed_alert.path(alarm.ship.runtime, 'worker')
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(dict(version=1, key=[OLD], reports=[already.to_json()] +
                                      ([plan.to_json()] if plan is not None else []))))
    published = store.dir / f'{already.id}.json'
    original = published.read_bytes()
    assert unconfirmed_alert.load(alarm.ship.runtime, 'worker')['body'] is None

    found = notice(alarm)
    assert len(found) == 2 and {report.to for report in found} == {'desk', 'systems'}
    systems = next(report for report in found if report.to == 'systems')
    assert systems.body == f'worker obstructed, {OLD}'
    if plan is not None:
        assert systems.id == plan.id
    assert published.read_bytes() == original
    assert not any('synthetic outdated words' in report.body for report in store.all())
    assert unconfirmed_alert.load(alarm.ship.runtime, 'worker')['body'] == systems.body
    alarm.actor = alarm.restart()
    assert notice(alarm) == found
    assert published.read_bytes() == original


@pytest.mark.parametrize('invalid', [
    {'version': True}, {'key': 'synthetic invalid key'}, {'reports': ['{}']},
    {'first_at': '2030-01-01T00:00:00'}, {'taken': []}, {'published': [1]}, {'escalations': None},
])
def test_legacy_body_exception_keeps_other_alarm_validation(alarm, invalid):
    source = unconfirmed_alert.path(alarm.ship.runtime, 'worker')
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(dict(dict(version=1, key=[OLD], reports=[]), **invalid)))
    with pytest.raises(ShipError):
        unconfirmed_alert.load(alarm.ship.runtime, 'worker')


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'down-human'])
def test_corrupt_alarm_isolated_in_real_delivery_pass_and_cleared(alarm, monkeypatch, human):
    actor, seat = alarm.actor, alarm.seat
    seat.session.human = human
    seat.is_up = not human
    peer = SimpleNamespace(**{**vars(seat), 'name': 'peer', 'is_up': True,
                              'session': SimpleNamespace(human=False)})
    actor.resolved_seats = lambda: [seat, peer]
    actor.attempts = post.Attempts(alarm.ship.runtime)
    actor.withheld, actor.wake_errors = {}, set()
    log, delivered = [], []
    actor.log = lambda event, **fields: log.append(dict(event=event, **fields))
    peer_reason = unconfirmed_alert.PREFIX + '; synthetic submission (peer)'
    state = {seat.name: [OLD], peer.name: [peer_reason]}
    monkeypatch.setattr(service.pending_delivery, 'detached', lambda subject: state[subject.name])

    def deliver(subject, messages):
        for message in messages:
            delivered.append((subject.name, message.id))
            attempt = actor.attempts.open(message, subject.name, '%1', 1, alarm.when.isoformat())
            actor.attempts.close(attempt, 'delivered')

    actor.deliver = deliver
    job = actor.store.new('order', 'operator', peer.name, 'Synthetic next seat delivery')
    journal = unconfirmed_alert.path(alarm.ship.runtime, seat.name)
    journal.parent.mkdir(parents=True)
    journal.write_text('{synthetic corrupt journal')

    actor.deliveries()
    actor.deliveries()
    assert delivered == [(peer.name, job.id)]
    reports = [message for message in actor.store.all() if message.kind == 'report']
    assert {report.to for report in reports} == {'systems', 'desk'}
    assert len(reports) == 2 and all(peer_reason in report.body for report in reports)
    assert journal.read_text() == '{synthetic corrupt journal'
    assert len([entry for entry in log if entry.get('seat') == seat.name]) == 1

    folder = alarm.ship.runtime.parent
    (folder / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    status_ship = shipmod.load(folder)
    facts = watch.facts(status_ship, None, login=[])
    assert len(facts.seat_holds) == 1
    hold = facts.seat_holds[0]
    assert hold.startswith('worker: deliveries held for this seat alone:')
    assert 'alarm journal unreadable' in hold and 'synthetic corrupt journal' not in hold
    assert facts.line().count(hold) == 1
    overflow = replace(facts, pending=['synthetic pending reason ' * 12]).line()
    assert 'qd status' in overflow and overflow.count(hold) == 1

    state[seat.name] = []
    journal.write_text(json.dumps(dict(version=1, key=None, reports=[])))
    actor.deliveries()
    cleared = watch.facts(status_ship, None, login=[])
    assert cleared.seat_holds == [] and hold not in cleared.line()
    assert [message for message in actor.store.all() if message.kind == 'report'] == reports


@pytest.mark.parametrize('published', [False, True])
def test_fixed_intents_recover_publication_interruption(alarm, monkeypatch, published):
    publish = compaction_alert.publish

    def interrupted(runtime, intent):
        if published:
            publish(runtime, intent)
        raise OSError('synthetic publication interruption')

    monkeypatch.setattr(compaction_alert, 'publish', interrupted)
    with pytest.raises(OSError, match='synthetic publication interruption'):
        notice(alarm)
    saved = unconfirmed_alert.load(alarm.ship.runtime, 'worker')
    assert len(saved['reports']) == 2
    fixed = sorted(post.Message.from_json(intent).id for intent in saved['reports'])
    monkeypatch.setattr(compaction_alert, 'publish', publish)
    alarm.actor = alarm.restart()
    recovered = notice(alarm)
    assert sorted(message.id for message in recovered) == fixed
    assert notice(alarm) == recovered


def test_committed_initial_notifications_are_not_published_from_the_file_after_a_clear(alarm, monkeypatch):
    """A cleared reading leaves its unpublished words only in the journal, which the seat's own jail can write:
    they are never published from it. (While the reading stands they are rebuilt and published: see
    test_fixed_intents_recover_publication_interruption.)"""
    publish = compaction_alert.publish
    monkeypatch.setattr(compaction_alert, 'publish', lambda *args: (_ for _ in ()).throw(
        OSError('synthetic publication interruption')))
    with pytest.raises(OSError):
        notice(alarm)
    monkeypatch.setattr(compaction_alert, 'publish', publish)
    alarm.actor = alarm.restart()
    alarm.detached = []
    assert notice(alarm) == []
    assert unconfirmed_alert.load(alarm.ship.runtime, 'worker')['key'] is None


def test_watch_keeps_standing_hold_after_notification_and_restart(alarm, monkeypatch):
    first = notice(alarm)
    alarm.actor = alarm.restart()
    assert notice(alarm) == first

    from quarterdeck import compaction, fleet_post, model_mismatch, structure_outcome, turn_failure
    monkeypatch.setattr(fleet_post, 'status', lambda *args, reports=None: [])

    monkeypatch.setattr(watch, 'seats', lambda *args: [alarm.seat])
    monkeypatch.setattr(watch, 'limit_state', lambda *args, panes=None: ([], [], []))
    monkeypatch.setattr(watch, 'Door', lambda seat: SimpleNamespace(
        human_obstruction=lambda: (Reading(True), None)))
    monkeypatch.setattr(turn_failure, 'obstruction', lambda *args: None)
    monkeypatch.setattr(compaction, 'status', lambda *args, **kwargs: None)
    monkeypatch.setattr(compaction_alert, 'unrouted', lambda *args: [])
    monkeypatch.setattr(model_mismatch, 'unrouted', lambda *args, **kwargs: [])
    monkeypatch.setattr(structure_outcome, 'waits', lambda *args: [])
    monkeypatch.setattr(watch, 'ledger_walls', lambda *args: [])
    monkeypatch.setattr(watch, 'headline_readings', lambda *args: [])
    monkeypatch.setattr(watch, 'disks', lambda *args: [])
    facts = watch.facts(alarm.ship, None, login=[])
    assert 'worker' in facts.needs_human
    assert any(OLD in reason for reason in facts.pending)
    assert 'worker' in facts.line()
    assert unconfirmed_alert.PREFIX in facts.line()
    assert notice(alarm) == first

def reply(alarm, sender='systems', kind='ack', parent=None):
    root = next(message for message in notice(alarm) if message.to == 'systems')
    return alarm.actor.store.new(kind, sender, post.SHIP, 'synthetic alarm reply', re=parent or root.id)


@pytest.mark.parametrize('reason', [MENDABLE, UNCERTAIN])
def test_untaken_alarm_escalates_at_ten_minutes_once_across_restart(alarm, reason):
    mendable(alarm, reason)
    assert [message.to for message in notice(alarm)] == ['systems']
    first_at = reading_state(alarm)['first_at']
    alarm.when += timedelta(seconds=599)
    assert len(notice(alarm)) == 1
    alarm.actor = alarm.restart()
    alarm.when += timedelta(seconds=1)
    assert {message.to for message in notice(alarm)} == {'systems', 'desk'}
    alarm.when += timedelta(minutes=30)
    assert len(notice(alarm)) == 2
    assert reading_state(alarm)['first_at'] == first_at


@pytest.mark.parametrize('reason', [MENDABLE, UNCERTAIN])
def test_systems_ack_takes_alarm_without_closing_a_human_order(alarm, reason):
    mendable(alarm, reason)
    order = alarm.actor.store.new('order', 'captain', 'worker', 'synthetic open work')
    notice(alarm)
    acknowledgment = reply(alarm)
    alarm.when += timedelta(minutes=10)
    assert [message.to for message in notice(alarm)] == ['systems']
    assert reading_state(alarm)['taken'] == acknowledgment.id
    alarm.actor = alarm.restart()
    alarm.when += timedelta(minutes=20)
    assert len(notice(alarm)) == 1
    assert alarm.actor.store.is_open(order)


def test_any_systems_descendant_in_alarm_thread_takes_it(alarm):
    mendable(alarm)
    middle = reply(alarm, sender='desk', kind='question')
    response = reply(alarm, kind='answer', parent=middle.id)
    alarm.when += timedelta(minutes=10)
    assert len(notice(alarm)) == 1
    assert reading_state(alarm)['taken'] == response.id


@pytest.mark.parametrize('unrelated', [False, True])
def test_other_posts_do_not_take_alarm(alarm, unrelated):
    mendable(alarm)
    notice(alarm)
    if unrelated:
        parent = alarm.actor.store.new('report', post.SHIP, 'systems', 'synthetic other alarm')
        reply(alarm, parent=parent.id)
    else:
        reply(alarm, sender='worker')
    alarm.when += timedelta(minutes=10)
    assert {message.to for message in notice(alarm)} == {'systems', 'desk'}
    assert reading_state(alarm)['taken'] is None


def test_clear_before_deadline_never_escalates_and_next_reading_gets_new_clock(alarm):
    mendable(alarm)
    notice(alarm)
    alarm.when += timedelta(seconds=599)
    alarm.door = None
    assert len(notice(alarm)) == 1
    alarm.when += timedelta(minutes=10)
    assert len(notice(alarm)) == 1
    alarm.actor = alarm.restart()
    alarm.door = MENDABLE
    assert len(notice(alarm)) == 2
    alarm.when += timedelta(seconds=599)
    assert len(notice(alarm)) == 2
    alarm.when += timedelta(seconds=1)
    assert len(notice(alarm)) == 3


def test_no_systems_routes_desk_immediately_even_after_taking(alarm):
    mendable(alarm, UNCERTAIN)
    notice(alarm)
    reply(alarm)
    notice(alarm)
    alarm.up.clear()
    assert {message.to for message in notice(alarm)} == {'systems', 'desk'}
    alarm.actor = alarm.restart()
    assert len(notice(alarm)) == 2


def test_human_owned_alarm_goes_to_desk_immediately(alarm):
    mendable(alarm, UNCERTAIN)
    alarm.seat.session.human = True
    assert {message.to for message in notice(alarm)} == {'systems', 'desk'}
    alarm.when += timedelta(minutes=30)
    alarm.actor = alarm.restart()
    assert len(notice(alarm)) == 2


@pytest.mark.parametrize('disposition', ['untaken', 'taken', 'fallback', 'filed'])
def test_restart_applies_current_crew_door_timing_to_a_saved_desk_report(alarm, monkeypatch, disposition):
    mendable(alarm, UNCERTAIN)
    publish = compaction_alert.publish

    def interrupted(runtime, intent):
        if post.Message.from_json(intent).to != 'desk':
            return publish(runtime, intent)
        if disposition == 'filed':
            publish(runtime, intent)
        raise OSError('synthetic initial notification interruption')

    with monkeypatch.context() as interruption:
        interruption.setattr(compaction_alert, 'publish', interrupted)
        with pytest.raises(OSError, match='synthetic initial notification interruption'):
            alarms.notify(alarm.actor, 'worker', False, UNCERTAIN, f'worker obstructed, {UNCERTAIN}',
                          initial=['systems', 'desk'], desk_now=True)
    saved = reading_state(alarm)
    reports = [post.Message.from_json(intent) for intent in saved['reports']]
    desk = next(message for message in reports if message.to == 'desk')
    assert desk.id not in saved['published'] and not saved['escalations']
    report_path = alarm.actor.store.dir / f'{desk.id}.json'
    before = report_path.read_bytes() if disposition == 'filed' else None
    alarm.actor = alarm.restart()
    alarm.when += timedelta(seconds=599)
    if disposition == 'taken':
        reply(alarm)
    if disposition == 'fallback':
        alarm.up.clear()
    assert [m.id for m in notice(alarm) if m.to == 'desk'] == (
        [desk.id] if disposition in ('fallback', 'filed') else [])
    if before is not None:
        assert report_path.read_bytes() == before
    alarm.when += timedelta(seconds=1)
    expected = [] if disposition == 'taken' else [desk.id]
    assert [m.id for m in notice(alarm) if m.to == 'desk'] == expected
    alarm.actor = alarm.restart()
    assert [m.id for m in notice(alarm) if m.to == 'desk'] == expected
    assert reading_state(alarm)['first_at'] == saved['first_at']


def test_desk_subject_is_excluded_from_its_own_alarm_recipients(alarm):
    alarms.notify(alarm.actor, 'desk', True, 'synthetic desk hold', 'desk needs attention')
    reports = alarm.actor.store.all()
    assert {message.to for message in reports} == {'systems'}
    assert all(message.to != 'desk' for message in reports)


@pytest.mark.parametrize('cleared', [False, True])
def test_pending_escalation_is_not_published_after_taking_or_clear(alarm, monkeypatch, cleared):
    mendable(alarm)
    notice(alarm)
    alarm.when += timedelta(minutes=10)
    publish = compaction_alert.publish

    def interrupted(runtime, intent):
        if post.Message.from_json(intent).to == 'desk':
            raise OSError('synthetic escalation interruption')
        return publish(runtime, intent)

    monkeypatch.setattr(compaction_alert, 'publish', interrupted)
    with pytest.raises(OSError, match='synthetic escalation interruption'):
        notice(alarm)
    saved = reading_state(alarm)
    assert len(saved['reports']) == 2
    if cleared:
        alarm.door = None
    else:
        root = next(message for message in alarm.actor.store.all() if message.to == 'systems')
        alarm.actor.store.new('ack', 'systems', post.SHIP, 'synthetic taking', re=root.id)
    monkeypatch.setattr(compaction_alert, 'publish', publish)
    alarm.actor = alarm.restart()
    assert [message.to for message in notice(alarm)] == ['systems']


def test_unknown_reading_cannot_escalate_or_restart_its_clock(alarm):
    notice(alarm)
    first_at = reading_state(alarm)['first_at']
    alarm.detached = [UNKNOWN]
    alarm.when += timedelta(minutes=10)
    assert len(notice(alarm)) == 2
    alarm.actor = alarm.restart()
    alarm.detached = [OLD]
    assert {message.to for message in notice(alarm)} == {'systems', 'desk'}
    assert reading_state(alarm)['first_at'] == first_at


def test_manual_fresh_alarm_uses_same_taking_and_escalation(alarm, monkeypatch):
    key = dict(generation='generationg', source={}, reading='ready for manual fresh')
    monkeypatch.setattr(compaction_alert, 'observation', lambda seat: (key, dict(protocol_requests=[])))
    compaction_alert.step(alarm.actor, alarm.seat)
    assert [message.to for message in alarm.actor.store.all()] == ['systems']
    alarm.when += timedelta(minutes=10)
    alarm.actor = alarm.restart()
    compaction_alert.step(alarm.actor, alarm.seat)
    assert {message.to for message in alarm.actor.store.all()} == {'systems', 'desk'}
    assert compaction_alert.load(alarm.ship.runtime, 'worker')['key'] == key


def test_older_manual_alert_starts_escalation_clock_at_next_observation(alarm, monkeypatch):
    import json
    key = dict(generation='generationg', source={}, reading='ready for manual fresh')
    monkeypatch.setattr(compaction_alert, 'observation', lambda seat: (key, dict(protocol_requests=[])))
    compaction_alert.step(alarm.actor, alarm.seat)
    path = compaction_alert.path(alarm.ship.runtime, 'worker')
    old = json.loads(path.read_text())
    del old['first_at']
    del old['taken']
    path.write_text(json.dumps(old))
    alarm.when += timedelta(days=1)
    compaction_alert.step(alarm.actor, alarm.seat)
    assert [message.to for message in alarm.actor.store.all()] == ['systems']
    assert compaction_alert.load(alarm.ship.runtime, 'worker')['first_at'] == alarm.when.isoformat()
    alarm.when += timedelta(minutes=10)
    compaction_alert.step(alarm.actor, alarm.seat)
    assert {message.to for message in alarm.actor.store.all()} == {'systems', 'desk'}


def test_selection_alarm_keeps_same_clock_and_clears_on_resolution(alarm):
    from quarterdeck.seat import SelectionError
    alarm.ship.seat = lambda name: alarm.ship.seats[name]
    alarm.ship.session_of = lambda spec: alarm.seat.session
    alarm.actor.log = lambda *args, **kwargs: None
    error = SelectionError('worker', 'synthetic selection unavailable')
    alarm.actor.hold_selection(error)
    assert [message.to for message in alarm.actor.store.all()] == ['systems']
    alarm.when += timedelta(minutes=10)
    alarm.actor.hold_selection(error)
    assert {message.to for message in alarm.actor.store.all()} == {'systems', 'desk'}
    alarms.notify(alarm.actor, 'worker', False, None, None, channel='selection')
    assert alarms.load(alarm.ship.runtime, 'worker', 'selection')['key'] is None


def test_manual_alert_keeps_existing_injected_recipient_interface(alarm, monkeypatch):
    key = dict(generation='generationg', source={}, reading='ready for manual fresh')
    monkeypatch.setattr(compaction_alert, 'observation', lambda seat: (key, dict(protocol_requests=[])))
    owner = SimpleNamespace(store=alarm.actor.store, systems_recipients=lambda seat: ['systems'])
    compaction_alert.step(owner, alarm.seat)
    assert [message.to for message in owner.store.all()] == ['systems']
    alarm.when += timedelta(minutes=10)
    compaction_alert.step(owner, alarm.seat)
    assert {message.to for message in owner.store.all()} == {'systems', 'desk'}


def test_four_field_notification_sink_keeps_once_per_reading_on_restart(alarm):
    sent = []
    owner = SimpleNamespace(store=SimpleNamespace(new=lambda *args: sent.append(args)), ship=alarm.ship)
    for _ in range(2):
        alarms.notify(owner, 'worker', False, 'synthetic mendable reading', MENDABLE, up=['systems'])
    assert sent == [('report', post.SHIP, 'systems', MENDABLE)]
    owner = SimpleNamespace(store=owner.store, ship=alarm.ship)
    alarm.when += timedelta(minutes=10)
    for _ in range(2):
        alarms.notify(owner, 'worker', False, 'synthetic mendable reading', MENDABLE, up=['systems'])
    assert sent == [('report', post.SHIP, 'systems', MENDABLE), ('report', post.SHIP, 'desk', MENDABLE)]


def test_needs_human_uses_only_existing_alarm_recipient_callback(alarm):
    mendable(alarm)
    asked = []

    def recipients(seat, reason):
        asked.append((seat.name, reason))
        return ['systems']

    owner = SimpleNamespace(ship=alarm.ship, store=alarm.actor.store, told={}, alarm_recipients=recipients)
    service.Service.needs_human(owner, alarm.seat)
    assert [message.to for message in owner.store.all()] == ['systems']
    alarm.when += timedelta(minutes=10)
    service.Service.needs_human(owner, alarm.seat)
    assert {message.to for message in owner.store.all()} == {'systems', 'desk'}
    assert asked == [('worker', MENDABLE)] * 2


def test_waiting_signin_raises_no_alarm_and_clears_the_old_human_reason(alarm, monkeypatch):
    waiting = f'{auth_failure.AUTHENTICATION}; {auth_failure.WAITING}'
    expired = f'{auth_failure.AUTHENTICATION}; login needed; pool sign-in expired'
    authentication = [waiting]
    alarm.detached = []
    alarm.door = waiting
    monkeypatch.setattr(auth_failure, 'status', lambda seat: authentication[0])
    alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == []
    assert alarm.actor.told.get('worker') is None
    assert alarms.load(alarm.ship.runtime, 'worker', 'human')['key'] is None

    # Renewal must not publish a stale sign-in notice interrupted before posting.
    publish = compaction_alert.publish
    monkeypatch.setattr(compaction_alert, 'publish', lambda *args: (_ for _ in ()).throw(
        OSError('synthetic sign-in notification interruption')))
    authentication[0] = expired
    with pytest.raises(OSError, match='synthetic sign-in notification interruption'):
        alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == []
    monkeypatch.setattr(compaction_alert, 'publish', publish)
    authentication[0] = waiting
    alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == []
    assert alarms.load(alarm.ship.runtime, 'worker', 'human')['key'] is None

    authentication[0] = expired
    alarm.actor.needs_human(alarm.seat)
    assert {message.to for message in alarm.actor.store.all()} == {'systems'}
    prior = alarm.actor.store.all()
    authentication[0] = waiting
    alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == prior
    assert alarm.actor.told.get('worker') is None
    assert alarms.load(alarm.ship.runtime, 'worker', 'human')['key'] is None

    authentication[0] = expired
    alarm.actor.needs_human(alarm.seat)
    assert len(alarm.actor.store.all()) == 2


def test_expired_signin_notifies_systems_immediately_once(alarm, monkeypatch):
    expired = f'{auth_failure.AUTHENTICATION}; login needed; pool sign-in expired'
    alarm.detached = []
    alarm.door = expired
    monkeypatch.setattr(auth_failure, 'status', lambda seat: expired)
    alarm.actor.needs_human(alarm.seat)
    reports = alarm.actor.store.all()
    assert {message.to for message in reports} == {'systems'}
    assert all(expired in message.body for message in reports)
    alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == reports


def test_unknown_signin_notifies_systems_immediately_once(alarm, monkeypatch):
    unknown = f'{auth_failure.AUTHENTICATION}; pool sign-in validity unknown; needs attention'
    alarm.detached = []
    alarm.door = unknown
    monkeypatch.setattr(auth_failure, 'status', lambda seat: unknown)
    alarm.actor.needs_human(alarm.seat)
    reports = alarm.actor.store.all()
    assert {message.to for message in reports} == {'systems'}
    assert all(unknown in message.body for message in reports)
    alarm.actor.needs_human(alarm.seat)
    assert alarm.actor.store.all() == reports
