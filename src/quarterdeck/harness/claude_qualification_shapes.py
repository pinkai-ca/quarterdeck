"""Sanitized, bounded record shapes for a discarded Claude qualification seat."""

import json

from . import claude_qualification_evidence as evidence
from .claude import DATA_FLOW_ROWS, HISTORY_SUPPRESSION, INPUT_IGNORED, _Reader
from .base import when

ROW_LIMIT = 24
ARRAY_LIMIT = 3
# Every row's structure (structure()), bounded: at most this many rows and this many bytes of its JSON, the first rows
# kept; what is left out is counted and flagged, never silently dropped.
STRUCTURE_ROWS = 4096
STRUCTURE_BYTES = 512 * 1024
STRUCTURE_ITEMS = 8  # content items of one row

# Only fixed fields in known containers are named. A dynamic map (tool input,
# history paths, or an unrecognized object) is opaque, even when a key happens
# to spell a field in this schema.
FIELDS = {
    (): frozenset("""
        type subtype operation timestamp uuid parentUuid logicalParentUuid promptId turnPromptId sessionId
        version isSidechain isMeta isVirtual isCompactSummary isApiErrorMessage failedResponseHadNoToolCall
        message attachment origin promptSource turnOrigin durationMs content toolUseResult toolUseID
        sourceToolUseID requestId bridgeSessionId lastSequenceNum ownerAccountUuid ownerOrganizationUuid
        url cwd gitBranch slug userType leafUuid lastPrompt customTitle aiTitle v records codes sessions
        snapshot compactMetadata compactSnapshot permissionMode apiError apiErrorStatus error
    """.split()),
    ('message',): frozenset('id type role content model usage stop_reason stop_sequence'.split()),
    ('message', 'usage'): frozenset("""
        input_tokens output_tokens cache_creation_input_tokens cache_read_input_tokens cache_creation
        service_tier server_tool_use inference_geo iterations speed
    """.split()),
    ('message', 'content'): frozenset('id type name input text thinking signature tool_use_id is_error content'.split()),
    ('attachment',): frozenset('type content promptId turnPromptId toolUseId taskId status timestamp'.split()),
    ('origin',): frozenset({'kind'}),
    ('records',): frozenset('response_id mark_sent_by listed tool_name tool_use_id'.split()),
    ('sessions',): frozenset('type id via'.split()),
    ('compactMetadata',): frozenset('trigger preTokens userContext'.split()),
}

# The row kinds the reader itself knows (claude.py's own list: its row kinds, the data-flow rows, the bookkeeping it
# ignores for input and its history note), named as they are; a kind it does not know stays unnamed.
_READER_KINDS = frozenset((*DATA_FLOW_ROWS, *_Reader.kinds, *INPUT_IGNORED, HISTORY_SUPPRESSION))
ENUMS = {
    ((), 'type'): frozenset("""
        user assistant system attachment queue-operation progress summary bridge-session
        data-flow-records data-flow-incomplete derived-from last-prompt cost-state mode custom-title ai-title
        agent-name permission-mode session-owner atis-latch file-history-snapshot file-history-delta
        tools-used api-request api-request-shape api-request-blob
    """.split()) | _READER_KINDS,
    ((), 'subtype'): frozenset('turn_duration compact_boundary bridge_status local_command api_error'.split()),
    ((), 'operation'): frozenset('enqueue dequeue remove popAll delivered_to_agent'.split()),
    ((), 'promptSource'): frozenset({'typed'}),
    ((), 'turnOrigin'): frozenset({'human'}),
    (('message',), 'type'): frozenset({'message'}),
    (('message',), 'role'): frozenset({'user', 'assistant'}),
    (('message',), 'stop_reason'): frozenset('end_turn max_tokens stop_sequence tool_use'.split()),
    (('message', 'content'), 'type'): frozenset('text thinking tool_use tool_result image document'.split()),
    (('message', 'content'), 'name'): frozenset({'Bash', 'TaskStop', 'Agent'}),
    (('attachment',), 'type'): frozenset((*evidence.USAGE_REFUSAL_ATTACHMENTS, 'local_bash')),
    (('origin',), 'kind'): frozenset({'human'}),
    (('records',), 'tool_name'): frozenset({'Bash', 'TaskStop', 'Agent'}),
    (('sessions',), 'type'): frozenset({'claude_code_session'}),
    (('sessions',), 'via'): frozenset({'resume', 'branch', 'compact'}),
    (('compactMetadata',), 'trigger'): frozenset({'manual', 'auto'}),
}
IDENTITIES = frozenset("""
    id uuid parentUuid logicalParentUuid promptId turnPromptId sessionId toolUseID sourceToolUseID
    toolUseId taskId requestId bridgeSessionId ownerAccountUuid ownerOrganizationUuid leafUuid
    tool_use_id response_id version model
""".split())
TYPES = {type(None): 'null', bool: 'boolean', int: 'integer', float: 'number',
         str: 'string', dict: 'object', list: 'array'}


