"""Generated launches, messages and exit readings. Never consult an actual process."""

from dataclasses import replace
from datetime import datetime
import json
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, headlines, lifecycle, post, presentation, seat_exit, service, ship as shipmod
from quarterdeck import status_snapshot, tmux as tmuxmod, watch
from quarterdeck.seat import Launched, Seat


@pytest.fixture
def rig(drydock, monkeypatch):
    ship = shipmod.load(drydock)
    ship.seats['sentry'] = replace(ship.seat('captain'), name='sentry', role='systems', persona=None)
    pane = tmuxmod.Pane('%4', 'Crew', 'not an identity', 12345, 80, 24, False, True, None)
    panes = {pane.id: pane}
    server = SimpleNamespace(pane=panes.get)
    seat = Seat(ship, ship.seat('worker-1'), server)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    launch = Launched(pane.id, pane.pid, '2020-01-01T00:00:00+00:00', 'fake', None, ['fake'],
                      'fake', 'fake', start='567')
    launch.write(seat.trusted / 'launch.json')
    ended = {(pane.pid, launch.start)}
    monkeypatch.setattr(seat_exit.shutdown, 'process_gone', lambda row: (row['pid'], row['start']) in ended)
    services = []

    def start():
        svc = service.Service(ship, server)
        svc._up = lambda name: name == 'sentry'
        services.append(svc)
        return svc

    svc = start()

    def events():
        if not svc.log_path.exists():
            return []
        return [row for line in svc.log_path.read_text().splitlines()
                if (row := json.loads(line))['event'] == 'seat-exit']

    def reports():
        return [m for m in svc.store.all() if m.sender == 'ship' and m.kind == 'report']

    def line():
        facts = watch.Facts('ok', 0, 0, 0, unattended_orders=seat_exit.headlines([seat], svc.store))
        return facts.line()

    def order():
        return svc.store.new('order', 'captain', seat.name, 'private order content', subject='private subject')

    yield SimpleNamespace(seat=seat, launch=launch, svc=svc, pane=pane, panes=panes, ended=ended,
                          events=events, reports=reports, start=start, order=order, line=line)
    for current in services:
        current.ledger.close()


def test_hand_alarm_keeps_its_name_after_holds_and_login_on_a_bounded_line():
    wide = '界' * 90
    message = 'hand helper is down with an open order'
    facts = watch.Facts('ok', 0, 0, 0, seat_holds=[wide], sign_in_failures=[wide],
                        login=[(wide, 'now')], unattended_orders=[message], disks=[('/', 97)])
    cached = headlines.recover_document(json.loads(json.dumps(headlines.cache_document(facts))))
    for line in (facts.line(), headlines.render(cached)):
        assert line.split(headlines.SEPARATOR)[1:6] == [
            '1 seat held', '1 sign-in failure', '1 login needed', message, 'disk: / 97%']
        assert headlines.columns(line) <= headlines.WIDTH


@pytest.mark.parametrize('status, sig', [(0, None), (17, None), (None, 9), (None, None)])
def test_log_without_an_order_including_signal_or_unknown(rig, status, sig):
    r = rig
    when = 1690000000
    r.panes[r.pane.id] = replace(r.pane, exit_status=status, dead_signal=sig, dead_time=when)
    store = r.svc.store
    store.new('question', 'captain', r.seat.name, 'private question')
    store.new('order', r.seat.name, 'captain', 'private sent')
    order = r.order()
    store.new('report', r.seat.name, 'captain', 'private report', re=order.id)
    for svc in (r.svc, r.start()):
        seat_exit.observe(svc, r.seat)
    event, = r.events()
    assert event['seat'] == r.seat.name and event['signal'] == sig
    assert event['status'] == (status if status is not None else 'unknown')
    assert datetime.fromisoformat(event['died']).timestamp() == when
    assert datetime.fromisoformat(event['observed_at']).tzinfo is not None
    assert 'private' not in str(event)
    assert r.reports() == [] and 'open order' not in r.line()


def test_missing_pane_does_not_prove_exit_and_live_path_never_scans_post(rig, monkeypatch):
    r = rig
    r.panes.clear()
    r.ended.clear()
    r.order()
    with monkeypatch.context() as patch:
        patch.setattr(r.svc.store, 'open_for', lambda name: pytest.fail('live path read orders'))
        seat_exit.observe(r.svc, r.seat)
    assert not r.events() and not r.reports()
    r.ended.add((r.launch.pid, r.launch.start))
    seat_exit.observe(r.svc, r.seat)
    assert r.events()[0]['status'] == 'unknown'
    assert len(r.reports()) == 1
    r.panes[r.pane.id] = replace(r.pane, exit_status=0)
    seat_exit.observe(r.start(), r.seat)
    assert len(r.events()) == len(r.reports()) == 1
    assert seat_exit._saved(r.seat)['status'] == 0


