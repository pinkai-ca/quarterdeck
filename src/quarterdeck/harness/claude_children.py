"""Measured Claude Code child execution, joined to its root conversation.

A child file proves starts, never an end merely because its parent returned.
The root's native notices settle its background Bash tasks. Every state reading
re-reads child evidence, including a child which changed without a root write.
"""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
import json
from pathlib import Path
import re
import stat

from .. import trusted_files
from .claude_background import BackgroundBash, LINKED_VERSION, dated_row, linked_root, native_task_id
from .claude_eligibility import UNBOUND
from .claude_record import object_lines, parse
from .json_record import projection_scope, when
from .types import ActiveTool

VERSION = '2.1.325'
ENDS = frozenset({'end_turn'})  # the explicit child return measured on this version
FINISHED = frozenset({'ended', 'ended-by-relaunch'})


def child_paths(record):
    record = Path(record)
    if record.suffix != '.jsonl':
        return []  # only a native root, '<session>.jsonl', has the measured child folder beside it
    parent = record.with_suffix('')
    folder = parent / 'subagents'
    for path in (parent, folder):
        try:
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise OSError('child directory is not a native directory')
        except FileNotFoundError:
            return []
    paths = sorted(folder.glob('agent-*.jsonl'))
    for path in paths:
        if (re.fullmatch(r'agent-[A-Za-z0-9_-]+\.jsonl', path.name) is None
                or not stat.S_ISREG(path.lstat().st_mode)):
            raise OSError('child record is not a native file')
    return paths


def seat_folder(record):
    record = Path(record)
    home = record.parent.parent.parent
    return (home.parent if record.is_absolute() and home.name == 'home'
            and home.parent.parent.name == 'seats' and home.parent.parent.parent.name == 'runtime'
            and record.parent.parent.name == 'projects' else None)


def launch_folder(record):
    """The seat's trusted folder, runtime/trusted/<seat>, where the service writes its launch evidence; never the
    seat's own folder, which its jail can write."""
    folder = seat_folder(record)
    return trusted_files.of_seat_folder(folder) if folder is not None else None


def current_launch(record):
    """Only this joined record's current, measured resumed launch can end old child processes."""
    folder = launch_folder(record)
    if folder is None:
        return None
    try:
        def text(name):
            path = folder / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError('launch evidence is not regular')
            return path.read_text()
        data = json.loads(text(trusted_files.LAUNCH))
        if (data.get('harness') != 'claude' or data.get('version') != VERSION
                or data.get('resume') != Path(record).stem or type(data.get('pid')) is not int
                or data['pid'] <= 0 or text(trusted_files.RECORD).strip() != str(record)):
            return None
        at = datetime.fromisoformat(data['at'].replace('Z', '+00:00'))
        expected = dict(record=str(record), at=data.get('at'), pool=data.get('pool'), harness='claude')
        joined = [json.loads(line) for line in text(trusted_files.LAUNCHES).splitlines() if line.strip()]
        if at is not None and at.tzinfo is not None and any(
                isinstance(row, dict) and all(row.get(key) == value for key, value in expected.items())
                for row in joined):
            return at
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return None


def fingerprint(record):
    from .base import record_fingerprint
    record = Path(record)
    paths = [record, *((record.with_suffix(''), record.with_suffix('') / 'subagents') if record.suffix == '.jsonl' else ()),
             *child_paths(record)]
    if folder := launch_folder(record):
        from .claude_watch import bindings_path
        paths.extend(folder / name for name in (trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.LAUNCHES))
        if bindings := bindings_path(record):
            paths.append(bindings)
    return tuple(part for path in paths for part in record_fingerprint(path))


@dataclass(frozen=True)
class ChildCarrier:
    """A queued_command attachment in a child record, in whatever mode (child_deliveries): the root queue reads only one
    in task-notification mode, and any other of the same delivery, source or prompt makes it ambiguous."""
    child: str
    index: int  # its row's place in its child record
    prompt: object
    source: object
    mode: object
    at: datetime | None
    stamped: bool  # its attachment's own time is the row's
    parented: bool  # its parent is an earlier row of the same child record
    version: object
    sidechain: object


@dataclass(frozen=True)
class ChildCall:
    child: str
    index: int
    name: object
    background: object  # the call's run_in_background argument as written
    at: datetime | None


@dataclass(frozen=True)
class ChildResult:
    child: str
    index: int
    task: object  # the background task id its result acknowledged, if any
    at: datetime | None
    error: bool
    timed: bool  # its result says the call timed out into the background (timedOutAfterMs)


@dataclass(frozen=True)
class ChildDeliveries:
    """Every child record's queued_command attachments by delivery id, by source and by prompt, and its tool calls and
    results by call id, from one stable reading of all of them (child_deliveries). Plain values: the root queue judges
    each item."""
    deliveries: dict
    sources: dict
    prompts: dict
    calls: dict
    results: dict


# The last stable reading of each record's children, by the fingerprint of every child file it read: a state reading
# that finds the same files reads none of them again. Bounded; any change of a file, or of the set of files, reads anew.
_READINGS: dict = {}
_READINGS_BOUND = 64


