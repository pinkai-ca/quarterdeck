"""Operational Antigravity comparisons with synthetic SQLite records and terminal footers."""

from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from quarterdeck import model_mismatch, post, request_queue, watch
from quarterdeck.harness import operational_models
from quarterdeck.harness.antigravity import AntigravityHarness
from quarterdeck.seat import Seat
from quarterdeck.service import Service
from quarterdeck.ship import Pool, SeatSpec, Session, Ship
from quarterdeck.tmux import Pane
from tests.antigravity_shapes import AntigravityShape


VERSION = '1.5.18'
TIERLESS_VERSION = '1.5.24'
MODEL_ID = 'gemini-4-carbon-high'
HIGH = 'Gemini 4 Carbon (High)'
FAMILY = 'Gemini 4 Carbon'
MEDIUM = 'Gemini 4 Carbon (Medium)'
ARGON = 'Gemini 4 Argon'
ARGON_LOW = 'Gemini 4 Argon (Low)'


@pytest.fixture
def world(tmp_path):
    spec = SeatSpec('sample', 'crew', 'worker', 'antigravity', ('pool',), model=MODEL_ID, model_mode='named')
    ship = Ship(tmp_path, 'example', 'operator', tmp_path, {'pool': Pool('pool', 'antigravity')},
                {'crew': Session('crew', 'qd')}, {spec.name: spec})
    pane = Pane('%1', 'qd', spec.name, 4242, 80, 24, False, False, None)

    class SyntheticTmux:
        text = ''

        def pane(self, pane_id):
            return self.current

        def capture(self, pane_id, history=0):
            return self.text

    tmux = SyntheticTmux()
    tmux.current = pane
    seat = Seat(ship, spec, tmux)
    seat.folder.mkdir(parents=True, exist_ok=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)

    def launch(version):
        (seat.trusted / 'launch.json').write_text(json.dumps(dict(
            pane=pane.id, pid=pane.pid, at=datetime.now(timezone.utc).isoformat(), pool='pool',
            resume=None, argv=['agy'], version=version, harness='antigravity')))

    def record(model):
        shape = AntigravityShape(seat.home, tmp_path, 'synthetic', model)
        shape.begin('hello', model, 'high')
        shape.end('hello')
        (seat.trusted / 'record').write_text(f'{shape.path}\n')

    def use_screen(family, effort=None):
        (seat.trusted / 'record').unlink(missing_ok=True)
        rule = '─' * 80
        footer = f'{family} · {effort}' if effort else family
        tmux.text = f'{rule}\n>\n{rule}\n? for shortcuts  {footer}\n'

    def start_service():
        service = object.__new__(Service)
        service.resolved_seats = lambda: [seat]
        service.systems_recipients = lambda seat: ['systems']
        service.store = post.Store(ship.runtime)
        service.log = lambda *args, **kwargs: pytest.fail(str(kwargs))
        return service

    launch(VERSION)
    return SimpleNamespace(seat=seat, ship=ship, service=start_service(), start_service=start_service,
                           record=record, screen=use_screen, launch=launch, tmux=tmux, pane=pane)


def journal(world):
    return model_mismatch.load(world.ship.runtime, world.seat.name)


def alerts(world):
    return model_mismatch.unrouted(world.ship, [world.seat], pending_model=request_queue.pending_model)


def status_text(world):
    row = watch.reading(world.seat, world.service.store)
    facts = watch.Facts(service='ok', waiting=0, oldest=0, blind=0, model_mismatches=alerts(world))
    return row, '\n'.join(watch.render_table(dict(service='ok', seats=[row], open_orders=[], usage=[], facts=facts)))


def start_with_legacy_record(world, model, monkeypatch):
    world.record(model)
    # Generate the on-disk journal and immutable report using just the adapter.
    with monkeypatch.context() as legacy:
        legacy.setattr(operational_models, 'identity', lambda *args, **kwargs: None)
        world.service.model_differences()
        assert alerts(world)
    world.service = world.start_service()


@pytest.mark.parametrize(('version', 'screen_effort'), [(VERSION, 'high'), (TIERLESS_VERSION, None)])
@pytest.mark.parametrize('source', ['record', 'screen'])
def test_native_pair_clears_existing_alarm_in_each_service_context(world, version, screen_effort, source, monkeypatch):
    world.launch(version)
    start_with_legacy_record(world, HIGH, monkeypatch)
    prior = journal(world)
    reports = world.service.store.all()
    assert prior['active'] and prior['key'] == ['antigravity', MODEL_ID, HIGH]
    assert len(reports) == 1

    if source == 'screen':
        world.screen(FAMILY, screen_effort)
    reading = model_mismatch.observe(world.seat)
    running = FAMILY if source == 'screen' and screen_effort is None else HIGH
    assert (reading.status, reading.source, reading.running) == ('match', source, running)
    world.service.model_differences()
    assert journal(world) == {**prior, 'active': False}
    assert world.service.store.all() == reports
    row, text = status_text(world)
    assert row.model_text == (HIGH if source == 'record' else FAMILY)
    assert 'model mismatch' not in text and f'(ship file: {MODEL_ID})' not in text


