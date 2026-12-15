"""Bring a ship back when its own tmux server has gone: proved, bounded, and through qd up's own path.

A seat counts as formerly up while its launch.json exists; qd down deletes it, so a finished down is never
resurrected. A down that is not finished yet keeps launch.json, so recovery leaves down every seat that today's own
records show was being taken down (``down_hold``): a retirement record in any form, a refused relaunch, or a held
sandbox. It uses no attempt for it and starts nothing; the ordinary retirement step settles it, and a restart's own
intent finishes a restart once its old launch is retired (relaunch_intent). Two crash windows leave launch.json
alone, as a real loss does, and recover as before: inside qd down after its pane closed and before its retirement
record was written, and inside a retirement after that record was removed and before launch.json was. The server
counts as gone only when its explicit socket is absent or refuses a connection and every formerly-up launch's
process is dead, so no second owner can exist. Anything else is unknown and starts nothing.
At most two attempts in an hour, each written durably before any effect: a crash counts, a clock that runs
backwards counts as exhausted, and a third attempt or any bring-up that is not whole stops until a person runs
qd up (law: nothing-waits-silently; law: context-is-cache).
A pass that meets a seat's lifecycle claim says so and waits (LIFECYCLE_BUSY). A whole qd down that ends every seat
and stops the service leaves no pass to settle that note, so the down retires it itself (retire_after_down), under the
service lock and every seat's claim, and only that note: a partial, failed or uncertain down keeps it.
"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import stat

from . import durable, relaunch_intent, resting_failover, trusted_files
from .ship import Ship, ShipError

FORMAT = 1
LIMIT = 2  # attempts within WINDOW
WINDOW = timedelta(hours=1)
KEEP = 8  # attempts kept on file
CLEARED = 'cleared by qd up'
# The transient note a pass leaves when it meets a seat's lifecycle claim (pass_once): retired after a whole down.
LIFECYCLE_BUSY = re.compile(r'(?P<seat>[^\s;]+) lifecycle busy; waiting, no attempt used')


def state_path(runtime: Path) -> Path:
    return runtime / 'recovery' / 'ship-server.json'


def read(runtime: Path) -> dict:
    """The saved state; absent is empty. Malformed raises: it is never read as empty."""
    try:
        data = json.loads(state_path(runtime).read_text())
    except FileNotFoundError:
        return dict(format=FORMAT, attempts=[], stopped=None, unknown=None, held=[])
    except (OSError, ValueError, UnicodeError):
        raise ShipError('ship server recovery state unreadable; inspect runtime/recovery/ship-server.json') from None
    if (not isinstance(data, dict) or data.get('format') != FORMAT or not isinstance(data.get('attempts'), list)
            or any(not isinstance(item, dict) or not isinstance(item.get('at'), str) for item in data['attempts'])):
        raise ShipError('ship server recovery state unreadable; inspect runtime/recovery/ship-server.json')
    data.setdefault('stopped', None)
    data.setdefault('unknown', None)
    if not isinstance(data.get('held', []), list) or any(not isinstance(item, str) for item in data.get('held', [])):
        raise ShipError('ship server recovery state unreadable; inspect runtime/recovery/ship-server.json')
    data.setdefault('held', [])
    return data


def save(runtime: Path, data: dict) -> None:
    target = state_path(runtime)
    target.parent.mkdir(parents=True, exist_ok=True)
    data['attempts'] = data['attempts'][-KEEP:]
    durable.replace_file(target, json.dumps(data, indent=2, sort_keys=True) + '\n')


def now() -> datetime:
    return datetime.now(timezone.utc)


def server_gone(tmux) -> tuple[bool | None, str]:
    """True only when the explicit socket is absent or refuses; False while a server answers; None is unknown."""
    address = getattr(tmux, 'socket', None)
    if not address or not os.path.isabs(address):
        try:  # no explicit socket: a server that answers is fine, and absence cannot be proved
            return (False, 'the ship server answers') if tmux.running() else (None, 'the ship server does not answer and its socket is not explicit')
        except Exception as error:
            return None, f'the ship server is unreadable: {type(error).__name__}'
    try:
        info = os.lstat(address)
    except FileNotFoundError:
        return True, 'the ship server socket is gone'
    except OSError as error:
        return None, f'the ship server socket is unreadable: {error.strerror}'
    if not stat.S_ISSOCK(info.st_mode):
        return None, 'the ship server socket path is not a socket'
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(2)
    try:
        probe.connect(address)
    except ConnectionRefusedError:
        return True, 'the ship server socket refuses connections'
    except OSError as error:
        return None, f'the ship server socket did not answer: {error.strerror or type(error).__name__}'
    finally:
        probe.close()
    return False, 'the ship server answers'


def pid_dead(pid) -> bool | None:
    """True when no such process exists; None when it exists or cannot be judged."""
    if type(pid) is not int or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return None
    return None  # alive, or reused: either way not proved gone


def formerly_up(ship: Ship, tmux) -> tuple[list, list[str]]:
    """Declared seats whose launch.json exists, and the names of undeclared ones that have one."""
    from .seat import Seat
    members = [Seat(ship, spec, tmux) for spec in ship.seats.values()
               if trusted_files.path(ship.runtime, spec.name, trusted_files.LAUNCH).exists()]
    folder = trusted_files.root(ship.runtime)
    stray = sorted(path.parent.name for path in folder.glob(f'*/{trusted_files.LAUNCH}') if path.parent.name not in ship.seats) \
        if folder.is_dir() else []
    return members, stray


def down_hold(seat) -> str | None:
    """Why recovery leaves this seat down, or None: one of today's records shows it was being taken down. Called only
    once the seat's old launch process is proved gone. Each reading fails closed: a record that cannot be read holds."""
    from . import jail_end
    from .seat import REFUSED_RELAUNCH
    name = seat.name
    unreadable = (f'{name} stays down: the ship cannot tell whether it was being shut down, so nothing will start it '
                  f'by itself; a person decides, with qd up {name}')
    try:
        sandbox = jail_end.held(seat.trusted)
        if sandbox is not None:
            return jail_end.words(name, sandbox)
        if os.path.lexists(seat.trusted / REFUSED_RELAUNCH):
            return (f'{name} stays down: it could not be started again while its old program was still ending; '
                    f'nothing will start it until someone runs qd up {name}')
        held = seat.retiring()
    except Exception:
        return unreadable
    if held is None:
        return None
    if held['pid'] is None:
        return unreadable
    return (f'{name} stays down: it was being shut down when the ship\'s terminal server stopped; its program has '
            'ended and the shutdown is finishing; nothing will start it by itself')


