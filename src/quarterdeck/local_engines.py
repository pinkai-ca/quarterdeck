"""Watch ship-declared local model units for a stalled engine.

The ship file names the units. A ship that names none is left alone, and a unit systemd
does not report as enabled is not checked. Each pass starts on a 30 second cadence, on
this watch's own thread, so a slow read does not wait behind delivery and delivery does
not wait behind a read. The read is the unit's systemd identity, its /health and its
/metrics. It sends no model request.

Prometheus writes integral totals as decimals and scientific values. A reading accepts a
finite nonnegative integer in those forms, with no rounding, and sums each series by its
own name. Extra digits that are not an integer, and a wanted row with broken whitespace,
are missing data. The watch holds: it does not restart, and it does not call that healthy.

A stall is running work whose prompt-token total and generation-token total both stay put
for STALL_S. That rule is conservative and is not validated on any engine the ship runs:
every saved reading records ``stall_rule`` as ``unvalidated``. Readings keep those totals,
the unit's identity and the clocks. They do not keep a metrics body or any request.

A gap, a changed process, or a counter that went backwards starts the stall clock over.
The stall stays alarmed through a gap and through a media hold until a healthy reading.
Queued work does not clear it, and a gap does not restart. Missing data and a long start
are alarmed and never restarted. A unit that is inactive or failed, with both endpoints
down for DOWN_S, is alarmed. An exit stays with systemd: this watch does not start a unit.

A confirmed stall may be restarted once. The attempt is forced to disk first. The ship-
declared reader must then say ``free`` for that card, the service must still be up, the
declaration must still name this unit, and the process must still be the one that stalled.
Each of those gates reads the current ship, including the reader path and the whole card
mapping. A replaced ship with a different reader or mapping, or a ship that cannot be
read, refuses the attempt and the restart command. Anything else holds. A media hold is
its own phrase until a later reading. The attempt blocks another restart of that stall,
including after a service restart, and a later stall waits out COOLDOWN_S from the attempt.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
from urllib.parse import urlsplit

PERIOD = 30.0
STALL_S = 2400
DOWN_S = 150
# A start that is still unreachable after this long is a long start. It is the same
# confirm window as a down unit, not a measurement of time to listen. Initialization
# duration is not used: it understates the time until the port answers.
LONG_START_S = 150
COOLDOWN_S = 600
# Longer than one cadence plus one delayed check of the same engine. A service restart
# inside this span keeps the clocks it saved. The cadence is start to start, so the wait
# after a pass is only what remains of PERIOD.
GAP_S = 50
SHOW_TIMEOUT = 2
HTTP_TIMEOUT = 4
RESTART_TIMEOUT = 5
# The reader's worst case is 12 seconds. This sits above that so a finished read is kept.
MEDIA_TIMEOUT = 15
MAX_BODY = 1_048_576
_MAX = 10**18
DIRECTORY = 'local-engines'
_READINGS = 'readings'
_PROPERTIES = ('LoadState', 'ActiveState', 'SubState', 'UnitFileState', 'MainPID', 'InvocationID')
_SAMPLE = re.compile(
    r'^(?P<name>[A-Za-z_:][A-Za-z0-9_:]*)(?:\{.*\})?[ \t]+'
    r'(?P<value>[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
    r'(?:[ \t]+[0-9]+)?[ \t]*$')
_WANTED = {
    'vllm:num_requests_running': 'running',
    'vllm:num_requests_waiting': 'waiting',
    'vllm:prompt_tokens_total': 'prompt',
    'vllm:generation_tokens_total': 'generation',
}
_PHRASE = re.compile(
    r'[a-z][a-z0-9-]{0,31} (?:stalled|down|queued|unknown|long start|media hold)\Z')
_INVOCATION = re.compile(r'[0-9a-f]{32}\Z')


class Unreadable(Exception):
    """A saved reading that must not be replaced, and must not authorize a restart."""


def _fresh():
    return {
        'format': 1,
        'stall_rule': 'unvalidated',
        'pid': None,
        'invocation': None,
        'prompt': None,
        'generation': None,
        'running': None,
        'waiting': None,
        'observed': None,
        'frozen_since': None,
        'down_since': None,
        'start_since': None,
        'attempt': None,
        'unresolved': False,
        'alarm': False,
        'issued': False,
        'gaps': 0,
        'samples': 0,
        'media_holds': 0,
        'recheck_holds': 0,
    }


def _count(value):
    if type(value) is not int or not 0 <= value <= _MAX:
        raise Unreadable()
    return value


def _optional_count(value):
    return None if value is None else _count(value)


def _load(path: Path) -> dict:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return _fresh()
    except OSError as error:
        raise Unreadable() from error
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as error:
        raise Unreadable() from error
    if not isinstance(data, dict) or data.get('format') != 1:
        raise Unreadable()
    state = _fresh()
    try:
        pid, invocation = data.get('pid'), data.get('invocation')
        if pid is not None and (not isinstance(pid, str) or not re.fullmatch(r'[0-9]{1,16}', pid)):
            raise Unreadable()
        if invocation is not None and (not isinstance(invocation, str) or not _INVOCATION.fullmatch(invocation)):
            raise Unreadable()
        state['pid'] = pid
        state['invocation'] = invocation
        for key in ('prompt', 'generation', 'running', 'waiting', 'observed', 'frozen_since', 'down_since',
                    'start_since', 'attempt'):
            state[key] = _optional_count(data.get(key))
        for key in ('unresolved', 'issued'):
            if type(data.get(key)) is not bool:
                raise Unreadable()
            state[key] = data[key]
        alarm = data.get('alarm', False)
        if type(alarm) is not bool:
            raise Unreadable()
        state['alarm'] = alarm
        for key in ('gaps', 'samples', 'media_holds', 'recheck_holds'):
            state[key] = _count(data.get(key, 0))
    except (TypeError, AttributeError) as error:
        raise Unreadable() from error
    return state


def _replace(path: Path, data: bytes, *, durable: bool = False) -> None:
    """Put ``data`` at ``path`` whole. Only a restart attempt forces the write to disk."""
    temporary = path.with_name(f'.{path.name}.{secrets.token_hex(4)}.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        if durable:
            os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    os.close(descriptor)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)
    if not durable:
        return
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _folder(runtime: Path) -> Path:
    path = runtime / DIRECTORY
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    readings = path / _READINGS
    readings.mkdir(mode=0o700, exist_ok=True)
    os.chmod(readings, 0o700)
    return path


def _reading(folder: Path, name: str) -> Path:
    return folder / _READINGS / f'{name}.json'


def _save(path: Path, state: dict, *, durable: bool = False) -> None:
    state['stall_rule'] = 'unvalidated'
    _replace(path, json.dumps(state, sort_keys=True).encode('ascii') + b'\n', durable=durable)


def _save_status(path: Path, lines: list[str]) -> None:
    payload = {'format': 1, 'lines': lines}
    try:
        current = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        current = None
    if current == payload:
        return
    _replace(path, json.dumps(payload, sort_keys=True).encode('ascii') + b'\n')


def _quiet_status(folder: Path) -> None:
    """Drop a phrase file left by an engine this ship no longer declares. Do not create one."""
    path = folder / 'status.json'
    if path.is_file():
        _save_status(path, [])


def status(ship) -> list[str]:
    """Operational phrases from the last check. Absence is quiet. A bad file is named."""
    path = ship.runtime / DIRECTORY / 'status.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError, ValueError):
        return ['local engines unreadable']
    if not isinstance(data, dict) or data.get('format') != 1 or not isinstance(data.get('lines'), list):
        return ['local engines unreadable']
    if len(data['lines']) > 32 or any(not isinstance(line, str) or not _PHRASE.fullmatch(line) for line in data['lines']):
        return ['local engines unreadable']
    from . import render_lend
    quiet = {e.name for e in getattr(ship, 'local_engines', ()) if render_lend.suspended(ship, e)}
    return [line for line in data['lines'] if line.split()[0] not in quiet]


def parse_show(stdout: str, returncode: int) -> dict | None:
    """The identity fields of one ``systemctl show``. ``None`` when the unit is not installed."""
    values = {}
    for line in stdout.splitlines():
        key, separator, value = line.partition('=')
        if not separator or key not in _PROPERTIES or key in values:
            raise ValueError('unit property')
        values[key] = value
    if (returncode in (0, 1) and values.get('LoadState') == 'not-found'
            and values.get('ActiveState') == 'inactive'):
        return None
    if returncode or set(values) != set(_PROPERTIES) or values['LoadState'] != 'loaded':
        raise ValueError('unit state')
    if not re.fullmatch(r'[0-9]{1,16}', values['MainPID']):
        raise ValueError('pid')
    invocation = values['InvocationID'].lower()
    if invocation and not _INVOCATION.fullmatch(invocation):
        raise ValueError('invocation')
    return {
        'enabled': values['UnitFileState'] == 'enabled',
        'active': values['ActiveState'],
        'pid': values['MainPID'],
        'invocation': invocation,
    }


def show_unit(unit: str) -> dict | None:
    from .unit_hold import valid_unit

    if not valid_unit(unit) or not unit.endswith('.service'):
        raise ValueError('unit')
    try:
        result = subprocess.run(
            ['systemctl', '--user', 'show', '--property=' + ','.join(_PROPERTIES), '--', unit],
            capture_output=True, text=True, timeout=SHOW_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('unit state') from error
    return parse_show(result.stdout, result.returncode)


def _integral(text: str) -> int | None:
    """A finite nonnegative integer. Decimal and scientific text are exact: nothing is rounded.

    ``normalize`` rounds to the ambient precision, so a long fractional value can look integral.
    The value must already equal its integral value before it becomes an int.
    """
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0 or number > _MAX:
        return None
    integral = number.to_integral_value()
    if number != integral:
        return None
    return int(integral)


def parse_metrics(body: bytes) -> dict | None:
    """Sum the four vLLM series by name. Any missing or unreadable series is missing data."""
    try:
        text = body.decode('utf-8')
    except UnicodeError:
        return None
    found = {name: [] for name in _WANTED.values()}
    for raw in text.splitlines():
        if raw.startswith('#'):
            continue
        line = raw.strip(' \t')
        if not line or line.startswith('#'):
            continue
        match = _SAMPLE.fullmatch(raw)
        if match is None:
            head = line.split('{', 1)[0].split()
            if head and head[0] in _WANTED:
                return None
            continue
        key = _WANTED.get(match.group('name'))
        if key is None:
            continue
        value = _integral(match.group('value'))
        if value is None:
            return None
        found[key].append(value)
    totals = {}
    for key, values in found.items():
        if not values:
            return None
        total = sum(values)
        if total > _MAX:
            return None
        totals[key] = total
    return totals


def fetch(url: str, timeout: float):
    """GET one declared loopback URL. ``None`` when it cannot be read. The body is not kept by the caller."""
    parts = urlsplit(url)
    if (parts.scheme != 'http' or parts.hostname not in ('127.0.0.1', 'localhost') or parts.port is None
            or parts.username or parts.password or parts.query or parts.fragment or parts.path not in
            ('/health', '/metrics')):
        return None
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        connection.request('GET', parts.path)
        reply = connection.getresponse()
        body = reply.read(MAX_BODY + 1)
        return reply.status, body
    except (OSError, http.client.HTTPException, TimeoutError, ValueError):
        return None
    finally:
        connection.close()


def _live(source):
    """The ship a gate sees now. A callable is the live service ship; a failure is unreadable."""
    try:
        ship = source() if callable(source) else source
    except Exception:
        return None
    return ship


def _binding(ship, engine) -> tuple | None:
    """The reader and the whole card mapping, while this engine is still declared."""
    if ship is None or engine is None:
        return None
    try:
        engines = tuple(getattr(ship, 'local_engines', ()) or ())
        media = getattr(ship, 'local_media', None)
        reader = getattr(media, 'reader', None)
        cards = tuple(getattr(media, 'cards', ()) or ())
        pairs = tuple((name, token) for name, token in cards)
    except Exception:
        return None
    if engine not in engines or not isinstance(reader, str) or not reader:
        return None
    if any(not isinstance(name, str) or not isinstance(token, str) or not token for name, token in pairs):
        return None
    if engine.card not in dict(pairs):
        return None
    return (reader, pairs)


def _card_view(ship, card: str) -> tuple | None:
    """Reader, this card's id, and the whole mapping. The id is passed to the reader unchanged."""
    if ship is None or not isinstance(card, str):
        return None
    try:
        media = getattr(ship, 'local_media', None)
        reader = getattr(media, 'reader', None)
        cards = tuple(getattr(media, 'cards', ()) or ())
        pairs = tuple((name, token) for name, token in cards)
    except Exception:
        return None
    if not isinstance(reader, str) or not reader:
        return None
    token = dict(pairs).get(card)
    if not isinstance(token, str) or not token:
        return None
    return (reader, token, pairs)


