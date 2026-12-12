"""Which adapters read their pool's sign-in through a protected reading of their own file, and that reading."""

from __future__ import annotations


def reading_for(adapter):
    """The adapter's protected sign-in reading, (source, now) -> SignIn | None, or None where it has none."""
    if getattr(adapter, 'name', None) == 'codex':
        from .codex_sign_in import reading
        return reading
    return None