# The fixed vocabulary a row's structure may name: a tool's argument keys and its result's keys, as the tools this
# qualification uses write them. Any other key is counted by its value's type, never named.
ARGUMENT_KEYS = frozenset('command description run_in_background timeout prompt subagent_type model task_id'.split())
RESULT_KEYS = frozenset("""
    agentId agentType isAsync outputFile status description prompt resolvedModel canContinueAgent canReadOutputFile
    content totalDurationMs totalTokens totalToolUseCount usage toolStats toolsUsed stdout stderr interrupted isImage
    backgroundTaskId returnCodeInterpretation noOutputExpected task_id message
""".split())
# The tool inventory a tools-used row lists, by the program's own tool names (measured on 2.1.331 crew records, 13 Dec
# 2026); any other entry (an MCP tool among them) is counted, never named.
TOOL_NAMES = frozenset('''
    Agent Bash CronCreate CronDelete CronList Edit Glob Grep Monitor NotebookEdit Read ReadMcpResourceTool
    ScheduleWakeup SendFeedback SendMessage Skill Task TaskStop TodoWrite ToolSearch WebFetch WebSearch Write
'''.split())
INVENTORY_SLOTS = 64  # a tools-used list's entries kept in their own order; the rest counted
ROW_KEYS = FIELDS[()] | {'tools', 'noHistoryBackfill'}
# The attachment kinds a row's structure names: the shapes' own, and the queued input's.
ATTACHMENT_KINDS = ENUMS[(('attachment',), 'type')] | {'queued_command'}


def _counted(data, known):
    """The known keys present, each with its value's type, and every other key counted by its value's type: never its
    name."""
    keys, other = {}, {}
    for key, value in data.items():
        kind = TYPES.get(type(value), 'other')
        if key in known:
            keys[key] = kind
        else:
            other[kind] = other.get(kind, 0) + 1
    return dict(sorted(keys.items())), dict(sorted(other.items()))


def _enum(value, container, field):
    if value is None:
        return None
    return value if isinstance(value, str) and value in ENUMS.get((container, field), ()) else '<other>'


def _arguments(arguments):
    """A tool call's argument keys from the fixed vocabulary, each by its value's type alone: never a value, a flag
    included (run_in_background reads 'boolean' or 'string', and so tells the two forms apart)."""
    types, other = _counted(arguments, ARGUMENT_KEYS)
    return {'keys': types, 'other_keys': other}


def _tool(name):
    """A tool by the program's own name, or <other>: never another name."""
    return name if isinstance(name, str) and name in TOOL_NAMES else '<other>'


def _inventory(tools):
    """A tools-used row's list in its own order, duplicates kept (the order of first use is measured from it): each
    entry by the program's own tool name or <other>, in at most INVENTORY_SLOTS slots, with the total and how many
    were left out."""
    if not isinstance(tools, list):
        return {'type': TYPES.get(type(tools), 'other')}
    kept = [_tool(tool) for tool in tools[:INVENTORY_SLOTS]]
    return {'tools': kept, 'total': len(tools), 'omitted': len(tools) - len(kept)}


def _item(item):
    if not isinstance(item, dict):
        return {'type': TYPES.get(type(item), 'other')}
    entry = {'type': _enum(item.get('type'), ('message', 'content'), 'type')}
    if 'name' in item:
        entry['name'] = None if item['name'] is None else _tool(item['name'])  # the inventory's own vocabulary
    if isinstance(item.get('input'), dict):
        entry['arguments'] = _arguments(item['input'])
    if 'is_error' in item:
        entry['is_error'] = TYPES.get(type(item['is_error']), 'other')  # its type, never the flag itself
    return entry


