"""Generated regression, on the drydock with the test's private tmux server and real bubblewrap: a crew capture that
an exclusive operation of the private namespace refuses for its one try is transient. While the hold stands the
service sends the desk no obstruction notice, the armed desk watch hears nothing; released, the next pass captures
the same screen, and the test's own order is the watch's first batch."""
from __future__ import annotations

import pytest

from quarterdeck import post, seat as seatmod, tmux_socket
from quarterdeck.door import CAPTURE_BUSY, Door
from quarterdeck.tmux import PrivateNamespaceBusy, Tmux

from .progress import service_progress
from .test_jailed_wait import QD, jailed, pytestmark, qd, ship  # noqa: F401  (the same fixture and skip)
from .waiting import wait_for

CREW = ('captain', 'worker-1')


def obstruction_to_desk(store):
    return [m for m in store.all() if m.to == 'desk' and m.sender == post.SHIP
            and any(m.body.startswith(f'{name} obstructed') for name in CREW)]


def test_a_transient_namespace_busy_sends_the_desk_no_notice_and_the_next_pass_captures(ship, tmux, capsys, tmp_path):
    qd(capsys, 'up')
    observer = Tmux.for_ship(ship)  # the service's own route to the test's private server
    assert observer._private and observer._owned is None
    worker = seatmod.Seat(ship, ship.seat('worker-1'), observer)
    assert wait_for(lambda: Door(worker).screen() is not None, seconds=60)
    store = post.Store(ship.runtime)
    wait = jailed(ship, tmux, [str(QD), 'inbox', '--wait'], tmp_path / 'stand-in')
    try:
        assert wait_for(lambda: post.watch_armed(ship.runtime, 'desk'), seconds=30)
        with tmux_socket.locked(tmux.socket, tmux._owned.namespace, exclusive=True):  # what new_window takes
            with pytest.raises(PrivateNamespaceBusy):  # the cause, by type
                worker.read_pane()
            door = Door(worker)
            assert door.screen() is None and door.capture_failed is True and door.capture_busy is True
            held = door._reading(None)  # the door's own reading of that capture: held, never typed into, no person
            assert (held.open, held.reason, held.clears) == (False, CAPTURE_BUSY, 'time')
            assert door.human_obstruction()[1] is None
            service_progress(ship, seconds=60)  # whole service passes cross the hold
            assert not obstruction_to_desk(store), 'no needless notice while the hold stands'
            assert wait.poll() is None, 'the armed watch heard nothing'
        door = Door(worker)
        assert door.screen() is not None and door.capture_failed is False and door.capture_busy is False
        service_progress(ship, seconds=60)
        assert not obstruction_to_desk(store)
        qd(capsys, 'post', 'order', '--from', 'captain', '--to', 'desk', 'Synthetic: after a busy capture.')
        out, err = wait.communicate(timeout=90)
    finally:
        if wait.poll() is None:
            wait.kill()
    assert wait.returncode == 0, err
    assert 'Synthetic: after a busy capture.' in out and 'obstructed' not in out
