"""qd sync --tended: the tender's running copy, its tested program pins, and each tended ship's own doctor.

The First Officer runs it from a plain environment, as the single tended sync is run (tended_access.SYNC_ROUTE). The
commit is the one the tender's own service runs, read once from its acknowledged identity and its copy record, which
must agree. Every proved direct tended ship (fleet.tended_ships) is then handled on its own, one after another:

1. A quiet moment is proved from the ship's own evidence (quiet), waiting at most ``wait`` seconds. A busy ship, or
   one whose quiet cannot be proved, is left as it is and named.
2. The single-ship installer (install.upgrade) installs the commit with its own compatibility check, lock and
   recovery. It asks for the quiet proof once more under its lock, before it journals the copy operation or stops
   the service; its journal compatibility gate may already have seeded or raised the floor and recorded proved
   copies.
3. The tender's tested pins of the programs the ship runs are carried (tended_pins), with the declaration written
   only at a quiet moment.
4. Every run reconciles each seat's saved launch with the tested pin of the program it actually runs
   (reconcile_restarts): a seat not yet on it gets one strict restart that resumes its conversation, filed with the
   ship's own service for that seat's quiet moment, bound to the program and digest. A restart left over by a run
   that stopped partway is found again, never filed twice, and never silently passed over.
5. The ship's own doctor runs on its own installed copy, and its verdict is named.

A failure on one ship never stops the next, and the result counts what is still to do: a ship left undisturbed, a
pin not carried, a restart not yet applied or held, or a doctor that did not pass. No state of this command is kept:
each run reads what it needs again, so a run that stopped partway is retried by running it again.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

from . import copy_state, fleet, idle, install, request_queue, ship as shipmod, sync_all, tended_copies, tended_pins
from .ship import ShipError
from .tmux import Tmux, TmuxError

PLAIN = ('QD_SEAT', 'QD_SHIP', 'TMUX', 'TMUX_PANE', 'QD_TMUX_SOCKET', 'QD_ACTOR')
WAIT_LIMIT = 1200.0  # seconds: a sync waits twenty minutes at most for the previous one's quiet
POLL = 5.0
DOCTOR_SECONDS = 180.0
UNSETTLED = (None, 'pending', 'blind', 'queued')
JOURNAL_BYTES = 1024 * 1024
PIN_KEY = 'program_pin'  # a restart this command files, read by Service.relaunch_request


def require_plain(environ=None) -> None:
    environ = os.environ if environ is None else environ
    if named := [name for name in PLAIN if environ.get(name)]:
        raise ShipError(f"qd sync --tended runs from a plain environment; unset {', '.join(named)} and name the "
                        "tender with --ship, as the First Officer syncs a tended ship")


def tender_commit(tender) -> str:
    """The commit the tender's own service runs, once: its acknowledged identity and its copy record must agree."""
    seen = tended_copies.observe(tender.runtime)
    if seen['source'] != 'service':
        raise ShipError(f'{tender.folder.name}: its service is not running, so its running commit is unproved; '
                        'qd up starts it')
    if seen['commit'] is None:
        raise ShipError(f'{tender.folder.name}: {seen["reason"]}; its running commit is unproved')
    selected = copy_state.select(tender.folder)
    if selected.fact is None or selected.fact.get('commit') != seen['commit']:
        raise ShipError(f'{tender.folder.name}: its service runs {seen["commit"][:7]} but its copy record does not '
                        'say so; inspect qd doctor')
    return seen['commit']


def seat_live(seat) -> tuple[str, str | None]:
    """('live', None), ('down', None), or ('uncertain', why), by the seat's checked launch evidence.

    Seat.pane() answers None both for a seat that is down and for a launch whose identity does not prove the pane it
    names. Down is concluded only from a readable launch record: none at all, or a launch whose checked pane
    (Seat._lifecycle_pane, which refuses a changed identity) is gone or dead and whose program process is proved
    ended: no process under its pid, or one whose start differs from the start the launch saved. A launch that saved
    no start, with a process alive under its pid, is uncertain."""
    from .seat import LaunchUnreadable
    from .servicectl import process_start

    try:
        launched = seat.launched()
    except (LaunchUnreadable, OSError, ValueError):
        return 'uncertain', 'its launch record is unreadable'
    if launched is None:
        return 'down', None
    try:
        pane = seat._lifecycle_pane(launched)
    except (ShipError, OSError, TmuxError):
        return 'uncertain', 'its launch does not prove the pane it names'
    if pane is not None and not pane.dead:
        return 'live', None
    if launched.pid:
        alive = process_start(launched.pid)
        if alive is not None and not launched.start:
            # An older launch saved no process start: a live process under its pid cannot be told from its program.
            return 'uncertain', 'its launch saved no process start, and a process with its pid still runs'
        if alive is not None and alive == launched.start:
            return 'uncertain', 'its program still runs outside a live pane'
    return 'down', None


