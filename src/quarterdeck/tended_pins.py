"""A tender's tested program pins, carried to a tended ship at that ship's sync (qd sync --tended).

What the ship's check evidence can attest today, and so what may be carried:

- ``runtime/proven/<program>-<version>-<sha256>``, written by a full ``qd check`` of a pinned program when every
  step passed (launch, door, paste, task, turn read, the human-session wake where it applies, and the tended read
  where the ship tends one). It attests that this version of the executable with that SHA-256 passed the check on
  this ship, at the time it holds, from the path it names. It does not attest the pool, provider, model or framework
  commit of the check, it bears no signature, and any process of the ship's user can write it.
- ``runtime/proven/<program>-<version>``: the same for an unpinned program. It names no executable, so it is never
  carried.
- ``runtime/proven/check-outcomes/<program>.json``: a bounded history of outcomes by version, without a digest. It
  attests no executable and admits nothing.
- A minimal ``qd check`` writes no mark, and the daily live check is minimal and runs on a throwaway: it leaves only
  an outcome by version on its origin.
- The tool evidence a check reads from its own record (harness/check_evidence) is a bounded diagnostic of that check's
  calls, kept with no executable or digest: it admits nothing.

So a pin is carried only with its own mark: the same program, the same SHA-256, and one version. The version comes
from the mark's name, so nothing is run to read it. The tended ship receives a carried record, under
``runtime/proven/carried``, that names the tender's check. It never receives a mark of its own: its doctor says the
program was proven by a check on its tender, never that it was checked itself.

Each step can be retried. The executable is staged through the ship's own staging path (ship.stage_program_pin) and
verified by its digest, then the carried record is written, and only then is the declaration changed, at a quiet
moment, through the ship's own declaration edit (ship.set_values). A failed or missing proof changes no declaration.
A second sync finds what was already staged and verified, and goes on from there.

A ship's own pin for a program whose tender has no tested pin of it, or none whose evidence matches, is named and
kept: this module never selects a pin on uncertain evidence, and never removes one.

Once a pin is declared, each seat up on that program is moved onto it by qd sync --tended's reconciliation
(tended_sync.reconcile_restarts): a strict restart (Seat.strict_resume) filed with the ship's service, bound to the
seat's launch, the program and the digest, and applied at that seat's quiet moment (Service.pin_restart). It
resumes the seat's conversation on that program, or waits by name, never starting a new one. A seat that is down
starts the pin at its next launch, and every launch verifies the pin's digest (ship.ProgramPin.verified).

Admission and rollout (the approved release design) meet this module at ``admitted``: the evidence for a ship's
active pin, its own check or a carried one.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from . import durable, harness as harnesses, ship as shipmod
from .ship import ProgramPinError, ShipError

CARRIED = Path('proven') / 'carried'
FORMAT = 1
VERSION = re.compile(r'[A-Za-z0-9._+\-]{1,128}')
MAX_BYTES = 4096
SETTLED = ('carried', 'current', 'kept')  # pin rows that leave nothing to do


class Untested(ShipError):
    """The tender's pin has no check mark that names its exact executable."""


def pinnable(name: str) -> bool:
    from .harness.capabilities import supports_program_pin

    try:
        return supports_program_pin(harnesses.get(name))
    except (ShipError, KeyError, ValueError):
        return False


def programs_run(ship) -> set[str]:
    """Every program a seat of this ship may run, on any of its pools, that takes an executable pin."""
    names = set()
    for spec in ship.seats.values():
        for pool in spec.pools:
            try:
                names.add(spec.for_pool(pool).harness)
            except ShipError:
                continue
        names.add(spec.harness)
    return {name for name in names if isinstance(name, str) and pinnable(name)}


def tested(tender, program: str) -> tuple[shipmod.ProgramPin, str, str]:
    """The tender's verified pin, the version its check mark names, and the mark's time; or Untested."""
    pin = tender.program_pins.get(program)
    if pin is None:
        raise Untested(f'{program}: the tender declares no pin')
    pin.verified()  # the digest the declaration names, on the executable itself
    prefix, suffix = f'{program}-', f'-{pin.sha256}'
    proven = tender.runtime / 'proven'
    try:
        marks = [path for path in proven.iterdir()
                 if path.name.startswith(prefix) and path.name.endswith(suffix) and path.is_file()
                 and not path.is_symlink()]
    except FileNotFoundError:
        marks = []
    versions = {path.name[len(prefix):-len(suffix)]: path for path in marks}
    versions = {version: path for version, path in versions.items() if VERSION.fullmatch(version)}
    if not versions:
        raise Untested(f'{program}: no qd check passed on the tender for its pinned executable')
    if len(versions) > 1:
        raise Untested(f'{program}: the tender has check marks of {len(versions)} versions for one executable')
    (version, mark), = versions.items()
    try:
        checked = mark.read_text(errors='replace').splitlines()[0].strip()
        datetime.fromisoformat(checked)
    except (OSError, IndexError, ValueError):
        raise Untested(f'{program}: the tender\'s check mark for {version} is unreadable') from None
    return pin, version, checked


