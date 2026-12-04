"""Adapter registry for opt-in release discovery."""

NAMES = ('claude', 'opencode')


def adapters():
    from . import claude_release, opencode_release

    return claude_release, opencode_release


def rollout(program):
    from . import opencode_rollout

    return opencode_rollout if program == opencode_rollout.PROGRAM else None


def qualification_suite(program):
    from . import opencode_cases

    return opencode_cases if program == opencode_cases.PROGRAM else None
