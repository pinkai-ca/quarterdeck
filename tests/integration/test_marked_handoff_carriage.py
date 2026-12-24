"""A generated marked self-order through filing, watches and synthetic fresh starts."""

from dataclasses import replace
from datetime import timedelta
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck import cli, fleet_post, fresh_handoff, hand_door, human_wake, post, post_threads, watch_broker
from quarterdeck import ship as shipmod
from quarterdeck.seat import Seat
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from tests.unit.test_hand_open_context import AT, world
from tests.unit.test_watch_broker import armed

from .test_refresh_handoff_held import opening, ship, up  # noqa: F401  (ship is the drydock fixture)


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
BASE = 'bbaec0a96b6c715649df6130b27ea3b8c975b45c'
SUPPORTED_READER = '130409b434a5ace6a21c6c401afeccdf3dd0a76b'


def marked(store, name, body='Synthetic handoff.\nExact second line with café.', **fields):
    return replace(store.prepare('order', name, name, body, **fields), speed='fresh')


def file_marked(ship, store, message):
    drop = post.write_drop(ship.runtime, message)
    original = drop.read_bytes()
    assert not post.file_drops(store, ship)
    assert not drop.exists()
    assert (store.dir / f'{message.id}.json').read_bytes() == original
    assert store.get(message.id) == message
    return original


def post_args(ship, *args):
    return ['--ship', str(ship.folder), 'post', *args]


def test_filing_preserves_bytes_readable_with_the_pre_support_decoder(ship, tmp_path, monkeypatch, capsys):
    store = post.Store(ship.runtime)
    request = store.new('order', 'operator', 'worker-1', 'Synthetic task')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    body = 'Synthetic handoff.\nExact second line with café.'
    source = tmp_path / 'handoff.md'
    source.write_text(body, encoding='utf-8')
    assert cli.main(post_args(ship, 'order', '--to', 'worker-1', '--handoff', '--re', request.short,
                              '--subject', 'Conversation handoff', '--body-file', str(source))) == 0
    drop, = post.drop_dir(ship.runtime, 'worker-1').glob('*.json')
    original = drop.read_bytes()
    assert not post.file_drops(store, ship)
    assert not drop.exists()
    handoff = store.get(drop.stem)
    assert post.marked_handoff(ship.runtime, handoff)
    assert handoff.body == body and handoff.re == request.id
    assert (store.dir / drop.name).read_bytes() == original
    receipt = capsys.readouterr().out
    assert receipt.startswith(f'Posted {handoff.short} to worker-1. Nothing more to do: the ship files it.')
    assert 'conversation handoff · held for a fresh start' in receipt
    assert body in post_threads.render(post_threads.whole(store, request.id, 'worker-1'))
    assert store.is_open(handoff)
    assert cli.main(post_args(ship, 'report', '--to', post.SHIP, '--re', handoff.short, 'Synthetic done')) == 0
    assert not post.file_drops(store, ship)
    assert not store.is_open(handoff)
    decoder = tmp_path / 'post_message.py'
    decoder.write_bytes(subprocess.check_output(['git', 'show', f'{BASE}:src/quarterdeck/post_message.py'],
                                                cwd=Path(__file__).parents[2]))
    proof = '''
from datetime import datetime
import sys
from post_message import Message

raw = sys.stdin.buffer.read()
message = Message.from_json(raw.decode('utf-8'))
identifier, parent, sender, body, when, subject, speed = sys.argv[1:]
assert (message.id, message.re, message.sender, message.to, message.kind, message.body,
        message.at, message.subject, message.speed) == (identifier, parent, sender, sender, 'order', body,
                                                       datetime.fromisoformat(when), subject, speed)
assert message.to_json().encode('utf-8') == raw
'''
    subprocess.run([sys.executable, '-B', '-c', proof, handoff.id, request.id, handoff.sender, handoff.body,
                    handoff.at.isoformat(), handoff.subject, handoff.speed], cwd=tmp_path, input=original, check=True)
    with pytest.raises(ShipError, match='no speed'):
        store.prepare('order', 'worker-1', 'worker-1', 'Synthetic task', speed='fresh')



