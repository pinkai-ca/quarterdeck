"""Synthetic local media gates, read only while presenting a text status line."""

import json
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_health, cli, headlines, presentation, servicectl, ship as shipmod
from quarterdeck import status_snapshot, watch


def declare(folder, *pools):
    folder.mkdir(exist_ok=True)
    text = '[ship]\nname="synthetic"\ncode="checkout"\n'
    for name, file, card in pools:
        text += f'[pools.{name}]\nprovider="local"\nendpoint="http://localhost:8123/v1"\n'
        if file is not None:
            text += f'start_gate={json.dumps(str(file))}\nstart_gate_card={card}\n'
    (folder / 'ship.toml').write_text(text)
    return shipmod.load(folder)


@pytest.fixture
def gates(tmp_path):
    ship = declare(tmp_path / 'synthetic', ('orchard', tmp_path / 'outside file', 0), ('violet', 'state.txt', 1))
    first, second = ship.pool('orchard').start_gate, ship.pool('violet').start_gate
    assert first == tmp_path / 'outside file' and second == ship.folder / 'state.txt'
    assert not first.exists() and not second.exists()
    return ship, first, second


def gate(path, state='holding', why='playing', since='2030-01-02T09:15:03-07:00'):
    path.write_text(json.dumps(dict(state=state, why=why + ': private detail', since=since,
                                    unit='private name', card=888, other='private field')))


def test_cached_line_changes_without_republication(gates, monkeypatch):  # law: nothing-waits-silently
    ship, first, second = gates
    runtime = ship.runtime
    runtime.mkdir(parents=True)
    declaration = ship.file
    facts = watch.Facts('ok', 0, 0, 0)
    original = facts.line()
    path = runtime / presentation.NAME
    path.write_text(json.dumps(dict(format=1, pid=123, process_start='42', wall=100, monotonic=200,
                                    ship=presentation.fingerprint(declaration), framework=['synthetic'],
                                    accounting=None, ledger_recovery=[], retirement=None,
                                    line=original, headline=headlines.cache_document(facts))))
    kept = path.read_bytes()
    monkeypatch.setattr(presentation, 'time', SimpleNamespace(time_ns=lambda: 100, monotonic_ns=lambda: 200))
    monkeypatch.setattr(presentation, 'framework_stamp', lambda: ['synthetic'])
    monkeypatch.setattr(presentation, 'process_start', lambda pid: '42')
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (123, 0))
    monkeypatch.setattr(accounting_health, 'reading', lambda runtime: None)

    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(watch, 'facts', lambda *a, **kw: facts)

    def line():
        cached = presentation.cached_line(ship.folder)
        assert cached == presentation.command_line(['--ship', str(ship.folder), 'status', '--line'])
        reading = cli.cmd_status(SimpleNamespace(line=True, json=False))
        assert cached == reading.render(reading.data) == watch.line(ship, None)
        assert cached.startswith('service ok · ') and cached.endswith(' · qd status')
        assert headlines.columns(cached) <= headlines.WIDTH and 'private' not in cached and '888' not in cached
        assert path.read_bytes() == kept
        return cached

    assert line() == original
    gate(first)
    assert 'orchard holding since 09:15, card 0 media playing' in line()
    gate(second, 'held-bound', 'unknown', '2030-01-02T11:02:00.125000+02:00')
    both = line()
    assert 'card 0 media playing' in both and 'card 1 media unknown' in both
    gate(first, 'free')
    assert 'card 0' not in line() and 'violet held-bound since 11:02, card 1 media unknown' in line()
    gate(second, 'holding', 'playing')
    assert 'violet holding since 09:15, card 1 media playing' in line()
    second.write_text('{"state":"free"}')
    assert line() == original


@pytest.mark.parametrize('bad', [
    b'{', b'[]', b'null', b'\xff', b'{}', b'{"state":"holding","why":1}',
    b'{"state":"holding","since":"2030-03-04T09:15:00","why":"playing: private"}',
    b'{"state":"holding","since":"private","why":"unknown: private"}',
    b'{"state":"holding","since":"2030-03-04T09:15:00+00:00","why":"playing private"}',
    b'{"state":"private","since":"2030-03-04T09:15:00+00:00","why":"playing: private"}',
    b'{"state":"holding","since":"2030-03-04T09:15:00+00:00","why":"other: private"}',
    b'{"state":"holding","state":"free","since":"2030-03-04T09:15:00+00:00","why":"playing: private"}',
], ids=range(12))
def test_malformed_gate_cannot_hide_the_other_hold_or_the_service_lead(gates, bad):
    ship, first, second = gates
    first.write_bytes(bad)
    gate(second, 'holding', 'unknown')
    gate(second.parent / 'unrelated.json')
    facts = watch.Facts('down', 0, 0, 0, needs_human=['worker'])
    line = presentation.collected_line(facts, None, gates=presentation.media_gates(ship))
    assert line.startswith('SERVICE DOWN · worker needs a human')
    assert 'violet holding since 09:15, card 1 media unknown' in line
    assert 'private' not in line and 'card 0' not in line


