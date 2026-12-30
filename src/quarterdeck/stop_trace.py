"""One traceback after the standalone service's last unwind, while its lock is still held.

``Service.run`` passes its own lock into ``Stop``. ``Stop.installed`` closes a lock only when it
acquired that lock itself, so the borrowed lock is still open at the end of the unwind. The second
starts then, not when the kernel later releases that lock. ``faulthandler.dump_traceback_later``
uses the interpreter's own watchdog, which writes without Python. Nothing here starts a thread,
waits, joins or cancels it. The file object stays referenced so the descriptor stays open through
teardown. A process that ends before the second leaves the file empty. Only the stop caller, after it
has confirmed the owner dead, removes that empty regular file, and it does so without opening
the name. The service never unlinks. Any failure is ignored.
"""

import os
from pathlib import Path
import stat

_held = []
_armed = False


def evidence_name(owner) -> str | None:
    """``{pid}-{start}-{token}.traceback`` for a verified owner, or none when that identity is not safe."""
    if not isinstance(owner, dict):
        return None
    pid = owner.get('pid')
    start = owner.get('start')
    token = owner.get('token')
    if type(pid) is not int or pid <= 0 or pid > 2**31 - 1:
        return None
    if (not isinstance(start, str) or not start.isdigit() or len(start) > 20
            or not isinstance(token, str) or not 1 <= len(token) <= 64
            or any(character not in '0123456789abcdef' for character in token)):
        return None
    return f'{pid}-{start}-{token}.traceback'


def arm(runtime, owner) -> None:
    """Create one exclusive private file and arm one one-second dump onto it. A second call changes nothing."""
    global _armed
    if _armed:
        return
    try:
        name = evidence_name(owner)
        if name is None:
            return
        folder = Path(runtime) / 'evidence' / 'service-stops'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    except Exception:
        return
    try:
        os.fchmod(fd, 0o600)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            raise OSError('mode')
        handle = os.fdopen(fd, 'w')
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        return
    try:
        import faulthandler
        faulthandler.dump_traceback_later(1, repeat=False, exit=False, file=handle)
    except Exception:
        try:
            handle.close()
        except OSError:
            pass
        return
    _held.append(handle)
    _armed = True


def arm_stopping(runtime, owner, *, stopping: bool, received: bool = False) -> None:
    """Arm only a standalone service that has received a stop, never one embedded or unwinding from another error."""
    if stopping is not True or received is not True:
        return
    arm(runtime, owner)


def discard_empty(runtime, owner) -> None:
    """Remove only this owner's empty regular traceback. A fifo, a link and every other name stay, unopened."""
    directory = None
    try:
        name = evidence_name(owner)
        if name is None:
            return
        folder = Path(runtime) / 'evidence' / 'service-stops'
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_size != 0:
            return
        os.unlink(name, dir_fd=directory)
    except Exception:
        return
    finally:
        if directory is not None:
            try:
                os.close(directory)
            except OSError:
                pass
