"""Adapter registry for opt-in release discovery."""

from dataclasses import dataclass
from datetime import UTC, timedelta

NAMES = ('claude', 'opencode', 'codex')
REHEARSALS = ('codex', 'claude')  # programs with an adapter for the uncounted release rehearsal (release_rehearsal)
# The code each program's rehearsal verdict rests on, beside its record readers (reader_stamp.MODULES) and the
# rehearsal's shared modules (release_rehearsal.VERDICT_COMMON); its live attempt's key frames them all
# (release_rehearsal.attempt_modules). Codex's are its adapter and the fixed case contract's own files
# (codex_cases.FILES). Claude's are the registered offline adapter, the bounded adapter and its two-sided verdict, the
# live cases and their launch, the copy proof that verdict compares, and the qualification's predicates those cases
# call (the ready composer, the opening hold, the launched arguments) and the door that reads the composer.
REHEARSAL_VERDICT = {
    'codex': ('harness/codex_rehearsal.py', 'harness/codex_cases.py', 'harness/codex_program.py',
              'harness/codex_release.py', 'harness/codex_qualification_diagnostics.py', 'harness/codex_signature.py',
              'release_qualification.py', 'daily_live.py', 'check.py', 'seat.py', 'door.py', 'ledger.py',
              'order_attribution.py', 'sandbox.py', 'key_launch.py', 'harness/capabilities.py',
              'harness/codex_screen_forms.py', 'harness/codex_editor.py', 'harness/codex_linebreak_0177.py',
              'harness/codex_linebreak_0177_source.py'),
    'claude': ('harness/claude_rehearsal.py', 'harness/claude_bounded_rehearsal.py',
               'harness/claude_rehearsal_launch.py', 'harness/claude_rehearsal_identity.py',
               'harness/claude_qualification_evidence.py', 'harness/claude_qualification.py',
               'harness/claude_qualification_seat.py', 'door.py'),
}
# The Claude release-qualification thread's own attempt lock under program-releases (claude_qualification), held from
# its preflight to its terminal result, apart from the source's poll lock; and its name in a sync's refusal
# (release_quiet). Its last folder is made as that thread's first attempt makes it; the ones above it never are.
QUALIFICATION_LOCK = ('claude', 'qualifications', 'attempt.lock')
QUALIFICATION = 'claude qualification'


def adapters():
    from . import claude_release, codex_release, opencode_release

    return claude_release, opencode_release, codex_release


def _claude_expiry(prior, successor):
    """Only the daily route can close, including a hold before the pair was bound."""
    from . import claude_release as source

    return (prior.program == source.SOURCE
            and (prior.identity is None or prior.identity['route'] == source.DAILY_ROUTE)
            and source._version(prior.version) and source._version(successor)
            and source._version_parts(successor) > source._version_parts(prior.version))


EXPIRING_REHEARSALS = {'claude': _claude_expiry}


@dataclass(frozen=True, kw_only=True)
class SourceProof:
    signed: bool
    independent: bool

    def __post_init__(self):
        if type(self.signed) is not bool or type(self.independent) is not bool:
            raise ValueError('declare both source checks explicitly')


SOURCE_PROOFS = {'grok': SourceProof(signed=False, independent=False),
                 'muse': SourceProof(signed=False, independent=False),
                 'antigravity': SourceProof(signed=False, independent=False)}  # the updater's manifest alone


def confirmed_recovery(runtime, program, look, identity):
    """A new clock needs the adapter's durable daily reservation and start evidence."""
    if program == 'grok':
        from . import grok_release
        return grok_release.confirmed_recovery(runtime, look, identity)
    if program == 'muse':
        from . import muse_release
        return muse_release.confirmed_recovery(runtime, look, identity)
    if program == 'antigravity':
        from . import antigravity_release
        return antigravity_release.confirmed_recovery(runtime, look, identity)
    return False


def wait_end(program, look):
    """Only an explicitly unsigned, single-source release waits a day."""
    proof = SOURCE_PROOFS.get(program)
    if proof is not None and not proof.signed and not proof.independent:
        if look.utcoffset() is None:
            raise ValueError('the first look needs an aware time')
        return look.astimezone(UTC) + timedelta(hours=24)
    return None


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


