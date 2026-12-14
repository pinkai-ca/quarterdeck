"""One ordinary group review round from the command to the close, and the terminal marker's journal read.

Synthetic seats only: no program, provider or delivery is invoked. The same file runs before and after a change
to the group journal's reader, so it names only the group path.
"""

import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import cli, group_post, post, service, structure_outcome, thread_context
from quarterdeck.ship import Group, Pool, SeatSpec, Session, Ship, ShipError
from tests.sender import at_terminal

REVIEWERS = tuple(f'reviewer-{n}' for n in range(1, 6))
LIMIT = 1024 * 1024


@pytest.fixture
def ship(tmp_path):
    specs = {name: SeatSpec(name, 'crew', 'reviewer' if name != 'lead' else 'lead', 'fake', ('fake',))
             for name in ('lead', *REVIEWERS)}
    return Ship(tmp_path, 'synthetic', 'operator', tmp_path, {'fake': Pool('fake', 'synthetic')},
                {'crew': Session('crew', 'Synthetic')}, specs,
                groups={'reviewers': Group('reviewers', REVIEWERS, 'lead')})


def owner(ship):
    """What Service.groups reads of its service: no seat is resolvable, so no member is proved failed."""
    def seat(name):
        raise ShipError(f'{name}: synthetic seat is not resolvable')
    logged = []
    return SimpleNamespace(ship=ship, runtime=ship.runtime, store=post.Store(ship.runtime), seat=seat,
                           structure_passes=structure_outcome.Passes(),
                           log=lambda event, **fields: logged.append((event, fields)), logged=logged)


def groups_pass(svc):
    svc.structure_passes.begin()
    service.Service.groups(svc)
    svc.structure_passes.finish()


def journal_of(ship, root):
    return ship.runtime / 'post' / 'groups' / f'{root.id}.json'


def terminal(store, notice, root):
    return thread_context._terminal_notice(store, notice, root, 'lead', {m.id: m for m in store.all()})


def test_lead_and_five_reviewers_fan_out_recover_finish_and_close(ship, monkeypatch):
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli, 'delivery_note', lambda ship, to: 'synthetic delivery pending')
    monkeypatch.delenv('QD_SEAT', raising=False)
    at_terminal(monkeypatch)  # the person's own terminal
    args = cli.build_parser().parse_args(['post', 'order', '--to', 'reviewers', 'Review a fictional bridge.'])
    assert '5 body-identical copies' in cli.cmd_post(args)

    # The filing pass saves the round's fixed identities, then stops after the root and two copies.
    store = post.Store(ship.runtime)
    original, published = group_post._publish, []

    def cut(store, message):
        if len(published) == 3:
            raise OSError('synthetic crash during fan-out')
        original(store, message)
        published.append(message.id)

    monkeypatch.setattr(group_post, '_publish', cut)
    post.file_drops(store, ship)
    monkeypatch.setattr(group_post, '_publish', original)
    path, = (ship.runtime / 'post' / 'groups').glob('*.json')
    saved = json.loads(path.read_text())
    expected = [saved['root']['id'], *(copy['id'] for copy in saved['copies'])]
    assert len(published) == 3 and published == expected[:3]
    assert [copy['to'] for copy in saved['copies']] == list(REVIEWERS)

    svc = owner(ship)
    groups_pass(svc)  # recovery publishes the remaining copies under their saved identities
    store = svc.store
    root = store.get(saved['root']['id'])
    copies = [store.get(identity) for identity in expected[1:]]
    assert sorted(m.id for m in store.all()) == sorted(expected)
    assert root.to == 'lead' and all(c.sender == 'lead' and c.re == root.id and c.body == root.body for c in copies)
    assert [m for m in store.for_seat('lead') if m.sender == post.SHIP] == []

    for copy in copies[:-1]:
        store.new('report', copy.to, 'lead', f'{copy.to}: synthetic review', re=copy.id)
    groups_pass(svc)
    assert [m for m in store.for_seat('lead') if m.sender == post.SHIP] == []  # one member is still out
    store.new('report', copies[-1].to, 'lead', 'reviewer-5: synthetic review', re=copies[-1].id)
    groups_pass(svc)
    groups_pass(svc)
    notice, = [m for m in store.for_seat('lead') if m.sender == post.SHIP]
    assert notice.kind == 'report' and notice.re == root.id and 'all filed' in notice.body
    assert all(f'- {name}: ' in notice.body for name in REVIEWERS)

    # The saved notice is the terminal marker; any other ship report on the root is history.
    assert terminal(store, notice, root) is True
    other = store.new('report', post.SHIP, 'lead', 'Synthetic continuation.', re=root.id)
    assert terminal(store, other, root) is False
    assert thread_context.select(store, 'lead').incoming == [root, notice]

    store.new('report', 'lead', root.sender, 'Combined five synthetic reviews.', re=root.id)
    assert not store.is_open(root)
    assert thread_context.select(store, 'lead').incoming == []
    assert svc.logged == []