def child_deliveries(record):
    """The child records of RECORD, read whole and stably: their files are the same before and after the reading, every
    line is complete (an unfinished tail row, in any child, may hold anything, so nothing is proved while one is being
    written) and every line is a JSON object; otherwise None, and nothing is proved from them. Read beside the record at
    each reading, for the root queue's child-carried items (TaskNoticeQueue.child_delivery_span); a reading of files
    whose fingerprints are all unchanged since the last stable one is that reading."""
    from .base import record_fingerprint
    try:
        paths = child_paths(record)
        before = (tuple(str(path) for path in paths),
                  tuple(part for path in paths for part in record_fingerprint(path)))
        kept = _READINGS.get(str(record))
        if kept is not None and kept[0] == before:
            return kept[1]
        deliveries, sources, prompts, calls, results = {}, {}, {}, {}, {}
        for path in paths:
            child = path.stem.removeprefix('agent-')
            rows = []
            with path.open('rb') as stream:
                for line in stream:
                    if not line.endswith(b'\n'):
                        return None  # an unfinished tail row: this child's evidence is not complete
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        return None
                    rows.append(row)
            earlier = set()  # the uuids of the rows before this one: a parent is never a later row
            for index, row in enumerate(rows):
                at = when(row.get('timestamp')) if isinstance(row.get('timestamp'), str) else None
                attachment = row.get('attachment')
                if (row.get('type') == 'attachment' and isinstance(attachment, dict)
                        and attachment.get('type') == 'queued_command'):
                    found = ChildCarrier(
                        child, index, attachment.get('prompt'), attachment.get('source_uuid'),
                        attachment.get('commandMode'), at, attachment.get('timestamp') == row.get('timestamp'),
                        row.get('parentUuid') in earlier, row.get('version'), row.get('isSidechain'))
                    deliveries.setdefault(attachment.get('delivery_id'), []).append(found)
                    sources.setdefault(attachment.get('source_uuid'), []).append(found)
                    if isinstance(attachment.get('prompt'), str):
                        prompts.setdefault(attachment['prompt'], []).append(found)
                for block in blocks(row, 'tool_use'):
                    arguments = block.get('input') if isinstance(block.get('input'), dict) else {}
                    calls.setdefault(block.get('id'), []).append(ChildCall(
                        child, index, block.get('name'), arguments.get('run_in_background'), at))
                for block in blocks(row, 'tool_result'):
                    value = row.get('toolUseResult')
                    results.setdefault(block.get('tool_use_id'), []).append(ChildResult(
                        child, index, value.get('backgroundTaskId') if isinstance(value, dict) else None, at,
                        block.get('is_error', False) is not False,
                        isinstance(value, dict) and type(value.get('timedOutAfterMs')) is int))
                if isinstance(row.get('uuid'), str):
                    earlier.add(row['uuid'])
        after = child_paths(record)
        if (tuple(str(path) for path in after), tuple(part for path in after for part in record_fingerprint(path))) != before:
            return None
        reading = ChildDeliveries(deliveries, sources, prompts, calls, results)
        if len(_READINGS) >= _READINGS_BOUND:
            _READINGS.pop(next(iter(_READINGS)))
        _READINGS[str(record)] = before, reading
        return reading
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def blocks(row, kind):
    content = row.get('message', {}).get('content')
    return [block for block in content if isinstance(block, dict) and block.get('type') == kind] if isinstance(content, list) else []


@dataclass
class Agent:
    name: str
    started: datetime
    version: str
    child: str | None = None
    invalid: bool = False
    acknowledged: datetime | None = None
    output: str | None = None
    finished_at: datetime | None = None
    compacted: bool = False
    call_uuid: str | None = None
    result_uuid: str | None = None
    fetches: int | None = None
    call_line: int | None = None  # the record line of its call row, where the reader gave one (Children.at_line)


def _shape(value, **fields):
    return (isinstance(value, dict) and value.keys() == fields.keys()
            and all(type(value[key]) is kind for key, kind in fields.items()))


def _texts(value):
    return (isinstance(value, list) and bool(value)
            and all(_shape(part, type=str, text=str) and part['type'] == 'text' for part in value))


def _direct(block, name, *fields):
    return (_shape(block, type=str, name=str, id=str, input=dict, caller=dict)
            and block['type'] == 'tool_use' and block['name'] == name and native_task_id(block['id'])
            and block['caller'] == {'type': 'direct'} and _shape(block['input'], **dict.fromkeys(fields, str)))


def _message(row, role):
    message = row.get('message')
    if (row.get('type') == role and isinstance(message, dict) and message.get('role') == role
            and row.get('isApiErrorMessage', False) is False):
        return message
    return {}


def _native(row, session, sidechain):
    return (row.get('version') == LINKED_VERSION and row.get('sessionId') == session
            and row.get('isSidechain') is sidechain and native_task_id(row.get('uuid'))
            and dated_row(when(row.get('timestamp')), row) is not None)


def _linked(row, uuid):
    return uuid is not None and row.get('parentUuid') == row.get('sourceToolAssistantUUID') == uuid


