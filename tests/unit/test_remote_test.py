"""Remote control on test seats: which seats are test seats, the one approval post, its single claim, its binding and
its closure. Synthetic ships and posts only; no program, no tmux, no link."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

from quarterdeck import pool_fence, post, remote_test
from quarterdeck.ship import ShipError, load

SHIP = """\
[ship]
name = "origin"
operator = "operator"

[pools.fake]
provider = "synthetic"

[sessions.office]
title = "Office"
human = true

[sessions.crew]
title = "Crew"

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
remote_control = true

[seats.captain]
session = "crew"
role = "captain"
harness = "fake"
pool = "fake"

[seats.worker]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
remote_control = true

[seats.other]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
remote_control = true
"""


def origin_ship(tmp_path: Path):
    folder = tmp_path / 'origin'
    folder.mkdir()
    (folder / 'ship.toml').write_text(SHIP)
    ship = load(folder)
    ship.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    return ship


def throwaway(tmp_path: Path, origin, name='copy'):
    """A daily-live-shaped copy: a root this test made, marked with its creation, the ship folder beside it."""
    root = tmp_path / f'qd-daily-live-{name}'
    root.mkdir(mode=0o700)
    folder = root / origin.folder.name
    shutil.copytree(origin.folder, folder, ignore=shutil.ignore_patterns('runtime'))
    creation = pool_fence.creation('daily-live', origin.runtime)
    pool_fence.mark(root, created=creation)
    return root, load(folder), creation['token']


def approve(origin, *, sender='desk', to=post.SHIP, kind='order', body='remote-test program=fake seat=worker'):
    return post.Store(origin.runtime).new(kind, sender, to, body + '\nSynthetic agreed test.',
                                          subject='Synthetic agreed remote test').id


@pytest.fixture
def world(tmp_path):
    origin = origin_ship(tmp_path)
    root, copy, token = throwaway(tmp_path, origin)
    return origin, root, copy, token


def test_a_real_seat_is_no_test_seat_and_keeps_its_declaration(world):
    origin, *_ = world
    spec = origin.seat('worker')
    assert remote_test.test_reason(origin, spec) is None
    assert remote_test.decide(origin, spec) == (spec, None, None, True)


def test_each_kind_of_test_seat_withholds_a_declared_link(world, tmp_path):
    origin, root, copy, token = world
    temporary = replace(origin.seat('worker'), temporary=True)
    assert remote_test.test_reason(origin, temporary) == 'a temporary seat'
    assert remote_test.test_reason(copy, copy.seat('worker')) == 'a disposable ship'
    held = origin.runtime / 'qualifications' / 'witness' / 'ship'
    held.mkdir(parents=True)
    (held / 'ship.toml').write_text(SHIP)
    nested = load(held)
    assert remote_test.test_reason(nested, nested.seat('worker')) == "a ship inside another ship's runtime"
    for ship, spec in ((origin, temporary), (copy, copy.seat('worker')), (nested, nested.seat('worker'))):
        effective, withheld, granted, permitted = remote_test.decide(ship, spec)
        assert spec.remote_control and not effective.remote_control and withheld and granted is None and not permitted
        assert replace(effective, remote_control=True) == spec, 'only the link is withheld'


def test_a_copy_is_made_outside_the_origins_runtime(world):
    origin, root, copy, token = world
    assert not copy.folder.resolve().is_relative_to(origin.runtime.resolve())
    assert not copy.folder.resolve().is_relative_to(origin.folder.resolve())


@pytest.mark.parametrize('sender', ['desk', 'captain'])
def test_an_approval_from_the_desk_or_the_captain_is_claimed_once_and_binds_one_seat(world, sender):
    origin, root, copy, token = world
    approval = approve(origin, sender=sender)
    data = remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    assert data['seat'] == 'worker' and data['copy']['token'] == token and data['state'] == 'claimed'
    with pytest.raises(ShipError, match='claimed already; an agreed test is used once'):
        remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    effective, withheld, granted, permitted = remote_test.decide(copy, copy.seat('worker'))
    assert effective == copy.seat('worker') and withheld is None and granted['approval'] == approval and permitted
    other = remote_test.decide(copy, copy.seat('other'))
    assert not other[0].remote_control and other[3] is False, 'another seat never inherits it'


@pytest.mark.parametrize('case', ['short', 'report', 'to a seat', 'worker sender', 'undeclared sender', 'form',
                                  'program', 'old', 'future', 'missing'])
def test_only_a_typed_full_id_order_to_ship_from_the_desk_or_captain_within_a_day_approves(world, case, monkeypatch):
    origin, root, copy, token = world
    approval = {
        'short': lambda: post.short_of(approve(origin)),
        'report': lambda: approve(origin, kind='report'),
        'to a seat': lambda: approve(origin, to='worker'),
        'worker sender': lambda: approve(origin, sender='other'),
        'undeclared sender': lambda: approve(origin, sender='stranger'),
        'form': lambda: approve(origin, body='remote test for the worker please'),
        'program': lambda: approve(origin, body='remote-test program=claude seat=worker'),
        'old': lambda: approve(origin), 'future': lambda: approve(origin),
        'missing': lambda: approve(origin).rsplit('-', 1)[0] + '-' + 'f' * 6,  # the same shape, never posted
    }[case]()
    if case in ('old', 'future'):
        shift = timedelta(days=2) if case == 'old' else -timedelta(hours=1)
        monkeypatch.setattr(remote_test, '_now', lambda: datetime.now(timezone.utc) + shift)
    with pytest.raises(ShipError):
        remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    assert not (origin.runtime / remote_test.FOLDER / f'{approval}.json').exists()
    assert remote_test.decide(copy, copy.seat('worker'))[3] is False


def test_racing_claims_give_one_claim(world):
    origin, root, copy, token = world
    approval = approve(origin)
    start, outcomes = threading.Barrier(8), []

    def race():
        start.wait()
        try:
            remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
            outcomes.append('claimed')
        except ShipError:
            outcomes.append('refused')
    threads = [threading.Thread(target=race) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ['claimed'] + ['refused'] * 7


def test_another_invocation_a_nested_ship_or_a_stale_origin_inherits_nothing(world, tmp_path):
    origin, root, copy, token = world
    approval = approve(origin)
    remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    _, second, _ = throwaway(tmp_path, origin, name='second')
    assert remote_test.decide(second, second.seat('worker'))[3] is False, 'another invocation has another token'
    inner = copy.folder / 'runtime' / 'qualifications' / 'witness' / 'ship'
    inner.mkdir(parents=True)
    (inner / 'ship.toml').write_text(SHIP)
    nested = load(inner)
    assert remote_test.decide(nested, nested.seat('worker'))[3] is False, 'a ship nested in the copy inherits nothing'
    moved = origin.runtime.with_name('runtime-moved')
    origin.runtime.rename(moved)
    (origin.folder / 'runtime').mkdir(mode=0o700)
    assert remote_test.decide(copy, copy.seat('worker'))[3] is False, 'a runtime that is no longer the proved one'


def test_a_seat_of_another_program_never_takes_the_approval(world):
    origin, root, copy, token = world
    remote_test.claim(origin, approve(origin), 'fake', root=root, token=token, folder=copy.folder)
    other = replace(copy.seat('worker'), harness='claude')
    assert remote_test.decide(copy, other)[3] is False


def test_closure_blocks_every_later_start_and_records_the_teardown_apart(world):
    origin, root, copy, token = world
    approval = approve(origin)
    remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    _, _, granted, _ = remote_test.decide(copy, copy.seat('worker'))
    seat_folder = copy.runtime / 'seats' / 'worker'
    seat_folder.mkdir(parents=True)
    remote_test.record(copy.seat('worker'), seat_folder, None, granted)
    assert json.loads((seat_folder / remote_test.RECORD).read_text())['approval'] == approval
    remote_test.close(origin.runtime, approval, token, 'passed')
    with pytest.raises(ShipError, match='is closed; nothing was started'):
        remote_test.record(copy.seat('worker'), seat_folder, None, granted)  # read before the close, started after
    assert remote_test.decide(copy, copy.seat('worker'))[3] is False
    remote_test.torn_down(origin.runtime, approval, token, 'synthetic retention')
    saved = json.loads((origin.runtime / remote_test.FOLDER / f'{approval}.json').read_text())
    assert saved['outcome'] == 'passed' and saved['teardown'] == 'retained: synthetic retention'
    assert [launch['seat'] for launch in saved['launches']] == ['worker']
    remote_test.close(origin.runtime, approval, 'another-token', 'failed')
    assert json.loads((origin.runtime / remote_test.FOLDER / f'{approval}.json').read_text())['outcome'] == 'passed'


def test_a_real_seat_writes_no_decision_and_a_withheld_one_says_why(world, tmp_path):
    origin, root, copy, token = world
    folder = tmp_path / 'seat-folder'
    folder.mkdir()
    remote_test.record(origin.seat('worker'), folder, None, None)
    assert not (folder / remote_test.RECORD).exists()
    remote_test.record(copy.seat('worker'), folder, 'a disposable ship', None)
    assert json.loads((folder / remote_test.RECORD).read_text())['withheld'] == 'a disposable ship'


def test_the_launch_boundary_refuses_the_flag_without_permission():
    remote_test.require_off('worker', ['program', '--name', 'worker'], False)
    remote_test.require_off('worker', ['program', remote_test.FLAG, 'worker'], True)
    with pytest.raises(ShipError, match='without an agreed test; nothing was started'):
        remote_test.require_off('worker', ['bwrap', '--', 'program', remote_test.FLAG, 'worker'], False)


def test_an_unreadable_claim_grants_nothing(world):
    origin, root, copy, token = world
    approval = approve(origin)
    remote_test.claim(origin, approval, 'fake', root=root, token=token, folder=copy.folder)
    path = origin.runtime / remote_test.FOLDER / f'{approval}.json'
    path.write_text('{not json')
    assert remote_test.decide(copy, copy.seat('worker'))[3] is False
    os.unlink(path)
    os.symlink('/dev/null', path)
    assert remote_test.decide(copy, copy.seat('worker'))[3] is False


@pytest.mark.parametrize('creator', [*pool_fence.CREATORS, None])
def test_every_disposable_creator_and_a_disposable_project_is_a_test_ship(tmp_path, creator):
    origin = origin_ship(tmp_path)
    root = tmp_path / 'scratch'
    root.mkdir(mode=0o700)
    folder = root / 'ships' / 'project' if creator is None else root / 'copy'
    shutil.copytree(origin.folder, folder, ignore=shutil.ignore_patterns('runtime'))
    pool_fence.mark(root, created=None if creator is None else pool_fence.creation(creator, origin.runtime))
    copy = load(folder)
    assert remote_test.test_reason(copy, copy.seat('worker')) == 'a disposable ship'
    assert remote_test.decide(copy, copy.seat('worker'))[0].remote_control is False


def test_the_offline_rehearsal_command_never_carries_the_link(tmp_path):
    from quarterdeck.harness import rehearsal_jail
    executable = tmp_path / 'program'
    executable.write_text('#!/bin/sh\n')
    executable.chmod(0o700)
    command = rehearsal_jail.offline_command(executable, tmp_path, tmp_path / 'workspace', {'HOME': str(tmp_path)},
                                             which=lambda name: f'/usr/bin/{name}')
    assert remote_test.FLAG not in command and str(executable) in command
