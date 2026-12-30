"""Generated local orders through the posting, handoff and carriage paths."""

from dataclasses import replace
from datetime import timedelta, timezone
import json

import pytest

from quarterdeck import carriage_plan, cli, compaction, delivery_hold, output, post, post_sender, post_threads
from quarterdeck import durable, post_dir, post_index, post_lookup, post_timer, post_view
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
    store = w.svc.store
    message = store.prepare('order', post.SHIP, w.seat.name, BODY, timer=UNIT, **fields)
    post.write_drop(w.svc.runtime, message)
    post.file_drops(store, w.svc.ship)
    found = store.get(message.id)
    assert found.timer == UNIT
    return found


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
    unlabelled = replace(marked, timer=None)
    assert marked.to_json() == unlabelled.to_json()
    assert (store.dir / f'{marked.id}.json').read_text() == unlabelled.to_json()
    assert post.Message.from_json(marked.to_json()).timer is None
    assert set(post.delivered_forms(unlabelled)) <= set(post.delivered_forms(marked))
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


def staged(runtime):
    store = post.Store(runtime)
    order = store.prepare('order', post.SHIP, 'worker', BODY, subject='Fictional round', timer=UNIT)
    drop = post.write_drop(runtime, order)
    raw = replace(order, timer=None).to_json().encode()
    assert drop.read_bytes() == raw
    assert post.Message.from_json(raw.decode()).timer is None
    assert not post_timer.filed(runtime, order).exists()
    assert not store.all()
    return store, order, drop


@pytest.mark.parametrize('cut', ['before mark', 'before order', 'after order'])
def test_a_cut_during_filing_never_exposes_an_unmarked_order_or_loses_the_drop(tmp_path, monkeypatch, cut):
    runtime = tmp_path / 'runtime'
    store, order, drop = staged(runtime)
    path = store.dir / drop.name
    mark = post_timer.filed(runtime, order)
    rename, write = post_dir.rename, durable.replace_file

    def interrupt_mark(source, destination):
        if destination == mark and cut == 'before mark':
            raise OSError('synthetic interruption')
        rename(source, destination)

    def interrupt_order(destination, text, **kwargs):
        if destination == path:
            assert not path.exists() and post_timer.view(runtime, replace(order, timer=None)).timer == UNIT
            if cut == 'before order':
                raise OSError('synthetic interruption')
        write(destination, text, **kwargs)
        if destination == path and cut == 'after order':
            raise OSError('synthetic interruption')

    with monkeypatch.context() as interrupted:
        interrupted.setattr(post_dir, 'rename', interrupt_mark)
        interrupted.setattr(durable, 'replace_file', interrupt_order)
        post.file_drops(store)
    assert drop.exists() and mark.exists() == (cut != 'before mark')
    assert path.exists() == (cut == 'after order')
    if path.exists():
        assert post.Store(runtime).get(order.id).timer == UNIT
    post.file_drops(store)
    assert not drop.exists() and path.read_bytes() == order.to_json().encode()
    only, = post.Store(runtime).canonical_inventory()
    assert only.id == order.id and only.timer == UNIT


@pytest.mark.parametrize('fault', ['absent', 'truncated', 'other unit type', 'other id', 'changed digest', 'new drop'])
def test_only_the_matching_drop_can_supply_the_label(tmp_path, fault):
    runtime = tmp_path / 'runtime'
    store, message, drop = staged(runtime)
    mark, = (runtime / 'post/timer-drops').glob('*.json')
    if fault == 'new drop':
        durable.replace_file(drop, message.to_json())  # another file with even the same bytes
    elif fault == 'absent':
        mark.unlink()
    elif fault == 'truncated':
        mark.write_text('{')
    else:
        change = {'other unit type': dict(unit=42), 'other id': dict(message='fictional-other'),
                  'changed digest': dict(sha256='0' * 64)}[fault]
        mark.write_text(json.dumps(dict(json.loads(mark.read_text()), **change)))
    post.file_drops(store)
    only, = store.all()
    assert only.id == message.id and only.timer is None and store.is_open(only)
    assert not drop.exists() and not post_timer.filed(runtime, message).exists()


def test_a_filed_mark_names_exactly_one_immutable_order(tmp_path):
    runtime = tmp_path / 'runtime'
    store, message, drop = staged(runtime)
    post.file_drops(store)
    plain = replace(message, timer=None)
    for change in [dict(body='Different synthetic body'), dict(to='other'), dict(at=message.at + timedelta(seconds=1)),
                   dict(due='another instant'), dict(speed='now'), dict(subject='Changed')]:
        assert post_timer.view(runtime, replace(plain, **change)).timer is None
    other = store.new('order', post.SHIP, 'worker', BODY)
    post_timer.filed(runtime, other).write_bytes(post_timer.filed(runtime, message).read_bytes())
    assert post.Store(runtime).get(other.id).timer is None
    post_timer.filed(runtime, message).write_text('{')
    assert post.Store(runtime).get(message.id).timer is None
    assert len(post.Store(runtime).all()) == 2


def test_an_older_filer_cannot_add_a_label_to_an_already_stored_order(tmp_path):
    runtime = tmp_path / 'runtime'
    store, message, drop = staged(runtime)
    store.write(post.Message.from_json(drop.read_text()))
    post.file_drops(store)
    assert not drop.exists() and not post_timer.filed(runtime, message).exists()
    assert post.Store(runtime).get(message.id).timer is None


