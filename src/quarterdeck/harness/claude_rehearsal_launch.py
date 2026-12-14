"""One fresh local Claude seat in an already leased daily copy. No delivery or qualification collector."""

from dataclasses import replace
from datetime import UTC, datetime
import os
import secrets
import shutil
import time

from .. import daily_live, disposable_lease, durable, release_rehearsal as rr, ship
from ..door import Door
from ..seat import temporary_seat
from . import claude_qualification as qualification, claude_qualification_evidence as evidence
from . import claude_qualification_seat as launches, claude_qualification_usage as usage
from . import claude_rehearsal_identity as identity, claude_release as releases, rehearsal_jail
from .claude import ClaudeHarness
from .claude_rehearsal_identity import require, subscription

PROGRAM = 'claude'
CASES = ('fresh-pin', 'idle-composer')
SIZE = (120, 50)
READY_SECONDS = 60


def signed_in(origin, name):
    from .. import credential
    pool = subscription(origin)
    if pool.name != name or daily_live.wall_reason(origin, PROGRAM, datetime.now(UTC)) is not None:
        return 'unavailable'
    source = credential.pool_file(pool)
    if source is None:
        return 'unknown'
    return credential.sign_in_status(pool, source, datetime.now(UTC))


def stage(origin, copied, bundle, candidate):
    """The leased copy already has the stable artifact. Only the candidate needs a new flat pin."""
    stable = origin.program_pins[PROGRAM].for_ship(copied.folder)
    require(copied.program_pins.get(PROGRAM) == stable and PROGRAM not in copied.program_candidates,
            'the disposable baseline differs')
    stable.verified()
    selected = replace(stable, admission_sha256=None)
    if bundle.digest == candidate.sha256:
        target = copied.runtime / 'programs' / f'claude-{candidate.version}'
        with releases.verified_executable(origin.runtime, candidate) as source, target.open('xb') as out:
            shutil.copyfileobj(source, out)
            os.fchmod(out.fileno(), 0o500)
        selected = ship.ProgramPin(PROGRAM, target, candidate.sha256)
    require(selected.sha256 == bundle.digest and releases._active_version(selected) == bundle.version,
            'the selected release differs')
    selected.verified()
    declaration = copied.file.read_text()
    for key, value in (('admission_sha256', ship.REMOVED), ('path', str(selected.path.relative_to(copied.folder))),
                       ('sha256', selected.sha256)):
        declaration = ship.edit(declaration, 'programs.claude', key, value)
    durable.replace_file(copied.file, declaration)
    copied = ship.load(copied.folder)
    require(copied.program_pins.get(PROGRAM) == selected, 'the disposable release did not reload')
    return copied, selected, identity.entry(selected)


def no_work(home):
    """No transcript is needed for a cold start. Any root or child file needs review, even a partial one."""
    require(home.is_dir(), 'the private home is unavailable')
    try:
        (home / 'projects').lstat()
    except FileNotFoundError:
        return
    require(not list(usage._inventory(home)), 'unexpected or unproved work in the private home')


def launch_record(seat, pin, version, pool):
    saved = seat.launched()
    require(saved is not None and saved.pool == pool and saved.harness == PROGRAM and saved.version == version
            and saved.start and saved.resume is None and not saved.answered and not saved.records_before
            and seat.planned_launch == (None, None) and not seat.spec.remote_control
            and seat.ship.program_pins[PROGRAM] == pin, 'the recorded launch is not the fresh local pin')
    brief = seat.ship.runtime / 'brief' / f'{seat.name}.md'
    expected = seat.harness.launch(seat.adapter_spec(), seat.pool, seat.home, brief, None, None)
    argv, session = launches.launched_argv(seat, saved, expected)
    require(session and saved.argv == argv and argv[0] == str(pin.path)
            and '--remote-control' not in argv and '--resume' not in argv, 'the recorded command differs')
    return saved


def owned(seat, saved, pane, server, tracked):
    pid, start = server
    require(seat.tmux.server_pid() == pid and rr.process_state(pid, start) == 'alive',
            'the private server changed')
    children = rr.descendants(pid)
    tracked.update(children)
    require(pane is not None and not pane.dead and (pane.id, pane.pid) == (saved.pane, saved.pid)
            and (pane.width, pane.height) == SIZE and children.get(saved.pid) == saved.start
            and seat.launched() == saved, 'the launch, pane or geometry changed')


