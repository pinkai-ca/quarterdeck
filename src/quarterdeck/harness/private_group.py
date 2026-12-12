"""Whether a group is this user's own private primary group, proved through the system's own account lookups.

The lookups are trusted only where the name service answers accounts and groups from local sources alone, as its
own configuration says: its passwd and group lines may list 'files' and 'systemd', and 'sss' only while that service
has no lookup socket. Any other source could add a member unseen, or leave the lookup waiting on a network.

The group is private only where all of these hold: exactly one account has this user's id, and its primary group is
this group; no other account has this group as its primary; and the group's own member list is empty. A lookup that
fails, or an answer that is missing, repeated or ambiguous, is not proof, and the answer is no.
"""

from __future__ import annotations

import grp
import os
import pwd
import stat

NSSWITCH = '/etc/nsswitch.conf'
SSS_SOCKET = '/var/lib/sss/pipes/nss'  # sssd's lookup socket: present, it may answer for accounts and groups
LOCAL_SOURCES = frozenset({'files', 'systemd'})
SYSTEM_UID = 0  # the name service's configuration is root's
MAX_BYTES = 4 * 1024 * 1024


def _text(path: str) -> str | None:
    """A bounded regular file of root's, written by no one else, as text; None otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except Exception:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != SYSTEM_UID or info.st_mode & 0o022
                or info.st_size > MAX_BYTES):
            return None
        raw = os.read(fd, MAX_BYTES + 1)
        return None if len(raw) > MAX_BYTES else raw.decode('utf-8')
    except Exception:
        return None
    finally:
        os.close(fd)


def _absent(path: str) -> bool:
    """The path is proved absent: lstat answers that nothing is there (FileNotFoundError). Any other answer, an entry
    of any kind, or an error of any other kind (a part that is not a folder, a refused search) is not proof."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except Exception:
        return False
    return False


def local_only() -> bool:
    """The name service answers accounts and groups from local sources alone, as its own configuration says."""
    if (text := _text(NSSWITCH)) is None:
        return False
    found = {}
    for line in text.split('\n'):
        line = line.split('#', 1)[0].strip()
        if ':' not in line:
            continue
        database, sources = line.split(':', 1)
        if database.strip() in ('passwd', 'group'):
            if database.strip() in found:
                return False  # named twice: ambiguous
            found[database.strip()] = [word for word in sources.split() if not word.startswith('[')]
    if set(found) != {'passwd', 'group'}:
        return False
    for sources in found.values():
        if not sources:
            return False
        for source in sources:
            if source in LOCAL_SOURCES:
                continue
            if source == 'sss' and _absent(SSS_SOCKET):
                continue  # sssd named but not answering: no lookup socket
            return False
    return True


def is_private(gid: int, uid: int | None = None) -> bool:
    """Whether GID is the private primary group of the account UID (this user by default), proved as above."""
    try:
        uid = os.getuid() if uid is None else uid
        if not local_only():
            return False
        accounts = pwd.getpwall()
        mine = [account for account in accounts if account.pw_uid == uid]
        if len(mine) != 1 or mine[0].pw_gid != gid:
            return False
        if any(account.pw_gid == gid for account in accounts if account.pw_uid != uid):
            return False  # another account shares it as its primary group
        return list(grp.getgrgid(gid).gr_mem) == []  # its member list is empty: no one is added to it
    except Exception:
        return False
