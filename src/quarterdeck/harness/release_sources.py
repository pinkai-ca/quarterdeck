"""Adapter registry for opt-in release discovery."""

NAMES = ('claude', 'opencode')


def adapters():
    from . import claude_release, opencode_release

    return claude_release, opencode_release
