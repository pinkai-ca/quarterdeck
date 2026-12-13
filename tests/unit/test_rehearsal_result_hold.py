"""A release trial's report says what was observed. A sandbox that is missing holds a start before its launch; one
that fails when it runs is a launched start that exits, read as not reached, and the live part then holds. A result
too large for its evidence bounds, by its own file or by the run's total, is never dropped: it becomes a held record
with a fixed reason, and the saved result, the returned one, the report, its delivery and the command's outcome all
say so. Stand-ins alone: no program runs and no account is used.
"""

import json
from argparse import Namespace
from dataclasses import fields
from pathlib import Path

import pytest

from quarterdeck import cli
from quarterdeck import release_rehearsal as rr
from .test_release_rehearsal import (MARKER, StandIn, evidence_text, quiet_sweep, run, ship,  # noqa: F401
                                     stand_in_invoke)

FILLER = 'z' * 20_000  # a generated structural field, large enough to cross a lowered bound


class Large(StandIn):
    """A stand-in whose every start reads a large structural field, as a long reading might."""

    def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
        reading = super().startup(bundle, sample, place, tracked=tracked, sockets=sockets, servers=servers)
        return dict(reading, filler=FILLER)


class Exits(StandIn):
    """A stand-in whose candidate start is launched under a sandbox that fails when it runs: the program exits."""

    def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
        reading = super().startup(bundle, sample, place, tracked=tracked, sockets=sockets, servers=servers)
        if bundle.version == '0.177.1':
            return dict(reading, verdict='not-reached', reason='program-exited')
        return reading


class Missing(StandIn):
    """A stand-in whose sandbox is missing: the start holds before anything is launched."""

    def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
        raise rr.HeldBeforeLaunch('offline start needs bwrap; held')


def saved(result):
    folder = Path(result.evidence)
    return json.loads((folder / 'result.json').read_text()), (folder / 'report.txt').read_text()


def attempts(origin):
    folder = origin.runtime / rr.EVIDENCE / 'codex' / 'attempts'
    return sorted(folder.iterdir()) if folder.exists() else []


# -- item 1: the sandbox, as the code reads it ------------------------------------------------------------------------

def test_a_missing_sandbox_holds_the_start_before_its_launch(ship):
    origin = ship[0]
    result = run(ship, origin.folder.parent, adapter=Missing(), live=True, invoke=stand_in_invoke())
    assert 'held before its launch' in result.held and 'needs bwrap' in result.held
    [start] = result.versions['candidate']['startup']
    assert start['launched'] is False and start['verdict'] == 'held'
    assert result.paid_turns == 0 and attempts(origin) == []


def test_a_sandbox_that_fails_when_it_runs_is_a_launched_start_that_exits_and_holds_the_live_part(ship):
    origin = ship[0]
    invoke = stand_in_invoke()
    result = run(ship, origin.folder.parent, adapter=Exits(), live=True, invoke=invoke)
    [start] = result.versions['candidate']['startup']
    assert start.get('launched') is not False and 'left' in start, 'it was launched'
    assert (start['verdict'], start['reason']) == ('not-reached', 'program-exited')
    assert result.held == 'live turns hold: the candidate account-free grid did not pass whole'
    assert result.paid_turns == 0 and invoke.calls == [] and attempts(origin) == [], 'no live turn, no claim'


# -- item 2: a result too large for its bounds --------------------------------------------------------------------

def check_held_record(result, delivered, *, held):
    record, text = saved(result)
    assert record['bound'] == rr.OVERSIZED and record['held'] == held and result.held == held
    assert set(record) == {f.name for f in fields(rr.Result)}, 'a valid result, every field present'
    assert record['versions'] == {side: dict(identity=version['identity'])
                                  for side, version in result.versions.items()}, 'identity alone of each version'
    assert record['observations'] == {} and record['cleanup'] == {} and record['swept'] == []
    assert FILLER not in json.dumps(record) and FILLER not in text and MARKER not in evidence_text(result)
    assert 'Evidence bound: ' + rr.OVERSIZED in text and 'Left after cleanup: not kept' in text
    assert 'passed' not in text and 'Left after cleanup: processes' not in text, 'no pass, no clean teardown'
    assert text.startswith(f'Release rehearsal {result.run} of codex: held: {held}')
    assert delivered == [text] and result.delivered is True
    assert json.loads((Path(result.evidence) / 'delivery.json').read_text()) == dict(delivered=True)
    assert rr.report_text(result) == text, 'the returned result reads as the saved one'
    return record, text


