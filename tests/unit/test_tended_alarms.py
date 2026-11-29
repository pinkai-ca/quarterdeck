from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, fleet_post, model_mismatch, post, presentation, record_growth, server_recovery, ship
from quarterdeck import usage_forecast, watch
from quarterdeck.harness import record_file


@pytest.fixture
def pair(tmp_path):
    def declare(name, relation=''):
        folder = tmp_path / 'ships' / name
        folder.mkdir(parents=True)
        (folder / 'ship.toml').write_text(f'''[ship]
name = "{name}"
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
    line = presentation.collected_line('SERVICE DOWN', None, extra=presentation.fleet_groups(
        presentation.fleet_reading(tender)))
    assert line.startswith('SERVICE DOWN') and 'mission: alerts unavailable' in line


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


def test_crew_record_growth_keeps_one_qualified_report(source_service, monkeypatch):
    service = source_service
    pressure = SimpleNamespace(size=10, first_bound=8, exhausted=record_file.COMPATIBILITY_READ, label='synthetic')
    seat = SimpleNamespace(session=SimpleNamespace(human=False), name='worker', launched=lambda: None,
                           trusted=service.runtime / 'synthetic-worker')
    monkeypatch.setattr(record_growth, '_sample', lambda *args: ('synthetic', pressure))
    for now in (1, 2):
        record_growth.observe(service, seat, now)
    assert_one_relay(service)


def test_server_recovery_has_a_fleet_systems_destination(source_service):
    server_recovery._report(source_service, 'Synthetic recovery.')
    assert_one_relay(source_service)
