"""Post traffic refreshes only the post facts, over the last full collection: what a full collection would give."""


from datetime import datetime, timedelta, timezone
from inspect import unwrap
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_health, fleet, fleet_post, headlines, post, presentation, servicectl, ship as shipmod, watch
from quarterdeck import alarms, door_wait, service_timing
from quarterdeck.service import Service
from tests.unit.test_fleet_export_worklist import clock  # noqa: F401
from tests.unit.test_fleet_post import pair  # noqa: F401


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def test_a_post_refresh_gives_what_a_full_collection_would_and_shows_a_blind_delivery_at_once(drydock, tmux):
    ship = shipmod.load(drydock)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    before, kept = watch.collect(ship, tmux, store=store, attempts=attempts)
    message = store.new('order', 'desk', 'captain', 'Synthetic status work', subject='Synthetic status work')
    refreshed = watch.refresh_post(kept, store=store, attempts=attempts)
    assert refreshed == watch.facts(ship, tmux, store=store, attempts=attempts)
    assert refreshed.waiting == before.waiting + 1
    # law: nothing-waits-silently -- a blind delivery shows within one post refresh, not at the next full one
    attempts.close(attempts.open(message, 'captain', None, None, None), 'blind')
    refreshed = watch.refresh_post(kept, store=store, attempts=attempts)
    assert refreshed.blind == 1 and 'blind' in refreshed.line()
    assert refreshed == watch.facts(ship, tmux, store=store, attempts=attempts)


def test_a_post_refresh_declines_where_a_seats_reading_stopped_at_a_post_step(drydock, tmux):
    ship = shipmod.load(drydock)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    _, kept = watch.collect(ship, tmux, store=store, attempts=attempts)
    name = kept.selected[0].name
    kept.steps[name] = [watch._Step([('seat_holds', f'{name}: held for this seat alone: OSError: x', 'append')],
                                    stop=True)]  # its first step, the post's, raised: the steps after never ran
    assert watch.refresh_post(kept, store=store, attempts=attempts) is None, 'only a full collection can say'


