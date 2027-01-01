"""The posting command waits for admission of its own threshold reply, in its own open turn."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import fcntl
import os
import threading

import pytest

from quarterdeck import cli, compaction, delivery_hold, post
from quarterdeck.ship import ShipError

from .test_compaction_reply_carriage import opening, relaunched, split_down, ticking  # noqa: F401
from .test_delivery_hold import handoff, held, state, world  # noqa: F401
from .test_restart_input_proof import ship_with

pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'ticking')


@pytest.fixture
def posting(held, monkeypatch):
    w = held
    ship = w.svc.ship
    ship_with(ship.folder, w.program, 'anthropic' if w.program == 'claude' else 'openai', threshold=True)
    monkeypatch.setenv('QD_SEAT', w.seat.name)
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    clock = [0.0]
    monkeypatch.setattr(delivery_hold, 'monotonic', lambda: clock[0])
    # One filing for this post. Later sleeps only advance the clock, so a deadline that is never
    # observed does not repeat the service pass. The next send files once for itself.
    served = {'once': False}

    def publish(seconds):
        clock[0] += seconds
        if served['once']:
            return
        if w.before:
            w.before()
        with post.reading_pass(fresh=True):
            post.file_drops(post.Store(ship.runtime), ship)
        served['once'] = True
        if w.after:
            w.after()

    monkeypatch.setattr(delivery_hold, 'sleep', publish)
    w.clock = clock
    w.before = w.after = None

    def send(body, marked=False, request=w.request):
        served['once'] = False
        args = ['post', 'order', '--to', w.seat.name, '--re', request.short]
        if marked:
            args.append('--handoff')
        return cli.cmd_post(cli.build_parser().parse_args([*args, body]))

    w.send = send
    return w


@pytest.mark.parametrize('marked', (False, True))
@pytest.mark.parametrize('repeat', (False, True))
def test_confirmation_and_split_carriage(posting, marked, repeat):
    w = posting
    body = 'Synthetic final notes'
    if repeat:
        assert 'published' in w.send('Synthetic earlier notes', marked=not marked)
        previous = state(w)
    with post.reading_pass(store=w.svc.store):
        w.svc.store.all()  # a caller's old view cannot answer the confirmation
        result = w.send(body, marked)
    current = state(w)
    evidence = current.get('publication', current)
    message = w.svc.store.get(evidence['handoff'])
    if repeat:
        assert message.id != previous['handoff'] and current['until'] == previous['until']
    assert message.body == body and post.marked_handoff(w.svc.runtime, message) == marked
    assert w.request.id in result and 'same turn' in result and 'only if no protected work is open' in result
    assert result.splitlines()[-3:] == [f'Handoff: {message.id}', 'Protected work: none open', 'Handed on: none']
    assert 'exactly these three lines' in result, 'the clearance in its one-form request\'s own lines'
    assert not any(m.kind == 'report' for m in w.svc.store.replies(w.request))
    assert 'clear_report' not in evidence
    w.source[0].result()
    w.source[0].finish()
    split_down(w)
    text, carried = opening(w)
    assert body in text and message.id in carried


def test_timeout_and_late_admission_cannot_borrow_the_prior_confirmation(posting, monkeypatch):
    w = posting
    old = handoff(w)
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    result = w.send('Later synthetic notes')
    assert result.startswith('filing pending for ')
    assert f'on {w.request.id}:' in result and f'qd thread {w.request.id}' in result
    assert 'do not post again' in result and 'post the handoff again' not in result
    assert 'Protected work' not in result and 'published' not in result
    assert state(w)['handoff'] == old.id
    w.source[0].result()
    w.source[0].finish()
    post.file_drops(w.svc.store, w.svc.ship)
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] != old.id
    assert 'publication' not in state(w)
    split_down(w)
    with pytest.raises(ShipError, match='not proved'):
        opening(w)


@pytest.mark.parametrize('case', ['no proof', 'closed before', 'new turn', 'new launch', 'superseded', 'released'])
def test_no_clearance_on_missing_or_stale_evidence(posting, monkeypatch, case):
    w = posting

    def finish():
        w.source[0].result()
        w.source[0].finish()

    def next_turn():
        finish()
        w.source[0].begin('Synthetic next input')
        w.source[0].call()

    if case == 'no proof':
        monkeypatch.setattr(delivery_hold, 'prove', lambda *args: None)
    elif case == 'closed before':
        def close():
            w.before = None
            finish()
        w.before = close
    elif case == 'new turn':
        w.after = next_turn
    elif case == 'new launch':
        w.after = lambda: relaunched(w)
    elif case == 'superseded':
        def replace():
            w.after = None
            handoff(w)
        w.after = replace
    else:
        w.after = lambda: compaction.disarm(w.seat, 'Synthetic cancellation')
    result = w.send('Synthetic handoff', marked=True)
    # Neither outcome asks for another post, names a clearance, or treats a truthy pending value as success.
    assert 'post the handoff again' not in result and 'Protected work' not in result and 'published' not in result
    assert 'do not post again' in result and f'on {w.request.id}:' in result and f'qd thread {w.request.id}' in result
    assert not delivery_hold.FILING_PENDING and delivery_hold.FILING_PENDING is not True
    own = result.split()[3]
    held_now = state(w)
    observed = delivery_hold.publication(held_now, own) if held_now is not None else None
    if case in ('closed before', 'superseded'):
        # This drop's publication is not observed. Closing the turn before filing never arms it, and a
        # successor replaces the publication id. The store, or that other id, is not a refusal. The clock expires.
        assert observed is None and w.clock[0] >= delivery_hold.PUBLICATION_SECONDS
        assert result.startswith('filing pending for ') and 'unproved' not in result
    elif case == 'no proof':
        assert w.clock[0] == 0 and result.startswith('publication unproved for ')
        assert 'filing pending' not in result and 'nothing was written' not in result
    else:
        # new turn, new launch, released: this id's publication is seen, and a check refuses while time remains.
        assert observed is not None and 0 < w.clock[0] < delivery_hold.PUBLICATION_SECONDS
        assert result.startswith('publication unproved for ') and 'filing pending' not in result


def test_other_self_reply_keeps_the_ordinary_post_result(posting, monkeypatch):
    w = posting
    other = w.svc.store.new('order', 'someone', w.seat.name, 'Synthetic ordinary order')
    monkeypatch.setattr(delivery_hold, 'sleep', lambda seconds: pytest.fail('waited for an unrelated post'))
    assert 'Nothing more to do' in w.send('Ordinary synthetic answer', request=other)


def test_reservation_replaced_while_rejoining_cannot_confirm(posting, monkeypatch):
    w = posting
    original = delivery_hold.open_turn

    def replace_during_read(seat, *answered):
        turn = original(seat, *answered)
        handoff(w, proof=False)
        return turn

    w.after = lambda: monkeypatch.setattr(delivery_hold, 'open_turn', replace_during_read)
    result = w.send('Synthetic handoff')
    assert result.startswith('publication unproved for ') and f'qd thread {w.request.id}' in result
    assert 'post the handoff again' not in result and 'published' not in result and 'Protected work' not in result
    assert 0 < w.clock[0] < delivery_hold.PUBLICATION_SECONDS
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] != state(w)['handoff']


def _file_when(w, clock, ready):
    def publish(seconds):
        clock[0] += seconds
        if clock[0] >= ready:
            with post.reading_pass(fresh=True):
                post.file_drops(post.Store(w.svc.ship.runtime), w.svc.ship)

    return publish


def test_a_slow_filing_past_fifteen_seconds_is_confirmed_within_the_bound(posting, monkeypatch):
    w = posting
    clock = [0.0]
    monkeypatch.setattr(delivery_hold, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(delivery_hold, 'sleep', _file_when(w, clock, 15.1))
    result = w.send('Synthetic slow filing')
    assert 'published' in result and 'Protected work: none open' in result
    assert 15 < clock[0] < delivery_hold.PUBLICATION_SECONDS


def _recheck_at_deadline(w, monkeypatch, *, succeed):
    """Install the deadline only after the service has really filed, on the final recheck."""
    seen = []
    filings = []
    real = delivery_hold.proved
    file_drops = post.file_drops

    def at_deadline(runtime, message, proof, **kwargs):
        # The service has already filed. This call is the final recheck, and it starts while time remains.
        assert w.clock[0] < delivery_hold.PUBLICATION_SECONDS
        seen.append(message.id)
        if not succeed:
            w.clock[0] = delivery_hold.PUBLICATION_SECONDS
            return None
        outcome = real(runtime, message, proof, **kwargs)
        assert outcome is not None
        w.clock[0] = delivery_hold.PUBLICATION_SECONDS
        return outcome

    def file_once(*args, **kwargs):
        filings.append(1)
        return file_drops(*args, **kwargs)

    def install():
        monkeypatch.setattr(delivery_hold, 'proved', at_deadline)

    monkeypatch.setattr(post, 'file_drops', file_once)
    w.after = install
    return seen, filings


def test_the_final_check_must_finish_inside_the_wait(posting, monkeypatch):
    w = posting
    seen, filings = _recheck_at_deadline(w, monkeypatch, succeed=True)
    result = w.send('Synthetic notes at the deadline')
    own = result.split()[3]
    assert seen == [own] and state(w)['handoff'] == own
    assert filings == [1] and w.clock[0] == delivery_hold.PUBLICATION_SECONDS
    assert result.startswith('filing pending for ') and f'qd thread {w.request.id}' in result
    assert 'unproved' not in result and 'post the handoff again' not in result
    assert 'Protected work' not in result and 'published' not in result


def test_identical_marked_and_unmarked_replies_name_the_current_copy_and_grant_no_clearance(posting):
    w = posting
    body = 'Synthetic identical notes'
    first = w.send(body, marked=False)
    proofs = delivery_hold.proofs(w.svc.runtime)
    before = set(proofs.glob('*.json'))
    again = w.send(body, marked=False)
    marked = w.send(body, marked=True)
    short = post.short_of(state(w)['handoff'])
    assert 'published' in first and short in again and short in marked
    assert 'not posted again' in again and 'not posted again' in marked
    assert 'current publication' in again and 'current publication' in marked
    assert 'Protected work' not in again and 'published' not in again
    assert 'Protected work' not in marked and 'published' not in marked
    assert set(proofs.glob('*.json')) == before


def test_an_identical_reply_after_a_newer_body_needs_a_new_publication(posting):
    w = posting
    first = w.send('Synthetic original notes')
    renewal = w.send('Synthetic renewed notes')
    original = next(line.split(': ', 1)[1] for line in first.splitlines() if line.startswith('Handoff: '))
    renewed = state(w)['publication']['handoff']
    assert renewed != original and 'published' in renewal
    again = w.send('Synthetic original notes', marked=True)
    current = state(w)['publication']['handoff']
    assert current not in (original, renewed)
    assert original in again and 'no longer reserved' in again
    assert again.endswith(f'Handoff: {current}\nProtected work: none open\nHanded on: none')
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] == current
    blocked = w.send('Synthetic original notes')
    assert current in blocked and original not in blocked and 'not posted again' in blocked
    assert 'Protected work' not in blocked


@pytest.mark.parametrize('change', ['before filing', 'after filing'])
def test_refused_or_stale_copy_allows_one_identical_repost_with_its_own_proof(posting, monkeypatch, change):
    w = posting
    body = 'Synthetic unchanged notes'
    proved = []
    prove = delivery_hold.prove

    def spy(ship, message):
        target = prove(ship, message)
        proved.append(delivery_hold.posting_proof(target, message))
        return target

    def advance():
        w.before = w.after = None
        source = w.source[0]
        source.result()
        source.finish()
        source.begin('Synthetic next input')
        source.call()

    monkeypatch.setattr(delivery_hold, 'prove', spy)
    if change == 'before filing':
        w.before = advance
    else:
        w.after = advance
    first = w.send(body)
    original = proved[0]['drop']
    assert original in first and 'Protected work' not in first
    assert w.svc.store.get(original).body == body
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] == original
    prior = state(w)
    if change == 'before filing':
        assert prior is None and first.startswith('filing pending')
    else:
        assert prior['handoff'] == original and first.startswith('publication unproved')
    again = w.send(body, marked=True)
    assert original in again and ('no accepted publication' if prior is None else 'stale posting turn') in again
    current = proved[1]['drop']
    assert current != original and proved[1]['turn'] != proved[0]['turn']
    assert delivery_hold.publication(state(w), current)['turn'] == proved[1]['turn']
    assert again.endswith(f'Handoff: {current}\nProtected work: none open\nHanded on: none')
    if prior:
        assert state(w)['until'] == prior['until']
    blocked = w.send(body)
    assert current in blocked and original not in blocked and 'current publication' in blocked
    assert 'Protected work' not in blocked and len(proved) == 2


def test_identical_renewal_after_indexed_resume_uses_only_the_nested_publication(posting, monkeypatch):
    from .test_approved_fresh_start import receipt, retarget
    w = posting
    body = 'Synthetic indexed handoff'
    assert 'published' in w.send(body)
    prior = state(w)
    launched = retarget(w, monkeypatch, post.now())
    receipt(w, w.request, launched)
    again = w.send(body, marked=True)
    hold = state(w)
    renewed = hold['publication']
    assert prior['handoff'] in again and 'stale launch' in again
    assert renewed['kind'] == delivery_hold.RESUME_KIND and renewed['handoff'] != prior['handoff']
    assert hold['launch'] == prior['launch'] and hold['until'] == prior['until']
    assert again.endswith(f"Handoff: {renewed['handoff']}\nProtected work: none open\nHanded on: none")
    blocked = w.send(body)
    assert renewed['handoff'] in blocked and prior['handoff'] not in blocked
    assert 'current publication' in blocked and 'Protected work' not in blocked and state(w) == hold


@pytest.mark.parametrize('complete', [False, True])
def test_missing_resume_receipt_needs_complete_inventory_to_retry(posting, monkeypatch, complete):
    from .test_approved_fresh_start import retarget
    w = posting
    retarget(w, monkeypatch, post.now())
    first = handoff(w)
    assert state(w)['handoff'] == first.id
    if not complete:
        monkeypatch.setattr(post.Attempts, 'inventory_complete', lambda _: False)
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    result = w.send(first.body)
    drops = post._own_drops(w.svc.runtime, w.seat.name)
    if complete:
        [second] = drops
        assert first.id in result and 'no index receipt' in result
        assert f'filing pending for {second.id}' in result and 'Protected work' not in result
    else:
        assert_unchecked(w, result)
        assert drops == []


@pytest.mark.parametrize('field', ['owner', 'request', 'digest', 'handoff_digest'])
def test_matching_text_with_invalid_publication_or_reservation_cannot_block(posting, monkeypatch, field):
    w = posting
    old = handoff(w)
    if field == 'handoff_digest':
        data = compaction.load(w.svc.runtime, w.seat.name)
        data[field] = 'different'
        compaction.save(w.svc.runtime, w.seat.name, data)
    else:
        held = state(w)
        held[field] = 'refresh' if field == 'owner' else 'different'
        delivery_hold.save(w.svc.runtime, w.seat.name, held)
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    result = w.send(old.body)
    [pending] = post._own_drops(w.svc.runtime, w.seat.name)
    assert old.id in result and pending.id != old.id and f'filing pending for {pending.id}' in result
    assert 'Protected work' not in result


@pytest.mark.parametrize('outcome', ['timeout', 'refused'])
def test_retry_never_borrows_clearance_from_the_previous_copy(posting, monkeypatch, outcome):
    w = posting
    old = handoff(w)
    compaction.disarm(w.seat)
    if outcome == 'timeout':
        monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    else:
        monkeypatch.setattr(delivery_hold, 'prove', lambda *args: None)
    result = w.send(old.body)
    [pending] = post._own_drops(w.svc.runtime, w.seat.name)
    assert pending.id != old.id and old.id in result and 'no longer reserved' in result
    prefix = 'filing pending' if outcome == 'timeout' else 'publication unproved'
    assert f'{prefix} for {pending.id}' in result and 'do not post again' in result
    assert 'Protected work' not in result and 'published' not in result


def test_a_timed_out_drop_grants_no_clearance_when_posted_again(posting, monkeypatch):
    w = posting
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    body = 'Synthetic pending notes'
    first = w.send(body)
    proofs = delivery_hold.proofs(w.svc.runtime)
    assert len(set(proofs.glob('*.json'))) == 1 and first.startswith('filing pending for ')
    post.file_drops(w.svc.store, w.svc.ship)
    left = set(proofs.glob('*.json'))
    second = w.send(body, marked=True)
    assert 'not posted again' in second and 'Protected work' not in second and 'published' not in second
    assert set(proofs.glob('*.json')) == left
    assert post.short_of(first.split()[3]) in second


def test_another_request_sender_or_free_standing_handoff_is_posted_again(posting, monkeypatch):
    w = posting
    other = w.svc.store.new('order', 'someone', w.seat.name, 'Synthetic ordinary order')
    alien = w.svc.store.prepare('order', 'someone', w.seat.name, 'Synthetic shared words', re=w.request.id)
    w.svc.store.write(alien)
    own = w.send('Synthetic shared words')
    assert 'published' in own and 'not posted again' not in own
    monkeypatch.setattr(delivery_hold, 'sleep', lambda seconds: pytest.fail('waited for an unrelated post'))

    def posted_twice(first, second):
        assert 'Nothing more to do' in first and 'Nothing more to do' in second
        assert 'not posted again' not in first and 'not posted again' not in second
        assert first.split()[1] != second.split()[1]

    posted_twice(w.send('Ordinary synthetic answer', request=other),
                 w.send('Ordinary synthetic answer', request=other))
    posted_twice(w.send('Free-standing synthetic handoff', marked=True, request=other),
                 w.send('Free-standing synthetic handoff', marked=True, request=other))
    parser = cli.build_parser()

    def plain():
        args = parser.parse_args(['post', 'order', '--to', w.seat.name, 'Synthetic self order'])
        return cli.cmd_post(args)

    posted_twice(plain(), plain())


def test_a_pending_copy_wins_over_an_earlier_filed_one(posting):
    w = posting
    seat, req = w.seat.name, w.request.id
    at = post.now()
    early = post.Message(f'ord-20261218-0101-{seat}-aaaaaa', 'order', seat, seat, at,
                         'Synthetic same body', re=req)
    late = post.Message(f'ord-20261218-0102-{seat}-bbbbbb', 'order', seat, seat, at + timedelta(seconds=5),
                        'Synthetic same body', re=req)
    other = post.Message(f'ord-20261218-0103-{seat}-cccccc', 'order', seat, seat, at + timedelta(seconds=6),
                         'Synthetic other body', re=req)
    w.svc.store.write(early)
    post.write_drop(w.svc.runtime, late)
    post.write_drop(w.svc.runtime, other)
    candidate = w.svc.store.prepare('order', seat, seat, 'Synthetic same body', re=req)
    found = post.same_handoff(w.svc.store, candidate)
    assert found.blocks and found.earlier.id == late.id and 'pending' in found.reason
    stranger = w.svc.store.prepare('order', 'someone', 'someone', 'Synthetic same body', re=req)
    assert post.same_handoff(w.svc.store, stranger) is None
    elsewhere = w.svc.store.new('order', 'someone', seat, 'Synthetic elsewhere')
    moved = w.svc.store.prepare('order', seat, seat, 'Synthetic same body', re=elsewhere.id)
    assert post.same_handoff(w.svc.store, moved) is None


def test_a_filing_between_the_drop_read_and_the_store_read_still_matches(posting, monkeypatch):
    w = posting
    body = 'Synthetic crossing notes'
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, body, re=w.request.id)
    post.write_drop(w.svc.runtime, message)
    # prepare calls get and _shorts through _loaded. Do that before the store hook exists.
    candidate = w.svc.store.prepare('order', w.seat.name, w.seat.name, body, re=w.request.id)
    real = post.Store._load_current
    real_drops = post._own_drops
    calls = []

    def load_current(store):
        if store.dir != w.svc.store.dir:
            return real(store)
        calls.append('store')
        snapshot = real(store)
        monkeypatch.setattr(post.Store, '_load_current', real)
        monkeypatch.setattr(post, '_own_drops', real_drops)
        calls.append(tuple(item.id for item in snapshot[1].get(message.re, ())))
        post.file_drops(post.Store(w.svc.ship.runtime), w.svc.ship)
        return snapshot

    def own(*args, **kwargs):
        calls.append('drops')
        found = real_drops(*args, **kwargs)
        calls.append(tuple(item.id for item in found))
        return found

    monkeypatch.setattr(post.Store, '_load_current', load_current)
    monkeypatch.setattr(post, '_own_drops', own)
    wrote = []
    found = post.claim_same_handoff(
        w.svc.store, candidate, lambda: wrote.append(post.write_drop(w.svc.runtime, candidate)))
    assert calls[:2] == ['drops', (message.id,)]
    assert calls[2] == 'store' and message.id not in calls[3]
    assert found.blocks and found.earlier.id == message.id and wrote == []
    assert not (post.drop_dir(w.svc.runtime, w.seat.name) / f'{candidate.id}.json').exists()


def test_a_drop_filed_after_the_store_read_and_before_the_drop_scan_is_named_from_the_fresh_store(
        posting, monkeypatch):
    w = posting
    body = 'Synthetic missing drop'
    monkeypatch.setattr(delivery_hold, 'PUBLICATION_SECONDS', 0)
    first = w.send(body)
    own = first.split()[3]
    assert first.startswith('filing pending for ')
    real_drops = post._own_drops
    real_load = post.Store._load_current
    phase = {'filed': False, 'ready': False}
    seen = {}

    def own_drops(runtime, seat, **kwargs):
        if not phase['filed']:
            phase['filed'] = True
            # The planning read has already run. File before this scan can see the drop.
            post.file_drops(post.Store(w.svc.ship.runtime), w.svc.ship)
            found = real_drops(runtime, seat, **kwargs)
            phase['ready'] = True
            seen['drops'] = [item.id for item in found]
            return found
        return real_drops(runtime, seat, **kwargs)

    def load_current(store):
        loaded = real_load(store)
        if phase['ready'] and store.dir == w.svc.store.dir and 'store' not in seen:
            seen['store'] = [item.id for item in loaded[1].get(w.request.id, ())]
        return loaded

    monkeypatch.setattr(post, '_own_drops', own_drops)
    monkeypatch.setattr(post.Store, '_load_current', load_current)
    proof_dir = delivery_hold.proofs(w.svc.runtime)
    proof_name = f'{own}.json'
    before = {path.name for path in proof_dir.glob('*.json')}
    assert proof_name in before and (proof_dir / proof_name).is_file()
    proved = []
    real_prove = delivery_hold.prove

    def spy(ship, message, *args, **kwargs):
        proved.append(message.id)
        return real_prove(ship, message, *args, **kwargs)

    monkeypatch.setattr(delivery_hold, 'prove', spy)
    again = w.send(body, marked=True)
    after = {path.name for path in proof_dir.glob('*.json')}
    assert own not in seen['drops'] and own in seen['store']
    assert post.short_of(own) in again and 'not posted again' in again
    assert 'published' not in again and 'Protected work' not in again
    assert proof_name not in after and after <= before and proved == []
    assert not (proof_dir / proof_name).exists()
    assert [path.name for path in post.drop_dir(w.svc.runtime, w.seat.name).glob('*.json')] == []
    assert post.Store(w.svc.ship.runtime).get(own).body == body


def test_concurrent_identical_replies_write_one_drop(posting):
    w = posting
    body = 'Synthetic concurrent notes'
    seat = w.seat.name
    prepared = [w.svc.store.prepare('order', seat, seat, body, re=w.request.id) for _ in range(2)]
    prepared[1] = replace(prepared[1], speed=post.HANDOFF_SPEED)
    gate = threading.Barrier(2)
    results = []
    errors = []

    def run(message):
        try:
            gate.wait()
            results.append(post.claim_same_handoff(
                w.svc.store, message, lambda message=message: post.write_drop(w.svc.runtime, message)))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(message,)) for message in prepared]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    drops = [found for found in post._own_drops(w.svc.runtime, seat) if found.body == body]
    assert len(drops) == 1 and sum(item is None for item in results) == 1
    blocked = next(item for item in results if item is not None)
    assert blocked.blocks and blocked.earlier.id == drops[0].id


def test_a_failed_final_check_at_the_deadline_is_pending(posting, monkeypatch):
    w = posting
    seen, filings = _recheck_at_deadline(w, monkeypatch, succeed=False)
    result = w.send('Synthetic notes refused at the deadline')
    own = result.split()[3]
    assert seen == [own] and state(w)['handoff'] == own
    assert filings == [1] and w.clock[0] == delivery_hold.PUBLICATION_SECONDS
    assert result.startswith('filing pending for ') and f'qd thread {w.request.id}' in result
    assert 'unproved' not in result and 'post the handoff again' not in result
    assert 'Protected work' not in result and 'published' not in result
    assert not delivery_hold.FILING_PENDING


def test_a_pending_duplicate_is_named_at_the_command_before_filing(posting):
    w = posting
    body = 'Synthetic pending duplicate'
    seat = w.seat.name
    pending = w.svc.store.prepare('order', seat, seat, body, re=w.request.id)
    post.write_drop(w.svc.runtime, pending)
    proofs = delivery_hold.proofs(w.svc.runtime)
    before = {path.name for path in proofs.glob('*.json')}
    drops = post.drop_dir(w.svc.runtime, seat)
    result = w.send(body, marked=True)
    assert post.short_of(pending.id) in result and 'not posted again' in result
    assert 'is pending' in result
    assert 'published' not in result and 'Protected work' not in result and 'filing pending' not in result
    assert {path.name for path in proofs.glob('*.json')} == before
    assert sorted(path.name for path in drops.glob('*.json')) == [f'{pending.id}.json']
    assert w.clock[0] == 0


def test_pending_wins_while_the_store_and_reservation_are_visible_before_publication(posting, monkeypatch):
    w = posting
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic overlap', re=w.request.id)
    assert delivery_hold.prove(w.svc.ship, message)
    post.write_drop(w.svc.runtime, message)
    admitting = delivery_hold.admitting
    seen = []

    def overlap(runtime, store, filed):
        assert filed == message and compaction.load(runtime, filed.to)['reserved'] == filed.id
        assert post._same_stored(store, filed, filed.to_json()) == 'same' and state(w) is None
        seen.append(w.send(filed.body, marked=True))
        admitting(runtime, store, filed)

    monkeypatch.setattr(delivery_hold, 'admitting', overlap)
    monkeypatch.setattr(delivery_hold, 'prove', lambda *_: pytest.fail('second proof during filing'))
    post.file_drops(w.svc.store, w.svc.ship)
    [result] = seen
    assert message.id in result and 'is pending' in result and 'Protected work' not in result
    assert state(w)['handoff'] == message.id and w.clock[0] == 0
    assert post._own_drops(w.svc.runtime, w.seat.name) == []


def assert_unchecked(w, result):
    assert 'nothing was written' in result and f'qd thread {w.request.id}' in result
    assert 'post the handoff once more' in result and 'do not post again' not in result
    assert 'published' not in result and 'Protected work' not in result
    assert 'ord-' not in result.replace(w.request.id, '')  # no invented post to look up
    assert list(delivery_hold.proofs(w.svc.runtime).glob('*.json')) == []
    assert w.clock[0] == 0


@pytest.mark.parametrize('damage', ['no turn', 'record', 'conversation', 'file', 'short file',
                                    'invalid file', 'start', 'input_at', 'renewal file'])
def test_incomplete_posting_identity_is_not_a_later_turn(posting, monkeypatch, damage):
    w = posting
    runtime, name = w.svc.runtime, w.seat.name
    old = handoff(w)
    if damage == 'renewal file':
        from .test_approved_fresh_start import receipt, retarget
        receipt(w, w.request, retarget(w, monkeypatch, post.now()))
        old = handoff(w, body='Synthetic indexed renewal')
    hold = state(w)
    evidence = delivery_hold.publication(hold, old.id)
    assert evidence['turn'] == delivery_hold.open_turn(w.seat)
    if damage == 'no turn':
        del evidence['turn']
    elif damage == 'record':
        evidence['turn']['record'] = ''
    elif damage == 'short file':
        evidence['turn']['file'].pop()
    elif damage == 'invalid file':
        evidence['turn']['file'][1] = None
    elif damage == 'renewal file':
        assert evidence['kind'] == delivery_hold.RESUME_KIND
        del evidence['turn']['file']
    else:
        del evidence['turn'][damage]
    delivery_hold.save(runtime, name, hold)
    assert state(w) == hold  # general loading still accepts this older form
    journal = compaction.load(runtime, name)
    assert journal['reserved'] == old.id
    monkeypatch.setattr(delivery_hold, 'prove', lambda *_: pytest.fail('second proof'))
    monkeypatch.setattr(post, 'write_drop', lambda *_: pytest.fail('second drop'))
    assert_unchecked(w, w.send(old.body, marked=True))
    assert not post._own_drops(runtime, name)
    assert state(w) == hold and compaction.load(runtime, name) == journal


@pytest.mark.parametrize('damage', ['hold', 'turn', 'inventory', 'changed'])
def test_indeterminate_publication_never_licenses_a_repost(posting, monkeypatch, damage):
    w = posting
    old = handoff(w)
    if damage == 'hold':
        delivery_hold.path(w.svc.runtime, w.seat.name).write_text('{')
    elif damage == 'inventory':
        (w.svc.store.dir / 'other.json').write_text(old.to_json())
    elif damage == 'turn':
        monkeypatch.setattr(delivery_hold, 'open_turn', lambda seat, *answered: None)
    else:
        original = delivery_hold.open_turn

        def change(seat, *answered):
            compaction.disarm(seat)
            return original(seat, *answered)

        monkeypatch.setattr(delivery_hold, 'open_turn', change)
    monkeypatch.setattr(delivery_hold, 'prove', lambda *_: pytest.fail('unverified replacement proof'))
    assert_unchecked(w, w.send(old.body))
    assert not post._own_drops(w.svc.runtime, w.seat.name)


def test_an_unreadable_pending_drop_is_not_treated_as_absent(posting, monkeypatch):
    w = posting
    body = 'Synthetic hidden notes'
    seat = w.seat.name
    pending = w.svc.store.prepare('order', seat, seat, body, re=w.request.id)
    post.write_drop(w.svc.runtime, pending)
    real = post.post_dir.list_children

    def listing(directory, *args, **kwargs):
        if Path(directory).name == seat:
            raise OSError('synthetic unreadable drops')
        return real(directory, *args, **kwargs)

    monkeypatch.setattr(post.post_dir, 'list_children', listing)
    result = w.send(body)
    drops = post.drop_dir(w.svc.runtime, seat)
    names = sorted(path.name for path in drops.glob('*.json'))
    assert_unchecked(w, result)
    assert names == [f'{pending.id}.json']


def test_a_present_drop_that_is_not_a_message_is_not_absence(posting):
    w = posting
    folder = post.drop_dir(w.svc.runtime, w.seat.name)
    post.post_dir.ensure_directory(folder)
    bad = folder / f'ord-20261218-0104-{w.seat.name}-dddddd.json'
    bad.write_text('{')
    assert post._own_drops(w.svc.runtime, w.seat.name) == []
    with pytest.raises(post.HandoffUnchecked, match='pending drops could not be read'):
        post._own_drops(w.svc.runtime, w.seat.name, strict=True)
    result = w.send('Synthetic hidden notes')
    names = sorted(path.name for path in folder.glob('*.json'))
    assert_unchecked(w, result)
    assert names == [bad.name]


def test_malformed_pending_fields_are_not_an_empty_drop_scan(posting):
    w = posting
    item = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic notes', re=w.request.id)
    path = post.write_drop(w.svc.runtime, replace(item, body=None))
    assert_unchecked(w, w.send(item.body))
    assert list(path.parent.glob('*.json')) == [path]


def test_a_present_drop_that_cannot_be_read_is_not_absence(posting, monkeypatch):
    w = posting
    body = 'Synthetic unreadable notes'
    seat = w.seat.name
    pending = w.svc.store.prepare('order', seat, seat, body, re=w.request.id)
    post.write_drop(w.svc.runtime, pending)
    real = post.post_dir.read_text

    def read(path, *args, **kwargs):
        if Path(path).name == f'{pending.id}.json':
            raise OSError('synthetic unreadable drop')
        return real(path, *args, **kwargs)

    monkeypatch.setattr(post.post_dir, 'read_text', read)
    assert all(item.id != pending.id for item in post._own_drops(w.svc.runtime, seat))
    with pytest.raises(post.HandoffUnchecked, match='pending drops could not be read'):
        post._own_drops(w.svc.runtime, seat, strict=True)
    result = w.send(body)
    names = sorted(path.name for path in post.drop_dir(w.svc.runtime, seat).glob('*.json'))
    assert_unchecked(w, result)
    assert names == [f'{pending.id}.json']


@pytest.mark.parametrize('proved', [False, True])
def test_a_drop_gone_between_listing_and_read_uses_the_filed_proof(posting, monkeypatch, proved):
    w = posting
    body = 'Synthetic gone notes'
    seat = w.seat.name
    message = handoff(w, body=body, proof=proved)
    post.write_drop(w.svc.runtime, message)
    candidate = w.svc.store.prepare('order', seat, seat, body, re=w.request.id)
    folder = post.drop_dir(w.svc.runtime, seat)
    real = post.post_dir.list_children

    def listing(directory, *args, **kwargs):
        found = real(directory, *args, **kwargs)
        if Path(directory) == folder:
            (folder / f'{message.id}.json').unlink(missing_ok=True)
        return found

    monkeypatch.setattr(post.post_dir, 'list_children', listing)
    wrote = []
    found = post.claim_same_handoff(
        w.svc.store, candidate, lambda: wrote.append(post.write_drop(w.svc.runtime, candidate)))
    assert found.earlier.id == message.id and found.blocks is proved
    assert len(wrote) == int(not proved)
    assert (folder / f'{candidate.id}.json').exists() is not proved
    assert w.svc.store.get(message.id).body == body


def test_an_incomplete_store_listing_is_not_absence(posting):
    w = posting
    decoy = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic other body', re=w.request.id)
    (w.svc.store.dir / 'other.json').write_text(decoy.to_json())
    result = w.send('Synthetic unseen notes')
    assert_unchecked(w, result)
    assert list(post.drop_dir(w.svc.runtime, w.seat.name).glob('*.json')) == []
    w.svc.store._cache_at = None
    w.svc.store._load_current()
    assert not w.svc.store.inventory_complete()


def test_a_busy_handoff_lock_writes_nothing(posting, monkeypatch):
    w = posting
    monkeypatch.setattr(post, 'HANDOFF_LOCK_WAIT', 0)
    folder = post.drop_dir(w.svc.runtime, w.seat.name)
    descriptor = post.post_dir.open_directory(folder, create=True)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        result = w.send('Synthetic locked notes')
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
    assert_unchecked(w, result)
    assert list(folder.glob('*.json')) == []

    def during_confirmation():
        with post._handoff_post_lock(w.svc.runtime, w.seat.name):
            pass  # the sender flock is already available before the wait

    w.before = during_confirmation
    assert 'Protected work: none open' in w.send('Synthetic locked notes')
