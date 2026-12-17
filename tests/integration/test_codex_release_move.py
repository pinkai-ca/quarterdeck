"""A public release move using two generated native executables and one Codex rollout."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from quarterdeck import (cli, idle, launch_stages, program_bundle, program_rollout, provenance, release_qualification,
                         service, ship)
from quarterdeck import seat as seat_module
from quarterdeck.harness import codex_cases, codex_release, codex_rollout, resume_target
from quarterdeck.release_discovery import write_state
from quarterdeck.seat import Seat, process_alive
from .waiting import wait_for


TARGET = 'x86_64-unknown-linux-musl'
MODEL = 'generated-model'
EFFORT = 'high'
PROOF = 'generated-pair'
SOURCE = r'''
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static void turn(int fd, const char *time, const char *id) {
    dprintf(fd, "{\"timestamp\":\"%s\",\"type\":\"event_msg\",\"payload\":"
                "{\"type\":\"task_started\",\"turn_id\":\"%s\"}}\n", time, id);
    dprintf(fd, "{\"timestamp\":\"%s\",\"type\":\"response_item\",\"payload\":"
                "{\"type\":\"message\",\"role\":\"user\",\"content\":"
                "[{\"type\":\"input_text\",\"text\":\"Generated turn\"}]}}\n", time);
    dprintf(fd, "{\"timestamp\":\"%s\",\"type\":\"event_msg\",\"payload\":"
                "{\"type\":\"task_complete\",\"turn_id\":\"%s\"}}\n", time, id);
}

static void timestamp(char *stamp, size_t size) {
    struct timespec now;
    struct tm utc;
    clock_gettime(CLOCK_REALTIME, &now);
    gmtime_r(&now.tv_sec, &utc);
    size_t end = strftime(stamp, size, "%Y-%m-%dT%H:%M:%S", &utc);
    snprintf(stamp + end, size - end, ".%09ldZ", now.tv_nsec);
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts("codex-cli " VERSION);
        return 0;
    }
    const char *home = getenv("CODEX_HOME");
    const char *resume = NULL;
    const char *model = NULL;
    const char *effort = NULL;
    const char *id = !strcmp(getenv("QD_SEAT"), "other") ? OTHER_SESSION : WORKER_SESSION;
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "-c") && i + 1 < argc) {
            const char *config = argv[++i];
            if (!strncmp(config, "model_reasoning_effort=", 23))
                effort = config + 23;
        } else if (!strcmp(argv[i], "-m") && i + 1 < argc) {
            model = argv[++i];
        } else if (!strcmp(argv[i], "resume") && i + 1 < argc) {
            resume = argv[++i];
            break;
        }
    }
    if (!home || !model || !effort || strcmp(effort, "\"high\"") || (resume && strcmp(resume, id)))
        return 2;
    char path[4096];
    const char *directories[] = {"sessions", "sessions/2026", "sessions/2026/01", "sessions/2026/01/01"};
    for (int i = 0; i < 4; ++i) {
        snprintf(path, sizeof(path), "%s/%s", home, directories[i]);
        mkdir(path, 0700);
    }
    snprintf(path, sizeof(path), "%s/sessions/2026/01/01/rollout-generated-%s.jsonl", home, id);
    int fd = open(path, O_WRONLY | O_APPEND | (resume ? 0 : O_CREAT | O_EXCL), 0600);
    if (fd < 0)
        return 3;
    char stamp[64];
    if (!resume) {
        timestamp(stamp, sizeof(stamp));
        dprintf(fd, "{\"timestamp\":\"%s\",\"type\":\"session_meta\",\"payload\":"
                    "{\"id\":\"%s\",\"cli_version\":\"" VERSION "\"}}\n", stamp, id);
        turn(fd, stamp, "initial");
    }
    printf("› Ask Codex to do anything\n  %s high · generated workspace\n", model);
    fflush(stdout);
    char line[256];
    while (fgets(line, sizeof(line), stdin)) {
        timestamp(stamp, sizeof(stamp));
        turn(fd, stamp, "continued");
        printf("› Ask Codex to do anything\n  %s high · generated workspace\n", model);
        fflush(stdout);
    }
    return 0;
}
'''


def bundle(folder, version, sessions):
    programs = folder / 'runtime' / 'programs'
    programs.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = programs / f'build-{version}'
    staged.mkdir(mode=0o700)
    entry = staged / codex_release.ENTRY
    entry.parent.mkdir(mode=0o700)
    definitions = {'VERSION': version, 'WORKER_SESSION': sessions[0], 'OTHER_SESSION': sessions[1]}
    flags = [f'-D{name}="{value}"' for name, value in definitions.items()]
    subprocess.run(['cc', '-x', 'c', *flags, '-o', entry, '-'], input=SOURCE, text=True, check=True,
                   capture_output=True)
    entry.chmod(0o500)
    digest = program_bundle.bundle_digest(staged, codex_release.ENTRY)
    published = staged.with_name(codex_release.bundle_name(version, TARGET, digest))
    staged.rename(published)
    return f'{published.name}/{codex_release.ENTRY}', digest


def proof_file(folder, name, value):
    raw = (json.dumps(value, sort_keys=True) + '\n').encode()
    path = folder / name
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def prepare_evidence(origin, *, invalid=False):
    """Generated retained observations. The service still verifies each actual launch independently."""
    session = str(uuid4())
    stable = origin.program_pins['codex']
    candidate = origin.program_candidates['codex']
    artifacts = {side: program_rollout._binding(pin) for side, pin in (('stable', stable), ('candidate', candidate))}
    contract = codex_cases.contract()
    release = release_qualification.Release
    stable_release = release('codex', codex_release.PUBLISHER, codex_rollout.STABLE, TARGET,
                             stable.sha256, stable.sha256, contract, 'subscription')
    candidate_release = release('codex', codex_release.PUBLISHER, codex_rollout.CANDIDATE, TARGET,
                                'd' * 64, candidate.sha256, contract, 'subscription')
    releases = {'stable': asdict(stable_release), 'candidate': asdict(candidate_release)}
    cases = {case: {'sha256': hashlib.sha256(case.encode()).hexdigest(), 'bytes': len(case)}
             for case in codex_cases.CASES}
    key = release_qualification._fixed_key(candidate_release)
    with release_qualification._campaign(origin.runtime, candidate_release, key, create=True, fixed=True) as fixed:
        state = release_qualification.State(asdict(candidate_release), list(codex_cases.CASES),
                                            result='passed', measurement_contract=contract, cases=cases)
        write_state(fixed.path, state)
    root = origin.runtime / 'program-releases' / 'codex'
    folder = root / 'witnesses' / 'generated'
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    pairs = root / 'pairs'
    pairs.mkdir(mode=0o700, exist_ok=True)

    def observation(side, pid, size, *, file=(9, 8)):
        return dict(launch=dict(at=(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=pid)).isoformat(),
                                pane=f'%{pid}', pid=pid, start=str(pid), version=releases[side]['version'],
                                artifact=artifacts[side], resume=None if pid == 100 else session),
                    target=dict(id=session, record='/generated/disposable/rollout.jsonl'),
                    history=dict(digest=hashlib.sha256(str(size).encode()).hexdigest(), span=[size], file=list(file)),
                    process=dict(pid=pid, start=str(pid), artifact=artifacts[side], writer=list(file)),
                    selection=dict(model=MODEL, effort=EFFORT))

    first = observation('stable', 100, 100)
    to_candidate = observation('candidate', 101, 100)
    candidate_turn = observation('candidate', 101, 200)
    to_stable = observation('stable', 102, 200, file=(9, 7) if invalid else (9, 8))
    stable_turn = observation('stable', 102, 300)
    envelope = dict(format=1, witness='generated', scope=dict(
        program='codex', artifacts=artifacts, releases=releases, route='subscription',
        provider_route=provenance.provider_route(origin.pool('membership')),
        verifier_contract=codex_rollout.witness_contract()))
    legs = {}
    for direction, source, dest, before, after in (
            ('stable-to-candidate', 'stable', 'candidate', first, to_candidate),
            ('candidate-to-stable', 'candidate', 'stable', candidate_turn, to_stable)):
        legs[direction] = proof_file(folder, f'{direction}.json', {
            **envelope, 'result': 'proved', 'direction': direction,
            'from': artifacts[source], 'to': artifacts[dest], 'evidence': dict(before=before, after=after)})
    positive = {}
    for side, before, after in (('candidate', to_candidate, candidate_turn), ('stable', to_stable, stable_turn)):
        order = f'ord-generated-{side}'
        turn = dict(before=before, after=after, prefix=before['history'], order=order, delivered=order, closed=order,
                    attributed=order, acceptances=1)
        positive[side] = proof_file(folder, f'{side}-positive.json', {
            **envelope, 'artifact': artifacts[side], 'cases': {'continued-turn': {'result': 'proved', 'evidence': turn}}})
    digest = proof_file(folder, 'receipt.json', dict(**envelope, result='complete', legs=legs, positive=positive))
    proof_file(pairs, f'{PROOF}.json', dict(format=1, program='codex', artifacts=artifacts, cases=legs,
                                           qualification={
                                               'stable': dict(release=releases['stable'], campaign='installed-baseline'),
                                               'candidate': dict(release=releases['candidate'], campaign='codex-release'),
                                           }, witness=dict(id='generated', receipt=digest)))


@pytest.fixture
def sessions():
    return str(uuid4()), str(uuid4())


@pytest.fixture
def origin(tmp_path, tmux, monkeypatch, sessions):
    stable, candidate = (bundle(tmp_path, version, sessions)
                         for version in (codex_rollout.STABLE, codex_rollout.CANDIDATE))
    declaration = tmp_path / 'ship.toml'
    declaration.write_text(f"""
