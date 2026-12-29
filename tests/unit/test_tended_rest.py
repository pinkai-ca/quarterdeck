"""A declared expectation changes reporting only for a proved, stopped peer."""

from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, doctor, fleet, headlines, presentation, servicectl, ship, tended_sync, watch


@pytest.fixture
def harbor(tmp_path, monkeypatch):
    def declare(name, fields=''):
        folder = tmp_path / 'ships' / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'ship.toml').write_text('[ship]\n' + fields)
        return ship.load(folder)

    tender = declare('harbor')
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: False)
    monkeypatch.setattr(servicectl, 'service_identity', lambda runtime: None)
    return tender, declare


@pytest.mark.parametrize('fields', ['at_rest = true', 'tended_by = "harbor"\nat_rest = "true"',
                                    'tended_by = "harbor"\nat_rest = 1'])
def test_only_a_boolean_and_a_named_tender_can_declare_rest(harbor, fields):
    _, declare = harbor
    with pytest.raises(ship.ShipError, match='ship.at_rest'):
        declare('skiff', fields)


@pytest.mark.parametrize('setting,expected', [('', 'down'), ('at_rest = false', 'down'), ('at_rest = true', 'at rest')])
def test_service_state_stays_raw_while_table_line_and_fleet_agree(harbor, setting, expected):
    tender, declare = harbor
    peer = declare('skiff', 'tended_by = "harbor"\ncode = "checkout"\n' + setting)
    peer.runtime.mkdir()
    assert watch.service_state(peer.runtime) == 'down'
    assert watch.reported_service(peer) == expected
    lead = 'SERVICE DOWN' if expected == 'down' else 'service at rest'
    assert presentation.service_lead(peer.runtime) == lead
    assert watch.Facts(expected, 0, 0, 0).line().startswith(lead)
    assert headlines._short_lead(lead) == lead

    reading = presentation.fleet_reading(tender)
    assert reading['tended_ships']['skiff'] == dict(service='service ' + expected, alerts=[])
    rows = watch.render_table(dict(service='ok', seats=[], open_orders=[], usage=[], **reading))
    assert '  skiff: service ' + expected in rows
    line = presentation.collected_line('service ok', None, fleet=reading)
    if expected == 'at rest':
        assert 'skiff' not in line
    else:
        assert 'skiff: service down' in line


def test_rest_before_first_start_and_declaration_change(harbor):
    tender, declare = harbor
    peer = declare('skiff', 'tended_by = "harbor"\nat_rest = true')
    reading = presentation.fleet_reading(tender)
    assert reading['tended_ships']['skiff']['service'] == 'service at rest'
    assert not presentation.fleet_groups(reading)
    assert not peer.runtime.exists()
    peer.runtime.mkdir()
    peer = declare('skiff', 'tended_by = "harbor"')
    assert watch.reported_service(peer) == 'down'
    assert presentation.fleet_reading(tender)['tended_ships']['skiff']['service'] == 'service down'


def test_an_unproved_relation_cannot_mask_a_stopped_service(harbor):
    tender, declare = harbor
    peer = declare('skiff', 'tended_by = "harbor"\nat_rest = true')
    tender.file.unlink()
    assert not fleet.declared_rest(peer)
    assert watch.reported_service(peer) == 'down'
    assert presentation.service_lead(peer.runtime) == 'SERVICE DOWN'


def test_rest_does_not_hide_a_running_service_with_a_missing_heartbeat(harbor, monkeypatch):
    tender, declare = harbor
    peer = declare('skiff', 'tended_by = "harbor"\nat_rest = true')
    peer.runtime.mkdir()
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: None)
    assert watch.reported_service(peer) == 'busy (heartbeat unknown)'
    reading = presentation.fleet_reading(tender)
    assert reading['tended_ships']['skiff']['service'] == 'service busy (heartbeat unknown)'
    assert any('skiff: service busy' in group.summary for group in presentation.fleet_groups(reading))


@pytest.mark.parametrize('rest', [False, True])
def test_installed_doctor_and_tended_sync_agree_on_a_stopped_service(harbor, monkeypatch, rest):
    _, declare = harbor
    peer = declare('skiff', 'tended_by = "harbor"\nat_rest = ' + str(rest).lower())
    (peer.runtime / '.git').mkdir(parents=True)
    selected = copy_state.Selection(qd=peer.runtime / 'bin' / 'qd',
                                    fact=dict(commit='a' * 40, at='2031-01-01T00:00:00Z'))
    monkeypatch.setattr(copy_state, 'select', lambda *a, **kw: selected)
    monkeypatch.setattr(doctor, 'shell_check', lambda: None)
    monkeypatch.setattr(doctor, 'program_version', lambda *a: 'synthetic')
    monkeypatch.setattr(doctor.install.route_cutover, 'doctor', lambda *a: None)
    monkeypatch.setattr(doctor.install.journal_generation, 'doctor', lambda *a: None)
    monkeypatch.setattr(doctor.shutdown, 'startup_diagnosis', lambda runtime: None)
    monkeypatch.setattr(watch, 'disks', lambda paths: [])
    rows = {row.name: row for row in doctor.checks(peer)}
    assert rows['service'].passed is rest
    assert rows['service'].detail == ('at rest' if rest else 'down; qd up starts it')
    state = 'at rest' if rest else 'down'
    assert f'service {state}; no running commit observed' in rows['framework'].detail

    def read_doctor(args, **kwargs):
        assert args == [str(selected.qd), '--ship', str(peer.folder), '--json', 'doctor']
        return SimpleNamespace(stdout=json.dumps(dict(checks=[asdict(c) for c in rows.values()])))

    monkeypatch.setattr(tended_sync.subprocess, 'run', read_doctor)
    result = tended_sync.doctor(peer)
    assert result['failed'] == ([] if rest else ['service'])
    synced = dict(disposition='current', pins=[], restarts=[], doctor=result)
    assert tended_sync.outstanding(synced) == ([] if rest else ['doctor'])
    rows['disk'] = doctor.Check('disk', False, 'synthetic disk fault')
    assert 'disk' in tended_sync.doctor(peer)['failed']
