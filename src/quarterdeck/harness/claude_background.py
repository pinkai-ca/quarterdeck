"""Claude Code root Bash task evidence, independent of turn accounting.

Only measured structural fields are joined. The own-watch carriers also match
their exact native text against the acknowledged watch. Unknown evidence is
never a record-wide reset.
Each evidence form trusts only the exact versions measured to record it the same way;
an unmeasured version, including any later one, stays unknown.
"""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import re
from typing import NamedTuple
from weakref import ref

from .claude_record import BACKGROUND_HEADER, file_history_checkpoint
from .json_record import when
from .types import ActiveTool
from ..seat_command import qd_command
from .claude_eligibility import UNBOUND
from .claude_admission import GROUPED_VERSION


VERSION = '2.1.317'  # the first version measured for every form below
LINKED_VERSION = '2.1.331'
# A later release on which some LINKED_VERSION forms were measured again, byte for byte the same. Only the forms named
# below read on it; every other LINKED_VERSION form stays LINKED_VERSION alone and holds on it.
REMEASURED = '2.1.333'
LINKED_REMEASURED = frozenset({LINKED_VERSION, REMEASURED})
BRIDGE_VERSIONS = LINKED_REMEASURED  # the leading bridge_status row and the compaction history's origin
MANUAL_COMPACT_VERSIONS = LINKED_REMEASURED  # the manual compaction boundary
BASH_NOTICE_VERSIONS = LINKED_REMEASURED  # a root background Bash call, its acknowledgement and its notice
WATCH_ARM_VERSIONS = LINKED_REMEASURED  # the inbox watch's arm
DEQUEUE_VERSIONS = LINKED_REMEASURED  # the end-of-turn dequeue of a notice and its callback turn
TYPED_PROMPT_VERSIONS = LINKED_REMEASURED  # the typed root prompt
MEASURED = frozenset({VERSION, '2.1.322'})  # 2.1.322 measured the same, form for form, where it appears below
CALL_VERSIONS = MEASURED | {'2.1.325', LINKED_VERSION}
# A root background Bash call: the watch's arm and an ordinary background shell, beside every earlier version.
BACKGROUND_CALL_VERSIONS = CALL_VERSIONS | BASH_NOTICE_VERSIONS | WATCH_ARM_VERSIONS
STATUS_VERSIONS = MEASURED | {'2.1.325'}  # running local_bash restoration measured on 2.1.325 too
ERROR_VERSIONS = frozenset({VERSION})  # native failed background invocation with a string result
EXIT_VERSIONS = frozenset({VERSION, '2.1.325'})  # own root/child process death measured across program exit
STOP_VERSIONS = frozenset({VERSION, '2.1.325', LINKED_VERSION})
CHILD_COMPLETION = ('queue-operation', 'delivered_to_agent')
NOTICE_VERSIONS = {  # a task notification, by its carrier
    ('queue-operation', 'enqueue'): MEASURED | {'2.1.325'},
    ('queue-operation', 'remove'): frozenset({VERSION, '2.1.325'}),  # no 2.1.322 remove carrier measured
    ('user', 'task-notification'): MEASURED | {'2.1.325'},
    ('attachment', 'queued_command'): frozenset({VERSION, '2.1.325'}),  # no 2.1.322 attachment carrier measured
    CHILD_COMPLETION: frozenset({LINKED_VERSION}),
}
TERMINAL = frozenset({'completed', 'failed', 'killed'})
# The Monitor tool's own notices, measured on 2.1.317 only, on every notice carrier: its call, its result
# (toolUseResult {persistent, taskId, timeoutMs}) and an envelope whose summary is followed by exactly one <event>,
# in two forms: task-id alone while it runs, or task-id, tool-use-id, output-file and status when it ends.
MONITOR_VERSIONS = frozenset({VERSION})
# Every version on which a Monitor form was measured: its own forms on MONITOR_VERSIONS, the linked ones on
# LINKED_VERSION. On any other version a Monitor call or its notice is no form the reader knows: it holds, under
# this fixed reason, and never reads as input.
MONITOR_MEASURED = MONITOR_VERSIONS | {LINKED_VERSION}
UNMEASURED_MONITOR = 'monitor-version-unmeasured'
# Why a linked Monitor's measured stop was not settled: the record holds a Monitor call the walk never read.
UNREAD_MONITOR_CALL = 'a Monitor call the walk did not read may still own the task'
# The take of a recorded unmeasured Monitor notice row: held and no input, but the turn it wakes is opened, so that its
# usage is accounted (attributed where proved, else unattributed), as every turn is.
UNMEASURED_WAKE = object()
# Claude Code's own note on a killed task when it stopped the command itself, under memory pressure while the
# session was idle: measured byte for byte the same on every instance, it says the command ended, so the kill ends
# the task. Measured on Claude Code 2.1.317 only, on two carriers: the queue enqueue and the user task-notification
# row. Any other wording, version or carrier stays unknown.
REAPED = (
    'This is not a failure of the command. Claude Code stopped it because the system was critically low on memory'
    ' while the session was idle, which says nothing about the command or its own memory use, so there is nothing'
    ' in it to debug. Do not start it again on your own, even if the work seems to need it: memory may still be'
    ' short. Report what was stopped and why, and start it again only when asked. The user can turn this behavior'
    ' off by starting Claude Code with CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1 in its environment; setting it'
    ' from a shell command has no effect.'
)
REAPED_VERSIONS = {  # the killed notice with REAPED, by its carrier
    ('queue-operation', 'enqueue'): frozenset({VERSION}),
    ('user', 'task-notification'): frozenset({VERSION}),
}
# The same note measured on literal 2.1.331 (27 Dec 2026: seven kills of root background Bash tasks, four of them the
# seat's own inbox watch, on five records), byte for byte REAPED, in its own envelope and on its own chain: a header
# of exactly task-id, tool-use-id, output-file and status 'killed', this summary naming the call's own description,
# then the note; an unversioned enqueue, the bare dequeue right after it and one recorded user task-notification of
# the same text. Only the task-notice queue reads it, on that chain alone (TaskNoticeQueue.reaped_carrier), and never
# on any other release, a binding's admitted one included. Kills queued together (measured 28 Dec 2026: three
# enqueues, three dequeues, three chained carriers in one turn) are read as one batch (QueueDrain), each item settled
# or held on its own proof.
REAPED_LINKED_VERSION = LINKED_VERSION
REAPED_BATCH = 3  # the one measured count of kills queued together (QueueDrain); any other count stays held
# A child's queued_command carrier of a root queue item: of the 31 measured, 29 were dated at the root enqueue and two
# 1 ms before it, never earlier or later. TaskNoticeQueue.child_delivery_span accepts that measured interval alone,
# from the enqueue less this skew through the enqueue, both inclusive; a later carrier holds until it is measured.
CHILD_CARRIER_SKEW = timedelta(milliseconds=1)
REAPED_SUMMARY = 'was stopped because the system is running low on memory'


# The single-shell resume emitters measured on 2.1.317 and 2.1.325 write these exact notes. They describe
# the prior process, never prove that a command ended. Only relaunch admission uses them.
RESUME_STOPPED = (
    'No completion record was found for it in the previous session. It may have been stopped'
    ' (via the UI, Monitor timeout, or agent teardown — these leave no transcript marker),'
    ' or it may have been running when the previous Claude Code process exited.'
)
RESUME_NOTES = frozenset({RESUME_STOPPED, RESUME_STOPPED +
    ' Check the output file for partial results before assuming it completed.'})
RESUME_VERSIONS = {
    ('queue-operation', 'enqueue'): frozenset({VERSION, '2.1.325'}),
    ('user', 'task-notification'): frozenset({VERSION, '2.1.325'}),
}


HEADER = re.compile(r'\s*<(task-id|tool-use-id|output-file|status|note)>([^<>]*)</\1>', re.S)


def _header(header):
    fields = {}
    while header.strip():
        field = HEADER.match(header)
        if field is None or field[1] in fields:
            return None
        fields[field[1]] = field[2]
        header = header[field.end():]
    return fields


def monitor_event(text):
    """The Monitor tool's measured event notice: (tool-use-id or None, task-id, status or None), else None.
    Only the envelope's own fields are read; the summary and the event's text never are."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r'\s*<task-notification>(.*)</task-notification>\s*', text, re.S)
    if match is None:
        return None
    header, separator, rest = match[1].partition('<summary>')
    _, ending, tail = rest.rpartition('</summary>')
    if not separator or not ending or re.fullmatch(r'\s*<event>(?:(?!<event>).)*</event>\s*', tail, re.S) is None:
        return None
    fields = _header(header)
    if fields is None or not fields.get('task-id') or 'note' in fields:
        return None
    if set(fields) == {'task-id'}:
        return None, fields['task-id'], None
    if set(fields) == {'task-id', 'tool-use-id', 'output-file', 'status'} and fields['tool-use-id'] and fields['status']:
        return fields['tool-use-id'], fields['task-id'], fields['status']
    return None


def identities(text):
    """The task and call identities a notice's own envelope names, whatever else it holds; never its text."""
    if not isinstance(text, str):
        return ()
    return tuple(found[1] for found in re.finditer(r'<(?:task-id|tool-use-id)>([^<>]+)</(?:task-id|tool-use-id)>', text))


def notification(text):
    """Read only the tag envelope and header, excluding the free-text summary. The note comes back as its text
    when it follows the summary, as measured, as '' when it comes before it, and None when there is none."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r'\s*<task-notification>(.*)</task-notification>\s*', text, re.S)
    if match is None:
        return None
    header, separator, rest = match[1].partition('<summary>')
    _, ending, tail = rest.rpartition('</summary>')
    if not separator or not ending:
        return None
    fields = {}
    pattern = re.compile(r'\s*<(task-id|tool-use-id|output-file|status|note)>([^<>]*)</\1>', re.S)
    while header.strip():
        field = pattern.match(header)
        if field is None or field[1] in fields:
            return None
        fields[field[1]] = field[2]
        header = header[field.end():]
    if 'note' in fields:
        fields['note'] = ''  # a note before the summary is present, and its text is never read
    if tail.strip():
        note = re.fullmatch(r'\s*<note>(.*)</note>\s*', tail, re.S)
        if note is None or 'note' in fields:
            return None
        fields['note'] = note[1]
    if not all(isinstance(fields.get(key), str) and fields[key] for key in ('task-id', 'tool-use-id', 'status')):
        return None
    return fields['tool-use-id'], fields['task-id'], fields['status'], fields.get('note')


INTERIM = ('This agent stopped with background work of its own still running. It may resume on its own when that '
           'work completes or reports, and the same task-id notifies again if it does; the result below may be interim.')
FINISHED = ('A task-notification fires each time this agent stops with no live background children of its own. '
            'The user can send it another message and resume it, so the same task-id may notify more than once.')
AGENT_BODY = re.compile(r'\s*<note>([^<>]*)</note>\s*<result>.*?</result>\s*'
                        r'<usage><subagent_tokens>\d+</subagent_tokens><tool_uses>\d+</tool_uses>'
                        r'<duration_ms>\d+</duration_ms></usage>\s*', re.S)
NOTICE_ENVELOPE = re.compile(r'\s*<task-notification>(.*?)<summary>.*?</summary>(.*)</task-notification>\s*', re.S)
FAILED_BASH = re.compile(r'Background command "(.+)" failed with exit code (-?[1-9][0-9]*)')
# Measured on 2.1.331 (five witnesses): a Bash call with no description is named in its completion notice's summary
# by its command, with & < > written as XML entities and quotes and line breaks kept as they are. No longer than the
# longest witness, since a shortened form is not measured.
UNDESCRIBED_COMMAND_LIMIT = 491
# In 2.1.331 an owned timed-out Bash or a background Bash acknowledged with a cwd hint can report exit 1 this way.
NO_MATCHES = 'completed (exit code 1: No matches found)'


def command_summary_name(command):
    """The name a completion notice gives a Bash call made with no description, or None outside the measured length."""
    if not isinstance(command, str) or not command or len(command) > UNDESCRIBED_COMMAND_LIMIT:
        return None
    return command.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


@dataclass(frozen=True)
class TaskNotice:
    kind: str
    task: str
    call: str | None
    output: str


# Claude Code 2.1.348 writes a finished agent's notice with the Agent call's id in its header too (measured 16 Dec 2026
# on two disposable 2.1.348 sessions, names and equality only: task-id, tool-use-id, output-file and status, the
# tool-use-id equal to the Agent call's id). Read so only for a caller that names one of these releases and binds that
# id to its own Agent call; the body keeps every requirement of the 2.1.331 finished form. Claude Code 2.1.351 writes
# the same header (measured 17 Dec 2026 on one disposable 2.1.351 session, names and equality only: the same tags in
# the same order, status completed, task-id, tool-use-id and output-file each equal to its Agent call's own).
# Claude Code 2.1.352 writes it too (measured 18 Dec 2026 on one disposable 2.1.352 run of the release check's own
# stages, names and equality only: the same tags in the same order, read by this parser's 2.1.351 branch, task-id,
# tool-use-id and output-file each equal to its Agent call's own).
# Claude Code 2.1.353 writes it too (measured 19 Dec 2026 on one disposable 2.1.353 run of the release check's own
# stages, names and equality only: read by this parser's 2.1.351 branch and not as 2.1.353, task-id, tool-use-id and
# output-file each equal to its Agent call's own, in the order call, result, finished notice, turn end).
# Claude Code 2.1.355 writes it too (measured 22 Dec 2026 on one disposable 2.1.355 run, names and equality only: read
# by this parser's 2.1.351 branch and not as 2.1.355, the same three equalities, in the same order).
# Claude Code 2.1.358 writes it too (measured 25 Dec 2026 on one disposable 2.1.358 structure census, names and
# equality only: with only this set widened the child case passes, and holds at the finished notice without).
FINISHED_CALL_VERSIONS = frozenset({'2.1.348', '2.1.351', '2.1.352', '2.1.353', '2.1.355', '2.1.358'})
# Claude Code 2.1.358 carries that finished notice through the private task queue (measured 25 Dec 2026 on the two
# retained structure samples of its release check and one structure census, structure and equality only): one
# enqueue, a textless dequeue at the exact head, then one recorded notice row, either at once, parented to the finished
# turn's own duration, or after that turn's last answer and its duration, both written after the dequeue and dated
# between the enqueue and it. Read so only where a reading binds this release for both the child and the watch gates.
FINISHED_QUEUE_VERSIONS = frozenset({'2.1.358'})
FINISHED_CHILD_CONSUMPTION = 'finished-child-consumption-unproved'  # settled, until the ledger proves its whole turn
FINISHED_CHILD_OWNER = 'finished-child-owner-unproved'  # its carrier or its Agent join not proved: never discharged


def linked_notice(text, version=None):
    """Only the measured completion envelopes. Descriptions and result text supply no evidence. VERSION, where the
    caller names it, admits that release's measured finished form (FINISHED_CALL_VERSIONS)."""
    envelope = NOTICE_ENVELOPE.fullmatch(text) if isinstance(text, str) else None
    if envelope is None:
        return None
    fields = _header(envelope[1])
    if not fields or fields.get('status') != 'completed' or not fields.get('task-id') or not fields.get('output-file'):
        return None
    base = {'task-id', 'status', 'output-file'}
    call = fields.get('tool-use-id')
    if not envelope[2].strip() and set(fields) == base | {'tool-use-id'} and call:
        return TaskNotice('bash', fields['task-id'], call, fields['output-file'])
    body = AGENT_BODY.fullmatch(envelope[2])
    if body is not None:
        if body[1] == INTERIM and set(fields) == base | {'tool-use-id'} and call:
            return TaskNotice('interim', fields['task-id'], call, fields['output-file'])
        if body[1] == FINISHED and set(fields) == base:
            return TaskNotice('finished', fields['task-id'], None, fields['output-file'])
        if (version in FINISHED_CALL_VERSIONS and body[1] == FINISHED and set(fields) == base | {'tool-use-id'}
                and native_task_id(call)):
            return TaskNotice('finished', fields['task-id'], call, fields['output-file'])
    return None


def queued_finished_call(text, version, binding):
    """The finished Agent notice that names its call, as the private queue carries it on a release measured so
    (FINISHED_QUEUE_VERSIONS), where BINDING admits that very release for both the child and the watch gates; else
    None. No other release, form or binding reads it here."""
    if (not isinstance(version, str) or version not in FINISHED_QUEUE_VERSIONS or not binding.admits('child', version)
            or not binding.admits('watch', version)):
        return None
    notice = linked_notice(text, version)
    return notice if notice is not None and notice.kind == 'finished' and notice.call is not None else None


def finished_call_carrier(row, binding):
    """The text of a recorded notice row that carries queued_finished_call's form on its own admitted release."""
    text = _recorded_task_notice_text_shape(row)
    return text if text is not None and queued_finished_call(text, row.get('version'), binding) else None


def queued_task_notice(text):
    """Include the measured failed Bash envelope in the private queue walk."""
    if (notice := linked_notice(text)) is not None:
        return notice
    envelope = NOTICE_ENVELOPE.fullmatch(text) if isinstance(text, str) else None
    if envelope is None:
        return None
    fields = _header(envelope[1])
    if fields is None or not native_task_id(fields.get('task-id')):
        return None
    call, output = fields.get('tool-use-id'), fields.get('output-file')
    if (fields.keys() == {'task-id', 'tool-use-id', 'output-file', 'status'}
            and fields['status'] == 'failed' and native_task_id(call) and output and not envelope[2].strip()
            and FAILED_BASH.fullmatch(text.partition('<summary>')[2].partition('</summary>')[0])):
        return TaskNotice('failed-bash', fields['task-id'], call, output)
    return None


def queued_reaped_notice(text):
    """The envelope of the 2.1.331 memory-pressure kill (REAPED_LINKED_VERSION) as a 'killed' TaskNotice, or None.
    Only its fields are read here: the summary and the note are proved whole against the task's own acknowledgement
    (reaped_notice_text) before anything ends."""
    envelope = NOTICE_ENVELOPE.fullmatch(text) if isinstance(text, str) else None
    if envelope is None:
        return None
    fields, rest = _header(envelope[1]), _header(envelope[2])
    if (fields is None or fields.keys() != {'task-id', 'tool-use-id', 'output-file', 'status'}
            or fields['status'] != 'killed' or not native_task_id(fields['task-id'])
            or not native_task_id(fields['tool-use-id']) or not fields['output-file'] or rest != {'note': REAPED}):
        return None
    return TaskNotice('killed', fields['task-id'], fields['tool-use-id'], fields['output-file'])


def reaped_notice_text(task, acknowledgement):
    """The exact 2.1.331 memory-pressure kill notice of an owned root background task, from its acknowledgement's
    output file and description, or None for a call named by its command, whose killed form is not measured."""
    killed = shell_notice_text(task, 'killed', acknowledgement, disposition=REAPED_SUMMARY)
    ending = '</summary>\n</task-notification>'
    if killed is None or not killed.endswith(ending):
        return None
    return killed[:-len(ending)] + f'</summary>\n<note>{REAPED}</note>\n</task-notification>'


def linked_root(entry, session):
    return entry.get('isSidechain') is False and entry.get('sessionId') == session


def native_task_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]+', value) is not None


REQUEST_HASH = re.compile(r'[0-9a-f]{64}')
REQUEST_KEYS = {'type', 'sessionId', 'id', 'timestamp', 'version', 'querySource', 'shapeHash',
                'params', 'keep', 'tail', 'cacheControl', 'requestDigest'}


def valid_request_hash(value):
    return isinstance(value, str) and REQUEST_HASH.fullmatch(value) is not None


# Measured on 2.1.351 by one ordinary turn's census (kinds, key sets and value types only): the request envelope's
# own key set, and two versionless bookkeeping forms. This gate remains exclusive to 2.1.351.
ORDINARY_VERSIONS = frozenset({'2.1.351'})
REQUEST_KEYS_351 = frozenset({'type', 'sessionId', 'id', 'timestamp', 'version', 'querySource', 'shapeHash', 'params',
                              'keep', 'tail', 'cacheControl', 'requestDigest', 'account', 'echoWireToolInputs',
                              'thread'})
ROUTE_KIND = 'api-request-route'


def literal(version, versions) -> bool:
    """Whether VERSION is one of VERSIONS by its own literal string: a malformed (unhashable or non-string) version
    is never one, and never raises."""
    return isinstance(version, str) and version in versions


MALFORMED_VERSION = '<malformed version>'  # no release: equal to no measured version, hashable, in no set


def row_version(row):
    """The version a reader keeps from ROW: its own literal string, None where it has none (absent or null, as ever),
    and MALFORMED_VERSION for any other value (a list, a mapping, a number), so a later membership test or a version
    carried to a versionless queue row never raises and never matches a measured release."""
    version = row.get('version')
    return version if version is None or isinstance(version, str) else MALFORMED_VERSION


ROUTE_KEYS = frozenset({'type', 'sessionId', 'credential', 'provider'})
OWNER_KEYS_351 = frozenset({'type', 'sessionId', 'accountUuid', 'organizationUuid', 'via'})


def route_row(row, session) -> bool:
    """2.1.351's api-request-route row, by its measured key set and this session: bookkeeping that bears on no
    input, turn, receipt or tool state. Its 'credential' is opaque: only the key's presence is checked; its value is
    never read, typed, compared, copied or shown. It carries no version: its release is proved by its place
    (OrdinaryBookkeeping)."""
    return (isinstance(row, dict) and row.keys() == ROUTE_KEYS and row['type'] == ROUTE_KIND
            and row['sessionId'] == session and isinstance(row['provider'], str))


def owner_row_351(row, session) -> bool:
    """2.1.351's session-owner row, by its measured key set (its 'via' beside the earlier fields), all strings, of
    this session. Versionless: its release is proved by its place (OrdinaryBookkeeping)."""
    return (isinstance(row, dict) and row.keys() == OWNER_KEYS_351 and row['type'] == 'session-owner'
            and row['sessionId'] == session
            and all(isinstance(row[key], str) for key in ('accountUuid', 'organizationUuid', 'via')))


def _request_351(row, session, versions) -> bool:
    """2.1.351's request envelope by its measured key set and value types, on its own literal release where VERSIONS
    holds it. Its main-thread source, native id and hashes are required in 2.1.331's form: not measured on 2.1.351,
    so a difference holds."""
    keep, tail = row.get('keep'), row.get('tail')
    return (row.keys() == REQUEST_KEYS_351 and row['type'] == 'api-request' and row['sessionId'] == session
            and literal(row['version'], ORDINARY_VERSIONS) and literal(row['version'], versions)
            and row['querySource'] == 'repl_main_thread' and type(keep) is int and keep >= 0
            and native_task_id(row['id']) and isinstance(row['timestamp'], str)
            and isinstance(row['params'], dict) and isinstance(row['cacheControl'], list)
            and isinstance(row['thread'], dict) and isinstance(row['account'], str)
            and type(row['echoWireToolInputs']) is bool
            and valid_request_hash(row['shapeHash']) and valid_request_hash(row['requestDigest'])
            and isinstance(tail, list) and bool(tail) and all(map(valid_request_hash, tail)))


def request_shape_351(row, session) -> bool:
    """A 2.1.351 request row in its measured key set and value types, of this session: the shape the census saw,
    with no claim about its source (main_thread_request reads that)."""
    keep = row.get('keep')
    return (isinstance(row, dict) and row.keys() == REQUEST_KEYS_351 and row['type'] == 'api-request'
            and row['sessionId'] == session and literal(row['version'], ORDINARY_VERSIONS)
            and type(keep) is int and keep >= 0
            and all(isinstance(row[key], str) for key in ('id', 'timestamp', 'querySource', 'shapeHash',
                                                          'requestDigest', 'account'))
            and isinstance(row['params'], dict) and isinstance(row['cacheControl'], list)
            and isinstance(row['thread'], dict) and type(row['echoWireToolInputs']) is bool
            and isinstance(row['tail'], list) and all(isinstance(item, str) for item in row['tail']))


# Claude Code 2.1.355's ordinary bookkeeping (measured 22 Dec 2026 on one disposable 2.1.355 run, structure and equality
# only): its session-owner rows in 2.1.351's form (owner_row_351), its route rows in the exact route key set
# (route_row), and its request envelope in 2.1.351's key set beside one keep-dependent key, base: present exactly where
# keep is positive (as 2.1.331's envelope carries it), a native id equal to the immediately prior request's id in the
# same session. These forms are RECOGNIZED here and never admitted: a recognized row is held all the same (no reading
# was proved neutral to it), and ORDINARY_VERSIONS, the grouped join and every admission keep 2.1.351 alone.
ORDINARY_RECOGNIZED_VERSIONS = frozenset({'2.1.355'})


def request_shape_355(row, session) -> bool:
    """A 2.1.355 request row in its measured key set and value types, of this session: request_shape_351's shape with
    base where keep is positive, a native id. Its link to the prior request is judged in order (OrdinaryBookkeeping)."""
    return (isinstance(row, dict) and literal(row.get('version'), ORDINARY_RECOGNIZED_VERSIONS)
            and request_envelope_with_base(row, session))


def request_envelope_with_base(row, session) -> bool:
    """Structure only. Ordinary bookkeeping and the private probe each check their own release."""
    if not isinstance(row, dict):
        return False
    keep = row.get('keep')
    if (row.get('type') != 'api-request' or row.get('sessionId') != session
            or type(keep) is not int or keep < 0):
        return False
    return (row.keys() == (REQUEST_KEYS_351 | {'base'} if keep else REQUEST_KEYS_351)
            and all(isinstance(row[key], str) for key in ('id', 'timestamp', 'querySource', 'shapeHash',
                                                          'requestDigest', 'account'))
            and isinstance(row['params'], dict) and isinstance(row['cacheControl'], list)
            and isinstance(row['thread'], dict) and type(row['echoWireToolInputs']) is bool
            and isinstance(row['tail'], list) and all(isinstance(item, str) for item in row['tail'])
            and (not keep or native_task_id(row['base'])))


def _id_digest(value):
    """A request id held by its digest alone (the bookkeeping keeps no value), and only an id in the native form the
    measured base is compared by: anything else, a string that cannot be encoded included, has no digest (None)."""
    return hashlib.sha256(value.encode()).hexdigest() if native_task_id(value) else None


# Ordinary bookkeeping only. The 2.1.358 census had two zero-keep starts and eleven positive-keep links.
# This is independent of watch, grouped restart, main-thread admission and 2.1.355 recognition.
ORDINARY_358 = '2.1.358'


def _request_358(row, session, previous):
    """Return only the next link digest, or None for an unproved request. A start never carries base."""
    if (row.get('version') != ORDINARY_358 or not request_envelope_with_base(row, session)
            or row['querySource'] != 'repl_main_thread' or not valid_request_hash(row['shapeHash'])
            or not valid_request_hash(row['requestDigest']) or not row['tail']
            or not all(map(valid_request_hash, row['tail']))
            or (row['keep'] and (previous is None or row['base'] == row['id']
                                 or _id_digest(row['base']) != previous))):
        return None
    return _id_digest(row['id'])


def _ordinary_context_358(row):
    """The next versioned kinds observed after ordinary owner and route rows. No transcript carrier or end."""
    kind = row.get('type')
    if 'queueTranscriptOnly' in row:
        return False
    if kind == 'api-request-shape':
        return 'isSidechain' not in row
    return (row.get('isSidechain') is False
            and (kind in ('user', 'assistant', 'attachment')
                 or kind == 'system' and row.get('subtype') == 'compact_boundary'))


# The versionless rows the census saw after a 2.1.351 turn's end, before the next turn (after_turn.CLAUDE_BLOCK_351):
# a run of these, and nothing else, keeps that end as the context that proves them.
_AFTER_END = frozenset({'last-prompt', 'custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner',
                        'atis-latch', ROUTE_KIND, 'cost-state'})


class OrdinaryBookkeeping:
    """Ordinary bookkeeping, read where the record would otherwise pass it unseen (claude.INPUT_IGNORED holds
    session-owner and api-request for every release): every route row, every session-owner row and every request row
    on the measured releases. Only a route row, a kind no reader knew before, is taken out of the readers' flow (take()
    True); session-owner and request rows are judged here and read on as ever, so their own readers (the background
    tasks' version, the request queue) see them unchanged. No row or value is kept: each waiting row is held as its
    line and fixed flags alone, so the route row's opaque credential never enters this state.

    - A witness is a row of this session, not a sidechain, with a literal string version; a 2.1.351 request row is one
      only in its measured shape (request_shape_351). Nothing else judges a waiting row.
    - A 2.1.351 request row in any other shape or session is unproved. A request row with no literal version, where
      the session's last witness was 2.1.351 (a 2.1.351 turn), is unproved too; elsewhere it reads as ever.
    - A route or session-owner row waits for the witnesses around it. The next one judges it. Until then, the previous
      one judges it only where that is a 2.1.351 turn's end followed by nothing but the measured after-end rows
      (_AFTER_END): an unrelated earlier row proves nothing.
    - Judged on 2.1.351: a route row in its measured form and a session-owner in its measured 2.1.351 form, of this
      session, are proved; anything else (an older owner on a 2.1.351 turn, another session, another key set) is not.
    - On 2.1.358 the next ordinary context proves the exact versionless forms. Until then only a complete
      measured suffix of a turn end proves them. A request must start or continue its own measured chain
      and cannot prove a pending row.
    - Judged on another release: a route row or a 2.1.351-shaped owner is unproved; an older owner reads as ever.
    - With no witness yet (an unresolved prefix): a route row or a 2.1.351-shaped owner is held; an older owner reads
      as ever.
    Unproved and held rows hold their readers (held()).
    - On 2.1.355 (ORDINARY_RECOGNIZED_VERSIONS) the measured forms are recognized, in a record apart (recognized,
      unrecognized): owner and route rows as the next 2.1.355 witness judges them, request rows in their measured shape
      linked to the immediately prior recognized request. Recognition proves nothing and changes no held line."""

    def __init__(self, session):
        self.session, self.pending, self.unproved = session, [], []
        self.end_context = False  # a 2.1.351 turn's end, followed only by after-end rows since
        self.witnessed = None  # the release of the session's last witness
        # Recognition of 2.1.355's measured forms (ORDINARY_RECOGNIZED_VERSIONS), apart from every hold: the lines of
        # rows recognized in those forms, and of 2.1.355 request rows that are not. Neither list changes what is held.
        self.recognized, self.unrecognized = [], []
        self.prior_request = None  # the digest of the session's immediately prior request id, None where unresolved
        self.prior_358 = None  # separate from the 2.1.355 recognition chain
        self.tail_358 = None  # last line, end id digest and fixed kinds only
        self.routes_proved_358 = None  # this take's verdict on all routes in the batch, None until judged

    def interrupt(self):
        """A row taken privately by another reader cannot be part of an ordinary end."""
        self.tail_358 = None
        self.routes_proved_358 = None

    @property
    def provisional(self):
        return self.tail_358 is not None and self.tail_358[2] in _END_FORMS_358

    def take(self, line, row) -> bool:
        """True where ROW is a route row (bookkeeping, out of the readers' flow); False for every other row, after
        judging a request row, or the waiting rows against a witness."""
        self.routes_proved_358 = None
        if not isinstance(row, dict) or row.get('isSidechain') is True:
            self.interrupt()
            return False
        kind, version = row.get('type'), row.get('version')
        same = row.get('sessionId') == self.session
        if self.tail_358 is not None or kind == 'system' and version == ORDINARY_358:
            self.tail_358 = _end_358(self.tail_358, line, row, self.session)
        if kind == 'api-request':
            link = _request_358(row, self.session, self.prior_358)
            if version == ORDINARY_358 and link is None:
                self.unproved.append(line)
            if same or not isinstance(row.get('sessionId'), str) or not row['sessionId']:
                self.prior_358 = link  # a foreign release or an unresolved predecessor breaks the chain
        elif same and 'version' in row and version != ORDINARY_358:
            self.prior_358 = None
        if kind in (ROUTE_KIND, 'session-owner'):
            # Fixed flags alone: whether it is in a measured 2.1.351 form, and whether it is a route row at all.
            measured = route_row(row, self.session) or owner_row_351(row, self.session)
            self.pending.append((line, measured, kind == ROUTE_KIND, self.end_context))
            return kind == ROUTE_KIND
        if kind == 'api-request' and not isinstance(version, str):
            if literal(self.witnessed, ORDINARY_VERSIONS) or self.witnessed == ORDINARY_358:
                self.unproved.append(line)  # no version evidence of its own
            if same:
                self.prior_request = None  # an unversioned request: nothing links across it
            return False
        if kind == 'api-request' and literal(version, ORDINARY_VERSIONS) and not request_shape_351(row, self.session):
            self.unproved.append(line)  # never a witness
            if same:
                self.prior_request = None  # this session's link only: another session's request never breaks it
            return False
        if isinstance(version, str) and same:
            if self.pending:
                self._judge(row)
            self.witnessed = version
            self.end_context = (literal(version, ORDINARY_VERSIONS) and kind == 'system'
                                and row.get('subtype') == 'turn_duration')
        elif kind not in _AFTER_END:
            self.end_context = False
        if kind == 'api-request' and same:
            self._recognize_request(line, row, version)  # after the rows it witnesses are judged, in file order
        return False

    @staticmethod
    def _verdict(measured, route, release):
        """True proved, False unproved, None as ever (an older owner, outside 2.1.351)."""
        if literal(release, ORDINARY_VERSIONS):
            return measured
        return False if measured or route else None

    def _judge(self, row):
        version = row['version']
        if version == ORDINARY_358:
            proved = self.witnessed in (None, ORDINARY_358) and _ordinary_context_358(row)
            for line, measured, route, _ in self.pending:
                accepted = proved and measured
                if route:
                    self.routes_proved_358 = accepted and self.routes_proved_358 is not False
                if not accepted:
                    self.unproved.append(line)
            self.pending = []
            return
        recognized = literal(version, ORDINARY_RECOGNIZED_VERSIONS)
        for line, measured, route, _ in self.pending:
            if route:
                self.routes_proved_358 = False
            if self.witnessed == ORDINARY_358 or self._verdict(measured, route, version) is False:
                self.unproved.append(line)
            if recognized:
                (self.recognized if measured else self.unrecognized).append(line)
        self.pending = []

    def _recognize_request(self, line, row, version):
        """A request row of this session, in order: on 2.1.355, recognized only in its measured shape and, where it
        carries base, with base equal to the immediately prior request's id, itself recognized. Any other request,
        of any release, leaves no prior id to link to, so nothing carries over an unresolved or foreign predecessor."""
        if not literal(version, ORDINARY_RECOGNIZED_VERSIONS):
            self.prior_request = None
            return
        # Its own id must be in the native form the next base is compared by; a malformed one, even a string that
        # cannot be encoded, leaves the request unrecognized and nothing to link to.
        linked = (request_shape_355(row, self.session) and native_task_id(row['id'])
                  and (not row['keep'] or (self.prior_request is not None
                                           and _id_digest(row['base']) == self.prior_request)))
        (self.recognized if linked else self.unrecognized).append(line)
        self.prior_request = _id_digest(row['id']) if linked else None

    def held(self) -> list:
        """Every taken row not proved: unproved, or waiting with no context that proves it."""
        if self.provisional:
            return sorted(set(self.unproved))  # still pending: the next row can revoke the proof
        waiting = [line for line, measured, route, after_end in self.pending
                   if self.witnessed == ORDINARY_358
                   or self._verdict(measured, route, next(iter(ORDINARY_VERSIONS)) if after_end else None) is False]
        return sorted({*self.unproved, *waiting})


def main_thread_request(row, session, versions=(LINKED_VERSION,)):
    """The measured request envelope, without any claim about its messages. 2.1.351's own key set is read only on
    that literal release, and only where VERSIONS (a reading's admitted set) holds it."""
    if literal(row.get('version'), ORDINARY_VERSIONS):
        return _request_351(row, session, versions)
    keep, tail = row.get('keep'), row.get('tail')
    return (row.get('type') == 'api-request' and row.get('sessionId') == session
            and literal(row.get('version'), versions) and row.get('querySource') == 'repl_main_thread'
            and type(keep) is int and keep >= 0
            and row.keys() == (REQUEST_KEYS | {'base'} if keep else REQUEST_KEYS)
            and native_task_id(row['id']) and (not keep or native_task_id(row['base']))
            and isinstance(row['params'], dict) and isinstance(row['cacheControl'], list)
            and valid_request_hash(row['shapeHash']) and valid_request_hash(row['requestDigest'])
            and isinstance(tail, list) and bool(tail) and all(map(valid_request_hash, tail)))


def linked_notice_origin(entry, versions=(LINKED_VERSION,)):
    return literal(entry.get('version'), versions) and _linked_notice_origin_shape(entry)


def _linked_notice_origin_shape(entry):
    origin = entry.get('origin')
    return (entry.get('type') == 'user'
            and not entry.get('isSidechain') and isinstance(origin, dict) and origin.get('kind') == 'task-notification')


def recorded_task_notice_text(entry, *, task_only=False, versions=(LINKED_VERSION,)):
    if not literal(entry.get('version'), versions):
        return None
    return _recorded_task_notice_text_shape(entry, task_only=task_only)


def _recorded_task_notice_text_shape(entry, *, task_only=False):
    if not _linked_notice_origin_shape(entry) or entry.get('isSidechain') is not False:
        return None
    origin, message, prompt = entry['origin'], entry.get('message'), entry.get('promptId')
    fields = {'kind', 'producer'} if task_only else {'kind', 'producer', 'runId'}
    if (set(origin) != fields or origin['producer'] != 'session-task'
            or not task_only and (not isinstance(origin['runId'], str) or not origin['runId'])
            or entry.get('promptSource') != 'system' or entry.get('rowSource') != 'recorded'
            or entry.get('turnOrigin') != 'task_notification' or entry.get('queueSkipAttachments') is not True
            or not isinstance(prompt, str) or not prompt or entry.get('turnPromptId') != prompt
            or not isinstance(message, dict) or message.get('role') != 'user'):
        return None
    content = message.get('content')
    return content if isinstance(content, str) else None


def linked_user_notice(entry, *, own_shell=False, versions=(LINKED_VERSION,)):
    """A notice row of an admitted version (VERSIONS), read in its own version's measured form. A row of a release in
    FINISHED_CALL_VERSIONS reaches here only where a binding admits that release; until one does, it never does."""
    if not literal(entry.get('version'), versions):
        return None
    return linked_user_notice_shape(entry, own_shell=own_shell, version=entry.get('version'))


def linked_user_notice_shape(entry, *, own_shell=False, version=None):
    notice = linked_notice(_recorded_task_notice_text_shape(entry), version)
    return notice if notice is not None and (notice.kind != 'bash' or own_shell) else None


