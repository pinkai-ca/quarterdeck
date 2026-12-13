"""The status line names a nearly full disk from the reading it is given, never from the machine's own disk."""

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import watch
from .test_cross_program_failover import running  # noqa: F401

pytestmark = pytest.mark.real_disks  # the status line reads the real watch.disks over a synthetic statvfs


TOTAL = 1000


@pytest.mark.parametrize('percent, warned', [(89, False), (90, True), (97, True)])
def test_a_synthetic_full_disk_reading_shows_on_the_status_line(running, monkeypatch, percent, warned):  # law: nothing-waits-silently
    ship = running.seat.ship
    monkeypatch.setattr(watch, 'service_state', lambda _: 'ok')
    monkeypatch.setattr(watch.credential, 'login_needed', lambda _: [])
    asked = []

    def synthetic_reading(path):
        asked.append(Path(path))
        free = TOTAL - TOTAL * percent // 100  # no reserve: writable free is the whole remainder
        return SimpleNamespace(f_blocks=TOTAL, f_bfree=free, f_bavail=free, f_frsize=1)

    monkeypatch.setattr(watch.os, 'statvfs', synthetic_reading)
    facts = watch.facts(ship, running.seat.tmux)
    paths = [ship.runtime, ship.workspace, Path(tempfile.gettempdir())]
    assert asked == paths, 'the warning reads what the ship writes to: its runtime, its workspace and the temporary folder'
    mounts = list(dict.fromkeys(watch._mount(path) for path in paths))
    free = TOTAL - TOTAL * percent // 100
    assert facts.disks == ([(mount, percent, free) for mount in mounts] if warned else [])
    line = facts.line()
    if warned:
        detailed = any(f'disk: {mount} {percent}%' in line for mount in mounts)
        assert detailed or f'{len(mounts)} disk alerts' in line
        if detailed:
            assert f'{free} bytes free to write' in line
    else:
        assert 'disk' not in line
