"""The two saved menu forms, ordinary delivery holds and the service alarm clock."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quarterdeck import acts, alarms, headlines, post, service, ship as shipmod, stalled_turn, watch, unread_screen
from quarterdeck.door import Door
from quarterdeck.seat import Launched, Seat
from quarterdeck.tmux import Pane
from tests.conftest import FIXTURES


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
WAIT = 'working, waiting on the provider'
ALARM = f'worker-1: {WAIT} beyond the ordinary stall bound'
START = datetime(2032, 5, 1, tzinfo=timezone.utc)


def saved_menu(sample):
    rows = json.loads((FIXTURES / f'codex/0.166.0/provider-wait-{sample}.json').read_text())
    return '\n'.join(rows) + '\n'


@pytest.fixture
def observed(drydock, monkeypatch, request):
    ship = shipmod.load(drydock)
    spec = replace(ship.seat('worker-1'), harness='codex', session=getattr(request, 'param', 'crew'))
    ship.seats[spec.name] = spec
    frame = SimpleNamespace(text=saved_menu(1), now=START)
    pane = Pane('%1', spec.session, 'worker', 123, 319, 78, False, False, None)

    def unexpected(*args, **kwargs):
        pytest.fail('the provider wait must not type, press or click')

    tmux = SimpleNamespace(read_pane=lambda *_: (pane, frame.text), pane=lambda _: pane,
                           keys=unexpected, paste=unexpected, click=unexpected)
    seat = Seat(ship, spec, tmux)
    seat.trusted.mkdir(parents=True)
    launch = Launched(pane.id, pane.pid, '2000-01-01T00:00:00+00:00',
                      spec.pools[0], None, ['codex'], '0.166.0', 'codex')
    launch_path = seat.trusted / 'launch.json'
    launch.write(launch_path)
    monkeypatch.setattr(watch, 'seats', lambda *_: [seat])
    monkeypatch.setattr(alarms, 'now', lambda: frame.now)
    monkeypatch.setattr(post, 'now', lambda: frame.now)
    svc = service.Service(ship, tmux)
    try:
        yield SimpleNamespace(seat=seat, ship=ship, pane=pane, launch=launch, launch_path=launch_path,
                              frame=frame, svc=svc, tmux=tmux)
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('sample', [1, 2])
def test_saved_menu_holds_delivery_without_an_available_action(observed, sample, monkeypatch):
    w = observed
    w.frame.text = '• Synthetic earlier output\n' + saved_menu(sample)
    door = Door(w.seat)
    screen = door.screen()
    assert screen.working is True
    assert screen.box is None and screen.interruption is None
    reading = door.reading(screen)
    assert not reading.open and reading.working is True and str(reading) == WAIT
    assert door.clear_known(screen) == screen
    for speed in (None, 'interrupt'):
        delivery = door.deliver('Synthetic incoming message', speed=speed)
        assert delivery.result == 'withheld' and delivery.detail == WAIT
        message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic incoming message', speed=speed)
        assert WAIT in w.svc._deliver_current(w.seat, message)
    assert not w.svc.attempts.all()
    assert 'no interrupt key sent' in door.interrupt()

    # The explicit choice path is already authorized by the fixture. Exercise the menu disposition only.
    monkeypatch.setattr(acts, 'authority', lambda *args, **kwargs: None)
    for choice in ('Retry with a faster model', 'Dismiss and keep waiting', 'Learn more'):
        assert acts.press(w.svc, w.seat, choice, 'fixture') == f'refused: {WAIT}; nothing is pressed'
    assert not acts.path(w.seat).exists()


@pytest.mark.parametrize('change', [
    lambda text: text.replace('little extra thought', 'little more thought'),
    lambda text: text.replace("It may be less capable", "It is less capable"),
    lambda text: text.replace('› 1.', '  1.').replace('  2.', '› 2.'),
    lambda text: text.replace('  3. Learn more', '  3. Show more'),
    lambda text: text.replace('No action is required.', 'Action is required.'),
    lambda text: text.replace('       \n› 1.', 'extra row\n› 1.'),
    lambda text: text.replace('\n  3. Learn more', '  3. Learn more'),
    lambda text: text + 'unrelated footer\n',
])
def test_menu_near_forms_keep_the_ordinary_unknown_reading(observed, change):
    w = observed
    changed = change(w.frame.text)
    assert changed != w.frame.text
    w.frame.text = changed
    screen = Door(w.seat).screen()
    assert screen.working is None and screen.box is None and screen.interruption is None
    reading, alarm = Door(w.seat).human_obstruction()
    # Not the measured menu, so not a provider wait: a list of choices with no box that the door may not refuse here
    # (no turn proved closed), held for Systems and never typed into (law: one-door); the alarm says so. Its words are
    # the replacement design's fixed hold.
    assert not reading.open and alarm == reading.reason == unread_screen.held('choices')


@pytest.mark.parametrize('changes', [
    {'version': '0.166.1'}, {'version': None}, {'pane': '%2'}, {'pid': 234},
])
def test_exact_text_requires_the_measured_launch(observed, changes):
    w = observed
    replace(w.launch, **changes).write(w.launch_path)
    screen = Door(w.seat).read_frame(w.pane, w.frame.text)
    assert screen.working is None and screen.interruption is None


def test_copy_mode_cannot_supply_a_live_menu(observed):
    w = observed
    screen = Door(w.seat).read_frame(replace(w.pane, in_mode=True), w.frame.text)
    assert screen.working is None and screen.interruption is None


def test_named_alarm_ages_across_service_restart_and_padding_changes(observed):
    w = observed
    w.svc.needs_human(w.seat)
    assert not w.svc.store.all()
    assert w.seat.name not in watch.facts(w.ship, w.tmux, walls=[], login=[]).needs_human

    w.frame.text = saved_menu(2)
    w.frame.now = START + timedelta(seconds=watch.STALL_SECONDS - 1)
    restarted = service.Service(w.ship, w.tmux)
    try:
        restarted.needs_human(w.seat)
        assert not restarted.store.all()
        assert ALARM not in headlines.status_line(watch.facts(w.ship, w.tmux, walls=[], login=[]))

        w.frame.now += timedelta(seconds=1)
        restarted.needs_human(w.seat)
        reports = restarted.store.all()
        assert len(reports) == 1 and reports[0].body == ALARM
        facts = watch.facts(w.ship, w.tmux, walls=[], login=[])
        assert w.seat.name in facts.needs_human and ALARM in headlines.status_line(facts)
        restarted.needs_human(w.seat)
        assert restarted.store.all() == reports
    finally:
        restarted.ledger.close()


@pytest.mark.parametrize('cleared_by', ['composer', 'launch'])
def test_wait_age_restarts_after_the_menu_or_launch_changes(observed, cleared_by):
    w = observed
    w.svc.needs_human(w.seat)
    w.frame.now += timedelta(seconds=watch.STALL_SECONDS - 1)
    if cleared_by == 'composer':
        w.frame.text = '› Ask Codex to do anything\n\n  GPT-6-Astra low · ~/generated\n'
        w.svc.needs_human(w.seat)
        w.frame.text = saved_menu(1)
    else:
        replace(w.launch, at='2000-01-01T00:01:00+00:00').write(w.launch_path)
    w.svc.needs_human(w.seat)
    w.frame.now += timedelta(seconds=1)
    w.svc.needs_human(w.seat)
    assert not w.svc.store.all()
    w.frame.now += timedelta(seconds=watch.STALL_SECONDS - 1)
    w.svc.needs_human(w.seat)
    assert [message.body for message in w.svc.store.all()] == [ALARM]


@pytest.mark.parametrize('observed', ['office'], indirect=True)
def test_provider_wait_alarm_can_stand_beside_the_human_turn_alarm(observed, monkeypatch):
    w = observed
    stalled = 'synthetic existing stalled-turn alarm'
    monkeypatch.setattr(stalled_turn, 'alarm', lambda seat: stalled)
    w.svc.needs_human(w.seat)
    assert [message.body for message in w.svc.store.all()] == [f'{w.seat.name}: {stalled}']
    w.frame.now += timedelta(seconds=watch.STALL_SECONDS)
    w.svc.needs_human(w.seat)
    assert sorted(message.body for message in w.svc.store.all()) == [f'{w.seat.name}: {stalled}', ALARM]
    assert ALARM in headlines.status_line(watch.facts(w.ship, w.tmux, walls=[], login=[]))
