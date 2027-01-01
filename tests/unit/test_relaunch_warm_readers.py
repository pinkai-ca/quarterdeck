"""A fresh start's carriage read through the service's warm Store and Attempts (seat.warm_post_readers).

Generated posts and attempts only, in the stand-in seat. The service lends its own readers to one automatic fresh start
of one seat; that seat's carriage reads through them after its own independent claim, and every access keeps their
own checks. Each stage must equal the cold path exactly, whatever changed between the stages, and show the change
itself; a reply that closes between the index and the handoff choice refuses the start on each path; a lost inventory
falls back to a whole listing after real reuse; and the lent pair reaches no other seat, no other runtime and no caller
outside the scope, which is cleared whatever ends it and masked by an inner scope that lends nothing.
"""

from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import datetime
import json

import pytest

from quarterdeck import compaction, end_proof, post, post_dir, post_reads, refusal, relaunch_intent
from quarterdeck import seat as seatmod
from quarterdeck.service import Service
from quarterdeck.ship import load

from . import test_restart_input_proof as restart_proof
from .test_restart_input_proof import publish_reply, stand_in

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def _ship():
    def ship_with(tmp_path, harness, provider, human=False, refresh=False, threshold=False):
        (tmp_path / 'ship.toml').write_text(
            '[ship]\nname="synthetic"\n[pools.only]\n'
            f'provider="{provider}"\n[sessions.crew]\n'
            f"human={'true' if human else 'false'}\n"
            '[seats.worker]\nsession="crew"\n'
            f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
            + ('refresh = true\n' if refresh else '') + ('fresh_after_compactions = 2\n' if threshold else '')
            + '[seats.desk]\nsession="crew"\nrole="desk"\n'
            f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n')
        return load(tmp_path)
    return ship_with


def rig(tmp_path, monkeypatch, *, role=None, threshold=False):
    monkeypatch.setattr(restart_proof, 'ship_with', _ship())
    r = stand_in(tmp_path, monkeypatch, threshold=threshold)
    if role is not None:
        r.seat.spec = replace(r.seat.spec, role=role)  # as the fresh-after-order tests make a hand
    runtime = r.ship.runtime
    r.store, r.attempts = post.Store(runtime), post.Attempts(runtime)
    launch = r.seat.launched()
    for number in range(3):
        order = r.store.new('order', 'desk', 'worker', f'Synthetic task {number}',
                            subject=f'Synthetic subject {number}')
        r.attempts.close(r.attempts.open(order, 'worker', launch.pane, launch.pid, launch.at), 'delivered')
    # A non-obligation the seat has not been given: it stands in the carriage until a change takes it out.
    r.answer = r.store.new('answer', 'desk', 'worker', 'Synthetic answer')
    # The service's own warm pair, each read once so that its caches hold before anything changes.
    r.warm_store, r.warm_attempts = post.Store(runtime, inventory=True), post.Attempts(runtime)
    r.warm_store.all()
    r.warm_attempts.all()
    return r


def key(carriage):
    """A whole Carriage, with each carried message by its full record."""
    return (carriage.text, tuple(json.dumps(m.to_json(), sort_keys=True) for m in carriage.carried), carriage.header,
            carriage.rows, carriage.history, carriage.in_hand)


def mentions(carriage, message):
    """Whether the carriage carries MESSAGE or indexes it, read from the rows' own fields."""
    return (any(item.id == message.id for item in carriage.carried)
            or any(message.id == row.id or message.id in row.active or message.id in row.amendments
                   for row in carriage.rows))


def row_of(carriage, message):
    return next((row for row in carriage.rows if row.id == message.id), None)


def both(r, stage):
    """The same stage on the cold path and on the warm pair, in that order, at the same moment."""
    cold = stage()
    with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
        warm = stage()
    return cold, warm


@pytest.mark.parametrize('role', [None, 'hand'])
def test_each_stage_equals_the_cold_path_at_rest(tmp_path, monkeypatch, role):
    r = rig(tmp_path, monkeypatch, role=role)
    cold, warm = both(r, lambda: r.seat.carriage_preview())
    assert key(warm) == key(cold)
    if role == 'hand':
        assert cold.in_hand and cold.text  # the hand's next order, whole


@pytest.mark.parametrize('what', ['attempt replaced in place', 'receipt', 'refusal', 'new message'])
def test_a_change_between_stages_shows_on_both_paths_alike(tmp_path, monkeypatch, what):
    """Each change has an effect the carriage shows; the launch stage shows it on the warm pair as on the cold path."""
    r = rig(tmp_path, monkeypatch)
    runtime, launch = r.ship.runtime, r.seat.launched()
    attempt = None
    if what == 'attempt replaced in place':
        attempt = r.attempts.open(r.answer, 'worker', launch.pane, launch.pid, launch.at)  # open, unfinished
    cold, warm = both(r, lambda: r.seat.carriage_preview())
    assert key(warm) == key(cold)
    if what == 'new message':
        later = r.store.new('answer', 'desk', 'worker', 'Synthetic later answer')
        assert not mentions(cold, later)
    else:
        assert mentions(cold, r.answer)
    if what == 'refusal':
        before = row_of(cold, r.answer)
        assert before is not None and before.withheld == () and before.notice is None
    if what == 'attempt replaced in place':
        r.attempts.close(attempt, 'delivered')  # the same attempt file, its result written in place
    elif what == 'receipt':
        post_reads.record(runtime, 'worker', [r.answer.id])
        assert post_reads.take(runtime, 'worker', lambda: [r.answer.id]) == 1
    elif what == 'refusal':
        notices = [{'message': r.answer.id, 'id': f'rep-20300101-0000-ship-{"1" * 6}',
                    'at': datetime.now().isoformat()}]
        refusal.save(runtime, 'worker', [{'stage': 'held', 'launch': {}, 'turn': None, 'code': None, 'reason': 'test',
                                          'quarantined': [{'message': r.answer.id, 'sender': 'desk',
                                                           'kind': 'answer'}], 'notices': notices}])
    after_cold, after_warm = both(r, lambda: r.seat.carriage_preview())
    assert key(after_warm) == key(after_cold)
    assert key(after_cold) != key(cold)  # the change shows
    if what == 'new message':
        assert mentions(after_cold, later)
    elif what == 'refusal':
        # Its body is removed and its notice kept: the row stays, withheld, with the notice its sender was told.
        row = row_of(after_cold, r.answer)
        assert row is not None and row.withheld == (r.answer.id,) and row.subject is None
        assert row.notice == refusal.WITHHELD
        assert not any(item.id == r.answer.id for item in after_cold.carried)
        assert r.answer.body not in (after_cold.text or '')
        assert all(r.answer.body not in str(value) for one in after_cold.rows for value in vars(one).values())
    else:
        assert not mentions(after_cold, r.answer)


def test_a_lost_inventory_falls_back_to_a_whole_listing_after_real_reuse(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch)
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 0)  # every listing certifies at once: reuse is not timing
    listings = []
    real = post_dir.list_children

    def counted(path, *args, **kwargs):
        if str(path) == str(r.warm_store.dir):
            listings.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(post_dir, 'list_children', counted)
    r.warm_store.all()  # a certified listing, with its watch armed
    listings.clear()
    with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
        reused = r.seat.carriage_preview()
    assert listings == []  # the warm pair reused its proved reading: no listing
    r.warm_store._inventory._lose()  # drift it cannot follow
    with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
        relisted = r.seat.carriage_preview()
    assert listings  # the next read listed the store whole
    cold = r.seat.carriage_preview()
    assert key(relisted) == key(reused) == key(cold)