def _completed_result(agent, session, call, row, block, value):
    """A synchronous return offers a pairing. The child must still prove every call and its own end."""
    if not (agent.version == LINKED_VERSION and _native(row, session, False)
            and row.get('session_id') == session and _linked(row, agent.call_uuid)
            and _message(row, 'user').get('content') == [block]
            and _shape(block, type=str, tool_use_id=str, content=list)
            and block['type'] == 'tool_result' and block['tool_use_id'] == call
            and len(block['content']) == 1 and _texts(block['content'])
            and _shape(value, status=str, agentId=str, agentType=str, canContinueAgent=bool, content=list,
                       harnessNoteCount=int, harnessSectionHash=str, harnessTailCount=int, prompt=str,
                       resolvedModel=str, toolStats=dict, toolsUsed=list, totalDurationMs=int,
                       totalTokens=int, totalToolUseCount=int, usage=dict)
            and value['status'] == 'completed' and native_task_id(value['agentId']) and value['canContinueAgent']
            and len(value['content']) in (2, 3) and _texts(value['content']) and value['toolsUsed'] == ['WebFetch']
            and all(item >= 0 for item in value.values() if type(item) is int)):
        return False
    stats = value['toolStats']
    return (_shape(stats, bashCount=int, editFileCount=int, linesAdded=int, linesRemoved=int,
                   otherToolCount=int, readCount=int, searchCount=int)
            and stats['otherToolCount'] == value['totalToolUseCount'] > 0
            and all(count == 0 for key, count in stats.items() if key != 'otherToolCount'))


def _fetch_result(block, value):
    if (_shape(block, type=str, tool_use_id=str, content=str, is_error=bool)
            and block['is_error'] and isinstance(value, str)):
        return 'error'
    if (_shape(block, type=str, tool_use_id=str, content=str)
            and _shape(value, bytes=int, code=int, codeText=str, durationMs=int, result=str, url=str)
            and value['bytes'] >= 0 and value['durationMs'] >= 0):
        return 'result'
    return None


# Context can exclude a sequence, never supply a call or a return.
_START = ('environment', 'model', 'empty-flow', 'session_context', 'date', 'credential_org',
          'remote_session_change', 'initial-snapshot', 'api-request-shape', 'api-request')
_REMINDER = ('total_tokens_reminder', 'api-request')
_CONTEXT = ('result-snapshot', 'mcp_instructions_delta', *_REMINDER)


def _fetch_context(events):
    """Every request starts a group of fetch events or the separately checked final pair."""
    pos = len(_START)
    if events[:pos] != _START:
        return False
    if events[pos:pos + 1] == ('thinking',):
        pos += 1
    context = _CONTEXT
    while pos < len(events):
        if events[pos] != 'call':
            return False
        while pos < len(events) and events[pos] in ('call', 'result', 'flow'):
            pos += 1
        if events[pos - 1] == 'call' or events[pos:pos + len(context)] != context:
            return False
        pos += len(context)
        if pos == len(events):
            return True
        if events[pos:pos + 2] != ('thinking', 'text'):
            return False
        pos += 2
        context = _REMINDER
    return False


def _flow_batch(numbers, width, returns):
    """Check one row in call order, independently of other batches or singleton widths."""
    size = len(numbers)
    if numbers != list(range(numbers[0], numbers[0] + size)):
        return False
    if size == 1:
        return returns == ['result'] or width == 1 and returns == ['error']
    if size == 3:
        return width == 1 and returns == ['result'] * 3
    # Only the first of four may still be outstanding. Its own linked return is mandatory later.
    return size == 4 and width == 3 and returns == [None, 'result', 'result', 'result']


_ATTACHMENT = dict(agentId=str, attachment=dict, cwd=str, dataFlowOn=bool, entrypoint=str, gitBranch=str,
                   isSidechain=bool, parentUuid=str, sessionId=str, timestamp=str, type=str, userType=str,
                   uuid=str, version=str)
_DETAILS = {
    'environment': dict(snapshot=dict),
    'model': dict(identity=dict, text=str),
    'session_context': dict(context=dict),
    'date': dict(date=str),
    'credential_org': dict(organizationUuid=str),
    'remote_session_change': dict(commit=str, managedCommit=bool, managedPr=bool, pr=str,
                                  sendUserFileHint=bool, url=str),
    'mcp_instructions_delta': dict(addedBlocks=list, addedNames=list, removedNames=list),
    'total_tokens_reminder': dict(text=str),
}


def _snapshot_kind(value):
    common = dict(type=str, contextRendering=str, echoWireToolInputs=bool, reminderFold=bool, systemPrompt=list)
    prompt = value.get('systemPrompt')
    if not isinstance(prompt, list) or len(prompt) != 4 or not all(isinstance(item, str) for item in prompt):
        return None
    if _shape(value, **common):
        return 'initial-snapshot'
    if (_shape(value, **common, cliPrefix=str, inlineTools=bool, keptReminders=bool, systemTurns=bool,
               toolChangeHeader=bool, tools=list)
            and len(value['tools']) == 1 and isinstance(value['tools'][0], dict)):
        return 'result-snapshot'
    return None


def _attachment_kind(row, slug):
    """The closed set of context envelopes beside a completed fetch. Opaque values give no evidence."""
    value = row.get('attachment')
    kind = value.get('type') if isinstance(value, dict) else None
    if not isinstance(kind, str):
        return None
    fields = _ATTACHMENT.copy()
    if slug:
        fields['slug'] = str
    if kind not in ('credential_org', 'prompt_snapshot'):
        fields.update(renderedRole=str, rendered=list)
        rendered = row.get('rendered')
        if (not isinstance(rendered, list) or len(rendered) != 1 or not _shape(rendered[0], content=str)
                or (row.get('renderedRole') == 'user') != (kind in ('session_context', 'remote_session_change'))):
            return None
    if kind == 'remote_session_change':
        fields['renderedBesideToolResult'] = bool
        if row.get('renderedBesideToolResult') is not True:
            return None
    if not _shape(row, **fields):
        return None
    if kind == 'prompt_snapshot':
        return _snapshot_kind(value)
    if kind not in _DETAILS or not _shape(value, type=str, **_DETAILS[kind]):
        return None
    if kind == 'mcp_instructions_delta':
        if value['removedNames']:
            return None
        for items in (value['addedNames'], value['addedBlocks']):
            if len(items) not in (3, 4) or not all(isinstance(item, str) for item in items):
                return None
    return kind


