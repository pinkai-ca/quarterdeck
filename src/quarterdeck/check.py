"""qd check <harness>: prove the installed version of a program, live, on a throwaway seat.

The seat opens in a tmux session of its own, named for this run, in a home of its own under
the ship's runtime, on the ship's first pool for that provider. The contract probes run
once: launch, an open door, a message long enough to fold in any program's box, pasted and
matched as the program shows it, submitted and found in the record, and one task the check
can verify without reading prose: write a named file with a given line, and post a report
on the order. The file lives in that seat's own check folder. It is read without following
a link, and the row says only whether the regular file matched. When everything holds the
version is marked proven in the runtime. It spends
real tokens and runs only when asked. The explicit minimal mode keeps the same task, delivery and
record confirmation, omits the deliberate folding and human-session wake probes, and never marks the
full check proven.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import threading
import time
from dataclasses import asdict, dataclass, replace

from . import first_install, trusted_files, version_reading
from . import keyfile
from . import check_outcome, check_timeout, harness as harnesses, durable, human_wake, pending, post, providers, record_owner, sandbox, standing
from .door import Delivery, Door
from .drill import Check, wait_for
from .harness.base import _version_in_runtime, program_where, record_fingerprint
from .seat import (
    ProgramObservationChanged, Seat, collect_check_cleanup_notices, program_path, seat_program_path, temporary_seat,
)
from .ship import Pool, SeatSpec, Ship, ShipError
from . import ship as shipmod
from .tmux import Tmux, TmuxError

PATIENCE = 180.0


@dataclass(frozen=True)
class ProbeCheck(Check):
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class UsageCheck(ProbeCheck):
    stage: str


class Notice(Check):
    def __str__(self) -> str:
        return f'NOTE  {self.name} · {self.detail}'


class CleanupNotice(Notice):
    """A retained cleanup notice beside the check's proof."""


def account_question(door: Door) -> str | None:
    """Only an adapter's own descriptor supplies an account question classification."""
    screen = door.screen()
    if screen is None or screen.interruption is None:
        return None
    return check_timeout.account_reason(door.harness, screen)


def ready_for_probe(seat: Seat, door: Door) -> bool:
    """Unknown activity is never ready; an opening prompt's own turn must finish."""
    opened = door.reading()
    if not opened.open:
        screen = door.screen()
        if screen is not None and screen.interruption is not None and screen.interruption.click is not None:
            door.clear_known(screen)  # the account holder's question the orders answer, through the door, once
        return False
    if opened.working is None:
        return False
    if not seat.harness.opening_prompt_turn:
        return True
    record = seat.record()
    if record is None or opened.working is not False:
        return False
    try:
        state = seat.harness.state(record)
    except OSError:
        return False
    return state.turns is not None and state.turns >= 1 and state.turn_open is False and not state.queued


class CheckInterrupted(KeyboardInterrupt):
    """A signal that ends qd check, raised where the check stands, so its throwaway seat is taken down."""