def test_writer_filing_and_carriage_use_the_supported_rollback_reader(ship, tmp_path, monkeypatch):
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    assert cli.main(post_args(ship, 'order', '--handoff', '--to', 'worker-1', 'Marked synthetic note.')) == 0
    assert cli.main(post_args(ship, 'order', '--to', 'worker-1', 'Ordinary synthetic self-order.')) == 0
    rollback = tmp_path / 'rollback'
    archive = subprocess.check_output(['git', 'archive', SUPPORTED_READER, 'src/quarterdeck'],
                                      cwd=Path(__file__).parents[2])
    with tarfile.open(fileobj=io.BytesIO(archive)) as saved:
        saved.extractall(rollback, filter='data')
    proof = """
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from quarterdeck import post, ship as shipmod
from quarterdeck.seat import Seat

ship = shipmod.load(Path(sys.argv[2]))
name = 'worker-1'
store = post.Store(ship.runtime)
drops = {path.name: path.read_bytes() for path in post.drop_dir(ship.runtime, name).glob('*.json')}
assert len(drops) == 2 and not post.file_drops(store, ship)
for filename, original in drops.items():
    assert (store.dir / filename).read_bytes() == original

marked, = [m for m in store.all() if post.marked_handoff(ship.runtime, m)]
ordinary, = [m for m in store.all() if m.speed is None]
attempts = post.Attempts(ship.runtime)
assert attempts.undelivered(store, name) == [ordinary]
assert set(attempts.undelivered(store, name, for_launch=True)) == {ordinary, marked}
text, opened = post.wait(ship.runtime, name)
assert ordinary.body in text and marked.body not in text
assert [attempt.message for attempt in opened] == [ordinary.id]
seat = Seat(ship, ship.seat(name), None)
fresh, _ = seat.first_message()
resumed, _ = seat.first_message(resume_id='synthetic')
assert fresh.count(marked.body) == 1 and ordinary.body not in fresh
assert marked.id in resumed and marked.body not in resumed
"""
    subprocess.run([sys.executable, '-IB', '-c', proof, str(rollback / 'src'), str(ship.folder)],
                   cwd=tmp_path, check=True)


@pytest.mark.parametrize('speed', ['--now', '--interrupt'])
def test_writer_rejects_a_second_speed(ship, monkeypatch, capsys, speed):
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    with pytest.raises(SystemExit) as stopped:
        cli.main(post_args(ship, 'order', '--handoff', speed, '--to', 'worker-1', 'Synthetic note'))
    assert stopped.value.code == 2
    assert 'not allowed with argument --handoff' in capsys.readouterr().err
    assert not list(post.drop_dir(ship.runtime, 'worker-1').glob('*.json'))


@pytest.mark.parametrize('kind', ['question', 'answer', 'report', 'ack', 'resend'])
def test_writer_rejects_other_post_kinds(ship, monkeypatch, capsys, kind):
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    assert cli.main(post_args(ship, kind, '--handoff', '--to', 'worker-1', 'Synthetic note')) == 2
    assert '--handoff requires post order' in capsys.readouterr().err
    assert not list(post.drop_dir(ship.runtime, 'worker-1').glob('*.json'))


@pytest.mark.parametrize('sender', [None, 'undeclared', 'worker-1'])
def test_writer_requires_a_declared_non_hand_sender(ship, monkeypatch, capsys, sender):
    if sender is not None:
        monkeypatch.setenv('QD_SEAT', sender)
    if sender == 'worker-1':
        ship.file.write_text(ship.file.read_text().replace('role = "worker"', 'role = "hand"', 1))
    flags = () if sender is not None else ('--from', 'worker-1')
    assert cli.main(post_args(ship, 'order', '--handoff', '--to', 'worker-1', *flags, 'Synthetic note')) == 2
    assert '--handoff requires a declared non-hand seat' in capsys.readouterr().err
    assert not list(post.drop_dir(ship.runtime, 'worker-1').glob('*.json'))


@pytest.mark.parametrize('target', ['desk', 'operator', 'ship', 'workers'])
def test_writer_requires_a_local_self_recipient(ship, monkeypatch, capsys, target):
    if target == 'workers':
        with ship.file.open('a') as declaration:
            declaration.write('\n[groups.workers]\nmembers = ["worker-1"]\nlead = "captain"\n')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    assert cli.main(post_args(ship, 'order', '--handoff', '--to', target, 'Synthetic note')) == 2
    assert '--handoff requires a local order addressed to the posting seat' in capsys.readouterr().err
    assert not list(post.drop_dir(ship.runtime, 'worker-1').glob('*.json'))


