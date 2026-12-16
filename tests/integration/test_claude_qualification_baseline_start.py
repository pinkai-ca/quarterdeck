"""The release check's baseline start through its real disposable plumbing, with a stand-in program.

Nothing here runs Claude, reads a credential or reaches a network: the pinned "claude" is a shell script that answers
--version, writes one record row under the session its launch names, and sleeps. The private tmux server, the
temporary seat, its scratch binding and its launch are the ones a real qualification uses (open_collector,
PrivateSeat.start, Collector.started). Every server here is the collector's own, on its own -S socket.
"""
from __future__ import annotations

from contextlib import contextmanager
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
from tests.unit.test_claude_qualification import chosen_for

STAND_IN = '''#!/bin/sh
case "$1" in --version) echo "{version} (Claude Code)"; exit 0;; esac
session=""; prev=""
for word in "$@"; do [ "$prev" = "--session-id" ] && session="$word"; prev="$word"; done
if [ -n "$session" ]; then
  [ -n "{foreign}" ] && session="{foreign}"
  [ -n "{seen}" ] && printf '%s\\n' "$HOME" > "$CLAUDE_CONFIG_DIR/{seen}"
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

    def make(foreign='', seen=''):
        pin = programs / 'claude-2.1.331'
        pin.write_text(STAND_IN.format(version='2.1.331', foreign=foreign, seen=seen))
        pin.chmod(0o500)
        digest = hashlib.sha256(pin.read_bytes()).hexdigest()
        (folder / 'ship.toml').write_text(
            f'[ship]\nname = "stand-in"\nworkspace = "{folder}"\n'
            f'[pools.subscription]\nprovider = "anthropic"\nconfig_dir = "{config}"\n'
            f'[programs.claude]\npath = "runtime/programs/claude-2.1.331"\nsha256 = "{digest}"\n')
        return shipmod.load(folder)

    yield make
    shutil.rmtree(base, ignore_errors=True)


@contextmanager
def opened(ship, candidate, body):
    """The collector as an attempt opens it: with the attempt's one recorded subscription, the declared one."""
    with chosen_for('subscription', ship.folder.parent / qualification.SUBSCRIPTION), \
            collector_module.open_collector(ship, candidate, io.BytesIO(body)) as collector:
        yield collector


def candidate_of(ship):
    body = STAND_IN.format(version='2.1.333', foreign='', seen='').encode()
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
    with opened(ship, candidate, body) as collector:
        seat = collector.host.start()
        saved = seat.launched()
        assert saved.argv[1] == '--session-id' and saved.argv[0] == str(seat.ship.program_pins['claude'].path)
        collector.started(seat, collector.baseline, resumed=False)  # refused 'launch failed' before the mend
        assert collector.bound_session == saved.argv[2]
        # One rendering of the brief's own watch, bound at setup: the hook's argument and the launch's field.
        import shlex
        from quarterdeck.seat_command import qd_command
        command = shlex.split(seat.spec.settings['hooks']['PreToolUse'][0]['hooks'][0]['command'])
        assert command[-1] == collector.launch['watch'] == qd_command(seat.ship.folder, 'inbox', '--wait')
        assert seat.ship.folder != ship.folder  # the private ship's own, not the origin's
        record = joined(seat).record
        assert record is not None
        snapshot = collector_module.joined_record(seat, record)
        assert collector_module.same_session(snapshot[2], collector.bound_session)
        try:
            collector.baseline_snapshot()
        except qualification.Stop as stop:  # a stand-in's one row need not satisfy the full evidence
            assert str(stop) != 'baseline record contradictory'


def test_every_stage_runs_in_the_attempts_private_roots_and_a_personal_home_is_untouched(origin, monkeypatch):
    """The private server, its seat's version probes and its program's launch all take the attempt's own roots, inside
    its scratch; a generated personal home, named by every variable the process holds, gains nothing."""
    from quarterdeck import daily_live
    personal = Path(tempfile.mkdtemp(prefix='qp-', dir=os.environ.get('TMUX_TMPDIR')))
    names = ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'CLAUDE_CONFIG_DIR')
    try:
        for name in names:
            (personal / name.lower()).mkdir(mode=0o700)
            monkeypatch.setenv(name, str(personal / name.lower()))
        ship = origin(seen='stand-in-home')
        candidate, body = candidate_of(ship)
        with opened(ship, candidate, body) as collector:
            seat = baseline_started(collector)
            scratch = seat.ship.folder.parent
            seen = (seat.home / 'stand-in-home').read_text().strip()
            assert seen == str(scratch / 'private-home' / 'home')  # the program's own HOME
            assert {name: os.environ[name] for name in names} == {name: str(personal / name.lower()) for name in names}
        kept = json.loads((forms.location(ship.runtime, candidate.sha256) / collector_module.PRIVATE_HOME).read_bytes())
        assert kept == {'contract': forms.CONTRACT, 'home': {'server': 'private', 'probes': 'private',
                                                               'launch': 'private'}}
        assert set(daily_live.home_names()) >= set(names)
        assert all(not any((personal / name.lower()).iterdir()) for name in names), 'nothing under the personal home'
        assert not scratch.exists()  # the private roots went with the scratch
    finally:
        shutil.rmtree(personal, ignore_errors=True)


def test_a_record_of_another_conversation_is_contradictory(origin):
    ship = origin(foreign=FOREIGN)
    candidate, body = candidate_of(ship)
    with pytest.raises(qualification.Stop, match='baseline record contradictory'):
        with opened(ship, candidate, body) as collector:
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
        with opened(ship, candidate, body) as collector:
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
    with opened(ship, candidate, body) as collector:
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
    with opened(ship, candidate, body) as collector:
        seat = collector.host.start()
        before = seat.pane()
        with pytest.raises(RuntimeError, match='restart refused'):
            with qualification.held_session(seat):
                assert qualification.PLACEHOLDER in [pane.window for pane in seat.tmux.panes(seat.session.title)]
                raise RuntimeError('restart refused')
        assert [(pane.id, pane.window) for pane in seat.tmux.panes(seat.session.title)] == [(before.id, before.window)]



def baseline_started(collector):
    seat = collector.host.start()
    collector.started(seat, collector.baseline, resumed=False)
    assert joined(seat).record is not None
    return seat


def restart(seat, *guards):
    from contextlib import ExitStack
    from quarterdeck import end_proof
    with ExitStack() as stack:
        # The stand-in shows no closed turn; the end proof is not what these read, the restart's plan and argv are.
        stack.enter_context(end_proof.automatic())
        stack.enter_context(qualification.held_session(seat))
        for guard in guards:
            stack.enter_context(guard(seat))
        seat.restart(strict=(forms.PROGRAM, seat.ship.program_pins[forms.PROGRAM].sha256))


def other_order(seat):
    from quarterdeck import post
    return post.Store(seat.ship.runtime).new('order', 'someone-else', seat.name, 'Not a probe.', subject='Other')


def test_a_same_version_restart_that_carries_an_opening_passes_with_exactly_that_opening(origin):
    """2.1.346, attempt 1: the queue stage's probe was still open at the same-version restart, so the real restart
    carried its index as its opening, and the check compared its arguments with a bare resume: 'launch check:
    arguments'. The expected arguments are the adapter's resume built with the opening the restart planned."""
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        other_order(seat)
        restart(seat)
        saved = seat.launched()
        resume, opening = seat.planned_launch
        assert resume == saved.resume is not None and opening is not None and saved.argv[-1] == opening
        collector.started(seat, collector.baseline, resumed=True)  # refused 'launch check: arguments' before the mend
        from dataclasses import replace
        altered = replace(saved, argv=[*saved.argv[:-1], opening + ' '])  # the same launch, one byte off its plan
        seat.launched = lambda: altered
        with pytest.raises(qualification.LaunchFailed) as failed:
            collector.started(seat, collector.baseline, resumed=True)
        assert failed.value.cause == qualification.CAUSE_ARGUMENTS


def test_the_restart_stage_settles_exactly_its_own_probes_and_resumes_bare(origin):
    from quarterdeck import post
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        collector.ship_message('first')
        collector.ship_message('second')
        assert len(collector.probes) == 2
        store = post.Store(seat.ship.runtime)
        assert {m.id for m in store.open_for(seat.name)} == set(collector.probes)
        with pytest.raises(qualification.Stop, match=qualification.UNRESERVED_OPENING):
            collector.require_no_opening()  # open probes would be its opening
        collector.settle_probes()
        collector.settle_probes()  # once each
        store = post.Store(seat.ship.runtime)
        assert store.open_for(seat.name) == [] and collector.settled == collector.probes
        reports = [m for m in store.all() if m.kind == 'report' and m.sender == seat.name]
        assert sorted(m.re for m in reports) == sorted(collector.probes)
        collector.require_no_opening()
        before = seat.launched()
        restart(seat, qualification.no_opening)
        saved = seat.launched()
        assert seat.planned_launch == (saved.resume, None) and saved.pid != before.pid
        assert saved.argv[-2:] == ['--resume', saved.resume]  # a bare resume: nothing after its own arguments
        collector.started(seat, collector.baseline, resumed=True)


def test_another_open_message_stops_the_restart_stage_before_it_types_or_launches(origin):
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        collector.ship_message('first')
        other = other_order(seat)
        before = seat.launched()
        typed = []
        collector.press_input = lambda ticket: typed.append(ticket)
        collector.stage_wait = lambda *a, **k: typed.append('wait')
        with pytest.raises(qualification.Stop, match=qualification.UNRESERVED_OPENING):
            next(collector.restart(None))
        assert typed == [] and seat.launched() == before  # nothing typed, waited on or launched
        from quarterdeck import post
        assert [m.id for m in post.Store(seat.ship.runtime).open_for(seat.name)] == [other.id]  # only probes settle


def test_an_opening_planned_after_the_preview_stops_the_launch_before_its_window(origin):
    """The preview passed, then a message arrived: the seat's own final plan meets the guard before any window opens,
    so the program never receives an input no ticket reserved."""
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        collector.require_no_opening()
        before = seat.launched()
        other_order(seat)  # after the preview
        with pytest.raises(qualification.Stop, match=qualification.UNRESERVED_OPENING):
            restart(seat, qualification.no_opening)
        assert seat.planned_launch is None and seat.opening_guard is None
        after = seat.launched()
        assert after is None or after.pid == before.pid  # no launch of the planned opening was recorded
    # The usage reading before teardown still sees the stopped seat's record. The stand-in's one bare row proves no
    # spend, so the reading is incomplete (spend_unmeasured); what matters here is that it found and read the record.
    from quarterdeck.harness import claude_qualification_usage as meter
    root = collector.usage['root']
    assert meter.valid(collector.usage) and root['records'] >= 1
    assert root['missing_records'] == root['unreadable_records'] == 0


def test_the_expected_opening_is_the_file_fallback_the_launch_finally_planned(origin, monkeypatch):
    """When the inline index would not fit, the seat plans again with files; the check expects that final opening,
    which no preview or argv reading supplies."""
    from quarterdeck import seat as seatmod
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        other_order(seat)
        inline = seat.first_message(resume_id=seat.launched().argv[2])[0]
        misfit, calls = seatmod.carriagemod.misfit, []

        def first_misfits(words, env):
            calls.append(1)
            return 'stand-in: inline too long' if len(calls) == 1 else misfit(words, env)

        monkeypatch.setattr(seatmod.carriagemod, 'misfit', first_misfits)
        restart(seat)
        saved = seat.launched()
        resume, opening = seat.planned_launch
        assert len(calls) == 1 and resume == saved.resume and opening is not None
        assert opening != inline and saved.argv[-1] == opening  # the files' opening, not the inline one
        collector.started(seat, collector.baseline, resumed=True)


def test_the_restart_stage_with_only_its_probes_open_passes_its_preview_and_reaches_its_waits(origin):
    ship = origin()
    candidate, body = candidate_of(ship)
    with opened(ship, candidate, body) as collector:
        seat = baseline_started(collector)
        collector.ship_message('first')
        reached = []
        collector.stage_wait = lambda ticket, name, *a, **k: reached.append(name)  # each wait expires at once
        with pytest.raises(qualification.Stop, match=collector_module.RESTART_COMPOSER_UNPROVED):
            next(collector.restart(None))
        assert reached == ['composer'] and collector.settled == collector.probes
