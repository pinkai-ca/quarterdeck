"""Sanitized, bounded record shapes for a discarded Claude qualification seat."""

import json

from . import claude_qualification_evidence as evidence
from .claude import DATA_FLOW_ROWS, HISTORY_SUPPRESSION, INPUT_IGNORED, _Reader
from .base import when

ROW_LIMIT = 24
ARRAY_LIMIT = 3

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
    """One named wait of a stage as the trace keeps it: its outcome (proved, expired, stopped or unreached, or the
    submission's own word), its polls and time, the 1-based rows its last reading looked at with the shapes of those
    rows, never their values, and for a watch wait the three counts its last poll read, or the fixed word of a read
    that failed."""
    return {'outcome': item['outcome'], 'polls': item['polls'], 'elapsed_ms': item['elapsed_ms'],
            'read_rows': [index + 1 for index in item['read']],
            'rows': [{'row': index + 1, 'shape': _object(row, (), aliases)}
                     for index, row in sorted(item['rows'].items())],
            **({'progress': {name: int(count) for name, count in item['progress'].items()}
                             if isinstance(item['progress'], dict) else WATCH_WORDS[item['progress']]}
               if 'progress' in item else {})}


# The fixed words a watch wait may keep in place of counts (claude_qualification_seat.watch_reading).
WATCH_WORDS = {'record unavailable': 'record unavailable', 'record unreadable': 'record unreadable'}


def diagnostics(*, prefix=None, baseline=None, baseline_launch=None, turn=False, ready=False,
                resume=None, resume_checked=False, cleanup=None, attempt=None, failures=None, frames=None,
                remote=None, launch_failure=None, waits=None, queue_waits=None):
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
    return {'format': 4, 'baseline_input_attempt': attempt if attempt is not None else input_attempt(),
            'baseline_input_time': 'observed' if zero else 'unavailable',
            'baseline_turn_proved': turn, 'baseline_ready_proved': ready,
            'saved_prefix': saved, 'resume_comparison': resumed, 'before_cleanup': final,
            'failures': {name: failure(item, aliases=aliases) for name, item in sorted((failures or {}).items())},
            'frames': dict(sorted((frames or {}).items())), 'remote': dict(sorted((remote or {}).items())),
            **({'restart_waits': {name: wait(item, aliases=aliases) for name, item in waits.items()}}
               if waits else {}),
            **({'queue_waits': {name: wait(item, aliases=aliases) for name, item in queue_waits.items()}}
               if queue_waits else {}),
            **({'launch_failure': dict(launch_failure)} if launch_failure is not None else {})}
