"""Counted fresh starts through the service alone, with one bounded outcome per filed attempt (refresh_attempts).

The durable queue publication is the only filing point: metadata alone is no attempt, and a client cut before the
publication leaves nothing to retry around. From the publication on the service owns the act; a repeat of the same act
finds that attempt and never files a rival; its outcome stays readable after the queue's evidence is gone. Generated
requests, records and seats only."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import cli, end_proof, handoff_refresh, lifecycle, post, refresh_attempts, request_queue, servicectl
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
    request_queue.save_metadata(orphan, dict(version=1, attempt='orphaned-relaunch', created_at=post.now().isoformat(),
                                             **act()))  # as enqueue writes it, then the cut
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
    monkeypatch.setattr(request_queue.secrets, 'token_hex', lambda size: '0f0f0f0f')  # its random part, repeated
    record = dict(refresh_attempts.binding(dict(attempt='fixed-relaunch-1-0f0f0f0f', **act(), created_at='x'), SEAT,
                                           {}), version=1, phase='done', outcome='done', unspent=False, updated_at='x')
    refresh_attempts._write(runtime, record)
    assert request_queue.counted_name(runtime, SEAT, datetime.now()) == 'fixed-relaunch-1-0f0f0f0f-2'
    monkeypatch.undo()
    assert request_queue.counted_name(runtime, SEAT, datetime.now()) != request_queue.counted_name(
        runtime, SEAT, datetime.now()), 'no two names alike, even in one second'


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
    settle_as_service(runtime, path, handoff_refresh.started_line(SEAT, act()['counted_request']) + '\nproof lines')
    assert request_queue.retire_answer(path) is True  # the client consumed the answer
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome'], entry['unspent']) == ('done', 'done', False)
    assert request_queue.file_counted(runtime, data(), act()) == ('settled', entry), 'a repeat retrieves; it starts nothing'


def test_a_refusal_before_any_use_is_recorded_unspent_and_a_new_attempt_keeps_the_first_outcome(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, first)
    settle_as_service(runtime, path, f'refused: {SEAT}: its counted handoff is stale: the posting launch is no longer current')
    state, second = request_queue.file_counted(runtime, data(), act())
    assert state == 'filed' and second != first
    outcomes = {entry['attempt']: (entry['phase'], entry.get('outcome'), entry['unspent'])
                for entry in refresh_attempts.lookup(runtime, SEAT)}
    assert outcomes[first] == ('refused', 'refused-stale', True) and outcomes[second][0] == 'filed'


@pytest.mark.parametrize(('proof', 'outcome'), [
    (request_queue.RESTART_SETTLEMENT, 'unknown'),
    (f'{SEAT}: relaunch request x superseded by y; never applied by this request', 'refused-superseded'),
    ('failed: worker: its fresh start failed after it began: synthetic', 'failed-after-start'),
])
def test_settlement_cancellation_and_failure_are_recorded_in_fixed_words(runtime, proof, outcome):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    refresh_attempts.started(runtime, path)
    settle_as_service(runtime, path, proof)
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert entry['outcome'] == outcome
    kept = json.dumps(refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name)))
    assert 'failed after it began' not in kept and 'never applied' not in kept and 'outcome unknown:' not in kept, (
        'no proof text kept')


def test_unknown_never_authorizes_another_filing(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    settle_as_service(runtime, path, request_queue.RESTART_SETTLEMENT)
    state, entry = request_queue.file_counted(runtime, data(), act())
    assert state == 'settled' and entry['outcome'] == 'unknown' and published(runtime) == []


def settle_as_service(runtime, path, proof):
    """What the service does at its answer: the outcome first, then the answer and retirement; where the outcome could
    not be saved, the queue's metadata is kept."""
    try:
        refresh_attempts.settle(runtime, path, proof)
        unsaved = False
    except Exception:
        unsaved = True
    request_queue.settle(path, proof, clear_claim=True, kind='relaunch', keep_metadata=unsaved)