def _tool_hold(seat, record, state, hold):
    """Use the ordinary second witness first. Only this wait can settle the remaining hold on a small pane."""
    from .door import Door
    from .harness import tended_rest
    from .servicectl import process_start

    launch = seat.launched()
    if not tended_rest.candidate(launch, state):
        return idle.second(seat, state, hold)[1]

    # Bind the state to the retained record before taking the one screen both readings will use.
    door = Door(seat)
    before = door.closed_witness() if door.witnessing() else None
    if (before is None or before[1] != str(record) or not record.is_file()
            or seat.launched() != launch or process_start(launch.pid) != launch.start
            or seat.harness.state(record) != state):
        return idle.second(seat, state, hold)[1]
    screen = door.screen()
    if screen is None:
        return idle.Hold('tools-unknown', 'tool state unknown: its screen could not be read')
    _, remaining, saw = idle.second(seat, state, hold, screen=screen)
    if (remaining is None or remaining.dimension != 'tools-unknown' or saw is None
            or door.capture_witness != before
            or not idle.at_rest(screen) or not tended_rest.matches(screen, door.captured_pane, launch, state)):
        return remaining
    if (door._fresh_pane() != door.captured_pane or process_start(launch.pid) != launch.start
            or seat.launched() != launch or door.closed_witness() != before):
        return remaining
    return None


def _seat_quiet(peer, spec, tmux, attempts) -> tuple[str, str] | None:
    """Why this seat is not proved quiet, as ('busy' or 'uncertain', reason); None for a quiet seat."""
    from .door import Door
    from .seat import Seat

    try:
        seat = Seat(peer, spec, tmux)
        live, why = seat_live(seat)
    except (OSError, ShipError, TmuxError) as error:
        return 'uncertain', f'{spec.name}: its pane could not be read ({type(error).__name__})'
    if live == 'uncertain':
        return 'uncertain', f'{spec.name}: {why}'
    if live == 'down':
        return None  # nothing runs there to disturb
    try:
        record = seat.record()
        state = seat.harness.state(record) if record is not None else None
    except OSError:
        return 'uncertain', f'{spec.name}: its record is unreadable'
    if state is not None:
        state = idle.execution(seat, state)
    hold = idle.check(state, seat=seat if state is None else None)
    tools_unknown = hold is not None and hold.dimension == 'tools-unknown'
    if tools_unknown:
        from .harness import tended_rest
        if not tended_rest.supports(seat.harness):
            _, hold, _ = idle.second(seat, state, hold)
        else:
            try:
                hold = _tool_hold(seat, record, state, hold)
            except (OSError, ValueError, ShipError, TmuxError):
                return 'uncertain', f'{spec.name}: its tool evidence could not be read'
    if hold is not None:
        kind = 'busy' if hold.dimension in ('turn-open', 'queue-pending', 'queue-unrecorded', 'tools-pending') else 'uncertain'
        return kind, f'{spec.name}: {hold.reason}'
    try:
        if any(result in UNSETTLED for result in attempts.latest(spec.name).values()):
            return 'busy', f'{spec.name}: a delivery to it is not confirmed'
    except (OSError, ValueError, TypeError):
        return 'uncertain', f'{spec.name}: its deliveries could not be read'
    if tools_unknown:
        return None  # the tool proof has already required the same empty, resting composer
    try:
        screen = Door(seat).screen()
    except (OSError, ShipError, TmuxError):
        screen = None
    if not idle.at_rest(screen):
        return 'busy', f'{spec.name}: {idle.BOX.reason}'
    return None