def test_a_result_over_its_file_bound_becomes_a_held_record(ship, monkeypatch):
    origin = ship[0]
    monkeypatch.setattr(rr, 'FILE_BYTES', 8_000)
    delivered = []
    result = run(ship, origin.folder.parent, adapter=Large(), live=True, invoke=stand_in_invoke(),
                 delivered=delivered)
    record, _ = check_held_record(result, delivered, held=rr.OVERSIZED)
    assert record['paid_turns'] == result.paid_turns == 4, 'its spend is the one the run made, unchanged'
    assert record['pool'] == result.pool and record['pool']['after'] == 'valid'


def test_a_result_over_the_run_s_total_becomes_a_held_record_within_the_reserve(ship, monkeypatch):
    origin = ship[0]
    monkeypatch.setattr(rr, 'RUN_BYTES', rr.HELD_RESERVE + 30_000)  # each file under its own bound, the total over
    delivered = []
    result = run(ship, origin.folder.parent, adapter=Large(), delivered=delivered)
    check_held_record(result, delivered, held=rr.OVERSIZED)
    files = {path.name: path.stat().st_size for path in Path(result.evidence).iterdir()}
    assert set(files) == {'geometry.json', 'result.json', 'report.txt', 'delivery.json'}
    assert all(size <= rr.FILE_BYTES for size in files.values())
    assert sum(files.values()) <= rr.RUN_BYTES, 'the held record fits the reserve kept back for it'


def test_an_earlier_hold_is_kept_beside_the_bound(ship, monkeypatch):
    origin = ship[0]
    first = run(ship, origin.folder.parent, live=True, invoke=stand_in_invoke())
    assert first.held is None
    monkeypatch.setattr(rr, 'FILE_BYTES', 8_000)
    delivered = []
    again = run(ship, origin.folder.parent, adapter=Large(), live=True, invoke=stand_in_invoke(), delivered=delivered)
    held = ('candidate live part held: this candidate digest has had its one live attempt on this ship; '
            'it is never retried by itself')
    check_held_record(again, delivered, held=held)
    assert again.paid_turns == 0


def test_a_whole_result_is_saved_whole_with_no_bound(ship):
    origin = ship[0]
    result = run(ship, origin.folder.parent, adapter=Large())
    record, text = saved(result)
    assert result.held is None and record['bound'] is None and result.bound is None
    assert record['versions']['candidate']['startup'][0]['filler'] == FILLER
    assert 'Evidence bound' not in text and 'Left after cleanup: processes 0' in text


def test_the_command_fails_on_a_held_record(ship, monkeypatch):
    origin, candidate, baseline = ship
    monkeypatch.setattr(rr, 'FILE_BYTES', 8_000)
    rehearse = rr.rehearse
    monkeypatch.setattr(rr, 'rehearse', lambda *a, **k: rehearse(
        *a, **k, root=origin.folder.parent / 'tmp', code=run.__globals__['CODE'], rehearsal=Large()))
    monkeypatch.setattr(cli, 'load_ship', lambda args: origin)
    args = Namespace(program='codex', candidate=candidate, baseline=baseline, live=False, to=None, re=None)
    lines = cli.cmd_rehearse(args)
    assert args.exit_code == 1
    assert lines[0].endswith('held: ' + rr.OVERSIZED + ' (account-free only)')
    assert 'Evidence bound: ' + rr.OVERSIZED + '; startup, cases, observations and cleanup are not kept' in lines
