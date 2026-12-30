"""Ordinary complete status publication, cold fallbacks and headless demand periods."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
import time

import pytest

from quarterdeck import accounting_health, cli, file_watch, inotify_pressure, output, post, presentation, service, servicectl, ship as shipmod, status_snapshot, watch


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def published(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    ship = shipmod.load(tmp_path)
    ship.runtime.mkdir()
    lock = servicectl.acquire_lock(ship.runtime)
    servicectl.write_heartbeat(ship.runtime)
    servicectl.write_pass(ship.runtime, 'pass')  # a running service's main loop stamps its pass beside the beat
    clock = [time.time_ns(), time.monotonic_ns()]
    monkeypatch.setattr(status_snapshot, 'time', SimpleNamespace(time_ns=lambda: clock[0], monotonic_ns=lambda: clock[1]))
    reading = watch.status_reading(ship, SimpleNamespace())
    status_snapshot.publish(ship, reading, wall=clock[0], monotonic=clock[1],
                            framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
    assert status_snapshot.path(ship.runtime).exists()
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(inotify_pressure, 'read_limit', lambda: 128)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: SimpleNamespace())
    try:
        yield ship, lock, clock, reading
    finally:
        lock.close()


def status():
    return cli.cmd_status(SimpleNamespace(json=True, line=False)).data


def test_no_fallback_preserves_base_status_output(published, monkeypatch, capsys):
    monkeypatch.setattr(file_watch, 'readings', lambda ship: [])
    monkeypatch.setattr(inotify_pressure, 'read_limit', lambda: pytest.fail('no fallback to diagnose'))
    empty = {'service': 'ok', 'facts': None, 'seats': [], 'open_orders': [], 'usage': []}
    monkeypatch.setattr(watch, 'status_reading', lambda *args: empty)
    monkeypatch.setattr(cli, '_remaining_answers', lambda ship: {'remaining_answers': []})
    monkeypatch.setattr(presentation, 'fleet_reading', lambda ship: {})
    served = {**empty, 'reading': {'mode': 'served', 'at': '2030-01-01T00:00:00+00:00',
                                  'label': 'served: service reading at 2030-01-01T00:00:00+00:00'}}
    monkeypatch.setattr(status_snapshot, 'served_result', lambda ship: (served, None))

    output.emit(cli.cmd_status(SimpleNamespace(json=False, line=False)))
    assert capsys.readouterr().out == (
        'service ok\n'
        'seat       activity                 door                                     order      '
        'tokens today  harness · provider · pool · model · effort\n'
        'open orders: 0\n'
    )
    output.emit(cli.cmd_status(SimpleNamespace(json=True, line=False)), json_output=True)
    assert capsys.readouterr().out == (
        '{\n  "service": "ok",\n  "facts": null,\n  "seats": [],\n  "open_orders": [],\n  "usage": [],\n'
        '  "reading": {\n    "mode": "served",\n    "at": "2030-01-01T00:00:00+00:00",\n'
        '    "label": "served: service reading at 2030-01-01T00:00:00+00:00"\n  }\n}\n'
    )


@pytest.mark.parametrize('limit', [512, None])
def test_limit_is_read_only_for_detailed_status_during_fallback(published, monkeypatch, limit):
    ship, _, _, _ = published
    file_watch.Publication(ship.runtime, file_watch.SERVICE).update((('requests', file_watch.reason('removed')),))
    reads = []

    def read_limit():
        reads.append(True)
        return limit

    monkeypatch.setattr(inotify_pressure, 'read_limit', read_limit)
    detailed = cli.cmd_status(SimpleNamespace(json=False, line=False))
    rows = detailed.render(detailed.data)
    fallback = next(index for index, row in enumerate(rows) if 'requests file watch fallback' in row)
    assert reads == [True]
    if limit is None:
        assert 'inotify_instances' not in detailed.data
        assert not any('instance limit' in row for row in rows)
    else:
        assert detailed.data['inotify_instances'] == dict(limit=limit)
        assert rows[fallback + 1] == f'inotify instance limit: {limit}'

    result = status()
    assert reads == [True, True] and result['file_watches'][0]['scope'] == 'requests'
    assert result.get('inotify_instances') == (dict(limit=limit) if limit is not None else None)
    if limit is None:
        assert 'inotify_instances' not in result
    line = cli.cmd_status(SimpleNamespace(json=True, line=True))
    assert reads == [True, True]
    assert 'inotify_instances' not in line.data and 'instance limit' not in line.render(line.data)


def test_fresh_json_status_preserves_every_feed_field(published, monkeypatch):
    ship, _, _, cold = published
    before = status_snapshot.path(ship.runtime).read_bytes()
    def unused(*args, **kwargs):
        raise AssertionError('a fresh service reading must not collect cold facts')
    monkeypatch.setattr(watch, 'status_reading', unused)
    result = status()
    label = result.pop('reading')
    assert result == output.value(cold)
    assert label['mode'] == 'served' and label['label'] == 'served: service reading at ' + label['at']
    assert set(label) == {'mode', 'at', 'label'}
    assert status_snapshot.path(ship.runtime).read_bytes() == before
    assert status_snapshot.requested(ship)


def test_compaction_text_survives_serving_without_extra_fields(published, monkeypatch):
    from quarterdeck import compaction, ledger
    from quarterdeck.door import Reading

    ship, _, clock, cold = published
    seat = SimpleNamespace(name='desk', ship=ship, spec=SimpleNamespace(fresh_after_compactions=2))
    monkeypatch.setattr(compaction, 'load', lambda *_: None)
    monkeypatch.setattr(compaction, '_asks', lambda _: False)
    reasons = [('new conversation not yet joined', True), ('record unreadable', False)]
    direct = []
    for reason, pending in reasons:
        monkeypatch.setattr(compaction, 'fresh_record_status', lambda *_, result=(reason, pending): result)
        direct.append(compaction.status(seat, summary=True))
    raw = ['compaction count pending: new conversation not yet joined',
           'compaction count unknown: record unreadable',
           'compaction count unknown: reactive-compact held',
           'fresh transition claimed; compaction count pending: new conversation not yet joined',
           'compaction count pending: new conversation not yet joined (unproved)']
    assert direct == raw[:2] and all(type(value) is str for value in direct)
    rows = [watch.SeatReading(f'seat-{i}', watch.Activity('idle'),
                              Reading(False, "a human's session", "its watch delivers"),
                              None, ledger.Count(), 'demo', 'demo', 'claude', compaction=value)
            for i, value in enumerate(direct + raw[2:])]
    reading = {**cold, 'seats': rows}
    status_snapshot.publish(ship, reading, wall=clock[0], monotonic=clock[1],
                            framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
    served = status()
    assert served.pop('reading')['mode'] == 'served'
    assert served == output.value(reading)
    assert [item['compaction'] for item in served['seats']] == raw

    # The service delivers JSON. Restore only the ordinary nested row types the text renderers need.
    restored = [watch.SeatReading(**{**item, 'activity': watch.Activity(**item['activity']),
                                     'door': Reading(**item['door']), 'today': ledger.Count(**item['today'])})
                for item in served['seats']]
    table = watch.render_table({**reading, 'seats': restored})
    assert table == watch.render_table(reading)
    expected = ['Waiting for the first message to count compactions',
                'Cannot count compactions from this record yet · record unreadable', *raw[2:]]
    detail = dict(record=None, record_absent=None, record_limits=None, state=None, screen=None, usage=[])
    for original, received, words in zip(rows, restored, expected, strict=True):
        lines = watch.render_full(dict(detail, seat=received))
        assert lines == watch.render_full(dict(detail, seat=original))
        assert f'  {words}' in lines and f'  {words}' in table


def test_served_status_reads_current_watch_write_notice(published, monkeypatch):
    ship, _, _, _ = published
    before = status_snapshot.path(ship.runtime).read_bytes()
    publisher = file_watch.Publication(ship.runtime, file_watch.SERVICE)
    issue = (('requests', file_watch.reason('removed')),)
    with monkeypatch.context() as failure:
        def unavailable(*args, **kwargs):
            raise PermissionError('generated write failure')

        failure.setattr(file_watch.post_dir, 'replace_bytes', unavailable)
        publisher.update(issue)

    failed = status()
    assert failed['reading']['mode'] == 'served'
    assert failed['facts']['operational_notices'] == [file_watch.WRITE_FAILURE]
    assert 'file_watches' not in failed and 'inotify_instances' not in failed

    publisher.update(issue)
    current = status()
    assert current['reading']['mode'] == 'served'
    assert current['facts']['operational_notices'] == []
    assert [issue['scope'] for issue in current['file_watches']] == ['requests']
    assert current['inotify_instances'] == dict(limit=128)
    assert status_snapshot.path(ship.runtime).read_bytes() == before


def test_served_status_reads_the_current_grading_mark(published):
    from quarterdeck import grading_panel
    ship, _, clock, _ = published
    path = ship.runtime / grading_panel.MARK
    path.parent.mkdir(parents=True)

    def write(hands, age=0):
        at = datetime.fromtimestamp(clock[0] / 1e9 - age, timezone.utc).isoformat()
        path.write_text(json.dumps({'version': 1, 'at': at, 'hands': hands}))

    for hands, age, expected in ((0, 0, [grading_panel.EMPTY]), (2, 0, []), (2, 901, [grading_panel.STALE_TEXT]),
                                 (0, 901, [grading_panel.STALE_TEXT]), (None, 0, [grading_panel.UNREADABLE])):
        write(hands, age)
        served = status()
        assert served['reading']['mode'] == 'served'
        assert served['facts']['grading_panel'] == expected, (hands, age)
    path.unlink()
    assert status()['facts']['grading_panel'] == []


@pytest.mark.parametrize(('change', 'state', 'accounting'), [
    ('none', 'ok', 'accounting check pending'),
    ('missing', 'ok', 'accounting health unknown'),
    ('stale', 'ok', 'accounting health unknown'),
    ('malformed', 'ok', 'accounting health unknown'),
    ('wrong-pid', 'ok', 'accounting health unknown'),
    ('wrong-start', 'ok', 'accounting health unknown'),
    ('usage-first-failure', 'ok', 'accounting health unknown'),
    ('failed', 'ok', 'failure'),
    ('committed', 'ok', None),
    ('busy-heartbeat', 'busy 11s', None),
    ('busy-loop', 'busy 31s in accounting', None),
    ('down', 'down', None),
])
def test_pending_and_changed_accounting_evidence_agree_across_views(published, monkeypatch, capsys,
                                                                   change, state, accounting):
    ship, lock, clock, _ = published
    tmux = SimpleNamespace()
    health = accounting_health.Health()
    accounting_health.publish(ship.runtime, health)
    assert presentation.publish(ship, tmux, presentation.framework_stamp(), None, None)
    clock[:] = [time.time_ns(), time.monotonic_ns()]
    assert presentation.cached_line(ship.folder) == 'service ok · 0 waiting · qd status'
    assert status()['facts']['accounting'] == 'accounting check pending'

    path = ship.runtime / accounting_health.NAME
    if change == 'missing':
        path.unlink()
    elif change == 'malformed':
        path.write_text('{')
    elif change in ('stale', 'wrong-pid', 'wrong-start'):
        observed = json.loads(path.read_text())
        field, value = {
            'stale': ('observed', 0),
            'wrong-pid': ('pid', observed['pid'] + 1),
            'wrong-start': ('process_start', observed['process_start'] + '1'),
        }[change]
        path.write_text(json.dumps({**observed, field: value}))
    elif change == 'usage-first-failure':
        usage = accounting_health.Health()
        usage.failed(accounting_health.USAGE_ROLLED_BACK, datetime.now(timezone.utc))
        accounting_health.publish(ship.runtime, accounting_health.visible(
            SimpleNamespace(accounting_health=health, usage_accounting_health=usage)))
    elif change == 'failed':
        for _ in range(accounting_health.BOUND):
            health.failed('database busy', datetime.now(timezone.utc))
        accounting = f'accounting failing since {health.since}: database busy'
        accounting_health.publish(ship.runtime, health)
    elif change == 'committed':
        health.committed()
        accounting_health.publish(ship.runtime, health)
    elif change == 'busy-heartbeat':
        beat = servicectl.read_heartbeat(ship.runtime)
        monkeypatch.setattr(servicectl, 'read_heartbeat', lambda _: (beat[0], 11.0))
    elif change == 'busy-loop':
        beat = servicectl.read_heartbeat(ship.runtime)
        monkeypatch.setattr(servicectl, 'read_pass', lambda *args, **kwargs: (beat[0], 31.0, 'accounting'))
    elif change == 'down':
        lock.close()

    reading = status()
    assert reading['reading']['mode'] == ('served' if change == 'none' else 'cold')
    if change == 'busy-loop':
        assert reading['reading']['fallback_reason'] == 'pass-busy'
    if change == 'committed':
        assert reading['reading']['fallback_reason'] == 'accounting-changed'
    assert reading['service'] == state and reading['facts']['accounting'] == accounting
    expected_detail = [accounting] if accounting else []
    for verb in ('status', 'watch'):
        assert cli.main(['--ship', str(ship.folder), verb]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith(f'service {state}')
        assert [line for line in lines if line.startswith('accounting ')] == expected_detail
    assert cli.main(['--ship', str(ship.folder), '--json', 'status', '--line']) == 0
    assert json.loads(capsys.readouterr().out)['accounting'] == accounting
    if change == 'busy-loop':
        # A slow compact publication can still show a fresh heartbeat after
        # the main loop stalls. This case checks the independent text collector.
        (ship.runtime / presentation.NAME).unlink()
    compact = presentation.command_line(['--ship', str(ship.folder), 'status', '--line'])
    expected_lead = 'SERVICE DOWN' if state == 'down' else 'service ' + state
    assert compact.startswith(expected_lead + ' · ')
    assert 'accounting check pending' not in compact
    if accounting and accounting != 'accounting check pending':
        assert accounting in compact



def test_fresh_json_status_accepts_a_publication_without_the_waiting_seat(published):
    ship, _, _, _ = published
    path = status_snapshot.path(ship.runtime)
    publication = json.loads(path.read_text())
    del publication['reading']['facts']['oldest_waiting_seat']
    del publication['reading']['facts']['overdue_waits']
    path.write_text(json.dumps(publication))
    result = status()
    assert result['reading']['mode'] == 'served'
    assert 'oldest_waiting_seat' not in result['facts']
    assert 'overdue_waits' not in result['facts']


@pytest.mark.parametrize(('change', 'reason'), [
    ('missing', 'snapshot-missing'),
    ('stale', 'snapshot-aged'),
    ('clock-skew', 'snapshot-time-invalid'),
    ('partial', 'snapshot-unreadable'),
    ('incomplete', 'reading-incomplete'),
    ('bad-envelope', 'snapshot-invalid'),
    ('unreadable', 'snapshot-unreadable'),
    ('down', 'service-not-live'),
])
def test_unavailable_service_reading_falls_back_cold(published, monkeypatch, change, reason):
    ship, lock, clock, original = published
    path = status_snapshot.path(ship.runtime)
    if change == 'missing':
        path.unlink()
    elif change == 'stale':
        clock[:] = [value + status_snapshot.MAX_AGE_NS for value in clock]
    elif change == 'clock-skew':
        clock[0] += 50_000_001
    elif change == 'partial':
        path.write_text('{')
    elif change == 'incomplete':
        publication = json.loads(path.read_text())
        del publication['reading']['facts']
        path.write_text(json.dumps(publication))
    elif change == 'bad-envelope':
        path.write_text(json.dumps(dict(format=2)))
    elif change == 'unreadable':
        read = status_snapshot._read
        def unavailable(runtime, name, *args):
            if name == status_snapshot.NAME:
                raise OSError('ordinary unavailable reading')
            return read(runtime, name, *args)
        monkeypatch.setattr(status_snapshot, '_read', unavailable)
    else:
        lock.close()
    calls = []
    cold = watch.status_reading
    def collect(*args, **kwargs):
        calls.append(True)
        return cold(*args, **kwargs)
    monkeypatch.setattr(watch, 'status_reading', collect)
    result = status()
    label = result.pop('reading')
    assert calls == [True] and label['mode'] == 'cold'
    assert label['label'] == 'cold: independent reading at ' + label['at']
    assert label['fallback_reason'] == reason
    assert result == output.value(original if change != 'down' else cold(ship, SimpleNamespace()))


def test_failed_demand_write_keeps_cold_reader_even_with_a_fresh_publication(published, monkeypatch):
    _, _, _, original = published
    def unavailable(*args, **kwargs):
        raise PermissionError('ordinary unwritable destination')
    def unused(*args, **kwargs):
        raise AssertionError('a failed demand write must not read the publication')

    monkeypatch.setattr(status_snapshot, '_write', unavailable)
    monkeypatch.setattr(status_snapshot, '_read', unused)
    result = status()
    label = result.pop('reading')
    assert label['mode'] == 'cold' and label['fallback_reason'] == 'demand-write-failed'
    assert result == output.value(original)


def test_accounting_evidence_expires_before_the_served_reading(published, monkeypatch):
    ship, _, clock, _ = published
    observed = time.time()
    accounting_now = [observed]
    monkeypatch.setattr(accounting_health, 'time', SimpleNamespace(time=lambda: accounting_now[0]))
    health = accounting_health.Health()
    accounting_health.publish(ship.runtime, health)
    assert presentation.publish(ship, SimpleNamespace(), presentation.framework_stamp(), None, None)
    clock[:] = [time.time_ns(), time.monotonic_ns()]
    pid = servicectl.read_heartbeat(ship.runtime)[0]
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda *args, **kwargs: (pid, 0.1))
    monkeypatch.setattr(servicectl, 'read_pass', lambda *args, **kwargs: (pid, 10.01, 'status'))

    accounting_now[0] = observed + servicectl.STALE_SECONDS - 0.01
    first = status()
    assert first['reading']['mode'] == 'served'
    assert first['facts']['accounting'] == accounting_health.PENDING

    clock[:] = [stamp + 10_010_000_000 for stamp in clock]
    accounting_now[0] = observed + servicectl.STALE_SECONDS + 0.01
    result = status()
    assert result['reading']['mode'] == 'cold'
    assert result['reading']['fallback_reason'] == 'accounting-unknown'
    assert result['service'] == 'ok'
    assert result['facts']['accounting'] == accounting_health.UNKNOWN


@pytest.mark.parametrize('expired_clock', [0, 1], ids=['wall', 'monotonic'])
def test_either_clock_aging_to_its_bound_stops_before_live_checks(published, monkeypatch, expired_clock):
    ship, _, clock, _ = published
    clock[:] = [value + status_snapshot.MAX_AGE_NS - 1 for value in clock]
    clock[expired_clock] += 1
    def unused(*args, **kwargs):
        raise AssertionError('a stale publication must stop before reading live service state')

    monkeypatch.setattr(watch, 'service_state', unused)
    assert status_snapshot.served_result(ship) == (None, 'snapshot-aged')


@pytest.mark.parametrize(('elapsed', 'reason'), [
    (status_snapshot.MAX_AGE_NS, 'snapshot-aged-after-checks'),
    (50_000_001, 'snapshot-time-invalid-after-checks'),
])
def test_freshness_failure_during_validation_reports_the_last_check(published, monkeypatch, elapsed, reason):
    ship, _, clock, _ = published
    accounting_reading = watch.accounting_reading

    def expire_snapshot(*args):
        clock[0] += elapsed
        return accounting_reading(*args)

    monkeypatch.setattr(watch, 'accounting_reading', expire_snapshot)
    assert status_snapshot.served_result(ship) == (None, reason)


def test_demand_never_renews_the_readings_time(published):
    ship, _, clock, _ = published
    before = status_snapshot.path(ship.runtime).read_bytes()
    clock[:] = [value + 30_000_000_000 for value in clock]
    assert status_snapshot.request(ship)
    assert status_snapshot.served(ship)['reading']['mode'] == 'served'
    clock[:] = [value + 30_000_000_000 for value in clock]
    assert status_snapshot.requested(ship)
    assert status_snapshot.served(ship) is None
    assert status_snapshot.path(ship.runtime).read_bytes() == before


def test_headless_periodic_collection_begins_on_demand_and_stops_after_five_quiet_minutes(published, monkeypatch):
    ship, _, epoch, _ = published
    now = [1000.0]
    actor = service.Service(ship, SimpleNamespace(clients_attached=lambda sessions: False))
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    observed = []
    monkeypatch.setattr(actor, 'heartbeat', lambda: None)
    monkeypatch.setattr(actor, 'publish_status', lambda: observed.append(actor.status_request[0]) or True)
    monkeypatch.setattr(service.service_status, 'inputs', lambda ship: ())
    try:
        actor.status_due()
        assert observed == []
        assert status_snapshot.request(ship)
        now[0] += 1
        actor.status_due()
        assert observed == ['full']
        now[0] += ship.status_refresh - 1
        actor.status_due()
        assert observed == ['full']
        now[0] += 1
        actor.status_due()
        assert observed == ['full', 'full']
        epoch[:] = [value + status_snapshot.DEMAND_NS for value in epoch]
        now[0] += 300
        actor.status_due()
        assert observed == ['full', 'full']
        assert status_snapshot.request(ship)
        now[0] += 1
        actor.status_due()
        assert observed == ['full', 'full', 'full']
    finally:
        actor.ledger.close()


def test_whole_service_publication_uses_its_warm_store_and_both_indexes(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    ship = shipmod.load(tmp_path)
    ship.runtime.mkdir()
    lock = servicectl.acquire_lock(ship.runtime)
    actor = service.Service(ship, SimpleNamespace())
    message = actor.store.new('order', 'issuer', 'recipient', 'Ordinary status work')
    loads = []
    load = post.Store._load_current
    def counted(store):
        loads.append(store)
        return load(store)
    monkeypatch.setattr(post.Store, '_load_current', counted)
    try:
        actor.first_beat()
        assert actor.publish_status()
        assert loads == [actor.store]
        served = status_snapshot.served(ship)
        assert served is not None
        assert served['open_orders'] == [output.value(watch.open_order(message))]
        served.pop('reading')
        assert served == output.value(watch.status_reading(ship, SimpleNamespace()))
    finally:
        actor.ledger.close()
        lock.close()


def test_status_publication_and_demand_do_not_change_accounting_certificate(published, monkeypatch):
    from quarterdeck import accounting_gate, trusted_files
    ship, _, _, _ = published
    trusted_files.root(ship.runtime).mkdir(exist_ok=True)
    for name in (status_snapshot.NAME, status_snapshot.PUBLIC):
        status_snapshot.path(ship.runtime, name).unlink()
    status_snapshot.path(ship.runtime).parent.rmdir()
    monkeypatch.setattr(presentation, 'time', status_snapshot.time)
    actor = service.Service(ship, SimpleNamespace())
    native_time = time.time_ns
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: native_time() + 10 * post.POST_TIMESTAMP_TICK_NS,
        monotonic=time.monotonic))
    gate = accounting_gate.Gate()
    try:
        actor.first_beat()
        gate.begin(actor, ())
        gate.finish(actor, actor.ledger.db.total_changes, full=True)
        assert gate.completed is not None and not gate.allowed(actor)
        before = accounting_gate.capture(actor, ())
        assert status_snapshot.path(ship.runtime).parent == ship.runtime / 'status'
        for _ in range(2):
            assert actor.publish_status()
            assert accounting_gate.capture(actor, ()) == before
            assert not gate.allowed(actor)
        assert status_snapshot.request(ship)
        assert status_snapshot.served(ship) is not None
        assert accounting_gate.capture(actor, ()) == before
        assert not gate.allowed(actor)
    finally:
        actor.ledger.close()