def quiet(peer, tmux) -> tuple[str, str | None]:
    """('quiet', None), or ('busy' or 'uncertain', the first reason), from the ship's own evidence.

    Quiet is what the framework can prove: no copy operation pending, no request held by its service (a pin restart
    this command filed, while it is proved unclaimed, waits for its own seat and does not count; claimed or of
    unknown claim, it is work in flight), no group round without a valid terminal notice, and
    for every seat with a live pane a closed turn with a timed end after its latest input, nothing queued in the
    program, no tool pending, every delivery confirmed and the box read empty and at rest. If the record cannot
    say whether tools are pending, the measured background reading, including the narrow rest specific to this wait,
    can settle that hold and prove the box at rest. Open orders are shown, never waited for.
    """
    from .post import Attempts

    selected = copy_state.select(peer.folder)
    if selected.state and selected.state.get('pending') is not None:
        return 'busy', 'a copy operation is pending'
    try:
        held = [row for row in request_queue.pending(peer.runtime)
                if not (row.get('claimed') is False and _pin_request(peer.runtime, row['id']))]
    except OSError:
        return 'uncertain', 'its service requests could not be read'
    if held:
        row = held[0]
        return 'busy', f'{row["seat"] or "a seat"}: a {row["kind"]} request waits in its service'
    if (found := open_round(peer.runtime)) is not None:
        return found
    attempts = Attempts(peer.runtime)
    for spec in peer.seats.values():
        if (found := _seat_quiet(peer, spec, tmux, attempts)) is not None:
            return found
    return 'quiet', None


def _quiet_read(peer, tmux) -> tuple[str, str | None]:
    """quiet(), with any failure of the reading kept to this ship as an uncertain result."""
    try:
        return quiet(peer, tmux)
    except Exception as error:  # one ship's unreadable evidence never stops the others
        return 'uncertain', f'its quiet could not be read ({type(error).__name__})'


def _pin_request(runtime, identifier) -> bool:
    """A pin restart this command scheduled earlier: it waits for its own seat and never makes the ship busy."""
    try:
        data = request_queue.load(runtime / 'requests' / f'{identifier}.json')
    except (OSError, ValueError, ShipError):
        return False
    return data.get('kind') == 'relaunch' and isinstance(data.get(PIN_KEY), dict)


def open_round(runtime) -> tuple[str, str] | None:
    """A group round whose journal has no terminal notice is busy; a journal that cannot be read, uncertain.

    Read through the checked journal reader (group_journal.read), which follows no link and reads a bounded regular
    file; a journal removed while reading is no round.
    """
    from . import group_journal

    folder = runtime / 'post' / 'groups'
    try:
        paths = sorted(path for path in folder.iterdir() if path.suffix == '.json')
    except FileNotFoundError:
        return None
    except OSError:
        return 'uncertain', 'its group journals could not be listed'
    for path in paths:
        try:
            data = json.loads(group_journal.read(path, max_bytes=JOURNAL_BYTES))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, ShipError, RecursionError):
            return 'uncertain', f'group round {path.stem}: its journal is unreadable'
        if (not isinstance(data, dict) or type(data.get('format')) is not int or data['format'] != 1
                or 'notice' not in data):  # exactly 1, as thread_context reads it: JSON true is no format
            return 'uncertain', f'group round {path.stem}: its journal is malformed'
        if data['notice'] is None:
            return 'busy', f'group {data.get("group")} round {path.stem} has no terminal notice'
        if not _terminal_notice(data, path.stem):
            return 'uncertain', f'group round {path.stem}: its terminal notice is malformed or does not match its round'
    return None


def _terminal_notice(data: dict, root: str) -> bool:
    """The journal's notice has the shape group_post saves for a round's end: the ship's report, to the round's
    lead, in reply to the round's root, under an id of its own. Anything else proves no end."""
    from . import post

    notice, lead = data.get('notice'), data.get('lead')
    if not (isinstance(notice, dict) and isinstance(lead, str) and lead):
        return False
    try:  # the saved message's own shape (group_post reads it so), with its time aware, as post times are
        message = post.Message.from_json(json.dumps(notice))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
    return (message.kind == 'report' and message.sender == post.SHIP and message.to == lead and message.re == root
            and isinstance(message.id, str) and bool(message.id) and message.id != root
            and message.at.tzinfo is not None and message.at.utcoffset() is not None)


def open_orders(peer, now=None) -> dict:
    """The ship's open orders, for the result line only: never a reason to wait."""
    from . import post

    try:
        store = post.Store(peer.runtime)
        found = {message.id: message for name in peer.seats for message in store.open_for(name)
                 if message.kind == 'order'}
    except (OSError, ValueError, ShipError) as error:
        return dict(count=None, oldest=None, at=None, reason=type(error).__name__)
    if not found:
        return dict(count=0, oldest=None, at=None, reason=None)
    oldest = min(found.values(), key=lambda message: message.at)
    return dict(count=len(found), oldest=oldest.id, at=oldest.at.isoformat(), reason=None)


