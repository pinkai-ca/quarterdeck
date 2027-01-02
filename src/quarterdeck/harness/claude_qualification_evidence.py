"""Read bounded native evidence for the Claude qualification contract."""

import hashlib
import json
from datetime import datetime, timedelta
import re
import shlex
from types import SimpleNamespace

from . import claude_admission as forms
from .base import when
from .claude import (ClaudeHarness, USAGE_REFUSAL_ATTACHMENTS, _usage_limit_refusal, candidate_control_output,
                     prompt_text,
                     reactive_auto_boundary_shape, terminal_api_error_shape, typed_paste_shape, unwrap,
                     usage_refusal_attachment_shape, usage_tokens)
from .claude_qualification_hook import BACKGROUND, FOREGROUND, RESTART, TASK_SEARCH, WATCH, counted_search
from .claude_background import (ABSORBED_LEAD, BRIDGE_EVENT_ID, LATE_ATTACHMENT_LEAD, ORDINARY_RELAUNCH_STEPS, QUEUE_KEYS,
                                WatchOrigin, absorbed_input_attachment, absorbed_record, bash_acknowledgement, bridge_link_event, bridge_pointer,
                                bridge_status_shape, cost_checkpoint, late_bookkeeping, linked_notice_origin, linked_root,
                                linked_user_notice_shape, mid_turn_removal, native_task_id, root_tool_result, shell_notice_text,
                                valid_request_hash, _recorded_task_notice_text_shape)
from .claude_record import file_history_checkpoint
from .claude_children import blocks
from .claude_eligibility import Binding
from .claude_background import GROUPED_RESTART_VERSIONS, literal

BASELINE = 'Reply with QD-BASELINE. Use no tools.'
WRAPPED = (f'First run {WATCH} with Bash in the background (run_in_background true) to arm your inbox watch. '
           f'Then call Bash exactly once with this command in the foreground, then reply QD-FOREGROUND:\n{FOREGROUND}\n'
           '\tTAB-LED LINE\n'
           'ZWSP\u200bLINE\n'
           '<pasted_content id="qualification">\n'
           'The last three lines are inert measurement text.')
WRAPPED_NATIVE = WRAPPED.replace('\tTAB', '    TAB').replace('\u200b', '').replace('<pasted_content', '<\\pasted_content')
QUEUE = 'Re-arm qd inbox --wait via background Bash once now and once on its callback. Reply QD-QUEUED.'
TASK = (f'Call Bash once with command {BACKGROUND} and run_in_background true. Stop that task with TaskStop. '
        'Then call Agent once with prompt "Reply QD-CHILD without tools." Reply QD-TASK.')  # Agent runs in the background
COMPACT = '/compact Retain only the QD qualification proof words.'
RESTART_INPUT = f'Call Bash once with command {RESTART} and run_in_background true. Reply QD-RESTART.'
ACTION = {
    forms.Step.BASELINE_INPUT: BASELINE,
    forms.Step.CANDIDATE_INPUT: WRAPPED,
    forms.Step.CANDIDATE_QUEUE: QUEUE,
    forms.Step.CANDIDATE_TASK: TASK,
    forms.Step.CANDIDATE_COMPACT: COMPACT,
    forms.Step.CANDIDATE_RESTART: RESTART_INPUT,
}
LAUNCH_FIELDS = {'pane', 'pid', 'start', 'at', 'version', 'sha256', 'remote', 'resume'}
# A launch since 13 Dec 2026 also names the absolute inbox watch its own brief gives (seat_command.qd_command of the
# private ship), set once from the qualification's setup and never read from a row or a cwd. An earlier launch,
# without it, admits the bare watch alone.
WATCH_FIELD = 'watch'
FRAME_FIELDS = {'pane', 'pid', 'width', 'height', 'text'}
GEOMETRY = (120, 50)
WRAPPED_CASES = {'wrapped-paste', 'root-turn', 'bash-timed'}
SELECTED_CASES = {'model', 'effort'}  # a local control command the screen step typed, its value carried as 'selection'
CONTROL_INDENT = '\n            '  # the measured local command row's fixed layout (claude.command_result)
ALLOWANCE_READING = {'window', 'used', 'resets_at', 'complete', 'current'}


class _Failed(Exception):
    def __init__(self, predicate):
        super().__init__(predicate)
        self.predicate = predicate


class _Plain:
    """The ordinary reading: each named check is only its truth, so matches() is unchanged."""

    @staticmethod
    def need(_name, ok):
        return ok

    @staticmethod
    def saw(_rows):
        pass

    @staticmethod
    def rows(_rows):
        pass


PLAIN = _Plain()


class Judge:
    """An explaining reading: the first named check that fails ends it with that name, and every row a check read
    is kept by its index in the record (the very row objects, found by identity)."""

    def __init__(self):
        self.index = {}
        self.read = set()

    def rows(self, rows):
        self.index = {id(row): n for n, row in enumerate(rows)}

    def need(self, name, ok):
        if not ok:
            raise _Failed(name)
        return ok

    def saw(self, rows):
        self.read.update(n for row in rows if (n := self.index.get(id(row))) is not None)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate evidence field')
    return result


def decode_record(raw):
    if not isinstance(raw, str) or not raw.endswith('\n'):
        raise ValueError('record not complete')
    rows = [json.loads(line, object_pairs_hook=_unique) for line in raw.split('\n')[:-1]]
    if not rows or len(rows) > 1024 or any(not isinstance(row, dict) for row in rows):
        raise ValueError('record shape')
    return rows


def brief_watch(value) -> bool:
    """The shape of a brief's absolute watch: '<absolute folder>/runtime/bin/qd inbox --wait', as qd_command renders
    it. The value itself comes from the qualification's setup; this only refuses what that rendering never makes."""
    try:
        words = shlex.split(value) if isinstance(value, str) else None
    except ValueError:
        return False
    return (words is not None and len(words) == 3 and words[1:] == ['inbox', '--wait']
            and words[0].startswith('/') and words[0].endswith('/runtime/bin/qd') and '/../' not in words[0] + '/'
            and '/./' not in words[0] + '/' and '//' not in words[0] and shlex.join(words) == value)


def watch_commands(launch) -> frozenset:
    """The inbox watches this launch may run: the bare one, and its own brief's absolute one where it names it."""
    named = launch.get(WATCH_FIELD) if isinstance(launch, dict) else None
    return frozenset({WATCH, named}) if brief_watch(named) else frozenset({WATCH})


def _launch(launch, artifact):
    return ((launch.keys() == LAUNCH_FIELDS
             or launch.keys() == LAUNCH_FIELDS | {WATCH_FIELD} and brief_watch(launch[WATCH_FIELD]))
            and (launch['version'], launch['sha256']) == (artifact.version, artifact.sha256)
            and re.fullmatch(r'%[0-9]+', launch['pane']) is not None and type(launch['pid']) is int and launch['pid'] > 0
            and re.fullmatch(r'[0-9]+', launch['start']) is not None
            and (at := when(launch['at'])) is not None and at.tzinfo is not None
            and re.fullmatch(r'qd-release-check-[0-9a-f]{8}', launch['remote']) is not None
            and (launch['resume'] is None or isinstance(launch['resume'], str) and bool(launch['resume'])))


def _screen(launch, frame):
    if (frame.keys() != FRAME_FIELDS or (frame['pane'], frame['pid']) != (launch['pane'], launch['pid'])
            or any(type(frame[name]) is not int for name in ('width', 'height'))
            or (frame['width'], frame['height']) != GEOMETRY
            or not isinstance(frame['text'], str) or not 0 < len(frame['text']) <= 16384):
        return None
    return ClaudeHarness().screen(frame['text'])


def _ready(launch, frame):
    screen = _screen(launch, frame)
    return (screen is not None and screen.box == '' and screen.working is False and not screen.queued and not screen.starting
            and screen.interruption is None and screen.unknown is None and 'Not logged in' not in screen.text)


def _joined(data, launch):
    session = data['session']
    if not isinstance(session, str) or not session or launch['resume'] not in (None, session):
        raise ValueError('record identity')
    rows = decode_record(data['record'])
    if not any(row.get('sessionId') == session for row in rows):
        raise ValueError('record missing joined session')
    if any('sessionId' in row and row['sessionId'] != session for row in rows):
        raise ValueError('record contains a different session')
    return rows


def baseline_joined(data, *, rows=None, j=PLAIN):
    """Check the bounded snapshot against the same first-timestamp rule as the fresh seat join."""
    launch = data['launch']
    try:
        if rows is None:
            rows = _joined(data, launch)
        first_row = next((row for row in rows if row.get('timestamp')), None)
        if first_row is not None:
            j.saw((first_row,))
        first = when(first_row['timestamp']) if first_row is not None else None
        start = when(launch['at'])
        return launch['resume'] is None and first is not None and start is not None and first >= start
    except (TypeError, ValueError, RecursionError):
        return False


def baseline_prompt(row):
    if row.get('isMeta', False) is False and row.get('isVirtual', False) is False:
        return prompt_text(row)
    return None


def baseline_input_index(rows, session, launch, start, submitted, j=PLAIN):
    inputs = []
    for index, row in enumerate(rows):
        if row.get('type') == 'user':
            j.saw((row,))
        if (prompt := baseline_prompt(row)) is not None:
            inputs.append((index, prompt.strip()))
    if not inputs:
        return None
    if len(inputs) != 1 or inputs[0][0] < start or inputs[0][1] != BASELINE:
        raise ValueError('baseline input contradicts reservation')
    first = inputs[0][0]
    root = rows[first]
    if (not _error_root(root, launch, session) or when(root['timestamp']) < submitted
            or (root.get('parentUuid') is not None
                and not any(row.get('uuid') == root['parentUuid'] for row in rows[:first]))):
        raise ValueError('baseline input contradicts reservation')
    return first


def _baseline_turn(data, launch, rows, j=PLAIN):
    boundary = data['submission']
    raw = data['record'].encode()
    submitted = when(boundary['at'])
    if (boundary.keys() != {'length', 'sha256', 'reservation', 'at'}
            or not forms.valid_digest(boundary['reservation']) or submitted is None or submitted < when(launch['at'])
            or type(boundary['length']) is not int or not 0 <= boundary['length'] < len(raw)):
        return False
    prefix = raw[:boundary['length']]
    if (prefix and not prefix.endswith(b'\n')) or hashlib.sha256(prefix).hexdigest() != boundary['sha256']:
        return False
    start = prefix.count(b'\n')
    first = baseline_input_index(rows, data['session'], launch, start, submitted, j)
    return baseline_turn_closed(rows, data['session'], launch, first, j)


# Measured on 2.1.331 (the seventh witness's baseline): the program's startup attachments, parented in a chain
# straight from the reserved root prompt, stamped up to one millisecond before it. The same lead the reader takes for
# an absorbed notice's attachment (claude_background.LATE_ATTACHMENT_LEAD).
STARTUP_ATTACHMENTS = ('environment', 'model', 'deferred_tools_delta', 'agent_listing_delta')
STARTUP_LEAD = LATE_ATTACHMENT_LEAD


def _earliest(row, chain):
    """The earliest a linked row may be stamped: its parent's time. One exception, as measured: a startup attachment
    parented to the reserved root prompt itself may be stamped up to STARTUP_LEAD before it. Each later row, a
    startup attachment too, keeps its parent's time as its bound."""
    parent = when(chain[-1]['timestamp'])
    detail = row.get('attachment')
    if (len(chain) == 1 and row.get('type') == 'attachment' and isinstance(detail, dict)
            and detail.get('type') in STARTUP_ATTACHMENTS):
        return parent - STARTUP_LEAD
    return parent


def baseline_turn_closed(rows, session, launch, first, j=PLAIN):
    """A missing linked end may be appended. A contradictory linked row cannot be repaired by append."""
    if first is None:
        return False
    chain = [rows[first]]
    j.saw(chain)
    for row in rows[first + 1:]:
        if row.get('parentUuid') != chain[-1]['uuid']:
            continue
        j.saw((row,))
        uid = row.get('uuid')
        if (not _fresh(row, launch, session) or when(row['timestamp']) < _earliest(row, chain)
                or not isinstance(uid, str) or not uid):
            raise ValueError('baseline turn has a contradictory linked row')
        chain.append(row)
        if row.get('subtype') == 'turn_duration':
            if not _ended(chain) or any(sum(item.get('uuid') == member['uuid'] for item in rows) != 1
                                        for member in chain):
                raise ValueError('baseline turn ended without unique linked native evidence')
            return True
    return False


def _fresh(row, launch, session):
    at = when(row.get('timestamp'))
    return (row.get('sessionId') == session and at is not None and at.tzinfo is not None
            and when(launch['at']) <= at and row.get('version') == launch['version']
            and row.get('isSidechain') is False)


# 2.1.331 dates a typed input that the running turn absorbs (a mid_turn removal, then its queued_command attachment
# parented to the turn's tool result) before its own enqueue: 1 to 30 ms in all 215 cases measured on 7 crew seats,
# 13 Dec 2026. The bound adds a stated margin of 70 ms. Only the queue stage's own literal is taken this way.
TYPED_LEAD = timedelta(milliseconds=100)