class _Fetches:
    """Separate ledgers for returns and bookkeeping. Only a complete trace may explain either."""
    def __init__(self):
        self.calls = {}
        self.results = {}
        self.items = set()
        self.events = []
        self.slug = None

    def call(self, block, uuid):
        if not _direct(block, 'WebFetch', 'prompt', 'url') or block['id'] in self.calls:
            return False
        number = len(self.calls) + 1
        self.calls[block['id']] = number, uuid
        self.events.append('call')
        return True

    def result(self, block, row):
        call = block.get('tool_use_id')
        kind = _fetch_result(block, row.get('toolUseResult'))
        if not kind or block['type'] != 'tool_result' or call not in self.calls or call in self.results:
            return False
        _, uuid = self.calls[call]
        if not _linked(row, uuid) or (call in self.items and kind != 'result'):
            return False
        self.results[call] = kind
        self.events.append('result')
        return True

    def flow(self, row, session, identity):
        if not (_shape(row, type=str, v=int, sessionId=str, agentId=str, records=list) and row['v'] == 1
                and row['sessionId'] == session and row['agentId'] == identity):
            return False
        if not row['records']:
            self.events.append('empty-flow')
            return True
        if len(row['records']) not in (1, 3, 4):
            return False
        width, numbers, returns = None, [], []
        for item in row['records']:
            if not (_shape(item, tool_name=str, tool_use_id=str, web=list) and item['tool_name'] == 'WebFetch'
                    and len(item['web']) == 1 and isinstance(item['web'][0], list)):
                return False
            call, counts = item['tool_use_id'], item['web'][0]
            if (call not in self.calls or call in self.items or len(counts) not in (1, 3)
                    or width not in (None, len(counts)) or any(type(n) is not int or n < 0 for n in counts)):
                return False
            width = len(counts)
            self.items.add(call)
            numbers.append(self.calls[call][0])
            returns.append(self.results.get(call))
        if not _flow_batch(numbers, width, returns):
            return False
        self.events.append('flow')
        return True

    def complete(self, count):
        return (len(self.calls) == count and self.calls.keys() == self.results.keys() == self.items
                and _fetch_context(tuple(self.events)))


def _completed_child(source, session, identity, agent, uuids):
    """Validate the entire sidechain before relaxing either of the two linked-leaf holds."""
    fetches = _Fetches()
    seen = set()
    messages = set()
    previous = previous_at = None
    latest = agent.started
    ending = None
    copies = 0
    for index, (_, row) in enumerate(source):
        kind = row.get('type')
        if ending is not None:
            message = _message(row, 'assistant')
            parts = message.get('content')
            return (index == len(source) - 1 and _native(row, session, True) and row.get('agentId') == identity
                    and row['uuid'] not in seen and row['uuid'] not in uuids and row.get('parentUuid') == previous
                    and previous_at < when(row['timestamp']) <= agent.acknowledged
                    and message.get('id') == ending and message.get('stop_reason') == 'end_turn'
                    and _texts(parts) and len(parts) == 1 and fetches.complete(agent.fetches))
        # Copies can only occur in the metadata gap before a request. Never require one or read its contents.
        if kind == 'api-request-blob':
            copies += 1
            continue
        if copies:
            limit = 2 if not fetches.calls else 3
            if kind != 'api-request' or copies > limit:
                return False
            copies = 0
        if kind in ('api-request', 'api-request-shape'):
            fetches.events.append(kind)
            continue
        if kind == 'data-flow-records':
            if not fetches.flow(row, session, identity):
                return False
            continue
        if not (_native(row, session, True) and row.get('agentId') == identity
                and row['uuid'] not in seen and row['uuid'] not in uuids):
            return False
        at = when(row['timestamp'])
        if not agent.started <= at <= agent.acknowledged:
            return False
        first = index == 0
        if first:
            if kind != 'user' or 'parentUuid' not in row or row['parentUuid'] is not None:
                return False
        elif previous is None or kind != 'user' and row.get('parentUuid') != previous:
            return False
        # A tool return points to its own call (checked on both links in result), even out of order.
        parent_at = previous_at
        previous, previous_at = row['uuid'], at
        seen.add(row['uuid'])
        if kind == 'attachment':
            # Returns and flow items are unique subsets of the calls seen so far.
            # Neither can be supplied by a later group.
            if not (len(fetches.calls) == len(fetches.results) == len(fetches.items)):
                return False
            if fetches.slug is None:
                fetches.slug = 'slug' in row
            context = _attachment_kind(row, fetches.slug)
            if context is None or at < parent_at:
                return False
            fetches.events.append(context)
            continue
        if kind not in ('user', 'assistant') or at < latest:
            return False
        latest = at
        message = _message(row, kind)
        if kind == 'user' and 'id' in message:
            messages.add(message['id'])
        parts = message.get('content')
        if first:
            if not isinstance(parts, str) or 'toolUseResult' in row:
                return False
            continue
        if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
            return False
        block = parts[0]
        if kind == 'user':
            if not fetches.result(block, row):
                return False
        elif message.get('stop_reason') == 'end_turn':
            ending = message.get('id')
            if (not isinstance(ending, str) or not ending or ending in messages or block.get('type') != 'thinking'
                    or at <= parent_at or tuple(fetches.events[-2:]) != _REMINDER):
                return False
        elif message.get('stop_reason') != 'tool_use':
            return False
        else:
            messages.add(message.get('id'))
            if block.get('type') in ('thinking', 'text'):
                fetches.events.append(block['type'])
            elif not fetches.call(block, row['uuid']):
                return False
    return False