def queued_monitor_event(text):
    """The measured standalone Monitor event: a task-only header, or the completed envelope naming its call."""
    event = monitor_event(text)
    if event is None or not native_task_id(event[1]):
        return None
    call, task, status = event
    if call is None:
        return TaskNotice('monitor', task, None, '')
    if native_task_id(call) and status == 'completed':
        envelope = NOTICE_ENVELOPE.fullmatch(text)
        if envelope is not None and _header(envelope[1]).get('output-file'):
            return TaskNotice('monitor', task, call, '')
    return None


def recorded_monitor_callback(row, session):
    """Name the launch hold on the measured recorded Monitor carrier forms."""
    if not BashAbsorption.root(row, session) or dated_row(when(row.get('timestamp')), row) is None:
        return False
    for task_only in (True, False):
        text = recorded_task_notice_text(row, task_only=task_only)
        event = monitor_event(text)
        if event is not None and native_task_id(event[1]):
            if task_only:
                return event[0] is None
            if native_task_id(event[0]) and event[2] == 'completed':
                envelope = NOTICE_ENVELOPE.fullmatch(text)
                return envelope is not None and bool(_header(envelope[1]).get('output-file'))
    return False


STOPPED_NOTE = ('No completion record was found for it in the previous session. It may have been stopped (via the UI, '
                'Monitor timeout, or agent teardown — these leave no transcript marker), or it may have been running '
                'when the previous Claude Code process exited. Check the output file for partial results before '
                'assuming it completed.')
STOPPED_RESUME = 'the stopped notice of a task the previous process left running'
UNPROVED_MONITOR_LAUNCH = 'monitor callback: launch unproved'


@dataclass
class MonitorSpan:
    """One Monitor callback's evidence, from its Monitor's call to its callback's end (or latest row while open).
    Its owner and launch are proved again on every reading, never stored as settled."""
    call: str
    task: str
    first: datetime
    last: datetime
    turn: int | None = None  # the reader's turn index for the callback turn, once it has ended


def launch_window_held(spans, scope):
    """Whether any span of evidence falls outside one launch window of the joined history."""
    return any(not launch_window_owns(span, scope) for span in spans)


def launch_window_owns(span, scope):
    """The whole proof, including any ancestor attachments, lies within one window of the joined history."""
    if span is None or scope is None:
        return False
    starts = [at for at, _ in scope[1]]
    earlier = [index for index, at in enumerate(starts) if at <= span.first]
    if not earlier or span.last < span.first:
        return False
    following = earlier[-1] + 1
    return following == len(starts) or span.last < starts[following]


def dated_row(at, row):
    if at is not None:
        try:
            if datetime.fromisoformat(row['timestamp']).utcoffset() is not None:
                return at
        except (TypeError, ValueError, KeyError):
            pass
    return None


def resume_lineage(row, session):
    return (type(row.get('v')) is int
            and row == {'type': 'derived-from', 'v': 1, 'sessionId': session,
                        'sessions': [{'type': 'claude_code_session', 'id': session, 'via': 'resume'}]})


def stopped_resume_notice(entry, session, binding=UNBOUND):
    """The measured 2.1.331 resume notice for a task the previous process left running. Whether that task's output
    was delivered is not in the record. Return only its identities for a separate durable proof."""
    if (entry.get('type') != 'user' or binding.measured('bash-restart', entry.get('version')) != LINKED_VERSION
            or (text := stopped_transcript_text(entry, session)) is None):
        return None
    return stopped_resume_text(text)


def stopped_transcript_text(entry, session):
    """The native transcript-only carrier shared by the two stopped forms."""
    message = entry.get('message')
    if (linked_root(entry, session) and entry.get('origin') == {'kind': 'task-notification'}
            and entry.get('rowSource') == 'harness' and entry.get('promptSource') == 'system'
            and entry.get('queueSkipAttachments') is True and entry.get('queueTranscriptOnly') is True
            and native_task_id(entry.get('promptId')) and not entry.keys() & {'turnPromptId', 'turnOrigin'}
            and isinstance(message, dict) and message.get('role') == 'user'
            and isinstance(message.get('content'), str)):
        return message['content']


def stopped_resume_text(text):
    """The measured envelope a resumed 2.1.331 process writes for a task the previous process left running:
    (call, task), or None. The resumed process queues it first, so its enqueue opens that process's own queue."""
    envelope = NOTICE_ENVELOPE.fullmatch(text) if isinstance(text, str) else None
    if envelope is None:
        return None
    fields, rest = _header(envelope[1]), _header(envelope[2])
    if (fields is not None and set(fields) == {'task-id', 'tool-use-id', 'status'}
            and fields['status'] == 'stopped' and native_task_id(fields['task-id'])
            and native_task_id(fields['tool-use-id']) and rest == {'note': STOPPED_NOTE}):
        return fields['tool-use-id'], fields['task-id']
    return None


AGGREGATE_STOPPED_HEADER = re.compile(r'\s*(?:<task-id>[^<>]+</task-id>\s*){2,}<status>stopped</status>\s*')


def aggregate_stopped_text(text):
    """A stopped transcript groups distinct task labels and has no call or outcome evidence."""
    envelope = NOTICE_ENVELOPE.fullmatch(text)
    if envelope is None or AGGREGATE_STOPPED_HEADER.fullmatch(envelope[1]) is None:
        return False
    labels = [label.strip() for label in re.findall(r'<task-id>([^<>]+)</task-id>', envelope[1])]
    note = _header(envelope[2])
    return (all(labels) and len(labels) == len(set(labels))
            and bool(text.partition('<summary>')[2].partition('</summary>')[0].strip())
            and note is not None and note.keys() == {'note'} and bool(note['note'].strip()))


@dataclass
class PendingNotice:
    notice: TaskNotice
    text: str
    at: datetime
    dequeued_at: datetime | None = None
    dequeued_index: int | None = None
    absorption: 'BashAbsorption | None' = None
    completion: 'TaskNoticeAbsorption | None' = None
    early: 'EarlyWatchBinding | None' = None
    read: int = 0  # rows this queue has read since the enqueue
    unmeasured: bool = False  # a row since the enqueue that no measured absorption admits before its opening row
    previous_end: tuple[str, datetime] | None = None
    assistant_parent: tuple[str, str, datetime] | None = None
    slot: 'QueueSlot | None' = None  # the native enqueue this notice was read from
    version: str | None = None  # the program version the queue read at its enqueue
    companion: tuple[str, tuple[str, str], datetime] | None = None  # an input removed just before: text, ids, time
    contested: bool = False  # its dequeue was taken while another item was queued: it may not be this notice's
    through: str | None = None  # the open call's result read while its dequeue was contested
    continuation: str | None = None  # the queued prompt that dequeue opened, continuing the turn on the same chain
    # 2.1.358's queued finished child notice (queued_finished_call) alone: the open turn's chain tip at the enqueue,
    # that turn's last answer and duration read after the dequeue, and whether any other row came between.
    child: bool = False
    tip: str | None = None
    prior: tuple[str, datetime] | None = None
    prior_end: tuple[str, datetime] | None = None
    stray: bool = False
    boundary: int | None = None  # the ordinal of the last compaction boundary before the enqueue
    end: tuple[str, datetime] | None = None  # the duration that closed the proved chain, with nothing since
    pair: 'PairedWatch | None' = None
    # A batch of 2.1.331 memory-pressure kills queued together (QueueDrain): the kills enqueued right after this one,
    # in order, each its own PendingNotice; how many of the batch's dequeues were read; and, once this one is carried,
    # the carrier row the next must be parented to. Every item is settled or held on its own.
    followers: list = field(default_factory=list)
    drained: int = 0
    dequeued_from: datetime | None = None  # the batch's latest dequeue so far
    after: str | None = None


@dataclass(frozen=True)
class TakenTaskNotice:
    notice: TaskNotice
    at: datetime
    watch: bool = False
    follows: bool = False  # a later carrier of a batch of kills (QueueDrain): it joins the turn the first one opened


@dataclass
class FailedBashCallback:
    """The native branch opened by one dequeued failed Bash notification, or by one standalone Monitor event, whose
    evidence begins at its Monitor's own call."""

    pending: PendingNotice
    prompt: str
    parent: str
    latest: datetime
    owner: 'MonitorStart | None' = None
    answered: bool = False
    calls: dict[str, str] = field(default_factory=dict)
    rows: set[str] = field(default_factory=set)
    run: int | None = None  # the session's metadata run read so far, in its order (failed Bash callbacks alone)
    hinted: bool = False  # a failed Bash notice on its cwd-hint acknowledgement (BackgroundBash.dequeued_failed_ack)

    def advance(self, row, at, session, *, metadata, nested=False):
        kind = row.get('type')
        run = self.follow_run(row, session)
        if kind not in ('user', 'assistant', 'system'):
            if kind in ('queue-operation', 'file-history-delta'):
                return 'open' if row.get('sessionId', session) == session and not row.get('isSidechain') else None
            if (kind in WATCH_METADATA and TaskNoticeAbsorption.bookkeeping(row, session) or metadata
                    or run == len(METADATA_RUN) and run_bridge(row, METADATA_RUN[-1], session)):
                return 'open'
            if kind == 'attachment' and self.pending.notice.kind == 'failed-bash' and self.attachment(row, at, session,
                                                                                                    nested):
                return 'open'
            return None
        uuid, parent = row.get('uuid'), row.get('parentUuid')
        if (not BashAbsorption.root(row, session) or dated_row(at, row) is None or at < self.latest
                or parent != self.parent or not native_task_id(uuid) or uuid in self.rows or uuid == parent
                or uuid == self.pending.previous_end[0]):
            return None
        if kind == 'user':
            result = root_tool_result(row)
            call = result.get('tool_use_id') if result is not None else None
            if (not native_task_id(call) or row.get('promptId') != self.prompt
                    or parent != row.get('sourceToolAssistantUUID') or self.calls.get(call) != parent
                    or not isinstance(result.get('is_error', False), bool)):
                return None
            del self.calls[call]
        if kind == 'system':
            if (row.get('subtype') == 'turn_duration' and type(row.get('durationMs')) is int
                    and row['durationMs'] > 0 and self.answered and not self.calls):
                return 'ended'
            return None
        if kind == 'assistant':
            message = row.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if (not isinstance(content, list) or not content or message.get('role') != 'assistant'
                    or not all(isinstance(block, dict) and block.get('type') in (
                        'text', 'thinking', 'redacted_thinking', 'tool_use') for block in content)):
                return None
            for block in content:
                if block.get('type') == 'tool_use':
                    call = block.get('id')
                    if not native_task_id(call) or call in self.calls:
                        return None
                    self.calls[call] = uuid
            self.answered = True
        self.rows.add(self.parent)
        self.parent, self.latest = uuid, at
        return 'open'

    def follow_run(self, row, session):
        """The run read before ROW, and ROW taken into it: in a failed Bash notice's callback alone, the session's
        metadata run (METADATA_RUN) in its order, every row untimed, versionless and of this session, as measured at a
        person's wall on 2.1.331. Its pointer passes only right after the whole run (advance); a latch alone, a part
        missing or out of order, or any other row on the way leaves the pointer held, as before. A Monitor's callback
        never follows it. The existing metadata passes are unchanged."""
        run, self.run = self.run, None
        kind = row.get('type')
        if (self.pending.notice.kind != 'failed-bash' or kind not in METADATA_RUN or 'timestamp' in row
                or 'version' in row or row.get('isSidechain') or row.get('sessionId') != session):
            return run
        place = METADATA_RUN.index(kind)
        if place == 0 or run == place:
            self.run = place + 1
        return run

    def attachment(self, row, at, session, nested):
        """An attachment of a failed callback's own turn, as measured at a person's wall on 2.1.331 (Dec 15, the
        recogniser bound to the record's place): its deferred_tools_record, a silent_turn_reminder of exactly a type
        and a text, or the queued_command attachment on which the seat's own watch completion absorbed into this turn
        settles (NESTED: that absorption's own final step, TaskNoticeAbsorption.settles); and, in the callback of a
        failed notice on its cwd-hint acknowledgement alone (HINTED, measured on 2.1.331 in one witness), an environment
        attachment of exactly a type, a list of changes and a snapshot. Each continues the
        callback's chain as a dated root row of this session; its time, an attachment's own, may be earlier than the
        chain's and is not taken as its latest. Any other attachment ends the callback's proof, as before."""
        value, uuid = row.get('attachment'), row.get('uuid')
        if (not isinstance(value, dict) or not BashAbsorption.root(row, session) or dated_row(at, row) is None
                or row.get('parentUuid') != self.parent or not native_task_id(uuid) or uuid in self.rows
                or uuid == self.parent):
            return False
        kind = value.get('type')
        if not (nested and kind == 'queued_command'
                or kind == 'deferred_tools_record' and TaskNoticeAbsorption.bookkeeping(row, session)
                or kind == 'silent_turn_reminder' and value.keys() == {'type', 'text'}
                and isinstance(value['text'], str)
                or self.hinted and kind == 'environment' and row.get('version') == LINKED_VERSION
                and value.keys() == {'type', 'changes', 'snapshot'} and isinstance(value['snapshot'], dict)
                and isinstance(value['changes'], list) and all(isinstance(item, dict) for item in value['changes'])):
            return False
        self.rows.add(self.parent)
        self.parent = uuid
        return True


@dataclass(frozen=True)
class ConsumptionSpan:
    first: datetime
    last: datetime


@dataclass
class QueueRequest:
    index: int
    at: datetime
    assistant: tuple[str, str] | None = None  # most recent block UUID and its response's message ID
    ambiguous: bool = False


@dataclass(eq=False)
class QueueSlot:
    """One native enqueue of this record, followed to its own consumption: a textless dequeue at the exact head and
    its one recorded carrier, or the exact item removed as absorbed_mid_turn into the turn open at its enqueue
    through its one bound attachment. A transcript-only stop has a separate transport proof and no consuming turn."""
    text: str | None
    at: datetime | None
    index: int  # its row's place in the record
    exact: bool  # own session, dated, the measured enqueue keys
    turn: str | None  # the prompt of the root turn open at the enqueue, if any
    position: str = 'queued'  # queued, dequeued, removed, disposed, uncertain, draft (returned) or abandoned (resume)
    moved_at: datetime | None = None  # its dequeue or removal
    moved_index: int | None = None  # ordinal of the exact textless dequeue
    removed_index: int | None = None  # ordinal of the absorbed_mid_turn removal (the wall move's placement alone)
    removal: tuple[str, str] | None = None  # (command, delivery) of an absorbed_mid_turn removal
    through: 'QueueSlot | None' = None  # earlier bound attachment between this one and the tool result
    opened: int = 0  # carriers or bound attachments that opened its consuming turn
    opener: str | None = None  # the one that did, while it is the only one (chain grows with its whole turn)
    opened_at: datetime | None = None
    chain: set = field(default_factory=set)
    last: datetime | None = None  # its consuming turn's own end
    crossed: bool = False  # the turn ended or lost continuity before its own dated end
    invalid: bool = False  # contradictory evidence for its consumption
    recorded_attachment: str | None = None
    reply_seen: bool = False
    request_reply: tuple[QueueRequest, str, datetime] | None = None
    notice_carriers: int = 0  # task-notification user rows of its exact text, including competing carriers
    transcript_end: datetime | None = None  # latest evidence in the transcript-only transport
    legacy: str = 'queued'  # its position in the old reader's FIFO reading (_legacy_operation): turns only, never proof
    legacy_moved_at: datetime | None = None
    end_index: int | None = None  # ledger position of the linked duration
    paired_version: str | None = None  # a human command joined to the notice immediately before it
    # Its own exact absorbed_mid_turn removal on literal 2.1.331, whatever turn was open at its enqueue: (command id,
    # delivery id, time). Read only with a carrier in a child record (TaskNoticeQueue.child_delivery_span).
    handoff: tuple | None = None

    @property
    def first(self):
        return self.at


@dataclass(eq=False)
class QueueDrain:
    """A run that takes a whole queue of 2.1.331 memory-pressure kills (REAPED_LINKED_VERSION) at once, as measured on
    a person's seat on 28 Dec 2026 and only in that count (REAPED_BATCH, three): three exact kill notices enqueued one
    after another into an empty queue, then three textless dequeues one after another, which leave it empty, then three
    recorded notice rows on the rows right after, each its own row and its own prompt, each carrying one item's text, in
    the order of the enqueues. A textless dequeue names no item, so none of them says which one it took; but together
    they took all three, so each item left the queue by the last of them. Each item is placed there only when its own
    carrier comes (QueueLedger._drain_carrier); one that never comes stays uncertain, never guessed, and the items
    already placed stay placed."""
    slots: tuple  # the three items, in enqueue order
    dequeues: list  # (time, ordinal) of each dequeue taken so far
    carried: int = 0  # carriers matched so far, in order
    last: str | None = None  # the previous carrier's row, which the next one must be parented to
    prompts: set = field(default_factory=set)  # the carriers' prompts: each its own
    rows: set = field(default_factory=set)  # the carriers' own rows: each its own

    @property
    def emptied(self):
        return len(self.dequeues) == len(self.slots)


@dataclass(eq=False)
class QueueContest:
    """A textless dequeue taken while several exact items were queued: it names none of them."""
    prior: tuple  # (slot, its position before the dequeue), in queue order
    at: datetime
    index: int  # the dequeue's ordinal

    def holds(self, slot):
        return any(candidate is slot for candidate, _ in self.prior)


class QueueLedger:
    """Every native enqueue of the record in record order, before any reader takes them.
    Positions stay exact only while every operation identifies its item; an ambiguous operation leaves the
    items then queued uncertain, never guessed. Only complete rows are observed."""

    QUEUE_KEYS = frozenset({'type', 'operation', 'timestamp', 'sessionId'})
    REMOVE_KEYS = QUEUE_KEYS | {'content', 'reason', 'commandUuid', 'deliveryId'}

    def __init__(self, session, binding=UNBOUND):
        self.session = session
        self.binding = binding  # the absorbed forms' rows read under the watch gate
        self.count = 0
        self.queue = []
        self.by_text = defaultdict(list)
        self.calls = {}  # root assistant row -> its tool-use IDs
        self.results = {}  # root tool-result row -> (index, prompt), or None where its links are not exact
        self.attachments = {}  # bound attachment row in this turn -> (root result, its own slot)
        self.input_hops = {}  # an absorbed input's attachment on an exact result -> the input's slot
        self.row_links = {}  # measured root assistant or attachment UUID -> (parent, index), None if repeated
        self.requests = {}  # own-session request ID -> observed request, or None without an ordered native request
        self.prompts = defaultdict(int)  # root input rows per prompt
        self.firsts = {}  # prompt -> (turnPromptId, turnIndex, promptIndex) of its first counted input row
        self.open_turn = None  # the prompt of the root turn now open
        self.removal_ids = defaultdict(int)
        self.following = []  # slots whose consuming turn is being followed to its end
        self.current = None  # the slot of the enqueue row just observed
        self.line = None  # the physical line of the row just observed, None where the walk gave none
        self.contest = None  # an open QueueContest, until the next prompt row or queue operation
        self.drain = None  # an open QueueDrain, until its last carrier or any other operation or row
        self.version = None  # the nearest preceding explicit record version (queue rows carry none)
        self.launches = None  # this record's launches from the ship's own journal (claude_watch.record_launch_times)
        self.legacy_queue = []  # the old reader's FIFO of the same slots (_legacy_operation)
        self.transcript_prefix = deque(maxlen=5)  # transcript-only carrier prefix and paired watch opening

    def proved(self, slot):
        """The linked, dated completion required for turn and ownership readings."""
        return self.consumption_span(slot) is not None

    def consumption_span(self, slot, *, queue_only=False):
        """The bounds of every attachment's evidence. Only a queue hold can use a linked response without an end."""
        first, last = None, None
        while slot is not None:
            if (not slot.exact or slot.position not in ('dequeued', 'removed') or slot.opened != 1
                    or slot.invalid or slot.transcript_end is not None or len(self.by_text[slot.text]) != 1
                    or slot.removal is not None and any(self.removal_ids[value] != 1 for value in slot.removal)):
                return None
            end = slot.last if not slot.crossed else None
            if end is None and queue_only:
                end = self._request_consumed_at(slot)
            if end is None:
                return None
            first = slot.first if first is None else min(first, slot.first)
            last = end if last is None else max(last, end)
            slot = slot.through
        return ConsumptionSpan(first, last) if first is not None else None

    def _request_consumed_at(self, slot):
        if slot.request_reply is None or self.prompts[slot.turn] != 1:
            return None
        request, reply, at = slot.request_reply
        if request.ambiguous:
            return None
        link = self.row_links.get(reply)
        while link is not None:
            parent, index = link
            link = self.row_links.get(parent)
            if link is None or link[1] >= min(index, request.index):
                return None  # the attachment branch must already exist when the request is written
            if parent == slot.recorded_attachment:
                return at
        return None

    def unique(self, text):
        slots = self.by_text.get(text, ()) if isinstance(text, str) else ()
        return slots[0] if len(slots) == 1 else None

    def slot_at(self, index):
        """The slot of the enqueue read at ordinal INDEX, or None."""
        found = [slot for slots in self.by_text.values() for slot in slots if slot.index == index]
        return found[0] if len(found) == 1 else None

    def dequeued_slot(self, slot, dequeue_index):
        """Whether this textless dequeue could identify its sole recorded candidate."""
        return (slot is not None and dequeue_index is not None and slot.exact
                and self.unique(slot.text) is slot and slot.position == 'dequeued'
                and slot.moved_index == dequeue_index)

    def dequeued_carrier(self, slot, uuid, at, dequeue_index):
        """Join an identified dequeue to its first recorded carrier, while processing that row."""
        return (self.dequeued_slot(slot, dequeue_index)
                and slot.opened == 1 and slot.opened_at == at and slot.chain == {uuid})

    def transcript_span(self, slot):
        if (slot is not None and slot.transcript_end is not None and slot.notice_carriers == 1
                and not slot.invalid and self.dequeued_slot(slot, slot.moved_index)):
            return ConsumptionSpan(slot.at, slot.transcript_end)

    def _observe_transcript(self, row, at, line):
        message = row.get('message')
        text = message.get('content') if isinstance(message, dict) else None
        slot = self.unique(text)
        if slot is None:
            return
        slot.notice_carriers += 1
        if (slot.notice_carriers != 1 or not self.dequeued_slot(slot, self.count - 4)
                or slot.index != self.count - 5 or row.get('version') != LINKED_VERSION
                or stopped_transcript_text(row, self.session) is None or dated_row(at, row) is None
                or set(message) != {'role', 'content'} or 'turnPosition' in row
                or not native_task_id(row.get('uuid')) or row['uuid'] == row.get('parentUuid')
                or not aggregate_stopped_text(text)):
            return
        prefix = self.transcript_prefix
        if line is None or [number for number, _ in prefix] != list(range(line - 5, line)):
            return
        # The matched stop pair is followed by a textless enqueue/dequeue and the empty history checkpoint.
        # The carrier is written after those rows, though dated just before the second enqueue.
        (_, enqueue), (_, dequeue), (_, history) = list(prefix)[2:]
        enqueued, dequeued = when(enqueue.get('timestamp')), when(dequeue.get('timestamp'))
        checkpoint = file_history_checkpoint(history)
        if (enqueue.keys() == dequeue.keys() == self.QUEUE_KEYS
                and enqueue['type'] == dequeue['type'] == 'queue-operation'
                and enqueue['operation'] == 'enqueue' and dequeue['operation'] == 'dequeue'
                and enqueue['sessionId'] == dequeue['sessionId'] == self.session
                and dated_row(enqueued, enqueue) is not None and dated_row(dequeued, dequeue) is not None
                and checkpoint is not None and checkpoint.utcoffset() is not None
                and slot.moved_at < at and enqueued - at == timedelta(milliseconds=1)
                and enqueued < dequeued <= checkpoint):
            slot.transcript_end = checkpoint

    def observe(self, row, at, *, line=None):
        self.current = None
        self.line = line
        self.count += 1
        kind = row.get('type')
        origin = row.get('origin')
        if 'version' in row:
            self.version = row_version(row)
        if kind == 'user' and isinstance(origin, dict) and origin.get('kind') == 'task-notification':
            self._observe_transcript(row, at, line)
        if line is not None:
            self.transcript_prefix.append((line, row))
        if kind in ('derived-from', 'queue-operation') or kind == 'system' and row.get('subtype') == 'compact_boundary':
            self.contest = None  # unresolved: its candidates stay uncertain
        if kind == 'derived-from' or kind == 'system' and row.get('subtype') == 'compact_boundary':
            self.drain = None  # its items not yet carried stay uncertain
        if kind == 'derived-from':
            for slot in self.queue + self.following:
                slot.crossed = True  # a resume: no consumption may span it
            self.following, self.open_turn = [], None
            self.attachments.clear()
            return
        if kind == 'queue-operation':
            self._operation(row, at)
            self._legacy_operation(row, at)
            return
        if kind == 'api-request':
            self._observe_request(row, at)
            return
        if not linked_root(row, self.session):
            return
        uuid, parent = row.get('uuid'), row.get('parentUuid')
        dated = dated_row(at, row) is not None
        measured = kind in ('assistant', 'attachment') and BashAbsorption.root(row, self.session, self.binding)
        if measured and native_task_id(uuid):
            self.row_links[uuid] = ((parent, self.count) if uuid not in self.row_links
                                    and native_task_id(parent) else None)
        request = self._observe_reply(row, at if dated else None) if measured and kind == 'assistant' else None
        if kind == 'system' and row.get('subtype') == 'compact_boundary':
            for slot in self.following:
                slot.crossed = True
            self.following, self.open_turn = [], None
            self.attachments.clear()
            return
        tool_result = root_tool_result(row)
        new_prompt = kind == 'user' and tool_result is None
        duration = kind == 'system' and row.get('subtype') == 'turn_duration'
        if self.drain is not None:
            # Only its own dequeues, then its own carriers, may come between its items and their last carrier: any other
            # root row ends it, and its items not yet carried stay uncertain.
            if self.drain.emptied and new_prompt:
                self._drain_carrier(row, at if dated else None, uuid, parent)
            else:
                self.drain = None
        if new_prompt and self.contest is not None:
            self._settle_contest(row, at if dated else None)
        if new_prompt or duration:
            # A root prompt closes the old turn even if it cannot identify a new one.
            self.open_turn = None
            self.attachments.clear()
        for slot in list(self.following):
            if slot.position == 'removed' and new_prompt:
                slot.crossed = True  # a new prompt's duration cannot end the absorbing turn
                self.following.remove(slot)
                continue
            if parent not in slot.chain:
                continue
            moved = slot.moved_at if slot.moved_at is not None else slot.legacy_moved_at  # the dequeue it opened on
            if duration:
                if slot.paired_version and (row.get('version') != slot.paired_version or not native_task_id(uuid)):
                    slot.invalid = True
                if (dated and type(row.get('durationMs')) is int and row['durationMs'] > 0 and moved is not None
                        and at >= max(slot.opened_at, moved)):
                    slot.last, slot.end_index = at, self.count
                else:
                    slot.invalid = True  # its own end is not a complete, dated native duration
                self.following.remove(slot)
            elif native_task_id(uuid):
                slot.chain.add(uuid)
                if (kind == 'assistant' and slot.recorded_attachment is not None and self.open_turn == slot.turn
                        and not slot.reply_seen):
                    slot.reply_seen = True
                    if request is not None and moved is not None and request.at >= moved:
                        slot.request_reply = request, uuid, at
        if kind == 'assistant' and native_task_id(uuid):
            message = row.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            self.calls[uuid] = {block.get('id') for block in content or () if isinstance(block, dict)
                                and block.get('type') == 'tool_use'} if isinstance(content, list) else set()
        if kind == 'user' and native_task_id(uuid):
            prompt = row.get('promptId')
            if tool_result is not None:
                call = tool_result.get('tool_use_id')
                exact = (uuid not in self.results and native_task_id(prompt) and native_task_id(call)
                         and parent == row.get('sourceToolAssistantUUID') and call in self.calls.get(parent, ()))
                self.results[uuid] = (self.count, prompt) if exact else None
            elif native_task_id(prompt):
                if not self._continues(row, prompt):
                    self.prompts[prompt] += 1
                    self.firsts.setdefault(prompt, turn_place(row))
                self.open_turn = prompt
                if 'queueTranscriptOnly' not in row and dated:
                    text = recorded_task_notice_text(row)
                    text = text if text is not None else recorded_task_notice_text(row, task_only=True)
                    text = text if text is not None else finished_call_carrier(row, self.binding)
                    for slot in self.by_text.get(text, ()) if text is not None else ():
                        if (slot.position == 'dequeued' and at > slot.moved_at
                                or slot.legacy == 'dequeued' and at > slot.legacy_moved_at):
                            self._open(slot, uuid, at)
        if kind == 'attachment' and native_task_id(uuid) and dated:
            self._observe_attachment(row, at, uuid, parent)

    def _continues(self, row, prompt):
        """A compaction's summary of the same turn is not a new input of its prompt: isCompactSummary true, and its
        turnPromptId, turnIndex and promptIndex each equal to those of the prompt's first counted input row. If any one
        differs or is missing, it counts as a new input, as does every other row."""
        first = self.firsts.get(prompt)
        return (row.get('isCompactSummary') is True and self.prompts[prompt] >= 1 and first is not None
                and None not in first and turn_place(row) == first)

    def _observe_request(self, row, at):
        identity = row.get('id')
        if row.get('sessionId') != self.session or not native_task_id(identity):
            return
        if identity in self.requests:
            existing = self.requests[identity]
            if existing is not None:
                existing.ambiguous = True
        else:
            self.requests[identity] = (QueueRequest(self.count, at) if dated_row(at, row) is not None
                                       and main_thread_request(
                                           row, self.session, self.binding.versions('watch', (LINKED_VERSION,)))
                                       else None)

    def _observe_reply(self, row, at):
        ref = row.get('requestRef')
        if not native_task_id(ref):
            return None
        request = self.requests.setdefault(ref, None)
        if request is None:
            return None
        uuid, parent, message = row.get('uuid'), row.get('parentUuid'), row.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if (at is None or at < request.at or not native_task_id(uuid) or not native_task_id(parent)
                or uuid == parent or row.get('madeBy') != 'model' or row.get('error') is not None
                or row.get('isApiErrorMessage', False) is not False or row.get('isVirtual', False) is not False
                or not isinstance(content, list) or not content or message.get('role') != 'assistant'
                or not native_task_id(message.get('id'))
                or not all(isinstance(block, dict) and block.get('type') in (
                    'text', 'thinking', 'redacted_thinking', 'tool_use') for block in content)):
            request.ambiguous = True
            return None
        previous, request.assistant = request.assistant, (uuid, message['id'])
        if previous is None:
            return request
        if previous != (parent, message['id']):
            request.ambiguous = True
        return None

    def _observe_attachment(self, row, at, uuid, parent):
        attachment = row.get('attachment')
        if (not isinstance(attachment, dict) or attachment.get('type') != 'queued_command'
                or not isinstance(attachment.get('prompt'), str)):
            return
        if uuid in self.attachments:
            _, earlier = self.attachments[uuid]
            earlier.invalid = True  # an attachment row ID cannot identify two parents
            return
        result, through = self.attachments.get(parent, (self.results.get(parent), None))
        removal = attachment.get('source_uuid'), attachment.get('delivery_id')
        hop = self.input_hops.get(parent) if parent in self.attachments else None
        for slot in self.by_text.get(attachment['prompt'], ()):
            if slot.position != 'removed' or slot.removal != removal:
                continue
            if slot.paired_version:
                slot.invalid = True  # a second carrier of the same human command
                continue
            if (through is None and result is not None and absorbed_input_attachment(row, slot.text, removal,
                                                                                     self.session)):
                # Measured on 2.1.331: an ordinary input absorbed with a notice in one batch. Its own consumption is
                # the ordinary reader's; here its attachment only carries the result to the notice's, at that instant.
                if (len(self.by_text[slot.text]) == 1 and result[0] > slot.index and result[1] == slot.turn
                        and self.open_turn == slot.turn and self.prompts[slot.turn] == 1):
                    self.attachments[uuid], self.input_hops[uuid] = (result, None), slot
                continue
            if hop is not None and (hop.moved_at != slot.moved_at or hop.index >= slot.index):
                slot.invalid = True  # the input must be removed in the same instant and queued before the notice
                continue
            recorded = self._recorded_attachment(slot, row, at)
            if not recorded and (through is not None or at < slot.moved_at):
                continue
            if (result is None or result[0] <= slot.index or result[1] != slot.turn
                    or self.open_turn != slot.turn or self.prompts[slot.turn] != 1):
                slot.invalid = True  # bound to another turn's or an inexact result
                continue
            self._open(slot, uuid, at)
            if recorded and slot.opened == 1 and uuid not in self.results:
                slot.through = through
                slot.recorded_attachment = uuid
                self.attachments[uuid] = result, slot

    def _recorded_attachment(self, slot, row, at):
        """The native Bash attachment is written after removal and keeps the enqueue's timestamp: the same instant,
        or 1 ms before it where it is rounded the other way (LATE_ATTACHMENT_LEAD, as the late-bound form measured),
        its row's time and its own always equal."""
        slug = row.get('slug')
        return (at is not None and slot.at is not None and at == when(row['attachment'].get('timestamp'))
                and slot.at - LATE_ATTACHMENT_LEAD <= at <= slot.at
                and (notice := linked_notice(slot.text)) is not None and notice.kind == 'bash'
                and native_task_id(notice.task) and native_task_id(notice.call)
                and BashAbsorption.root(row, self.session, self.binding)
                and row.keys() in (ABSORBED_ATTACHMENT_KEYS, ABSORBED_ATTACHMENT_KEYS | {'slug'})
                and ('slug' not in row or isinstance(slug, str) and bool(slug))
                and row['uuid'] != row['parentUuid'] and absorbed_attachment(row, slot.text, slot.removal))

    def follow_pair(self, slot, watch, row, at):
        # The input attachment follows the notice on the same branch. Both need the very same duration.
        self._open(slot, row['uuid'], at)
        slot.through, slot.paired_version = watch, row['version']

    def _open(self, slot, uuid, at):
        slot.opened += 1
        slot.opener = uuid if slot.opened == 1 else None
        if slot.opened == 1:
            slot.chain, slot.opened_at = {uuid}, at
            self.following.append(slot)
        elif slot in self.following:
            self.following.remove(slot)  # a second carrier: the consumption is ambiguous and never proved

    def _legacy_operation(self, row, at):
        """The old reader's (7490b2fa) FIFO reading of the same rows: an enqueue without text takes no place, and a
        textless dequeue takes the head. It decides only whether a carrier's own turn opens (carrier_turn), as the old
        reader opened it; every proof and hold reads the strict positions alone."""
        operation, text = row.get('operation'), row.get('content')
        if row.get('sessionId') != self.session or row.get('isSidechain'):
            for slot in self.legacy_queue:
                slot.legacy = 'uncertain'
            return
        dated = dated_row(at, row) is not None
        if operation == 'enqueue' and isinstance(text, str):
            self.legacy_queue.append(self.current)
        elif operation == 'dequeue' and 'content' not in row:
            if not self.legacy_queue:
                return
            slot = self.legacy_queue.pop(0)
            exact = (dated and set(row) == self.QUEUE_KEYS and slot.at is not None and at > slot.at
                     and slot.legacy == 'queued')
            slot.legacy, slot.legacy_moved_at = ('dequeued', at) if exact else ('uncertain', None)
        elif operation in ('dequeue', 'remove') and isinstance(text, str):
            match = next((index for index, slot in enumerate(self.legacy_queue) if slot.text == text), None)
            if match is not None:
                self.legacy_queue.pop(match).legacy = 'disposed'
        else:
            for slot in self.legacy_queue:
                slot.legacy = 'uncertain'
            if operation == 'popAll':
                self.legacy_queue = []

    def _settle_contest(self, row, at):
        """The first prompt row after a contested dequeue, with nothing between, names what it took only as the
        queued human input with one candidate's exact text: each logged selection writes its own dequeue, so that
        input left by this one, and every other candidate is still queued where it was."""
        contest, self.contest = self.contest, None
        message = row.get('message')
        text = message.get('content') if isinstance(message, dict) else None
        if (at is None or at <= contest.at or row.get('origin') != {'kind': 'human'}
                or row.get('promptSource') != 'queued' or 'queueTranscriptOnly' in row or not isinstance(text, str)
                or any(position != 'queued' or not slot.exact for slot, position in contest.prior)):
            return
        chosen = [slot for slot, _ in contest.prior if slot.text == text]
        if len(chosen) != 1 or len(self.by_text[text]) != 1 or chosen[0].at >= contest.at:
            return
        rest = [slot for slot, _ in contest.prior if slot is not chosen[0]]
        if self.queue != [slot for slot, _ in contest.prior[1:]]:
            return  # something else moved since the dequeue, which took the head from the queue's own list
        for slot in rest:
            slot.position, slot.moved_at, slot.moved_index = 'queued', None, None
        self.queue = rest
        chosen[0].position, chosen[0].moved_at, chosen[0].moved_index = 'dequeued', contest.at, contest.index

    def _uncertain(self):
        for slot in self.queue:
            slot.position = 'uncertain'

    def _drain_dequeue(self, row, at, dated):
        """Open or continue a QueueDrain at a textless dequeue, before it pops the head; anything short of the measured
        run ends it, and every item then stays uncertain as before."""
        drain, exact = self.drain, dated and set(row) == self.QUEUE_KEYS
        if drain is None:
            slots = tuple(self.queue)
            if (exact and len(slots) == REAPED_BATCH and literal(self.version, (REAPED_LINKED_VERSION,))
                    and slots[-1].index == self.count - 1
                    and all(slot.exact and slot.position == 'queued' and slot.at is not None
                            and slot.index == slots[0].index + number
                            and queued_reaped_notice(slot.text) is not None
                            and self.unique(slot.text) is slot for number, slot in enumerate(slots))
                    and all(earlier.at < later.at for earlier, later in zip(slots, slots[1:]))
                    and slots[-1].at < at):
                self.drain = QueueDrain(slots, [(at, self.count)])
            return
        left = drain.slots[len(drain.dequeues):]
        if (not drain.emptied and exact and drain.dequeues[-1][1] == self.count - 1 and drain.dequeues[-1][0] <= at
                and len(self.queue) == len(left) and all(slot is item for slot, item in zip(self.queue, left))):
            drain.dequeues.append((at, self.count))
        else:
            self.drain = None

    def _drain_carrier(self, row, at, uuid, parent):
        """Place the drain's next item at its last dequeue on its own carrier: the recorded notice row with that
        item's exact text, its only enqueue, observed right after the last dequeue or the carrier before it (no row
        between, not even one this ledger otherwise passes over), dated after that dequeue, a row and a prompt of its
        own and, after the first, parented to the carrier before it. Anything else ends the drain; the items already
        placed stay placed, and those not yet carried stay uncertain."""
        drain = self.drain
        slot = drain.slots[drain.carried]
        text = recorded_task_notice_text(row) if 'queueTranscriptOnly' not in row else None
        last_at, last_index = drain.dequeues[-1]
        prompt = row.get('promptId')
        if (text is None or text != slot.text or self.unique(text) is not slot or slot.position != 'uncertain'
                or self.count != last_index + drain.carried + 1
                or at is None or at <= last_at or not native_task_id(uuid) or not native_task_id(prompt)
                or uuid in drain.rows or prompt in drain.prompts or drain.last is not None and parent != drain.last):
            self.drain = None
            return
        slot.position, slot.moved_at, slot.moved_index = 'dequeued', last_at, last_index
        drain.carried += 1
        drain.last = uuid
        drain.prompts.add(prompt)
        drain.rows.add(uuid)
        if drain.carried == len(drain.slots):
            self.drain = None

    def _operation(self, row, at):
        operation, text = row.get('operation'), row.get('content')
        if self.drain is not None and (self.drain.emptied or operation != 'dequeue' or 'content' in row):
            self.drain = None  # only its own dequeues may come between its items and their carriers
        if row.get('sessionId') != self.session or row.get('isSidechain'):
            self._uncertain()
            self.drain = None
            return
        dated = dated_row(at, row) is not None
        resumed = stopped_resume_text(text) if operation == 'enqueue' else None
        launch = (max((moment for moment in self.launches if moment <= at), default=None)
                  if resumed is not None and dated and self.launches else None)
        if (launch is not None and set(row) == self.QUEUE_KEYS | {'content'}
                and any(resumed[0] in calls for calls in self.calls.values())):
            # A resumed process writes this envelope of a task this record called, and the ship's own launch journal
            # joins a launch of this record at or before it. That process's queue started empty: an exact item
            # enqueued before that launch (a killed notice the dying process never dequeued, among others) left with
            # the ended process, never delivered. Items enqueued at or after the launch, and every item already
            # unproved, stay where they are.
            kept = []
            for slot in self.queue:
                if slot.position == 'queued' and slot.exact and slot.at is not None and slot.at < launch:
                    slot.position = 'abandoned'
                else:
                    kept.append(slot)
            self.queue = kept
        if operation == 'enqueue' and isinstance(text, str):
            slot = QueueSlot(text, at if dated else None, self.count,
                             dated and set(row) == self.QUEUE_KEYS | {'content'}, self.open_turn)
            self.queue.append(slot)
            self.by_text[text].append(slot)
            self.current = slot
        elif operation == 'enqueue':
            # An enqueue without readable text still occupies a position ahead of later items.
            self.queue.append(QueueSlot(None, at if dated else None, self.count, False, self.open_turn))
        elif operation == 'dequeue' and 'content' not in row:
            if not self.queue:
                self.drain = None
                return
            self._drain_dequeue(row, at, dated)
            prior = tuple((slot, slot.position) for slot in self.queue)
            if len(self.queue) > 1:
                # Priority and filtered dequeues write the same row as a dequeue of the first item.
                self._uncertain()
                if dated and set(row) == self.QUEUE_KEYS:
                    self.contest = QueueContest(prior, at, self.count)
            slot = self.queue.pop(0)
            exact = (dated and set(row) == self.QUEUE_KEYS and slot.at is not None and at > slot.at
                     and slot.position == 'queued')
            slot.position, slot.moved_at = ('dequeued', at) if exact else ('uncertain', None)
            if exact:
                slot.moved_index = self.count
        elif operation in ('dequeue', 'remove') and isinstance(text, str):
            command, delivery = row.get('commandUuid'), row.get('deliveryId')
            if operation == 'remove':
                for value in (command, delivery):
                    if isinstance(value, str):
                        self.removal_ids[value] += 1
            match = next((index for index, slot in enumerate(self.queue) if slot.text == text), None)
            if match is None:
                return
            slot = self.queue.pop(match)
            if (operation == 'remove' and set(row) == self.REMOVE_KEYS and row['reason'] == 'absorbed_mid_turn'
                    and dated and slot.at is not None and at > slot.at and slot.position in ('queued', 'uncertain')
                    and native_task_id(command) and native_task_id(delivery) and command != delivery
                    and literal(self.version, (LINKED_VERSION,))):
                # The item is named by its own text, never by its place; whether a child carried it is read beside
                # the record (TaskNoticeQueue.child_delivery_span).
                slot.handoff = command, delivery, at
            if (operation == 'remove' and set(row) == self.REMOVE_KEYS and row['reason'] == 'absorbed_mid_turn'
                    and dated and slot.at is not None and at > slot.at and slot.position == 'queued'
                    and slot.turn is not None and native_task_id(command) and native_task_id(delivery)
                    and command != delivery):
                slot.position, slot.moved_at, slot.removal = 'removed', at, (command, delivery)
                slot.removed_index = self.count
            else:
                slot.position = 'disposed'
        elif (operation == 'popAll' and dated and len(self.queue) == 1 and self.queue[0].exact
              and self.queue[0].position == 'queued' and isinstance(text, str) and text.strip()
              and self.queue[0].text is not None and self.queue[0].text.strip() == text.strip()):
            # The one item queued, named by its own text, went back to the draft: the queue is empty, and the item was
            # not consumed. With more than one queued, no survivor is named, as below.
            self.queue.pop().position = 'draft'
        else:
            # A draft return (even popAll) may leave commands queued. Its row does not identify every survivor.
            self._uncertain()