[ship]
name = "generated"
code = "checkout"
tick = 0.1
[programs.codex]
path = "runtime/programs/{stable[0]}"
sha256 = "{stable[1]}"
[programs.codex.candidate]
path = "runtime/programs/{candidate[0]}"
sha256 = "{candidate[1]}"
[pools.membership]
provider = "openai"
config_dir = "generated-empty-account"
[sessions.crew]
[seats.worker]
session = "crew"
harness = "codex"
pool = "membership"
model = "{MODEL}"
effort = "{EFFORT}"
[seats.other]
session = "crew"
harness = "codex"
pool = "membership"
model = "{MODEL}"
effort = "{EFFORT}"
""")
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(tmp_path))
    monkeypatch.delenv('QD_SEAT', raising=False)
    tmux.new_session('bootstrap')
    tmux.kill_session('bootstrap')
    loaded = ship.load(tmp_path)
    try:
        yield loaded
    finally:
        service.stop(loaded.runtime)


def exec_seen(seat, launch, pin):
    """The event a launch's executable is checked at: its pane's process, the same pid and start, has left its launch
    stages (launch.sh's shell, the start gate, env) by its program's own exec. Each look is one reading, classified
    against the pin and the stages together; it is waited for, never assumed, and the identity is checked again once it
    is seen. The caller then asserts the executable once."""
    expected = program_rollout._file_identity(pin.path)
    stages = program_rollout.recorded_stages(seat, launch)  # the launch's own route, never this process's guesses
    wait_for(lambda: program_rollout.launch_stage(launch.pid, expected, stages) != 'stage', 30)
    assert process_alive(launch.pid, launch.start) and seat.launched() == launch


def exact_launch(seat, pin, resume):
    """The launch on file runs the pin's executable, proved at its program's own exec, with its resume and settings."""
    launch = seat.launched()
    assert launch.release_artifact == program_rollout._binding(pin)
    exec_seen(seat, launch, pin)
    assert os.path.samefile(f'/proc/{launch.pid}/exe', pin.path)
    assert launch.resume == resume
    assert codex_rollout.launch_selection(launch) == dict(model=MODEL, effort=EFFORT)
    return launch


ENV_SHIM = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static void mark(const char *path) {
    FILE *file = fopen(path, "w");
    if (file) {
        fprintf(file, "%d\n", (int)getpid());
        fclose(file);
    }
}

int main(int argc, char **argv) {
    if (access(HOLD, F_OK) == 0) {  /* held: waits here, as the one env stage, after the gate's go */
        mark(ENTERED);
        struct timespec pause = {0, 10000000};
        for (int i = 0; access(HOLD, F_OK) == 0 && i < 6000; ++i)
            nanosleep(&pause, NULL);
        if (access(HOLD, F_OK) == 0)
            mark(TIMED_OUT);
    }
    int i = 1;  /* then env's own work, as the launch's words ask it: -u NAME, NAME=VALUE, the program */
    for (; i < argc; ++i) {
        if (!strcmp(argv[i], "-u") && i + 1 < argc) {
            unsetenv(argv[++i]);
        } else if (argv[i][0] != '-' && strchr(argv[i], '=')) {
            putenv(argv[i]);
        } else {
            break;
        }
    }
    if (i >= argc)
        return 125;
    execvp(argv[i], argv + i);
    return 127;
}
"""


@pytest.fixture
def gate_shim(tmp_path_factory):
    """A test-only env, compiled here. held_gate makes it the env each launch's gate execs, by the launch's own first
    word, never by this reading process's PATH. A start gate execs ``env`` by its pane's PATH after its
    'go'; while the hold file exists this env writes its pid to 'entered' and waits (60 s at most, then 'timed-out'),
    then does env's work and execs the program: one stage, not a script that execs a second env."""
    folder = tmp_path_factory.mktemp('gate-shim')
    names = {name: str(folder / name).replace('\\', '\\\\').replace('"', '\\"')
             for name in ('hold', 'entered', 'timed-out')}
    flags = [f'-DHOLD="{names["hold"]}"', f'-DENTERED="{names["entered"]}"', f'-DTIMED_OUT="{names["timed-out"]}"']
    subprocess.run(['cc', '-x', 'c', *flags, '-o', folder / 'env', '-'], input=ENV_SHIM, text=True, check=True,
                   capture_output=True)
    return SimpleNamespace(folder=folder, identity=program_rollout._file_identity(folder / 'env'))


@contextmanager
def held_gate(monkeypatch, shim, *, release_at_stage=True):
    """Every start in this block waits in the shim, after its gate's 'go' and before its program's exec: each launch's
    gate execs the shim by the launch's own first word, while this reading process's PATH stays its own, so that the
    pane's env is never the reader's, in-process moves included. With ``release_at_stage`` it is released by one
    event alone: a waiting check's reading of the shim's own identity for the very process the shim says entered it,
    entry confirmed before the reading, while it is still held. The waiting checks are the service's (executed with a
    wait) and the test's own (exec_seen). Leaving the block releases it in any case; a timed-out shim never counts."""
    hold, entered, timed_out = shim.folder / 'hold', shim.folder / 'entered', shim.folder / 'timed-out'
    gate = SimpleNamespace(released=[], readings=[], in_shim=[], entered=lambda: _pid(entered),
                           timed_out=lambda: _pid(timed_out))
    waiting = [False]
    original_identity, original_executed, original_seen = (program_rollout._file_identity, program_rollout.executed,
                                                           exec_seen)
    original_words = seat_module.launch_words

    def launch_words(*args, **kwargs):
        # The launch's own first word, the env its gate execs, names the shim by its path. Measured: a window's PATH,
        # even its own -e, is reset by the login shell tmux runs the command through, so no PATH can carry it.
        words = original_words(*args, **kwargs)
        assert words[0] == 'env'
        return [str(shim.folder / 'env'), *words[1:]]

    def identity(path):
        text = str(path)
        pid = int(text.split('/')[2]) if text.startswith('/proc/') and text.endswith('/exe') else None
        inside = (pid is not None and waiting[0] and hold.exists() and _pid(entered) == pid
                  and _pid(timed_out) is None)
        found = original_identity(path)
        if pid is not None:
            gate.readings.append(pid)
        if inside and found == shim.identity:
            gate.in_shim.append(pid)
            if release_at_stage:
                hold.unlink()  # this reading saw the shim's own process in its stage, while it was still held
                gate.released.append(pid)
        return found

    def executed(launch, pin, *, seat=None, wait=False):
        waiting[0] = wait
        try:
            return original_executed(launch, pin, seat=seat, wait=wait)
        finally:
            waiting[0] = False

    def seen(seat, launch, pin):
        waiting[0] = True
        try:
            return original_seen(seat, launch, pin)
        finally:
            waiting[0] = False

    for stale in (entered, timed_out):
        stale.unlink(missing_ok=True)
    hold.write_text('held\n')
    try:
        with monkeypatch.context() as patch:
            patch.setattr(seat_module, 'launch_words', launch_words)  # the launch's own env word: never this PATH
            patch.setattr(program_rollout, '_file_identity', identity)
            patch.setattr(program_rollout, 'executed', executed)
            patch.setitem(globals(), 'exec_seen', seen)
            yield gate
    finally:
        hold.unlink(missing_ok=True)


def _pid(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return None


def command(capsys, *argv, code=0):
    result = cli.main(list(argv))
    out = capsys.readouterr()
    assert result == code, (out.out, out.err)
    return out.out + out.err


@pytest.mark.usefixtures('synthetic_disk_room')
def test_one_codex_conversation_moves_and_returns_with_the_second_seat_stable(origin, tmux, capsys, sessions):
    def worker(name='worker'):
        return Seat(origin, origin.seat(name), tmux)

    def at_rest(seat):
        state, hold = idle.reading(seat)
        return state if hold is None and state is not None else None

    stable = origin.program_pins['codex']
    candidate = origin.program_candidates['codex']
    declaration = origin.file.read_bytes()
    command(capsys, 'up', 'worker')
    wait_for(lambda: at_rest(worker()))
    first = exact_launch(worker(), stable, None)
    record = worker().record()
    session = sessions[0]
    target = resume_target.Target(session, record)
    original = codex_rollout.history(target)
    assert codex_rollout.opened_record(first, target)

    prepare_evidence(origin, invalid=True)
    refused = command(capsys, 'release-move', 'worker', 'candidate', PROOF, code=2)
    assert 'adapter could not prove the retained native witness' in refused
    assert worker().launched() == first

    prepare_evidence(origin)
    assert 'manual release move' in command(capsys, 'release-move', 'worker', 'candidate', PROOF, '--canary', code=2)
    assert 'continued its conversation on the candidate' in command(capsys, 'release-move', 'worker', 'candidate', PROOF)
    moved = exact_launch(worker(), candidate, session)
    assert not process_alive(first.pid, first.start)
    assert codex_rollout.history(target) == original
    assert worker().record() == record and codex_rollout.opened_record(moved, target)
    assert program_rollout.selected_pin(origin, 'codex', 'worker') == candidate

    command(capsys, 'up', 'other')
    other = exact_launch(worker('other'), stable, None)
    assert 'return the seat on candidate' in command(capsys, 'release-move', 'other', 'candidate', PROOF, code=2)
    assert 'candidate selected by release move' in command(capsys, 'status')
    assert worker('other').launched() == other

    command(capsys, 'down', 'worker')
    command(capsys, 'up', 'worker')
    relaunched = exact_launch(worker(), candidate, session)
    assert not process_alive(moved.pid, moved.start)
    tmux.keys(relaunched.pane, 'Enter')

    def completed_append():
        try:
            found = codex_rollout.history(target)
        except ValueError:
            return None  # wait for a complete append
        return found if found != original and at_rest(worker()) else None

    extended = wait_for(completed_append)
    assert codex_rollout.history(target, prefix=original['span']) == original

    assert 'continued its conversation on the stable' in command(capsys, 'release-move', 'worker', 'stable', PROOF)
    returned = exact_launch(worker(), stable, session)
    assert not process_alive(relaunched.pid, relaunched.start)
    assert worker('other').launched() == other
    assert worker().record() == record and codex_rollout.opened_record(returned, target)
    assert codex_rollout.history(target) == extended
    assert program_rollout.selected_pin(origin, 'codex', 'worker') == stable
    assert origin.file.read_bytes() == declaration


def in_process_move(origin, tmux, side):
    """The service's own answer to a release move, in this process (as tests/unit/test_program_rollout.py answers it),
    so that its destination start, and its waiting check, are this process's own. No service runs beside it."""
    answering = service.Service(origin, tmux)
    answering.request_path = Path(f'generated-release-move-{side}.json')
    return answering.answer(dict(kind='release-move', seat='worker', side=side, proof=PROOF, canary=False, after=None))


def started_in_process(origin, tmux):
    seat = Seat(origin, origin.seat('worker'), tmux)
    seat.up()

    def at_rest():
        state, hold = idle.reading(seat)  # one reading per sample
        return state is not None and hold is None

    wait_for(at_rest, 30)
    return seat


@pytest.fixture(scope='module')
def copied_interpreter(tmp_path_factory):
    """A second interpreter file, a copy with its own inode, that only a launch's gate is written with."""
    folder = tmp_path_factory.mktemp('copied-interpreter') / 'venv'
    subprocess.run([sys.executable, '-m', 'venv', '--copies', '--without-pip', folder], check=True, capture_output=True)
    return folder / 'bin' / 'python'


class _GateInterpreter:
    """The seat module's view of sys alone, so that its launch script names the copied interpreter: this reading
    process's own sys.executable stays its own."""

    def __init__(self, executable):
        self.executable = str(executable)

    def __getattr__(self, name):
        return getattr(sys, name)


def diverges(seat, launch, shim, interpreter):
    """The launch's recorded route names its own gate interpreter and env, and none of this reading process's own."""
    recorded = launch_stages.load(seat, launch)
    reader = {program_rollout._file_identity(sys.executable), program_rollout._file_identity(
        program_rollout.os.path.realpath(subprocess.run(['sh', '-c', 'command -v env'], capture_output=True,
                                                        text=True, check=True).stdout.strip()))}
    assert recorded[program_rollout._file_identity(interpreter)] == 'gate'
    assert recorded[shim.identity] == 'env' and not reader & set(recorded), 'the launch is not the reader'


@pytest.mark.usefixtures('synthetic_disk_room')
def test_a_start_returns_before_its_program_execs_and_the_check_waits_for_that_exec(gate_shim, origin, tmux,
                                                                                    monkeypatch, copied_interpreter):
    stable = origin.program_pins['codex']
    seat = Seat(origin, origin.seat('worker'), tmux)
    with held_gate(monkeypatch, gate_shim) as gate:
        with monkeypatch.context() as patch:
            patch.setattr(seat_module, 'sys', _GateInterpreter(copied_interpreter))
            seat.up()
        launch = seat.launched()
        wait_for(lambda: gate.entered() == launch.pid, 30)  # its gate had its 'go' and waits in the shim
        diverges(seat, launch, gate_shim, copied_interpreter)
        stages = program_rollout.recorded_stages(seat, launch)
        assert program_rollout.launch_stage(launch.pid, None, stages) == 'stage'
        assert program_rollout.executed(launch, stable, seat=seat) == 'it still runs a launch stage, not its program'
        assert gate.released == []  # no wait was allowed, so it is still held
        assert program_rollout.executed(launch, stable, seat=seat, wait=True) is True
        assert gate.released == gate.in_shim == [launch.pid] and gate.timed_out() is None  # released, then proved
        assert program_rollout._launch(seat, stable, launch.version) == launch


@pytest.mark.usefixtures('synthetic_disk_room')
def test_the_test_helper_proves_a_start_at_its_program_exec(gate_shim, origin, tmux, monkeypatch):
    stable = origin.program_pins['codex']
    with held_gate(monkeypatch, gate_shim) as gate:
        seat = Seat(origin, origin.seat('worker'), tmux)
        seat.up()
        launch = seat.launched()
        wait_for(lambda: gate.entered() == launch.pid, 30)  # up returned while its gate waits in the shim
        assert exact_launch(seat, stable, None) == launch  # the helper the end-to-end test uses after up
        assert gate.released == gate.in_shim == [launch.pid] and gate.timed_out() is None  # it waited, then proved


@pytest.mark.usefixtures('synthetic_disk_room')
def test_a_running_program_that_is_not_the_pin_is_refused_at_once(origin, tmux, monkeypatch):
    seat = started_in_process(origin, tmux)
    launch = seat.launched()
    readings, original = [], program_rollout._file_identity
    monkeypatch.setattr(program_rollout, '_file_identity',
                        lambda path: readings.append(str(path)) or original(path))
    words = program_rollout.executed(launch, origin.program_candidates['codex'], seat=seat, wait=True)
    assert words.startswith('it runs another executable than the pin: ') and words.endswith('/bin/codex')
    exe = f'/proc/{launch.pid}/exe'
    assert readings.count(exe) == 2  # its one reading and the identity beside its path: refused, never waited out


@pytest.mark.usefixtures('synthetic_disk_room')
def test_a_move_whose_destination_has_not_exec_within_the_bound_is_held_unproved(gate_shim, origin, tmux,
                                                                                 monkeypatch):
    seat = started_in_process(origin, tmux)
    prepare_evidence(origin)
    with held_gate(monkeypatch, gate_shim, release_at_stage=False) as gate:
        # The bound is reached by program_rollout's own clock alone, and only after a waiting reading has seen the
        # destination in the shim: however busy the machine, the bound never passes while it is still the gate.
        clock = SimpleNamespace(monotonic=lambda: 0.0 if not gate.in_shim else 1e9, sleep=time.sleep)
        monkeypatch.setattr(program_rollout, 'time', clock)
        with pytest.raises(program_rollout.Held, match=r'launched executable identity is unproved '
                                                       r'\(its program did not start within 30 s\)'):
            in_process_move(origin, tmux, 'candidate')
        launch = seat.launched()
        assert gate.entered() == launch.pid and gate.in_shim == [launch.pid] and gate.released == []
        assert gate.timed_out() is None and launch.pid in gate.readings  # its own readings; the shim never timed out
        stages = program_rollout.recorded_stages(seat, launch)
        assert program_rollout.launch_stage(launch.pid, None, stages) == 'stage'  # it never ran the program


@pytest.mark.usefixtures('synthetic_disk_room')
def test_a_move_whose_destination_execs_late_continues_its_conversation(gate_shim, origin, tmux, monkeypatch,
                                                                        sessions, copied_interpreter):
    seat = started_in_process(origin, tmux)
    prepare_evidence(origin)
    candidate = origin.program_candidates['codex']
    with held_gate(monkeypatch, gate_shim) as gate:
        with monkeypatch.context() as patch:
            patch.setattr(seat_module, 'sys', _GateInterpreter(copied_interpreter))  # the destination's gate alone
            assert 'continued its conversation on the candidate' in in_process_move(origin, tmux, 'candidate')
    moved = seat.launched()
    diverges(seat, moved, gate_shim, copied_interpreter)
    assert moved.resume == sessions[0] and gate.entered() == moved.pid
    assert gate.released == gate.in_shim == [moved.pid] and gate.timed_out() is None  # waited, released by its reading
    assert os.path.samefile(f'/proc/{moved.pid}/exe', candidate.path)
