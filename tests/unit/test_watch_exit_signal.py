"""Generated: a stopped pane's activity names its exit status, else the signal tmux reports, else that neither is known."""
from types import SimpleNamespace

import pytest

from quarterdeck.tmux import Pane, TmuxError
from quarterdeck.watch import Activity, activity


def dead(status=None, signal=None):
    return Pane("%synthetic-pane", "Synthetic crew", "Synthetic worker", 123, 100, 50, False, True, status, 946684800,
                signal)


@pytest.mark.parametrize("status,signal,detail", [
    (None, None, "exit status not yet known"),  # neither field: still pending, as before
    (0, None, "exited 0"), (7, None, "exited 7"),  # a known status, exactly as before
    (None, 15, "killed by signal 15"), (None, 9, "killed by signal 9"),  # signal only
    (7, 15, "exited 7"),  # a known status is never replaced by a signal
], ids=["pending", "status-0", "status-7", "signal-15", "signal-9", "status-wins"])
def test_a_stopped_pane_reads_its_status_its_signal_or_pending(status, signal, detail):
    assert activity(SimpleNamespace(pane=lambda: dead(status, signal))) == Activity("off", detail)


def test_a_pane_reading_without_the_signal_field_reads_pending():
    old = SimpleNamespace(dead=True, exit_status=None)  # a reading that carries no dead_signal at all
    assert activity(SimpleNamespace(pane=lambda: old)) == Activity("off", "exit status not yet known")


def test_an_unreadable_pane_is_unknown_as_before():
    def broken():
        raise TmuxError("tmux display-message: synthetic")
    assert activity(SimpleNamespace(pane=broken)) == Activity("unknown", "could not read the owned pane")
