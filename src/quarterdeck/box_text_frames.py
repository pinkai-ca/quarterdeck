"""Private crew frames behind a 'text in the box' alarm or a refused rest census.

Seats of a program whose adapter asks for it (capabilities.keeps_box_text_frames) have read 'text in the box' for a moment
just after a fresh start, and the alarm had cleared before anyone read the screen. So at the service's alarm transition (Service.needs_human), where the final reason first becomes the
door's 'text in the box', the frame the door had already read for it is kept: never a capture taken later, never for a
person's session or a seat whose owner is unknown, and never under a reason that superseded the door's. Each seat's
frames lie in its own ship's runtime (FOLDER/<seat>), which git never tracks, readable by its owner alone, bounded in size
and number, the oldest removed first; an unchanged frame is not written again. Anything shaped like a credential is
masked first, by the one masking acts gives a box's text (acts.masked_box), so a key the program folded across rows is
masked whole. Each frame is published whole (durable.replace_file); the folder, its
owner's alone, keeps it private. Nothing of a frame goes to a log, an alert or a post. Keeping it decides nothing: a
failure is noted in the service log by its kind alone, and the alarm stands as it was.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

REASON = 'text in the box'  # the door's reading (door.Door._base_reading)
FOLDER = Path('evidence') / 'box-text-frames'  # under the seat's own ship's runtime, as set-aside journals are
CENSUS_FOLDER = Path('evidence') / 'census-frames'
KEEP = 20  # frames kept for each seat, the oldest removed first
MAX_BYTES = 256 * 1024  # a frame larger than this is not kept; a whole 319x78 pane of three-byte cells is under it
NAME = re.compile(r'\d{8}T\d{12}Z-[0-9a-f]{16}\.txt')  # <UTC time to the microsecond>-<frame digest>.txt


def wanted(seat, reason: str | None, before: str | None) -> bool:
    """A crew seat of such a program whose final alarm reason has just become the door's own 'text in the box'."""
    from .harness.capabilities import keeps_box_text_frames
    session = getattr(seat, 'session', None)
    return (reason == REASON and before != REASON and getattr(session, 'human', None) is False
            and keeps_box_text_frames(getattr(getattr(seat, 'harness', None), 'name', None)))


def keep(service, seat, door, reading, reason: str | None, before: str | None) -> Path | None:
    """Keep the frame ``door`` read for ``reading``, where that reading raised the final ``reason``; the path kept, or
    None. Never raises: evidence that cannot be kept changes no decision."""
    if not wanted(seat, reason, before):
        return None
    try:
        text = getattr(door, 'captured_text', None)
        if getattr(reading, 'reason', None) != REASON or not isinstance(text, str):
            return None  # the frame is not the one that raised this reason
        from .acts import masked_box  # masked as a box's text is for an act, a key folded across rows included
        return _write(seat.ship.runtime / FOLDER / seat.name, masked_box(text).encode('utf-8'))
    except Exception as error:  # noqa: BLE001 -- the alarm never depends on its evidence
        try:
            service.log('box-frame-not-kept', seat=seat.name, error=type(error).__name__)
        except Exception:  # noqa: BLE001
            pass
        return None


def keep_census(seat, launch, reason, door, screen) -> None:
    """Replace one private observation per refused crew census, even for a repeated reason.

    Only idle's returned screen can identify the initial capture. A failed reading, including
    a raise on a reused door, replaces any earlier frame with an explicit absence.
    """
    from .harness.capabilities import keeps_box_text_frames
    from .ship import valid_name
    session, spec = seat.session, seat.spec
    declared = seat.ship.seats.get(seat.name)
    if (seat.ship.kind != 'crew' or session.human is not False or not session.title or not valid_name(seat.name)
            or declared is None or (declared.session, declared.role) != (spec.session, spec.role)
            or not spec.role or spec.role == 'hand' or spec.temporary
            or not keeps_box_text_frames(seat.harness.name) or launch.harness != seat.harness.name):
        return
    entry = dict(at=datetime.now(timezone.utc).isoformat(), reason=reason, frame=None)
    data = json.dumps(entry)
    try:
        frame = _census_frame(seat, launch, door, screen)
        if frame is not None:
            candidate = json.dumps(dict(entry, frame=frame), ensure_ascii=False)
            if len(candidate.encode('utf-8')) <= MAX_BYTES:
                data = candidate
    except Exception:
        pass  # incomplete binding or failed masking leaves only the dated absence
    folder = seat.ship.runtime / CENSUS_FOLDER / seat.name
    _folder(folder, CENSUS_FOLDER)
    _publish(folder / 'latest.json', data)


def _census_frame(seat, launch, door, screen):
    from .acts import masked_box
    if screen is None or door.seat is not seat or door.human_wake or door.capture_failed:
        return None
    pane, text = door.captured_pane, door.captured_text
    identity = launch.pane, launch.pid, launch.at, launch.version
    if (pane is None or pane.dead is not False or pane.in_mode is not False
            or not launch.pane or not launch.pid or not launch.start or not launch.at
            or (pane.id, pane.pid, pane.session) != (launch.pane, launch.pid, seat.session.title)
            or any(type(n) is not int or n <= 0 for n in (pane.width, pane.height))
            or (door.capture_witness and door.capture_witness[0] != identity)
            or not isinstance(text, str) or not text or text != screen.text or len(text) > MAX_BYTES
            or len(text.encode('utf-8')) > MAX_BYTES):
        return None
    return dict(width=pane.width, height=pane.height, text=masked_box(text, preserve_layout=True))


def _write(folder: Path, data: bytes) -> Path | None:
    """Publish the frame whole under a name of its own, after making room for it within the bound.

    Only files named as this module names them (NAME) count, rotate or match a frame kept already: anything else in the
    folder is left alone. Where the oldest cannot be removed, nothing new is written, so the bound holds."""
    if len(data) > MAX_BYTES:
        raise ValueError('frame over its bound')
    digest = hashlib.sha256(data).hexdigest()[:16]
    _folder(folder, FOLDER)
    frames = sorted(path for path in folder.iterdir() if NAME.fullmatch(path.name) and path.is_file()
                    and not path.is_symlink())
    if any(path.name.endswith(f'-{digest}.txt') for path in frames):
        return None  # this frame is kept already
    for old in frames[:max(0, len(frames) - KEEP + 1)]:
        old.unlink()  # a failure here stops before the new frame: the bound holds
    path = folder / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{digest}.txt"
    _publish(path, data.decode('utf-8'))
    return path


def _publish(path: Path, text: str) -> None:
    from .durable import replace_file  # whole or not at all: a cut leaves only its own unread temporary
    replace_file(path, text, encoding='utf-8')
    os.chmod(path, 0o600)  # private as well inside its private folder


def _folder(folder: Path, root: Path) -> None:
    """The seat's frame folder, made private; a link anywhere on the way from the runtime is refused."""
    runtime = folder.parents[len(root.parts)]
    at = runtime
    for part in (*root.parts, folder.name):
        at = at / part
        try:
            at.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if at.is_symlink() or not at.is_dir():
            raise NotADirectoryError('frame folder is not a plain folder')
    os.chmod(folder, 0o700)
