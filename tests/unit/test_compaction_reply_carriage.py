"""A fresh start with no handoff bound to it carries the ending conversation's proved reply to its compaction request.

Generated records only, through the delivery hold's world (tests.unit.test_delivery_hold): a real Service and seat with
a launch on file, a threshold request, and the seat's own handoff proved at drop time and published. The split
``qd down`` then ``qd up --fresh`` is, here, the retirement's own mark (Seat._mark_launch_retired, on the start attempt
whose 'go' names the launch), the launch file it then removes, and the ordinary lifecycle disarm ``qd up`` makes; the
real commands on a real seat are tests/integration/test_compaction_reply_down_up.py."""

from dataclasses import replace
from datetime import timedelta
import itertools

import pytest

from quarterdeck import compaction, delivery_hold, post, refusal, start_attempt
from quarterdeck.seat import Launched
from quarterdeck.ship import ShipError

from .test_delivery_hold import handoff, held, world  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'ticking')


@pytest.fixture
def ticking(held, monkeypatch):
    """Each post a microsecond after the one before, on the world's own clock: which reply is newest is never left
    to a tie between two posts of the same time, broken by their random ids."""
    base, count = post.now, itertools.count(1)
    monkeypatch.setattr(post, 'now', lambda: base() + timedelta(microseconds=next(count)))


def older_marked(w, body='Older synthetic marked handoff'):
    message = replace(w.svc.store.prepare('order', w.seat.name, w.seat.name, body), speed='fresh')
    w.svc.store.write(message)
    assert post.marked_handoff(w.svc.runtime, message)
    return message


def retire(w):
    """The launch on file retired by proof, as a down does: its start's 'go' names it, the mark, then the file goes."""
    trusted, launched = w.seat.trusted, w.seat.launched()
    attempt = start_attempt.begin(trusted, w.seat.name, server=None, copy=None)
    attempt.decide(start_attempt.GO, dict(launch=start_attempt.launch_digest(trusted), pane=launched.pane,
                                          pid=launched.pid, start=launched.start, at=launched.at,
                                          boot=start_attempt.boot_id()))
    w.seat._mark_launch_retired()
    assert attempt.retired() is not None
    (trusted / 'launch.json').unlink()
    assert w.seat.launched() is None


def split_down(w):
    """A down's retirement, then what qd up does before its launch (cli: the ordinary lifecycle disarm)."""
    retire(w)
    compaction.disarm(w.seat, adopt_successor=True)


def relaunched(w, minutes=5):
    later = Launched('%2', 456, (post.now() + timedelta(minutes=minutes)).isoformat(), 'synthetic', None,
                     [w.seat.spec.harness], 'synthetic', harness=w.seat.spec.harness, start='2')
    later.write(w.seat.trusted / 'launch.json')


def opening(w):
    text, carried = w.seat.first_message()
    return text, [m.id for m in carried]


@pytest.mark.parametrize('down', [True, False], ids=['down-then-up-fresh', 'launch-on-file'])
def test_the_newer_unmarked_reply_is_carried_and_never_the_older_marker(held, down):
    w = held
    older = older_marked(w)
    hand = handoff(w, body='Current synthetic compaction reply')
    assert hand.speed is None and delivery_hold.load(w.svc.runtime, w.seat.name)['handoff'] == hand.id
    if down:
        split_down(w)
        data = compaction.load(w.svc.runtime, w.seat.name)
        assert data['reserved'] is None and hand.id in data['used'], 'the disarm released the reservation'
    text, carried = opening(w)
    assert text.count(hand.body) == 1 and older.body not in text
    assert older.id in carried and older.id in text, 'the older marker stays open, by its index line alone'


def test_a_superseding_unproved_reply_holds_before_launch(held):
    w = held
    older_marked(w)
    handoff(w, body='First synthetic compaction reply')
    later = handoff(w, proof=False, body='Later synthetic compaction reply')
    split_down(w)
    with pytest.raises(ShipError, match=f'its reply {later.short} .* is not proved .*; not started'):
        w.seat.first_message()


def test_a_reply_without_its_proof_holds_and_nothing_older_stands_in(held):
    w = held
    older_marked(w)
    hand = handoff(w, proof=False)
    assert delivery_hold.load(w.svc.runtime, w.seat.name) is None
    split_down(w)
    with pytest.raises(ShipError, match=f'its reply {hand.short} to its compaction request {w.request.short} '
                                        'is not proved by its publication'):
        w.seat.first_message()


