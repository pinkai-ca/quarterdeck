"""The release check's baseline start through its real disposable plumbing, with a stand-in program.

Nothing here runs Claude, reads a credential or reaches a network: the pinned "claude" is a shell script that answers
--version, writes one record row under the session its launch names, and sleeps. The private tmux server, the
temporary seat, its scratch binding and its launch are the ones a real qualification uses (open_collector,
PrivateSeat.start, Collector.started). Every server here is the collector's own, on its own -S socket.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

import pytest

from quarterdeck import ship as shipmod
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as collector_module
from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness import claude_release as release

STAND_IN = '''#!/bin/sh
case "$1" in --version) echo "{version} (Claude Code)"; exit 0;; esac
session=""; prev=""
for word in "$@"; do [ "$prev" = "--session-id" ] && session="$word"; prev="$word"; done
if [ -n "$session" ]; then
  [ -n "{foreign}" ] && session="{foreign}"
  mkdir -p "$CLAUDE_CONFIG_DIR/projects/stand-in"
  sleep 1; stamp=$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)
  printf '{{"type":"user","sessionId":"%s","timestamp":"%s","uuid":"stand-in-%s","parentUuid":null,"isSidechain":false,"message":{{"role":"user","content":"stand-in"}},"version":"{version}"}}\\n' "$session" "$stamp" "$$" >> "$CLAUDE_CONFIG_DIR/projects/stand-in/$session.jsonl"
fi
printf "stand-in ready\\n"; exec sleep 30
'''
FOREIGN = 'foreign-conversation'  # another conversation's session, named plainly: no UUID shape is needed here


@pytest.fixture
def origin():
    base = Path(tempfile.mkdtemp(prefix='qs-', dir=os.environ.get('TMUX_TMPDIR')))  # a short private socket path
    folder = base / 'o'
    programs = folder / 'runtime' / 'programs'
    programs.mkdir(parents=True, mode=0o700)
    config = base / 'c'
    config.mkdir(mode=0o700)  # an empty sign-in folder: nothing is signed in, and nothing needs to be

    def make(foreign=''):
        pin = programs / 'claude-2.1.331'
        pin.write_text(STAND_IN.format(version='2.1.331', foreign=foreign))
        pin.chmod(0o500)
        digest = hashlib.sha256(pin.read_bytes()).hexdigest()
        (folder / 'ship.toml').write_text(
            f'[ship]\nname = "stand-in"\nworkspace = "{folder}"\n'
            f'[pools.subscription]\nprovider = "anthropic"\nconfig_dir = "{config}"\n'
            f'[programs.claude]\npath = "runtime/programs/claude-2.1.331"\nsha256 = "{digest}"\n')
        return shipmod.load(folder)

    yield make
    shutil.rmtree(base, ignore_errors=True)


def candidate_of(ship):
    body = STAND_IN.format(version='2.1.333', foreign='').encode()
    candidate = release.Candidate('2.1.333', 'linux-x64', hashlib.sha256(body).hexdigest(), len(body), 'c' * 64)
    place = forms.location(ship.runtime, candidate.sha256)
    for part in reversed([place, *place.parents][:4]):
        part.mkdir(mode=0o700, exist_ok=True)
    return candidate, body


def joined(seat):
    for _ in range(100):  # the stand-in writes its row a second after its start
        found = seat.join()
        if found.record is not None:
            return found
        time.sleep(0.05)
    return found


def test_a_fresh_baseline_start_passes_with_its_conversation_bound_and_its_record_joined(origin):
    ship = origin()
    candidate, body = candidate_of(ship)
    with collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
        seat = collector.host.start()
        saved = seat.launched()
        assert saved.argv[1] == '--session-id' and saved.argv[0] == str(seat.ship.program_pins['claude'].path)
        collector.started(seat, collector.baseline, resumed=False)  # refused 'launch failed' before the mend
        assert collector.bound_session == saved.argv[2]
        record = joined(seat).record
        assert record is not None
        snapshot = collector_module.joined_record(seat, record)
        assert collector_module.same_session(snapshot[2], collector.bound_session)
        try:
            collector.baseline_snapshot()
        except qualification.Stop as stop:  # a stand-in's one row need not satisfy the full evidence
            assert str(stop) != 'baseline record contradictory'


def test_a_record_of_another_conversation_is_contradictory(origin):
    ship = origin(foreign=FOREIGN)
    candidate, body = candidate_of(ship)
    with pytest.raises(qualification.Stop, match='baseline record contradictory'):
        with collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
            seat = collector.host.start()
            collector.started(seat, collector.baseline, resumed=False)
            assert collector.bound_session != FOREIGN
            assert joined(seat).record is not None
            collector.baseline_snapshot()


def test_an_unregistered_conversation_argument_fails_by_its_own_word(origin):
    ship = origin()
    candidate, body = candidate_of(ship)
    from uuid import UUID
    from quarterdeck.harness import scratch
    shapes = forms.location(ship.runtime, candidate.sha256) / qualification.RECORD_SHAPES
    with pytest.raises(qualification.LaunchFailed) as failed:
        with collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
            seat = collector.host.start()
            session = UUID(seat.launched().argv[2])
            (seat.trusted / scratch.BINDINGS / session.hex).unlink()  # the seat no longer registers that binding
            collector.started(seat, collector.baseline, resumed=False)
    assert (str(failed.value), failed.value.cause) == ('launch failed', qualification.CAUSE_SCRATCH)
    kept = json.loads(shapes.read_bytes())['launch_failure']
    assert kept['cause'] == qualification.CAUSE_SCRATCH and kept['error_class'] is None
    assert kept['pool_sign_in'] in (*collector_module.SIGN_IN_WORDS, 'unreadable')



def test_a_held_session_keeps_its_geometry_when_its_seat_window_closes_for_a_restart(origin):
    """Retry 2 of 2.1.333: the resume closed the seat's only window, so tmux ended its session (and the private
    server), and the candidate opened in a new session at tmux's own 80x24, where every frame was refused for its
    size. Held as the resume holds it, the very session outlives the closed window and its next window opens at the
    qualification geometry, with the placeholder gone. Real private tmux and the real temporary seat; the restart's
    own down and up are its window's close and the next window's open, as the seat makes them."""
    ship = origin()
    candidate, body = candidate_of(ship)
    with collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
        seat = collector.host.start()
        before = seat.pane()
        assert (before.width, before.height) == evidence.GEOMETRY
        sessions = seat.tmux.sessions()
        with qualification.held_session(seat):
            seat.tmux.kill_window(before.id, expected_pid=before.pid)  # the restart's down
            assert seat.tmux.sessions() == sessions  # the very session, with its options, not a new one of that name
            after = seat.tmux.new_window(seat.session.title, seat.spec.display, ship.workspace, ['sleep', '30'])
        assert (after.width, after.height) == evidence.GEOMETRY
        assert [pane.window for pane in seat.tmux.panes(seat.session.title)] == [seat.spec.display]


def test_a_placeholder_is_closed_when_the_restart_fails_before_its_next_window(origin):
    ship = origin()
    candidate, body = candidate_of(ship)
    with collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
        seat = collector.host.start()
        before = seat.pane()
        with pytest.raises(RuntimeError, match='restart refused'):
            with qualification.held_session(seat):
                assert qualification.PLACEHOLDER in [pane.window for pane in seat.tmux.panes(seat.session.title)]
                raise RuntimeError('restart refused')
        assert [(pane.id, pane.window) for pane in seat.tmux.panes(seat.session.title)] == [(before.id, before.window)]