def test_writer_keeps_a_marked_post_on_the_callers_ship(ship, monkeypatch, capsys):
    def generated_peer(name):
        folder = ship.folder.with_name(name)
        folder.mkdir()
        (folder / 'ship.toml').write_text(ship.file.read_text().replace('name = "drydock"', f'name = "{name}"', 1))
        return shipmod.load(folder)

    source, peer = generated_peer('alpha'), generated_peer('peer')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    monkeypatch.setenv('QD_SHIP', str(source.folder))
    cmd = ('order', '--handoff', '--to')
    assert cli.main(post_args(source, *cmd, 'worker-1@peer', 'Synthetic note')) == 2
    assert 'requires a local order addressed to the posting seat' in capsys.readouterr().err
    assert cli.main(post_args(peer, *cmd, 'worker-1', 'Synthetic note')) == 2
    assert 'must be posted on the seat' in capsys.readouterr().err
    assert not list(post.drop_dir(source.runtime, 'worker-1').glob('*.json'))
    assert not list(post.drop_dir(peer.runtime, 'worker-1').glob('*.json'))

    assert cli.main(post_args(source, *cmd, 'worker-1@alpha', 'Synthetic local note')) == 0
    store = post.Store(source.runtime)
    assert not post.file_drops(store, source)
    handoff, = store.all()
    assert post.marked_handoff(source.runtime, handoff)
    assert handoff.to == handoff.sender == 'worker-1'


@pytest.mark.parametrize('kind, target', [('order', 'desk'), ('question', 'worker-1'), ('order', 'worker-1@another')])
def test_a_marker_on_any_other_message_is_invalid(ship, kind, target):
    store = post.Store(ship.runtime)
    ordinary = store.prepare(kind, 'worker-1', target, 'Synthetic work')
    invalid = replace(ordinary, speed='fresh')
    drop = post.write_drop(ship.runtime, invalid, seat='worker-1')
    assert not post.marked_handoff(ship.runtime, invalid)
    assert ('drop/worker-1', post.DROP_HANDOFF_REASON) in post.file_drops(store, ship)
    assert drop.exists() and not (store.dir / f'{invalid.id}.json').exists()
    assert any(post.DROP_HANDOFF_REASON in line for line in post.drop_alarms(ship.runtime))


@pytest.mark.parametrize('name', ['worker-1', 'undeclared'])
def test_filing_a_marker_requires_a_current_non_hand_seat(ship, name):
    ship.file.write_text(ship.file.read_text().replace('role = "worker"', 'role = "hand"', 1))
    store = post.Store(ship.runtime)
    handoff = marked(store, name)
    drop = post.write_drop(ship.runtime, handoff)
    assert (f'drop/{name}', post.DROP_HANDOFF_REASON) in post.file_drops(store)
    assert drop.exists() and not (store.dir / f'{handoff.id}.json').exists()


def test_a_filed_handoff_keeps_its_disposition_when_the_declaration_cannot_be_read(ship, monkeypatch):
    store = post.Store(ship.runtime)
    handoff = marked(store, 'worker-1')
    file_marked(ship, store, handoff)

    def unreadable(*args, **kwargs):
        raise OSError('synthetic declaration read failure')

    monkeypatch.setattr(shipmod, '_from_text', unreadable)
    attempts = post.Attempts(ship.runtime)
    assert attempts.undelivered(store, handoff.to) == []
    assert attempts.undelivered(store, handoff.to, for_launch=True) == [handoff]
    assert attempts.for_message(handoff.id) == []


def test_a_forward_declaration_routes_ordinary_work_and_keeps_the_handoff_local(ship):
    store = post.Store(ship.runtime)
    handoff = marked(store, 'worker-1')
    file_marked(ship, store, handoff)
    ordinary = store.new('order', 'operator', handoff.to, 'Ordinary work for the old address.')
    with ship.file.open('a') as stream:
        stream.write('\n[forward]\nworker-1 = "worker@another"\n')
    changed = shipmod.load(ship.folder)

    assert store.for_seat(handoff.to) == [handoff]
    assert store.get(ordinary.id).to == 'worker@another'
    assert fleet_post.destinations(changed, store, store.get(handoff.id)) == set()
    assert post.Attempts(changed.runtime).undelivered(store, handoff.to) == []


