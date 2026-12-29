from datetime import timedelta
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_health, alarms, cli, copy_state, fleet_post, headlines, model_mismatch, post
from quarterdeck import presentation, record_growth, server_recovery, servicectl, ship
from quarterdeck import usage_forecast, watch
from quarterdeck.harness import record_file


@pytest.fixture
def pair(tmp_path):
    def declare(name, relation=''):
        folder = tmp_path / 'ships' / name
        folder.mkdir(parents=True)
        (folder / 'ship.toml').write_text(f'''[ship]
name = "{name}"
code = "checkout"
{relation}
[pools.fake]
provider = "synthetic"
[sessions.crew]
[seats.sentry]
session = "crew"
role = "systems"
harness = "fake"
pool = "fake"
''')
        return ship.load(folder)

    return declare('mission', 'tended_by = "tender"'), declare('tender')


@pytest.mark.parametrize('channel,key', [
    ('human', 'synthetic alert'),
    ('detached', ['prior launch has an unconfirmed delivery']),
    ('selection', 'synthetic selection alert'),
    ('manual-fresh', {'generation': 'one', 'source': {}, 'reading': 'synthetic reading'}),
    ('write-bound-floor', 'synthetic disk floor alert'),
    ('jail-sweep', 'synthetic cleanup notice'),
    ('output-limit', 'synthetic output limit'),
    ('staged-move', 'synthetic staged move'),
])
def test_shared_alarm_categories_reuse_the_same_report_on_the_fleet_route(pair, channel, key):
    mission, tender = pair
    source, destination = post.Store(mission.runtime), post.Store(tender.runtime)
    service = SimpleNamespace(ship=mission, store=source, _up=lambda _: False)
    for _ in range(2):
        alarms.notify(service, 'worker', False, key, 'Synthetic operational alert.', channel=channel)
    relayed, = source.all()
    assert relayed.to == 'sentry@tender'
    assert fleet_post.run(mission, source) == []
    assert fleet_post.run(tender, destination) == []
    alarms.notify(service, 'worker', False, key, 'Synthetic operational alert.', channel=channel)
    received, = destination.all()
    assert received.id == relayed.id and received.sender == 'ship@mission' and received.to == 'sentry'
    assert len(source.all()) == 1


def test_live_peer_with_missing_publication_has_independent_health(pair, monkeypatch):
    mission, tender = pair
    mission.runtime.mkdir()
    monkeypatch.setattr(watch, 'service_state', lambda runtime: 'ok')
    assert presentation.fleet_reading(tender)['tended_ships'] == {
        'mission': {'service': 'service ok', 'alerts': ['alerts unavailable']},
    }
    line = presentation.collected_line('SERVICE DOWN', None, fleet=presentation.fleet_reading(tender))
    assert line.startswith('SERVICE DOWN') and 'mission: alerts unavailable' in line


DISK = 'disk: root 90%'
PEER_ONLY = 'sentry: synthetic pending work'


@pytest.fixture
def published_pair(pair, monkeypatch):
    mission, tender = pair
    clock = SimpleNamespace(wall=1_999_000_000_000_000_000, monotonic=100_000_000_000)
    for name in ('QD_SEAT', copy_state.DEFAULT_SHIP_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(presentation.time, 'time_ns', lambda: clock.wall)
    monkeypatch.setattr(presentation.time, 'monotonic_ns', lambda: clock.monotonic)
    monkeypatch.setattr(presentation, 'process_start', lambda pid: 'synthetic start')
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (os.getpid(), 0))
    monkeypatch.setattr(servicectl, 'read_pass', lambda runtime, **kwargs: (os.getpid(), 0, 'pass'))
    monkeypatch.setattr(accounting_health, 'reading', lambda runtime: None)
    monkeypatch.setattr(cli.Tmux, 'for_ship', classmethod(lambda cls, ship: None))
    facts = {
        tender.folder: watch.Facts('ok', 0, 0, 0, disks=[('root', 90)]),
        mission.folder: watch.Facts('ok', 0, 0, 0, disks=[('root', 90)], pending=[PEER_ONLY]),
    }
    monkeypatch.setattr(watch, 'facts', lambda ship, *args, **kwargs: facts[ship.folder])
    framework = presentation.framework_stamp()
    for current in pair:
        current.runtime.mkdir()
        assert presentation.publish(current, None, framework, post.Store(current.runtime),
                                    post.Attempts(current.runtime), line_only=True)
    return mission, tender, facts[tender.folder], clock