def test_a_reservation_alone_never_proves_the_reply(held):
    w = held
    older_marked(w)
    hand = handoff(w, proof=False, body='Reserved synthetic reply')
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] == hand.id
    assert delivery_hold.load(w.svc.runtime, w.seat.name) is None
    with pytest.raises(ShipError, match=f'its reply {hand.short} .* is not proved by its publication'):
        w.seat.first_message()


@pytest.mark.parametrize('where', ['journal', 'hold'])
def test_an_absent_reply_that_the_evidence_names_holds(held, where):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    if where == 'hold':
        split_down(w)  # its disarm settles the journal's pending intents first: the reply goes after it
        assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] is None
    else:
        delivery_hold.path(w.svc.runtime, w.seat.name).unlink()
    (w.svc.store.dir / f'{hand.id}.json').unlink()  # the reply its reservation names is gone
    with pytest.raises(ShipError, match=f'its reserved reply {hand.short} to its compaction request '
                                        f'{w.request.short} is absent; not started'):
        w.seat.first_message()
    assert older.id  # the older marker never stands in


@pytest.mark.parametrize('state, outcome', [('expired', None), ('done', 'has already been used'),
                                            ('taken', 'not yet settled'), ('failed', 'not yet settled'),
                                            ('cancelled', 'is not proved by its publication')])
def test_the_holds_own_state_decides_as_its_publication_reader_does(held, state, outcome):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    data = delivery_hold.load(w.svc.runtime, w.seat.name)
    data['state'] = state
    delivery_hold.save(w.svc.runtime, w.seat.name, data)
    if outcome is None:
        text, _ = opening(w)
        assert hand.body in text and older.body not in text
    else:
        with pytest.raises(ShipError, match=outcome):
            w.seat.first_message()


@pytest.mark.parametrize('fault', ['another-start', 'no-start'])
def test_a_publication_whose_turn_does_not_name_the_ending_launchs_start_proves_nothing(held, fault):
    w = held
    hand = handoff(w)
    split_down(w)
    data = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert data['turn']['start'] == '1', 'the publication names its posting turn and launch start'
    if fault == 'another-start':
        data['turn'] = {**data['turn'], 'start': 'another'}
    else:
        data['turn'] = {key: value for key, value in data['turn'].items() if key != 'start'}
    delivery_hold.save(w.svc.runtime, w.seat.name, data)
    with pytest.raises(ShipError, match=f'its reply {hand.short} .* is not proved by its publication'):
        w.seat.first_message()


def test_a_publication_on_another_boot_proves_no_posting_launch(held, monkeypatch):
    w = held
    hand = handoff(w)
    split_down(w)
    monkeypatch.setattr(delivery_hold, 'boot', lambda: 'another-boot')
    with pytest.raises(ShipError, match=f'its reply {hand.short} .* was published on another boot'):
        w.seat.first_message()


def test_a_reserved_newer_reply_that_is_absent_holds_though_an_older_proved_one_exists(held):
    w = held
    older = handoff(w, body='Older proved synthetic reply')
    newer = handoff(w, proof=False, body='Newer reserved synthetic reply')
    assert compaction.load(w.svc.runtime, w.seat.name)['reserved'] == newer.id
    assert delivery_hold.load(w.svc.runtime, w.seat.name)['handoff'] == older.id
    (w.svc.store.dir / f'{newer.id}.json').unlink()
    with pytest.raises(ShipError, match=f'its reserved reply {newer.short} .* is absent'):
        w.seat.first_message()


def test_a_reservation_and_a_publication_that_disagree_hold(held):
    w = held
    older = handoff(w, body='Older proved synthetic reply')
    newer = handoff(w, proof=False, body='Newer reserved synthetic reply')
    with pytest.raises(ShipError, match=f'its reservation names {newer.short} but its publication names '
                                        f'{older.short}'):
        w.seat.first_message()


def test_a_proved_superseding_publication_is_carried(held):
    w = held
    older = handoff(w, body='Older proved synthetic reply')
    newer = handoff(w, proof=False, body='Newer superseding synthetic reply')
    data = delivery_hold.load(w.svc.runtime, w.seat.name)
    later = post.now() + timedelta(seconds=1)
    data['publication'] = dict(handoff=newer.id, request=w.request.id, owner='compaction', launch=data['launch'],
                               digest=delivery_hold.digest(newer), at=later.isoformat(),
                               turn={**data['turn'], 'input_at': later.isoformat()})
    delivery_hold.save(w.svc.runtime, w.seat.name, data)  # as _replace_publication records a newer proof
    assert delivery_hold.load(w.svc.runtime, w.seat.name)['publication']['handoff'] == newer.id
    split_down(w)
    text, _ = opening(w)
    assert newer.body in text and older.body not in text