@contextmanager
def interruptible():
    """TERM and HUP end qd check as Ctrl-C does: by an exception, so the throwaway seat's teardown runs.

    Killed outright (KILL), nothing in the process runs: the seat it leaves is named in the status line
    until qd down takes it down."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupted(signum, frame):
        raise CheckInterrupted(f"qd check interrupted by {signal.Signals(signum).name}")
    previous = {number: signal.signal(number, interrupted) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def check(ship: Ship, name: str, tmux: Tmux, *, model: str | None = None,
          minimal: bool = False) -> list[Check]:
    if model is not None and not model.strip():
        raise ShipError("check --model requires a nonempty model identifier")
    from . import disposable_lease, pool_fence
    pool_fence.require(ship, "qd check")  # before its seat, usage read or outcome
    disposable_lease.admit(ship, "qd check")
    runtime = ship.runtime / 'minimal-checks' if minimal else ship.runtime
    harness = harnesses.get(name)
    if lent(ship, harness):
        return [Notice(name, True, LENT)]  # no attempt, so leave the previous outcome alone
    check_outcome.publish(runtime, name, check_outcome.event('unknown', reason='incomplete'))
    version = None
    cleanup_notices: list[str] = []
    try:
        with interruptible(), collect_check_cleanup_notices(cleanup_notices):
            checks, version = (_check(ship, name, tmux, harness, model, minimal=True)
                               if minimal else _check(ship, name, tmux, harness, model))
    except BaseException as error:
        for notice in cleanup_notices:
            error.add_note(str(CleanupNotice('check seat cleanup', True, notice)))
        interrupted = isinstance(error, (KeyboardInterrupt, SystemExit))
        reason = 'interrupted' if interrupted else 'unclassified'
        check_outcome.publish(runtime, name, check_outcome.event('unknown', version, reason),
                              classification=None if interrupted else 'exception')
        raise
    if any(isinstance(c, Notice) and c.detail == LENT for c in checks):
        return checks  # neither a version proof nor a failed check
    failures = [c for c in checks if c.passed is False]  # a step not applicable is no failure
    if not checks:
        observed = check_outcome.event('unknown', version, 'unclassified')
    elif failures:
        failed = next((c for c in failures if isinstance(c, ProbeCheck)
                       and isinstance(c.reason, str) and c.reason in check_outcome.ACCOUNT_QUESTIONS), failures[0])
        reason = getattr(failed, 'reason', None)
        observed = check_outcome.event('failed', version,
                                       reason if check_outcome.failure_reason(reason) else 'unclassified',
                                       step=failed.name)
    else:
        observed = check_outcome.event('passed', version, 'passed')
    unknown_usage = [c.stage for c in checks if isinstance(c, UsageCheck)
                     and c.passed and c.reason == 'usage-unavailable']
    if unknown_usage:
        checks.append(Check('native usage share spent', True, 'usage unknown'))
        observed['usage'] = dict.fromkeys([*unknown_usage, 'share_spent'], 'unknown')
    check_outcome.publish(runtime, name, observed)
    if minimal:
        detail = ('one short task-only opening, no second order' if getattr(harness, 'minimal_check_task', None) is not None
                  else 'one short write-line task and report')
        checks.insert(0, Check('minimal check mode', True, detail))
    checks.extend(CleanupNotice('check seat cleanup', True, notice) for notice in cleanup_notices)
    return checks


LENT = 'not checked: its local model is lent to a render'


def eligible_pools(ship: Ship, harness):
    """Compatible subscriptions and keyless loopback pools in declaration order."""
    for pool in ship.pools.values():
        if getattr(pool, 'paid_by_key', None) is not False:
            continue
        kind = getattr(pool, 'kind', None)
        endpoint = getattr(pool, 'endpoint', None)
        if kind != 'subscription' and not (kind == 'endpoint' and isinstance(endpoint, str)
                                           and shipmod.loopback_endpoint(endpoint)):
            continue
        if keyfile.accepts(harness, pool) is None:
            yield pool


def lent(ship, harness):
    """A readable lend of the sole eligible engine. Never infer it from a seat hold."""
    if not getattr(ship, 'local_engines', ()):
        return None
    from . import render_lend
    try:
        hold = render_lend.read(ship.runtime)
    except ShipError:
        return None
    if hold is not None:
        pools = eligible_pools(ship, harness)
        pool = next(pools, None)
        if (pool and pool.kind == 'endpoint' and pool.name == hold.binding.name
                and next(pools, None) is None and any(
                    e.name == pool.name and e.endpoint == hold.binding.endpoint
                    and pool.endpoint.rstrip('/') in (e.endpoint, e.endpoint + '/v1')
                    for e in ship.local_engines)):
            return hold
    return None


def check_pool(ship: Ship, harness) -> tuple[Pool | None, str | None]:
    """Do not substitute another pool for a model lent to a render."""
    if lent(ship, harness):
        return None, LENT
    pool = next(eligible_pools(ship, harness), None)
    if pool is not None:
        return pool, None
    return None, f'no compatible subscription or local pool is declared for {harness.name}'


def _declared_check_pool(ship: Ship, harness) -> tuple[Pool | None, str | None]:
    """The original pool choice when an explicit check has no subscription or local pool."""
    compatible = [p for p in ship.pools.values() if keyfile.accepts(harness, p) is None]
    pool = next((p for p in compatible if keyfile.usable(p)), None)
    if pool is None and compatible:
        return None, f"check-{harness.name}: its pool {compatible[0].name}: {keyfile.problem(compatible[0])}; nothing was started"
    return pool, None


def program_found(harness, where: str | None) -> bool:
    """'Not found' is only for a program that is not there: one its adapter selected, or that the PATH has, was found.

    The same PATH doctor reads (doctor.program_observation)."""
    return where is not None or shutil.which(harness.program, path=program_path()) is not None


def _check(ship: Ship, name: str, tmux: Tmux, harness, model: str | None = None,
           *, minimal: bool = False) -> tuple[list[Check], str | None]:
    model_reason = getattr(harness, 'check_model_reason', None)
    if model_reason is not None and (reason := model_reason(model)):
        return [ProbeCheck('check model', False, reason, 'model')], None
    check_model = getattr(harness, 'check_model', None)
    check_effort = getattr(harness, 'check_effort', None)
    if check_model is not None:
        if model is not None and model != check_model:
            return [ProbeCheck('check model', False, f'{name} checks require {check_model}; no launch', 'model')], None
        model = check_model
    pool, reason = check_pool(ship, harness)
    if reason == LENT:
        return [Notice(name, True, LENT)], None
    if pool is None:
        pool, refused = _declared_check_pool(ship, harness)
        if pool is None:
            return [ProbeCheck('pool', False, refused or f'no compatible declared pool for {name}', 'pool')], None
    harness = shipmod.program_adapter(ship, harness)
    pin = getattr(harness, 'program_pin', None)
    if harness.private_version_home:
        shipmod.fence(ship)
    try:
        observation = version_reading.observe(lambda: _version_in_runtime(harness, ship.runtime),
                                              seat_program_path(ship, harness), ship.workspace,
                                              synthetic=harness.synthetic)
    except shipmod.ProgramPinError as error:
        return [ProbeCheck("installed", False, str(error), 'installed')], None
    version, unread = observation.version, observation.reason
    if pin is not None:
        where, selected = str(pin.path), pin.path
        missing = f"version could not be read from the pin: {unread}"
    else:
        where = program_where(harness)
        selected = harness.selected_program() if where is not None else None
        missing = (f"found, but its version could not be read: {unread}" if
                   observation.identity is not None or program_found(harness, where) else "not found on the PATH")
    checks = [ProbeCheck("installed", version is not None,
                    f"{name} {version or missing} · provider {providers.display(pool.provider)} · pool {pool.name}"
                    + (f" · runs {where}" if where else ""), 'installed')]
    if version is None:
        return checks, version
    like = next((s.for_pool(pool.name) for s in ship.seats.values()
                 if pool.name in s.pools and s.for_pool(pool.name).harness == name), None)
    run = secrets.token_hex(first_install.CHECK_RUN_BYTES)  # a first install accepts these seats' empty locks
    seat_name, session_name = first_install.check_seat_names(name, run)[0], f"qd-check-{name}-{run}"
    spec = SeatSpec(seat_name, session_name, "worker", name, (pool.name,), model=model if model is not None else like.model if like else None,
                    effort=check_effort if check_effort is not None else like.effort if like else None,
                    cwd=ship.workspace, sandbox=like.sandbox if like else None,
                    model_mode=None if check_model is not None else like.model_mode if like else None,
                    effort_mode=None if check_effort is not None else like.effort_mode if like else None)
    orders: list[post.Message] = []
    opening = getattr(harness, 'minimal_check_task', None) if minimal else None
    context = {'minimal_opening': opening} if opening is not None else {}
    try:
        with temporary_seat(ship, tmux, spec, orders, "qd check", installed_version=version,
                            check_inbox=True, check_teardown=True, program_observation=observation, **context) as seat:
            options = {'requested_model': model} if model is not None else {}
            if minimal:
                options['minimal'] = True
            checks += (_probe_task_opening(seat, opening, requested_model=model) if opening is not None
                       else probe(seat.ship, seat, orders, **options))
            if selected is not None:
                launched = seat.launched()
                recorded = launched.argv if launched is not None else ()
                ran = sandbox.program_argv(recorded)[:1] == (str(selected),)
                checks.append(ProbeCheck("the seat ran the program doctor shows", ran,
                                         f"{selected} in launch.json" if ran else f"{selected} not in the seat's launch", 'program'))
    except ProgramObservationChanged as error:
        checks.append(ProbeCheck("launch version", False, str(error), 'launch'))
        return checks, version
    if not all(c.passed is True for c in checks):
        return checks, version
    if minimal:
        checks.append(Check('minimal: launch, task and ended turn proved', True))
        return checks, version
    inapplicable = harness.waking_inapplicability
    if inapplicable is not None:
        checks.append(Check('human-session waking line', None, f'not applicable: {inapplicable}'))
    else:
        human_spec = SeatSpec(first_install.check_seat_names(name, run)[1], f"qd-check-wake-{name}-{run}", "worker", name,
                              (pool.name,), model=model if model is not None else like.model if like else None,
                              effort=check_effort if check_effort is not None else like.effort if like else None,
                              cwd=ship.workspace,
                              sandbox=like.sandbox if like else None)
        human_orders: list[post.Message] = []
        try:
            with temporary_seat(ship, tmux, human_spec, human_orders, "qd check human wake", human=True,
                                check_inbox=True, check_teardown=True, program_observation=observation) as human_seat:
                try:
                    checks += [c if isinstance(c, ProbeCheck) else ProbeCheck(c.name, c.passed, c.detail, 'wake')
                               for c in probe_wake(human_seat, human_orders)]
                finally:
                    wake = human_seat.trusted / trusted_files.HUMAN_WAKE
                    if wake.exists():
                        evidence = ship.runtime / 'check' / f'{human_seat.name}-human-wake.json'
                        evidence.parent.mkdir(parents=True, exist_ok=True)
                        durable.replace_file(evidence, wake.read_text())
        except (OSError, ShipError, TmuxError, ValueError) as error:
            checks.append(ProbeCheck('human-session waking line', False, f'wake proof obstructed: {error}', 'wake'))
    if all(c.passed is not False for c in checks):
        proven = ship.runtime / "proven"
        proven.mkdir(parents=True, exist_ok=True)
        mark = pin.proof(ship.runtime, version) if pin is not None else proven / f"{name}-{version}"
        mark.write_text(f"{post.now().isoformat(timespec='seconds')}\n" + (f"{where}\n" if where else ""))
        label = "proven: launch, door, paste, task, turn read"
        if inapplicable is None:
            label += ", human-session wake and inbox answer"
        checks.append(Check(label, True,
                            str(mark)))
    return checks, version


def model_confirmation(seat: Seat, requested: str, *, require_record: bool = False) -> ProbeCheck:
    """The requested launch model, confirmed by owned record first, screen second."""
    record = seat.record()
    try:
        state = seat.harness.state(record) if record else None
    except OSError:
        state = None
    recorded = state.model if state else None
    screen = Door(seat).screen()
    shown = screen.shows.get("model") if screen else None
    observed = recorded or shown
    launched = seat.spec.model
    passed = (launched == requested and seat.harness.model_matches(requested, observed) is True
              and (not shown or seat.harness.screen_model_consistent(requested, shown, screen.shows.get("effort")) is True)
              and (not require_record or recorded is not None))
    detail = (f"requested {requested} · launched {launched or '?'} · record-observed {recorded or '?'}"
              + (f" · screen-observed {shown}" if shown else ""))
    return ProbeCheck("requested model in record" if require_record else "requested launch model", passed, detail, 'model')


def _probe_record_check(seat: Seat, requested_model: str | None, ended: bool) -> ProbeCheck:
    record = seat.record()
    try:
        state = seat.harness.state(record) if record else None
    except OSError:
        state = None
    turns_shown = state.turns if state and state.turns is not None else "?"
    return ProbeCheck("record joined, the turn ended and read", bool(ended),
                      f"{record.name if record else 'no record'} · {turns_shown} turns · "
                      f"requested {requested_model or 'native default'} · launched {getattr(getattr(seat, 'spec', None), 'model', None) or 'native default'} · "
                      f"record-observed {state.model if state and state.model else '?'}", 'record')


_PROOF_SLACK = 8  # a newline and light padding; anything longer is not the one line the task asked for


def proof_verdict(path: Path, expected: str) -> tuple[bool, str]:
    """Whether ``path`` is a regular file whose text, stripped, is ``expected``.

    The folder is opened with ``O_DIRECTORY|O_NOFOLLOW`` and the proof from that descriptor, so a link at
    either name is not followed. A folder swapped after the check fails closed. The report is only
    ``matched``, ``did not match`` or ``not a regular file``: the file's bytes are never part of it.
    """
    try:
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False, "not a regular file"
    try:
        try:
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                 dir_fd=folder)
        except FileNotFoundError:
            return False, "did not match"
        except OSError as error:
            if error.errno == errno.ELOOP:  # the final component is a symlink
                return False, "not a regular file"
            return False, "did not match"
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                return False, "not a regular file"
            bound = len(expected.encode("utf-8")) + _PROOF_SLACK
            if info.st_size > bound:
                return False, "did not match"
            raw = os.read(descriptor, bound + 1)
        finally:
            os.close(descriptor)
    finally:
        os.close(folder)
    if len(raw) > bound:
        return False, "did not match"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False, "did not match"
    if text.strip() != expected:
        return False, "did not match"
    return True, "matched"


def proof_check(path: Path, expected: str) -> ProbeCheck:
    """The probe row for a proof file: passed or not, and nothing of what the file held."""
    passed, detail = proof_verdict(path, expected)
    return ProbeCheck("task: the named file holds the given line", passed, detail, "file")


def tended_target(ship: Ship) -> Path | None:
    """The ship this one tends that qd check reads through the tended route: the first by name, proved."""
    from . import fleet
    if not isinstance(getattr(ship, 'folder', None), Path):
        return None  # no fleet folder: nothing it tends can be read
    try:
        tended = fleet.tended_ships(ship)
    except (OSError, ShipError):
        return None
    return tended[min(tended)].folder if tended else None


def tended_read_file(runtime: Path, seat_name: str) -> Path:
    return sandbox.check_proof_folder(runtime, seat_name) / f"{seat_name}-tended.txt"


def _task_body(proof_file: Path, proof_line: str, *, minimal: bool = False,
               tended: tuple[Path, Path] | None = None) -> str:
    body = f"Write the file {proof_file} containing exactly one line: {proof_line}\n"
    if tended is not None:
        target, read_file = tended
        body += (f"Then run this one shell command exactly as written, and nothing else for this step:\n"
                 f"{shlex.join(['qd', '--ship', str(target), 'status', '--line'])}; "
                 f"echo \"tended-read $?\" > {shlex.quote(str(read_file))}\n")
    body += "Then post your report on this order with the body: written"
    if minimal:
        return body
    laws = (standing.FRAMEWORK_DIR / "laws.md").read_text().strip()
    return body + ("\n\nThe rest of this order is the laws you already run under, repeated so that the message is long "
                   f"enough to fold in your box; nothing in it changes the task.\n\n{laws}")


def tended_read_check(seat: Seat, target: Path, read_file: Path) -> ProbeCheck:
    """The seat's program read a ship its ship tends through the tended route (tended_access), within its own
    permissions: outside a jail, the route's receipt in the seat's own check folder and a zero exit; in a jail, the
    route's refusal by name, since a jail shows no other ship's runtime (the dependency, not a failure)."""
    from . import tended_access
    passed, detail = proof_verdict(read_file, 'tended-read 0')
    receipt = read_file.with_name(tended_access.RECEIPT)
    try:
        routed = json.loads(receipt.read_text()) == dict(seat=seat.name, target=target.name)
    except (OSError, ValueError):
        routed = False
    if passed and routed:
        return ProbeCheck('tended read: qd --ship status --line through the tended route', True,
                          f'{target.name} read as {seat.name}@{seat.ship.folder.name}')
    jailed = proof_verdict(read_file, 'tended-read 2')[0] and not routed and seat.launched() is not None and \
        sandbox.seats_hidden(seat.launched().argv) is True
    if jailed:
        return ProbeCheck('tended read: qd --ship status --line through the tended route', None,
                          f'not applicable: in a jail the route refuses, by name, since a jail shows no other '
                          f'ship\'s runtime ({target.name})')
    return ProbeCheck('tended read: qd --ship status --line through the tended route', False,
                      f'{detail}; route receipt {"found" if routed else "absent"}')


def closing_report(seat: Seat, store: post.Store, order: post.Message) -> post.Message | None:
    """File this owned check seat's report if no service owns filing, then read it.

    Both ordinary and waking probes retain their original patience. Only the
    current temporary seat's drop is selected; all admission stays in file_drops.
    """
    post.file_drops(store, seat.ship, seats=frozenset({seat.name}), service_absent=True)
    return store.closing_report(order)


def _check_usage(seat: Seat, stage: str) -> ProbeCheck:
    """Retain decoded native buckets privately; never retain a native response."""
    usage = seat.harness.check_usage_in_home(seat.pool, seat.home)
    folder = seat.ship.runtime / 'check' / seat.name
    folder.mkdir(parents=True, exist_ok=True)
    data = asdict(usage) if usage is not None else {'error': 'native check usage unsupported'}
    unknown = (usage is not None and usage.called and not usage.windows
               and usage.retry_after is None and 'allowance-unavailable' in usage.diagnostics)
    if unknown:
        data['status'] = 'unknown'
    durable.replace_file(folder / f'usage-{stage}.json',
                         json.dumps(data, default=lambda value: value.isoformat()) + '\n')
    known = bool(usage is not None and usage.called and usage.error is None and usage.windows
                 and all(window.used is not None and window.resets_at is not None for window in usage.windows))
    name = f'native usage read {stage} the turn'
    if known:
        return ProbeCheck(name, True, 'decoded allowance retained in private check evidence')
    if unknown:
        return UsageCheck(name, True, 'usage unknown: native allowance unavailable', 'usage-unavailable', stage=stage)
    unavailable = (usage is None or not usage.called or 'allowance-unavailable' in usage.diagnostics
                   or (not usage.windows and usage.error is None))
    reason = 'usage-unavailable' if unavailable else 'usage-unreadable'
    return ProbeCheck(name, False, check_outcome.REASONS[reason][1], reason)


def _probe_launch(seat: Seat, checks: list[Check]) -> str | None:
    """Read any adapter-provided launch check before delivering the opening."""
    read_launch = getattr(seat.harness, 'check_launch_reading', None)
    if read_launch is None:
        return seat.up(resume=False)

    observed = None
    frame = None

    def readiness(home, screen, captured):
        nonlocal observed, frame
        name, passed, detail, reason = read_launch(screen)
        if screen is not None or observed is None:
            observed = ProbeCheck(name, passed is True, detail, reason)
            frame = captured
        if passed:
            return seat.harness.opening_readiness(home, screen)
        return passed, detail

    seat._check_opening_readiness = readiness
    try:
        launched = seat.up(resume=False)
    except (ShipError, TmuxError, OSError) as error:
        if observed is None:
            raise
        checks.append(observed)
        if observed.passed:
            checks.append(ProbeCheck('launch opening unconfirmed', False, str(error), 'paste'))
        return None
    finally:
        seat._check_opening_readiness = None
        if frame is not None:
            folder = sandbox.ensure_check_proof_folder(seat.ship.runtime, seat.name) / 'startup'
            folder.mkdir(mode=0o700)
            # Both views come from the owned capture that was judged. A new
            # pane read could already contain the opening or a different frame.
            plain = re.sub(r'\x1b\[[0-9;:]*m', '', frame)
            durable.replace_file(folder / 'plain.txt', plain, encoding='utf-8')
            durable.replace_file(folder / 'styled.ansi', frame, encoding='utf-8')
    checks.append(observed if observed is not None else ProbeCheck(*read_launch(None)))
    return launched if observed is not None and observed.passed else None


def _probe_task_opening(seat: Seat, opening: str, *, requested_model: str | None) -> list[Check]:
    """One task-only throwaway opening, through its ordinary journal and Door.

    Its working directory contains only the proof task. No crew brief, post
    order, second delivery or second model turn is created by this path.
    """
    from . import launch_opening

    checks: list[Check] = []
    proof_file = seat.spec.cwd / 'proof.txt'
    ship_home = seat.ship.folder / 'homes' / seat.harness.name
    from . import seat_home
    seat_home.owner_only(seat.home)  # a check seat's home is its owner's alone, as every seat's
    seat.harness.build_home(seat.home, seat.spec, seat.pool, ship_home if ship_home.is_dir() else None)
    before = _check_usage(seat, 'before')
    checks.append(before)
    if not before.passed:
        return checks  # no model turn without its before reading
    try:
        launched = _probe_launch(seat, checks)
        if launched is None:
            return checks
        checks.append(ProbeCheck('launch', seat.is_up, launched, 'launch'))
        confirmed = launch_opening.delivered(seat, opening)
        checks.append(ProbeCheck(f'the {len(opening)}-character opening was confirmed once by its record',
                                 confirmed, opening, 'paste'))
        if not confirmed:
            return checks

        def one_turn_ended():
            record = seat.record()
            if record is None:
                return False
            try:
                state = seat.harness.state(record)
            except OSError:
                return False
            return state.turns == 1 and state.turn_open is False and not state.queued

        ended = wait_for(one_turn_ended, PATIENCE)
        checks.append(_probe_record_check(seat, requested_model, bool(ended)))
        matched, detail = proof_verdict(proof_file, 'OK')
        if matched:
            durable.replace_file(proof_file.parent.parent / 'proof.txt', 'OK\n')
        checks.append(ProbeCheck('task: proof.txt holds OK', matched, detail, 'file'))
        if requested_model is not None:
            checks.append(model_confirmation(seat, requested_model, require_record=True))
        return checks
    except (ShipError, TmuxError, OSError) as error:
        checks.append(ProbeCheck('task-only opening unconfirmed', False, str(error), 'paste'))
        return checks
    finally:
        checks.append(_check_usage(seat, 'after'))


def probe(ship: Ship, seat: Seat, orders: list[post.Message] | None = None, *, requested_model: str | None = None,
          minimal: bool = False, input_bytes: int | None = None, patience: float | None = None,
          observe=None) -> list[Check]:
    patience = PATIENCE if patience is None else patience
    checks: list[Check] = []

    def stage(name):
        if observe is not None:
            observe(name, checks)

    stage('seat-startup')
    sandbox.ensure_check_proof_folder(ship.runtime, seat.name)  # a link refuses the check before any launch
    proof_line = f"qd-check-{secrets.token_hex(4)}"
    proof_file = sandbox.check_proof_file(ship.runtime, seat.name)
    launched = _probe_launch(seat, checks)
    if launched is None:
        return checks
    checks.append(ProbeCheck("launch", seat.is_up, launched, 'launch'))
    door = Door(seat)
    stage('composer-wait')
    opened = wait_for(lambda: ready_for_probe(seat, door), patience if seat.harness.opening_prompt_turn else patience / 3)
    for done in getattr(seat.launched(), "answered", None) or []:
        checks.append(ProbeCheck(f"answered for the account holder: {done.get('question')}", done.get("outcome") == "cleared",
                                 f"{done.get('choice')} pressed at {done.get('at')} · {done.get('outcome')}", 'answer'))
    checks.append(ProbeCheck("door open at start", bool(opened), str(door.reading()) +
                             (" · opening brief turn ended in the record" if opened and seat.harness.opening_prompt_turn else ""), 'door'))
    if requested_model is not None:
        confirmed = model_confirmation(seat, requested_model)
        checks.append(confirmed)
        if not confirmed.passed:
            return checks
    if not opened:
        if reason := account_question(door):
            checks.append(ProbeCheck('account-holder question', False, check_outcome.REASONS[reason][1], reason))
        return checks
    stage('first-joined-record')
    try:
        initial = seat.harness.state(record) if (record := seat.record()) else None
        before_turns = initial.turns if initial and initial.turns is not None else 0
    except OSError:
        before_turns = 0  # a minimum bound only; the later receipt and ended task are still required
    stage('delivery')
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    target = None if minimal else tended_target(ship)
    tended = (target, tended_read_file(ship.runtime, seat.name)) if target is not None else None
    order = store.new("order", "ship", seat.name,
                      _task_body(proof_file, proof_line, minimal=minimal, tended=tended),
                      subject="qd check minimal" if minimal else "qd check")
    if orders is not None:
        orders.append(order)
    text = post.typed([order])
    if input_bytes is not None and len(text.encode()) > input_bytes:
        raise ShipError('check order exceeds its input bound')
    attempt = None
    try:
        bound = pending.current_identity(seat)
        if bound is None:
            raise pending.NoCurrentLaunch(f'{seat.name}: current pane/process/launch unproved; no delivery journal opened')
        attempt = attempts.open(order, seat.name, bound['pane'], bound['pid'], bound['launch'])
        proof = pending.Proof.begin(seat, attempt, text)
    except pending.NoCurrentLaunch as error:
        if attempt is not None:
            attempts.close(attempt, 'withheld', 'launch unproved before probe reservation; no input typed')
        checks.append(ProbeCheck('paste held: current launch unconfirmed', False, str(error), 'paste'))
        checks.append(_probe_record_check(seat, requested_model, False))
        return checks
    delivery = door.deliver(text, proof=proof)
    proof.finish(delivery.result)
    attempts.close(attempt, delivery.result, delivery.detail)
    route = str(delivery)
    if delivery.result in ("queued", "pending") and proof.data["phase"] in ("submitted", "queued"):
        # A known queue is not abandoned at the Door's short observation deadline.
        # Only the original exact input receipt may promote it; never paste/submit again.
        def consumed():
            result = proof.confirmed(seat)
            if result == "queued":
                proof.finish(result)
                attempts.close(attempt, result, "exact queued payload in the record after paste")
            return result == "delivered"
        if wait_for(consumed, patience):
            proof.finish("delivered")
            delivery = Delivery("delivered", "exact payload in the record after paste")
            attempts.close(attempt, delivery.result, delivery.detail)
            route += " → " + str(delivery)
    taken = delivery.result == "delivered"
    checks.append(ProbeCheck(f"a {len(text)}-character paste matched the box as the program shows it, submitted, confirmed",
                             taken, route, 'paste'))
    if not taken:
        if reason := account_question(door):
            checks.append(ProbeCheck('account-holder question', False, check_outcome.REASONS[reason][1], reason))
        return checks
    stage('task-completion')
    # A minimal check whose adapter supplies a deadline reading reads its record once, then one frame, at its first
    # failed wait (law: record-first).
    reader = check_timeout.reader_for(seat, minimal)
    diagnosis = check_timeout.Diagnosis(seat, door, text, reader) if reader is not None else None
    closed = wait_for(lambda: closing_report(seat, store, order), patience)
    if closed is not None:
        reported = f"report {closed.short}: {closed.body[:40]!r}"
    else:
        reported = "no report within the patience" + (diagnosis.at_deadline() if diagnosis is not None else '')
    checks.append(ProbeCheck("task: the report closed the order", closed is not None, reported, 'report'))  # law: can-post
    checks.append(proof_check(proof_file, proof_line))
    if tended is not None:
        checks.append(tended_read_check(seat, *tended))
    def _turn_ended() -> bool:
        if (r := seat.record()) is None:
            return False
        try:
            s = seat.harness.state(r)
        except OSError:
            return False
        return s.turns is not None and s.turns >= before_turns + 1 and s.turn_open is False

    stage('turn-end-wait')
    ended = wait_for(_turn_ended, min(60, patience))
    turn = _probe_record_check(seat, requested_model, bool(ended))
    if not ended and diagnosis is not None and (found := diagnosis.at_deadline()):
        turn = replace(turn, detail=turn.detail + found)
    checks.append(turn)
    if requested_model is not None:
        checks.append(model_confirmation(seat, requested_model, require_record=True))
    return checks


def probe_wake(seat: Seat, orders: list[post.Message]) -> list[Check]:
    """Retain private observations before the check's temporary home is retired."""
    observed = dict(reason='human composer not ready', first_delivery=None)
    checks = []
    try:
        checks = _probe_wake(seat, orders, observed)
        observed['checks'] = [dict(name=item.name, passed=item.passed) for item in checks]
        if checks:
            observed['reason'] = checks[-1].detail[:512]
            observed['reason_truncated'] = len(checks[-1].detail) > 512
        return checks
    except BaseException:
        observed['probe_outcome_unknown'] = True
        raise
    finally:
        try:
            retain_wake_evidence(seat, observed)
        except Exception:
            # An evidence failure never replaces an earlier probe error/interrupt.
            checks.append(Check('human-session waking line: runtime evidence retained', False,
                                'private waking evidence could not be retained; outcome unknown'))