def test_waiting_headline_uses_the_oldest_destination_in_full_and_post_only_publications(drydock, tmux, monkeypatch):
    ship = shipmod.load(drydock)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(post, 'now', lambda: now)
    earlier = store.new('question', 'captain', 'worker-1', 'Synthetic delivered message')
    attempts.close(attempts.open(earlier, earlier.to, None, None, None), 'delivered')
    now += timedelta(minutes=11)
    desk = store.new('question', 'worker-1', 'desk', 'Synthetic message for an operator-owned watch')
    now += timedelta(minutes=17)
    worker = store.new('order', 'desk', 'captain', 'Synthetic crew delivery')
    now += timedelta(minutes=8)

    wall = int(now.timestamp()) * 1_000_000_000
    monkeypatch.setattr(presentation, 'time', SimpleNamespace(time_ns=lambda: wall, monotonic_ns=lambda: 0))
    pid = os.getpid()
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda *args, **kwargs: (pid, 0))
    monkeypatch.setattr(servicectl, 'read_pass', lambda *args, **kwargs: (pid, 0, 'pass'))
    with servicectl.acquire_lock(ship.runtime):
        accounting_health.publish(ship.runtime, accounting_health.Health(checked=True))
        facts = watch.facts(ship, tmux, store=store, attempts=attempts)
        assert (facts.waiting, facts.oldest, facts.oldest_waiting_seat, facts.unarmed) == (2, 25, desk.to, ['desk'])
        framework = presentation.framework_stamp()
        written, kept = presentation.publish_collected(ship, tmux, framework, store, attempts)
        assert written and kept is not None
        assert presentation.published_line(ship.folder) == facts.line()
        assert f'2 waiting, oldest 25m ({desk.to})' in facts.line().split(headlines.SEPARATOR)

        for waiting in ('2 waiting, oldest 25m', '2 waiting'):
            # Both old fallbacks lost the destination. Keep it even at the expense of a lesser alert.
            other = ('service ok', waiting, '1 unarmed', headlines.POINTER)
            room = headlines.WIDTH - headlines.columns(headlines.SEPARATOR.join(other)) - len(headlines.SEPARATOR)
            padding = '界' * (room // 2) + 'x' * (room % 2)
            notes = (headlines.note(padding, padding),)
            cold = presentation.collected_line(facts, None, notes=notes)
            published, age = presentation.published_reading(ship.folder, notes=notes)
            assert published == cold and age is None
            assert cold.startswith(f'service ok · {padding} · 2 waiting: desk')
            assert cold.endswith(' · qd status') and headlines.columns(cold) <= headlines.WIDTH
            if 'oldest' in waiting:
                assert '1 unarmed' in cold

        attempts.close(attempts.open(desk, desk.to, None, None, None), 'watch')
        written, _ = presentation.publish_collected(ship, tmux, framework, store, attempts, kept=kept)
        assert written
        facts = watch.facts(ship, tmux, store=store, attempts=attempts)
        assert (facts.waiting, facts.oldest, facts.oldest_waiting_seat) == (1, 8, worker.to)
        assert f'1 waiting, oldest 8m ({worker.to})' in facts.line().split(headlines.SEPARATOR)
        assert presentation.published_line(ship.folder) == facts.line()

        # Mail age alone keeps the captain. A separate, standing door clock adds the other seat.
        store.new('question', 'desk', 'worker-1', 'Synthetic closed door')
        monkeypatch.setattr(alarms, 'now', lambda: now)
        alarms.save(ship.runtime, 'worker-1', door_wait.CHANNEL, dict(
            version=1, key=door_wait.KEY, first_at=now.isoformat(), reports=[], body='Synthetic alarm'))
        now += timedelta(minutes=15)
        for metadata in (False, True):
            written, kept = presentation.publish_collected(ship, tmux, framework, store, attempts, kept=kept,
                                                           metadata=metadata)
            assert written
            facts = watch.facts(ship, tmux, store=store, attempts=attempts)
            assert '2 waiting, oldest 23m (captain), also worker-1' in facts.line()
            assert presentation.published_line(ship.folder) == facts.line()
            published, age = presentation.published_reading(ship.folder, notes=notes)
            assert age is None and published == presentation.collected_line(facts, None, notes=notes)
            assert '2 waiting: captain +1' in published


def test_post_refresh_names_only_current_waits_on_the_standing_door_clock(drydock, tmux, monkeypatch):
    ship = shipmod.load(drydock)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(post, 'now', lambda: now)
    monkeypatch.setattr(alarms, 'now', lambda: now)
    load, reads = alarms.load, []

    def observe(runtime, name, channel):
        if channel == door_wait.CHANNEL:
            reads.append(name)
        return load(runtime, name, channel)

    monkeypatch.setattr(alarms, 'load', observe)
    _, kept = watch.collect(ship, tmux, store=store, attempts=attempts)
    assert not reads
    workers = [store.new('question', 'desk', 'worker-1', 'Synthetic wait') for _ in range(8)]
    now += timedelta(hours=7)
    captains = [store.new('question', 'desk', 'captain', 'Synthetic wait') for _ in range(8)]
    now += timedelta(minutes=1)
    store.new('question', 'captain', 'desk', 'Synthetic office wait')
    now += timedelta(minutes=44)
    for seat in ('worker-1', 'captain', 'desk'):
        alarms.save(ship.runtime, seat, door_wait.CHANNEL, dict(
            version=1, key=door_wait.KEY, first_at=now.isoformat(), reports=[], body='Synthetic alarm'))
    now += timedelta(seconds=899)
    before = watch.refresh_post(kept, store=store, attempts=attempts)
    assert sorted(reads) == ['captain', 'worker-1']
    assert before.overdue_waits == () and before.oldest_waiting_seat == 'worker-1'
    now += timedelta(seconds=1)
    reads.clear()
    due = watch.refresh_post(kept, store=store, attempts=attempts)
    assert sorted(reads) == ['captain', 'worker-1']
    assert (due.waiting, due.oldest, due.overdue_waits) == (17, 480, ('worker-1', 'captain'))
    assert '17 waiting, oldest 480m (worker-1), also captain' in headlines.details(due)
    for metadata in (False, True):
        fresh = watch.facts(ship, tmux, store=store, attempts=attempts, alerts_only=metadata)
        assert fresh.overdue_waits == due.overdue_waits and fresh.line() == due.line()

    alarms.path(ship.runtime, 'worker-1', door_wait.CHANNEL).write_text('{')
    partial = watch.refresh_post(kept, store=store, attempts=attempts)
    assert partial.overdue_waits == ('captain',) and partial.oldest_waiting_seat == 'worker-1'
    assert 'worker-1: door wait alarm unreadable' in partial.seat_holds
    for messages, remaining in ((workers, ('captain',)), (captains, ())):
        for message in messages:
            attempts.close(attempts.open(message, message.to, None, None, None), 'delivered')
        reads.clear()
        after = watch.refresh_post(kept, store=store, attempts=attempts)
        assert tuple(reads) == after.overdue_waits == remaining
        assert after.oldest_waiting_seat == ('captain' if remaining else 'desk')
        assert 'worker-1: door wait alarm unreadable' not in after.seat_holds


def test_service_fleet_reading_preserves_line_alerts_and_summary_in_each_mode(pair, clock, tmux, monkeypatch):
    left, right, source, destination = pair
    # Use exact interval boundaries starting before Timings reads the clock.
    now = [0.0]
    monkeypatch.setattr(
        service_timing, 'time',
        SimpleNamespace(monotonic=lambda: now[0], process_time=service_timing.time.process_time),
    )
    actor = Service(left, tmux)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda *args, **kwargs: (os.getpid(), 0))
    monkeypatch.setattr(servicectl, 'read_pass', lambda *args, **kwargs: (os.getpid(), 0, 'pass'))
    facts_seen = []
    original = watch._post_fields
    discover = fleet._discover_peers
    unscoped = unwrap(fleet_post._waiting)
    discoveries = []

    def discover_peers(ship):
        discoveries.append(ship.folder)
        return discover(ship)

    def fields(*args, **kwargs):
        values = original(*args, **kwargs)
        facts_seen.append(values['fleet_reports'])
        return values

    monkeypatch.setattr(fleet, '_discover_peers', discover_peers)
    monkeypatch.setattr(watch, '_post_fields', fields)

    def check(mode, summary):
        discoveries.clear()
        with monkeypatch.context() as patch:
            patch.setattr(fleet_post, '_waiting', unscoped)
            reference = watch.facts(left, tmux, store=post.Store(left.runtime), attempts=post.Attempts(left.runtime))
        assert len(discoveries) > 1
        assert reference.fleet_reports == summary

        discoveries.clear()
        actor.status_request = mode, frozenset()
        assert actor.publish_status()
        assert actor.status_done == mode
        assert discoveries == [left.folder]
        cache = json.loads((left.runtime / presentation.NAME).read_text())
        assert cache['line'] == reference.line()
        assert cache['alerts'] == headlines.details(reference)
        assert facts_seen[-1] == summary

    try:
        with servicectl.acquire_lock(left.runtime):
            accounting_health.publish(left.runtime, accounting_health.Health(checked=True))
            order = source.new('order', 'writer', 'captain', 'Generated local history.')
            source.new('report', 'captain', 'ship', 'Generated local closure.', re=order.id)
            report = source.new('report', 'ship', 'captain@beta', 'Generated ship-to-ship report.')
            for _ in range(2):
                actor.fleet_post()
            assert actor.fleet_exports.certificate is not None

            def unexpected(*args):
                pytest.fail('warm service publication reclassified the candidate history')

            monkeypatch.setattr(actor.fleet_exports, 'classify', unexpected)
            check('full', ['ship report to captain@beta: queued'])
            check('metadata', ['ship report to captain@beta: queued'])

            timing = actor.timings()
            summaries = []

            def log(event, **row):
                assert event == 'service-timing'
                summaries.append(row['export_worklist'])

            timing.publish(log)
            assert summaries == []
            now[0] += service_timing.INTERVAL
            timing.publish(log)
            assert summaries == [{
                'total': dict(reuse=3, classification=1),
                'transport': dict(reuse=1, classification=1),
                'status': dict(reuse=2, classification=0),
            }]

            stamp = actor.fleet_exports.stamp(left)
            assert fleet_post.run(right, destination) == []
            assert destination.get(report.id).kind == 'report'
            assert actor.fleet_exports.stamp(left) == stamp
            check('post', ['ship report to captain@beta: fetched by destination ship'])

            held_declaration = right.file.rename(right.file.with_suffix('.held'))
            check('metadata', ['ship report to captain@beta: queued'])
            held_declaration.rename(right.file)
            check('post', ['ship report to captain@beta: fetched by destination ship'])

            now[0] += service_timing.INTERVAL

            def unavailable(event, **row):
                raise OSError('synthetic log write failed')

            with pytest.raises(OSError, match='synthetic log write failed'):
                timing.publish(unavailable)
            actor.fleet_post()
            timing.publish(log)
            assert len(summaries) == 2
            assert summaries[-1] == {
                'total': dict(reuse=4, classification=0),
                'transport': dict(reuse=1, classification=0),
                'status': dict(reuse=3, classification=0),
            }
            timing.publish(log)
            assert len(summaries) == 2
            now[0] += service_timing.INTERVAL
            timing.publish(log)
            assert len(summaries) == 3
            assert summaries[-1] == dict.fromkeys(('total', 'transport', 'status'), dict(reuse=0, classification=0))
    finally:
        actor.ledger.close()