def finished_round(ship):
    store = post.Store(ship.runtime)
    root, copies = group_post.submit(ship, store, 'reviewers', 'operator', 'Review a fictional bridge.')
    for copy in copies:
        store.new('report', copy.to, 'lead', f'{copy.to}: synthetic review', re=copy.id)
    group_post.advance(ship, store)
    notice, = [m for m in store.for_seat('lead') if m.sender == post.SHIP]
    assert terminal(store, notice, root) is True
    return store, root, notice


def missing(path, tmp_path):
    path.unlink()


def link(path, tmp_path):
    target = tmp_path / 'elsewhere.json'
    os.replace(path, target)
    path.symlink_to(target)


def second_link(path, tmp_path):
    os.link(path, tmp_path / 'second-name.json')


def folder_link(path, tmp_path):
    real = tmp_path / 'real-groups'
    os.replace(path.parent, real)
    path.parent.symlink_to(real)


def oversized(path, tmp_path):
    # Still valid and still the same journal; only its size passes the bound.
    path.write_text(path.read_text().rstrip('\n') + ' ' * LIMIT + '\n')


def half_written(path, tmp_path):
    raw = path.read_bytes()
    path.write_bytes(raw[:len(raw) // 2])


def unreadable(path, tmp_path):
    if os.geteuid() == 0:
        pytest.skip('root reads a mode-000 file')
    path.chmod(0)


def not_a_file(path, tmp_path):
    path.unlink()
    path.mkdir()


@pytest.mark.parametrize('spoil', [missing, link, second_link, folder_link, oversized, half_written,
                                   unreadable, not_a_file])
def test_journal_that_is_not_one_bounded_regular_file_grants_no_terminal_authority(ship, tmp_path, spoil):
    store, root, notice = finished_round(ship)
    path = journal_of(ship, root)
    spoil(path, tmp_path)
    try:
        before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*'))
        assert terminal(store, notice, root) is False
        assert notice not in thread_context.select(store, 'lead').incoming
        assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*')) == before  # nothing repaired
    finally:
        if path.exists() and not path.is_symlink() and path.is_file():
            path.chmod(0o600)


def test_journal_replaced_while_it_is_read_grants_no_terminal_authority(ship, tmp_path, monkeypatch):
    store, root, notice = finished_round(ship)
    path = journal_of(ship, root)
    copy = tmp_path / 'identical-copy.json'
    copy.write_bytes(path.read_bytes())
    original, swapped = os.read, []

    def read(descriptor, count):
        if not swapped:
            os.replace(copy, path)  # the same bytes under a new identity
            swapped.append(True)
        return original(descriptor, count)

    monkeypatch.setattr(os, 'read', read)
    assert terminal(store, notice, root) is False
    monkeypatch.setattr(os, 'read', original)
    assert swapped and terminal(store, notice, root) is True  # the replacement itself is a sound journal