@dataclass(frozen=True)
class OwnedDequeue:
    slot: QueueSlot
    carrier_index: int
    task: 'Task'


@dataclass(eq=False)
class Hold:
    cause: str
    slot: QueueSlot | None
    row: int | None = None  # the ordinal (QueueLedger.count) of the row that raised it, for the wall move alone


ABSORPTION_CONTEXT = frozenset({
    'environment', 'model', 'deferred_tools_delta', 'agent_listing_delta', 'mcp_instructions_delta', 'skill_listing',
    'total_tokens_reminder', 'session_context', 'date', 'credential_org', 'prompt_snapshot',
})


@dataclass
class PairedWatch:
    """A watch absorbed beside a human command, notice first on both removals and attachments.

    Both walks see the same complete rows. Only the watch removal and attachment are private. The ordinary
    reader still accounts the foreground call and takes the human command exactly as it would on its own.
    """
    task: 'Task'
    notice: QueueSlot
    companion: QueueSlot
    line: int
    step: int = 0
    result: str | None = None

    @classmethod
    def start(cls, queue, pending):
        ledger, bg, turn = queue.ledger, queue.background, queue.turn
        slot, other, version = pending.slot, ledger.current, pending.version
        if (pending.notice.kind != 'bash' or pending.read or pending.dequeued_at is not None
                or version not in (LINKED_VERSION, '2.1.358') or not queue._linked(version)
                or not queue._linked(version, 'queue') or not queue._linked(version, 'root-turn')
                or turn is None or turn.version != version or queue.callback is not None
                or slot is None or other is None or ledger.queue != [slot, other]
                or not slot.exact or not other.exact or slot.index + 1 != other.index
                or slot.turn != turn.prompt or other.turn != turn.prompt or ledger.prompts[turn.prompt] != 1
                or ledger.unique(slot.text) is not slot or ledger.unique(other.text) is not other
                or not other.text.strip() or '<task-notification>' in other.text
                or queued_task_notice(other.text) or queued_monitor_event(other.text) or other.at < slot.at):
            return None
        task = bg.tasks.get(pending.notice.call)
        if (task is None or task.watch is None or not task.watch.exact_acknowledgement
                or task.version != version or task.watch.prompt != turn.prompt or task.carrier is not None
                or task.call in queue.earlier_calls or bg.task_calls.get(task.task) != task.call
                or not bg.owns_completion(task, pending, task.watch, (version,))
                or ledger.line is None or len(ledger.transcript_prefix) < 5):
            return None
        # The acknowledged watch, then the one open foreground Bash, then the two enqueues.
        prefix = ledger.transcript_prefix
        (_, arm), (_, ack), (_, row), _, _ = prefix
        foreground = foreground_bash(row, when(row.get('timestamp')))
        if (any(line != ledger.line - 4 + i for i, (line, _) in enumerate(prefix))
                or any(item.get('version') != version or not BashAbsorption.root(item, queue.session, bg.binding)
                       or dated_row(when(item.get('timestamp')), item) is None for item in (arm, ack, row))
                or BashAbsorption.assistant_block(arm) is None or tool_calls(arm, queue.session) != {task.call}
                or when(arm['timestamp']) != task.called_at
                or when(ack['timestamp']) != task.acknowledged_at
                or not TaskNoticeAbsorption.turn_result(ack, task.acknowledged_at, queue.session, bg.binding)
                or root_tool_result(ack).get('tool_use_id') != task.call or ack['parentUuid'] != arm.get('uuid')
                or foreground is None or foreground.row == ack['uuid'] or row.get('parentUuid') != ack['uuid']
                or queue.open_calls != {foreground.row: {foreground.call}} or bg.calls.keys() != {foreground.call}
                or foreground.call in bg.unknown_calls or foreground.call in bg.tasks
                or not turn.started <= task.called_at < task.acknowledged_at <= foreground.started < slot.at):
            return None
        return cls(task, slot, other, ledger.line)

    def advance(self, queue, pending, row, at):
        ledger, bg = queue.ledger, queue.background
        watch, other = self.notice, self.companion
        self.step += 1
        step = self.step
        if (ledger.count != other.index + step or ledger.line != self.line + step or dated_row(at, row) is None
                or not bg.owns_completion(self.task, pending, self.task.watch, (self.task.version,))):
            return None
        if step == 1:
            if (watch.position == 'removed' and watch.removed_index == ledger.count and at > other.at
                    and absorbed_removal(row, at, pending, queue.session) == watch.removal):
                return 'private'
        elif step == 2:
            if (other.position == 'removed' and other.removed_index == ledger.count and at == watch.moved_at
                    and absorbed_input_removal(row, at, pending, queue.session) == other.removal
                    and not set(watch.removal).intersection(other.removal)):
                return 'ordinary'
        elif row.get('version') == self.task.version and BashAbsorption.root(row, queue.session, bg.binding):
            if step == 3:
                outcome = row.get('toolUseResult')
                if (TaskNoticeAbsorption.turn_result(row, at, queue.session, bg.binding)
                        and queue._result_of_the_one_open_call(row) and row.get('promptId') == watch.turn
                        and root_tool_result(row).get('is_error') is False and other.at < at < watch.moved_at
                        and not (isinstance(outcome, dict) and 'backgroundTaskId' in outcome)):
                    self.result = row['uuid']
                    return 'ordinary'
            elif step == 4:
                # QueueLedger already joined the recorded notice to its remove and the exact foreground result.
                if (watch.recorded_attachment is not None and watch.recorded_attachment == row.get('uuid')
                        and row.get('parentUuid') == self.result and watch.opened == 1 and not watch.invalid):
                    return 'private'
            elif (step == 5 and row.get('parentUuid') == watch.recorded_attachment
                  and absorbed_input_attachment(row, other.text, other.removal, queue.session, bg.binding)
                  and watch.at <= at <= other.at and row['uuid'] != self.result and other.opened == 0):
                ledger.follow_pair(other, watch, row, at)
                return 'settled'
        return None

    def span(self, queue):
        """A later duplicate enqueue, reused removal id or lost owner invalidates the proof in either walk."""
        task, ledger = self.task, queue.ledger
        span = ledger.consumption_span(self.companion)
        if (span is not None and task.phase == 'ended' and task.terminal == 'completed' and not task.invalid
                and not task.undated_evidence and task.call not in queue.background.unknown_calls
                and ledger.prompts[self.notice.turn] == 1 and self.notice.last == self.companion.last
                and ledger.row_links.get(self.notice.opener) and ledger.row_links.get(self.companion.opener)):
            return ConsumptionSpan(task.called_at, span.last)


