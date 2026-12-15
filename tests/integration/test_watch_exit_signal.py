"""Generated, on the test's own private tmux server: a throwaway child that ends itself by SIGTERM leaves its pane dead
with tmux's signal and no exit status, and the Watch reads 'off, killed by signal 15'. Nothing else is signalled."""
from __future__ import annotations

import signal

import pytest

from quarterdeck import seat as seatmod, watch

from .test_watch import ship  # noqa: F401  (the same drydock fixture)
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

# The child waits for 'start' (its window's remain-on-exit is set by then), then signals itself alone ($$). The wait
# gives up after 60 s, and then the child still ends itself, so nothing outlives the test.
CHILD = 'n=0; while [ ! -e "$1" ] && [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done; kill -TERM $$'


def test_a_child_ending_itself_by_a_signal_reads_killed_by_that_signal(ship, tmux, tmp_path):
    start = tmp_path / 'start'
    try:
        tmux.new_session('Bridge') if not tmux.has_session('Bridge') else None
        pane = tmux.new_window('Bridge', 'Chair', ship.folder, ['sh', '-c', CHILD, 'sh', str(start)])
        trusted = ship.runtime / 'trusted' / 'captain'
        trusted.mkdir(parents=True, exist_ok=True)
        (trusted / 'launch.json').write_text(
            '{"pane": "%s", "pid": %d, "at": "2026-11-07T00:00:00+00:00", "pool": "fake", "resume": null, '
            '"argv": [], "version": "fake"}' % (pane.id, pane.pid))
        start.touch()
        ended = wait_for(lambda: p if (p := tmux.pane(pane.id)) is not None and p.dead and p.dead_signal is not None
                         else None, seconds=30)
        assert (ended.id, ended.pid, ended.exit_status, ended.dead_signal) == (pane.id, pane.pid, None, signal.SIGTERM)
        captain = seatmod.Seat(ship, ship.seat('captain'), tmux)
        assert str(watch.activity(captain)) == f'off, killed by signal {int(signal.SIGTERM)}'
    finally:
        start.touch()  # always released: the child ends itself whatever happened above
