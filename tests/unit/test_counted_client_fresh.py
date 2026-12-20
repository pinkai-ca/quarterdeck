"""Counted fresh starts through the service alone, with one bounded outcome per filed attempt (refresh_attempts).

The durable queue publication is the only filing point: metadata alone is no attempt, and a client cut before the
publication leaves nothing to retry around. From the publication on the service owns the act; a repeat of the same act
finds that attempt and never files a rival; its outcome stays readable after the queue's evidence is gone. Generated
requests, records and seats only."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import cli, end_proof, handoff_refresh, post, refresh_attempts, request_queue, servicectl
from quarterdeck.ship import ShipError

SEAT = 'worker'
ORIGIN = dict(pane='%1', pid=4242, at='2026-12-19T12:00:00+00:00', harness='claude', start='100')
RECORD = ['/synthetic/worker/record.jsonl', 1, 2]


def act(**changes):
    """The filer's context for one counted act: its caller, launch, handoff, request and joined record."""
    return {**dict(caller=None, origin=ORIGIN, expected_handoff='ord-20300101-2200-lead-0d0a',
                   counted_request='ord-19990101-0000-lead-0000', counted_record=RECORD), **changes}


def data(**changes):
    return {**dict(seat=SEAT, resume=False), **changes}


def published(runtime):
    return sorted(path.name for path in (runtime / 'requests').glob('*.json'))


def queue_path(runtime, name):
    return runtime / 'requests' / f'{name}.json'


@pytest.fixture
def runtime(tmp_path):
    folder = tmp_path / 'runtime'
    (folder / 'requests').mkdir(parents=True)
    return folder


# -- the one filing point, and the cuts around it -------------------------------------------------------------------

def test_a_cut_between_metadata_and_publication_leaves_no_attempt_and_the_next_filing_succeeds(runtime):
    orphan = queue_path(runtime, 'orphaned-relaunch')
    request_queue.save_metadata(orphan, dict(version=1, attempt='orphaned-relaunch', **act()))  # then the cut
    assert refresh_attempts.lookup(runtime, SEAT) == [], 'metadata alone is no attempt'
    state, name = request_queue.file_counted(runtime, data(), act())
    assert state == 'filed' and name != 'orphaned-relaunch' and published(runtime) == [f'{name}.json']
    assert [entry['attempt'] for entry in refresh_attempts.lookup(runtime, SEAT)] == [name]


def test_a_cut_just_after_publication_before_any_service_write_is_found_and_never_filed_twice(runtime):
    state, name = request_queue.file_counted(runtime, data(), act())  # then the client is cut
    assert state == 'filed' and not refresh_attempts.folder(runtime, SEAT).exists(), 'no service write yet'
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['attempt'], entry['phase'], entry['source']) == (name, 'filed', 'queue')
    assert request_queue.file_counted(runtime, data(), act()) == ('pending', name)
    assert published(runtime) == [f'{name}.json'], 'the same act, retrieved: nothing new filed'
    assert refresh_attempts.render(runtime, SEAT, name) == (
        f"{SEAT}: attempt {name}: request {act()['counted_request']}, handoff {act()['expected_handoff']}, "
        f"filed {entry['filed_at']}: pending")


@pytest.mark.parametrize('other', [
    dict(caller='desk'), dict(counted_record=['/synthetic/worker/record.jsonl', 1, 9]),
])
def test_another_caller_or_a_changed_joined_record_on_the_same_act_is_refused_and_files_nothing(runtime, other):
    _, name = request_queue.file_counted(runtime, data(), act())
    with pytest.raises(ShipError, match=f'already filed as attempt {name}.*nothing filed'):
        request_queue.file_counted(runtime, data(), act(**other))
    assert published(runtime) == [f'{name}.json']


