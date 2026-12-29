"""Published status text, never evidence for a lifecycle or receipt decision."""

from datetime import datetime
import json
import hashlib
import os
from pathlib import Path
import sys
import time

from . import copy_state, file_watch, grading_panel, operational_notices, servicectl, ship as shipmod, ship_selection
from . import headlines
from .procstat import EXITED

NAME = 'status-line.json'
MAX_BYTES = 65536
MAX_AGE_NS = 3_000_000_000  # covers long actor duties; independent owner checks still run on every job
CLOCK_SKEW_NS = 50_000_000
MEDIA_GATE_BYTES = 4096


def fingerprint(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def framework_stamp():
    root = Path(__file__).parent.resolve()
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*.py')):
        digest.update(str(path.relative_to(root)).encode() + b'\0')
        digest.update(path.read_bytes() + b'\0')
    return [str(root), list(sys.version_info[:3]), digest.hexdigest()]


def process_start(pid):
    """The start time of a process that has not exited: an exited one (Z, X, x) proves no identity, so None."""
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19] if fields[0] not in EXITED else None
    except (OSError, IndexError, UnicodeError):
        return None


def fresh(wall, monotonic):
    if type(wall) is not int or type(monotonic) is not int:
        return False
    wall_age, age = time.time_ns() - wall, time.monotonic_ns() - monotonic
    return 0 <= wall_age <= MAX_AGE_NS and 0 <= age <= MAX_AGE_NS and abs(wall_age - age) <= CLOCK_SKEW_NS


def media_gates(ship):  # law: nothing-waits-silently
    """Local start delays at display time. Never publish the gate's private explanation."""
    from .status_snapshot import _bounded_bytes, _unique_object

    groups = []
    for pool in ship.pools.values():
        if pool.start_gate is None:
            continue
        try:
            raw = _bounded_bytes(pool.start_gate, MEDIA_GATE_BYTES, flags=os.O_NOFOLLOW)
            data = json.loads(raw, object_pairs_hook=_unique_object)
            state = data['state']
            if state not in ('holding', 'held-bound'):
                continue
            why = data['why']
            if not isinstance(why, str) or not why.startswith(('playing:', 'unknown:')):
                continue
            reason = 'playing' if why.startswith('playing:') else 'unknown'
            since = datetime.fromisoformat(data['since'])
            if since.utcoffset() is None:
                continue
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            continue
        card = pool.start_gate_card
        detail = f'{pool.name} {state} since {since:%H:%M}, card {card} media {reason}'
        short = 'waits' if state == 'holding' else 'limit'
        group = headlines.note(detail, f'GPU{card} {short} ({reason})')
        groups.append(group._replace(fallback=f'card {card} {state}, media {reason}'))
    return tuple(groups)


def _healthy_line(data, line, *, peer=False):
    """Only a matching structured publication may put wake instructions ahead of the service lead."""
    if not isinstance(line, str) or not line.isprintable():
        return False
    if line.startswith('service ok · '):
        if not peer or (line.endswith(headlines.SEPARATOR + headlines.POINTER)
                        and headlines.columns(line) <= headlines.WIDTH):
            return True
        if data.get('headline') is None:
            return False
    document = headlines.recover_document(data.get('headline'))
    named = document.wake_holds or any(group.reserve is not None for group in document.immediate)
    return bool(named and document.lead == 'service ok' and headlines.render(document) == line)


def _render(data, *, lead=None, notes=(), fleet=None, gates=()):
    line = data['line']
    if (lead is None and not notes and not fleet and not gates and line.endswith(headlines.SEPARATOR + headlines.POINTER)
            and headlines.columns(line) <= headlines.WIDTH):
        return line
    if data.get('headline') is not None:
        try:
            document = headlines.recover_document(data['headline'])
            if headlines.render(document) == line:
                return _render_fleet(document, fleet, lead=lead, notes=notes, gates=gates)
        except (ValueError, TypeError):
            pass  # an older or malformed layout still has its plain publication
    return _render_fleet(headlines.text_document(line), fleet, lead=lead, notes=notes, gates=gates)