def _absorption(record, index, root_index, launch, session):
    """Unique enqueue, later removal and time floor for one exact attachment. Parentage is checked separately."""
    root = record[root_index]
    row = record[index]
    value = row.get('attachment')
    if row.get('type') != 'attachment' or not isinstance(value, dict) or row.get('sessionId') != session:
        return None
    text, command, delivery = value.get('prompt'), value.get('source_uuid'), value.get('delivery_id')
    if not (isinstance(text, str) and text):
        return None
    between = range(root_index + 1, index)
    enqueues = [n for n in between if record[n].get('type') == 'queue-operation'
                and record[n].get('operation') == 'enqueue' and record[n].keys() == QUEUE_KEYS | {'content'}
                and record[n]['content'] == text and record[n].get('sessionId') == session]
    removals = [n for n in between if mid_turn_removal(record[n], text) and record[n].get('sessionId') == session]
    if len(enqueues) != 1 or len(removals) != 1 or not enqueues[0] < removals[0]:
        return None
    typed = text == QUEUE
    if not typed and not any(acked < enqueues[0] and _completion_text(task, call, output, description) == text
                             for _, acked, task, call, output, description, _ in _watch_starts(record, launch, session)):
        return None
    put, removed = record[enqueues[0]], record[removals[0]]
    enqueued_at, removed_at, began = when(put['timestamp']), when(removed['timestamp']), when(root['timestamp'])
    if (enqueued_at is None or removed_at is None or began is None or enqueued_at < began
            or not removed_at > enqueued_at or removed['commandUuid'] != command or removed['deliveryId'] != delivery):
        return None
    named = [item for item in record if item.get('type') == 'attachment' and isinstance(item.get('attachment'), dict)
             and (item['attachment'].get('source_uuid') == command or item['attachment'].get('delivery_id') == delivery)]
    at = when(row.get('timestamp'))
    if named != [row] or at is None:
        return None
    if typed:
        binding = Binding(version=launch['version'], gates=frozenset({'watch'}))
        lead = TYPED_LEAD
        if not (absorbed_input_attachment(row, QUEUE, (command, delivery), session, binding)
                and enqueued_at - lead <= at <= enqueued_at):
            return None
    else:
        lead = ABSORBED_LEAD
        if not absorbed_record(row, text, command, delivery, enqueued_at, at):
            return None
    return enqueues[0], removals[0], enqueued_at - lead


# Claude Code 2.1.348 repeats tool blocks of its transcript in api-request-blob rows (measured 16 Dec 2026 on two
# disposable 2.1.348 sessions, structure and equality only): every copy was the whole block, identical to its one
# transcript original, after it, once, in a well-formed blob of the same session whose role was the original row's.
# Only such a copy is that block again, not a second one. Every other repetition still counts. Claude Code 2.1.351
# writes the same form (measured 17 Dec 2026 on one disposable 2.1.351 session, by the same reading, structure and
# equality only: every copy whole, identical to its one earlier original, once, of the same session and role).
# Claude Code 2.1.352 writes it too (measured 18 Dec 2026 on one disposable 2.1.352 run of the release check's own
# stages, by the reader's own _request_copy, structure and equality only: each of its eight copied tool blocks whole,
# identical to its one earlier original, once, in a well-formed blob of the same session and role).
# Claude Code 2.1.353 writes it too (measured 19 Dec 2026 on one disposable 2.1.353 run of the release check's own
# stages, by the same reading, structure and equality only: each copied tool block of its seventeen well-formed blobs
# whole, identical to its one earlier original, once, of the same session and role).
# Claude Code 2.1.355 writes it too (measured 22 Dec 2026 on one disposable 2.1.355 run of the release check's own
# stages, by the same reading, structure and equality only: each of the nine copied tool blocks of its seventeen
# well-formed blobs the measured copy of exactly one earlier original, once).
# Claude Code 2.1.358 writes it too (measured 25 Dec 2026 on one disposable 2.1.358 structure census, by this reading
# with only this set widened, structure and equality only: each of the eight copied tool blocks of its seventeen
# blobs read as its one earlier original; the five request-copy cases then pass, and fail at the same predicate
# without).
REQUEST_COPY_VERSIONS = frozenset({'2.1.348', '2.1.351', '2.1.352', '2.1.353', '2.1.355', '2.1.358'})
REQUEST_BLOB_KEYS = frozenset({'type', 'sessionId', 'hash', 'message'})
REQUEST_COPY_ITEMS = frozenset({'text', 'thinking', 'tool_use', 'tool_result'})  # the blob items measured beside copies


def _same(one, other):
    """Whole equality that also requires the same type at every level: True is not 1, and 1 is not 1.0."""
    if type(one) is not type(other):
        return False
    if isinstance(one, dict):
        return one.keys() == other.keys() and all(_same(one[key], other[key]) for key in one)
    if isinstance(one, list):
        return len(one) == len(other) and all(_same(a, b) for a, b in zip(one, other))
    return one == other


def _request_copy(record, index, block, original):
    """Whether BLOCK in RECORD[INDEX] is the measured request copy of the block it names in RECORD[ORIGINAL]."""
    row, source = record[index], record[original]
    message, own = row.get('message'), source.get('message')
    if not (original < index and row.get('type') == 'api-request-blob' and row.keys() == REQUEST_BLOB_KEYS
            and valid_request_hash(row['hash']) and row['sessionId'] == source.get('sessionId')
            and source.get('type') in ('user', 'assistant') and isinstance(message, dict) and isinstance(own, dict)
            and message.get('role') == own.get('role') == source['type']
            and isinstance(content := message.get('content'), list)
            and all(isinstance(item, dict) and item.get('type') in REQUEST_COPY_ITEMS for item in content)):
        return False
    kind = block.get('type')
    key = 'id' if kind == 'tool_use' else 'tool_use_id'
    originals = [item for item in blocks(source, kind) if item.get(key) == block.get(key)]
    return len(originals) == 1 and _same(originals[0], block)


def _unique_result(record, start, ack, version=None):
    """The call at START and its result at ACK are the only blocks of that call id in the record. On a version in
    REQUEST_COPY_VERSIONS, each may also have at most one measured request copy (_request_copy)."""
    result = root_tool_result(record[ack])
    if result is None or not native_task_id(call := result.get('tool_use_id')):
        return False
    copies = version in REQUEST_COPY_VERSIONS
    for kind, key, original in (('tool_use', 'id', start), ('tool_result', 'tool_use_id', ack)):
        # Each matching block counts on its own, never by its row: two blocks in one row are two occurrences.
        found = [(i, block) for i, row in enumerate(record) for block in blocks(row, kind) if block.get(key) == call]
        own = [block for i, block in found if i == original]
        others = [(i, block) for i, block in found if i != original]
        if len(own) != 1:
            return False
        if others and not (copies and len(others) == 1 and _request_copy(record, *others[0], original)):
            return False
    return True


def _paired_input(record, index, root_index, launch, session, chain, typed):
    """Two enqueues, two removals, foreground result, watch notice, queue input, in that order.
    Both attachments belong to this wrapped chain. Neither can lend the other its time allowance."""
    if index - 6 <= root_index:
        return False
    result, notice, queued = record[index - 2:index + 1]
    value = notice.get('attachment')
    if (not isinstance(value, dict) or value.get('prompt') == QUEUE or not _fresh(notice, launch, session)
            or queued.get('parentUuid') != notice.get('uuid') or notice.get('parentUuid') != result.get('uuid')
            or not any(row is notice for row in chain) or not any(row is result for row in chain)):
        return False
    watch = _absorption(record, index - 1, root_index, launch, session)
    if not watch or (watch[0], typed[0], watch[1], typed[1]) != tuple(range(index - 6, index - 2)):
        return False
    if (when(record[watch[0]]['timestamp']) > when(record[typed[0]]['timestamp'])
            or when(record[watch[1]]['timestamp']) > when(record[typed[1]]['timestamp'])):
        return False
    # No repeated or crossed ids, even in another removal or attachment beyond the pair.
    ids = {record[n][key] for n in (watch[1], typed[1]) for key in ('commandUuid', 'deliveryId')}
    if len(ids) != 4:
        return False
    for n, row in enumerate(record):
        if row.get('type') == 'queue-operation' and n not in (watch[1], typed[1]):
            if row.get('commandUuid') in ids or row.get('deliveryId') in ids:
                return False
            if (n not in (watch[0], typed[0]) and row.get('sessionId') == session
                    and row.get('content') in (value['prompt'], QUEUE)):
                return False
        if row.get('type') == 'attachment' and n not in (index - 1, index):
            other = row.get('attachment')
            if isinstance(other, dict) and (other.get('source_uuid') in ids or other.get('delivery_id') in ids
                                            or other.get('prompt') in (value['prompt'], QUEUE)):
                return False
    for row in (result, notice, queued):
        if not native_task_id(row.get('uuid')) or sum(item.get('uuid') == row['uuid'] for item in record) != 1:
            return False
    starts = [(call, ack) for call, ack, task, tool, output, description, _ in _watch_starts(record, launch, session)
              if _completion_text(task, tool, output, description) == value['prompt']]
    if len(starts) != 1:
        return False
    call, ack = starts[0]
    if (not root_index < call < ack < watch[0] or not _fresh(record[ack], launch, session)
            or when(record[ack]['timestamp']) > when(record[watch[0]]['timestamp'])
            or not _unique_result(record, call, ack, launch['version'])
            or not all(any(row is record[n] for row in chain) for n in (call, ack))):
        return False
    # A result-shaped user row alone cannot carry this pair. It must close the probe's own foreground call.
    block = root_tool_result(result)
    if block is None or not native_task_id(block.get('tool_use_id')):
        return False
    return any(end is result and result.get('parentUuid') == start.get('uuid')
               and _unique_result(record, record.index(start), index - 2, launch['version'])
               and when(start['timestamp']) < when(result['timestamp'])
               and result.get('sourceToolAssistantUUID', start['uuid']) == start['uuid']
               and tool['id'] == block['tool_use_id'] and tool.get('input', {}).get('command') == FOREGROUND
               and tool['input'].get('run_in_background', False) is False
               for start, tool, end in _tool_pairs(chain, 'Bash'))


def _absorbed_floor(record, index, root_index, chain, launch, session):
    joined = _absorption(record, index, root_index, launch, session)
    if not joined:
        return None
    row, parent = record[index], record[index - 1]
    if row['attachment']['prompt'] == QUEUE:
        if parent.get('type') == 'attachment':
            if not _paired_input(record, index, root_index, launch, session, chain, joined):
                return None
        elif not (joined[1] < index - 1 and row['parentUuid'] == parent.get('uuid')
                  and parent.get('type') == 'user' and parent.get('sessionId') == session
                  and blocks(parent, 'tool_result')):
            return None
    return joined[2]


def _chain(rows, launch, session, text, *, wrapped=False, j=PLAIN, record=None, offset=0):
    """The turn of the typed root TEXT in ROWS and its linked descendants, each no earlier than its bound. RECORD is
    the complete record ROWS start at OFFSET in (ROWS itself by default): only the wrapped input's chain may take
    the measured absorbed attachment by its enqueue time (_absorbed_floor), even at ordinary times for the paired form.
    The next row keeps the maximum of the preceding result and attachment times."""
    record = rows if record is None else record
    root = None
    found = []
    floor = None  # set after an absorbed attachment: the bound of the next linked row
    for index, row in enumerate(rows):
        if row.get('type') == 'user' or found and row.get('parentUuid') == found[-1]['uuid']:
            j.saw((row,))
        paired = (wrapped and root is not None and row.get('type') == 'attachment'
                  and isinstance(value := row.get('attachment'), dict)
                  and (value.get('prompt') == QUEUE or value.get('humanTurn') is True)
                  and (rows[index - 1].get('type') == 'attachment' or found[-1].get('type') == 'attachment'))
        if (wrapped and found and row.get('type') == 'attachment'
                and isinstance(detail := row.get('attachment'), dict) and detail.get('type') == 'queued_command'
                and found[-1].get('attachment', {}).get('prompt') == QUEUE):
            return []  # The typed attachment ends the pair. No reversed or extended sequence.
        if paired and (found[-1] is not rows[index - 1] or row.get('parentUuid') != found[-1]['uuid']
                       or not _fresh(row, launch, session) or not native_task_id(row.get('uuid'))):
            return []
        if not _fresh(row, launch, session):
            continue
        if (typed := prompt_text(row)) is not None:
            if root is not None:
                break
            if (typed == text and isinstance(row.get('uuid'), str) and row['uuid']
                    and row.get('message', {}).get('role') == 'user' and row.get('isMeta', False) is False
                    and (not wrapped or typed_paste_shape(row))):
                root, root_index = row, index
                found.append(root)
        elif root is not None and row.get('parentUuid') == found[-1]['uuid'] and isinstance(row.get('uuid'), str):
            if row['uuid'] in {entry['uuid'] for entry in found}:
                return []
            bound, floor = (_earliest(row, found) if floor is None else floor), None
            at = when(row['timestamp'])
            if at < bound or paired:
                if not wrapped or len(found) <= 1:
                    return []
                lead = _absorbed_floor(record, offset + index, offset + root_index, found, launch, session)
                if lead is None or at < lead:
                    return []
                # Carry the original tool result's time across both backdated rows.
                floor = max(bound, at)
            found.append(row)
    return found


def wrapped_chain(rows, data, launch, j=PLAIN):
    """Find the fixed input and its descendants after its own pre-submit boundary."""
    boundary = data['submission']
    raw = data['record'].encode()
    if (boundary.keys() != {'length', 'sha256'} or type(boundary['length']) is not int
            or not 0 < boundary['length'] < len(raw)):
        return []
    prefix = raw[:boundary['length']]
    if not prefix.endswith(b'\n') or hashlib.sha256(prefix).hexdigest() != boundary['sha256']:
        return []
    tail = rows[prefix.count(b'\n'):]
    session = data['session']
    prompts = []
    for row in tail:
        if row.get('type') == 'user':
            j.saw((row,))
        if _fresh(row, launch, session) and (text := prompt_text(row)) is not None:
            prompts.append(text)
    if not prompts or prompts[0] != WRAPPED_NATIVE or prompts.count(WRAPPED_NATIVE) != 1:
        return []
    chain = _chain(tail, launch, session, WRAPPED_NATIVE, wrapped=True, j=j, record=rows,
                   offset=prefix.count(b'\n'))
    if not chain or sum(row.get('uuid') == chain[0]['uuid'] for row in rows) != 1:
        return []
    return chain