@pytest.mark.parametrize('route', ['cached', 'older-plain', 'stale', 'bootstrap-cold',
                                  'parser-published', 'parser-cold', 'in-process'])
def test_private_short_routes_show_shared_alert_once(published_pair, monkeypatch, route):
    _, tender, _, clock = published_pair
    publication = tender.runtime / presentation.NAME
    if route == 'cached':
        assert presentation.cached_line(tender.folder) is not None
    if route in ('bootstrap-cold', 'parser-cold'):
        publication.unlink()
    if route == 'older-plain':
        data = json.loads(publication.read_text())
        del data['headline']
        publication.write_text(json.dumps(data))
    if route == 'stale':
        clock.wall += 46_000_000_000
        clock.monotonic += 46_000_000_000
    if route not in ('bootstrap-cold', 'parser-cold', 'in-process'):
        def unexpected_collection(*args, **kwargs):
            pytest.fail('the tender should use its publication')
        monkeypatch.setattr(watch, 'facts', unexpected_collection)
    if route.startswith('parser'):
        monkeypatch.setattr(cli, 'load_ship', lambda args: tender)
        result = cli.cmd_status(SimpleNamespace(line=True, json=False))
        line = result.render(result.data)
    elif route == 'in-process':
        line = watch.line(tender, None)
    else:
        line = presentation.command_line(['--ship', str(tender.folder), 'status', '--line'])
    items = line.split(headlines.SEPARATOR)
    assert items.count(DISK) == 1
    assert f'mission: {DISK}' not in items
    assert f'mission: {PEER_ONLY}' in items
    if route == 'stale':
        assert 'status stale: published 46s ago' in items


@pytest.mark.parametrize('peer_state,expected', [('down', 'service down'), ('unreadable', 'alerts unavailable'),
                                                ('unknown', 'service evidence unavailable')])
def test_private_short_line_keeps_independent_peer_health(published_pair, monkeypatch, peer_state, expected):
    mission, tender, facts, _ = published_pair
    facts.pending.append(expected)
    if peer_state == 'down':
        monkeypatch.setattr(servicectl, 'alive', lambda runtime: runtime != mission.runtime)
    elif peer_state == 'unreadable':
        (mission.runtime / presentation.NAME).write_text('{invalid')
    else:
        def unreadable_health(runtime):
            raise OSError('synthetic unavailable service evidence')
        monkeypatch.setattr(watch, 'service_state', unreadable_health)
    items = watch.line(tender, None).split(headlines.SEPARATOR)
    assert expected in items and f'mission: {expected}' in items


@pytest.mark.parametrize('stale', [False, True])
def test_tender_publication_tracks_rest_and_its_removal(published_pair, monkeypatch, stale):
    peer, tender, _, clock = published_pair
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: runtime != peer.runtime)
    if stale:
        clock.wall += 46_000_000_000
        clock.monotonic += 46_000_000_000
    argv = ['--ship', str(tender.folder), 'status', '--line']
    assert 'mission: service down' in presentation.command_line(argv)
    original = peer.file.read_text()
    peer.file.write_text(ship.edit(original, 'ship', 'at_rest', True))
    line = presentation.command_line(argv)
    assert 'mission' not in line and DISK in line
    peer.file.write_text(original)
    assert 'mission: service down' in presentation.command_line(argv)


