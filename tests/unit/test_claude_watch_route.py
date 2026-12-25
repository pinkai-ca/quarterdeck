"""Synthetic watch callbacks across route bookkeeping. Only the ordinary witness can prove a route."""
from dataclasses import replace

import pytest

from quarterdeck.harness import claude, claude_background as background, claude_record
from tests.contract import test_claude_own_watch as own
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_2331_launch_history_cache import modes
from tests.unit.test_claude_grouped_restart import Untouchable
from tests.unit.test_claude_ordinary_351 import end, owner, request, route
from tests.unit.test_claude_ordinary_358 import SHORT
from tests.unit.test_claude_watch_call_started import (
    POST, VERSION, binding, proved, reading, same_accounting, start, turn,
)


def routed(*entries, version=VERSION, notice=None):
    rows = turn(notice=notice, version=version)
    return rows[:-2] + list(entries) + rows[-2:]  # the next assistant witnesses the batch


def test_one_route_and_one_accepted_start_preserve_only_a_linked_duration(tmp_path):
    rows = routed(route(), notice=start(4.18))
    path, state, turns = reading(tmp_path, rows)
    reader = claude._Reader(path, binding=binding())
    assert POST in reader.started_calls and not reader.ordinary.held()
    assert proved(tmp_path / 'linked', rows)
    same_accounting(state, turns, *reading(tmp_path / 'control', turn())[1:])
    assert state.pending_tools == ()
    del rows[-1]['parentUuid']
    assert not proved(tmp_path / 'missing', rows)
    rows[-1]['parentUuid'] = 'different'
    assert not proved(tmp_path / 'wrong', rows)


@pytest.mark.parametrize('bad', [
    route(sessionId='other'), route(extra=True), route(version=VERSION), route(provider=[]),
    route(isSidechain=True), route(isSidechain=False), route(uuid='pretend-link'),
    {key: value for key, value in route().items() if key != 'credential'},
])
def test_one_bad_route_breaks_the_batch_in_either_order(tmp_path, bad):
    assert proved(tmp_path / 'control', routed(route(), owner(), route()))
    assert not proved(tmp_path / 'first', routed(bad, owner(), route()))
    assert not proved(tmp_path / 'last', routed(route(), owner(), bad))


@pytest.mark.parametrize('version', ['2.1.351', '2.1.355', '2.1.357', '2.1.359'])
def test_other_releases_still_break_on_a_route(tmp_path, version):
    assert proved(tmp_path / 'control', turn(version=version), version)
    assert not proved(tmp_path, routed(route(), version=version), version)


def test_a_duration_is_not_an_ordinary_witness(tmp_path):
    rows = turn()
    rows.insert(-1, route())
    assert not proved(tmp_path, rows)


def test_the_witness_must_itself_link_and_cannot_restore_an_earlier_break(tmp_path):
    rows = routed(route())
    rows[-2]['parentUuid'] = 'wrong-parent'
    assert not proved(tmp_path / 'wrong', rows)
    assert not proved(tmp_path / 'earlier', routed(route(), notice=start(4.18, extra=True)))
    assert not proved(tmp_path / 'between', routed(route(), dict(type='unlisted')))


@pytest.mark.parametrize('witness', [
    request(version=VERSION), dict(type='api-request-shape', sessionId=own.SESSION, version='2.1.351'),
    dict(type='api-request-shape', sessionId=own.SESSION, version=VERSION, queueTranscriptOnly=True),
])
def test_disallowed_witness_cannot_be_repaired_by_the_next_assistant(tmp_path, witness):
    assert proved(tmp_path / 'control', routed(witness))
    assert not proved(tmp_path, routed(route(), witness, route()))


def test_no_stale_or_provisional_proof_and_no_opaque_value_needed():
    book = background.OrdinaryBookkeeping(own.SESSION)
    assert book.take(1, route(Untouchable()))
    assert book.routes_proved_358 is None
    book.take(2, turn()[-2])
    assert book.routes_proved_358 is True
    book.take(3, end(VERSION))
    for line, row in enumerate(SHORT, 4):
        book.take(line, row)
    assert book.provisional and not book.held() and book.pending
    assert book.routes_proved_358 is None
    book.take(7, end(VERSION))
    assert book.routes_proved_358 is False


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
@pytest.mark.parametrize('allowed', [True, False])
def test_cached_and_fresh_watch_wait_for_the_same_decision(tmp_path, monkeypatch, mode, keep_rows, allowed):
    tmp_path = tmp_path / f'{mode}-{keep_rows}-{allowed}'
    modes(monkeypatch, mode, keep_rows)
    bound = binding()
    rows = turn()
    before = next(i for i, row in enumerate(rows) if row.get('uuid') == 'call-post')
    prefix, suffix = rows[:before], rows[before:]
    if not allowed:
        suffix[0]['queueTranscriptOnly'] = True
    path = own.record(tmp_path / 'cached', prefix)
    claude.read_bound(path, bound)
    key = claude._Reader, bound.key
    reader = claude_record.parse(path).readers[key][0]
    watch = reader.open['watch_turn']
    previous = watch.parent, watch.latest
    for index, entry in enumerate([route(), start(4.18), *suffix]):
        prefix.append(entry)
        write(path, [entry], 'a')
        state, turns = claude.read_bound(path, bound)
        assert claude_record.parse(path).readers[key][0] is reader
        fresh, full = claude.read_bound(own.record(tmp_path / str(index), prefix), bound)
        assert replace(fresh, last_write=state.last_write) == state and full == turns
        if index < 2:
            assert watch.awaiting_route and (watch.parent, watch.latest) == previous
            assert not watch.linked(suffix[0], claude.when(suffix[0]['timestamp']), own.SESSION)
            assert state.pending_tools is None and len(state.completed_turns) == 1
        elif index == 2:
            assert not watch.awaiting_route and reader.ordinary.routes_proved_358 is allowed
            assert watch.parent == ('call-post' if allowed else None)
    assert len(state.completed_turns) == (2 if allowed else 1)
    assert state.pending_tools == (() if allowed else None)