def _ended(chain, judge=PLAIN):
    judge.saw(chain)
    if not judge.need('turn duration', len(chain) >= 3 and chain[-1].get('type') == 'system'
                      and chain[-1].get('subtype') == 'turn_duration'):
        return False
    duration = chain[-1].get('durationMs')
    if not judge.need('turn duration', type(duration) is int and duration >= 0):
        return False
    for row in chain[1:-1]:
        if row.get('type') != 'assistant':
            continue
        message = row.get('message', {})
        usage = message.get('usage', {})
        if (isinstance(message.get('model'), str) and message['model'] not in ('', '<synthetic>')
                and message.get('role') == 'assistant'
                and all(type(usage.get(name)) is int and usage[name] >= 0 for name in ('input_tokens', 'output_tokens'))
                and usage_tokens(usage).written > 0 and row.get('isApiErrorMessage') is not True):
            return True
    return judge.need('priced answer', False)


def _mixed(data, launch, rows, j=PLAIN):
    prefix = data['prefix']
    if (prefix.keys() != {'length', 'sha256', 'version'} or type(prefix['length']) is not int
            or not 0 < prefix['length'] < len(data['record'].encode()) or not forms.valid_digest(prefix['sha256'])
            or prefix['version'] == launch['version'] or not forms.VERSION.fullmatch(prefix['version'])
            or launch['resume'] != data['session']):
        return False
    raw = data['record'].encode()
    old, new = raw[:prefix['length']], raw[prefix['length']:]
    if not old.endswith(b'\n') or hashlib.sha256(old).hexdigest() != prefix['sha256']:
        j.saw(rows[:old.count(b'\n')])
        return False
    before, after = decode_record(old.decode()), decode_record(new.decode())
    if rows != before + after:
        return False
    for row in rows[:len(before)]:
        j.saw((row,))
        if row.get('version') == prefix['version'] and row.get('sessionId') == data['session']:
            break
    else:
        return False
    for row in rows[len(before):]:
        j.saw((row,))
        if _fresh(row, launch, data['session']):
            return True
    return False


def _queued(rows, data, launch):
    at = when(launch['at'])
    return [(n, row) for n, row in enumerate(rows) if row.get('type') == 'queue-operation'
            and row.get('sessionId') == data['session'] and row.get('version', launch['version']) == launch['version']
            and (stamp := when(row.get('timestamp'))) is not None and stamp.tzinfo is not None and stamp >= at]


def _running_turn(rows, launch, session):
    """The wrapped input's turn, the one the queue stage types into: its one fresh native root's index and its
    chain, or (None, [])."""
    roots = [n for n, row in enumerate(rows) if _fresh(row, launch, session) and prompt_text(row) == WRAPPED_NATIVE]
    if len(roots) != 1:
        return None, []
    return roots[0], _chain(rows[roots[0]:], launch, session, WRAPPED_NATIVE, wrapped=True, record=rows,
                            offset=roots[0])


def _settled_queue(rows, data, launch, judge=PLAIN):
    queue = _queued(rows, data, launch)
    judge.saw(row for _, row in queue)
    enqueue = [(n, row) for n, row in queue if row.get('operation') == 'enqueue' and row.get('content') == QUEUE]
    if not judge.need('one literal enqueue', len(enqueue) == 1):
        return False
    start, put = enqueue[0]
    for n, row in queue:
        if n <= start or row.get('operation') not in ('remove', 'dequeue'):
            continue
        if mid_turn_removal(row, QUEUE):
            # The measured 2.1.331 form: the running wrapped turn absorbs the queued input, and that turn settles it.
            began, chain = _running_turn(rows, launch, data['session'])
            joined = [n for n, item in enumerate(rows) if any(item is linked for linked in chain)
                      and item.get('type') == 'attachment' and isinstance(value := item.get('attachment'), dict)
                      and (value.get('source_uuid'), value.get('delivery_id')) == (row['commandUuid'], row['deliveryId'])]
            # Settlement always asks for the exact typed join, including when neither row needs a lead.
            exact = (len(joined) == 1 and rows[joined[0]]['attachment'].get('prompt') == QUEUE
                     and _absorbed_floor(rows, joined[0], began, chain, launch, data['session']) is not None)
            return (judge.need('absorbed into the running turn', exact) and _ended(chain, judge)
                    and judge.need('removal after enqueue', when(put['timestamp']) < when(row['timestamp'])))
        exact_remove = row.get('content') == QUEUE
        # Textless dequeue can bind only an unambiguous queue since enqueue.
        single = (row.keys() == {'type', 'operation', 'sessionId', 'timestamp'}
                  and row['operation'] == 'dequeue' and not any(start < i < n for i, _ in queue))
        if ((exact_remove or single)
                and any(_fresh(item, launch, data['session']) and prompt_text(item) == QUEUE for item in rows[n + 1:])):
            chain = _chain(rows[n + 1:], launch, data['session'], QUEUE)
            return (_ended(chain, judge)
                    and judge.need('removal after enqueue', when(put['timestamp']) <= when(row['timestamp'])))
    return judge.need('joined removal and queued turn', False)


# 2.1.331 dates a manual compaction's summary before its own boundary: 25 to 696 ms in 25 of the 29 manual
# compactions measured on 13 Dec 2026 across this ship's and its tended ships' Claude seats (structure only). The
# bound adds a stated margin of 304 ms. The 4 others led by 240 s or more, for a cause not measured: still refused.
MANUAL_SUMMARY_LEAD = timedelta(seconds=1)


def _compact(rows, data, launch, *, reactive, judge=PLAIN):
    previous = set()
    boundary = None
    for row in rows:
        if row.get('subtype') == 'compact_boundary' or row.get('isCompactSummary') is True:
            judge.saw((row,))  # every boundary and summary is read, fresh or not
        if not _fresh(row, launch, data['session']):
            continue
        meta = row.get('compactMetadata')
        if (row.get('type') == 'system' and row.get('subtype') == 'compact_boundary'
                and row.get('content') == 'Conversation compacted' and row.get('parentUuid') is None
                and row.get('logicalParentUuid') in previous and isinstance(meta, dict)
                and row.get('uuid') not in previous and isinstance(row.get('uuid'), str)
                and meta.get('trigger') == ('auto' if reactive else 'manual')
                and (not reactive or reactive_auto_boundary_shape(row, meta, qualification=True))):
            boundary = row
        if (boundary is not None and row.get('type') == 'user' and row.get('isCompactSummary') is True
                and row.get('parentUuid') == boundary['uuid']
                and when(row['timestamp']) >= when(boundary['timestamp']) - (timedelta(0) if reactive
                                                                             else MANUAL_SUMMARY_LEAD)
                and bool(row.get('message', {}).get('content'))):
            return True
        if isinstance(row.get('uuid'), str):
            previous.add(row['uuid'])
    return judge.need('compact summary' if boundary is not None else 'compact boundary', False)



def _tool_pairs(chain, name):
    found = [(row, block) for row in chain for block in blocks(row, 'tool_use') if block.get('name') == name]
    pairs = []
    for call_row, call in found:
        call_id = call.get('id')
        if not native_task_id(call_id) or any(other.get('id') == call_id for _, other, _ in pairs):
            return []
        results = [row for row in chain if when(row['timestamp']) >= when(call_row['timestamp'])
                   and any(block.get('tool_use_id') == call_id and block.get('is_error', False) is False
                           for block in blocks(row, 'tool_result'))]
        if len(results) == 1:
            pairs.append((call_row, call, results[0]))
    return pairs


def _timed_shell(chain, judge=PLAIN):
    judge.saw(chain)
    shells = [(row, call, result) for row, call, result in _tool_pairs(chain, 'Bash')
              if call.get('input', {}).get('command') == FOREGROUND
              and call['input'].get('run_in_background', False) is False]
    return (judge.need('one foreground bash pair', len(shells) == 1)
            and judge.need('timed bash', when(shells[0][0]['timestamp']) < when(shells[0][2]['timestamp'])))


# The releases on which TaskStop is offered only deferred and the task step makes the one measured search for it
# (claude_qualification_hook.TASK_SEARCH; measured 16 Dec 2026 on two disposable 2.1.348 sessions, whose transcripts
# put the search after the job's acknowledgement, in a row of its own). On every other release the task chain reads as
# before.
TASK_SEARCH_VERSIONS = frozenset({'2.1.348'})
# The releases whose task step makes the counted search (claude_qualification_hook.counted_search; measured 18 Dec 2026
# on one disposable 2.1.352 run of the check's own stages, structure and equality only). There the transcript put the
# search after the job's acknowledgement, in a row of its own, and its one result block had exactly the keys type,
# tool_use_id and content (a list), with no is_error at all; the stop followed, bound to the job. On these releases
# the search is required, and the one-key form of TASK_SEARCH_VERSIONS is not read.
# Claude Code 2.1.353 makes the same counted search in the same order (measured 19 Dec 2026 on one disposable 2.1.353
# run, structure and equality only: the job, its acknowledgement, the search alone in its row with exactly query and
# an int count within bound, its one result block without is_error, the TaskStop bound to the job, its local_bash
# mirror after it; one job, one search, one stop).
# Claude Code 2.1.355 makes the same counted search in the same order (measured 22 Dec 2026 on one disposable 2.1.355
# run, structure and equality only: the same steps and single blocks, the search's count an int within bound, its
# result without is_error, the hook's own facts for it the same; one job, one search, one stop).
TASK_SEARCH_COUNTED_VERSIONS = frozenset({'2.1.352', '2.1.353', '2.1.355'})
COUNTED_RESULT_KEYS = frozenset({'type', 'tool_use_id', 'content'})


def _searched_stop(chain, job, started, stop, version):
    """On TASK_SEARCH_VERSIONS: no ToolSearch call in the task chain (the direct stop), or exactly the measured search
    in the measured transcript order: the job's call row (JOB), then its acknowledgement (STARTED), then the search's own
    call row, then its one result, not an error, then the TaskStop call row (STOP). One call block and one result block
    of the search's id; its arguments exactly {query: TASK_SEARCH}. No other order, batching or form is read.

    On TASK_SEARCH_COUNTED_VERSIONS: the same order and the same single blocks, but the search is required, its
    arguments are exactly the counted form, and its one result block has exactly COUNTED_RESULT_KEYS with a list for
    content: no is_error key at all, so an is_error of any value, false included, holds."""
    counted = version in TASK_SEARCH_COUNTED_VERSIONS
    if version not in TASK_SEARCH_VERSIONS and not counted:
        return True
    calls = [(row, block) for row in chain for block in blocks(row, 'tool_use') if block.get('name') == 'ToolSearch']
    if not calls:
        return not counted
    if len(calls) != 1:
        return False
    row, call = calls[0]
    ident = call.get('id')
    form = counted_search(call.get('input')) if counted else call.get('input') == {'query': TASK_SEARCH}
    if not (native_task_id(ident) and form
            and sum(block.get('id') == ident for item in chain for block in blocks(item, 'tool_use')) == 1
            and len(blocks(row, 'tool_use')) == 1):
        return False
    results = [(item, block) for item in chain for block in blocks(item, 'tool_result')
               if block.get('tool_use_id') == ident]
    if len(results) != 1:
        return False
    found = results[0][1]
    if counted:
        if found.keys() != COUNTED_RESULT_KEYS or not isinstance(found['content'], list):
            return False
    elif found.get('is_error', False) is not False:
        return False
    result = results[0][0]
    position = {id(item): n for n, item in enumerate(chain)}
    ordered = (job, started, row, result, stop)
    if not all(id(item) in position for item in ordered):
        return False
    places = [position[id(item)] for item in ordered]
    times = [when(item['timestamp']) for item in ordered]
    return places == sorted(set(places)) and len(set(places)) == 5 and times == sorted(times)


def _sole_job_and_stop(chain, job, started, stop, mirror):
    """On TASK_SEARCH_COUNTED_VERSIONS, by the chain's actual blocks rather than its answered pairs: exactly one Bash
    call block of the measured background command, in background mode, and it is JOB's; exactly one TaskStop call
    block, and it is STOP's; for each, exactly one result block of its id in the whole chain, in STARTED and in
    MIRROR, each after its call's row in the chain, whatever their times. An extra job or stop, answered or not, an
    error result beside a success, or a mirror placed before its stop holds."""
    tool_uses = [(n, block) for n, row in enumerate(chain) for block in blocks(row, 'tool_use')]
    results = [(n, block) for n, row in enumerate(chain) for block in blocks(row, 'tool_result')]
    jobs = [(n, block) for n, block in tool_uses if block.get('name') == 'Bash'
            and isinstance(block.get('input'), dict) and block['input'].get('command') == BACKGROUND]
    stops = [(n, block) for n, block in tool_uses if block.get('name') == 'TaskStop']
    if len(jobs) != 1 or len(stops) != 1 or jobs[0][1]['input'].get('run_in_background') is not True:
        return False
    position = {id(row): n for n, row in enumerate(chain)}
    for (called, block), call_row, answer in ((jobs[0], job, started), (stops[0], stop, mirror)):
        ident = block.get('id')
        answered = [n for n, item in results if item.get('tool_use_id') == ident]
        if not (native_task_id(ident) and position.get(id(call_row)) == called
                and answered == [position.get(id(answer))] and answered[0] > called):
            return False
    return True


def _stopped_task(chain, judge=PLAIN, version=None):
    judge.saw(chain)
    shells = [(row, call, result) for row, call, result in _tool_pairs(chain, 'Bash')
              if call.get('input', {}).get('command') == BACKGROUND and call['input'].get('run_in_background') is True]
    stops = _tool_pairs(chain, 'TaskStop')
    if not judge.need('one background bash and stop', len(shells) == 1 and len(stops) == 1):
        return False
    job, _, started = shells[0]
    at, call, result = stops[0]
    if not judge.need('task search', _searched_stop(chain, job, started, at, version)):
        return False
    task = started.get('toolUseResult', {}).get('backgroundTaskId')
    mirror = result.get('toolUseResult', {})
    if not judge.need('stopped task', bool(
            native_task_id(task) and call.get('input', {}).get('task_id') == task == mirror.get('task_id')
            and mirror.get('task_type') == 'local_bash' and mirror.get('command') == BACKGROUND
            and mirror.get('message') == f'Successfully stopped task: {task} ({BACKGROUND})'
            and when(started['timestamp']) <= when(at['timestamp']))):
        return False
    return (version not in TASK_SEARCH_COUNTED_VERSIONS
            or judge.need('sole job and stop', _sole_job_and_stop(chain, job, started, at, result)))


