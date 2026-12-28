"""Regression, offline and synthetic: a door built after Proof.begin must carry that proof.

The probe (check.probe) begins the delivery's journal, phase 'prepared', before it calls Door.deliver, and the real
delivery reads with that proof as its own (Door._deliver sets self.proof). A Door built afterwards without the proof
reads the same frame as held: pending.held finds a prepared journal it may not ignore and names the uncertain
delivery that is never resent, so a check made that way sees its own delivery's reservation as another's. The case
shows both readings on one captured frame and pane; nothing is typed or pressed.

It uses test_pending_delivery's synthetic Codex seat.
"""

import pytest

from quarterdeck import pending, post
from quarterdeck.door import Door
from .test_pending_delivery import setup  # noqa: F401 -- a synthetic Codex seat on a stand-in pane


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def test_a_door_built_after_proof_begin_must_carry_that_proof(setup):  # noqa: F811
    svc, seat, live, record = setup
    message = svc.store.new('order', 'desk', seat.name, 'a synthetic probe order')
    launch = seat.launched()
    attempt = svc.attempts.open(message, seat.name, launch.pane, launch.pid, launch.at)
    proof = pending.Proof.begin(seat, attempt, post.typed([message]))  # as check.probe does, before Door.deliver
    assert [p.path for p in pending.active(seat)] == [proof.path] and proof.data['phase'] == 'prepared'

    first = Door(seat)  # built afterwards with no proof
    screen = first.screen()
    assert screen is not None and screen.box == '' and first.captured_pane is not None
    owned = Door(seat)  # the same frame and pane, carrying the delivery's own proof as Door._deliver sets it
    owned.captured_pane, owned.capture_busy, owned.capture_failed = (
        first.captured_pane, first.capture_busy, first.capture_failed)
    owned.proof = proof

    unbound, carried = first.reading(screen), owned.reading(screen)
    hold = pending.held(seat, screen, None)
    assert hold is not None and pending.held(seat, screen, proof) is None
    assert not unbound.open and (unbound.reason, unbound.clears) == (hold[0], hold[1]) == (hold[0], 'needs a human')
    assert carried.open and not carried.unread
    assert live['pasted'] == live['submitted'] == 0  # read only
    assert [p.path for p in pending.active(seat)] == [proof.path] and proof.data['phase'] == 'prepared'
