"""A grouped restart unread is not waiting input, so no counted lift of a queue clears it: its adapter declares the
marker (harness.capabilities.unlifted_queue_errors, outside every reader set, read through idle.unlifted_queue_error),
and compaction.counted_idle and Service.handoff_quiet(counted=True) hold on it, alone or inside a composite queue
error, while an ordinary queue error or queued row is lifted exactly as before. The routes that use them (the staged
record-size start, the automatic compaction start and the displaced lapse) are held in their own tests
(test_record_size_refusal, test_counted_fresh_waiting, test_refresh_lapsed_request); the explicit counted Systems
recovery is test_claude_unread_restart's.

Generated stand-ins only: no live seat, program, account or tmux server is touched."""

from dataclasses import replace

import pytest

from quarterdeck import compaction, harness, idle
from quarterdeck.harness import capabilities, reader_stamp
from quarterdeck.harness.claude_admission import GROUPED_HOLD
from quarterdeck.harness.types import State
from quarterdeck.service import Service

from .test_queue_hold_passes import unrecorded_waits
from .test_restart_input_proof import stand_in

ORDINARY = 'Synthetic queue uncertainty'
MARKERS = [GROUPED_HOLD, f'{ORDINARY} + {GROUPED_HOLD}']


@pytest.mark.parametrize('error', [*MARKERS, ORDINARY, None])
def test_the_marker_is_read_alone_or_inside_a_composite(error):
    assert idle.unlifted_queue_error(State(queue_error=error)) is (error in MARKERS)
    assert idle.unlifted_queue_error(None) is False


def test_the_marker_is_declared_by_its_adapter_alone():
    assert capabilities.unlifted_queue_errors('claude') == (GROUPED_HOLD,)
    assert capabilities.unlifted_queue_errors('claude')[0] is GROUPED_HOLD  # the reader's own constant, not a copy
    assert all(capabilities.unlifted_queue_errors(name) == () for name in harness.NAMES if name != 'claude')
    assert capabilities.unlifted_queue_errors(None) == ()


def test_the_declaration_is_delivery_machinery_outside_every_reader_and_the_attribution_engine():
    """No record reader or attribution reads it, so declaring it re-reads nothing at a sync: the module that holds it
    is in no reader set and not in the attribution engine, and no adapter class carries it."""
    declared = 'harness/capabilities.py'
    assert all(declared not in modules for modules in reader_stamp.MODULES.values())
    assert declared not in reader_stamp.ATTRIBUTION
    assert not any(hasattr(harness.get(name), 'unlifted_queue_errors') for name in harness.NAMES)
    assert not hasattr(harness, 'unlifted_queue_errors')


@pytest.mark.parametrize('marker', MARKERS)
def test_counted_idle_keeps_the_grouped_hold(tmp_path, monkeypatch, marker):
    r = stand_in(tmp_path, monkeypatch)
    state = replace(unrecorded_waits(r), queue_error=marker)
    for hold in (idle.check(state), idle.Hold('queue-unrecorded', 'Synthetic unrecorded queue')):
        found, witness = compaction.counted_idle(r.seat, idle.Reading(state, hold), None)
        assert (found.dimension, found.reason, witness) == ('queue-unknown', f'queue unknown: {marker}', idle.RECORD)


def test_counted_idle_still_lifts_an_ordinary_queue(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch)
    state = replace(unrecorded_waits(r), queue_error=ORDINARY)
    found, _ = compaction.counted_idle(r.seat, idle.Reading(state, idle.check(state)), None)
    assert found is None or found.dimension not in compaction.QUEUE_HOLDS


@pytest.mark.parametrize('marker', MARKERS)
def test_the_counted_quiet_check_holds_on_the_marker_and_lifts_the_rest_as_before(tmp_path, monkeypatch, marker):
    r = stand_in(tmp_path, monkeypatch)
    state = unrecorded_waits(r)
    svc = Service(r.ship, r.seat.tmux)
    try:
        monkeypatch.setattr(svc, 'runtime', r.ship.runtime)
        quiet = lambda reading, **kw: svc.handoff_quiet(r.seat, reading, None, **kw)  # noqa: E731
        unread = ('queue-unknown', "the seat's queue cannot be read")
        assert quiet(replace(state, queue_error=marker), unrecorded=True, counted=True) == unread
        assert quiet(replace(state, queue_error=marker, queued=(*state.queued, 'Synthetic typed')),
                     unrecorded=True, counted=True) == unread
        assert quiet(replace(state, queue_error=marker), unrecorded=True) == unread, 'uncounted, as before'
        assert quiet(replace(state, queue_error=ORDINARY), unrecorded=True, counted=True) is None, \
            'an ordinary unread queue is lifted for a counted handoff, as before'
        assert quiet(replace(state, queued=(*state.queued, 'Synthetic typed')), unrecorded=True, counted=True) is None
    finally:
        svc.ledger.close()