def test_a_down_with_no_retirement_mark_holds_an_open_compaction_reply(held):
    w = held
    older_marked(w)
    hand = handoff(w)
    (w.seat.trusted / 'launch.json').unlink()  # no start attempt names it: the launch now ending is not proved
    with pytest.raises(ShipError, match=f'the launch now ending cannot be identified, so whether its compaction '
                                        f'reply {hand.short} is current is unknown'):
        w.seat.first_message()


def test_an_unreadable_journal_holds_an_open_compaction_reply(held):
    w = held
    older_marked(w)
    hand = handoff(w)
    split_down(w)
    compaction.path(w.svc.runtime, w.seat.name).write_text('not a journal')
    with pytest.raises(ShipError, match=f'its compaction journal cannot be read, and its delivery hold of the launch '
                                        f'now ending names {hand.short}'):
        w.seat.first_message()


def test_an_unreadable_journal_holds_an_open_compaction_reply_without_a_hold(held):
    w = held
    older_marked(w)
    hand = handoff(w, proof=False)
    split_down(w)
    compaction.path(w.svc.runtime, w.seat.name).write_text('not a journal')
    with pytest.raises(ShipError, match=f'its compaction journal cannot be read, so whether its compaction reply '
                                        f'{hand.short} is current is unknown'):
        w.seat.first_message()


@pytest.mark.parametrize('reply', ['absent', 'closed'])
def test_an_unreadable_journal_with_a_matching_hold_holds_though_its_reply_is_gone(held, reply):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    if reply == 'absent':
        (w.svc.store.dir / f'{hand.id}.json').unlink()
    else:
        w.svc.store.new('report', w.seat.name, post.SHIP, 'Synthetic handoff done', re=hand.id)
    compaction.path(w.svc.runtime, w.seat.name).write_text('not a journal')
    with pytest.raises(ShipError, match=f'its compaction journal cannot be read, and its delivery hold of the launch '
                                        f'now ending names {hand.short}'):
        w.seat.first_message()
    assert older.id


def test_an_unreadable_journal_and_an_old_launchs_hold_keep_the_ordinary_choice(held):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    w.svc.store.new('report', w.seat.name, post.SHIP, 'Synthetic handoff done', re=hand.id)
    relaunched(w)  # the hold is of the launch before: unrelated to the one now ending
    compaction.path(w.svc.runtime, w.seat.name).write_text('not a journal')
    assert older.body in opening(w)[0]


def test_an_unreadable_journal_with_no_compaction_reply_keeps_the_ordinary_choice(held):
    w = held
    older = older_marked(w)
    split_down(w)
    compaction.path(w.svc.runtime, w.seat.name).write_text('not a journal')
    assert older.body in opening(w)[0]


@pytest.mark.parametrize('fault', ['journal-missing', 'no-request', 'counted-launch-incomplete',
                                   'request-not-the-ships-own'])
def test_a_hold_of_the_ending_launch_the_journal_does_not_bear_out_holds_and_no_older_marker_stands_in(held, fault):
    w = held
    older = older_marked(w)
    ordinary = w.svc.store.new('order', w.seat.name, w.seat.name, 'Older ordinary synthetic self-order')
    hand = handoff(w)
    split_down(w)
    path = compaction.path(w.svc.runtime, w.seat.name)
    if fault == 'journal-missing':
        path.unlink()
    else:
        data = compaction.load(w.svc.runtime, w.seat.name)
        if fault == 'no-request':
            data['request'] = None
        elif fault == 'counted-launch-incomplete':
            data['source_launch'] = {**data['source_launch'], 'pid': None}
        else:
            request = post.Message.from_json(data['request'])
            data['request'] = replace(request, body=request.body + ' altered').to_json()
        compaction.save(w.svc.runtime, w.seat.name, data)
    words = {'journal-missing': 'its compaction journal is missing',
             'no-request': 'its compaction journal names no request',
             'counted-launch-incomplete': "its journal's counted launch is not whole",
             'request-not-the-ships-own': "its journal's request is not the ship's own stored threshold request"}
    with pytest.raises(ShipError, match=f'its delivery hold of the launch now ending names {hand.short} .*'
                                        f'{words[fault]}; not started'):
        w.seat.first_message()
    assert older.id and ordinary.id


def test_a_normal_start_with_no_request_and_no_hold_keeps_the_ordinary_choice(held):
    w = held
    older = older_marked(w)
    split_down(w)
    delivery_hold.path(w.svc.runtime, w.seat.name).unlink(missing_ok=True)
    compaction.path(w.svc.runtime, w.seat.name).unlink()
    assert older.body in opening(w)[0]


