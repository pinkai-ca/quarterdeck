"""The qd status table lists a recent answer file that remains; nothing else shows it. A stand-in ship only."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from quarterdeck import cli, ship as shipmod
from quarterdeck.tmux import Tmux

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
SECRET = 'synthetic private answer 91c4'


@pytest.fixture
def ship(drydock: Path, tmux: Tmux, monkeypatch) -> shipmod.Ship:
    monkeypatch.setenv("QD_TMUX_SOCKET", tmux.socket)
    monkeypatch.setenv("QD_SHIP", str(drydock))
    return shipmod.load(drydock)


def qd(capsys, *argv: str) -> str:
    assert cli.main(list(argv)) == 0
    return capsys.readouterr().out


def timed(capsys, *argv):
    started = time.perf_counter()
    out = qd(capsys, *argv)
    return out, time.perf_counter() - started


def answers(ship, count, age, prefix):
    folder = ship.runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    moment = time.time() - age
    for index in range(count):
        path = folder / f'{prefix}{index:05d}.done'
        path.write_text(SECRET + '\n')
        os.utime(path, (moment - index, moment - index))


def test_only_the_status_table_shows_recent_answers_and_its_cost_is_measured(ship, capsys):
    _, empty = timed(capsys, 'status')
    _, empty_again = timed(capsys, 'status')
    answers(ship, 6000, 2 * 3600, 'old-')
    cold_out, cold = timed(capsys, 'status')
    _, cached = timed(capsys, 'status')
    assert 'answer file' not in cold_out, 'old files alone are never mentioned'
    answers(ship, 3, 120, 'recent-')
    table, recent = timed(capsys, 'status')
    with capsys.disabled():
        print(f'\n[qd status] no answers {empty * 1000:.0f}/{empty_again * 1000:.0f} ms; 6000 old answers '
              f'{cold * 1000:.0f} ms first, {cached * 1000:.0f} ms again; with 3 recent {recent * 1000:.0f} ms')
    rows = [line for line in table.splitlines() if 'answer file' in line]
    assert rows == [f'  an answer file remains: request recent-{index:05d} · 2m old · it holds a recorded answer, not shown here'
                    for index in range(3)]
    assert SECRET not in table
    for argv in (('--json', 'status'), ('status', '--line'), ('--json', 'status', '--line'), ('watch',),
                 ('watch', 'captain')):
        out = qd(capsys, *argv)
        assert 'answer file' not in out and 'remaining_answers' not in out and SECRET not in out, argv
