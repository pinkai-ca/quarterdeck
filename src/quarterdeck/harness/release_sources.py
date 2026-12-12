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
