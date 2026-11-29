"""A design forum takes its commissioner's order across the fleet and returns one combined report to that seat.

Two synthetic ships under one project: a tender whose seat orrery commissions, and a forum declared from the
design-forum template with that orrery as its commissioner. The order travels by the fleet post, the lead's
forward makes the group's copies, each reviewer files on its own copy, and the lead's one report reaches the
commissioner on the original order and closes it there. No program is launched.
"""
from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from quarterdeck import cli, fleet_post as fleet, post, ship as shipmod

ROOT = Path(__file__).resolve().parents[2]
BODY = 'Review the synthetic packet at packets/sample, commit 0123456789abcdef0123456789abcdef01234567.'
COMBINED = 'reviewer-claude and reviewer-grok said the phone still needs one column; reviewer-codex differed.'


@pytest.fixture
def fleet_pair(tmp_path, monkeypatch):
    forum_folder = tmp_path / 'ships' / 'quillmere'
    forum_folder.mkdir(parents=True)
    text = (ROOT / 'ships/design-forum/ship.toml').read_text()
    text = shipmod.edit(text, 'ship', 'name', 'quillmere')
    text = shipmod.edit(text, 'ship', 'commissioner', 'orrery@lanternfold')
    (forum_folder / 'ship.toml').write_text(text)
    tender_folder = tmp_path / 'ships' / 'lanternfold'
    tender_folder.mkdir(parents=True)
    (tender_folder / 'ship.toml').write_text('''[ship]
name = "lanternfold"
operator = "person"
[pools.fake]
provider = "fake"
[sessions.office]
title = "Synthetic office"
human = true
[seats.bellwether]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
[seats.orrery]
session = "office"
role = "curator"
harness = "fake"
pool = "fake"
''')
    tender, forum = shipmod.load(tender_folder), shipmod.load(forum_folder)
    monkeypatch.setattr(cli, 'delivery_note', lambda ship, to: 'synthetic delivery pending')
    return tender, forum, post.Store(tender.runtime), post.Store(forum.runtime)


def qd(ship, monkeypatch, seat, *argv):
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setenv('QD_SEAT', seat)
    return cli.cmd_post(cli.build_parser().parse_args(['post', *argv]))


def test_the_commissioners_order_is_reviewed_and_its_one_report_returns_to_that_seat(fleet_pair, monkeypatch):
    tender, forum, tender_store, forum_store = fleet_pair
    qd(tender, monkeypatch, 'orrery', 'order', '--to', 'lead@quillmere', '--subject', 'Review a page design', BODY)
    post.file_drops(tender_store, tender)
    original, = [m for m in tender_store.all() if m.kind == 'order']
    fleet.run(tender, tender_store)
    fleet.run(forum, forum_store)
    root, = forum_store.open_for('lead')
    declared = tomllib.loads((forum.folder / 'ship.toml').read_text())['ship']['commissioner']
    assert root.sender == declared == 'orrery@lanternfold', 'the lead card compares the sender with the declaration'
    assert root.body == BODY

    qd(forum, monkeypatch, 'lead', 'order', '--to', 'reviewers', '--re', root.id, root.body)
    post.file_drops(forum_store, forum)
    copies = sorted((m for m in forum_store.all() if m.kind == 'order' and m.re == root.id), key=lambda m: m.to)
    assert [m.to for m in copies] == ['reviewer-claude', 'reviewer-codex', 'reviewer-grok']
    assert all(m.body == BODY and m.sender == 'lead' for m in copies)
    for copy in copies:
        qd(forum, monkeypatch, copy.to, 'report', '--re', copy.id, f'{copy.to}: stills/phone/home.png is crowded.\n')
    post.file_drops(forum_store, forum)
    assert not any(forum_store.is_open(m) for m in copies)
    assert forum_store.is_open(forum_store.get(root.id)), 'reviewer reports close only their copies'

    qd(forum, monkeypatch, 'lead', 'report', '--re', root.id, '--to', declared, COMBINED)
    post.file_drops(forum_store, forum)
    assert not forum_store.is_open(forum_store.get(root.id))
    fleet.run(forum, forum_store)
    fleet.run(tender, tender_store)
    post.file_drops(tender_store, tender)
    reports = [m for m in tender_store.all() if m.kind == 'report']
    assert len(reports) == 1
    report, = reports
    assert report.body == COMBINED and report.sender == 'lead@quillmere' and report.to == 'orrery'
    assert report.re == original.id
    assert not tender_store.is_open(tender_store.get(original.id)), "the commissioner's order is closed by the report"