class Leaf:
    def __init__(self, path, session, ignored, title_valid, binding=UNBOUND, *, completed=None, root_uuids=()):
        # The child's own Bash forms are no part of the child case: its background stays unbound.
        self.background = BackgroundBash()
        self.binding = binding
        self.call_times = {}
        self.live = {}
        self.known = True
        self.open = None
        self.ended_at = None
        self.started = None
        self.version = None
        self.latest = None
        self.queued = []
        agent = path.stem.removeprefix('agent-')
        proved = False
        if completed is None:
            skipped = []
            with projection_scope():
                source = object_lines(path, lambda *item: skipped.append(item))
            if skipped:
                self.known = False
        else:
            # Use the very same rows for both the narrow proof and the normal lifetime checks below.
            with projection_scope():
                snapshot = parse(path)
            source = list(snapshot.rows)
            proved = (snapshot.ends_newline and not snapshot.skipped and len(source) == snapshot.line_count
                      and _completed_child(source, session, agent, completed, root_uuids))
            if not proved:
                self.known = False
        for _, row in source:
            kind = row.get('type')
            if kind in ('assistant', 'user'):
                version = row.get('version')
                if (row.get('sessionId') != session or row.get('agentId') != agent
                        or row.get('isSidechain') is not True
                        or version not in binding.versions('child', (VERSION, LINKED_VERSION))
                        or self.version is not None and version != self.version
                        or not isinstance(row.get('message'), dict) or row['message'].get('role') != kind):
                    self.known = False
                    continue
                self.version = version
            at = when(row.get('timestamp'))
            linked_leaf = binding.measured('child', self.version) == LINKED_VERSION
            if linked_leaf and kind in ('user', 'assistant'):
                if (at is None or self.latest is not None and at < self.latest
                        or row.get('isApiErrorMessage') is True):
                    self.known = False
                self.latest = at
            if kind == 'assistant':
                if not isinstance(row['message'].get('content'), list):
                    self.known = False
                    continue
                self.open = True
                self.started = self.started or at
                for block in blocks(row, 'tool_use'):
                    call, name, args = block.get('id'), block.get('name'), block.get('input')
                    if (not isinstance(call, str) or not call or not isinstance(name, str)
                            or not name or call in self.live or not isinstance(args, dict) or at is None):
                        self.known = False
                        continue
                    if (name in ('Agent', 'Task') or name != 'Bash' and args.get('run_in_background')
                            or linked_leaf and name != 'Bash' and not (proved and name == 'WebFetch')):
                        self.known = False  # nested delegation is not a measured join
                    self.live[call] = ActiveTool(name, at)
                    self.call_times[call] = at
                    self.background.call(call, name, args, at, row.get('version'))
                if row.get('message', {}).get('stop_reason') in ENDS:
                    if at is None:
                        self.known = False
                    else:
                        self.open, self.ended_at = False, at
            elif kind == 'user':
                self.open = True
                self.started = self.started or at
                for block in blocks(row, 'tool_result'):
                    call = block.get('tool_use_id')
                    if linked_leaf and (call not in self.live
                            or type(block.get('is_error', False)) is not bool):
                        self.known = False
                    self.background.result(call, row, block, at)
                    self.live.pop(call, None)
            elif kind == 'queue-operation':
                text = row.get('content')
                if row.get('operation') == 'enqueue' and isinstance(text, str):
                    self.queued.append(text)
                elif row.get('operation') == 'remove' and isinstance(text, str) and text in self.queued:
                    self.queued.remove(text)
                else:
                    self.known = False
            elif kind == 'attachment':
                value = row.get('attachment')
                if isinstance(value, dict) and value.get('type') == 'task_status' and value.get('taskType') == 'local_bash':
                    self.background.running(value, at, row.get('version'))
            elif kind == 'data-flow-records' and linked_leaf:
                if proved:
                    continue  # each item was matched to a completed synchronous fetch
                if (type(row.get('v')) is not int or row != dict(type=kind, v=1, sessionId=session,
                                                               agentId=agent, records=[])):
                    self.known = False
            elif kind == 'ai-title' and not title_valid(row):
                self.known = False
            elif kind not in ('system', *ignored):
                self.known = False
        if self.background.unknown_calls or self.background.unbound:
            self.known = False