def launch_program(launched, seat=None) -> str | None:
    """The program a saved launch actually runs, by its own record; None where the record does not say."""
    from . import record_owner

    return record_owner.launch_reader(launched)


def runs_pin(launched, pin) -> bool:
    """Whether a saved launch runs this declared pin's executable: its path in the launch's own command, behind any
    key launcher. The ship refuses another file under a pin's name, so the path binds its digest."""
    from . import key_launch

    try:
        return pin is not None and str(pin.path) in [str(word) for word in key_launch.inner(list(launched.argv))]
    except (TypeError, AttributeError):
        return False


def _pending_pin(runtime, seat_name, program, digest, origin) -> dict | None:
    """An earlier pin restart for this very seat, launch, program and digest, still waiting; or None."""
    try:
        paths = sorted((runtime / 'requests').glob('*.json'))
    except OSError:
        return None
    for path in paths:
        try:
            data = request_queue.load(path)
            meta = request_queue.metadata(path)
        except (OSError, ValueError, ShipError):
            continue
        pin = data.get(PIN_KEY)
        if (data.get('kind') == 'relaunch' and data.get('seat') == seat_name and isinstance(pin, dict)
                and pin.get('program') == program and pin.get('sha256') == digest
                and meta.get('origin') == origin and 'terminal' not in meta):
            return request_queue.view(path, data)
    return None


RESOLVED = ('running', 'down')  # the states of a seat that needs no further restart


def reconcile_restarts(tender, peer, pins: list[dict]) -> list[dict]:
    """Each seat's saved launch against the tested pin of the program it actually runs.

    A seat already on the pin, or down (its next launch starts it), needs nothing. A seat on another program is not
    disturbed. Otherwise one strict restart is filed with the ship's service (Service.pin_restart), bound to the
    seat's launch, the program and the digest, unless one for the very same is already waiting. An unreadable launch
    and an uncertain pane are named holds; a request that cannot be filed is named unscheduled. Every row that is not
    resolved keeps the command's result open.
    """
    from .seat import Seat

    targets = {}
    for row in pins:
        pin = peer.program_pins.get(row['program'])
        if row['state'] in ('carried', 'current') and pin is not None:
            targets[row['program']] = (pin, row['version'])
    if not targets:
        return []
    tmux = Tmux.for_ship(peer)
    rows = []
    for name, spec in sorted(peer.seats.items()):
        row = dict(seat=name, state=None, reason=None)
        try:
            seat = Seat(peer, spec, tmux)
            live, why = seat_live(seat)
            # Without a proved live launch, any program the seat may run, on any of its pool choices, counts.
            could_run = {spec.harness} | {spec.for_pool(pool).harness for pool in spec.pools}
            if live == 'uncertain':
                if could_run & targets.keys():
                    rows.append({**row, 'state': 'held', 'reason': why})
                continue
            if live == 'down':
                if could_run & targets.keys():
                    rows.append({**row, 'state': 'down', 'reason': 'its next launch starts the pin'})
                continue
            launched = seat.launched()
            program = launch_program(launched, seat)
            if program is None:
                rows.append({**row, 'state': 'held', 'reason': 'its launch does not say which program it runs'})
                continue
            if program not in targets:
                continue  # another program: not disturbed
            pin, version = targets[program]
            if runs_pin(launched, pin):
                rows.append({**row, 'state': 'running'})
                continue
            origin = request_queue.launch_binding(seat)
            waiting = _pending_pin(peer.runtime, name, program, pin.sha256, origin)
            if waiting is not None:
                rows.append({**row, 'state': 'pending', 'reason': waiting['reason'], 'request': waiting['id']})
                continue
            # A request's name is its file: one per seat, so seats filed in the same second never share one.
            path = request_queue.enqueue(peer.runtime, 'relaunch', {
                'seat': name, 'resume': True, 'origin': origin,
                PIN_KEY: dict(program=program, sha256=pin.sha256, version=version, tender=tender.folder.name)},
                name=f'{time.strftime("%H%M%S")}-relaunch-{name}-{os.getpid()}')
            human = seat.session.human
            rows.append({**row, 'state': 'held' if human else 'scheduled', 'request': path.stem,
                         'reason': 'a human session: its restart waits for its person' if human else None})
        except Exception as error:  # one seat that cannot be filed never hides the others
            rows.append({**row, 'state': 'unscheduled', 'reason': f'{type(error).__name__}: {error}'[:200]})
    return rows