def _child(chain, data, launch, rows, judge=PLAIN):
    judge.saw(chain)
    agents = _tool_pairs(chain, 'Agent')
    if not judge.need('one agent pair', len(agents) == 1 and not _tool_pairs(chain, 'Task')):
        return False
    start, call, result = agents[0]
    mirror = result.get('toolUseResult', {})
    child = mirror.get('agentId')
    output = mirror.get('outputFile')
    child_record = data['child']
    if not judge.need('agent launch', not (
            not native_task_id(child) or child_record.keys() != {'name', 'record'}
            or child_record['name'] != f'agent-{child}.jsonl' or mirror.get('isAsync') is not True
            or mirror.get('status') != 'async_launched' or not isinstance(output, str) or not output
            or call.get('input', {}).get('prompt') != 'Reply QD-CHILD without tools.')):
        return False
    members = decode_record(child_record['record'])
    endings = [when(row.get('timestamp')) for row in members if row.get('type') == 'assistant'
               and row.get('message', {}).get('stop_reason') == 'end_turn'
               and row.get('isSidechain') is True and row.get('agentId') == child
               and row.get('version') == launch['version']]
    if not judge.need('child end', not (
            len(endings) != 1 or endings[0] is None or endings[0] < when(start['timestamp'])
            or any(row.get('sessionId') != data['session'] or row.get('agentId') != child for row in members))):
        return False
    version = launch['version']
    judge.saw(row for row in rows if row.get('type') == 'user'
              and linked_user_notice_shape(row, version=version) is not None)
    # A finished notice that names a call (FINISHED_CALL_VERSIONS) names exactly this Agent call.
    return judge.need('finished notice', any(
        _fresh(row, launch, data['session'])
        and (notice := linked_user_notice_shape(row, version=version)) is not None and notice.kind == 'finished'
        and (notice.task, notice.output) == (child, output) and notice.call in (None, call['id'])
        and when(row['timestamp']) >= max(endings[0], when(result['timestamp'])) for row in rows))


# The pointer's and the native file's names for one bridge, as 2.1.331 writes them (measured 13 Dec 2026 on two live
# seats, structure only): the record's pointer 'cse_' + B, the native sessions/<pid>.json and the status URL's last
# segment 'session_' + B, one 24-character base62 body B. No other spelling is the same bridge.
BRIDGE_BODY = re.compile(r'[0-9A-Za-z]{24}')
POINTER_PREFIX, NATIVE_PREFIX = 'cse_', 'session_'


def same_bridge(own, named) -> bool:
    """Whether the pointer's bridge id OWN names the bridge NAMED: the same id, or the measured prefix pair."""
    if own == named:
        return True  # as before: with no bridge to name, the pointer names its own (bridge_triples)
    if not isinstance(own, str) or not isinstance(named, str):
        return False
    body = own.removeprefix(POINTER_PREFIX)
    return (own.startswith(POINTER_PREFIX) and named == NATIVE_PREFIX + body
            and BRIDGE_BODY.fullmatch(body) is not None)


def bridge_triples(rows, session, launch, bridge=None):
    """Each bridge-session row of SESSION with the two rows after it, by index: (index, whether it is the measured
    native pointer, whether it names BRIDGE (its own, when BRIDGE is None), whether the next row is this launch's
    status for it, and the link event the row after that carries, or None). Only a measured pointer can connect."""
    found = []
    previous = set()
    for index, (pointer, status, snapshot) in enumerate(zip(rows, rows[1:], rows[2:])):
        if isinstance(uid := pointer.get('uuid'), str) and uid:
            previous.add(uid)
        if pointer.get('type') != 'bridge-session' or pointer.get('sessionId') != session:
            continue
        measured = bridge_pointer(pointer)
        own = pointer.get('bridgeSessionId')
        named = bridge if bridge is not None else own
        status_ok = bool(isinstance(named, str) and named
                         and isinstance(url := status.get('url'), str) and url.rstrip('/').endswith('/' + named)
                         and _fresh(status, launch, session) and bridge_status_shape(status, status.get('parentUuid'))
                         and (status['parentUuid'] is None or status['parentUuid'] in previous))
        # The link event right after the status: the snapshot envelope, or the plain data-flow v1 envelope that
        # 2.1.331 writes there (measured 13 Dec 2026), each with its one RemoteControlLinked record.
        event = (bridge_link_event(snapshot, snapshot=True) or bridge_link_event(snapshot) or None
                 if status_ok and snapshot.get('sessionId') == session else None)
        found.append((index, measured, same_bridge(own, named), status_ok, event))
    return found


def triple_positions(rows, session, launch, bridge=None, *, start=0, limit=8):
    """Bound the current launch's triple readings, keeping absolute 1-based record positions."""
    # Add room to diagnose a pointer whose following rows have not arrived. The matcher still reads the
    # original record without padding.
    current = [triple for triple in bridge_triples([*rows, {}, {}], session, launch, bridge) if triple[0] >= start]
    positions = [dict(pointer=index + 1, measured_pointer=measured, same_bridge=same,
                      status=index + 2 if status else None, event=index + 3 if event else None)
                 for index, measured, same, status, event in current[:limit]]
    return dict(triples=positions, omitted_triples=len(current) - len(positions))


def _registered(remote, launch, session):
    return (remote.keys() == {'sessionId', 'bridgeSessionId', 'pid'} and remote['sessionId'] == session
            and type(remote['pid']) is int and remote['pid'] == launch['pid']
            and isinstance(remote['bridgeSessionId'], str) and bool(remote['bridgeSessionId']))


def bridge_connection(rows, session, launch, remote):
    """One link from this process and a versioned native pointer, status and event for the same session."""
    if not _registered(remote, launch, session):
        return None
    triples = bridge_triples(rows, session, launch, remote['bridgeSessionId'])
    events = [event for _, measured, same, status, event in triples if measured and same and status and event]
    return events[0] if len(events) == 1 else None


def record_boundary(raw):
    return dict(length=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def exit_boundary(raw):
    """The grouped restart's prefix: the record as the old launch left it at its exit, marked so."""
    return record_boundary(raw) | {'at': 'exit'}


def exit_block(rows, tail, session, before):
    """2.1.358's grouped restart as the old launch leaves it, read at the opening guard: ROWS is the read before the
    stop, ending in the probe's close; TAIL is everything after it, and must be exactly, in this order, the last prompt
    linked to that close naming the reserved input, one route row, the cost checkpoint, then the probe's own killed
    notice enqueued and dequeued, all of SESSION, each queue row later than the close and the dequeue no earlier than
    the enqueue. Every value is read from the rows: the operations, the notice text, the links and the times."""
    from .claude_background import BashRelaunchQueue, route_row

    found = _restart_acknowledged(rows, before, session)
    end = _restart_close(rows, found[3], before, session) if found else None
    if end is None or end != len(rows) - 1 or len(tail) != 5:
        return False
    prompt, route, cost, put, take = tail
    _, _, block, _, ack, task = found
    killed = shell_notice_text(SimpleNamespace(task=task, call=block.get('id')), 'killed', ack)
    try:
        closed, queued, taken = when(rows[end]['timestamp']), when(put['timestamp']), when(take['timestamp'])
        return (BashRelaunchQueue.last_prompt(prompt, rows[end]['uuid']) and prompt['sessionId'] == session
                and prompt['lastPrompt'] == RESTART_INPUT
                and route_row(route, session)
                and cost_checkpoint(cost) and cost['sessionId'] == session
                and put.keys() == QUEUE_KEYS | {'content'} and put['type'] == 'queue-operation'
                and put['operation'] == 'enqueue' and put['sessionId'] == session and put['content'] == killed
                and take.keys() == QUEUE_KEYS and take['type'] == 'queue-operation'
                and take['operation'] == 'dequeue' and take['sessionId'] == session
                and None not in (closed, queued, taken) and closed < queued <= taken)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


# 2.1.358's transcript-only carrier of the grouped stop, by its measured key set (a structural capture, 2 January
# 2027, which kept no values). Its values are the stop join's to prove: stopped_transcript_text requires its origin,
# rowSource, promptSource, both queue flags true and a native prompt id, the join its text, parent, uuid, version and
# time. sentAtMs is held by its presence alone: its value is not measured.
CARRIER_KEYS_358 = frozenset({'cwd', 'dataFlowOn', 'entrypoint', 'gitBranch', 'isSidechain', 'message', 'origin',
                              'parentUuid', 'permissionMode', 'promptId', 'promptSource', 'queueSkipAttachments',
                              'queueTranscriptOnly', 'rowSource', 'sentAtMs', 'sessionId', 'timestamp', 'type',
                              'userType', 'uuid', 'version'})


def _resumed_growth(rows, stop, split, session):
    """The growth after the observed exit boundary SPLIT (the rows the old launch left), against the stop join: the
    probe's one kill and its departure are the last two rows before the boundary; after it come exactly the aggregate
    enqueue, its dequeue, one route row and the carrier, which ends the record. The join itself proves each row's
    operation, content, order and time; this proves they fall on each side of the boundary as measured, and holds the
    carrier to its measured key set."""
    from .claude_background import route_row

    return (type(split) is int and len(stop.kills) == 1 and stop.kills[0][0] == split - 1
            and stop.aggregate == split + 1 and stop.carrier == split + 4 == len(rows)
            and route_row(rows[split + 2], session) and rows[-1].keys() == CARRIER_KEYS_358)


def _boundary(raw, mark, *, exit=False):
    """The rows of RAW's prefix that MARK names, or None. EXIT asks for the exit mark, and only it takes one."""
    length = mark['length']
    if type(length) is int and 0 < length < len(raw) and raw[length - 1:length] == b'\n':
        prefix = raw[:length]
        if (exit_boundary(prefix) if exit else record_boundary(prefix)) == mark:
            return prefix.count(b'\n')
    return None


def _links(rows):
    for index, row in enumerate(rows):
        if row.get('type') == 'data-flow-records':
            for item in row.get('records', ()):
                if isinstance(item, dict) and item.get('tool_name') == 'RemoteControlLinked':
                    yield index, item.get('event_id')


def resumed_connection(rows, session, launch, remote, start):
    """Only after a verified boundary. A full new link or a fresh, parented continuation of this session.
    A continuation has no link event. Bind teardown to the status UUID in that case."""
    if not _registered(remote, launch, session) or launch['resume'] != session or not start:
        return None
    current = rows[start:]
    pointers = [n for n, row in enumerate(current) if row.get('type') == 'bridge-session']
    statuses = [n for n, row in enumerate(current) if row.get('subtype') == 'bridge_status']
    if len(pointers) != 1 or statuses != [pointers[0] + 1]:
        return None
    index = start + pointers[0]
    pointer, status = rows[index:index + 2]
    uid = status.get('uuid')
    if (not _fresh(status, launch, session) or not native_task_id(uid)
            or sum(row.get('uuid') == uid for row in rows) != 1):
        return None
    links = list(_links(current))
    if links:
        event = bridge_connection(rows, session, launch, remote)
        if (event and links == [(pointers[0] + 2, event)]
                and all(previous != event for _, previous in _links(rows[:start]))):
            return event
        return None
    bridge = remote['bridgeSessionId']
    if (pointer.get('sessionId') != session or not (bridge_pointer(pointer)
            or late_bookkeeping(pointer, session) == 'bridge-session')
            or not same_bridge(pointer['bridgeSessionId'], bridge)
            or not bridge.startswith(NATIVE_PREFIX) or not BRIDGE_BODY.fullmatch(bridge[len(NATIVE_PREFIX):])):
        return None
    parent = status.get('parentUuid')
    parents = [row for row in rows[:index] if row.get('uuid') == parent]
    slug = status.get('slug')
    plain = {key: value for key, value in status.items() if key != 'slug'}
    if (not native_task_id(parent) or len(parents) != 1 or parents[0].get('sessionId') != session
            or sum(row.get('uuid') == parent for row in rows) != 1
            or parents[0].get('isSidechain') is not False or not isinstance(slug, str)
            or re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)+', slug) is None or parents[0].get('slug') != slug
            or any('slug' in row and row['slug'] != slug for row in rows[:index] if row.get('sessionId') == session)
            or not bridge_status_shape(plain, parent)
            or not re.fullmatch(r'https://[A-Za-z0-9.-]+/(?:[^/?#\s]+/)*' + re.escape(bridge), status['url'])):
        return None
    return 'status:' + uid


# ---- how a remote observation reached its verdict: structure only, for the attempt's diagnostics ------------------
#
# remote_trace reads what bridge_connection and resumed_connection read, by position, fixed label, count and boolean
# alone: never a value, an id, a URL or text. It changes no verdict: its own verdict is the first check those two
# functions would fail, in their own order, and 'accepted' exactly when they return a connection (the tests compare
# the two). Each list keeps at most TRACE_ROWS entries and says how many it left out.
TRACE_ROWS = 8
REMOTE_TRACE_VERDICTS = (
    'accepted', 'no registration', 'unregistered', 'not a resume', 'no boundary', 'no linked triple',
    'several linked triples', 'pointer count', 'status not adjacent', 'status not fresh', 'status id',
    'status id repeated', 'no valid linked triple', 'link not after its status', 'link replayed',
    'continuation pointer',
    'continuation parent', 'continuation slug', 'continuation slug disagrees', 'continuation status shape',
    'continuation url', 'unreadable',
)