def _row_structure(row, index, parents, zero):
    entry = {'row': index + 1, 'type': _enum(row.get('type'), (), 'type'),
             'subtype': _enum(row.get('subtype'), (), 'subtype'), 'operation': _enum(row.get('operation'), (), 'operation')}
    entry['keys'], entry['other_keys'] = _counted(row, ROW_KEYS)
    if 'tools' in row:
        entry['inventory'] = _inventory(row['tools'])
    parent = row.get('parentUuid')
    entry['parent'] = (None if parent is None else parents.get(parent, 'unmatched') if isinstance(parent, str)
                       else 'not a string')
    entry['offset_ms'] = _offset(row.get('timestamp'), zero)
    message = row.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, list):
        entry['items'] = [_item(item) for item in content[:STRUCTURE_ITEMS]]
        if len(content) > STRUCTURE_ITEMS:
            entry['omitted_items'] = len(content) - STRUCTURE_ITEMS
    mirror = row.get('toolUseResult')
    if isinstance(mirror, dict):
        keys, other = _counted(mirror, RESULT_KEYS)
        entry['result'] = {'keys': keys, 'other_keys': other}  # its keys and their types: never its payload
    elif mirror is not None:
        entry['result'] = {'type': TYPES.get(type(mirror), 'other')}
    attachment = row.get('attachment')
    if isinstance(attachment, dict):
        kind = attachment.get('type')
        entry['attachment'] = (None if kind is None else kind if isinstance(kind, str) and kind in ATTACHMENT_KINDS
                               else '<other>')
    return entry


def _offset(stamp, zero):
    """Milliseconds from the baseline input, or a fixed word: None without a time or a baseline, 'unreadable' for a
    time that cannot be read, 'incompatible' for one that cannot be compared with the baseline (naive against aware)."""
    if stamp is None or zero is None:
        return None
    try:
        moment = when(stamp)
    except (TypeError, ValueError, OverflowError):
        moment = None
    if moment is None:
        return 'unreadable'
    try:
        return round((moment - zero).total_seconds() * 1000)
    except (TypeError, OverflowError):
        return 'incompatible'


def structure(lines, zero):
    """Every row's structure, by index: its type and subtype from the fixed words, its known keys with every other
    key counted by type, its parent as a row index (never an id; 'ambiguous' where the id is on more than one row),
    its time as an offset from the baseline input, each content item's type, tool name, argument keys and their value
    types, and its result's keys and their types. No text,
    id or value is kept, flags included, save the fixed words of a row's kind, subtype, queue operation and attachment
    kind, and a tools-used row's inventory by the program's own tool names. Bounded by STRUCTURE_ROWS and STRUCTURE_BYTES, its first and last rows kept, with the rows between
    counted and their range named."""
    parents, rows = {}, []
    for index, line in enumerate(lines):
        row = _decode(line)
        if row is not None and isinstance(row.get('uuid'), str):
            # A uuid on more than one row names no one parent: its children read 'ambiguous', never the first.
            parents[row['uuid']] = 'ambiguous' if row['uuid'] in parents else index + 1
    def entry(index):
        row = _decode(lines[index])
        return {'row': index + 1, 'type': 'unavailable'} if row is None else _row_structure(row, index, parents, zero)

    # The head and the tail, each within half of both bounds, so that a record's end (its last turn, its remote stop
    # and its tool inventory) is kept however long it is; the rows between are counted and their range named.
    head, tail, size = [], [], 2
    rows_left, half = min(len(lines), STRUCTURE_ROWS), STRUCTURE_BYTES // 2
    for index in range(len(lines)):
        if len(head) >= (rows_left + 1) // 2:
            break
        item = entry(index)
        cost = len(json.dumps(item)) + 2
        if size + cost > half:
            break
        head.append(item)
        size += cost
    for index in range(len(lines) - 1, len(head) - 1, -1):
        if len(head) + len(tail) >= rows_left:
            break
        item = entry(index)
        cost = len(json.dumps(item)) + 2
        if size + cost > STRUCTURE_BYTES:
            break
        tail.append(item)
        size += cost
    tail.reverse()
    kept = len(head) + len(tail)
    omitted = len(lines) - kept
    gap = ({'from_row': len(head) + 1, 'to_row': len(lines) - len(tail)} if omitted else None)
    return {'row_count': len(lines), 'kept_rows': kept, 'omitted_rows': omitted, 'omitted_range': gap,
            'bound': ('rows' if omitted and len(lines) > STRUCTURE_ROWS and kept == STRUCTURE_ROWS
                      else 'bytes' if omitted else None),
            'limits': {'rows': STRUCTURE_ROWS, 'bytes': STRUCTURE_BYTES}, 'rows': [*head, *tail]}