def test_other_options_on_the_same_act_are_refused_and_never_merged(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    with pytest.raises(ShipError, match='nothing filed'):
        request_queue.file_counted(runtime, data(release=True), act())
    assert published(runtime) == [f'{name}.json']


def test_a_different_launch_is_another_act(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    state, second = request_queue.file_counted(runtime, data(), act(origin=dict(ORIGIN, pid=4343)))
    assert state == 'filed' and second != first


def test_an_attempt_name_never_repeats_a_retained_record(runtime, monkeypatch):
    monkeypatch.setattr(request_queue, 'request_name', lambda kind, now: 'fixed-relaunch-1')
    record = dict(refresh_attempts.binding(dict(attempt='fixed-relaunch-1', **act(), created_at='x'), SEAT),
                  version=1, phase='done', outcome='done', unspent=False, updated_at='x')
    refresh_attempts._write(runtime, record)
    assert request_queue.counted_name(runtime, SEAT, datetime.now()) == 'fixed-relaunch-1-2'


# -- the service's writes, and the outcome kept past the queue ------------------------------------------------------

def claim(runtime, name):
    path = queue_path(runtime, name)
    raw = path.read_text()
    meta = request_queue.metadata(path)
    request_queue.claim(path, raw, meta)
    refresh_attempts.claimed(runtime, path, meta, json.loads(raw))
    return path


def test_the_outcome_is_saved_before_the_answer_and_survives_its_consumption(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    assert refresh_attempts.lookup(runtime, SEAT)[0]['phase'] == 'claimed'
    refresh_attempts.started(runtime, path)
    request_queue.settle(path, handoff_refresh.started_line(SEAT, act()['counted_request']) + '\nproof lines',
                         clear_claim=True, kind='relaunch')
    assert request_queue.retire_answer(path) is True  # the client consumed the answer
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome'], entry['unspent']) == ('done', 'done', False)
    assert request_queue.file_counted(runtime, data(), act()) == ('settled', entry), 'a repeat retrieves; it starts nothing'


def test_a_refusal_before_any_use_is_recorded_unspent_and_a_new_attempt_keeps_the_first_outcome(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, first)
    request_queue.settle(path, f'refused: {SEAT}: its counted handoff is stale: the posting launch is no longer current',
                         clear_claim=True, kind='relaunch')
    state, second = request_queue.file_counted(runtime, data(), act())
    assert state == 'filed' and second != first
    outcomes = {entry['attempt']: (entry['phase'], entry.get('outcome'), entry['unspent'])
                for entry in refresh_attempts.lookup(runtime, SEAT)}
    assert outcomes[first] == ('refused', 'refused-stale', True) and outcomes[second][0] == 'filed'


def test_a_started_refusal_is_spent_unless_its_own_use_says_unspent(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    refresh_attempts.started(runtime, path)
    request_queue.settle(path, f'refused: {SEAT}: a later turn; no deferred fresh start', clear_claim=True,
                         kind='relaunch')
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['unspent']) == ('refused', False)
    assert request_queue.file_counted(runtime, data(), act())[0] == 'settled'


@pytest.mark.parametrize(('proof', 'outcome'), [
    (request_queue.RESTART_SETTLEMENT, 'unknown'),
    (f'{SEAT}: relaunch request x superseded by y; never applied by this request', 'refused-superseded'),
    ('failed: worker: its fresh start failed after it began: synthetic', 'failed-after-start'),
])
def test_settlement_cancellation_and_failure_are_recorded_in_fixed_words(runtime, proof, outcome):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    refresh_attempts.started(runtime, path)
    request_queue.settle(path, proof, clear_claim=True, kind='relaunch')
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert entry['outcome'] == outcome
    kept = json.dumps(refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name)))
    assert 'failed after it began' not in kept and 'never applied' not in kept and 'outcome unknown:' not in kept, (
        'no proof text kept')


def test_unknown_never_authorizes_another_filing(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    request_queue.settle(path, request_queue.RESTART_SETTLEMENT, clear_claim=True, kind='relaunch')
    state, entry = request_queue.file_counted(runtime, data(), act())
    assert state == 'settled' and entry['outcome'] == 'unknown' and published(runtime) == []


def test_a_record_that_cannot_be_saved_still_answers_and_reads_unknown(runtime, monkeypatch):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    monkeypatch.setattr(refresh_attempts, '_write', lambda *a: (_ for _ in ()).throw(OSError('synthetic')))
    request_queue.settle(path, 'refused: worker: synthetic', clear_claim=True, kind='relaunch')
    assert path.with_suffix('.done').exists(), 'answered; nothing replayed'
    assert refresh_attempts.render(runtime, SEAT, name).endswith(': claimed'), 'the claim stands; its outcome unknown'


def test_pruning_keeps_the_bound_and_never_drops_a_pending_attempt(runtime):
    for index in range(refresh_attempts.BOUND + 3):
        record = dict(refresh_attempts.binding(dict(attempt=f'settled-{index:03d}', **act(), created_at='x'), SEAT),
                      version=1, phase='done', outcome='done', unspent=False, updated_at=f'2026-12-19T12:{index:02d}')
        refresh_attempts._write(runtime, record)
    pending = dict(refresh_attempts.binding(dict(attempt='pending-one', **act(), created_at='x'), SEAT),
                   version=1, phase='claimed', outcome=None, unspent=False, updated_at='2026-12-19T00:00')
    refresh_attempts._write(runtime, pending)
    refresh_attempts.prune(runtime, SEAT)
    kept = refresh_attempts.records(runtime, SEAT)
    assert len(kept) == refresh_attempts.BOUND and any(r['attempt'] == 'pending-one' for r in kept)
    assert not any(r['attempt'] == 'settled-000' for r in kept), 'the oldest settled went first'


def test_an_unreadable_record_holds_every_lookup(runtime):
    refresh_attempts.folder(runtime, SEAT).mkdir(parents=True)
    refresh_attempts.path(runtime, SEAT, 'broken').write_text('{not json')
    with pytest.raises(ShipError, match='cannot be read'):
        refresh_attempts.lookup(runtime, SEAT)
    with pytest.raises(ShipError):
        request_queue.file_counted(runtime, data(), act())
    assert published(runtime) == []


def test_a_request_moving_during_the_scan_is_read_again(runtime, monkeypatch):
    _, name = request_queue.file_counted(runtime, data(), act())
    real, calls = refresh_attempts._scan, []

    def moving(*args):
        calls.append(1)
        found = real(*args)
        return found if len(calls) > 1 else [dict(found[0], phase='moving')]
    monkeypatch.setattr(refresh_attempts, '_scan', moving)
    assert refresh_attempts.lookup(runtime, SEAT)[0]['phase'] == 'filed' and len(calls) >= 3


# -- the client's side: service down, two waiters, the read-only outcome --------------------------------------------

def test_with_the_service_down_nothing_is_filed_and_a_known_attempt_is_named(runtime, monkeypatch):
    monkeypatch.setattr(servicectl, 'alive', lambda *a: False)
    with pytest.raises(ShipError, match='service down.*nothing filed'):
        servicectl.request_counted(runtime, data(), act())
    assert published(runtime) == []
    _, name = request_queue.file_counted(runtime, data(), act())
    with pytest.raises(ShipError, match=f'attempt {name}'):
        servicectl.request_counted(runtime, data(), act())


def test_a_repeat_after_the_answer_was_consumed_retrieves_the_saved_outcome(runtime, monkeypatch):
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    request_queue.settle(path, 'refused: worker: its counted handoff is stale', clear_claim=True, kind='relaunch')
    assert request_queue.retire_answer(path)  # one waiter took it
    answer = servicectl.request_counted(runtime, data(), act())
    assert answer.startswith(f'{SEAT}: this counted fresh start already ended; nothing filed.') and name in answer


def test_two_waiters_racing_the_answer_both_read_the_outcome(runtime, monkeypatch):
    """The second waiter joined while pending; the first takes the answer just before it looks."""
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0.3)
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    request_queue.settle(path, 'refused: worker: its counted handoff is stale', clear_claim=True, kind='relaunch')
    assert request_queue.retire_answer(path)
    monkeypatch.setattr(request_queue, 'file_counted', lambda *a, **k: ('pending', name))
    answer = servicectl.request_counted(runtime, data(), act())
    assert answer.endswith(f'attempt {name}: request {act()["counted_request"]}, handoff '
                           f'{act()["expected_handoff"]}, filed {refresh_attempts.lookup(runtime, SEAT)[0]["filed_at"]}: '
                           'refused-stale, unspent')


def test_outcome_is_read_only_and_refuses_every_other_option():
    args = SimpleNamespace(outcome='', cancel='*', release=False, approval_form=False, approval=None, seat=SEAT)
    with pytest.raises(ShipError, match='takes no other option'):
        cli.cmd_fresh(args)


def test_outcome_lists_newest_first_and_unknown_never_claims_nothing_started(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    _, second = request_queue.file_counted(runtime, data(), act(origin=dict(ORIGIN, pid=4343)))
    lines = refresh_attempts.render(runtime, SEAT).splitlines()
    assert lines[0].endswith('newest first:') and second in lines[1] and first in lines[2]
    assert 'never means nothing started' in refresh_attempts.render(runtime, SEAT, 'no-such-attempt')


# -- the truthful notice and the direct race --------------------------------------------------------------------------

def use_record(runtime, *, minutes_ago, phase='starting'):
    at = (post.now() - timedelta(minutes=minutes_ago)).isoformat()
    record = dict(version=1, seat=SEAT, order='ord-19990101-0000-lead-0000', handoff='ord-20300101-2200-lead-0d0a',
                  phase=phase, at=at, launch='synthetic-launch', why='compactions', count=2, notices=['before'])
    handoff_refresh._save(runtime, record)
    return record


def notice_seat(runtime, monkeypatch, *, holding):
    monkeypatch.setattr(handoff_refresh, '_open_use', lambda use, seat: holding)
    return SimpleNamespace(name=SEAT, ship=SimpleNamespace(runtime=runtime))


def test_an_unsettled_start_that_holds_the_seat_says_both_conditions_and_no_release_by_time(runtime, monkeypatch):
    use_record(runtime, minutes_ago=3)
    words = handoff_refresh.unsettled_words(notice_seat(runtime, monkeypatch, holding=True))
    assert 'is not settled' in words and 'more than ten minutes after it began' in words
    assert 'Separately, request ord-19990101-0000-lead-0000 stays used' in words and 'unspent' in words
    assert 'newer handoff' not in words and 'notice' not in words


def test_a_start_that_no_longer_holds_the_seat_still_says_its_request_stays_used(runtime, monkeypatch):
    use_record(runtime, minutes_ago=30)
    seat = notice_seat(runtime, monkeypatch, holding=False)
    assert handoff_refresh.unsettled_words(seat) is None, 'nothing holds the seat and no request was named'
    words = handoff_refresh.unsettled_words(seat, 'ord-19990101-0000-lead-0000')
    assert 'is not settled' in words and 'It holds' not in words and 'stays used' in words


@pytest.fixture
def counting(tmp_path, monkeypatch):
    from .test_restart_input_proof import stand_in
    return stand_in(tmp_path, monkeypatch, threshold=True)


def test_an_idle_crew_target_goes_through_the_service_and_its_attempt_records_the_start(counting, monkeypatch):
    from .test_restart_input_proof import direct_fresh, handed_off
    r = counting
    handoff = handed_off(r)
    monkeypatch.setattr(request_queue, 'direct', lambda *a, **k: pytest.fail('a counted start never takes the direct path'))
    monkeypatch.setattr(end_proof, 'require', lambda *a: None)
    answer = direct_fresh(r)()
    [entry] = refresh_attempts.lookup(r.ship.runtime, 'worker')
    assert (entry['handoff'], entry['phase'], entry['outcome']) == (handoff.id, 'done', 'done'), answer
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1


def test_a_counted_handoff_found_by_a_start_with_no_service_request_holds(counting):
    from .test_restart_input_proof import handed_off
    r = counting
    handoff = handed_off(r)
    with pytest.raises(end_proof.Held, match=f'counted handoff {handoff.id} goes through the service'):
        r.seat.fresh()  # ordinary recovery, no request of the service behind it
    assert r.live['killed'] == [] and r.launches == []