def use_of(runtime, name, *, phase, unspent=None, minutes=0):
    record = dict(version=1, seat=SEAT, order=act()['counted_request'], handoff=act()['expected_handoff'], phase=phase,
                  at=(post.now() + timedelta(minutes=minutes)).isoformat(), launch=None,
                  why='compactions', count=2, notices=['before'])
    if unspent is not None:
        record['unspent'] = unspent
    handoff_refresh._save(runtime, record)


@pytest.mark.parametrize(('use', 'unspent'), [
    (None, True), (dict(phase='refused', unspent=True), True), (dict(phase='refused', unspent=False), False),
    (dict(phase='starting'), False), (dict(phase='done', minutes=-60), False), ('unreadable', False),
])
def test_a_refusal_is_unspent_only_by_the_per_request_use_rule(runtime, use, unspent):
    """Every use for this request, read by its request first and whatever its time, must be this seat's unspent
    refusal: a spent use older than the filing, or one that cannot be read, means spent."""
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    if use == 'unreadable':
        handoff_refresh.folder(runtime).mkdir(parents=True, exist_ok=True)
        (handoff_refresh.folder(runtime) / f"{act()['counted_request']}.json").write_text('{not a use')
    elif use is not None:
        use_of(runtime, name, **use)
    settle_as_service(runtime, path, f'refused: {SEAT}: a later turn; no deferred fresh start')
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['unspent']) == ('refused', unspent)


def test_an_outcome_that_cannot_be_saved_reads_unknown_even_after_the_answer_is_consumed(runtime, monkeypatch):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    monkeypatch.setattr(refresh_attempts, '_write', lambda *a: (_ for _ in ()).throw(OSError('synthetic')))
    settle_as_service(runtime, path, 'refused: worker: synthetic')
    monkeypatch.undo()
    assert path.with_suffix('.done').exists(), 'answered; nothing replayed'
    assert request_queue.retire_answer(path)  # consumed
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['attempt'], entry['phase']) == (name, 'unknown')
    state, again = request_queue.file_counted(runtime, data(), act())
    assert state == 'settled' and again['phase'] == 'unknown' and published(runtime) == [], 'never refiled'


def test_a_claim_left_without_its_queue_evidence_reads_unknown_never_claimed_forever(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)  # the service's claim record is written
    request_queue.retire(path, clear_claim=True)  # its queue evidence is gone with no outcome saved
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome'], entry['unspent']) == ('unknown', 'unknown', False)
    assert request_queue.file_counted(runtime, data(), act())[0] == 'settled'


def test_metadata_no_service_touched_is_no_attempt_but_one_it_claimed_is_unknown(runtime):
    orphan = queue_path(runtime, 'orphan-relaunch')
    at = post.now().isoformat()  # as enqueue writes it, before the publication that never came
    request_queue.save_metadata(orphan, dict(version=1, attempt='orphan-relaunch', attempt_seat=SEAT, created_at=at,
                                             **act()))
    assert refresh_attempts.lookup(runtime, SEAT) == []
    request_queue.save_metadata(orphan, dict(version=1, attempt='orphan-relaunch', attempt_seat=SEAT, created_at=at,
                                             **act(), claim_owner=dict(pid=1, start='1', digest='0' * 64)))
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['attempt'], entry['phase'], entry['source']) == ('orphan-relaunch', 'unknown', 'state')
    assert refresh_attempts.lookup(runtime, 'another') == [], 'seat-specific'


# -- the --release option, read from the request body ---------------------------------------------------------------

@pytest.mark.parametrize(('first', 'second'), [(True, True), (False, False), (True, False), (False, True)])
def test_the_release_option_is_compared_as_published_both_ways(runtime, first, second):
    _, name = request_queue.file_counted(runtime, data(release=first), act())
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert entry['release'] is first
    if first == second:
        assert request_queue.file_counted(runtime, data(release=second), act()) == ('pending', name)
    else:
        with pytest.raises(ShipError, match='nothing filed'):
            request_queue.file_counted(runtime, data(release=second), act())
    assert published(runtime) == [f'{name}.json']
    path = claim(runtime, name)
    assert refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name))['release'] is first
    assert json.loads(path.read_text())['release'] is first, 'the body keeps its option for the act'