def window(data: dict, moment: datetime) -> tuple[int, bool]:
    """Attempts within the last hour, and whether the clock is unknown (it reads earlier than an attempt)."""
    count, backwards = 0, False
    for item in data['attempts']:
        if item.get('outcome') == CLEARED:
            continue  # a person's clear lifts STOPPED; the automatic attempts of the hour still count
        try:
            at = datetime.fromisoformat(item['at'])
        except ValueError:
            return LIMIT, True
        if at.tzinfo is None or at > moment:
            backwards = True
        elif moment - at < WINDOW:
            count += 1
    return count, backwards


@resting_failover.reading_pass()
def pass_once(service) -> str | None:
    """One service pass: recover the ship if, and only if, its server is proved gone. Returns what it did."""
    ship, tmux, runtime = service.ship, service.tmux, service.ship.runtime
    data = read(runtime)
    if data['stopped']:
        return None  # a person's qd up clears it
    members, stray = formerly_up(ship, tmux)
    if not members:
        return _settle_unknown(runtime, data, None)
    for seat in members:  # one live formerly-up seat proves the server lives; a missing pane is the per-seat path
        try:
            if seat.is_up:
                return _settle_unknown(runtime, data, None)
        except Exception:
            continue
    gone, reason = server_gone(tmux)
    if gone is False:
        return _settle_unknown(runtime, data, None)
    if gone is None:
        return _settle_unknown(runtime, data, reason)
    launches = []
    for seat in members:
        try:
            launched = seat.launched()
        except (OSError, ValueError, TypeError, ShipError):
            return _settle_unknown(runtime, data, f'{seat.name} launch unreadable')
        if launched is None:
            continue  # taken down between the reads: a deliberate down wins
        if not pid_dead(launched.pid):
            return _settle_unknown(runtime, data, f'{seat.name} old launch process is not proved gone')
        launches.append((seat, launched))
    if not launches:
        return _settle_unknown(runtime, data, None)
    if getattr(tmux, 'legacy', False):
        # qd never starts tmux's default server. The service follows a ship whose default server holds none of
        # its sessions to its own, and the next pass recovers it there.
        return _settle_unknown(runtime, data, "the ship ran on tmux's default server; it is recovered on its own "
                                              "server once the service has followed it there")
    eligible, choosing, held = [], [], []
    for seat, proved in launches:
        try:
            with seat._lifecycle(automatic=True):
                if reason := down_hold(seat):  # first: a seat being taken down is never recovery's to start
                    held.append(reason)
                elif (relaunch_intent.pending_server_choice(ship, seat.name)
                        or resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR):
                    choosing.append(seat.name)
                elif reason := refused_hold(seat):
                    held.append(reason)
                else:
                    eligible.append((seat, proved))
        except ShipError:
            return _settle_unknown(runtime, data, f'{seat.name} lifecycle busy; waiting, no attempt used')
    if not eligible:
        told = _held(service, data, held)  # said once per change, never on every pass; an attempt's report says it
        _settle_unknown(runtime, data, None, held)  # the intent's own status names what holds the choosing seats
        return f'held: {"; ".join(held)}' if told else None
    moment = now()
    count, backwards = window(data, moment)
    if backwards or count >= LIMIT:
        data['stopped'] = ('the clock reads earlier than the last attempt' if backwards
                           else f'{count} attempts in the last hour')
        data['unknown'], data['held'] = None, held
        save(runtime, data)
        relaunch_intent.clear_all(ship, 'ship server recovery stopped', keep_server_choices=True)
        _report(service, f'ship tmux server gone; recovery stopped ({data["stopped"]}); needs a human: qd up'
                         + ''.join(f'; {reason}' for reason in held))
        return 'stopped'
    attempt = dict(at=moment.isoformat(), outcome='started', seats=[seat.name for seat, _ in eligible])
    data['attempts'].append(attempt)
    data['unknown'], data['held'] = None, held
    save(runtime, data)  # consumed before any effect: a crash after this line still counts
    from . import fresh_handoff, ship as shipmod
    from .harness import resume_target
    failures = []
    try:
        shipmod.fence(ship)
    except (OSError, ShipError) as error:
        failures.append(f'fence: {error}')
    brought, downed, new_conversations = [], [], []
    for seat, proved in eligible:
        try:
            # Membership is re-read under the same lifecycle lock as the effect, which a qd down also takes:
            # a deliberate down that finished first wins, and one that comes later waits or is refused.
            try:
                with seat._lifecycle(automatic=True):
                    if seat.launched() != proved:
                        downed.append(seat.name)
                        continue
                    if reason := down_hold(seat):  # taken down since the first reading: left down, said with the rest
                        held.append(reason)
                        data['held'] = held
                        continue
                    if (relaunch_intent.pending_server_choice(ship, seat.name)
                            or resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR):
                        choosing.append(seat.name)
                        continue
                    seat.defer_opening = True  # observe startup on a later service pass
                    with relaunch_intent.section(service, seat, 'server-recovery', resume=True):
                        seat._up_with_pool_choice(True, require_resume_target=True)
            except resume_target.Refused as error:  # refused since the first reading: left down, said with the rest
                held.append(_refused_words(seat.name, error.reason))
                data['held'] = held
                continue
            except resume_target.Unproved as error:
                if seat.session.human:
                    raise
                result = fresh_handoff.request(seat, reason=error.reason, expected_launch=proved,
                                               service=service, restart=True, pool=error.pool, immediate=False)
                if result.disposition != 'started':
                    raise ShipError(result.proof) from error
                new_conversations.append(seat.name)  # the restart already reported to the seat
            else:
                launch = seat.launched()
                if launch is not None and launch.resume is None:
                    new_conversations.append(seat.name)
                    service.store.new('report', 'ship', seat.name,
                                      f'Tmux server recovery {resume_target.NEW_CONVERSATION}.')
            brought.append(seat)
        except Exception as error:  # every seat gets its one try; the outcome names each failure
            failures.append(f'{seat.name}: {str(error)[:200]}')
    for seat in brought:
        try:
            if not seat.is_up:
                failures.append(f'{seat.name}: not up after bring-up')
        except Exception as error:
            failures.append(f'{seat.name}: up state unknown: {str(error)[:120]}')
    attempt['outcome'] = 'recovered' if not failures else 'failed: ' + '; '.join(failures)[:800]
    if failures:
        data['stopped'] = 'recovery failed: ' + '; '.join(failures)[:400]
    save(runtime, data)
    if failures:
        relaunch_intent.clear_all(ship, 'ship server recovery stopped', keep_server_choices=True)
    k = count + 1
    if failures:
        _report(service, f'ship tmux server was gone; recovery attempt {k} of {LIMIT} this hour failed '
                         f'({"; ".join(failures)[:300]}); needs a human: qd up')
        return 'failed'
    note = f'; started a new conversation for {", ".join(new_conversations)}' if new_conversations else ''
    note += f'; not declared, left alone: {", ".join(stray)}' if stray else ''
    note += f'; taken down meanwhile, left down: {", ".join(downed)}' if downed else ''
    note += f'; unfinished pool choice, left down: {", ".join(choosing)}' if choosing else ''
    note += ''.join(f'; {reason}' for reason in held)
    _report(service, f'ship tmux server was gone; recovered {len(brought)} seat(s) '
                     f'({", ".join(seat.name for seat in brought)}), attempt {k} of {LIMIT} this hour{note}')
    return 'recovered'