def test_a_real_claim_is_taken_on_its_own_read_and_the_launch_equals_the_cold_path(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch)
    printed = [m.id for m in r.store.all() if m.to == 'worker'][:2]
    post_reads.record(r.ship.runtime, 'worker', printed)
    assert post_reads.claimed(r.ship.runtime, 'worker')
    reads, takes = [], []
    original = r.warm_store.all

    def counted(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)

    took = post_reads.take

    def take(runtime, seat, party):
        before = len(reads)
        result = took(runtime, seat, party)
        takes.append((len(reads) - before, result))  # recorded here, asserted outside the carriage
        return result

    monkeypatch.setattr(r.warm_store, 'all', counted)
    monkeypatch.setattr(post_reads, 'take', take)
    with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
        launched = r.seat.carriage()  # claim=True: the claim is taken, then the carriage reads through the pair
    assert takes == [(0, len(printed))]  # one take, receipting the claim, with no read through the lent store
    assert set(printed) <= post_reads.read(r.ship.runtime, 'worker')  # the receipt stands
    assert not post_reads.claimed(r.ship.runtime, 'worker')
    assert reads  # the selection read through the lent store
    cold = r.seat.carriage_preview()  # the same state, read cold
    assert key(launched) == key(cold)


def test_a_cold_claim_reuses_its_own_store_as_the_cold_reader(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch)
    post_reads.record(r.ship.runtime, 'worker', [r.answer.id])
    chosen = []
    readers = seatmod._post_readers

    def spy(seat, cold=None):
        found = readers(seat, cold=cold)
        if seat is r.seat:  # this exact seat; monkeypatch restores the original on exit
            chosen.append((cold, found[0]))
        return found

    monkeypatch.setattr(seatmod, '_post_readers', spy)
    r.seat.carriage()  # no lent pair: the claim's own Store is the cold reader
    (cold, used), = chosen
    assert cold is not None and used is cold