# -- a client's cancellation and supersession leave the outcome to the service -------------------------------------

@pytest.mark.parametrize('route', ['cancel', 'direct'])
def test_a_client_retirement_writes_no_outcome_and_the_service_settles_it_unspent(runtime, monkeypatch, route):
    from quarterdeck.service import Service
    _, name = request_queue.file_counted(runtime, data(), act())
    path = queue_path(runtime, name)
    if route == 'cancel':
        request_queue.cancel(runtime, SEAT, name)
    else:
        with request_queue.direct(runtime, SEAT, 'fresh'):
            pass
    assert not refresh_attempts.folder(runtime, SEAT).exists(), 'no client writes an outcome'
    assert path.exists() and not path.with_suffix('.done').exists(), 'the durable intent waits for the service'
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert entry['phase'] in ('filed', 'claimed'), 'still pending: nothing rival is filed meanwhile'
    assert request_queue.file_counted(runtime, data(), act()) == ('pending', name)
    meta = request_queue.metadata(path)
    service = SimpleNamespace(runtime=runtime, log=lambda *a, **k: None, log_claim_settlement=lambda *a, **k: None)
    monkeypatch.setattr(Service, 'complete_request_notice', lambda *a, **k: None)
    monkeypatch.setattr(Service, 'log_claim_settlement', lambda *a, **k: None)
    Service.finish_request_terminal(service, path, json.loads(path.read_text()), meta)
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert entry['phase'] == 'refused' and entry['unspent'] is True and entry['outcome'] in (
        'refused-cancelled', 'refused-superseded')
    assert request_queue.file_counted(runtime, data(), act())[0] == 'filed', 'an unspent refusal: a new attempt may file'


def test_unknown_outcomes_are_never_pruned_and_count_in_the_bound(runtime):
    for index in range(refresh_attempts.BOUND):
        record = dict(refresh_attempts.binding(dict(attempt=f'unknown-{index:03d}', **act(), created_at='x'), SEAT, {}),
                      version=1, phase='unknown', outcome='unknown', unspent=False, updated_at='x')
        refresh_attempts._write(runtime, record)
    refresh_attempts.prune(runtime, SEAT)
    assert len(refresh_attempts.records(runtime, SEAT)) == refresh_attempts.BOUND
    with pytest.raises(ShipError, match='pending or unknown'):
        request_queue.file_counted(runtime, data(), act(origin=dict(ORIGIN, pid=9999)))


def test_pruning_keeps_the_bound_and_never_drops_a_pending_attempt(runtime):
    for index in range(refresh_attempts.BOUND + 3):
        record = dict(refresh_attempts.binding(dict(attempt=f'settled-{index:03d}', **act(), created_at='x'), SEAT, {}),
                      version=1, phase='done', outcome='done', unspent=False, updated_at=f'2026-12-19T12:{index:02d}')
        refresh_attempts._write(runtime, record)
    pending = dict(refresh_attempts.binding(dict(attempt='pending-one', **act(), created_at='x'), SEAT, {}),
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
    refresh_attempts.started(runtime, path)
    # A start that ended: a refusal left unspent would let a new attempt file, by design.
    settle_as_service(runtime, path, handoff_refresh.started_line(SEAT, act()['counted_request']) + '\nproof lines')
    assert request_queue.retire_answer(path)  # one waiter took it
    answer = servicectl.request_counted(runtime, data(), act())
    assert answer.startswith(f'{SEAT}: this counted fresh start already ended; nothing filed.') and name in answer


def test_two_waiters_racing_the_answer_both_read_the_outcome(runtime, monkeypatch):
    """The second waiter joined while pending; the first takes the answer just before it looks."""
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0.3)
    _, name = request_queue.file_counted(runtime, data(), act())
    path = claim(runtime, name)
    settle_as_service(runtime, path, 'refused: worker: its counted handoff is stale')
    assert request_queue.retire_answer(path)
    monkeypatch.setattr(request_queue, 'file_counted', lambda *a, **k: ('pending', name))
    answer = servicectl.request_counted(runtime, data(), act())
    assert answer.endswith(f'attempt {name}: request {act()["counted_request"]}, handoff '
                           f'{act()["expected_handoff"]}, filed {refresh_attempts.lookup(runtime, SEAT)[0]["filed_at"]}: '
                           'refused-stale, unspent; reason: its handoff was stale')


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
                  phase=phase, at=at, launch=None, why='compactions', count=2, notices=['before'])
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


