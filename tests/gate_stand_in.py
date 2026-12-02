"""The start gate for tests whose stand-in replaces Seat._open_window with a made-up pane.

Such a pane runs no gate and its pid is made up, so its process start cannot be read, and Seat._go refuses the start in
real use ("its start cannot be checked"; test_start_gated proves that refusal). A test that models the window models
the gate's decision with it: made_up_go makes that start's one 'go' for it, with the facts of the launch record its
start wrote, through the same Attempt.decide. Nothing in the framework is changed for a test.
"""
from __future__ import annotations


def made_up_go(monkeypatch) -> None:
    """For this test alone: each start's 'go' is made from its launch record's own facts, in place of Seat._go."""
    from quarterdeck import seat as seatmod, start_attempt

    def go(self, attempt, pane, launched):
        attempt.decide(start_attempt.GO, dict(launch=start_attempt.launch_digest(self.trusted), pane=pane.id,
                                               pid=pane.pid, start=launched.start, at=launched.at,
                                               boot=start_attempt.boot_id()))
    monkeypatch.setattr(seatmod.Seat, '_go', go)