def closed_between_index_and_choice(folder, monkeypatch, path):
    """One path on its own complete fixture, under its own monkeypatch context (so no patch of one path's stand-in,
    publication or hook reaches the other): the reply carried while open, then closed between the index and the
    handoff choice, and the start refused. Returns the refusal with its exact phrase, this fixture's reply and request,
    set to placeholders."""
    folder.mkdir()
    with monkeypatch.context() as own:
        return _closed_between(folder, own, path)


def _closed_between(folder, monkeypatch, path):
    r = rig(folder, monkeypatch, threshold=True)
    for _ in range(2):
        r.source.entry('system', {}, subtype='compact_boundary', compactMetadata=dict(trigger='manual'))
    compaction.tick(r.seat)
    request = compaction.decode(compaction.load(r.ship.runtime, 'worker')['request'])
    reply = publish_reply(r, r.store, request, monkeypatch)
    r.source.end('Synthetic closing answer')
    r.warm_store.all()

    def scope():
        return (seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts) if path == 'warm'
                else nullcontext())

    with scope():
        carried = r.seat.carriage_preview()
    assert reply.body in (carried.text or '')  # the original open state: carried on this path
    choose, hooked = compaction.current_reply, []

    def close_before_choice(*args, **kwargs):
        # After the index and outside post.admission (Seat.carriage has left it), before the handoff choice reads.
        # The modeled state, as test_compaction_start_owns_post closes a reserved handoff: an older copy of the
        # framework that skips the compaction protocol files the closing report. The journal's guard, which refuses an
        # ordinary post closing the reserved handoff, is not consulted; the report is still published as Store._write
        # expects, under every party's post admission, by a writer of its own. Ordinary posts and compaction are
        # unchanged; only this fixture writes so.
        hooked.append(r.store.is_open(reply))
        runtime = r.ship.runtime
        writer = post.Store(runtime)
        close = writer.prepare('report', 'worker', 'operator', 'Synthetic close', re=reply.id)
        with ExitStack() as held:
            for name in sorted(post.parties(runtime, close)):
                held.enter_context(post.admission(runtime, name))
            writer._write(close)
        hooked.append(r.store.is_open(reply))
        return choose(*args, **kwargs)

    monkeypatch.setattr(compaction, 'current_reply', close_before_choice)
    with scope():
        with pytest.raises(compaction.ReplyHeld, match='is closed') as refused:
            r.seat.carriage_preview()
    assert hooked == [True, False]  # open at the hook, closed there before the choice read it
    text = str(refused.value)
    phrase = f'its reply {reply.short} to its compaction request {request.short} is closed'
    assert phrase in text  # this fixture's reply and request, each in its place
    return text.replace(phrase, 'its reply <reply> to its compaction request <request> is closed')


