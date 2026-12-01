"""The status line names a nearly full disk from the reading it is given, never from the machine's own disk."""

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import watch
from .test_cross_program_failover import running  # noqa: F401


TOTAL = 1000


@pytest.mark.parametrize('percent, warned', [(89, False), (90, True), (97, True)])
def test_a_synthetic_full_disk_reading_shows_on_the_status_line(running, monkeypatch, percent, warned):  # law: nothing-waits-silently
    ship = running.seat.ship
    monkeypatch.setattr(watch, 'service_state', lambda _: 'ok')
    monkeypatch.setattr(watch.credential, 'login_needed', lambda _: [])
    asked = []

    def synthetic_reading(path):
        asked.append(Path(path))
        return SimpleNamespace(total=TOTAL, used=TOTAL * percent // 100, free=TOTAL - TOTAL * percent // 100)

    monkeypatch.setattr(watch.shutil, 'disk_usage', synthetic_reading)
    facts = watch.facts(ship, running.seat.tmux)
    paths = [ship.runtime, ship.workspace, Path(tempfile.gettempdir())]
    assert asked == paths, 'the warning reads what the ship writes to: its runtime, its workspace and the temporary folder'
    mounts = list(dict.fromkeys(watch._mount(path) for path in paths))
    assert facts.disks == ([(mount, percent) for mount in mounts] if warned else [])
    line = facts.line()
    if warned:
        assert any(f'disk: {mount} {percent}%' in line for mount in mounts) or f'{len(mounts)} disk alerts' in line
    else:
        assert 'disk' not in line