@pytest.mark.parametrize('in_thread', [False, True])
def test_a_hand_opening_keeps_ordinary_work_and_skips_the_filed_handoff(tmp_path, monkeypatch, in_thread):
    w = world(tmp_path / 'ship', 'worker')
    when = AT + (timedelta(seconds=25) if in_thread else timedelta(seconds=2, milliseconds=500))
    monkeypatch.setattr(post, 'now', lambda: when)
    handoff = marked(w.store, w.seat.name, re=w.opened.id if in_thread else None)
    file_marked(w.ship, w.store, handoff)
    w.ship.file.write_text(w.ship.file.read_text().replace('role = "worker"', 'role = "hand"', 1))
    changed = shipmod.load(w.ship.folder)
    seat = Seat(changed, changed.seat(w.seat.name), object())
    attempts = post.Attempts(changed.runtime)

    assert w.store.is_open(handoff)
    assert handoff not in attempts.undelivered(w.store, seat.name)
    assert hand_door.order_in_hand(w.store, seat.name) == w.opened
    text, carried = seat.first_message()
    assert text == post.typed([w.opened, w.question, w.answer])
    assert carried == [w.opened, w.answer]
    assert attempts.for_message(handoff.id) == []
    root = w.opened if in_thread else handoff
    assert handoff.body in post_threads.render(post_threads.whole(w.store, root.id, seat.name))

    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(seconds=30))
    w.store.new('report', seat.name, post.SHIP, 'Ordinary order done.', re=w.opened.id)
    assert hand_door.order_in_hand(w.store, seat.name) == w.incoming
    w.store.new('answer', seat.name, w.incoming.sender, 'Ordinary question answered.', re=w.incoming.id)
    assert hand_door.order_in_hand(w.store, seat.name) is None
    assert not hand_door.blocks_fresh(seat, w.store, attempts)
    assert seat.first_message() == (None, [])


def test_current_pane_and_resend_hold_the_handoff_and_deliver_unmarked_work(ship, tmux):
    seat = up(ship, tmux, 'worker-1')
    service = Service(ship, tmux)
    request = service.store.new('order', 'operator', seat.name, 'Synthetic completed task')
    service.store.new('report', seat.name, post.SHIP, 'Task done', re=request.id)
    service.attempts.close(service.attempts.open(request, seat.name, None, None, None), 'delivered')
    handoff = marked(service.store, seat.name, re=request.id, subject='Conversation handoff')
    file_marked(ship, service.store, handoff)
    service.deliveries()
    service.ledger.close()

    ship.file.write_text(ship.file.read_text().replace('role = "worker"', 'role = "hand"', 1))
    service = Service(ship, tmux)
    try:
        for _ in range(2):
            service.deliveries()
        held = f'{seat.name}: its handoff waits for its fresh start; it is not typed'
        assert service._deliver(seat, handoff) == held  # bypass the candidate list, as an already chosen batch would
        assert service.answer({'kind': 'resend', 'message': handoff.id}) == held
        assert service.attempts.for_message(handoff.id) == []
        assert handoff.body.splitlines()[0] not in tmux.capture(seat.pane().id, history=200)

        ordinary = service.store.new('order', seat.name, seat.name, 'Synthetic ordinary self-work.',
                                     subject=handoff.subject, re=request.id)
        service.deliveries()
        assert service.attempts.latest()[ordinary.id] == 'delivered'
        inputs = seat.harness.inputs(seat.record())
        assert any(ordinary.body in entry.text for entry in inputs)
        assert all(handoff.body.splitlines()[0] not in entry.text for entry in inputs)
        assert service.attempts.for_message(handoff.id) == []
    finally:
        service.ledger.close()


@pytest.mark.parametrize('kind', ['marked', 'threshold', 'legacy'])
def test_neither_watch_prints_or_opens_an_attempt_for_a_marked_handoff(ship, tmux, kind):
    from quarterdeck import compaction

    desk = up(ship, tmux, 'desk')
    service = Service(ship, tmux)
    try:
        store = service.store
        if kind == 'marked':
            handoff = marked(store, desk.name)
            file_marked(ship, store, handoff)
        else:
            body = compaction.THRESHOLD_BODY if kind == 'threshold' else compaction.LEGACY_THRESHOLD_BODY
            request = store.new('order', post.SHIP, desk.name, body)
            handoff = store.new('order', desk.name, desk.name, 'Synthetic threshold handoff', re=request)
            store.new('report', desk.name, post.SHIP, 'Synthetic reply', re=request)
            assert not post.marked_handoff(ship.runtime, handoff)
            assert compaction.withheld(ship.runtime, desk.name) == (set(), False)
        assert human_wake.metadata_context(desk)[1] is False
        assert 'waits for its fresh start' in service.answer({'kind': 'resend', 'message': handoff.id})

        direct = store.new('order', 'operator', desk.name, 'Synthetic direct watch work')
        text, attempts = post.wait(ship.runtime, desk.name, stop_after=0)
        assert direct.body in text and handoff.body not in text
        assert [attempt.message for attempt in attempts] == [direct.id]
        post.printed(ship.runtime, attempts)

        _, lease = armed(ship.runtime, desk.name)
        try:
            watch_broker.run(service, desk)
            assert watch_broker.read_offer(ship.runtime, desk.name) is None
            brokered = store.new('order', 'operator', desk.name, 'Synthetic brokered watch work')
            watch_broker.run(service, desk)
            assert watch_broker.read_offer(ship.runtime, desk.name)['messages'] == [brokered.id]
        finally:
            os.close(lease)
        assert service.attempts.for_message(handoff.id) == []
    finally:
        service.ledger.close()