def _settle_unknown(runtime: Path, data: dict, reason: str | None, held: list[str] | None = None) -> str | None:
    """Save the reading when it changed: an unknown server's reason, and the seats left down (none unless given)."""
    held = held or []
    if data.get('unknown') != reason or data.get('held', []) != held:
        data['unknown'], data['held'] = reason, held
        save(runtime, data)
    return f'unknown: {reason}' if reason else None


def retire_after_down(ship: Ship, tmux) -> str | None:
    """After a whole qd down that ended every seat and stopped the service: retire a pass's transient note that it met a
    seat's lifecycle claim (LIFECYCLE_BUSY), which no later pass of the stopped service would settle. Returns the note
    it retired, or None, which leaves everything as it was.

    Only that note goes, and only on a proved complete whole down. A first reading, with no lock taken, finds an
    eligible note or leaves at once: the common path creates no lock. Then, under the ship's service lock (no service
    runs or starts meanwhile) and every declared seat's lifecycle claim (no seat's up or down runs meanwhile), the
    state is read again and must be byte for byte the first reading; no launch may be left, by a strict reading
    (_no_launch_left); and no seat may be held by a down still finishing (down_hold). It writes the state back with
    only the note gone: its attempts, however many (save would trim them), the seats it holds down, and everything else
    as they were. A stopped recovery, any other unknown reason or a note that is not text, a note naming no seat of
    this ship, a service or a seat transition that holds its lock, a changed state, and any record that cannot be read
    are all kept."""
    from . import lifecycle, servicectl
    from .seat import Seat
    runtime = ship.runtime
    try:
        first = _eligible(ship, runtime)
        if first is None:
            return None
        with ExitStack() as locks:
            locks.enter_context(servicectl.acquire_lock(runtime))
            for name in sorted(ship.seats):
                locks.enter_context(lifecycle.claim(runtime, name))
            again = _eligible(ship, runtime)
            if again is None or again[0] != first[0]:
                return None  # changed since the first reading: kept for its writer's next reading
            raw, data, note = again
            if not _no_launch_left(ship):
                return None
            if any(down_hold(Seat(ship, spec, tmux)) is not None for spec in ship.seats.values()):
                return None
            data['unknown'] = None
            durable.replace_file(state_path(runtime), json.dumps(data, indent=2, sort_keys=True) + '\n')
            return note
    except (OSError, ValueError, ShipError):
        return None