# -- the plain repeat on the bound act, through the CLI: it joins, or it files nothing -------------------------------

def bound_attempt(r, handoff):
    """A counted attempt already filed for this seat's live launch, as an earlier qd fresh filed it."""
    context = dict(caller=None, origin=request_queue.launch_binding(r.seat), expected_handoff=handoff.id,
                   counted_request=handoff.re, counted_record=handoff_refresh.joined_record(r.seat))
    state, name = request_queue.file_counted(r.ship.runtime, dict(seat='worker', resume=False), context)
    assert state == 'filed'
    return name


def test_the_bound_repeat_reads_the_joined_record_now_and_a_changed_one_files_nothing(counting, monkeypatch):
    from .test_restart_input_proof import direct_fresh, handed_off
    r = counting
    monkeypatch.delenv('QD_SEAT', raising=False)
    name = bound_attempt(r, handed_off(r))
    monkeypatch.setattr(handoff_refresh, 'joined_record', lambda seat: ['/synthetic/other/record.jsonl', 7, 8])
    with pytest.raises(ShipError, match=f'already filed as attempt {name}.*nothing filed'):
        direct_fresh(r)()
    assert published(r.ship.runtime) == [f'{name}.json'] and r.launches == []


def test_the_bound_repeat_with_no_joined_record_holds(counting, monkeypatch):
    from .test_restart_input_proof import direct_fresh, handed_off
    r = counting
    monkeypatch.delenv('QD_SEAT', raising=False)
    name = bound_attempt(r, handed_off(r))
    monkeypatch.setattr(handoff_refresh, 'joined_record', lambda seat: None)
    with pytest.raises(ShipError, match=f'attempt {name} cannot be joined; held, nothing filed'):
        direct_fresh(r)()
    assert published(r.ship.runtime) == [f'{name}.json']


@pytest.mark.parametrize('meanwhile', ['settled unspent', 'gone'])
def test_an_observed_attempt_that_ends_before_admission_is_never_refiled(counting, monkeypatch, meanwhile):
    from .test_restart_input_proof import direct_fresh, handed_off
    r = counting
    monkeypatch.delenv('QD_SEAT', raising=False)
    runtime = r.ship.runtime
    name = bound_attempt(r, handed_off(r))
    observed = refresh_attempts.lookup(runtime, 'worker')
    if meanwhile == 'settled unspent':
        settle_as_service(runtime, claim(runtime, name), 'refused: worker: its counted handoff is stale')
    else:
        request_queue.retire(queue_path(runtime, name))  # gone, with no record of it at all
    real, seen = refresh_attempts.lookup, []

    def lookup(runtime_, seat):
        seen.append(1)
        return observed if len(seen) == 1 else real(runtime_, seat)  # the CLI saw it pending; admission reads now
    monkeypatch.setattr(refresh_attempts, 'lookup', lookup)
    if meanwhile == 'gone':
        with pytest.raises(ShipError, match='no longer pending and cannot be read; held, nothing filed'):
            direct_fresh(r)()
    else:
        # An idle seat's qd fresh raises a saved refusal as the act raised it, wherever the outcome is read from.
        with pytest.raises(end_proof.Held, match='already ended; nothing filed'):
            direct_fresh(r)()
    assert published(runtime) == [] and r.launches == [], 'join only: no new attempt on what it observed'


