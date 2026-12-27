"""Generated local orders through the posting, handoff and carriage paths."""

from dataclasses import replace
from datetime import timedelta, timezone
import json

import pytest

from quarterdeck import carriage_plan, cli, compaction, delivery_hold, output, post, post_sender, post_threads
from quarterdeck.ship import ShipError

from .test_compaction_protocol import world  # noqa: F401
from .test_delivery_hold import carried, handoff, held, ordinary, waiting  # noqa: F401
from .test_delivery_hold_routine import asked, at, holds, notice, refused, successor, until  # noqa: F401
from .test_group_post import forum  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

UNIT = 'fictional-daily-round'
BODY = 'Check the fictional schedule.'


def outside(ship, monkeypatch, *options, to='worker', kind='order'):
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(post_sender, 'seat_session', lambda ship: None)
    monkeypatch.setattr(cli, 'delivery_note', lambda *_: 'synthetic delivery')
    args = cli.build_parser().parse_args(['post', kind, '--to', to, *options, BODY])
    return cli.cmd_post(args)


def timer(w, **fields):
    return notice(w, BODY, kind='order', timer=UNIT, **fields)


def test_only_the_marked_local_order_waits_and_the_index_names_its_unit(held, monkeypatch, tmp_path):
    w = held
    ship = w.svc.ship
    hand = handoff(w)
    for options in ([], ['--timer', UNIT]):
        outside(ship, monkeypatch, '--from', 'ship', '--subject', UNIT, *options)
        post.file_drops(w.svc.store, ship)
    store = post.Store(ship.runtime)
    pair = [m for m in store.for_seat(w.seat.name) if m.body == BODY]
    marked, = [m for m in pair if m.timer]
    plain, = [m for m in pair if not m.timer]
    assert marked.timer == UNIT and marked.sender == plain.sender == post.SHIP
    assert marked.id not in waiting(w) and plain.id in waiting(w)
    assert holds(w, marked) and not holds(w, plain)
    assert json.loads(marked.to_json())['timer'] == UNIT
    assert 'timer' not in json.loads(plain.to_json())
    legacy = dict(id=plain.id, kind='order', to=w.seat.name, at=plain.at.isoformat(), body=BODY,
                  re=None, subject=UNIT, due=None, speed=None)
    legacy['from'] = post.SHIP
    original = json.dumps(legacy, indent=2) + '\n'
    assert post.Message.from_json(original) == plain and plain.to_json() == original
    assert f' · timer {UNIT}' in post.typed([marked]) and ' · timer ' not in post.typed([plain])
    assert f'timer {UNIT}' in post.inbox_text(store, w.seat.name, open_only=True)
    assert post.typed([marked]) in post.delivered_forms(marked)
    assert marked.id in successor(w) and plain.id not in successor(w)
    assert carried(w).count(marked.id) == 1 and marked.id not in w.svc.attempts.latest()

    w.seat.bound_handoff = hand.id
    with delivery_hold.taken_into(ship.runtime, w.seat.name) as taken:
        assert taken['handoff'] == hand.id
        opening = w.seat.carriage_preview()
        assert opening.carried.count(marked) == 1
        launch = replace(w.seat.launched(), pane='%2', pid=124, start='2', at=post.now().isoformat())
        launch.write(w.seat.trusted / 'launch.json')
        # Supply the same receipt as the immediate opening after a successful launch.
        attempt = w.svc.attempts.open(marked, w.seat.name, launch.pane, launch.pid, launch.at)
        w.svc.attempts.close(attempt, 'launch', post_threads.INDEXED_LAUNCH_DETAIL)
    assert delivery_hold.load(ship.runtime, w.seat.name)['state'] == 'done'
    plan = carriage_plan.build(opening.rows, handoff=opening.text or '', header=opening.header,
                               directory=tmp_path / 'index', limit=100000)
    rows = [json.loads(line) for line in plan.opening.splitlines() if line.startswith('{')]
    row, = [r for r in rows if r['id'] == marked.id]
    assert row['timer'] == UNIT and row['active'].count(marked.id) == 1
    assert 'timer' not in next(r for r in rows if r['id'] == plain.id)
    thread = post_threads.whole(store, marked.id, w.seat.name)
    assert f'timer {UNIT}' in post_threads.render(thread)
    assert output.value(thread)['messages'][0]['timer'] == UNIT
    assert 'timer' not in output.value(post_threads.whole(store, plain.id, w.seat.name))['messages'][0]
    inbox = output.value(post.inbox_reading(store, w.seat.name))
    by_id = {message['id']: message for message in inbox['open']}
    assert by_id[marked.id]['timer'] == UNIT and 'timer' not in by_id[plain.id]
    # The launch receipt prevents another delivery. Only a report closes the order.
    receipt, = w.svc.attempts.for_message(marked.id)
    assert receipt.result == 'launch'
    assert marked.id not in waiting(w) and store.is_open(marked)
    store.new('report', w.seat.name, post.SHIP, 'Synthetic completion', re=marked.id)
    assert not store.is_open(marked)


