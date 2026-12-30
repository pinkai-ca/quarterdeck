"""Between-pass status comparisons on generated evidence, with no service loop or provider."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import (
    compaction, credential, headlines, human_wake, pending, presentation, service, service_status, servicectl,
    stalled_turn, status_snapshot, trusted_files, watch,
)
from tests.unit.test_human_wake_claude_validation import DESK, desk  # noqa: F401


@pytest.fixture
def status_actor(desk, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime, **kwargs: (os.getpid(), 0))
    monkeypatch.setattr(servicectl, 'read_pass', lambda runtime, **kwargs: (os.getpid(), 0, 'status'))
    monkeypatch.setattr(desk.tmux, 'clients_attached', lambda sessions: True, raising=False)
    actor = service.Service(desk.ship, desk.tmux)
    actor.heartbeat = lambda: None
    # Open the generated seat through the same status path before taking the first scheduled observation.
    watch.status_reading(desk.ship, desk.tmux, store=actor.store)
    errors = []
    actor.log = lambda event, **fields: errors.append(fields) if event == 'error' else None
    line = desk.runtime / presentation.NAME

    def at(when):
        clock.now = when
        actor.status_due()
        assert not errors
        return json.loads(line.read_text())

    try:
        yield SimpleNamespace(actor=actor, at=at, desk=desk, line=line)
    finally:
        actor.ledger.close()


def assert_same_alerts(rig, publication):
    cold = watch.facts(rig.desk.ship, rig.desk.tmux, store=rig.actor.store, attempts=rig.actor.attempts)
    document = headlines.cache_document(cold)
    assert publication['headline'] == json.loads(json.dumps(document))
    assert publication['line'] == headlines.render(document)
    assert publication['alerts'] == headlines.details(cold)


def wake(desk):
    human_wake.observe(desk.seat, 'human wake receipt uncertain', pending.identity(desk.seat),
                       human_wake.record_stamp(desk.seat))


def stall(desk):
    path = desk.seat.trusted / stalled_turn.FACT
    since = datetime.now(timezone.utc) - timedelta(seconds=desk.ship.stalled_turn + 1)
    path.write_text(json.dumps(dict(version=stalled_turn.VERSION, launch=compaction.key_for(desk.seat.launched()),
                                    open=True, since=since.isoformat())))
    return path


@pytest.mark.parametrize('change,expected', [('wake', 'human wake receipt uncertain'), ('stall', 'inbox watch off')])
def test_trusted_alert_appears_at_the_metadata_guard_and_clears_on_the_next_due_pass(status_actor, change, expected):
    # law: nothing-waits-silently
    rig = status_actor
    original = rig.at(0)
    assert rig.actor.status_done == 'full'
    ordinary = status_snapshot.path(rig.desk.runtime)
    assert ordinary.is_file()
    deadline = rig.actor.status_refresh
    if change == 'wake':
        wake(rig.desk)
        marker = rig.desk.seat.trusted / trusted_files.HUMAN_WAKE_STATUS
    else:
        marker = stall(rig.desk)
    assert expected not in ' '.join(original['alerts'])
    assert rig.at(4) == original
    shown = rig.at(5)
    assert rig.actor.status_done == 'metadata'
    assert expected in ' '.join(shown['alerts'])
    assert_same_alerts(rig, shown)
    assert not ordinary.exists() and rig.actor.status_refresh == deadline
    marker.unlink()
    assert rig.at(9) == shown
    cleared = rig.at(10)
    assert rig.actor.status_done == 'metadata'
    assert expected not in ' '.join(cleared['alerts'])
    assert_same_alerts(rig, cleared)
    assert rig.at(deadline - 1) == cleared
    rig.at(deadline)
    assert rig.actor.status_done == 'full' and ordinary.is_file()


def test_due_metadata_reads_mixed_post_pane_disk_and_expiring_grant_alerts(status_actor, monkeypatch):
    # law: nothing-waits-silently
    rig = status_actor
    room, grant = [[], []]
    monkeypatch.setattr(watch, 'disks', lambda paths: room)
    monkeypatch.setattr(credential, 'login_needed', lambda ship: grant)
    original = rig.at(0)
    assert not original['alerts'] or not any('synthetic' in item for item in original['alerts'])
    wake(rig.desk)
    rig.desk.order()
    rig.desk.tmux.panes[DESK.id] = replace(DESK, dead=True, exit_status=2)
    room[:] = [('synthetic disk', 95)]
    grant[:] = [('synthetic grant', '2030-01-01 00:00 UTC')]
    shown = rig.at(5)
    assert rig.actor.status_done == 'metadata'
    for words in ('desk', '1 waiting', 'disk: synthetic disk 95%', 'synthetic grant login needed'):
        assert words in ' '.join(shown['alerts'])
    assert any('exit' in item for item in shown['alerts']), shown['alerts']
    assert_same_alerts(rig, shown)


@pytest.mark.parametrize('cause', ['unknown', 'classification-error', 'no-kept', 'refresh-error', 'whole'])
def test_due_alert_falls_back_to_whole_on_uncertainty_or_demand(status_actor, monkeypatch, cause):
    rig = status_actor
    rig.at(0)
    wake(rig.desk)
    if cause == 'unknown':
        (rig.desk.runtime / 'seat-holds.json').write_text(json.dumps({'desk': {'synthetic': 'separate hold'}}))
    elif cause == 'no-kept':
        rig.actor.status_kept = None
    elif cause == 'whole':
        assert status_snapshot.request(rig.desk.ship)
    elif cause == 'refresh-error':
        collect = watch.facts

        def facts(*args, **kwargs):
            if kwargs.get('alerts_only'):
                raise OSError('synthetic alert reader failure')
            return collect(*args, **kwargs)

        monkeypatch.setattr(watch, 'facts', facts)
    else:
        def unknown(*args):
            raise ValueError('synthetic classification failure')

        monkeypatch.setattr(service_status, 'alert_change', unknown)
    shown = rig.at(5)
    assert rig.actor.status_done == 'full'
    assert status_snapshot.path(rig.desk.runtime).is_file()
    assert rig.actor.status_refresh == 5 + rig.desk.ship.status_refresh
    assert 'human wake receipt uncertain' in ' '.join(shown['alerts'])
    assert_same_alerts(rig, shown)


def test_post_before_metadata_guard_leaves_wake_owed_and_partial_observation_cannot_claim_later_write(
        status_actor, monkeypatch):
    rig = status_actor
    rig.at(0)
    wake(rig.desk)
    rig.desk.order()
    shown = rig.at(1)
    assert rig.actor.status_done == 'post' and '1 waiting' in ' '.join(shown['alerts'])
    assert 'human wake receipt uncertain' not in ' '.join(shown['alerts'])

    collect = watch.facts
    marker = rig.desk.seat.trusted / trusted_files.HUMAN_WAKE_STATUS

    def facts(*args, **kwargs):
        result = collect(*args, **kwargs)
        if kwargs.get('alerts_only') and marker.exists():
            marker.unlink()
        return result

    monkeypatch.setattr(watch, 'facts', facts)
    shown = rig.at(5)
    assert rig.actor.status_done == 'metadata' and 'human wake receipt uncertain' in ' '.join(shown['alerts'])
    assert not marker.exists()
    shown = rig.at(10)
    assert rig.actor.status_done == 'metadata'
    assert 'human wake receipt uncertain' not in ' '.join(shown['alerts'])
    assert_same_alerts(rig, shown)


def test_explicit_whole_demand_after_metadata_flushes_the_whole_reader_on_the_next_check(status_actor):
    rig = status_actor
    rig.at(0)
    stall(rig.desk)
    rig.at(5)
    assert rig.actor.status_done == 'metadata'
    ordinary = status_snapshot.path(rig.desk.runtime)
    assert not ordinary.exists()
    cold = watch.status_reading(rig.desk.ship, rig.desk.tmux, store=rig.actor.store)
    assert cold['facts'].stalled_turns
    assert status_snapshot.request(rig.desk.ship)
    rig.at(6)
    assert rig.actor.status_done == 'full'
    assert json.loads(ordinary.read_text())['reading']['facts']['stalled_turns'] == cold['facts'].stalled_turns


def test_only_whole_reader_fields_are_omitted_from_the_metadata_reading(status_actor, monkeypatch):
    rig = status_actor
    monkeypatch.setattr(watch, 'ledger_walls', lambda ship: ['synthetic allowance'])
    monkeypatch.setattr(watch, 'headline_readings', lambda ship: [{'pool': 'synthetic'}])
    normal = asdict(watch.facts(rig.desk.ship, rig.desk.tmux))
    partial = asdict(watch.facts(rig.desk.ship, rig.desk.tmux, alerts_only=True))
    assert {key for key in normal if normal[key] != partial[key]} == {'walls', 'usage'}


def test_metadata_publication_carries_each_headline_group_on_the_due_pass(status_actor, monkeypatch):
    """Exercise the publication of all groups with generated producer values over the real Watch collection."""
    rig = status_actor
    collect = watch.collect
    alerts = {}

    def with_alerts(*args, **kwargs):
        facts, kept = collect(*args, **kwargs)
        return replace(facts, **alerts), kept

    monkeypatch.setattr(watch, 'collect', with_alerts)
    before = rig.at(0)
    wake(rig.desk)
    # Keep the real wake/stall/post paths covered separately. Supply a distinctive item to each other
    # operational group, including groups that the width bound collapses into counts.
    lists = (
        'seat_holds', 'sign_in_failures', 'usage_errors', 'held', 'program_hold_alerts', 'stalled_turns', 'unarmed',
        'watch_absorptions', 'pending', 'post_held', 'post_waits', 'credential_recoveries', 'pane_obstructions',
        'ending', 'manual_fresh', 'leftover_seats', 'refreshes', 'delivery_holds', 'output_limits', 'ledger_recovery',
        'release_failures', 'pool_forecasts', 'pool_forecast_headlines', 'move_holds', 'turn_errors',
        'model_mismatches', 'unknown', 'queue_unknown', 'compactions', 'group_held', 'drop_held', 'structure_waiting',
        'request_waits', 'raises', 'routes', 'screening', 'brief_git', 'jail_sweeps', 'check_failed', 'check_unknown',
        'operational_notices', 'release_notices', 'tended_relations', 'scratch_leases', 'grading_panel',
    )
    alerts.update({key: [f'synthetic {key}'] for key in lists})
    alerts.update(waiting=2, oldest=1, oldest_waiting_seat='synthetic', queued=1, blind=1, unsettled=1,
                  login=[('synthetic grant', '2030-01-01')], disks=[('synthetic disk', 95)],
                  needs_human=['synthetic person'], pane_exits={'synthetic pane': (None, 2)},
                  record_bounds=['synthetic record past the read bound', 'synthetic record near the read bound'],
                  write_bounds=['synthetic stopped at its write bound', 'synthetic write-bound observation'],
                  server_recovery=['service stop barrier synthetic', 'synthetic server recovery'],
                  startup_delivery='synthetic startup', accounting='accounting check pending',
                  retirement='synthetic retirement', cutover='synthetic cutover',
                  relaunches=['synthetic relaunch', 'synthetic: waiting for its pool to reset'])
    assert rig.at(4) == before
    shown = rig.at(5)
    assert rig.actor.status_done == 'metadata'
    assert_same_alerts(rig, shown)
    for key in lists:
        if key != 'pool_forecast_headlines':  # detailed output uses the full forecast wording
            assert any(f'synthetic {key}' in item for item in shown['alerts']), key
    assert 'synthetic pool_forecast_headlines' in json.dumps(shown['headline'])


def test_clock_only_stall_deadline_uses_the_full_backstop(status_actor, monkeypatch):
    rig = status_actor
    initial = datetime(2030, 1, 1, tzinfo=timezone.utc)
    moment = [initial]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment[0].astimezone(tz)

    monkeypatch.setattr(stalled_turn, 'datetime', Clock)
    path = rig.desk.seat.trusted / stalled_turn.FACT
    since = initial - timedelta(seconds=rig.desk.ship.stalled_turn - 10)
    path.write_text(json.dumps(dict(version=stalled_turn.VERSION, launch=compaction.key_for(rig.desk.seat.launched()),
                                    open=True, since=since.isoformat())))
    before = rig.at(0)
    assert 'inbox watch off' not in ' '.join(before['alerts'])
    moment[0] += timedelta(seconds=rig.desk.ship.status_refresh)
    assert rig.at(rig.desk.ship.status_refresh - 1) == before
    shown = rig.at(rig.desk.ship.status_refresh)
    assert rig.actor.status_done == 'full'
    assert 'inbox watch off' in ' '.join(shown['alerts'])
    assert_same_alerts(rig, shown)