RETRY_PROGRAMS = ('claude',)  # the programs with a reviewed retry, each recording its acts in retry_caller.JOURNAL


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
    p = verb('release-settle-claude-retry', cmd_settle_retry,
             "record, for one reviewed retry invocation whose outcome was not recorded, what its attempt's own files "
             'prove; from an operator shell or a systems seat')
    p.add_argument('digest', help="the staged executable's SHA-256, as the invocation named it")
    p.add_argument('--attempt', type=int, choices=(2, 3), required=True, help='the invocation\'s attempt')
    p.add_argument('--review', required=True, metavar='MESSAGE', help='the review message the invocation named')
    p.add_argument('--pid', type=int, required=True, help="the invocation's process id, as its asked line records it")
    started = p.add_mutually_exclusive_group(required=True)
    started.add_argument('--start', metavar='START', help="the invocation's process start, as its asked line records it")
    started.add_argument('--no-start', action='store_true',
                         help='the invocation was recorded before process starts were kept: its line has none')
    p.add_argument('--found', required=True, choices=('unclaimed', 'held', 'evidence'),
                   help="what the attempt's own claim, result and tickets show")
    p.set_defaults(retry_source=source)


def cmd_settle_retry(args) -> str:
    """One settlement, by an operator shell or a systems seat of this ship in its own session (retry_caller)."""
    from ..cli import load_ship
    from .. import retry_caller

    ship = load_ship(args)
    caller = retry_caller.admit_systems(ship)  # before anything is read
    return retry_caller.settle(ship, args.retry_source(), caller, digest=args.digest, attempt=args.attempt,
                               review=args.review, pid=args.pid, start=None if args.no_start else args.start,
                               found=args.found)


PUBLICATION_PROGRAMS = ('claude',)  # the programs whose reviewed results are published through the common core


def register_reviewed_publication(verb, publish, revert):
    """Register reviewed publication, its revert and the worker trial that can supply publication evidence."""
    def source():
        from . import claude_publication
        return claude_publication

    p = verb('release-publish-claude-reviewed', publish,
             "make a reviewed Claude Code release check's result the next launches' default, once, on its original review")
    p.add_argument('digest', help="the staged executable's SHA-256, as its attempts name it")
    p.add_argument('--admission', required=True, metavar='SHA256', help="the attempt's exact terminal admission digest")
    p.add_argument('--attempt', type=int, choices=(2, 3), required=True, help='the reviewed attempt whose result it is')
    p.add_argument('--review', required=True, metavar='MESSAGE', help="the captain's original review message id, in full")
    p.set_defaults(publication_source=source, publication_program=PUBLICATION_PROGRAMS[0])
    p = verb('release-revert-claude-publication', revert,
             "take back one reviewed Claude Code publication by its exact commit")
    p.add_argument('commit', help='the publication commit, all 40 hexadecimal characters')
    p.set_defaults(publication_source=source, publication_program=PUBLICATION_PROGRAMS[0])
    register_compaction_trial(verb)


def cmd_compaction_trial(args) -> list[str]:
    """Select or return one worker for its next launch."""
    from ..cli import load_ship
    from .claude_worker_compaction_trial import declare_seat, return_trial

    ship = load_ship(args)
    if args.action == 'seat':
        return declare_seat(ship, args.name)
    return return_trial(ship)


def register_compaction_trial(verb):
    p = verb('claude-compaction-trial', cmd_compaction_trial,
             "name one worker's trial of the staged Claude artifact, or return that seat to the declared pin")
    actions = p.add_subparsers(dest='action', required=True)
    naming = actions.add_parser('seat')
    naming.add_argument('name', help='the one declared worker')
    actions.add_parser('return')


def rehearsal(program):
    """The uncounted release rehearsal's adapter for PROGRAM, or None."""
    if program == 'codex':
        from . import codex_rehearsal
        return codex_rehearsal
    if program == 'claude':
        from . import claude_rehearsal
        return claude_rehearsal
    return None
