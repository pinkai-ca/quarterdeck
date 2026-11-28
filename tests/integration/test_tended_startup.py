"""A tended ship loads, reports and starts without opening its tender's declaration."""

import json
import os
import shutil
import sys

import pytest

from quarterdeck import disposable_lease, fleet, pool_fence, scratch_teardown, servicectl, ship, standing

from .test_list_sessions import owned_inventory_processes, read, unseated  # noqa: F401
from .waiting import wait_for

WATCHED = {'path': None, 'opened': []}


def _audit(event, args):
    target = WATCHED['path']
    if target is None or event != 'open' or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    if os.path.realpath(os.fsdecode(args[0])) == target:
        WATCHED['opened'].append(args[0])


sys.addaudithook(_audit)  # inert unless a test names a path; audit hooks cannot be removed

MALFORMED = '[ship'
FUTURE = '[ship]\nname = "tender"\nkey_from_a_newer_release = "x"\n[table_from_a_newer_release]\nkey = 1\n'


@pytest.mark.parametrize('tender_text', [MALFORMED, FUTURE], ids=['malformed', 'future-key'])
def test_a_tended_ship_runs_without_opening_its_tenders_declaration(drydock, tmp_path, tmux, monkeypatch, capsys,
                                                                    tender_text):
    project = tmp_path / 'p'
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    mission, tender = project / 'ships' / 'mission', project / 'ships' / 'tender'
    shutil.copytree(drydock, mission)
    path = mission / 'ship.toml'
    path.write_text(ship.edit(ship.edit(path.read_text(), 'ship', 'name', 'mission'), 'ship', 'tended_by', 'tender'))
    tender.mkdir()
    peer = tender / 'ship.toml'
    peer.write_text(tender_text)
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pids = owned_inventory_processes(monkeypatch)
    marker = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
    try:
        pool_fence.stage_copy(project, mission, mission, socket=tmux.socket)
        with pytest.raises(ship.ShipError, match='tended_by'):
            fleet.tender_for(mission, 'tender')  # the relation itself is unproved
        WATCHED['opened'].clear()
        WATCHED['path'] = os.path.realpath(peer)
        assert ship.load(mission).tended_by == 'tender'
        tmux.new_session('Synthetic bootstrap')
        tmux.kill_session('Synthetic bootstrap')
        monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
        read(capsys, '--ship', str(mission), 'status')
        read(capsys, '--ship', str(mission), 'up')
        service = servicectl.holder(mission / 'runtime')
        assert service is not None
        pids.update({service, tmux.server_pid(), *(pane.pid for pane in tmux.panes() if not pane.dead)})
        read(capsys, '--ship', str(mission), 'status')
        assert WATCHED['opened'] == [], 'ordinary load, status or launch opened the tender declaration'
        WATCHED['path'] = None
        assert wait_for(marker.is_file)
        pids.add(json.loads(marker.read_text())['pid'])
        rows = {row['name']: row for row in json.loads(read(capsys, 'ls', '--json'))['ships']}
        assert rows['mission']['state'] == 'running' and rows['mission']['tended_by'] == 'tender'
        assert 'tended by tender' in read(capsys, 'ls')
        read(capsys, '--ship', str(mission), 'down')
        assert tmux.close()
    finally:
        WATCHED['path'] = None
        if servicectl.holder(mission / 'runtime') is not None:
            monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
            read(capsys, '--ship', str(mission), 'down')
        assert tmux.close()
        timer = json.loads(marker.read_text()) if marker.is_file() else None
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            assert wait_for(lambda: servicectl.process_start(timer['pid']) != timer['start'])