def _value(value, container, field, aliases):
    kind = TYPES[type(value)]
    path = (*container, field)
    result = {'type': kind}
    if kind == 'string':
        if value in ENUMS.get((container, field), ()):
            result['enum'] = value
        elif field in IDENTITIES and value:
            result['equal'] = aliases.setdefault(value, len(aliases) + 1)
    elif kind == 'object' and path in FIELDS:
        result['shape'] = _object(value, path, aliases)
    elif kind == 'array' and path in {('message', 'content'), ('records',), ('sessions',)}:
        limit = value[:ARRAY_LIMIT]
        result['items'] = [
            _object(item, path, aliases) if isinstance(item, dict) else {'type': TYPES[type(item)]}
            for item in limit
        ]
        result['omitted_items'] = len(value) - len(limit)
    return result


def _object(data, path, aliases):
    fields = FIELDS[path]
    keys, other = {}, {}
    for key in sorted(data):
        value = data[key]
        if key in fields:
            keys[key] = _value(value, path, key, aliases)
        else:
            kind = TYPES[type(value)]
            other[kind] = other.get(kind, 0) + 1
    return {'keys': keys, 'other_key_types': other}


def _decode(line):
    try:
        row = json.loads(line.decode(), object_pairs_hook=evidence._unique)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) else None


def _lines(snapshot):
    return snapshot[3].split(b'\n')[:-1] if snapshot is not None else []


def _input_time(baseline_launch, snapshot, lines):
    if baseline_launch is None or snapshot is None or not snapshot[2]:
        return None
    matches = []
    for line in lines:
        if (row := _decode(line)) is None:
            continue
        try:
            if (evidence._fresh(row, baseline_launch, snapshot[2])
                    and isinstance(row.get('uuid'), str) and row['uuid']
                    and row.get('isMeta', False) is False and row.get('message', {}).get('role') == 'user'
                    and evidence.prompt_text(row) == evidence.BASELINE):
                matches.append(when(row.get('timestamp')))
        except (AttributeError, KeyError, TypeError):
            continue
    return matches[0] if len(matches) == 1 else None


def _compare(prefix, snapshot, base_lines, lines):
    if prefix is None or snapshot is None:
        return {'status': 'unavailable'}
    path, file = (old == new for old, new in zip(prefix[:2], snapshot[:2], strict=True))
    session = prefix[2] == snapshot[2] if prefix[2] and snapshot[2] else None
    starts_with_prefix = snapshot[3].startswith(prefix[3])
    return {
        'status': 'observed',
        'same_path': path, 'same_file': file, 'same_session': session,
        'starts_with_saved_bytes': starts_with_prefix,
        'changed_rows': sum(old != new for old, new in zip(base_lines, lines)),
        'missing_rows': max(0, len(base_lines) - len(lines)),
        'rows_beyond_saved': max(0, len(lines) - len(base_lines)),
    }


