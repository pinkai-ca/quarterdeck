"""Codex's sign-in evidence for a pool's status, read from its own local auth file and from nothing else.

The format is the program's own (codex-rs login: AuthDotJson in auth/storage.rs, parse_jwt_expiration in
token_data.rs, the same in 0.166.0 and 0.177.1): a 'tokens' object holding the access, refresh and id tokens.
The access token is a JWT whose 'exp' claim is its end. The program refreshes it within five minutes of that end
(CHATGPT_ACCESS_TOKEN_REFRESH_WINDOW_MINUTES). The file records no end for the refresh token, and no failed renewal,
so a present refresh token says only that renewal can be asked for, never that the server will accept it. A file
holding a key, an agent identity, a personal access token or Bedrock access proves nothing of a subscription's
sign-in.

The reading is narrow on purpose:
- the file opened without following a link, refused unless it is a regular file of this user, mode 0600, at most
  MAX_BYTES;
- parsed in memory, with only the access token's payload segment decoded and only its 'exp' kept;
- never written, never sent anywhere;
- no token value returned, compared or recorded;
- every failure a fixed word, its message dropped, so nothing of the file can reach a log, a post or an exception.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import stat

from . import private_group
from .claude_sign_in import SignIn, Unreadable

MAX_BYTES = 64 * 1024
MAX_TOKEN = 16 * 1024  # an access token, and its decoded payload, longer than this is no sign-in
EARLIEST = 1577836800  # 2020-01-01: an end before it is no real access token's
LATEST = 30 * 24 * 3600  # seconds after now: an end further off is no access token the program issues
SUBSCRIPTION = (None, 'chatgpt')  # auth_mode: absent with tokens, or the ChatGPT sign-in the program renews
OTHER_ACCESS = ('OPENAI_API_KEY', 'agent_identity', 'personal_access_token', 'bedrock_api_key', 'bedrock_access_keys')
MARGIN = 10 * 60  # seconds before its end at which an access token is taken as ended: renewable, never valid
# (wider than the program's own five-minute refresh window, so 'valid' never names a token about to be renewed)


def _no_access_acl(fd: int) -> bool:
    """The folder carries no access ACL: with one, its group bits are only a mask, and a named user could write
    through them. Proved by the folder's own attribute list, read through its descriptor; a list that cannot be read
    is not proof."""
    try:
        return 'system.posix_acl_access' not in os.listxattr(fd)
    except Exception:
        return False


def _snapshot(source: Path) -> bytes:
    """The file's bytes, once, under its checks; Unreadable (with no message of the file's) otherwise. Its folder is
    checked too (this user's, written by no one else), and the file is opened through that folder's own descriptor,
    so both checks are of the same folder."""
    try:
        folder = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except Exception:
        raise Unreadable('the auth file\'s folder could not be opened') from None
    try:
        try:
            info = os.fstat(folder)
        except Exception:
            raise Unreadable('the auth file\'s folder could not be read') from None
        if info.st_uid != os.getuid() or info.st_mode & 0o002:
            raise Unreadable('the auth file\'s folder is not this user\'s alone')
        if info.st_mode & 0o020 and not private_group.is_private(info.st_gid):
            # Group write only for this user's own private primary group (harness.private_group); anything less,
            # or a lookup that fails, is not proof.
            raise Unreadable('the auth file\'s folder is not this user\'s alone')
        if not _no_access_acl(folder):
            raise Unreadable('the auth file\'s folder carries an access list, or its list cannot be read')
        try:
            fd = os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=folder)
        except FileNotFoundError:
            raise
        except Exception:
            raise Unreadable('the auth file could not be opened as a plain file') from None
    finally:
        os.close(folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Unreadable('the auth file is not a regular file')
        if info.st_uid != os.getuid():
            raise Unreadable('the auth file belongs to another user')
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise Unreadable('the auth file is not mode 0600')
        if info.st_size > MAX_BYTES:
            raise Unreadable('the auth file is larger than a sign-in')
        chunks, total = [], 0
        while chunk := os.read(fd, MAX_BYTES + 1 - total):
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_BYTES:
                raise Unreadable('the auth file is larger than a sign-in')
        return b''.join(chunks)
    except Unreadable:
        raise
    except Exception:
        raise Unreadable('the auth file could not be read') from None
    finally:
        os.close(fd)


def _expiry(token, now: float) -> float | None:
    """The 'exp' claim of a JWT, decoded in memory from its payload segment alone: a plain integer after 2020 and no
    more than thirty days from NOW; None for anything else."""
    if not isinstance(token, str) or len(token) > MAX_TOKEN:
        return None
    parts = token.split('.')
    if len(parts) != 3 or not all(parts):
        return None
    try:
        payload = base64.urlsafe_b64decode(parts[1] + '=' * (-len(parts[1]) % 4))
        if len(payload) > MAX_TOKEN:
            return None
        claims = json.loads(payload)
    except Exception:
        return None
    exp = claims.get('exp') if isinstance(claims, dict) else None
    if type(exp) is not int or not EARLIEST < exp <= now + LATEST:
        return None
    return float(exp)


def reading(source: Path, now) -> SignIn | None:
    """The pool's sign-in as its file proves it: the access token's end (taken MARGIN early) and whether a refresh
    token is present. None where the file proves no subscription sign-in (no tokens, no readable end, or another
    kind of access). Unreadable where the file itself fails its checks."""
    raw = _snapshot(source)
    try:
        data = json.loads(raw)
    except Exception:
        raise Unreadable('the auth file is not readable as a sign-in') from None
    finally:
        del raw
    if not isinstance(data, dict) or data.get('auth_mode') not in SUBSCRIPTION:
        return None  # another mode: a key, headers, tokens an outside host renews, or a mode not of this format
    if any(data.get(name) is not None for name in OTHER_ACCESS):
        return None  # a key, an agent, a personal access token or Bedrock beside it: not a subscription sign-in alone
    tokens = data.get('tokens')
    if not isinstance(tokens, dict):
        return None
    expiry = _expiry(tokens.get('access_token'), now.timestamp())
    refresh = tokens.get('refresh_token')
    usable = isinstance(refresh, str) and bool(refresh)
    del tokens, data, refresh
    if expiry is None:
        return None
    return SignIn(expiry - MARGIN, usable, None, True)