@pytest.mark.parametrize('version', [VERSION, TIERLESS_VERSION])
@pytest.mark.parametrize(('source', 'model', 'effort', 'shown'), [
    ('record', ARGON_LOW, None, ARGON_LOW),
    ('record', MEDIUM, None, MEDIUM),
    ('screen', ARGON, 'low', ARGON),
    ('screen', FAMILY, 'medium', FAMILY),
])
def test_distinct_family_and_tier_alert_from_record_and_screen(world, version, source, model, effort, shown):
    world.launch(version)
    if source == 'record':
        world.record(model)
    else:
        world.screen(model, effort)
    world.service.model_differences()
    reading = model_mismatch.observe(world.seat)
    assert (reading.status, reading.source) == ('mismatch', source)
    assert journal(world)['active']
    report, = world.service.store.all()
    assert f'ship declares {HIGH}' in report.body and f'in its {source}' in report.body
    row, text = status_text(world)
    assert row.model_text == f'{shown} (ship file: {MODEL_ID})'
    assert f'model mismatch {reading.running} / declared {HIGH}' in text
    world.service.model_differences()
    assert world.service.store.all() == [report]


def test_existing_real_difference_keeps_immutable_report_across_new_catalogue(world, monkeypatch):
    start_with_legacy_record(world, ARGON_LOW, monkeypatch)
    prior = journal(world)
    report, = world.service.store.all()

    world.service.model_differences()
    assert journal(world) == prior
    assert world.service.store.all() == [report]
    assert alerts(world) == [f'sample: model mismatch {ARGON_LOW} / declared {HIGH}; no systems seat up']

    world.service.systems_recipients = lambda seat: ['systems', 'backup']
    world.service.model_differences()
    by_recipient = {message.to: message for message in world.service.store.all()}
    assert by_recipient['systems'] == report
    assert by_recipient['backup'].body == report.body
    assert journal(world)['key'] == prior['key']


def test_pending_control_still_uses_the_request_owners_existing_identity(world):
    world.record(ARGON_LOW)
    request_queue.enqueue(world.ship.runtime, 'control', dict(seat='sample', name='model', value=MODEL_ID))
    world.service.model_differences()
    assert not journal(world)['active'] and world.service.store.all() == []


@pytest.mark.parametrize(('version', 'screen_effort'), [(VERSION, 'high'), (TIERLESS_VERSION, 'high'),
                                                      (TIERLESS_VERSION, None)])
def test_tierless_record_does_not_borrow_model_evidence_from_screen(world, version, screen_effort):
    world.launch(version)
    world.screen(FAMILY, screen_effort)
    world.record(FAMILY)
    world.service.model_differences()
    assert journal(world)['active'] and journal(world)['source'] == 'record'
    report, = world.service.store.all()
    assert f'program reports {FAMILY} in its record' in report.body
    row, status = status_text(world)
    assert row.model_source == 'record'
    assert row.effort == screen_effort and row.model_screen_effort is None
    assert row.model_text == f'{FAMILY} (ship file: {MODEL_ID})'
    assert f'model mismatch {FAMILY} / declared {HIGH}' in status


@pytest.mark.parametrize('source', ['record', 'screen'])
def test_1524_measured_names_create_no_notice(world, source):
    world.launch(TIERLESS_VERSION)
    world.screen(FAMILY)
    if source == 'record':
        world.record(HIGH)
    else:
        assert watch.running_settings(world.seat) == {}  # quota's model evidence is unchanged
    expected_model = HIGH if source == 'record' else FAMILY
    world.service.model_differences()
    assert world.service.store.all() == []
    reading = model_mismatch.observe(world.seat)
    assert (reading.status, reading.source, reading.running) == ('match', source, expected_model)
    assert not journal(world)['active']
    row, status = status_text(world)
    assert (row.model_text, row.model_source, row.effort) == (expected_model, source, None)
    assert 'model mismatch' not in status and f'(ship file: {MODEL_ID})' not in status


def test_1524_record_wins_over_disagreeing_footer(world):
    world.launch(TIERLESS_VERSION)
    world.screen(ARGON, 'low')
    world.record(HIGH)
    world.service.model_differences()
    assert world.service.store.all() == [] and not journal(world)['active']
    row, status = status_text(world)
    assert (row.model_text, row.model_source, row.model_screen_effort) == (HIGH, 'record', None)
    assert 'model mismatch' not in status


@pytest.mark.parametrize(('version', 'model'), [(VERSION, FAMILY), ('1.5.25', FAMILY),
                                                (TIERLESS_VERSION, 'Gemini-4-Carbon')])
def test_unmeasured_tierless_footer_does_not_supply_a_model(world, version, model):
    world.launch(version)
    world.screen(model)
    assert model_mismatch.observe(world.seat).status == 'unknown'
    row, _ = status_text(world)
    assert row.model is None and row.model_source is None


def test_tierless_model_text_without_a_composer_is_not_footer_evidence(world):
    world.launch(TIERLESS_VERSION)
    world.tmux.text = f'{"─" * 80}\n  {FAMILY}\n'
    assert model_mismatch.observe(world.seat).status == 'unknown'
    row, _ = status_text(world)
    assert row.model is None and row.model_source is None


