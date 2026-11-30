"""Through the normal launch path: an old launch's inline list, then a relaunch that saves its fixed-size reference.

A throwaway drydock, the synthetic program and a private tmux server; fabricated records only.
"""

from __future__ import annotations

import json

import pytest

from quarterdeck import launch_records, record_owner, seat as seatmod, ship as shipmod, trusted_files


def test_with_the_writer_off_a_relaunch_keeps_the_inline_list_every_rollback_target_reads(drydock, tmux):
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    sessions = seat.home / 'pi-sessions'
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / 'earlier.jsonl').write_text('')
    record_owner.register(seat.trusted, sessions / 'gone.jsonl', None)
    seat.up(False)
    saved = json.loads((seat.trusted / trusted_files.LAUNCH).read_text())
    assert launch_records.FIELD not in saved
    assert saved[launch_records.INLINE] == sorted([str(sessions / 'earlier.jsonl'), str(sessions / 'gone.jsonl')])
    seat.down()


def test_a_relaunch_names_the_earlier_records_by_reference_and_keeps_owned_paths_whose_files_are_gone(
        drydock, tmux, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(seatmod, 'WRITE_RECORDS_REFERENCE', True)  # the second stage, proved ahead of its change
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    path = seat.trusted / trusted_files.LAUNCH

    # The first launch finds no record: it keeps the inline form, an empty list, exactly as before.
    seat.up(False)
    first = json.loads(path.read_text())
    assert first[launch_records.INLINE] == [] and launch_records.FIELD not in first
    seat.down()

    # Records of the seat's: one in its home, and one it owned whose file is gone, kept only in its journal.
    sessions = seat.home / 'pi-sessions'
    sessions.mkdir(parents=True, exist_ok=True)
    present = sessions / 'earlier.jsonl'
    present.write_text('')
    gone = sessions / 'gone.jsonl'
    record_owner.register(seat.trusted, gone, None)

    seat.up(False)
    saved = json.loads(path.read_text())
    reference = saved[launch_records.FIELD]
    assert launch_records.INLINE not in saved and reference['count'] == 2
    launched = seat.launched()
    assert launched.records_before == sorted([str(present), str(gone)])
    assert launched.records_prefix == reference

    # A record registered after the launch, and an earlier one named again, leave its earlier records as they were.
    later = sessions / 'later.jsonl'
    record_owner.register(seat.trusted, later, 'fake')
    record_owner.register(seat.trusted, gone, 'fake')
    seatmod._LAUNCHES.clear()
    assert seat.launched().records_before == sorted([str(present), str(gone)])
    seat.down()