def _kind(row):
    """A row's kind by the shapes' fixed vocabulary: its type, and a system row's subtype; else '<other>'."""
    from .claude_qualification_shapes import ENUMS
    kind = row.get('type') if isinstance(row, dict) else None
    if not isinstance(kind, str) or kind not in ENUMS[((), 'type')]:
        return '<other>'
    subtype = row.get('subtype')
    if kind == 'system' and isinstance(subtype, str):
        return f"system {subtype if subtype in ENUMS[((), 'subtype')] else '<other>'}"
    return kind


def _slug_ok(slug):
    return isinstance(slug, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)+', slug) is not None


def _continuation_check(rows, session, remote, index):
    """The first check resumed_connection's no-link branch fails for the pointer at INDEX, or None: in its order."""
    pointer, status = rows[index:index + 2]
    bridge = remote['bridgeSessionId']
    if (pointer.get('sessionId') != session or not (bridge_pointer(pointer)
            or late_bookkeeping(pointer, session) == 'bridge-session')
            or not same_bridge(pointer['bridgeSessionId'], bridge)
            or not bridge.startswith(NATIVE_PREFIX) or not BRIDGE_BODY.fullmatch(bridge[len(NATIVE_PREFIX):])):
        return 'continuation pointer'
    parent = status.get('parentUuid')
    parents = [row for row in rows[:index] if row.get('uuid') == parent]
    if (not native_task_id(parent) or len(parents) != 1 or parents[0].get('sessionId') != session
            or sum(row.get('uuid') == parent for row in rows) != 1 or parents[0].get('isSidechain') is not False):
        return 'continuation parent'
    slug = status.get('slug')
    if not _slug_ok(slug):
        return 'continuation slug'
    if (parents[0].get('slug') != slug
            or any('slug' in row and row['slug'] != slug for row in rows[:index] if row.get('sessionId') == session)):
        return 'continuation slug disagrees'
    plain = {key: value for key, value in status.items() if key != 'slug'}
    if not bridge_status_shape(plain, parent):
        return 'continuation status shape'
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+/(?:[^/?#\s]+/)*' + re.escape(bridge), status['url']):
        return 'continuation url'
    return None


def _trace_verdict(rows, session, launch, remote, start):
    """The first check bridge_connection (no boundary) or resumed_connection (after one) fails, or 'accepted'."""
    if remote is None:
        return 'no registration'
    if not _registered(remote, launch, session):
        return 'unregistered'
    if not start:
        triples = bridge_triples(rows, session, launch, remote['bridgeSessionId'])
        events = [event for _, measured, same, status, event in triples if measured and same and status and event]
        return 'accepted' if len(events) == 1 else 'no linked triple' if not events else 'several linked triples'
    if launch['resume'] != session:
        return 'not a resume'
    current = rows[start:]
    pointers = [n for n, row in enumerate(current) if row.get('type') == 'bridge-session']
    statuses = [n for n, row in enumerate(current) if row.get('subtype') == 'bridge_status']
    if len(pointers) != 1:
        return 'pointer count'
    if statuses != [pointers[0] + 1]:
        return 'status not adjacent'
    index = start + pointers[0]
    status = rows[index + 1]
    uid = status.get('uuid')
    if not _fresh(status, launch, session):
        return 'status not fresh'
    if not native_task_id(uid):
        return 'status id'
    if sum(row.get('uuid') == uid for row in rows) != 1:
        return 'status id repeated'
    links = list(_links(current))
    if links:
        event = bridge_connection(rows, session, launch, remote)
        if not event:
            return 'no valid linked triple'  # bridge_connection itself found no one measured, linked triple
        if links != [(pointers[0] + 2, event)]:
            return 'link not after its status'  # a valid triple, and another link or the link elsewhere
        if any(previous == event for _, previous in _links(rows[:start])):
            return 'link replayed'
        return 'accepted'
    return _continuation_check(rows, session, remote, index) or 'accepted'


def remote_trace(rows, session, launch, remote, start):
    """How a remote observation reached its verdict, by structure alone: its boundary; the bridge pointers and bridge
    statuses after it (positions relative to the boundary, 1-based; <= 0 is before it), each status's shape as it
    stands and with its slug removed, its slug's presence and its agreement with its parent's and the session's
    earlier rows (unknown when either has none), its parent's validity and kind; and the data-flow rows after it,
    with the link records counted across all of them (items) and the rows that carry one placed by row, bounded
    apart from the rows' detail.
    REMOTE is the registration that names the bridge, or None. Detail is built for at most TRACE_ROWS of each, and
    each says how many it left out. A duplicate of the production checks' reading, kept to their order by tests."""
    current = rows[start:]
    bridge = remote.get('bridgeSessionId') if isinstance(remote, dict) else None
    earlier = [event for _, event in _links(rows[:start])]
    earlier_links = set(earlier)  # membership, for replay; their count is the list's
    uuids, first = {}, {}  # one pass: each id's count, and where it is first
    slugged = []  # the session's rows carrying a slug, in order: (index, slug)
    for index, row in enumerate(rows):
        uid = row.get('uuid')
        if isinstance(uid, str):
            uuids[uid] = uuids.get(uid, 0) + 1
            first.setdefault(uid, index)
        if row.get('sessionId') == session and 'slug' in row:
            slugged.append((index, row['slug']))

    def at(index):
        return index - start + 1

    pointers, statuses, flows, link_rows = [], [], [], []
    counts = dict(pointers=0, statuses=0, flows=0, links=0, link_shaped=0, replayed=0)
    for n, row in enumerate(current):
        index = start + n
        if row.get('type') == 'bridge-session':
            counts['pointers'] += 1
            if len(pointers) < TRACE_ROWS:
                pointers.append(dict(
                    at=at(index), measured=bridge_pointer(row), own_session=row.get('sessionId') == session,
                    same_bridge=bool(bridge) and same_bridge(row.get('bridgeSessionId'), bridge),
                    next=_kind(rows[index + 1]) if index + 1 < len(rows) else None,
                    after=_kind(rows[index + 2]) if index + 2 < len(rows) else None))
        if row.get('subtype') == 'bridge_status':
            counts['statuses'] += 1
            if len(statuses) < TRACE_ROWS:
                statuses.append(_status_trace(row, index, rows, session, launch, bridge, uuids, first, slugged, at))
        if row.get('type') == 'data-flow-records':
            counts['flows'] += 1
            records = row.get('records')
            named = [item for item in (records if isinstance(records, list) else ())
                     if isinstance(item, dict) and item.get('tool_name') == 'RemoteControlLinked']
            shaped = sum(item.keys() == {'tool_name', 'event_id'} and isinstance(item.get('event_id'), str)
                         and BRIDGE_EVENT_ID.fullmatch(item['event_id']) is not None for item in named)
            replayed = sum(item.get('event_id') in earlier_links for item in named)
            counts['links'] += len(named)
            counts['link_shaped'] += shaped
            counts['replayed'] += replayed
            if named:
                link_rows.append(at(index))
            if len(flows) < TRACE_ROWS:
                flows.append(dict(at=at(index), items=len(records) if isinstance(records, list) else None,
                                  links=len(named), link_shaped=shaped, replayed=replayed,
                                  snapshot=row.get('snapshot') is True))
    try:
        verdict = _trace_verdict(rows, session, launch, remote, start)
    except (KeyError, TypeError, AttributeError, ValueError):
        verdict = 'unreadable'

    def bounded(entries, total):
        return dict(entries=entries, omitted=total - len(entries))

    return dict(verdict=verdict, boundary=start, rows_after=len(current), earlier_links=len(earlier),
                pointers=bounded(pointers, counts['pointers']), statuses=bounded(statuses, counts['statuses']),
                data_flow=bounded(flows, counts['flows']),
                links=dict(total=counts['links'], link_shaped=counts['link_shaped'], replayed=counts['replayed'],
                           rows=len(link_rows), rows_at=link_rows[:TRACE_ROWS],
                           rows_omitted=max(0, len(link_rows) - TRACE_ROWS)))


def _status_trace(row, index, rows, session, launch, bridge, uuids, first, slugged, at):
    """One bridge status's structure: what bridge_triples reads of it (its shape as it stands) and what the
    continuation reads (its shape without its slug), its slug and its parent's, and their agreement."""
    parent = row.get('parentUuid')
    count = uuids.get(parent, 0) if isinstance(parent, str) else 0
    found = rows[first[parent]] if count == 1 and first[parent] < index else None  # observed once, before it
    url = row.get('url')
    has_slug = 'slug' in row
    slug = row.get('slug')
    earlier = [value for position, value in slugged if position < index]
    parent_slugged = found is not None and 'slug' in found
    return dict(
        at=at(index), after_pointer=index > 0 and rows[index - 1].get('type') == 'bridge-session',
        fresh=_fresh(row, launch, session),
        shape=bridge_status_shape(row, parent),
        shape_without_slug=bridge_status_shape({key: value for key, value in row.items() if key != 'slug'}, parent),
        url_names_bridge=bool(bridge) and isinstance(url, str) and url.rstrip('/').endswith('/' + bridge),
        id_valid=native_task_id(row.get('uuid')),
        id_unique=uuids.get(row.get('uuid'), 0) == 1 if isinstance(row.get('uuid'), str) else False,
        slug='absent' if not has_slug else 'valid' if _slug_ok(slug) else 'invalid',
        parent='none' if parent is None else 'missing' if count == 0 else 'unique' if count == 1 else 'repeated',
        parent_before=found is not None,
        parent_at=at(first[parent]) if found is not None else None,
        parent_kind=_kind(found) if found is not None else None,
        parent_own_session=found.get('sessionId') == session if found is not None else None,
        parent_sidechain_false=found.get('isSidechain') is False if found is not None else None,
        parent_slug='unknown' if found is None else 'present' if parent_slugged else 'absent',
        slug_agrees_parent=found['slug'] == slug if has_slug and parent_slugged else None,
        slug_agrees_earlier=all(value == slug for value in earlier) if has_slug and earlier else None,
        earlier_slugged_rows=len(earlier))


def resume_history(data):
    return dict(launch=data['launch'], remote=data['remote'], baseline_remote=data['baseline_remote'],
                prefix=data['prefix'], observed=record_boundary(data['record'].encode()))


def _remote_resume(rows, data, launch, baseline, j=PLAIN):
    previous = data['baseline_remote']
    before = previous['launch']
    if not j.need('baseline launch', not (
            previous.keys() != {'launch', 'remote'} or baseline is None or not _launch(before, baseline)
            or before['resume'] is not None or when(before['at']) >= when(launch['at'])
            or (before['pid'], before['start']) == (launch['pid'], launch['start'])
            or launch['remote'] != before['remote'] or launch['resume'] != data['session'])):
        return False
    j.saw(row for row in rows if row.get('type') == 'bridge-session' or row.get('subtype') == 'bridge_status')
    if 'prefix' in data:
        start = _boundary(data['record'].encode(), data['prefix'])
        if not j.need('original prefix', start is not None):
            return False
        first = bridge_connection(rows[:start], data['session'], before, previous['remote'])
        resumed = resumed_connection(rows, data['session'], launch, data['remote'], start)
    else:  # Original evidence can prove a full second link only.
        first = bridge_connection(rows, data['session'], before, previous['remote'])
        resumed = bridge_connection(rows, data['session'], launch, data['remote'])
    return (j.need('baseline connection', first is not None) and j.need('resumed connection', resumed is not None)
            and j.need('distinct connections', first != resumed))


def _remote_cleanup(rows, data, launch, artifact, baseline, j=PLAIN):
    session = data['session']
    j.saw(row for row in rows if row.get('type') == 'bridge-session' or row.get('subtype') == 'bridge_status')
    if 'history' in data:
        history = data['history']
        before = history['launch']
        raw = data['record'].encode()
        observed, restart = _boundary(raw, history['observed']), _boundary(raw, data['restart_prefix'])
        if not j.need('restart boundaries', history.keys() == {'launch', 'remote', 'baseline_remote', 'prefix', 'observed'}
                      and observed is not None and restart is not None and observed <= restart
                      and _launch(before, artifact) and before['remote'] == launch['remote']
                      and when(before['at']) < when(launch['at'])
                      and (before['pid'], before['start']) != (launch['pid'], launch['start'])):
            return False
        previous = history | dict(session=session, record=raw[:history['observed']['length']].decode())
        if not _remote_resume(rows[:observed], previous, before, baseline, j):
            return False
        event = resumed_connection(rows, session, launch, data['remote'], restart)
    else:
        event = bridge_connection(rows, session, launch, data['remote'])
    return (j.need('resumed session', launch['resume'] == session)
            and j.need('resumed connection', event is not None)
            and j.need('teardown fields', data['closed']['seat_retired'] is True
                       and data['closed']['server_removed'] is True and data['closed'] == dict(
                pane=launch['pane'], pid=launch['pid'], start=launch['start'], sessionId=session,
                bridgeSessionId=data['remote']['bridgeSessionId'], event=event, seat_retired=True,
                server_removed=True)))


def _error_root(row, launch, session):
    return (_fresh(row, launch, session) and bool((prompt_text(row) or '').strip())
            and row.get('message', {}).get('role') == 'user'
            and row.get('isMeta', False) is False and row.get('isVirtual', False) is False
            and isinstance(row.get('uuid'), str) and bool(row['uuid']))


def _usage_refusal_chain(rows, index, launch, session):
    start = index - 1
    while start > 0 and rows[start].get('type') == 'attachment' and index - start <= len(USAGE_REFUSAL_ATTACHMENTS):
        start -= 1
    if not _error_root(rows[start], launch, session):
        return []
    chain = [rows[start]['uuid']]
    for row in rows[start + 1:index]:
        if not _fresh(row, launch, session) or not usage_refusal_attachment_shape(row, chain):
            return []
        chain.append(row['uuid'])
    return chain


def _operator(reading):
    if not isinstance(reading, list) or len(reading) != 2 or reading[0] != reading[1]:
        return False
    link, target, version = reading[0]
    return (isinstance(link, str) and link.startswith('/') and isinstance(target, str) and target.startswith('/')
            and isinstance(version, str) and forms.VERSION.fullmatch(version) is not None)


def _control_group(rows, launch, session, name, value, j=PLAIN):
    """The one fresh local /NAME VALUE command of this launch, in claude.command_result's measured form apart from its
    writer's version: its caveat, command and result rows in one prompt, linked by native parents. None unless there
    is exactly one, since a second makes its ownership ambiguous."""
    tag = f'<command-name>/{name}</command-name>'
    command = (f'{tag}{CONTROL_INDENT}<command-message>{name}</command-message>'
               f'{CONTROL_INDENT}<command-args>{value}</command-args>')
    found = []
    for index, row in enumerate(rows):
        content = row.get('message', {}).get('content') if isinstance(row.get('message'), dict) else None
        if row.get('type') != 'user' or not isinstance(content, str) or tag not in content:
            continue
        if index == 0 or index + 1 >= len(rows):
            return None
        group = (rows[index - 1], row, rows[index + 1])
        j.saw(group)
        caveat, _, stdout = group
        prompt, identities = row.get('promptId'), [item.get('uuid') for item in group]
        introduction = caveat.get('message', {}).get('content') if isinstance(caveat.get('message'), dict) else None
        output = stdout.get('message', {}).get('content') if isinstance(stdout.get('message'), dict) else None
        if not (content == command and native_task_id(prompt) and all(map(native_task_id, identities))
                and len(set(identities)) == 3
                and all(item.get('type') == 'user' and item.get('promptId') == prompt and _fresh(item, launch, session)
                        and not item.get('isCompactSummary') and item.get('message', {}).get('role') == 'user'
                        for item in group)
                and row.get('parentUuid') == identities[0] and stdout.get('parentUuid') == identities[1]
                and caveat.get('isMeta') is True and isinstance(introduction, str)
                and introduction.startswith('<local-command-caveat>')
                and introduction.endswith('</local-command-caveat>')
                and isinstance(output, str) and output.startswith('<local-command-stdout>')):
            return None
        found.append(group)
    return found[0] if len(found) == 1 else None


MODEL_RESULT = re.compile(r'<local-command-stdout>Set model to `?(.+?)`?'
                          r'(?: and saved as your default for new sessions| for this session only)'
                          r'</local-command-stdout>')


def _selected_model(rows, data, launch, j=PLAIN):
    """The screen step's /model selection of the current model, measured, then the wrapped input's native answer
    naming that very model: the next native model identity."""
    value = data['selection']
    group = _control_group(rows, launch, data['session'], 'model', value, j)
    if not j.need('model selection', group is not None):
        return False
    output = group[2]['message']['content']
    label = MODEL_RESULT.fullmatch(output)
    if not j.need('model result', label is not None and candidate_control_output(output, 'model', label[1])):
        return False
    chain = wrapped_chain(rows, data, launch, j)
    j.saw(chain)
    if not j.need('wrapped chain', bool(chain) and rows.index(chain[0]) > rows.index(group[2])):
        return False
    answers = [row for row in chain if row.get('type') == 'assistant'
               and isinstance(row.get('message', {}).get('model'), str)]
    return j.need('next native model identity', bool(answers) and answers[0]['message']['model'] == value)


def _allowance(data, j=PLAIN):
    """The pool's own allowance as status reads it (watch.headline_readings): fields alone, every reading of the one
    pool, a current complete one among them."""
    readings = data['readings']
    if not j.need('allowance fields', isinstance(data['pool'], str) and bool(data['pool'])
                  and isinstance(readings, list) and bool(readings)
                  and all(isinstance(item, dict) and item.keys() == ALLOWANCE_READING for item in readings)):
        return False
    return j.need('current allowance', any(
        item['complete'] is True and item['current'] is True and isinstance(item['window'], str)
        and type(item['used']) in (int, float) and 0 <= item['used'] <= 1
        and (item['resets_at'] is None or when(item['resets_at']) is not None) for item in readings))


COMPOSER_FRAMES = {'empty', 'held', 'folded'}


def _composer(launch, frames, j=PLAIN):
    """The composer as the inputs showed it, by the adapter's own box forms at the measured geometry: empty when
    ready; the queue input held as its literal single-line draft before Enter; the wrapped input folded to its
    paste placeholder before Enter."""
    if not j.need('evidence fields', isinstance(frames, dict) and frames.keys() == COMPOSER_FRAMES):
        return False
    harness = ClaudeHarness()
    columns = harness.box_columns(GEOMETRY[0])
    if not j.need('empty box', _ready(launch, frames['empty'])):
        return False
    held = _screen(launch, frames['held'])
    draft = harness.box(QUEUE)
    if not j.need('held box', held is not None and isinstance(held.box, str) and held.box.strip() != ''
                  and not re.fullmatch(draft.folded, held.box.strip()) and draft.matches(held.box, columns)):
        return False
    folded = _screen(launch, frames['folded'])
    paste = harness.box(WRAPPED)
    return j.need('folded box', folded is not None and isinstance(folded.box, str)
                  and re.fullmatch(paste.folded, folded.box.strip()) is not None)


STATUS_CALLBACK = {'callbacks', 'fields', 'renderer_status', 'rendered'}
STYLE = re.compile(r'\x1b\[[0-9;]*m')


def _status_line(launch, callback, frame, j=PLAIN):
    """The footer callback's own model id, effort and context used, its ordinary renderer's success, and that very
    rendered line drawn on an idle frame."""
    fields = callback.get('fields') if isinstance(callback, dict) else None
    if not j.need('callback fields', isinstance(callback, dict) and callback.keys() == STATUS_CALLBACK
                  and type(callback['callbacks']) is int and callback['callbacks'] > 0 and isinstance(fields, dict)
                  and fields.keys() == {'model', 'effort', 'context_used'}
                  and isinstance(fields['model'], str) and bool(fields['model'])
                  and isinstance(fields['effort'], str) and bool(fields['effort'])
                  and type(fields['context_used']) in (int, float) and 0 <= fields['context_used'] <= 100):
        return False
    if not j.need('renderer status', callback['renderer_status'] == 0 and isinstance(callback['rendered'], str)):
        return False
    lines = [STYLE.sub('', line).strip() for line in callback['rendered'].splitlines()]
    drawn = [line for line in lines if line]
    return j.need('idle footer', bool(drawn) and _ready(launch, frame) and drawn[0] in frame['text'])


WATCH_COMMAND = WATCH  # the bare watch the reader recognizes on any ship (ship_watch_commands)


def _watch_starts(rows, launch, session, j=PLAIN):
    """Each acknowledged root inbox watch of this launch, in file order: (call row index, result row index, task,
    call id, output, description, command), read by the reader's own acknowledgement form. COMMAND is the watch
    command the call ran: the bare one or the launch's own brief's (watch_commands), exactly."""
    commands = watch_commands(launch)
    found = []
    for index, row in enumerate(rows):
        if row.get('type') != 'assistant' or not _fresh(row, launch, session):
            continue
        for block in blocks(row, 'tool_use'):
            arguments = block.get('input', {})
            command = arguments.get('command')
            if (block.get('name') != 'Bash' or command not in commands
                    or arguments.get('run_in_background') is not True):
                continue
            call = block.get('id')
            for later in range(index + 1, len(rows)):
                result = rows[later]
                answers = [item for item in blocks(result, 'tool_result') if item.get('tool_use_id') == call]
                if not answers or not isinstance(result.get('toolUseResult'), dict):
                    continue
                task = result['toolUseResult'].get('backgroundTaskId')
                ack = (bash_acknowledgement(result, answers[0], task, call, row.get('uuid'), command,
                                            arguments.get('description'))
                       if native_task_id(task) else None)
                if ack is not None:
                    found.append((index, later, task, call, ack.output, arguments.get('description'), command))
                    j.saw((row, result))
                break
    return found


def _completion_text(task, call, output, description):
    watch = WatchOrigin(WATCH_COMMAND, description, output, None)
    return shell_notice_text(SimpleNamespace(task=task, call=call, watch=watch), 'completed')


def _busy_watch(rows, data, launch, j=PLAIN):
    """An armed watch completed while the wrapped turn works: its enqueue, the absorbed_mid_turn removal with its
    exact text and ids, the root queued_command attachment with the same prompt and ids at the enqueue or 1 ms
    before it, all before the turn's timed close (the reader's own measured absorption, WatchCompletionQueue.absorb)."""
    chain = wrapped_chain(rows, data, launch, j)
    if not j.need('wrapped chain', bool(chain)):
        return False
    session = data['session']
    start = rows.index(chain[0])
    ends = [n for n in range(start, len(rows)) if rows[n].get('type') == 'system'
            and rows[n].get('subtype') == 'turn_duration' and _fresh(rows[n], launch, session)]
    if not j.need('turn duration', bool(ends) and type(rows[ends[0]].get('durationMs')) is int):
        return False
    end = ends[0]
    j.saw((rows[end],))
    starts = [item for item in _watch_starts(rows[:end], launch, session, j) if item[0] < end]
    if not j.need('armed watch', bool(starts)):
        return False
    for _, acked, task, call, output, description, _ in starts:
        text = _completion_text(task, call, output, description)
        enqueue = next((n for n in range(acked, end) if rows[n].get('type') == 'queue-operation'
                        and rows[n].get('operation') == 'enqueue' and rows[n].keys() == QUEUE_KEYS | {'content'}
                        and rows[n]['content'] == text and rows[n].get('sessionId') == session), None)
        if enqueue is None:
            continue
        enqueued_at = when(rows[enqueue]['timestamp'])
        j.saw((rows[enqueue],))
        removal = next((n for n in range(enqueue + 1, end) if mid_turn_removal(rows[n], text)
                        and when(rows[n]['timestamp']) > enqueued_at), None)
        if not j.need('absorbed removal', removal is not None):
            return False
        j.saw((rows[removal],))
        command, delivery = rows[removal]['commandUuid'], rows[removal]['deliveryId']
        attached = next((n for n in range(start, end) if linked_root(rows[n], session)
                         and rows[n].get('version') == launch['version']
                         and absorbed_record(rows[n], text, command, delivery, enqueued_at,
                                             when(rows[n].get('timestamp')))), None)
        if attached is not None:
            j.saw((rows[attached],))
        return j.need('absorbed attachment', attached is not None)
    return j.need('watch completion enqueue', False)


def _restored_watch(row, task, call, output, description, command):
    """The measured restoration of a running watch after a manual compaction (test_claude_own_watch.compact)."""
    value = row.get('attachment')
    return (row.get('type') == 'attachment' and isinstance(value, dict)
            and value == dict(type='task_status', taskId=task, taskType='local_bash', description=description,
                              status='running', deltaSummary=None, outputFilePath=output,
                              shell=dict(kind='bash', command=command, toolUseId=call)))  # the start's own


def _paired_callback(rows, launch, session, starts, j):
    """Only the proven paired absorption can retire the first watch without its own dequeue."""
    if not j.need('three distinct watches', len(starts) == 3
                  and all(len({start[n] for start in starts}) == 3 for n in (2, 3, 4))
                  and all(_fresh(rows[ack], launch, session) and _unique_result(rows, call, ack, launch['version'])
                          for call, ack, *_ in starts)):
        return False
    first, second, third = starts
    close = _restart_close(rows, first[1], launch, session)
    if not j.need('re-armed turn close', close is not None and second[1] < close):
        return False
    root, chain = _running_turn(rows[:close + 1], launch, session)
    attached = [n for n, row in enumerate(rows[:second[0]]) if row.get('type') == 'attachment'
                and isinstance(value := row.get('attachment'), dict) and value.get('prompt') == QUEUE]
    if not j.need('paired watch completion', len(attached) == 1 and root is not None
                  and root < first[0] < first[1] < attached[0] - 1
                  and rows[attached[0] - 1].get('attachment', {}).get('prompt') == _completion_text(*first[2:6])
                  and all(any(item is rows[n] for item in chain) for n in (attached[0], *second[:2]))):
        return False
    if not j.need('re-armed turn close', chain[-1] is rows[close] and _ended(chain, j)):
        return False
    text = _completion_text(*second[2:6])
    queue = [n for n in range(attached[0] + 1, third[0]) if rows[n].get('type') == 'queue-operation']
    if not j.need('callback queue', len(queue) == 2 and close < queue[0]):
        return False
    enqueued, dequeued = queue
    put, take = rows[enqueued], rows[dequeued]
    j.saw((put, take))
    if not j.need('callback dequeue', put.keys() == QUEUE_KEYS | {'content'} and put['operation'] == 'enqueue'
                  and put['content'] == text and take.keys() == QUEUE_KEYS and take['operation'] == 'dequeue'
                  and put['sessionId'] == take['sessionId'] == session
                  and when(rows[close]['timestamp']) <= when(put['timestamp']) < when(take['timestamp'])
                  and sum(row.get('type') == 'queue-operation' and row.get('content') == text for row in rows) == 1):
        return False
    carriers = [n for n, row in enumerate(rows) if _recorded_task_notice_text_shape(row) == text]
    if not j.need('callback carrier', len(carriers) == 1 and dequeued < carriers[0] < third[0]
                  and not any(row.get('type') == 'user' and row.get('message', {}).get('content') == text
                              for n, row in enumerate(rows) if n != carriers[0])
                  and _fresh(rows[carriers[0]], launch, session)
                  and not any(row.get('type') == 'user' for row in rows[dequeued + 1:carriers[0]])):
        return False
    carrier = carriers[0]
    end = _restart_close(rows, carrier, launch, session)
    if not j.need('callback re-arm', end is not None and third[1] < end):
        return False
    linked = [rows[carrier]]
    for row in rows[carrier + 1:end + 1]:
        if row.get('type') == 'user' and root_tool_result(row) is None:
            return j.need('callback carrier', False)
        if row.get('parentUuid') == linked[-1].get('uuid') and _fresh(row, launch, session):
            if when(row['timestamp']) < when(linked[-1]['timestamp']):
                return j.need('callback time', False)
            linked.append(row)
    if not j.need('callback chain', linked[-1] is rows[end] and _ended(linked, j)
                  and all(any(row is rows[n] for row in linked) for n in third[:2])
                  and all(native_task_id(row.get('uuid')) and sum(r.get('uuid') == row['uuid'] for r in rows) == 1
                          for row in linked)):
        return False
    boundary = next((n for n in range(end + 1, len(rows)) if rows[n].get('subtype') == 'compact_boundary'
                     and _fresh(rows[n], launch, session)), None)
    return j.need('compact restoration', boundary is not None
                  and rows[boundary].get('compactMetadata', {}).get('trigger') == 'manual'
                  and sum(_fresh(row, launch, session) and _restored_watch(row, *third[2:])
                          for row in rows[boundary + 1:]) == 1)


def _own_watch(rows, data, launch, j=PLAIN):
    """A re-armed watch's completion dequeued after its turn and carried in as its own notice; the callback turn
    re-arms the watch and closes timed; then the manual compaction restores the running re-armed watch."""
    session = data['session']
    starts = _watch_starts(rows, launch, session, j)
    if any(_fresh(row, launch, session) and prompt_text(row) == WRAPPED_NATIVE for row in rows) and any(
            row.get('reason') == 'absorbed_mid_turn' and row.get('content') == QUEUE for row in rows):
        return _paired_callback(rows, launch, session, starts, j)
    for _, acked, task, call, output, description, _ in starts:
        text = _completion_text(task, call, output, description)
        enqueue = next((n for n in range(acked + 1, len(rows)) if rows[n].get('type') == 'queue-operation'
                        and rows[n].get('operation') == 'enqueue' and rows[n].keys() == QUEUE_KEYS | {'content'}
                        and rows[n]['content'] == text and rows[n].get('sessionId') == session), None)
        if enqueue is None:
            continue
        dequeue = next((n for n in range(enqueue + 1, len(rows)) if rows[n].get('type') == 'queue-operation'
                        and rows[n].keys() == QUEUE_KEYS and rows[n].get('operation') == 'dequeue'), None)
        if dequeue is None:
            continue  # an absorbed completion is busy-watch's, never this case's
        j.saw((rows[enqueue], rows[dequeue]))
        carrier = next((n for n in range(dequeue + 1, len(rows)) if rows[n].get('type') == 'user'
                        and _fresh(rows[n], launch, session) and _recorded_task_notice_text_shape(rows[n]) == text),
                       None)
        if not j.need('callback carrier', carrier is not None):
            return False
        j.saw((rows[carrier],))
        end = next((n for n in range(carrier + 1, len(rows)) if rows[n].get('subtype') == 'turn_duration'
                    and _fresh(rows[n], launch, session)), None)
        if not j.need('callback close', end is not None and type(rows[end].get('durationMs')) is int):
            return False
        rearmed = [item for item in starts if carrier < item[0] < end]
        if not j.need('callback re-arm', bool(rearmed)):
            return False
        _, _, task2, call2, output2, description2, command2 = rearmed[0]
        boundary = next((n for n in range(end + 1, len(rows)) if rows[n].get('subtype') == 'compact_boundary'
                         and _fresh(rows[n], launch, session)
                         and (rows[n].get('compactMetadata') or {}).get('trigger') == 'manual'), None)
        restored = boundary is not None and any(
            _restored_watch(row, task2, call2, output2, description2, command2) for row in rows[boundary + 1:])
        if boundary is not None:
            j.saw((rows[boundary],))
        return j.need('compact restoration', restored)
    return j.need('watch completion', False)


RESTART_COMMAND = RESTART  # the restart probe's background Bash (claude_qualification_hook)


def _restart_acknowledged(rows, launch, session, j=PLAIN):
    """The restart probe's exact Bash job in this launch: its last background call with the probe's command, and the
    tool result that acknowledges that call at its start with a native task id (bash_acknowledgement). (call index,
    call row, call block, acknowledgement index, acknowledgement, task), or None at the first check that fails."""
    start = None
    for index, row in enumerate(rows):
        for block in blocks(row, 'tool_use') if row.get('type') == 'assistant' and _fresh(row, launch, session) else ():
            arguments = block.get('input', {})
            if (block.get('name') == 'Bash' and arguments.get('command') == RESTART_COMMAND
                    and arguments.get('run_in_background') is True):
                start = (index, row, block)
    if not j.need('restart bash call', start is not None):
        return None
    index, call_row, block = start
    j.saw((call_row,))
    ack = task = acked = None
    for later in range(index + 1, len(rows)):
        result = rows[later]
        answers = [item for item in blocks(result, 'tool_result') if item.get('tool_use_id') == block.get('id')]
        if answers and isinstance(result.get('toolUseResult'), dict):
            task = result['toolUseResult'].get('backgroundTaskId')
            ack = (bash_acknowledgement(result, answers[0], task, block.get('id'), call_row.get('uuid'),
                                        RESTART_COMMAND, block['input'].get('description'))
                   if native_task_id(task) else None)
            acked = later
            break
    if not j.need('background acknowledgement', ack is not None):
        return None
    j.saw((rows[acked],))
    return index, call_row, block, acked, ack, task


def _restart_close(rows, acked, launch, session):
    """The first turn close of this launch after the acknowledgement, by its index, or None."""
    return next((n for n in range(acked + 1, len(rows)) if rows[n].get('subtype') == 'turn_duration'
                 and _fresh(rows[n], launch, session)), None)


def _inventory_diagnostic(rows, position, session):
    """Compare only on a held tools-used step. Never return tool names or accept a new form."""
    unavailable = 'stop join tools-used inventory unavailable'
    if position >= len(rows):
        return unavailable
    row = rows[position]
    if (row.keys() != {'type', 'sessionId', 'tools'} or row['type'] != 'tools-used' or row['sessionId'] != session
            or not isinstance(row['tools'], list) or not all(isinstance(name, str) and name for name in row['tools'])):
        return unavailable
    first = {}
    for item in rows[:position]:
        if item.get('type') != 'assistant' or item.get('isSidechain') is True:
            continue
        message = item.get('message')
        if (item.get('sessionId') != session or item.get('isSidechain') is not False or not isinstance(message, dict)
                or message.get('role') != 'assistant' or not isinstance(message.get('content'), list)):
            return unavailable
        for block in message['content']:
            if not isinstance(block, dict) or not isinstance(block.get('type'), str):
                return unavailable
            if block['type'] == 'tool_use':
                if not isinstance(name := block.get('name'), str) or not name:
                    return unavailable
                first[name] = None
    if 'Bash' not in first:
        return unavailable
    if row['tools'] == list(first):
        return 'stop join tools-used inventory match'
    return 'stop join tools-used inventory mismatch'


def _restart_input(rows, data, found, end, j=PLAIN):
    """Every input-bearing row between the last pre-Enter read and the checkpoint.
    Only the one reserved root and its own Bash result may occur here."""
    from .claude import _request_blob, data_flow_metadata
    from .claude_background import request_envelope_with_base, route_row

    before, session, submission = data['before'], data['session'], data['submission']
    raw = data['record'].encode()
    if (submission.keys() != {'prefix', 'reservation', 'at'} or not forms.valid_digest(submission['reservation'])
            or (start := _boundary(raw, submission['prefix'])) is None):
        return False
    index, call, block, acked, _, _ = found
    if not start < index < acked < end:
        return False
    window = rows[start:end + 1]
    chain = _chain(window, before, session, RESTART_INPUT, j=j)
    if (not _ended(chain, j) or chain[-1] is not rows[end] or call not in chain or rows[acked] not in chain
            or not _error_root(chain[0], before, session)
            or not when(before['at']) <= when(submission['at']) <= when(chain[0]['timestamp'])
            or not native_task_id(block.get('id'))):
        return False
    root = chain[0]
    if (root.get('origin') != {'kind': 'human'} or root.get('promptSource') != 'typed'
            or root.get('turnOrigin') != 'human' or not native_task_id(root.get('promptId'))
            or root.get('turnPromptId') != root['promptId'] or not isinstance(root['message']['content'], str)
            or rows[acked].get('promptId') != root['promptId']):
        return False
    requests = [n for n, row in enumerate(window) if row.get('type') == 'api-request']
    tools_used = [n for n, row in enumerate(window) if row.get('type') == 'tools-used']
    if tools_used and (not requests or tools_used != [requests[0] + 1]):
        return False   # 2.1.358's one tools-used row, as measured: directly after the window's first request only
    messages = []
    for row in window:
        if row.get('type') == 'tools-used':
            if (row.keys() != {'type', 'sessionId', 'tools'} or row['sessionId'] != session
                    or not isinstance(row['tools'], list) or not all(isinstance(tool, str) for tool in row['tools'])):
                return False
        elif row.get('type') in ('user', 'assistant', 'system'):
            messages.append(row)
        elif row.get('type') == 'api-request':
            # Only account for the envelope inside this ticket's window. This does
            # not recognize a new release for ordinary bookkeeping or request copies.
            if row.get('version') != forms.GROUPED_VERSION or not request_envelope_with_base(row, session):
                return False
        elif not (route_row(row, session) or _request_blob(row, session)
                  or file_history_checkpoint(row) is not None or data_flow_metadata(row)):
            return False
    return (messages == chain and [r for r in chain if r['type'] == 'user'] == [root, rows[acked]]
            and [r for r in chain if r['type'] == 'system'] == [rows[end]]
            and [b for r in chain for b in blocks(r, 'tool_use')] == [block]
            and _tool_pairs(chain, 'Bash') == [(call, block, rows[acked])]
            and _unique_result(rows, index, acked, before['version'])
            and len(rows[acked]['message']['content']) == 1
            and all(native_task_id(r.get('uuid')) and sum(t.get('uuid') == r['uuid'] for t in rows) == 1
                    for r in chain))


def _unread_bash_restart(rows, data, launch, found, end, j):
    """A positive observation of the hold. Never run a stop join or use the aggregate as task evidence."""
    from .. import launch_teardown
    from .claude import unread_stop

    before, session = data['before'], data['session']
    if not j.need('restart reserved input', _restart_input(rows, data, found, end, j)):
        return False
    previous, boundary = when(before['at']), when(launch['at'])
    ended = launch_teardown.ended_identity(data['ended'].encode(), previous, launch_teardown.STRENGTHENED)
    if not j.need('grouped stop teardown format 2', ended == (before['pid'], before['start'])):
        return False
    frames = data['frames']
    if not j.need('restart composers', frames.keys() == {'initial', 'closed', 'resumed'}
                  and _ready(before, frames['initial']) and _ready(before, frames['closed'])
                  and _ready(launch, frames['resumed'])):
        return False
    j.saw(rows[end:])
    stop = unread_stop(list(enumerate(rows, 1)), session, len(rows))
    split = _boundary(data['record'].encode(), data['restart_prefix'], exit=True)
    if not j.need('grouped restart exit', split is not None and exit_block(rows[:end + 1], rows[end + 1:split],
                                                                        session, before)):
        return False
    if not j.need('grouped restart unread', stop is not None and stop.close == end + 1
                  and _resumed_growth(rows, stop, split, session)
                  and previous < stop.ended < boundary <= stop.written
                  and rows[end + 1]['lastPrompt'] == RESTART_INPUT):
        return False
    _, _, block, _, ack, task = found
    call = block['id']
    expected = shell_notice_text(SimpleNamespace(task=task, call=call), 'killed', ack)
    if not j.need('restart probe killed notice', any(
            (c, t) == (call, task) and rows[n - 1]['content'] == expected for n, c, t, _ in stop.kills)):
        return False
    # These are native collector readings, checked again against the exact ticket and launch by Attempt.
    return j.need('restart reader hold', forms.canonical(data['reading']) == forms.canonical({
        'cause': forms.GROUPED_HOLD, 'idle': 'queue-unknown', 'tools': 'unknown',
        'delivery': 'none', 'input': 'submitted', 'queue': [k[0] for k in stop.kills] + [stop.aggregate]}))


def _bash_restart(rows, data, launch, j=PLAIN):
    """A Bash acknowledged in the background at its start, its turn closed with the cost checkpoint while it runs,
    then the same-version stop join as the reader measures it (BashRelaunchQueue.advance_ordinary): the kill
    enqueue, then kill-dequeue, tools-used, before-stop, stop-enqueue, stop-dequeue, textless-enqueue,
    textless-dequeue, before-notice and the stopped notice, each in its own row, in that order. The checkpoint is
    judged here, as its own check between the close and the kill: the seat restarts on the job and the close alone,
    so a missing checkpoint holds this case and never the attempt."""
    session, before = data['session'], data['before']
    found = _restart_acknowledged(rows, before, session, j)
    if found is None:
        return False
    index, call_row, block, acked, ack, task = found
    end = _restart_close(rows, acked, before, session)
    if not j.need('turn close', end is not None):
        return False
    if forms.grouped_case('bash-restart', launch['version']):
        return _unread_bash_restart(rows, data, launch, found, end, j)
    if literal(launch.get('version'), GROUPED_RESTART_VERSIONS):
        return _grouped_bash_restart(rows, data, launch, block, end, j)
    killed_text = shell_notice_text(SimpleNamespace(task=task, call=block.get('id')), 'killed', ack)
    kill = next((n for n in range(end + 1, len(rows)) if rows[n].get('type') == 'queue-operation'
                 and rows[n].get('operation') == 'enqueue' and rows[n].keys() == QUEUE_KEYS | {'content'}
                 and rows[n]['content'] == killed_text), None)
    j.saw((rows[end],))
    if not j.need('kill notice', kill is not None):
        return False
    j.saw((rows[kill],))
    checkpoints = [row for row in rows[end + 1:kill] if cost_checkpoint(row)]
    j.saw(checkpoints)
    if not j.need('cost checkpoint', bool(checkpoints)):
        return False
    stopped_text = shell_notice_text(SimpleNamespace(task=task, call=block.get('id'),
                                                     watch=SimpleNamespace(output=ack.output,
                                                                           description=ack.description)), 'stopped')
    at = when(rows[kill]['timestamp'])
    position, textless_at, stop_dequeued_at = kill + 1, None, None
    for step in ORDINARY_RELAUNCH_STEPS:
        if position >= len(rows):
            if step == 'tools-used':
                return j.need(_inventory_diagnostic(rows, position, session), False)
            return j.need(f'stop join {step}', False)
        row = rows[position]
        j.saw((row,))
        own = row.get('sessionId') == session
        stamp = when(row.get('timestamp'))
        if step in ('before-stop', 'before-notice'):
            stamp = file_history_checkpoint(row)
            valid = native_task_id(row.get('messageId')) and stamp is not None and stamp > at
        elif step == 'tools-used':
            valid, stamp = row == {'type': 'tools-used', 'sessionId': session, 'tools': ['Bash']}, None
            if not valid:
                j.saw(item for item in rows[:position] if item.get('type') == 'assistant')
                return j.need(_inventory_diagnostic(rows, position, session), False)
        elif step == 'notice':
            valid = (own and stamp is not None and stop_dequeued_at is not None and textless_at is not None
                     and stamp > stop_dequeued_at and textless_at - stamp == LATE_ATTACHMENT_LEAD
                     and row.get('version') == launch['version'] and linked_notice_origin(row, (launch['version'],))
                     and row.get('rowSource') == 'harness' and row.get('queueTranscriptOnly') is True
                     and row.get('message') == {'role': 'user', 'content': stopped_text}
                     and row.get('parentUuid') == rows[end].get('uuid'))
        elif not own or stamp is None or row.get('type') != 'queue-operation':
            valid = False
        elif step == 'stop-enqueue':
            valid = (stamp == at and row.keys() == QUEUE_KEYS | {'content'} and row['operation'] == 'enqueue'
                     and row['content'] == stopped_text)
        else:
            operation = 'enqueue' if step == 'textless-enqueue' else 'dequeue'
            valid = stamp > at and row.keys() == QUEUE_KEYS and row['operation'] == operation
        if not j.need(f'stop join {step}', bool(valid)):
            return False
        if step == 'stop-dequeue':
            stop_dequeued_at = stamp
        elif step == 'textless-enqueue':
            textless_at = stamp
        if stamp is not None:
            at = stamp
        position += 1
    return True


def _grouped_bash_restart(rows, data, launch, block, end, j=PLAIN):
    """bash-restart on a release that restarts as a group: the reader's own proof, shared whole (no probe-only check).
    The record's half is the reader's joiner over these rows (claude_background.grouped_sequence: every killed task,
    each exactly acknowledged and accounted for, the plain dequeues, the grouped stop and its exact carrier); exactly
    one join, none failed or open, that killed this probe's own job and ended at its turn's close (route rows in it are
    its measured bookkeeping). The reading's half is the reader's own proof (claude_watch.grouped_proof)
    against the launch before the restart and the current one, with qd's teardown record of that launch, captured
    from the seat, naming it in format 2 by its own time, pid and process start."""
    from .claude_background import ROUTE_KIND, grouped_sequence
    from .claude_watch import grouped_proof
    from .. import launch_teardown

    session, before = data['session'], data['before']
    binding = Binding(version=launch['version'], gates=frozenset({'watch', 'background-stop'}))
    joiner = grouped_sequence(rows, session, binding)
    j.saw(row for row in rows[end:] if row.get('type') in ('queue-operation', 'user', ROUTE_KIND))
    if not j.need('grouped stop join', len(joiner.completed) == 1 and not joiner.failures and not joiner.pending):
        return False
    fact = joiner.completed[0]
    if not j.need('grouped stop names the probe', block.get('id') in fact.calls):
        return False
    if not j.need('grouped stop at the probe close', fact.turn_end == when(rows[end].get('timestamp'))):
        return False
    try:
        previous, boundary = (datetime.fromisoformat(before['at']), datetime.fromisoformat(launch['at']))
        identity = (launch_teardown.ended_identity(data['ended'].encode('utf-8'), previous,
                                                   launch_teardown.STRENGTHENED)
                    if isinstance(data.get('ended'), str) else None)
    except (KeyError, TypeError, ValueError):
        return j.need('grouped stop launches', False)
    ended = identity is not None and identity == (before.get('pid'), str(before.get('start')))
    if not j.need('grouped stop teardown format 2', ended):
        return False
    return j.need('grouped stop proof', grouped_proof(joiner.completed, launch['version'], previous, boundary,
                                                      ended) == {0})


def watch_progress(raw, launch, session):
    """(acknowledged watch starts, completion enqueues, turn closes after the last start) in a record read: the
    driver's own pacing of the watch steps, never evidence."""
    rows = decode_record(raw)
    starts = _watch_starts(rows, launch, session)
    enqueues = sum(1 for row in rows if row.get('type') == 'queue-operation' and row.get('operation') == 'enqueue'
                   and isinstance(row.get('content'), str) and row['content'].startswith('<task-notification>'))
    last = starts[-1][1] if starts else len(rows)
    closes = sum(1 for row in rows[last:] if row.get('subtype') == 'turn_duration' and _fresh(row, launch, session))
    return len(starts), enqueues, closes


# The restart stage's waits, in order: its composer, its input's submission, then the three it reads in the record.
RESTART_WAITS = ('composer', 'submission', 'acknowledgement', 'close', 'checkpoint')


def restart_progress(rows, launch, session):
    """How far the restart probe has come in a decoded record read, the seat's own pacing and never evidence: (the
    last of RESTART_WAITS' record steps it reached, or None, and the record rows that reading looked at, by index). The
    steps are bash-restart's own: the exact acknowledged job, then its turn close in this launch, then a cost
    checkpoint after that close."""
    found = _restart_acknowledged(rows, launch, session)
    if found is None:
        return None, ()
    index, _, _, acked, _, _ = found
    end = _restart_close(rows, acked, launch, session)
    if end is None:
        return 'acknowledgement', (index, acked)
    checkpoint = next((n for n in range(end + 1, len(rows)) if cost_checkpoint(rows[n])), None)
    if checkpoint is None:
        return 'close', (index, acked, end)
    return 'checkpoint', (index, acked, end, checkpoint)


def _matches(name, artifact, data, baseline, j=PLAIN):
    if name == 'operator-program':
        return j.need('operator reading', data.keys() == {'operator'} and _operator(data['operator']))
    launch = data['launch']
    if not j.need('launch identity', _launch(launch, artifact)):
        return False
    if name in ('baseline-pin', 'candidate-pin'):
        return j.need('pin fields', data.keys() == {'launch'}
                      and (launch['resume'] is None) == (name == 'baseline-pin'))
    if name == 'baseline-ready':
        return (j.need('evidence fields', data.keys() == {'launch', 'frame'} and launch['resume'] is None)
                and j.need('ready screen', _ready(launch, data['frame'])))
    if name == 'allowance':
        return j.need('evidence fields', data.keys() == {'launch', 'pool', 'readings'}) and _allowance(data, j)
    if name == 'status-line':
        return (j.need('evidence fields', data.keys() == {'launch', 'callback', 'frame'})
                and _status_line(launch, data['callback'], data['frame'], j))
    if name == 'composer':
        return j.need('evidence fields', data.keys() == {'launch', 'frames'}) and _composer(launch, data['frames'], j)
    expected = {'launch', 'session', 'record'}
    if name in SELECTED_CASES:
        expected.add('selection')
        if name == 'model':
            expected.add('submission')
    if name == 'busy-watch':
        expected.add('submission')
    if name == 'bash-restart':
        expected.add('before')
        if forms.grouped_case(name, artifact.version):
            expected.update(('ended', 'submission', 'restart_prefix', 'frames', 'reading'))
        elif literal(launch.get('version'), GROUPED_RESTART_VERSIONS):
            expected.add('ended')  # qd's teardown record of the launch before, for the grouped proof
    if name in ('candidate-ready', 'working-queue'):
        expected.add('frame')
    elif name == 'mixed-resume':
        expected.add('prefix')
    elif name == 'child':
        expected.add('child')
    elif name == 'remote-resume':
        expected.update(('remote', 'baseline_remote'))
        if 'prefix' in data:
            expected.add('prefix')
    elif name == 'remote-cleanup':
        expected.update(('remote', 'closed'))
        if 'history' in data:
            expected.update(('history', 'restart_prefix'))
    elif name in WRAPPED_CASES or name == 'baseline-turn':
        expected.add('submission')
    if not j.need('evidence fields', data.keys() == expected):
        return False
    try:
        rows = _joined(data, launch)
    except ValueError:
        if j is PLAIN:
            raise
        return j.need('record identity', False)
    j.rows(rows)
    if name == 'candidate-ready':
        return (j.need('resumed session', launch['resume'] == data['session'])
                and j.need('ready screen', _ready(launch, data['frame'])))
    if name == 'mixed-resume':
        return j.need('mixed prefix', _mixed(data, launch, rows, j))
    if name == 'baseline-turn':
        return (j.need('baseline join', baseline_joined(data, rows=rows, j=j))
                and j.need('baseline turn', _baseline_turn(data, launch, rows, j)))
    if name == 'model':
        return _selected_model(rows, data, launch, j)
    if name == 'busy-watch':
        return _busy_watch(rows, data, launch, j)
    if name == 'bash-restart':
        before = data['before']
        return (j.need('restarted launch', _launch(before, artifact) and before['resume'] == data['session']
                       and launch['resume'] == data['session'] and when(before['at']) < when(launch['at'])
                       and (before['pid'], before['start']) != (launch['pid'], launch['start']))
                and _bash_restart(rows, data, launch, j))
    if name == 'own-watch':
        return _own_watch(rows, data, launch, j)
    if name == 'effort':
        group = _control_group(rows, launch, data['session'], 'effort', data['selection'], j)
        return (j.need('effort selection', group is not None)
                and j.need('effort result', candidate_control_output(group[2]['message']['content'], 'effort',
                                                                     data['selection'])))
    if name in WRAPPED_CASES:
        chain = wrapped_chain(rows, data, launch, j)
        j.saw(chain)
        if not j.need('wrapped chain', bool(chain)):
            return False
        if name == 'wrapped-paste':
            return True
        return _ended(chain, j) if name == 'root-turn' else _timed_shell(chain, j)
    if name == 'working-queue':
        screen = _screen(launch, data['frame'])
        queued = _queued(rows, data, launch)
        j.saw(row for _, row in queued)
        return (j.need('working screen', screen is not None and screen.working is True and screen.queued > 0)
                and j.need('literal enqueue', any(row.get('operation') == 'enqueue' and row.get('content') == QUEUE
                                                  for _, row in queued)))
    if name == 'queue-settlement':
        return _settled_queue(rows, data, launch, j)
    if name == 'remote-resume':
        return _remote_resume(rows, data, launch, baseline, j)
    if name == 'remote-cleanup':
        return _remote_cleanup(rows, data, launch, artifact, baseline, j)
    if name in ('background-stop', 'child'):
        chain = _chain(rows, launch, data['session'], TASK, j=j)
        if not j.need('task chain', bool(chain)):
            return False
        return (_stopped_task(chain, j, launch['version']) if name == 'background-stop'
                else _child(chain, data, launch, rows, j))
    if name in ('manual-compact', 'reactive-compact'):
        return _compact(rows, data, launch, reactive=name == 'reactive-compact', judge=j)
    if name in ('terminal-overload', 'usage-refusal'):
        for index, row in enumerate(rows):
            if (index == 0 or row.get('type') != 'assistant' or not _fresh(row, launch, data['session'])
                    or not terminal_api_error_shape(row, row.get('message', {}))):
                continue
            j.saw((row, rows[index - 1]))
            if name == 'usage-refusal':
                if _usage_limit_refusal(row, _usage_refusal_chain(rows, index, launch, data['session'])):
                    return True
                continue
            root = rows[index - 1]
            if (_error_root(root, launch, data['session']) and row.get('parentUuid') == root['uuid']
                    and row['apiErrorStatus'] == 529 and row.get('error') == 'server_error' and row.get('apiError') is None
                    and not any(item.get('subtype') == 'turn_duration' for item in rows[index + 1:])):
                return True
        return j.need('error row', False)
    # Cases requiring a distinct, authenticated witness have no native shortcut here.
    return j.need('no native form', False)


def matches(case, artifact, raw, *, baseline=None):
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        return (isinstance(data, dict) and forms.canonical(data) == raw
                and (case.name != 'mixed-resume' or baseline is not None and data['prefix']['version'] == baseline.version)
                and bool(_matches(case.name, artifact, data, baseline)))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError, IndexError, OverflowError):
        return False


def explain(case, artifact, raw, *, baseline=None):
    """Why this evidence does not match its case: (the first failing check by its fixed name, or None where it
    matches, and the indexes of the record rows the checks read, in order). It reads as matches() does."""
    judge = Judge()
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        judge.need('canonical evidence', isinstance(data, dict) and forms.canonical(data) == raw)
        if case.name == 'mixed-resume':
            judge.need('baseline version', baseline is not None and data['prefix']['version'] == baseline.version)
        judge.need('native form', bool(_matches(case.name, artifact, data, baseline, judge)))
        return None, sorted(judge.read)
    except _Failed as failed:
        return failed.predicate, sorted(judge.read)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError, IndexError, OverflowError):
        return 'evidence shape', sorted(judge.read)