def _view(snapshot, lines, *, aliases, zero, prefix=None, base_lines=(), saved=False):
    if snapshot is None:
        return {'status': 'unavailable'}
    comparison = _compare(prefix, snapshot, base_lines, lines)
    # Keep both ends, plus any first changed row that would otherwise be hidden.
    indexes = set(range(min(len(lines), ROW_LIMIT // 2)))
    indexes.update(range(max(0, len(lines) - ROW_LIMIT // 2), len(lines)))
    first_changed = next((i for i, (old, new) in enumerate(zip(base_lines, lines)) if old != new), None)
    if first_changed is not None and first_changed not in indexes:
        indexes.remove(ROW_LIMIT // 2 - 1)
        indexes.add(first_changed)
    rows = []
    for index in sorted(indexes):
        if saved:
            coverage = 'saved'
        elif prefix is None:
            coverage = 'unknown'
        elif index < len(base_lines):
            coverage = 'unchanged' if lines[index] == base_lines[index] else 'changed'
        else:
            same = all(comparison[key] is True for key in
                       ('same_path', 'same_file', 'same_session', 'starts_with_saved_bytes'))
            coverage = 'appended' if same else 'beyond saved rows'
        entry = {'row': index + 1, 'coverage': coverage}
        row = _decode(lines[index])
        if row is None:
            entry['shape'] = 'unavailable'
        else:
            entry['shape'] = _object(row, (), aliases)
            stamp = when(row.get('timestamp'))
            entry['offset_ms'] = round((stamp - zero).total_seconds() * 1000) if stamp and zero else None
        rows.append(entry)
    result = {'status': 'observed', 'row_count': len(lines), 'omitted_rows': len(lines) - len(rows), 'rows': rows}
    if saved:
        result['byte_count'] = len(snapshot[3])
    else:
        result['comparison'] = comparison
        result['structure'] = structure(lines, zero)
    return result


def input_attempt():
    return {'stage': 'not reached', 'submit': 'never attempted', 'submit_offset_ms': None,
            'home_file': 'unseen', 'file_seen': False, 'poll_count': 0, 'polls': [], 'hold': None}


def failure(item, *, aliases):
    """One failing case as the trace keeps it: its first failing check by name, how often it was tried, the 1-based
    rows its checks read (the first and last ROW_LIMIT // 2 of them) and the shapes of the few kept, never values."""
    read = item['read']
    shown = read if len(read) <= ROW_LIMIT else read[:ROW_LIMIT // 2] + read[-(ROW_LIMIT // 2):]
    return {'predicate': item['predicate'], 'attempts': item['attempts'], 'read_count': len(read),
            'read_rows': [index + 1 for index in shown],
            'rows': [{'row': index + 1, 'shape': _object(row, (), aliases)}
                     for index, row in sorted(item['rows'].items())]}


def wait(item, *, aliases):
    """One named wait of a stage as the trace keeps it: its outcome (proved, expired, stopped, unreached or skipped, or
    the submission's own word), its polls and time, the 1-based rows its last reading looked at with the shapes of those
    rows, never their values, and for a watch wait the three counts its last poll read, or the fixed word of a read
    that failed."""
    return {'outcome': item['outcome'], 'polls': item['polls'], 'elapsed_ms': item['elapsed_ms'],
            'read_rows': [index + 1 for index in item['read']],
            'rows': [{'row': index + 1, 'shape': _object(row, (), aliases)}
                     for index, row in sorted(item['rows'].items())],
            **({'progress': {name: int(count) for name, count in item['progress'].items()}
                             if isinstance(item['progress'], dict) else WATCH_WORDS[item['progress']]}
               if 'progress' in item else {}),
            **({key: unread_word(item[key]) for key in ('first', 'final')} if 'final' in item else {})}


def unread_word(word):
    """An unread check's condition as the trace keeps it: a fixed word, None where there was none, never a value."""
    return None if word is None else word if word in UNREAD_WORDS else 'other'


DECISION_BYTES = 64 * 1024  # the hook's decision file as read: its own bound of lines is DECISION_LIMIT


def tool_decisions(raw):
    """The hook's decisions as the record shapes keep them, every line screened again: the tool by its known name,
    allowed or refused, and the fixed code of the deciding condition. A line out of that form is counted, never kept.
    'absent' says the file was never written (no call reached the hook, or every write failed); 'unreadable' that it
    could not be read; a last line cut short, or the hook's own bound reached, is flagged."""
    from .claude_qualification_hook import ALLOWED_CODES, DECISION_LIMIT, KNOWN_TOOLS, REFUSED_CODES
    if raw is None:
        return {'status': 'absent'}
    if not isinstance(raw, bytes):
        return {'status': 'unreadable'}
    partial = bool(raw) and not raw.endswith(b'\n')
    kept, unrecognized, counts = [], 0, {}
    for line in raw.split(b'\n'):
        if not line:
            continue
        row = _decode(line)
        tool, decision, code = (row.get('tool'), row.get('decision'), row.get('code')) if row else (None,) * 3
        fixed = (decision == 'allowed' and code in ALLOWED_CODES) or (decision == 'refused' and code in REFUSED_CODES)
        if row is None or set(row) != {'tool', 'decision', 'code'} or tool not in (*KNOWN_TOOLS, '<other>') or not fixed:
            unrecognized += 1
            continue
        kept.append({'tool': tool, 'decision': decision, 'code': code})
        key = f'{tool} {decision} {code}'
        counts[key] = counts.get(key, 0) + 1
    return {'status': 'observed', 'count': len(kept), 'unrecognized': unrecognized, 'partial_last_line': partial,
            'bound_reached': len(kept) + unrecognized >= DECISION_LIMIT, 'by_decision': dict(sorted(counts.items())),
            'decisions': kept}


CHILD_STATES = ('observed', 'empty', 'absent', 'unreadable', 'record unavailable', 'not a native root')


def child_reading(seen):
    """What the child capture saw beside the root record, in fixed words: 'unobserved' when it never looked (the task
    stage not reached); else its polls, its last reading (observed with a count, empty: the folder with no agent file,
    absent: no folder, unreadable, the root record unavailable) and the most agent files any poll saw. A count is
    None where nothing could be counted, never zero by default."""
    if not isinstance(seen, dict) or not seen.get('polls'):
        return {'state': 'unobserved'}
    state = seen.get('state') if seen.get('state') in CHILD_STATES else 'unreadable'
    count = seen.get('count') if type(seen.get('count')) is int and seen['count'] >= 0 else None
    most = seen.get('most') if type(seen.get('most')) is int and seen['most'] >= 0 else None
    return {'state': state, 'polls': int(seen['polls']), 'count': count, 'most_seen': most}


# The fixed words a watch wait may keep in place of counts (claude_qualification_seat.watch_reading).
WATCH_WORDS = {'record unavailable': 'record unavailable', 'record unreadable': 'record unreadable'}
# The grouped restart's unread checks (claude_qualification_seat.unread_settled): each condition, first or final, is
# one of these fixed words; 'settled' only as the final word of a check that passed. Anything else renders 'other'.
UNREAD_WORDS = frozenset({
    'readiness', 'opening', 'launch', 'transport', 'inventory', 'record', 'drift', 'prefix', 'queued', 'queue_error',
    'turn_open', 'failure', 'limit', 'error_hold', 'input_hold', 'unrecorded_hold', 'turn', 'unreadable', 'growing',
    'settled'})


def diagnostics(*, prefix=None, baseline=None, baseline_launch=None, turn=False, ready=False,
                resume=None, resume_checked=False, cleanup=None, attempt=None, failures=None, frames=None,
                remote=None, launch_failure=None, waits=None, queue_waits=None, decisions=None, child=None):
    base_lines, baseline_lines, resume_lines, cleanup_lines = map(_lines, (prefix, baseline, resume, cleanup))
    zero = _input_time(baseline_launch, prefix, base_lines) or _input_time(baseline_launch, baseline, baseline_lines)
    aliases = {}
    saved = _view(prefix, base_lines, aliases=aliases, zero=zero, saved=True)
    if prefix is None and baseline is not None:
        saved['last_baseline_read'] = _view(baseline, baseline_lines, aliases=aliases, zero=zero)
    common = dict(aliases=aliases, zero=zero, prefix=prefix, base_lines=base_lines)
    resumed = _view(resume, resume_lines, **common) if resume_checked else {'status': 'not compared'}
    final = {'status': 'same as resume'} if cleanup is not None and cleanup == resume else _view(
        cleanup, cleanup_lines, **common)
    return {'format': 6, 'baseline_input_attempt': attempt if attempt is not None else input_attempt(),
            'baseline_input_time': 'observed' if zero else 'unavailable',
            'baseline_turn_proved': turn, 'baseline_ready_proved': ready,
            'saved_prefix': saved, 'resume_comparison': resumed, 'before_cleanup': final,
            'failures': {name: failure(item, aliases=aliases) for name, item in sorted((failures or {}).items())},
            'frames': dict(sorted((frames or {}).items())), 'remote': dict(sorted((remote or {}).items())),
            'tool_decisions': tool_decisions(decisions), 'child_paths': child_reading(child),
            **({'restart_waits': {name: wait(item, aliases=aliases) for name, item in waits.items()}}
               if waits else {}),
            **({'queue_waits': {name: wait(item, aliases=aliases) for name, item in queue_waits.items()}}
               if queue_waits else {}),
            **({'launch_failure': dict(launch_failure)} if launch_failure is not None else {})}