# -- a dead claim, cancelled or restarted, is unknown whatever its use shows ------------------------------------------

def stale(runtime, name, monkeypatch):
    from quarterdeck import shutdown
    path = claim(runtime, name)
    monkeypatch.setattr(shutdown, 'process_gone', lambda owner: True)  # the claim's owner has ended
    return path


@pytest.mark.parametrize('route', ['stale cancellation', 'service restart'])
def test_a_dead_claim_settles_unknown_never_unspent_even_with_no_use(runtime, monkeypatch, route):
    from quarterdeck.service import Service
    _, name = request_queue.file_counted(runtime, data(), act())
    path = stale(runtime, name, monkeypatch)
    service = SimpleNamespace(runtime=runtime, log=lambda *a, **k: None, log_claim_settlement=lambda *a, **k: None)
    monkeypatch.setattr(Service, 'complete_request_notice', lambda *a, **k: None)
    monkeypatch.setattr(Service, 'log_claim_settlement', lambda *a, **k: None)
    if route == 'stale cancellation':
        request_queue.cancel(runtime, SEAT, name)
        meta = request_queue.metadata(path)
        assert request_queue.STALE_CLAIM_ENDED in meta['terminal'] and 'cancelled' in meta['terminal']
        Service.finish_request_terminal(service, path, json.loads(path.read_text()), meta)
    else:
        Service.finish_request_terminal(service, path, json.loads(path.read_text()), request_queue.metadata(path),
                                        restarted=True)
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome'], entry['unspent']) == ('unknown', 'unknown', False)
    assert request_queue.file_counted(runtime, data(), act())[0] == 'settled', 'never refiled'


def test_cancelling_an_already_told_counted_relaunch_keeps_its_withdrawn_notice_state(runtime):
    _, name = request_queue.file_counted(runtime, data(), act())
    path = queue_path(runtime, name)
    meta = request_queue.metadata(path)
    meta['told'] = True
    request_queue.save_metadata(path, meta)
    request_queue.cancel(runtime, SEAT, name)
    kept = request_queue.metadata(path)
    assert kept['notice_terminal_state'] == 'withdrawn' and 'terminal' in kept and path.exists()


# -- join only names the one attempt it observed -------------------------------------------------------------------

def test_join_only_reports_the_observed_attempt_never_a_later_one_of_the_same_act(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    settle_as_service(runtime, claim(runtime, first), 'refused: worker: its counted handoff is stale')  # unspent
    _, second = request_queue.file_counted(runtime, data(), act())  # filed before the repeat's admission
    state, entry = request_queue.file_counted(runtime, data(), act(), join_only=first)
    assert state == 'settled' and entry['attempt'] == first and entry['unspent'] is True
    assert published(runtime) == [f'{second}.json'], 'the later attempt is neither joined nor reported'


def test_join_only_holds_where_the_observed_attempt_is_gone_though_another_exists(runtime):
    _, first = request_queue.file_counted(runtime, data(), act())
    request_queue.retire(queue_path(runtime, first))  # gone with no record
    _, second = request_queue.file_counted(runtime, data(), act())
    with pytest.raises(ShipError, match=f'attempt {first}, which this repeat would join, is no longer pending'):
        request_queue.file_counted(runtime, data(), act(), join_only=first)
    assert published(runtime) == [f'{second}.json']


# -- qd fresh's contract for the answer: the same classification wherever the outcome is read ------------------------

ENDINGS = {
    'done': (True, lambda: handoff_refresh.started_line(SEAT, act()['counted_request']) + '\nproof lines', None),
    'refused': (False, lambda: f'refused: {SEAT}: its counted handoff is stale', end_proof.Held),
    'failed': (True, lambda: 'failed: worker: its fresh start failed after it began: synthetic', ShipError),
}


def answering(runtime, monkeypatch, ending, *, consumed=False, pending=None):
    """The service answers the attempt once it is filed or joined, before the client looks; ``consumed``: another
    waiter takes the answer first, so only the saved outcome is left."""
    real = request_queue.file_counted
    started, proof, _ = ENDINGS[ending]

    def filing(runtime_, data_, context, **kwargs):
        state, found = real(runtime_, data_, context, **kwargs)
        path = claim(runtime, found)
        if started:
            refresh_attempts.started(runtime, path)
        settle_as_service(runtime, path, proof())
        if consumed:
            assert request_queue.retire_answer(path)
        return state, found
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'stale', lambda *a: False)
    monkeypatch.setattr(request_queue, 'file_counted', filing)


