"""Generated status observations only. No wake or delivery into a seat."""

from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, human_wake, output, post, presentation, ship as shipmod, watch
from quarterdeck.tmux import Tmux
from .test_status_presentation import live  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
HELD = 'human wake held: record activity unknown (tools)'


@pytest.fixture
def office(drydock, tmux, monkeypatch):
    path = drydock / 'ship.toml'
    path.write_text(path.read_text() + """
[seats.writer]
session = "office"
role = "writer"
harness = "fake"
pool = "fake"
model = "fake-1"
""")
    ship = shipmod.load(drydock)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    reasons, armed = {}, {}
    monkeypatch.setattr(human_wake, 'status', lambda seat: reasons.get(seat.name))
    monkeypatch.setattr(post, 'watch_reading', lambda runtime, seat: post.WatchReading(armed.get(seat, False)))

    def send(name):
        return store.new('question', 'operator', name, 'Synthetic waiting message')

    def collect():
        return watch.collect(ship, tmux, store=store, attempts=attempts)

    return SimpleNamespace(ship=ship, tmux=tmux, store=store, attempts=attempts, reasons=reasons, armed=armed,
                           send=send, collect=collect)


@pytest.mark.parametrize('name', ['desk', 'writer'])
def test_unreachable_human_is_first_in_json_and_line(office, name):  # law: nothing-waits-silently
    office.reasons[name] = HELD
    office.send(name)
    office.send(name)
    office.send('captain')
    facts, _ = office.collect()
    data = output.value(watch.status_reading(office.ship, office.tmux, store=office.store, collected=facts))
    assert data['facts']['needs_human'][0] == name
    assert data['facts']['wake_holds'] == {name: 2}
    assert facts.waiting == 3 and facts.unarmed == [name]
    assert facts.line().startswith(f'{name} cannot hear you since {facts.wake_since[name]} · Type into it · 2 waiting')
    assert headlines.SINCE.fullmatch(facts.wake_since[name])
    assert 'Synthetic waiting message' not in facts.line()


@pytest.mark.parametrize('name, armed, pending, reason', [
    ('captain', False, True, HELD),
    ('desk', True, True, HELD),
    ('desk', None, True, HELD),
    ('desk', False, False, HELD),
    ('desk', False, True, None),
    ('desk', False, True, human_wake.WAITING),
    ('desk', False, True, 'human wake waiting for recorded work to end'),
    ('desk', False, True, 'human wake awaiting service observation'),
])
def test_no_new_alert_without_all_conditions(office, name, armed, pending, reason):
    office.armed[name], office.reasons[name] = armed, reason
    office.send(name if pending else 'writer')
    facts, _ = office.collect()
    assert not facts.wake_holds and name not in facts.needs_human
    assert 'Type into' not in facts.line()


def test_rearm_delivery_and_lifted_hold_clear_the_alarm(office):
    office.reasons['desk'] = HELD
    message = office.send('desk')
    facts, kept = office.collect()
    assert facts.wake_holds == {'desk': 1}

    def refresh():
        return watch.refresh_post(kept, store=office.store, attempts=office.attempts)

    office.armed['desk'] = True
    assert 'desk' not in refresh().needs_human
    office.armed['desk'] = False
    assert refresh().wake_holds == {'desk': 1}
    office.attempts.close(office.attempts.open(message, 'desk', None, None, None), 'watch')
    cleared = refresh()
    assert not cleared.wake_holds and 'desk' not in cleared.needs_human
    office.send('desk')
    office.reasons.clear()
    cleared, _ = office.collect()
    assert cleared.unarmed == ['desk'] and 'desk' not in cleared.needs_human


@pytest.mark.parametrize('width', [160, 58, 20])
def test_all_names_and_action_precede_counts_despite_overflow(office, monkeypatch, width):
    for name in ('desk', 'writer'):
        office.reasons[name] = HELD
        office.send(name)
    office.send('writer')
    facts, _ = office.collect()
    assert facts.wake_holds == {'desk': 1, 'writer': 2}
    facts = replace(facts, disks=[('disk', 99)] * 20, queued=123, blind=456, pending=['more'] * 30)
    monkeypatch.setattr(headlines, 'WIDTH', width)
    data = dict(line=facts.line(), headline=json.loads(json.dumps(headlines.cache_document(facts))))
    fleet = dict(tended_ships={'other': dict(service='service down', alerts=['other'] * 20)})
    for line in (facts.line(), presentation.collected_line(facts, 55, fleet=fleet),
                 presentation._render(data, lead='service busy', fleet=fleet)):
        first = line.split(headlines.SEPARATOR)[0]
        assert all(word in first for word in ('desk', 'writer', 'Type into'))
        assert 'desk 1 waiting' in line and 'writer 2 waiting' in line
        assert 'unarmed' not in line and 'need human' not in line
        if width >= 58:
            assert headlines.columns(line) <= width


def test_tmux_command_reads_the_published_alert_even_when_stale(live, monkeypatch):
    ship, _, _ = live
    facts = watch.Facts('ok', 91, 1725, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 91})
    path = ship.runtime / presentation.NAME
    data = json.loads(path.read_text())
    data.update(line=facts.line(), headline=headlines.cache_document(facts))
    path.write_text(json.dumps(data))
    monkeypatch.setattr(watch, 'facts', lambda *args, **kwargs: pytest.fail('a published line should be usable'))
    command = ['--ship', str(ship.folder), 'status', '--line']
    assert presentation.command_line(command) == facts.line()
    monkeypatch.setattr(presentation.time, 'time_ns', lambda: data['written'] + 46_000_000_000)
    stale = presentation.command_line(command)
    assert stale.startswith('desk cannot hear you. Type into it · 91 waiting') and 'status stale' in stale


def test_tmux_does_not_reapply_the_normal_budget_to_a_long_instruction():
    holds = {f'office-{i}': 1 for i in range(24)}
    line = watch.Facts('ok', 24, 1, 0, wake_holds=holds).line()
    options = {}
    server = SimpleNamespace(_invoke=lambda *args: options.update({args[-2]: args[-1]}))
    Tmux.status_line(server, 'Office', 'synthetic-status')
    assert options['status-right'] == '#(synthetic-status)'
    assert 160 < headlines.columns(line) <= int(options['status-right-length'])
    assert all(name in line.split(headlines.SEPARATOR)[0] for name in holds)
