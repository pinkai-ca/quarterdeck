"""One immutable admission identity for the reader and attribution keys of a pass."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from . import claude_admission as forms
from . import reader_stamp


def reference(ship):
    pin = getattr(ship, 'program_pins', {}).get(forms.PROGRAM)
    return (pin.sha256, pin.admission_sha256) if getattr(pin, 'admission_sha256', None) else None


def resolve(runtime, reference):
    if reference is None:
        return None
    evidence = forms.resolve(runtime, *reference)
    return tuple(reference) if evidence is not None else ('unavailable admission', *reference)


def snapshot(ship):
    selected = reference(ship)
    return resolve(ship.runtime, selected) if selected else None


def readers(admission):
    keys = reader_stamp.readers()
    if admission is not None and (key := keys.get(forms.PROGRAM)) is not None:
        keys[forms.PROGRAM] = [*key, list(admission)]
    return keys


def attributions(admission):
    return scope_attributions(reader_stamp.attributions(), admission)


def scope_attributions(keys, admission):
    if admission is not None and (key := keys.get(forms.PROGRAM)) is not None:
        reader, engine = key
        keys[forms.PROGRAM] = [[*reader, list(admission)], engine]
    return keys



def record_mark(stamp, keys):
    key = keys.get(stamp[0])
    return (*stamp, key[-1]) if key is not None and len(key) == 3 else stamp


MAX_RECORD_PROOF = 8 * 1024 * 1024


def _record_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def launch_evidence(ship, program, argv, target, pin=None):
    """Capture what the seat actually launches and the old record before that process starts."""
    from ..ship import ProgramPinError
    from .record_file import read_bytes

    if program != forms.PROGRAM:
        return None
    if getattr(pin, 'trial', None) is None:
        pin = getattr(ship, 'program_pins', {}).get(forms.PROGRAM)
    if not getattr(pin, 'admission_sha256', None) or forms.resolve(ship.runtime, pin.sha256, pin.admission_sha256) is None:
        return None
    try:
        if not argv or str(pin.verified()) != argv[0]:
            return None
        if target is None:
            return {'sha256': pin.sha256, 'prefix': None}
        raw, info = read_bytes(target.record, MAX_RECORD_PROOF)
        if raw and raw.endswith(b'\n') and _record_stamp(info) == _record_stamp(target.record.lstat()):
            return {'sha256': pin.sha256, 'prefix': {
                'record': str(target.record), 'session': target.id, 'device': info.st_dev, 'inode': info.st_ino,
                'length': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
            }}
    except (OSError, ProgramPinError):
        pass
    return None


def _projected_rows(record, launch, admission):
    from .base import when
    from .claude import prompt_text, typed_paste_shape
    from .record_file import read_bytes

    proof = launch.program_evidence
    if (not isinstance(proof, dict) or proof.keys() != {'sha256', 'prefix'}
            or not forms.valid_digest(proof['sha256']) or not forms.VERSION.fullmatch(launch.version or '')):
        return frozenset(), None
    if admission.form('wrapped-paste', version=launch.version, launch_digest=proof['sha256']) is None:
        return frozenset(), None
    raw, info = read_bytes(record, MAX_RECORD_PROOF)
    if not raw.endswith(b'\n'):
        return frozenset(), None
    prefix = proof['prefix']
    if launch.resume is None:
        if prefix is not None or str(record) in launch.records_before:
            return frozenset(), None
        before = 0
    else:
        if (not isinstance(prefix, dict) or prefix.keys() != {'record', 'session', 'device', 'inode', 'length', 'sha256'}
                or (prefix['record'], prefix['session']) != (str(record), launch.resume)
                or (prefix['device'], prefix['inode']) != (info.st_dev, info.st_ino)):
            return frozenset(), None
        before = prefix['length']
        if (type(before) is not int or not 0 < before <= len(raw) or raw[before - 1] != 10
                or hashlib.sha256(raw[:before]).hexdigest() != prefix['sha256']):
            return frozenset(), None

    old, new = set(), set()
    session = launch.resume or record.stem
    offset = 0
    for line in raw.splitlines(keepends=True):
        row = json.loads(line)
        start, offset = offset, offset + len(line)
        if not isinstance(row, dict):
            return frozenset(), None
        at = when(row.get('timestamp'))
        if at is None or at.tzinfo is None:
            continue
        if isinstance(text := prompt_text(row), str):
            value = text, at
            if (start < before or at < launch.when or row.get('sessionId') != session
                    or row.get('version') != launch.version or not typed_paste_shape(row) or value in new):
                old.add(value)  # other rows with the same receipt identity make it ambiguous
            else:
                new.add(value)
    stamp = _record_stamp(info)
    return frozenset(new - old), stamp if stamp == _record_stamp(record.lstat()) else None


@dataclass(frozen=True)
class ReceiptReader:
    reader: object
    admitted_rows: frozenset
    stamp: tuple | None

    def __getattr__(self, name):
        return getattr(self.reader, name)

    def recorded_input_projection(self, payloads, record, since):
        from .claude import wrapped_paste_forms

        if not self.admitted_rows or self.stamp is None or _record_stamp(record.lstat()) != self.stamp:
            return None
        projected = wrapped_paste_forms(payloads)
        if projected == payloads:
            return None
        return lambda item: (projected if item.kind == 'accepted' and (item.text, item.at) in self.admitted_rows else ())


def receipt_reader(seat, reader, record, *, same_launch=True):
    """Resolve one immutable admission for a production input read.

    Literal receipts keep the ordinary reader. A selected admission permits
    transformed receipts only on the proved byte range of its owned launch.
    """
    from ..provenance import retained_launch
    from ..ship import ShipError

    ship = getattr(seat, 'ship', None)
    if getattr(reader, 'name', None) != forms.PROGRAM:
        return reader
    selected = reference(ship)
    trial = getattr(ship, 'compaction_trial', None)
    if trial and seat.name == trial.seat and (bound := bind(seat, record)).sha256 == trial.sha256:
        selected = trial.pair
    if selected is None:
        return reader
    rows, stamp = frozenset(), None
    try:
        admission = forms.resolve(ship.runtime, *selected)
        if (admission is not None and same_launch and (launch := seat.launched()) is not None
                and seat.pane() is not None and seat.lookup_record() == record
                and retained_launch(seat.trusted, record, launch)):
            rows, stamp = _projected_rows(record, launch, admission)
            if seat.launched() != launch or seat.lookup_record() != record:
                rows, stamp = frozenset(), None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ShipError):
        pass
    return ReceiptReader(reader, rows, stamp)


# The release binding, for consumers outside the adapters (claude_eligibility holds the program's own rules).
def journal_evidence(launched):
    from .claude_eligibility import journal_evidence as evidence
    return evidence(launched)


def journal_field():
    from .claude_eligibility import JOURNAL_FIELD
    return JOURNAL_FIELD


def unbound():
    from .claude_eligibility import UNBOUND
    return UNBOUND


def bind(seat, record):
    from ..ship import ShipError
    from . import claude_eligibility as eligibility

    ship = getattr(seat, 'ship', None)
    if not trial_context(ship):
        return eligibility.bind(seat, record)
    try:
        live, target = seat.launched(), seat.lookup_record()
    except (OSError, ValueError, AttributeError, ShipError):
        return eligibility.UNBOUND
    return saved_binder(ship.runtime, reference(ship), seat.trusted, live, target, ship=ship)(record)


def reading_adapter(name, adapter, binder):
    """The adapter reading a seat's records under the admitted release its launches prove; any other unchanged."""
    if binder is None or name != forms.PROGRAM or not hasattr(adapter, 'with_reading_binding'):
        return adapter
    return adapter.with_reading_binding(binder)


