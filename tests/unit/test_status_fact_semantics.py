"""Only proved quiet service observations may be skipped by status eligibility."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import durable, human_wake, pending, post, service, service_status, ship, stalled_turn
from quarterdeck import status_snapshot, trusted_files, turn_failure
from quarterdeck.seat import Launched
from quarterdeck.tmux import Pane

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def status_world(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('''
[ship]
code = "checkout"
[pools.fake]
provider = "synthetic"
[sessions.office]
human = true
[seats.reader]
session = "office"
role = "reviewer"
harness = "fake"
pool = "fake"
model = "synthetic"
''')
    pane = Pane('%1', 'office', 'reader', 5001, 100, 24, False, False, None)
    svc = service.Service(ship.load(tmp_path), SimpleNamespace(clients_attached=lambda _: True,
                                                               pane=lambda _: pane))
    seat = svc.seat('reader')
    launch = Launched(pane.id, pane.pid, START.isoformat(), 'fake', None, ['fake'], 'fake', harness='fake')
    launch.write(seat.trusted / trusted_files.LAUNCH)
    record = seat.home / 'synthetic.jsonl'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('generated record placeholder\n')
    (seat.trusted / trusted_files.RECORD).write_text(str(record))
    monkeypatch.setattr(type(seat), 'record', lambda _: record)
    state = SimpleNamespace(turn_open=False, open_tool=None, open_tool_since=None, active_tools=[], turns=1,
                            completed_turns=[], last_write=START)
    monkeypatch.setattr(type(seat.harness), 'state', lambda *_: state)
    world = SimpleNamespace(service=svc, seat=seat, launch=launch, record=record, state=state, now=0.0,
                            requests=[], errors=[])

    def publish():
        world.requests.append((svc.status_sample.trigger.value, svc.status_request[0],
                               tuple(source.value for source in (svc.status_sample.metadata_sources or ()))))
        return True

    svc.publish_status = publish
    svc.heartbeat = lambda: None
    svc.log = lambda event, **fields: world.errors.append((event, fields))
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: world.now))
    monkeypatch.setattr(status_snapshot, 'requested', lambda _: True)
    try:
        yield world
    finally:
        svc.ledger.close()


def check(world, when):
    world.now = when
    world.service.status_due()
    assert not world.errors


def test_closed_stalled_turn_rewrite_does_not_request_whole_status(status_world):
    w = status_world
    old = stalled_turn.observe(w.seat, START)
    assert old['open'] is False and stalled_turn.line(w.seat, START) is None
    check(w, 0)
    w.state.turns += 1
    w.state.last_write = START + timedelta(seconds=1)
    new = stalled_turn.observe(w.seat, w.state.last_write)
    assert {key for key in old if old[key] != new[key]} == {'evidence', 'since'}
    assert stalled_turn.line(w.seat, w.state.last_write) is None
    check(w, 5)
    assert w.requests == [('first_collection', 'full', ())]


def arm(w):
    folder = post.watch_file(w.service.runtime, w.seat.name).parent
    (folder / 'watch-generation').write_text('1' * 32 + '\n')
    (folder / 'watch').write_text(f'{os.getpid()} {START.isoformat()}\n')
    assert post.watch_reading(w.service.runtime, w.seat.name).armed is True


def wake(w, reason=None):
    human_wake.observe(w.seat, reason, pending.identity(w.seat), human_wake.record_stamp(w.seat))


def failure(w, hold=None):
    turn_failure.publish(w.seat, w.record, SimpleNamespace(error_hold=hold), ())


def rewrite_record(w):
    with w.record.open('a') as out:
        out.write('synthetic bookkeeping\n')


@pytest.mark.parametrize('armed', [True, False])
def test_quiet_wake_source_rewrite_does_not_request_whole_status(status_world, monkeypatch, armed):
    w = status_world
    if armed:
        arm(w)

        def unexpected():
            pytest.fail('an armed watch needs no candidate inventory for wake eligibility')

        monkeypatch.setattr(w.service.attempts, 'all', unexpected)
    else:
        w.service.store.dir.mkdir(parents=True)
    wake(w)
    check(w, 0)
    rewrite_record(w)
    wake(w)
    check(w, 6)
    assert w.requests == [('first_collection', 'full', ())]
    def expect_no_read(*args):
        pytest.fail('a stable raw stamp should not reread a fact')

    monkeypatch.setattr(service_status, '_read_quiet', expect_no_read)
    check(w, 12)
    assert w.requests == [('first_collection', 'full', ())]


def test_quiet_failure_fingerprint_rewrite_does_not_request_whole_status(status_world):
    w = status_world
    failure(w)
    check(w, 0)
    rewrite_record(w)
    failure(w)
    check(w, 6)
    assert w.requests == [('first_collection', 'full', ())]


def test_real_alarm_start_change_and_clear_request_whole_status(status_world):
    w = status_world
    arm(w)
    wake(w)
    check(w, 0)
    wake(w, 'human wake confirmed but watch not armed')
    check(w, 6)
    wake(w, 'human wake receipt uncertain; never resent')
    check(w, 12)
    wake(w)
    check(w, 18)
    assert [(trigger, mode) for trigger, mode, _ in w.requests[1:]] == [('metadata_change', 'full')] * 3


def test_changed_launch_requests_whole_status_with_quiet_fields(status_world):
    w = status_world
    arm(w)
    wake(w)
    failure(w)
    stalled_turn.observe(w.seat, START)
    check(w, 0)
    replace(w.launch, at=(START + timedelta(seconds=1)).isoformat()).write(w.seat.trusted / trusted_files.LAUNCH)
    rewrite_record(w)
    wake(w)
    failure(w)
    stalled_turn.observe(w.seat, START)
    check(w, 6)
    assert len(w.requests) == 2 and w.requests[-1][:2] == ('metadata_change', 'full')
    assert 'launch_or_pin' in w.requests[-1][2]


def test_quiet_rewrite_alongside_real_change_keeps_only_real_metadata_paths(status_world):
    w = status_world
    arm(w)
    wake(w)
    failure(w)
    check(w, 0)
    rewrite_record(w)
    wake(w)
    failure(w, 'synthetic failure hold')
    check(w, 6)
    assert w.requests[-1] == ('metadata_change', 'full', ('service_owned',))


@pytest.mark.parametrize('uncertain', ['waiting', 'reservation', 'watch', 'generation', 'extra-field', 'bad-json'])
def test_unproved_wake_rewrite_requests_current_status(status_world, uncertain):
    w = status_world
    if uncertain != 'waiting':
        arm(w)
    else:
        w.service.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    wake(w)
    check(w, 0)
    if uncertain == 'reservation':
        proof = pending.Proof(w.seat.trusted / trusted_files.HUMAN_WAKE, {})
        proof.save(format=1, seat=w.seat.name, identity=pending.identity(w.seat), at=START.isoformat(),
                   since=START.isoformat(), payload=human_wake.LINE, phase='prepared', record=str(w.record),
                   shown=None, attempts=[], generation='1' * 32, ended=False)
        check(w, 6)
    if uncertain == 'watch':
        (post.watch_file(w.service.runtime, w.seat.name)).write_text('unknown')
        check(w, 6)
    if uncertain == 'generation':
        generation = post.watch_file(w.service.runtime, w.seat.name).with_name('watch-generation')
        generation.write_text('2' * 32 + '\n')
    rewrite_record(w)
    wake(w)
    path = w.seat.trusted / trusted_files.HUMAN_WAKE_STATUS
    if uncertain == 'extra-field':
        row = json.loads(path.read_text())
        durable.replace_file(path, json.dumps(row | {'unexpected': None}))
    if uncertain == 'bad-json':
        durable.replace_file(path, '{synthetic broken json')
    before = len(w.requests)
    check(w, 12)
    assert len(w.requests) == before + 1
    assert w.requests[-1][:2] == ('metadata_change', 'full')


@pytest.mark.parametrize('turn_open', [True, None])
def test_unclosed_turn_keeps_the_current_status_path(status_world, turn_open):
    w = status_world
    w.state.turn_open = turn_open
    stalled_turn.observe(w.seat, START)
    check(w, 0)
    w.state.turns += 1
    stalled_turn.observe(w.seat, START + timedelta(seconds=1))
    check(w, 6)
    assert [row[0] for row in w.requests] == ['first_collection', 'metadata_change']


def test_new_post_periodic_and_whole_request_keep_their_paths(status_world):
    w = status_world
    arm(w)
    wake(w)
    check(w, 0)
    rewrite_record(w)
    wake(w)
    w.service.store.new('order', 'operator', w.seat.name, 'New synthetic work')
    check(w, 6)
    assert w.requests[-1][:2] == ('post_or_accounting_change', 'post')
    check(w, 9)
    assert len(w.requests) == 2
    check(w, 31)
    assert w.requests[-1][:2] == ('periodic_deadline', 'full')
    w.service.status_whole_stale = True
    check(w, 37)
    assert w.requests[-1][:2] == ('line_to_whole', 'full')


def test_semantic_read_checks_the_opened_file_identity(status_world, monkeypatch):
    w = status_world
    failure(w)
    check(w, 0)
    rewrite_record(w)
    failure(w)
    path = w.seat.trusted / trusted_files.TURN_FAILURE
    read = turn_failure.metadata
    replaced = []

    def replace_before_open(file, **kwargs):
        if file == path and kwargs.get('expected') is not None:
            replaced.append(True)
            durable.replace_file(path, path.read_text())
        return read(file, **kwargs)

    monkeypatch.setattr(turn_failure, 'metadata', replace_before_open)
    check(w, 6)
    assert replaced == [True]
    assert w.requests[-1][:2] == ('metadata_change', 'full')


def test_real_launch_file_change_requests_current_status(status_world):
    w = status_world
    stalled_turn.observe(w.seat, START)
    check(w, 0)
    path = w.seat.trusted / trusted_files.LAUNCH
    row = json.loads(path.read_text())
    at = (START + timedelta(seconds=1)).isoformat()
    durable.replace_file(path, json.dumps(row | {'at': at}))
    assert w.seat.launched().at == at
    check(w, 6)
    assert w.requests[-1] == ('metadata_change', 'full', ('launch_or_pin',))


def test_quiet_failure_rewrite_does_not_widen_a_stall_alert_refresh(status_world, monkeypatch):
    w = status_world
    monkeypatch.setattr(status_snapshot, 'requested', lambda _: False)
    failure(w)
    stalled_turn.observe(w.seat, START)
    check(w, 0)
    rewrite_record(w)
    failure(w)
    w.state.turn_open = True
    stalled_turn.observe(w.seat, START + timedelta(seconds=1))
    check(w, 6)
    assert w.requests[-1] == ('metadata_change', 'metadata', ('unknown',))