def test_gate_read_is_bounded_and_does_not_store_private_detail(gates):
    ship, first, _ = gates
    gate(first, 'held-bound')
    first.write_bytes(first.read_bytes().ljust(presentation.MEDIA_GATE_BYTES))
    facts = watch.Facts('ok', 0, 0, 0)
    original = facts.line()
    line = presentation.collected_line(facts, None, gates=presentation.media_gates(ship))
    assert 'orchard held-bound since 09:15, card 0 media playing' in line
    assert facts.line() == original and 'holding' not in original and 'held-bound' not in original
    first.write_bytes(first.read_bytes() + b' ')
    assert presentation.collected_line(facts, None, gates=presentation.media_gates(ship)) == original


def test_gate_alerts_share_the_existing_width_and_priorities(gates):
    ship, first, second = gates
    gate(first)
    gate(second, 'held-bound', 'unknown')
    facts = watch.Facts('ok', 1, 3, 0, needs_human=['worker'], disks=[('/', 97)])
    fleet = dict(tended_ships={'peer': dict(service='service down', alerts=[])})
    document = dict(line=facts.line(), headline=json.loads(json.dumps(headlines.cache_document(facts))))
    alerts = presentation.media_gates(ship)
    lines = [presentation.collected_line(facts, 123, fleet=fleet, gates=alerts),
             presentation._render(document, lead='service busy 20s', fleet=fleet, gates=alerts,
                                  notes=(headlines.note('status stale: published 15s ago', 'status stale'),))]
    for line in lines:
        assert 'needs a human' in line and 'disk: / 97%' in line and '1 waiting' in line
        assert 'peer: service down' in line
        assert 'GPU0 waits (playing)' in line and 'GPU1 limit (unknown)' in line
        assert 'private' not in line and headlines.columns(line) <= headlines.WIDTH
        assert line.endswith(' · qd status')
    assert 'collected here' in lines[0] and lines[1].startswith('service busy 20s · status stale')


@pytest.mark.parametrize('settings', [
    'start_gate="next"', 'start_gate_card=0', 'start_gate=""\nstart_gate_card=2',
    'start_gate="   "\nstart_gate_card=2', 'start_gate=7\nstart_gate_card=2',
    'start_gate=false\nstart_gate_card=2', 'start_gate="file"\nstart_gate_card=-1',
    'start_gate="file"\nstart_gate_card=true', 'start_gate="file"\nstart_gate_card=false',
    'start_gate="file"\nstart_gate_card="0"', 'start_gate="file"\nstart_gate_card=1.5',
])
def test_gate_pair_must_be_complete_and_typed(tmp_path, settings):
    (tmp_path / 'ship.toml').write_text('[pools.orchard]\nprovider="local"\nendpoint="http://[::1]:9000"\n'
                                       + settings)
    with pytest.raises(shipmod.ShipError, match='orchard: start_gate'):
        shipmod.load(tmp_path)


@pytest.mark.parametrize('settings', ['', 'endpoint="https://example.invalid/v1"', 'api_key="keys:synthetic"'])
def test_gate_requires_local_endpoint(tmp_path, settings):
    (tmp_path / 'ship.toml').write_text('[pools.orchard]\nprovider="openai"\nstart_gate="missing"\n'
                                       'start_gate_card=7\n' + settings)
    with pytest.raises(shipmod.ShipError, match='loopback endpoint'):
        shipmod.load(tmp_path)


def test_undeclared_ship_never_reads_a_gate(tmp_path, monkeypatch):
    ship = declare(tmp_path, ('empty', None, None))
    assert ship.pool('empty').start_gate is ship.pool('empty').start_gate_card is None
    monkeypatch.setattr(status_snapshot, '_bounded_bytes', lambda *a, **kw: pytest.fail('unexpected read'))
    assert presentation.media_gates(ship) == ()


def test_gate_is_a_text_annotation_only(gates, monkeypatch):
    ship, first, _ = gates
    gate(first)
    facts = watch.Facts('ok', 0, 0, 0)
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: None)
    monkeypatch.setattr(watch, 'facts', lambda *a, **kw: facts)
    monkeypatch.setattr(presentation, 'media_gates', lambda ship: pytest.fail('unexpected gate read for JSON'))
    assert cli.cmd_status(SimpleNamespace(line=True, json=True)).data == facts


def test_independent_lines_use_only_the_selected_ship(tmp_path, monkeypatch):
    first = declare(tmp_path / 'one', ('maple', 'start.json', 7))
    second = declare(tmp_path / 'two', ('cedar', 'start.json', 3))
    gate(first.pool('maple').start_gate)
    gate(second.pool('cedar').start_gate, 'held-bound', 'unknown')
    monkeypatch.setattr(watch, 'facts', lambda *a, **kw: watch.Facts('down', 0, 0, 0))
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: False)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: None)
    for ship, expected, absent in ((first, 'maple holding since 09:15, card 7 media playing', 'cedar'),
                                   (second, 'cedar held-bound since 09:15, card 3 media unknown', 'maple')):
        monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
        line = presentation.command_line(['--ship', str(ship.folder), 'status', '--line'])
        reading = cli.cmd_status(SimpleNamespace(line=True, json=False))
        assert line == reading.render(reading.data) == watch.line(ship, None)
        assert expected in line and absent not in line and 'private' not in line
        assert str(tmp_path) not in line and line.startswith('SERVICE DOWN')
