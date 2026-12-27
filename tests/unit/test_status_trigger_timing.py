"""Status timings use the existing scheduling and publication paths."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import post, presentation, service, service_status, service_timing, servicectl
from quarterdeck import ship as shipmod
from quarterdeck import status_profile, status_snapshot, status_work, watch


SEAT = 'PRIVATE-SYNTHETIC-SEAT'
MESSAGE = 'PRIVATE-SYNTHETIC-MESSAGE'
FRAMEWORK = 'PRIVATE-SYNTHETIC-FRAMEWORK'
POST_TRIGGER = 'post_or_accounting_change'
OBSERVED_AT = '2026-01-01T10:00:00+00:00'


@pytest.fixture
def actor(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\ncode="checkout"\n[sessions.crew]\n')
    ship = replace(shipmod.load(tmp_path), tended_by='synthetic-tender')
    probes, logs = Counter(), []
    state = SimpleNamespace(wall=0.0, cpu=0.0, attached=True, demanded=False, readable=True, post=1, other=1,
                            line=SEAT, seen_at=OBSERVED_AT, refuse_whole=False, metadata={},
                            post_result='ok', full_result='ok', probes=probes, logs=logs)
    clock = SimpleNamespace(monotonic=lambda: state.wall, process_time=lambda: state.cpu,
                            time_ns=lambda: 1_770_000_000_000_000_000 + round(state.wall * 1e9),
                            monotonic_ns=lambda: round(state.wall * 1e9))
    monkeypatch.setattr(service, 'time', clock)
    monkeypatch.setattr(service_timing, 'time', clock)
    monkeypatch.setattr(presentation, 'time', clock)

    def attachments(sessions):
        probes['attachments'] += 1
        return state.attached

    svc = service.Service(ship, SimpleNamespace(clients_attached=attachments))
    svc.status_framework = [FRAMEWORK]
    svc.heartbeat = lambda: probes.update(['heartbeat'])
    svc.log = lambda kind, **fields: logs.append((kind, fields))
    state.service = svc
    state.kept = object()

    def inputs(ship):
        probes['hints'] += 1
        if state.readable:
            return ((str(ship.runtime / 'post' / 'store'), state.post),
                    (str(ship.runtime / 'requests'), state.other),
                    *((str(path), stamp) for path, stamp in state.metadata.items()))
        return None

    def demand(ship):
        probes['demand'] += 1
        return state.demanded

    def load(folder):
        probes['ship'] += 1
        return ship

    def beat(runtime):
        probes['beat_check'] += 1
        return os.getpid(), 0

    def store_observation(runtime):
        probes['store_observation'] += 1

    def collection(mode, result):
        probes[mode] += 1
        state.wall += .25
        state.cpu += .125
        if result == 'raise':
            raise OSError(MESSAGE)
        return watch.Facts('down' if result == 'refuse' else 'ok', 0, 0, 0, needs_human=[state.line])

    def facts(ship, tmux, *, store, attempts, keep):
        assert store is svc.store and attempts is svc.attempts
        value = collection('full', state.full_result)
        keep.append(state.kept)
        return value

    def refresh(kept, *, store, attempts, door_seats):
        assert kept is state.kept and store is svc.store and attempts is svc.attempts
        value = collection('post', state.post_result)
        return None if state.post_result == 'decline' else value

    def whole(ship, tmux, *, store, collected):
        assert store is svc.store
        probes['whole'] += 1
        detail = {'subject': MESSAGE, 'observed_at': state.seen_at}
        value = dict.fromkeys(sorted(status_snapshot.TOP), [])
        value.update(service='ok', programs_error=None, facts=collected, synthetic_detail=detail)
        if state.refuse_whole:
            del value['programs']
        return value

    def unexpected_read(*args, **kwargs):
        pytest.fail('timing must reuse the existing in-memory publication and store observation')

    monkeypatch.setattr(service_status, 'inputs', inputs)
    monkeypatch.setattr(status_snapshot, 'requested', demand)
    monkeypatch.setattr(status_snapshot, '_read', unexpected_read)
    monkeypatch.setattr(shipmod, 'load', load)
    monkeypatch.setattr(servicectl, 'read_heartbeat', beat)
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(presentation, 'process_start', lambda pid: '1')
    monkeypatch.setattr(post, 'store_observation', store_observation)
    monkeypatch.setattr(post.Store, '_load_current', unexpected_read)
    monkeypatch.setattr(watch, 'facts', facts)
    monkeypatch.setattr(watch, 'refresh_post', refresh)
    monkeypatch.setattr(watch, 'status_reading', whole)
    try:
        yield state
    finally:
        svc.ledger.close()


def check(actor, when):
    actor.wall = when
    actor.service.status_due()


def summary(actor):
    timing = actor.service.timings()
    actor.wall = max(actor.wall, timing.since + 60.0)
    timing.publish(actor.service.log)
    event, row = actor.logs[-1]
    assert event == 'service-timing'
    assert set(row) == {'seconds', 'passes', 'status_checks', 'duties', 'status_requests', 'export_worklist',
                        'status_work'}
    assert row['export_worklist'] == dict.fromkeys(('total', 'transport', 'status'), dict(reuse=0, classification=0))
    # Every request's work is charged once, to the same bucket as its timing (status_work).
    for trigger, modes in row['status_requests'].items():
        for mode, outcomes in modes.items():
            for outcome, timing in outcomes.items():
                assert sum(row['status_work'][trigger][mode][outcome]['work_states'].values()) == timing['calls']
    assert {(t, m, o) for t, modes in row['status_work'].items() for m, outcomes in modes.items() for o in outcomes} \
        == {(t, m, o) for t, modes in row['status_requests'].items() for m, outcomes in modes.items() for o in outcomes}
    return row


def counts(*, steps=1, calls=1, line=0, same_line=0, sources=None, families=None, kinds=None):
    row = dict(calls=calls, wall=steps * .25, cpu=steps * .125, line_compared=line, line_equal=same_line)
    if sources is not None:
        row['metadata_sources'] = sources
    if families is not None:
        row['metadata_unknown_families'] = families
    if kinds is not None:
        row['metadata_trusted_other_kinds'] = kinds
    return row


def unchanged(*, calls=1, sources=None, families=None, kinds=None):
    return counts(steps=calls, calls=calls, line=calls, same_line=calls, sources=sources, families=families, kinds=kinds)


def test_trigger_rows_follow_precedence_and_only_due_checks_read(actor, monkeypatch):
    svc = actor.service
    # First input observation wins over a reversed clock and unreadable hints.
    svc.status_checked, actor.readable = 11.0, False
    check(actor, 10)
    assert svc.next_status == pytest.approx(10.95)
    assert svc.status_refresh == 40.25
    check(actor, 10.5)  # guard: no read at all
    assert actor.probes['hints'] == 1
    check(actor, 9)  # reversal wins over unreadable hints
    svc.status_last_line_only = True
    check(actor, 10)  # unreadable hints win over the switch to whole

    svc.status_last_line_only = True
    actor.attached, actor.demanded, actor.readable = False, True, True
    check(actor, 41)  # the line-to-whole switch wins over the periodic deadline and changed hints
    actor.attached = True
    actor.post, actor.other = 2, 2
    check(actor, 72)  # periodic deadline wins over both changed hints
    actor.other = 3
    check(actor, 73)  # metadata still inside the full guard
    assert actor.probes['full'] == 5
    actor.post = 3
    check(actor, 77.25)  # guarded metadata wins over changed post
    svc.accounting_health.committed()
    check(actor, 79)  # accounting change by itself
    actor.post = 4
    check(actor, 80)  # post change by itself

    profile = {'caller': SEAT, 'path': MESSAGE}
    svc.status_profile = profile
    svc.status_inputs = None  # model a profile before the first successful collection
    svc.status_checked, svc.status_refresh = None, 0.0  # what the profile request sets
    profiled = []

    def run(call_svc, request, collect):
        assert call_svc is svc and request is profile
        profiled.append(request)
        call_svc.status_profile = None
        return collect()

    monkeypatch.setattr(status_profile, 'run', run)
    check(actor, 80.25)  # profile wins over first collection and the zeroed deadline
    assert profiled == [profile]

    logged = summary(actor)
    assert logged['status_checks'] == 11
    assert logged['status_requests'] == {
        'first_collection': {'full': {'ok': counts()}},
        'clock_reversal': {'full': {'ok': unchanged()}},
        'unreadable_hints': {'full': {'ok': unchanged()}},
        'line_to_whole': {'full': {'ok': unchanged()}},
        'periodic_deadline': {'full': {'ok': unchanged()}},
        'metadata_change': {'full': {'ok': unchanged(sources={'hint': 1})}},
        'profile': {'full': {'ok': unchanged()}},
        POST_TRIGGER: {'post': {'ok': unchanged(calls=2)}},
    }
    assert actor.probes == dict(attachments=10, hints=10, heartbeat=9, demand=1, ship=7, full=7, whole=7,
                                store_observation=7, beat_check=16, post=2)
    assert logged['duties']['status']['calls'] == 7
    assert logged['duties']['status_post']['calls'] == 2
    rows = [row for modes in logged['status_requests'].values() for outcomes in modes.values()
            for row in outcomes.values()]
    for key in ('calls', 'wall', 'cpu'):
        assert sum(row[key] for row in rows) == sum(row[key] for row in logged['duties'].values())


@pytest.mark.parametrize(('kept', 'post_result', 'full_result', 'mode', 'outcome', 'steps'), [
    (False, 'ok', 'ok', 'fallback_no_kept', 'ok', 1),
    (True, 'decline', 'ok', 'fallback_declined', 'ok', 2),
    (True, 'decline', 'raise', 'fallback_declined', 'failed', 2),
    (True, 'refuse', 'ok', 'post', 'failed', 1),
    (True, 'raise', 'ok', 'post', 'failed', 1),
])
def test_actual_mode_and_failure_keep_the_legacy_requested_mode(actor, kept, post_result, full_result,
                                                              mode, outcome, steps):
    check(actor, 10)
    svc = actor.service
    if not kept:
        svc.status_kept = None
    actor.post_result, actor.full_result, actor.post = post_result, full_result, 2
    check(actor, 11)
    after = 11 + steps * .25
    assert svc.next_status == pytest.approx(after + .7)
    success = int(outcome == 'ok')
    whole = success * int(mode != 'post')
    assert svc.status_refresh == (after + 30 if whole else 40.25)
    assert svc.status_inputs[0][0][1] == (2 if success else 1)
    assert actor.probes['post'] == int(kept)
    assert actor.probes['full'] == 1 + int(mode != 'post')
    assert sum(event == 'error' for event, _ in actor.logs) == int('raise' in (post_result, full_result))

    logged = summary(actor)
    assert logged['status_requests'] == {
        'first_collection': {'full': {'ok': counts()}},
        POST_TRIGGER: {mode: {outcome: counts(steps=steps, line=success, same_line=success)}},
    }
    assert logged['duties']['status']['calls'] == 1
    assert logged['duties']['status_post']['calls'] == 1
    assert logged['duties']['status_post']['wall'] == steps * .25


def test_line_baseline_crosses_rows_and_windows_while_the_whole_reading_is_published(actor, monkeypatch):
    def dump_line(value):
        assert isinstance(value, str)
        return json.dumps(value)

    monkeypatch.setattr(service_timing, 'json', SimpleNamespace(dumps=dump_line))
    check(actor, 10)
    runtime = actor.service.ship.runtime
    snapshot = status_snapshot.path(runtime)
    line = runtime / presentation.NAME
    first_whole, first_line = json.loads(snapshot.read_text()), json.loads(line.read_text())
    assert MESSAGE in json.dumps(first_whole) and SEAT in first_line['line']
    assert summary(actor)['status_requests'] == {'first_collection': {'full': {'ok': counts()}}}

    actor.seen_at = '2026-01-01T10:30:00+00:00'
    check(actor, 70)
    second_whole, second_line = json.loads(snapshot.read_text()), json.loads(line.read_text())
    assert first_whole['wall'] != second_whole['wall'] and first_line['written'] != second_line['written']
    assert second_whole['reading']['synthetic_detail']['observed_at'] == actor.seen_at
    actor.line, actor.post = 'PRIVATE-SYNTHETIC-NEW-LINE', 2
    check(actor, 71)  # post observes only the changed line
    assert json.loads(snapshot.read_text()) == second_whole
    actor.other, actor.refuse_whole, actor.seen_at = 2, True, '2026-01-01T11:00:00+00:00'
    check(actor, 76)  # a refused whole still publishes a successful line
    assert not snapshot.exists()
    actor.attached, actor.refuse_whole = False, False
    check(actor, 106.25)  # a tended headless service publishes only its line
    assert not snapshot.exists() and actor.service.status_last_line_only
    hints = actor.probes['hints']
    check(actor, 107.25)
    assert actor.probes['hints'] == hints  # headless checks wait out the refresh without reading hints
    actor.demanded, actor.seen_at, actor.line = True, OBSERVED_AT, SEAT
    check(actor, 108)  # the renewed demand collects before the periodic deadline
    assert snapshot.exists()
    actor.seen_at = '2026-01-01T12:00:00+00:00'
    check(actor, 139)  # an observed timestamp belongs to the reading
    assert json.loads(snapshot.read_text())['reading']['synthetic_detail']['observed_at'] == actor.seen_at

    logged = summary(actor)
    assert logged['status_requests'] == {
        'periodic_deadline': {'full': {'ok': counts(steps=3, calls=3, line=3, same_line=3)}},
        POST_TRIGGER: {'post': {'ok': counts(line=1)}},
        'metadata_change': {'full': {'ok': unchanged(sources={'hint': 1})}},
        'line_to_whole': {'full': {'ok': counts(line=1)}},
    }
    raw = json.dumps(logged)
    assert 'PRIVATE-SYNTHETIC' not in raw and str(runtime) not in raw
    for value in (first_line['line'], first_whole['reading']):
        assert sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() not in raw


@pytest.mark.parametrize('path, source, family', [
    ('ship.toml', 'declaration', None),
    (f'runtime/trusted/{SEAT}/launch.json', 'launch_or_pin', None),
    (f'runtime/trusted/{SEAT}/record', 'launch_or_pin', None),
    (f'runtime/seats/{SEAT}/watch-broker.json', 'hint', None),
    ('runtime/proven/check-outcomes', 'hint', None),
    ('runtime/seat-holds.json', 'service_owned', None),
    (f'runtime/trusted/{SEAT}/person-quiet.json', 'service_owned', None),
    (f'runtime/seats/{SEAT}/watch-generation', 'unknown', 'seat_watch'),
    (f'runtime/seats/{SEAT}/acts.jsonl', 'unknown', 'seat_local'),
    (f'runtime/seats/{SEAT}/person-quiet.json', 'unknown', 'seat_local'),
    (f'runtime/trusted/{SEAT}/human-wake-status.json', 'unknown', 'trusted_wake'),
    (f'runtime/trusted/{SEAT}/model-mismatch.json', 'unknown', 'trusted_alarm_or_hold'),
    ('runtime/hwa', 'unknown', 'runtime_wake'),
    ('runtime/server-recovery.json', 'unknown', 'server_recovery'),
    (f'runtime/{MESSAGE}', 'unknown', 'unmatched'),
    (f'runtime/seats/{SEAT}/home/{MESSAGE}', 'unknown', 'unmatched'),
    (f'runtime/trusted/{SEAT}/{MESSAGE}/acts.jsonl', 'unknown', 'unmatched'),
])
def test_each_metadata_source_uses_the_existing_scheduling_stamp(actor, path, source, family):
    path = actor.service.ship.folder / path
    # The same path and file identity with a changed timestamp is sufficient to schedule a reading.
    actor.metadata[path] = (1, 2, 0o100600, 3, 4, 5)
    check(actor, 10)
    actor.metadata[path] = (1, 2, 0o100600, 3, 6, 5)
    check(actor, 16)
    families = {family: 1} if family else None
    assert summary(actor)['status_requests']['metadata_change'] == {
        'full': {'ok': unchanged(sources={source: 1}, families=families)},
    }
    assert actor.probes['hints'] == actor.probes['full'] == 2


@pytest.mark.parametrize('name, kind', [
    ('acts.jsonl', 'acts'),
    ('acts-notices.jsonl', 'act_notices'),
    ('attempts', 'launch_attempts'),
    ('launch-routes', 'launch_routes'),
    ('launch-unconfirmed.json', 'launch_unconfirmed'),
    ('.moved', 'migration_mark'),
    ('pane-death.json', 'pane_death'),
    ('record-growth', 'record_growth'),
    ('request-notices.json', 'request_notices'),
    ('route-resume-held', 'route_resume_hold'),
    ('claude-scratch', 'scratch_bindings'),
    ('stalled-turn.json', 'stalled_turn'),
    ('temporary.json', 'temporary_seat'),
    ('thread-reads.json', 'thread_reads'),
    ('thread-reads-refused.txt', 'thread_read_refusal'),
    ('watch-bindings', 'watch_bindings'),
    (MESSAGE, 'unmatched'),
])
def test_trusted_other_kinds_use_only_the_exact_shallow_entry(actor, name, kind):
    path = actor.service.ship.runtime / 'trusted' / SEAT / name
    actor.metadata[path] = 1
    check(actor, 10)
    actor.metadata[path] = 2
    check(actor, 16)
    logged = summary(actor)
    assert logged['status_requests']['metadata_change'] == {
        'full': {'ok': unchanged(sources={'unknown': 1}, families={'trusted_other': 1}, kinds={kind: 1})},
    }
    assert actor.probes['hints'] == actor.probes['full'] == 2
    assert 'PRIVATE-SYNTHETIC' not in json.dumps(logged)


def test_concurrent_sources_count_once_each_per_request_even_when_publication_fails(actor):
    ship = actor.service.ship
    trusted = ship.runtime / 'trusted' / SEAT
    pin = trusted / 'record'
    local = ship.runtime / 'seats' / SEAT
    actor.metadata.update({pin: 1, local / 'watch': 1})
    check(actor, 10)
    del actor.metadata[pin]
    actor.metadata.update({ship.file: 1, ship.runtime / 'seat-holds.json': 1,
                           ship.runtime / 'retirement-status.json': 1, ship.runtime / SEAT: 1,
                           local / 'watch-generation': 1, local / 'watch-proof.json': 1,
                           local / 'carried': 1, trusted / 'acts.jsonl': 1,
                           trusted.parent / 'PRIVATE-SYNTHETIC-SECOND' / 'acts.jsonl': 1,
                           trusted / 'thread-reads.json': 1, trusted / MESSAGE: 1,
                           trusted / f'thread-reads.json.{MESSAGE}': 1})
    del actor.metadata[local / 'watch']
    actor.other, actor.post = 2, 2
    actor.full_result = 'refuse'
    check(actor, 16)
    actor.full_result = 'ok'
    check(actor, 17)
    sources = dict(declaration=1, launch_or_pin=1, hint=1, service_owned=1, unknown=1)
    families = dict(seat_watch=1, seat_local=1, trusted_other=1, unmatched=1)
    kinds = dict(acts=1, thread_reads=1, unmatched=1)
    logged = summary(actor)
    assert logged['status_requests']['metadata_change'] == {
        'full': {'failed': counts(sources=sources, families=families, kinds=kinds),
                 'ok': unchanged(sources=sources, families=families, kinds=kinds)},
    }
    assert actor.probes['hints'] == actor.probes['full'] == 3
    assert actor.probes['post'] == 0
    assert 'PRIVATE-SYNTHETIC' not in json.dumps(logged)


def test_a_readable_observation_after_unavailable_metadata_has_its_own_family(actor):
    actor.readable = False
    check(actor, 10)
    actor.readable = True
    check(actor, 16)
    assert summary(actor)['status_requests'] == {
        'first_collection': {'full': {'ok': counts()}},
        'metadata_change': {'full': {'ok': unchanged(sources={'unknown': 1}, families={'snapshot_unavailable': 1})}},
    }
    assert actor.probes['hints'] == actor.probes['full'] == 2


def test_reordered_observation_has_no_changed_path(actor):
    ship = actor.service.ship
    path = ship.runtime / 'seats' / SEAT / MESSAGE
    actor.metadata.update({path: None, ship.file: 1})
    check(actor, 10)
    actor.metadata = {ship.file: 1, path: None}
    check(actor, 16)
    assert summary(actor)['status_requests']['metadata_change'] == {
        'full': {'ok': unchanged(sources={'unknown': 1}, families={'no_changed_path': 1})},
    }


def test_adding_a_path_stamped_absent_is_a_changed_path(actor):
    check(actor, 10)
    actor.metadata[actor.service.ship.runtime / 'hwa'] = None
    check(actor, 16)
    assert summary(actor)['status_requests']['metadata_change'] == {
        'full': {'ok': unchanged(sources={'unknown': 1}, families={'runtime_wake': 1})},
    }


def work(**counts):
    return dict(dict.fromkeys(status_work.FIELDS, 0), **counts)


def test_each_request_charges_its_own_counted_work_with_its_outcome(actor):
    """Equal work can be compared: each bucket carries its prepares (a declined refresh's fallback included)."""
    check(actor, 10)
    actor.post = 2
    check(actor, 11)  # a post refresh
    actor.post_result, actor.post = 'decline', 3
    check(actor, 12)  # declined, then the full fallback: two prepares
    actor.post_result, actor.full_result, actor.post = 'raise', 'ok', 4
    check(actor, 14)  # a raised refresh is still charged, to the failed bucket
    logged = summary(actor)['status_work']
    assert logged['first_collection'] == {'full': {'ok': dict(work_states={'charged': 1}, work=work(prepares=1))}}
    post = logged[POST_TRIGGER]
    assert post['post']['ok']['work_states'] == {'charged': 1} and post['post']['ok']['work'] == work(prepares=1)
    assert post['fallback_declined']['ok']['work'] == work(prepares=2)
    assert post['post']['failed']['work_states'] == {'charged': 1}
    assert post['post']['failed']['work'] == work(prepares=1)
    assert not any('work_partial' in row for modes in logged.values() for outcomes in modes.values()
                   for row in outcomes.values())


def test_post_only_readings_are_counted_under_each_coalescing_rule_and_nothing_else_changes(actor):
    """What folding post-only readings would save: each rule a reading falls under gets its calls, time and work.
    Counted only: the readings themselves run and publish exactly as before."""
    check(actor, 10)  # the first, full reading of pass 0
    actor.post = 2
    check(actor, 11)  # after a full reading in the same pass; no earlier post reading
    actor.post = 3
    check(actor, 12)  # the same pass again, one second after the last post reading
    assert actor.probes['post'] == 2 and actor.probes['full'] == 1, 'every reading ran'
    row = summary(actor)['status_work'][POST_TRIGGER]['post']['ok']
    one = dict(calls=1, wall=.25, cpu=.125, work_states={'charged': 1}, work=work(prepares=1))
    assert row['coalescing'] == {
        'after_full_same_pass': dict(calls=2, wall=.5, cpu=.25, work_states={'charged': 2}, work=work(prepares=2)),
        'same_pass': one, 'within_full_interval': one, 'within_summary_interval': one}


def test_a_pass_between_post_readings_ends_the_same_pass_rule(actor):
    check(actor, 10)
    actor.post = 2
    check(actor, 11)
    actor.service.timings().record_duration('pass', 1.0, 0.5)
    actor.post = 3
    check(actor, 20)  # a later pass, more than the full interval after the last post reading
    row = summary(actor)['status_work'][POST_TRIGGER]['post']['ok']
    assert set(row['coalescing']) == {'after_full_same_pass', 'within_summary_interval'}
    assert row['coalescing']['within_summary_interval']['calls'] == 1
    assert row['coalescing']['after_full_same_pass']['calls'] == 1