def observe(seat, pin, entry, server, tracked, gate, reading, deadline):
    """Use the very same captured pane for the native predicate and the door's open reading."""
    saved = launch_record(seat, pin, gate.bundle.version, gate.rehearsal.pool.name)
    door = Door(seat)

    def running():
        return rehearsal_jail.ran_executables([saved.pid], pin.path, entry.sha256, entry.file_id)

    while time.monotonic() < deadline:
        owned(seat, saved, seat.pane(), server, tracked)
        screen = door.screen()
        if screen is not None:
            pane = door.captured_pane
            owned(seat, saved, pane, server, tracked)
            require(screen.interruption is None and screen.unknown is None and 'Not logged in' not in screen.text
                    and not screen.queued and screen.working is not True and not screen.box,
                    'the fresh seat showed a question, input or activity')
            frame = dict(pane=pane.id, pid=pane.pid, width=pane.width, height=pane.height, text=door.captured_text)
            if evidence._ready(vars(saved), frame) and door.reading(screen).open:
                require(running() == [entry.sha256], 'the running executable differs')
                gate.admit([pin.sha256])
                owned(seat, saved, seat.pane(), server, tracked)
                require(identity.entry(pin) == entry and running() == [entry.sha256],
                        'the running pin changed')
                owned(seat, saved, seat.pane(), server, tracked)
                no_work(seat.home)
                require(time.monotonic() < deadline, 'the readiness deadline passed')
                reading.update(ran=[pin.sha256], executable_sha256=entry.sha256, width=pane.width, height=pane.height)
                return
        time.sleep(0.2)
    raise rr.Refused('the readiness deadline passed')


def exercise(adapter, bundle, reading, *, tracked, sockets, guard, gate, servers):
    """The leased runner owns scratch teardown, including renewal settlement, even if this callback fails."""
    cases = reading['cases'] = {name: dict(verdict='not-reached') for name in CASES}

    def run(copied, tmux, qd, env):
        guard(copied)
        require(tmux.socket and env.get('QD_TMUX_SOCKET') == tmux.socket and not disposable_lease.refusal(copied),
                'the disposable server is not leased')
        sockets.append(tmux.socket)
        pid = tmux.server_pid()
        registered = servers(copied)
        registered.started(tmux.socket, pid)
        server = pid, rr._start_time(pid)
        require(server[1] is not None, 'the private server could not be identified')
        tracked.update(rr.descendants(pid))
        try:
            instance = identity.disposable(copied, qd, adapter.installation)
            require(instance not in adapter.copies.values(), 'the disposable instance was reused')
            selected = subscription(copied)
            require(replace(selected, config_dir=adapter.pool.config_dir) == adapter.pool,
                    'the staged subscription differs')
            copied, pin, entry = stage(adapter.origin, copied, bundle, adapter.candidate)
            require(entry.sha256 == adapter.identities[bundle.digest]['executable_sha256'],
                    'the private executable differs from its origin')

            def recheck():
                current = ship.load(copied.folder)
                require(not disposable_lease.refusal(current) and tmux.socket == env.get('QD_TMUX_SOCKET')
                        and tmux.server_pid() == pid and rr.process_state(*server) == 'alive'
                        and identity.disposable(current, qd, adapter.installation) == instance
                        and subscription(current) == selected and current.program_pins.get(PROGRAM) == pin
                        and PROGRAM not in current.program_candidates and identity.entry(pin) == entry,
                        'the leased rehearsal copy changed')

            pool = adapter.pool.name
            require(subscription(copied) == selected, 'the selected subscription changed on reload')
            require(signed_in(copied, pool) in ('valid', 'renewable'), 'the disposable subscription is unavailable')
            token = secrets.token_hex(4)
            spec = ship.SeatSpec(f'release-check-{token}', f'qd-release-check-{token}', 'worker', PROGRAM,
                                 (pool,), cwd=copied.workspace, remote_control=False)
            with temporary_seat(copied, tmux, spec, [], 'release rehearsal') as seat:
                tmux.run('set-option', '-t', f'={spec.session}:', 'default-size', '120x50')
                require(seat.first_message() == (None, []), 'the launch would carry an opening')
                require(seat.pool == selected, 'the temporary seat selected another subscription')
                recheck()
                adapter.before_launch(gate)
                registered.started(tmux.socket, tmux.server_pid())
                started = time.monotonic()
                with adapter.budget.readiness(started + READY_SECONDS):
                    seat._startup_input_bytes = 0
                    with qualification.no_opening(seat):
                        seat.up(resume=False)
                    observe(seat, pin, entry, server, tracked, gate, reading, started + READY_SECONDS)
                reading['ready_ms'] = int((time.monotonic() - started) * 1000)
                # Stop the writer before the last inventory, while the temporary seat still owns its home.
                seat.down()
                require(seat.launched() is None, 'the local seat did not finish retiring')
                no_work(seat.home)
                reading.update(record='absent-unmeasured', inputs=0)
            recheck()
            registered.started(tmux.socket, pid)
            adapter.copies[gate.side] = instance
            reading['copy'] = identity.copy_proof(adapter.installation, instance)
            for name in CASES:
                cases[name] = dict(verdict='passed')
        except Exception as error:
            reading['held'] = str(error) if isinstance(error, rr.Refused) else 'the private launch was not proved'
            raise
        finally:
            if rr.process_state(*server) == 'alive':
                tracked.update(rr.descendants(pid))
    return run
