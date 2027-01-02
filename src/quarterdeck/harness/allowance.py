"""The optional status read beside a record meter. Only the child reads the sign-in or talks to the provider."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
import http.client
import json
import os
import signal
import sys
import time

from . import codex_usage
from .limits import Usage

RECORD = 'Codex record'
STATUS = 'Codex status'
LIMIT = 64 * 1024
TIMEOUT = 15
UNMEASURED = 'Codex status failed: declared release unverified or route unmeasured'
CHANGED = 'Codex status failed: pool or sign-in changed'
UNAVAILABLE = 'Codex status failed: subscription sign-in unavailable'
REFUSED = 'Codex status failed: authorization refused'
FAILED = 'Codex status failed: request unsuccessful'
INVALID = 'Codex status failed: invalid observation'
INTERRUPTED = 'Codex status failed: read interrupted'
ERRORS = (UNMEASURED, CHANGED, UNAVAILABLE, REFUSED, FAILED, INVALID, INTERRUPTED)
# Only these verified packages can rely on the record alone. An unknown release still fails visibly.
RECORD_ONLY = frozenset({'0.180.0'})
SKIPPED = 'skipped (no measured status route for this Codex release)'


class RecordOnly(Usage):
    """The child verified the package and made no request. There is no new usage attempt."""


def from_record(reader, usage):
    if getattr(reader, 'name', None) == 'codex':
        return replace(usage, windows=tuple(replace(w, bucket_name=RECORD) for w in usage.windows))
    return usage


def supported(reader, pool):
    return (getattr(reader, 'name', None) == 'codex' and pool.kind == 'subscription'
            and pool.provider == 'openai' and pool.config_dir is not None)


def generation(pool):
    """Transient metadata only. Recheck at the service writer as well as on both sides of the GET."""
    info = (pool.config_dir / 'auth.json').lstat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _verified_version(ship) -> str | None:
    """Verify the pin and package layout for both active and record-only releases."""
    from . import codex_release

    try:
        pin = ship.program_pins['codex']
        version = codex_release.active_version(pin)
        if pin.name != 'codex' or (version not in codex_release.STATUS_PATHS and version not in RECORD_ONLY):
            return None
        pin.verified()
        with (pin.bundle / 'codex-package.json').open('rb') as stream:
            layout = json.loads(stream.read(LIMIT + 1), object_pairs_hook=_unique)
            if (stream.tell() <= LIMIT and layout['version'] == version
                    and layout['entrypoint'] == str(codex_release.ENTRY)
                    and layout['target'] == codex_release.RELEASE_DIRECTORY.fullmatch(pin.bundle.name)[2]):
                return version
    except Exception:
        return None
    return None


def measured(ship) -> str | None:
    """The verified package's active path, if any."""
    from . import codex_release

    return codex_release.STATUS_PATHS.get(_verified_version(ship))


def _headers(pool):
    from . import codex_sign_in

    data = json.loads(codex_sign_in._snapshot(pool.config_dir / 'auth.json'), object_pairs_hook=_unique)
    if (data.get('auth_mode') not in codex_sign_in.SUBSCRIPTION
            or any(data.get(name) is not None for name in codex_sign_in.OTHER_ACCESS)):
        raise ValueError
    tokens = data['tokens']
    access, account = tokens['access_token'], tokens['account_id']
    if not all(isinstance(value, str) and value and value.isascii() and value.isprintable() and ' ' not in value
               for value in (access, account)):
        raise ValueError
    return {'Authorization': 'Bearer ' + access, 'ChatGPT-Account-Id': account,
            'Accept': 'application/json', 'User-Agent': 'quarterdeck/usage-observation'}


def _retry(value, now):
    if value is None:
        return None
    try:
        seconds = int(value) if value.isdigit() else (parsedate_to_datetime(value) - now).total_seconds()
        return min(3600, max(300, seconds))
    except Exception:
        return 3600