def _watch_hooks(monkeypatch, path, label):
    seen = []
    protect, admit, hold = compaction.protect_closure, compaction.admitting, delivery_hold.admitting

    def watch(name, message):
        seen.append((name, message.timer, path.exists(), label.exists(), id(message)))

    def wrapped_protect(runtime, message):
        watch('protect', message)
        return protect(runtime, message)

    def wrapped_admit(runtime, message):
        watch('admit', message)
        return admit(runtime, message)

    def wrapped_hold(runtime, store, message):
        watch('hold', message)
        return hold(runtime, store, message)

    monkeypatch.setattr(compaction, 'protect_closure', wrapped_protect)
    monkeypatch.setattr(compaction, 'admitting', wrapped_admit)
    monkeypatch.setattr(delivery_hold, 'admitting', wrapped_hold)
    return seen


def test_hooks_read_the_label_again_before_the_order_is_written(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, order, drop = staged(runtime)
    path = store.dir / drop.name
    label = post_timer.filed(runtime, order)
    seen = _watch_hooks(monkeypatch, path, label)
    post.file_drops(store)
    assert [row[0] for row in seen] == ['protect', 'admit', 'hold']
    assert all(row[1] == UNIT and row[3] for row in seen)
    assert seen[0][2] is False and seen[1][2] is False and seen[2][2] is True
    assert seen[0][4] == seen[1][4] == seen[2][4]
    assert path.read_bytes() == replace(order, timer=None).to_json().encode()
    assert 'timer' not in json.loads(path.read_text())
    assert post.Store(runtime).get(order.id).timer == UNIT


def test_an_already_filed_label_is_left_unchanged(tmp_path):
    runtime = tmp_path / 'runtime'
    store, order, drop = staged(runtime)
    label = post_timer.filed(runtime, order)
    label.parent.mkdir(parents=True)
    label.write_bytes(b'{"kept":1}\n')
    before = label.read_bytes()
    pending, = (runtime / 'post/timer-drops').glob('*.json')
    post.file_drops(store)
    assert label.read_bytes() == before and pending.exists()
    wire = (store.dir / drop.name).read_bytes()
    assert wire == replace(order, timer=None).to_json().encode()
    assert post.Store(runtime).get(order.id).timer is None and not drop.exists()


def test_an_unmarked_ship_order_stays_ordinary(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    order = store.prepare('order', post.SHIP, 'worker', BODY, subject='Fictional round')
    drop = post.write_drop(runtime, order)
    path = store.dir / drop.name
    label = post_timer.filed(runtime, order)
    seen = _watch_hooks(monkeypatch, path, label)
    post.file_drops(store)
    assert [row[1] for row in seen] == [None, None, None]
    assert not label.exists() and not drop.exists()
    assert path.read_bytes() == order.to_json().encode()
    assert 'timer' not in json.loads(path.read_text())
    assert post.Store(runtime).get(order.id).timer is None


def test_an_unreadable_pending_proof_cannot_become_a_late_label(held, monkeypatch):
    w = held
    hand = handoff(w)
    compaction.prepare_ready(w.seat, w.request.id, hand.id)
    prepared = compaction.load(w.svc.runtime, w.seat.name)
    assert prepared['attestation'] is not None
    store = w.svc.store
    message = store.prepare('order', post.SHIP, w.seat.name, BODY, timer=UNIT)
    drop = post.write_drop(w.svc.runtime, message)
    pending = post_timer._pending(w.svc.runtime, message, post_dir.metadata(drop))
    label = post_timer.filed(w.svc.runtime, message)
    read_bytes = post_dir.read_bytes
    missed = {'pending': False}

    def unreadable_once(path, limit=None):
        if path == pending and not missed['pending']:
            missed['pending'] = True
            raise OSError('synthetic unreadable proof')
        return read_bytes(path, limit)

    decided = {}
    admit = compaction.admitting

    def watch_admit(runtime, viewed):
        if viewed.id == message.id:
            decided['timer'] = viewed.timer
        return admit(runtime, viewed)

    monkeypatch.setattr(post_dir, 'read_bytes', unreadable_once)
    monkeypatch.setattr(compaction, 'admitting', watch_admit)
    post.file_drops(store, w.svc.ship)
    stored = store.get(message.id)
    journal = compaction.load(w.svc.runtime, w.seat.name)
    assert missed['pending'] is True and decided['timer'] is None
    assert stored.timer is decided['timer']
    assert journal['attestation'] is None and journal['ready'] is None
    assert journal['reason'] == 'new incoming work; prepare a new handoff and renew readiness'
    assert not label.exists() and pending.exists() and not drop.exists()
    assert post_timer._read(pending, replace(message, timer=None)) == UNIT
    wire = (store.dir / f'{message.id}.json').read_bytes()
    assert wire == replace(message, timer=None).to_json().encode()
    assert 'timer' not in json.loads(wire)


def test_thread_lookup_and_a_local_copy_read_the_same_label(tmp_path):
    runtime = tmp_path / 'runtime'
    store, order, drop = staged(runtime)
    post.file_drops(store)
    with post_index.MessageIndex(store) as index:
        assert index.get(order.id).timer == UNIT
    thread = post_threads.whole(store, order.id, 'worker')
    data = dict(vars(thread), messages=[order.to_json()])
    assert post_lookup._thread_from_wire(data, runtime).messages[0].timer == UNIT
    view = post_view.refresh(runtime, 'worker')
    assert (view / 'store' / drop.name).read_bytes() == order.to_json().encode()
    assert post.Store(view.parent).get(order.id).timer == UNIT