def _eligible(ship: Ship, runtime: Path) -> tuple[bytes, dict, str] | None:
    """The saved state's bytes, its reading and its note, where it holds a lifecycle-busy note for a seat of this ship
    and no stop; None for everything else, an absent or unreadable state included."""
    try:
        raw = state_path(runtime).read_bytes()
        data = read(runtime)
    except (OSError, ShipError):
        return None
    note, stopped = data.get('unknown'), data.get('stopped')
    if stopped is not None or not isinstance(note, str) or raw != state_path(runtime).read_bytes():
        return None
    found = LIFECYCLE_BUSY.fullmatch(note)
    return (raw, data, note) if found is not None and found['seat'] in ship.seats else None


def _no_launch_left(ship: Ship) -> bool:
    """For a down's retirement alone, strictly: every declared seat's launch file is proved absent (lstat finds no
    entry; a dangling link or an unreadable folder is not absence), and the trusted folder lists no undeclared seat
    with any entry at its launch file. Anything that cannot be read is not absence."""
    for name in ship.seats:
        try:
            os.lstat(trusted_files.path(ship.runtime, name, trusted_files.LAUNCH))
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    try:
        entries = list(os.scandir(trusted_files.root(ship.runtime)))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    for entry in entries:
        if entry.name in ship.seats:
            continue
        try:
            os.lstat(os.path.join(entry.path, trusted_files.LAUNCH))
        except (FileNotFoundError, NotADirectoryError):
            continue  # no launch there, or not a seat's folder at all
        except OSError:
            return False
        return False
    return True