@pytest.mark.parametrize('version', ['1.5.17', '1.5.19', '1.5.23', '1.5.25', None])
def test_carbon_pair_and_footer_are_only_equivalent_in_the_measured_version(version):
    harness = AntigravityHarness()
    assert model_mismatch.compare(harness, MODEL_ID, HIGH, version=version).status == 'mismatch'
    assert model_mismatch.compare(harness, MODEL_ID, FAMILY, version=version, source='screen',
                                  screen_effort='high').status == 'mismatch'
    assert model_mismatch.compare(harness, MODEL_ID, FAMILY, version=version, source='screen').status == 'mismatch'


def test_catalogue_lookup_preserves_legacy_pairs_unknown_names_and_quota_scope():
    harness = AntigravityHarness()
    compare = model_mismatch.compare
    assert compare(harness, 'gemini-4-argon-low', ARGON_LOW, version=VERSION).status == 'match'
    assert compare(harness, MODEL_ID, FAMILY, version=VERSION, source='screen').status == 'mismatch'
    assert compare(harness, MODEL_ID, FAMILY, version=VERSION, source='record', screen_effort='high').status == 'mismatch'
    assert compare(harness, MODEL_ID, 'Gemini-4-Carbon', version=VERSION, source='screen',
                   screen_effort='high').status == 'mismatch'
    assert compare(harness, MODEL_ID, 'Gemini-4-Carbon', version=TIERLESS_VERSION, source='screen').status == 'mismatch'
    assert compare(harness, 'gemini-4-argon-low', FAMILY, version=TIERLESS_VERSION, source='screen').status == 'mismatch'
    assert harness.model_matches(MODEL_ID, HIGH) is None
    for group, measured in (('Gemini Models', True), ('Gemini 4 Argon', None), ('Claude and GPT models', False)):
        assert harness.usage_scope(group, MODEL_ID) is measured
        assert harness.usage_scope(group, HIGH) is measured
        for unmeasured in (FAMILY, MEDIUM, 'gemini-4-carbon-medium'):
            assert harness.usage_scope(group, unmeasured) is None


def take_down(world, how):
    """The realistic ways a seat is down while its old journal stands."""
    if how == 'dead pane':  # the program died; its saved launch binding stays
        world.tmux.current = Pane('%1', 'qd', 'sample', 4242, 80, 24, False, True, 1)
    elif how == 'pane gone':  # its window closed; the binding stays until a down retires it
        world.tmux.current = None
    else:  # qd down retired the launch: no saved binding is left
        world.tmux.current = None
        (world.seat.trusted / 'launch.json').unlink()


def journal_bytes(world):
    return model_mismatch.path(world.ship.runtime, world.seat.name).read_bytes()


@pytest.mark.parametrize('how', ['dead pane', 'pane gone'])
def test_old_equal_journal_is_quiet_while_down_and_kept_until_a_proved_reading(world, how, monkeypatch):
    start_with_legacy_record(world, HIGH, monkeypatch)
    before, reports = journal_bytes(world), world.service.store.all()
    assert json.loads(before)['active'] and json.loads(before)['key'] == ['antigravity', MODEL_ID, HIGH]
    take_down(world, how)
    assert model_mismatch.observe(world.seat).status == 'unknown'
    world.service.model_differences()
    assert journal_bytes(world) == before and world.service.store.all() == reports
    assert alerts(world) == []
    _, text = status_text(world)
    assert 'model mismatch' not in text

    world.tmux.current = world.pane  # back up on the same release: a proved reading clears it
    world.service.model_differences()
    assert journal(world) == {**json.loads(before), 'active': False}
    assert world.service.store.all() == reports and alerts(world) == []


def test_old_journal_without_a_saved_launch_has_no_version_and_keeps_its_alert(world, monkeypatch):
    start_with_legacy_record(world, HIGH, monkeypatch)
    before = journal_bytes(world)
    take_down(world, 'qd down')
    world.service.model_differences()
    assert journal_bytes(world) == before
    # No version is proved, so 1.5.18's equality is not adopted.
    assert alerts(world) == [f'sample: model mismatch {HIGH} / declared {MODEL_ID}; no systems seat up']


@pytest.mark.parametrize('how', ['dead pane', 'pane gone'])
def test_down_seat_keeps_a_real_difference_and_the_version_boundary(world, how, monkeypatch):
    start_with_legacy_record(world, ARGON_LOW, monkeypatch)
    take_down(world, how)
    world.service.model_differences()
    assert alerts(world) == [f'sample: model mismatch {ARGON_LOW} / declared {HIGH}; no systems seat up']


@pytest.mark.parametrize('version', ['1.5.17', '1.5.19'])
def test_down_seat_on_another_release_keeps_the_carbon_alert(world, version, monkeypatch):
    start_with_legacy_record(world, HIGH, monkeypatch)
    world.launch(version)
    take_down(world, 'dead pane')
    world.service.model_differences()
    assert alerts(world) == [f'sample: model mismatch {HIGH} / declared {MODEL_ID}; no systems seat up']