class TaskNoticeQueue:
    """Read private task notifications without guessing a human queue slot."""

    def __init__(self, background):
        self.background = background
        self.session = background.session
        self.version = None
        self.turn = None
        self.pending = None
        self.holds = {}  # (cause, slot) -> Hold: each hold with the native enqueue it belongs to, where known
        self.ledger = QueueLedger(self.session, background.binding)
        self.paired = []  # notice-first watch pairs, subject to a linked end and a fresh launch check
        self.owned_dequeues = []
        self._snapshot = None
        self.carrier_slot = None  # the slot of a held carrier that just opened its own consuming turn
        self.carrier_proved = False  # whether that carrier's dequeue is the strict reading's (refresh evidence)
        self.provisional = []  # every slot whose held carrier opened such a turn, in both walks
        self.provisional_owners = {}  # (cause, notice slot) -> carrier slot: a settlement resting on that turn
        # The child records' deliveries, read beside the record at each reading (claude_children.child_deliveries):
        # None where they are not read, or not read stably.
        self.child_deliveries = None
        background.carrier_of = self.carrier_of_row
        self.stopped = []  # (carrier time, call id, native task id), preserved across launch views
        self.stopped_rows = []  # each stopped notice's row, by its ordinal (QueueLedger.count): the wall move alone
        self.raises = []  # (cause, slot, ordinal) of every hold raised, repeats included (holds keeps the first alone)
        self.earlier_calls = set()
        self.last_call = None  # the latest root assistant row that called tools: (its uuid, its calls still open)
        self.open_calls = {}  # every root assistant row of the turn with calls still open: its uuid -> those calls
        self.previous_end = None
        self.assistant_parent = None
        self.callback = None
        self.monitor_spans = []  # each ended Monitor callback's MonitorSpan, proved again on every reading
        # 2.1.358's queued finished child notice, on a reading that binds that release for the child and watch gates
        # alone (queued_finished_call): the open turn's chain tip, the last boundary, and its Agent join from the root
        # rows, by count: each Agent call id's blocks and its one own row, each call's results, each child claimed,
        # each async output, each linked async launch by child, each such notice by child, and each settlement.
        binding = background.binding
        self.child_bound = (binding.version in FINISHED_QUEUE_VERSIONS and binding.admits('child', binding.version)
                            and binding.admits('watch', binding.version))
        self.tip = None  # the proved chain's latest row: a root prompt, then each own row parented on the last
        self.end = None  # the duration that closed that chain, until any later root row
        self.boundary = None
        self.agent_calls = defaultdict(int)
        self.agent_call_rows = {}
        self.agent_results = defaultdict(int)
        self.agent_claims = defaultdict(int)
        self.agent_outputs = defaultdict(int)
        self.agent_launches = defaultdict(list)
        self.child_notices = defaultdict(int)
        self.child_settled = defaultdict(list)  # ('call'|'child'|'output', its value) -> each settlement it names

    def _unknown(self, cause, pending=None):
        pending = pending or self.pending
        if cause not in ('stopped', 'callback-crossed-launch', *self.ATTRIBUTION) and (
                pending is not None and pending.notice.kind == 'failed-bash'):
            cause = 'failed-bash-queue-carrier-unproved'
        self.pending = None
        self.hold(cause, pending)
        for follower in pending.followers if pending is not None else ():
            self.hold(cause, follower)  # a batch's later kills are held each on its own: none is dropped

    def bind_snapshot(self, snapshot):
        self._snapshot = ref(snapshot.kept or snapshot)

    def proved_dequeued_notice_rows(self, snapshot, scope):
        """Physical enqueue, dequeue and carrier lines of each owned Bash completion on this launch.

        The snapshot must be the one this queue walked. The ledger counts decoded rows; the snapshot maps their
        ordinals to physical lines, including across cached appends and blank lines.
        """
        return tuple(lines for lines, _slot in self.proved_dequeued_notices(snapshot, scope))

    def proved_dequeued_notices(self, snapshot, scope):
        """proved_dequeued_notice_rows, each with its slot: its text, its turn's native chain and its end."""
        if (scope is None or not self.owned_dequeues or self._snapshot is None
                or self._snapshot() is not (snapshot.kept or snapshot)
                or snapshot.skipped or not snapshot.ends_newline
                or len(snapshot.rows) != self.ledger.count):
            return ()
        current_launch = scope[1][-1][0]
        return tuple(
            ((snapshot.rows[slot.index - 1][0], snapshot.rows[slot.moved_index - 1][0],
              snapshot.rows[proof.carrier_index - 1][0]), slot)
            for proof in self.owned_dequeues
            if ((slot := proof.slot).opened == 1 and not slot.invalid and not slot.crossed
                and self.ledger.unique(slot.text) is slot
                and (task := proof.task).phase == 'ended' and task.terminal == 'completed'
                and not task.invalid and not task.undated_evidence and task.call not in self.background.unknown_calls
                and task.latest == slot.at and current_launch <= task.called_at <= slot.at
                and (self.provisional_owners.get(('dequeued-bash-owner-unproved', slot)) is not slot
                     or self.ledger.proved(slot)))  # a form measured once: only once its consumption is proved
        )

    def observe_lineage(self, row):
        if resume_lineage(row, self.session):
            self.earlier_calls = self.background.tasks.keys() | self.background.calls.keys()
            self.background.monitor_lineage |= self.background.linked_monitors.keys()
            self.previous_end = self.assistant_parent = None
            if self.pending is not None and self.pending.notice.kind == 'failed-bash':
                self._unknown('callback-crossed-launch')
            if self.pending is not None and self.pending.notice.kind == 'monitor':
                self._unknown(UNPROVED_MONITOR_LAUNCH)
            if self.pending is not None and (
                    self.pending.completion is not None and self.pending.completion.shell is not None
                    or self.pending.absorption is not None and self.pending.absorption.text_request is not None):
                self._unknown('notice-crossed-launch')

    def advance_callback(self, row, at, *, complete, metadata):
        """Follow the same native callback in the live and receipt walks."""
        callback = self.callback
        if callback is None or not complete:
            return False
        monitor = callback.pending.notice.kind == 'monitor'
        if monitor and row.get('type') == 'derived-from':
            self.callback = None
            self.hold(UNPROVED_MONITOR_LAUNCH)  # the callback's own evidence now spans a resume
            return False
        absorbed = self.pending.completion if self.pending is not None else None
        nested = (not monitor and row.get('type') == 'attachment' and isinstance(absorbed, TaskNoticeAbsorption)
                  and absorbed.watch_owned() and absorbed.settles(row, at, self.pending, self.background))
        step = callback.advance(row, at, self.session, metadata=metadata, nested=nested)
        if step == 'open':
            return False
        self.callback = None
        if step != 'ended':
            self.hold('monitor-callback-end-unproved' if monitor else 'task-callback-end-unproved', callback.pending)
            return False
        pending = callback.pending
        if monitor:
            # The event names no outcome and no output. Its turn and queue position are settled only by a reading that
            # proves its owner and launch again.
            start = callback.owner
            self.monitor_spans.append(MonitorSpan(start.call, start.task, start.called_at, at))
            return True
        task = self.background.failed_notice_task(pending)
        span = self.ledger.consumption_span(pending.slot) if callback.hinted else None
        if task is None or callback.hinted and (span is None or span.last != at):
            self.hold('failed-bash-acknowledgement-unproved', pending)
            return False
        self.rests_on('failed-bash-acknowledgement-unproved', task, pending)
        if callback.hinted:
            self.rests_on_own_slot('failed-bash-acknowledgement-unproved', pending)
        self.background.end(task, 'failed', pending.at)
        return True

    # Holds with their own proofs, never discharged here.
    NAMED = frozenset({'stopped', UNPROVED_MONITOR_LAUNCH, UNMEASURED_MONITOR})
    # Ownership and attribution that no consumption settles: whose event a Monitor callback is, which Bash task a
    # dequeued notice or a failed callback belongs to, and which watch an early notice binds. The enqueue may be
    # consumed while these stay held, in each walk by its own evidence.
    ATTRIBUTION = frozenset({'monitor-callback-owner-unproved', 'dequeued-bash-owner-unproved',
                             'failed-bash-acknowledgement-unproved', 'early-watch-binding-unproved',
                             'paired-watch-unproved', FINISHED_CHILD_OWNER})

    def hold(self, cause, pending=None, *, text=None):
        """Hold the queue for this cause, against the native enqueue it belongs to where that is identifiable: the
        pending notice's own, or the one enqueue of a carrier's exact text. Whatever its notice names among the
        Bash tasks stays unknown: a discharged hold proves the notice consumed, never what it ended."""
        slot = pending.slot if pending is not None else self.ledger.unique(text)
        if cause in self.NAMED:
            slot = None
        self.raises.append((cause, slot, self.ledger.count))  # every raise, for the wall move alone
        if (cause, slot) not in self.holds:
            self.holds[cause, slot] = Hold(cause, slot, self.ledger.count)
            if cause not in self.NAMED:
                notice = pending.text if pending is not None else text
                self.background.held_notice(notice if notice is not None else slot.text if slot else None)

    def discharged(self, hold):
        return self.hold_span(hold) is not None

    def hold_span(self, hold):
        if hold.cause not in self.NAMED | self.ATTRIBUTION:
            if hold.cause == 'recorded-carrier-unmatched':
                span = self.ledger.transcript_span(hold.slot)
                if span is not None:
                    return span
            span = self.child_delivery_span(hold.slot)
            if span is not None:
                return span
            return self.ledger.consumption_span(hold.slot, queue_only=True)
        return None

    def child_delivery_span(self, slot):
        """The consumption of a root queue item that a child of this record carried, measured on 2.1.331 on two
        person's seats (27 Dec 2026, 31 items): a subagent's own background Bash call completes; its exact completion
        notice is enqueued in the root queue; the root removes it, named by its own text, as absorbed_mid_turn with a
        command id and a delivery id; and the subagent's record holds one queued_command attachment of that very text in
        task-notification mode, with that delivery id and with the removal's command id as its source. Of the 31
        carriers measured, 29 were dated at the root enqueue and two 1 ms before it (CHILD_CARRIER_SKEW).

        The carrier is accepted in that measured interval alone: from the enqueue less the skew through the enqueue,
        both inclusive, and so before the removal, and strictly after the call's own result. A carrier dated after the
        enqueue, even 1 ms, holds until it is measured.

        Proved item by item, from stably and wholly read child records alone (self.child_deliveries):
        - the owner is the one call the notice names, made once, in one child record and nowhere else (never the root,
          never a sibling), as a background Bash call (explicit, or timed out into the background, as measured) whose
          one result acknowledged the notice's own task;
        - the departure is the item's own removal (QueueSlot.handoff), its ids each used once in the root queue and in
          no root attachment;
        - the terminal carrier is the one queued_command attachment of that delivery id in any child record and any
          mode, the one of that source and the one of that prompt, in task-notification mode, in the owner's own record,
          parented to an earlier row of it;
        - the order is the call, its result, then the carrier, in the child record's rows and in time, and the result
          before the root enqueue.
        Nothing is inferred from text alone, adjacency, a sibling, a repeated call or a launch's end: uncertain
        ownership, incomplete evidence or an unproved order holds. Returns (enqueue, removal) or None."""
        found = self.child_deliveries
        if found is None or slot is None or slot.handoff is None or not slot.exact or slot.at is None:
            return None
        notice = queued_task_notice(slot.text)
        if notice is None or notice.kind != 'bash' or len(self.ledger.by_text[slot.text]) != 1:
            return None
        command, delivery, removed = slot.handoff
        if self.ledger.removal_ids[command] != 1 or self.ledger.removal_ids[delivery] != 1:
            return None
        if self.background.attachment_ids.get(command) or self.background.attachment_ids.get(delivery):
            return None  # the root itself carried an attachment of those ids: not the child's alone
        root = (notice.call in self.background.tasks or notice.call in self.background.unknown_calls
                or notice.call in self.background.unread_calls  # a root call met out of turn is still the root's
                or any(notice.call == call for call, _ in self.background.bash_calls)
                or any(notice.call in calls for calls in self.ledger.calls.values()))
        carriers = found.deliveries.get(delivery, ())
        calls, results = found.calls.get(notice.call, ()), found.results.get(notice.call, ())
        if (root or len(carriers) != 1 or len(calls) != 1 or len(results) != 1
                or found.sources.get(command, ()) != carriers or found.prompts.get(slot.text, ()) != carriers):
            return None
        carrier, call, result = carriers[0], calls[0], results[0]
        if (carrier.child != call.child or result.child != call.child or carrier.prompt != slot.text
                or carrier.mode != 'task-notification' or carrier.source != command or not carrier.stamped
                or not carrier.parented or carrier.version != LINKED_VERSION or carrier.sidechain is not True
                or call.name != 'Bash' or not (call.background is True or call.background is None and result.timed)
                or result.task != notice.task or result.error
                or not call.index < result.index < carrier.index
                or None in (call.at, result.at, carrier.at) or not call.at < result.at < slot.at
                or not result.at < carrier.at
                or not slot.at - CHILD_CARRIER_SKEW <= carrier.at <= slot.at or not carrier.at < removed):
            return None
        return ConsumptionSpan(slot.at, removed)

    @property
    def causes(self):
        """The causes still held from the record alone; a discharged hold still needs its launch, read beside it. A
        settlement resting on a provisional carrier turn holds as its own ownership cause until the record proves
        that turn's consumption."""
        return ({hold.cause for hold in self.holds.values() if not self.discharged(hold)}
                | {cause for (cause, _), carrier in self.provisional_owners.items() if not self.ledger.proved(carrier)}
                | {'paired-watch-unproved' for pair in self.paired if pair.span(self) is None})

    def paired_spans(self):
        return tuple((pair.task.version, span) for pair in self.paired if (span := pair.span(self)) is not None)

    @property
    def unknown(self):
        return bool(self.causes)

    def expiry_spans(self):
        """The full evidence for each discharged hold and each carrier turn a settlement rests on."""
        spans = {span for hold in self.holds.values() if (span := self.hold_span(hold)) is not None}
        spans.update(span for carrier in self.provisional_owners.values()
                     if (span := self.ledger.consumption_span(carrier)) is not None)
        return sorted(spans, key=lambda span: (span.first, span.last))

    def expiry_parts(self):
        """expiry_spans split for the launch check. expiry_spans stays authoritative: every span it gives is read under
        the unbound launch scope as ever, but for one that only a settled 2.1.358 finished child's consumption
        (FINISHED_CHILD_CONSUMPTION) owns; those are read under their bound scope instead. A span that any discharged
        hold or other settlement also owns stays in both."""
        children = set()
        shared = {span for hold in self.holds.values() if (span := self.hold_span(hold)) is not None}
        for (cause, _), carrier in self.provisional_owners.items():
            if (span := self.ledger.consumption_span(carrier)) is not None:
                (children if cause == FINISHED_CHILD_CONSUMPTION else shared).add(span)
        others = [span for span in self.expiry_spans() if span not in children or span in shared]
        return others, sorted(children, key=lambda span: (span.first, span.last))

    def consumed_transcripts(self, scope):
        """The individual transcript-only queue items whose transport still fits a joined launch."""
        return {slot for cause, slot in self.holds if cause == 'recorded-carrier-unmatched'
                and launch_window_owns(self.ledger.transcript_span(slot), scope)}

    def hold_details(self, *, also=()):
        causes = self.causes - {'stopped'} | set(also)
        if self.callback is not None:
            causes.add('callback-end-pending')
        if self.pending is not None:
            if self.pending.dequeued_at is not None:
                causes.add('dequeued-carrier-pending')
            elif self.pending.absorption is not None or self.pending.completion is not None:
                causes.add('absorption-pending')
            elif self.pending.early is not None:
                causes.add('early-watch-binding-pending')
            else:
                causes.add('enqueue-disposition-pending')
        return sorted(causes)

    def monitor_evidence(self):
        """Each Monitor callback's evidence span, ended or still open."""
        spans = list(self.monitor_spans)
        if self.callback is not None and self.callback.pending.notice.kind == 'monitor':
            start = self.callback.owner
            spans.append(MonitorSpan(start.call, start.task, start.called_at, self.callback.latest))
        return spans

    def monitor_owned(self, span):
        """The span's Monitor still owns its task in the record as read so far: a later repeated acknowledgement or
        competing claim takes the ownership away again."""
        start = self.background.monitor_owner(span.task, None)
        return start is not None and start.call == span.call and start.called_at == span.first

    def monitor_owner_failed(self):
        return any(not self.monitor_owned(span) for span in self.monitor_evidence())

    def monitor_only(self):
        """Nothing is unresolved here but a launch hold or an open Monitor callback."""
        return (self.causes <= {UNPROVED_MONITOR_LAUNCH} and self.pending is None
                and (self.callback is None or self.callback.pending.notice.kind == 'monitor'))

    def monitor_launch_unproved(self, held):
        """The named launch hold alone: a named Monitor launch cause, or Monitor evidence outside one launch."""
        return self.monitor_only() and (UNPROVED_MONITOR_LAUNCH in self.causes or held)

    def monitor_callback(self, row, at, pending):
        """Open the one standalone Monitor callback turn: its exact queue position, preceding end and owner."""
        prompt, uuid = row['promptId'], row.get('uuid')
        if (self.callback is not None or pending.previous_end is None or pending.read != 2
                or not BashAbsorption.root(row, self.session)
                or row.get('parentUuid') != pending.previous_end[0] or pending.at < pending.previous_end[1]
                or not native_task_id(prompt) or not native_task_id(uuid) or uuid == row['parentUuid']):
            self.hold('monitor-callback-turn-unproved', pending)
            return False
        start = self.background.monitor_owner(pending.notice.task, pending.notice.call)
        if start is not None and start.call in self.background.monitor_lineage:
            self.hold(UNPROVED_MONITOR_LAUNCH)  # its Monitor was called before a resume
            return False
        if (start is None or start.prompt == prompt or not start.acknowledged_at <= pending.previous_end[1]):
            self.hold('monitor-callback-owner-unproved', pending)
            return False
        self.callback = FailedBashCallback(pending, prompt, uuid, at, owner=start)
        return True

    def carrier_turn(self, row, at):
        """A held carrier that is its enqueue's own consumption so far opens its own turn: a native recorded carrier,
        own and dated, of the one enqueue of its text, taken by a textless dequeue at the exact head, and the first
        carrier of it. The turn lends nothing: its completion stands only where a reading proves the whole
        consumption and its launch, and every hold stays as it is."""
        self.carrier_slot = None
        message = row.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        slot = self.ledger.unique(content)
        text = recorded_task_notice_text(row)
        text = text if text is not None else recorded_task_notice_text(row, task_only=True)
        text = text if text is not None else finished_call_carrier(row, self.background.binding)
        if (slot is None or text is None or text != content or 'dequeued' not in (slot.position, slot.legacy)
                or slot.opened != 1 or slot.chain != {row.get('uuid')} or not linked_root(row, self.session)
                or dated_row(at, row) is None):
            return True, None
        # The turn opens where the old reader opened it; only the strict reading's dequeue is refresh evidence.
        self.carrier_proved = slot.position == 'dequeued'
        self.carrier_slot = slot
        self.provisional.append(slot)
        return True, TakenTaskNotice(TaskNotice('carrier', '', None, ''), slot.at)

    def carrier_of_row(self, uuid):
        """The provisional carrier turn a row belongs to, by the ledger's chain of that turn, while it is followed."""
        for slot in self.provisional:
            if slot in self.ledger.following and uuid in slot.chain:
                return slot
        return None

    def rests_on(self, cause, task, pending):
        """A settlement used a task whose call was made in a provisional carrier turn: it holds as this cause
        unless a reading proves that turn's whole consumption and launch."""
        if task is not None and task.carrier is not None:
            self.provisional_owners[cause, pending.slot] = task.carrier

    def rests_on_own_slot(self, cause, pending):
        """A settlement of a form measured on 2.1.331 alone (the cwd-hint failed form and the plain no-matches
        completion) holds as this cause until the record proves its own slot's whole consumption, and again whenever a
        later row takes that proof away: a duplicate, a competing carrier, an invalid or crossed turn. Its task never
        rests on a provisional carrier turn, so the key is its own."""
        self.provisional_owners[cause, pending.slot] = pending.slot

    def reaped_carrier(self, row, at, pending):
        """The one recorded carrier of a pending 2.1.331 memory-pressure kill, already matched to it by its exact text,
        after its own dequeue: the task ends as killed only where the ledger joins this carrier to that dequeue as its
        first and only one, and the task is the root background call the notice names in full
        (BackgroundBash.reaped_notice_task). It opens the notice's own turn, as a completion's carrier does, and is never
        a watch's delivery. Anything short of that holds as an unmatched carrier, as it did before this form was read."""
        task = self.background.reaped_notice_task(pending)
        follows = pending.after is not None
        if (task is None or pending.notice.call in self.earlier_calls
                or follows and row.get('parentUuid') != pending.after
                or not self.ledger.dequeued_carrier(pending.slot, row.get('uuid'), at, pending.dequeued_index)):
            # Held on its own: a batch's later kills are each still proved, or held, by their own carriers.
            rest, pending.followers = pending.followers, []
            self._unknown('recorded-carrier-unmatched', pending)
            if rest:
                following, *more = rest
                following.followers, following.after = more, row.get('uuid')
                self.pending = following
            taken = self.carrier_turn(row, at)
            if follows and taken[1] is not None:
                taken = True, replace(taken[1], follows=True)  # it joins the batch's turn, lending nothing
            return taken
        self.pending = None
        if pending.followers:
            # The batch's next kill is carried next, by its own row parented to this one (QueueDrain).
            following, *rest = pending.followers
            following.followers, following.after = rest, row.get('uuid')
            self.pending = following
        self.rests_on('recorded-carrier-unmatched', task, pending)
        self.background.end(task, 'killed', pending.at)
        self.turn = RootTurn(row['promptId'], at)
        return True, TakenTaskNotice(pending.notice, pending.at, follows=follows)

    def notice_callback(self, row, at, pending):
        prompt, uuid = row['promptId'], row.get('uuid')
        if (self.callback is not None or pending.previous_end is None or pending.read != 2
                or not BashAbsorption.root(row, self.session)
                or row.get('parentUuid') != pending.previous_end[0] or pending.at < pending.previous_end[1]
                or not native_task_id(prompt) or not native_task_id(uuid) or uuid == row['parentUuid']):
            self.hold('task-callback-turn-unproved', pending)
            return False
        task = self.background.failed_notice_task(pending)
        ack = self.background.dequeued_failed_ack(task, pending) if task is not None else None
        hinted = ack is not None and ack is task.absorption_ack  # the cwd-hint form: its head carrier, its whole turn
        if (pending.notice.call in self.earlier_calls or task is None or ack.prompt == prompt
                or hinted and not self.ledger.dequeued_carrier(pending.slot, uuid, at, pending.dequeued_index)):
            self.hold('failed-bash-acknowledgement-unproved', pending)
            return False
        self.callback = FailedBashCallback(pending, prompt, uuid, at, hinted=hinted)
        return True

    def track_turn(self, row, at):
        kind = row.get('type')
        if kind == 'attachment' and self.assistant_parent is not None:
            parent, result, result_at = self.assistant_parent
            if parent == result and shell_result_context(row, at, self.session, parent, result_at):
                self.assistant_parent = row['uuid'], result, at
            else:
                self.assistant_parent = None
        elif kind in ('assistant', 'user'):
            self.assistant_parent = ((row['uuid'], row['uuid'], at)
                                     if TaskNoticeAbsorption.turn_result(row, dated_row(at, row), self.session,
                                                                         self.background.binding)
                                     else None)
        if kind == 'system' and row.get('subtype') in ('turn_duration', 'compact_boundary'):
            self.turn = None
            self.assistant_parent = None
            self.previous_end = (
                (row['uuid'], at) if row['subtype'] == 'turn_duration'
                and BashAbsorption.root(row, self.session, self.background.binding)
                and native_task_id(row.get('uuid')) and dated_row(at, row) is not None
                and type(row.get('durationMs')) is int and row['durationMs'] > 0 else None)
        elif kind in ('user', 'assistant'):
            self.previous_end = None
        if self.pending is None and self.turn is not None and self.turn.row is not None:
            if kind == 'attachment':
                value = row.get('attachment')
                if (isinstance(value, dict) and isinstance(value.get('type'), str)
                        and value['type'] in ABSORPTION_CONTEXT
                        and BashAbsorption.root(row, self.session, self.background.binding) and at is not None
                        and row.get('parentUuid') == self.turn.row and native_task_id(row.get('uuid'))
                        and row['uuid'] != self.turn.row):
                    self.turn = replace(self.turn, row=row['uuid'], context=value['type'])
                else:
                    self.turn = replace(self.turn, row=None, context=None)
            elif kind == 'assistant' or root_tool_result(row) is not None:
                self.turn = replace(self.turn, row=None, context=None)
        if kind != 'user' or root_tool_result(row) is not None:
            return
        self.turn = None
        prompt, message = row.get('promptId'), row.get('message')
        if (at is None or not self._linked(row.get('version'), 'root-turn') or not linked_root(row, self.session)
                or not native_task_id(prompt) or row.get('turnPromptId') != prompt
                or not isinstance(message, dict) or message.get('role') != 'user'
                or not isinstance(message.get('content'), str) or not message['content']):
            return
        typed = (row.get('origin') == {'kind': 'human'} and row.get('promptSource') == 'typed'
                 and row.get('turnOrigin') == 'human')
        if typed:
            uuid = row.get('uuid')
            version = row_version(row) if dated_row(at, row) is not None else None
            self.turn = RootTurn(prompt, at, uuid if native_task_id(uuid) else None, version=version)

    def take(self, entry, at, *, complete=True, queue_empty=False):
        """Return (private carrier, bound notice). A candidate alone cannot settle anything. A standalone Monitor
        event is taken only at the head of an empty queue, with no other notice pending."""
        kind = entry.get('type')
        pending = self.pending
        fresh = pending is None
        if pending is not None and pending.pair is not None:
            pair = pending.pair
            disposition = pair.advance(self, pending, entry, at) if complete else None
            if disposition == 'settled':
                self.background.end(pair.task, 'completed', pending.at)
                self.paired.append(pair)
                self.pending = None
            elif disposition == 'private':
                return True, None
            elif disposition is None:
                self._unknown('paired-watch-unproved')
                pending = None  # the unexpected row still belongs to its usual reader
            if disposition is not None:
                self._read_through(entry, at, complete)
                self._note_tip(entry, at)
                return False, None
        if (complete and queue_empty and pending is not None and self.ledger.current is not None
                and (pair := PairedWatch.start(self, pending)) is not None):
            pending.pair = pair
            return False, None
        if pending is not None and pending.contested:
            if self.ledger.contest is not None and self.ledger.contest.holds(pending.slot):
                if complete and kind == 'user' and self._result_of_the_one_open_call(entry):
                    pending.read += 1  # the call open at the dequeue returns before any prompt names what it took
                    pending.through = entry.get('uuid') if pending.through is None else None
                    self._read_through(entry, at, complete)
                    return False, None
                if kind not in ('user', 'assistant', 'attachment', 'queue-operation', 'system'):
                    pending.contested = True  # bookkeeping between them leaves the contest open
                else:
                    pending.contested = False
            elif pending.slot is not None and pending.slot.position == 'queued':
                # The queued input the dequeue took has opened its own prompt: this notice was never taken by it.
                pending.contested, pending.dequeued_at, pending.dequeued_index = False, None, None
                pending.read += 1
                turn = self.turn
                self._read_through(entry, at, complete)
                if (turn is not None and pending.version == LINKED_VERSION and pending.through is not None
                        and native_task_id(entry.get('promptId'))
                        and entry.get('parentUuid') == pending.through):
                    # It continues the open turn's own chain from that result, with no end between: the turn goes on.
                    self.turn, pending.continuation = turn, entry['promptId']
                return False, None
            else:
                pending.contested = False  # read as before: the dequeue may still be this notice's
        if pending is not None and pending.absorption is not None:
            disposition = pending.absorption.advance(entry, at, pending, self.background, complete=complete)
            if disposition == 'settled':
                self.rests_on('absorbed-carrier-unproved', pending.absorption.task, pending)
                self.background.end(pending.absorption.task, 'completed', pending.at)
                self.pending = None
                return True, None
            if disposition is not None:
                return disposition == 'private', None
            self._unknown('absorbed-carrier-unproved')
            pending = None
        if pending is not None and pending.completion is not None:
            disposition = pending.completion.advance(entry, at, pending, self.background, complete=complete,
                                                     in_callback=self.callback is not None, line=self.ledger.line)
            if disposition == 'settled':
                self.rests_on('removed-carrier-unproved', pending.completion.task, pending)
                self.background.end(pending.completion.task, 'completed', pending.at)
                self.pending = None
                return True, None
            if disposition == 'ordinary':
                self._read_through(entry, at, complete)
                return False, None
            if disposition is not None:
                return True, None
            self._unknown('removed-carrier-unproved')
            pending = None
        if (pending is not None and pending.companion is not None and pending.completion is None
                and not (kind == 'queue-operation' and entry.get('operation') == 'remove')):
            self._unknown('queue-disposition-unproved')  # the notice's own remove must come next
            pending = None
        if pending is not None:
            pending.read += 1  # the late-bound form may begin only on the first row after the enqueue
            pending.unmeasured = pending.unmeasured or not self._window_row(entry)
        if pending is not None and pending.early is not None:
            disposition = pending.early.advance(entry, at, pending, self.background, complete=complete)
            if disposition == 'bound':
                pending.completion, pending.early = pending.early.watch, None
            if disposition is not None:
                self._read_through(entry, at, complete)
                return False, None
            self._unknown('early-watch-binding-unproved')
            pending = None
        if (pending is not None and pending.read == 1 and complete and entry.get('type') == 'user'
                and pending.notice.kind != 'monitor' and self._result_of_the_one_open_call(entry)
                and self._absorb_completion(entry, at, pending, 'ordinary', bound=False)):
            # Result first: the first row after the enqueue is the result of the one call open at it. The measured
            # absorption opens there and keeps every equality of its remove and attachment.
            self._read_through(entry, at, complete)
            return False, None
        if entry.get('isSidechain'):
            return False, None
        if 'version' in entry:
            self.version = row_version(entry)
        if complete:
            self.track_turn(entry, at)
            self._note_calls(entry)
            self._note_tip(entry, at)
        if self.unmeasured_monitor(entry):
            self.hold(UNMEASURED_MONITOR)
            if kind == 'user':
                return True, UNMEASURED_WAKE  # no input and no receipt; the turn it wakes is opened and accounted
            return kind != 'assistant', None  # a notice is no input and no receipt; a call's row stays its turn's
        # On a release measured again, only an own Bash notice already pending here, on the same version, is read.
        remeasured = (pending is not None and not self._linked(pending.version) and pending.notice.kind == 'bash'
                      and pending.version in DEQUEUE_VERSIONS and entry.get('version') == pending.version)
        linked = self.background.binding.versions('watch', (LINKED_VERSION,))  # the watch's notice row
        if linked_notice_origin(entry, linked) or remeasured and linked_notice_origin(entry, DEQUEUE_VERSIONS):
            # A Bash notice is the seat's own only where this queue already holds it, dequeued, with the same text.
            notice = linked_user_notice(entry, own_shell=pending is not None and pending.dequeued_at is not None
                                        and pending.notice.kind == 'bash',
                                        versions=DEQUEUE_VERSIONS if remeasured else linked)
            if pending is not None and pending.notice.kind in ('failed-bash', 'killed'):
                text = recorded_task_notice_text(entry)  # on the literal linked release alone
                notice = pending.notice if text == pending.text else None
            if pending is not None and pending.notice.kind == 'monitor':
                content = entry.get('message', {}).get('content') if isinstance(entry.get('message'), dict) else None
                notice = (pending.notice if content == pending.text
                          and recorded_monitor_callback(entry, self.session) else None)
            if (pending is not None and pending.dequeued_at is not None and notice == pending.notice
                    and linked_root(entry, self.session) and dated_row(at, entry) is not None and at > pending.dequeued_at
                    and entry['message']['content'] == pending.text and 'queueTranscriptOnly' not in entry):
                if not complete:
                    return True, None
                if pending.child and not self._child_carrier(entry, at, pending):
                    self._unknown(FINISHED_CHILD_OWNER, pending)
                    return self.carrier_turn(entry, at)  # held; it opens only the turn the ledger can follow
                if notice.kind == 'killed':
                    return self.reaped_carrier(entry, at, pending)
                if (self._linked(pending.version) and notice.kind in ('bash', 'failed-bash')
                        and not self.ledger.dequeued_slot(pending.slot, pending.dequeued_index)):
                    cause = 'dequeued-bash-owner-unproved' if notice.kind == 'bash' else 'recorded-carrier-unmatched'
                    self._unknown(cause, pending)
                    taken = self.carrier_turn(entry, at)
                    if taken[1] is None:
                        # The old reader opened this matched carrier's turn on the same row (its pending dequeued
                        # notice, the same text, after the dequeue). It still opens, held, lending nothing.
                        self.carrier_slot, self.carrier_proved = None, False
                        taken = True, TakenTaskNotice(TaskNotice('carrier', '', None, ''), pending.at)
                    return taken
                self.pending = None
                if notice.kind == 'failed-bash' and not self.notice_callback(entry, at, pending):
                    return self.carrier_turn(entry, at)
                if notice.kind == 'monitor' and not self.monitor_callback(entry, at, pending):
                    return self.carrier_turn(entry, at)
                # A Monitor's callback turn lends no turn ownership: a tool in it stands on its own proof.
                self.turn = RootTurn(entry['promptId'], at) if notice.kind != 'monitor' else None
                watch = False
                if notice.kind == 'bash':
                    task = self.background.tasks.get(notice.call)
                    self.rests_on('dequeued-bash-owner-unproved', task, pending)
                    own_head = (pending.previous_end is not None
                                and entry.get('parentUuid') == pending.previous_end[0]
                                and pending.previous_end[1] <= pending.at
                                and self.ledger.dequeued_carrier(pending.slot, entry.get('uuid'), at,
                                                                 pending.dequeued_index))
                    plain = self.background.plain_no_matches(pending, own_head=own_head)
                    if (notice.call in self.earlier_calls
                            or not self.background.complete_dequeued_notice(pending, own_head=own_head)):
                        self._unknown('dequeued-bash-owner-unproved', pending)
                    else:
                        if plain:
                            self.rests_on_own_slot('dequeued-bash-owner-unproved', pending)
                        if own_head and task.carrier is None:
                            self.owned_dequeues.append(OwnedDequeue(pending.slot, self.ledger.count, task))
                        origin = task.watch
                        watch = (origin is not None and origin.exact_acknowledgement
                                 and native_task_id(origin.prompt) and origin.prompt != entry['promptId'])
                if pending.child:
                    # Settled here, and held as its own cause until the ledger proves this slot's whole turn.
                    self.rests_on_own_slot(FINISHED_CHILD_CONSUMPTION, pending)
                    for key in (('call', notice.call), ('child', notice.task), ('output', notice.output)):
                        self.child_settled[key].append(pending)
                return True, TakenTaskNotice(notice, pending.at, watch)
            stopped = (stopped_resume_notice(entry, self.session, self.background.binding)
                       if pending is None else None)
            if stopped is not None:
                self.stopped.append((dated_row(at, entry) if complete else None, *stopped))
                self.stopped_rows.append(self.ledger.count)
            if stopped is not None:
                self._unknown('stopped')
            elif recorded_monitor_callback(entry, self.session):
                # Not the adjacent measured callback of a pending event: a delayed or absorbed form stays held.
                if pending is not None:
                    self._unknown('monitor-carrier-unmatched')
                self.hold('monitor-callback-unmeasured', text=entry['message']['content'])
            elif pending is not None:
                self._unknown('recorded-carrier-unmatched')
            else:
                content = entry.get('message', {}).get('content') if isinstance(entry.get('message'), dict) else None
                self.hold('recorded-carrier-unmatched', text=content)
            return (True, None) if stopped is not None else self.carrier_turn(entry, at)
        if kind in ('user', 'assistant') or entry.get('subtype') == 'compact_boundary':
            # Only the measured assistant chain can carry a notice through a turn already in progress.
            if pending is not None:
                if (kind == 'assistant' and pending.dequeued_at is None and complete
                        and pending.notice.kind != 'monitor'
                        and self._linked(pending.version)):  # the absorbed and early forms: measured on it alone
                    pending.absorption = BashAbsorption.start(entry, at, pending, self.background, self.turn,
                                                              prior_call=pending.notice.call in self.earlier_calls)
                    if pending.absorption is not None:
                        pending.absorption.continuation = pending.continuation
                        return False, None
                    if self._absorb_completion(entry, at, pending, 'ordinary'):
                        self._read_through(entry, at, complete)
                        return False, None
                    if pending.read == 1 and (early := EarlyWatchBinding.start(entry, at, pending,
                                                                               self.background)):
                        pending.early = early
                        self._read_through(entry, at, complete)
                        return False, None
                if kind == 'assistant' and complete and pending.child and self._prior_answer(entry, at, pending):
                    pending.prior = entry['uuid'], at
                    return False, None  # the finished turn's own answer: its reader takes it
                self._unknown('intervening-turn')
        if pending is not None and pending is self.pending and pending.child and kind != 'queue-operation':
            self._follow_child(entry, at, pending, complete)
        dequeue = self.background.binding.versions('watch', DEQUEUE_VERSIONS)
        if kind != 'queue-operation' or self.version not in dequeue:
            return False, None
        text = entry.get('content')
        if not self._linked(self.version):
            # Measured again on a later release: an own Bash notice's enqueue and its end-of-turn dequeue alone.
            # Any other operation on that release is left to the ordinary reader, as before; one that follows such
            # a notice still pending leaves the queue unknown.
            if pending is not None:
                if entry.get('operation') != 'dequeue' or pending.notice.kind != 'bash':
                    self._unknown('queue-disposition-unproved')
                    return False, None
            elif entry.get('operation') != 'enqueue' or getattr(queued_task_notice(text), 'kind', None) != 'bash':
                return False, None
        keys = {'type', 'operation', 'timestamp', 'sessionId'}
        operation = entry.get('operation')
        own = entry.get('sessionId') == self.session
        if (operation == 'enqueue' and fresh and queue_empty and self.previous_end is not None
                and own and dated_row(at, entry) is not None and set(entry) == keys | {'content'}
                and (notice := queued_monitor_event(text)) is not None):
            self.pending = PendingNotice(notice, text, at, previous_end=self.previous_end, slot=self.ledger.current,
                                         version=self.version)
            return True, None
        child = queued_finished_call(text, self.version, self.background.binding) if operation == 'enqueue' else None
        if child is not None:
            self.child_notices[child.task] += 1
            for settled in self.child_settled.get(('child', child.task), ()):
                self.hold(FINISHED_CHILD_OWNER, settled)  # a second notice of a settled child: never discharged
        if operation == 'enqueue' and (notice := queued_task_notice(text) or child) is not None:
            if notice.kind != 'failed-bash' or self.previous_end is not None:
                if own and dated_row(at, entry) is not None and set(entry) == keys | {'content'} and pending is None:
                    self.pending = PendingNotice(notice, text, at, previous_end=self.previous_end,
                                                 assistant_parent=self.assistant_parent, slot=self.ledger.current,
                                                 version=self.version, child=child is not None,
                                                 tip=self.tip if child is not None else None,
                                                 boundary=self.boundary if child is not None else None,
                                                 end=self.end if child is not None else None)
                else:
                    self._unknown('enqueue-unproved')
                return True, None
        if (operation == 'enqueue' and pending is None and literal(self.version, (REAPED_LINKED_VERSION,))
                and own and dated_row(at, entry) is not None and set(entry) == keys | {'content'}
                and (notice := queued_reaped_notice(text)) is not None):
            # The memory-pressure kill, on its literal release alone and only with no other notice pending: any
            # other enqueue of it stays with the ordinary queue reader, as before.
            self.pending = PendingNotice(notice, text, at, previous_end=self.previous_end, slot=self.ledger.current,
                                         version=self.version)
            return True, None
        if (operation == 'enqueue' and pending is not None and pending.notice.kind == 'killed'
                and pending.dequeued_at is None and pending.drained == 0 and pending.after is None
                and pending.read == len(pending.followers) + 1 and len(pending.followers) < REAPED_BATCH - 1
                and literal(self.version, (REAPED_LINKED_VERSION,))
                and pending.version == self.version and own and dated_row(at, entry) is not None
                and set(entry) == keys | {'content'} and (notice := queued_reaped_notice(text)) is not None
                and at > (pending.followers[-1].at if pending.followers else pending.at)
                and all(text != item.text for item in (pending, *pending.followers))):
            # A further kill enqueued right after the pending one, with nothing between (QueueDrain): it joins the
            # batch, to be dequeued and carried with it, each item proved on its own.
            pending.followers.append(PendingNotice(notice, text, at, previous_end=pending.previous_end,
                                                   slot=self.ledger.current, version=self.version))
            return True, None
        if pending is None:
            return False, None
        timed = own and dated_row(at, entry) is not None and at > pending.at
        if pending.followers and pending.notice.kind == 'killed' and pending.after is None:
            # A batch of kills: exactly as many textless dequeues as items, right after its last enqueue and one after
            # another, which leave the queue empty. None names its item, so each item departs at the last of them.
            items = (pending, *pending.followers)
            if (len(items) == REAPED_BATCH and operation == 'dequeue' and own and dated_row(at, entry) is not None
                    and set(entry) == keys
                    and pending.dequeued_at is None and pending.drained < len(items)
                    and pending.read == len(items) + pending.drained and at > items[-1].at
                    and (pending.drained == 0 or at >= pending.dequeued_from)):
                pending.drained += 1
                pending.dequeued_from = at
                if pending.drained == len(items):
                    if self.ledger.queue:
                        self._unknown('queue-disposition-unproved')
                        return True, None
                    for item in items:
                        item.dequeued_at, item.dequeued_index = at, self.ledger.count
                return True, None
            self._unknown('queue-disposition-unproved')
            return False, None
        if (timed and operation == 'dequeue' and set(entry) == keys and pending.dequeued_at is None
                and (pending.notice.kind not in ('failed-bash', 'monitor', 'killed') or pending.read == 1)):
            # 2.1.331 also delivers an own Bash notice this way (measured on person's seats): it settles only on
            # the linked recorded notice row with the same text, after the dequeue, as every dequeued notice does.
            pending.dequeued_at = at
            pending.dequeued_index = self.ledger.count
            pending.contested = self.ledger.contest is not None and self.ledger.contest.holds(pending.slot)
            return True, None
        if (timed and operation == 'remove' and set(entry) == keys | {'content', 'reason'}
                and entry.get('reason') == 'delivered_to_agent' and pending.notice.kind == 'bash'
                and pending.text == text):
            self.pending = None
            return True, TakenTaskNotice(pending.notice, pending.at)
        if (operation == 'remove' and complete and pending.companion is None
                and (companion := self._absorbed_input(entry, at, pending)) is not None):
            pending.companion = companion
            return False, None  # the ordinary queue reader settles the input itself
        companion_at = pending.companion[2] if pending.companion is not None else None
        if (operation == 'remove' and complete and pending.notice.kind != 'monitor'
                and (companion_at is None or at == companion_at or
                     pending.version == LINKED_VERSION and at is not None and
                     timedelta(0) < at - companion_at <= COMPANION_GAP)
                and self._absorb_completion(entry, at, pending, 'private')):
            if pending.companion is not None:
                pending.completion.companion = pending.companion[:2]
            return True, None
        self._unknown('queue-disposition-unproved')
        # A different queue operation stays with the ordinary queue reader.
        return False, None

    def _linked(self, version, gate='watch'):
        """Whether a version reads as the linked forms of a gate: LINKED_VERSION, or the reading's admitted release."""
        return self.background.binding.measured(gate, version) == LINKED_VERSION

    def unmeasured_monitor(self, entry):
        """A Monitor call, or a notice of one, on a version where no Monitor form is measured: its event notice, or
        any notice naming a Monitor call read on such a version, in a queue operation, a recorded notice row or a
        queued_command attachment."""
        kind = entry.get('type')
        version = self.version if kind == 'queue-operation' else row_version(entry)
        if literal(version, MONITOR_MEASURED):
            return False
        message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
        content = message.get('content')
        if kind == 'assistant':
            return isinstance(content, list) and any(
                isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') == 'Monitor'
                for block in content)
        text = None
        if kind == 'queue-operation' and entry.get('operation') in ('enqueue', 'remove'):
            text = entry.get('content')
        elif (kind == 'user' and isinstance(entry.get('origin'), dict)
              and entry['origin'].get('kind') == 'task-notification'):
            text = content
        elif kind == 'attachment' and isinstance(entry.get('attachment'), dict):
            attachment = entry['attachment']
            if attachment.get('type') == 'queued_command' and attachment.get('commandMode') == 'task-notification':
                text = attachment.get('prompt')
        return isinstance(text, str) and (monitor_event(text) is not None
                                          or bool(set(identities(text)) & self.background.unmeasured_monitors))

    def _window_row(self, entry):
        """A row the measured absorptions admit between the enqueue and their opening row: the turn's own rows and
        queue operations, read by take() itself, or the bookkeeping measured there. Any other row is still read as
        before, so a dequeued notice is unchanged, but the seat's own watch absorption no longer opens after it."""
        kind = entry.get('type')
        if kind in ('assistant', 'user'):
            return entry.get('isSidechain') is not True
        return kind == 'queue-operation' or TaskNoticeAbsorption.bookkeeping(entry, self.session,
                                                                             self.background.binding)

    def _absorbed_input(self, entry, at, pending):
        """Measured on 2.1.331 (three witnesses on a person's seat): one ordinary queued input and an owned Bash notice
        removed into the running turn at one instant, the input's remove written just before the notice's; a later
        throwaway witness dated the notice's remove one millisecond after the input's (COMPANION_GAP). The input
        is the ledger's own: one exact enqueue of its text before the notice's, in the same turn, removed with these
        ids. Its (text, ids, time), or None."""
        if (pending.notice.kind != 'bash' or not self._linked(pending.version) or pending.slot is None
                or pending.dequeued_at is not None or pending.absorption is not None or pending.completion is not None
                or pending.early is not None or pending.unmeasured):
            return None
        text = entry.get('content')
        removal = absorbed_input_removal(entry, at, pending, self.session)
        slot = self.ledger.unique(text)
        if (removal is None or slot is None or not slot.exact or slot.position != 'removed'
                or slot.removal != removal or slot.index >= pending.slot.index
                or slot.turn is None or slot.turn != pending.slot.turn):
            return None
        return text, removal, at

    def _absorb_completion(self, entry, at, pending, expected, *, bound=True):
        """Open the measured absorption of an owned completion on the row that begins it. The result-first opening
        (``bound`` false) is read on LINKED_VERSION alone: no admission case measured it."""
        linked = self._linked(pending.version) if bound else pending.version == LINKED_VERSION
        if (pending.dequeued_at is not None or pending.absorption is not None or pending.early is not None
                or pending.unmeasured or not linked):  # the absorbed forms: on it alone
            return False
        completion = TaskNoticeAbsorption.start(pending, self.background, self.last_call, self.turn,
                                                prior_call=pending.notice.call in self.earlier_calls,
                                                remove_first=expected == 'private')
        if completion is None or completion.advance(entry, at, pending, self.background, complete=True,
                                                    in_callback=self.callback is not None,
                                                    line=self.ledger.line) != expected:
            return False
        pending.completion = completion
        return True

    def _result_of_the_one_open_call(self, entry):
        """Exactly one call of the turn was open at the enqueue, in any calling row, and this row is its result."""
        open_calls = [(row, call) for row, calls in self.open_calls.items() for call in calls]
        result = root_tool_result(entry)
        return (len(open_calls) == 1 and result is not None
                and (entry.get('sourceToolAssistantUUID'), result.get('tool_use_id')) == open_calls[0])

    def _note_tip(self, entry, at):
        """On a reading bound for 2.1.358's queued finished child notice alone: the proved chain of the open root turn
        (a root prompt, then each own row parented on the chain's last row; any other row breaks it), the duration
        that closed that chain (until any later root row), the last boundary, and the Agent rows. Own: linked root,
        this release, natively identified and dated."""
        if not self.child_bound:
            return
        kind, uuid, parent = entry.get('type'), entry.get('uuid'), entry.get('parentUuid')
        own = (linked_root(entry, self.session) and entry.get('version') == self.background.binding.version
               and native_task_id(uuid) and dated_row(at, entry) is not None)
        if kind == 'system' and entry.get('subtype') == 'turn_duration':
            closes = (own and self.tip is not None and parent == self.tip
                      and type(entry.get('durationMs')) is int and entry['durationMs'] > 0)
            self.tip, self.end = None, (uuid, at) if closes else None
        elif kind == 'system' and entry.get('subtype') == 'compact_boundary':
            self.tip, self.end, self.boundary = None, None, self.ledger.count
        elif kind in ('user', 'assistant', 'attachment'):
            message = entry.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            opens = (kind == 'user' and not entry.get('isMeta') and isinstance(content, (str, list))
                     and not any(isinstance(block, dict) and block.get('type') == 'tool_result'
                                 for block in (content if isinstance(content, list) else ())))
            self.tip = uuid if own and (opens or self.tip is not None and parent == self.tip) else None
            self.end = None
        if kind in ('user', 'assistant'):
            touched = self._note_agent(entry, at)
            for settled in {id(item): item for key in touched for item in self.child_settled.get(key, ())}.values():
                if not self._child_join(settled):
                    self.hold(FINISHED_CHILD_OWNER, settled)  # later evidence takes the join away: never discharged

    def _note_agent(self, entry, at):
        """Count every tool call block and every tool result block by its id, in any row and any order, every child
        claimed and every async output; keep each Agent call's own row and each linked async launch, for _child_join
        alone. The keys counted, as _child_join's settlements are indexed."""
        message = entry.get('message')
        if not isinstance(message, dict):
            return ()
        content, touched = message.get('content'), []
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        kind, uuid = entry.get('type'), entry.get('uuid')
        own = (linked_root(entry, self.session) and entry.get('version') == self.background.binding.version
               and dated_row(at, entry) is not None and native_task_id(uuid) and message.get('role') == kind)
        if kind == 'assistant':
            for block in blocks:
                if block.get('type') == 'tool_use' and native_task_id(call := block.get('id')):
                    self.agent_calls[call] += 1
                    touched.append(('call', call))
                    if block.get('name') == 'Agent':
                        first = own and self.agent_calls[call] == 1 and len(content) == 1  # the row holds it alone
                        self.agent_call_rows[call] = (at, self.ledger.count, uuid) if first else None
                    elif call in self.agent_call_rows:
                        self.agent_call_rows[call] = None  # one id, two tools: never this Agent's
            return touched
        for block in blocks:
            if block.get('type') == 'tool_result' and native_task_id(answered := block.get('tool_use_id')):
                self.agent_results[answered] += 1
                touched.append(('call', answered))
        mirror = entry.get('toolUseResult')
        mirror = mirror if isinstance(mirror, dict) else {}
        child = mirror.get('agentId')
        if native_task_id(child):
            self.agent_claims[child] += 1
            touched.append(('child', child))
        result = root_tool_result(entry)
        call = result.get('tool_use_id') if result is not None else None
        output = mirror.get('outputFile')
        called = self.agent_call_rows.get(call) if native_task_id(call) else None  # a malformed id names no call
        if (own and native_task_id(child) and isinstance(output, str) and output and called is not None
                and entry.get('parentUuid') == entry.get('sourceToolAssistantUUID') == called[2]
                and mirror.get('isAsync') is True and mirror.get('status') == 'async_launched'
                and result.get('is_error', False) is False):
            self.agent_outputs[output] += 1
            self.agent_launches[child].append((call, output, at, self.ledger.count))
            touched.append(('output', output))
        return touched

    def _child_join(self, pending):
        """The queued finished child notice's one-to-one Agent join, proved again whenever an Agent row is counted:
        one linked async launch of its child, from the very call it names, that call's own row linked, dated, on this
        release and after any boundary before the enqueue, its id in exactly one tool call block and one tool result
        block anywhere in the record, the child claimed once, the output no other launch's, before the enqueue, and
        this the only such notice of its child."""
        notice = pending.notice
        launches = self.agent_launches.get(notice.task, ())
        if len(launches) != 1 or self.child_notices[notice.task] != 1:
            return False
        call, output, at, ordinal = launches[0]
        called = self.agent_call_rows.get(call)
        return (call == notice.call and output == notice.output and called is not None
                and pending.version == self.background.binding.version
                and self.agent_calls[call] == 1 and self.agent_results[call] == 1
                and self.agent_claims[notice.task] == 1 and self.agent_outputs[output] == 1
                and called[0] <= at <= pending.at and called[1] < ordinal
                and (pending.boundary is None or called[1] > pending.boundary))

    def _prior_answer(self, entry, at, pending):
        """2.1.358's intervening order: the finished turn's own last answer, written after the dequeue though dated
        between the enqueue and it, on that turn's own chain tip at the enqueue, with no call of the turn still open,
        and read once."""
        message = entry.get('message')
        if not isinstance(message, dict):
            return False
        content = message.get('content')
        return (pending.dequeued_at is not None and pending.prior is None and pending.previous_end is None
                and pending.end is None and pending.tip is not None and not pending.stray and not pending.contested
                and not self.open_calls
                and linked_root(entry, self.session) and entry.get('version') == pending.version
                and native_task_id(entry.get('uuid')) and entry.get('parentUuid') == pending.tip
                and dated_row(at, entry) is not None and pending.at < at < pending.dequeued_at
                and message.get('role') == 'assistant' and message.get('stop_reason') == 'end_turn'
                and isinstance(content, list) and bool(content)
                and all(isinstance(block, dict) and block.get('type') == 'text' for block in content))

    def _follow_child(self, entry, at, pending, complete):
        """Every other row this queue reads between a queued finished child notice and its carrier: only that
        turn's own duration, on its prior answer and dated before the dequeue, keeps the measured order."""
        if (complete and entry.get('type') == 'system' and entry.get('subtype') == 'turn_duration'
                and pending.prior is not None and pending.prior_end is None and not pending.stray
                and entry.get('parentUuid') == pending.prior[0] and self.previous_end is not None
                and self.previous_end[0] == entry.get('uuid') and self.end == self.previous_end
                and pending.prior[1] <= at < pending.dequeued_at):
            pending.prior_end = self.previous_end
        else:
            pending.stray = True

    def _child_carrier(self, entry, at, pending):
        """The measured carrier of a queued finished child notice: in the direct order on the duration that ended
        the turn before the enqueue, in the intervening order on that turn's own duration read after the dequeue;
        nothing else between them; and the ledger's exact head, taken by the one textless dequeue, opened by this
        carrier alone."""
        uuid, parent = entry.get('uuid'), entry.get('parentUuid')
        if pending.stray or pending.contested or pending.slot is None:
            return False
        if pending.prior is None:
            joined = (pending.end is not None and pending.previous_end == pending.end and parent == pending.end[0]
                      and pending.end[1] <= pending.at)
        else:
            joined = pending.prior_end is not None and parent == pending.prior_end[0]
        return (joined and native_task_id(entry.get('promptId')) and native_task_id(uuid) and uuid != parent
                and self.ledger.dequeued_carrier(pending.slot, uuid, at, pending.dequeued_index)
                and self._child_join(pending))

    def _read_through(self, entry, at, complete):
        """A turn's own row read while a notice is absorbed keeps the version and turn the queue tracks."""
        if entry.get('isSidechain'):
            return
        if 'version' in entry:
            self.version = row_version(entry)
        if complete:
            self.track_turn(entry, at)
            self._note_calls(entry)

    def _note_calls(self, entry):
        """Keep the latest tool-calling assistant row while any of its calls is open in its turn."""
        kind = entry.get('type')
        if kind == 'system' and entry.get('subtype') in ('turn_duration', 'compact_boundary'):
            self.last_call = None
            self.open_calls = {}
        elif kind == 'user':
            result = root_tool_result(entry)
            if result is None:
                self.last_call = None  # a prompt or a notice: whatever comes next is not that call's turn
                self.open_calls = {}
            elif linked_root(entry, self.session):
                source, call = entry.get('sourceToolAssistantUUID'), result.get('tool_use_id')
                if isinstance(source, str) and isinstance(call, str) and call in self.open_calls.get(source, ()):
                    self.open_calls[source] = self.open_calls[source] - {call}
                    if not self.open_calls[source]:
                        del self.open_calls[source]
                if self.last_call is not None:
                    row, calls = self.last_call
                    if source == row and call in calls:
                        calls = calls - {call}
                        self.last_call = (row, calls) if calls else None
        elif calls := tool_calls(entry, self.session):
            self.last_call = entry['uuid'], calls
            self.open_calls[entry['uuid']] = calls


def user_notice(entry, binding=UNBOUND):
    """A measured native notice is program input, separate from its task's execution evidence.

    Only the known user-row carrier is set aside. Text alone, an unfamiliar origin,
    version, status or payload remains ordinary/unclassified input, never an idle proof.
    """
    if binding.measured('watch', entry.get('version')) == LINKED_VERSION:
        return linked_user_notice(entry, versions=binding.versions('watch', (LINKED_VERSION,))) is not None
    origin = entry.get('origin')
    known_origin = origin == {'kind': 'task-notification'}
    if entry.get('version') == '2.1.325' and isinstance(origin, dict):
        known_origin = known_origin or (
            set(origin) == {'kind', 'producer', 'runId'}
            and origin['kind'] == 'task-notification' and origin['producer'] == 'session-task'
            and isinstance(origin['runId'], str) and bool(origin['runId']))
    if (entry.get('type') != 'user' or entry.get('isSidechain')
            or not known_origin
            or not literal(entry.get('version'), NOTICE_VERSIONS[('user', 'task-notification')])):
        return False
    message = entry.get('message')
    if not isinstance(message, dict) or message.get('role') != 'user':
        return False
    fields = notification(message.get('content'))
    return fields is not None and fields[2] in {*TERMINAL, 'stopped'}


@dataclass(frozen=True)
class WatchOrigin:
    command: str
    description: str
    output: str
    prompt: str | None
    exact_acknowledgement: bool = False
    cwd: str | None = None


class NativeSeen:
    """Bounded native evidence about one call id or task id (BackgroundBash.native_row): never a row."""
    __slots__ = ('count', 'place', 'at', 'version', 'root', 'names', 'texts', 'callbacks', 'callback_place',
                 'callback_at', 'callback_version', 'callback_root', 'callback_text', 'contrary', 'void', 'notices')

    def __init__(self):
        self.count, self.place, self.at, self.version, self.root = 0, None, None, None, False
        self.names, self.texts, self.callbacks, self.contrary, self.void = set(), set(), 0, None, False
        self.notices = 0
        self.callback_place = self.callback_at = self.callback_version = self.callback_text = None
        self.callback_root = False

    def add(self, place, at, version, root):
        self.count = min(self.count + 1, 2)
        if self.count == 1:
            self.place, self.at, self.version, self.root = place, at, version, root

    def name(self, other):
        if len(self.names) < 2:
            self.names.add(other)

    def text(self, text):
        self.notices = min(4, self.notices + 1)  # three carriers, or too many for absorption
        if len(self.texts) < 2 and text not in self.texts:
            self.texts.add(text)

    def callback(self, place, at, version, root, text):
        self.callbacks = min(self.callbacks + 1, 2)
        if self.callbacks == 1:
            self.callback_place, self.callback_at, self.callback_version = place, at, version
            self.callback_root, self.callback_text = root, text

    def __deepcopy__(self, memo):
        copy = NativeSeen()
        for name in self.__slots__:
            value = getattr(self, name)
            setattr(copy, name, set(value) if isinstance(value, set) else value)
        return copy


@dataclass(frozen=True)
class BashAcknowledgement:
    description: str
    output: str
    prompt: str | None
    result: str | None = None
    named_by_command: bool = False  # no description: its completion notice names the escaped command


RUNNING_BASH_FIELDS = frozenset({'type', 'taskId', 'taskType', 'status', 'description', 'deltaSummary',
                                 'outputFilePath', 'shell'})
RESTORED_COMMAND_LIMIT = 500
RESTORED_DESCRIPTION_LIMIT = 200


def compacted_bash_fields(command, description):
    """The measured printable-ASCII forms of a described Bash call in a running attachment."""
    if not all(isinstance(value, str) and value.isascii() and value.isprintable()
               for value in (command, description)):
        return None
    command = ' '.join(command.split())
    description = ' '.join(description.split())
    if not command or not description or len(description) > RESTORED_DESCRIPTION_LIMIT:
        return None  # the description's truncation was not measured for this form
    if len(command) > RESTORED_COMMAND_LIMIT:
        remaining = len(command) - RESTORED_COMMAND_LIMIT
        command = f'{command[:RESTORED_COMMAND_LIMIT]}… [+{remaining} chars]'
    return command, description


def watch_output(block, task):
    """The Bash acknowledgement names the task and its output file in one line."""
    text = block.get('content')
    if block.get('is_error') is not False or not isinstance(text, str):
        return None
    match = re.match(rf'{re.escape(BACKGROUND_HEADER)}{re.escape(task)}\. Output is being written to: (\S+)\. ', text)
    return match[1] if match is not None else None


BASH_ACK_GUIDANCE = (
    'You will be notified when it completes — do not poll that file or sleep while waiting. '
    'Read the file only if the user asks for progress, or if you need a line it prints before you can go on, '
    "such as a server's ready line or port."
)
BASH_CWD_HINT = re.compile(r'Session cwd remains [^;\r\n]*[^/;\r\n]; directory changes made by the '
                          r'backgrounded command do not apply to subsequent commands\.')


def bash_acknowledgement(entry, block, task, call, call_row, command, description, *, with_cwd_hint=False):
    result = entry['toolUseResult']
    if (not native_task_id(call) or not native_task_id(call_row)
            or entry.get('sourceToolAssistantUUID') != call_row or entry.get('parentUuid') != call_row
            or not isinstance(command, str) or not command or not isinstance(description, str) or not description
            or result.get('stdout') != '' or result.get('stderr') != ''
            or any(result.get(key) is not False for key in ('interrupted', 'isImage', 'noOutputExpected'))):
        return None
    output = watch_output(block, task)
    if output is None:
        return None
    expected = f'{BACKGROUND_HEADER}{task}. Output is being written to: {output}. {BASH_ACK_GUIDANCE}'
    if with_cwd_hint:
        hint = result.get('backgroundCwdHint')
        if not isinstance(hint, str) or BASH_CWD_HINT.fullmatch(hint) is None:
            return None
        expected += '\n' + hint
    if block['content'] == expected:
        prompt = entry.get('promptId')
        uuid = entry.get('uuid')
        return BashAcknowledgement(description, output, prompt if native_task_id(prompt) else None,
                                   uuid if native_task_id(uuid) else None)
    return None