def test_hand_claim_alarm_restart_post_change_and_replacement(rig):
    r = rig
    r.seat.spec = replace(r.seat.spec, role='hand')
    seat_exit.observe(r.svc, r.seat)
    assert not r.reports()
    order = r.order()
    r.svc.store.new('ack', r.seat.name, 'captain', 'private claim', re=order.id)
    snapshots = [r.svc.runtime / presentation.NAME, status_snapshot.path(r.svc.runtime)]
    for path in snapshots:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('stale')
    r.svc.status_reader = SimpleNamespace(job=SimpleNamespace(obsolete=False))
    r.svc.status_checked = 42
    seat_exit.observe(r.svc, r.seat)
    assert r.svc.status_checked is None and r.svc.status_reader.job.obsolete
    assert not any(path.exists() for path in snapshots)
    report, = r.reports()
    assert report.to == 'sentry' and report.body == 'hand worker-1 is down with an open order'
    assert report.body in r.line()
    assert not any(word in str(r.events()) + report.body for word in ('private', order.id))
    r.svc.store.new('report', 'desk', 'captain', 'unrelated', re=order.id)
    seat_exit.observe(r.start(), r.seat)
    assert len(r.events()) == len(r.reports()) == 1
    r.svc.store.new('report', r.seat.name, 'captain', 'closed', re=order.id)
    assert 'open order' not in r.line()
    seat_exit.observe(r.svc, r.seat)
    assert alarms.load(r.svc.runtime, r.seat.name, seat_exit.CHANNEL)['key'] is None
    r.order()
    seat_exit.observe(r.svc, r.seat)
    assert len(r.reports()) == 2 and len(r.events()) == 1
    successor = replace(r.launch, start='568')
    successor.write(r.seat.trusted / 'launch.json')
    assert 'open order' not in r.line()
    seat_exit.observe(r.svc, r.seat)
    assert alarms.load(r.svc.runtime, r.seat.name, seat_exit.CHANNEL)['key'] is None
    r.ended.add((successor.pid, successor.start))
    seat_exit.observe(r.svc, r.seat)
    assert len(r.reports()) == 3 and len(r.events()) == 2


def test_startup_preference_cannot_mark_a_launch_intentionally_ended(rig):
    r = rig
    r.seat.spec = replace(r.seat.spec, up=False)
    r.order()
    seat_exit.observe(r.svc, r.seat)
    assert not seat_exit._saved(r.seat)['intentional']
    report, = r.reports()
    assert report.body == 'seat worker-1 is down with an open order'
    assert report.body in r.line()
    r.seat.spec = replace(r.seat.spec, up=True)
    seat_exit.observe(r.start(), r.seat)
    assert len(r.events()) == len(r.reports()) == 1 and report.body in r.line()


@pytest.mark.parametrize('planned', ['retiring', 'fresh'])
def test_intentional_end_recorded_without_rearming_when_transition_clears(rig, monkeypatch, planned):
    r = rig
    r.order()
    with monkeypatch.context() as patch:
        if planned == 'retiring':
            patch.setattr(r.seat, 'retiring', lambda: r.seat._retirement_binding(r.launch))
        else:
            patch.setattr(seat_exit.relaunch_intent, 'pending', lambda seat: True)
            patch.setattr(seat_exit.relaunch_intent, 'read', lambda *a: dict(
                before=r.launch.at, phase=seat_exit.relaunch_intent.RELAUNCHING))
        seat_exit.observe(r.svc, r.seat)
    seat_exit.observe(r.start(), r.seat)
    assert len(r.events()) == 1 and not r.reports() and 'open order' not in r.line()


def test_lifecycle_busy_and_stale_observation_cannot_publish(rig, monkeypatch):
    r = rig
    r.order()
    with lifecycle.claim(r.svc.runtime, r.seat.name):
        seat_exit.observe(r.svc, r.seat)
    assert not r.events() and not r.reports()
    changed = iter((r.launch, replace(r.launch, start='569')))
    with monkeypatch.context() as patch:
        patch.setattr(r.seat, 'launched', lambda: next(changed))
        seat_exit.observe(r.svc, r.seat)
    (r.seat.trusted / 'launch.json').unlink()
    seat_exit.observe(r.svc, r.seat)
    assert not r.events() and not r.reports()


def test_legacy_launch_with_a_live_matching_pane_is_inconclusive(rig):
    r = rig
    r.order()
    replace(r.launch, start=None).write(r.seat.trusted / 'launch.json')
    r.ended.add((r.launch.pid, None))
    r.panes[r.pane.id] = replace(r.pane, dead=False)
    seat_exit.observe(r.svc, r.seat)
    assert not r.events() and not r.reports()