def carried_path(runtime: Path, program: str, version: str, sha256: str) -> Path:
    return runtime / CARRIED / f'{program}-{version}-{sha256}.json'


def carried(runtime: Path, program: str, version: str | None, sha256: str) -> dict | None:
    """The carried record for this exact executable and version, when it is whole; else None."""
    if version is None or not VERSION.fullmatch(version):
        return None
    from .status_snapshot import _bounded_bytes
    try:  # bounded before it is read: an oversized record is unreadable evidence, never loaded whole
        raw = _bounded_bytes(carried_path(runtime, program, version, sha256), MAX_BYTES, flags=os.O_NOFOLLOW)
        data = json.loads(raw) if raw is not None else None
    except (OSError, ValueError, UnicodeError):
        return None
    if (not isinstance(data, dict) or type(data.get('format')) is not int or data['format'] != FORMAT
            or data.get('program') != program
            or data.get('version') != version or data.get('sha256') != sha256
            or not isinstance(data.get('tender'), str) or not isinstance(data.get('checked_at'), str)):
        return None
    return data


def admitted(ship, program: str, version: str | None) -> dict | None:
    """The evidence that admits this ship's active pin of ``program`` at ``version``: its own check mark, or a check
    on its tender carried here. None where there is neither. The integration point for admission and rollout."""
    pin = ship.program_pins.get(program)
    if pin is None or version is None or not VERSION.fullmatch(version):
        return None
    mark = pin.proof(ship.runtime, version)
    if mark.is_file():
        return dict(source='own', mark=str(mark))
    record = carried(ship.runtime, program, version, pin.sha256)
    return dict(source='carried', **record) if record is not None else None


def _stage(tender, peer, program: str, pin: shipmod.ProgramPin) -> shipmod.ProgramPin:
    """The tender's verified executable or bundle in the tended ship's own layout."""
    staged = pin.for_ship(peer.folder)
    proposed = replace(peer, program_pins={**peer.program_pins, program: staged})
    shipmod.stage_program_pin(tender, proposed, program)  # an existing file of that name must verify, never replaced
    staged.verified()
    return staged


def _record(tender, peer, program: str, version: str, pin, checked: str) -> None:
    path = carried_path(peer.runtime, program, version, pin.sha256)
    if carried(peer.runtime, program, version, pin.sha256) is not None:
        return  # a retry keeps the record it already wrote
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    durable.replace_file(path, json.dumps(dict(
        format=FORMAT, program=program, version=version, sha256=pin.sha256, tender=tender.folder.name,
        checked_at=checked, carried_at=datetime.now(timezone.utc).isoformat(timespec='seconds')), sort_keys=True) + '\n')
    if carried(peer.runtime, program, version, pin.sha256) is None:
        raise ShipError(f'{program}: the carried record did not read back whole')


def carry(tender, peer, *, quiet) -> list[dict]:
    """Carry each tested pin of a program the tended ship runs. ``quiet`` is asked last, before the declaration is
    written, and a reason it returns leaves the pin staged for the next sync. Returns one row per program."""
    rows = []
    for program in sorted(programs_run(peer) & (set(tender.program_pins) | set(peer.program_pins))):
        row = dict(program=program, state='failed', version=None, reason=None)
        rows.append(row)
        own = peer.program_pins.get(program)
        if program in getattr(peer, 'program_candidates', {}) or program in getattr(tender, 'program_candidates', {}):
            row.update(state='kept', reason='the declared release pair is managed by its own wave')
            continue
        if program not in tender.program_pins:
            row.update(state='kept', reason=f'the tender declares no {program} pin; the ship\'s own pin is kept')
            continue
        try:
            pin, version, checked = tested(tender, program)
            row['version'] = version
            current = peer.program_pins.get(program)
            selected = pin.for_ship(peer.folder)
            if (current == selected
                    and carried(peer.runtime, program, version, pin.sha256) is not None):
                current.verified()
                row['state'] = 'current'
                continue
            staged = _stage(tender, peer, program, pin)
            _record(tender, peer, program, version, pin, checked)
            if current == selected:
                row['state'] = 'current'  # declared already: the record was what was missing
                continue
            if (reason := quiet()) is not None:
                row.update(state='staged', reason=f'declaration waits for a quiet moment: {reason}')
                continue
            relative = staged.path.relative_to(peer.folder).as_posix()
            shipmod.set_values(peer, [(f'programs.{program}', 'path', relative),
                                      (f'programs.{program}', 'sha256', pin.sha256)])
            declared = shipmod.load(peer.folder).program_pins.get(program)
            if declared != staged:
                raise ShipError(f'{program}: the declaration did not read back with the carried pin')
            declared.verified()
            row['state'] = 'carried'
        except Untested as error:
            kept = f'; the ship\'s own {program} pin is kept' if own is not None else ''
            row.update(state='untested', reason=str(error) + kept)
        except (ProgramPinError, ShipError, OSError, ValueError) as error:
            row['reason'] = str(error) if isinstance(error, ShipError) else f'{program}: {type(error).__name__}'
    return rows