def bash_timeout_acknowledgement(entry, block, task, call_row, description):
    """A native root Bash result that moved its foreground call to the background: at its timeout, or, measured on
    2.1.331, so that a message queued while it ran could reach the model (backgroundedToDeliverMessage)."""
    result = entry['toolUseResult']
    delivered = result.get('backgroundedToDeliverMessage') is True
    keys = ({'backgroundTaskId', 'stdout', 'stderr', 'interrupted', 'isImage', 'noOutputExpected'}
            | ({'backgroundedToDeliverMessage'} if delivered else {'timedOutAfterMs'}))
    timeout, text = result.get('timedOutAfterMs'), block.get('content')
    if (result.keys() not in (keys, keys | {'backgroundCwdHint'})
            or not delivered and (type(timeout) is not int or not 0 < timeout <= 2**53 - 1)
            or any(not isinstance(result.get(key), str) for key in ('stdout', 'stderr'))
            or 'backgroundCwdHint' in result and not isinstance(result['backgroundCwdHint'], str)
            or any(result[key] is not False for key in ('interrupted', 'isImage', 'noOutputExpected'))
            or block.get('is_error') is not False or not isinstance(text, str)
            or not native_task_id(call_row) or entry.get('sourceToolAssistantUUID') != call_row
            or entry.get('parentUuid') != call_row or not native_task_id(entry.get('promptId'))
            or not isinstance(description, str) or not description):
        return None
    if delivered:
        prefix = (f'Command was moved to the background (ID: {task}) so that a message that arrived while it was running'
                  ' can reach you; it was not interrupted. Output is being written to: ')
    else:
        seconds = max(1, (timeout + 500) // 1000)
        prefix = (f'Command did not complete within its {seconds}s timeout and was moved to the background'
                  f' (ID: {task}). Output is being written to: ')
    outputs = re.findall(rf'(?:^|\n){re.escape(prefix)}(\S+)\.(?=\s|$)', text)
    if len(outputs) == 1:
        return BashAcknowledgement(description, outputs[0], entry['promptId'])


@dataclass
class Task:
    call: str
    task: str
    started: datetime
    latest: datetime
    phase: str = 'pending'
    terminal: str | None = None
    invalid: bool = False
    inbox_watch_started: datetime | None = None
    resume_stopped_at: datetime | None = None
    other_evidence_at: datetime | None = None
    version: str | None = None
    called_at: datetime | None = None
    acknowledged_at: datetime | None = None
    running_seen: bool = False
    kind: str = 'Bash'
    evidence_errors: tuple[str, ...] = ()
    undated_evidence: bool = False  # a row about it the reader could not date: it may be from after any launch
    watch: WatchOrigin | None = None
    bash_ack: BashAcknowledgement | None = None
    absorption_ack: BashAcknowledgement | None = None
    timeout_ack: BashAcknowledgement | None = None
    carrier: object = None  # the provisional carrier turn's slot its call was made in, if any
    compacted_bash: tuple[str, str] | None = None  # measured command and description for an ordinary background task
    call_index: int | None = field(default=None, compare=False)  # the task ledger's ordinal of the row of its call,
    ack_index: int | None = field(default=None, compare=False)  # and of its acknowledgement: its place, never identity


def ship_watch_commands(record: Path | None) -> frozenset[str]:
    """The inbox watch as a seat may run it: the bare 'qd inbox --wait', and the brief's own absolute command for
    the ship the record belongs to.

    A Claude record belongs to home/projects/<slug>/<record>.jsonl. Only the framework's fixed seat-home layout,
    runtime/seats/<seat>/home/..., supplies its ship: the record's place, never its text. Neither the caller's
    environment nor text inside a command chooses which qd may be a watch."""
    commands = {'qd inbox --wait'}
    if record is not None:
        record = Path(record)
        home = record.parent.parent.parent
        runtime = home.parent.parent.parent
        if (record.is_absolute() and record.parent.parent.name == 'projects'
                and home.name == 'home' and home.parent.parent.name == 'seats'
                and runtime.name == 'runtime'):
            commands.add(qd_command(runtime.parent, 'inbox', '--wait'))
    return frozenset(commands)


def watch_registration_order(launch, called, registered, acknowledged, previous):
    if previous is None:
        return registered <= acknowledged  # legacy registration only fits inside the acknowledgement interval
    before = datetime.fromisoformat(previous)
    return launch <= before < called  # a late registration can still be the first for this call


class WatchCall(NamedTuple):
    """One exact inbox-watch call the record holds (BackgroundBash.watch_inventory), plain data: its call id (None
    where the id is repeated or the call is otherwise unknown, so that it stands for no call and is never the
    candidate), its call time (None where undated), and the moment by which its process is proved gone: GONE_AT,
    strictly before it, or at or before it where INCLUSIVE (an end by a relaunch, proved only as before that launch);
    GONE_AT None where no end is proved."""
    call: str | None
    called_at: datetime | None
    gone_at: datetime | None
    inclusive: bool


def _watch_excluded(entry, registered):
    """Only a call proved later than the registration, or proved gone strictly before it, cannot have made it. A
    repeated or unknown call stands for no call, so no end excludes it: only its time can."""
    return (entry.called_at is not None and entry.called_at > registered
            or entry.call is not None and entry.gone_at is not None
            and (entry.gone_at < registered or entry.inclusive and entry.gone_at <= registered))


def watch_rival(inventory, call, registered, ended=frozenset()) -> bool:
    """Whether a watch call of INVENTORY other than CALL could have made the registration at REGISTERED. Every
    other call is a rival unless it is proved later than the registration or gone before it: an unacknowledged,
    undated, unknown or repeated call, one of an earlier launch still read running, and one that ended at or after
    the registration all count. No evidence excludes a call by what it does not show. The one proof from outside the
    record is ENDED, the calls whose saved watch the ship itself proves ended (claude_watch.ship_ended): none of
    those is a rival. Without it, the record alone rules."""
    return any((entry.call is None or entry.call != call) and entry.call not in ended
               and not _watch_excluded(entry, registered) for entry in inventory)


def watch_rivalled(inventory, called_at, registered, ended=frozenset()) -> bool:
    """The same rule for a consumer that knows the watch by its call time alone: exactly one call of INVENTORY at
    CALLED_AT, with no rival (watch_rival, ENDED included). A missing inventory, a shared call time or an unknown call
    proves nothing."""
    if inventory is None or called_at is None:
        return True
    own = [entry for entry in inventory if entry.called_at == called_at]
    return len(own) != 1 or own[0].call is None or watch_rival(inventory, own[0].call, registered, ended)


@dataclass
class MonitorStart:
    """A 2.1.331 root Monitor call and its one acknowledgement, which names only the task."""
    call: str
    row: str
    called_at: datetime
    task: str | None = None
    acknowledged_at: datetime | None = None
    prompt: str | None = None
    poisoned: bool = False
    stopped_at: datetime | None = None  # its one measured successful TaskStop (BackgroundBash.stop_linked_monitor)


MONITOR_ACK_KEYS = frozenset({'persistent', 'taskId', 'timeoutMs'})


class BackgroundBash:
    def __init__(self, record: Path | None = None, binding=UNBOUND):
        self.binding = binding  # the reading's admitted release (claude_eligibility), shared by every queue below
        self.watch_commands = ship_watch_commands(record)
        self.session = Path(record).stem if record is not None else None
        self.compact_at, self.compact_trigger, self.compact_version = None, None, None
        self.calls = {}
        self.ordinal = None  # the task ledger's ordinal of the row being read, set by the reader; None where none
        self.call_ordinals = {}  # call -> the ordinal of its row (the wall move's placement alone)
        self.bash_calls = []
        # Every exact inbox-watch call, (call, at) in file order, whatever became of it, and the result time of each
        # that ran in the foreground or failed to start: its process proved gone then (watch_inventory).
        self.watch_calls = []
        self.watch_gone = {}
        self.named_by_command = set()  # Bash calls with no description, named by their escaped command
        self.tasks = {}  # includes terminal identities so later duplicate carriers can be joined
        # A task's own native terminal chain, for the projected tool state alone (native_ended): bounded per call id
        # and per task id, never rows. Each holds a NativeSeen: a count (1, or 2 for more than one), the first row's
        # place, time, version and whether it was a dated root row of this session; and for a task id the calls
        # that named it, and for either the distinct notice texts (at most 2) and the last contrary row.
        self.native = {}
        self.attachment_ids = defaultdict(int)  # competing queued attachments, even with different text
        self.unread_kills = {}  # only exact first invalidations, never task settlement
        self.native_rows = 0
        self.carrier_of = None  # the task queue's lookup: the provisional carrier turn a row was written in
        self.call_carriers = {}
        self.task_calls = {}
        self.unknown_calls = set()
        self.unmeasured_monitors = set()  # Monitor calls read on a version where no Monitor form is measured
        self.unread_monitor_calls = []  # Monitor calls the reader met but never handed to this walk (out of turn)
        self.unread_calls = set()  # every call id met out of turn and never walked (unread_call)
        self.stop_holds = {}  # task -> why a linked Monitor's measured stop was not settled (UNREAD_MONITOR_CALL)
        self.unbound = False
        self.monitor_calls = set()
        self.stopped_monitors = set()
        self.monitor_tasks = {}  # a Monitor's task id, from its own result, to its call
        self.linked_monitors = {}  # 2.1.331 root Monitor calls, by call id: a MonitorStart, or None where unproved
        self.linked_monitor_tasks = {}  # their acknowledged task ids to the call; None where two claim one task
        self.stop_claims = {}  # TaskStop call -> (the linked Monitor owning its task at the call, whether it is dated)
        self.monitor_lineage = set()  # linked Monitor calls recorded before a later resume lineage
        # Notifications met before their call's own rows, by root call id, in file order. When the inbox watch
        # returns at once, Claude Code writes the notification's enqueue first. Each binds when its call's result
        # creates the task; one still waiting at the record's end leaves the record's tools unknown.
        self.early = {}
        self.version = None  # queue carriers inherit the nearest preceding explicit record version

    def observe_tools(self, row, at):
        """Retain native call/acknowledgement evidence during the input walk."""
        if row.get('isSidechain') or row.get('type') not in ('assistant', 'user'):
            return
        message = row.get('message')
        if not isinstance(message, dict) or not isinstance(message.get('content'), list):
            return
        linked = linked_root(row, self.session)
        for block in message['content']:
            if not isinstance(block, dict):
                continue
            if message.get('role') == 'assistant' and block.get('type') == 'tool_use':
                self.call(block.get('id'), block.get('name'), block.get('input'), at, row_version(row),
                          linked=linked, row_uuid=row.get('uuid'), dated=dated_row(at, row) is not None)
            if message.get('role') == 'user' and block.get('type') == 'tool_result':
                call = block.get('tool_use_id')
                if isinstance(call, str):
                    self.result(call, row, block, at, linked=linked)

    def _linked_rules(self, version):
        """Where the linked rules restrict a Bash or TaskStop row: LINKED_REMEASURED and the reading's admitted
        release, wherever any gate admits it."""
        return version in LINKED_REMEASURED or (version is not None and version == self.binding.version)

    def call(self, call, name, arguments, at, version, *, linked=True, row_uuid=None, dated=False):
        if name == 'Monitor' and version == LINKED_VERSION and isinstance(call, str) and call:
            if (linked and dated and native_task_id(call) and native_task_id(row_uuid)
                    and call not in self.linked_monitors and call not in self.calls and call not in self.tasks):
                self.linked_monitors[call] = MonitorStart(call, row_uuid, at)
            else:
                self.linked_monitors[call] = None  # a repeated, unlinked or undated call owns no event
            return
        if name == 'Monitor' and isinstance(call, str) and call and version in MONITOR_VERSIONS:
            self.monitor_calls.add(call)
            return
        if name == 'Monitor' and version not in MONITOR_MEASURED:
            self.unbound = True  # its task runs unseen: the tools stay unknown
            if isinstance(call, str) and call:
                self.unmeasured_monitors.add(call)
            return
        if name not in ('Bash', 'TaskStop'):
            return
        if self._linked_rules(version) and not linked:  # a restriction: it holds wherever the linked rules apply
            self.unbound = True
            return
        if not isinstance(call, str) or not call or not isinstance(arguments, dict):
            self.unbound = True
            return
        if call in self.calls or call in self.tasks:
            self.unknown_calls.add(call)
        wanted = arguments.get('run_in_background', False) if name == 'Bash' else arguments.get('task_id')
        command = arguments.get('command')
        watch = name == 'Bash' and isinstance(command, str) and command in self.watch_commands
        if name == 'Bash':
            self.bash_calls.append((call, at))
        if watch:
            self.watch_calls.append((call, at))
        description = arguments.get('description')
        if watch and version == LINKED_VERSION and 'description' not in arguments and command.startswith('/'):
            # Measured on 2.1.331: a shell called with no description is named by its own command, in the notice's
            # summary as everywhere else. Only the seat's own absolute watch command is read so; any other command,
            # the bare form and an empty or other description keep every rule they had.
            description = command
        elif (name == 'Bash' and not watch and version == LINKED_VERSION and 'description' not in arguments
              and (named := command_summary_name(command)) is not None):
            description = named  # read only in its completion notice (shell_notice_text)
            self.named_by_command.add(call)
        self.calls[call] = name, wanted, at, version, watch, linked, command, description, row_uuid
        self.call_ordinals[call] = self.ordinal
        if name == 'TaskStop' and isinstance(wanted, str) and wanted in self.linked_monitor_tasks:
            # The owner as the record stands at the stop's own call: a result can never lend it one acknowledged later.
            self.stop_claims[call] = self.monitor_owner(wanted, None), dated
        if self.carrier_of is not None and (carrier := self.carrier_of(row_uuid)) is not None:
            self.call_carriers[call] = carrier
        gate = 'watch' if watch else 'background-stop'
        if name == 'Bash' and (not isinstance(wanted, bool)
                               or wanted and version not in self.binding.versions(gate, BACKGROUND_CALL_VERSIONS)):
            self.unknown_calls.add(call)

    def result(self, call, entry, block, at, *, linked=True):
        if call in self.linked_monitors:
            self.monitor_result(self.linked_monitors[call], entry, block, at, linked)
            return
        if call in self.monitor_calls:
            result = entry.get('toolUseResult')
            task = result.get('taskId') if isinstance(result, dict) else None
            if (isinstance(task, str) and task and not block.get('is_error', False)
                    and literal(entry.get('version'), MONITOR_VERSIONS)):
                self.monitor_tasks.setdefault(task, call)
            return
        info = self.calls.pop(call, None)
        call_index = self.call_ordinals.pop(call, None)
        if info is None:
            return
        name, wanted, called_at, version, watch, own_call, command, description, call_row = info
        stop_claim = self.stop_claims.pop(call, None)
        result = entry.get('toolUseResult')
        allowed = BACKGROUND_CALL_VERSIONS if name == 'Bash' else STOP_VERSIONS
        gate = 'watch' if watch else 'background-stop'
        supported = version in self.binding.versions(gate, allowed) and entry.get('version') == version
        if self._linked_rules(version):
            supported = supported and linked
        if name == 'Bash':
            if (version in ERROR_VERSIONS and supported and wanted is True
                    and block.get('is_error') is True and isinstance(result, str)
                    and isinstance(block.get('content'), str)
                    and at is not None and called_at is not None and at >= called_at):
                self._watch_ended(call, watch, called_at, at)
                return  # the invocation failed; no background handle/task was created
            task = result.get('backgroundTaskId') if isinstance(result, dict) else None
            advertised = isinstance(result, dict) and 'backgroundTaskId' in result
            if not advertised and not wanted:
                self._watch_ended(call, watch, called_at, at)
                return  # ordinary foreground completion remains the ordinary reader's evidence
            timeout_ack = None
            if (version == LINKED_VERSION and self.session is not None and own_call and supported
                    and wanted is False and not watch and native_task_id(task)
                    and isinstance(command, str) and command
                    and called_at is not None and dated_row(at, entry) is not None and called_at < at):
                timeout_ack = self._named(call, bash_timeout_acknowledgement(entry, block, task, call_row,
                                                                             description))
            if (not supported or not isinstance(task, str) or not task or block.get('is_error', False)
                    or self._linked_rules(version) and (not native_task_id(task)
                                                         or wanted is not True and timeout_ack is None)
                    or at is None or called_at is None or at < called_at
                    or call in self.tasks or task in self.task_calls):
                self.unknown_calls.add(call)
                return
            origin = None
            if (watch and own_call and linked and wanted is True and native_task_id(call) and native_task_id(task)
                    and isinstance(description, str) and description
                    and (output := watch_output(block, task)) is not None):
                exact = (version in self.binding.versions('watch', WATCH_ARM_VERSIONS) and called_at < at
                         and bash_acknowledgement(entry, block, task, call, call_row, command, description) is not None)
                cwd = entry.get('cwd')
                origin = WatchOrigin(command, description, output, entry.get('promptId'), exact,
                                     cwd if isinstance(cwd, str) else None)
            ack = absorption_ack = None
            if (version in self.binding.versions('background-stop', BASH_NOTICE_VERSIONS)
                    and not watch and own_call and linked and called_at < at):
                ack = self._named(call, bash_acknowledgement(entry, block, task, call, call_row, command,
                                                             description))
                if ack is None and self.binding.measured('watch', version) == LINKED_VERSION:  # the absorbed forms
                    absorption_ack = self._named(call, bash_acknowledgement(
                        entry, block, task, call, call_row, command, description, with_cwd_hint=True))
            compacted_bash = None
            if (version == LINKED_VERSION and wanted is True and (acknowledged := ack or absorption_ack) is not None
                    and not acknowledged.named_by_command):
                compacted_bash = compacted_bash_fields(command, description)
            self.tasks[call] = Task(call, task, at, at, other_evidence_at=at, version=version, called_at=called_at,
                                    acknowledged_at=at, inbox_watch_started=called_at if watch else None,
                                    watch=origin, bash_ack=ack, absorption_ack=absorption_ack, timeout_ack=timeout_ack,
                                    carrier=self.call_carriers.get(call), compacted_bash=compacted_bash,
                                    call_index=call_index, ack_index=self.ordinal)
            self.task_calls[task] = call
            for early in self.early.pop(call, ()):
                self.notice(self.tasks[call], *early)
            return
        # A failed stop ends only the TaskStop invocation, never the Bash task.
        if block.get('is_error', False):
            return
        if (not supported or not isinstance(result, dict) or result.get('task_type') != 'local_bash'
                or not isinstance(result.get('message'), str)
                or not result['message'].startswith('Successfully stopped')
                or result.get('task_id') != wanted or at is None or called_at is None or at < called_at):
            self.unbound = True
            return
        if self.binding.measured('background-stop', version) == LINKED_VERSION and (
                not isinstance(wanted, str) or not wanted or re.fullmatch(
                rf'Successfully stopped task: {re.escape(wanted)} \(.+\)', result['message'], re.S) is None):
            self.unbound = True
            return
        linked_claim = isinstance(wanted, str) and wanted in self.linked_monitor_tasks
        if linked_claim and (wanted in self.task_calls or wanted in self.monitor_tasks):
            self.unbound = True  # a linked Monitor and a Bash task or a legacy Monitor claim one task: neither is settled
            return
        target = self.task_calls.get(wanted) if isinstance(wanted, str) else None
        if target is None:
            if wanted in self.monitor_tasks:
                self.stopped_monitors.add(wanted)
                return  # the known Monitor owns this local_bash success, never a Bash task
            if linked_claim and self.stop_linked_monitor(wanted, version, called_at, at, stop_claim,
                                                         dated_row(at, entry) is not None):
                return  # the one acknowledged linked Monitor owns this local_bash success, never a Bash task
            self.unbound = True
            return
        task = self.tasks[target]
        measured = (self.binding.measured('background-stop', version),
                    self.binding.measured('background-stop', task.version))
        if LINKED_VERSION in measured and (task.version != version or called_at < task.started):
            self.invalidate(task, 'unmeasured-or-conflicting-task-stop')
            return
        self.end(task, 'task-stop', at)

    def _watch_ended(self, call, watch, called_at, at):
        """A watch call whose own result ends it, in the foreground or as a failed start: gone by that result's time,
        where both times are read and in order."""
        if watch and at is not None and called_at is not None and at >= called_at:
            self.watch_gone[call] = at

    def watch_inventory(self, launched_at=None) -> tuple:
        """Every exact inbox-watch call of the record, in file order, each a WatchCall: what a registration's rivals
        are judged from (watch_rival). A call is proved gone by its own result (a foreground run or a failed start),
        by its task's own end, or by a relaunch the launch-scoped task states prove (task_states, for LAUNCHED_AT);
        nothing else proves it gone. A repeated or unknown call stands for no call at all."""
        states = {task.call: task for task in self.task_states(launched_at)}
        counts = Counter(call for call, _ in self.watch_calls)
        found = []
        for call, at in self.watch_calls:
            known = counts[call] == 1 and call not in self.unknown_calls
            gone = self._watch_gone_at(call, states.get(call), launched_at) if known else None
            found.append(WatchCall(call if known else None, at, *(gone or (None, False))))
        return tuple(found)

    def _watch_gone_at(self, call, task, launched_at):
        if call in self.watch_gone:
            return self.watch_gone[call], False
        if task is None or task.undated_evidence:
            return None  # unacknowledged, or a row about it that may be from any time
        if task.phase == 'ended' and not task.invalid:
            return task.latest, False
        if task.phase in ('ended-by-relaunch', 'ended-by-relaunch-after-unreadable-evidence'):
            if launched_at is not None and task.called_at is not None and task.called_at < launched_at:
                return launched_at, True  # gone before this launch began: proved only as at or before it
            if task.phase == 'ended-by-relaunch' and not task.invalid:
                return task.latest, False
        return None

    def monitor_result(self, start, entry, block, at, linked):
        """The measured acknowledgement: exactly persistent, taskId and timeoutMs, linked to the call's own row."""
        result = entry.get('toolUseResult')
        if start is None:
            return
        if (start.task is not None or not linked or entry.get('version') != LINKED_VERSION
                or dated_row(at, entry) is None or not start.called_at < at
                or entry.get('parentUuid') != start.row or entry.get('sourceToolAssistantUUID') != start.row
                or not native_task_id(entry.get('promptId')) or block.get('is_error', False) is not False
                or not isinstance(result, dict) or result.keys() != MONITOR_ACK_KEYS
                or type(result['persistent']) is not bool or type(result['timeoutMs']) is not int
                or not native_task_id(result['taskId'])):
            start.poisoned = True
            return
        start.task, start.acknowledged_at, start.prompt = result['taskId'], at, entry['promptId']
        if start.task in self.linked_monitor_tasks:
            self.linked_monitor_tasks[start.task] = None  # two calls claim one task: neither owns its event
        else:
            self.linked_monitor_tasks[start.task] = start.call

    def unread_call(self, call, name) -> None:
        """A tool call the reader met in the record but never handed to this walk (out of turn): only a Monitor's is
        kept, since it may own a task this walk cannot see, so no linked stop may settle while it stands."""
        if isinstance(call, str):
            self.unread_calls.add(call)  # never the walk's, but still the record's: a child's proof of it holds
        if name == 'Monitor':
            self.unread_monitor_calls.append(call)

    def stop_linked_monitor(self, task, version, called_at, at, claim, dated_result) -> bool:
        """Settle the one acknowledged linked Monitor that a measured successful TaskStop names, as the 2.1.317 path
        settles its own Monitor: measured on literal 2.1.331 alone (the stop, its result and the Monitor's call in the
        one recorded sequence), after every check of the stop above has passed. The owner is monitor_owner's alone,
        so two claims, a poisoned or unacknowledged start, and a task that is also a Bash task or a legacy Monitor's
        never settle. CLAIM is (the owner at the stop's own call, whether that call row is dated): the same owner must
        already stand, acknowledged, when the stop is called in file order and still be the unique one at its result,
        and both stop rows must carry an explicit offset (DATED_RESULT for the result), never a time read as UTC. The
        stop comes strictly after the acknowledgement, within one resume lineage, and only once: a second stop of the
        same task holds. Only that Monitor's stopped_at is set; nothing else changes. Where the record holds a Monitor
        call this walk did not read (unread_call), that call may own the task, so nothing is settled and the hold says
        why (stop_holds): the stop then leaves the walk unbound, as every unsettled stop does."""
        if version != LINKED_VERSION or self.binding.measured('background-stop', version) != LINKED_VERSION:
            return False
        if self.unread_monitor_calls:
            self.stop_holds[task] = UNREAD_MONITOR_CALL
            return False
        start = self.monitor_owner(task, None)
        if (start is None or claim is None or claim[0] is not start or claim[1] is not True or dated_result is not True
                or start.stopped_at is not None or start.call in self.monitor_lineage
                or called_at is None or at is None or not start.acknowledged_at < called_at <= at):
            return False
        start.stopped_at = at
        return True

    def monitor_owner(self, task, call):
        """The one acknowledged linked Monitor that owns this event's task; the terminal envelope names its call."""
        owner = self.linked_monitor_tasks.get(task)
        start = self.linked_monitors.get(owner) if owner is not None else None
        if (start is None or start.poisoned or start.task != task or start.acknowledged_at is None
                or call is not None and call != start.call
                or task in self.task_calls or task in self.monitor_tasks):
            return None
        return start

    def held_notice(self, text):
        """A notice the queue could not take: a tracked Bash task it names by either identity stays unknown, as an
        unparsed notice leaves it, even once the notice's own consumption is proved."""
        for identity in identities(text):
            target = identity if identity in self.tasks else self.task_calls.get(identity)
            if target is not None and self.tasks[target].phase != 'ended':
                self.invalidate(self.tasks[target], 'held-task-notification')

    def delivered_to_child(self, notice, at, compacted_at, version=LINKED_VERSION):
        # Only the child projection can bind a delivered_to_agent carrier to its own Bash start. ``version`` is the
        # carrier's own: LINKED_VERSION, or the reading's admitted release where the child gate admits it.
        self.early.setdefault(notice.call, []).append((notice.task, 'completed', None, at,
                                                       version, CHILD_COMPLETION, compacted_at))

    def owns_notice(self, task, pending, acknowledgement, versions=(LINKED_VERSION,)):
        return (task is not None and acknowledgement is not None and task.version in versions
                and task.task == pending.notice.task and acknowledgement.output == pending.notice.output
                and task.phase == 'pending' and not task.invalid and not task.undated_evidence
                and task.call not in self.unknown_calls and task.called_at is not None
                and task.latest <= pending.at)

    def owns_completion(self, task, pending, acknowledgement, versions=(LINKED_VERSION,)):
        return (self.owns_notice(task, pending, acknowledgement, versions)
                and pending.text == shell_notice_text(task, 'completed', acknowledgement))

    @staticmethod
    def failed_ack(task):
        """The acknowledgement a failed notice is checked against: a timed-out call's, as measured before, else an
        explicit background call's own measured acknowledgement (2.1.331). Never an absorbed or a watch's one."""
        return task.timeout_ack if task.timeout_ack is not None else task.bash_ack

    def dequeued_failed_ack(self, task, pending):
        """failed_ack, else, measured on 2.1.331 alone (one witness), an explicit background call's cwd-hint
        acknowledgement: for the dequeued failed callback alone (failed_notice_task), which then also proves its head
        carrier and its whole consumption (TaskNoticeQueue.notice_callback and advance_callback). failed_ack itself and
        its other readers are unchanged."""
        ack = self.failed_ack(task)
        hinted = task.absorption_ack
        if (ack is None and hinted is not None and not hinted.named_by_command and task.carrier is None
                and task.version == LINKED_VERSION and pending.version == LINKED_VERSION):
            return hinted
        return ack

    def failed_notice_task(self, pending):
        """The task of a dequeued failed notice, on its acknowledgement (dequeued_failed_ack). The dequeued failed
        callback is its only reader."""
        task = self.tasks.get(pending.notice.call)
        ack = self.dequeued_failed_ack(task, pending) if task is not None else None
        if (ack is None or not self.owns_notice(task, pending, ack)
                or ack.named_by_command):  # its failed form is not measured
            return None
        summary = FAILED_BASH.fullmatch(pending.text.partition('<summary>')[2].partition('</summary>')[0])
        if summary is not None and summary[1] == ack.description:
            expected = shell_notice_text(task, 'failed', ack, exit_code=summary[2])
            return task if pending.text == expected else None

    def reaped_notice_task(self, pending):
        """The task of a pending 2.1.331 memory-pressure kill, or None. The notice must be, byte for byte, the one
        reaped_notice_text builds from the task's own measured acknowledgement: the seat's own watch on its exact
        arm, or an explicit background call's acknowledgement, plain or with its cwd hint; never a timed-out call's or
        one named by its command. The task is the literal 2.1.331 root call that one result named, still pending and
        valid, called, acknowledged and then killed in that order of time (owns_notice). Its reader is
        TaskNoticeQueue.reaped_carrier alone."""
        task = self.tasks.get(pending.notice.call)
        if task is None:
            return None
        if task.watch is not None:
            acknowledgement = task.watch if task.watch.exact_acknowledgement else None
        else:
            acknowledgement = task.bash_ack or task.absorption_ack
        if (acknowledgement is None or task.timeout_ack is not None
                or getattr(acknowledgement, 'named_by_command', False)
                or not literal(task.version, (REAPED_LINKED_VERSION,)) or pending.version != task.version
                or self.task_calls.get(task.task) != task.call
                or not self.owns_notice(task, pending, acknowledgement, (REAPED_LINKED_VERSION,))
                or not task.called_at < task.acknowledged_at < pending.at
                or pending.text != reaped_notice_text(task, acknowledgement)):
            return None
        return task

    def _named(self, call, acknowledgement):
        if acknowledgement is None or call not in self.named_by_command:
            return acknowledgement
        return replace(acknowledgement, named_by_command=True)

    def plain_no_matches(self, pending, *, own_head):
        """Measured on 2.1.331 alone (one witness): the plain described acknowledgement's no-matches completion, at
        the head dequeue's own carrier, on a call made outside any provisional carrier turn. Never on another release,
        never by the binding's admitted one. Its queue settles it only once that slot's whole consumption is proved
        (TaskNoticeQueue.rests_on_own_slot)."""
        task = self.tasks.get(pending.notice.call)
        if task is None:
            return False
        acknowledgement = task.watch or task.bash_ack or task.absorption_ack or task.timeout_ack
        return (acknowledgement is not None and own_head and acknowledgement is task.bash_ack
                and not acknowledgement.named_by_command and task.carrier is None
                and task.version == LINKED_VERSION and pending.version == LINKED_VERSION
                and self.owns_notice(task, pending, acknowledgement)
                and pending.text == shell_notice_text(task, 'completed', acknowledgement, disposition=NO_MATCHES))

    def complete_dequeued_notice(self, pending, *, own_head):
        task = self.tasks.get(pending.notice.call)
        if task is None:
            return False
        acknowledgement = task.watch or task.bash_ack or task.absorption_ack or task.timeout_ack
        # Dequeued at its turn's end, the one form measured again on a later release, on its notice's own version.
        no_matches = (acknowledgement is not None and
                      (acknowledgement is task.timeout_ack or own_head and acknowledgement is task.absorption_ack)
                      and not acknowledgement.named_by_command and task.version == LINKED_VERSION
                      and self.owns_notice(task, pending, acknowledgement, DEQUEUE_VERSIONS)
                      and pending.text == shell_notice_text(task, 'completed', acknowledgement,
                                                            disposition=NO_MATCHES))
        if (task.version != (pending.version or task.version)
                or not (no_matches or self.plain_no_matches(pending, own_head=own_head)
                        or self.owns_completion(task, pending, acknowledgement,
                                                self.binding.versions('watch', DEQUEUE_VERSIONS)))):
            return False
        self.end(task, 'completed', pending.at)
        return True

    def invalidate(self, task, reason):
        if task.version == GROUPED_VERSION and task.call in self.unread_kills:
            # Only the aggregate enqueue and its carrier may add doubt to this kill.
            kill, later = self.unread_kills[task.call]
            if reason in ('unparsed-task-notification', 'held-task-notification') and len(later) < 2:
                self.unread_kills[task.call] = kill, (*later, (reason, self.ordinal))
            else:
                self.unread_kills.pop(task.call)
        task.phase, task.invalid = 'unknown', True
        if reason not in task.evidence_errors:
            task.evidence_errors += (reason,)

    @staticmethod
    def seen(task, at):
        """Evidence about a task: a dated row is read at its time; an undated one may be from after any launch."""
        if at is None:
            task.undated_evidence = True
        else:
            task.other_evidence_at = max(at, task.other_evidence_at)

    def end(self, task, status, at):
        self.seen(task, at)
        before_ack = (at is not None and task.phase == 'pending' and status in TERMINAL
                      and not task.running_seen and task.latest == task.acknowledged_at
                      and task.called_at is not None and at >= task.called_at)
        if at is None or at < task.latest and not before_ack or task.invalid:
            self.invalidate(task, 'terminal-time-or-status-conflict')
        elif task.phase == 'ended-by-relaunch' or task.phase == 'ended' and task.terminal != status:
            self.invalidate(task, 'terminal-time-or-status-conflict')
        elif task.phase != 'ended':
            task.phase, task.terminal, task.latest = 'ended', status, at
        # Matching duplicate carriers keep the first terminal time.

    def observe(self, entry, at):
        """Native carriers only. Wire request copies and sidechain rows never enter this path."""
        if 'isSidechain' in entry and entry['isSidechain'] is not False:
            self.unbound = True
            return
        kind = entry.get('type')
        if 'version' in entry:
            self.version = row_version(entry)
        version = self.version if kind == 'queue-operation' else row_version(entry)
        if kind == 'system' and entry.get('subtype') == 'compact_boundary':
            metadata = entry.get('compactMetadata')
            # Measured on 2.1.331: the same running attachment follows a manual and an automatic boundary alike.
            trigger = metadata.get('trigger') if isinstance(metadata, dict) else None
            manual = self.binding.versions('manual-compact', MANUAL_COMPACT_VERSIONS)
            restoring = ((version == LINKED_VERSION or version in manual and trigger == 'manual')
                         and linked_root(entry, self.session) and trigger in ('manual', 'auto'))
            self.compact_at, self.compact_trigger = (at, trigger) if restoring else (None, None)
            self.compact_version = version if restoring and dated_row(at, entry) is not None else None
        elif self.compact_at is not None and kind in ('assistant', 'user'):
            message = entry.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            # The summary follows either boundary; the /compact command's own rows follow only the manual one.
            manual = self.binding.versions('manual-compact', MANUAL_COMPACT_VERSIONS)
            local_compact = (kind == 'user' and version in manual and linked_root(entry, self.session)
                             and (entry.get('isCompactSummary') is True or self.compact_trigger == 'manual'
                                  and isinstance(content, str)
                                  and content.startswith(('<local-command-caveat>', '<command-name>/compact</command-name>',
                                                          '<local-command-stdout>'))))
            if not local_compact:
                self.compact_at, self.compact_trigger, self.compact_version = None, None, None
        text, notice, carrier = None, False, None
        if kind == 'queue-operation' and entry.get('operation') in ('enqueue', 'remove'):
            carrier = ('queue-operation', entry['operation'])
            text = entry.get('content')
            notice = isinstance(text, str) and text.lstrip().startswith('<task-notification>')
        elif kind == 'user' and isinstance(entry.get('origin'), dict) and entry['origin'].get('kind') == 'task-notification':
            carrier = ('user', 'task-notification')
            text = entry.get('message', {}).get('content')
            notice = True
        elif kind == 'attachment' and isinstance(entry.get('attachment'), dict):
            attachment = entry['attachment']
            if attachment.get('type') == 'task_status' and attachment.get('taskType') == 'local_bash':
                self.running(attachment, at, version, root=linked_root(entry, self.session))
                return
            if attachment.get('type') == 'queued_command' and attachment.get('commandMode') == 'task-notification':
                carrier = ('attachment', 'queued_command')
                origin = attachment.get('origin')
                notice = isinstance(origin, dict) and origin.get('kind') == 'task-notification'
                text = attachment.get('prompt')
                if not notice:
                    self.unbound = True
        if not notice:
            return
        fields = notification(text)
        if fields is None:
            self.unparsed(text, version, at)
            return
        call, identity, status, note = fields
        task = self.tasks.get(call)
        if task is None:
            # Held until this root call's own result arrives later in the file. A subagent file's call never
            # arrives here, so a main-file notification still cannot establish a start it owns.
            self.early.setdefault(call, []).append((identity, status, note, at, version, carrier))
            return
        exact = (version == task.version == GROUPED_VERSION and status == 'killed' and note is None
                 and carrier == ('queue-operation', 'enqueue') and self.ordinal is not None
                 and task.phase == 'pending' and not task.invalid and task.task == identity
                 and at is not None and task.latest <= at and text == GroupedRestart._killed_text(task))
        self.notice(task, identity, status, note, at, version, carrier)
        if exact and task.invalid:
            self.unread_kills[call] = self.ordinal, ()

    NATIVE_HELD = frozenset({'held-task-notification'})  # the one invalidity a native terminal proof may look past

    def _native(self, kind, key):
        return self.native.setdefault((kind, key), NativeSeen())

    def native_row(self, entry, at):
        """Every complete row, once and in order, from the reader's take(), before the task queue or any other reader
        takes it. Only what native_ended needs is kept, as bounded counts and places, and nothing is changed but
        this evidence: a root call, its result, a task id's own mappings, every notice on any carrier, and every
        later row about the task (a running status or a stop) that could contradict its callback."""
        self.native_rows += 1
        place, kind = self.native_rows, entry.get('type')
        root = (entry.get('isSidechain', False) is False and linked_root(entry, self.session)
                and dated_row(at, entry) is not None and isinstance(entry.get('version'), str))
        version = entry.get('version') if isinstance(entry.get('version'), str) else None
        message = entry.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if kind == 'assistant' and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'tool_use' and isinstance(block.get('id'), str):
                    self._native('call', block['id']).add(place, at, version, root)
                    arguments = block.get('input')
                    if block.get('name') == 'TaskStop' and isinstance(arguments, dict) \
                            and isinstance(arguments.get('task_id'), str):
                        self._native('task', arguments['task_id']).contrary = place  # a stop asked of it
            return
        if kind == 'user' and isinstance(content, list):
            result = entry.get('toolUseResult')
            task = result.get('backgroundTaskId') if isinstance(result, dict) else None
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'tool_result' \
                        and isinstance(block.get('tool_use_id'), str):
                    seen = self._native('ack', block['tool_use_id'])
                    seen.add(place, at, version, root)
                    seen.name(task if isinstance(task, str) else None)
                    if isinstance(task, str):
                        self._native('task', task).name(block['tool_use_id'])
            return
        if kind == 'attachment' and isinstance(entry.get('attachment'), dict):
            attachment = entry['attachment']
            if attachment.get('type') == 'task_status' and isinstance(attachment.get('taskId'), str):
                self._native('task', attachment['taskId']).contrary = place  # it was seen running, or otherwise
                return
            if attachment.get('type') != 'queued_command':
                return
            for key in ('source_uuid', 'delivery_id'):
                identity = attachment.get(key)
                if native_task_id(identity):
                    self.attachment_ids[identity] += 1
            text, callback = attachment.get('prompt'), False
        elif kind == 'queue-operation' and entry.get('operation') in ('enqueue', 'remove'):
            text, callback = entry.get('content'), False
        elif kind == 'user' and isinstance(entry.get('origin'), dict) \
                and entry['origin'].get('kind') == 'task-notification':
            text, callback = content, True
        else:
            return
        if not isinstance(text, str) or '<task-notification>' not in text:
            return
        fields = notification(text)
        if fields is None:
            for identity in identities(text):  # an unparsed notice naming either id: never a native end
                self._native('call', identity).void = self._native('task', identity).void = True
            return
        call, identity, _, _ = fields
        for seen in (self._native('call', call), self._native('task', identity)):
            seen.text(text)
            if callback:
                seen.callback(place, at, version, root, text)
        self._native('task', identity).name(call)

    def native_linked_form(self, task, text):
        """On the linked releases, the callback forms the task queue itself proves, by their exact text alone, on an
        exact acknowledgement: the completion it measures, the timed-out task's 'no matches' completion, and that
        task's failure. Its status, or None. Never killed or stopped, never a watch whose arm was not exact."""
        ack = task.watch or task.bash_ack or task.absorption_ack or task.timeout_ack
        if ack is None or ack is task.watch and not task.watch.exact_acknowledgement or not isinstance(text, str):
            return None
        if text == shell_notice_text(task, 'completed', ack):
            return 'completed'
        if ack is task.timeout_ack and not ack.named_by_command and task.version == LINKED_VERSION:
            if text == shell_notice_text(task, 'completed', ack, disposition=NO_MATCHES):
                return 'completed'
            summary = FAILED_BASH.fullmatch(text.partition('<summary>')[2].partition('</summary>')[0])
            if (summary is not None and summary[1] == ack.description
                    and text == shell_notice_text(task, 'failed', ack, exit_code=summary[2])):
                return 'failed'
        return None

    def absorbed_owner(self, task, slot):
        """Only the plain described Bash of the earlier turn, never a watch or a provisional owner.
        The three identical notices must be the enqueue, removal and attachment the ledger linked.
        Keep the original invalidations. A later duplicate or contrary observation revokes the projection.
        """
        ack = task.bash_ack
        if (task.version != LINKED_VERSION or ack is None or ack.named_by_command or not ack.prompt
                or task.watch is not None or task.carrier is not None or task.call in self.unknown_calls
                or task.phase != 'unknown' or task.terminal is not None or task.undated_evidence
                or task.running_seen or task.resume_stopped_at is not None or task.latest != task.acknowledged_at
                or task.other_evidence_at != slot.moved_at
                or set(task.evidence_errors) != self.NATIVE_HELD | {'unmeasured-or-conflicting-task-notification'}
                or any(self.attachment_ids.get(identity) != 1 for identity in slot.removal)
                or shell_notice_text(task, 'completed', ack) != slot.text):
            return False
        call = self.native.get(('call', task.call))
        result = self.native.get(('ack', task.call))
        named = self.native.get(('task', task.task))
        return (call is not None and result is not None and named is not None
                and call.root and result.root and call.version == result.version == LINKED_VERSION
                and call.count == result.count == 1 and result.names == {task.task} and named.names == {task.call}
                and call.place == task.call_index and result.place == task.ack_index
                and call.place < result.place < slot.index and call.at == task.called_at
                and result.at == task.acknowledged_at and call.at < result.at < slot.at
                and named.contrary is None and not call.void and not named.void
                and call.notices == named.notices == 3 and call.texts == named.texts == {slot.text}
                and not any(other is not task and source is not None and source.output == ack.output
                            for other in self.tasks.values()
                            for source in (other.watch, other.bash_ack, other.absorption_ack, other.timeout_ack)))

    def native_ended(self, task) -> bool:
        """'ended-native', for the projected tool state alone. The chain is exact and unique: one dated root call,
        one dated root result of it naming this task, one dated root callback in a measured form on that same
        explicit version, in that row order and time order; no other call, result or callback for either id, before
        or after; one notice text for each; no running status, stop or other row about it after the callback, nor
        any evidence after its time; and nothing against the task but the queue's hold. The task itself is never
        changed, it settles no queue item and no watch, and it says nothing of a process exit."""
        call, identity = str(task.call), task.task
        calls, acks = self.native.get(('call', call)), self.native.get(('ack', call))
        own, named = self.native.get(('call', call)), self.native.get(('task', identity))
        if calls is None or acks is None or named is None or own is None:
            return False
        version = task.version
        if (calls.count != 1 or acks.count != 1 or own.callbacks != 1 or named.callbacks != 1
                or calls.void or own.void or named.void or len(own.texts) != 1 or len(named.texts) != 1
                or acks.names != {identity} or named.names != {call} or self.task_calls.get(identity) != call
                or not (calls.root and acks.root and own.callback_root)
                or not (calls.version == acks.version == own.callback_version == version)
                or version not in self.binding.versions('watch', DEQUEUE_VERSIONS)
                or LINKED_VERSION != self.binding.measured('background-stop', version)
                or not (calls.place < acks.place < own.callback_place)
                or not (calls.at < acks.at <= own.callback_at)
                or named.contrary is not None and named.contrary > own.callback_place):
            return False
        status = self.native_linked_form(task, own.callback_text)
        at = own.callback_at
        return (status is not None and status in TERMINAL and task.phase == 'unknown'
                and set(task.evidence_errors) == self.NATIVE_HELD and task.call not in self.unknown_calls
                and task.call not in self.early and not task.undated_evidence and task.resume_stopped_at is None
                and task.called_at == calls.at and task.acknowledged_at == acks.at and task.latest <= at
                and (task.other_evidence_at is None or task.other_evidence_at <= at))

    def unparsed(self, text, version, at=None):
        """A notice the Bash reading cannot parse holds only itself, never the record's tool state.

        The Monitor tool's measured event notice, bound to a Monitor call by its tool-use-id or its task id, is that
        tool's own and no Bash evidence. Any other, an Agent's, a SendMessage's, a Workflow's or one not measured,
        ends nothing: a tracked Bash task it names by either identity becomes unknown, and one it does not name is
        unchanged, so an unread notice can never end a Bash task, only leave it pending or unknown. The row is still
        evidence at its time, and a row with none may be from after a launch: either holds the task past a relaunch.
        """
        event = monitor_event(text) if version in MONITOR_VERSIONS else None
        if event is not None:
            call, task, _ = event
            owner = self.monitor_tasks.get(task)
            if call in self.monitor_calls and owner in (None, call) or call is None and owner is not None:
                return  # the Monitor's own notice
        for identity in identities(text):
            target = identity if identity in self.tasks else self.task_calls.get(identity)
            if target is not None:
                self.seen(self.tasks[target], at)
                self.invalidate(self.tasks[target], 'unparsed-task-notification')

    def notice(self, task, identity, status, note, at, version, carrier, compacted_at=None):
        resumed = (status == 'stopped' and note in RESUME_NOTES
                   and version in RESUME_VERSIONS.get(carrier, ()))
        gate = 'child' if carrier == CHILD_COMPLETION else 'background-stop'  # only the child's carrier is linked
        supported = (task.task == identity and version in self.binding.versions(gate, NOTICE_VERSIONS.get(carrier, ()))
                     and at is not None and task.called_at is not None and at >= task.called_at)
        linked = self.binding.measured(gate, version), self.binding.measured(gate, task.version)
        if LINKED_VERSION in linked:
            supported = (supported and version == task.version and linked[0] == LINKED_VERSION
                         and at >= task.acknowledged_at
                         and (compacted_at is None or task.called_at > compacted_at))
        terminal = (status in TERMINAL and (note is None or (
                    status == 'killed' and note == REAPED and version in REAPED_VERSIONS.get(carrier, ()))))
        if supported and terminal and task.phase == 'ended' and not task.invalid and task.terminal == status:
            # A later native carrier can retain a timestamp earlier than the enqueue's.
            # Once its measured identity, status and start bound agree, it is only a copy.
            return
        if at is None or not resumed:
            self.seen(task, at)
        if not supported:
            self.invalidate(task, 'unmeasured-or-conflicting-task-notification')
        elif terminal:
            self.end(task, status, at)
        else:
            # In particular, resume's stopped+note never says the old command ended: it found no completion record
            # and says the command may have been running when the previous process exited.
            task.phase = 'unknown'
            task.latest = max(at, task.latest)
            if resumed:
                task.resume_stopped_at = max(at, task.resume_stopped_at or at)

    def running(self, attachment, at, version, *, root=False):
        identity = attachment.get('taskId')
        target = self.task_calls.get(identity) if isinstance(identity, str) else None
        if target is None:
            self.unbound = True
            return
        task = self.tasks[target]
        task.running_seen = True
        self.seen(task, at)
        supported = version in STATUS_VERSIONS or (
            version in self.binding.versions('watch', MANUAL_COMPACT_VERSIONS) and version == task.version and root
            and (self.restored_watch(task, attachment) or self.restored_bash(task, attachment, at)))
        if (not supported or attachment.get('status') != 'running' or at is None
                or at < task.latest or task.phase in ('ended', 'ended-by-relaunch') or task.invalid):
            self.invalidate(task, 'unmeasured-or-conflicting-task-status')
        else:
            task.phase, task.latest = 'pending', at

    def restored_watch(self, task, attachment):
        """The running attachment after a manual or automatic compaction preserves one already acknowledged root
        watch."""
        watch = task.watch
        # On a release measured again, only after the manual boundary measured there; the automatic one stays on
        # LINKED_VERSION alone.
        measured = task.version == LINKED_VERSION or (
            task.version in self.binding.versions('watch', MANUAL_COMPACT_VERSIONS)
            and self.compact_trigger == 'manual')
        return (measured and task.phase == 'pending' and watch is not None
                and self.compact_at is not None and task.acknowledged_at < self.compact_at
                and attachment.keys() == RUNNING_BASH_FIELDS
                and attachment['deltaSummary'] is None and attachment['outputFilePath'] == watch.output
                and attachment['description'] == watch.description
                and attachment['shell'] == {'kind': 'bash', 'command': watch.command, 'toolUseId': task.call})

    def restored_bash(self, task, attachment, at):
        """A manual 2.1.331 compaction can retain one already acknowledged ordinary background task."""
        ack = task.bash_ack or task.absorption_ack
        # The boundary precedes the attachment in the record, even when the attachment's clock time is earlier.
        if (self.compact_trigger != 'manual' or self.compact_version != LINKED_VERSION
                or task.version != LINKED_VERSION or task.phase != 'pending' or task.watch is not None
                or task.compacted_bash is None or ack is None or task.call in self.unknown_calls
                or task.undated_evidence or at is None or at.utcoffset() is None
                or task.acknowledged_at >= self.compact_at):
            return False
        command, description = task.compacted_bash
        return (attachment.keys() == RUNNING_BASH_FIELDS and attachment['deltaSummary'] is None
                and attachment['outputFilePath'] == ack.output and attachment['description'] == description
                and attachment['shell'] == {'kind': 'bash', 'command': command, 'toolUseId': task.call})

    def task_states(self, launched_at=None):
        """Launch-scoped death is its own state, without changing native completion evidence."""
        for task in self.tasks.values():
            if (launched_at is not None and task.kind == 'Bash' and task.version in EXIT_VERSIONS
                    and task.invalid and task.called_at is not None and task.called_at < launched_at
                    and not task.undated_evidence
                    and task.other_evidence_at is not None and task.other_evidence_at < launched_at):
                yield replace(task, phase='ended-by-relaunch-after-unreadable-evidence', terminal=None)
                continue
            measured = task.phase == 'pending' or (task.resume_stopped_at is not None
                                                  and task.latest == task.resume_stopped_at)
            if (launched_at is not None and task.kind == 'Bash' and task.version in EXIT_VERSIONS and measured
                    and not task.invalid and task.phase not in ('ended', 'ended-by-relaunch')
                    and task.started < launched_at
                    and (task.latest < launched_at or task.resume_stopped_at is not None
                         and launched_at <= task.resume_stopped_at)
                    and not task.undated_evidence
                    and task.other_evidence_at is not None and task.other_evidence_at < launched_at):
                yield replace(task, phase='ended-by-relaunch', terminal=None)
            else:
                yield task

    def watch_acknowledgement(self, launched_at, registered, previous, ended=frozenset()):
        if not launched_at <= registered or self.unbound:
            return None
        calls = [(call, at) for call, at in self.bash_calls if at is None or at <= registered]
        if not calls or any(at is None for _, at in calls):
            return None
        call, at = max(calls, key=lambda item: item[1])
        task = self.tasks.get(call)
        if (task is None or task.invalid or task.undated_evidence or call in self.unknown_calls
                or task.watch is None or not task.watch.exact_acknowledgement or task.phase != 'pending'
                or not launched_at <= at == task.called_at <= registered
                or sum(when == at for _, when in calls) != 1
                or not watch_registration_order(launched_at, at, registered, task.acknowledged_at, previous)
                # Another watch call that could own the registration leaves it unbound: never the latest by time
                # alone, and never an earlier call in its place.
                or watch_rival(self.watch_inventory(launched_at), call, registered, ended)):
            return None
        return dict(call=call, task=task.task, called_at=at.isoformat(),
                    acknowledged_at=task.acknowledged_at.isoformat())

    def state(self, state, *, launched_at=None, settled_watches=(), native=False):
        # A separate admission view; the cached native tasks and their completion state stay unchanged. Only the
        # reader's final tool projection asks for native: every other use reads as before ('ended-native').
        active = [task for task in self.task_states(launched_at)
                  if task.call not in settled_watches
                  and task.phase not in ('ended', 'ended-by-relaunch', 'ended-by-relaunch-after-unreadable-evidence')
                  and not (native and self.native_ended(task))]
        unknown = (self.unbound or self.early or self.unknown_calls
                   or any(task.phase == 'unknown' for task in active))
        return replace(state,
                       pending_tools=None if state.pending_tools is None or unknown else
                       state.pending_tools + tuple('Bash' for task in active),
                       active_tools=state.active_tools + tuple(
                           ActiveTool('Bash', task.started, task.inbox_watch_started) for task in active))


QUEUE_KEYS = frozenset({'type', 'operation', 'timestamp', 'sessionId'})
SAME_VERSION_RESUME_KEYS = frozenset({
    'type', 'isSidechain', 'version', 'sessionId', 'timestamp', 'uuid', 'parentUuid', 'promptId',
    'message', 'origin', 'promptSource', 'queueSkipAttachments', 'queueTranscriptOnly',
    'entrypoint', 'userType', 'permissionMode', 'cwd', 'gitBranch',
})
REMOTE_RESUME_KEYS = SAME_VERSION_RESUME_KEYS | {'rowSource', 'dataFlowOn'}
BRIDGE_KEYS = frozenset({'type', 'sessionId', 'bridgeSessionId', 'lastSequenceNum',
                         'ownerAccountUuid', 'ownerOrganizationUuid'})
BRIDGE_STATUS_TEXT = '/remote-control is active · Continue here, on your phone, or at '
BRIDGE_EVENT_ID = re.compile(r'event_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')
COST_STATE_KEYS = frozenset({'type', 'sessionId', 'totalCostUSD', 'totalAPIDuration',
                             'totalAPIDurationWithoutRetries', 'totalToolDuration', 'totalLinesAdded',
                             'totalLinesRemoved', 'totalDuration', 'startTime', 'modelUsage', 'hasUnknownModelCost'})
RESUME_SUMMARY = "Background shell command didn't finish before the previous session ended"
RESUME_WATCH_NOTE = RESUME_STOPPED + ' Check the output file for partial results before assuming it completed.'


def bridge_pointer(row):
    return (row.keys() == BRIDGE_KEYS and row['type'] == 'bridge-session'
            and type(row['lastSequenceNum']) is int and row['lastSequenceNum'] == 0
            and all(isinstance(row[key], str) and row[key]
                    for key in ('bridgeSessionId', 'ownerAccountUuid', 'ownerOrganizationUuid')))


# The session's metadata run as measured within turns on 2.1.331, in its order; its last row is the bridge pointer.
METADATA_RUN = ('last-prompt', 'custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner', 'atis-latch')
# Each run row's own fields beside its type and session, as measured between a bridged 2.1.331 seat's last-prompt and
# cost-state before qd restarted it (RESTART_RUN): a non-empty string each, but the latch's, which is empty.
RESTART_RUN_FIELDS = (('custom-title', ('customTitle',)), ('agent-name', ('agentName',)), ('mode', ('mode',)),
                      ('permission-mode', ('permissionMode',)), ('session-owner', ('accountUuid', 'organizationUuid')),
                      ('atis-latch', ('atis',)))


_SHORT_END_358 = ('last-prompt', ROUTE_KIND, ROUTE_KIND)
_END_FORMS_358 = ((*METADATA_RUN, ROUTE_KIND, ROUTE_KIND), _SHORT_END_358, (*_SHORT_END_358, 'cost-state'))


def _end_358(tail, line, row, session):
    """Only consecutive rows of the two measured endings. History feeds every row in order with line zero."""
    if row.get('sessionId') != session:
        return None
    kind = row.get('type')
    if (kind == 'system' and row.get('subtype') == 'turn_duration' and row.get('version') == ORDINARY_358
            and row.get('isSidechain') is False and 'queueTranscriptOnly' not in row
            and when(row.get('timestamp')) is not None):
        leaf = _id_digest(row.get('uuid'))
        return (line, leaf, ()) if leaf else None
    if tail is None:
        return None
    previous, leaf, kinds = tail
    following = (*kinds, kind)
    if (line and line != previous + 1) or not any(form[:len(following)] == following for form in _END_FORMS_358):
        return None
    if kind == 'last-prompt':
        valid = (_id_digest(row.get('leafUuid')) == leaf and BashRelaunchQueue.last_prompt(row, row['leafUuid']))
    elif kind == ROUTE_KIND:
        valid = route_row(row, session)
    elif kind == 'cost-state':
        valid = cost_checkpoint(row)
    elif kind == 'session-owner':
        valid = owner_row_351(row, session)
    else:
        _, fields = RESTART_RUN_FIELDS[len(kinds) - 1]
        valid = row.keys() == {'type', 'sessionId', *fields} and all(isinstance(row[key], str) for key in fields)
    return (line, leaf, following) if valid else None


def restart_run_row(row, place, session):
    """Whether ROW is the run's row at PLACE (RESTART_RUN_FIELDS) of SESSION, in its exact measured form."""
    kind, fields = RESTART_RUN_FIELDS[place]
    if row.get('type') != kind or row.keys() != {'type', 'sessionId', *fields} or row['sessionId'] != session:
        return False
    if kind == 'atis-latch':
        return row['atis'] == ''
    return all(isinstance(row[key], str) and row[key] for key in fields)


def run_bridge(row, previous, session):
    """The bridge pointer as the last row of the session's metadata run (METADATA_RUN, then this), measured within
    turns at a person's wall on 2.1.331: its exact pointer form, of this session, right after the run's atis-latch
    (PREVIOUS, the kind of the row before it). Read only where the run's other rows already pass as bookkeeping."""
    return (previous == METADATA_RUN[-1] and session is not None and row.get('type') == 'bridge-session'
            and row.get('sessionId') == session and bridge_pointer(row))


def bridge_status(row, parent, versions=(LINKED_VERSION,)):
    return literal(row.get('version'), versions) and bridge_status_shape(row, parent)


def bridge_status_shape(row, parent):
    return (row.keys() == {'type', 'subtype', 'content', 'url', 'isMeta', 'timestamp', 'uuid', 'userType',
                          'entrypoint', 'cwd', 'sessionId', 'version', 'gitBranch', 'dataFlowOn',
                          'parentUuid', 'isSidechain'}
            and row['type'] == 'system' and row['subtype'] == 'bridge_status'
            and row['parentUuid'] == parent and row['isSidechain'] is False and row['isMeta'] is False
            and row['dataFlowOn'] is True and row['userType'] == 'external' and row['entrypoint'] == 'cli'
            and all(isinstance(row[key], str) and row[key] for key in ('uuid', 'url', 'cwd', 'gitBranch'))
            and row['content'] == BRIDGE_STATUS_TEXT + row['url'] and when(row['timestamp']) is not None)


def bridge_link_event(row, *, snapshot=False):
    keys = {'type', 'v', 'sessionId', 'records'}
    if (row.keys() != (keys | {'snapshot'} if snapshot else keys) or row['type'] != 'data-flow-records'
            or snapshot and row['snapshot'] is not True or type(row['v']) is not int or row['v'] != 1
            or not isinstance(row['records'], list) or len(row['records']) != 1):
        return None
    event = row['records'][0]
    if (isinstance(event, dict) and event.keys() == {'tool_name', 'event_id'}
            and event['tool_name'] == 'RemoteControlLinked' and isinstance(event['event_id'], str)
            and BRIDGE_EVENT_ID.fullmatch(event['event_id']) is not None):
        return event['event_id']
    return None


def shell_notice_text(task, status, acknowledgement=None, *, exit_code=None, disposition=None):
    """The notice text the program writes for an owned shell task, or None for a form that is not measured."""
    if getattr(acknowledgement, 'named_by_command', False) and (
            status in ('killed', 'failed') or disposition is not None):
        return None  # a call named by its command: only its exit-0 completion is measured
    header = (f'<task-notification>\n<task-id>{task.task}</task-id>\n'
              f'<tool-use-id>{task.call}</tool-use-id>\n')
    if status == 'stopped':
        return (header + f'<status>stopped</status>\n<summary>{RESUME_SUMMARY}</summary>\n'
                f'<note>{RESUME_WATCH_NOTE}</note>\n</task-notification>')
    if disposition is None:
        disposition = 'was stopped' if status == 'killed' else 'completed (exit code 0)'
    if status == 'failed':
        disposition = f'failed with exit code {exit_code}'
    source = task.watch if acknowledgement is None else acknowledgement
    return (header + f'<output-file>{source.output}</output-file>\n<status>{status}</status>\n'
            f'<summary>Background command "{source.description}" {disposition}</summary>\n'
            '</task-notification>')


@dataclass
class WatchExit:
    task: Task
    phase: str
    at: datetime
    parent: str
    saved_tools: bool = False
    upgrade_bridge: str | None = None
    opened_row: int | None = None  # the ordinal of the row that opened it (BashRelaunchQueue.take): the wall move alone


@dataclass
class OrdinaryBashExit(WatchExit):
    position: int = 0
    stop_dequeued_at: datetime | None = None
    textless_enqueued_at: datetime | None = None
    direct: bool = False  # the shorter resume: no checkpoint before the stop, no textless pair before its carrier
    bridged: bool = False  # a Remote Control bridge was written before the turn's end: only the checkpointed arm is measured
    # A 2.1.331 watch, killed by its own kill-dequeue in the remote arm, whose resume wrote this form instead (qd's own
    # restart of the same session): its stop is enqueued exactly 1 ms before its checkpoint, and the record alone never
    # credits it (BashRelaunchQueue.restarted, claude_watch.restart_watches).
    restart_watch: bool = False
    killed_at: datetime | None = None
    stop_enqueued_at: datetime | None = None


@dataclass(frozen=True)
class RestartFacts:
    """What the record alone says of one restart watch exit (BashRelaunchQueue.restart_facts): plain values, so that a
    cached reading carries no credit, only the facts the reading proves again (claude_watch.restart_watches)."""
    call: str
    task: str
    called_at: datetime | None
    acknowledged_at: datetime | None
    latest: datetime | None
    phase: str
    version: str | None
    sound: bool  # its one task, exactly acknowledged, valid, dated and of a known call
    killed_at: datetime | None
    stop_enqueued_at: datetime | None
    stop_dequeued_at: datetime | None
    noticed_at: datetime | None


@dataclass
class RemoteWatchExit(WatchExit):
    bridge: str = ''
    position: int = 0
    notice: str = ''
    status: str = ''
    bash_tools: bool = False  # its tools-used was exactly ['Bash'] of this session: read by the restart fork alone
    metadata_run: bool = False  # opened past the restart metadata run: only the kill pair, tools-used and the restart
    # fork continue it; the remote resume's lineage arm never does (advance_remote)

    @property
    def steps(self):
        if self.task.version == VERSION:
            return ('incomplete', 'empty-records', 'bridge-session', 'bridge-status', 'link')
        common = ('kill-dequeue', 'tools-used')
        stopped = ('stop-enqueue', 'stop-dequeue')
        return (*common, 'derived-from', 'incomplete', *stopped, 'notice', 'bridge-session', 'bridge-status')


def cost_checkpoint(row):
    return (row.keys() == COST_STATE_KEYS and row['type'] == 'cost-state'
            and isinstance(row['modelUsage'], dict) and type(row['hasUnknownModelCost']) is bool
            and all(type(row[key]) in (int, float)
                    for key in COST_STATE_KEYS - {'type', 'sessionId', 'modelUsage', 'hasUnknownModelCost'}))


ORDINARY_RELAUNCH_STEPS = (
    'kill-dequeue', 'tools-used', 'before-stop', 'stop-enqueue', 'stop-dequeue',
    'textless-enqueue', 'textless-dequeue', 'before-notice', 'notice',
)


class BashRelaunchQueue:
    """Join an acknowledged root Bash task's exit to its transcript-only resume.

    The old record version scopes the kill. The transcript-only user row
    supplies the version of the resumed launch and settles the stopped pair.
    """

    def __init__(self, background):
        self.background = background
        self.session = background.session
        self.version = None
        self.turn_end = None
        self.exit = None
        self.failures = []  # the interrupted sequence and the row which left it unresolved
        self.restarted = []  # each restart watch exit whose measured sequence the record completed: unproved until the
        # reading proves its launches, binding and teardown again (claude_watch.restart_watches)
        self.failure_rows = []  # each failure's row, by its ordinal, beside failures (the wall move alone)
        self.position = None  # the reader's current row ordinal (QueueLedger.count), where the reader gives one
        self.bridge_seen = False
        self.bridge = None
        self.bridge_events = set()
        self.checkpoint = None
        self.run = None  # (place, line, turn end, owner pair) while the restart metadata run is read (remember)
        self.pointer = None  # the last exact bridge pointer row of this session, whole (the restart run's own repeats it)
        self.line = None  # the physical line of the row being taken, where the walk gives it
        self.after_link = None
        self.after_status = None
        self.undated_remote_input = False

    @property
    def unknown(self):
        return bool(self.failures or self.restarted)

    def restart_facts(self):
        calls = [exit.task.call for exit in self.restarted]
        facts = []
        for exit in self.restarted:
            task = exit.task
            sound = (calls.count(task.call) == 1 and self.background.tasks.get(task.call) is task and exit.restart_watch
                     and task.watch is not None and task.watch.exact_acknowledgement is True and not task.invalid
                     and not task.undated_evidence and task.call not in self.background.unknown_calls)
            facts.append(RestartFacts(task.call, task.task, task.called_at, task.acknowledged_at, task.latest,
                                      task.phase, task.version, sound, exit.killed_at, exit.stop_enqueued_at,
                                      exit.stop_dequeued_at, exit.at))
        return tuple(facts)

    def unresolved(self, boundary, settled_calls, restarts=frozenset()):
        return next(self.unresolved_exits(boundary, settled_calls, restarts), None) is not None

    def bridged_only(self, boundary, settled_calls, restarts=frozenset()):
        """Whether every unresolved exit is a bridged seat's ordinary one. Before Remote Control's checkpointed arm was
        measured, such an exit was never opened and the seat's stopped notice named its hold; an attempt that did not
        settle names it still. It changes the name alone: the hold and its details stand."""
        return all(getattr(exit, 'bridged', False) is True
                   for exit, _ in self.unresolved_exits(boundary, settled_calls, restarts))

    def unresolved_exits(self, boundary, settled_calls, restarts=frozenset()):
        """Every exit still unresolved. A restart watch is resolved only by RESTARTS, the calls this reading proved."""
        for exit in self.restarted:
            if exit.task.call not in restarts:
                yield exit, exit.at
        for exit, at in self.failures:
            task = exit.task
            if (boundary is None or at is None or max(at, exit.at) >= boundary
                    or task.invalid or task.undated_evidence or task.call in self.background.unknown_calls
                    or (task.call not in settled_calls and (task.phase not in ('ended', 'ended-by-relaunch')
                                                            or task.other_evidence_at >= boundary))):
                yield exit, at

    @staticmethod
    def failure_step(exit):
        if isinstance(exit, OrdinaryBashExit) and exit.restart_watch and exit.task.phase == 'ended-by-relaunch':
            return 'restart-watch'
        if isinstance(exit, OrdinaryBashExit):
            return ORDINARY_RELAUNCH_STEPS[exit.position]
        if isinstance(exit, RemoteWatchExit):
            return exit.steps[exit.position]
        return exit.phase

    def hold_details(self, boundary, settled_calls, *, launch_checked=False, restarts=frozenset()):
        causes = set()
        for exit, at in self.unresolved_exits(boundary, settled_calls, restarts):
            label = f'{self.failure_step(exit)} unproved'
            if self.failure_step(exit) == 'restart-watch':
                # Its sequence is complete in the record; what is unproved is the evidence beside it.
                if launch_checked:
                    label += ' (launch-boundary-unproved)' if boundary is None else ' (restart-evidence-unproved)'
                causes.add(label)
                continue
            if launch_checked:
                task = exit.task
                evidence = [f'task phase {task.phase}']
                if boundary is None:
                    evidence.append('launch-boundary-unproved')
                elif any(when is not None and when >= boundary for when in (at, exit.at, task.other_evidence_at)):
                    evidence.append('evidence-at-or-after-boundary')
                if at is None or task.undated_evidence:
                    evidence.append('undated-evidence')
                if task.invalid or task.call in self.background.unknown_calls:
                    evidence.append('task-evidence-unproved')
                label += f' ({", ".join(evidence)})'
            causes.add(label)
        if self.pending:
            causes.add(f'{self.failure_step(self.exit)} pending')
        return sorted(causes)

    @property
    def pending(self):
        return self.exit is not None and (
            self.exit.phase not in ('exited', 'between-launches') or self.exit.upgrade_bridge is not None)

    def take(self, row, at, *, queue_empty, line=None):
        """Consume only a proved native carrier, leaving every other queue operation to its reader. LINE is the row's
        physical line, where the walk gives one: only the restart metadata run reads it (remember)."""
        self.line = line
        self.undated_remote_input = False
        continued = self.remote_continuation(row)
        checkpoint = self.remote_checkpoint(row)
        private = continued or checkpoint or self._take(row, at, queue_empty=queue_empty)
        if self.exit is not None and getattr(self.exit, 'opened_row', None) is None:
            self.exit.opened_row = self.position() if self.position is not None else None
        self.remember(row)
        return private

    def remote_checkpoint(self, row):
        after, self.after_status = self.after_status, None
        if after is None or row.get('sessionId') != self.session:
            return False
        status, prompt_seen = after
        if prompt_seen:
            return cost_checkpoint(row)
        if self.last_prompt(row, status):
            self.after_status = status, True
            return True
        return False

    def remote_continuation(self, row):
        after, self.after_link = self.after_link, None
        if after is None or row.get('sessionId') != self.session:
            return False
        event, status, checkpoint = after
        if not checkpoint:
            if self.last_prompt(row, status):
                self.after_link = event, status, True
            return False
        if (row.keys() != {'type', 'v', 'sessionId', 'records'} or row['type'] != 'data-flow-records'
                or type(row['v']) is not int or row['v'] != 1
                or not isinstance(row['records'], list) or len(row['records']) != 2):
            return False
        linked, remote = row['records']
        if (linked != {'tool_name': 'RemoteControlLinked', 'event_id': event, 'no_message': True}
                or linked['no_message'] is not True or not isinstance(remote, dict)
                or remote.keys() != {'tool_name', 'event_id', 'no_message'}
                or remote['tool_name'] != 'RemoteControlInput' or remote['no_message'] is not True
                or not isinstance(remote['event_id'], str) or BRIDGE_EVENT_ID.fullmatch(remote['event_id']) is None
                or remote['event_id'] in self.bridge_events):
            return False
        self.undated_remote_input = True
        return True

    @staticmethod
    def last_prompt(row, leaf):
        return (row.keys() == {'type', 'sessionId', 'leafUuid', 'lastPrompt'} and row['type'] == 'last-prompt'
                and row['leafUuid'] == leaf and isinstance(row['lastPrompt'], str) and bool(row['lastPrompt']))

    def remember(self, row):
        previous, self.checkpoint = self.checkpoint, None
        run, self.run = self.run, None
        if row.get('sessionId') != self.session:
            return
        kind = row.get('type')
        if self.restart_run(row, previous, run):
            return
        if kind == 'bridge-session':
            self.bridge_seen = True
            self.bridge = row['bridgeSessionId'] if bridge_pointer(row) else None
            self.pointer = dict(row) if bridge_pointer(row) else None
        elif kind == 'system' and row.get('subtype') == 'bridge_status':
            self.bridge_seen = True
        elif kind == 'data-flow-records' and (event := bridge_link_event(row, snapshot='snapshot' in row)):
            self.bridge_events.add(event)
        elif self.turn_end is not None and self.last_prompt(row, self.turn_end[1]):
            self.checkpoint = 'last-prompt'
            if self.line is not None:
                self.run = 0, self.line, self.turn_end, None
        elif previous == 'last-prompt' and cost_checkpoint(row):
            self.checkpoint = 'cost-state'

    def restart_run(self, row, previous, run):
        """Measured on a bridged 2.1.331 seat that qd restarted (its sixth proof run): between the dying launch's
        last-prompt and cost-state, the session's metadata run (RESTART_RUN_FIELDS, then the bridge pointer it already
        holds, repeated whole, whose owner pair is the session-owner's), each row in its exact form on the physical line
        right after the last, under the same timed turn end.
        The cost-state right after it is the checkpoint 'cost-state-run', which only a 2.1.331 watch's remote exit
        reads, and only qd's restart fork continues (restart_checkpoint). A row out of place, a gap of a line, a blank
        or unread line or a line the walk did not give, ends the run, and the checkpoint is not made."""
        if run is None or self.line is None or self.line != run[1] + 1 or self.turn_end != run[2]:
            return False
        place, _, turn_end, owner = run
        if place < len(RESTART_RUN_FIELDS):
            if not restart_run_row(row, place, self.session):
                return False
            if row['type'] == 'session-owner':
                owner = row['accountUuid'], row['organizationUuid']
            self.run = place + 1, self.line, turn_end, owner
            return True
        if place == len(RESTART_RUN_FIELDS):
            # The pointer repeats the last one whole, and names the run's own owner pair.
            if not (bridge_pointer(row) and row['sessionId'] == self.session and self.pointer is not None
                    and row == self.pointer and self.bridge == row['bridgeSessionId']
                    and owner == (row['ownerAccountUuid'], row['ownerOrganizationUuid'])):
                return False
            self.bridge_seen = True
            self.run = place + 1, self.line, turn_end, owner
            return True
        if cost_checkpoint(row):
            self.checkpoint = 'cost-state-run'
            return True
        return False

    def _linked(self, version):
        """LINKED_VERSION, or the reading's admitted release where the bash-restart gate admits it."""
        return self.background.binding.measured('bash-restart', version) == LINKED_VERSION

    def _take(self, row, at, *, queue_empty):
        kind, old_version = row.get('type'), self.version
        if not row.get('isSidechain') and 'version' in row:
            self.version = row_version(row)
        exit = self.exit
        if exit is not None:
            if (private := self.advance(exit, row, at, queue_empty=queue_empty, old_version=old_version)) is not None:
                return private
            if self.pending:
                self.failures.append((exit, dated_row(at, row)))
                self.failure_rows.append(self.position() if self.position is not None else None)
            self.exit = None
        if kind in ('assistant', 'user') or row.get('subtype') == 'compact_boundary':
            self.turn_end = None
        if (kind == 'system' and row.get('subtype') == 'turn_duration'
                and (self.version == VERSION or self._linked(self.version))
                and linked_root(row, self.session) and at is not None and native_task_id(row.get('uuid'))):
            self.turn_end = at, row['uuid']
        if (not queue_empty or self.turn_end is None or not (self.version == VERSION or self._linked(self.version))
                or kind != 'queue-operation' or row.get('operation') != 'enqueue'
                or row.keys() != QUEUE_KEYS | {'content'} or row.get('sessionId') != self.session
                or at is None or at <= self.turn_end[0]):
            return False
        text = row['content']
        fields = notification(text)
        if fields is None or fields[2:] != ('killed', None):
            return False
        task = self.background.tasks.get(fields[0])
        if (task is None or task.task != fields[1] or task.version != self.version
                or task.invalid or task.call in self.background.unknown_calls or task.phase != 'pending'
                or task.latest > self.turn_end[0]):
            return False
        # Only the measured release also proves this checkpointed exit with Remote Control.
        if (task.bash_ack is not None and self._linked(self.version)
                and (not self.bridge_seen or self.version == LINKED_VERSION)
                and self.checkpoint == 'cost-state' and task.latest < self.turn_end[0]
                and text == shell_notice_text(task, 'killed', task.bash_ack)):
            self.exit = OrdinaryBashExit(task, 'ordinary-bash', at, self.turn_end[1], bridged=self.bridge_seen)
            return True
        if task.watch is None or text != shell_notice_text(task, 'killed'):
            return False
        run = self.checkpoint == 'cost-state-run'  # the restart metadata run's checkpoint (restart_run)
        bridge = self.bridge if self.checkpoint == 'cost-state' or run else None
        if run and self.version != LINKED_VERSION:
            return False
        if self.version == VERSION:
            # The older launch's exit is shared with its native same-version resume.
            self.exit = WatchExit(task, 'killed-enqueued', at, self.turn_end[1], upgrade_bridge=bridge)
        elif bridge is not None and self.version == LINKED_VERSION:  # the remote exit: measured on it alone
            self.exit = RemoteWatchExit(task, 'remote', at, self.turn_end[1], bridge=bridge, metadata_run=run)
        else:
            return False
        return True

    def advance(self, exit, row, at, *, queue_empty, old_version):
        # True takes a private carrier, False advances across ordinary metadata,
        # and None breaks the sequence.
        if not queue_empty:
            return None
        if isinstance(exit, OrdinaryBashExit):
            if exit.bridged and old_version != LINKED_VERSION:
                return None
            return self.advance_ordinary(exit, row, at) if self._linked(old_version) else None
        if isinstance(exit, RemoteWatchExit) and self.restart_checkpoint(exit, row, old_version):
            return False  # this is still normal metadata
        if row.get('sessionId') != self.session:
            return None
        if isinstance(exit, RemoteWatchExit):
            return self.advance_remote(exit, row, at)
        if old_version != VERSION:
            return None
        kind, phase, task = row.get('type'), exit.phase, exit.task
        if phase == 'exited' and kind == 'tools-used' and row.keys() == {'type', 'tools', 'sessionId'}:
            exit.phase = 'between-launches'
            tools = row['tools']
            exit.saved_tools = isinstance(tools, list) and len(tools) == 1 and isinstance(tools[0], str) and bool(tools[0])
            return False  # this is still normal metadata
        if phase == 'stopped-dequeued' and resume_lineage(row, self.session):
            exit.phase = 'resume-linked'
            return False  # this is still normal metadata
        if at is None or at <= exit.at or task.invalid or task.call in self.background.unknown_calls:
            return None
        if kind == 'queue-operation':
            operation = row.get('operation')
            if (operation == 'dequeue' and row.keys() == QUEUE_KEYS
                    and phase in ('killed-enqueued', 'stopped-enqueued')):
                if phase == 'killed-enqueued':
                    self.background.end(task, 'killed', exit.at)
                    exit.phase = 'exited'
                else:
                    exit.phase = 'stopped-dequeued'
                exit.at = at
                return True
            if (phase in ('exited', 'between-launches') and operation == 'enqueue'
                    and row.keys() == QUEUE_KEYS | {'content'}
                    and row['content'] == shell_notice_text(task, 'stopped')):
                exit.phase, exit.at = 'stopped-enqueued', at
                return True
        upgraded = (phase == 'resume-linked' and linked_notice_origin(row) and row.get('rowSource') == 'harness'
                    and not row.keys() & {'turnOrigin', 'turnPosition', 'turnPromptId', 'isMeta', 'isCompactSummary'})
        same_version = (phase == 'stopped-dequeued' and exit.saved_tools and kind == 'user'
                        and row.get('version') == VERSION and row.keys() == SAME_VERSION_RESUME_KEYS
                        and row['entrypoint'] == 'cli' and row['userType'] == 'external'
                        and row['permissionMode'] == 'bypassPermissions')
        if upgraded and self.bridge_seen:
            if exit.upgrade_bridge is None or not exit.saved_tools or not self.remote_notice(exit, row):
                return None
            self.exit = RemoteWatchExit(task, 'remote', at, exit.parent, bridge=exit.upgrade_bridge, notice=row['uuid'],
                                        opened_row=exit.opened_row)
            return True
        if (upgraded or same_version) and self.stopped_notice(exit, row):
            self.settle(exit, at)
            return True
        return None

    def stopped_notice(self, exit, row):
        task = exit.task
        return task.phase == 'ended' and task.terminal == 'killed' and self.stopped_carrier(exit, row)

    def stopped_carrier(self, exit, row):
        return (linked_root(row, self.session)
                and row.get('origin') == {'kind': 'task-notification'} and row.get('promptSource') == 'system'
                and row.get('queueSkipAttachments') is True and row.get('queueTranscriptOnly') is True
                and row.get('parentUuid') == exit.parent
                and native_task_id(row.get('promptId')) and native_task_id(row.get('uuid'))
                and row.get('message') == {'role': 'user', 'content': shell_notice_text(exit.task, 'stopped')})

    def settle(self, exit, at):
        task = exit.task
        self.background.seen(task, at)
        task.phase, task.terminal, task.latest = 'ended-by-relaunch', None, at
        self.exit = None

    def harness_notice(self, exit, row):
        return (linked_notice_origin(row) and row.keys() == REMOTE_RESUME_KEYS and row['rowSource'] == 'harness'
                and row['dataFlowOn'] is True and row['entrypoint'] == 'cli' and row['userType'] == 'external'
                and row['permissionMode'] == 'bypassPermissions' and row['uuid'] != exit.parent
                and all(isinstance(row[key], str) and row[key] for key in ('cwd', 'gitBranch')))

    def remote_notice(self, exit, row):
        return self.harness_notice(exit, row) and self.stopped_notice(exit, row)

    def restart_checkpoint(self, exit, row, old_version):
        """Measured on 2.1.331, qd's own restart of a bridged seat's same session: in the remote arm, where its lineage
        row would stand after the dying launch's tools-used, the resume writes a dated native checkpoint and continues
        in the ordinary arm (stop pair, textless pair, checkpoint, carrier). Nothing else moves the exit there."""
        task = exit.task
        if (exit.steps[exit.position] != 'derived-from' or task.version != LINKED_VERSION or not exit.bash_tools
                or old_version != LINKED_VERSION or exit.notice or row.get('type') != 'file-history-snapshot'
                or task.invalid or task.call in self.background.unknown_calls or task.watch is None
                or task.phase != 'ended' or task.terminal != 'killed'):
            return False
        checkpoint = file_history_checkpoint(row)
        if not native_task_id(row.get('messageId')) or checkpoint is None or checkpoint <= exit.at:
            return False
        self.exit = OrdinaryBashExit(task, 'ordinary-bash', checkpoint, exit.parent, bridged=True,
                                     opened_row=exit.opened_row, restart_watch=True, killed_at=exit.at,
                                     position=ORDINARY_RELAUNCH_STEPS.index('stop-enqueue'))
        return True

    def advance_ordinary(self, exit, row, at):
        """A .331 crew resume records a dated stopped carrier after another queue pair."""
        task = exit.task
        if exit.restart_watch:
            # Its own kill-dequeue ended it in the remote arm, before the arm changed.
            if task.phase != 'ended' or task.terminal != 'killed':
                return None
        elif task.phase != 'pending':
            return None
        if task.invalid or task.call in self.background.unknown_calls:
            return None
        step = ORDINARY_RELAUNCH_STEPS[exit.position]
        kind = row.get('type')
        own = row.get('sessionId') == self.session
        if (step == 'before-stop' and own and kind == 'queue-operation' and row.get('operation') == 'enqueue'
                and task.version == LINKED_VERSION and not exit.bridged):
            # Measured on a throwaway 2.1.331 resume: the stop's enqueue follows the dying launch's tools-used at once.
            exit.direct, step = True, 'stop-enqueue'
            exit.position = ORDINARY_RELAUNCH_STEPS.index(step)
        if step == 'textless-enqueue' and exit.direct:
            # Its carrier follows the stop's own dequeue directly.
            if (at is None or at <= exit.stop_dequeued_at or not self.harness_notice(exit, row)
                    or not self.stopped_carrier(exit, row)):
                return None
            self.settle(exit, at)
            return True
        if step in ('before-stop', 'before-notice'):
            at = file_history_checkpoint(row)
            valid = native_task_id(row.get('messageId')) and at is not None and at > exit.at
        elif not own:
            return None
        elif step == 'tools-used':
            valid = row == {'type': 'tools-used', 'sessionId': self.session, 'tools': ['Bash']}
            at = None
        elif step == 'notice':
            # The notice is timestamped 1 ms before the textless enqueue, despite its later file position.
            if (at is None or at <= exit.stop_dequeued_at or exit.textless_enqueued_at - at != timedelta(milliseconds=1)
                    or not self.harness_notice(exit, row) or not self.stopped_carrier(exit, row)):
                return None
            if exit.restart_watch:
                self.restarted.append(exit)
            self.settle(exit, at)
            exit.at = at
            return True
        elif at is None or kind != 'queue-operation':
            return None
        elif step == 'stop-enqueue':
            if exit.direct:
                timed = at > exit.at
            elif exit.restart_watch:
                timed = exit.at - at == timedelta(milliseconds=1)  # measured: 1 ms before its own checkpoint
            else:
                timed = at == exit.at
            valid = (timed and row.keys() == QUEUE_KEYS | {'content'} and row['operation'] == 'enqueue'
                     and row['content'] == shell_notice_text(task, 'stopped'))
        else:
            operation = 'enqueue' if step == 'textless-enqueue' else 'dequeue'
            valid = at > exit.at and row.keys() == QUEUE_KEYS and row['operation'] == operation
        if not valid:
            return None
        if step == 'stop-dequeue':
            exit.stop_dequeued_at = at
        elif step == 'stop-enqueue':
            exit.stop_enqueued_at = at
        elif step == 'textless-enqueue':
            exit.textless_enqueued_at = at
        if at is not None:
            exit.at = at
        exit.position += 1
        return kind == 'queue-operation'

    def advance_remote(self, exit, row, at):
        """Remote resumes settle only after the bridge has joined the old leaf and stopped notice."""
        task, steps = exit.task, exit.steps
        step = steps[exit.position]
        if task.invalid or task.call in self.background.unknown_calls:
            return None
        if exit.metadata_run and step not in ('kill-dequeue', 'tools-used'):
            return None  # past the restart metadata run only qd's restart fork continues (restart_checkpoint)
        timed = step in ('kill-dequeue', 'stop-enqueue', 'stop-dequeue', 'notice', 'bridge-status')
        if timed and (at is None or at <= exit.at):
            return None
        kind = row.get('type')
        if step in ('kill-dequeue', 'stop-dequeue'):
            valid = kind == 'queue-operation' and row.get('operation') == 'dequeue' and row.keys() == QUEUE_KEYS
        elif step == 'tools-used':
            tools = row.get('tools')
            valid = (kind == step and row.keys() == {'type', 'tools', 'sessionId'}
                     and isinstance(tools, list) and len(tools) == 1 and isinstance(tools[0], str) and bool(tools[0]))
        elif step == 'stop-enqueue':
            valid = (kind == 'queue-operation' and row.get('operation') == 'enqueue'
                     and row.keys() == QUEUE_KEYS | {'content'} and row['content'] == shell_notice_text(task, 'stopped'))
        elif step == 'derived-from':
            valid = resume_lineage(row, self.session)
        elif step == 'incomplete':
            codes = row.get('codes')
            valid = (kind == 'data-flow-incomplete' and type(row.get('v')) is int and row['v'] == 1
                     and row.keys() == {'type', 'v', 'sessionId', 'codes'} and isinstance(codes, list)
                     and all(type(code) is int for code in codes)
                     and (codes == [9] or task.version == LINKED_VERSION and codes == [9, 10]))
        elif step == 'notice':
            valid = self.remote_notice(exit, row)
        elif step == 'empty-records':
            valid = (type(row.get('v')) is int
                     and row == {'type': 'data-flow-records', 'v': 1, 'sessionId': self.session, 'records': []})
        elif step == 'bridge-session':
            valid = bridge_pointer(row) and row['bridgeSessionId'] == exit.bridge
        elif step == 'bridge-status':
            valid = (bridge_status(row, exit.notice) and native_task_id(row['uuid'])
                     and row['uuid'] not in (exit.notice, exit.parent))
        else:  # link
            event = bridge_link_event(row)
            valid = event is not None and event not in self.bridge_events
        if not valid:
            return None
        if step == 'kill-dequeue':
            self.background.end(task, 'killed', exit.at)
        elif step == 'tools-used':
            exit.bash_tools = row == {'type': 'tools-used', 'sessionId': self.session, 'tools': ['Bash']}
        elif step == 'notice':
            exit.notice = row['uuid']
        elif step == 'bridge-status':
            exit.status = row['uuid']
        elif step == 'link':
            self.after_link = event, exit.status, False
        if timed:
            exit.at = at
        exit.position += 1
        if exit.position == len(steps):
            self.settle(exit, exit.at)
            if step == 'bridge-status':
                # The undated checkpoint can be written after the seat was eligible to wake.
                self.after_status = exit.status, False
        return kind == 'queue-operation' or step in ('notice', 'link')


@dataclass(frozen=True)
class RootTurn:
    prompt: str
    started: datetime
    row: str | None = None
    context: str | None = None
    version: str | None = None  # dated typed root of a paired watch


@dataclass(frozen=True)
class ForegroundBash:
    call: str
    row: str
    started: datetime


def shell_result_context(row, at, session, parent, result_at):
    """The measured text attachment between a Bash acknowledgement and the next model request."""
    value, rendered = row.get('attachment'), row.get('rendered')
    return (BashAbsorption.root(row, session) and dated_row(at, row) is not None and at >= result_at
            and row.get('parentUuid') == parent and native_task_id(row.get('uuid')) and row['uuid'] != parent
            and row.keys() == ABSORBED_ATTACHMENT_KEYS - {'renderedInHumanTurn'} | {'slug'}
            and row.get('renderedRole') == 'system' and row.get('dataFlowOn') is True
            and row.get('userType') == 'external' and row.get('entrypoint') == 'cli'
            and isinstance(value, dict) and value.keys() == {'type', 'text'}
            and isinstance(value['type'], str) and isinstance(value['text'], str)
            and isinstance(rendered, list) and len(rendered) == 1
            and isinstance(rendered[0], dict) and rendered[0].keys() == {'content'}
            and isinstance(rendered[0]['content'], str))


@dataclass
class BashAbsorption:
    """A root Bash completion taken into the foreground tool's existing turn."""

    turn: RootTurn
    request_key: str
    request: str
    assistant: str
    task: Task | None = None
    background_call: str | None = None
    background_result: str | None = None
    foreground: ForegroundBash | None = None
    removal: tuple[str, str] | None = None
    result: str | None = None
    snapshot: str | None = None
    text_request: tuple[str, str] | None = None
    continuation: str | None = None  # the queued prompt that continues this turn's chain after a contested dequeue

    @staticmethod
    def root(row, session, binding=UNBOUND):
        """A root row on LINKED_VERSION, or on the reading's admitted release where the watch gate admits it."""
        return (binding.measured('watch', row.get('version')) == LINKED_VERSION and linked_root(row, session)
                and row.get('session_id', session) == session)

    @staticmethod
    def assistant_block(row):
        message = row.get('message')
        if (row.get('type') != 'assistant' or not isinstance(message, dict)
                or message.get('role') != 'assistant' or message.get('stop_reason') != 'tool_use'
                or not native_task_id(row.get('uuid'))):
            return None
        content = message.get('content')
        if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
            return content[0]
        return None

    @classmethod
    def start(cls, row, at, pending, background, turn, *, prior_call=False):
        if (pending.notice.kind != 'bash' or turn is None or at is None or at < turn.started
                or prior_call or not cls.root(row, background.session, background.binding)):
            return None
        block = cls.assistant_block(row)
        task = background.tasks.get(pending.notice.call)
        if block is not None and block.get('type') == 'text':
            return cls.start_text(row, at, pending, background, turn, task, block)
        if block is None or block.get('type') != 'thinking' or not isinstance(block.get('thinking'), str):
            return None
        if task is None:
            # The enqueue may have been written ahead of the first request's assistant and tool rows.
            if (turn.context != 'prompt_snapshot' or row.get('parentUuid') != turn.row or row['uuid'] == turn.row
                    or at >= pending.at or not native_task_id(row.get('requestId'))
                    or pending.notice.call in background.calls):
                return None
            return cls(turn, 'requestId', row['requestId'], row['uuid'])
        ack = task.bash_ack or task.absorption_ack
        if (not cls.owns(task, pending, background, turn) or ack is None or ack.prompt != turn.prompt
                or ack.output != pending.notice.output or at < task.started or row.get('madeBy') != 'model'
                or not native_task_id(row.get('requestRef'))):
            return None
        return cls(turn, 'requestRef', row['requestRef'], row['uuid'], task=task)

    @classmethod
    def start_text(cls, row, at, pending, background, turn, task, block):
        anchor = pending.assistant_parent
        ack = (task.bash_ack or task.absorption_ack) if task is not None else None
        request = EarlyWatchBinding.request_of(row)
        if (pending.unmeasured or anchor is None or ack is None or ack.prompt != turn.prompt
                or ack.result != anchor[1] or anchor[0] == anchor[1]
                or not background.owns_completion(task, pending, ack) or task.called_at < turn.started
                or dated_row(at, row) is None or not anchor[2] <= at
                or row.get('parentUuid') != anchor[0] or row['uuid'] in anchor[:2]
                or row.get('madeBy') != 'model' or request is None or not isinstance(block.get('text'), str)):
            return None
        return cls(turn, 'requestRef', request[1], row['uuid'], task=task, text_request=request)

    @staticmethod
    def owns(task, pending, background, turn):
        return (task is not None and background.binding.measured('watch', task.version) == LINKED_VERSION
                and task.task == pending.notice.task
                and task.inbox_watch_started is None
                and task.phase == 'pending' and not task.invalid and task.call not in background.unknown_calls
                and task.called_at >= turn.started and task.latest <= pending.at)

    def next_assistant(self, row):
        if (row.get(self.request_key) == self.request and row.get('parentUuid') == self.assistant
                and row.get('uuid') != self.assistant
                and (self.request_key == 'requestId' or row.get('madeBy') == 'model')):
            return self.assistant_block(row)
        return None

    def tool_result(self, row, call, parent):
        result = root_tool_result(row)
        if (result is not None and result.get('tool_use_id') == call and result.get('is_error') is False
                and row.get('promptId') in (self.turn.prompt, self.continuation)
                and row.get('sourceToolAssistantUUID') == parent
                and row.get('parentUuid') == parent and native_task_id(row.get('uuid')) and row['uuid'] != parent):
            return result
        return None

    def find_background(self, row, at, pending):
        if at >= pending.at:
            return None
        if self.background_call is None:
            block = self.next_assistant(row)
            if block is not None and block.get('type') == 'tool_use' and block.get('name') == 'Bash':
                args = block.get('input')
                if (block.get('id') == pending.notice.call and isinstance(args, dict)
                        and args.get('run_in_background') is True):
                    self.background_call = row['uuid']
                    return 'ordinary'
        else:
            mirror = row.get('toolUseResult')
            result = self.tool_result(row, pending.notice.call, self.background_call)
            if (result is not None and isinstance(mirror, dict)
                    and mirror.get('backgroundTaskId') == pending.notice.task):
                text = result.get('content')
                marker = re.escape(BACKGROUND_HEADER + pending.notice.task)
                if isinstance(text, str) and re.match(rf'{marker}(?![A-Za-z0-9_-])', text) is not None:
                    self.background_result = self.assistant = row['uuid']
                    return 'ordinary'
        return None

    def advance(self, row, at, pending, background, *, complete):
        if not complete or at is None or at < self.turn.started:
            return None
        # The ordinary tool reader sees the acknowledgement after this queue reader sees its row.
        if self.task is None:
            if self.background_result is None:
                if not self.root(row, background.session, background.binding):
                    return None
                return self.find_background(row, at, pending)
            self.task = background.tasks.get(pending.notice.call)
        if not self.owns(self.task, pending, background, self.turn) or at < self.task.started:
            return None
        if self.text_request is not None and (dated_row(at, row) is None or self.task.undated_evidence):
            return None
        if row.get('type') == 'queue-operation':
            removal = absorbed_removal(row, at, pending, background.session)
            if self.foreground is not None and self.removal is None and removal is not None:
                self.removal = removal
                return 'private'
            return None
        if not self.root(row, background.session, background.binding):
            return None
        if self.foreground is None:
            block = self.next_assistant(row)
            if block is None or self.background_result is not None and at >= pending.at:
                return None
            if self.text_request is not None and (block.get('type') != 'tool_use'
                    or EarlyWatchBinding.request_of(row) != self.text_request):
                return None
            if self.background_result is None and block.get('type') == 'text' and isinstance(block.get('text'), str):
                self.assistant = row['uuid']
                return 'ordinary'
            if self.background_result is None and block.get('caller') != {'type': 'direct'}:
                return None
            self.foreground = foreground_bash(row, at)
            return 'ordinary' if self.foreground is not None and self.foreground.call != self.task.call else None
        if self.removal is None:
            return None
        if self.result is None:
            mirror = row.get('toolUseResult')
            if (self.tool_result(row, self.foreground.call, self.foreground.row) is not None
                    and isinstance(mirror, dict) and 'backgroundTaskId' not in mirror
                    and at >= self.foreground.started):
                self.result = row['uuid']
                return 'ordinary'
            return None
        if self.background_result is not None and self.snapshot is None:
            if (row.get('type') == 'attachment' and row.get('parentUuid') == self.result
                    and native_task_id(row.get('uuid')) and row['uuid'] != self.result
                    and self.result_snapshot(row.get('attachment'))):
                self.snapshot = row['uuid']
                return 'ordinary'
            return None
        if self.attachment(row, at, pending):
            return 'settled'
        return None

    @staticmethod
    def result_snapshot(value):
        return (isinstance(value, dict) and value.get('type') == 'prompt_snapshot'
                and value.keys() == {'type', 'cliPrefix', 'contextRendering', 'echoWireToolInputs', 'inlineTools',
                                     'keptReminders', 'reminderFold', 'systemPrompt', 'systemTurns',
                                     'toolChangeHeader', 'tools'})

    def attachment(self, row, at, pending):
        slug = row.get('slug')
        keys = ABSORBED_ATTACHMENT_KEYS | {'slug'} if self.text_request is not None else ABSORBED_ATTACHMENT_KEYS
        if (row.keys() != keys or self.text_request is not None and (not isinstance(slug, str) or not slug)
                or row['parentUuid'] != (self.snapshot or self.result)
                or row['uuid'] in (self.snapshot, self.result, self.foreground.row)
                or not absorbed_attachment(row, pending.text, self.removal)):
            return False
        return (self.snapshot is None and self.text_request is None
                or when(row['attachment']['timestamp']) == at == pending.at)


ABSORBED_ATTACHMENT_KEYS = frozenset({
    'type', 'attachment', 'parentUuid', 'uuid', 'timestamp', 'isSidechain', 'rendered', 'renderedInHumanTurn',
    'renderedRole', 'session_id', 'sessionId', 'userType', 'entrypoint', 'cwd', 'version', 'gitBranch', 'dataFlowOn',
})


def absorbed_removal(row, at, pending, session):
    """The measured remove of a notice absorbed into a running turn: its (commandUuid, deliveryId), or None."""
    if (row.get('type') == 'queue-operation' and at is not None and at > pending.at
            and row.keys() == QUEUE_KEYS | {'content', 'reason', 'commandUuid', 'deliveryId'}
            and row['sessionId'] == session and row['operation'] == 'remove'
            and row['reason'] == 'absorbed_mid_turn' and row['content'] == pending.text
            and native_task_id(row['commandUuid']) and native_task_id(row['deliveryId'])
            and row['commandUuid'] != row['deliveryId']):
        return row['commandUuid'], row['deliveryId']
    return None


def absorbed_input_removal(row, at, pending, session):
    """The measured remove of an ordinary queued input absorbed with a pending notice: its ids, or None. Its text is
    neither the notice's nor any task notice or Monitor event."""
    text = row.get('content')
    if (row.get('type') == 'queue-operation' and at is not None and at > pending.at and isinstance(text, str)
            and row.keys() == QUEUE_KEYS | {'content', 'reason', 'commandUuid', 'deliveryId'}
            and row['sessionId'] == session and row['operation'] == 'remove'
            and row['reason'] == 'absorbed_mid_turn' and text != pending.text
            and queued_task_notice(text) is None and queued_monitor_event(text) is None
            and '<task-notification>' not in text
            and native_task_id(row['commandUuid']) and native_task_id(row['deliveryId'])
            and row['commandUuid'] != row['deliveryId']):
        return row['commandUuid'], row['deliveryId']
    return None


# The row of an ordinary queued input's attachment, measured on 2.1.331 beside an absorbed notice's: it renders once.
ABSORBED_INPUT_ATTACHMENT_KEYS = frozenset({
    'type', 'attachment', 'parentUuid', 'uuid', 'timestamp', 'isSidechain', 'rendered', 'renderedRole',
    'session_id', 'sessionId', 'userType', 'entrypoint', 'cwd', 'version', 'gitBranch', 'dataFlowOn',
})


def absorbed_input_attachment(row, text, removal, session, binding=UNBOUND):
    """The measured queued_command attachment of an ordinary input absorbed beside a notice, named by its remove: a
    person's prompt (humanTurn, a human origin), its row the root's, dated by its own timestamp. Its parent is the
    caller's."""
    value, slug = row.get('attachment'), row.get('slug')
    rendered = row.get('rendered')
    return (row.get('type') == 'attachment' and native_task_id(row.get('uuid'))
            and row.keys() in (ABSORBED_INPUT_ATTACHMENT_KEYS, ABSORBED_INPUT_ATTACHMENT_KEYS | {'slug'})
            and ('slug' not in row or isinstance(slug, str) and bool(slug))
            and BashAbsorption.root(row, session, binding) and row['uuid'] != row['parentUuid']
            and row.get('dataFlowOn') is True and row.get('renderedRole') == 'system'
            and row.get('userType') == 'external' and row.get('entrypoint') == 'cli'
            and all(isinstance(row.get(key), str) for key in ('cwd', 'gitBranch'))
            and isinstance(rendered, list) and len(rendered) == 1 and isinstance(rendered[0], dict)
            and rendered[0].keys() == {'content'} and isinstance(rendered[0]['content'], str)
            and isinstance(value, dict) and value.keys() == {'type', 'prompt', 'source_uuid', 'delivery_id',
                                                           'commandMode', 'humanTurn', 'origin', 'timestamp'}
            and value['type'] == 'queued_command' and value['commandMode'] == 'prompt'
            and value['humanTurn'] is True and value['origin'] == {'kind': 'human'} and value['prompt'] == text
            and (value['source_uuid'], value['delivery_id']) == removal
            and when(value['timestamp']) is not None and value['timestamp'] == row.get('timestamp'))


def absorbed_attachment(row, text, removal):
    """The measured queued_command attachment that renders an absorbed notice in its turn, named by its remove.

    The row's own key set and parent are the caller's: they differ by where the attachment was measured."""
    if (row.get('type') != 'attachment' or not native_task_id(row.get('uuid'))
            or row.get('dataFlowOn') is not True or row.get('renderedRole') != 'system'
            or row.get('userType') != 'external' or row.get('entrypoint') != 'cli'
            or not all(isinstance(row.get(key), str) for key in ('cwd', 'gitBranch'))):
        return False
    for rendered in (row.get('rendered'), row.get('renderedInHumanTurn')):
        if (not isinstance(rendered, list) or len(rendered) != 1 or not isinstance(rendered[0], dict)
                or rendered[0].keys() != {'content'} or not isinstance(rendered[0]['content'], str)):
            return False
    value = row.get('attachment')
    return (isinstance(value, dict) and value.keys() == {'type', 'prompt', 'source_uuid', 'delivery_id',
                                                       'commandMode', 'origin', 'rowSource', 'runId', 'timestamp'}
            and value['type'] == 'queued_command' and value['commandMode'] == 'task-notification'
            and value['origin'] == {'kind': 'task-notification', 'producer': 'session-task'}
            and value['rowSource'] == 'recorded' and isinstance(value['runId'], str) and bool(value['runId'])
            and when(value['timestamp']) is not None and value['prompt'] == text
            and removal is not None and (value['source_uuid'], value['delivery_id']) == removal)


# Bookkeeping rows the watch reader already reads as ordinary while an absorbed watch finishes its turn.
ABSORBABLE = ('dequeue', 'foreground', 'remove')  # phases before any end-of-turn dequeue
DEFERRED_TOOLS_KEYS = frozenset({'entries', 'toolInputCopies', 'type'})


def deferred_tools_record(row) -> bool:
    """2.1.331's root deferred-tools bookkeeping: an attachment filed just before the assistant row parented to it."""
    value = row.get('attachment')
    return (row.get('type') == 'attachment' and row.get('version') == LINKED_VERSION and not row.get('isSidechain')
            and isinstance(value, dict) and value.keys() == DEFERRED_TOOLS_KEYS
            and value['type'] == 'deferred_tools_record')


def thinking_only(row, stop) -> bool:
    """An assistant row of one thinking block alone, ending with ``stop``."""
    message = row.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    return (row.get('type') == 'assistant' and isinstance(message, dict) and message.get('role') == 'assistant'
            and message.get('stop_reason') == stop and isinstance(content, list) and len(content) == 1
            and isinstance(content[0], dict) and content[0].get('type') == 'thinking')


WATCH_METADATA = ('api-request', 'api-request-blob', 'api-request-shape', 'data-flow-records', 'last-prompt',
                  'tools-used', 'custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner', 'atis-latch')


@dataclass
class TaskNoticeAbsorption:
    """A registered inbox watch or an acknowledged root Bash task completed during a running turn.

    Measured on 2.1.331 person seats: the enqueue, the turn's own rows, a remove with reason absorbed_mid_turn and
    the queued_command attachment, with no dequeue. The remove may be written before the turn's assistant rows
    (form R) or after one (form A, whose first block may be thinking or tool_use). Only the remove and the
    attachment settle it, and only on every measured equality: the remove's text is the notice's, the attachment's
    prompt, source and delivery are the enqueue's text and the remove's ids, its own time and its attachment's time
    are one and the enqueue's or up to 1 ms before it, and its parent is the turn's
    tool result just before it. The notice is the one pending: its text is the exact completion of the task
    this record registered, by call, task and output file. Unmeasured intervening rows leave the queue unknown.
    An ordinary Bash notice opens this form on the remove. Both explicit background and timed-out Bash calls must
    belong to the turn that absorbs their notice."""

    task: Task
    calls: dict  # assistant row uuid -> its calls still open: the last row before the enqueue, and the turn's since
    removal: tuple[str, str] | None = None
    result: str | None = None  # the turn's latest tool result since the enqueue, the attachment's parent
    late: bool = False  # the late-bound form measured two more bookkeeping rows in its metadata run
    shell: BashAcknowledgement | None = None
    assistant: tuple[str, str] | None = None  # row and request reference of the last model block
    companion: tuple[str, tuple[str, str]] | None = None  # an input removed just before the notice: text and ids
    companion_attached: bool = False
    remove_first: bool = False  # form R: opened on its remove; form A: on a row of the turn
    run: int | None = None  # the watch's metadata run so far, right after its Bash foreground (watch_pointer)
    pointer: bool = False  # the watch's pointer was passed: its own remove must be the very next row
    line: int | None = None  # the physical line of the watch candidate's last step, from its foreground on

    @classmethod
    def start(cls, pending, background, last_call, turn, *, prior_call, remove_first):
        task = background.tasks.get(pending.notice.call) if pending.notice.kind == 'bash' else None
        if task is None:
            return None
        shell = task.timeout_ack
        if shell is None and remove_first:
            shell = task.bash_ack or task.absorption_ack
        if shell is not None and (prior_call or turn is None or turn.prompt != shell.prompt
                                  or task.called_at < turn.started):
            return None
        if cls.owns(task, pending, background, shell):
            return cls(task, dict([last_call]) if last_call else {}, shell=shell, remove_first=remove_first)

    @staticmethod
    def owns(task, pending, background, shell=None):
        source = shell or (task.watch if task is not None else None)
        return background.owns_completion(task, pending, source)

    def advance(self, row, at, pending, background, *, complete, in_callback=False, line=None):
        """'ordinary' for the turn's own rows, 'private' for the remove, 'settled' for the attachment, else None.
        LINE is the row's physical line in the record, as the queue's ledger observed it before any reader's skip."""
        if not complete or not self.owns(self.task, pending, background, self.shell):
            return None
        kind = row.get('type')
        if self.pointer:  # the watch's pointer was passed: only its own remove, on the very next line, may follow it
            self.pointer, last = False, self.line
            self.line = None
            if (kind != 'queue-operation' or self.removal is not None or last is None or line != last + 1
                    or absorbed_removal(row, at, pending, background.session) is None):
                return None
        if self.watch_pointer(row, background, in_callback, line):
            self.pointer = True
            return 'ordinary'
        if kind == 'queue-operation':
            removal = absorbed_removal(row, at, pending, background.session)
            if self.removal is None and removal is not None:
                self.removal = removal
                return 'private'
            return None
        if self.bookkeeping(row, background.session, background.binding):
            return 'ordinary'
        if self.late and self.removal is None and (bookkeeping := late_bookkeeping(row, background.session)):
            # Only between the second call and the remove. Nothing else reads history-suppression: the queue keeps
            # it. The ordinary reader already sets bridge-session aside.
            return 'private' if bookkeeping == 'history-suppression' else 'ordinary'
        if row.get('isSidechain') is not False:
            return None
        if kind == 'assistant':
            # Its time may be earlier than the enqueue's though it is written after: file order is the order.
            if (self.turn_assistant(row, at, background.session, background.binding)
                    or self.request_text(row, at, background.session, background.binding)):
                self.result = None
                request = row.get('requestRef')
                self.assistant = (row['uuid'], request) if native_task_id(request) else None
                if calls := tool_calls(row, background.session):
                    self.calls[row['uuid']] = calls
                return 'ordinary'
            return None
        if kind == 'user':
            # The result closes a call proved by its own row: one read in this turn, or the last before the enqueue.
            if (not self.turn_result(row, at, background.session, background.binding)
                    or self.shell is not None and self.shell.prompt != row.get('promptId')):
                return None
            call, source = root_tool_result(row)['tool_use_id'], row['sourceToolAssistantUUID']
            if call in self.calls.get(source, ()):
                self.calls[source] = self.calls[source] - {call}  # a result closes its call once
                self.result = row['uuid']
                return 'ordinary'
            return None
        value = row.get('attachment')
        if kind == 'attachment' and isinstance(value, dict) and value.get('type') == 'queued_command':
            if self.companion is not None and not self.companion_attached:
                # The input's attachment comes first, on the turn's result; the notice's is then parented on it.
                if (self.removal is not None and self.result is not None and row.get('parentUuid') == self.result
                        and absorbed_input_attachment(row, *self.companion, background.session, background.binding)):
                    self.companion_attached, self.result = True, row['uuid']
                    return 'ordinary'
                return None
            # The final step, which settles() shares.
            return 'settled' if self.attachment(row, at, pending, background.session, background.binding) else None
        return None  # any other row is not a measured form: the turn ended, a prompt came, or it is unread

    def watch_owned(self):
        """The seat's own watch's completion, owned by its watch and no shell acknowledgement, still pending and
        valid; never the late-bound form, which keeps its own rows."""
        task = self.task
        return (self.shell is None and not self.late and task is not None and task.watch is not None
                and task.phase == 'pending' and not task.invalid)

    def watch_pointer(self, row, background, in_callback, line=None):
        """Measured once, at a person's wall on 2.1.331 (Dec 15, the recogniser bound to the record's place): the
        seat's own watch completion, absorbed mid-turn in form A outside any failed callback; the turn's one direct
        Bash foreground call (its one block's caller exactly {'type': 'direct'}); right after it, the session's metadata run in its order (METADATA_RUN), every row
        untimed, versionless and of this session; right after its latch, the exact bridge pointer of this session;
        right after that, the notice's own remove (advance). Follows the run row by row, and returns True only for
        that pointer. Any other row on the way, a part of the run missing or out of order, another foreground, a
        second pointer or no remove after it holds, as before. Nothing of the absorption's own steps moves here.
        Every step lies on the physical line right after the last (LINE, as the queue's ledger observed it): the
        measured interval had no other line, so a gap, whether a data-flow row, a blank or an unread line that no
        reader hands to this queue, resets the candidate, and so does a step whose line the walk did not give."""
        kind = row.get('type')
        last, self.line = self.line, None
        if (not self.watch_owned() or self.remove_first or in_callback or self.removal is not None
                or row.get('isSidechain')):
            self.run = None
            return False
        if kind == 'assistant':
            self.run = (0 if BashAbsorption.root(row, background.session, background.binding)
                        and foreground_bash(row, None) is not None
                        and row['message']['content'][0].get('caller') == {'type': 'direct'}
                        and line is not None else None)
            self.line = line if self.run is not None else None
            return False
        run = self.run
        self.run = None
        if run is None or last is None or line != last + 1:
            return False
        if (run < len(METADATA_RUN) and kind == METADATA_RUN[run] and 'timestamp' not in row
                and 'version' not in row and row.get('sessionId') == background.session):
            self.run, self.line = run + 1, line
            return False
        if run == len(METADATA_RUN) and run_bridge(row, METADATA_RUN[-1], background.session):
            self.line = line  # the remove must lie on the next line (advance)
            return True
        return False

    def settles(self, row, at, pending, background):
        """Whether advance would return 'settled' on ROW now, changing nothing: its gates for a queued_command
        attachment (owned, not bookkeeping, a main-chain row, any companion input already attached, no pointer still
        awaiting its remove), then that final step itself, attachment."""
        value = row.get('attachment')
        return (row.get('type') == 'attachment' and isinstance(value, dict) and value.get('type') == 'queued_command'
                and not self.pointer and self.owns(self.task, pending, background, self.shell)
                and not self.bookkeeping(row, background.session, background.binding)
                and not (self.late and self.removal is None and late_bookkeeping(row, background.session))
                and row.get('isSidechain') is False and (self.companion is None or self.companion_attached)
                and self.attachment(row, at, pending, background.session, background.binding))

    @staticmethod
    def bookkeeping(row, session, binding=UNBOUND):
        """The bookkeeping measured around an absorbed watch notice, before its opening row as after it: the watch
        reader's own-session metadata, a file-history delta and the deferred_tools_record attachment."""
        kind, value = row.get('type'), row.get('attachment')
        if kind == ROUTE_KIND:  # 2.1.351's route row, in its measured form, where this reading admits that release
            return route_row(row, session) and bool(ORDINARY_VERSIONS & binding.versions('watch', (LINKED_VERSION,)))
        if kind in WATCH_METADATA:
            return (row.get('version') in (None, *binding.versions('watch', (LINKED_VERSION,)))
                    and not row.get('isSidechain')
                    and row.get('sessionId') == session)
        if kind == 'file-history-delta':
            return row.get('sessionId', session) == session
        return (kind == 'attachment' and row.get('isSidechain') is False and isinstance(value, dict)
                and value.get('type') == 'deferred_tools_record' and BashAbsorption.root(row, session)
                and native_task_id(row.get('uuid')))

    @staticmethod
    def turn_assistant(row, at, session, binding=UNBOUND):
        message = row.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        return (at is not None and BashAbsorption.root(row, session, binding) and native_task_id(row.get('uuid'))
                and row.get('madeBy') == 'model' and isinstance(message, dict) and message.get('role') == 'assistant'
                and message.get('stop_reason') == 'tool_use' and isinstance(content, list) and bool(content)
                and all(isinstance(block, dict) and block.get('type') in ('thinking', 'tool_use') for block in content))

    def request_text(self, row, at, session, binding=UNBOUND):
        if (self.assistant is None or at is None or not BashAbsorption.root(row, session, binding)
                or row.get('madeBy') != 'model'
                or (row.get('parentUuid'), row.get('requestRef')) != self.assistant
                or row.get('uuid') == row['parentUuid']):
            return False
        block = BashAbsorption.assistant_block(row)
        return block is not None and block.get('type') == 'text' and isinstance(block.get('text'), str)

    @staticmethod
    def turn_result(row, at, session, binding=UNBOUND):
        result = root_tool_result(row)
        return (result is not None and at is not None and BashAbsorption.root(row, session, binding)
                and native_task_id(row.get('uuid')) and native_task_id(result.get('tool_use_id'))
                and native_task_id(row.get('sourceToolAssistantUUID'))
                and row.get('parentUuid') == row['sourceToolAssistantUUID'] != row['uuid'])

    def attachment(self, row, at, pending, session, binding=UNBOUND):
        slug, value = row.get('slug'), row.get('attachment')
        return (self.removal is not None and self.result is not None and at is not None and self.timed(at, pending)
                and isinstance(value, dict) and when(value.get('timestamp')) == at
                and row.keys() in (ABSORBED_ATTACHMENT_KEYS, ABSORBED_ATTACHMENT_KEYS | {'slug'})
                and (slug is None and 'slug' not in row or isinstance(slug, str) and bool(slug))
                and BashAbsorption.root(row, session, binding) and row['parentUuid'] == self.result
                and row['uuid'] != self.result and absorbed_attachment(row, pending.text, self.removal))


    @staticmethod
    def timed(at, pending):
        """The attachment's time, which its own timestamp must repeat: the enqueue's, or at most 1 ms before it.
        Measured in every form on 2.1.331: the late-bound watch, remove-first Bash with the cwd acknowledgement, and
        a registered watch's own completion in the plain form each led by 1 ms."""
        return pending.at - LATE_ATTACHMENT_LEAD <= at <= pending.at


LATE_ATTACHMENT_LEAD = timedelta(milliseconds=1)


def turn_place(row):
    """(turnPromptId, turnIndex, promptIndex) of an input row: a string and two integers, each None where absent or
    of another type."""
    position = row.get('turnPosition')
    position = position if isinstance(position, dict) else {}
    identity = row.get('turnPromptId')
    indexes = position.get('turnIndex'), position.get('promptIndex')
    return (identity if isinstance(identity, str) and identity else None,
            *(value if type(value) is int else None for value in indexes))


def late_bookkeeping(row, session):
    """The kind of one of the two session bookkeeping rows measured only in the late-bound form's metadata run, on
    its exact own-session shape, field types and widths; else None. They carry no conversation, task or launch
    identity, and this form alone reads them."""
    kind = row.get('type')
    if session is None or row.get('sessionId') != session:
        return None
    if kind == 'history-suppression':
        shaped = (row.keys() == {'type', 'sessionId', 'cause', 'ts'} and row['cause'] == 'migration'
                  and when(row['ts']) is not None)
    else:
        shaped = (kind == 'bridge-session' and row.keys() == BRIDGE_KEYS | {'noHistoryBackfill'}
                  and type(row['lastSequenceNum']) is int and row['lastSequenceNum'] == 0
                  and row['noHistoryBackfill'] is True
                  and all(isinstance(row[key], str) and len(row[key]) == width for key, width in (
                      ('bridgeSessionId', 28), ('ownerAccountUuid', 36), ('ownerOrganizationUuid', 36))))
    return kind if shaped else None


@dataclass
class EarlyWatchBinding:
    """The seat's own watch completion enqueued before the rows of the call that started that watch.

    Measured once on 2.1.331 (a person's seat): the watch returned within seconds, so its completion was enqueued
    and then, in file order, the same request's thinking row, a text row, the Bash call that started the watch and
    its result naming the task, each timed before the enqueue. Only that bounded prefix is held, row by row: the
    notice stays pending, so nothing is settled and no idle is proved. The adjacent result must bind the seat's own
    registered watch to exactly this notice; the next row must be the same request's next tool call, and from it the
    measured absorption reads the rest, the remove, the closing result and the attachment, on every equality it
    already proves. Any other row, order, binding or a second notice leaves the queue unknown."""

    thinking: str
    request: tuple[str, str]  # the request's requestId and requestRef, shared by every row of the prefix
    step: str = 'text'  # the row expected next: text, call, result, then bound
    text: str | None = None
    call: str | None = None
    called_at: datetime | None = None
    result: str | None = None
    acknowledged_at: datetime | None = None
    watch: 'TaskNoticeAbsorption | None' = None

    @staticmethod
    def request_of(row):
        request = row.get('requestId'), row.get('requestRef')
        return request if all(native_task_id(part) for part in request) else None

    @staticmethod
    def blocks(row, at, session, kind, binding=UNBOUND):
        """The row's one block when it is a root model row of the measured shape with exactly that block."""
        message = row.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if (row.get('type') != 'assistant' or row.get('isSidechain') is not False or at is None
                or not BashAbsorption.root(row, session, binding) or not native_task_id(row.get('uuid'))
                or row.get('madeBy') != 'model' or not isinstance(message, dict)
                or message.get('role') != 'assistant' or message.get('stop_reason') != 'tool_use'
                or not isinstance(content, list) or len(content) != 1
                or not isinstance(content[0], dict) or content[0].get('type') != kind
                or row.keys() & {'sourceToolAssistantUUID', 'promptId'}):
            return None
        return content[0]

    @classmethod
    def start(cls, row, at, pending, background):
        """Only on the request's thinking row, with nothing yet known of the notice's call."""
        call = pending.notice.call
        if (pending.notice.kind != 'bash' or pending.dequeued_at is not None or pending.absorption is not None
                or pending.completion is not None or not native_task_id(call) or not native_task_id(pending.notice.task)
                or call in background.tasks or call in background.calls or call in background.unknown_calls
                or call in background.early or pending.notice.task in background.task_calls):
            return None
        block = cls.blocks(row, at, background.session, 'thinking', background.binding)
        request = cls.request_of(row)
        if block is None or not isinstance(block.get('thinking'), str) or request is None or at >= pending.at:
            return None
        return cls(row['uuid'], request)

    def written(self):
        return {self.thinking, self.text, self.call, self.result} - {None}

    def advance(self, row, at, pending, background, *, complete):
        """'ordinary' for each row of the prefix, 'bound' on the row after the binding result, else None.

        Every prefix row is timed before the enqueue though written after it, and names the row before it as its
        parent: each a row of its own."""
        if not complete:
            return None
        session, notice = background.session, pending.notice
        if self.step != 'bound' and (at is None or at >= pending.at or row.get('uuid') in self.written()):
            return None
        if self.step == 'text':
            block = self.blocks(row, at, session, 'text', background.binding)
            if (block is None or not isinstance(block.get('text'), str) or row.get('parentUuid') != self.thinking
                    or self.request_of(row) != self.request):
                return None
            self.text, self.step = row['uuid'], 'call'
            return 'ordinary'
        if self.step == 'call':
            block = self.blocks(row, at, session, 'tool_use', background.binding)
            arguments = block.get('input') if block is not None else None
            command = arguments.get('command') if isinstance(arguments, dict) else None
            if (block is None or block.get('name') != 'Bash' or block.get('id') != notice.call
                    or not isinstance(arguments, dict) or arguments.get('run_in_background') is not True
                    or not isinstance(command, str) or command not in background.watch_commands
                    or row.get('parentUuid') != self.text or self.request_of(row) != self.request
                    or notice.call in background.calls or notice.call in background.tasks):
                return None
            self.call, self.called_at, self.step = row['uuid'], at, 'result'
            return 'ordinary'
        if self.step == 'result':
            result = root_tool_result(row)
            outcome = row.get('toolUseResult')
            if (not TaskNoticeAbsorption.turn_result(row, at, session, background.binding)
                    or row.get('isSidechain') is not False
                    or row['sourceToolAssistantUUID'] != self.call or result.get('tool_use_id') != notice.call
                    or not isinstance(outcome, dict) or outcome.get('backgroundTaskId') != notice.task
                    or not native_task_id(row.get('promptId'))):
                return None
            self.result, self.acknowledged_at, self.step = row['uuid'], at, 'bound'
            return 'ordinary'  # the background reader binds the task from this row, after this queue reads it
        # The binding: exactly this prefix registered the seat's own watch, for exactly the pending notice.
        task = background.tasks.get(notice.call)
        if (row.get('uuid') in self.written() or not TaskNoticeAbsorption.owns(task, pending, background)
                or task.called_at != self.called_at or task.acknowledged_at != self.acknowledged_at or task.started != self.acknowledged_at
                or task.inbox_watch_started != self.called_at or background.task_calls.get(notice.task) != notice.call
                or self.blocks(row, at, session, 'tool_use', background.binding) is None
                or row.get('parentUuid') != self.result
                or self.request_of(row) != self.request):
            return None
        watch = TaskNoticeAbsorption(task, {}, late=True)
        if watch.advance(row, at, pending, background, complete=True) != 'ordinary':
            return None
        self.watch = watch
        return 'bound'


@dataclass
class WatchCompletion:
    task: Task
    text: str
    enqueued_at: datetime
    turn: RootTurn
    phase: str
    foreground: ForegroundBash | None = None
    disposed_at: datetime | None = None
    command: str | None = None
    delivery: str | None = None
    parent: str | None = None
    parent_at: datetime | None = None
    earlier: tuple | None = None  # (call, row): a call of the turn dated before the enqueue, written after it
    enqueue_row: int | None = None
    remove_row: int | None = None
    enqueue_index: int | None = None  # the enqueue's ordinal (QueueLedger.count): the wall move alone


@dataclass(frozen=True)
class AbsorbedWatch:
    task: str
    output: str
    called_at: datetime
    acknowledged_at: datetime
    enqueued_at: datetime
    cwd: str | None


ABSORBED_KEYS = QUEUE_KEYS | {'content', 'reason', 'commandUuid', 'deliveryId'}
QUEUED_COMMAND_KEYS = frozenset({'type', 'prompt', 'source_uuid', 'delivery_id', 'commandMode', 'origin', 'rowSource',
                                 'runId', 'timestamp'})
COMPANION_GAP = timedelta(milliseconds=1)  # the notice's remove after its companion input's, measured on 2.1.331
ABSORBED_LEAD = timedelta(milliseconds=1)  # 2.1.331 dates the queued attachment at the enqueue or 1 ms before it


def mid_turn_removal(row, text) -> bool:
    """2.1.331's removal of a queued notice into the running turn: its exact text and its two distinct ids."""
    return (row.get('type') == 'queue-operation' and row.get('operation') == 'remove' and row.keys() == ABSORBED_KEYS
            and row['reason'] == 'absorbed_mid_turn' and row['content'] == text
            and native_task_id(row['commandUuid']) and native_task_id(row['deliveryId'])
            and row['commandUuid'] != row['deliveryId'])


def absorbed_record(row, text, command, delivery, enqueued_at, at) -> bool:
    """2.1.331's record of an absorbed notice in its turn: the same prompt and ids, its own time the row's, at the
    enqueue or up to 1 ms before it."""
    value = row.get('attachment')
    return (row.get('type') == 'attachment' and isinstance(value, dict) and native_task_id(row.get('uuid'))
            and row.get('dataFlowOn') is True and 'rowSource' not in row and value.keys() == QUEUED_COMMAND_KEYS
            and value['type'] == 'queued_command' and value['commandMode'] == 'task-notification'
            and value['origin'] == {'kind': 'task-notification', 'producer': 'session-task'}
            and value['rowSource'] == 'recorded' and isinstance(value['runId'], str) and bool(value['runId'])
            and value['prompt'] == text and value['source_uuid'] == command and value['delivery_id'] == delivery
            and when(value['timestamp']) == at and enqueued_at - ABSORBED_LEAD <= at <= enqueued_at)


class WatchCompletionQueue:
    """The measured dispositions for a completed root inbox watch: dequeued at its turn's end, or absorbed into the
    running turn, settled by its own three rows (absorb)."""

    def __init__(self, background):
        self.background = background
        self.session = background.session
        self.version = None
        self.turn = None
        self.foreground = None
        self.pending = None
        self.unknown = False
        self.causes = set()
        self.unproved = []  # (cause, completions, ordinal of the row that left them unproved): the wall move alone
        self.position = None  # the reader's current row ordinal (QueueLedger.count), where the reader gives one
        self.absorbed = None
        self.absorbed_receipt = None  # task, turn and exact native absorption members for requested refresh
        self.received = None  # the latest callback's root and exact owned watch task
        self.absorbing = []  # completions absorbed mid-turn, each waiting for its own removal and queued attachment

    @property
    def waiting(self):
        """A completion this queue holds: pending, or absorbed into the running turn and waiting for its proof."""
        return self.pending is not None or bool(self.absorbing)

    def hold_details(self):
        causes = set(self.causes)
        if self.pending is not None:
            causes.add(f'{self.pending.phase} pending')
        if self.absorbing:
            causes.add('absorbed pending')
        return sorted(causes)

    def absorbed_watch(self):
        if self.absorbed is None:
            return None
        task, at = self.absorbed
        if (task.invalid or task.undated_evidence or task.call in self.background.unknown_calls
                or not task.watch.exact_acknowledgement):
            return None
        return AbsorbedWatch(task.task, task.watch.output, task.called_at, task.acknowledged_at, at, task.watch.cwd)

    def take(self, row, at, *, queue_empty, task_queue_empty):
        """Return ordinary, private, or the start of a native callback turn."""
        if self.absorbing and (settled := self.absorb(row, at)) is not None:
            return settled
        if self.pending is not None:
            disposition = self.advance(self.pending, row, at)
            if disposition is not None:
                if disposition == 'turn':
                    self.turn = self.foreground = None
                return disposition
            if self.pending.phase in ABSORBABLE and self.pending.disposed_at is None or self.pending.phase in (
                    'result', 'attachment'):
                # Not dequeued at its turn's end: the turn works on, and the completion can only be absorbed into it.
                self.absorbing.append(self.pending)
                self.pending = None
                if (settled := self.absorb(row, at)) is not None:
                    return settled
            else:
                self.causes.add(f'{self.pending.phase} unproved')
                self.unproved.append((f'{self.pending.phase} unproved', (self.pending,), self._position()))
                self.pending, self.unknown = None, True
        if self.absorbing and self.leaves_turn(row):
            # The turn ended, or another began, before a completion absorbed into it was proved.
            self.causes.add('absorbed unproved')
            self.unproved.append(('absorbed unproved', tuple(self.absorbing), self._position()))
            self.absorbing, self.unknown = [], True
        self.track_turn(row, at)
        if not row.get('isSidechain') and 'version' in row:
            self.version = row_version(row)
        binding = self.background.binding
        if (not literal(self.version, binding.versions('watch', DEQUEUE_VERSIONS)) or self.turn is None
                or not queue_empty
                or not task_queue_empty
                or row.get('type') != 'queue-operation' or row.get('operation') != 'enqueue'
                or row.keys() != QUEUE_KEYS | {'content'} or row['sessionId'] != self.session or at is None):
            return 'ordinary'
        text = row['content']
        notice = linked_notice(text)
        if notice is None or notice.kind != 'bash':
            return 'ordinary'
        task = self.background.tasks.get(notice.call)
        watch = task.watch if task is not None else None
        if (watch is None or task.task != notice.task or task.version != self.version
                or task.version not in binding.versions('watch', WATCH_ARM_VERSIONS) or task.phase != 'pending'
                or task.invalid or task.call in self.background.unknown_calls or at < task.latest
                or not native_task_id(watch.prompt) or at <= self.turn.started or notice.output != watch.output
                or text != shell_notice_text(task, 'completed')):
            return 'ordinary'
        if self.turn.prompt == watch.prompt and not self.background.calls and self.turn.started <= task.called_at:
            self.pending = WatchCompletion(task, text, at, self.turn, 'dequeue')
        elif (self.turn.prompt != watch.prompt and task.acknowledged_at < self.turn.started
              and binding.measured('watch', task.version) == LINKED_VERSION):  # the absorbed forms: on it alone
            foreground = self.foreground
            if foreground is not None and self.turn.started <= foreground.started < at:
                self.pending = WatchCompletion(task, text, at, self.turn, 'remove', foreground)
            elif not self.background.calls:
                # Native output can persist the enqueue before the already-running Bash call.
                self.pending = WatchCompletion(task, text, at, self.turn, 'foreground')
        if self.pending is None:
            return 'ordinary'
        self.pending.enqueue_row = id(row)
        self.pending.enqueue_index = self._position()
        return 'private'

    def _position(self):
        return self.position() if self.position is not None else None

    def root(self, row):
        versions = self.background.binding.versions('root-turn', TYPED_PROMPT_VERSIONS)
        return (literal(row.get('version'), versions) and linked_root(row, self.session)
                and row.get('session_id', self.session) == self.session)

    def absorb(self, row, at):
        """The three-row proof of a completion absorbed mid-turn (measured on 2.1.331): its enqueue, already read; the
        absorbed_mid_turn removal with its exact text and ids; then the queued_command attachment with the same prompt
        and ids, at the enqueue or 1 ms before it, root and in the same root turn. The completion is settled at that
        attachment; whether the turn has ended stays its turn reader's alone. Two may be absorbed together, and a
        second may be enqueued before the first is removed."""
        if row.get('sessionId') != self.session or at is None:
            return None
        for entry in list(self.absorbing):
            if entry.task.invalid or entry.task.phase != 'pending' or entry.task.call in self.background.unknown_calls:
                continue
            if entry.command is None:
                if mid_turn_removal(row, entry.text) and at > entry.enqueued_at:
                    entry.command, entry.delivery, entry.disposed_at = row['commandUuid'], row['deliveryId'], at
                    entry.remove_row = id(row)
                    return 'private'
            elif (self.root(row) and row.get('version') == entry.task.version
                  and absorbed_record(row, entry.text, entry.command, entry.delivery, entry.enqueued_at, at)):
                self.absorbing.remove(entry)
                self.settle_absorbed(entry, row)
                return 'private'
        return None

    def leaves_turn(self, row):
        """A row that ends the root turn the absorbed completions belong to, or begins another."""
        if row.get('isSidechain'):
            return False
        if row.get('type') == 'system' and row.get('subtype') in ('turn_duration', 'compact_boundary'):
            return True
        prompts = {entry.turn.prompt for entry in self.absorbing}
        return (row.get('type') == 'user' and isinstance(row.get('promptId'), str) and row['promptId'] not in prompts
                and row.get('promptSource') == 'typed')

    def track_turn(self, row, at):
        """Retain only the typed root prompt and foreground Bash relevant to a watch enqueue."""
        kind = row.get('type')
        if kind == 'system' and row.get('subtype') in ('turn_duration', 'compact_boundary'):
            self.turn = self.foreground = None
        if kind not in ('user', 'assistant'):
            return
        if not self.root(row) or at is None:
            self.turn = self.foreground = None
            return
        message = row.get('message')
        if not isinstance(message, dict):
            self.turn = self.foreground = None
            return
        content = message.get('content')
        if kind == 'user':
            self.foreground = None
            if root_tool_result(row):
                return
            prompt = row.get('promptId')
            self.turn = (RootTurn(prompt, at) if native_task_id(prompt) and row.get('turnPromptId') == prompt
                         and row.get('origin') == {'kind': 'human'} and row.get('promptSource') == 'typed'
                         and row.get('turnOrigin') == 'human' and message.get('role') == 'user'
                         and isinstance(content, str) and content else None)
        elif self.turn is not None and isinstance(content, list):
            calls = [block for block in content if isinstance(block, dict) and block.get('type') == 'tool_use']
            if calls:
                self.foreground = foreground_bash(row, at) if self.foreground is None else None

    def advance(self, pending, row, at):
        if pending.task.invalid or pending.task.phase != 'pending' or pending.task.call in self.background.unknown_calls:
            return None
        kind, phase = row.get('type'), pending.phase
        if kind == 'queue-operation':
            return self.queue_disposition(pending, row, at)
        if row.get('sessionId') != self.session:
            return None
        if phase in ('dequeue', 'last-answer') and kind == 'data-flow-records' and 'version' not in row:
            return 'ordinary'
        if not self.root(row) or row.get('version') != pending.task.version or at is None:
            return None
        if phase == 'dequeue' and total_tokens_attachment(row) and at <= pending.enqueued_at:
            return 'ordinary'
        if phase == 'foreground' and pending.turn.started <= at < pending.enqueued_at:
            foreground = foreground_bash(row, at)
            if foreground is not None:
                pending.phase, pending.foreground = 'remove', foreground
                return 'ordinary'
            if thinking_only(row, 'tool_use') and native_task_id(row.get('uuid')):
                return 'ordinary'  # the turn's earlier thinking, written after the enqueue (measured on 2.1.331)
            call = earlier_call(row)
            if call is not None and pending.earlier is None:
                pending.earlier = call  # another earlier call of the turn: its result must be earlier too
                return 'ordinary'
            result = root_tool_result(row)
            if (pending.earlier is not None and result is not None and result.get('tool_use_id') == pending.earlier[0]
                    and row.get('promptId') == pending.turn.prompt and native_task_id(row.get('uuid'))
                    and row.get('sourceToolAssistantUUID') == row.get('parentUuid') == pending.earlier[1]):
                pending.earlier = None
                return 'ordinary'
        if (phase == 'remove' and pending.disposed_at is None and at < pending.enqueued_at
                and self.earlier_result(pending, row)):
            # That call ended before the enqueue: it was not running then, and the notice waits for its turn's end.
            pending.phase, pending.foreground = 'foreground', None
            return 'ordinary'
        if phase == 'result' and self.first_result(pending, row, at):
            pending.phase, pending.parent = 'attachment', row['uuid']
            return 'ordinary'
        if phase == 'attachment' and self.queued_attachment(pending, row, at):
            self.settle_absorbed(pending, row)  # settled at its own proof; its turn's end is the turn reader's
            self.pending = None
            return 'private'
        if phase == 'last-answer' and kind == 'assistant':
            if not native_task_id(row.get('uuid')) or at <= pending.enqueued_at:
                return None
            if phase == 'last-answer' and thinking_only(row, 'end_turn') and at <= pending.disposed_at:
                return 'ordinary'  # the final answer's thinking row, before its text (measured on 2.1.331)
            message = row.get('message')
            if not isinstance(message, dict) or message.get('role') != 'assistant':
                return None
            if (message.get('stop_reason') == 'end_turn' and isinstance(message.get('content'), list)
                    and message['content']
                    and all(isinstance(block, dict) and block.get('type') == 'text' for block in message['content'])):
                pending.parent, pending.parent_at = row['uuid'], at
                if phase == 'last-answer':
                    if at > pending.disposed_at:
                        return None
                    pending.phase = 'duration'
            else:
                return None
            return 'ordinary'
        if phase == 'duration' and kind == 'system' and row.get('subtype') == 'turn_duration':
            if (pending.parent is None or row.get('parentUuid') != pending.parent or at < pending.parent_at
                    or not native_task_id(row.get('uuid')) or type(row.get('durationMs')) is not int
                    or row['durationMs'] <= 0):
                return None
            if at <= pending.disposed_at:
                pending.phase, pending.parent = 'callback', row['uuid']
                return 'ordinary'
            return None
        if (phase == 'callback' and kind == 'user' and at > pending.disposed_at
                and row.get('parentUuid') == pending.parent and row.get('promptId') != pending.turn.prompt
                and native_task_id(row.get('uuid'))
                and linked_user_notice(row, own_shell=True,
                                       versions=self.background.binding.versions('watch', DEQUEUE_VERSIONS))
                is not None
                and row['message']['content'] == pending.text and 'queueTranscriptOnly' not in row):
            self.received = row['uuid'], pending.task, pending.enqueued_at
            self.end(pending)
            return 'turn'
        return None

    def queue_disposition(self, pending, row, at):
        if row.get('sessionId') != self.session or at is None or at <= pending.enqueued_at:
            return None
        # A watch armed in an earlier turn that completes as a later typed turn ends is dequeued there, as one armed
        # in that turn is (measured on 2.1.331): the 'foreground' phase found no foreground call before it.
        if (pending.phase in ('dequeue', 'foreground') and row.get('operation') == 'dequeue'
                and row.keys() == QUEUE_KEYS and pending.earlier is None):
            pending.phase, pending.disposed_at = 'last-answer', at
            return 'private'
        if (pending.phase == 'remove' and row.get('operation') == 'remove'
                and row.keys() == QUEUE_KEYS | {'content', 'reason', 'commandUuid', 'deliveryId'}
                and row['reason'] == 'absorbed_mid_turn' and row['content'] == pending.text
                and native_task_id(row['commandUuid']) and native_task_id(row['deliveryId'])
                and row['commandUuid'] != row['deliveryId']):
            pending.phase, pending.disposed_at = 'result', at
            pending.remove_row = id(row)
            pending.command, pending.delivery = row['commandUuid'], row['deliveryId']
            return 'private'
        return None

    @staticmethod
    def earlier_result(pending, row):
        result = root_tool_result(row)
        foreground = pending.foreground
        return (result is not None and foreground is not None and result.get('tool_use_id') == foreground.call
                and row.get('promptId') == pending.turn.prompt and native_task_id(row.get('uuid'))
                and row.get('sourceToolAssistantUUID') == row.get('parentUuid') == foreground.row)

    @staticmethod
    def first_result(pending, row, at):
        # The result is filed after removal, with a slightly earlier timestamp.
        result = root_tool_result(row)
        foreground = pending.foreground
        return (result is not None and result.get('tool_use_id') == foreground.call
                and result.get('is_error') is False and row.get('promptId') == pending.turn.prompt
                and row.get('sourceToolAssistantUUID') == row.get('parentUuid') == foreground.row
                and native_task_id(row.get('uuid')) and pending.enqueued_at < at < pending.disposed_at)

    @staticmethod
    def queued_attachment(pending, row, at):
        # The attachment is filed beside that result and retains the enqueue time.
        value = row.get('attachment')
        return (row.get('type') == 'attachment' and isinstance(value, dict) and row.get('parentUuid') == pending.parent
                and native_task_id(row.get('uuid')) and at == pending.enqueued_at
                and row.get('dataFlowOn') is True and 'rowSource' not in row
                and value.keys() == {'type', 'prompt', 'source_uuid', 'delivery_id', 'commandMode', 'origin',
                                     'rowSource', 'runId', 'timestamp'}
                and value['type'] == 'queued_command' and value['commandMode'] == 'task-notification'
                and value['origin'] == {'kind': 'task-notification', 'producer': 'session-task'}
                and value['rowSource'] == 'recorded' and isinstance(value['runId'], str) and bool(value['runId'])
                and value['prompt'] == pending.text and value['source_uuid'] == pending.command
                and value['delivery_id'] == pending.delivery and when(value['timestamp']) == at)

    def end(self, pending):
        self.background.end(pending.task, 'completed', pending.enqueued_at)
        self.pending = None

    def settle_absorbed(self, entry, row):
        """An absorbed completion, proved by its own rows: its task ends, and its absorption is recorded."""
        self.background.end(entry.task, 'completed', entry.enqueued_at)
        self.absorbed = entry.task, entry.enqueued_at
        self.absorbed_receipt = entry, row.get('uuid')


def earlier_call(row):
    """(call id, row uuid) of a root assistant row making one foreground tool call other than Bash, or None."""
    message = row.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if (row.get('type') != 'assistant' or not isinstance(message, dict) or message.get('stop_reason') != 'tool_use'
            or not native_task_id(row.get('uuid')) or not isinstance(content, list) or len(content) != 1
            or not isinstance(content[0], dict)):
        return None
    block = content[0]
    arguments = block.get('input')
    if (block.get('type') == 'tool_use' and native_task_id(block.get('id')) and block.get('name') != 'Bash'
            and isinstance(arguments, dict) and not arguments.get('run_in_background')):
        return block['id'], row['uuid']
    return None


def foreground_bash(row, at):
    message = row.get('message')
    if (row.get('type') != 'assistant' or not isinstance(message, dict) or message.get('role') != 'assistant'
            or message.get('stop_reason') != 'tool_use' or not native_task_id(row.get('uuid'))):
        return None
    content = message.get('content')
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        return None
    block = content[0]
    args = block.get('input')
    if (block.get('type') == 'tool_use' and block.get('name') == 'Bash' and native_task_id(block.get('id'))
            and isinstance(args, dict) and isinstance(args.get('command'), str)
            and args.get('run_in_background', False) is False):
        return ForegroundBash(block['id'], row['uuid'], at)
    return None


def tool_calls(row, session):
    """The call ids of a root assistant row's tool_use blocks, when it names its own row."""
    message = row.get('message')
    if (row.get('type') != 'assistant' or not linked_root(row, session) or not native_task_id(row.get('uuid'))
            or not isinstance(message, dict) or not isinstance(message.get('content'), list)):
        return frozenset()
    return frozenset(block['id'] for block in message['content'] if isinstance(block, dict)
                     and block.get('type') == 'tool_use' and native_task_id(block.get('id')))


def root_tool_result(row):
    message = row.get('message')
    if row.get('type') == 'user' and isinstance(message, dict) and message.get('role') == 'user':
        content = message.get('content')
        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get('type') == 'tool_result'):
            return content[0]
    return None


