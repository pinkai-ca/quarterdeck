"""Public explanations for one approved fresh start. Never interpolate evidence or exceptions."""
from .ship import ShipError


REFUSED = 'approved fresh start refused'
RENEW = 'Systems must post a new handoff and run qd fresh-ready at its next break.'
FORM = 'Ask the captain or desk for a new order using the exact current approval form.'
VERIFY = 'Have Operations verify the current session before proceeding.'
SETTLE = 'Wait for the earlier action to settle and check its result.'
GATE = 'Wait for the automatic check to assess this readiness.'
RECORD = 'Have Operations verify the session record first.'
REPORT = 'Systems must give clearance for the new handoff in its posting turn.'
TOOLS = 'Wait for the work to finish and check readiness again.'
RESUME_UNPROVED = ('The request predates this launch. No matching index receipt proves it was included '
                   'before the handoff. Have Operations verify the resumed opening or obtain a current request.')
SESSION_UNPROVED = 'The earlier request belongs to an unverified conversation. ' + RECORD
NEW_SESSION = 'The request predates this session and there was no resume. Obtain a current request first.'
RESUME_CHANGED = 'The saved resume and the joined conversation differ. ' + RECORD
TRANSITION = 'The saved handoff cannot be tied to this resume. ' + VERIFY

# These keys describe failed predicates, never the contents that failed them.
REASONS = {
    'options': 'Approval cannot accompany cancellation or release. Use the approval option alone.',
    'both': 'Two approval options were given. Print the form first and file the approval separately.',
    'id': 'The approval ID is missing. Supply the full ID of the approval order.',
    'short': 'The approval ID is incomplete. Supply the full ID of the approval order.',
    'order': 'The approval order could not be found or read. Check its full ID and availability.',
    'issuer': 'The order must come from the captain or desk. ' + FORM,
    'address': 'The approval must be an order addressed to ship. ' + FORM,
    'form-changed': 'Readiness changed while preparing the form. Check the current request and readiness again.',
    'form': 'The approval does not match the exact current form. ' + FORM,
    'fields': 'The approval form is incomplete or malformed. ' + FORM,
    'roles': 'The ship needs one Operations seat and one Systems seat. Check the seat declarations.',
    'target': 'The target must be the sole Systems seat. Check the seat name.',
    'seat': 'The target seat could not be read. Check its declaration and availability.',
    'journal': 'The compaction record cannot be read. ' + RECORD,
    'request': 'There is no verified compaction request. Check the threshold and the ship’s request first.',
    'threshold-not-reserved': 'No current handoff is reserved for the request. Systems must post an open '
                              'self-handoff on that request and run qd fresh-ready at its break.',
    'reply-read': 'The reserved handoff could not be read. Check its publication first.',
    'reply-wrong': 'The reserved handoff answers another request. ' + RENEW,
    'reply-closed': 'The reserved reply is no longer an open self-handoff. ' + RENEW,
    'launch': 'The current launch cannot be verified. ' + VERIFY,
    'origin': 'The target launch is missing or does not match the filing. ' + VERIFY,
    'caller': 'Only the current Operations seat may file the order. Check the caller and its launch.',
    'caller-proof': 'The filing process cannot be tied to the current Operations seat. File from that seat.',
    'route': 'The two records disagree about the approval route. Have Operations check the filing.',
    'incompatible': 'The request includes another action. File only the approved fresh start.',
    'metadata': 'The approval request is incomplete. Have Operations check the filing.',
    'changed': 'The handoff changed after the form was prepared. ' + FORM,
    'spent': 'This approval already has a use on file. Check that outcome and do not replay it.',
    'uses': 'A prior use cannot be verified. Reconcile the use records before any further start.',
    'used': 'The requested handoff was used or released. ' + RENEW,
    'unsettled': 'An earlier fresh start has not been settled. ' + SETTLE,
    'publication': 'The exact handoff publication cannot be proved. Check the recorded post before proceeding.',
    'publication-time': 'The handoff has no publication proof after its post. ' + RENEW,
    'publication-launch': 'The posting proof names another handoff or launch. ' + RENEW,
    'resume': RESUME_UNPROVED,
    'session': SESSION_UNPROVED,
    'new-session': NEW_SESSION,
    'resume-changed': RESUME_CHANGED,
    'resume-transition': TRANSITION,
    'save': 'The start could not be recorded. Reconcile the use record before trying again.',
    'remote': 'The remote input evidence changed during preparation. Check the current session first.',
    'evidence': 'The handoff evidence cannot be read. ' + RECORD,
    'unknown': 'The approval checks could not be completed. Have Operations verify the filing and current state.',
    'human-session': 'This is a human-owned session. Leave the decision to its owner.',
    'seat-not-up': 'Systems is marked down. Check its intended state before any restart.',
    'screen-unknown': 'The current screen cannot be verified. Wait for a clear screen and check again.',
    'reading-unknown': 'The compaction reading is unknown. ' + RECORD,
    'transition': 'A fresh start is already claimed. ' + SETTLE,
    'not-ready': 'The handoff is not armed. Systems must run qd fresh-ready at its break and finish that turn.',
    'attestation-waiting': ('The readiness waits for its screen to read at rest. The ship starts it on the first pass '
                            'that reads it so, before any held delivery; check again after that pass.'),
    'no-attestation': 'Systems has not attested its break. Run qd fresh-ready from Systems at its break.',
    'attestation-refused': 'The readiness statement was refused. ' + RENEW,
    'no-revision': 'The readiness statement has no revision. ' + RENEW,
    'binding-not-ready': 'The readiness statement no longer matches the prepared handoff. ' + RENEW,
    'manual-revision': 'The automatic check has not confirmed this revision. ' + GATE,
    'manual-not-gate-unknown': 'The automatic check has not reported uncertain tool activity. ' + GATE,
    'report-refused': 'The readiness report could not be validated. ' + RENEW,
    'report-kind': 'The readiness statement is not a report. ' + RENEW,
    'report-not-stored': 'The readiness report does not match the stored post. Check its publication first.',
    'report-before-handoff': 'The readiness report predates the handoff. ' + RENEW,
    'reading-incomplete': 'The session reading is incomplete. ' + RECORD,
    'reading-no-turn': 'The posting turn cannot be identified. ' + RECORD,
    'reading-no-input': 'The last input time is unknown. ' + RECORD,
    'count-below-threshold': 'The count is below the threshold. Wait for the next threshold request.',
    'count-changed': 'The compaction count changed. Wait for a new observation and check readiness again.',
    'source-launch': 'The compaction record does not match this launch. Wait for the current launch to be observed.',
    'source-record': 'The conversation does not match its recorded source. ' + RECORD,
    'record-prefix': 'The earlier record history cannot be confirmed. ' + RECORD,
    'binding-invalid': 'The prepared readiness is no longer current. ' + RENEW,
    'posting-turn': 'The posting turn no longer matches the handoff. ' + RENEW,
    'idle-not-tools-unknown': 'Uncertain tool activity is not the sole hold. Check the ordinary readiness result.',
    'active-tools': 'The record still lists an active tool. ' + TOOLS,
    'open-tool': 'The record still lists an open tool call. ' + TOOLS,
    'no-completed-turn': 'There is no completed turn. Wait for the posting turn to finish.',
    'last-turn-open': 'The last turn has no confirmed end. Wait for its completion.',
    'report-after-turn': 'The readiness report followed the end of the posting turn. ' + RENEW,
    'second-reading': 'The second reading did not confirm the same uncertainty. Check readiness again.',
    'clearance': 'The handoff lacks one verified protected-work report. ' + REPORT,
    'work': 'Protected work is still open. Finish or hand it on before posting a new handoff.',
    'turn': 'The handoff and report are no longer current together. ' + RENEW,
    'delivery': 'A delivery is pending or unproved. Wait for Operations to confirm settlement.',
    'write-bound': 'The seat is at its write limit. Have Operations check the limit before proceeding.',
    'provider': 'The provider refused this conversation. Have Operations verify recovery first.',
    'lifecycle': 'A change or recovery holds this session. ' + SETTLE,
    'carriage': 'The opening cannot carry the required handoff and messages. Check the opening and its limits.',
    'preflight': 'The final start checks did not pass. Have Operations verify the destination and recovery state.',
    'after-stop': 'The old session may have ended. Verify recovery and the recorded outcome before any new action.',
    'notice': 'The required notice could not be posted. Verify the notice and use record before proceeding.',
}