def test_a_reply_to_a_legacy_threshold_request_is_never_the_ordinary_choice(held):
    w = held
    legacy = w.svc.store.new('order', post.SHIP, w.seat.name, compaction.LEGACY_THRESHOLD_BODY)
    earlier = replace(w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Legacy generation marked reply',
                                          re=legacy.id), speed='fresh')
    w.svc.store.write(earlier)
    ordinary = w.svc.store.new('order', w.seat.name, w.seat.name, 'Ordinary synthetic self-order')
    data = compaction.load(w.svc.runtime, w.seat.name)
    data.update(request=None, reserved=None, handoff_digest=None, protocol_requests=[])
    compaction.save(w.svc.runtime, w.seat.name, data)
    text, _ = opening(w)
    assert earlier.body not in text and ordinary.body in text


def test_a_closed_reply_holds_visibly(held):
    w = held
    older_marked(w)
    hand = handoff(w)
    split_down(w)
    w.svc.store.new('report', w.seat.name, post.SHIP, 'Synthetic handoff done', re=hand.id)
    with pytest.raises(ShipError, match=f'its reply {hand.short} .* is closed; not started'):
        w.seat.first_message()


def test_no_reply_carries_no_handoff_and_says_so(held):
    w = held
    older = older_marked(w)
    split_down(w)
    text, carried = opening(w)
    assert older.body not in text and older.id in carried
    assert f'qd > no handoff carried: no reply to its compaction request {w.request.short} to carry' in text


def test_a_refused_reply_is_not_typed_and_nothing_older_stands_in(held, monkeypatch):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    monkeypatch.setattr(refusal, 'excluded', lambda runtime, name: {hand.id})
    text, carried = opening(w)
    assert hand.body not in text and older.body not in text and hand.id not in carried
    assert f'its reply {hand.short} to its compaction request {w.request.short} was refused' in text


def test_a_later_launch_never_reuses_the_earlier_generations_reply(held):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    assert hand.body in opening(w)[0]
    relaunched(w)  # the fresh launch that carried it, before the service observes its successor
    text, carried = opening(w)
    assert hand.body not in text and hand.id in carried, 'its own generation alone carries it'
    assert older.body in text, 'the unrelated marker keeps its ordinary rule'


def test_an_earlier_generations_marked_compaction_reply_is_never_the_ordinary_choice(held):
    w = held
    earlier = replace(w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Earlier generation marked reply',
                                          re=w.request.id), speed='fresh')
    w.svc.store.write(earlier)
    ordinary = w.svc.store.new('order', w.seat.name, w.seat.name, 'Ordinary synthetic self-order')
    data = compaction.load(w.svc.runtime, w.seat.name)
    data.update(request=None, reserved=None, handoff_digest=None)  # a later generation's journal: no request yet
    assert w.request.id in data['protocol_requests']
    compaction.save(w.svc.runtime, w.seat.name, data)
    text, _ = opening(w)
    assert earlier.body not in text and ordinary.body in text


def test_no_compaction_request_keeps_the_ordinary_marker_rule(held):
    w = held
    older = older_marked(w)
    ordinary = w.svc.store.new('order', w.seat.name, w.seat.name, 'Newer ordinary synthetic self-order')
    data = compaction.load(w.svc.runtime, w.seat.name)
    data['request'] = None
    compaction.save(w.svc.runtime, w.seat.name, data)
    text, _ = opening(w)
    assert older.body in text and ordinary.body not in text


def test_an_explicitly_bound_start_keeps_its_own_handoff(held):
    w = held
    older = older_marked(w)
    hand = handoff(w)
    split_down(w)
    w.seat.bound_handoff = older.id  # an explicit or counted start that bound another of its own handoffs
    try:
        with pytest.raises(ShipError, match=f'its bound handoff {older.id} is not open to carry'):
            w.seat.first_message()  # the bound rule, unchanged: its handoff must be the newest open self-order
        w.seat.bound_handoff = hand.id  # the automatic path binds the journal's reservation
        text, _ = opening(w)
        assert hand.body in text and older.body not in text
    finally:
        w.seat.bound_handoff = None


def test_a_resumed_start_types_no_handoff_and_is_not_held(held):
    w = held
    older_marked(w)
    handoff(w, proof=False)
    split_down(w)
    text, _ = w.seat.first_message(resume_id='synthetic')
    assert 'Synthetic durable handoff' not in text