@pytest.mark.parametrize('read', ['immediate', 'joined', 'saved'])
@pytest.mark.parametrize('ending', ENDINGS)
def test_an_idle_seats_answer_is_classified_the_same_wherever_it_is_read(runtime, monkeypatch, ending, read):
    if read == 'joined':
        state, name = request_queue.file_counted(runtime, data(), act())  # another qd fresh filed it first
        assert state == 'filed'
    answering(runtime, monkeypatch, ending, consumed=read == 'saved')
    raised = ENDINGS[ending][2]
    if raised is None:
        assert servicectl.request_counted(runtime, data(), act(), direct=True, wait=0)
    else:
        with pytest.raises(ShipError) as error:
            servicectl.request_counted(runtime, data(), act(), direct=True, wait=0)
        assert type(error.value) is raised, 'a refusal raises Held; a failure raises ShipError'
        if read == 'joined':
            assert f'attempt {name}, already filed for this counted fresh start, is the one waited on' in str(error.value)


@pytest.mark.parametrize('ending', ENDINGS)
def test_a_working_seats_answer_is_returned_as_the_queued_request_always_was(runtime, monkeypatch, ending):
    answering(runtime, monkeypatch, ending)
    answer = servicectl.request_counted(runtime, data(), act(), wait=0)
    assert answer.startswith(ENDINGS[ending][1]().splitlines()[0])


@pytest.mark.parametrize('direct', [True, False])
def test_an_unanswered_wait_keeps_the_recorded_waiting_reason_and_the_outcome_lookup(runtime, monkeypatch, direct):
    real = request_queue.file_counted

    def filing(runtime_, data_, context, **kwargs):
        state, found = real(runtime_, data_, context, **kwargs)
        path = queue_path(runtime, found)
        request_queue.hold(path, request_queue.metadata(path), 'turn-open', 'its counted handoff turn has not ended')
        return state, found
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'stale', lambda *a: False)
    monkeypatch.setattr(request_queue, 'file_counted', filing)
    if direct:
        with pytest.raises(ShipError) as error:
            servicectl.request_counted(runtime, data(), act(), direct=True, wait=0)
        assert type(error.value) is ShipError
        words = str(error.value)
    else:
        words = servicectl.request_counted(runtime, data(), act(), wait=0)
    [name] = [entry['attempt'] for entry in refresh_attempts.lookup(runtime, SEAT)]
    assert 'waiting: its counted handoff turn has not ended' in words
    assert f'qd fresh {SEAT} --outcome {name} reads its outcome' in words and 'result is unknown' in words


def test_relaunch_itself_keeps_its_explicit_lifecycle_wait(monkeypatch):
    """qd fresh and qd restart run wholly inside lifecycle.explicit(), whatever helper stands beside relaunch."""
    seen = []

    def probe(ship, name):
        seen.append(lifecycle.explicit_wait())
        raise ShipError('synthetic probe')
    monkeypatch.setattr(cli, 'this_seat', probe)
    for resume in (False, True):
        with pytest.raises(ShipError, match='synthetic probe'):
            cli.relaunch(SimpleNamespace(), SEAT, resume)
    assert seen == [lifecycle.WAIT_SECONDS] * 2 and lifecycle.explicit_wait() == 0



