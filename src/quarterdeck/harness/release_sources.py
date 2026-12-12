"""Adapter registry for opt-in release discovery."""

NAMES = ('claude', 'opencode', 'codex')


def adapters():
    from . import claude_release, codex_release, opencode_release

    return claude_release, opencode_release, codex_release


def rollout(program):
    from . import opencode_rollout

    return opencode_rollout if program == opencode_rollout.PROGRAM else None


def qualification_suite(program):
    from . import codex_cases, opencode_cases

    return {opencode_cases.PROGRAM: opencode_cases, codex_cases.PROGRAM: codex_cases}.get(program)


def authorized(program):
    """The release source that holds reviewed one-use authorizations for this program, or None."""
    from . import codex_release

    return codex_release if program == codex_release.PROGRAM else None