def _slot(slot):
    if slot is None:
        return None
    seconds = slot['limit_window_seconds']
    if type(seconds) is not int or seconds not in (18000, 604800):
        raise ValueError
    return dict(window_minutes=seconds // 60, used_percent=slot['used_percent'], resets_at=slot['reset_at'])


def _snapshot(slots, at):
    usage = codex_usage.snapshot(slots, at)
    if len({w.name for w in usage.windows}) != len(usage.windows):
        raise ValueError
    if any(w.error for w in usage.windows):
        # A proved full meter still blocks. A malformed sibling cannot prove absence or open a pool.
        if not any(w.used == 1 for w in usage.windows):
            raise ValueError
        return replace(usage, error=INVALID)
    return usage


def _response(response, sent, account):
    if response.status != 200:
        error = REFUSED if response.status in (401, 403) else FAILED
        return dict(error=error, retry=_retry(response.getheader('Retry-After'), datetime.now(UTC)))
    try:
        raw = response.read(LIMIT + 1)
        dates = response.headers.get_all('Date')
        if len(raw) > LIMIT or len(dates) != 1:
            raise ValueError
        at = parsedate_to_datetime(dates[0]).astimezone(UTC)
        if format_datetime(at, usegmt=True) != dates[0] or not sent.replace(microsecond=0) <= at <= datetime.now(UTC):
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique)
        if data.get('account_id', account) != account:
            raise ValueError
        limits = data['rate_limit']
        if limits.get('limit_id', 'codex') != 'codex' or data.get('limit_id', 'codex') != 'codex':
            raise ValueError
        slots = {}
        for key in ('primary', 'secondary'):
            try:
                slot = _slot(limits[key + '_window'])
                if slot is None or not codex_usage.snapshot({'primary': slot, 'secondary': None}, at).windows[0].error:
                    slots[key] = slot
            except (KeyError, TypeError, ValueError):
                pass  # leave the slot missing, distinct from an explicit null
        usage = _snapshot(slots, at)
        return dict(at=at.isoformat(), slots=slots, error=usage.error)
    except Exception:
        return dict(error=INVALID)


def read(pool, current, path):
    """One direct GET. No redirect handler, automatic retry, renewal or writeback."""
    try:
        before = generation(pool)
        headers = _headers(pool)
        if before != generation(pool) or not current():
            return dict(error=CHANGED)
    except Exception:
        return dict(error=UNAVAILABLE)
    try:
        connection = http.client.HTTPSConnection('chatgpt.com', timeout=5)
        try:
            sent = datetime.now(UTC)
            connection.request('GET', path, headers=headers)
            result = _response(connection.getresponse(), sent, headers['ChatGPT-Account-Id'])
        finally:
            connection.close()
    except Exception:
        result = dict(error=FAILED)
    try:
        if before == generation(pool) and current():
            return dict(result, generation=before)
    except Exception:
        pass
    return dict(error=CHANGED, retry=result.get('retry'))


def decode(raw, pool, started, now):
    """Only normalized evidence can reach the ledger. A late refresh invalidates even a completed response."""
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if 'skipped' in data:
            if data.keys() != {'skipped'} or data['skipped'] not in RECORD_ONLY:
                raise ValueError
            return RecordOnly((), started, called=False)
        error = data.get('error')
        retry = data.get('retry')
        if retry is not None and not (type(retry) in (int, float) and 300 <= retry <= 3600):
            raise ValueError
        if 'generation' in data:
            try:
                if data['generation'] != generation(pool):
                    error = CHANGED
            except OSError:
                error = CHANGED
        if error in ERRORS and not (error == INVALID and 'slots' in data):
            return Usage((), started, error, retry_after=retry, called=error not in (UNMEASURED, UNAVAILABLE))
        at = datetime.fromisoformat(data['at'])
        if ('generation' not in data or not started.replace(microsecond=0) <= at <= now
                or not set(data['slots']) <= {'primary', 'secondary'}):
            raise ValueError
        usage = _snapshot(data['slots'], at)
        if usage.error != error:
            raise ValueError
        return replace(usage, windows=tuple(replace(w, bucket_name=STATUS) for w in usage.windows))
    except Exception:
        return Usage((), started, INVALID)


def _worker(folder, name, stamp, deadline, parent):
    import ctypes
    from .. import pool_fence, ship
    from ..service import ship_file_stamp

    remaining = float(deadline) - time.monotonic()
    if remaining <= 0:
        return dict(error=INTERRUPTED)
    signal.setitimer(signal.ITIMER_REAL, min(TIMEOUT, remaining))
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        return dict(error=INTERRUPTED)
    declared = ship.load(folder)
    pool = declared.pools[name]
    expected = tuple(json.loads(stamp))

    def current():
        return (time.monotonic() < float(deadline) and ship_file_stamp(declared) == expected
                and pool_fence.refusal(pool) is None and not pool_fence.fenced(pool))

    if pool.kind != 'subscription' or pool.provider != 'openai' or not current():
        return dict(error=CHANGED)
    return observe(declared, pool, current)


def observe(declared, pool, current):
    from . import codex_release

    version = _verified_version(declared)
    if version is None:
        return dict(error=UNMEASURED)
    if not current():
        return dict(error=CHANGED)
    path = codex_release.STATUS_PATHS.get(version)
    if path:
        return read(pool, current, path)
    if version in RECORD_ONLY:
        return dict(skipped=version)
    return dict(error=UNMEASURED)


if __name__ == '__main__':
    try:
        result = _worker(*sys.argv[1:])
        print(json.dumps(result, allow_nan=False))
    except Exception:
        print(json.dumps(dict(error=INTERRUPTED)))
