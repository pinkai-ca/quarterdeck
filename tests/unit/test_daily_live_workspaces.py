"""Nightly checks rewrite copied workspace declarations without starting programs."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, disposable_lease, install
from quarterdeck.ship import ShipError, load
from tests.unit.private_server_stand_in import answer

real_run = subprocess.run  # the stand-ins below take only the check's own call


@pytest.mark.parametrize('workspace_kind', ['project', 'ship', 'relative'])
def test_every_copied_seat_works_inside_the_throwaway(tmp_path, monkeypatch, workspace_kind):
    project = tmp_path / 'project'
    project.mkdir()
    origin_folder = tmp_path / 'origin'
    origin_folder.mkdir()
    workspace = {'project': str(project), 'ship': str(origin_folder), 'relative': '../project'}[workspace_kind]
    declaration = f'''[ship]
name = "synthetic"
workspace = {json.dumps(workspace)}
code = "checkout"

[pools.synthetic]
provider = "synthetic"

[sessions.synthetic]

[seats.default]
session = "synthetic"
harness = "fake"
pool = "synthetic"

[seats.project]
session = "synthetic"
harness = "fake"
pool = "synthetic"
cwd = {json.dumps(str(project))}

[seats.ship]
session = "synthetic"
harness = "fake"
pool = "synthetic"
cwd = {json.dumps(str(origin_folder))}

[seats.relative]
session = "synthetic"
harness = "fake"
pool = "synthetic"
cwd = "../project"
'''
    (origin_folder / 'ship.toml').write_text(declaration)
    origin = load(origin_folder)
    scratch = tmp_path / 'scratch'
    seen = []
    workspaces = []

    def check_copy(folder):
        copied = load(Path(folder))
        assert copied.folder != origin.folder
        assert copied.workspace.is_dir()
        assert copied.workspace.is_relative_to(copied.folder.parent)
        assert copied.workspace == copied.folder.parent / 'workspace'
        assert not copied.workspace.is_relative_to(copied.folder)
        assert copied.workspace != copied.folder
        assert set(copied.seats) == set(origin.seats)
        for seat in copied.seats.values():
            cwd = copied.cwd_of(seat)
            assert cwd.is_dir() and cwd.is_relative_to(copied.folder.parent)
            assert not cwd.is_relative_to(copied.folder)
            assert cwd not in (project, origin.folder)
            assert seat.cwd == copied.workspace
        assert copied.workspace not in (project, origin.folder)
        assert copied.seat('default').harness == 'fake'
        seen.append(copied.folder)
        workspaces.append(copied.workspace)

    def private(parent, environment=None):
        # Workspace preparation precedes even opening the private server.
        check_copy(parent / origin.folder.name)
        return SimpleNamespace(socket='/synthetic/private/socket', close=lambda: True,
                               new_session=lambda name: 'bootstrap', kill_session_id=lambda identity: None,
                               run=answer(environment))

    def run(argv, **kwargs):
        if argv[:1] == ['git']:
            return real_run(argv, **kwargs)  # the copy's runtime is fenced before the check, as any ship's is
        assert argv[-3:] == ['check', 'fake', '--minimal']
        check_copy(argv[argv.index('--ship') + 1])
        assert kwargs['env']['QD_SHIP'] == str(seen[-1])
        return SimpleNamespace(returncode=0, stdout='synthetic check', stderr='')

    monkeypatch.setattr(daily_live, 'open_private', private)
    monkeypatch.setattr(daily_live.subprocess, 'run', run)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda ship, server: None)  # a stand-in server has no pid
    result = daily_live.invoke(origin, 'fake', scratch, '/synthetic/qd')
    assert result.exit_code == 0 and result.retained is None
    assert len(seen) == 2 and seen[0] == seen[1]
    assert not seen[0].exists() and not Path(result.place).exists()
    assert not any(workspace.exists() for workspace in workspaces)
    assert origin.file.read_text() == declaration
    assert sorted(origin.folder.iterdir()) == [origin.file]
    assert list(project.iterdir()) == []


def test_default_disk_root_is_external_and_explicit_scratch_is_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_live, 'memory_root', lambda: None)
    monkeypatch.setattr(daily_live, 'SYSTEM_TMP', tmp_path / 'system-tmp')
    explicit = tmp_path / 'explicit'
    assert daily_live.ship_root(None) == daily_live.SYSTEM_TMP
    assert daily_live.ship_root(explicit) == explicit


def test_install_preparation_failure_removes_the_partial_throwaway(tmp_path, monkeypatch):
    folder = tmp_path / 'origin'
    folder.mkdir()
    (folder / 'ship.toml').write_text('[ship]\nname = "origin"\n\n[pools.synthetic]\nprovider = "synthetic"\n')
    origin = load(folder)

    def fail(original, copied):
        assert original is origin
        staging = copied.runtime / 'venv'
        staging.mkdir(parents=True)
        (staging / 'partial').touch()
        raise ShipError('synthetic copy proof failure')

    monkeypatch.setattr(install, 'stage_disposable_copy', fail)
    monkeypatch.setattr(daily_live, 'open_private', lambda *_: pytest.fail('started before copy was proved'))
    result = daily_live.invoke(origin, 'fake', tmp_path / 'scratch', '/unused/checkout-qd')

    assert result.exit_code is None
    assert result.output == 'check did not finish: synthetic copy proof failure'
    assert result.retained is None and result.socket is None
    assert not Path(result.place).exists()
    assert not origin.runtime.exists()


def test_the_daily_copy_stages_its_pools_and_binds_its_server_before_the_check(tmp_path, monkeypatch):
    from quarterdeck import pool_fence

    sign_in = tmp_path / 'sign-in'
    sign_in.mkdir()
    origin_folder = tmp_path / 'origin'
    origin_folder.mkdir()
    (origin_folder / 'ship.toml').write_text(f'''[ship]
name = "synthetic"
code = "checkout"

[pools.claude]
provider = "anthropic"
config_dir = {json.dumps(str(sign_in))}

[pools.synthetic]
provider = "synthetic"
''')
    origin = load(origin_folder)
    checked = []

    def run(argv, **kwargs):
        if argv[:1] == ['git']:
            return real_run(argv, **kwargs)  # the copy's runtime is fenced before the check, as any ship's is
        copied = load(Path(argv[argv.index('--ship') + 1]))
        assert (copied.runtime / '.git').is_dir(), 'its runtime fenced before the check'
        parent = copied.folder.parent
        assert copied.pools['claude'].config_dir == (
            parent / pool_fence.SCRATCH / pool_fence.POOLS / 'origin' / 'claude'), 'named by its folder in the scratch'
        assert pool_fence.refusals(copied) == []
        record = json.loads((parent / pool_fence.SCRATCH / pool_fence.RECORD).read_text())
        assert record['ships']['origin']['socket'] == '/synthetic/private/socket'
        assert record['lease']['deadline'] == record['lease']['armed_at'] + 30 * 60, 'its life began before its server'
        assert disposable_lease.timer_held(parent), 'its lifetime timer runs before the check does'
        assert pinned == [(copied.folder, '/synthetic/private/socket')], 'its server pinned before the check'
        checked.append(copied.folder)
        return SimpleNamespace(returncode=0, stdout='synthetic check', stderr='')

    monkeypatch.setattr(daily_live, 'open_private', lambda parent, environment=None: SimpleNamespace(
        socket='/synthetic/private/socket', close=lambda: True, new_session=lambda name: 'bootstrap',
        kill_session_id=lambda identity: None, run=answer(environment)))
    monkeypatch.setattr(daily_live.subprocess, 'run', run)
    pinned = []
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda ship, server: pinned.append((ship.folder, server.socket)))
    result = daily_live.invoke(origin, 'fake', tmp_path / 'scratch', '/synthetic/qd')
    assert result.exit_code == 0 and result.retained is None and len(checked) == 1
    assert not Path(result.place).exists(), 'the scratch and its staged pools leave with the throwaway'
    assert sorted(p.name for p in sign_in.iterdir()) == [] and load(origin_folder).pools['claude'].config_dir == sign_in


def _synthetic_origin(tmp_path):
    folder = tmp_path / 'origin'
    folder.mkdir()
    (folder / 'ship.toml').write_text('[ship]\nname = "synthetic"\ncode = "checkout"\n\n'
                                      '[pools.synthetic]\nprovider = "synthetic"\n')
    return load(folder)


def test_a_chosen_life_is_the_lease_the_throwaway_runs_under(tmp_path, monkeypatch):
    from quarterdeck import pool_fence

    origin = _synthetic_origin(tmp_path)
    leases = []

    def run(argv, **kwargs):
        if argv[:1] == ['git']:
            return real_run(argv, **kwargs)
        parent = Path(argv[argv.index('--ship') + 1]).parent
        leases.append(json.loads((parent / pool_fence.SCRATCH / pool_fence.RECORD).read_text())['lease'])
        return SimpleNamespace(returncode=0, stdout='synthetic check', stderr='')

    monkeypatch.setattr(daily_live, 'open_private', lambda parent, environment=None: SimpleNamespace(
        socket='/synthetic/private/socket', close=lambda: True, new_session=lambda name: 'bootstrap',
        kill_session_id=lambda identity: None, run=answer(environment)))
    monkeypatch.setattr(daily_live.subprocess, 'run', run)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda ship, server: None)
    result = daily_live.invoke(origin, 'fake', tmp_path / 'scratch', '/synthetic/qd', life=90 * 60)
    assert result.exit_code == 0 and result.retained is None
    [lease] = leases
    assert lease['life'] == 90 * 60, 'the life given, not the default'
    assert lease['deadline'] == lease['armed_at'] + 90 * 60, 'armed with that life before the check ran'
    assert not Path(result.place).exists()


@pytest.mark.parametrize('life', [30, disposable_lease.MAX_LIFE + 1, True, '5400'])
def test_a_life_outside_the_lease_bounds_is_refused_before_anything_is_made(tmp_path, monkeypatch, life):
    origin = _synthetic_origin(tmp_path)
    scratch = tmp_path / 'scratch'
    monkeypatch.setattr(daily_live, 'open_private', lambda *_: pytest.fail('started with a refused life'))
    with pytest.raises(ShipError, match="a throwaway's life"):
        daily_live.invoke(origin, 'fake', scratch, '/synthetic/qd', life=life)
    assert not scratch.exists(), 'no throwaway root was made'
    assert not origin.runtime.exists()