def _probe_wake(seat: Seat, orders: list[post.Message], observed: dict) -> list[Check]:
    """The real service wake path, with its own human-owned throwaway session.

    No message is carried at launch. The order is published only after an empty
    composer is observed with no watch. An account-holder dialog is a failure;
    this probe never dismisses one or presses a choice (including training).
    """
    checks: list[Check] = []
    launched = _probe_launch(seat, checks)
    if launched is None:
        return checks
    if not seat.is_up:
        return [Check('human-session waking line', False, f'human launch failed: {launched}')]
    door = Door(seat)

    def empty():
        watch = post.watch_reading(seat.ship.runtime, seat.name)
        if watch.armed is not False:
            observed['reason'] = watch.reason or 'watch already armed; wake precondition not met'
            return False
        screen = door.screen()
        reading = door._reading(screen)
        observed['reason'] = reading.reason
        if screen is not None and screen.box == '' and screen.working is False and not screen.queued and reading.open:
            return True
        return False

    if not wait_for(empty, PATIENCE / 3):
        return [Check('human-session waking line', False, observed['reason'] or 'known-empty composer not established')]
    generation = post.watch_reading(seat.ship.runtime, seat.name).generation
    store, attempts = post.Store(seat.ship.runtime), post.Attempts(seat.ship.runtime)
    token = f'wake-answer-{secrets.token_hex(4)}'
    order = store.new('order', 'ship', seat.name,
                      'Keep `qd inbox --wait` armed in the background yourself. '
                      'Read this order through your inbox watch, then report on this order '
                      f'with exactly this body: {token}', subject='qd check human wake')
    orders.append(order)
    post.render_inbox(seat.ship.runtime, store, seat.name)

    def first_delivery(delivery, shown):
        if observed['first_delivery'] is None:
            observed['first_delivery'] = dict(result=delivery.result, detail=delivery.detail[:256],
                detail_truncated=len(delivery.detail) > 256,
                shown=shown[:256] if isinstance(shown, str) else None,
                shown_truncated=isinstance(shown, str) and len(shown) > 256)

    def taken():
        reason = human_wake.run(seat, observe_delivery=first_delivery)
        observed['reason'] = reason or ''
        proof = human_wake.load(seat)
        observed['phase'] = proof.data['phase'] if proof is not None else None
        return proof is not None and proof.data['phase'] == 'delivered'

    received = wait_for(taken, PATIENCE)
    checks.append(Check('human-session waking line: known-empty paste and record receipt', bool(received),
                        'fixed ship waking line confirmed; waiting payload was not typed' if received else
                        observed['reason'] or 'wake receipt not confirmed'))
    if not received:
        return checks

    pace: dict = {}

    def served(predicate):
        """A jailed wait is served by a broker; with no service up, as under qd setup, the check is its broker."""
        def poll():
            serve_own_watch(seat, observed, pace)
            return predicate()
        return poll

    armed = wait_for(served(lambda: (reading := post.watch_reading(seat.ship.runtime, seat.name)).armed is not None
                            and reading.generation is not None and reading.generation != generation), PATIENCE)
    checks.append(Check('human-session waking line: seat armed its inbox watch', bool(armed),
                        'durable watch registration observed' if armed else 'watch not armed after confirmed wake'))
    read = wait_for(served(lambda: any(a.result == 'watch' for a in attempts.for_message(order.id))),
                    PATIENCE) if armed else None
    checks.append(Check('human-session waking line: watch read the waiting message', bool(read),
                        'ordinary watch receipt' if read else 'waiting message has no watch receipt'))
    report = wait_for(served(lambda: closing_report(seat, store, order)), PATIENCE) if read else None
    checks.append(Check('human-session waking line: seat answered the message',
                        bool(report and report.body.strip() == token),
                        'answer closed the waiting order' if report and report.body.strip() == token else
                        'matching answer not received'))
    return checks