def test_compacted_local_alert_does_not_hide_peer_detail(published_pair):
    _, tender, facts, _ = published_pair
    facts.disks.insert(0, ('x' * 105, 91))
    facts.needs_human.append('synthetic worker')
    items = watch.line(tender, None).split(headlines.SEPARATOR)
    assert '2 disk alerts' in items and DISK not in items
    assert f'mission: {DISK}' in items and f'mission: {PEER_ONLY}' in items


def test_detailed_status_keeps_all_peer_alerts(published_pair, monkeypatch):
    _, tender, facts, _ = published_pair
    monkeypatch.setattr(cli, 'load_ship', lambda args: tender)
    monkeypatch.setattr(watch, 'status_reading', lambda *_: dict(service='ok', facts=facts, seats=[],
                                                               open_orders=[], usage=[]))
    result = cli.cmd_status(SimpleNamespace(line=False, json=False))
    assert result.data['tended_ships']['mission'] == dict(service='service ok', alerts=[DISK, PEER_ONLY])
    rows = result.render(result.data)
    assert rows.count(f'    {DISK}') == 2
    start = rows.index('  mission: service ok')
    assert rows[start + 1:start + 3] == [f'    {DISK}', f'    {PEER_ONLY}']


@pytest.fixture
def source_service(pair):
    mission, _ = pair
    mission.runtime.mkdir()
    service = SimpleNamespace(ship=mission, runtime=mission.runtime, store=post.Store(mission.runtime),
                              _up=lambda _: False)
    service.systems_recipients = lambda seat: alarms.systems(service, seat.name)
    return service


def assert_one_relay(service):
    relay, = service.store.all()
    assert relay.to == 'sentry@tender'


def test_model_difference_replays_its_qualified_intent(source_service, monkeypatch):
    service = source_service
    seat = SimpleNamespace(ship=service.ship, name='worker', launched=lambda: None,
                           harness=SimpleNamespace(name='fake', model_identity=lambda model, **kw: model),
                           spec=SimpleNamespace(model='declared'))
    monkeypatch.setattr(model_mismatch, 'observe', lambda seat: model_mismatch.Reading(
        'mismatch', 'declared', 'running', 'record'))
    for _ in range(2):
        model_mismatch.step(service, seat, lambda *_: False)
    assert_one_relay(service)


def test_weekly_forecast_keeps_its_deduplication_on_the_fleet_route(source_service, monkeypatch):
    forecast = SimpleNamespace(pool='fake', window='7d', resets_at=post.now() + timedelta(days=1),
                               warning=True, describe=lambda **kw: 'Synthetic usage forecast.')
    monkeypatch.setattr(usage_forecast, 'readings', lambda *_: [forecast])
    for _ in range(2):
        usage_forecast.notify(source_service)
    assert_one_relay(source_service)


@pytest.mark.parametrize('pressure', [
    record_file.Pressure(10, 16, 8, record_file.COMPATIBILITY_READ, record_file.COMPATIBILITY_READ, 'synthetic'),
    record_file.Pressure(64 * record_file.MiB, record_file.LINES_BOUND, record_file.LINES_BOUND),
], ids=['exhausted', 'half-size'])
def test_crew_record_growth_keeps_one_qualified_report(source_service, monkeypatch, pressure):
    service = source_service
    seat = SimpleNamespace(session=SimpleNamespace(human=False), name='worker', launched=lambda: None,
                           trusted=service.runtime / 'synthetic-worker')
    monkeypatch.setattr(record_growth, '_sample', lambda *args: ('synthetic', pressure))
    for now in (1, 2):
        record_growth.observe(service, seat, now)
    assert_one_relay(service)


def test_server_recovery_has_a_fleet_systems_destination(source_service):
    server_recovery._report(source_service, 'Synthetic recovery.')
    assert_one_relay(source_service)
