"""Record-first model differences and fixed, deduplicated systems notifications.

Only canonical model identities and prepared operational report intents are journaled. Native record or
screen payloads never enter this journal. Pending-control suppression comes from the one request owner.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import json
from pathlib import Path
import stat
import time

from . import trusted_files
from . import alarms, durable, post, record_owner
from .door import Door
from .harness import operational_models
from .harness.base import RecordError
from .ship import ShipError


@dataclass(frozen=True)
class Reading:
    status: str
    declared: str | None = None
    running: str | None = None
    source: str | None = None
    reason: str = ''
    version: str | None = None


class RecordModels:
    """A service's last successful model reads, keyed by seat and native file identity.

    A read made inside the filesystem timestamp tick cannot become reusable merely
    by waiting. Missing files, changed pointers and failed reads discard the old value.
    """

    def __init__(self):
        self._readings = {}

    @staticmethod
    def _stamp(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def read(self, seat, record):
        previous = self._readings.pop(seat.name, None)
        if record is None:
            return None
        started = time.time_ns()
        info = record.lstat()  # one metadata read; never follow a record link
        if not stat.S_ISREG(info.st_mode):
            return seat.harness.record_model(record)  # preserve native link handling, without caching
        stamp = self._stamp(info)
        try:
            wal_info = Path(f'{record}-wal').lstat()
        except FileNotFoundError:
            wal = None
        else:
            if not stat.S_ISREG(wal_info.st_mode):
                return seat.harness.record_model(record)
            wal = self._stamp(wal_info)
        try:
            Path(f'{record}-journal').lstat()
        except FileNotFoundError:
            pass
        else:
            return seat.harness.record_model(record)  # SQLite refuses a rollback journal
        key = seat.harness.name, record, stamp, wal
        if previous is not None and previous[0] == key:
            self._readings[seat.name] = previous
            return previous[1]
        model = seat.harness.record_model(record)
        times = (*stamp[-2:], *(wal[-2:] if wal else ()))
        if (model is not None and max(times) + post.POST_TIMESTAMP_TICK_NS
                < started <= time.time_ns()):
            self._readings[seat.name] = key, model
        return model


def _identity(harness, value, *, version, screen_effort=None):
    label = operational_models.identity(getattr(harness, 'name', None), value, version=version,
                                        screen_effort=screen_effort)
    return label if label is not None else harness.model_identity(value, version=version)


def compare(harness, declared, running, *, version=None, source=None, screen_effort=None) -> Reading:
    """Compare observed names, allowing a measured screen family where the footer leaves the tier out."""
    expected = _identity(harness, declared, version=version)
    actual = _identity(harness, running, version=version,
                       screen_effort=screen_effort if source == 'screen' else None)
    if expected is None or actual is None:
        return Reading('unknown', reason='model identity is not proved by the adapter')
    compatible = (source == 'screen' and screen_effort is None
                  and operational_models.tierless_label(getattr(harness, 'name', None), running,
                                                      version=version) == expected)
    return Reading('match' if expected == actual or compatible else 'mismatch', expected, actual, source, version=version)


def observe(seat, *, records=None) -> Reading:
    if seat.spec.model_mode == 'program-default' or not seat.spec.model:
        return Reading('not-declared', reason='the program chooses its model')
    try:
        launched, pane = seat.launched(), seat.pane()
        if (launched is None or pane is None or pane.dead
                or record_owner.launch_reader(launched) != seat.harness.name):
            return Reading('unknown', reason='current model launch is not proved')
        record = seat.record()
        try:
            model = (records.read(seat, record) if records is not None else
                     seat.harness.record_model(record) if record is not None else None)
        except (OSError, ValueError, TypeError, RecordError):
            model = None
        source, screen_effort = 'record', None
        if model is None:
            screen = Door(seat).screen()
            if screen is not None:
                model = operational_models.screen_model(seat.harness.name, screen, version=launched.version)
                screen_effort = screen.shows.get('effort')
            source = 'screen'
        current = seat.pane()
        if (seat.launched() != launched or current is None or current.dead
                or (current.id, current.pid) != (pane.id, pane.pid)):
            return Reading('unknown', reason='model source changed while reading')
        return compare(seat.harness, seat.spec.model, model, version=launched.version, source=source,
                       screen_effort=screen_effort)
    except (OSError, ValueError, TypeError, ShipError):
        return Reading('unknown', reason='model source unreadable')


def path(runtime, name):
    return trusted_files.path(runtime, name, trusted_files.MODEL_MISMATCH)


def report_intent(runtime, intent):
    try:
        message = post.Message.from_json(intent)
        if (not isinstance(message.id, str) or not message.id or Path(message.id).name != message.id
                or not alarms.report_from_ship(runtime, message)
                or message.speed is not None or message.at.tzinfo is None):
            raise ValueError('report intent')
        return message
    except (ValueError, TypeError, AttributeError, KeyError):
        raise ShipError('model mismatch report intent unsupported; retained') from None


def load(runtime, name):
    try:
        data = json.loads(path(runtime, name).read_text())
    except FileNotFoundError:
        return dict(version=1, key=None, active=False, reports=[])
    except (OSError, ValueError) as error:
        raise ShipError('model mismatch notification state unreadable; reports held') from error
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
            or type(data.get('active')) is not bool or not isinstance(data.get('reports'), list)
            or 'key' not in data
            or data.get('key') is not None and (not isinstance(data['key'], list) or len(data['key']) != 3
                                               or any(not isinstance(value, str) for value in data['key']))):
        raise ShipError('model mismatch notification state unsupported; reports held')
    key = data['key']
    if (data['active'] and key is None or key is not None and any(
            not value or len(value) > 200 or not all(char.isprintable() for char in value) for value in key)):
        raise ShipError('model mismatch identity unsupported; reports held')
    bodies = ({f'{name}: model mismatch; ship declares {key[1]}, program reports {key[2]} in its {source}'
               for source in ('record', 'screen')} if key else set())
    for intent in data['reports']:
        message = report_intent(runtime, intent)
        if message.to == name or message.body not in bodies:
            raise ShipError('model mismatch notification recipient unsupported; reports held')
    return data


def save(runtime, name, data):
    target = path(runtime, name)
    text = json.dumps(data, sort_keys=True) + '\n'
    if target.exists() and target.read_text() == text:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def publish(ship, store, intent):
    """Recover the same immutable report under recipient admission, without generating another ID."""
    runtime = store.dir.parent.parent
    message = report_intent(runtime, intent)
    target = store.dir / (message.id + '.json')
    if target.exists():
        if target.read_text() != intent:
            raise ShipError('model mismatch immutable report conflict; retained')
        return
    if '@' in message.to:
        if message.to not in alarms.tender_systems(ship):
            return
    else:
        from . import compaction
        compaction.admitting(runtime, message)
    store._write(message)


def step(service, seat, pending_model):
    """The service owns this journal; pending_model is supplied by the existing request owner."""
    runtime = seat.ship.runtime
    prior = load(runtime, seat.name)
    recipients = service.systems_recipients(seat)
    names = {seat.name, *recipients, *(post.Message.from_json(intent).to for intent in prior['reports'])}
    with ExitStack() as held:
        for name in sorted(names):
            held.enter_context(post.admission(runtime, name))
        for intent in prior['reports']:
            publish(seat.ship, service.store, intent)
        launched = seat.launched()
        expected = seat.harness.model_identity(seat.spec.model, version=launched.version if launched else None)
        if expected is not None and pending_model(seat, expected) is True:
            if prior['active']:
                prior['active'] = False
                save(runtime, seat.name, prior)
            return  # a proved matching pending control suppresses even an unreadable current model
        records = getattr(service, 'model_records', None)
        reading = observe(seat, records=records) if records is not None else observe(seat)
        if reading.status == 'unknown':
            return  # unknown cannot clear a previously observed difference
        active = reading.status == 'mismatch'
        if active:
            key = [seat.harness.name, reading.declared, reading.running]
            if key != operational_models.journal_key(prior['key'], reading.version):
                prior = dict(version=1, key=key, active=True, reports=[])
            prior['source'] = reading.source
            prior['active'] = True
            told = {post.Message.from_json(intent).to for intent in prior['reports']}
            planned = {post.Message.from_json(intent).short for intent in prior['reports']}
            _, declared, running = prior['key']
            body = (f'{seat.name}: model mismatch; ship declares {declared}, '
                    f'program reports {running} in its {reading.source}')
            for name in recipients:
                if name not in told:
                    while True:
                        message = service.store.prepare('report', post.SHIP, name, body)
                        if message.short not in planned:
                            break
                    prior['reports'].append(message.to_json())
                    told.add(name)
                    planned.add(message.short)
        else:
            prior['active'] = False
        if not path(runtime, seat.name).exists() and not active:
            return
        save(runtime, seat.name, prior)  # fixed intents precede all publication, including after restart
        for intent in prior['reports']:
            publish(seat.ship, service.store, intent)


def unrouted(ship, selected, pending_model=None):
    """Status uses the operational journal, including named differences when no systems seat is up."""
    systems = {seat.name for seat in selected if seat.spec.role == 'systems' and seat.is_up}
    lines = []
    for seat in selected:
        if systems - {seat.name}:
            continue
        try:
            data = load(ship.runtime, seat.name)
            launched = seat.launched()
            version = launched.version if launched else None
            expected = seat.harness.model_identity(seat.spec.model, version=version)
            if (expected is not None and pending_model is not None
                    and pending_model(seat, expected) is True):
                continue
            key = operational_models.journal_key(data['key'], version)
            if data['active'] and key and len(key) == 3 and key[1] == key[2]:
                # The saved difference names one identity twice once mapped: no alert. The journal stays
                # as it is until a proved reading clears it in step.
                continue
            if (data['active'] and key and seat.spec.model_mode != 'program-default'
                    and key[0] == seat.harness.name
                    and key[1] == _identity(seat.harness, seat.spec.model, version=version)):
                from .alarms import route_words
                route = route_words(data, ship.runtime)
                lines.append(f'{seat.name}: model mismatch {key[2]} / declared {key[1]}; {route}')
        except (OSError, ValueError, TypeError, ShipError):
            lines.append(f'{seat.name}: model mismatch reading unknown; no systems seat up')
    return lines