def test_a_reply_closed_between_the_index_and_the_handoff_choice_refuses_alike_on_each_path(tmp_path, monkeypatch):
    """current_reply reads the request again after the index, outside post.admission, and tests is_open on the
    reply: a reply open at that moment and closed there refuses the start with the same refusal on each path, each from
    its own open fixture."""
    cold = closed_between_index_and_choice(tmp_path / 'cold', monkeypatch, 'cold')
    warm = closed_between_index_and_choice(tmp_path / 'warm', monkeypatch, 'warm')
    assert warm == cold


def test_the_pair_reaches_only_this_seat_and_runtime_and_is_cleared_whatever_ends_it(tmp_path, monkeypatch):
    r = rig(tmp_path, monkeypatch)
    with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
        assert seatmod._post_readers(r.seat) == (r.warm_store, r.warm_attempts)
        other = seatmod.Seat(r.ship, r.ship.seat('desk'), r.seat.tmux)
        store, attempts = seatmod._post_readers(other)
        assert store is not r.warm_store and attempts is not r.warm_attempts  # another seat reads cold
        with seatmod.warm_post_readers(r.seat, r.warm_store, None):  # an inner scope missing a reader lends nothing
            assert seatmod._WARM_POST.get() is None
            store, attempts = seatmod._post_readers(r.seat)
            assert store is not r.warm_store and attempts is not r.warm_attempts
        assert seatmod._post_readers(r.seat) == (r.warm_store, r.warm_attempts)  # the outer pair, restored
    elsewhere = post.Store(tmp_path / 'elsewhere' / 'runtime', inventory=True)
    with seatmod.warm_post_readers(r.seat, elsewhere, r.warm_attempts):
        store, _ = seatmod._post_readers(r.seat)
        assert store is not elsewhere  # a pair of another runtime is never read
    with pytest.raises(RuntimeError):
        with seatmod.warm_post_readers(r.seat, r.warm_store, r.warm_attempts):
            raise RuntimeError('synthetic failure inside the fresh start')
    assert seatmod._WARM_POST.get() is None
    store, attempts = seatmod._post_readers(r.seat)
    assert store is not r.warm_store and attempts is not r.warm_attempts  # outside the scope: cold, as before


@pytest.mark.parametrize('ends', ['returns', 'raises'])
def test_the_service_lends_its_pair_to_this_fresh_start_alone(tmp_path, monkeypatch, ends):
    r = rig(tmp_path, monkeypatch)
    service = Service(r.ship, r.seat.tmux)
    seen = []

    def fresh(**kwargs):
        seen.append(seatmod._WARM_POST.get())
        if ends == 'raises':
            raise RuntimeError('synthetic failure')
        return 'synthetic proof'

    monkeypatch.setattr(r.seat, 'fresh', fresh)
    monkeypatch.setattr(relaunch_intent, 'section', lambda *a, **k: nullcontext())
    monkeypatch.setattr(end_proof, 'automatic', lambda: nullcontext())
    try:
        if ends == 'raises':
            with pytest.raises(RuntimeError):
                Service._fresh_closed_order(service, r.seat)
        else:
            Service._fresh_closed_order(service, r.seat)
    finally:
        service.ledger.close()
    runtime = r.ship.runtime.absolute()
    assert seen == [(runtime, 'worker', service.store, service.attempts)]
    assert seatmod._WARM_POST.get() is None