# -- the start line, exactly: this seat and request, first or right after this seat's explicit-fresh line ------------

REQUEST = 'ord-19990101-0000-lead-0000'
START = f'{SEAT} started fresh on request {REQUEST}.'
PERSON = f'{SEAT} started a new conversation on the explicit fresh request.'


@pytest.mark.parametrize(('proof', 'phase'), [
    (f'{START}\nproof lines', 'done'),
    (f'{PERSON}\n{START}\nproof lines', 'done'),
    (f'{PERSON}\n{START}', 'done'),
    (f'another started a new conversation on the explicit fresh request.\n{START}', 'unknown'),  # another seat's line
    (f'{PERSON}\n{SEAT} started fresh on request ord-20300101-2200-lead-0d0a.', 'unknown'),  # another request
    (f'another started fresh on request {REQUEST}.', 'unknown'),  # another seat's start
    (f'{PERSON}\nintervening text\n{START}', 'unknown'),
    (f'proof lines\n{START}', 'unknown'),  # later in the proof
    (f'{PERSON}\r\n{START}', 'unknown'),  # not a literal LF boundary
    (f' {START}', 'unknown'),  # never stripped
    (f'{START} and more', 'unknown'),  # never a substring
    (PERSON, 'unknown'),
])
def test_only_the_exact_start_line_is_done(proof, phase):
    assert refresh_attempts.classify(proof, seat=SEAT, counted_request=REQUEST, was_started=True)[0] == phase


def test_a_person_seats_start_is_saved_done_and_returned(runtime, monkeypatch):
    answering_proof = f'{PERSON}\n{START}\nproof lines'
    real = request_queue.file_counted

    def filing(runtime_, data_, context, **kwargs):
        state, found = real(runtime_, data_, context, **kwargs)
        path = claim(runtime, found)
        refresh_attempts.started(runtime, path)
        settle_as_service(runtime, path, answering_proof)
        return state, found
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'stale', lambda *a: False)
    monkeypatch.setattr(request_queue, 'file_counted', filing)
    assert servicectl.request_counted(runtime, data(), act(), direct=True, wait=0) == answering_proof
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome']) == ('done', 'done')


# -- the request hold: one reading, and the fixed reason only for an inventory that cannot be read -----------------

HELD = 'a request that could change it is pending, or a request cannot be read'


@pytest.mark.parametrize('case', ['none', 'pending', 'unreadable', 'own only', 'own and unreadable'])
def test_the_request_hold_names_only_an_actual_unreadable_inventory(counting, case):
    from quarterdeck import compaction
    r = counting
    folder = r.ship.runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    own = folder / 'own-request.json'
    if case.startswith('own'):
        own.write_text('{"kind": "relaunch", "seat": "worker", "resume": false}')
    if case in ('unreadable', 'own and unreadable'):
        (folder / 'blocked-change.json').write_text('{')
    if case == 'pending':
        (folder / 'blocked-change.json').write_text('{"kind": "control", "seat": "worker"}')
    acting = SimpleNamespace(request=own) if case.startswith('own') else None
    reading = compaction.lifecycle_reading(r.ship.runtime, 'worker', excluding=own if acting else None)
    assert reading == {'none': None, 'pending': 'pending', 'unreadable': 'unreadable', 'own only': None,
                       'own and unreadable': 'unreadable'}[case]
    assert compaction.lifecycle_pending(r.ship.runtime, 'worker', excluding=own if acting else None) is (
        reading is not None), 'the boolean stays for its other callers'
    words = handoff_refresh.lifecycle_hold(r.seat, acting=acting)
    if reading is None:
        assert not words
    elif reading == 'pending':
        assert words == HELD, 'a readable pending action gets no reason'
    else:
        assert words == f'{HELD} (request inventory unreadable)'