def test_only_the_ship_root_of_a_local_group_order_names_the_timer(forum, monkeypatch):
    outside(forum, monkeypatch, '--from', 'ship', '--timer', UNIT, to='reviewers')
    store = post.Store(forum.runtime)
    post.file_drops(store, forum)
    root, = store.open_for('lead')
    copies = [m for m in store.all() if m.re == root.id]
    assert root.timer == UNIT and root.sender == post.SHIP
    assert len(copies) == 4 and all(m.timer is None and m.sender == 'lead' for m in copies)


@pytest.mark.parametrize('kind,sender,unit', [
    ('report', 'ship', UNIT), ('question', 'ship', UNIT), ('resend', 'ship', UNIT),
    ('order', 'operator', UNIT), ('order', 'ship', ''), ('order', 'ship', 'two names'),
    ('order', 'ship', 'a/b'), ('order', 'ship', 'x' * 256),
])
def test_timer_is_a_unit_on_a_ship_order_only(world, monkeypatch, kind, sender, unit):
    with pytest.raises(ShipError, match='--timer'):
        outside(world.svc.ship, monkeypatch, '--from', sender, '--timer', unit, kind=kind)


def test_a_seats_own_order_cannot_take_a_timer_label(world, monkeypatch):
    monkeypatch.setenv('QD_SEAT', world.seat.name)
    monkeypatch.setattr(cli, 'load_ship', lambda args: world.svc.ship)
    args = cli.build_parser().parse_args(['post', 'order', '--to', 'worker', '--timer', UNIT, BODY])
    with pytest.raises(ShipError, match='--timer'):
        cli.cmd_post(args)


def test_timer_cannot_be_sent_to_another_ship(world, monkeypatch):
    from quarterdeck import fleet_post
    monkeypatch.setattr(fleet_post, 'validate_target', lambda *a, **k: ('worker', 'elsewhere'))
    with pytest.raises(ShipError, match='--timer'):
        outside(world.svc.ship, monkeypatch, '--from', 'ship', '--timer', UNIT, to='worker@elsewhere')


def test_timer_arriving_during_preparation_preserves_the_exact_handoff(held):
    w = held
    hand = handoff(w)
    act = compaction.prepare_ready(w.seat, w.request.id, hand.id)
    message = timer(w)
    assert message.id in successor(w)
    assert w.svc.answer({'kind': 'resend', 'message': message.id}) == delivery_hold.RESEND_HELD.format(
        short=message.short, seat=w.seat.name)
    assert message.id not in w.svc.attempts.latest()
    compaction.arm(w.seat, **act)
    assert compaction.load(w.svc.runtime, w.seat.name)['ready'] == act['binding']


@pytest.mark.parametrize('release', ['refusal', 'unspent refusal', 'deadline', 'cancel'])
def test_a_compaction_timer_is_released_once(held, release, monkeypatch):
    check_release(held, release, monkeypatch)


@pytest.mark.parametrize('release', ['refusal', 'unspent refusal', 'deadline', 'cancel'])
def test_a_refresh_timer_is_released_once(asked, release, monkeypatch):
    check_release(asked, release, monkeypatch)


def check_release(w, release, monkeypatch):
    handoff(w)
    message = timer(w)
    assert message.id not in waiting(w) and message.id in successor(w)
    if release == 'deadline':
        at(monkeypatch, until(w))
    elif release == 'cancel':
        delivery_hold.cancel(w.svc.runtime, w.seat.name)
    else:
        refused(w, unspent=release == 'unspent refusal')
    assert waiting(w).count(message.id) == 1 and message.id not in successor(w)
    attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    w.svc.attempts.close(attempt, 'delivered')
    assert message.id not in waiting(w) and message.id not in successor(w)


def test_timer_waits_only_after_publication_and_never_past_the_original_deadline(held, monkeypatch):
    w = held
    older = timer(w)
    assert older.id in waiting(w)
    handoff(w)
    deadline = until(w)
    work = ordinary(w)
    delivery_hold.take_over(w.svc.runtime, w.svc.store, w.seat.name, now=post.now())
    at(monkeypatch, deadline - timedelta(microseconds=1))
    assert older.id in successor(w) and older.id not in waiting(w)
    at(monkeypatch, deadline)
    assert until(w) == deadline and waiting(w).count(older.id) == 1
    assert older.id not in successor(w) and work.id in successor(w)


def test_fast_due_alarms_questions_and_operator_posts_still_go(held):
    w = held
    handoff(w)
    deadline = until(w).astimezone(timezone(timedelta(hours=-6)))
    later = (deadline + timedelta(microseconds=1)).isoformat()
    passing = [timer(w, speed='now'), timer(w, speed='interrupt'),
               timer(w, due=deadline.isoformat()), timer(w, due='unreadable'),
               timer(w, due=(deadline - timedelta(minutes=1)).isoformat()),
               notice(w, 'Synthetic alarm'), notice(w, BODY, kind='question'),
               ordinary(w, BODY, sender='operator'), notice(w, BODY, kind='order', due=later)]
    held_later = timer(w, due=later)
    ready, saved = set(waiting(w)), successor(w)
    for message in passing:
        assert message.id in ready and message.id not in saved and not holds(w, message)
    assert held_later.id not in ready and held_later.id in saved and holds(w, held_later)