def words(code):
    return f'{REFUSED}. {REASONS.get(code, REASONS["unknown"])}'


class Refused(ShipError):
    """An already sanitized explanation which can cross the filing and admission boundaries."""

    def __init__(self, code):
        super().__init__(words(code))


# Only translate known outcomes. Readers may also return a diagnostic containing private data.
_HANDOFF = {
    'its counted handoff is stale: the posting launch is no longer current': 'launch',
    'its counted handoff has already been used or released': 'used',
    'its counted handoff has already been used': 'used',
    'its counted handoff no longer has the exact posting proof': 'publication',
    'its counted handoff no longer has the exact posting proof: a different handoff is current': 'changed',
    'its counted handoff has an unsettled fresh start': 'unsettled',
    'its delivery proof is bound to another handoff or launch': 'publication-launch',
    'its counted handoff has no proved publication after its post': 'publication-time',
    'its counted handoff evidence cannot be read': 'evidence',
    RESUME_UNPROVED: 'resume',
    SESSION_UNPROVED: 'session',
    NEW_SESSION: 'new-session',
    RESUME_CHANGED: 'resume-changed',
    TRANSITION: 'resume-transition',
}


def handoff_reason(why):
    return _HANDOFF.get(why, 'publication')


_SAFE = frozenset(words(key) for key in REASONS)