def total_tokens_attachment(row):
    value = row.get('attachment')
    return row.get('type') == 'attachment' and isinstance(value, dict) and value.get('type') == 'total_tokens_reminder'


# -- a 2.1.351 restart's grouped stop ---------------------------------------------------------------------------------

GROUPED_RESTART_VERSIONS = frozenset({'2.1.351'})  # this joiner's own literal gate, independent of any binding
GROUPED_UNPROVED = 'grouped-restart-unproved'  # a hold cause: the join, or its proof at the reading, is not whole


@dataclass(frozen=True)
class GroupedTask:
    """One killed task of a grouped stop, as the record gave it at the join: its call and its own dates."""
    call: str
    called_at: datetime
    acknowledged_at: datetime
    latest: datetime


@dataclass(frozen=True)
class GroupedFacts:
    """What the record alone says of one completed grouped stop (GroupedRestart): plain values, proved again at every
    reading against the record's immediately previous launch (claude_watch.grouped_restarts). Never credit alone."""
    tasks: tuple  # GroupedTask, one per killed task, in their killed order: every task pending at the join
    turn_end: datetime  # the old turn's end, which the carrier names as its parent
    killed: tuple  # each killed enqueue's time, in order
    stopped_at: datetime  # the grouped stopped notice's enqueue
    carrier_at: datetime
    version: str
    routes: int  # api-request-route rows inside the join, at its two measured places: bookkeeping, counted

    @property
    def calls(self):
        return tuple(task.call for task in self.tasks)


