"""Adapter registry for opt-in release discovery."""

NAMES = ('claude', 'opencode', 'codex')
REHEARSALS = ('codex', 'claude')  # programs with an adapter for the uncounted release rehearsal (release_rehearsal)


def adapters():
    from . import claude_release, codex_release, opencode_release

    return claude_release, opencode_release, codex_release


def rollout(program):
    if program == 'codex':
        from . import codex_rollout
        return codex_rollout
    if program == 'opencode':
        from . import opencode_rollout
        return opencode_rollout
    return None


def qualification_suite(program):
    from . import codex_cases, opencode_cases

    return {opencode_cases.PROGRAM: opencode_cases, codex_cases.PROGRAM: codex_cases}.get(program)


def authorized(program):
    """The release source that holds reviewed one-use authorizations for this program, or None."""
    from . import codex_release

    return codex_release if program == codex_release.PROGRAM else None


def register_reviewed_retry(verb, run):
    """Bind the program's reviewed retry command to its qualification adapter."""
    def source():
        from . import claude_qualification
        return claude_qualification

    p = verb('release-qualify-claude-retry', run,
             "take a Claude Code release check's one reviewed retry, on the captain's review message")
    p.add_argument('digest', help="the staged executable's SHA-256, as its first attempt names it")
    p.add_argument('--review', required=True, metavar='MESSAGE', help="the captain's review message id")
    p.add_argument('--attempt', type=int, choices=(2, 3), default=2,
                   help="2 (the default): the reviewed retry; 3: the one reviewed third attempt, after the retry held")
    p.set_defaults(retry_source=source)

def rehearsal(program):
    """The uncounted release rehearsal's adapter for PROGRAM, or None."""
    if program == 'codex':
        from . import codex_rehearsal
        return codex_rehearsal
    if program == 'claude':
        from . import claude_rehearsal
        return claude_rehearsal
    return None