class Children:
    def __init__(self, record, binding=UNBOUND):
        self.record = Path(record)
        self.binding = binding
        self.sessions = set()
        self.agents = {}
        self.uuids = Counter()
        self.calls = Counter()
        self.returns = Counter()
        self.claims = Counter()
        self.direct = None
        self.compacted_at = None
        self.unknown = False
        self.tasks = {}  # the last projected task phases, including ended-by-relaunch
        self.added_doubt = True  # whether the last projection added doubt or work of its own (project); unread: True
        # The record line of the row being taken (the reader sets it before each row), and per call and per child the
        # lines of every root row naming it: its call, its results and its notices; its launch result's claim. Read only
        # by the boot's rule of owned_agents.
        self.at_line = None
        self.named_lines = {}
        self.claim_lines = {}
        self.boot_attributed = False  # the last owned_agents settled all of the projection's doubt by the boot
        # What the last projection added and why, kept only where the automatic counted decision's own disposable
        # reading asks (project's SOURCES; owned_agents): each extra tool with its source, its children's records and
        # whether the projection read anything in doubt. Every other reading keeps None.
        self.extra_sources = None

    def observe(self, row):
        # Retain identities alone. A later duplicate can revoke an earlier pairing on a cached append.
        self.direct = None
        if row.get('type') in ('assistant', 'user') and isinstance(row.get('message'), dict):
            if isinstance(uuid := row.get('uuid'), str):
                self.uuids[uuid] += 1
            for block in blocks(row, 'tool_use'):
                if isinstance(call := block.get('id'), str):
                    self.calls[call] += 1
                    self.named_lines.setdefault(call, []).append(self.at_line)
                if (block.get('name') == 'Agent' and _native(row, self.record.stem, False)
                        and _message(row, 'assistant').get('stop_reason') == 'tool_use'
                        and row['message']['content'] == [block]
                        and _direct(block, 'Agent', 'description', 'prompt', 'subagent_type')):
                    self.direct = call, uuid
            for block in blocks(row, 'tool_result'):
                if isinstance(call := block.get('tool_use_id'), str):
                    self.returns[call] += 1
                    self.named_lines.setdefault(call, []).append(self.at_line)
            value = row.get('toolUseResult')
            if isinstance(value, dict) and isinstance(child := value.get('agentId'), str):
                self.claims[child] += 1
                self.claim_lines.setdefault(child, []).append(self.at_line)
        if row.get('type') in ('assistant', 'user') and not row.get('isSidechain'):
            session = row.get('sessionId')
            if isinstance(session, str) and session:
                self.sessions.add(session)
        if self.binding.measured('child', row.get('version')) != LINKED_VERSION:
            return
        if (row.get('type') == 'system' and row.get('subtype') == 'compact_boundary'
                and linked_root(row, self.record.stem)):
            self.compacted_at = when(row.get('timestamp'))
            if self.compacted_at is None:
                self.unknown = True
            for agent in self.agents.values():
                if self.binding.measured('child', agent.version) == LINKED_VERSION:
                    agent.compacted = True
        if row.get('type') == 'attachment':
            attachment = row.get('attachment')
            if (isinstance(attachment, dict) and attachment.get('type') == 'task_status'
                    and attachment.get('status') == 'completed'):
                self.unknown = True  # the stripped witness lacks this carrier's type and timing

    def call(self, call, name, args, at, version, *, linked=True):
        if name not in ('Agent', 'Task'):
            return False
        # An accepted Agent call still needs a measured result. Older Task forms stay opaque.
        linked_form = self.binding.measured('child', version) == LINKED_VERSION
        supported = (name == 'Agent' and (version == VERSION or linked_form and linked)
                     and isinstance(call, str) and bool(call)
                     and isinstance(args, dict) and at is not None and call not in self.agents)
        if supported:
            self.agents[call] = Agent(name, at, version, call_line=self.at_line)
            if self.direct and self.direct[0] == call:
                self.agents[call].call_uuid = self.direct[1]
        else:
            self.unknown = True
        return supported

    def result(self, call, row, block, at):
        agent = self.agents.get(call)
        if agent is None:
            return
        value = row.get('toolUseResult')
        child = value.get('agentId') if isinstance(value, dict) else None
        if (agent.child is None and at is not None and at >= agent.started
                and _completed_result(agent, self.record.stem, call, row, block, value)):
            agent.child = child
            agent.acknowledged = agent.finished_at = at
            agent.result_uuid = row['uuid']
            agent.fetches = value['totalToolUseCount']
            return
        if (row.get('version') == agent.version and isinstance(value, dict) and value.get('isAsync') is True
                and value.get('status') == 'async_launched' and isinstance(child, str)
                and re.fullmatch(r'[A-Za-z0-9_-]+', child) is not None and not block.get('is_error', False)
                and at is not None and at >= agent.started and agent.child is None):
            if self.binding.measured('child', agent.version) == LINKED_VERSION:
                output = value.get('outputFile')
                if (not linked_root(row, self.record.stem) or not isinstance(output, str) or not 0 < len(output) <= 4096
                        or any(other.child == child for other in self.agents.values())):
                    agent.invalid = True
                    return
                agent.output = output  # equality with native notice only
            agent.child, agent.acknowledged = child, at
        else:
            agent.invalid = True

    def notice(self, notice, at):
        candidates = [(call, agent) for call, agent in self.agents.items() if agent.child == notice.task]
        if len(candidates) != 1:
            self.unknown = True
            return
        call, agent = candidates[0]
        self.named_lines.setdefault(call, []).append(self.at_line)
        if (agent.fetches is not None or self.binding.measured('child', agent.version) != LINKED_VERSION
                or agent.compacted
                or agent.output != notice.output
                or notice.call not in (None, call) or at < agent.acknowledged
                or agent.finished_at is not None and at < agent.finished_at):
            self.unknown = True
            return
        agent.finished_at = at if notice.kind == 'finished' else None

    def project(self, state, background, ignored, title_valid, *, launched_at=None, settled_watches=(), native=False,
                pair=False, absorbed_calls=(), sources=False):
        """A fresh view: never mutate the root reader's cached tasks or buffered notices.

        ``pair``: both tool views from this one reading of the children, (as before, 'ended-native'), so the two
        can never differ in their child paths, leaves, launch, errors or extra work.

        ``sources``: only for the automatic counted decision's own disposable reading, keep what owned_agents reads.

        ``added_doubt`` says afterwards whether this projection itself added any doubt or work beside the root's own
        background: True unless it read no child at all, or read every child known with no task, agent work or live
        call of its own. It changes no view, and fails closed."""
        self.tasks = {}
        self.added_doubt = True
        self.extra_sources = None
        flags = (False, True) if pair else (native,)

        def views(source, finish=lambda found: found):
            # A proved later-turn absorption changes only the final native tool projection.
            projected = set(settled_watches).union(absorbed_calls) if absorbed_calls else settled_watches
            found = tuple(finish(source.state(state, launched_at=launched_at, native=flag,
                                              settled_watches=projected if flag else settled_watches))
                          for flag in flags)
            return found if pair else found[0]
        try:
            paths = child_paths(self.record)
            if not paths and not self.agents and not self.unknown:
                found = views(background)
                self.added_doubt = False
                if sources:
                    self.extra_sources = (False, (), {}, frozenset(), False)
                return found
            if self.sessions != {self.record.stem}:
                return views(background, lambda found: replace(found, pending_tools=None))
            completed = {}
            causes = set()  # each cause of this projection's doubt, for the boot's rule of owned_agents alone
            for call, agent in self.agents.items():
                if agent.fetches is None:
                    continue
                if (agent.invalid or agent.compacted or self.uuids[agent.call_uuid] != 1
                        or self.uuids[agent.result_uuid] != 1 or self.claims[agent.child] != 1
                        or self.calls[call] != 1 or self.returns[call] != 1):
                    causes.add(('agent', call))
                    continue
                completed[agent.child] = agent
            leaves = {}
            for path in paths:
                identity = path.stem.removeprefix('agent-')
                leaves[identity] = Leaf(path, self.record.stem, ignored, title_valid, self.binding,
                                        completed=completed.get(identity), root_uuids=self.uuids)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return views(background, lambda found: replace(found, pending_tools=None))
        view = deepcopy(background)
        if self.unknown:
            causes.add(('reader',))
        if not completed.keys() <= leaves.keys():
            causes.add(('completed-without-record',))
        if completed:
            # The root ledger places complete rows only. An unfinished tail supplies no proof.
            if background.ordinal is None:
                causes.add(('unfinished-tail',))
            # A fetch has exactly one owner, even across sibling records and the root.
            local = set()
            for leaf in leaves.values():
                if any(call in local or call in self.calls or call in self.returns for call in leaf.call_times):
                    causes.add(('fetch-owner',))
                local.update(leaf.call_times)
        ownership = {}
        relaunched = current_launch(self.record)
        for identity, leaf in leaves.items():
            if not leaf.known:
                causes.add(('leaf', identity))
            for call, task in leaf.background.tasks.items():
                if call in view.tasks or task.task in view.task_calls:
                    causes.add(('child-task', identity))
                    continue
                ownership[call] = identity
                task.inbox_watch_started = None  # a child's watch is never this seat's resting watch
                view.tasks[call] = task
                view.task_calls[task.task] = call
                for early in view.early.pop(call, ()):
                    view.notice(task, *early)
                # The background evidence rule: anything seen of the command after the launch, or not dated at
                # all, holds it; only a command whose evidence all precedes the launch ended with it.
                if (task.version == VERSION and task.phase == 'pending' and not task.invalid and relaunched is not None
                        and leaf.call_times.get(call) is not None and leaf.call_times[call] < relaunched
                        and not task.undated_evidence
                        and task.other_evidence_at is not None and task.other_evidence_at < relaunched):
                    task.phase, task.terminal, task.latest = 'ended-by-relaunch', 'relaunch', relaunched
        self.tasks = view.tasks
        extra = []
        origins = [] if sources else None
        associated = set()
        for call, agent in self.agents.items():
            if agent.invalid:
                causes.add(('invalid', call))
            if agent.child is None:
                continue  # its native root call is still pending until the launch result
            associated.add(agent.child)
            leaf = leaves.get(agent.child)
            settled = (leaf is not None and leaf.known and leaf.open is False and not leaf.live
                       and not leaf.queued and leaf.ended_at is not None and leaf.ended_at >= agent.started)
            if self.binding.measured('child', agent.version) == LINKED_VERSION:
                settled = (settled and leaf.version == agent.version and leaf.started is not None
                           and leaf.started >= agent.started and agent.finished_at is not None
                           and agent.finished_at >= max(leaf.ended_at, agent.acknowledged))
            elif leaf is not None and self.binding.measured('child', leaf.version) == LINKED_VERSION:
                settled = False
            if leaf is not None:
                tasks = [task for key, task in view.tasks.items() if ownership.get(key) == agent.child]
                settled = settled and all(task.phase in FINISHED and not task.invalid for task in tasks)
                # A first return can be interim: the callback wakes the child after its command ends.
                terminal_times = [task.latest for task in tasks if task.phase == 'ended']
                settled = settled and (not terminal_times or leaf.ended_at >= max(terminal_times))
            if not settled:
                extra.append(ActiveTool(agent.name, agent.started))
                if sources:
                    origins.append(('agent', call))
        for identity, leaf in leaves.items():
            extra.extend(leaf.live.values())
            if sources:
                origins.extend(('live', identity) for _ in leaf.live)
            if (completed or self.binding.measured('child', leaf.version) == LINKED_VERSION) and identity not in associated:
                causes.add(('unassociated', identity))
            if identity not in associated and (leaf.open is not False or leaf.queued):
                extra.append(ActiveTool('Agent', leaf.started))
                if sources:
                    origins.append(('unassociated', identity))
        unknown = bool(causes)
        found = views(view, lambda projected: replace(
            projected, pending_tools=None if projected.pending_tools is None or unknown else
            projected.pending_tools + tuple(tool.name for tool in extra),
            active_tools=projected.active_tools + tuple(extra)))
        self.added_doubt = bool(unknown or extra or ownership)
        if sources:
            self.extra_sources = (bool(unknown or ownership), tuple(zip(extra, origins, strict=True)), leaves,
                                  frozenset(causes), bool(ownership))
        return found

    def owned_agents(self, proof, session, boot=None) -> tuple | None:
        """For the counted decision alone: the extra tools of the last projection (project), every one an Agent
        positively owned as the seat's own unfinished background work of one of PROOF's windows (an earlier launch of
        this record, earlier_launches.Proof, read through its own window()); None where any extra is not, or the
        projection read any doubt.

        Owned: its call is an exact root Agent call of SESSION (the main thread's own row, alone in its message), seen
        once, returned once, with one acknowledged asynchronous launch result naming a child no other call names, both
        inside the same one window; its child's record is read, known, closed, with no live call, nothing queued and no
        background task of its own; and no extra comes from anything else. Nothing is claimed ended.

        BOOT, (the boot's start, the verified prefix's row count), is given only where the decision read a machine
        restart's settlement. Then an Agent the machine ended is set aside too (_boot_ended), with its child record's
        own live calls dated before the boot, and neither its child record's unreadable rows nor a compaction after its
        call is doubt: the projection's doubt must then come from those alone (boot_attributed). Without BOOT this is
        exactly the rule above."""
        self.boot_attributed = False
        if self.extra_sources is None or self.sessions != {session}:
            return None
        doubt, extras, leaves, causes, ownership = self.extra_sources
        ended = set()
        if boot is not None:
            ended = {call for tool, (kind, call) in extras
                     if kind == 'agent' and self._boot_ended(proof, boot, tool, call)}
        if doubt:
            allowed = {('agent', call) for call in ended} | {('leaf', self.agents[call].child) for call in ended}
            if not ended or ownership or not causes <= allowed:
                return None
            self.boot_attributed = True
        children = {self.agents[call].child for call in ended}
        owned = []
        for tool, (kind, call) in extras:
            if kind == 'agent' and call in ended:
                owned.append(tool)
                continue
            if (kind == 'live' and call in children and tool.started is not None and tool.started < boot[0]):
                owned.append(tool)  # the ended Agent's own child work, dated before the boot: it ended with it
                continue
            agent = self.agents.get(call) if kind == 'agent' else None
            if agent is None or agent.invalid or agent.compacted or agent.fetches is not None:
                return None  # a live child call, an unassociated child, or an agent in any doubt
            child = agent.child
            span = proof.window(agent.started)
            leaf = leaves.get(child) if child is not None else None
            if (agent.call_uuid is None or self.uuids[agent.call_uuid] != 1 or self.calls[call] != 1
                    or self.returns[call] != 1 or child is None or self.claims[child] != 1
                    or sum(other.child == child for other in self.agents.values()) != 1
                    or agent.output is None or agent.acknowledged is None or span is None
                    or proof.window(agent.acknowledged) != span
                    or leaf is None or not leaf.known or leaf.open is not False or leaf.live or leaf.queued
                    or tool != ActiveTool(agent.name, agent.started)):
                return None
            owned.append(tool)
        return tuple(owned)

    def _boot_ended(self, proof, boot, tool, call) -> bool:
        """Whether the Agent of CALL ended with the machine, since no process of a launch before a machine restart
        survives it: an exact root Agent call of the session, seen once and returned once, with a launch result naming
        a child that one claim and no other call names; its call row, and every root row naming it or claiming its
        child, inside the verified prefix (BOOT[1] rows: a parsed line number at most P); its start, acknowledgement
        and any finish dated before the boot's start (BOOT[0]) and in one earlier launch's window of PROOF. Its child
        record's state and a compaction after it are not read here. An Agent of the current launch, or one with any
        row after the cut, is not."""
        btime, rows = boot
        agent = self.agents.get(call)
        if (agent is None or agent.invalid or agent.child is None or agent.acknowledged is None
                or agent.call_uuid is None or self.uuids[agent.call_uuid] != 1 or self.calls[call] != 1
                or self.returns[call] != 1 or (agent.result_uuid is not None and self.uuids[agent.result_uuid] != 1)
                or self.claims[agent.child] != 1
                or sum(other.child == agent.child for other in self.agents.values()) != 1
                or tool != ActiveTool(agent.name, agent.started)):
            return False
        lines = [agent.call_line, *self.named_lines.get(call, ()), *self.claim_lines.get(agent.child, ())]
        if any(type(line) is not int or line > rows for line in lines):  # parsed lines count from 1, as P does
            return False
        span = proof.window(agent.started)
        return (span is not None and all(when is None or (when < btime and proof.window(when) == span)
                                         for when in (agent.started, agent.acknowledged, agent.finished_at)))