def read_media(source, card: str, run) -> str:
    """One read of the ship-declared reader. ``free`` is the only word that permits a restart.

    The command is ``/usr/bin/python3 -I <reader> --once --uuid <id>``. The id is the declared
    card token, unchanged. Stdout is one word: ``free`` exits 0, ``playing`` exits 1, and
    ``unknown`` exits 2. Any other answer holds. ``source`` may be the ship or a callable that
    returns the ship now. A change of reader or mapping, before the command or after it, holds.
    The reader is not run when the current ship declares no path or no id for this card.
    """
    bound = _card_view(_live(source), card)
    if bound is None or _card_view(_live(source), card) != bound:
        return 'unknown'
    reader, token, _pairs = bound
    command = ['/usr/bin/python3', '-I', reader, '--once', '--uuid', token]
    try:
        result = run(command, capture_output=True, timeout=MEDIA_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'unknown'
    if _card_view(_live(source), card) != bound:
        return 'unknown'
    stdout = getattr(result, 'stdout', b'')
    code = getattr(result, 'returncode', None)
    if not isinstance(stdout, (bytes, bytearray)) or type(code) is not int:
        return 'unknown'
    if stdout.endswith(b'\n'):
        stdout = stdout[:-1]
    if stdout == b'free' and code == 0:
        return 'free'
    if stdout == b'playing' and code == 1:
        return 'playing'
    if stdout == b'unknown' and code == 2:
        return 'unknown'
    return 'unknown'


def restart_unit(unit: str) -> None:
    from .unit_hold import valid_unit

    if not valid_unit(unit) or not unit.endswith('.service'):
        raise ValueError('unit')
    try:
        result = subprocess.run(
            ['systemctl', '--user', 'restart', '--no-block', '--', unit],
            capture_output=True, timeout=RESTART_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError('restart refused') from error
    if result.returncode != 0:
        raise OSError('restart refused')


def _up(reply) -> bool:
    return isinstance(reply, tuple) and len(reply) == 2 and type(reply[0]) is int and 200 <= reply[0] < 300


def _stable(shown) -> bool:
    return shown['pid'] != '0' and bool(_INVOCATION.fullmatch(shown['invocation']))


def _gap(state, now) -> bool:
    observed = state['observed']
    return observed is not None and (now < observed or now - observed > GAP_S)


def _cooldown(state, now) -> bool:
    attempt = state['attempt']
    if attempt is None:
        return True
    if now < attempt:
        return False
    return now - attempt >= COOLDOWN_S


def _restart_open(state, now) -> bool:
    """A consumed stall stays consumed until a healthy reading clears it."""
    if state['attempt'] is not None and state['unresolved']:
        return False
    return _cooldown(state, now)


def _phrase(name: str, state: dict, kind: str) -> str | None:
    if state['alarm'] or state['unresolved'] or kind == 'stall':
        return f'{name} stalled'
    if kind == 'down':
        return f'{name} down'
    if kind == 'queued':
        return f'{name} queued'
    if kind == 'long-start':
        return f'{name} long start'
    if kind == 'unknown':
        return f'{name} unknown'
    return None


def _clear_clocks(state) -> None:
    state['frozen_since'] = None
    state['down_since'] = None
    state['start_since'] = None


def _baseline(state, shown, totals, now, *, running: int) -> None:
    state['pid'] = shown['pid']
    state['invocation'] = shown['invocation']
    state['prompt'] = totals['prompt']
    state['generation'] = totals['generation']
    state['running'] = totals['running']
    state['waiting'] = totals['waiting']
    state['frozen_since'] = now if running > 0 else None
    state['down_since'] = None
    state['start_since'] = None


def _engine(engine, state: dict, *, show, fetch, now: int) -> tuple[str | None, dict | None]:
    """One reading. ``None`` means the unit is not installed or not enabled, so it is not watched.

    The second value is the identity that decided a stall, and only then. A restart rechecks it.
    """
    try:
        shown = show(engine.unit)
    except (OSError, ValueError, subprocess.SubprocessError):
        state['gaps'] += 1
        _clear_clocks(state)
        state['pid'] = None
        state['invocation'] = None
        state['observed'] = now
        return 'unknown', None
    if shown is None or not shown.get('enabled'):
        return None, None
    health = fetch(engine.endpoint + '/health', HTTP_TIMEOUT)
    metrics_reply = fetch(engine.endpoint + '/metrics', HTTP_TIMEOUT)
    health_up = _up(health)
    metrics_up = _up(metrics_reply)
    totals = parse_metrics(metrics_reply[1]) if metrics_up and len(metrics_reply[1]) <= MAX_BODY else None
    gapped = False
    if _gap(state, now):
        gapped = True
        state['gaps'] += 1
        _clear_clocks(state)
        state['prompt'] = None
        state['generation'] = None
    active = shown.get('active')
    kind = 'unknown'
    if health_up and totals is not None and active in ('active', 'activating') and _stable(shown):
        state['samples'] += 1
        running, waiting = totals['running'], totals['waiting']
        same = (state['pid'] == shown['pid'] and state['invocation'] == shown['invocation']
                and state['prompt'] is not None and state['generation'] is not None)
        if not same:
            _baseline(state, shown, totals, now, running=running)
            if running == 0 and waiting > 0:
                kind = 'queued'
            elif running == 0:
                kind = 'healthy'
            else:
                kind = 'watch'  # a new process still running has not shown the stall end
        else:
            reset = totals['prompt'] < state['prompt'] or totals['generation'] < state['generation']
            advanced = totals['prompt'] > state['prompt'] or totals['generation'] > state['generation']
            state['prompt'] = totals['prompt']
            state['generation'] = totals['generation']
            state['running'] = running
            state['waiting'] = waiting
            state['down_since'] = None
            state['start_since'] = None
            if reset and running > 0:
                state['frozen_since'] = now  # the totals moved backwards: the window starts over
                kind = 'watch'
            elif advanced or running == 0:
                state['frozen_since'] = None
                kind = 'queued' if running == 0 and waiting > 0 else 'healthy'
            else:
                if state['frozen_since'] is None:
                    state['frozen_since'] = now
                kind = 'stall' if now - state['frozen_since'] >= STALL_S else 'watch'
    elif not health_up and not metrics_up and active in ('inactive', 'failed'):
        if state['down_since'] is None:
            state['down_since'] = now
        state['frozen_since'] = None
        state['start_since'] = None
        state['pid'] = shown['pid']
        state['invocation'] = shown['invocation'] or None
        kind = 'down' if now - state['down_since'] >= DOWN_S else 'quiet-down'
    elif not health_up and not metrics_up and active in ('active', 'activating'):
        if state['start_since'] is None:
            state['start_since'] = now
        state['frozen_since'] = None
        state['down_since'] = None
        state['pid'] = shown['pid']
        state['invocation'] = shown['invocation'] or None
        bound = engine.listen_seconds if engine.listen_seconds is not None else LONG_START_S
        kind = 'long-start' if now - state['start_since'] >= bound else 'quiet-start'
    else:
        if not gapped:
            state['gaps'] += 1
        _clear_clocks(state)
        state['pid'] = None
        state['invocation'] = None
        kind = 'unknown'
    if kind == 'healthy':
        state['unresolved'] = False
        state['alarm'] = False
    elif kind == 'stall':
        state['alarm'] = True
    state['observed'] = now
    return kind, shown if kind == 'stall' else None


def _same_process(again, shown) -> bool:
    return (isinstance(again, dict) and again.get('enabled') and again.get('active') in ('active', 'activating')
            and again.get('pid') == shown['pid'] and again.get('invocation') == shown['invocation']
            and _stable(again))


def _again(show, engine, shown) -> bool:
    try:
        return _same_process(show(engine.unit), shown)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _media_word(media, card: str) -> str:
    try:
        word = media(card)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 'unknown'
    return word if word in ('free', 'playing', 'unknown') else 'unknown'


def _hold(state, path: Path) -> None:
    state['recheck_holds'] += 1
    state['alarm'] = True
    _save(path, state)


def _issue(engine, state, shown, path, show, media, restart, permit) -> None:
    """The attempt is already on disk. Restart only if this same declaration and process remain."""
    if not permit(engine):
        _hold(state, path)
        return
    if _media_word(media, engine.card) != 'free' or not permit(engine) or not _again(show, engine, shown):
        _hold(state, path)
        return
    if not permit(engine):
        _hold(state, path)
        return
    try:
        restart(engine.unit)
    except (OSError, ValueError, subprocess.SubprocessError):
        _save(path, state)
        return
    state['issued'] = True
    _save(path, state)


def _check(engine, folder: Path, *, show, fetch, media, restart, now: int, permit) -> str | None:
    path = _reading(folder, engine.name)
    try:
        state = _load(path)
    except Unreadable:
        return f'{engine.name} unknown'
    try:
        kind, shown = _engine(engine, state, show=show, fetch=fetch, now=now)
    except OSError:
        return f'{engine.name} unknown'
    if kind is None:
        return None
    if kind == 'stall' and shown is not None and _restart_open(state, now):
        if not permit(engine):
            _hold(state, path)
            return _phrase(engine.name, state, 'stall')
        if _media_word(media, engine.card) != 'free':
            state['media_holds'] += 1
            state['alarm'] = True
            _save(path, state)
            return f'{engine.name} media hold'
        if not permit(engine) or not _again(show, engine, shown):
            _hold(state, path)
            return _phrase(engine.name, state, 'stall')
        state['attempt'] = now
        state['unresolved'] = True
        state['issued'] = False
        state['alarm'] = True
        _save(path, state, durable=True)  # the attempt is durable before the recheck and the command
        _issue(engine, state, shown, path, show, media, restart, permit)
        return _phrase(engine.name, state, 'stall')
    try:
        if state.get('observed') == now or state.get('unresolved') or state.get('alarm'):
            _save(path, state)
    except OSError:
        return f'{engine.name} unknown'
    return _phrase(engine.name, state, kind)


def _when(now) -> int:
    raw = now() if callable(now) else now
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise OSError('clock')
    return int(raw)


def look(ship, *, show, fetch, media, restart, now, permit=None, log=None) -> list[str]:
    """One check of each declared engine. Readers and the clock are arguments, so a test issues no probe.

    ``ship`` may be a callable. The pass opens on one reading of it. Each restart gate reads it
    again and refuses when the reader or the card mapping is no longer that opening declaration.
    """
    source = ship
    opened = _live(source)
    if opened is None:
        return []
    decide = permit
    if decide is None:
        def decide(_engine):
            return True
    base = {}

    def allows(engine) -> bool:
        try:
            accepted = bool(decide(engine))
        except Exception:
            return False
        if not accepted:
            return False
        key = getattr(engine, 'name', None)
        if key not in base:
            base[key] = _binding(opened, engine)
        try:
            current = _binding(_live(source), engine)
        except Exception:
            return False
        expected = base[key]
        return expected is not None and current == expected

    ship = opened
    engines = tuple(getattr(ship, 'local_engines', ()) or ())
    runtime = getattr(ship, 'runtime', None)
    if runtime is None:
        return []
    folder = runtime / DIRECTORY
    if not engines:
        if folder.exists():
            try:
                _quiet_status(folder)
            except OSError:
                if log is not None:
                    log('error', step='local-engines', error='status')
                return ['local engines unreadable']
        return []
    try:
        folder = _folder(runtime)
    except OSError:
        if log is not None:
            log('error', step='local-engines', error='unwritable')
        return ['local engines unreadable']
    from . import render_lend
    from .ship import ShipError

    lines = []
    for engine in engines:
        if render_lend.suspended(ship, engine):
            continue

        def guarded_restart(unit):
            # A lend may have begun during the last probe. Order the actual
            # restart request against publication, across service restarts too.
            try:
                with render_lend.engine_gate(runtime):
                    if render_lend.suspended(ship, engine) or not allows(engine):
                        raise OSError('restart held')
                    restart(unit)
            except ShipError as error:
                raise OSError('restart held') from error

        try:
            line = _check(engine, folder, show=show, fetch=fetch, media=media, restart=guarded_restart,
                          now=_when(now), permit=allows)
        except Exception:
            line = f'{engine.name} unknown'
            if log is not None:
                log('error', step='local-engines', error='check')
        if line and not render_lend.suspended(ship, engine):
            lines.append(line)
    try:
        _save_status(folder / 'status.json', [line for line in lines if _PHRASE.fullmatch(line)])
    except (OSError, ValueError):
        if log is not None:
            log('error', step='local-engines', error='status')
    return lines


class Watch:
    """The check's own thread. A pass starts every ``period`` seconds, and a service pass never waits for it."""

    def __init__(self, service, period: float = PERIOD, clock=None):
        self.service = service
        self.period = period
        self.clock = clock or time.monotonic
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, name='service-local-engines', daemon=True)

    def start(self) -> 'Watch':
        self.thread.start()
        return self

    def close(self, timeout: float = 0.2) -> None:
        self.stopping.set()
        self.thread.join(timeout=timeout)

    def _permit(self, engine) -> bool:
        if self.stopping.is_set():
            return False
        try:
            ship = self.service.ship
        except Exception:
            return False
        return _binding(ship, engine) is not None

    def run(self) -> None:
        def current():
            try:
                return self.service.ship
            except Exception:
                return None

        def media(card):
            return read_media(current, card, subprocess.run)

        # Once at startup, recover a healthy return interrupted before its check was claimed.
        from . import daily_render
        try:
            origin = current()
            if origin and origin.local_engines:
                daily_render.wake(origin)
        except Exception as error:
            self.service.log('error', step='daily-render', error=type(error).__name__)
        while not self.stopping.is_set():
            started = self.clock()
            try:
                look(current, show=show_unit, fetch=fetch, media=media,
                     restart=restart_unit, now=time.time, permit=self._permit, log=self.service.log)
            except Exception as error:
                self.service.log('error', step='local-engines', error=type(error).__name__)
            if self.stopping.is_set():
                return
            remaining = self.period - (self.clock() - started)
            if remaining > 0 and self.stopping.wait(remaining):
                return