def _declared_gates(folder):
    """Direct publication readers have only the ship folder."""
    try:
        return media_gates(shipmod.load(folder))
    except (shipmod.ShipError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return ()


def cached_line(folder, *, fleet=None, notes=(), gates=None):
    """A fast presentation may never hide death, a busy owner or unverified freshness."""
    folder = Path(folder).expanduser().resolve()
    runtime = folder / 'runtime'
    from . import stop_barrier
    if stop_barrier.status(runtime):
        return None
    selected = copy_state.select(folder)
    if selected.warning or (selected.qd is not None
                            and Path(sys.executable).parent.resolve() != selected.qd.parent.resolve()):
        return None  # the ordinary CLI performs the existing installed-copy handoff
    try:
        path = runtime / NAME
        if path.stat().st_size > MAX_BYTES:
            return None
        data = json.loads(path.read_text())
        line = data['line']
        if (type(data['format']) is not int or data['format'] != 1
                or not _healthy_line(data, line) or not fresh(data['wall'], data['monotonic'])):
            return None
        if (data['ship'] != fingerprint(folder / 'ship.toml') or data['framework'] != framework_stamp()
                or type(data['pid']) is not int or data['pid'] <= 0 or data['process_start'] is None):
            return None
        beat = servicectl.read_heartbeat(runtime)
        if (beat is None or beat[0] != data['pid'] or not 0 <= beat[1] <= servicectl.STALE_SECONDS
                or not servicectl.alive(runtime)  # law: nothing-waits-silently
                or process_start(beat[0]) != data['process_start']):
            return None
        from . import accounting_health, ledger_recovery, post_retirement
        if data.get('ledger_recovery') != ledger_recovery.alarms(runtime):
            return None
        if data.get('retirement') != post_retirement.reading(runtime):
            return None
        if data.get('operational_notices', []) != operational_notices.readings(runtime):
            return None
        if data.get('grading_panel', []) != grading_panel.alerts(runtime, time.time_ns() / 1e9):
            return None  # a return, a new zero or the switch to stale since publication: read again
        current = accounting_health.reading(runtime)
        if ('accounting' not in data or current == accounting_health.UNKNOWN
                or data['accounting'] != current):
            return None  # derived text cannot outrank changed or unavailable accounting evidence
        if gates is None:
            gates = _declared_gates(folder)
        return _render(data, fleet=fleet, notes=notes, gates=gates) if fresh(data['wall'], data['monotonic']) else None
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None


def published_line(folder):
    """Read a running service's rendering; None asks for independent collection."""
    return published_reading(folder)[0]


def published_reading(folder, *, status_refresh=None, notes=(), fleet=None, gates=None):
    """Return text and, when a publication expired, its age for the collector's lead.

    The lock/heartbeat are read independently even when the publication is old.
    Stale alerts remain visible, but their old service heading never claims liveness.
    """
    folder = Path(folder).expanduser().resolve()
    from . import accounting_health, stop_barrier
    runtime = folder / 'runtime'
    if gates is None:
        gates = _declared_gates(folder)
    if operational_notices.service_notice(runtime, accounting_health.WRITE_NOTICE) == accounting_health.WRITE_ALARM:
        # Both a fresh collection and an old publication can fail during a blocked commit.
        alarm = headlines.note(accounting_health.WRITE_ALARM, 'ledger write overdue')
        line = service_lead(runtime) + ' · other status unverified'
        return collected_line(line, None, notes=(alarm, *notes), fleet=fleet, gates=gates), None
    if stop_barrier.status(runtime):
        return None, None
    line = cached_line(folder, fleet=fleet, notes=notes, gates=gates)
    if line is not None:
        return line, None
    lead = service_lead(runtime)
    if lead != 'service ok' and not lead.startswith('service busy'):
        return None, None  # a stopped service cannot keep the named waits up to date
    if status_refresh is None:
        try:
            status_refresh = shipmod.load(folder).status_refresh
        except (shipmod.ShipError, OSError):
            status_refresh = shipmod.STATUS_REFRESH
    plain_ns = round((status_refresh + servicectl.STALE_SECONDS) * 1_000_000_000)
    collect_ns = round(3 * status_refresh * 1_000_000_000)
    try:
        path = runtime / NAME
        if path.stat().st_size > MAX_BYTES:
            raise ValueError('publication too large')
        data = json.loads(path.read_text())
        line = data['line']
        if (type(data['format']) is not int or data['format'] != 1
                or not _healthy_line(data, line)
                or type(data['wall']) is not int or type(data['monotonic']) is not int
                or ('written' in data and type(data['written']) is not int)
                or type(data['pid']) is not int or data['pid'] <= 0
                or not isinstance(data['process_start'], str) or not data['process_start']):
            raise ValueError('invalid publication')
        written = data.get('written')
        age = time.time_ns() - written if written is not None else -1
        if age < 0:
            return None, None  # an undated/reversed clock cannot bound reuse
        if age > collect_ns:
            return None, age // 1_000_000_000
        if data.get('operational_notices', []) != operational_notices.readings(runtime):
            return None, None
        if data.get('grading_panel', []) != grading_panel.alerts(runtime, time.time_ns() / 1e9):
            return None, None  # never the stale fallback's old grading line over the current one
        if lead == 'service ok':
            current = accounting_health.alert(accounting_health.reading(runtime))
            if current != accounting_health.alert(data.get('accounting')):
                return None, None  # collect the current alarm when independent evidence disagrees
        if lead == 'service ok' and 0 <= age <= plain_ns:
            beat = servicectl.read_heartbeat(runtime)
            if (beat is not None and beat[0] == data['pid'] and 0 <= beat[1] <= servicectl.STALE_SECONDS
                    and process_start(beat[0]) == data['process_start']
                    and data['ship'] == fingerprint(folder / 'ship.toml')
                    and data['framework'] == framework_stamp()):
                return _render(data, notes=notes, fleet=fleet, gates=gates), None
        dated = f'published {age // 1_000_000_000}s ago'
        freshness = headlines.note(f'status stale: {dated}', 'status stale')
        return _render(data, lead=lead, notes=(freshness, *notes), fleet=fleet, gates=gates), None
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        return None, None


def collected_line(value, publication_age, *, notes=(), fleet=None, gates=()):
    """Keep fresh alerts, explicitly saying why the independent collector ran."""
    if publication_age is not None:
        age = f'publication {publication_age}s old'
        freshness = headlines.note(f'{age}, collected here', 'collected here')
        notes = (freshness, *notes)
    if isinstance(value, str):
        return _render_fleet(headlines.text_document(value), fleet, notes=notes, gates=gates)
    from .watch import Facts
    document = headlines.cache_document(value) if isinstance(value, Facts) else headlines.text_document(value.line())
    return _render_fleet(document, fleet, notes=notes, gates=gates)


def _peer_publication(ship, beat):
    """Read only the bounded alert publication of the current service owner."""
    from .status_snapshot import _bounded_bytes

    try:
        raw = _bounded_bytes(ship.runtime / NAME, MAX_BYTES, flags=os.O_NOFOLLOW)
        data = json.loads(raw) if raw is not None else {}
        if (type(data['format']) is not int or data['format'] != 1
                or type(data['written']) is not int
                or not 0 <= time.time_ns() - data['written'] <= 3 * ship.status_refresh * 1_000_000_000
                or type(data['pid']) is not int or beat is None or data['pid'] != beat[0]
                or beat[1] < 0 or not data['process_start']
                or data['process_start'] != process_start(beat[0])
                or data['ship'] != fingerprint(ship.file)):
            return None
        line = data['line']  # an earlier copy published only the rendered line and (sometimes) its groups
        if not _healthy_line(data, line, peer=True):
            return None
        if 'alerts' in data:
            alerts = data['alerts']
            if isinstance(alerts, list) and all(isinstance(item, str) and item.isprintable() for item in alerts):
                return alerts
            return None
        if data.get('headline') is not None:
            document = headlines.recover_document(data['headline'])
            if headlines.render(document) != line:
                return None
            return [*headlines.wake_details(document),
                    *(item for group in (*document.immediate, *document.lower, *document.trailing) if group.count
                      for item in group.items())]
        return [item for item in line.split(headlines.SEPARATOR)[1:-1] if item != '0 waiting']
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _peer_reading(ship):
    from .watch import service_state

    runtime = ship.runtime
    try:
        health_paths = (servicectl.lock_path(runtime), servicectl.legacy_lock_path(runtime),
                        servicectl.heartbeat_path(runtime), servicectl.pass_path(runtime))
        # A proved ship deliberately left at rest need not have had a first start.
        resting = getattr(ship, 'at_rest', False) is True
        if resting:
            try:
                runtime.lstat()
            except FileNotFoundError:
                return dict(service='service at rest', alerts=[])
        if (runtime.resolve() != runtime or not runtime.is_dir()
                or any(path.resolve() != path for path in health_paths)):
            raise OSError('unavailable service evidence')
        state = service_state(runtime)
        if state == 'down':
            # fleet.tended_ships has already proved the direct relationship.
            return dict(service='service at rest' if resting else 'service down', alerts=[])
        alerts = _peer_publication(ship, servicectl.read_heartbeat(runtime))
        alerts = ([alert for alert in alerts if alert != file_watch.WRITE_FAILURE]
                  if alerts is not None else ['alerts unavailable'])
        if file_watch.WRITE_FAILURE in operational_notices.readings(runtime):
            alerts.append(file_watch.WRITE_FAILURE)
        alerts.extend(file_watch.words(issue) for issue in file_watch.readings(ship) if issue['sustained'])
        return dict(service=f'service {state}', alerts=alerts)
    except (OSError, RuntimeError):
        return dict(service='service evidence unavailable', alerts=[])


def fleet_reading(ship, *, now=None):
    """Private presentation only. A peer's own publication never includes its peers. ``now`` is the clock the
    behind hour is measured on (tended_copies)."""
    from . import fleet, tended_copies

    reading = {}
    if ship.tended_by is not None and fleet.declared_tender(ship) is None:
        reading['tender_alert'] = f'tender {ship.tended_by} unproved'
    try:
        peers = fleet.tended_ships(ship)
    except OSError:
        peers = {}
        reading['tended_ships_alert'] = 'tended ships unavailable'
    if peers:
        reading['tended_ships'] = {name: _peer_reading(peer) for name, peer in peers.items()}
        own = tended_copies.observe(ship.runtime)
        tender_commit = own['commit'] if own['source'] == 'service' else None
        kept = tended_copies.read(ship.runtime)
        for name, peer in peers.items():
            if getattr(peer, 'code', None) == 'checkout':
                continue  # it runs the checkout itself: no copy of its own to be behind
            row = reading['tended_ships'][name]
            try:
                copy = tended_copies.alert(tender_commit, peer.runtime, kept.get(name), now=now,
                                           service_ok=row['service'] == 'service ok')
            except (OSError, ValueError, TypeError):
                copy = tended_copies.INSTALLED_UNREADABLE
            if copy is not None:
                row['copy'] = copy
    return reading


def fleet_groups(reading, *, shared=frozenset()):
    groups = []
    if relation := reading.get('tender_alert'):
        groups.append(headlines.note(relation, relation))
    if unavailable := reading.get('tended_ships_alert'):
        groups.append(headlines.note(unavailable, unavailable))
    for name, peer in reading.get('tended_ships', {}).items():
        if peer['service'] == 'service at rest':
            continue  # still visible in detailed status, including its installed copy reading
        if peer['service'] != 'service ok':
            text = f'{name}: {peer["service"]}'
            groups.append(headlines.note(text, text))
        if copy := peer.get('copy'):
            text = f'{name}: {copy}'
            groups.append(headlines.note(text, text))
        if 'alerts unavailable' in peer['alerts']:
            text = f'{name}: alerts unavailable'
            groups.append(headlines.note(text, text))
        if alerts := [alert for alert in peer['alerts'] if alert not in shared and alert != 'alerts unavailable']:
            details = tuple(f'{name}: {alert}' for alert in alerts)
            groups.append(headlines.Group(details, f'{name}: {len(details)} alerts', len(details)))
    return groups


def _render_fleet(document, fleet, *, lead=None, notes=(), gates=()):
    if not fleet:
        return headlines.render(document, lead=lead, notes=notes, extra=gates)
    # Fleet JSON contains plain alerts. Separate only the exact exit wording, never a
    # suffix count inferred from a possibly older headline. Leave the detailed view intact.
    trailing = list(document.trailing)
    peers = {}
    for name, peer in fleet.get('tended_ships', {}).items():
        orders, ordinary = [], []
        for alert in peer['alerts']:
            if headlines.unattended_item(alert):
                orders.append(f'{name}: {alert}')
            else:
                ordinary.append(alert)
        if orders:
            # A bounded publication can already be a count. Never count that as one seat.
            trailing.extend(headlines.note(item, item) for item in orders)
            peers[name] = dict(peer, alerts=ordinary)
    if peers:
        fleet = dict(fleet, tended_ships={**fleet['tended_ships'], **peers})
        document = document._replace(trailing=tuple(trailing))
    local = {item for group in (*document.immediate, *document.lower) if group.count
             for item in (*group.details, *group.short_details, group.fallback) if item}
    shared = local.intersection(alert for peer in fleet.get('tended_ships', {}).values() for alert in peer['alerts'])
    while shared:
        shown = set()
        line = headlines.render(document, lead=lead, notes=notes, extra=(*fleet_groups(fleet, shared=shared), *gates),
                                shown_alerts=shown)
        if shared <= shown:
            return line
        # Restore peer alerts whose local wording was shortened or hidden to fit.
        shared.intersection_update(shown)
    return headlines.render(document, lead=lead, notes=notes, extra=(*fleet_groups(fleet), *gates))


def publish(ship, tmux, framework, store, attempts, keep: list | None = None, *, line_only=False, observed=None) -> bool:
    """A failed/refused collection cannot leave its prior healthy rendering available. ``keep``, a list, receives
    the full collection a post refresh reuses, when one was published."""
    written, collection = publish_collected(ship, tmux, framework, store, attempts, line_only=line_only, observed=observed)
    if keep is not None and written is True and collection is not None:
        keep.append(collection)
    return written is True


def publish_collected(ship, tmux, framework, store, attempts, *, kept=None, door_seats=frozenset(), line_only=False,
                      observed=None, metadata=False):
    """As publish. Without ``kept``, a full collection: returns (written, the collection a post refresh reuses).
    A kept collection supports a post refresh or, with ``metadata``, a current operational alert reading.
    Returns (None, kept) when a partial refresh declines. Only a whole reading publishes a whole snapshot."""
    written = False
    try:
        written, collection = _publish(ship, tmux, framework, store, attempts, kept, door_seats, line_only, observed,
                                       metadata)
        return written, collection
    finally:
        if written is False:
            (ship.runtime / NAME).unlink(missing_ok=True)


def _publish(ship, tmux, framework, store, attempts, kept, door_seats, line_only, observed, metadata):
    from . import status_snapshot
    if kept is None and not (line_only or metadata):
        status_snapshot.invalidate(ship.runtime)
    prepared, collection = prepare(ship, tmux, framework, store, attempts, kept, door_seats, line_only, metadata,
                                   os.getpid())
    if not prepared:
        return prepared, collection
    return commit(ship, prepared, observed), collection


def prepare(ship, tmux, framework, store, attempts, kept, door_seats, line_only, metadata, owner):
    """Collect and render together. Only the owning service may commit the resulting documents."""
    from . import post, record_owner, ship as shipmod, status_snapshot, status_work, watch
    from .harness import reading_scope

    status_work.add('prepares')
    wall, monotonic = time.time_ns(), time.monotonic_ns()
    stamp = fingerprint(ship.file)
    whole_reading = None
    if kept is None or metadata:
        if metadata and not isinstance(kept, watch.Collection):
            return None, kept
        whole = not (line_only or metadata)
        current = shipmod.load(ship.folder)
        observe_store = (((current.runtime / 'post' / 'store').absolute(),
                         lambda: status_snapshot.post_generation(current.runtime)) if whole else None)
        keep = []
        with (post.reading_pass(store=store, attempts=attempts, observe_store=observe_store),
              reading_scope.reading_pass(), record_owner.reader_pass()):
            options = {'alerts_only': True} if metadata else {}
            facts = watch.facts(current, tmux, store=store, attempts=attempts, keep=keep, **options)
            if whole and isinstance(facts, watch.Facts):
                whole_reading = watch.status_reading(current, tmux, store=store, collected=facts)
                # A missing seat declaration cannot establish public title coverage.
                post_observation = (post.store_observation(current.runtime)
                                    if watch.reading_ship(current)[1] is not None else None)
        collection = keep[0] if keep else None
        if metadata and collection is None:
            return None, kept
    else:
        collection = kept
        current, declared = watch.reading_ship(ship)
        options = {}
        if declared is None:
            if not isinstance(kept, watch.Collection):
                return None, kept
            # Block ownership reload without replacing the last resolved seats
            # or changing their retained post state on an incomplete reading.
            collection = kept.copy_for_post()
            options['current'] = current
        facts = watch.refresh_post(collection, store=store, attempts=attempts, door_seats=door_seats, **options)
        if facts is None:
            return None, kept
    headline = headlines.cache_document(facts) if isinstance(facts, watch.Facts) else None
    line = headlines.render(headline) if headline is not None else headlines.bound_text(facts.line())
    start = process_start(owner)
    if facts.service != 'ok' or start is None or fingerprint(ship.file) != stamp:
        return False, None
    envelope = dict(format=1, wall=wall, monotonic=monotonic, pid=owner, process_start=start,
                    ship=stamp, framework=framework)
    data = dict(envelope, line=line, headline=headline, accounting=getattr(facts, 'accounting', None),
                ledger_recovery=getattr(facts, 'ledger_recovery', []),
                retirement=getattr(facts, 'retirement', None),
                operational_notices=getattr(facts, 'operational_notices', []),
                grading_panel=getattr(facts, 'grading_panel', []))
    if headline is not None:
        data['alerts'] = headlines.details(facts)
    documents = None
    if whole_reading is not None:
        from . import output
        value = output.value(whole_reading)
        if status_snapshot._complete(value) and value['service'] == 'ok':
            documents = status_snapshot.documents(current, value, post_observation, envelope)
    return dict(data=data, documents=documents, whole=whole_reading is not None, metadata=metadata), collection


def mark_pending_post(data):
    """Keep both local and tended readers aware of unverified post alerts without redating the reading."""
    note = 'post alerts updating'
    headline = headlines.recover_document(data['headline'])
    headline = headline._replace(immediate=(headlines.note(note, note), *headline.immediate))
    data['headline'] = headline
    data['line'] = headlines.render(headline)
    data['alerts'].insert(0, note)


def commit(ship, prepared, observed=None):
    from . import status_snapshot

    data = prepared['data']
    beat = servicectl.read_heartbeat(ship.runtime)
    if (beat is None or beat[0] != os.getpid() or data['pid'] != os.getpid()
            or process_start(os.getpid()) != data['process_start']
            or not servicectl.alive(ship.runtime) or fingerprint(ship.file) != data['ship']):
        return False
    data['written'] = time.time_ns()
    text = json.dumps(data, allow_nan=False) + '\n'
    if len(text.encode('utf-8')) > MAX_BYTES and 'alerts' in data:
        del data['alerts']  # the bounded headline remains usable on unusually crowded ships
        text = json.dumps(data, allow_nan=False) + '\n'
    if prepared['metadata'] or prepared['whole']:
        status_snapshot.invalidate(ship.runtime)
    path = ship.runtime / NAME
    temporary = path.with_suffix('.tmp')
    temporary.write_text(text)
    os.replace(temporary, path)
    if prepared['whole']:
        beat = servicectl.read_heartbeat(ship.runtime)
        if (prepared['documents'] is not None and beat is not None and beat[0] == os.getpid()
                and servicectl.alive(ship.runtime) and fingerprint(ship.file) == data['ship']):
            status_snapshot.publish_documents(ship.runtime, prepared['documents'])
    if observed is not None:
        observed.line = data['line']
    return True


def command_folder(argv):
    if len(argv) == 4 and argv[0] == '--ship' and argv[2:] == ['status', '--line']:
        folder = argv[1]
    elif len(argv) == 3 and argv[0].startswith('--ship=') and argv[1:] == ['status', '--line']:
        folder = argv[0][7:]
    elif argv == ['status', '--line'] and os.environ.get('QD_SHIP'):
        folder = os.environ['QD_SHIP']
    else:
        return None
    if not folder or folder.startswith('-') or ship_selection.is_name(folder):
        return None
    return folder


def seat_elsewhere(folder) -> bool:
    """A seat's shell naming a ship other than its own: never a tmux status job, so neither short path serves it."""
    home = os.environ.get('QD_SHIP')
    return bool(os.environ.get('QD_SEAT') and home
                and Path(folder).expanduser().resolve() != Path(home).expanduser().resolve())


def file_watch_notes(issues):
    return tuple(headlines.note(file_watch.words(issue),
                                'post index fallback' if issue['scope'] == 'post index' else f"{issue['scope']} polling")
                 for issue in issues if issue['sustained'])


def command_line(argv):
    """Only the plain canonical text command bypasses the normal parser/handoff."""
    if os.environ.get(copy_state.DEFAULT_SHIP_ENV):
        return None  # the parser consumes the handoff and annotates the reading
    folder = command_folder(argv)
    if folder is None:
        return None
    if seat_elsewhere(folder):
        return None  # a seat naming another ship: the CLI routes a ship its own tends, or refuses (tended_access)
    from . import ship as shipmod

    try:
        ship = shipmod.load(shipmod.find(folder))
    except (shipmod.ShipError, OSError, ValueError, TypeError, KeyError) as error:
        # A declaration failure can prevent even the independent collector
        # from reaching the render alert in watch.facts.
        from . import render_lend
        runtime = Path(folder).expanduser().resolve() / 'runtime'
        if os.path.lexists(runtime / render_lend.FILE):
            return collected_line(service_lead(runtime) + ' · status unknown', None,
                                  notes=(headlines.note(render_lend.SHIP_WARNING, 'render ship unreadable'),))
        if not isinstance(error, shipmod.ShipError):
            raise
        return None  # keep the CLI's declaration errors and numeric exit
    selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
    if selected.warning or (selected.qd is not None
                            and Path(sys.executable).parent.resolve() != selected.qd.parent.resolve()):
        return None
    fleet = fleet_reading(ship)
    notes = file_watch_notes(file_watch.readings(ship))
    gates = media_gates(ship)
    line, publication_age = published_reading(ship.folder, status_refresh=ship.status_refresh, fleet=fleet,
                                             notes=notes, gates=gates)
    if line is not None:
        return line
    from . import watch
    from .tmux import Tmux, TmuxError

    try:
        return collected_line(watch.facts(ship, Tmux.for_ship(ship)), publication_age,
                              fleet=fleet, notes=notes, gates=gates)
    except (TmuxError, shipmod.ShipError):
        return None  # preserve the CLI's native failure exit and independent alarm
    except (OSError, ValueError, KeyError, TypeError):
        return unavailable_line(argv, notes=notes)


def service_lead(runtime):
    """Only the live lock and heartbeat establish the service heading."""
    try:
        if not servicectl.alive(runtime):
            from . import fleet
            try:
                if fleet.declared_rest(shipmod.load(runtime.parent)):
                    return 'service at rest'
            except (shipmod.ShipError, OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
            return 'SERVICE DOWN'
        beat = servicectl.read_heartbeat(runtime)
        if beat is None or beat[1] < 0:
            return 'service busy (heartbeat unknown)'
        if beat[1] > servicectl.STALE_SECONDS:
            return f'service busy {int(beat[1])}s'
        return 'service ok'
    except OSError:
        return 'service unknown'


def unavailable_line(argv, *, notes=()):
    """Even a declaration/reader refusal must not leave tmux showing cached health."""
    folder = command_folder(argv)
    if folder is None or seat_elsewhere(folder):
        return None  # the CLI's refusal stands alone: no other ship's health is guessed for a seat
    gates = ()
    try:
        folder = Path(folder).expanduser().resolve()
        if folder.is_file():
            folder = folder.parent
        lead = service_lead(folder / 'runtime')
        gates = _declared_gates(folder)
        publication_age = published_reading(folder, gates=gates)[1]
    except OSError:
        lead = 'service unknown'
        publication_age = None
    return collected_line(lead + ' · status unknown: reading unavailable', publication_age, notes=notes, gates=gates)