class GroupedRestart:
    """Measured on 2.1.351 (m352): a resumed process stops the previous launch's running root Bash tasks as a group.
    After the old turn's end (turn_duration) and its checkpoint (this session's last-prompt naming it, then its
    cost-state), on an empty queue: one killed notice enqueued for each running task, each the measured killed form of
    a distinct pending, valid, dated root Bash task of the old launch, uniquely and exactly acknowledged, called no
    later than the turn's end; then as many plain dequeues; then one grouped stopped notice (aggregate_stopped_text:
    distinct task labels, a summary and a note) and its plain dequeue; then its transcript-only carrier, parented to
    the old turn's end, carrying that notice's text, on the same release. Every dated row of it is in time order. An
    api-request-route row (route_row: its measured key set, the credential's presence alone) may stand once at each of
    the two places it was measured (between the last-prompt and the cost-state, and between the stop's dequeue and the
    carrier): bookkeeping, proved by the join's own 2.1.351 rows around it, and counted.

    At the carrier, the whole pending set is accounted for: every task still pending is one the join killed, and the
    reading holds no unanswered call, unknown call, unbound or early task; otherwise the join fails. The grouped
    notice's labels are never counted against the kills or bound to a task. Any other row inside the join, a new turn,
    root, answer or second notice, or a row another reader took privately (interrupt), ends it as a failure, which
    holds. A completed join settles the killed tasks as ended by the relaunch, and is credited only where the reading
    proves it again (claude_watch.grouped_restarts). Rows of any other release are never taken: every 2.1.331
    reading is unchanged."""

    def __init__(self, background):
        self.background, self.session = background, background.session
        self.completed, self.failures = [], []
        self._clear()

    def _clear(self):
        self.phase, self.turn_end, self.tasks, self.killed, self.dequeued = 'idle', None, [], [], 0
        self.stopped, self.routes, self.version, self.last_at = None, set(), None, None

    @property
    def pending(self):
        return self.phase in ('kills', 'dequeues', 'stop-dequeue', 'carrier')

    @property
    def unknown(self):
        return bool(self.pending or self.failures or self.completed)

    def _fail(self, at):
        self.failures.append(at)
        self._clear()

    def interrupt(self, at):
        """Another reader took a row privately while this join was open: no join spans a row it did not read."""
        if self.pending:
            self._fail(at)
        elif self.phase != 'idle':
            self._clear()

    def _route(self, row, place):
        if not route_row(row, self.session) or place in self.routes:
            return False
        self.routes.add(place)
        return True

    def _ordered(self, at):
        """A dated row of the join, no earlier than the last: every step keeps time order."""
        if at is None or (self.last_at is not None and at < self.last_at):
            return False
        self.last_at = at
        return True

    def take(self, row, at, *, queue_empty):
        """One complete row in record order. True where the row is this join's own (private: no input, no queue
        operation of the ordinary readers); False otherwise."""
        try:
            return self._take(row, at, queue_empty=queue_empty)
        except (TypeError, ValueError, KeyError, AttributeError):
            if self.pending:
                self._fail(at)
            else:
                self._clear()
            return False

    def _take(self, row, at, *, queue_empty):
        kind, phase = row.get('type'), self.phase
        if phase in ('kills', 'dequeues', 'stop-dequeue', 'carrier'):
            return self._advance(row, at)
        # Before the kills: the old turn's end and its checkpoint, of this session.
        if (kind == 'system' and row.get('subtype') == 'turn_duration' and linked_root(row, self.session)
                and literal(row.get('version'), GROUPED_RESTART_VERSIONS) and at is not None
                and native_task_id(row.get('uuid'))):
            self._clear()
            self.phase, self.turn_end, self.version, self.last_at = 'turn-end', (at, row['uuid']), row['version'], at
            return False
        if (phase == 'turn-end' and row.get('sessionId') == self.session
                and BashRelaunchQueue.last_prompt(row, self.turn_end[1])):
            self.phase = 'last-prompt'
            return False
        if phase == 'last-prompt' and self._route(row, 'early'):
            return False
        if phase == 'last-prompt' and cost_checkpoint(row) and row['sessionId'] == self.session:
            self.phase = 'checkpoint'
            return False
        if phase == 'checkpoint' and queue_empty and self._kill(row, at):
            self.phase = 'kills'
            return True
        if phase != 'idle':
            self._clear()
        return False

    def _exact(self, task):
        background = self.background
        acknowledged = (task.bash_ack is not None
                        or task.watch is not None and task.watch.exact_acknowledgement is True)
        return (task.kind == 'Bash' and acknowledged and background.tasks.get(task.call) is task
                and sum(1 for other in background.tasks.values() if other.task == task.task) == 1
                and None not in (task.called_at, task.acknowledged_at, task.latest)
                and task.called_at <= task.acknowledged_at <= task.latest <= self.turn_end[0])

    @staticmethod
    def _killed_text(task):
        """The measured killed text of TASK from its one proved source (m352 compared each kill to exactly this): an
        ordinary Bash task's own acknowledgement, or an exactly acknowledged watch's origin; None for anything else."""
        if task.bash_ack is not None:
            return shell_notice_text(task, 'killed', task.bash_ack)
        if task.watch is not None and task.watch.exact_acknowledgement is True:
            return shell_notice_text(task, 'killed')
        return None

    def _kill(self, row, at):
        if (row.get('type') != 'queue-operation' or row.get('operation') != 'enqueue'
                or row.keys() != QUEUE_KEYS | {'content'} or row.get('sessionId') != self.session
                or dated_row(at, row) is None or at <= self.turn_end[0]
                or (self.last_at is not None and at < self.last_at)):
            return False
        fields = notification(row['content'])
        if fields is None or fields[2:] != ('killed', None):
            return False
        task = self.background.tasks.get(fields[0])
        if (task is None or task.task != fields[1] or any(item.call == task.call for item in self.tasks)
                or not literal(task.version, GROUPED_RESTART_VERSIONS) or task.version != self.version
                or task.invalid or task.undated_evidence or task.call in self.background.unknown_calls
                or task.phase != 'pending' or not self._exact(task)
                or row['content'] != self._killed_text(task)):
            return False
        self.tasks.append(GroupedTask(task.call, task.called_at, task.acknowledged_at, task.latest))
        self.killed.append(at)
        self.last_at = at
        return True

    def _plain(self, row, at, operation):
        return (row.keys() == QUEUE_KEYS and row['type'] == 'queue-operation' and row['operation'] == operation
                and row['sessionId'] == self.session and dated_row(at, row) is not None)

    def _accounted(self):
        """At the carrier: every task still pending is one this join killed, and nothing else runs unseen."""
        background, killed = self.background, {task.call for task in self.tasks}
        pending = {task.call for task in background.tasks.values() if task.phase == 'pending'}
        return (pending == killed and not background.unknown_calls and not getattr(background, 'unbound', False)
                and not getattr(background, 'early', None) and not getattr(background, 'calls', None))

    def _advance(self, row, at):
        phase = self.phase
        if phase == 'kills' and self._kill(row, at):
            return True
        if phase in ('kills', 'dequeues') and self._plain(row, at, 'dequeue') and self._ordered(at):
            self.dequeued += 1
            if self.dequeued > len(self.tasks):
                self._fail(at)
                return False  # one dequeue more than its kills: read as ever, and the join holds
            self.phase = 'dequeues'
            return True
        if (phase == 'dequeues' and self.dequeued == len(self.tasks)
                and row.keys() == QUEUE_KEYS | {'content'} and row['type'] == 'queue-operation'
                and row['operation'] == 'enqueue' and row['sessionId'] == self.session
                and dated_row(at, row) is not None and aggregate_stopped_text(row['content']) and self._ordered(at)):
            self.stopped, self.phase = (at, row['content']), 'stop-dequeue'
            return True
        if phase == 'stop-dequeue' and self._plain(row, at, 'dequeue') and self._ordered(at):
            self.phase = 'carrier'
            return True
        if phase == 'carrier' and self._route(row, 'late'):
            return True
        if phase == 'carrier' and self._carrier(row, at) and self._accounted():
            self.completed.append(GroupedFacts(tuple(self.tasks), self.turn_end[0], tuple(self.killed),
                                               self.stopped[0], at, row['version'], len(self.routes)))
            for task in self.tasks:  # ended by the relaunch, as far as the record goes: credited only once proved
                found = self.background.tasks[task.call]
                self.background.seen(found, at)
                found.phase, found.terminal, found.latest = 'ended-by-relaunch', None, at
            self._clear()
            return True
        self._fail(at)
        return False  # any other row ends the join as a failure, which holds; the row itself is read as ever

    def _carrier(self, row, at):
        text = stopped_transcript_text(row, self.session)
        return (text is not None and text == self.stopped[1] and row.get('parentUuid') == self.turn_end[1]
                and row.get('version') == self.version and native_task_id(row.get('uuid'))
                and row['uuid'] != self.turn_end[1] and dated_row(at, row) is not None and self._ordered(at))


def grouped_sequence(rows, session, binding=UNBOUND) -> GroupedRestart:
    """The record's half of a grouped stop over decoded ROWS of SESSION, for a caller holding the record's bytes alone
    (the release check's capture): the reading's own background tasks (BackgroundBash, under BINDING) and its own
    joiner (GroupedRestart), each row given to the joiner first and, where it is not the joiner's, to the tasks, as
    the receipt walk gives them. The queue is empty where every enqueue read outside the join has its dequeue or
    removal. Returns the joiner: its completed facts, failures and whether a join is still open."""
    background = BackgroundBash(None, binding)
    background.session = session
    joiner = GroupedRestart(background)
    waiting = 0
    for row in rows:
        if not isinstance(row, dict) or row.get('isSidechain'):
            continue
        at = when(row.get('timestamp'))
        if joiner.take(row, at, queue_empty=waiting == 0):
            continue
        if row.get('type') == 'queue-operation':
            operation = row.get('operation')
            waiting = waiting + 1 if operation == 'enqueue' else max(waiting - 1, 0) if operation in (
                'dequeue', 'remove') else waiting
        background.observe(row, at)
        background.observe_tools(row, at)
    return joiner