def test_retry_delivery_of_alarm_separate_from_durable_exit_and_clears_on_report(rig, monkeypatch):
    r = rig
    order = r.order()
    with monkeypatch.context() as patch:
        def interrupted(*args):
            raise OSError('interrupted before alarm publication')
        patch.setattr(alarms, 'publish', interrupted)
        with pytest.raises(OSError):
            seat_exit.observe(r.svc, r.seat)
    assert not r.reports() and len(r.events()) == 1
    assert 'open order' in r.line()
    pending = alarms.load(r.svc.runtime, r.seat.name, seat_exit.CHANNEL)['reports'][0]
    seat_exit.observe(r.start(), r.seat)
    assert [m.id for m in r.reports()] == [json.loads(pending)['id']]
    assert len(r.events()) == 1
    r.svc.store.new('report', r.seat.name, 'captain', 'closed', re=order.id)
    seat_exit.observe(r.svc, r.seat)
    assert 'open order' not in r.line()


def test_tmux_exit_signal_is_independent_of_status_and_old_format():
    base = '%3\tSession\tWindow\t432\t80\t24\t0\t1\t\t1690000000'
    assert tmuxmod._parse(base).dead_signal is None
    pane = tmuxmod._parse(base + '\t15')
    assert pane.exit_status is None and pane.dead_signal == 15


def test_failed_log_retries_after_restart_without_postponing_or_repeating_alarm(rig, monkeypatch):
    r = rig
    r.order()
    refused = []
    original = r.svc.log

    def fail_once(event, **fields):
        if event == 'seat-exit':
            refused.append(fields)
            raise OSError('log unavailable')
        original(event, **fields)

    monkeypatch.setattr(r.svc, 'log', fail_once)
    seat_exit.observe(r.svc, r.seat)
    assert len(refused) == len(r.reports()) == 1 and not r.events()
    assert 'open order' in r.line()
    r.panes[r.pane.id] = replace(r.pane, exit_status=0)
    restarted = r.start()
    seat_exit.observe(restarted, r.seat)
    seat_exit.observe(restarted, r.seat)
    event, = r.events()
    assert event['observed_at'] == refused[0]['observed_at'] and event['status'] == 0
    assert len(r.reports()) == 1


def test_uncertain_retirement_does_not_latch(rig, monkeypatch):
    r = rig
    r.order()
    with monkeypatch.context() as patch:
        patch.setattr(r.seat, 'retiring', lambda: dict(pid=None, start=None))
        seat_exit.observe(r.svc, r.seat)
        assert len(r.events()) == 1 and not r.reports()
        assert not seat_exit._saved(r.seat)['intentional']
    seat_exit.observe(r.svc, r.seat)
    assert len(r.events()) == len(r.reports()) == 1


def test_stale_retirement_for_reused_pid_does_not_establish_intent(rig, monkeypatch):
    r = rig
    r.order()
    monkeypatch.setattr(r.seat, 'retiring', lambda: dict(pid=r.launch.pid, start='123'))
    seat_exit.observe(r.svc, r.seat)
    assert not seat_exit._saved(r.seat)['intentional']
    assert len(r.events()) == len(r.reports()) == 1


@pytest.mark.parametrize('binding', [{}, {'before': None}, {'before': '2019-01-01T00:00:00+00:00'}])
def test_intent_without_matching_source_neither_loses_log_nor_masks_exit(rig, monkeypatch, binding):
    r = rig
    r.order()
    monkeypatch.setattr(seat_exit.relaunch_intent, 'pending', lambda seat: True)
    monkeypatch.setattr(seat_exit.relaunch_intent, 'read', lambda *a: dict(
        phase=seat_exit.relaunch_intent.RELAUNCHING, **binding))
    seat_exit.observe(r.svc, r.seat)
    assert len(r.events()) == len(r.reports()) == 1


def test_no_order_uses_existing_delivery_reading(rig, monkeypatch):
    r = rig
    svc = r.svc
    reads = []
    original = svc.store._load_current

    def counted():
        reads.append(True)
        return original()

    monkeypatch.setattr(svc.store, '_load_current', counted)
    monkeypatch.setattr(svc, 'resolved_seats', lambda: [r.seat])
    monkeypatch.setattr(svc, 'needs_human', lambda *a, **kw: None)
    monkeypatch.setattr(service.Service, 'mail_checkpoint', lambda *a, **kw: None)
    for _ in range(2):
        reads.clear()
        svc.deliveries()
        assert len(reads) == 1
    assert len(r.events()) == 1 and not r.reports()