def checked(why):
    """Keep only fixed prose at approval boundaries, including late changes during a start."""
    if why in _SAFE:
        return why
    if why in _HANDOFF:
        return words(handoff_reason(why))
    if why == 'its counted handoff no longer answers the same request':
        return words('reply-wrong')
    if ' is not its open handoff posted in answer to ' in why:
        return words('reply-closed')
    if why == 'its counted handoff does not match the joined record and posting turn':
        return words('posting-turn')
    if why == 'order already used':
        return words('spent')
    if why == 'a fresh start record cannot be read':
        return words('uses')
    if why == 'its report says that protected work is open':
        return words('work')
    if why.startswith(('its threshold request needs', 'its threshold report', 'its protected-work report')):
        return words('clearance')
    if why.startswith(('its screen', 'its program is starting')):
        return words('screen-unknown')
    if why.startswith(('its delivery attempts', 'a delivery', 'its ship delivery', 'its input binding')):
        return words('delivery')
    if why == 'it is held: its compaction record cannot be read':
        return words('journal')
    if why == 'it is held: a compaction fresh start of it is claimed or unresolved':
        return words('transition')
    if why == 'it is held: its write bound':
        return words('write-bound')
    if why == 'it is held: its provider refused this conversation':
        return words('provider')
    if why.startswith(('it is held:', 'a request it filed', 'the open requests')):
        return words('lifecycle')
    if why.startswith(('its launch or record', 'its record', 'its joined record', 'its turn is open')):
        return words('source-record')
    if why.startswith(('its last turn', 'its handoff is stale', 'its counted handoff is stale')):
        return words('turn')
    if why == 'the request is not addressed to the launch that runs now':
        return words('launch')
    if why.startswith('an earlier fresh start'):
        return words('unsettled')
    if why.endswith('was already used'):
        return words('used')
    if why == 'its compaction readiness changed':
        return words('binding-invalid')
    if why.startswith('request ') and why.endswith('does not exist'):
        return words('request')
    if why.startswith('its counted handoff') or why.endswith(('would carry another', 'is withheld', 'a new handoff counts')):
        return words('publication')
    return words('unknown')


def at_stop(seat, why):
    """An approved act's fixed reason as a refusal before the stop words it: in the stop's own words around it
    (end_proof.words, as Seat._require_counted_handoff words every other act's), the one form an attempt reads its
    cause from (refresh_attempts._final_form). Fixed words and the seat's name alone."""
    from . import end_proof
    return end_proof.words(seat, 'fresh', why.rstrip('.'), look=False)


def failure(error, default, seat=None):
    """A later preflight may have wrapped a refusal. Preserve only a complete known explanation: one of the fixed
    reasons, or, given the SEAT, one of them in that seat's words at the stop (at_stop)."""
    from .carriage_plan import ImpossibleBudget
    from .compaction import ReplyHeld
    if isinstance(error.__cause__, (ImpossibleBudget, ReplyHeld)):
        return words('carriage')
    safe = _SAFE if seat is None else _SAFE | {at_stop(seat, why) for why in _SAFE}
    return next((str(exc) for exc in (error, error.__cause__) if exc is not None and str(exc) in safe),
                words(default))