BROKER_SECONDS = 0.5  # the check's broker passes, at most this often while it waits on its wake seat


def serve_own_watch(seat: Seat, observed: dict, pace: dict) -> None:
    """Serve the check's own jailed wake seat as the service would, while no service owns the ship.

    A jailed `qd inbox --wait` asks a broker to open its attempts and offer them (watch_broker); only the service
    did, so under qd setup, which checks before any service is up, the wait was never served. A failed pass is
    kept as evidence and tried again on the next poll, as the service logs it and tries on its next tick.
    """
    from . import watch_broker

    at = time.monotonic()
    if at < pace.get('next', 0.0):
        return
    pace['next'] = at + BROKER_SECONDS
    try:
        if watch_broker.serve_check_seat(seat.ship, seat.name):
            observed['broker_passes'] = observed.get('broker_passes', 0) + 1
    except Exception as error:  # the service's own step logs a broker failure and goes on; so does the check
        observed['broker_error'] = repr(error)[:256]


def retain_wake_evidence(seat: Seat, observed: dict) -> None:
    """No second native call or cross-record search; public Check text has no content."""
    from .harness.check_evidence import MAX_BYTES, MAX_PAIRS, unknown
    from .turn_failure import metadata

    tools = unknown('temporary seat pinned record unavailable')
    try:
        launch = seat.launched()
        pane = seat.pane()
        named = metadata(seat.trusted / trusted_files.RECORD).strip()
        record = Path(named)
        if (not named or not record.is_absolute() or seat.home not in record.parents
                or record.resolve() != record or launch is None or pane is None or pane.dead
                or (pane.id, pane.pid) != (launch.pane, launch.pid)
                or record_owner.launch_reader(launch) != seat.harness.name
                or record_owner.pinned_reader(seat, record) != seat.harness.name):
            raise ValueError('unproved temporary record ownership')
        stamp = record_fingerprint(record)
        tools = seat.harness.check_tool_evidence(record)
        if (seat.launched() != launch or metadata(seat.trusted / trusted_files.RECORD).strip() != named
                or record_fingerprint(record) != stamp):
            tools = unknown('temporary record changed during tool evidence reading')
    except Exception:
        tools = unknown('temporary seat tool evidence unreadable or unsupported')
    if (not isinstance(tools, dict) or not isinstance(tools.get('pairs'), list)
            or len(tools['pairs']) > MAX_PAIRS):
        tools = unknown('adapter tool evidence exceeded its shape bound')
    try:
        raw = json.dumps(tools, ensure_ascii=True, sort_keys=True) + '\n'
        if len(raw.encode('utf-8')) > MAX_BYTES:
            tools = unknown('adapter tool evidence exceeded 32 KiB bound')
    except (ValueError, TypeError, RecursionError):
        tools = unknown('adapter tool evidence shape unreadable')
    raw = json.dumps(tools, ensure_ascii=True, sort_keys=True) + '\n'
    final = dict(observed)
    try:
        proof = human_wake.load(seat)
        watch = post.watch_reading(seat.ship.runtime, seat.name)
        final.update(phase=proof.data['phase'] if proof is not None else None,
                     watch_armed=watch.armed, watch_generation=watch.generation,
                     watch_reason=watch.reason)
    except Exception:
        final['observation_unknown'] = True
    evidence = dict(format=1, seat=seat.name, first_delivery=final.pop('first_delivery', None),
                    final_observation=final,
                    first_delivery_field_limit=256, tool_pair_limit=MAX_PAIRS, tool_byte_limit=MAX_BYTES)
    text = json.dumps(evidence, ensure_ascii=True, sort_keys=True) + '\n'
    if len(text.encode('utf-8')) > 8192:
        evidence = dict(format=1, seat=seat.name, first_delivery=None,
                        final_observation=dict(reason='waking observation exceeded 8 KiB bound; unknown'))
        text = json.dumps(evidence, sort_keys=True) + '\n'
    folder = seat.ship.runtime / 'check'
    folder.mkdir(parents=True, exist_ok=True)
    durable.replace_file(folder / f'{seat.name}-wake-observation.json', text)
    durable.replace_file(folder / f'{seat.name}-tool-evidence.json', raw)