def refused_hold(seat) -> str | None:
    """Why recovery leaves this seat down for a refusal: its resume would continue a conversation its provider refused,
    or one that cannot be told apart from it (refusal.resume_hold). A hand, which never resumes, is not held by it."""
    if not seat.resumable():
        return None
    try:
        reason = seat.resume_refused()
    except Exception as error:  # an unreadable reading holds, as down_hold's do
        reason = f'{seat.name}: its refusal reading failed ({type(error).__name__})'
    return _refused_words(seat.name, reason) if reason else None


def _refused_words(name: str, reason: str) -> str:
    return f'{name} stays down: {reason.removeprefix(f"{name}: ")}'


def _held(service, data: dict, held: list[str]) -> bool:
    """Report the seats left down to the systems seats (or the desk) when that set changes: once, never each pass."""
    if not held or data.get('held', []) == held:
        return False
    _report(service, 'ship tmux server gone; ' + '; '.join(held))
    return True


def _report(service, text: str) -> None:
    from . import alarms
    ship = service.ship
    desks = [spec.name for spec in ship.seats.values() if spec.role == 'desk']
    for name in alarms.systems(service) or desks:
        service.store.new('report', 'ship', name, text)


def status(runtime: Path) -> list[str]:
    """Status-line facts: STOPPED needs a human; an unknown server is said, never silent."""
    try:
        data = read(runtime)
    except ShipError as error:
        return [str(error)]
    lines = []
    if data['stopped']:
        lines.append(f'ship server gone: recovery stopped ({data["stopped"]}); needs a human: qd up')
    elif data['unknown']:
        lines.append(f'ship server unknown: {data["unknown"]}')
    lines += data['held']  # the desk's words as they are, each while it lasts
    return lines


def clear_by_person(runtime: Path) -> str | None:
    """A person's qd up of the whole ship clears a stopped recovery and says so."""
    try:
        data = read(runtime)
    except ShipError:
        return None
    if not data['stopped']:
        return None
    data['attempts'].append(dict(at=now().isoformat(), outcome=CLEARED, seats=[]))
    data['stopped'], data['unknown'] = None, None
    save(runtime, data)
    return 'ship server recovery cleared by qd up'