proof_cache = ContextVar('publication proof for this reading', default=None)


@contextmanager
def proof_pass():
    if proof_cache.get() is not None:
        yield
        return
    token = proof_cache.set({})
    try:
        yield
    finally:
        proof_cache.reset(token)


def trial_context(ship):
    """Only a selected trial or a publication claim can supplement an admission."""
    if getattr(ship, 'compaction_trial', None):
        return True
    pair = reference(ship)
    if not pair or not getattr(ship, 'runtime', None):
        return False
    from .claude_qualification import _saved_metadata
    from .claude_release import Held
    path = Path(ship.runtime) / 'program-releases' / forms.PROGRAM / 'publication' / pair[0] / 'claim.json'
    try:
        return 'compaction' in _saved_metadata(path)
    except (Held, OSError, ValueError, TypeError, RecursionError):
        return False


def trial_job(ship):
    if trial_context(ship):
        from dataclasses import asdict
        trial = getattr(ship, 'compaction_trial', None)
        return asdict(trial) if trial else {}


def job_ship(job):
    """Do not substitute a later selection for the one on the saved accounting job."""
    if job.get('trial') is not None:
        from .. import ship as ships
        current = ships.load(Path(job['runtime']).parent)
        expected = job.get('admission')
        if trial_job(current) == job['trial'] and reference(current) == (tuple(expected) if expected else None):
            return current


def saved_binder(runtime, reference, trusted, live=None, target=None, *, ship=None):
    from .claude_eligibility import UNBOUND, binder
    base = binder(runtime, reference, trusted, live, target)
    if ship is None:
        return base
    from .claude_trial_proof import adjust

    def bound(record):
        return adjust(ship, trusted, record, live, target, base(record) if base else UNBOUND)

    return bound


def accounting_keys(seat, owned, keys, stamp):
    """The trial and published proof can change without changing this record or the stable pin."""
    key = keys.get(owned.name)
    mark = record_mark(stamp, keys)
    ship = getattr(seat, 'ship', None) or getattr(seat, 'trial_ship', None)
    if (key is not None and owned.name == forms.PROGRAM and trial_context(ship) and hasattr(owned.reader, 'binding')
            and (bound := owned.reader.binding(owned.path)).key):
        return [key, bound.key], (*mark, bound.key)
    return key, mark


def attribution_release(runtime, reference, live, *, ship=None):
    from .claude_eligibility import Attribution, UNBOUND
    if ship is None:
        return Attribution(runtime, reference, live) if reference else None

    class TrialAttribution(Attribution):
        def binding(self, reader, record, folders):
            if reader != forms.PROGRAM or len(folders) != 1:
                return UNBOUND
            folder = Path(next(iter(folders)))
            launch, target = self.live.get(folder, (None, None))
            return saved_binder(runtime, reference, folder, launch, target, ship=ship)(record)

    return TrialAttribution(runtime, reference, live)


def service_attribution_release(ship, seats):
    from .claude_eligibility import attribution_for, _UNREAD_LAUNCH
    if not trial_context(ship):
        return attribution_for(ship, seats)
    from ..ship import ShipError
    live = {}
    for seat in seats:
        try:
            live[Path(seat.trusted)] = seat.launched(), seat.lookup_record()
        except (OSError, ValueError, AttributeError, ShipError):
            live[Path(seat.trusted)] = _UNREAD_LAUNCH, None
    return attribution_release(ship.runtime, reference(ship), live, ship=ship)