def _wait_quiet(peer, tmux, wait, clock, sleep) -> tuple[str, str | None, float]:
    start = clock()
    deadline = start + wait
    while True:
        state, reason = _quiet_read(peer, tmux)
        now = clock()
        if state == 'quiet' or now >= deadline:
            return state, reason, now - start
        sleep(min(POLL, deadline - now))


def _plain_environment() -> dict:
    return {key: value for key, value in os.environ.items() if key not in PLAIN}


def doctor(peer) -> dict:
    """The ship's own doctor, run by its own installed copy: ok, the names of the failed checks, or why unread."""
    selected = copy_state.select(peer.folder)
    if selected.qd is None:
        return dict(ok=None, failed=[], reason=selected.warning or 'no usable installed copy')
    try:
        done = subprocess.run([str(selected.qd), '--ship', str(peer.folder), '--json', 'doctor'],
                              capture_output=True, timeout=DOCTOR_SECONDS, env=_plain_environment(),
                              stdin=subprocess.DEVNULL)
        data = json.loads(done.stdout)
        checks = data['checks']
        failed = [check['name'] for check in checks if check.get('passed') is False]
        if not isinstance(checks, list) or not all(isinstance(name, str) for name in failed):
            raise ValueError('doctor checks')
    except subprocess.TimeoutExpired:
        return dict(ok=None, failed=[], reason=f'doctor gave no answer in {DOCTOR_SECONDS:.0f}s')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(ok=None, failed=[], reason='doctor output unreadable')
    return dict(ok=not failed, failed=failed, reason=None)


def _one(tender, candidate, target, archive, *, wait, clock, sleep) -> dict:
    row = dict(ship=candidate.folder.name, disposition='not tried', before=None, commit=None, reason=None,
               waited=0.0, proof=[], pins=[], restarts=[], orders=None, doctor=None)
    try:
        _sync_one(row, tender, candidate, target, archive, wait=wait, clock=clock, sleep=sleep)
    except Exception as error:  # a failure of this ship's own setup or reading stays in its own result
        row.update(disposition='failed', reason=f'{type(error).__name__}: {error}'[:300])
    return row


def _sync_one(row, tender, candidate, target, archive, *, wait, clock, sleep) -> None:
    try:
        peer = shipmod.load(candidate.folder)
    except (ShipError, OSError, ValueError) as error:
        row.update(disposition='failed', reason=f'cannot load its declaration: {error}')
        return
    if peer.code == 'checkout':
        row.update(disposition='passed over', reason='follows the checkout (code = "checkout")')
        return
    row['orders'] = open_orders(peer)
    row['before'], observation = sync_all.observe(peer.folder)
    row['commit'] = row['before']
    tmux = Tmux.for_ship(peer)
    state, reason, waited = _wait_quiet(peer, tmux, wait, clock, sleep)
    row['waited'] = round(waited, 1)
    if state != 'quiet':
        row.update(disposition=state, reason=reason)
        return

    def again() -> str | None:
        found, why = _quiet_read(peer, tmux)
        return None if found == 'quiet' else why

    try:
        if archive.guarded:
            install.preflight_route_sync(peer, target[1])
        row['proof'] = install.upgrade(peer, target[1], tmux, target=target, archive=archive, quiet=again)
        commit, observation = sync_all.observe(peer.folder)
        row['commit'] = commit
        if commit != target[1] or observation is not None:
            raise ShipError(observation or 'installed copy does not match the tender\'s running commit')
    except install.NotQuiet as error:
        row.update(disposition='busy', reason=f'at the last boundary: {error.reason}', proof=error.proofs)
        return
    except Exception as error:
        commit, observation = sync_all.observe(peer.folder)
        row.update(disposition='failed', commit=commit,
                   reason=str(error) if isinstance(error, (ShipError, TmuxError)) else f'sync failed ({type(error).__name__})')
        if observation:
            row['reason'] += '; ' + observation
        return
    row['disposition'] = 'synced' if row['before'] != target[1] else 'current'
    try:
        row['pins'] = tended_pins.carry(tender, shipmod.load(peer.folder), quiet=again)
    except (ShipError, OSError, ValueError) as error:
        row['pins'] = [dict(program='pins', state='failed', version=None, reason=str(error))]
    try:
        row['restarts'] = reconcile_restarts(tender, shipmod.load(peer.folder), row['pins'])
    except Exception as error:
        row['restarts'] = [dict(seat='restarts', state='unscheduled', reason=f'{type(error).__name__}: {error}'[:200])]
    row['doctor'] = doctor(peer)