def test_fresh_prefers_the_newest_open_marker_while_bound_carriage_keeps_legacy_selection(ship, tmux):
    seat = up(ship, tmux, 'worker-1')
    store = post.Store(ship.runtime)
    parent = store.new('order', 'operator', seat.name, 'Synthetic parent')
    older = marked(store, seat.name, 'Older synthetic marked order.')
    file_marked(ship, store, older)
    handoff = marked(store, seat.name, re=parent.id)
    file_marked(ship, store, handoff)
    ordinary = store.new('order', seat.name, seat.name, 'Newer ordinary self-order.')
    store.new('report', seat.name, post.SHIP, 'Synthetic parent done', re=parent.id)
    store.new('ack', seat.name, seat.name, 'Synthetic claim', re=handoff.id)
    store.new('report', 'captain', post.SHIP, 'Synthetic report by another seat', re=handoff.id)
    assert store.is_open(handoff)
    assert handoff.body in post_threads.render(post_threads.whole(store, parent.id, seat.name))

    resumed, _ = seat.first_message(resume_id='synthetic')
    assert handoff.id in resumed and handoff.body not in resumed
    assert seat.newest_handoff() == ordinary
    seat.bound_handoff = handoff.id
    with pytest.raises(ShipError, match='bound handoff .* is not open to carry'):
        seat.first_message()
    seat.bound_handoff = ordinary.id
    bound, _ = seat.first_message()
    assert ordinary.body in bound and handoff.body not in bound
    seat.bound_handoff = None

    seat.fresh()
    text = opening(seat)
    assert text.count(handoff.body) == 1 and older.body not in text
    assert ordinary.id in text and ordinary.body not in text
    attempts = post.Attempts(ship.runtime)
    assert attempts.latest(seat.name)[handoff.id] == 'launch'
    assert handoff not in attempts.undelivered(store, seat.name)
    assert store.is_open(handoff)

    store.new('report', seat.name, post.SHIP, 'Synthetic handoff done', re=handoff.id)
    assert not store.is_open(handoff)
    text, carried = seat.first_message()
    assert handoff.body not in text and handoff not in carried and older.body in text
    store.new('report', seat.name, post.SHIP, 'Older handoff done', re=older.id)
    assert ordinary.body in seat.first_message()[0]


def test_a_staged_start_carries_the_newer_unmarked_handoff(ship, tmux, monkeypatch):
    seat = up(ship, tmux, 'worker-1')
    service = Service(ship, tmux)
    try:
        store = service.store
        older = marked(store, seat.name)
        file_marked(ship, store, older)
        request = fresh_handoff.request(seat, reason='a synthetic staged start', service=service)
        assert request.disposition == 'staged', request.proof
        order, = [m for m in store.for_seat(seat.name) if m.subject == fresh_handoff.SUBJECT]
        service.attempts.close(service.attempts.open(order, seat.name, None, None, None), 'delivered')
        handoff = store.new('order', seat.name, seat.name, 'Synthetic staged handoff.', re=order.id)
        report = store.new('report', seat.name, post.SHIP, f'Handoff: {handoff.id}', re=order.id)
        # The turn the order opened, whole: it starts at that input and ends after the report (the one proof reads it).
        state = SimpleNamespace(turn_open=False, queue_error=None, queued=(), last_input_at=order.at,
                                completed_turns=(SimpleNamespace(started=order.at, ended=report.at, timed=True),))
        monkeypatch.setattr(fresh_handoff.idle, 'reading', lambda seat: fresh_handoff.idle.Reading(state, None))
        fresh_handoff.tick(service, seat)

        assert fresh_handoff.load(ship.runtime, seat.name)['phase'] == 'done'
        assert handoff.body in opening(seat) and older.body not in opening(seat)
        assert older.body in seat.first_message()[0], 'ordinary preference applies again after the staged act'
    finally:
        service.ledger.close()