def run(tender, *, wait: float = 0.0, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Resolve the tender's running commit once and handle each proved direct tended ship on its own."""
    if not 0 <= wait <= WAIT_LIMIT:
        raise ShipError(f'--wait takes 0 to {WAIT_LIMIT:.0f} seconds')
    require_plain()
    commit = tender_commit(tender)
    target = install.resolve_target(install.source_repo(tender), commit)
    archive = install.sync_archive(*target)
    rows = [_one(tender, candidate, target, archive, wait=wait, clock=clock, sleep=sleep)
            for _, candidate in sorted(fleet.tended_ships(tender).items())]
    for row in rows:
        row['open'] = outstanding(row)
    failed = any(row['disposition'] == 'failed' for row in rows)
    ok = not failed and not any(row['open'] for row in rows)
    return dict(tender=tender.folder.name, target=commit, ships=rows, ok=ok, exit=2 if failed else 0 if ok else 1)


def outstanding(row) -> list[str]:
    """What this ship still has to do, as the command observed it; empty only when nothing is left."""
    if row['disposition'] == 'passed over':
        return []
    if row['disposition'] not in ('synced', 'current'):
        return [row['disposition']]
    left = [f'pin {pin["program"]} {pin["state"]}' for pin in row['pins'] if pin['state'] not in tended_pins.SETTLED]
    left += [f'restart {item["seat"]} {item["state"]}' for item in row['restarts'] if item['state'] not in RESOLVED]
    doctor_result = row['doctor']
    if doctor_result is None or doctor_result['ok'] is not True:
        left.append('doctor')
    return left


def _pins_text(pins) -> str:
    if not pins:
        return 'no pins to carry'
    parts = []
    for pin in pins:
        label = f'{pin["program"]} {pin["version"]}' if pin['version'] else pin['program']
        parts.append(f'{label} {pin["state"]}' + (f' ({pin["reason"]})' if pin['reason'] and
                                                    pin['state'] not in ('carried', 'current') else ''))
    return 'pins: ' + ', '.join(parts)


def _doctor_text(found) -> str:
    if found is None:
        return 'doctor not run'
    if found['ok'] is None:
        return f'doctor unread: {found["reason"]}'
    if found['ok']:
        return 'doctor ok'
    return f'doctor: {len(found["failed"])} failed ({", ".join(found["failed"])})'


def _orders_text(orders) -> str:
    if orders is None:
        return ''
    if orders['count'] is None:
        return ' · open orders unread'
    if not orders['count']:
        return ' · no open orders'
    return f' · open orders: {orders["count"]}, oldest {orders["oldest"]} at {orders["at"]}'


def _restarts_text(restarts) -> str:
    if not restarts:
        return ''
    return ' · restarts: ' + ', '.join(f'{row["seat"]} {row["state"]}' + (
        f' ({row["reason"]})' if row.get('reason') and row['state'] not in RESOLVED else '') for row in restarts)


def render(data: dict) -> list[str]:
    """One line for the tender, then one line for each tended ship."""
    rows = data['ships']
    lines = [f'{data["tender"]} runs {data["target"][:7]}; '
             + (f'{len(rows)} tended ship' + ('s' if len(rows) != 1 else '') if rows else 'it tends no proved ship')]
    for row in rows:
        name, state = row['ship'], row['disposition']
        commit = (row['commit'] or '')[:7]
        if state in ('synced', 'current'):
            head = f'synced to {commit}' if state == 'synced' else f'already on {commit}'
            text = ' · '.join((head, _pins_text(row['pins']))) + _restarts_text(row['restarts']) + \
                ' · ' + _doctor_text(row['doctor']) + (' · still to do' if row.get('open') else ' · done')
        elif state in ('busy', 'uncertain'):
            waited = f' after {row["waited"]:.0f}s' if row['waited'] else ''
            text = f'{state}, left undisturbed{waited}: {row["reason"]}'
        elif state == 'passed over':
            text = f'passed over: {row["reason"]}'
        else:
            where = f'still on {commit}' if commit and row['commit'] == row['before'] else (
                f'observed on {commit}' if commit else 'copy unknown')
            text = f'failed and {where}: {row["reason"]}'
        lines.append(f'{name}: {text}' + _orders_text(row.get('orders')))
    return lines
