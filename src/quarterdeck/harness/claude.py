"""Claude Code: the record in ``projects/<slug>/<session>.jsonl`` under its home.

An entry per step. A typed prompt is a ``user`` entry whose content is a string; a tool
result is a ``user`` entry whose content lists ``tool_result`` blocks. Each ``assistant``
entry carries the model, the usage of its API message (repeated on every entry of the
same message) and the stop reason that ends a turn. Queued messages appear as
``queue-operation`` entries the moment they are queued.
"""

from __future__ import annotations

from .base import SetupMetadata
from .capabilities import DefaultMetadata, EffortCapability, SuggestedValue

import copy
import email.utils
import hashlib
import json
import math
import re
import shlex
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from . import claude_eligibility as eligibility, claude_record, claude_watch, json_record, record_file
from .claude_eligibility import UNBOUND
from .claude_limits import REFUSED_WINDOWS, WEEKLY_ALL
from .json_record import JsonLinesReader, _held, records_matching
from .claude_record import entries as entries
from .claude_record import file_history_checkpoint, input_rows, inspect_entries
from .types import (AUTHENTICATION, ActiveTool, Inputs, State, TurnFailure, ControlAnswer, ControlContext,
                    ControlInterruption)
from .claude_limits import ExtraUsage, extra_usage_at_refusal, limit_wall, rejected_limit_info
from .claude_background import FINISHED_QUEUE_VERSIONS, deferred_tools_record, queued_task_notice
from .claude_background import watch_rivalled
from .claude_admission import GROUPED_HOLD as GROUPED_UNREAD, GROUPED_VERSION
from .claude_background import (notification as background_notification, BackgroundBash, BRIDGE_EVENT_ID, LINKED_VERSION,
                                BRIDGE_VERSIONS, DEQUEUE_VERSIONS, MANUAL_COMPACT_VERSIONS, TYPED_PROMPT_VERSIONS,
                                UNMEASURED_WAKE,
                                STOPPED_RESUME, UNPROVED_MONITOR_LAUNCH, launch_window_held, launch_window_owns,
                                BashAbsorption, ConsumptionSpan, METADATA_RUN, foreground_bash,
                                ABSORPTION_CONTEXT, QUEUE_KEYS, AbsorbedWatch, BashRelaunchQueue, TaskNoticeQueue,
                                GROUPED_UNPROVED, GroupedRestart, OrdinaryBookkeeping, aggregate_stopped_text, route_row,
                                WatchCompletionQueue, bridge_link_event, bridge_pointer, bridge_status, row_version,
                                literal, ORDINARY_358,
                                cost_checkpoint, dated_row, linked_notice_origin,
                                linked_root, main_thread_request, native_task_id, root_tool_result, user_notice,
                                shell_notice_text, stopped_transcript_text, valid_request_hash, BRIDGE_KEYS)
from .claude_children import Children, child_deliveries, fingerprint as children_fingerprint

from .. import durable, seat_files
from ..ship import Pool, ProgramPin, SeatSpec, ShipError
from .base import (Box, ship_template, trimmed, record_fingerprint, Input, Control, Credential, Harness, Interruption, Keys, Launch, Screen, Tokens,
                   Turn, Usage, Window, credential, key_environment, merged, program_version, when)

ENDS_TURN = {"end_turn", "max_tokens", "stop_sequence"}
LOCAL_TAGS = ("<command-name>", "<local-command", "<bash-input>", "<bash-stdout>", "<bash-stderr>")
INTERRUPTED = "[Request interrupted"
PASTE_FORM_VERSIONS = frozenset({"2.1.317"})  # record-wide paste projections, including queue carriers
TYPED_PASTE_VERSION = "2.1.331"
PASTE_TAG, PASTE_TAG_ESCAPED = "<pasted_content", "<\\pasted_content"  # a literal opening tag, as the record escapes it
# The format characters (Unicode category Cf) among those 2.1.317 treats as hidden when it cleans a paste, read from
# the program's own sanitiser: it removes each one or, in a context it names (a joiner inside an emoji or an Indic
# word, a mark beside right-to-left text), keeps it. Its other hidden characters are controls, marks and fillers.
PASTE_HIDDEN_FORMAT = frozenset(chr(code) for first, last in (
    (0x00AD, 0x00AD), (0x061C, 0x061C), (0x180E, 0x180E), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x2064),
    (0x2066, 0x206F), (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB), (0x13430, 0x1343F), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0001, 0xE0001), (0xE0020, 0xE007F)) for code in range(first, last + 1))
INPUT_IGNORED = ('api-request', 'api-request-blob', 'attachment', 'bridge-session', 'custom-title',
                 'ai-title', 'agent-name', 'mode', 'permission-mode', 'session-owner', 'atis-latch', 'last-prompt',
                 'file-history-delta', 'file-history-snapshot', 'tools-used', 'api-request-shape', 'cost-state',
                 # Claude Code 2.1.325 artifact publication bookkeeping: no input or execution boundary.
                 'frame-link', 'artifact-comment-monitor', 'artifact-autoreact-ledger')
PASTED = re.compile(r'^\s*<pasted_content id="[^"]*">\n?(.*?)\n?</pasted_content(?: id="[^"]*")?>\s*$', re.S)
TYPED_PASTE = re.compile(r'\n*<pasted_content id="([^"\n]+)">\n.*\n</pasted_content id="\1">\n*', re.S)
# 2.1.331's measured paste changes, wherever they stand in a line: a single tab before a character of its line (at
# the line's start in the qualification witness, between words in a delivered message), and a literal opening tag in
# its three measured shapes, each recorded with a backslash after '<': bare (inline in a delivered message), with a
# quoted id (on its own line in the witness), or with the unquoted three-dot id (inline in a delivered message).
# Nothing else is escaped: no other unquoted id, and no other text.
PASTE_TAB = re.compile(r'(?<!\t)\t(?=[^\t\n])')
PASTED_OPENING_TAG = re.compile(r'<pasted_content(?=>| id="[^"\n]+">| id=\.\.\.>)')
DATA_FLOW_ROWS = ('data-flow-records', 'data-flow-incomplete', 'derived-from')
RESPONSE_ID = re.compile(r'msg_(?:staging_|local_)?[A-Za-z0-9]{1,64}')
TOOL_USE_ID = re.compile(r'toolu_[A-Za-z0-9]{1,64}')
CALL_START_KEYS = {'type', 'sessionId', 'timestamp', 'toolUseId', 'name', 'input', 'promptUuid', 'lastRowUuid'}
CALL_UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.I)
REMOTE_CONTROL_EVENTS = ('RemoteControlLinked', 'RemoteControlInput')
# The program's memory write names its memory by an id of a measured length: 55 or 49 here, 42 as an update event.
MEMORY_WRITE_ID = re.compile(r'[-0-9_a-z]{55}|[-0-9_a-z]{49}')


def ai_title(entry: dict) -> bool:
    """The exact title bookkeeping shape measured on Claude Code 2.1.325."""
    return (set(entry) == {'type', 'aiTitle', 'sessionId'}
            and isinstance(entry['aiTitle'], str) and isinstance(entry['sessionId'], str)
            and bool(entry['sessionId']))


def _data_flow_response(entry) -> bool:
    if not isinstance(entry, dict) or not {'response_id'} <= entry.keys() <= {'response_id', 'mark_sent_by', 'listed'}:
        return False
    response = entry['response_id']
    sender = entry.get('mark_sent_by')
    listed = entry.get('listed', [])
    return (isinstance(response, str) and RESPONSE_ID.fullmatch(response) is not None
            and ('mark_sent_by' not in entry or isinstance(sender, str) and bool(sender))
            and isinstance(listed, list)
            and all(isinstance(item, str) and RESPONSE_ID.fullmatch(item) is not None for item in listed))


def _data_flow_snapshot_tool(entry) -> bool:
    return (isinstance(entry, dict) and entry.keys() == {'tool_name', 'tool_use_id'}
            and isinstance(entry['tool_name'], str) and bool(entry['tool_name'])
            and isinstance(entry['tool_use_id'], str) and TOOL_USE_ID.fullmatch(entry['tool_use_id']) is not None)


def _data_flow_event(entry, names=None) -> bool:
    return (isinstance(entry, dict) and entry.keys() == {'event_id', 'tool_name'}
            and isinstance(entry['tool_name'], str) and bool(entry['tool_name'])
            and (names is None or entry['tool_name'] in names)
            and isinstance(entry['event_id'], str) and BRIDGE_EVENT_ID.fullmatch(entry['event_id']) is not None)


# A native tool's name as a data-flow event names it: Read, Bash, WebFetch and the like. Never a Remote Control event.
NATIVE_TOOL_NAME = re.compile(r'[A-Z][A-Za-z0-9]{0,63}')


def _data_flow_link(entry) -> bool:
    """The Remote Control bridge linking (again), measured on 2.1.331: bookkeeping, with no input in it."""
    return _data_flow_event(entry, ('RemoteControlLinked',))


def _data_flow_tool_event(entry) -> bool:
    """A native tool's own data-flow event, measured on 2.1.331 alone in its row: bookkeeping, never input."""
    return (_data_flow_event(entry) and entry['tool_name'] not in REMOTE_CONTROL_EVENTS
            and NATIVE_TOOL_NAME.fullmatch(entry['tool_name']) is not None)


def _data_flow_bookkeeping(items) -> bool:
    """A plain row of the two measured bookkeeping shapes: at most one bridge link, beside response references only;
    or one native tool event alone. RemoteControlInput is never either: it keeps its own join or stays unknown."""
    links = sum(1 for item in items if _data_flow_link(item))
    if links == 1:
        return all(_data_flow_link(item) or _data_flow_response(item) for item in items)
    return links == 0 and len(items) == 1 and _data_flow_tool_event(items[0])


UNKNOWN_DATA_FLOW = 'unknown native data-flow metadata'  # a data-flow row of a shape not yet measured
# The quiet-time line for such a row, in the desk's words, with a label only from the fixed lists below.
UNKNOWN_ROW = 'its record has a row of a kind the ship does not know yet'


class UnknownDataFlow(ValueError):
    """A data-flow row of a shape not yet measured; ``label`` names it from fixed lists alone, or is None, and
    ``items`` gives its shape and item kinds (data_flow_items), or is None."""

    def __init__(self, label, items=None):
        super().__init__(UNKNOWN_DATA_FLOW)
        self.label = label
        self.items = items

    @classmethod
    def of(cls, row):
        return cls(_unknown_row_label(row), data_flow_items(row))


UNMEASURED_ITEM = 'unmeasured item'
# The kinds a refused data-flow-records row's items are named by in qd watch's detail, in this fixed order. Each is
# one of the reader's own recognizers in this module; anything else is an unmeasured item. Only these words and a
# count ever leave the row: never a value, an id, a tool name outside this list, a length outside it, or text.
DATA_FLOW_ITEM_KINDS = (
    'listed response', 'response', 'memory write 55', 'memory write 49', 'memory write 42',
    'session-source event', 'unknown-source event', 'server event', 'Remote Control link', 'Remote Control input',
    'Read event', 'tool event', 'tool record', 'web search', 'tool reference', UNMEASURED_ITEM)
DATA_FLOW_ROW_SHAPES = ('plain', 'snapshot')
_MEMORY_WRITE_LENGTHS = tuple((length, re.compile(f'[-0-9_a-z]{{{length}}}')) for length in (55, 49, 42))


def _data_flow_item_kind(item) -> str:
    """One item's kind, by the first of the reader's recognizers that takes it, else an unmeasured item."""
    try:
        if _listed_response(item):
            return 'listed response'
        if _data_flow_response(item):
            return 'response'
        for length, pattern in _MEMORY_WRITE_LENGTHS:
            if _data_flow_memory_write(item, id_pattern=pattern):
                return f'memory write {length}'
        if _data_flow_update_event(item):  # the 42 write is taken above, so a source event alone is left
            return 'session-source event' if item['source']['type'] == 'claude_code_session' else 'unknown-source event'
        if _data_flow_server_event(item):
            return 'server event'
        if _data_flow_link(item):
            return 'Remote Control link'
        if _data_flow_event(item, ('RemoteControlInput',)):
            return 'Remote Control input'
        if _data_flow_tool_event(item):
            return 'Read event' if item['tool_name'] == 'Read' else 'tool event'
        if _data_flow_tool_record(item):
            return 'tool record'
        if _data_flow_web_search(item):
            return 'web search'
        if _data_flow_snapshot_tool(item):
            return 'tool reference'
    except (TypeError, ValueError, KeyError, AttributeError):
        pass  # an odd field is an unmeasured item, and never raises
    return UNMEASURED_ITEM


def data_flow_items(row) -> tuple[str, tuple[tuple[str, int], ...]] | None:
    """A data-flow-records row's shape, plain or snapshot, and how many of its items are of each kind in
    DATA_FLOW_ITEM_KINDS, in that order. None for any other row or an odd row shape, whose kind alone is said."""
    if not isinstance(row, dict) or row.get('type') != 'data-flow-records' or not isinstance(row.get('records'), list):
        return None
    keys = row.keys()
    if keys == {'type', 'v', 'sessionId', 'records'}:
        shape = 'plain'
    elif keys == {'type', 'v', 'sessionId', 'records', 'snapshot'} and row['snapshot'] is True:
        shape = 'snapshot'
    else:
        return None
    counts = {}
    for item in row['records']:
        kind = _data_flow_item_kind(item)
        counts[kind] = counts.get(kind, 0) + 1
    return shape, tuple((kind, counts[kind]) for kind in DATA_FLOW_ITEM_KINDS if kind in counts)


def data_flow_items_text(items) -> str:
    """'plain row: 1 listed response, 1 Read event', in fixed words and counts alone."""
    shape, counts = items
    return f"{shape} row: {', '.join(f'{count} {kind}' for kind, count in counts) or 'no items'}"


def _unknown_row_label(row) -> str | None:
    """The row's kind, one of DATA_FLOW_ROWS; for a records row whose events all name one Remote Control event,
    that event's name too. Nothing a record wrote reaches the label but a name from these fixed lists."""
    kind = row.get('type') if isinstance(row, dict) else None
    if kind not in DATA_FLOW_ROWS:
        return None
    records = row.get('records') if kind == 'data-flow-records' else None
    names = [item.get('tool_name') for item in records if isinstance(item, dict)] if isinstance(records, list) else []
    if not all(isinstance(name, str) for name in names):
        return kind  # only string names are read: an odd field gives the kind alone, and never raises
    named = [name for name in REMOTE_CONTROL_EVENTS if set(names) == {name}]
    return f'{kind}: {named[0]}' if named else kind


UNKNOWN_ROW_REASONS = (UNKNOWN_ROW, *(f'{UNKNOWN_ROW} [{label}]' for label in (
    *DATA_FLOW_ROWS, *(f'data-flow-records: {name}' for name in REMOTE_CONTROL_EVENTS))))


def _data_flow_memory_write(entry, *, id_pattern=MEMORY_WRITE_ID) -> bool:
    """The program's own memory write, measured on 2.1.331: an event naming what it touched, never input."""
    touched = entry.get('touched') if isinstance(entry, dict) else None
    return (isinstance(entry, dict) and entry.keys() == {'event_id', 'touched'}
            and isinstance(entry['event_id'], str) and BRIDGE_EVENT_ID.fullmatch(entry['event_id']) is not None
            and isinstance(touched, dict) and touched.keys() == {'action', 'id', 'kind'}
            and touched['action'] == 'write' and touched['kind'] == 'memory'
            and isinstance(touched['id'], str) and id_pattern.fullmatch(touched['id']) is not None)


MIXED_REMOTE_INPUT = 'a Remote Control input of unknown time, unbound in its data-flow row'


def mixed_remote_input(row) -> bool:
    """The measured 2.1.331 row that carries a Remote Control input event beside response entries. Its event has no
    time and no established link to any typed row, so it is held under this name, never dated or dismissed."""
    items = row.get('records')
    return (row.get('type') == 'data-flow-records' and row.keys() == {'type', 'v', 'sessionId', 'records'}
            and type(row['v']) is int and row['v'] == 1 and isinstance(row['sessionId'], str) and bool(row['sessionId'])
            and isinstance(items, list) and len(items) >= 2
            and sum(_data_flow_event(item, ('RemoteControlInput',)) for item in items) == 1
            and all(_data_flow_response(item) or _data_flow_event(item, ('RemoteControlInput',)) for item in items))


# The restated kinds of a compaction snapshot beside its one Remote Control input, measured by structure on two seats'
# records: each restates the conversation and places nothing (counted_remote_row).
RESTATED_KINDS = frozenset({'tool reference', 'web search', 'Read event', 'memory write 42', 'response',
                            'Remote Control link'})


def counted_remote_row(row, session) -> bool:
    """Whether ROW is one of the two measured forms whose one unknown element is a Remote Control input, the person's
    phone, for the counted decision alone, where its counted handoff lifts waiting input: an undated data-flow-records
    row of version 1 and of SESSION, the record's own, carrying exactly one Remote Control input, and beside it either
    exactly one response (a plain row: the mixed row) or only RESTATED_KINDS (a compaction snapshot). The reader
    keeps such a row apart (_Reader.counted_remote_rows); it makes the tools unknown to every reading but the counted
    decision's own under a settlement (state's LIFT_REMOTE). A row with another input, another item, a time or
    another session is no such row."""
    if (not isinstance(row, dict) or row.get('type') != 'data-flow-records' or 'timestamp' in row
            or type(row.get('v')) is not int or row['v'] != 1 or row.get('sessionId') != session
            or not isinstance(row.get('records'), list)):
        return False
    items = row['records']
    inputs = [index for index, item in enumerate(items) if _data_flow_event(item, ('RemoteControlInput',))]
    if len(inputs) != 1:
        return False
    rest = [item for index, item in enumerate(items) if index != inputs[0]]
    if row.keys() == {'type', 'v', 'sessionId', 'records'}:
        return len(rest) == 1 and (_listed_response(rest[0]) or _data_flow_response(rest[0]))
    if row.keys() == {'type', 'v', 'sessionId', 'records', 'snapshot'} and row['snapshot'] is True:
        return all(_data_flow_item_kind(item) in RESTATED_KINDS for item in rest)
    return False


# For the quiet time alone (person_inputs), measured on one desk record of Claude Code 2.1.331 (27 Dec 2026, by
# structure): the mixed row (mixed_remote_input), exactly one Remote Control input then one response, closes one
# unbroken stretch of rows that opens with a typed root prompt. In order, with nothing else between:
# - the typed root;
# - its four root attachments, environment, deferred_tools_delta, mcp_instructions_delta and remote_session_change,
#   each parented on the row before it;
# - the untimed bookkeeping rows, in their measured order and number (PHONE_BOOKKEEPING), each of this session in a
#   form the reader already knows;
# - the turn's root system bridge_status, parented on the last attachment;
# - the mixed row;
# - right after it, the turn's root assistant row, parented on that bridge_status.
# Every timed row of it is root, of this literal release and session, and carries a zoned time; the attachments are
# dated before the root (a 2.1.331 trait), so their order in time is not read, only that none is after the bound.
# The input is dated at that assistant row, the latest it can have come. Its event id is then known, so a later
# compaction snapshot of the same session whose one Remote Control input is that one, beside measured snapshot items
# only, is no new input (_phone_input_restated). Nothing else reads this: the
# reader's state, its holds, receipts, consumption, restart, wake, compaction, opening and handoff are unchanged, and
# the mixed row stays held there under MIXED_REMOTE_INPUT. Any other row, order, parent, release, session or time in
# that stretch, a resume or a new prompt in it, or a second mixed row, leaves the quiet time unknown, as before.
PHONE_INPUT_VERSION = '2.1.331'
PHONE_ATTACHMENTS = ('environment', 'deferred_tools_delta', 'mcp_instructions_delta', 'remote_session_change')
# The untimed bookkeeping between the last attachment and the bridge_status, in its measured order and number.
PHONE_BOOKKEEPING = ('data-flow-incomplete', 'last-prompt', 'custom-title', 'agent-name', 'mode', 'permission-mode',
                     'session-owner', 'atis-latch', 'history-suppression', 'bridge-session', 'bridge-session')


def _phone_row(row, session: str, kind: str):
    """A root row of the measured stretch: its kind, release and session, its own uuid, and its zoned time, or None."""
    if not (isinstance(row, dict) and row.get('type') == kind and row.get('isSidechain') is False
            and row.get('sessionId') == session and row.get('version') == PHONE_INPUT_VERSION
            and isinstance(row.get('uuid'), str) and bool(row['uuid'])):
        return None
    return dated_row(when(row.get('timestamp')), row)  # an unzoned or malformed time is no time


def _phone_root(row, session: str):
    """The typed prompt that opens the stretch, and its time, or None."""
    at = _phone_row(row, session, 'user')
    message = row.get('message') if at is not None else None
    if (at is not None and row.get('origin') == {'kind': 'human'} and row.get('promptSource') == 'typed'
            and row.get('turnOrigin') == 'human' and isinstance(message, dict)
            and isinstance(message.get('content'), str)):
        return at
    return None


def _phone_attachment(row, session: str, kind: str, parent: str):
    at = _phone_row(row, session, 'attachment')
    attachment = row.get('attachment') if at is not None else None
    if (at is not None and row.get('parentUuid') == parent and isinstance(attachment, dict)
            and attachment.get('type') == kind):
        return at
    return None


def _phone_bookkeeping(row, session: str, kind: str):
    """One untimed bookkeeping row of the stretch, of this kind and session, in a form the reader already knows: its
    exact keys, so no time, version, id or parent. Field values the measurement did not read are not required. Its
    time, for the one kind that carries one (history-suppression's own), or True; None where it is not that row."""
    if not isinstance(row, dict) or row.get('type') != kind or row.get('sessionId') != session:
        return None
    if kind == 'data-flow-incomplete':
        known = row.keys() == {'type', 'v', 'sessionId', 'codes'} and data_flow_metadata(row)
    elif kind == 'last-prompt':
        known = isinstance(row.get('leafUuid'), str) and _refresh_bookkeeping(row, session, row['leafUuid'])
    elif kind in _REFRESH_METADATA_FIELDS:  # its fields, each text, whatever the text
        fields = _REFRESH_METADATA_FIELDS[kind]
        known = row.keys() == fields | {'type', 'sessionId'} and all(isinstance(row[field], str) for field in fields)
    elif kind == HISTORY_SUPPRESSION:
        return dated_row(when(row['ts']), dict(timestamp=row['ts'])) if _history_suppression(row) else None
    else:  # the bridge pointer, in either measured form
        known = _refresh_bookkeeping(row, session, None)
    return True if known else None


def _phone_bridge(row, session: str, parent: str):
    at = _phone_row(row, session, 'system')
    return at if at is not None and row.get('subtype') == 'bridge_status' and row.get('parentUuid') == parent else None


def _phone_answer(row, session: str, parent: str):
    """The bound: the turn's root assistant row parented on that bridge_status, and its time, or None."""
    at = _phone_row(row, session, 'assistant')
    message = row.get('message') if at is not None else None
    if at is not None and row.get('parentUuid') == parent and isinstance(message, dict):
        return at
    return None


def _phone_event(row):
    """The measured mixed row's one Remote Control input event id: exactly two items, the input then a response."""
    items = row.get('records')
    if (mixed_remote_input(row) and len(items) == 2 and _data_flow_event(items[0], ('RemoteControlInput',))
            and _data_flow_response(items[1])):
        return items[0]['event_id']
    return None


def _phone_input_restated(row, session: str, dated: set[str]) -> bool:
    """A compaction snapshot of the session, in _compaction_remote_input's measured form, whose one Remote Control
    input is one a measured mixed row dated at its bound (DATED). Two inputs, the same one twice, or one with another
    id is not this rule's; the counted inputs keep their own rule (_remote_input_restated), unchanged."""
    if not ('snapshot' in row and row.get('sessionId') == session and _compaction_remote_input(row)):
        return False
    inputs = [item for item in row['records'] if _data_flow_event(item, ('RemoteControlInput',))]
    return len(inputs) == 1 and inputs[0]['event_id'] in dated


def _phone_bounds(rows, session: str) -> dict:
    """Each measured mixed row's line, with its bound's time and its event id, in one forward pass that holds only the
    stretch it is in. A row that does not continue the measured stretch ends it; a mixed row is in the result only
    where it closes a whole stretch and the next row is its bound. Never raises: what it cannot read is absent."""
    bounds = {}
    bridge_stage = len(PHONE_ATTACHMENTS) + len(PHONE_BOOKKEEPING)  # the stage of the bridge_status
    stretch = None  # the measured stretch so far: its stage, the last parent, its uuids and its times
    for line, row in rows:
        opened = _phone_root(row, session)
        if opened is not None:  # a typed root starts a stretch; inside one, it also ends the one before
            stretch = dict(stage=0, parent=row['uuid'], uuids={row['uuid']}, opened=opened, latest=opened)
            continue
        if stretch is None:
            continue
        stage, parent, step = stretch['stage'], stretch['parent'], None
        if stage < len(PHONE_ATTACHMENTS):
            step = _phone_attachment(row, session, PHONE_ATTACHMENTS[stage], parent)
        elif stage < bridge_stage:
            noted = _phone_bookkeeping(row, session, PHONE_BOOKKEEPING[stage - len(PHONE_ATTACHMENTS)])
            if noted is None:
                stretch = None  # another kind, order, number, session or form ends the stretch
            else:
                stretch['stage'] = stage + 1
                if noted is not True:  # the suppression note's own time: never after the bound
                    stretch['latest'] = max(stretch['latest'], noted)
            continue
        elif stage == bridge_stage:
            step = _phone_bridge(row, session, parent)
            if step is not None and not stretch['opened'] <= step:
                step = None
        elif stage == bridge_stage + 1:
            event = (_phone_event(row) if isinstance(row, dict) and row.get('type') == 'data-flow-records'
                     and row.get('sessionId') == session else None)
            if event is not None:
                stretch.update(stage=stage + 1, line=line, event=event)
                continue
        else:
            bound = _phone_answer(row, session, parent)
            if (bound is not None and row['uuid'] not in stretch['uuids'] and stretch['bridged'] <= bound
                    and stretch['latest'] <= bound):
                bounds[stretch['line']] = bound, stretch['event']
            stretch = None
            continue
        if step is None or row['uuid'] in stretch['uuids']:
            stretch = None  # any other row, parent, release, session, time or a repeated uuid ends the stretch
            continue
        stretch['uuids'].add(row['uuid'])
        stretch.update(stage=stage + 1, parent=row['uuid'], latest=max(stretch['latest'], step))
        if stage == bridge_stage:
            stretch['bridged'] = step
    return bounds


def _derived_session(entry, session: str) -> bool:
    return (isinstance(entry, dict) and entry.keys() == {'type', 'id', 'via'}
            and entry['type'] == 'claude_code_session' and isinstance(entry['id'], str) and bool(entry['id'])
            and (entry['via'] in ('resume', 'branch') or entry['via'] == 'compact' and entry['id'] == session))


def _data_flow_web_search(item) -> bool:
    """The program's record of its own WebSearch call, measured on 2.1.331: exactly its tool name, the call's id and
    one result count, a single nested non-negative integer. No other tool is measured."""
    web = item.get('web') if isinstance(item, dict) else None
    return (isinstance(item, dict) and item.keys() == {'tool_name', 'tool_use_id', 'web'}
            and item['tool_name'] == 'WebSearch'
            and isinstance(item['tool_use_id'], str) and TOOL_USE_ID.fullmatch(item['tool_use_id']) is not None
            and isinstance(web, list) and len(web) == 1 and isinstance(web[0], list) and len(web[0]) == 1
            and type(web[0][0]) is int and web[0][0] >= 0)


_MCP_PART = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]|_(?!_)){0,63}')


def _mcp_tool(name) -> str | None:
    """An MCP tool's name as the program writes it, mcp__<server>__<tool>: the tool part, or None."""
    if not isinstance(name, str) or not name.startswith('mcp__'):
        return None
    parts = name.removeprefix('mcp__').split('__')
    return (parts[1] if len(parts) == 2 and all(_MCP_PART.fullmatch(part) and not part.endswith('_') for part in parts)
            else None)


def _uuid(value) -> bool:
    return isinstance(value, str) and _DATA_FLOW_SOURCE_ID.fullmatch(value) is not None


def _data_flow_tool_record(item) -> bool:
    """The program's record of one of its own tool calls, in the four forms measured on 2.1.331 records: the call's
    tool name and tool_use id, and exactly one fixed detail. A native call ended with no message; a WebFetch call's
    three result counts; an MCP call's tool and its server, of type anthropic; a call that touched an artifact (written,
    or read, its id unknown on a read) or, from SendMessage, wrote to a session. Bookkeeping only: it is no input, no
    receipt, no queue operation, no compaction, and no tool state, which the call's own rows keep."""
    if not isinstance(item, dict) or not isinstance(item.get('tool_use_id'), str):
        return False
    if TOOL_USE_ID.fullmatch(item['tool_use_id']) is None:
        return False
    name, keys = item.get('tool_name'), item.keys()
    if keys == {'tool_name', 'tool_use_id', 'no_message'}:
        return (item['no_message'] is True and isinstance(name, str) and name not in REMOTE_CONTROL_EVENTS
                and NATIVE_TOOL_NAME.fullmatch(name) is not None)
    if keys == {'tool_name', 'tool_use_id', 'web'}:
        web = item['web']
        return (name == 'WebFetch' and isinstance(web, list) and len(web) == 1 and isinstance(web[0], list)
                and len(web[0]) == 3 and all(type(count) is int and count >= 0 for count in web[0]))
    if keys == {'tool_name', 'tool_use_id', 'mcp_tool_name', 'server'}:
        server = item['server']
        return (_mcp_tool(name) is not None and item['mcp_tool_name'] == _mcp_tool(name)
                and isinstance(server, dict) and server.keys() == {'id', 'type'}
                and server['type'] == 'anthropic' and _uuid(server['id']))
    if keys == {'tool_name', 'tool_use_id', 'touched'}:
        touched = item['touched']
        if not isinstance(touched, dict) or touched.keys() != {'action', 'id', 'kind'}:
            return False
        action, kind = touched['action'], touched['kind']
        if kind == 'session':
            return name == 'SendMessage' and action == 'write' and _uuid(touched['id'])
        return (kind == 'artifact' and (name == 'Artifact' or _mcp_tool(name) is not None)
                and (action == 'write' and _uuid(touched['id'])
                     or action == 'read' and (touched['id'] is None or _uuid(touched['id']))))
    return False


def _data_flow_tool_records(items) -> bool:
    """A plain row of such tool-call records, one or several, beside response references and measured WebSearch
    records only; a WebSearch record still needs a response reference beside it, as measured."""
    return (any(map(_data_flow_tool_record, items))
            and all(_data_flow_tool_record(item) or _data_flow_web_search(item) or _data_flow_response(item)
                    for item in items)
            and (not any(map(_data_flow_web_search, items)) or any(map(_data_flow_response, items))))


def _data_flow_snapshot_item(item) -> bool:
    # Remote Control events still need their own startup or input join.
    if _data_flow_event(item):
        return item['tool_name'] not in REMOTE_CONTROL_EVENTS
    return (_data_flow_snapshot_tool(item) or _data_flow_response(item)
            or _data_flow_memory_write(item) or _data_flow_update_event(item) or _data_flow_web_search(item)
            or _data_flow_tool_record(item) or _data_flow_server_event(item))


def data_flow_metadata(row) -> bool:
    """Root transcript bookkeeping from the native v1 writers and sanitized row shapes."""
    kind = row.get('type')
    if (kind not in DATA_FLOW_ROWS or type(row.get('v')) is not int or row['v'] != 1
            or not isinstance(row.get('sessionId'), str) or not row['sessionId']):
        return False
    fields = row.keys() - {'type', 'v', 'sessionId'}
    if kind == 'data-flow-records':
        items = row.get('records')
        snapshot = fields == {'records', 'snapshot'} and row['snapshot'] is True
        if not ((fields == {'records'} or snapshot) and isinstance(items, list)):
            return False
        if snapshot:
            # A compaction snapshot restates what the conversation already carried; it is not new input. A bridge
            # link it restates is bookkeeping too; a Remote Control input never is.
            return all(_data_flow_snapshot_item(item) or _data_flow_link(item) for item in items)
        return (all(_data_flow_response(item) or _data_flow_memory_write(item) for item in items)
                or _data_flow_update(items) or _data_flow_update_pair(items) or _data_flow_read_update(items)
                or _data_flow_sent_pair(items, row['sessionId'])
                or _data_flow_server(items)
                or _data_flow_bookkeeping(items) or _data_flow_tool_records(items)
                or any(map(_data_flow_web_search, items)) and any(map(_data_flow_response, items))
                and all(_data_flow_web_search(item) or _data_flow_response(item) for item in items))
    if kind == 'data-flow-incomplete':
        codes = row.get('codes')
        return (fields == {'codes'} and isinstance(codes, list) and bool(codes)
                and all(type(code) is int and 1 <= code <= 255 for code in codes))
    sessions = row.get('sessions')
    return (fields == {'sessions'} and isinstance(sessions, list) and bool(sessions)
            and all(_derived_session(link, row['sessionId']) for link in sessions))


_BRIDGE_STARTUP_METADATA = ('custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner')


class _RemoteControlStartup:
    """The 2.1.331 interactive bridge's root link event, before any conversational rows."""

    def __init__(self, session, binding=UNBOUND):
        self.phase = 'metadata'
        self.binding = binding
        self.session = session
        self.linked = False

    def take(self, row) -> bool:
        if self.phase is None:
            return False
        phase, self.phase = self.phase, None
        if row.get('sessionId') != self.session:
            return False
        kind = row.get('type')
        if phase == 'metadata':
            if kind in _BRIDGE_STARTUP_METADATA:
                self.phase = phase
            elif bridge_pointer(row):
                self.phase = 'status'
        elif phase == 'status' and bridge_status(row, None,
                                                 self.binding.versions('remote-resume', BRIDGE_VERSIONS)):
            self.phase = 'snapshot'
        elif phase == 'snapshot':
            self.linked = bridge_link_event(row, snapshot=True) is not None
            return self.linked
        return False


_REMOTE_INPUT_ATTACHMENTS = (
    'deferred_tools_delta', 'agent_listing_delta', 'mcp_instructions_delta',
    'skill_listing', 'total_tokens_reminder', 'session_context',
)


class _RemoteTypedInput:
    """Join the .331 undated input delta to a typed root and its contiguous request write."""

    def __init__(self, session, binding=UNBOUND):
        self.session = session
        self.binding = binding
        self.at = None
        self.chain = []
        self.blobs = {}
        self.pending = False

    def take(self, row, at):
        if self.chain and self.attachment(row, at):
            self.chain.append(row['uuid'])
            self.at = at
            return
        if len(self.chain) == 1 + len(_REMOTE_INPUT_ATTACHMENTS) and self.event(row):
            self.chain = []
            self.pending = True
            return 'event'
        if self.pending and self.blob(row):
            self.blobs[row['hash']] = None
            return
        result = None
        if self.pending:
            result = 'bound' if self.request(row, at) else 'unbound'
        self.pending = False
        self.blobs.clear()
        self.chain = [row['uuid']] if self.typed(row, at) else []
        self.at = at if self.chain else None
        return result

    def typed(self, row, at):
        if (row.get('type') != 'user' or not linked_root(row, self.session)
                or self.binding.measured('remote-wake', row.get('version')) != LINKED_VERSION
                or row.get('dataFlowOn') is not True
                or row.get('origin') != {'kind': 'human'} or row.get('promptSource') != 'typed'
                or row.get('turnOrigin') != 'human' or row.keys() & {'isMeta', 'isCompactSummary', 'agentId'}
                or at is None or not native_task_id(row.get('uuid')) or not native_task_id(row.get('promptId'))
                or row['promptId'] != row.get('turnPromptId')):
            return False
        message = row.get('message')
        return (isinstance(message, dict) and message.get('role') == 'user'
                and isinstance(message.get('content'), str) and bool(message['content'].strip()))

    def attachment(self, row, at):
        index = len(self.chain) - 1
        detail = row.get('attachment')
        return (index < len(_REMOTE_INPUT_ATTACHMENTS) and row.get('type') == 'attachment'
                and linked_root(row, self.session) and 'agentId' not in row
                and self.binding.measured('remote-wake', row.get('version')) == LINKED_VERSION
                and row.get('dataFlowOn') is True and row.get('parentUuid') == self.chain[-1]
                and native_task_id(row.get('uuid'))
                and row['uuid'] not in self.chain and at is not None and at >= self.at
                and isinstance(detail, dict) and detail.get('type') == _REMOTE_INPUT_ATTACHMENTS[index]
                and (index != len(_REMOTE_INPUT_ATTACHMENTS) - 1 or row.get('session_id') == self.session))

    def event(self, row):
        records = row.get('records')
        if (row.keys() != {'type', 'v', 'sessionId', 'records'} or row['type'] != 'data-flow-records'
                or row['sessionId'] != self.session or type(row['v']) is not int or row['v'] != 1
                or not isinstance(records, list) or len(records) != 1):
            return False
        event = records[0]
        return (isinstance(event, dict) and event.keys() == {'tool_name', 'event_id'}
                and event['tool_name'] == 'RemoteControlInput' and isinstance(event['event_id'], str)
                and BRIDGE_EVENT_ID.fullmatch(event['event_id']) is not None)

    def blob(self, row):
        if (row.keys() != {'type', 'sessionId', 'hash', 'message'} or row['type'] != 'api-request-blob'
                or row['sessionId'] != self.session or not valid_request_hash(row['hash'])
                or row['hash'] in self.blobs or len(self.blobs) >= claude_record.ROW_BYTES // 67):
            return False
        message = row['message']
        return (isinstance(message, dict) and message.get('role') in ('user', 'system', 'assistant')
                and isinstance(message.get('content'), list))

    def request(self, row, at):
        if (at is None or at < self.at
                or not main_thread_request(row, self.session, self.binding.versions('remote-wake', (LINKED_VERSION,)))):
            return False
        # The writer emits only uncached blobs, in the same order as its request's changed wire messages.
        hashes = iter(row['tail'])
        return all(digest in hashes for digest in self.blobs)


def restart_windows(record: Path, binding=UNBOUND) -> list[dict] | None:
    """Each launch of this record whose restart opening qd's trusted launch journal proves, oldest first: its start,
    the start of the launch joined before it, the start of the next (None for the current launch), and the opening's
    digest and literal version as the journal keeps them (claude_opening). A launch is a window only where it was
    joined after an earlier launch of this same record and its journal line carries the field in its exact form; the
    current launch also only where its own saved words still end in '--resume', this record's session and an opening
    of that digest, on that same version. A line without the field proves nothing, and nothing is inferred for it.
    None where the journal cannot be joined to this record at all."""
    from . import claude_opening

    scope = (claude_watch.joined_launches(record, binding, 'remote-wake', entries=True) if binding.key
             else claude_watch.joined_launches(record, entries=True))
    if scope is None:
        return None
    launch, history, lines = scope
    windows = []
    for index in range(1, len(history)):
        start = history[index][0]
        field = claude_opening.journaled(lines[start])
        if field is None:
            continue
        current = index == len(history) - 1
        if current:
            opening = claude_opening.argv_opening(launch.get('argv'), record.stem, launch.get('version'))
            if (launch.get('resume') != record.stem or opening is None or launch.get('version') != field['version']
                    or claude_opening.digest(opening) != field['sha256']):
                continue
        windows.append(dict(start=start, previous=history[index - 1][0],
                            end=None if current else history[index + 1][0], current=current,
                            sha256=field['sha256'], version=field['version']))
    return windows


class _RestartOpeningInput:
    """The record's half of a restart opening's own Remote Control input, on 2.1.331 itself (each row's own literal
    version, whatever a binding admits elsewhere), read in the cached walk from the record alone;
    restart_opening_verdicts adds the launch's half at every reading.

    It records each CANDIDATE: a user root of this session on 2.1.331, with text (prompt_text, list form included), a
    native id and no meta, summary or agent mark, whatever its origin or prompt source (a root the full typed join
    binds is bound by it as before; this reads a shorter chain as well); then between that root and the event only
    attachments of the measured remote-input kinds (_REMOTE_INPUT_ATTACHMENTS), each at most once, in their measured
    order, each parented to the row before it (the first to the root), on 2.1.331, dataFlowOn, a native id, no
    earlier than its parent, the session context naming this session; then the event row exactly (one item
    {tool_name: 'RemoteControlInput', event_id}); then its positive continuation, the request write right after it:
    well-formed blobs of this session, exactly one of them a user blob holding the root's text as one text item and
    nothing else, then this session's main-thread request on 2.1.331, no earlier than the last attachment, whose tail
    names every blob in order and after that user blob names only this write's own other blobs. Every row from the
    root to the request is physically next to the one before it: a malformed, unread or skipped line between them, or
    an unfinished row, ends the candidate. Anything else ends it too, and the event stays as the walk leaves it: an
    enqueue after the event, a mixed or second event, any other row, a new turn, EOF or a broken request.

    It also records the ACTIVITY the launch's half reads around a candidate, by line: every root (by its prompt_text),
    answer, queue row, Remote Control input row and physical gap, each with its own time where it has one and else the
    time of the last dated row before it."""

    def __init__(self, session, binding=UNBOUND):
        self.session, self.binding = session, binding
        self.phase, self.candidates, self.activity, self.last_at, self.last_line = 'idle', [], [], None, 0
        self._reset()

    def _reset(self):
        self.root, self.chain, self.kinds, self.at, self.blobs, self.event_line = None, [], -1, None, {}, None
        self.version = None  # the root's own literal version, which every row of its proof carries
        self.user_blob, self.foreign = None, False

    @property
    def pending(self):
        return self.phase == 'continuation'

    def _root(self, row, at):
        from .claude_opening import VERSIONS
        message = row.get('message')
        text = prompt_text(row, self.binding)
        return (row.get('type') == 'user' and linked_root(row, self.session) and literal(row.get('version'), VERSIONS)
                and at is not None and native_task_id(row.get('uuid'))
                and not row.keys() & {'isMeta', 'isCompactSummary', 'agentId'}
                and isinstance(message, dict) and message.get('role') == 'user'
                and isinstance(message.get('content'), str) and bool(message['content'].strip())
                and text == message['content'])

    def _attachment(self, row, at):
        detail = row.get('attachment')
        if not (row.get('type') == 'attachment' and linked_root(row, self.session) and 'agentId' not in row
                and row.get('version') == self.version and row.get('dataFlowOn') is True
                and row.get('parentUuid') == self.chain[-1]
                and native_task_id(row.get('uuid')) and row['uuid'] not in self.chain
                and at is not None and at >= self.at and isinstance(detail, dict)
                and detail.get('type') in _REMOTE_INPUT_ATTACHMENTS):
            return False
        index = _REMOTE_INPUT_ATTACHMENTS.index(detail['type'])
        if index <= self.kinds or (detail['type'] == 'session_context' and row.get('session_id') != self.session):
            return False
        self.kinds = index
        return True

    def _blob(self, row):
        if not _RemoteTypedInput.blob(self, row):
            return False
        message = row['message']
        if message['role'] == 'user':
            items = message['content']
            if (self.user_blob is not None or len(items) != 1 or not isinstance(items[0], dict)
                    or items[0].keys() != {'type', 'text'} or items[0]['type'] != 'text'
                    or items[0]['text'] != self.root[2]):
                self.foreign = True
            self.user_blob = row['hash']
        self.blobs[row['hash']] = None
        return True

    def _request(self, row, at):
        if (at is None or at < self.at or self.foreign or self.user_blob is None
                or not main_thread_request(row, self.session, (self.version,))):
            return False
        tail = row['tail']
        hashes = iter(tail)
        if not all(digest in hashes for digest in self.blobs):
            return False
        after = tail[tail.index(self.user_blob) + 1:]
        own = set(self.blobs) - {self.user_blob}
        return len(set(after)) == len(after) and set(after) <= own

    def note_gap(self, line):
        """A physical line no reader took (unreadable, malformed or unfinished): no proof spans it."""
        self.activity.append((line, self.last_at, 'gap', None))
        if self.phase != 'idle':
            self.phase = 'idle'
            self._reset()

    def _note(self, line, row, at):
        kind = row.get('type')
        moment = at if at is not None else self.last_at
        if kind == 'data-flow-records' and _carries_remote_input(row):
            self.activity.append((line, moment, 'remote-input', None))
        elif kind == 'user' and (text := prompt_text(row, self.binding)) is not None:
            self.activity.append((line, moment, 'root', text, at is not None))
        elif kind == 'assistant' and not row.get('isSidechain'):
            self.activity.append((line, moment, 'answer', None, at is not None))
        elif kind == 'queue-operation':
            shape = ('plain' if row.keys() == QUEUE_KEYS else 'content' if row.keys() == QUEUE_KEYS | {'content'}
                     else 'other')
            self.activity.append((line, moment, 'queue', (row.get('operation'), shape, row.get('content'),
                                                          row.get('sessionId') == self.session), at is not None))
        if at is not None:
            self.last_at = at

    def take(self, line, row, at):
        """One complete row in record order, by its physical line. It never changes the walk: a candidate's event is
        read as before, until restart_opening_verdicts proves it."""
        if line != self.last_line + 1:
            self.note_gap(self.last_line + 1)
        self.last_line = line
        try:
            self._take(line, row, at)
        except (TypeError, ValueError, AttributeError, KeyError, IndexError):
            self.note_gap(line)  # a row this reading could not take bridges nothing

    def _take(self, line, row, at):
        self._note(line, row, at)
        if self.phase == 'chain':
            if self._attachment(row, at):
                self.chain.append(row['uuid'])
                self.at = at
                return None
            if _RemoteTypedInput.event(self, row):
                self.phase, self.event_line = 'continuation', line
                return None
            self.phase = 'idle'
            self._reset()
        elif self.phase == 'continuation':
            if self._blob(row):
                return None
            root_line, root_at, text = self.root
            if self._request(row, at):
                self.candidates.append(dict(root_line=root_line, root_at=root_at, text=text, version=self.version,
                                            event_line=self.event_line, request_line=line, request_at=at))
            self.phase = 'idle'
            self._reset()
        if self.phase == 'idle' and self._root(row, at):
            self._reset()
            self.phase, self.root = 'chain', (line, at, row['message']['content'])
            self.chain, self.at, self.version = [row['uuid']], at, row['version']



# The restart opening as measured once on 2.1.331: a different form from the one _RestartOpeningInput reads. It is
# recognized only to say exactly why it
# is held. Three of its parts have no proof yet, and each holds it wherever it stands: the textless enqueue before
# the root (its origin is unmeasured), the request write before the root (its parent and payload are unclassified),
# and the remote_session_change attachment's own fields (never measured on 2.1.331 with their exact keys and types).
# So this form never binds: no Remote Control input is read as the ship's opening through it, and every hold the
# walk keeps (MIXED_REMOTE_INPUT among them) stays as it is.
MEASURED_OPENING_VERSION = '2.1.331'
MEASURED_ROOT_KEYS = frozenset({
    'cwd', 'dataFlowOn', 'entrypoint', 'gitBranch', 'isSidechain', 'message', 'origin', 'parentUuid',
    'permissionMode', 'promptId', 'promptSource', 'sessionId', 'timestamp', 'turnOrigin', 'turnPosition',
    'turnPromptId', 'type', 'userType', 'uuid', 'version'})
MEASURED_ATTACHMENTS = ('deferred_tools_delta', 'mcp_instructions_delta', 'skill_listing', 'total_tokens_reminder',
                        'remote_session_change')
MEASURED_ATTACHMENT_KEYS = frozenset({
    'attachment', 'cwd', 'dataFlowOn', 'entrypoint', 'gitBranch', 'isSidechain', 'parentUuid', 'rendered',
    'renderedRole', 'sessionId', 'timestamp', 'type', 'userType', 'uuid', 'version'})
MEASURED_REMOTE_CHANGE_KEYS = MEASURED_ATTACHMENT_KEYS | {'renderedBesideToolResult', 'session_id'}
MEASURED_SNAPSHOT_KEYS = frozenset({'type', 'messageId', 'snapshot', 'isSnapshotUpdate'})  # the raw envelope


def measured_snapshot(row) -> bool:
    """The measured file-history-snapshot envelope, as a reader is given it. On a full reading, the raw envelope:
    exactly MEASURED_SNAPSHOT_KEYS. Projected, the parser removes the snapshot value from every such row before any
    reader (claude_record.OMIT_KEY), so the row must be exactly the other three keys AND carry the parser's own proof
    that it saw and removed that field (claude_record.SnapshotOmitted; a dated checkpoint is one). A bare three-key
    row proves nothing: its snapshot field may never have existed."""
    from .claude_record import OMIT_KEY, OMIT_TYPE, SnapshotOmitted
    if not isinstance(row, dict) or row.get('type') != OMIT_TYPE:
        return False
    if OMIT_KEY in row:
        return not isinstance(row, SnapshotOmitted) and row.keys() == MEASURED_SNAPSHOT_KEYS
    return isinstance(row, SnapshotOmitted) and row.keys() == MEASURED_SNAPSHOT_KEYS - {OMIT_KEY}
MEASURED_TOOLS_USED_KEYS = frozenset({'type', 'sessionId', 'tools'})
MEASURED_EVENT_COMPANION_KEYS = frozenset({'listed', 'response_id'})
MEASURED_TURN_END_KEYS = frozenset({
    'cwd', 'dataFlowOn', 'durationMs', 'entrypoint', 'gitBranch', 'isMeta', 'isSidechain', 'messageCount',
    'parentUuid', 'sessionId', 'subtype', 'timestamp', 'type', 'userType', 'uuid', 'version'})
# The rows between the launch's place and the root, in their measured order: the previous launch's turn end and its
# checkpoint, then its own relaunch.
MEASURED_PASSAGE = ('turn end', 'last-prompt', 'cost-state', 'killed notice', 'dequeue', 'tools-used', 'snapshot',
                    'stopped notice', 'dequeue', 'textless enqueue', 'dequeue', 'snapshot', 'carrier', 'blob', 'blob',
                    'request')
MEASURED_PASSAGE_ROWS = len(MEASURED_PASSAGE) + 8  # the rows kept before a root: the passage, and room to see more
TEXTLESS_HELD = 'a textless enqueue before the opening has no proved origin'
REQUEST_HELD = 'a request write before the opening has no classified parent or payload'
REMOTE_CHANGE_HELD = "the remote session change attachment's fields are not measured on 2.1.331"
MEASURED_HELD = 'measured opening held: '
MORE_WHITESPACE = 'the opening root keeps more terminal whitespace than the one measured newline'


class _MeasuredRestartOpening:
    """The record's half of the measured 2.1.331 restart opening, read in the cached walk from the record alone.

    The chain, every row physically next to the one before it:
      the ROOT: a queued human root of this session on 2.1.331 with exactly the measured keys, dataFlowOn, origin
      human, turnOrigin human, a native uuid and promptId equal to turnPromptId, its text a non-empty string that
      prompt_text reads unchanged;
      then exactly the five measured ATTACHMENTS in their measured order, each with exactly its measured keys, on
      2.1.331, dataFlowOn, a native uuid not seen before, parented to the row before it (the first to the root) and no
      earlier than it; the last, remote_session_change, naming this session (its own fields are never read: held);
      then bridge-session (the measured keys, this session), bridge_status (the measured shape on 2.1.331, this
      session, parented to remote_session_change) and file-history-snapshot (the measured keys);
      then the EVENT: exactly a two-item data-flow row of this session, the Remote Control input event first and only
      a response companion of exactly the measured keys second;
      then its CONTINUATION: the assistant answer of this session on 2.1.331, parented to bridge_status, no earlier
      than the last attachment.
    Anything else ends the candidate. Each candidate keeps the rows just before its root as the walk classified them
    (MEASURED_PASSAGE's words, else 'other'), the root's parent, and the chain's own holds; the launch's half
    (_measured_window_verdict) decides what they prove."""

    def __init__(self, session):
        from collections import deque
        self.session = session
        self.candidates, self.calls, self.last_turn_end, self.last_line = [], set(), None, 0
        self.passage = deque(maxlen=MEASURED_PASSAGE_ROWS)
        self.phase = 'idle'
        self._reset()

    def _reset(self):
        self.root, self.chain, self.at, self.step, self.bridge, self.status = None, [], None, 0, False, None
        self.snapshot, self.event_line, self.before, self.parent = False, None, (), None

    def take(self, line, row, at):
        """One complete row in record order, by its physical line. It never changes the walk."""
        if line != self.last_line + 1:
            self.passage.append((self.last_line + 1, 'gap', None, None))
            self.phase = 'idle'
            self._reset()
        self.last_line = line
        try:
            self._take(line, row, at)
        except (TypeError, ValueError, AttributeError, KeyError, IndexError):
            self.passage.append((line, 'gap', None, None))
            self.phase = 'idle'
            self._reset()

    def _take(self, line, row, at):
        if self.phase == 'chain' and self._chain(line, row, at):
            return
        if self.phase != 'idle':
            self.phase = 'idle'
            self._reset()
        if self._root(row, at):
            self.phase = 'chain'
            self.root = (line, at, row['message']['content'])
            self.chain, self.at, self.parent = [row['uuid']], at, row.get('parentUuid')
            self.before = tuple(self.passage)
        self._classify(line, row)

    def _classify(self, line, row):
        """The row's word for the passage before a root, and what it adds to the record's own facts."""
        kind, detail, uuid = row.get('type'), None, None
        word = 'other'
        if kind == 'assistant':
            content = row.get('message', {}).get('content') if isinstance(row.get('message'), dict) else None
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get('type') == 'tool_use' and native_task_id(block.get('id')):
                    self.calls.add(block['id'])
        elif kind == 'system' and row.get('subtype') == 'turn_duration' and native_task_id(row.get('uuid')):
            self.last_turn_end = row['uuid']
            if (row.keys() == MEASURED_TURN_END_KEYS and linked_root(row, self.session)
                    and row.get('version') == MEASURED_OPENING_VERSION):
                word = 'turn end'
        elif kind == 'last-prompt':
            if (row.get('sessionId') == self.session and self.last_turn_end is not None
                    and BashRelaunchQueue.last_prompt(row, self.last_turn_end)):
                word = 'last-prompt'
        elif kind == 'cost-state':
            if row.get('sessionId') == self.session and cost_checkpoint(row):
                word = 'cost-state'
        elif kind == 'queue-operation' and row.get('sessionId') == self.session:
            if row.keys() == QUEUE_KEYS:
                word = {'enqueue': 'textless enqueue', 'dequeue': 'dequeue'}.get(row.get('operation'), 'other')
            elif row.keys() == QUEUE_KEYS | {'content'} and row.get('operation') == 'enqueue':
                notice = background_notification(row.get('content'))
                if notice is not None and notice[0] in self.calls:
                    call, _, status, note = notice
                    if status == 'killed' and note is None:
                        word = 'killed notice'
                    elif status == 'stopped' and note is not None:
                        word, detail = 'stopped notice', row['content']
        elif kind == 'tools-used':
            if (row.keys() == MEASURED_TOOLS_USED_KEYS and row.get('sessionId') == self.session
                    and isinstance(row.get('tools'), list)):
                word = 'tools-used'
        elif kind == 'file-history-snapshot':
            if measured_snapshot(row):
                word = 'snapshot'
        elif kind == 'user':
            text = stopped_transcript_text(row, self.session)
            if (text is not None and row.get('version') == MEASURED_OPENING_VERSION
                    and native_task_id(row.get('uuid')) and self.last_turn_end is not None
                    and row.get('parentUuid') == self.last_turn_end):
                word, detail, uuid = 'carrier', text, row['uuid']
        elif kind == 'api-request-blob':
            if _request_blob(row, self.session):
                word = 'blob'
        elif kind == 'api-request':
            if main_thread_request(row, self.session, (MEASURED_OPENING_VERSION,)):
                word = 'request'
        self.passage.append((line, word, detail, uuid))

    def _root(self, row, at):
        message = row.get('message')
        return (row.get('type') == 'user' and row.keys() == MEASURED_ROOT_KEYS and linked_root(row, self.session)
                and row.get('version') == MEASURED_OPENING_VERSION and row.get('dataFlowOn') is True
                and row.get('origin') == {'kind': 'human'} and row.get('turnOrigin') == 'human'
                and row.get('promptSource') == 'queued' and at is not None and native_task_id(row.get('uuid'))
                and native_task_id(row.get('promptId')) and row['promptId'] == row.get('turnPromptId')
                and isinstance(message, dict) and message.keys() == {'role', 'content'}
                and message.get('role') == 'user' and isinstance(message.get('content'), str)
                and bool(message['content']) and prompt_text(row) == message['content'])

    def _chain(self, line, row, at):
        if self.step < len(MEASURED_ATTACHMENTS):
            kind = MEASURED_ATTACHMENTS[self.step]
            last = self.step == len(MEASURED_ATTACHMENTS) - 1
            detail = row.get('attachment')
            if not (row.get('type') == 'attachment'
                    and row.keys() == (MEASURED_REMOTE_CHANGE_KEYS if last else MEASURED_ATTACHMENT_KEYS)
                    and linked_root(row, self.session) and row.get('version') == MEASURED_OPENING_VERSION
                    and row.get('dataFlowOn') is True and row.get('parentUuid') == self.chain[-1]
                    and native_task_id(row.get('uuid')) and row['uuid'] not in self.chain
                    and at is not None and at >= self.at and isinstance(detail, dict) and detail.get('type') == kind
                    and (not last or row.get('session_id') == self.session)):
                return False
            self.chain.append(row['uuid'])
            self.at, self.step = at, self.step + 1
            return True
        if not self.bridge:
            self.bridge = row.keys() == BRIDGE_KEYS and row.get('type') == 'bridge-session' and (
                row.get('sessionId') == self.session)
            return self.bridge
        if self.status is None:
            if (row.get('sessionId') == self.session
                    and bridge_status(row, self.chain[-1], (MEASURED_OPENING_VERSION,))):
                self.status = row['uuid']
                return True
            return False
        if not self.snapshot:
            self.snapshot = measured_snapshot(row)
            return self.snapshot
        if self.event_line is None:
            if self._event(row):
                self.event_line = line
                return True
            return False
        if self._continuation(row, at):
            root_line, root_at, text = self.root
            self.candidates.append(dict(
                root_line=root_line, root_at=root_at, text=text, version=MEASURED_OPENING_VERSION,
                parent=self.parent, before=self.before, event_line=self.event_line, request_line=line,
                request_at=at, holds=(REMOTE_CHANGE_HELD,)))
        return False

    def _event(self, row):
        records = row.get('records')
        return (row.keys() == {'type', 'v', 'sessionId', 'records'} and row['type'] == 'data-flow-records'
                and row['sessionId'] == self.session and type(row['v']) is int and row['v'] == 1
                and isinstance(records, list) and len(records) == 2
                and _data_flow_event(records[0], ('RemoteControlInput',))
                and isinstance(records[1], dict) and records[1].keys() == MEASURED_EVENT_COMPANION_KEYS
                and _data_flow_response(records[1]))

    def _continuation(self, row, at):
        return (row.get('type') == 'assistant' and linked_root(row, self.session)
                and row.get('version') == MEASURED_OPENING_VERSION and native_task_id(row.get('uuid'))
                and row.get('parentUuid') == self.status and at is not None and at >= self.at)


def _request_blob(row, session):
    """A well-formed request blob of this session, as _RemoteTypedInput.blob reads one, without its join's state."""
    if (row.keys() != {'type', 'sessionId', 'hash', 'message'} or row['type'] != 'api-request-blob'
            or row['sessionId'] != session or not valid_request_hash(row['hash'])):
        return False
    message = row['message']
    return (isinstance(message, dict) and message.get('role') in ('user', 'system', 'assistant')
            and isinstance(message.get('content'), list))


def _activity(entry):
    """(line, time, kind, detail, dated) of one recorded activity; a Remote Control input or a gap is never dated."""
    return entry if len(entry) == 5 else (*entry, False)


def _window_scope(window, candidate, entries):
    """The launch's place and the next launch's, and every activity between them (_window_verdict): (a fixed
    reason, None, None) where the order of the evidence proves nothing, else (None, cut, since)."""
    start, end, previous = window['start'], window['end'], window['previous']
    cut = max((line for line, at, _, _, dated in entries if dated and at < start), default=0)
    if any(line <= cut and at is not None and at >= start for line, at, _, _, _ in entries):
        return 'activity out of order at the launch', None, None
    # From the previous launch's place through the request, every activity dated by its own row, and the request
    # itself, is in time order: a later row with a stale time would otherwise carry an undated input of this launch
    # behind the cut.
    low = max((line for line, at, _, _, dated in entries if dated and at < previous), default=0)
    times = [at for line, at, _, _, dated in entries if dated and low < line <= candidate['request_line']]
    times.append(candidate['request_at'])
    if any(later < earlier for earlier, later in zip(times, times[1:])):
        return 'activity out of order at the launch', None, None
    # The next launch's place, where there is one: its first activity dated by its own row at or after its start.
    # Nothing after that place may be dated before it, so no stale row lets crossed evidence of the two launches
    # interleave; the whole proof, through the request, lies before it.
    top = None
    if end is not None:
        top = min((line for line, at, _, _, dated in entries if dated and at >= end), default=None)
        if top is not None and any(line > top and dated and at < end for line, at, _, _, dated in entries):
            return 'activity out of order at the launch', None, None
        if top is not None and candidate['request_line'] > top:
            return 'activity out of order at the launch', None, None
    since = [entry for entry in entries if entry[0] > cut and (top is None or entry[0] < top)]
    if any(kind == 'gap' and line <= candidate['request_line'] for line, _, kind, _, _ in since):
        return 'unread row since the launch', None, None
    return None, cut, since


def _window_verdict(window, candidates, entries, measured=()) -> tuple[str, int | None]:
    """One launch window's proof (restart_opening_verdicts). Where no candidate of the read form carries the
    window's opening, a candidate of the measured 2.1.331 form may: it gives its own fixed reason and never binds."""
    from .claude_opening import digest

    start, end, sha = window['start'], window['end'], window['sha256']

    def opening(text):
        return isinstance(text, str) and digest(text) == sha

    matching = [item for item in candidates if opening(item['text']) and item['version'] == window['version']
                and item['root_at'] >= start and (end is None or item['request_at'] < end)]
    if not matching and (reason := _measured_window_verdict(window, measured, entries)) is not None:
        return reason, None
    if len(matching) != 1:
        return ('opening not unique' if matching else 'no candidate for the opening'), None
    candidate = matching[0]
    reason, cut, since = _window_scope(window, candidate, entries)
    if reason is not None:
        return reason, None
    if sum(1 for _, _, kind, content, _ in since if kind == 'root' and opening(content)) != 1:
        return 'opening not unique', None
    queued = None
    for line, _, kind, detail, _ in since:
        if line >= candidate['root_line']:
            break
        if (kind == 'queue' and queued is None and detail[:2] == ('enqueue', 'content') and opening(detail[2])
                and detail[3] is True):
            queued = 'enqueued'
        elif kind == 'queue' and queued == 'enqueued' and detail == ('dequeue', 'plain', None, True):
            queued = 'dequeued'
        else:
            return 'activity before the opening', None
    if queued == 'enqueued':
        return 'activity before the opening', None
    later = [entry for entry in since if entry[0] > candidate['root_line']]
    first_input = next((line for line, _, kind, _, _ in later if kind == 'remote-input'), None)
    if first_input != candidate['event_line']:
        return 'not the first remote input', None
    if any(line < candidate['event_line'] for line, _, _, _, _ in later):
        return 'activity before the event', None
    return 'bound', candidate['event_line']


def _measured_window_verdict(window, measured, entries) -> str | None:
    """The launch's half of the measured 2.1.331 opening (_MeasuredRestartOpening): None where no candidate of that
    form carries this window's opening, else the fixed reason it is held. It is never bound.

    A candidate carries the opening where its root's text, with exactly one newline added back, has the window's
    digest on its literal version, no earlier than the launch and its continuation before the next. Then, in order:
    the window's order checks (_window_scope); exactly one root since the launch carries the opening in either form;
    the root keeps no terminal whitespace of its own (MORE_WHITESPACE, a rejection of its own); the rows between the
    launch's place and the root are, every one, the measured passage's last rows in its order (MEASURED_PASSAGE),
    nothing else and nothing unread; the root's parent is the passage's carrier, and the carrier's text is its stopped
    notice's; nothing comes between the root and its event, which is the first Remote Control input since the launch.
    What passes all of that is held by the parts that have no proof: the textless enqueue, the request write, the
    remote session change's fields."""
    from .claude_opening import digest

    start, end, sha = window['start'], window['end'], window['sha256']

    def carries(text, *, added):
        return isinstance(text, str) and digest(text + '\n' if added else text) == sha

    matching = [item for item in measured if carries(item['text'], added=True)
                and item['version'] == window['version'] and item['root_at'] >= start
                and (end is None or item['request_at'] < end)]
    if not matching:
        return None
    if len(matching) != 1:
        return 'opening not unique'
    candidate = matching[0]
    reason, cut, since = _window_scope(window, candidate, entries)
    if reason is not None:
        return reason
    if sum(1 for _, _, kind, content, _ in since
           if kind == 'root' and (carries(content, added=False) or carries(content, added=True))) != 1:
        return 'opening not unique'
    if candidate['text'] != candidate['text'].rstrip():
        return MORE_WHITESPACE
    # Every row from the launch's place to the root, each on the line after the one before: the kept rows are bounded
    # (MEASURED_PASSAGE_ROWS), so their count is compared first, and no gap is ever bridged.
    passage = [item for item in candidate['before'] if item[0] > cut]
    words = tuple(word for _, word, _, _ in passage)
    if (len(passage) != candidate['root_line'] - cut - 1
            or any(line != cut + 1 + index for index, (line, _, _, _) in enumerate(passage))
            or not any(words == MEASURED_PASSAGE[index:] for index in range(len(MEASURED_PASSAGE) + 1))):
        return 'activity before the opening'
    found = {word: (detail, uuid) for _, word, detail, uuid in passage}
    if 'carrier' not in found or candidate['parent'] != found['carrier'][1]:
        return "the opening root is not parented to the stopped notice's carrier"
    if 'stopped notice' not in found or found['stopped notice'][0] != found['carrier'][0]:
        return 'the carrier is not paired to its stopped notice'
    later = [entry for entry in since if entry[0] > candidate['root_line']]
    first_input = next((line for line, _, kind, _, _ in later if kind == 'remote-input'), None)
    if first_input != candidate['event_line']:
        return 'not the first remote input'
    if any(line < candidate['event_line'] for line, _, _, _, _ in later):
        return 'activity before the event'
    holds = [TEXTLESS_HELD] if 'textless enqueue' in words else []
    holds += [REQUEST_HELD] if 'request' in words else []
    return MEASURED_HELD + '; '.join((*holds, *candidate['holds']))


def restart_opening_verdicts(record: Path, found=None, binding=UNBOUND) -> list[tuple[str, str, int | None]]:
    """The launch's half of each restart opening's own Remote Control input, read fresh at every reading, one per
    launch window that the trusted journal proves (restart_windows), oldest first: (the launch's start, 'bound' or a
    fixed reason, the event's line where bound). FOUND is the record's input walk, read here when not given.

    In each window: the launch's place in the record is after the last activity dated by its own row before the
    launch, and the next launch's place bounds it. Nothing physically before that place may be dated at or after the
    launch; from the previous launch's place through the request, every activity dated by its own row is in time
    order, so a row with a stale time cannot carry an input of this launch behind the cut. Since that place: no gap
    through the request; exactly one candidate root, and exactly one root by its prompt text (list form included),
    carries the window's opening (by digest, on its literal version), no earlier than the launch and before the next;
    nothing comes before that root but the opening's own passage through the queue (its one enqueue of this session
    whose content is the opening, then one plain dequeue of this session, in that order); nothing comes between it and
    its event; and that event is the first Remote Control input since the launch."""
    if found is None:
        found = _recorded_inputs(record, claude_record.parse(record), binding)
    candidates, activity, measured = found.opening
    if not candidates and not measured:
        return []
    windows = restart_windows(record, binding) or []
    entries = [_activity(entry) for entry in activity]
    return [(window['start'].isoformat(), *_window_verdict(window, candidates, entries, measured))
            for window in windows]


def restart_opening_verdict(record: Path, found=None, binding=UNBOUND) -> tuple[str, int | None]:
    """The current launch's own verdict (restart_opening_verdicts): ('bound', the event's line) or (a fixed reason,
    None): 'no candidate' where the record has none, 'no restart opening' where the current launch proves none."""
    if found is None:
        found = _recorded_inputs(record, claude_record.parse(record), binding)
    if not found.opening[0] and not found.opening[2]:
        return 'no candidate', None
    windows = restart_windows(record, binding) or []
    current = [window for window in windows if window['current']]
    if not current:
        return 'no restart opening', None
    entries = [_activity(entry) for entry in found.opening[1]]
    return _window_verdict(current[0], found.opening[0], entries, found.opening[2])


def restart_opening_lines(record: Path, found=None, binding=UNBOUND) -> frozenset[int]:
    """Every event line some window binds as its restart opening's own input (restart_opening_verdicts)."""
    verdicts = restart_opening_verdicts(record, found, binding)
    return frozenset(line for _, verdict, line in verdicts if verdict == 'bound')


def _carries_remote_input(row):
    records = row.get('records')
    return isinstance(records, list) and any(isinstance(item, dict) and item.get('tool_name') == 'RemoteControlInput'
                                             for item in records)


def unwrap(text: str) -> str:
    """A long paste is recorded inside ``<pasted_content>`` tags, queued or submitted, with blank lines around
    them when submitted; the message is what is inside."""
    match = PASTED.match(text)
    return match.group(1) if match else text


def draft_return_text(entry: dict) -> str | None:
    """Only readable whole content can identify a native return-to-draft target."""
    content = entry.get('content')
    text = unwrap(content) if isinstance(content, str) else None
    return text if text is not None and text.strip() else None


def draft_return_slot(slots, text: str | None) -> int | None:
    """An older possible member cannot be skipped to identify a newer equal queued item."""
    if text is not None:
        for index, (item, phase) in enumerate(slots):
            if phase in ('queued', 'pending') and item.strip() == text.strip():
                return index if phase == 'queued' else None
    return None


def records(home: Path) -> list[Path]:
    return records_matching(home, "projects/*/*.jsonl")


def first_timestamp(record: Path) -> datetime | None:
    return next((when(e["timestamp"]) for e in inspect_entries(record) if e.get("timestamp")), None)


def session_id(record: Path) -> str | None:
    return next((e["sessionId"] for e in inspect_entries(record) if e.get("sessionId")), None)


def _meta_user_text(entry: dict, binding=UNBOUND) -> bool:
    """Recognize a native root meta user row carrying only text, without reading its words as input."""
    if (entry.get('type') != 'user' or entry.get('isMeta') is not True or entry.get('isSidechain') is not False
            or entry.get('isCompactSummary', False) is not False or entry.get('isVirtual', False) is not False
            or linked_notice_origin(entry, binding.versions('watch', DEQUEUE_VERSIONS)) or user_notice(entry, binding)):
        return False
    message = entry.get('message')
    if not isinstance(message, dict) or message.get('role') != 'user':
        return False
    content = message.get('content')
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        block = content[0]
        content = block.get('text') if block.get('type') == 'text' else None
    return isinstance(content, str) and bool(content.strip()) and not content.startswith(LOCAL_TAGS)


def _meta_text(entry: dict) -> str | None:
    content = entry.get('message', {}).get('content') if isinstance(entry.get('message'), dict) else None
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        content = content[0].get('text') if content[0].get('type') == 'text' else None
    return content if isinstance(content, str) else None


class _ScheduledFire:
    """A scheduled task's prompt, measured twice on 2.1.331: its text is enqueued, a textless dequeue takes it at the
    head, the task's scheduled_task_fire follows, then the meta prompt parented on that fire, naming its task and a
    fire. Each row directly after the one before. take() returns the prompt's text where the whole sequence holds and
    it is the very item the dequeue took, so that prompt settles that item and opens its turn as typed input does.
    Every other meta row stays the program's own reminder."""

    def __init__(self, session):
        self.session = session
        self.step = None

    def take(self, row, head):
        """head: the text of the item at the queue's head before this row, or None. Called for every complete row."""
        step, self.step = self.step, None
        kind = row.get('type')
        if kind == 'queue-operation' and row.get('operation') == 'dequeue' and 'content' not in row:
            if head is not None and row.get('sessionId') == self.session:
                self.step = 'dequeued', head
        elif kind == 'system' and row.get('subtype') == 'scheduled_task_fire':
            if (step is not None and step[0] == 'dequeued' and row.get('sessionId') == self.session
                    and row.get('isSidechain') is False and native_task_id(row.get('uuid'))
                    and native_task_id(row.get('taskId'))):
                self.step = 'fired', step[1], row['uuid'], row['taskId']
        elif kind == 'user' and step is not None and step[0] == 'fired':
            _, head, fire, task = step
            text = _meta_text(row)
            if (_meta_user_text(row) and row.get('version') == LINKED_VERSION and row.get('sessionId') == self.session
                    and native_task_id(row.get('uuid')) and row.get('parentUuid') == fire != row['uuid']
                    and row.get('scheduledTaskId') == task and native_task_id(row.get('scheduledFireId'))
                    and text is not None and unwrap(text).strip() == head.strip()):
                return unwrap(text)
        return None


def prompt_text(entry: dict, binding=UNBOUND) -> str | None:
    """Typed text, excluding tool results, local echoes, compaction and measured native notices.

    A compaction writes its summary as a user row marked ``isCompactSummary``; nothing typed it,
    and an idle compaction is followed by no reply, so counting it would open a turn nothing closes.
    """
    if (entry.get("type") != "user" or entry.get("isSidechain")
            or entry.get("isCompactSummary") is True
            or linked_notice_origin(entry, binding.versions('watch', (LINKED_VERSION,))) or user_notice(entry, binding)
            or _meta_user_text(entry, binding)):
        return None
    content = entry.get("message", {}).get("content")
    if isinstance(content, list):
        if any(block.get("type") == "tool_result" for block in content):
            return None
        content = "\n".join(block.get("text", "") for block in content if block.get("type") == "text")
    if not isinstance(content, str) or content.startswith(LOCAL_TAGS):
        return None
    return unwrap(content)


@dataclass(frozen=True)
class TypedPaste(Input):
    """The measured wrapped paste written as a new human turn, with no joined queue slot."""


def typed_paste_shape(row: dict) -> bool:
    """The measured typed wrapper fields, with version evidence checked by the caller."""
    message = row['message']
    content = message.get('content')
    prompt = row.get('promptId')
    return (row.get('isSidechain') is False
            and row.get('isMeta') is not True and row.get('origin') == {'kind': 'human'}
            and row.get('promptSource') == 'typed' and row.get('turnOrigin') == 'human'
            and isinstance(prompt, str) and prompt and prompt == row.get('turnPromptId')
            and message.get('role') == 'user' and isinstance(content, str)
            and TYPED_PASTE.fullmatch(content) is not None)


def _accepted_input(row: dict, text: str, stamp: datetime | None, binding=UNBOUND) -> Input:
    if binding.measured('root-turn', row.get('version')) == TYPED_PASTE_VERSION and typed_paste_shape(row):
        return TypedPaste(text, stamp)
    return Input(text, stamp)


def _auto_boundary_measured(version) -> bool:
    """Whether an automatic boundary counts on this version without its own form check: up to the release whose
    form is checked (2.1.331, _auto_boundary_check) and before it, as ever. A later or unreadable version was never
    measured, and so is none at all: no version known, nothing is counted."""
    if version is None:
        return False
    try:
        parts = tuple(int(part) for part in version.split('.'))
    except (AttributeError, ValueError):
        return False
    return len(parts) == 3 and parts <= (2, 1, 331)


def wrapped_paste_forms(forms: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(PASTED_OPENING_TAG.sub(lambda _: PASTE_TAG_ESCAPED,
                 PASTE_TAB.sub('    ', form)).replace('\u200b', '') for form in forms)


def reactive_auto_boundary_shape(row: dict, metadata: dict, *, qualification=False) -> bool:
    """The measured automatic boundary form apart from its writer's version: the reader's own forms, or with
    QUALIFICATION the witness's exact shape (no covered isMeta row form, and exactly the fixed metadata fields with a
    boolean cover start). The version is the caller's to check."""
    return _auto_boundary_check(row, metadata, qualification=qualification, versioned=False) is None


def _auto_boundary_check(row: dict, metadata: dict, *, qualification=False, versioned=True,
                         binding=UNBOUND) -> str | None:
    """The measured automatic boundary forms saved by the interactive 2.1.331 writer: the first check that ROW fails,
    in fixed words
    (AUTO_BOUNDARY_CHECKS), or None for a measured form. It names a check, never a value. QUALIFICATION and VERSIONED
    serve reactive_auto_boundary_shape alone; the reader's call keeps both defaults."""
    row_fields = {'type', 'subtype', 'content', 'level', 'parentUuid', 'logicalParentUuid', 'isSidechain',
                  'uuid', 'timestamp', 'userType', 'entrypoint', 'cwd', 'sessionId', 'version',
                  'gitBranch', 'slug', 'dataFlowOn', 'compactMetadata'}
    covered_form = not qualification and row.keys() == row_fields | {'isMeta'} and row['isMeta'] is False
    if row.keys() != row_fields and not covered_form:
        return 'row fields'
    if versioned and binding.measured('reactive-compact', row['version']) != '2.1.331':
        return 'program version'
    if (row['content'] != 'Conversation compacted' or row['level'] != 'info' or row['parentUuid'] is not None
            or row['isSidechain'] is not False or row['dataFlowOn'] is not True or row['userType'] != 'external'
            or row['entrypoint'] != 'cli'):
        return 'fixed row values'
    if when(row['timestamp']) is None:
        return 'row time'
    if not all(isinstance(row[field], str) and row[field]
               for field in ('uuid', 'logicalParentUuid', 'cwd', 'gitBranch', 'slug')):
        return 'row identity fields'

    metadata_fields = {'trigger', 'preTokens', 'postTokens', 'cumulativeDroppedTokens', 'durationMs',
                       'preservedSegment', 'preservedMessages', 'preCompactOrganizations'}
    cover_start = 'preCompactOrganizationsCoverStart'
    if qualification:
        if metadata.keys() != metadata_fields | {cover_start} or type(metadata[cover_start]) is not bool:
            return 'metadata fields'
    else:
        if cover_start in metadata and metadata[cover_start] is not True:
            return 'organisations cover start'
        fields = metadata.keys() - {cover_start}
        discovered_tools = {'preCompactDiscoveredTools'}
        artifact_versions = 'preCompactArtifactReadVersions'
        if fields == metadata_fields:
            if cover_start not in metadata:
                return 'organisations cover start'
        elif fields == metadata_fields | {'precomputed'}:
            # With no discovered tools, precomputed requires cover start whether or not the row carries isMeta.
            if metadata['precomputed'] is not True or metadata.get(cover_start) is not True:
                return 'precomputed form'
        elif ('isMeta' in row and versioned and row['version'] == '2.1.331'
              and fields == metadata_fields | discovered_tools | {'precomputed'}
              and metadata['precomputed'] is True and metadata.get(cover_start) is True):
            # Measured on the literal 2.1.331 writer alone: the covered form with both precomputed and discovered
            # tools, its cover start set and no artifact read versions. Any near miss, a release a binding maps to
            # 2.1.331 and the unversioned shape fall to the next branch and are refused there as before.
            pass
        elif 'isMeta' in row:
            if fields - {artifact_versions} != metadata_fields | discovered_tools:
                return 'metadata fields'
            # Measured: this form may also carry a list of the artifact read versions, of dictionaries; their values
            # are never read here.
            if artifact_versions in fields:
                versions = metadata[artifact_versions]
                if (not isinstance(versions, list) or not versions
                        or not all(isinstance(version, dict) for version in versions)):
                    return 'artifact read versions'
        elif fields != metadata_fields | discovered_tools | {'precomputed'}:
            return 'metadata fields'
        elif metadata['precomputed'] is not True:
            return 'precomputed form'

    if 'preCompactDiscoveredTools' in metadata:
        tools = metadata['preCompactDiscoveredTools']
        if not isinstance(tools, list) or not tools or not all(isinstance(tool, str) for tool in tools):
            return 'discovered tools'
    if (not all(type(metadata[field]) is int and metadata[field] >= 0
                for field in ('preTokens', 'postTokens', 'cumulativeDroppedTokens', 'durationMs'))
            or metadata['cumulativeDroppedTokens'] < max(0, metadata['preTokens'] - metadata['postTokens'])):
        return 'token counts'
    if not _compaction_ids(metadata['preCompactOrganizations']):
        return 'organisations'
    segment, messages = metadata['preservedSegment'], metadata['preservedMessages']
    if (not isinstance(segment, dict) or segment.keys() != {'headUuid', 'anchorUuid', 'tailUuid'}
            or not isinstance(messages, dict) or messages.keys() != {'anchorUuid', 'uuids', 'allUuids'}
            or not _compaction_ids(messages['uuids']) or not _compaction_ids(messages['allUuids'])):
        return 'preserved messages shape'
    anchor, kept = messages['anchorUuid'], messages['uuids']
    if not (isinstance(anchor, str) and bool(anchor) and anchor == segment['anchorUuid']
            and anchor != row['uuid'] and anchor not in messages['allUuids']
            and segment['headUuid'] == kept[0] and segment['tailUuid'] == kept[-1]
            and set(kept) <= set(messages['allUuids'])):
        return 'preserved messages links'
    return None


AUTO_BOUNDARY_CHECKS = ('row fields', 'program version', 'fixed row values', 'row time', 'row identity fields',
                        'organisations cover start', 'metadata fields', 'artifact read versions', 'precomputed form',
                        'discovered tools', 'token counts', 'organisations', 'preserved messages shape',
                        'preserved messages links')
# The interpreter's own fixed checks (compactions' Interpret.take), said as they are; any other failure is 'row shape'.
HISTORY_CHECKS = frozenset({
    'unknown native data-flow metadata', 'native metadata identity missing', 'mixed native conversation',
    'unknown root history identity', 'unknown title bookkeeping', 'unknown native history',
    'duplicate native history identity', 'missing native parent history', 'native origin missing',
    'native identity missing', 'unknown compaction boundary', 'unknown history suppression',
    *(f'unknown automatic compaction boundary ({check})' for check in AUTO_BOUNDARY_CHECKS)})
HISTORY_SUBTYPES = ('compact_boundary', 'turn_duration')  # a system row's subtype said beside its type
HISTORY_REFUSED = 'native compaction history refused at '


def _history_refusal(row, error) -> str:
    """The refused history's reason: the row's type, where it is one of the reader's own, and the check, in fixed
    words. No row text and no field value enters it."""
    kind = row.get('type') if isinstance(row, dict) else None
    known = (*DATA_FLOW_ROWS, *_Reader.kinds, *INPUT_IGNORED, HISTORY_SUPPRESSION)
    named = kind if isinstance(kind, str) and kind in known else 'unknown'
    if named == 'system' and row.get('subtype') in HISTORY_SUBTYPES:
        named = f"system {row['subtype']}"
    words = error.args[0] if type(error) is ValueError and len(error.args) == 1 else None
    check = words if isinstance(words, str) and words in HISTORY_CHECKS else 'row shape'
    if check == UNKNOWN_DATA_FLOW and (items := data_flow_items(row)) is not None:
        check = f'{check} ({data_flow_items_text(items)})'  # fixed kinds and counts; status says the check alone
    return f'{HISTORY_REFUSED}{named} row: {check}'


def _compaction_remote_input(row) -> bool:
    """For counting compactions alone, on 2.1.331: a data-flow row that carries a Remote Control input event, measured
    alone in a plain row and restated in a compaction snapshot beside its measured bookkeeping. The input stands in
    the typed root row that the input readers join; its event is no compaction, turn or call, so the count reads past
    it. The input readers keep it as before (data_flow_metadata never takes it as bookkeeping). Any other row with
    such an event, beside response entries (mixed_remote_input) or of another shape, still refuses the history."""
    items = row.get('records')
    if (row.get('type') != 'data-flow-records' or type(row.get('v')) is not int or row['v'] != 1
            or not isinstance(row.get('sessionId'), str) or not row['sessionId'] or not isinstance(items, list)):
        return False
    remote = sum(_data_flow_event(item, ('RemoteControlInput',)) for item in items)
    if row.keys() == {'type', 'v', 'sessionId', 'records'}:
        return len(items) == 1 and remote == 1
    if row.keys() == {'type', 'v', 'sessionId', 'records', 'snapshot'} and row['snapshot'] is True:
        return remote >= 1 and all(_data_flow_snapshot_item(item) or _data_flow_link(item)
                                   or _data_flow_event(item, ('RemoteControlInput',)) for item in items)
    return False


def _remote_input_event(row, session: str) -> str | None:
    """For the quiet time alone: the event id of the measured 2.1.331 plain row that reports the person's input from
    Remote Control (_compaction_remote_input's plain form, in the record's own session), or None."""
    if (isinstance(row, dict) and row.keys() == {'type', 'v', 'sessionId', 'records'}
            and row.get('sessionId') == session and _compaction_remote_input(row)):
        return row['records'][0]['event_id']
    return None


_REMOTE_ENQUEUE_KEYS = frozenset({'type', 'operation', 'sessionId', 'timestamp'})


def _remote_input_enqueue(row, session: str) -> datetime | None:
    """The time of the queued input written on the row right after that event, as measured on 2.1.331: an enqueue of
    the same session with its time, and either its text or no content key at all. Its own recorded time is the
    input's; nothing is inferred. A content key present but not text, or any other field, is None, and the event
    stays unknown."""
    if not isinstance(row, dict) or row.keys() not in (_REMOTE_ENQUEUE_KEYS, _REMOTE_ENQUEUE_KEYS | {'content'}):
        return None
    if (row['type'] == 'queue-operation' and row['operation'] == 'enqueue' and row['sessionId'] == session
            and ('content' not in row or isinstance(row['content'], str))):
        return when(row['timestamp'])
    return None


def _without_no_message(item):
    """For the quiet time and the compaction count alone, on 2.1.331: one of the two measured bookkeeping items that
    the program also marks no_message true (a native Read event, or SendMessage's record of a write to a session),
    without that mark. Any other item, or that mark with another value, is returned as it is."""
    if not isinstance(item, dict) or item.get('no_message') is not True:
        return item
    stripped = {key: value for key, value in item.items() if key != 'no_message'}
    if _data_flow_event(stripped, ('Read',)):
        return stripped
    if (stripped.keys() == {'tool_name', 'tool_use_id', 'touched'} and stripped['tool_name'] == 'SendMessage'
            and _data_flow_tool_record(stripped)):
        return stripped
    return item


def _marked_bookkeeping(row, session: str):
    """For the quiet time and the compaction count alone: a data-flow-records row of the record's own session holding
    those marked items in the rows they were measured in, read as the same row without the marks; None for any other
    row. A marked Read event stands alone in a plain row; a marked SendMessage record stands in a plain row of tool
    records, or in a compaction snapshot. The caller still requires the result to be measured bookkeeping, or a
    snapshot restating only inputs already counted (the quiet time) or a measured Remote Control input row (the
    count), so nothing else is admitted. The shared recognizers and the receipt reader never see the unmarked row."""
    items = row.get('records') if row.get('type') == 'data-flow-records' else None
    if not isinstance(items, list) or row.get('sessionId') != session:
        return None
    stripped = [_without_no_message(item) for item in items]
    marked = [new for new, old in zip(stripped, items) if new is not old]
    if not marked:
        return None
    plain = 'snapshot' not in row
    if any(item['tool_name'] == 'Read' for item in marked):
        if not (plain and len(items) == 1):
            return None
    elif plain and not _data_flow_tool_records(stripped):
        return None
    return dict(row, records=stripped)


def _remote_input_restated(row, session: str, counted: set[str]) -> bool:
    """A compaction snapshot in _compaction_remote_input's measured form whose every Remote Control input restates
    one the quiet reader has already counted at its time in the same session: no new input."""
    return ('snapshot' in row and row.get('sessionId') == session and _compaction_remote_input(row)
            and all(item['event_id'] in counted for item in row['records']
                    if _data_flow_event(item, ('RemoteControlInput',))))


def _marked_reads(row, flagged) -> set[str]:
    """The marked Read events of a row _marked_bookkeeping read: its plain row's one item, where that item is one."""
    return {old['event_id'] for old, new in zip(row['records'], flagged['records'])
            if new is not old and new['tool_name'] == 'Read'}


def _marked_read_restated(row, session: str, read: set[str], counted: set[str]) -> bool:
    """For the quiet time alone, measured on 2.1.331: a compaction snapshot of the record's own session that restates
    marked Read events the quiet reader has already read, each alone in a plain row of the same record, earlier (READ).
    Every marked item must be such a Read; without the marks the snapshot must be measured bookkeeping or restate only
    Remote Control inputs already counted (_remote_input_restated). A marked Read not read earlier, any other mark,
    and any other envelope stay unknown. The shared recognizers and the receipt reader never see the unmarked row."""
    if (not isinstance(row, dict) or row.keys() != {'type', 'v', 'sessionId', 'records', 'snapshot'}
            or row['type'] != 'data-flow-records' or row['snapshot'] is not True
            or type(row['v']) is not int or row['v'] != 1 or row['sessionId'] != session
            or not isinstance(row['records'], list)):
        return False
    stripped = [_without_no_message(item) for item in row['records']]
    marked = [new for new, old in zip(stripped, row['records']) if new is not old]
    if not marked or not all(_data_flow_event(item, ('Read',)) and item['event_id'] in read for item in marked):
        return False
    unmarked = dict(row, records=stripped)
    return data_flow_metadata(unmarked) or _remote_input_restated(unmarked, session, counted)


HISTORY_SUPPRESSION = 'history-suppression'


def _history_suppression(row) -> bool:
    """For counting compactions alone, on 2.1.331: the program's note that it held back history, in its two measured
    forms, written at a launch between its startup rows: cause 'migration' alone, and cause 'restored_owner_mismatch'
    naming the account it was held back from. It carries no turn, call or compaction; any other form refuses."""
    if not isinstance(row, dict) or row.get('type') != HISTORY_SUPPRESSION:
        return False
    if row.keys() == {'type', 'sessionId', 'ts', 'cause'}:
        measured = row['cause'] == 'migration'
    elif row.keys() == {'type', 'sessionId', 'ts', 'cause', 'vetoedAgainstAccountUuid'}:
        account = row['vetoedAgainstAccountUuid']
        measured = (row['cause'] == 'restored_owner_mismatch' and isinstance(account, str)
                    and _DATA_FLOW_SOURCE_ID.fullmatch(account) is not None)
    else:
        return False
    return (measured and isinstance(row['sessionId'], str) and bool(row['sessionId'])
            and isinstance(row['ts'], str) and when(row['ts']) is not None)


def _compaction_ids(values) -> bool:
    return (isinstance(values, list) and bool(values)
            and all(isinstance(value, str) and value for value in values)
            and len(set(values)) == len(values))


_SHORT_MEMORY_WRITE_ID = re.compile(r'[-0-9_a-z]{42}')
_DATA_FLOW_SOURCE_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def _data_flow_update_event(event) -> bool:
    if _data_flow_memory_write(event, id_pattern=_SHORT_MEMORY_WRITE_ID):
        return True
    if (not isinstance(event, dict) or event.keys() != {'event_id', 'source'}
            or not isinstance(event['event_id'], str) or BRIDGE_EVENT_ID.fullmatch(event['event_id']) is None):
        return False
    source = event['source']
    if not isinstance(source, dict) or source.keys() != {'type', 'id'}:
        return False
    source_id = source['id']
    return ((source['type'] == 'claude_code_session' and isinstance(source_id, str)
             and _DATA_FLOW_SOURCE_ID.fullmatch(source_id) is not None)
            or (source['type'] == 'unknown' and source_id is None))


def _data_flow_update(items) -> bool:
    """A single measured event, optionally paired with a response reference."""
    if not 1 <= len(items) <= 2:
        return False
    events = [item for item in items if not (_data_flow_response(item) and item.keys() == {'listed', 'response_id'})]
    if len(events) != 1:
        return False
    event = events[0]
    return _data_flow_update_event(event) or len(items) == 2 and _data_flow_event(event, ('Read',))


_PAIRED_MEMORY_WRITE_ID = re.compile(r'[-0-9_a-z]{42}|[-0-9_a-z]{49}')


def _listed_response(item) -> bool:
    return _data_flow_response(item) and item.keys() == {'listed', 'response_id'}


def _data_flow_unknown_source(event) -> bool:
    return _data_flow_update_event(event) and 'source' in event and event['source']['type'] == 'unknown'


def _data_flow_update_pair(items) -> bool:
    """One response reference beside two update events, measured on 2.1.331: the program's memory write, its id of
    42 or 49, and an event of unknown source. Exactly these three items, in any order; bookkeeping only."""
    return (len(items) == 3 and sum(map(_listed_response, items)) == 1
            and sum(_data_flow_memory_write(item, id_pattern=_PAIRED_MEMORY_WRITE_ID) for item in items) == 1
            and sum(map(_data_flow_unknown_source, items)) == 1)


def _data_flow_read_update(items) -> bool:
    """One response reference beside a Read event and an event of unknown source, measured on 2.1.331 in a plain
    row: exactly these three items, in any order; bookkeeping only. Any other tool, source or count stays unknown."""
    return (len(items) == 3 and sum(map(_listed_response, items)) == 1
            and sum(_data_flow_event(item, ('Read',)) for item in items) == 1
            and sum(map(_data_flow_unknown_source, items)) == 1)


def _sent_response(item, session) -> bool:
    """A listed response the program marks as sent by the row's own session, measured on 2.1.331: exactly listed,
    mark_sent_by and response_id, the mark being the row's own session id."""
    return (_data_flow_response(item) and item.keys() == {'listed', 'mark_sent_by', 'response_id'}
            and item['mark_sent_by'] == session)


def _data_flow_sent_pair(items, session) -> bool:
    """That sent response beside one event, measured on 2.1.331 in a plain row: the program's memory write with an
    id of 42, or its own Read event. Exactly these two items, in any order, as their listed-response siblings take
    them (_data_flow_update); bookkeeping only. Any other event, a Remote Control one among them, stays unknown."""
    if len(items) != 2 or sum(_sent_response(item, session) for item in items) != 1:
        return False
    event = next(item for item in items if not _sent_response(item, session))
    return (_data_flow_memory_write(event, id_pattern=_SHORT_MEMORY_WRITE_ID)
            or _data_flow_event(event, ('Read',)))


def _data_flow_server_event(event) -> bool:
    """An event naming only a server of type 'unknown', measured on 2.1.331: no id, no tool, no text."""
    return (isinstance(event, dict) and event.keys() == {'event_id', 'server'}
            and isinstance(event['event_id'], str) and BRIDGE_EVENT_ID.fullmatch(event['event_id']) is not None
            and event['server'] == {'type': 'unknown'})


def _data_flow_server(items) -> bool:
    """That server event beside one response reference, as measured in a plain row; alone it is not measured."""
    return (len(items) == 2 and sum(map(_data_flow_server_event, items)) == 1
            and sum(map(_listed_response, items)) == 1)


def _count_data_flow_envelope(row) -> bool:
    """For the compaction count alone: a data-flow-records row taken by its envelope, never by its items.

    The count reads past any such row whose kind and envelope are exact, so a new item form does not refuse the
    history. Exact means integer v of 1, a nonempty session id, a list of records, and snapshot only when the key
    is present and true. No other key. The session still has to match the conversation, in Interpret.take, as every
    other metadata row does. The quiet reader and the receipt reader still require a measured item form
    (data_flow_metadata); this helper is not theirs."""
    if not isinstance(row, dict):
        return False
    keys = row.keys()
    plain = keys == {'type', 'v', 'sessionId', 'records'}
    snapshot = keys == {'type', 'v', 'sessionId', 'records', 'snapshot'} and row.get('snapshot') is True
    session = row.get('sessionId')
    return (row.get('type') == 'data-flow-records' and (plain or snapshot)
            and type(row.get('v')) is int and row['v'] == 1
            and isinstance(session, str) and bool(session)
            and isinstance(row.get('records'), list))


def compactions(record: Path, binding=UNBOUND):
    from .compactions import History, Size, read

    class Interpret:
        """The compaction history, fed rows in turn and kept with the record, so an append feeds only its new
        rows (compactions.read); a row it refuses refuses the history, which then stays refused."""

        def __init__(self):
            self.history, self.seen, self.native_turn = History(), {}, None
            self.refusal = None  # the refused row's type and check, in fixed words (_history_refusal)
            self.metadata_session = None
            self.version = None
            self.binding = binding
            self.bridge = None  # the leading Remote Control status row's id, where the conversation began with one
            self.bridge_session = None
            # Versionless bookkeeping (route rows, the measured session-owner form), proved by the versioned rows
            # around it; one followed by a row of another release refuses the history.
            self.ordinary = OrdinaryBookkeeping(Path(record).stem)
            self.model = self.model_row = self.model_version = None
            self.epoch = 0
            # On 2.1.331 alone: the latest eligible root assistant and the tool-result rows proved to descend from
            # it, each through a member already in the set (SUMMARY_BRANCH_VERSION). Emptied at every break.
            self.span = set()

        def measure(self, row, key, parent):
            """Only a linked root assistant supplies a model. Never cross a new prompt or a previous boundary.

            The strict path is the previous root row, of the same version. On 2.1.331 a tool-result row, or the
            boundary itself, may instead descend from a row of the current span: the latest eligible assistant or a
            tool-result row already proved to descend from it, all of that one version. Nothing else proves a branch."""
            kind, version = row['type'], row.get('version')
            if not (parent == self.model_row and version == self.model_version) and not self.branch(row, parent):
                self.model = None
            if kind == 'assistant':
                message = row.get('message')
                model = message.get('model') if isinstance(message, dict) else None
                self.model = (model if isinstance(model, str) and summary_model(model, version)
                              and not row.get('isCompactSummary') and not row.get('isApiErrorMessage')
                              and isinstance(version, str) and re.fullmatch(r'2\.1\.[0-9]{1,6}', version) else None)
                self.model_version = version
                if self.model is None or (self.model_version, self.model) != (self.history.context or ())[:2]:
                    self.epoch += 1
                self.history.context = (version, self.model, self.epoch) if self.model else None
                self.span = {key} if self.model is not None and version == SUMMARY_BRANCH_VERSION else set()
            elif kind == 'user':
                # Tool results can link the compaction to the assistant. A command can switch the model.
                if not tool_results_only(row):
                    self.model = None
            elif kind == 'system' and row.get('subtype') == 'local_command':
                self.model = None
                self.history.context = None
            if self.model is None:
                self.span = set()
            elif kind == 'user' and version == SUMMARY_BRANCH_VERSION and parent in self.span:
                # A tool-result row whose parent was already a member: a later sibling may descend from it. One reached
                # only through another row on the strict path (a system row, say) is kept but proves no branch.
                self.span.add(key)
            self.model_row = key

        def branch(self, row, parent) -> bool:
            """A 2.1.331 tool-result row, or the boundary, whose parent is already a member of the current span and
            whose version is the span's own. Its parent was proved present before this row's key is kept (take)."""
            return (self.model is not None and self.model_version == SUMMARY_BRANCH_VERSION
                    and row.get('version') == self.model_version and parent is not None and parent in self.span
                    and (row['type'] == 'user' and tool_results_only(row)
                         or row['type'] == 'system' and row.get('subtype') == 'compact_boundary'))

        def work(self, row, *, turn=False):
            self.history.work(row, turn=turn)
            if isinstance(row, claude_record.ProjectedRow):
                # The guarded stream hashed the complete row, including image bytes.
                self.history.frontier[-1] = row.identity
                if turn:
                    self.history.turn = row.identity

        def feed(self, rows):
            for row in rows:
                try:
                    self.take(row)
                except (ValueError, TypeError, KeyError, AttributeError) as error:
                    # Fixed words only: the row's type from the reader's own list and the check that failed. The
                    # shared reader keeps this interpreter with the record, refused, and says its own fixed words;
                    # compactions() below reads these from the same observation.
                    self.refusal = _history_refusal(row, error)
                    raise ValueError(self.refusal) from None

        def take(self, row):
            kind = row.get('type')
            if kind in DATA_FLOW_ROWS or kind == HISTORY_SUPPRESSION or row.get('isSidechain'):
                self.ordinary.interrupt()
            if kind in DATA_FLOW_ROWS:
                # An exact data-flow-records envelope is enough for the count. Its items are not read, so a new
                # item form does not refuse the history. Every other data-flow kind, and a records row whose
                # envelope is not exact, keeps the measured checks.
                if not (_count_data_flow_envelope(row)
                        or data_flow_metadata(row)
                        or self.binding.measured('remote-wake', self.version) == LINKED_VERSION
                        and (_compaction_remote_input(row)
                             or (marked := _marked_bookkeeping(row, Path(record).stem)) is not None
                             and (data_flow_metadata(marked) or _compaction_remote_input(marked)))):
                    raise ValueError('unknown native data-flow metadata')
                session = row['sessionId']
                if not isinstance(session, str) or not session:
                    raise ValueError('native metadata identity missing')
                if (self.history.conversation or self.metadata_session) not in (None, session):
                    raise ValueError('mixed native conversation')
                self.metadata_session = session
                return
            if kind == HISTORY_SUPPRESSION:
                if self.version != LINKED_VERSION or not _history_suppression(row):
                    raise ValueError('unknown history suppression')
                if (self.history.conversation or self.metadata_session) not in (None, row['sessionId']):
                    raise ValueError('mixed native conversation')
                return
            if 'isSidechain' in row and type(row['isSidechain']) is not bool:
                raise ValueError('unknown root history identity')
            if row.get('isSidechain'):
                return
            if kind == 'ai-title' and not ai_title(row):
                raise ValueError('unknown title bookkeeping')
            if self.ordinary.take(0, row):
                if (self.history.conversation or self.metadata_session) not in (None, row['sessionId']):
                    raise ValueError('mixed native conversation')
                return  # bookkeeping: no turn, no compaction
            if self.ordinary.unproved:
                raise ValueError('unknown native history')  # unproved ordinary bookkeeping
            if kind not in (*_Reader.kinds, *INPUT_IGNORED):
                raise ValueError('unknown native history')
            key = row.get('uuid')
            version = row.get('version')
            if key is not None:
                if not isinstance(key, str) or key in self.seen:
                    raise ValueError('duplicate native history identity')
                parent = row.get('logicalParentUuid') or row.get('parentUuid')
                if parent is not None and parent not in self.seen:
                    raise ValueError('missing native parent history')
                if self.history.conversation is None:
                    if (self.bridge is None and kind == 'system'
                            and bridge_status(row, None, self.binding.versions('remote-resume', BRIDGE_VERSIONS))):
                        # 2.1.331 with Remote Control on can write its bridge status before the first prompt, with
                        # no parent; the prompt is then parented to it. Bookkeeping: one, leading, measured.
                        self.bridge, self.bridge_session, self.seen[key] = key, row['sessionId'], None
                        return
                    if (kind != 'user' or prompt_text(row, self.binding) is None or 'parentUuid' not in row
                            or row['parentUuid'] != self.bridge
                            or self.bridge is not None and row.get('sessionId') != self.bridge_session):
                        raise ValueError('native origin missing')
                    self.history.conversation = row['sessionId']
                    self.history.origin = when(row.get('timestamp'))
                    if not isinstance(self.history.conversation, str) or not self.history.conversation:
                        raise ValueError('native identity missing')
                    if self.metadata_session not in (None, self.history.conversation):
                        raise ValueError('mixed native conversation')
                if row.get('sessionId') != self.history.conversation:
                    raise ValueError('mixed native conversation')
                self.seen[key] = parent
                self.measure(row, key, parent)
                if isinstance(version, str) and version:
                    self.version = version
            elif kind in ('user', 'assistant') or row.get('subtype') == 'compact_boundary':
                raise ValueError('native identity missing')
            if kind == 'system' and row.get('subtype') == 'compact_boundary':
                metadata = row.get('compactMetadata')
                if not isinstance(metadata, dict) or metadata.get('trigger') not in ('auto', 'manual'):
                    raise ValueError('unknown compaction boundary')
                if metadata['trigger'] == 'auto':
                    # Judged by the boundary's own version where it carries one: an unreadable one is never read as an
                    # earlier row's. Only a boundary with no version field at all takes the history's.
                    own = row['version'] if 'version' in row else self.version
                    if 'version' in row and not (isinstance(own, str) and own):
                        raise ValueError('unknown automatic compaction boundary (program version)')
                    if self.binding.measured('reactive-compact', own) == '2.1.331':
                        if (check := _auto_boundary_check(row, metadata, binding=self.binding)) is not None:
                            raise ValueError(f'unknown automatic compaction boundary ({check})')
                    elif not _auto_boundary_measured(own):
                        # A later release's automatic boundary was never measured: the count is not guessed.
                        raise ValueError('unknown automatic compaction boundary (program version)')
                tokens = metadata.get('preTokens')
                # The external numeric window belongs to a specific prior observation of this record.
                # Never cache it in a record interpreter or substitute a binding's measured version.
                self.history.sizes.append(Size('claude preTokens', self.model,
                                               tokens if type(tokens) is int and 0 <= tokens <= 2**63 - 1 else None,
                                               version=version if self.model else None, epoch=self.epoch,
                                               external_window=bool(self.model)))
                self.model = None
                self.span = set()  # no branch crosses a boundary
                self.work(row)
            elif kind == 'system' and row.get('subtype') == 'turn_duration':
                ancestor = key
                while ancestor is not None and ancestor != self.native_turn:
                    ancestor = self.seen.get(ancestor)
                self.history.complete = self.native_turn is not None and ancestor == self.native_turn
            elif (kind == 'user' and prompt_text(row, self.binding) is not None
                  and not linked_notice_origin(row, self.binding.versions('watch', DEQUEUE_VERSIONS))):
                # a notice's callback is no typed turn
                self.work(row, turn=True)
                self.native_turn = key
            elif kind == 'queue-operation' and row.get('operation') == 'enqueue':
                self.work(row)
            elif kind == 'assistant':
                for block in row.get('message', {}).get('content', []):
                    if block.get('type') == 'tool_use':
                        self.history.work(dict(row=key, call=block), call=block.get('id'))

    snapshot = created = None

    def parse(path):
        nonlocal snapshot
        snapshot = claude_record.parse(path)
        return snapshot

    def interpreter():
        nonlocal created
        created = Interpret()
        return created

    # The shared reader keeps the refused interpreter with the record (and an append carries it), and says only its
    # own fixed words. Under the same lock, the refusal's row type and check are read from that same observation.
    with json_record._read_lock:
        owner = _BoundOwner(binding) if binding.key else _Reader  # a bound history is kept beside the unbound one
        reading = read(record, interpreter, owner, parse=parse, bound=record_file.bound_of(record, 'claude'))
        if reading.reason and snapshot is not None and snapshot.ends_newline and not snapshot.skipped:
            kept = snapshot.interpreters.get(owner)
            refusal = getattr(kept[0] if kept is not None else created, 'refusal', None)
            if isinstance(refusal, str) and refusal.startswith(HISTORY_REFUSED):
                return replace(reading, reason=refusal)
        if not reading.reason and snapshot is not None:
            # 2.1.351's bookkeeping still waiting at the record's end with nothing to prove it (an unresolved prefix,
            # an older owner after a 2.1.351 end): the history holds, as the receipts and the tools do.
            kept = snapshot.interpreters.get(owner)
            interpreter = kept[0] if kept is not None else created
            ordinary = getattr(interpreter, 'ordinary', None)
            if ordinary is not None and ordinary.held():
                return replace(reading, reason=f'{HISTORY_REFUSED}unknown row: {ORDINARY_UNPROVED}')
        return reading


class _TextlessDequeue:
    """The measured 2.1.317 adjacent queue-operation pair, never a general FIFO guess."""
    def __init__(self):
        self.version = None
        self.previous = None

    def take(self, entry):
        if 'version' in entry:
            self.version = row_version(entry)
        if entry.get('type') != 'queue-operation':
            return entry
        previous = self.previous
        self.previous = entry, self.version
        if (entry.get('operation') != 'dequeue' or 'content' in entry
                or self.version != '2.1.317' or entry.get('isSidechain')):
            return entry
        if previous is None:
            return entry
        earlier, version = previous
        text = earlier.get('content')
        before, after = when(earlier.get('timestamp')), when(entry.get('timestamp'))
        if (version == self.version and earlier.get('operation') == 'enqueue'
                and not earlier.get('isSidechain') and isinstance(text, str)
                and background_notification(text) is not None
                and before is not None and after is not None
                and 0 < (after - before).total_seconds() <= 1):
            return {**entry, 'content': text}
        return entry


# A queued prompt measured once on Claude Code 2.1.331 whose enqueue carries no text: the enqueue in exactly the four
# envelope keys (QUEUE_KEYS), seven bookkeeping rows (last-prompt, custom-title, agent-name, mode, permission-mode,
# session-owner, atis-latch), the same textless dequeue, the compaction's boundary, its data-flow snapshot, its
# summary, eleven restored attachments, an informational system row and a file-history-snapshot, then the prompt
# itself written as the typed person row. The walk binds that enqueue to that row
# (_textless_queue_bindings) and records one consumed input; every other textless enqueue stays the skip it was.
TEXTLESS_QUEUE_VERSION = LINKED_VERSION  # '2.1.331', the one release it was measured on
UNRECORDED_QUEUE_TEXT = 'queued input text not recorded'


def _textless_queue_row(row, operation, session) -> bool:
    """The measured textless queue row: exactly QUEUE_KEYS, OPERATION, the record's own session and a time."""
    return (row.keys() == QUEUE_KEYS and row['type'] == 'queue-operation' and row['operation'] == operation
            and row['sessionId'] == session and when(row['timestamp']) is not None)


def _textless_bookkeeping(row, session) -> bool:
    """A row the input walk already passes over as known non-input metadata (an INPUT_IGNORED kind, a title in its
    measured shape), of the main thread and the record's own session where it names one. A queued_command attachment
    carries queued input and is never bookkeeping here."""
    kind = row.get('type')
    if (kind not in INPUT_IGNORED or row.get('isSidechain') is True or 'agentId' in row
            or ('sessionId' in row and row['sessionId'] != session) or (kind == 'ai-title' and not ai_title(row))):
        return False
    if kind == 'attachment':
        detail = row.get('attachment')
        return isinstance(detail, dict) and isinstance(detail.get('type'), str) and detail['type'] != 'queued_command'
    return True


def _textless_compaction(row, session, part) -> bool:
    """PART of one compaction on the measured release, on the main thread of the record's own session: its
    'boundary' system row or its 'summary' user row."""
    if (row.get('sessionId') != session or row.get('isSidechain') is not False or 'agentId' in row
            or row.get('version') != TEXTLESS_QUEUE_VERSION):
        return False
    if part == 'boundary':
        return row.get('type') == 'system' and row.get('subtype') == 'compact_boundary'
    return row.get('type') == 'user' and row.get('isCompactSummary') is True and row.get('isMeta') is not True


def _textless_data_flow(row, session) -> bool:
    """A data-flow row of the record's own session that the walk reads as metadata (data_flow_metadata: a compaction
    snapshot never restates a Remote Control input as one), never the mixed Remote Control row. It carries no typed
    input; measured between the compaction's boundary and its summary."""
    return (row.get('type') == 'data-flow-records' and row.get('sessionId') == session and data_flow_metadata(row)
            and not mixed_remote_input(row))


def _textless_informational(row, session) -> bool:
    """The program's informational system row on the measured release, on the main thread of the record's own
    session and not meta: no input in the walk (a system row is never one). Measured after the restored attachments."""
    return (row.get('type') == 'system' and row.get('subtype') == 'informational' and row.get('sessionId') == session
            and row.get('isSidechain') is False and row.get('isMeta') is not True and 'agentId' not in row
            and row.get('version') == TEXTLESS_QUEUE_VERSION)


def _textless_answer(rows, at, session, complete) -> bool:
    """The person row at ROWS[AT] answered by its own turn, as measured: reading on over physically next rows, only
    known bookkeeping (_textless_bookkeeping) stands before the first other row, and that row is the root assistant row
    of the record's own session on the measured release, native and complete, whose parent is the person row (both
    natively identified, distinct). Anything else (another typed or person row, an informational or other system row,
    a gap, an assistant row of another session, release, thread or parent) or the record ending first proves
    nothing."""
    line, person = rows[at]
    uuid = person.get('uuid')
    if not native_task_id(uuid):
        return False
    last = line
    for following, row in rows[at + 1:]:
        if following != last + 1:
            return False
        last = following
        if _textless_bookkeeping(row, session):
            continue
        message = row.get('message')
        return (row.get('type') == 'assistant' and row.get('sessionId') == session
                and row.get('isSidechain') is False and 'agentId' not in row
                and row.get('version') == TEXTLESS_QUEUE_VERSION and row.get('parentUuid') == uuid
                and native_task_id(row.get('uuid')) and row['uuid'] != uuid
                and isinstance(message, dict) and message.get('role') == 'assistant' and complete(following))
    return False


def _textless_person(row, session, binding) -> str | None:
    """The typed person row's text: a plain string user row of the record's own session on the measured release, on
    the main thread, not meta, a summary, a tool result, a local command or a notice. Else None."""
    message = row.get('message')
    if (row.get('type') != 'user' or row.get('sessionId') != session or row.get('isSidechain') is not False
            or row.get('version') != TEXTLESS_QUEUE_VERSION
            or row.keys() & {'isMeta', 'isCompactSummary', 'agentId', 'toolUseResult'}
            or row.get('origin', {'kind': 'human'}) != {'kind': 'human'}
            or row.get('turnOrigin', 'human') != 'human'
            or not isinstance(message, dict) or message.get('role') != 'user'
            or not isinstance(message.get('content'), str) or not message['content'].strip()):
        return None
    text = prompt_text(row, binding)
    return text if isinstance(text, str) and text.strip() else None


def _typed_time(row, binding) -> datetime | None:
    """A typed input row's time, as prompt_text reads typed input; None for any other row or one it cannot read."""
    try:
        return when(row.get('timestamp')) if row.get('type') == 'user' and prompt_text(row, binding) else None
    except (TypeError, ValueError, AttributeError, KeyError):
        return None


def _textless_queue_bindings(rows, session, binding, complete) -> dict:
    """{enqueue line: (dequeue line, person line, text, enqueue time, person time)} for each textless enqueue whose
    association with one typed person row the record alone proves. Read from the record's rows; the walk checks again
    that its own queue was empty and that each of these rows reached it as the reading below names it.

    All of it, every row physically next to the one before (no unparsed line between):
      the ENQUEUE: exactly QUEUE_KEYS, operation enqueue, the record's own session, with nothing queued before it (each
      enqueue of the session counted in, each dequeue or remove out, a popAll empties the queue);
      only known bookkeeping (_textless_bookkeeping) up to the DEQUEUE, the very next queue operation: textless, in the
      same measured shape and session;
      then only bookkeeping and one compaction BOUNDARY; then bookkeeping and at most one data-flow metadata row
      (_textless_data_flow) up to its SUMMARY; then bookkeeping (the restored attachments among it) and informational
      system rows (_textless_informational) up to the PERSON row (_textless_person), complete;
      then only bookkeeping up to the person row's own ANSWER (_textless_answer): the root assistant row of the same
      session and release whose parent is the person row, complete. Until that answer is written the binding stands
      unproved and the enqueue stays skipped; a root assistant row of that release is input-relevant
      (_input_relevant), so its append refreshes a cached reading, which then agrees with a fresh one;
      the enqueue's time no later than the dequeue's, and the dequeue's no later than the person row's;
      no other typed input anywhere in the record at the enqueue's or the person row's time.
    Any other row in the span (an assistant row, a tool result, another typed or meta row, any other system row, a
    data-flow row anywhere else or a second one, a queued command, another queue operation, a second boundary or
    summary) proves nothing, and the enqueue stays skipped."""
    found, depth, candidates = {}, 0, []
    for index, (line, row) in enumerate(rows):
        if row.get('type') != 'queue-operation' or row.get('sessionId') != session or row.get('isSidechain'):
            continue
        operation = row.get('operation')
        if operation == 'enqueue':
            if not depth and _textless_queue_row(row, 'enqueue', session):
                candidates.append(index)
            depth += 1
        elif operation in ('dequeue', 'remove'):
            depth = max(depth - 1, 0)
        elif operation == 'popAll':
            depth = 0
    typed = None
    for start in candidates:
        try:
            line, enqueue = rows[start]
            last, phase, dequeue, person, flows = line, 'queued', None, None, 0
            for at, (following, row) in enumerate(rows[start + 1:], start + 1):
                if following != last + 1:
                    break
                last = following
                if _textless_bookkeeping(row, session):
                    continue
                if phase == 'queued' and row.get('type') == 'queue-operation':
                    if _textless_queue_row(row, 'dequeue', session):
                        phase, dequeue = 'dequeued', (following, row)
                        continue
                elif phase == 'dequeued' and _textless_compaction(row, session, 'boundary'):
                    phase = 'compacted'
                    continue
                elif phase == 'compacted' and _textless_compaction(row, session, 'summary'):
                    phase = 'summarized'
                    continue
                elif phase == 'compacted' and not flows and _textless_data_flow(row, session):
                    flows += 1
                    continue
                elif phase == 'summarized' and _textless_informational(row, session):
                    continue
                elif phase == 'summarized':
                    text = _textless_person(row, session, binding)
                    if text is not None and complete(following):
                        person = following, row, text, at
                break
            if person is None or not _textless_answer(rows, person[3], session, complete):
                continue
            queued, taken, written = (when(item.get('timestamp')) for item in (enqueue, dequeue[1], person[1]))
            if written is None or not queued <= taken <= written:
                continue
            if typed is None:  # every typed input's time, read only where a candidate stands
                typed = Counter(_typed_time(row, binding) for _, row in rows)
            if typed[written] != 1 or typed[queued] > (queued == written):
                continue
            found[line] = dequeue[0], person[0], person[2], queued, written
        except (TypeError, ValueError, AttributeError, KeyError):
            continue  # a row it cannot read proves nothing
    return found


def _queue_hold_details(task_queue, bash_relaunch, watch_completion, *, stopped, boundary=None, settled_calls=(),
                        launch_checked=False, also=(), restarts=frozenset(), grouped=()):
    parts = (
        ('stopped notice', (f'carrier-unsettled ({stopped})',) if stopped else ()),
        ('task queue', task_queue.hold_details(also=also)),
        ('Bash relaunch', bash_relaunch.hold_details(boundary, settled_calls, launch_checked=launch_checked,
                                                     restarts=restarts)),
        ('watch completion', watch_completion.hold_details()),
        ('grouped restart', tuple(grouped)),
    )
    return _hold_lines(parts)


def _hold_lines(parts):
    return tuple(f'{name}: {", ".join(causes)}' for name, causes in parts if causes)


class _ClaudeInputs(Inputs):
    def __init__(self):
        super().__init__()
        self.remote_events: dict[int, bool] = {}  # line -> whether the event reports undated person input
        self.queue_holds: tuple[str, ...] = ()
        self.monitor = None  # (launch hold, open callback, evidence, expiry spans, finished child spans, causes)
        self.paired = ()  # watch and human input absorbed together, launch checked by inputs()
        self.restart = ()  # restart watch facts, when only they wait: proved again by inputs(), never by this walk
        self.watch_inventory = None  # the record's inbox-watch calls beside them, for the restart proof's rivals
        self.grouped = ()  # 2.1.351 grouped stops the record completed: proved again by inputs(), never by this walk
        self.grouped_unsettled = False  # a grouped join open or failed: held, under its own cause
        self.ordinary_pending = False  # a later versioned row can judge waiting owner and route rows
        self.ordinary_provisional = False  # even an unversioned append can revoke a complete end
        self.opening = ((), (), ())  # restart-opening candidates, activity and measured-form candidates, proved by
        # restart_opening_verdicts alone

    def unskip(self, line, kind, reason):
        """Withdraw one skip of LINE that a later proof settles (its example too, where one is kept)."""
        if self.skip_counts[kind, reason] <= 0:
            return
        self.skip_counts[kind, reason] -= 1
        if not self.skip_counts[kind, reason]:
            del self.skip_counts[kind, reason]
        example = dict(line=line, kind=kind, reason=reason)
        if example in self.skipped:
            self.skipped.remove(example)

    def diagnostics(self):
        result = super().diagnostics()
        if self.queue_holds:
            result['queue_holds'] = list(self.queue_holds)
        return result


def _input_relevant(row) -> bool:
    """Which appended rows can change the recorded inputs."""
    return ((row.get('type') not in ('assistant', 'system', *INPUT_IGNORED) and not data_flow_metadata(row))
            or row.get('type') == 'derived-from'
            or row.get('type') in ('session-owner', 'api-request')
            or row.get('type') == 'ai-title' and not ai_title(row)
            or (row.get('type') in ('assistant', 'attachment') and row.get('version') == LINKED_VERSION
                and row.get('isSidechain') is False)
            or (row.get('type') == 'attachment' and isinstance(row.get('attachment'), dict)
                and row['attachment'].get('type') == 'queued_command')
            or (row.get('type') == 'system' and row.get('subtype') in ('turn_duration', 'bridge_status',
                                                                  'compact_boundary')
                and row.get('version') == LINKED_VERSION))


def recorded_inputs(record: Path) -> list[Input]:
    return bound_recorded_inputs(record, UNBOUND)


def _receipt_relevance(binding, session, result):
    """The same predicate travels with the result through a projected append and a retained-row cache hit."""
    if result.ordinary_provisional:
        return lambda row: True
    pending = result.ordinary_pending
    if not binding.key and not pending:
        return _input_relevant

    def relevant(row):
        version = row.get('version')
        return (_input_relevant(row)
                or binding.version is not None and version in (binding.version, ORDINARY_358)
                or pending and isinstance(version, str) and row.get('sessionId') == session
                and row.get('isSidechain') is not True)

    return relevant


def bound_recorded_inputs(record: Path, binding) -> list[Input]:
    """Cache each reading under its own binding, including the unbound one. Keep the shared input_reader rules."""
    with json_record._read_lock:
        snapshot = claude_record.parse(record)
        key = (_recorded_inputs, binding.key)
        old = snapshot.inputs.get(key)
        if (old is not None and old[2] == len(snapshot.skipped)
                and not any(old[3](row) for _, row in snapshot.rows[old[1]:])):
            result = old[0]
        else:
            result = _recorded_inputs(record, snapshot, binding)
        if _held(record, snapshot) and snapshot.ends_newline:
            relevant = _receipt_relevance(binding, record.stem, result)
            snapshot.inputs[key] = result, len(snapshot.rows), len(snapshot.skipped), relevant
        result = copy.deepcopy(result)
        last = snapshot.line_count
        if last and not snapshot.ends_newline and not any(line == last for line, _, _ in snapshot.skipped):
            result.skip(last, 'record', 'unterminated final row')
        return result


def _recorded_inputs(record: Path, snapshot, binding=UNBOUND, *, inbox_notes=()) -> list[Input]:
    found, queued = _ClaudeInputs(), []
    dequeue = _TextlessDequeue()
    background = BackgroundBash(record, binding)
    task_queue = TaskNoticeQueue(background)
    task_queue.ledger.launches = claude_record.launch_times(record, snapshot)
    bash_relaunch = BashRelaunchQueue(background)
    grouped = GroupedRestart(background)  # a 2.1.351 restart's grouped stop: its own literal release alone
    ordinary = OrdinaryBookkeeping(record.stem)
    watch_completion = WatchCompletionQueue(background)
    startup = _RemoteControlStartup(record.stem, binding)
    remote_input = _RemoteTypedInput(record.stem, binding)
    opening_input = _RestartOpeningInput(record.stem, binding)  # the record's half; the launch's is read fresh
    measured_opening = _MeasuredRestartOpening(record.stem)  # the measured 2.1.331 form: reasons only, never bound
    scheduled_fire = _ScheduledFire(record.stem)
    remote_line = None
    # The measured textless queued prompt (_textless_queue_bindings): proved from the record's rows, then followed
    # here. TEXTLESS holds the one in flight: [phase, enqueue line, dequeue line, person line, text, enqueued, written].
    # Its enqueue's skip waits until the walk has passed it, and stands unless the person row was bound.
    textless_bindings = _textless_queue_bindings(
        snapshot.rows, record.stem, binding,
        lambda line: snapshot.ends_newline or line != snapshot.line_count)
    textless = None
    for line, row in input_rows(record, _Reader.kinds, _Reader.label, found, parse=lambda _: snapshot):
        complete = snapshot.ends_newline or line != snapshot.line_count
        if not complete:
            ordinary.interrupt()
        if (not complete
                and (bash_relaunch.pending or bash_relaunch.after_link is not None or remote_input.pending
                     or grouped.pending
                     or watch_completion.waiting or task_queue.callback is not None)):
            continue  # a partially appended row cannot finish a join
        kind = row.get('type')
        at = when(row.get('timestamp'))
        scheduled = None
        if complete:
            task_queue.ledger.observe(row, at, line=line)  # every complete row, before any reader takes it
            scheduled = scheduled_fire.take(row, next((item.text for item, phase in queued if phase == 'queued'), None))
        if task_queue.callback is not None:
            task_queue.advance_callback(row, at, complete=complete,
                                        metadata=row.get('sessionId') == record.stem and data_flow_metadata(row)
                                        and kind != 'derived-from')
        if kind == 'derived-from' and complete:
            task_queue.observe_lineage(row)
        remote_disposition = remote_input.take(row, at)
        if remote_disposition == 'event':
            remote_line = line
        elif remote_disposition == 'bound':
            found.remote_events[remote_line] = False
        elif remote_disposition == 'unbound':
            found.skip(remote_line, 'data-flow-records', 'unknown native data-flow metadata')
        if complete:
            opening_input.take(line, row, at)  # candidates only: the walk reads as before
            measured_opening.take(line, row, at)
        queue_empty = not any(phase in ('queued', 'pending') for _, phase in queued)
        if complete and grouped.take(row, at, queue_empty=queue_empty):
            ordinary.interrupt()
            if 'version' in row:
                task_queue.version = row_version(row)
            continue  # the grouped stop's own rows: no input, no ordinary queue operation, no other reader
        private_relaunch = bash_relaunch.take(row, at, queue_empty=queue_empty, line=line if complete else None)
        if private_relaunch:
            ordinary.interrupt()
            grouped.interrupt(at)  # a row the grouped join did not read cannot lie inside it
        if complete and not private_relaunch and ordinary.take(line, row):
            continue  # bookkeeping that bears on no input, turn or receipt; held below unless proved
        if startup.take(row):
            continue
        watch_disposition = watch_completion.take(row, at, queue_empty=queue_empty,
                                                  task_queue_empty=task_queue.pending is None)
        row = dequeue.take(row)
        if private_relaunch or watch_disposition != 'ordinary':
            if private_relaunch and kind == 'data-flow-records':
                found.remote_events[line] = bash_relaunch.undated_remote_input
            if 'version' in row:
                task_queue.version = row_version(row)
            continue
        if kind in DATA_FLOW_ROWS:
            if line not in inbox_notes and remote_disposition != 'event' and not data_flow_metadata(row):
                found.skip(line, kind, MIXED_REMOTE_INPUT if mixed_remote_input(row)
                           else 'unknown native data-flow metadata')
            continue
        private, _ = task_queue.take(row, at, complete=complete, queue_empty=queue_empty)
        if private:
            continue  # the native task queue produces no receipt for a person
        if kind == 'ai-title' and not ai_title(row):
            found.skip(line, 'ai-title', 'unknown title bookkeeping')
            continue
        if row.get('isSidechain'):
            if kind not in (*INPUT_IGNORED, *_Reader.kinds):
                found.skip(line, 'unknown', 'unknown row kind')
            continue
        try:
            stamp = at
            background.observe(row, stamp)
            background.observe_tools(row, stamp)
            if kind in INPUT_IGNORED or line in inbox_notes:
                continue  # known non-input metadata does not establish the program format
            if kind not in _Reader.kinds:
                found.skip(line, 'unknown', 'unknown row kind')
                continue
            if kind == 'user':
                content = row.get('message', {}).get('content')
                if not isinstance(content, (str, list)):
                    raise TypeError
                if isinstance(content, list) and not any(block.get('type') in ('text', 'tool_result') for block in content):
                    found.skip(line, 'user', 'no known prompt text')
                    continue
                if isinstance(content, list) and any(block.get('type') == 'text' and not isinstance(block.get('text'), str) for block in content):
                    raise TypeError
            notice = user_notice(row, binding)
            text = (row['message']['content'] if notice else scheduled if scheduled is not None
                    else prompt_text(row, binding))
            if text is not None and textless is not None:
                if (textless[0] == 'dequeued' and line == textless[3] and not notice and scheduled is None
                        and text == textless[4] and stamp == textless[6] and task_queue.pending is None
                        and task_queue.callback is None
                        and not any(item.text.strip() == text.strip() for item, _ in queued)):
                    # The textless enqueue's own prompt: one consumed input, accepted at the enqueue and taken here,
                    # never also an accepted input of this row.
                    found.append(Input(text, textless[5], 'consumed', stamp))
                    textless = None
                    continue
                found.skip(textless[1], 'queue-operation', UNRECORDED_QUEUE_TEXT)  # other input in its span
                textless = None
            if text is not None:
                matching = next((i for i, (item, _) in enumerate(queued) if item.text.strip() == text.strip()), None)
                if matching is None:
                    if not notice:
                        found.append(_accepted_input(row, text, stamp, binding))
                else:
                    entry, phase = queued[matching]
                    if stamp is not None and (entry.at is None or stamp >= entry.at):
                        queued.pop(matching)
                    else:
                        queued[matching] = entry, 'pending' if phase != 'echo' else phase
                    found.append(Input(entry.text, entry.at, 'consumed', stamp))
            if row.get("type") != "queue-operation":
                continue
            operation = row.get("operation")
            if textless is not None and not (textless[0] == 'enqueued' and line == textless[2]):
                found.skip(textless[1], 'queue-operation', UNRECORDED_QUEUE_TEXT)  # another queue operation
                textless = None
            if operation == 'popAll':
                text = draft_return_text(row)
                matching = draft_return_slot(((item.text, phase) for item, phase in queued), text)
                if matching is None:
                    found.skip(line, 'queue-operation', 'popAll identity unresolved')
                else:
                    entry, _ = queued[matching]
                    # Native popAllEditable returns this item to the composer draft.
                    # Keep acceptance identity for a later real submission; no receipt now.
                    queued[matching] = entry, 'draft'
                continue
            if operation == 'enqueue' and 'content' not in row:
                if (line in textless_bindings and textless is None and queue_empty and remote_disposition is None
                        and task_queue.pending is None and task_queue.callback is None):
                    textless = ['enqueued', line, *textless_bindings[line]]  # its skip waits on the person row
                    continue
                # Measured in Claude Code 2.1.317: activity, but no text identity for a receipt or attribution.
                found.skip(line, 'queue-operation', UNRECORDED_QUEUE_TEXT)
                continue
            if operation == 'dequeue' and 'content' not in row:
                if textless is not None:
                    textless[0] = 'dequeued'  # its own dequeue: any other queue operation ended it above
                # No identity is stated: retain FIFO slots, hold until readable input.
                queued = [(entry, 'pending' if phase == 'queued' else phase) for entry, phase in queued]
                continue
            content = row['content']
            if not isinstance(content, str):
                raise TypeError
            text = unwrap(content)
            if operation not in ('enqueue', 'remove', 'dequeue'):
                found.skip(line, 'queue-operation', 'unknown queue operation')
                queued = [(entry, 'pending' if entry.text.strip() == text.strip() and phase not in ('echo', 'draft') else phase)
                          for entry, phase in queued]
                continue
            matching = next((i for i, (item, phase) in enumerate(queued)
                             if phase not in ('echo', 'draft') and item.text.strip() == text.strip()), None)
            if operation == "enqueue":
                queued.append((Input(text, stamp, "queued"), 'queued'))  # stale/untimed slots still occupy FIFO
            elif operation in ("remove", "dequeue") and matching is not None:
                entry, _ = queued[matching]
                queued[matching] = entry, 'echo'  # a later user echo must retain this original acceptance time
                found.append(Input(entry.text, entry.at, "consumed", stamp))
        except (TypeError, ValueError, AttributeError, KeyError):
            found.skip(line, kind, 'malformed input row')
    if textless is not None:  # its person row never reached the walk as the proof reads it
        found.skip(textless[1], 'queue-operation', UNRECORDED_QUEUE_TEXT)
    found.extend(entry for entry, phase in queued if phase == 'queued')
    if remote_input.pending:
        found.skip(remote_line, 'data-flow-records', 'unknown native data-flow metadata')
    found.opening = (tuple(opening_input.candidates), tuple(opening_input.activity),
                     tuple(measured_opening.candidates))
    recognized = set(ordinary.recognized)
    if ordinary.provisional and snapshot.skipped and snapshot.skipped[-1][0] > line:
        ordinary.interrupt()
    found.ordinary_pending = bool(ordinary.pending)
    found.ordinary_provisional = ordinary.provisional
    for line in ordinary.held():
        # Held either way; a row recognized in a measured 2.1.355 form says so, apart from one out of every form.
        found.skip(line, 'bookkeeping', ORDINARY_RECOGNIZED if line in recognized else ORDINARY_UNPROVED)
    owner_failed = task_queue.monitor_owner_failed()
    other = (bash_relaunch.pending or bash_relaunch.failures or grouped.pending or grouped.failures
             or watch_completion.waiting or watch_completion.unknown)
    monitor_only = not other and not owner_failed and task_queue.monitor_only()
    # Never credited by the record or this cached walk: inputs() proves each completed join at every reading, beside
    # and independently of every other hold, and names the grouped causes there once.
    found.paired = task_queue.paired_spans()
    found.grouped = tuple(grouped.completed)
    found.grouped_unsettled = bool(grouped.pending or grouped.failures)
    if bash_relaunch.restarted:
        if (not other and not owner_failed and not task_queue.stopped
                and (monitor_only or task_queue.pending is None and task_queue.callback is None
                     and not task_queue.unknown)):
            # The record alone never credits a restart watch, nor this cached walk: inputs() proves it again beside
            # the record at every reading, beside and independently of the Monitor and expiry checks below.
            found.restart = bash_relaunch.restart_facts()
            found.watch_inventory = background.watch_inventory()
        else:
            other, monitor_only = True, False  # held with every other cause, as before
    if monitor_only:
        # Settled by the launch evidence beside the record, which this cached reading does not hold: see inputs().
        found.monitor = (UNPROVED_MONITOR_LAUNCH in task_queue.causes, task_queue.callback is not None,
                         tuple(task_queue.monitor_evidence()), *map(tuple, task_queue.expiry_parts()),
                         tuple(task_queue.hold_details()))
    elif (task_queue.pending is not None or task_queue.callback is not None or task_queue.unknown or other
          or owner_failed):
        found.skip(0, 'queue-operation', 'task notification queue unresolved')
        found.queue_holds = _queue_hold_details(task_queue, bash_relaunch, watch_completion,
                                              stopped=len(task_queue.stopped),
                                              also=('monitor-callback-owner-unproved',) if owner_failed else ())
        if _unread_stops(task_queue, snapshot):
            found.queue_holds += (GROUPED_UNREAD,)
    return found


ORDINARY_RECOGNIZED = 'recognized 2.1.355 bookkeeping, held'  # its measured form, with no reading proved neutral to it
ORDINARY_UNPROVED = 'unproved 2.1.351 bookkeeping'  # a route or session-owner row its versioned rows do not prove


@dataclass(frozen=True)
class UnreadStop:
    """Placement of one hold. No aggregate label identifies a task, and no task is settled."""
    close: int
    carrier: int
    aggregate: int
    ended: datetime
    written: datetime
    kills: tuple  # (ordinal, call, task, time), from the individual enqueues alone


def unread_stop(numbered, session, carrier):
    """Read back from a held carrier over consecutive physical rows. Ordinals start at one.
    The checkpoint, queue operations and carrier must all be present. The intervening metadata
    stays with its ordinary readers. This observation confers no bookkeeping or join credit.
    """
    if not session or not 1 <= carrier <= len(numbered):
        return None
    line, row = numbered[carrier - 1]
    if row.get('version') != GROUPED_VERSION or row.get('type') != 'user':
        return None
    try:
        text = stopped_transcript_text(row, session)
        written = dated_row(when(row.get('timestamp')), row)
        if (not text or not aggregate_stopped_text(text) or written is None
                or set(row['message']) != {'role', 'content'} or not native_task_id(row.get('uuid'))
                or row.get('uuid') == row.get('parentUuid')):
            return None
        # Bound the work for a malformed record with repeated transcript rows.
        for close in range(carrier - 1, max(0, carrier - 512), -1):
            number, end = numbered[close - 1]
            if number != line - (carrier - close):
                return None
            if end.get('type') == 'system':
                break
        else:
            return None
        ended = dated_row(when(end.get('timestamp')), end)
        if (ended is None or ended >= written or end.get('subtype') != 'turn_duration'
                or end.get('version') != GROUPED_VERSION or not linked_root(end, session)
                or not native_task_id(end.get('uuid')) or row.get('parentUuid') != end['uuid']):
            return None
        prompt = numbered[close][1]
        if prompt.get('sessionId') != session or not BashRelaunchQueue.last_prompt(prompt, end['uuid']):
            return None
        phase, last, kills, departures = 'cost', ended, [], 0
        calls, tasks, metadata = set(), set(), set()
        for ordinal in range(close + 2, carrier):
            item = numbered[ordinal - 1][1]
            if item.get('sessionId') != session:
                return None
            kind = item.get('type')
            if route_row(item, session) and phase in ('cost', 'between', 'carrier'):
                if phase in metadata:
                    return None
                metadata.add(phase)
                continue
            if phase == 'cost' and cost_checkpoint(item):
                phase = 'kills'
                continue
            if phase == 'between' and kind in ('tools-used', 'derived-from') and kind not in metadata:
                if kind == 'tools-used':
                    tools = item.get('tools')
                    if (item.keys() != {'type', 'sessionId', 'tools'} or not isinstance(tools, list)
                            or 'Bash' not in tools or not all(isinstance(t, str) and t for t in tools)
                            or len(set(tools)) != len(tools)):
                        return None
                elif not data_flow_metadata(item):
                    return None
                metadata.add(kind)
                continue
            at = dated_row(when(item.get('timestamp')), item)
            if kind != 'queue-operation' or at is None or not last <= at <= written:
                return None
            last = at
            if item.get('operation') == 'dequeue' and item.keys() == QUEUE_KEYS:
                if phase in ('kills', 'departures') and departures < len(kills):
                    departures += 1
                    phase = 'between' if departures == len(kills) else 'departures'
                elif phase == 'stop':
                    phase = 'carrier'
                else:
                    return None
            elif item.get('operation') == 'enqueue' and item.keys() == QUEUE_KEYS | {'content'}:
                if phase == 'between' and item['content'] == text:
                    phase, aggregate = 'stop', ordinal
                    continue
                fields = background_notification(item['content'])
                if (phase != 'kills' or at <= ended or not fields or fields[2:] != ('killed', None)
                        or not all(map(native_task_id, fields[:2])) or fields[0] in calls or fields[1] in tasks):
                    return None
                calls.add(fields[0])
                tasks.add(fields[1])
                kills.append((ordinal, *fields[:2], at))
            else:
                return None
        if phase == 'carrier':
            return UnreadStop(close, carrier, aggregate, ended, written, tuple(kills))
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError):
        return None


def _unread_stops(queue, snapshot):
    if not queue.raises or not snapshot.ends_newline or snapshot.skipped or len(snapshot.rows) != queue.ledger.count:
        return ()
    return tuple(stop for cause, slot, ordinal in queue.raises
                 if cause == 'recorded-carrier-unmatched' and slot is not None
                 and (cause, slot) in queue.holds and not queue.discharged(queue.holds[cause, slot])
                 and (stop := unread_stop(snapshot.rows, queue.session, ordinal)) is not None
                 and slot.index == stop.aggregate)


def _grouped_causes(unsettled, completed, proved) -> tuple:
    """The fixed hold causes of a 2.1.351 grouped stop: an unsettled or failed join, or a completed one not proved at
    this reading, is unproved."""
    causes = set()
    if unsettled or any(index not in proved for index in range(len(completed))):
        causes.add(GROUPED_UNPROVED)
    return tuple(sorted(causes))


def inputs(record: Path, binding=UNBOUND) -> list[Input]:
    """The receipts, with any Monitor callback's launch proof read fresh from the saved launch beside the record, and a
    restart opening's own Remote Control input proved against the trusted launch journal (restart_opening_verdicts)."""
    found = bound_recorded_inputs(record, binding) if binding.key else recorded_inputs(record)
    for line in sorted(restart_opening_lines(record, found, binding) if found.opening[0] else ()):
        if found.remote_events.get(line) is None:
            found.unskip(line, 'data-flow-records', 'unknown native data-flow metadata')
            found.remote_events[line] = False  # a restart opening's own input: no input of a person
    pair_held = paired_launch_held(record, binding, found.paired)
    if found.monitor is not None:
        named, active, spans, expired, children, causes = found.monitor
        scope = monitor_launch_scope(record) if spans or expired else None
        # As the state's own expiry check: 2.1.358's settled finished child spans under their bound scope alone.
        child_scope = child_launch_scope(record, binding) if children else None
        expired_held = launch_window_held(expired, scope) or launch_window_held(children, child_scope) or pair_held
        held = launch_window_held(spans, scope)
        if expired_held:  # a discharged hold whose enqueue and end are not in one launch
            found.skip(0, 'queue-operation', 'task notification queue unresolved')
        elif named or held:
            found.skip(0, 'queue-operation', UNPROVED_MONITOR_LAUNCH)
        elif active:
            found.skip(0, 'queue-operation', 'task notification queue unresolved')
        if expired_held or named or held or active:
            also = {*causes, *((UNPROVED_MONITOR_LAUNCH,) if held else ()),
                    *(('consumption-launch-unproved',) if expired_held else ())}
            found.queue_holds = _hold_lines((('task queue', sorted(also)),))
    elif pair_held:  # the record already holds another cause
        found.queue_holds = (*found.queue_holds, 'task queue: consumption-launch-unproved')
    if found.grouped or found.grouped_unsettled:  # independent of every check above: proved again at each reading
        proved = grouped_restarts_proved(record, found.grouped, binding) if found.grouped else frozenset()
        causes = _grouped_causes(found.grouped_unsettled, found.grouped, proved)
        if causes:
            if not found.skip_counts['queue-operation', 'task notification queue unresolved']:
                found.skip(0, 'queue-operation', 'task notification queue unresolved')
            found.queue_holds = (*found.queue_holds, *_hold_lines((('grouped restart', causes),)))
    if found.restart:  # independent of the Monitor and expiry checks above: either holds, and both holds stand
        proved = restart_watches_proved(record, found.restart, binding, inventory=found.watch_inventory)
        held = sorted({'restart-watch unproved' for fact in found.restart if fact.call not in proved})
        if held:
            if not found.queue_holds:
                found.skip(0, 'queue-operation', 'task notification queue unresolved')
            found.queue_holds = (*found.queue_holds, *_hold_lines((('Bash relaunch', held),)))
    return found


def grouped_restarts_proved(record: Path, facts, binding=UNBOUND) -> frozenset:
    """The grouped stops of FACTS proved against the joined launch, only where two reads of it agree around the proof
    (claude_watch.grouped_restarts). The joined launch is read as the reading's background tasks are (its
    'background-stop' gate, which admits the release they were read on); the stop's own gate stays its literal
    release (claude_background.GROUPED_RESTART_VERSIONS), whatever a binding admits."""
    def joined():
        return (claude_watch.joined_launches(record, binding, 'background-stop') if binding.key
                else claude_watch.joined_launches(record))
    scope = joined() if facts else None
    if scope is None:
        return frozenset()
    proved = claude_watch.grouped_restarts(record, facts, *scope)
    return proved if joined() == scope else frozenset()


def restart_watches_proved(record: Path, facts, binding=UNBOUND, *, inventory=None) -> set:
    """The restart watches of FACTS proved against the joined launch, only where two reads of it agree around the
    proof (claude_watch.restart_watches), read as the reader's own state() reads it. INVENTORY is the record's
    inbox-watch calls (BackgroundBash.watch_inventory): none proves nothing."""
    def joined():
        return (claude_watch.joined_launches(record, binding, 'bash-restart') if binding.key
                else claude_watch.joined_launches(record))
    scope = joined() if facts else None
    if scope is None:
        return set()
    proved = claude_watch.restart_watches(record, facts, *scope, inventory=inventory)
    return proved if joined() == scope else set()


def monitor_launch_scope(record: Path):
    """The joined launch and history, only where two reads agree."""
    scope = claude_watch.joined_launches(record)
    return scope if scope is not None and claude_watch.joined_launches(record) == scope else None


def paired_launch_held(record: Path, binding, pairs):
    """Only these watch pairs use their own release's watch gate. The launch must still agree on rereading.
    Other consumers of an identical interval keep every independent launch check."""
    if not pairs:
        return False
    scope = claude_watch.joined_launches(record, binding, 'watch')
    return (scope is None or any(scope[0].get('version') != version or not launch_window_owns(span, scope)
                                 for version, span in pairs)
            or claude_watch.joined_launches(record, binding, 'watch') != scope)


def child_launch_scope(record: Path, binding):
    """The joined launch and history for 2.1.358's settled finished child notices alone: read under the very binding
    that admits that release for both the child and the watch gates (claude_background.queued_finished_call), so that
    the release's own launch counts, and only that release's: the joined launch must be of the binding's very version,
    and two reads must agree. None for any other binding or launch."""
    version = binding.version
    if (version not in FINISHED_QUEUE_VERSIONS or not binding.admits('child', version)
            or not binding.admits('watch', version)):
        return None
    scope = claude_watch.joined_launches(record, binding, 'child')
    return (scope if scope is not None and scope[0].get('version') == version
            and claude_watch.joined_launches(record, binding, 'child') == scope else None)


# The program's own notices, as measured in Claude Code 2.1.317 records. A background task's end is
# written as a user row whose origin kind is "task-notification", as a queued command in that mode,
# or as queue content beginning with the notification tag. Nothing else is declared a notice.
NOTICE_ORIGINS = frozenset({'task-notification'})
NOTICE_TAG = '<task-notification>'


def _notice_text(text: str) -> bool:
    return text.lstrip().startswith(NOTICE_TAG)


def _row_text(content) -> str | None:
    """A user row's whole text, or None where it holds something other than text blocks."""
    if isinstance(content, str):
        return unwrap(content)
    if isinstance(content, list) and content and all(isinstance(block, dict) and block.get('type') == 'text'
                                                     and isinstance(block.get('text'), str) for block in content):
        return unwrap('\n'.join(block['text'] for block in content))
    return None


def person_inputs(record: Path, excluded: tuple[str, ...], binding=UNBOUND, *, snapshot=None) -> list[datetime]:
    """When the person typed, from the record alone, oldest first.

    Every input row counts as the person's but the program's declared notices, a compaction summary
    and a line in ``excluded`` (compared whole, so only exactly that text is left out). An input row
    the reader cannot classify or date raises ValueError: the caller reads the quiet time as unknown.
    A queued input counts both when it was typed and when it was taken in, so the later time wins:
    an unrecognized row can only make the person seem more recent, never quieter. An enqueue without
    a content key records activity at its own time, but cannot identify excluded text or a receipt.
    The person's input from Remote Control, in its measured 2.1.331 form, counts at the time of the queued
    row written right after it, or of the typed root the receipt reader joins it to; a compaction snapshot that
    restates only inputs counted so, or a plain row repeating one, is no new input. A data-flow row whose only
    unmeasured items are the two measured bookkeeping items marked no_message (_without_no_message) is bookkeeping,
    and so is a compaction snapshot restating only marked Read events already read so (_marked_read_restated).
    Any other form of such a row, or one whose queued row is not (yet) written right after it, leaves the time
    unknown, in the words it had before.
    """
    class Evidence:
        def __init__(self):
            self.problems = []

        def skip(self, line, kind, reason):
            self.problems.append(reason)

    evidence = Evidence()
    if snapshot is None:
        snapshot = claude_record.parse(record)
    rows = input_rows(record, _Reader.kinds, _Reader.label, evidence, parse=lambda _: snapshot)
    if evidence.problems:
        raise ValueError('record has unreadable rows')
    found = []
    session = Path(record).stem
    version = None  # the versionless data-flow rows inherit the record's last explicit root version
    startup = _RemoteControlStartup(session, binding)
    remote_events = None
    undated_remote = False
    phone = flow_row = None  # (line, event id) of a Remote Control input waiting for its queued row, and its row
    counted = set()  # the Remote Control inputs counted at their time in this record
    read_marks = set()  # the marked Read events read alone in a plain row of this record, as bookkeeping
    phone_bounds = None  # each measured mixed row's (bound, event id) (_phone_bounds), read once, when one is met
    phone_counted = set()  # their event ids: restated by a later compaction snapshot alone, never another repeat rule

    def person(row, text):
        if text is not None and text.strip() in excluded:
            return
        stamp = when(row.get('timestamp'))
        if stamp is None:
            raise ValueError('an input row has no time')
        found.append(stamp)

    for line, row in rows:
        if phone is not None:
            # The person's own input from Remote Control, at the time of the queued row written right after it,
            # whatever its text: it is never a notice or the ship's waking line.
            stamp = _remote_input_enqueue(row, session) if line == phone[0] + 1 else None
            if stamp is None:
                raise UnknownDataFlow.of(flow_row)
            found.append(stamp)
            counted.add(phone[1])
            phone = None
        if linked_root(row, session) and isinstance(row.get('version'), str) and row['version']:
            version = row['version']
        if startup.take(row):
            continue
        kind = row.get('type')
        if kind in DATA_FLOW_ROWS and not data_flow_metadata(row):
            if remote_events is None:
                # Use the receipt reader's exact same row and task joins on this observation.
                walk = _recorded_inputs(record, snapshot, binding)
                remote_events = walk.remote_events
                for opened in restart_opening_lines(record, walk, binding) if walk.opening[0] else ():
                    remote_events.setdefault(opened, False)  # a restart opening's own input: no input of a person
            if line not in remote_events:
                if binding.measured('remote-wake', version) == LINKED_VERSION:
                    event = _remote_input_event(row, session)
                    if event in counted:
                        continue  # a repeat of an input already dated in this record: no new input
                    if event is not None:
                        phone, flow_row = (line, event), row
                        continue
                    if _remote_input_restated(row, session, counted):
                        continue
                    if phone_counted and version == PHONE_INPUT_VERSION and _phone_input_restated(row, session,
                                                                                                 phone_counted):
                        continue  # a compaction snapshot restating one measured mixed row's input, already dated
                    flagged = _marked_bookkeeping(row, session)
                    if flagged is not None and (data_flow_metadata(flagged)
                                                or _remote_input_restated(flagged, session, counted)):
                        read_marks.update(_marked_reads(row, flagged))
                        continue  # measured bookkeeping, marked no_message: no input
                    if _marked_read_restated(row, session, read_marks, counted):
                        continue  # a snapshot restating marked Reads already read: no new input
                if mixed_remote_input(row):
                    if phone_bounds is None:
                        phone_bounds = _phone_bounds(rows, session)
                    if line in phone_bounds and version == PHONE_INPUT_VERSION:
                        bound, event = phone_bounds[line]
                        found.append(bound)  # the latest it can have come: never later quiet
                        phone_counted.add(event)
                        continue
                    raise ValueError(MIXED_REMOTE_INPUT)
                raise UnknownDataFlow.of(row)
            undated_remote |= remote_events[line]
            if not remote_events[line] and (event := _remote_input_event(row, session)) is not None:
                # Bound by the receipt reader's join to its typed root, which is read as before (an excluded line
                # stays excluded): a later restatement of the same event is no new input.
                counted.add(event)
            continue
        if 'isSidechain' in row and type(row['isSidechain']) is not bool:
            raise ValueError('an input row has an unknown history identity')
        if row.get('isSidechain'):
            continue
        if kind == 'ai-title' and not ai_title(row):
            raise ValueError('unknown title bookkeeping')
        if kind == 'user':
            message = row.get('message')
            if not isinstance(message, dict):
                raise ValueError('an input row is malformed')
            content = message.get('content')
            if isinstance(content, list) and any(isinstance(block, dict) and block.get('type') == 'tool_result'
                                                 for block in content):
                continue  # a tool's result, not an input
            if row.get('isCompactSummary') is True or _meta_user_text(row, binding):
                continue
            origin = row.get('origin')
            if isinstance(origin, dict) and origin.get('kind') in NOTICE_ORIGINS:
                continue
            person(row, _row_text(content))
        elif kind == 'queue-operation' and row.get('operation') == 'enqueue':
            if 'content' not in row:
                person(row, None)  # absent text is activity, never a guessed notice or excluded waking line
                continue
            content = row['content']
            if not isinstance(content, str):
                raise ValueError('a queued input is malformed')
            if not _notice_text(content):
                person(row, unwrap(content))
        elif kind == 'attachment':
            attachment = row.get('attachment')
            if not isinstance(attachment, dict) or attachment.get('type') != 'queued_command':
                continue  # context the program attaches, not an input
            origin = attachment.get('origin')
            if (attachment.get('commandMode') == 'task-notification'
                    or isinstance(origin, dict) and origin.get('kind') in NOTICE_ORIGINS):
                continue
            prompt = attachment.get('prompt')
            text = unwrap(prompt) if isinstance(prompt, str) else None
            if text is not None and _notice_text(text):
                continue
            stamp = when(attachment.get('timestamp')) or when(row.get('timestamp'))
            if text is not None and text.strip() in excluded:
                continue
            if stamp is None:
                raise ValueError('an input row has no time')
            found.append(stamp)
    if phone is not None:
        raise UnknownDataFlow.of(flow_row)  # its queued row is not written yet: unknown as before
    if undated_remote:
        # The bridge status supplies only a lower bound. Later row position supplies no upper bound.
        raise ValueError('an input row has no time')
    return sorted(found)


DEFAULT_CACHE_SECONDS = 3600  # only when the lifetime split is absent


@dataclass(frozen=True)
class _ClaudeTurn(Turn):
    # A dataclass field survives replace() during completion checks and launch pricing.
    _claude_idle_rewrite: int | None = field(default=None, repr=False)
    # The turn a proved 2.1.331 memory-pressure kill opened on its single measured chain
    # (TaskNoticeQueue.reaped_carrier), with no other input joined to it: the program's own completed notice, never
    # the person's (completed_notice_turn).
    _claude_terminal_notice: bool = field(default=False, repr=False)


def _cache_time(value):
    """Elapsed time needs an explicit offset on both clocks."""
    if isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return None
        if at.tzinfo is not None:
            return at
    return None


@dataclass(frozen=True)
class _CacheCall:
    ended: datetime
    read: int
    write: int
    lifetime: int

    @classmethod
    def measured(cls, started, ended, usage):
        if started is None or ended is None or ended < started or not isinstance(usage, dict):
            return None
        read, write = usage.get('cache_read_input_tokens'), usage.get('cache_creation_input_tokens')
        if not _count(read) or not _count(write):
            return None
        if 'cache_creation' not in usage:
            return cls(ended, read, write, DEFAULT_CACHE_SECONDS)
        split = usage['cache_creation']
        if not isinstance(split, dict) or len(split) != 2:
            return None
        short, long = split.get('ephemeral_5m_input_tokens'), split.get('ephemeral_1h_input_tokens')
        if not _count(short) or not _count(long) or short + long != write or not write:
            return None
        # A mixed write cannot be presumed expired while either bucket might remain.
        return cls(ended, read, write, 3600 if long else 300)


class _CacheCalls:
    """Track the preceding main request and its last streamed block in this conversation."""

    def __init__(self, session):
        self.session = session
        self.requests = set()
        self.responses = set()
        self.reset()

    def reset(self):
        self.previous = None
        self.request = self.started = self.response = None

    def observe(self, row):
        kind = row.get('type')
        if (kind in ('derived-from', 'compact_boundary') or row.get('isCompactSummary')
                or row.get('subtype') in ('compact_boundary', 'microcompact_boundary', 'clear')
                or row.get('sessionId', self.session) != self.session
                or row.get('session_id', self.session) != self.session):
            self.reset()
            return
        if kind != 'api-request':
            return
        if row.get('querySource') != 'repl_main_thread':
            if not row.get('querySource'):
                self.reset()
            return
        if self.request is not None and self.response is None:
            self.reset()  # a request without a response breaks adjacency
        key = row.get('id')
        if (row.get('sessionId') != self.session or not native_task_id(key)
                or key in self.requests or row.get('isSidechain')):
            self.reset()
            return
        self.requests.add(key)
        self.request, self.response = key, None
        self.started = _cache_time(row.get('timestamp'))

    def reject(self, turn, key):
        amounts = turn.get('idle_writes', {})
        if self.response is not None:
            amounts.pop(self.response[0], None)
        amounts.pop(key, None)
        self.reset()

    def block(self, row, message, turn, seen):
        key, wire = message.get('id'), row.get('requestId')
        call = _CacheCall.measured(self.started, _cache_time(row.get('timestamp')), message.get('usage'))
        if (call is None or self.request is None or row.get('requestRef') != self.request
                or row.get('sessionId') != self.session or row.get('isSidechain') is not False
                or not native_task_id(key) or not native_task_id(wire)
                or message.get('role') != 'assistant' or row.get('error') is not None):
            self.reject(turn, key)
            return
        prior = self.previous
        if self.response is not None:
            # Repeated blocks extend the preceding end without counting the message twice.
            if (self.response != (key, wire) or prior is None or call.ended < prior.ended
                    or replace(prior, ended=call.ended) != call):
                self.reject(turn, key)
            else:
                self.previous = call
            return
        if key in seen or wire in self.responses:
            self.reject(turn, key)
            return
        self.responses.add(wire)
        self.response = key, wire
        if prior is not None:
            gap = self.started - prior.ended
            if gap <= timedelta(0):
                self.reset()
                return
            rewrite = 0
            if gap > timedelta(seconds=prior.lifetime):
                rewrite = min(call.write, max(0, prior.read + prior.write - call.read))
            turn.setdefault('idle_writes', {})[key] = rewrite
        self.previous = call


def usage_tokens(usage: dict) -> Tokens:
    return Tokens.from_usage(usage, ("cache_read_input_tokens", "input_tokens", "cache_creation_input_tokens", "output_tokens"))


QUEUE_COMPLETION_VERSIONS = frozenset({'2.1.317'})  # crew enqueue/receipt/turn_duration measurements
HOLD_VERSIONS = frozenset({'2.1.317', TYPED_PASTE_VERSION})  # where the queue's rows were measured (QueueHold)

# The 2.1.331 interactive finalizer omits turn_duration on simple terminal API failures.
TERMINAL_ERROR_VERSION = '2.1.331'
# A root API error on a version whose terminal forms were never measured holds its open turn by this name.
API_ERROR_UNMEASURED = 'api error form unmeasured'
# The refusal witness links the assistant back to the root through these context attachments.
USAGE_REFUSAL_ATTACHMENTS = (
    'environment', 'model', 'deferred_tools_delta', 'agent_listing_delta', 'skill_listing',
    'session_context', 'date', 'remote_session_change', 'prompt_snapshot',
)
# As measured on 2.1.331: a typed prompt's first request is parented by these context attachments, in this order, each
# the parent of the next. A provider error whose parent is the last is that request's failure.
TYPED_REQUEST_ATTACHMENTS = ('session_context', 'date', 'credential_org', 'prompt_snapshot')


SYNTHETIC_MODEL = '<synthetic>'


RESUME_PLACEHOLDER = 'No response requested.'
UNREACHED = 'The provider could not be reached.'  # the failed turn's own words for the unreached form


def _synthetic_model(entry: dict, message: dict) -> bool:
    """The program's own placeholder reply, which names no model that ran, in its two measured forms: the API error
    envelope (2.1.317, 2.1.330) and the 2.1.331 resume placeholder (not an error, made by the program, its fixed
    text). Each is a stop-sequence reply with no output tokens."""
    usage, content = message.get('usage'), message.get('content')
    if not (message.get('model') == SYNTHETIC_MODEL and message.get('role') == 'assistant'
            and message.get('stop_reason') == 'stop_sequence' and isinstance(usage, dict)
            and type(usage.get('output_tokens')) is int and usage['output_tokens'] == 0
            and isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get('type') == 'text' and isinstance(content[0].get('text'), str)):
        return False
    if entry.get('isApiErrorMessage') is True:
        return True
    return (entry.get('version') == LINKED_VERSION and entry.get('isApiErrorMessage') is False
            and entry.get('madeBy') == 'other' and content[0]['text'] == RESUME_PLACEHOLDER)


ERROR_GATES = {529: 'terminal-overload', 429: 'usage-refusal'}  # each measured terminal error, by its status


def _error_version(entry: dict, binding=UNBOUND):
    """A terminal error row's version as its gate reads it: the admitted one only for that status's own gate."""
    gate = ERROR_GATES.get(entry.get('apiErrorStatus'))
    return binding.measured(gate, entry.get('version')) if gate is not None else entry.get('version')


def _terminal_api_error(entry: dict, message: dict, binding=UNBOUND) -> bool:
    return _error_version(entry, binding) == TERMINAL_ERROR_VERSION and terminal_api_error_shape(entry, message)


def terminal_api_error_shape(entry: dict, message: dict) -> bool:
    """The native synthetic envelope of a failed response with no tool call."""
    return type(entry.get('apiErrorStatus')) is int and _failed_request_shape(entry, message)


def _failed_request_shape(entry: dict, message: dict) -> bool:
    return (entry.get('failedResponseHadNoToolCall') is True
            and all(entry.get(key, False) is False for key in
                    ('truncatedAfterOutput', 'streamWatchdogGaveUp'))
            and entry.get('streamCutCause') is None
            and _error_envelope(entry, message))


def _unreached_request_shape(entry: dict, message: dict) -> bool:
    """2.1.331's failed request when its retries end with no response at all, measured on 26 Dec: the failed-request
    envelope naming a connection failure, with no status, no stream fields and no limit parameters."""
    return (entry.get('apiError') == 'connection_failed' and entry.get('failedResponseHadNoToolCall') is True
            and not entry.keys() & {'apiErrorStatus', 'truncatedAfterOutput', 'streamCutCause', 'streamWatchdogGaveUp',
                                    'apiErrorParams'}
            and _failed_request_shape(entry, message))


def _error_envelope(entry: dict, message: dict) -> bool:
    content = message.get('content')
    return (entry.get('isSidechain') is False and entry.get('isApiErrorMessage') is True
            and all(entry.get(key, False) is False for key in ('isMeta', 'isVirtual', 'apiErrorIsTransient'))
            and message.get('model') == SYNTHETIC_MODEL and message.get('role') == 'assistant'
            and message.get('type') == 'message'
            and message.get('stop_reason') == 'stop_sequence' and message.get('stop_sequence') == ''
            and isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get('type') == 'text'
            and isinstance(content[0].get('text'), str) and bool(content[0]['text'].strip()))


def _overload_error(entry: dict) -> bool:
    return (entry.get('apiErrorStatus') == 529 and entry.get('error') == 'server_error'
            and entry.get('apiError') is None)


def _usage_limit_refusal(entry: dict, chain: list[str]) -> bool:
    uuid = entry.get('uuid')
    if (entry['apiErrorStatus'] != 429 or not chain or entry.get('parentUuid') != chain[-1]
            or not isinstance(uuid, str) or not uuid or uuid in chain):
        return False
    info = rejected_limit_info(entry)
    if info is None:
        return False
    window = info.get('rateLimitType')
    return (isinstance(window, str) and window in REFUSED_WINDOWS and type(info.get('resetsAt')) is int
            and info.get('isUsingOverage') is False and info.get('dailyCapPaused', False) is False)


def usage_refusal_attachment_shape(entry: dict, chain: list[str]) -> bool:
    uuid, attachment = entry.get('uuid'), entry.get('attachment')
    return (len(chain) <= len(USAGE_REFUSAL_ATTACHMENTS) and entry.get('isSidechain') is False
            and entry.get('isMeta', False) is False and entry.get('isVirtual', False) is False
            and entry.get('parentUuid') == chain[-1] and isinstance(uuid, str) and uuid and uuid not in chain
            and isinstance(attachment, dict) and attachment.get('type') in USAGE_REFUSAL_ATTACHMENTS)


# -- queued input whose text is not recorded ------------------------------------------------------------------------
# Claude Code can write an enqueue row with no text: 2.1.317 for some input ("activity, no text identity"), and
# 2.1.331 for every background-task notice, whose text comes only with its own row after a textless dequeue. Such an
# item can never be matched by text. A textless dequeue names no input either, so the reader once matched the two as
# empty strings, removed the item and read an empty queue while typed input might still wait in the running program;
# a restart or a fresh start would then end the program and lose it. The hold (QueueHold), the captain's
# conservative rule:
# - It counts from the last point the record proved the queue empty. When an unrecorded item arrives, it opens with
#   every item enqueued since then as its items and every departure since then as its departures; every item
#   enqueued until it closes joins it.
# - Each dequeue row counts as one departure, named or not; a remove only in the exact measured absorbed form, once
#   per pair of ids. Nothing leaves it by matching text, a user row, an echo or a turn's end, with one measured
#   exception: a textless dequeue whose very next row is a background notice's own row (2.1.331) was that notice
#   leaving, so one textless item and that departure leave together; where nothing is then left, the queue is
#   proved empty.
# - It closes only when its departures equal its items and a completed turn of the same session, one the reader
#   proves completed and timed and that did not fail, a notice's turn included, opened after the last departure and
#   ended; and only where the ship's launches of the record show none joined while it waited. An open, interrupted,
#   failed, limited or refused turn never closes it.
# - Anything it cannot account for keeps it held for the rest of the record: more departures than items, any other
#   remove, a popAll, a row of another session or version, a compaction, an unmeasured version, or a launch joined
#   while it waited. No person or seat releases it by hand.
# While it is open the reader's queue keeps the unrecorded item (UNRECORDED), so every check that holds for queued
# input holds for it, an explicit restart or fresh start included. With no unrecorded item the reading is unchanged.
UNRECORDED = '(queued input whose text is not recorded)'
ABSORBED = 'absorbed_mid_turn'
ABSORBED_VERSION = '2.1.331'  # the absorbed remove was measured on this version alone
REMOVE_KEYS = frozenset({'type', 'operation', 'sessionId', 'timestamp', 'content', 'reason', 'commandUuid',
                         'deliveryId'})
UNRECORDED_HOLD = 'unrecorded queued input; no restart, fresh start or move until it is taken'  # the desk's words
UNRECORDED_DETAIL = ('queued input whose text the record does not hold waits in the program; it is taken only when the '
                     'record shows every queued item taken and a completed turn after them')


def settled_carriers(state, settled):
    """STATE without the queued items that are a settled notice's own carriers (claude_restart): a queued text that is
    the task notice of one of SETTLED's (call, task), 'stopped' with the resume note or 'killed' without a note, is that
    notice and not queued input, and leaves the queue reading with it. Every other item stays: real input, a notice of
    another task, one the proof did not settle, and queued input whose text is not recorded."""
    from .claude_background import RESUME_NOTES
    pairs = {(call, task) for _, call, task in settled}

    def carrier(text):
        fields = background_notification(text) if isinstance(text, str) and text != UNRECORDED else None
        return (fields is not None and tuple(fields[:2]) in pairs
                and (fields[2] == 'stopped' and fields[3] in RESUME_NOTES
                     or fields[2] == 'killed' and fields[3] is None))

    queued = tuple(text for text in (state.queued or ()) if not carrier(text))
    return replace(state, queued=queued) if state.queued is not None and queued != tuple(state.queued) else state


@dataclass
class QueueHold:
    items: int
    departures: int
    session: str | None
    version: str | None
    opened_at: datetime | None
    unrecorded: int = 1
    last_departure_at: datetime | None = None
    stuck: str | None = None  # why it can no longer close in this record
    partial: bool = False  # the record ends in a row still being written: this reading cannot close it
    removals: set = field(default_factory=set)

    def stick(self, why: str) -> None:
        self.stuck = self.stuck or why

    def depart(self, at: datetime | None) -> None:
        self.departures += 1
        self.last_departure_at = at
        if self.departures > self.items:
            self.stick('more departures than items')
        if at is None or at.tzinfo is None:
            self.stick('a departure without a time')

    def watch(self, entry: dict, *, measured) -> None:
        """Every complete row of the record while the hold is open: what would make it unaccountable."""
        session, version = entry.get('sessionId'), entry.get('version')
        if session is not None and session != self.session:
            self.stick('a row of another session')
        if version is not None and version != self.version:
            self.stick('a row of another version')
        if version is not None and not literal(version, measured):
            self.stick('a version the queue was not measured on')
        if entry.get('type') == 'system' and entry.get('subtype') == 'compact_boundary':
            self.stick('a compaction')

    def exact_removal(self, entry: dict, *, native_id, version, queued) -> bool:
        """The absorbed remove exactly as measured on 2.1.331, counted once per pair of ids: its keys, its reason, its
        session (the hold's), its time, both ids, and its text that of an item the reading holds queued now."""
        command, delivery = entry.get('commandUuid'), entry.get('deliveryId')
        at, content = when(entry.get('timestamp')), entry.get('content')
        exact = (version == ABSORBED_VERSION and set(entry) == REMOVE_KEYS and entry.get('reason') == ABSORBED
                 and entry.get('sessionId') == self.session and at is not None and at.tzinfo is not None
                 and isinstance(content, str) and bool(content.strip())
                 and any(item is not UNRECORDED and item == unwrap(content) for item in queued)
                 and native_id(command) and native_id(delivery) and command != delivery
                 and (command, delivery) not in self.removals)
        if exact:
            self.removals.add((command, delivery))
        return exact

    def notice_carrier(self, entry: dict, dequeue: dict) -> bool:
        """Whether this row, the very next after a textless dequeue, is a notice's own row taking it (2.1.331's
        measured form: a user row of the same session whose origin is a task notification). Only a textless item can
        be the notice's, and only while one is held.

        ASSUMPTION A4, read here and nowhere else: a notice's own row follows only its own dequeue, so this dequeue
        took the notice and not an item waiting ahead of it. Nothing measured shows otherwise; a native case that
        broke it would let one typed item leave the hold with the notice. Any row between the dequeue and the notice's
        row breaks the adjacency, and the notice then takes nothing out."""
        origin, message = entry.get('origin'), entry.get('message')
        return (self.unrecorded > 0 and self.stuck is None and entry.get('type') == 'user'
                and entry.get('sessionId') == self.session == dequeue.get('sessionId')
                and isinstance(origin, dict) and origin.get('kind') == 'task-notification'
                and isinstance(message, dict) and message.get('role') == 'user'
                and isinstance(message.get('content'), str) and '<task-notification>' in message['content'])

    def settles(self, turn, *, opened_departures, session) -> bool:
        """Whether this ended turn closes the hold: every item has departed, and the turn is a normal completed one of
        the same session that opened after the last departure, in the file and in time."""
        return (self.stuck is None and not self.partial and self.departures == self.items
                and opened_departures == self.departures and session == self.session
                and turn is not None and turn.timed and turn.successful is not False and turn.failure is None
                and turn.started is not None and turn.started.tzinfo is not None
                and self.last_departure_at is not None and turn.started >= self.last_departure_at)


@dataclass(frozen=True)
class _QueueSlot:
    text: str
    phase: str
    at: datetime | None
    session: str | None
    known: bool
    uncertain: bool = False
    enqueue: object = field(default=None, compare=False)  # the ledger's QueueSlot of this very enqueue row, if any


_COMPACT_COMMAND = '/compact'
_COMPACT_COMMAND_ROW = re.compile(
    r'<command-name>/compact</command-name>\s*<command-message>compact</command-message>\s*'
    r'<command-args></command-args>')
_SLASH_COMMAND = re.compile(r'/[\w:-]+(?:\s[^\r\n]*)?')


@dataclass
class _QueuedCompaction:
    slot: _QueueSlot
    others: frozenset[int]  # identities of other slots made pending by this same departure
    at: datetime
    version: str
    command_at: datetime | None = None
    boundary_at: datetime | None = None


def queued_notice(entry: dict) -> str | None:
    """The measured queued_command notice receipt; no execution or input receipt is inferred."""
    attachment = entry.get('attachment')
    at = when(attachment.get('timestamp')) if isinstance(attachment, dict) else None
    if (entry.get('type') != 'attachment' or not literal(entry.get('version'), QUEUE_COMPLETION_VERSIONS)
            or entry.get('isSidechain') is not False
            or not isinstance(attachment, dict) or attachment.get('type') != 'queued_command'
            or set(attachment) != {'type', 'commandMode', 'origin', 'prompt', 'runId',
                                   'source_uuid', 'delivery_id', 'timestamp'}
            or attachment.get('commandMode') != 'task-notification'
            or attachment.get('origin') != {'kind': 'task-notification', 'producer': 'session-task'}
            or not all(isinstance(attachment.get(key), str) and attachment[key]
                       for key in ('runId', 'source_uuid', 'delivery_id'))
            or at is None or at.tzinfo is None):
        return None
    text = attachment.get('prompt')
    fields = background_notification(text)
    return text if fields is not None and fields[2] in ('completed', 'failed', 'killed', 'stopped') else None



# A measured notice is the program's own input and opens no turn, so between it and the first assistant row of the
# program's reply to it the record alone would read idle. For that window turn_open reads unknown and the screen
# decides (law: record-first); once an assistant row is written, or the grace has passed, it reads as before.
# Measured on the crew's Claude records of 16 November 2026 (767 records, 2.1.317 and 2.1.325): of 894
# task-notification user rows followed by an assistant row, that row came after a median of 2.9 s, 11.7 s at the
# 99th percentile and 42.4 s at most; a typed prompt's first assistant row (7991) came within 60.5 s at the 99.9th
# percentile. The grace is above every measured notice and at that percentile of typed prompts.
NOTICE_GRACE_SECONDS = 60


_REFRESH_METADATA_FIELDS = {
    'agent-name': {'agentName'},
    'atis-latch': {'atis'},
    'custom-title': {'customTitle'},
    'mode': {'mode'},
    'permission-mode': {'permissionMode'},
    'session-owner': {'accountUuid', 'organizationUuid'},
}


def _refresh_bookkeeping(row, session, leaf) -> bool:
    """Measured undated transcript rows that can follow a requested refresh's root end."""
    kind = row.get('type')
    if row.get('sessionId') != session or not isinstance(kind, str):
        return False
    if kind == 'last-prompt':
        return (row.keys() == {'type', 'sessionId', 'leafUuid', 'lastPrompt'}
                and row['leafUuid'] == leaf and isinstance(row['lastPrompt'], str))
    if kind == 'bridge-session':
        if 'noHistoryBackfill' in row:
            return row['noHistoryBackfill'] is True and bridge_pointer({
                key: value for key, value in row.items() if key != 'noHistoryBackfill'})
        return bridge_pointer(row)
    if kind == HISTORY_SUPPRESSION:
        # The program's note that it held back history, in _history_suppression's two measured forms alone: it carries
        # no turn, call or compaction (measured on 2.1.331, the one version a requested refresh's close is read on).
        return _history_suppression(row)
    if kind == 'data-flow-records':
        records = row.get('records')
        return (row.keys() == {'type', 'sessionId', 'v', 'records'} and type(row['v']) is int and row['v'] == 1
                and isinstance(records, list) and bool(records)
                and all(_data_flow_response(item) and 'listed' in item for item in records))
    fields = _REFRESH_METADATA_FIELDS.get(kind)
    if fields is None or row.keys() != fields | {'type', 'sessionId'}:
        return False
    if kind == 'mode':
        return row['mode'] == 'normal'
    if kind == 'permission-mode':
        return row['permissionMode'] == 'bypassPermissions'
    return all(isinstance(row[field], str) for field in fields)


def _provider_error_bookkeeping(row, session, leaf) -> bool:
    """Only the untimestamped bookkeeping kinds measured after an HTTP failure or a failed connection."""
    kind = row.get('type')
    if kind == 'file-history-snapshot':
        # Both Claude readers may discard the snapshot payload while keeping the envelope.
        return (row.keys() - {'snapshot'} == {'type', 'messageId', 'isSnapshotUpdate'}
                and native_task_id(row['messageId']) and type(row['isSnapshotUpdate']) is bool)
    if 'timestamp' in row or row.get('sessionId') != session:
        return False
    if kind in ('data-flow-records', 'derived-from'):
        return row.keys() == {'type', 'sessionId', 'v', 'records' if kind == 'data-flow-records' else 'sessions'} \
            and data_flow_metadata(row)
    if kind == 'last-prompt':
        return _refresh_bookkeeping(row, session, leaf)
    if kind == 'cost-state':
        return cost_checkpoint(row)
    return (kind == 'tools-used' and row.keys() == {'type', 'sessionId', 'tools'}
            and isinstance(row['tools'], list) and all(isinstance(tool, str) for tool in row['tools']))


def _wall_clock() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class BackgroundItem:
    """One unresolved background-notice item of the queue's reading, for a person's wall move alone
    (BackgroundNotices). ``lines`` are the physical lines of every row it stands on, from its enqueue through its
    dequeue or removal, its carrier or attachment and the row that raised its hold, or None where one of them cannot
    be placed: the move then reads it as current. ``proved`` is its own native link, for a held slot alone: the
    exact-head dequeue and the one recorded carrier that opened it, or its absorbed_mid_turn removal (unique native
    ids) and the fixed-origin queued_command attachment those ids bind, each in its own session under a measured
    version, and its notice linked exactly to the task this record registered. It says nothing of the consumption
    completing, nor of the task's phase. A stopped, relaunch or completion item is never proved. ``open`` marks one
    still waiting at the record's end. ``kind`` is a fixed word, the only thing a notice may name of it."""

    kind: str
    lines: tuple[int, ...] | None
    proved: bool = False
    open: bool = False


@dataclass(frozen=True)
class BackgroundTask:
    """An active background Bash task the tool reading cannot end: the physical lines of the call and of the
    acknowledgement that registered it in this record (each None where it cannot be placed), whether it is the seat's
    own inbox watch, its phase ('pending': live work by the record; 'unknown': its end not read), its call time (for
    the watch's existing registration check alone), and whether the joined launches show it called and started in
    the launch just before this one (the only launch whose teardown record may end it). Nothing of its command."""

    call_line: int | None
    ack_line: int | None
    watch: bool
    phase: str
    called_at: datetime | None
    of_previous: bool
    started: datetime | None = None  # with watch_started, its identity among the reading's active tools
    watch_started: datetime | None = None
    held_only: bool = False  # its only invalidity is a held notice's (BackgroundBash.NATIVE_HELD), with no undated
    # evidence and no resume stop: the one an unknown phase may carry into the process proof or a discharged notice


def _tool_identity(tool):
    return tool.name, tool.started, tool.inbox_watch_started


def _tools_are_tasks(state, tasks) -> bool:
    """Every tool the reading shows active is one of TASKS, by identity (name, start and watch start), each once, and
    its pending tools, where known, exactly theirs: no other tool, and no count standing in for an identity."""
    from collections import Counter
    shown = Counter(_tool_identity(tool) for tool in state.active_tools)
    if shown != Counter(('Bash', task.started, task.watch_started) for task in tasks):
        return False
    return state.pending_tools is None or Counter(state.pending_tools) == Counter({'Bash': len(tasks)} if tasks else {})


# What else holds a reading whose queue is in doubt, in the fixed words the wall reading names it by
# (_Reader.background_notices): each one possible input of a person, or a tool the move cannot set aside.
BACKGROUND_BLOCKERS = (
    'another tool reading holds', 'an unknown queue operation', 'an unfinished row', 'queued input',
    'unrecorded queued input', 'mixed Remote Control input', 'an unmeasured provider error',
    'a Monitor or launch-window doubt', 'an unread or unplaced row', 'unknown tool rows',
    'an unbound, early or unknown call', 'an open foreground tool', 'an open callback', 'no background-notice item',
    'another active tool', 'a tool that is no registered background Bash', "a child's work or doubt",
    'no background task of unknown phase', 'a task no uniquely proved notice names',
    'a task invalidated by other evidence', 'a notice not uniquely placed', 'an unproved grouped restart')


@dataclass(frozen=True)
class BackgroundNotices:
    """For a person's move at a wall alone (service._background_notices_proved): every hold of the queue's reading is
    one of ITEMS, and every tool still active is one of TASKS. Nothing else holds the reading (the reader names what
    does otherwise, BACKGROUND_BLOCKERS). The move partitions ITEMS and TASKS by the launch's proved physical prefix
    (handoff_prefix) and judges each part; this reader judges nothing by date. ``previous`` is the ended launch's time
    from the joined launches, which only qd's own teardown record is read by; ``reason`` the queue reason the move
    must read."""

    items: tuple[BackgroundItem, ...]
    tasks: tuple[BackgroundTask, ...]
    previous: datetime | None
    reason: str
    watch_calls: tuple | None = None  # the record's inbox-watch calls, for a pending watch's registration check


@dataclass(frozen=True)
class LimitRefused:
    """For a pool move alone: the open turn's last row is the provider's refusal at a subscription limit, with every
    tool call of the turn answered and none live. A move may count that turn as ended (service._wall_move_reading);
    turn accounting does not (the turn stays open). ``key`` names the refusal row's own wall (limit:<uuid>)."""

    at: datetime
    key: str


@dataclass(frozen=True)
class ClosedHistory:
    """For a pool move alone: the record's only queue hold is the program's stopped notice of tasks the ended launch
    left running, each proved that launch's, one by one (_Reader.closed_history). ``launch`` is the joined launch it
    was read against (its time, pid and pool), which the move compares with the seat's own; ``previous`` is the
    ended launch's time; ``stops`` counts the notices. ``teardown`` says that some stopped task's end is not proved
    by the record, so that the move needs qd's own record that the ended launch's processes ended (launch_teardown). ``pending`` and ``active`` are the reader's own launch-scoped tool projection
    with only the stopped tasks taken out, so the idle rules still judge whatever else runs in this launch."""

    launch: tuple[datetime, int, str]
    previous: datetime
    stops: int
    teardown: bool
    pending: tuple[str, ...]
    active: tuple
    reason: str


@dataclass(frozen=True)
class _RefreshClose:
    """The root input and end of the latest turn, for requested refresh only."""

    turn: Turn
    input_at: datetime
    tail_clear: bool


def _refresh_root_at(row, session):
    if (linked_root(row, session) and row.get('session_id', session) == session
            and row.get('version') == LINKED_VERSION and native_task_id(row.get('uuid'))
            and row.get('isCompactSummary', False) is False and row.get('isVirtual', False) is False):
        return dated_row(when(row.get('timestamp')), row)
    return None


def _refresh_blocks(row, role):
    message = row.get('message')
    if (isinstance(message, dict) and message.get('role') == role
            and isinstance(content := message.get('content'), list)
            and content and all(isinstance(block, dict) for block in content)):
        return content
    return ()


def _refresh_request_root(snapshot, record, since, handoff_at, matches_request, delivery, reader, earlier=None):
    """Bind the response root to a direct receipt or the accepted watch's exact native task. ``earlier``, from the
    automatic counted decision alone (earlier_launches.proved), sets aside the watch calls of this record's earlier
    launches as rivals: the ship's census proved one live watch."""
    session = Path(record).stem
    direct, watched = delivery
    inventory = reader.background.watch_inventory()
    # A saved binding stands as it was written; it is relied on only while the record shows no other watch call that
    # could own its registration (claude_background.watch_rival), a historical one or a late append included.
    ended = claude_watch.ship_ended(record) if watched else frozenset()
    if watched and earlier is not None:
        ended = ended | earlier.calls_set_aside(inventory)
    watch_tasks = [(lower, binding) for lower, marker in watched
                   if (binding := claude_watch.retained_binding(record, marker)) is not None
                   and not claude_watch.binding_rivalled(binding, marker, inventory, ended)]

    def delivered(task, enqueued_at):
        binding = task.call, task.task, task.called_at, task.acknowledged_at
        return any(saved == binding and task.acknowledged_at <= lower <= enqueued_at
                   for lower, saved in watch_tasks)

    for index in range(len(snapshot.rows) - 1, -1, -1):
        _, row = snapshot.rows[index]
        if (row.get('type') != 'user' or not (at := _refresh_root_at(row, session)) or at > handoff_at
                or row.get('isMeta', False) is not False
                or any(block.get('type') == 'tool_result' for block in _refresh_blocks(row, 'user'))):
            continue
        if at < since:
            break
        message = row.get('message')
        prompt = row.get('promptId', row['uuid'])
        if not isinstance(message, dict) or message.get('role') != 'user' or not native_task_id(prompt):
            break
        if direct and any(lower <= at for lower in direct):
            text = prompt_text(row)
            if text is not None and matches_request(text):
                return index, None
        received = reader.refresh_watch_receipt
        if watch_tasks and received is not None and received[0] == row['uuid']:
            _, task, enqueued_at = received
            if enqueued_at <= at and delivered(task, enqueued_at):
                return index, None
        watch = reader.watch_completion
        if watch_tasks and watch.absorbed_receipt is not None and watch.absorbed_watch() is not None:
            absorbed, attachment = watch.absorbed_receipt
            if (absorbed.turn.prompt == prompt and absorbed.turn.started == at
                    and at <= absorbed.enqueued_at < absorbed.disposed_at < handoff_at
                    and None not in (absorbed.enqueue_row, absorbed.remove_row, attachment)
                    and delivered(absorbed.task, absorbed.enqueued_at)):
                return index, ((absorbed.enqueue_row, absorbed.remove_row), attachment)
        break  # the latest root input owns the turn; an earlier receipt cannot be carried through it
    return None


def _refresh_metadata(row, session, parent, prompt, latest, ended):
    """Recognize inert writer records without looking into tool arguments or result payloads."""
    if _refresh_bookkeeping(row, session, parent):
        return True
    kind = row.get('type')
    if kind == 'file-history-snapshot':
        checkpoint = file_history_checkpoint(row)
        return (row.get('messageId') in (parent, prompt) and checkpoint is not None
                and checkpoint.utcoffset() is not None and checkpoint >= latest)
    if row.get('sessionId') != session:
        return False
    if kind == 'tools-used':
        return (row.keys() == {'type', 'sessionId', 'tools'} and isinstance(row['tools'], list)
                and all(isinstance(tool, str) for tool in row['tools']))
    if kind == 'cost-state':
        if not ended:
            return False
        if 'modelCallCostUSD' not in row:
            return cost_checkpoint(row)
        return (type(row['modelCallCostUSD']) in (int, float)
                and cost_checkpoint({key: value for key, value in row.items() if key != 'modelCallCostUSD'}))
    if ended:
        return False
    if kind == 'api-request-shape':
        return (row.keys() == {'type', 'sessionId', 'timestamp', 'version', 'shapeHash', 'shape'}
                and row['version'] == LINKED_VERSION and valid_request_hash(row['shapeHash'])
                and isinstance(row['shape'], dict) and dated_row(when(row['timestamp']), row) is not None)
    if kind == 'api-request-blob':
        return (row.keys() == {'type', 'sessionId', 'hash', 'message'} and valid_request_hash(row['hash'])
                and isinstance(row['message'], dict))
    return main_thread_request(row, session) and when(row.get('timestamp')) is not None


@dataclass(frozen=True)
class _RefreshCall:
    row: str
    response: str | None


def _refresh_prior_queue(snapshot, ledger, absorbed):
    """Physical rows of already proved queue entries, and their exact consuming attachments."""
    lines, attachments = set(), set()
    if ledger.count == len(snapshot.rows):
        for slots in ledger.by_text.values():
            for slot in slots:
                if not slot.exact or slot.invalid:
                    continue
                lines.add(snapshot.rows[slot.index - 1][0])
                if slot.moved_index is not None and ledger.proved(slot):
                    lines.add(snapshot.rows[slot.moved_index - 1][0])
                    if slot.recorded_attachment is not None:
                        attachments.add(slot.recorded_attachment)
    if absorbed is not None:
        members, attachment = absorbed
        lines.update(line for line, row in snapshot.rows if id(row) in members)
        attachments.add(attachment)
    return lines, attachments


def _refresh_history_delta(row):
    return (row.keys() == {'type', 'messageId', 'snapshotMessageId', 'trackingPath', 'backup', 'timestamp'}
            and native_task_id(row['messageId']) and native_task_id(row['snapshotMessageId'])
            and dated_row(when(row['timestamp']), row) is not None)


_REFRESH_REMOTE_CONTEXT = frozenset({'type', 'url', 'commit', 'pr', 'sendUserFileHint', 'managedCommit', 'managedPr'})
_REFRESH_AUTO_FLAGS = frozenset({'autoModeConsentFlow', 'finishExposedWork', 'bashFirst', 'steerOnly', 'bypass'})


def _refresh_context(value, *, before_handoff):
    """Measured root context, read through its envelope and the caller's linked row proof."""
    if not isinstance(value, dict) or not isinstance(kind := value.get('type'), str):
        return False
    if kind in ABSORPTION_CONTEXT:
        return True
    if kind == 'silent_turn_reminder':
        return value.keys() == {'type', 'text'} and isinstance(value['text'], str)
    if not before_handoff:
        return False
    if kind == 'remote_session_change':
        return value.keys() == _REFRESH_REMOTE_CONTEXT
    if kind == 'edited_text_file':
        keys = {'type', 'filename', 'snippet'}
        if value.keys() == keys:
            return True
        reread = value.get('rereadEntry')
        measured = {'timestamp', 'contentHash', 'contentLength'}
        return (value.keys() == keys | {'rereadEntry'} and isinstance(reread, dict)
                and measured <= reread.keys() <= measured | {'isPartialView', 'readBaseline'})
    if kind == 'auto_mode':
        keys = _REFRESH_AUTO_FLAGS | {'type'}
        return (keys <= value.keys() <= keys | {'bashFirstSteer'}
                and all(type(value[key]) is bool for key in _REFRESH_AUTO_FLAGS)
                and ('bashFirstSteer' not in value or value['bashFirst'] is True))
    return False


# The linked attachment envelope measured on 2.1.331 around the two handoff-turn attachments below: the eight keys of
# every linked row and its seven others, exactly.
_REFRESH_ATTACHMENT_ENVELOPE = frozenset({
    'type', 'timestamp', 'version', 'isSidechain', 'sessionId', 'uuid', 'parentUuid', 'attachment',
    'cwd', 'dataFlowOn', 'entrypoint', 'gitBranch', 'session_id', 'slug', 'userType'})


def _refresh_attachment_envelope(row, session) -> bool:
    return (row.keys() == _REFRESH_ATTACHMENT_ENVELOPE and row['isSidechain'] is False
            and row['session_id'] == session and type(row['dataFlowOn']) is bool
            and all(isinstance(row[key], str) for key in ('cwd', 'entrypoint', 'gitBranch', 'slug', 'userType')))


_THINKING_DROP_KEYS = frozenset({'type', 'blockHashes', 'clientChange', 'firstReportForThreadInProcess', 'model',
                                 'newlyDropped', 'querySource', 'requestId', 'thinkingBlocksSent', 'thinkingTurnsSent'})
_THINKING_CHANGE_KEYS = frozenset({'baseline', 'callNumber', 'firstChangedMessageIndex', 'kinds'})
_THINKING_DROPPED_KEYS = frozenset({'blockCount', 'first', 'last', 'reason', 'reasonCounts', 'turnCount'})
_THINKING_BLOCK_KEYS = frozenset({'blockIndex', 'messageIndex'})


def _count(value) -> bool:
    return type(value) is int and value >= 0


def _refresh_thinking_drop(value) -> bool:
    """The program's note of the thinking blocks it dropped from a request (attachment thinking_drop), measured on
    2.1.331 in a handoff turn: hashes, counts, indexes and fixed names only, no text of the conversation. Exactly its
    measured keys and types, one reason counted under its own name; any other form refuses."""
    if not isinstance(value, dict) or value.keys() != _THINKING_DROP_KEYS or value['type'] != 'thinking_drop':
        return False
    hashes, change, dropped = value['blockHashes'], value['clientChange'], value['newlyDropped']
    if not (isinstance(hashes, list) and hashes and all(isinstance(item, str) and item for item in hashes)
            and isinstance(change, dict) and change.keys() == _THINKING_CHANGE_KEYS
            and isinstance(change['baseline'], str) and isinstance(change['kinds'], str)
            and _count(change['callNumber']) and _count(change['firstChangedMessageIndex'])
            and isinstance(dropped, dict) and dropped.keys() == _THINKING_DROPPED_KEYS):
        return False
    reason, counts = dropped['reason'], dropped['reasonCounts']
    return (type(value['firstReportForThreadInProcess']) is bool
            and all(isinstance(value[key], str) and value[key] for key in ('model', 'querySource', 'requestId'))
            and _count(value['thinkingBlocksSent']) and _count(value['thinkingTurnsSent'])
            and _count(dropped['blockCount']) and _count(dropped['turnCount'])
            and all(isinstance(block, dict) and block.keys() == _THINKING_BLOCK_KEYS
                    and all(map(_count, block.values())) for block in (dropped['first'], dropped['last']))
            and isinstance(reason, str) and bool(reason)
            and isinstance(counts, dict) and counts.keys() == {reason} and _count(counts[reason]))


_HOOK_MESSAGE_KEYS = frozenset({'type', 'content', 'hookEvent', 'hookName', 'toolUseID'})
_COMPLETED_CALL_HOOK = 'PostToolUse'


def _refresh_completed_call_hook(value, call_names, result) -> bool:
    """A completed tool call's hook message (attachment hook_system_message), measured on 2.1.331 in a handoff turn:
    its event the completed-call event, its name that event and the called tool's own name, and its toolUseID the one
    call whose one result is RESULT, the row directly before it (its call's id and tool in CALL_NAMES, this turn's
    calls). Its text is never read, only that it is text. Any other event, name, link or field refuses."""
    if (not isinstance(value, dict) or value.keys() != _HOOK_MESSAGE_KEYS or value['type'] != 'hook_system_message'
            or not isinstance(value['content'], str) or result is None):
        return False
    call = value['toolUseID']
    return (isinstance(call, str) and result == (call,) and call in call_names
            and value['hookEvent'] == _COMPLETED_CALL_HOOK
            and value['hookName'] == f'{_COMPLETED_CALL_HOOK}:{call_names[call]}')


def _refresh_notes_update(row, session) -> bool:
    """The seat's own notes update in its handoff turn, measured on 2.1.331: an undated plain data-flow row of the
    record's session holding its sent response beside the program's memory write of 42 (_data_flow_sent_pair's
    memory form), exactly. Its Read form, any other memory id and any other envelope refuse."""
    items = row.get('records')
    return (row.keys() == {'type', 'v', 'sessionId', 'records'} and row['type'] == 'data-flow-records'
            and type(row['v']) is int and row['v'] == 1 and row['sessionId'] == session
            and isinstance(items, list) and _data_flow_sent_pair(items, session)
            and any(_data_flow_memory_write(item, id_pattern=_SHORT_MEMORY_WRITE_ID) for item in items))


_REFRESH_DEFERRED_LISTS = frozenset({'nameOnlyAnnouncements', 'strippedReferences', 'toolInputCopies'})


def _refresh_deferred_tools(row):
    """Claude 2.1.331's deferred-tools writer omits empty optional lists."""
    value = row.get('attachment')
    if row.get('type') != 'attachment' or not isinstance(value, dict) or value.get('type') != 'deferred_tools_record':
        return False
    optional = value.keys() - {'type', 'entries'}
    entries = value.get('entries')
    return (isinstance(entries, list) and optional <= _REFRESH_DEFERRED_LISTS
            and all(isinstance(value[key], list) and value[key] for key in optional)
            and bool(entries or optional))


def _refresh_remote_event(row, session, *, before_request=False):
    """A measured undated event, or a restatement before the proved receiving root."""
    return row.get('sessionId') == session and (
        _remote_input_event(row, session) is not None or mixed_remote_input(row)
        or before_request and row.get('snapshot') is True and _compaction_remote_input(row))


def _refresh_before_request(snapshot, session, index):
    """Bind the earlier untimed activity by physical order at the proved receiving root."""
    root_line, root = snapshot.rows[index]
    root_at = _refresh_root_at(root, session)
    events, latest = set(), None
    for line, row in snapshot.rows[:index]:
        at = dated_row(when(row.get('timestamp')), row)
        if at is not None and (latest is None or at > latest):
            latest = at
        records = row.get('records')
        if (row.get('type') == 'data-flow-records' and isinstance(records, list)
                and any(isinstance(item, dict) and item.get('tool_name') == 'RemoteControlInput' for item in records)):
            if not _refresh_remote_event(row, session, before_request=True):
                return None, 'unclassified Remote Control row before the request turn'
            events.add(line)
    if events and latest is not None and latest > root_at:
        return None, 'record chronology before the request turn is unproved'
    if events:
        first = min(events)
        if any(first <= line < root_line for line, _, _ in snapshot.skipped):
            return None, 'unreadable physical row before the request turn'
    return events, None


class _TakenNotice:
    """One notice the queue reader proved the seat's own and taken on this launch (proved_dequeued_notices): its
    enqueue, dequeue and carrier lines, its text, and its turn's native chain and end, as that reader followed them."""

    def __init__(self, lines, slot):
        self.enqueue, self.dequeue, self.carrier = lines
        self.text, self.chain, self.last = slot.text, frozenset(slot.chain), slot.last
        self.seen, self.taken_at, self.reply, self.prompt = 0, None, False, None


def _refresh_taken_notice(notice, number, row, session, report_at, parent, closed_at, open_notice):
    """(opened, why) for a row on one of NOTICE's own lines. Each row must be that notice's own, in its order, after
    the report: its enqueue of exactly its text, its textless dequeue, then, once the handoff's turn and any earlier
    notice's turn are closed, its carrier of the same text linked to that close. Anything else refuses."""
    at = dated_row(when(row.get('timestamp')), row)
    kind, operation = row.get('type'), row.get('operation')
    if at is None or at < report_at or row.get('sessionId') != session or row.get('isSidechain'):
        return None, 'queue operation in the handoff turn or its tail'
    if number == notice.enqueue and notice.seen == 0:
        if kind == 'queue-operation' and operation == 'enqueue' and row.get('content') == notice.text:
            notice.seen, notice.taken_at = 1, at
            return None, None
    elif number == notice.dequeue and notice.seen == 1:
        if kind == 'queue-operation' and operation == 'dequeue' and row.keys() == QUEUE_KEYS and at >= notice.taken_at:
            notice.seen, notice.taken_at = 2, at
            return None, None
    elif number == notice.carrier and notice.seen == 2:
        message = row.get('message')
        if (kind == 'user' and closed_at is not None and open_notice is None and at > notice.taken_at
                and isinstance(message, dict) and message.get('content') == notice.text
                and row.get('parentUuid') == parent and row.get('uuid') in notice.chain
                and linked_notice_origin(row) and row.get('isMeta', False) is False):
            notice.seen, notice.prompt = 3, row.get('promptId')
            return notice, None
        return None, 'non-tool-result user row in the handoff turn or its tail'
    return None, 'queue operation in the handoff turn or its tail'


def _refresh_notice_turn(notice, row, session, parent):
    """(closed, why) for a row inside NOTICE's own turn: only rows the queue reader followed in that turn's native
    chain, linked to the last, as context, a reply without a tool, and the end the reader read for it."""
    kind, uuid = row.get('type'), row.get('uuid')
    at = _refresh_root_at(row, session)
    if (at is None or uuid not in notice.chain and kind != 'system' or row.get('parentUuid') != parent
            or row.get('isMeta', False) is not False):
        return False, "unlinked row in its own notice's turn"
    if kind == 'attachment' and _refresh_context(row.get('attachment'), before_handoff=False) and not notice.reply:
        return False, None
    if kind == 'assistant':
        blocks = _refresh_blocks(row, 'assistant')
        stop = row['message'].get('stop_reason') if blocks else None
        if (blocks and row.get('error') is None and row.get('isApiErrorMessage', False) is False and not notice.reply
                and all(block.get('type') in ('thinking', 'text') for block in blocks) and stop in (None, 'end_turn')):
            notice.reply = stop == 'end_turn'
            return False, None
        return False, "a tool or unclassified reply in its own notice's turn"
    if (kind == 'system' and row.get('subtype') == 'turn_duration' and notice.reply and at == notice.last
            and type(row.get('durationMs')) is int and row['durationMs'] > 0 and native_task_id(uuid)):
        return True, None
    return False, "unclassified row in its own notice's turn"


def _refresh_native_turn(snapshot, session, index, handoff_at, report_at, prior_queue, attachments, *, allow_remote,
                         taken=(), self_release=False):
    """Prove one contiguous native response and its own dated closure, including parallel result links. TAKEN holds
    the notices the queue reader proved the seat's own and taken on this launch (_TakenNotice): their own rows alone
    may follow the report, each in its place."""
    notices = {}
    for notice in taken:
        for number in (notice.enqueue, notice.dequeue, notice.carrier):
            notices[number] = notice
    open_notice = None
    line, root = snapshot.rows[index]
    prompt, parent = root.get('promptId', root['uuid']), root['uuid']
    latest = _refresh_root_at(root, session)
    seen, calls, pending = {parent: latest}, set(), {}
    call_names = {}  # this turn's tool calls, by id, with their tool's name
    result = None  # the last tool result row: (its line, its calls, its uuid)
    results, deltas, remote_events = set(), [], set()
    reply = None
    deferred_floor = None
    closed_at = None
    for number, row in snapshot.rows[index + 1:]:
        line += 1
        if number != line:
            return None, 'unreadable physical row in the handoff turn'
        kind = row.get('type')
        if number in notices:
            opened, why = _refresh_taken_notice(notices[number], number, row, session, report_at, parent, closed_at,
                                                open_notice)
            if why is not None:
                return None, why
            if opened is not None:
                open_notice, parent, latest = opened, row['uuid'], when(row['timestamp'])
                seen[parent] = latest
            continue
        if open_notice is not None:
            if kind != 'user' and _refresh_metadata(row, session, parent, open_notice.prompt, latest, False):
                continue
            closed, why = _refresh_notice_turn(open_notice, row, session, parent)
            if why is not None:
                return None, why
            parent, latest = row['uuid'], _refresh_root_at(row, session)
            seen[parent] = latest
            if closed:
                open_notice = None
            continue
        if kind == 'queue-operation':
            at = dated_row(when(row.get('timestamp')), row)
            earlier_wait = (row.keys() == QUEUE_KEYS and row.get('operation') == 'enqueue'
                            and row.get('sessionId') == session)
            if (number in prior_queue or earlier_wait) and at is not None and latest <= at < handoff_at:
                continue
            return None, 'queue operation in the handoff turn or its tail'
        if kind == 'file-history-delta':
            if not _refresh_history_delta(row):
                return None, 'unclassified physical file-history row in the handoff turn'
            if row['messageId'] not in seen:
                if when(row['timestamp']) >= handoff_at:
                    return None, 'unjoined physical file-history row in the handoff turn'
                deltas.append(row)
            continue
        if allow_remote and _refresh_remote_event(row, session):
            # A self request has its own exact posting and asking root.
            # This measured event carries no clock, even amid those calls.
            if (deferred_floor or latest) <= handoff_at and not (self_release and mixed_remote_input(row)):
                return None, MIXED_REMOTE_INPUT
            remote_events.add(number)
            continue
        if _refresh_metadata(row, session, parent, prompt, latest, closed_at is not None):
            continue
        if (kind == 'data-flow-records' and closed_at is None and reply is None and latest < handoff_at
                and _refresh_notes_update(row, session)):
            continue  # the seat's notes update before its handoff: bookkeeping, no input
        at = _refresh_root_at(row, session)
        deferred = _refresh_deferred_tools(row)
        uuid = row.get('uuid')
        if kind == 'user':
            blocks = _refresh_blocks(row, 'user')
            if not blocks or any(block.get('type') != 'tool_result' for block in blocks):
                if (at is not None and latest <= at < handoff_at and closed_at is None and reply is not None
                        and uuid not in seen and row.get('parentUuid') == parent and _meta_user_text(row)
                        and 'scheduledTaskId' not in row and 'scheduledFireId' not in row):
                    seen[uuid] = at
                    parent, latest, reply = uuid, at, None
                    continue
                return None, 'non-tool-result user row in the handoff turn or its tail'
            source = row.get('sourceToolAssistantUUID')
            ids = [block.get('tool_use_id') for block in blocks]
            if (closed_at is not None or reply is not None or at is None or at < latest or uuid in seen
                    or row.get('isMeta', False) is not False or not native_task_id(source)
                    or row.get('parentUuid') != source or row.get('promptId') != prompt
                    or any(not native_task_id(call) for call in ids) or len(set(ids)) != len(ids)
                    or any(call not in pending or pending[call].row != source for call in ids)):
                return None, 'duplicate, wrong-turn or orphan tool result in the handoff turn'
            for identity in ids:
                del pending[identity]
                results.add(identity)
            result = (number, tuple(ids), uuid)
        else:
            if closed_at is not None:
                return None, 'later turn or unclassified row after the handoff turn'
            absorbed_attachment = kind == 'attachment' and at is not None and at < handoff_at and uuid in attachments
            floor = deferred_floor if kind == 'assistant' and deferred_floor is not None else latest
            if (at is None or at < floor and not absorbed_attachment or uuid in seen or row.get('parentUuid') != parent
                    or row.get('isMeta', False) is not False):
                return None, 'unclassified or unlinked physical row in the handoff turn'
            if kind == 'assistant':
                blocks = _refresh_blocks(row, 'assistant')
                message = row.get('message')
                if (not blocks or row.get('error') is not None or row.get('isApiErrorMessage', False) is not False
                        or any(block.get('type') not in ('thinking', 'text', 'tool_use') for block in blocks)):
                    return None, 'unclassified assistant row in the handoff turn'
                response, stop = message.get('id'), message.get('stop_reason')
                has_response = native_task_id(response)
                if has_response is False and response is not None:
                    return None, 'unproved native response identity in the handoff turn'
                tools = [block for block in blocks if block.get('type') == 'tool_use']
                if stop == 'tool_use' and reply is None:
                    if pending and (not has_response or any(call.response != response for call in pending.values())):
                        return None, 'another native response before all tool results'
                    for block in tools:
                        identity, name = block.get('id'), block.get('name')
                        if not native_task_id(identity) or identity in calls or not isinstance(name, str) or not name:
                            return None, 'duplicate or unproved tool call in the handoff turn'
                        calls.add(identity)
                        call_names[identity] = name
                        pending[identity] = _RefreshCall(uuid, response)
                elif (stop == 'end_turn' and not tools and not pending
                      and (reply is None or has_response and reply == (response,))):
                    reply = (response,)
                else:
                    return None, 'another turn or unfinished tool call in the handoff turn'
            elif (kind == 'system' and row.get('subtype') == 'turn_duration' and reply is not None and not pending
                  and type(row.get('durationMs')) is int and row['durationMs'] > 0 and latest >= report_at):
                closed_at = at
            elif deferred:
                deferred_floor = max(latest, at - DEFERRED_TOOLS_SKEW)
            elif kind == 'attachment' and (absorbed_attachment or _refresh_context(
                    row.get('attachment'), before_handoff=at < handoff_at)):
                pass  # root context or a recorded consumption attachment independently proved by the queue reader
            elif (kind == 'attachment' and at < handoff_at and reply is None
                  and _refresh_attachment_envelope(row, session)
                  and (_refresh_thinking_drop(row['attachment']) or _refresh_completed_call_hook(
                      row['attachment'], call_names,
                      result[1] if result is not None and result[0] == number - 1 and result[2] == parent else None))):
                pass  # the program's note of dropped thinking, or a completed call's hook right after its one result
            else:
                return None, 'unclassified physical row in the handoff turn'
        seen[uuid] = at
        parent = uuid
        if kind != 'attachment' or uuid not in attachments:
            latest = at
        if not deferred:
            deferred_floor = None
    if not snapshot.ends_newline or line != snapshot.line_count:
        return None, 'unreadable physical row in the handoff turn'
    if closed_at is None:
        return None, 'native reply or turn closure is unproved after the handoff'
    if open_notice is not None or any(notice.seen not in (0, 3) for notice in taken):
        return None, "its own notice's turn is not proved closed"
    for row in deltas:
        joined = seen.get(row['messageId'])
        if joined is None or joined >= handoff_at:
            return None, 'unjoined physical file-history row in the handoff turn'
    return (results, remote_events, closed_at), None


# Ordinary refresh reports the native reader's original reasons. For a counted
# reply name what the ship still needs to prove, without quoting record contents.
_COUNTED_ROW_REASONS = {
    'unclassified Remote Control row before the request turn':
        'the ship cannot identify what an earlier Remote Control row recorded before the request',
    'unclassified Remote Control row after the handoff':
        'the ship cannot identify what a Remote Control row recorded after the handoff',
    'record chronology before the request turn is unproved':
        'the ship cannot put the earlier activity in time order with the request',
    'unreadable physical row before the request turn':
        'a row before the request cannot be read, so the ship cannot place the earlier input',
    'unreadable physical row in the handoff turn':
        'a record row is missing or unreadable, so the ship cannot rule out a later turn',
    "a tool or unclassified reply in its own notice's turn":
        'the ship cannot prove that the reply to its own notice made no tool call',
    "unclassified row in its own notice's turn":
        'the ship cannot show that a row belongs only to the handling of its own notice',
    'unclassified physical file-history row in the handoff turn':
        'the ship cannot tell whether a file history row in the handoff turn is only bookkeeping',
    'unclassified or unlinked physical row in the handoff turn':
        'the ship cannot place a record row in the chain of events in the handoff turn',
    'unclassified assistant row in the handoff turn':
        'the ship cannot identify the reply or tool activity in an assistant row in the handoff turn',
    'unclassified physical row in the handoff turn':
        'the ship cannot tell what happened in one row of the handoff turn',
    'later turn or unclassified row after the handoff turn':
        'a row after the handoff turn is unexplained, so the ship cannot rule out a later turn',
    MIXED_REMOTE_INPUT:
        'the ship cannot place a Remote Control input before or after the handoff',
}


def _counted_projection(record, snapshot, reader, state, earlier, since, restart=None, boot=None):
    """For the automatic counted decision and the explicit counted route (refresh_handoff_turn with EARLIER,
    earlier_launches.Proof; handoff_refresh._earlier_route): the
    reader's own background projection recomputed on SNAPSHOT, the disposable one whose placed Remote Control rows the
    turn's proof replaced (or the record's own where it placed none), on a reading of its own that is never kept or
    shown, with the earlier launches' own unfinished work positively proved (_Reader._counted_owned). Returns
    (the tools it projects, those set aside) where that reading proves them and agrees with the check's own STATE on
    the turn, its tools, its queue and its last input; None otherwise. RESTART: the machine restart's settled
    notices the check's own STATE was read with (claude_restart.settle), read the same way here."""
    view = _Reader(record, snapshot, reader.binding)
    counted = (earlier, since) if boot is None else (earlier, since, boot)
    observed = view.state(read_history_note=True, counted=counted, restart=restart, lift_remote=boot is not None)
    mark = getattr(observed, '_counted_background', None)
    known = view.known_apart_from_remote() if boot is not None else view.tools_known
    if (mark is None or not known or observed.turn_open is not False or observed.open_tool is not None
            or state.turn_open is not False or state.open_tool is not None
            or observed.active_tools != state.active_tools or mark[0] != state.active_tools
            or observed.last_input_at != state.last_input_at or observed.queued != state.queued
            or observed.queue_error != state.queue_error or observed.failure or getattr(observed, 'error_hold', None)
            or getattr(observed, 'input_hold', None)):
        return None
    return mark


def _counted_execution_refusal(view, snapshot, state, launch, set_aside=None, restart=None, boot=None):
    """Explain the first failed check on the separate reading of the posting turn. SET_ASIDE, given on the explicit
    counted route with the earlier launches' proof alone (refresh_handoff_turn), is a function of the full reading that
    sets aside the tools its counted projection proved the seat's own unfinished background work, as the automatic
    route does; every check above runs on the full reading first, and only the rest is judged as counted background.
    RESTART: the machine restart's settled notices the check's own STATE was read with (claude_restart.settle), read
    the same way here, so that every check compares the same settled reading. BOOT, given with RESTART where the
    decision read that settlement, lifts the measured Remote Control rows in this reading as in the projection."""
    observed = view.state(read_history_note=True, restart=restart, lift_remote=boot is not None)
    if not (view.known_apart_from_remote() if boot is not None else view.tools_known):
        return 'the ship cannot classify all tool activity, so it cannot rule out unfinished foreground work'
    if not snapshot.ends_newline or snapshot.skipped:
        return 'the ship cannot prove that every record row is complete and readable'
    if observed.turn_open is not False:
        return 'the ship cannot prove that the last turn ended'
    if observed.open_tool:
        return 'a foreground tool is still open'
    if observed.failure or getattr(observed, 'error_hold', None):
        return 'the second reading shows an unresolved failure'
    if getattr(observed, 'input_hold', None):
        return 'the second reading still cannot account for the input'
    if observed.last_input_at != state.last_input_at:
        return 'the two readings disagree about the time of the last input'
    if observed.active_tools != state.active_tools:
        return 'the two readings disagree about which tools are active'
    if observed.queue_error != state.queue_error or observed.queued != state.queued:
        return 'the two readings disagree about what is waiting in the queue'
    if set_aside is not None and (observed.pending_tools != () or observed.active_tools):
        # The full reading must be exactly the reader's own background projection (counted_background's own gate)
        # before anything is set aside; the rest, with the same proved tools, is then judged exactly as before. Where
        # the decision read a settlement (BOOT), that proof is the counted projection's own (_counted_background, as
        # the automatic route's watch rest takes it): SET_ASIDE consumes it and refuses without it, on this reading's
        # tools equal to the check's. The ordinary mark, which the boot's settled doubt and tasks refuse, is not asked.
        if boot is None and getattr(observed, '_refresh_background', None) != observed.active_tools:
            return "the ship cannot prove that the remaining tools are this seat's own background work"
        rest, why = set_aside(observed)
        if why is not None:
            return why
        if ((rest.pending_tools != () or rest.active_tools)
                and not ClaudeHarness.counted_background(rest, launch, proved_tools=rest.active_tools)):
            return "the ship cannot prove that the remaining tools are this seat's own background work"
        return None
    if ((observed.pending_tools != () or observed.active_tools)
            and not ClaudeHarness.counted_background(observed, launch)):
        return "the ship cannot prove that the remaining tools are this seat's own background work"
    return None


# The counted execution reading's refusals of the remaining tools alone (_counted_execution_refusal and the set-aside,
# ClaudeHarness.counted_set_aside): the ones a machine restart's stopped notice among those tools gives.
_COUNTED_TOOL_REFUSALS = frozenset({
    "the ship cannot prove that the remaining tools are this seat's own background work",
    "its remaining tools are not proved to be this seat's own background work",
})


# The counted decision's own fixed refusal naming a machine restart's stopped notice: the tools' fall-through words with
# the reading's queue error (refresh_handoff_turn), byte for byte the restart proof's REFUSAL (claude_restart), which
# the reader does not import.
_NOTICE_REFUSAL = f'its tools are open or cannot all be read: {STOPPED_RESUME}'


def _counted_notice_refusal(state, why, restart):
    """WHY, the counted execution reading's refusal; or, where the check's own STATE is the ordinary reading (no
    RESTART) holding on exactly a machine restart's stopped notice and WHY refuses its remaining tools alone, the
    counted decision's own fixed refusal naming that notice (_NOTICE_REFUSAL), as the automatic route's refusal names
    it. That is the one form on which the check decides again on the settled notice
    (handoff_refresh._notice_refusal). Only the words change; every other refusal stands as it is."""
    if restart is None and getattr(state, 'queue_error', None) == STOPPED_RESUME and why in _COUNTED_TOOL_REFUSALS:
        return _NOTICE_REFUSAL
    return why


@dataclass(frozen=True)
class _ClaudeState(State):
    extra_usage: tuple[ExtraUsage, ...] = ()
    absorbed_watch: AbsorbedWatch | None = None
    queue_holds: tuple[str, ...] = ()  # presentation details for the fixed queue reason
    input_hold: str | None = None  # an input the record holds by name, of unknown time; no screen lifts it
    error_hold: str | None = None  # API_ERROR_UNMEASURED while the error's turn is open
    # The call time of the seat's own inbox watch whose exit-0 completion notice alone leaves the queue unresolved
    # (own_watch_completion); None for every other reading.
    own_watch_completion: datetime | None = None
    unrecorded_hold: str | None = None  # queued input whose text is not recorded waits (QueueHold)
    unrecorded_queued: int = 0  # how many of queued are that input (idle: queue-unrecorded when they are all of it)
    # Usage the record holds outside any turn this reader opened, or an unreadable line there, as unattributed ledger
    # turns (_Reader.unassigned_turns): negative indexes, never a turn of the conversation, never charged to an order.
    unassigned_usage: tuple[Turn, ...] = ()
    # The record's inbox-watch calls (BackgroundBash.watch_inventory, WatchCall tuples) for this launch, carried only
    # where an inbox watch is an active tool or its completion is read: the registration's time-only checks
    # (inbox_watch.current and completed) read rivals from it, and hold where it is missing.
    watch_calls: tuple | None = None


# The rows whose own change of the turn's progress is a measured step: the main thread's user, assistant, system and
# call-start rows. Every other row, a queue row, an attachment, a data-flow row, an API request or one the reader does
# not know, never moves the mark (Progress).
STEP_KINDS = frozenset({'user', 'assistant', 'system', 'call-started'})


@dataclass(frozen=True)
class Progress:
    """The open turn's last measured step, read from the record alone, never from a sample or a guess.

    A step is a change in the turn's progress: the turn opened, a call opened, a result returned, the turn ended. It
    is measured when one complete main-thread row of STEP_KINDS made it, the reader took that row with nothing held
    unknown, and the row's own time parses with its zone.

    ``at`` (progress_at) is the record's own time of the last measured step. It is monotonic within the turn: the
    latest of the steps' own times, so a step stamped earlier than the one before never moves it back.

    ``turn``, ``sequence`` and ``line`` are the step's exact identity: the open turn's ordinal, how many measured
    steps the turn has had, and the record line of the last of them. A second step at the same or an earlier time
    changes the sequence and the line, though ``at`` stays.

    ``time_trusted``: the last step's own time is not earlier than the mark. It is False after a clock regression,
    until a later step reaches the mark again. A step at an equal time is trusted. A time ahead of the reader's
    clock is for the caller to judge against its own.

    ``tail_known``: every row after that step, to the end of the record, was a complete line the reader took with
    nothing held unknown and with no change to the turn's progress. An unread line, a row not taken or held unknown
    (a child's row among them), an unfinished last line, or a reading whose bookkeeping or restart opening stands
    unproved makes it False. Only a newly measured step clears it. It says nothing of the tools, the queue or any
    other hold, which the state carries apart.

    The reading carries it only while a turn is open and has had a measured step. After a change of the turn's
    progress that was not a measured step (an undated step, a row held unknown, an unfinished row, any other kind),
    the turn carries none for the rest of its life, so the reader never keeps an older time over a step it saw. A
    turn opened by a row that is not a measured step, such as a task notice's queue row, carries none until its
    first measured step. Kept out of the state's fields, serialization and comparisons, as the reader's other marks
    (progress())."""

    at: datetime
    turn: int
    sequence: int
    line: int
    time_trusted: bool
    tail_known: bool


def progress(state) -> Progress | None:
    """The Claude reading's measured progress (Progress), or None: no turn open, no measured step yet in it, an
    unmeasured change of its progress, another program's reading, or a state rebuilt since it was read."""
    found = getattr(state, '_progress', None)
    return found if isinstance(found, Progress) else None


def own_watch_completion(state, task_queue, background) -> datetime | None:
    """The one queue form a pool move of a person's seat may read past: its own inbox watch completed, and the
    program's notice of that completion waits, enqueued and not yet taken, measured on 2.1.331 alone.

    Returns the watch call's time, for the registration's own proof (inbox_watch.completed), or None. ``state`` is
    the reading before the notice queue overrides it: it must already know everything else, its queue empty and
    error-free and its tools exactly that watch's one task. The notice must be the only thing the queue holds:
    nothing else held, no callback, an enqueue with no dequeue, absorption or early binding and no unmeasured row
    since, of exactly the text the program writes when that very task completes with exit code 0. The task must be
    the seat's exact acknowledged watch command, still read as pending, on the same version. Anything else, a
    second shell, another notice, a stopped or failed watch or another version, returns None and holds as before.
    """
    pending = task_queue.pending
    if (pending is None or task_queue.causes or task_queue.callback is not None
            or pending.dequeued_at is not None or pending.absorption is not None or pending.completion is not None
            or pending.early is not None or pending.unmeasured or pending.companion is not None or pending.pair is not None
            or pending.notice.kind != 'bash' or pending.version != LINKED_VERSION):
        return None
    task = background.tasks.get(pending.notice.call)
    if (task is None or task.task != pending.notice.task or task.invalid or task.undated_evidence
            or task.call in background.unknown_calls or background.unbound or background.early
            or task.phase != 'pending' or task.version != LINKED_VERSION
            or task.watch is None or not task.watch.exact_acknowledgement or task.inbox_watch_started is None
            or pending.text != shell_notice_text(task, 'completed')):
        return None
    if (state.queue_error is not None or state.queued != () or state.pending_tools != ('Bash',)
            or len(state.active_tools) != 1 or state.active_tools[0].inbox_watch_started != task.inbox_watch_started):
        return None
    return task.inbox_watch_started


# 2.1.331 sometimes stamps its deferred-tools record (claude_background.deferred_tools_record) after the assistant
# row parented to it: measured as always exactly 1 ms, never more.
DEFERRED_TOOLS_SKEW = timedelta(milliseconds=1)


@dataclass
class _WatchTurn:
    """The root lineage from a proved recorded watch callback to its own timed end.

    One model response with several tool calls is recorded as one row per call, each parented to the one before, and
    each result parented to its own call: a small tree, not a chain. So a lineage assistant row that carries tool
    calls opens them as pending calls of its message, and a root tool result whose parent is its source and names a
    pending call links under every rule a row of the lineage keeps, answers that call, and continues the lineage. A
    new message before every call is answered, or any row the lineage cannot take, drops it; the end needs every call
    answered. The reader never hands it a 2.1.358 tool start that _Reader.call_start_accepted takes (a uuid-less row
    the lineage's rows parent across); every other start reaches it and drops it."""

    prompt: str
    parent: str | None
    latest: datetime
    answered: bool = False
    pending: dict = field(default_factory=dict)  # a calling row's uuid -> [its message id, its calls not answered]
    early: datetime | None = None  # after a deferred-tools record: the earliest its assistant child may be stamped
    version: str = TYPED_PASTE_VERSION  # the callback's own version: every row of its lineage carries it
    answer_ended: bool = False
    awaiting_reminder_end: bool = False
    awaiting_route: bool = False  # the retained parent cannot link or close until OrdinaryBookkeeping judges it

    def linked(self, row, at, session, *, parent=None):
        parent = self.parent if parent is None else parent
        return (self.parent is not None and not self.awaiting_route and row.get('version') == self.version
                and linked_root(row, session) and row.get('session_id', session) == session
                and row.get('parentUuid') == parent and native_task_id(row.get('uuid'))
                and row['uuid'] != parent and dated_row(at, row) is not None
                and at >= (self.early if self.early is not None and row.get('type') == 'assistant' else self.latest))

    def advance(self, row, at, session):
        kind = row.get('type')
        if kind not in ('assistant', 'user', 'attachment', 'system'):
            if kind == 'derived-from' or kind not in ('queue-operation', *DATA_FLOW_ROWS, *INPUT_IGNORED):
                self.parent = None
            return
        call = row.get('parentUuid')
        if (kind == 'user' and call in self.pending and row.get('sourceToolAssistantUUID') == call
                and root_tool_result(row) is not None):
            if not self.linked(row, at, session, parent=call) or row.get('promptId') != self.prompt:
                self.parent = None
                return
            self.pending[call][1] -= 1
            if not self.pending[call][1]:
                del self.pending[call]
            self.parent, self.latest, self.early = row['uuid'], at, None
            self.answer_ended = False
            return
        message = row.get('message') if isinstance(row.get('message'), dict) else {}
        reminder = kind == 'user' and self.answer_ended and not self.pending and _meta_user_text(row)
        if (not self.linked(row, at, session)
                or kind == 'user' and not reminder and (root_tool_result(row) is None
                    or row.get('promptId') != self.prompt or row.get('sourceToolAssistantUUID') != self.parent)
                or kind == 'assistant' and any(owner != message.get('id') for owner, _ in self.pending.values())):
            self.parent = None
            return
        self.parent = row['uuid']
        self.latest = at
        self.early = at - DEFERRED_TOOLS_SKEW if deferred_tools_record(row) else None
        self.answered |= kind == 'assistant'
        self.answer_ended = kind == 'assistant' and message.get('stop_reason') == 'end_turn'
        if reminder or self.answer_ended:
            self.awaiting_reminder_end = reminder
        content = message.get('content') if kind == 'assistant' else None
        calls = sum(1 for block in content if isinstance(block, dict) and block.get('type') == 'tool_use') \
            if isinstance(content, list) else 0
        if calls:
            self.pending[row['uuid']] = [message.get('id'), calls]

    def ends(self, row, at, session):
        return (self.answered and not self.awaiting_reminder_end and not self.pending and self.linked(row, at, session)
                and type(row.get('durationMs')) is int and row['durationMs'] > 0)


class _Reader(JsonLinesReader):
    parse_snapshot = staticmethod(claude_record.parse)
    kinds = ('assistant', 'queue-operation', 'system', 'user')
    label = "Claude Code"
    clock = staticmethod(_wall_clock)  # the notice grace is judged on this clock alone; a test injects its own
    reading_fingerprint = staticmethod(children_fingerprint)

    @property
    def tools_known(self):
        """The stored value, false wherever any part of the record left the tools unknown; false too while a measured
        Remote Control row stands kept apart (counted_remote_rows), unless a lifted reading suspends those (state)."""
        return self.__dict__.get('tools_known', True) and not self.__dict__.get('counted_remote_rows')

    @tools_known.setter
    def tools_known(self, value):
        """Every place that holds the tools unknown, counted, so the progress walk knows a row it took held something
        unknown even where the tools were already unknown before it (Progress). The value stays where it always was,
        in the reader's own attributes; the property, a data descriptor, only counts."""
        if value is False:
            self.__dict__['unknown_marks'] = self.__dict__.get('unknown_marks', 0) + 1
        self.__dict__['tools_known'] = value

    @classmethod
    def for_snapshot(cls, record, snapshot):
        """A reader that walked this exact snapshot, without adding another retained cache."""
        kept = snapshot.readers.get(cls)
        return (kept[0] if kept is not None and kept[1:] == (len(snapshot.rows), len(snapshot.skipped))
                else cls(record, snapshot))

    @classmethod
    def read_snapshot(cls, record, snapshot, binding=UNBOUND):
        """JsonLinesReader.read_snapshot's own walk and cache, with each Monitor callback turn's completion and
        success standing only where this reading proves its owner and launch again. A bound reading keeps a reader
        of its own beside the unbound one, keyed by its binding."""
        key = (cls, binding.key) if binding.key else cls
        previous = snapshot.readers.get(key)
        rows = snapshot.rows
        if previous is None:
            reader = cls(record, snapshot, binding)
            if not isinstance(rows, list):
                rows = rows[:]
        else:
            reader, count, skipped = previous
            reader.take_numbered_rows(rows[count:], snapshot.skipped[skipped:])
            reader.task_queue.bind_snapshot(snapshot)
            reader.unread_stops = _unread_stops(reader.task_queue, snapshot)
        tail_clear = reader.refresh_tail(snapshot, rows)
        if _held(record, snapshot) and snapshot.ends_newline:
            snapshot.readers[key] = reader, len(snapshot.rows), len(snapshot.skipped)
        read = reader.state()
        state = replace(read, projection_usage=claude_record.projection_usage(snapshot))
        if (closed := getattr(read, '_closed_history', None)) is not None:
            object.__setattr__(state, '_closed_history', closed)  # private, as the marks below
        for mark in ('_background_notices', '_background_blocker', '_unread_restart', '_progress', '_refresh_background'):
            if (value := getattr(read, mark, None)) is not None:
                object.__setattr__(state, mark, value)
        refused = reader.open.get('limit_refused') if reader.open is not None else None
        if (refused is not None and state.turn_open is True and state.pending_tools == () and not state.active_tools
                and not state.open_tool and not reader.live_tools):
            # Kept out of normal state serialization and comparisons, as the refresh close below.
            object.__setattr__(state, '_limit_refused', refused)
        elif (refused is not None and state.turn_open is True and not state.open_tool and not reader.live_tools
              and (notices := getattr(read, '_background_notices', None)) is not None
              and _tools_are_tasks(state, notices.tasks)):
            # For a person's wall move alone: the same checked refusal, its one clause on background work replaced
            # by the full background-notice proof (BackgroundNotices), which the move completes or holds.
            object.__setattr__(state, '_wall_limit_refused', refused)
        if reader.refresh_closed is not None and not reader.mixed_remote:
            turn, given, _ = reader.refresh_closed
            # Keep this evidence out of normal state serialization and comparisons.
            object.__setattr__(state, '_refresh_close', _RefreshClose(turn, given, tail_clear))
            if 'root-turn' in binding.gates:  # the reading's admitted release proves its closes as the measured one's
                object.__setattr__(state, '_refresh_version', binding.version)
        turns = [replace(turn, successful=None) if turn.index in reader.unproved_turns else turn
                 for turn in reader.turns]
        if state.completed_turns and state.completed_turns[-1].index == len(reader.turns):
            turns.append(state.completed_turns[-1])
        return state, turns

    def monitor_proof(self):
        """(launch unproved, owner unproved) for the Monitor callbacks read so far, proved again now: the owner from
        the record as read, the launch from the saved launch beside it. Records the turns no proof covers."""
        spans = self.task_queue.monitor_evidence()
        scope = monitor_launch_scope(self.record) if spans or self.carrier_turns else None
        launch = [span for span in spans if not launch_window_owns(span, scope)]
        owner = [span for span in spans if not self.task_queue.monitor_owned(span)]
        carriers = {index for slot, index in self.carrier_turns
                    if not launch_window_owns(self.task_queue.ledger.consumption_span(slot), scope)}
        self.unproved_turns = frozenset(span.turn for span in launch + owner if span.turn is not None) | carriers
        return bool(launch), bool(owner)

    def __init__(self, record: Path, snapshot=None, binding=UNBOUND):
        if snapshot is None:
            snapshot = self.parse_snapshot(record)
        self.binding = binding  # the reading's admitted release: one immutable value, never looked up again
        self.unterminated = snapshot.last_row[1] if not snapshot.ends_newline and snapshot.last_row else None
        self.ends_newline = snapshot.ends_newline
        self.plan_limit_at = None
        self.provider_error = None  # the provisional failure and its leaf, until later work arrives
        self.orphan_auth = None
        self.sidechain_ends = set()
        self.subagent_turns = 0
        self.textless_dequeue = _TextlessDequeue()
        self.scheduled_fire = _ScheduledFire(Path(record).stem)
        self.scheduled_text = None  # this row's text where it is a scheduled task's measured prompt
        self.queue_slots = []  # FIFO, including returned drafts and consumed echo identities
        self.queue_version = None
        self.queued_compaction = None
        self.last_queued_compaction = None  # dequeue time of the last completed pair
        self.hold = None  # the open QueueHold of queued input whose text is not recorded
        self.closed_holds = []  # (opened, closed) of each hold a completed turn settled, checked against launches
        self.since_empty = [0, 0]  # enqueues and departures since the record last proved the queue empty
        self.after_dequeue = None  # a textless dequeue that the very next row may show was a notice's
        self.unaccounted = None  # a row the hold could not account for while none was open; any later hold keeps it
        self.background = BackgroundBash(record, binding)
        self.task_queue = TaskNoticeQueue(self.background)
        self.task_queue.ledger.launches = claude_record.launch_times(record, snapshot)
        self.task_queue.bind_snapshot(snapshot)
        self.unproved_turns = frozenset()  # Monitor callback turns the latest state reading could not prove
        self.carrier_turns = []  # (slot, turn index) of each ended turn a held carrier opened
        self.refresh_closed = None  # the last closed turn, its dated input and its exact duration row
        self.refresh_suffix = None  # (exact duration, last proved physical line) across appends
        self.refresh_history_note = False  # tool evidence may read a measured history note as inert for this gate
        self.bash_relaunch = BashRelaunchQueue(self.background)
        self.grouped = GroupedRestart(self.background)  # a 2.1.351 restart's grouped stop, proved at every state()
        self.ordinary = OrdinaryBookkeeping(record.stem)  # unproved bookkeeping holds the tools unknown
        self.watch_completion = WatchCompletionQueue(self.background)
        # The row each relaunch exit and watch completion opened and failed at, by ordinal (BackgroundNotices).
        self.bash_relaunch.position = self.watch_completion.position = lambda: self.task_queue.ledger.count
        self.children = Children(record, binding)
        self.started_calls = set()  # keep the ids after a join, even after the ordinary result
        self.metadata_session = None
        self.remote_control_startup = _RemoteControlStartup(record.stem, binding)
        self.remote_input = _RemoteTypedInput(record.stem, binding)
        # A restart opening's own Remote Control input: its event rows, unknown tools until the launch proves them at a
        # reading (restart_opening_verdicts); the record's half is walked here, the launch's is read at every state().
        self.opening = _RestartOpeningInput(record.stem, binding)
        self.opening_events = set()
        self.mixed_remote = False  # the measured mixed Remote Control input row: a named hold for the record's life
        # The record lines of the measured Remote Control rows (counted_remote_row): the tools stay unknown for every
        # reading while any stands (tools_known), save the counted decision's own under a settlement (LIFT_REMOTE).
        self.counted_remote_rows = []
        self.walls = []
        self.extra_usage = []
        # Usage outside any open turn, by its step's key in first-seen order: (tokens, time, model). An unreadable line
        # there is one step of unknown usage. Never added to a turn of the conversation (law: every-turn-accounted).
        self.unassigned = {}
        self.unread_steps = 0  # unreadable lines and rows not taken, each one step of unknown usage
        self.cache_calls = _CacheCalls(Path(record).stem)
        self.turn_steps = set()  # every step key a turn has counted: never counted again outside it
        self.notice_input = None  # accounting candidate only: a notice cannot open a turn
        self.chain_tip = None  # (uuid, time) of the last complete main-chain row of this session, where proved
        self.chain_parent = None  # the chain tip before the row being taken
        self.after_refusal = None  # the row being taken follows a proved refusal through uuid-less queue rows alone
        self.notice_unanswered, self.notice_at = False, None  # a notice no assistant row has followed, and its time
        self.watch_input_id = None  # input identity is distinct from a person's prompt or a receipt
        self.refresh_watch_receipt = None  # exact callback root, its native task, and the completion enqueue
        # The open turn's measured progress (Progress), walked with the rows (take_numbered_rows): the turn it
        # belongs to, the last measured step's time, sequence and line, whether its time is trusted and its tail
        # known, and whether an unmeasured change has spent it for the rest of the turn.
        self.progress_turn = None
        self.progress_at = self.progress_line = None
        self.progress_sequence = 0
        self.progress_trusted = self.progress_tail = True
        self.progress_spent = False
        # On a snapshot that does not end its last line, the line number of its last decoded row: the row the walk
        # holds unfinished for progress alone, by its place in the record, as a cold walk has it, so the same bytes
        # give the same mark whichever cache served the rows. Readers are carried over an append only between
        # newline-ended readings, so a reader that walks an unfinished snapshot is never carried.
        self.progress_unfinished = snapshot.last_row[0] if not snapshot.ends_newline and snapshot.last_row else None
        super().__init__(record, snapshot)
        self.unread_stops = _unread_stops(self.task_queue, snapshot)

    def refresh_tail(self, snapshot, rows) -> bool:
        previous, self.refresh_suffix = self.refresh_suffix, None
        if self.refresh_closed is None or not snapshot.ends_newline:
            return False
        _, _, duration = self.refresh_closed
        line = snapshot.line_count
        prior_line = previous[1] if previous is not None and previous[0] is duration else None
        index = len(rows)
        while line != prior_line:
            if not index:
                return False
            index -= 1
            number, row = rows[index]
            if number != line:
                return False  # an unreadable or otherwise skipped physical line in the suffix
            if row is duration:
                break
            if not _refresh_bookkeeping(row, self.record.stem, duration['uuid']):
                return False
            line -= 1
        self.refresh_suffix = duration, snapshot.line_count
        return True

    def known_apart_from_remote(self) -> bool:
        """Whether every tool activity is classified but for the measured Remote Control rows (counted_remote_rows)."""
        return self.__dict__.get('tools_known', True)

    def state(self, *, launched_at=None, read_history_note=False, counted=None, restart=None, lift_remote=False):
        """LIFT_REMOTE, given by the counted decision's own disposable readings alone where a settlement was read,
        reads the measured Remote Control rows (counted_remote_rows) as waiting input that its counted handoff lifts:
        they do not make the tools unknown in that one reading. Every other reading is unchanged.

        The state, where an event held for a restart opening's proof reads as unknown tools unless its launch
        window proves it the opening's own (restart_opening_verdicts), read fresh at each reading. Where ordinary
        bookkeeping stands unproved (OrdinaryBookkeeping), the tools read as unknown too. COUNTED is for the automatic
        counted decision's own disposable reading alone (_counted_owned). RESTART, for the move's and the counted
        decision's own disposable reading alone, names the stopped notices a machine restart settles
        (claude_restart.settle): never given to a shared reading."""
        if lift_remote and self.counted_remote_rows:
            kept, self.counted_remote_rows = self.counted_remote_rows, []
            try:
                return self.state(launched_at=launched_at, read_history_note=read_history_note, counted=counted,
                                  restart=restart)
            finally:
                self.counted_remote_rows = kept
        held = self.tools_known and bool(self.opening_events)
        if held:
            found = SimpleNamespace(opening=(tuple(self.opening.candidates), tuple(self.opening.activity), ()))
            held = not self.opening_events <= restart_opening_lines(self.record, found, self.binding)
        held = held or self.tools_known and bool(self.ordinary.held())
        if not held:
            return self.with_progress(self._state(launched_at=launched_at, read_history_note=read_history_note,
                                                  counted=counted, restart=restart))
        self.tools_known = False
        try:
            state = self._state(launched_at=launched_at, read_history_note=read_history_note, counted=counted,
                                restart=restart)
        finally:
            self.tools_known = True
        return self.with_progress(state)

    def with_progress(self, state):
        """The reading with the open turn's measured progress marked on it (Progress), where it has one. A line held
        after the step, unproved ordinary bookkeeping or a restart opening's event, leaves the tail unknown."""
        if state.turn_open is not True or (mark := self.progress_mark()) is None:
            return state
        if mark.tail_known and any(line > mark.line for line in (*self.ordinary.held(), *self.opening_events)):
            mark = replace(mark, tail_known=False)
        object.__setattr__(state, '_progress', mark)  # private, as the marks below
        return state

    def grouped_causes(self) -> tuple:
        """The hold causes of this record's 2.1.351 grouped stops (GroupedRestart), proved again at this reading
        (grouped_restarts_proved): none where there is none, or every one is proved."""
        grouped = self.grouped
        if not grouped.unknown:
            return ()
        proved = (grouped_restarts_proved(self.record, tuple(grouped.completed), self.binding) if grouped.completed
                  else frozenset())
        return _grouped_causes(grouped.pending or grouped.failures, grouped.completed, proved)

    def _state(self, *, launched_at=None, read_history_note=False, counted=None, restart=None):
        # A root queue item a child carried is proved from the child records, read stably beside the record at each
        # reading and only where a held item was removed so (TaskNoticeQueue.child_delivery_span).
        self.task_queue.child_deliveries = (
            child_deliveries(self.record) if any(hold.slot is not None and hold.slot.handoff is not None
                                                 for hold in self.task_queue.holds.values()) else None)
        notices = self.task_queue.stopped
        def joined():
            return (claude_watch.joined_launches(self.record, self.binding, 'bash-restart') if self.binding.key
                    else claude_watch.joined_launches(self.record))
        scope = joined() if notices or self.bash_relaunch.unknown else None
        grouped = self.grouped_causes()
        inventory = self.background.watch_inventory(launched_at)
        boundary, settled, settled_calls, restarts = None, set(), set(), set()
        if scope is not None:
            launch, history = scope
            if launch['resume'] == self.record.stem and len(history) >= 2:
                boundary = history[-1][0]
                settled, settled_calls = claude_watch.scoped_stops(self.record, self.background, notices, history,
                                                                   inventory=inventory)
                # Each reading proves a restart watch again beside the record; the cached walk holds facts alone.
                facts = self.bash_relaunch.restart_facts()
                restarts = (claude_watch.restart_watches(self.record, facts, launch, history, inventory=inventory)
                            if facts else set())
                if joined() != scope:
                    boundary, settled, settled_calls, restarts = None, set(), set(), set()
        # A machine restart's settled notices (claude_restart.settle), each (its index in NOTICES, its call), all or
        # none, and only where the launch scope above was proved: their notices count as settled and their tasks
        # leave this reading's tool projection. No task, notice or other settlement is changed.
        restart_stops, restart_calls = set(), set()
        if (restart and boundary is not None
                and all(type(index) is int and 0 <= index < len(notices) and notices[index][1] == call
                        and index not in settled for index, call in restart)):
            restart_stops, restart_calls = {index for index, _ in restart}, {call for _, call in restart}
        unsettled_stops = len(notices) - len(settled) - len(restart_stops)
        stopped = unsettled_stops != 0
        bash_unknown = self.bash_relaunch.unresolved(boundary, settled_calls, restarts) or bool(grouped)
        root = super().state()
        if self.open is not None and (starts := self.open.get('call_starts')):
            # Active until the block arrives. Only the block can open a result, a watch or an accounting entry.
            first = next(iter(starts.values()))
            root = replace(root, pending_tools=None if root.pending_tools is None else
                           root.pending_tools + tuple(tool.name for tool in starts.values()),
                           active_tools=root.active_tools + tuple(starts.values()),
                           open_tool=root.open_tool or first.name,
                           open_tool_since=root.open_tool_since if root.open_tool else first.started)
        # The native view ('ended-native') is applied last, to the tool projection alone: every reading below, turn
        # closure, watch completion, the queue and its holds, reads the view as before. Both views come from one
        # reading of the children: their paths, leaves, launch, errors and extra work.
        expiry = self.task_queue.expiry_spans()
        expiry_scope = monitor_launch_scope(self.record) if expiry else None
        absorbed_calls = self.absorbed_bash_calls(expiry_scope)
        if absorbed_calls or any(self.background.native_ended(task) for task in self.background.tasks.values()):
            base, native = self.children.project(root, self.background, INPUT_IGNORED, ai_title,
                                                 launched_at=launched_at, settled_watches=settled_calls | restart_calls,
                                                 pair=True,
                                                 absorbed_calls=absorbed_calls, sources=counted is not None)
        else:
            base, native = self.children.project(root, self.background, INPUT_IGNORED, ai_title,
                                                 launched_at=launched_at, settled_watches=settled_calls | restart_calls,
                                                 sources=counted is not None), None
        child_doubt = self.children.added_doubt  # this projection's own, before any other projection runs
        state = replace(base, walls=tuple(self.walls), input_id=self.watch_input_id)
        base_pending, tools_held = state.pending_tools, False
        if self.refresh_history_note and not read_history_note:
            state = replace(state, pending_tools=None)
            tools_held = True
        startup = self.remote_control_startup
        if (self.remote_input.pending
                or self.metadata_session is not None and self.children.sessions != {self.metadata_session}
                or startup.linked and self.children.sessions - {startup.session}):
            state = replace(state, pending_tools=None)
            tools_held = True
        if state.queue_error is None and any(slot.uncertain and slot.phase in ('queued', 'pending')
                                             for slot in self.queue_slots):
            state = replace(state, queue_error='unknown queue operation')
        monitor_held, owner_failed = self.monitor_proof()
        # A discharged hold or a settlement's turn outside one launch; 2.1.358's settled finished child notices are
        # read under their own bound scope, every other span under the unbound one, a span in both under both.
        others, children = self.task_queue.expiry_parts()
        child_scope = child_launch_scope(self.record, self.binding) if children else None
        pairs = self.task_queue.paired_spans()
        pair_held = paired_launch_held(self.record, self.binding, pairs)
        expiry_held = (launch_window_held(others, expiry_scope) or launch_window_held(children, child_scope)
                       or pair_held)
        proof_causes = ((UNPROVED_MONITOR_LAUNCH,) if monitor_held else ()) + (
            ('monitor-callback-owner-unproved',) if owner_failed else ()) + (
            ('consumption-launch-unproved',) if expiry_held else ())
        owner_failed = owner_failed or expiry_held
        if self.unproved_turns:
            state = replace(state, completed_turns=tuple(turn for turn in state.completed_turns
                                                         if turn.index not in self.unproved_turns))
        state = self.retire_consumed(state, expiry_scope)
        if restart_stops:
            state = settled_carriers(state, [notices[index] for index in restart_stops])
        state, unrecorded = self.held_unrecorded(state)
        other_notice = (self.task_queue.causes - {'stopped'} or self.task_queue.pending is not None
                        or self.task_queue.callback is not None or monitor_held or owner_failed)
        other_queue = (other_notice or self.bash_relaunch.pending or bash_unknown
                       or self.watch_completion.waiting or self.watch_completion.unknown)
        own_completion = (None if stopped or self.bash_relaunch.pending or bash_unknown or monitor_held or owner_failed
                          or self.watch_completion.waiting or self.watch_completion.unknown
                          else own_watch_completion(state, self.task_queue, self.background))
        closed = None
        live = (self.bash_relaunch.pending or bash_unknown or self.watch_completion.waiting
                or self.watch_completion.unknown or monitor_held or owner_failed)
        tools_other, queue_error_before = tools_held, state.queue_error  # before the queue's own doubt below
        if stopped or other_queue:
            # A bridged seat's ordinary exit that did not settle keeps the stopped notice's own name (bridged_only).
            bridged = self.bash_relaunch.bridged_only(boundary, settled_calls, restarts)
            named = stopped and not (other_notice or self.bash_relaunch.pending or bash_unknown and not bridged
                                     or self.watch_completion.waiting or self.watch_completion.unknown)
            monitor = (not stopped and not self.bash_relaunch.pending and not bash_unknown
                       and not self.watch_completion.waiting and not self.watch_completion.unknown
                       and not owner_failed and self.task_queue.monitor_launch_unproved(monitor_held))
            reason = STOPPED_RESUME if named else (UNPROVED_MONITOR_LAUNCH if monitor else
                                                 'task notification queue unresolved')
            if (not live and not tools_held and state.queue_error is None and state.queued == ()
                    and state.turn_open is False and not unrecorded and not self.mixed_remote and self.ends_newline):
                closed = self.closed_history(notices, scope, boundary, settled, settled_calls, launched_at, reason)
            state = replace(state, pending_tools=None, queue_error=state.queue_error or reason)
            tools_held = True
        if self.answering_notice():
            state = replace(state, turn_open=None)
        if self.open is None and self.orphan_auth:
            state = replace(state, failure=self.orphan_auth)
        absorbed = None if self.unterminated is not None else self.watch_completion.absorbed_watch()
        if (self.unterminated is None and pairs and not pair_held and len(pairs) == len(self.task_queue.paired)):
            pair = self.task_queue.paired[-1]
            if absorbed is None or absorbed.enqueued_at < pair.notice.at:
                task = pair.task
                absorbed = AbsorbedWatch(task.task, task.watch.output, task.called_at, task.acknowledged_at,
                                         pair.notice.at, task.watch.cwd)
        held = MIXED_REMOTE_INPUT if self.mixed_remote else None
        queue_holds = (_queue_hold_details(self.task_queue, self.bash_relaunch, self.watch_completion,
                                          stopped=unsettled_stops, boundary=boundary, settled_calls=settled_calls,
                                          launch_checked=True, also=proof_causes, restarts=restarts,
                                          grouped=grouped)
                       if stopped or other_queue else ())
        unread = self.unread_stops if queue_holds else ()
        if unread:
            queue_holds += (GROUPED_UNREAD,)
            if (len(unread) == 1 and not stopped and not live and not queue_error_before
                    and self.task_queue.hold_details() == ['recorded-carrier-unmatched']
                    and len(self.task_queue.raises) == 1):
                state = replace(state, queue_error=GROUPED_UNREAD)
            else:
                state = replace(state, queue_error=f'{state.queue_error} + {GROUPED_UNREAD}')
        error_hold = self.open.get('error_hold') if self.open is not None else None
        if ((self.plan_limit_at is not None or self.provider_error is not None) and self.ends_newline
                and state.queued == () and state.pending_tools == () and state.queue_error is None
                and held is None and not unrecorded):
            if self.provider_error is None:
                terminal = self.turn(self.open, self.plan_limit_at, end_reason='usage_limit_reached')
                state = replace(state, ended_at_limit=True)
            else:
                failure, _ = self.provider_error
                terminal = self.turn(self.open, failure.at, end_reason=failure.code, failure=failure)
                state = replace(state, failure=failure)
            state = replace(state, turn_open=False, turns=len(self.turns) + 1,
                            completed_turns=(*state.completed_turns, terminal))
            error_hold = None
        if native is not None:  # the tools alone; a hold set above keeps its pending_tools unknown
            state = replace(state, active_tools=native.active_tools,
                            pending_tools=state.pending_tools if tools_held or state.pending_tools != base_pending
                            else native.pending_tools)
        watched = own_completion is not None or any(tool.inbox_watch_started is not None for tool in state.active_tools)
        if (self.extra_usage or absorbed is not None or held is not None or queue_holds or error_hold or unrecorded
                or self.unassigned or watched):
            state = _ClaudeState(**vars(state), extra_usage=tuple(self.extra_usage), absorbed_watch=absorbed,
                                 input_hold=held, queue_holds=queue_holds, error_hold=error_hold,
                                 own_watch_completion=own_completion,
                                 unrecorded_hold=unrecorded,
                                 unrecorded_queued=(state.queued or ()).count(UNRECORDED) if unrecorded else 0,
                                 unassigned_usage=self.unassigned_turns(),
                                 watch_calls=inventory if watched else None)
        if (closed is not None and state.turn_open is False and state.queued == () and error_hold is None
                and held is None and absorbed is None and own_completion is None
                and state.queue_error == closed.reason
                and queue_holds == (f'stopped notice: carrier-unsettled ({closed.stops})',)):
            # Kept out of normal state serialization and comparisons, as the refresh close (read_snapshot).
            object.__setattr__(state, '_closed_history', closed)
        tools_doubt = state.pending_tools is None and state.queue_error is None and not (stopped or other_queue)
        if stopped or other_queue or tools_doubt:
            blocker = next((name for name, holds in (
                ('another tool reading holds', tools_other), ('an unknown queue operation', queue_error_before),
                ('an unfinished row', not self.ends_newline), ('queued input', state.queued != ()),
                ('unrecorded queued input', unrecorded), ('mixed Remote Control input', held is not None),
                ('an unmeasured provider error', error_hold is not None),
                ('a Monitor or launch-window doubt', monitor_held or owner_failed),
                ("a child's work or doubt", child_doubt)) if holds), None)
            if blocker is not None:
                background = blocker
            elif tools_doubt:
                background = self.discharged_notices(state, base, settled_calls, scope)
            else:
                background = self.background_notices(state, base, settled, settled_calls, scope, boundary,
                                                     restarts)
            mark = '_background_blocker' if isinstance(background, str) else '_background_notices'
            object.__setattr__(state, mark, background)  # private, as the marks above
        # Only an exact counted handoff can spend this evidence. A queue hold
        # may hide the pending list. Preserve the root/child distinction from
        # this very projection, before any idle or screen exception is applied.
        if ((state.active_tools or state.pending_tools is None or held) and not tools_other and not child_doubt
                and not root.active_tools and root.open_tool is None and not self.live_tools
                and not self.pending and self.ends_newline and not monitor_held and not owner_failed
                and not self.background.calls and not self.background.unbound and not self.background.early
                and not self.background.unknown_calls and not grouped and not unread and self.tools_known
                and self.task_queue.callback is None and not self.unproved_turns
                and self.unterminated is None and base.pending_tools is not None and not bash_unknown):
            object.__setattr__(state, '_refresh_background', state.active_tools)
        if counted is not None:
            # The automatic counted decision's own disposable reading alone: the same projection, where the
            # earlier launches' own unfinished work is positively proved (_counted_owned). Never on a shared reading.
            found = self._counted_owned(counted, state, child_doubt, bash_unknown, boundary, settled_calls, restarts)
            settled_tasks = restart_calls if len(counted) > 2 and counted[2] is not None else frozenset()
            owned, mapped = found if found is not None else (None, ())
            if (owned is not None and (state.active_tools or state.pending_tools is None or held)
                    and not tools_other and not root.active_tools and root.open_tool is None and not self.live_tools
                    and not self.pending and self.ends_newline and not monitor_held and not owner_failed
                    and not self.background.calls and not self.background.unbound and not self.background.early
                    and not self.background.unknown_calls and not grouped and not unread and self.tools_known
                    and self.task_queue.callback is None and not self.unproved_turns and self.unterminated is None
                    and (base.pending_tools is not None
                         or self._counted_pending_known(root, mapped, settled_tasks))):
                object.__setattr__(state, '_counted_background', (state.active_tools, owned))
        if (unread and state.queue_error == GROUPED_UNREAD and not tools_other and not child_doubt
                and not unrecorded and not held and not error_hold and not absorbed and not own_completion
                and self._only_unread_stop(state, unread[0])):
            earliest = min(self.background.tasks[k[1]].called_at for k in unread[0].kills)
            object.__setattr__(state, '_unread_restart', (unread[0], earliest))
        return state

    def _counted_pending_known(self, root, mapped, settled=frozenset()):
        """Whether the base reading's unknown pending tools come from nothing but the tasks of the unresolved exits the
        counted projection mapped (MAPPED, their calls): a task whose exit is unresolved reads as unknown, and that
        exit is exactly what the projection proved. Any other cause, the root's own tools, an unbound, early or
        unknown call, or a child projection in any doubt, keeps them unknown.

        Where the decision read a machine restart's settlement: SETTLED, the calls of the tasks it settled, count as
        ended, since the settlement is the proof of their end; and the children's doubt, where owned_agents settled
        all of it by the boot (Children.boot_attributed), keeps nothing unknown. Any other task in phase unknown keeps
        pending unknown."""
        found = self.children.extra_sources
        if (root.pending_tools is None or self.background.unbound or self.background.early
                or self.background.unknown_calls or found is None
                or found[0] and not (settled and self.children.boot_attributed)):
            return False
        unknown = [task for task in self.background.task_states() if task.phase == 'unknown']
        attributed = bool(settled) and self.children.boot_attributed
        return ((bool(unknown) or attributed)
                and all(task.call in mapped or task.call in settled for task in unknown))

    def _counted_owned(self, counted, state, child_doubt, bash_unknown, boundary, settled_calls, restarts):
        """For the automatic counted decision's own disposable reading alone: (the active tools of STATE that are
        positively the seat's own unfinished background work, set aside by that decision alone, the calls of the
        unresolved exits it mapped), or None where any doubt stands. COUNTED is the ship's proof
        (earlier_launches.Proof) with the current launch's start (launched).

        - A root background shell of an earlier launch of this record: one acknowledged task, of a known call, dated
          and valid, called inside exactly one earlier window (a watch call among them: never this launch's watch).
        - A root background shell of this launch that runs no watch: the seat's own (its wrappers among them).
        - An Agent of an earlier launch, positively owned (Children.owned_agents); any other child doubt holds.
        - An unresolved shell exit is admitted only where it maps exactly to such an acknowledged root call inside the
          window of the launch the teardown record names (Proof.ended), with every time of it dated and inside it;
          any other exit, a restart watch's or an undated one, holds. Its task's own unknown phase is that exit's
          (_counted_pending_known).
        Every other active tool stays, judged as before."""
        proof, launched = counted[:2]
        boot = counted[2] if len(counted) > 2 else None  # (the boot's start, P) where a settlement was read
        agents, mapped = (), set()
        if child_doubt:
            agents = self.children.owned_agents(proof, self.record.stem, boot)
            if agents is None:
                return None
        if bash_unknown:
            if self.grouped.unknown or proof.ended is None:
                return None
            lower, upper = proof.ended
            failed = [failure for failure, _ in self.bash_relaunch.failures]
            for exit, at in self.bash_relaunch.unresolved_exits(boundary, settled_calls, restarts):
                task = exit.task
                if (not any(exit is failure for failure in failed) or self.background.tasks.get(task.call) is not task
                        or task.invalid or task.undated_evidence or task.call in self.background.unknown_calls
                        or task.acknowledged_at is None or task.kind != 'Bash'
                        or any(when is None or not lower <= when < upper
                               for when in (at, exit.at, task.called_at, task.started, task.acknowledged_at))
                        or any(when is not None and not lower <= when < upper
                               for when in (task.latest, task.other_evidence_at))):
                    return None
                mapped.add(task.call)
        owned = list(agents)
        for task in self.background.task_states():
            if task.phase in ('ended', 'ended-by-relaunch', 'ended-by-relaunch-after-unreadable-evidence'):
                continue
            tool = ActiveTool('Bash', task.started, task.inbox_watch_started)
            if tool not in state.active_tools:
                continue
            sound = (self.background.tasks.get(task.call) is task and task.kind == 'Bash' and not task.invalid
                     and not task.undated_evidence and task.call not in self.background.unknown_calls
                     and task.acknowledged_at is not None and task.called_at is not None)
            earlier = proof.window(task.called_at) if sound else None
            if (earlier is not None and proof.window(task.started) == earlier
                    and proof.window(task.acknowledged_at) == earlier):
                owned.append(tool)
            elif (sound and task.inbox_watch_started is None and launched <= task.called_at
                  and launched <= task.started):
                owned.append(tool)
        return tuple(owned), frozenset(mapped)

    def _only_unread_stop(self, state, stop):
        """Private evidence for a counted crew handoff. Keep the public tools and queue unknown."""
        bg = self.background
        if (not state.completed_turns or not state.completed_turns[-1].timed
                or not any(turn.timed and turn.ended == stop.ended for turn in state.completed_turns)
                or (stop.carrier != self.task_queue.ledger.count
                    and (not state.completed_turns[-1].started or state.completed_turns[-1].started < stop.written))
                or not self.tools_known or self.live_tools or self.pending or self.unproved_turns
                or state.open_tool or state.turn_open is not False or state.failure
                or state.pending_tools is not None or self.grouped.unknown or self.bash_relaunch.unknown
                or bg.unknown_calls or bg.unbound or bg.early or bg.calls or self.task_queue.callback
                or self.task_queue.pending or self.task_queue.provisional_owners or self.task_queue.stopped
                or len(state.active_tools) != len(stop.kills)
                or any(tool.name != 'Bash' for tool in state.active_tools)):
            return False
        # A textless dequeue leaves candidate history. Only the exact grouped enqueues,
        # in order, may remain there. Matching their text alone cannot identify an input.
        listed = [slot for slot in self.queue_slots if slot.phase in ('queued', 'pending')]
        if (self.unaccounted or self.since_empty[0] != self.since_empty[1]
                or any(slot.uncertain or slot.phase != 'pending' or slot.enqueue is None
                       or not slot.enqueue.exact for slot in listed)
                or tuple(slot.text for slot in listed) != state.queued
                or [slot.enqueue.index for slot in listed] != [*(k[0] for k in stop.kills), stop.aggregate]):
            return False
        if {t.call for t in bg.tasks.values() if t.phase != 'ended'} != {k[1] for k in stop.kills}:
            return False
        for ordinal, call, identity, at in stop.kills:
            task = bg.tasks[call]
            kill, later = bg.unread_kills.get(call, (None, ()))
            if (task.version != GROUPED_VERSION or task.kind != 'Bash' or task.task != identity
                    or bg.task_calls.get(identity) != call or task.phase != 'unknown' or task.undated_evidence
                    or task.called_at is None or task.acknowledged_at is None
                    or not task.called_at <= task.acknowledged_at <= stop.ended
                    or kill != ordinal or task.other_evidence_at is None or task.other_evidence_at > stop.written
                    or any(item not in (('unparsed-task-notification', stop.aggregate),
                                        ('held-task-notification', stop.carrier)) for item in later)):
                return False
        return True

    def _wall_basis(self, state):
        """The placement both wall-move proofs share: (placed, uuid lines) from the snapshot this queue walked, by
        ordinal and by unique uuid, never a time; or the name of what else holds the reading."""
        q, bg = self.task_queue, self.background
        snapshot = q._snapshot() if q._snapshot is not None else None
        if (snapshot is None or snapshot.skipped or not snapshot.ends_newline
                or len(snapshot.rows) != q.ledger.count):
            return 'an unread or unplaced row'
        if not self.tools_known:
            return 'unknown tool rows'
        if self.grouped_causes():
            return 'an unproved grouped restart'
        if bg.unbound or bg.early or bg.unknown_calls:
            return 'an unbound, early or unknown call'
        if state.open_tool or self.live_tools:
            return 'an open foreground tool'
        if q.callback is not None:
            return 'an open callback'
        rows = snapshot.rows

        def placed(*ordinals):
            lines = tuple(rows[o - 1][0] if type(o) is int and 0 < o <= len(rows) else None for o in ordinals)
            return None if not lines or None in lines else lines

        uuid_lines = {}
        for number, row in rows:
            uuid = row.get('uuid') if isinstance(row, dict) else None
            if isinstance(uuid, str):
                uuid_lines[uuid] = None if uuid in uuid_lines else number  # a repeated uuid places nothing
        return placed, uuid_lines

    def _slot_item(self, slot, raised, placed, uuid_lines, kind='held'):
        """A held or discharged slot as an item: placed by its raising row, its enqueue, its dequeue or removal, its
        native opener and its attachment (each row it stands on), and proved by its own native link alone."""
        ordinals = [raised, slot.index]
        if slot.position == 'dequeued' and slot.moved_index is not None:
            ordinals.append(slot.moved_index)
        if slot.position == 'removed':
            ordinals.append(slot.removed_index)
        lines = placed(*ordinals)
        for uuid in (slot.opener, slot.recorded_attachment) if slot.opened else ():
            if lines is not None and uuid is not None:
                line = uuid_lines.get(uuid)
                lines = None if line is None else (*lines, line)
        if slot.opened and slot.opener is None:
            lines = None  # opened more than once: no one carrier to place
        # A link proves nothing where any row it rests on, its carrier included, cannot be placed uniquely.
        return BackgroundItem(kind, lines, lines is not None and self._native_link(slot))

    def _wall_tasks(self, base, settled_calls, scope, placed):
        """Every tool the reading shows active, as the registered background Bash tasks of the record's own native
        phases (task_states' dated relaunch view is no end here), each matched to its active tool by identity; with
        the joined launches' previous launch time: (tasks, previous, active), or the name of what else holds."""
        bg = self.background
        active = [task for task in bg.tasks.values()
                  if task.call not in settled_calls and task.phase not in ('ended', 'ended-by-relaunch')]
        for task in active:
            if task.kind != 'Bash' or task.phase not in ('pending', 'unknown'):
                return 'a tool that is no registered background Bash'
        if scope is None and active:  # the joined launches, read as the state reads them, where a task needs them
            scope = (claude_watch.joined_launches(self.record, self.binding, 'bash-restart') if self.binding.key
                     else claude_watch.joined_launches(self.record))
        launch, history = scope if scope is not None else (None, ())
        joined = launch is not None and launch.get('resume') == self.record.stem and len(history) >= 2
        previous, start = (history[-2][0], history[-1][0]) if joined else (None, None)
        inventory = bg.watch_inventory(start)
        tasks = tuple(BackgroundTask(
            (placed(task.call_index) or (None,))[0], (placed(task.ack_index) or (None,))[0],
            task.watch is not None, task.phase, task.called_at,
            previous is not None and task.called_at is not None and task.started is not None
            and previous <= task.called_at < start and previous <= task.started < start,
            task.started, task.inbox_watch_started,
            set(task.evidence_errors) == bg.NATIVE_HELD and not task.undated_evidence
            and task.resume_stopped_at is None) for task in active)
        if not _tools_are_tasks(base, tasks):
            return 'another active tool'  # a child's work or a foreground call beside the background tasks
        return tasks, previous, active, inventory

    def background_notices(self, state, base, settled, settled_calls, scope, boundary,
                           restarts=frozenset()) -> BackgroundNotices | str:
        """Every hold of a reading whose queue is in doubt as placed items, and every active tool as a registered
        background Bash task, for a person's wall move alone (BackgroundNotices); or the name of what else holds it
        (BACKGROUND_BLOCKERS)."""
        basis = self._wall_basis(state)
        if isinstance(basis, str):
            return basis
        placed, uuid_lines = basis
        q = self.task_queue
        items, seen = [], []
        for cause, held, row in q.raises:  # every raise, repeats included: ordinary holds keep the first alone
            if cause == 'stopped':
                continue  # each stopped notice is its own item below
            hold = q.holds.get((cause, held))
            discharged = hold is not None and q.discharged(hold)
            own = q.ledger.slot_at(row)  # the raising enqueue's own slot, judged even where the held one is discharged
            candidates = [slot for slot in ((None if discharged else held), own) if slot is not None]
            if not candidates and not discharged:
                items.append(BackgroundItem('held', placed(row)))
            for slot in candidates:
                if not any(slot is other and row == at for other, at in seen):
                    seen.append((slot, row))
                    items.append(self._slot_item(slot, row, placed, uuid_lines))
        for (cause, notice), carrier in q.provisional_owners.items():
            if not q.ledger.proved(carrier):
                items.append(BackgroundItem('held', placed(*(s.index for s in (notice, carrier) if s is not None))))
        for index, _ in enumerate(q.stopped):
            if index not in settled:
                ordinal = q.stopped_rows[index] if index < len(q.stopped_rows) else None
                items.append(BackgroundItem('stopped', placed(ordinal)))
        if q.pending is not None:
            items.append(BackgroundItem('pending', None, open=True))
        relaunch = self.bash_relaunch
        unresolved = {id(exit) for exit, _ in relaunch.unresolved_exits(boundary, settled_calls, restarts)}
        for (exit, _), ordinal in zip(relaunch.failures, relaunch.failure_rows):
            if id(exit) in unresolved:
                items.append(BackgroundItem('relaunch', placed(exit.opened_row, ordinal)))
        if any(id(exit) in unresolved for exit in relaunch.restarted):
            items.append(BackgroundItem('relaunch', None, open=True))  # a restart watch not proved: never placed
        if relaunch.pending or len(relaunch.failures) != len(relaunch.failure_rows):
            items.append(BackgroundItem('relaunch', None, open=True))
        completions = self.watch_completion
        for _, unproved, ordinal in completions.unproved:
            items.append(BackgroundItem('completion', placed(ordinal, *(c.enqueue_index for c in unproved))))
        if completions.waiting:
            items.append(BackgroundItem('completion', None, open=True))
        if not items:
            return 'no background-notice item'
        found = self._wall_tasks(base, settled_calls, scope, placed)
        if isinstance(found, str):
            return found
        tasks, previous, _, inventory = found
        return BackgroundNotices(tuple(items), tasks, previous, state.queue_error, inventory)

    def discharged_notices(self, state, base, settled_calls, scope) -> BackgroundNotices | str:
        """A reading whose queue is certain and whose tools are unknown only by background Bash of unknown phase, each
        named by exactly one discharged notice of proved native link (the slot's consumption proved, its native
        opener, and its exact task link), for a person's wall move alone: those notices as items, kept for this
        decision only, and every active tool as a task (BackgroundNotices, with no queue reason); or what else holds."""
        basis = self._wall_basis(state)
        if isinstance(basis, str):
            return basis
        placed, uuid_lines = basis
        q = self.task_queue
        if q.pending is not None or q.causes:
            return 'an unknown queue operation'
        found = self._wall_tasks(base, settled_calls, scope, placed)
        if isinstance(found, str):
            return found
        tasks, previous, active, inventory = found
        unknown = {task.call for task in active if task.phase == 'unknown'}
        if not unknown:
            return 'no background task of unknown phase'
        named = {}
        for hold in q.holds.values():
            slot = hold.slot
            if (slot is None or not q.discharged(hold) or hold.cause in q.NAMED | q.ATTRIBUTION
                    or not self._native_link(slot)):
                continue
            notice = queued_task_notice(slot.text)
            if notice is not None and notice.call in unknown:
                named.setdefault(notice.call, []).append(self._slot_item(slot, hold.row, placed, uuid_lines,
                                                                         'consumed'))
        if any(len(named.get(call, ())) != 1 for call in unknown):
            return 'a task no uniquely proved notice names'
        if not all(task.held_only for task in tasks if task.phase == 'unknown'):
            return 'a task invalidated by other evidence'
        if not all(item.proved for call in unknown for item in named[call]):
            return 'a notice not uniquely placed'
        return BackgroundNotices(tuple(item for call in sorted(unknown) for item in named[call]), tasks, previous,
                                 None, inventory)

    def absorbed_bash_calls(self, scope):
        """Native tool projection only. The queue still records the break and proves consumption independently."""
        q = self.task_queue
        snapshot = q._snapshot() if q._snapshot else None
        if (scope is None or scope[0].get('version') != LINKED_VERSION or snapshot is None
                or not self.ends_newline or snapshot.skipped or len(snapshot.rows) != q.ledger.count):
            return set()
        ended = set()
        for cause, slot in q.holds:
            if (cause != 'intervening-turn' or slot is None or slot.position != 'removed' or slot.through
                    or not slot.reply_seen or not self._native_link(slot) or not q.ledger.proved(slot)):
                continue
            notice = queued_task_notice(slot.text)
            task = self.background.tasks[notice.call]
            if (notice.kind == 'bash' and self.background.absorbed_owner(task, slot)
                    and launch_window_owns(ConsumptionSpan(task.called_at, slot.last), scope)
                    and self._later_bash_turn(snapshot.rows, task, slot)):
                ended.add(task.call)
        return ended

    def _bash_origin(self, rows, task):
        """Walk the call's parents to the typed prompt named by its acknowledgement."""
        row = rows[task.call_index - 1][1]
        for index in range(task.call_index - 2, -1, -1):
            item = rows[index][1]
            if 'uuid' not in item:
                if item.get('type') == 'derived-from':
                    return False
                continue
            if (not native_task_id(item['uuid']) or item['uuid'] != row.get('parentUuid')
                    or not BashAbsorption.root(item, self.record.stem) or item.get('type') == 'system'):
                return False
            if item.get('type') == 'user' and root_tool_result(item) is None:
                return self._bash_prompt(item, task.bash_ack.prompt)
            row = item
        return False

    @staticmethod
    def _bash_prompt(row, prompt):
        message = row.get('message')
        return (row.get('promptId') == row.get('turnPromptId') == prompt
                and row.get('promptSource') == 'typed' and row.get('origin') == {'kind': 'human'}
                and row.get('turnOrigin') == 'human' and isinstance(message, dict) and message.get('role') == 'user'
                and isinstance(message.get('content'), str) and bool(message['content']))

    def _later_bash_turn(self, rows, task, slot):
        """The previous turn's direct call and acknowledgement, then the next typed turn through its own end.
        Positions in the ledger are one-based. No skipped physical line can stand between the measured steps."""
        ledger = self.task_queue.ledger
        session = self.record.stem
        first, last = task.call_index, slot.end_index
        if (last is None or last <= slot.removed_index + 2 or rows[last - 1][0] - rows[first - 1][0] != last - first
                or ledger.prompts.get(task.bash_ack.prompt) != 1 or ledger.prompts.get(slot.turn) != 1
                or task.bash_ack.prompt == slot.turn or not self._bash_origin(rows, task)):
            return False
        call = BashAbsorption.assistant_block(rows[first - 1][1])
        if (call is None or call.get('caller') != {'type': 'direct'} or call.get('id') != task.call
                or call.get('name') != 'Bash' or rows[first - 1][1].get('madeBy') != 'model'
                or not isinstance(call.get('input'), dict)
                or set(call['input']) != {'command', 'description', 'run_in_background'}
                or call['input']['run_in_background'] is not True):
            return False
        ack = rows[task.ack_index - 1][1]
        result = root_tool_result(ack)
        if (result is None or result.get('is_error') is not False or result.get('tool_use_id') != task.call
                or ack.get('uuid') != task.bash_ack.result or ack.get('promptId') != task.bash_ack.prompt
                or not isinstance(ack.get('toolUseResult'), dict)
                or ack['toolUseResult'].keys() != {'backgroundTaskId', 'stdout', 'stderr', 'interrupted',
                                                  'isImage', 'noOutputExpected'}):
            return False
        previous_end = prompt_at = parent = None
        seen = set()
        for index in range(first, last + 1):
            row = rows[index - 1][1]
            kind = row.get('type')
            if index in (slot.index, slot.removed_index):
                continue  # both operations are exact and the remove binds both ids in _native_link
            if kind in ('api-request', 'api-request-blob', 'data-flow-records', 'file-history-snapshot', *METADATA_RUN):
                if ('uuid' in row or row.get('sessionId', session) != session
                        or row.get('version', LINKED_VERSION) != LINKED_VERSION):
                    return False
                continue
            uuid = row.get('uuid')
            at = dated_row(when(row.get('timestamp')), row)
            if (not BashAbsorption.root(row, session) or not native_task_id(uuid) or at is None
                    or uuid in seen or parent is not None and row.get('parentUuid') != parent
                    or kind in ('user', 'assistant') and self.children.uuids[uuid] != 1
                    or not task.called_at <= at <= slot.last):
                return False
            seen.add(uuid)
            parent = uuid
            if kind == 'system':
                if (row.get('subtype') != 'turn_duration' or type(row.get('durationMs')) is not int
                        or row['durationMs'] <= 0):
                    return False
                if index == last:
                    reply = rows[last - 2][1]
                    return (at == slot.last and prompt_at is not None and reply.get('type') == 'assistant'
                            and reply.get('madeBy') == 'model' and isinstance(reply.get('message'), dict)
                            and reply['message'].get('stop_reason') == 'end_turn'
                            and self._absorbed_bash_rows(rows, slot, prompt_at))
                if previous_end is not None or index <= task.ack_index or at <= task.acknowledged_at:
                    return False
                previous_end = at
            elif kind == 'user' and root_tool_result(row) is None:
                if (previous_end is None or prompt_at is not None or not previous_end <= at < slot.at
                        or not self._bash_prompt(row, slot.turn)):
                    return False
                prompt_at = at
            elif previous_end is not None and prompt_at is None:
                return False
            elif kind == 'attachment' and index != slot.removed_index + 2:
                value = row.get('attachment')
                if (not isinstance(value, dict) or value.get('type') not in
                        ('deferred_tools_record', 'silent_turn_reminder', 'environment')):
                    return False
            elif (kind not in ('user', 'assistant', 'attachment')
                  or kind == 'user' and row.get('promptId') != (slot.turn if prompt_at else task.bash_ack.prompt)):
                return False
        return False

    def _absorbed_bash_rows(self, rows, slot, prompt_at):
        """Request, enqueue, thinking and foreground Bash, optional whole metadata run, remove, result, attachment."""
        start, remove = slot.index, slot.removed_index
        session = self.record.stem
        if remove - start not in (3, 3 + len(METADATA_RUN)) or start < 3:
            return False
        request, flow, _, thinking, foreground = (r for _, r in rows[start - 3:start + 2])
        result, attachment = rows[remove][1], rows[remove + 1][1]
        req = self.task_queue.ledger.requests.get(request.get('id')) if main_thread_request(request, session) else None
        if (req is None or req.ambiguous or req.index != start - 2 or not prompt_at <= req.at <= slot.at
                or flow.get('type') != 'data-flow-records' or not data_flow_metadata(flow)
                or flow.get('sessionId') != session or attachment.get('uuid') != slot.recorded_attachment
                or attachment.get('type') != 'attachment' or 'slug' not in attachment
                or result.get('uuid') != attachment.get('parentUuid')):
            return False
        thought = BashAbsorption.assistant_block(thinking)
        tool = foreground_bash(foreground, when(foreground.get('timestamp')))
        if (thought is None or thought.get('type') != 'thinking' or not isinstance(thought.get('thinking'), str)
                or tool is None or not native_task_id(thinking.get('requestId'))
                or req.assistant != (tool.row, foreground['message'].get('id'))
                or not native_task_id(thinking['message'].get('id'))
                or thinking['message']['id'] != foreground['message'].get('id')
                or thinking['requestId'] != foreground.get('requestId')
                or any(row.get('madeBy') != 'model' or row.get('requestRef') != request['id']
                       for row in (thinking, foreground))
                or not slot.at <= when(thinking['timestamp']) <= tool.started
                or not tool.started < when(result['timestamp']) <= slot.moved_at):
            return False
        block = foreground['message']['content'][0]
        if (block.get('caller') != {'type': 'direct'} or set(block['input']) != {'command', 'description'}
                or not block['input']['command']
                or not isinstance(block['input']['description'], str) or not block['input']['description']
                or self.children.calls[tool.call] != 1 or self.children.returns[tool.call] != 1):
            return False
        metadata = [r for _, r in rows[start + 2:remove - 1]]
        if metadata and (tuple(r.get('type') for r in metadata) != METADATA_RUN
                         or not all(_refresh_bookkeeping(r, session, tool.row) for r in metadata)):
            return False
        mirror, returned = result.get('toolUseResult'), root_tool_result(result)
        return (returned is not None and returned.get('tool_use_id') == tool.call and returned.get('is_error') is False
                and result.get('sourceToolAssistantUUID') == tool.row and result.get('promptId') == slot.turn
                and isinstance(mirror, dict) and mirror.keys() == {'stdout', 'stderr', 'interrupted', 'isImage',
                                                                  'noOutputExpected'}
                and all(mirror[key] is False for key in ('interrupted', 'isImage', 'noOutputExpected'))
                and all(isinstance(mirror[key], str) for key in ('stdout', 'stderr')))

    def _native_link(self, slot) -> bool:
        """A held slot's own native link (BackgroundItem.proved): unique and exact (own session, dated, the measured
        keys), opened once, and either dequeued at the exact head and opened by its one recorded carrier (a root user
        row of this session whose task-notification origin and measured version the ledger read), or removed as
        absorbed_mid_turn under native ids each seen once and bound by them to its fixed-origin queued_command
        attachment (QueueLedger._recorded_attachment); and its notice's task and call exactly the pair this record
        registered from the program's own acknowledgement. Never its words alone, the consumption's end, or the task's
        phase."""
        ledger, bg = self.task_queue.ledger, self.background
        if (slot.invalid or not slot.exact or ledger.unique(slot.text) is not slot or slot.opened != 1
                or slot.opener is None):
            return False  # one native opener, counted apart from the chain its turn grows
        if slot.position == 'dequeued':
            linked = ledger.dequeued_slot(slot, slot.moved_index)
        elif slot.position == 'removed':
            linked = (slot.removal is not None and all(ledger.removal_ids[value] == 1 for value in slot.removal)
                      and slot.recorded_attachment is not None and slot.removed_index is not None)
        else:
            return False
        notice = queued_task_notice(slot.text)
        task = bg.tasks.get(notice.call) if linked and notice is not None and notice.call else None
        return (task is not None and task.task == notice.task and bg.task_calls.get(notice.task) == notice.call
                and notice.call not in bg.unknown_calls)

    def closed_history(self, notices, scope, boundary, settled, settled_calls, launched_at, reason
                       ) -> ClosedHistory | None:
        """Every stopped notice proved, one by one, to be history of the launch just before this one, and nothing else
        held: a ClosedHistory, or None for anything missing, ambiguous, mixed or unread. Nothing live may stand beside
        it (the caller's reading: no Bash relaunch, watch completion or Monitor doubt, no pending notice or callback).

        A stopped notice the program wrote in this launch must name exactly one task: its native identity the
        notice's, a Bash call, valid, dated, never unknown, still pending in the record, called and started in the
        ended launch and unseen since. Where the record also ends it with that launch (task_states, on a version
        whose process death is measured), nothing more is asked; otherwise ``teardown`` asks the move for qd's own
        record that the ended launch's processes ended.

        No other hold of the task queue passes. A notice it holds under any other cause leaves the task it names
        unknown (held_notice), so no such hold can show an ended task: those, and every attribution, Monitor,
        callback, crossing, launch or pending cause, stay held.

        Every other task started before this launch must already be ended, or be a settled watch."""
        if scope is None or boundary is None or (launched_at is not None and launched_at != boundary):
            return None
        launch, history = scope
        queue = self.task_queue
        if (len(history) < 2 or history[-1][0] != boundary or self.background.unbound or self.background.early
                or queue.pending is not None or queue.callback is not None
                or any(not queue.ledger.proved(carrier) for carrier in queue.provisional_owners.values())):
            return None
        previous = history[-2][0]
        if queue.causes != {'stopped'}:
            return None
        pending = [notice for index, notice in enumerate(notices) if index not in settled]
        calls = {call for _, call, _ in pending}
        if not pending or len(calls) != len(pending) or calls & set(settled_calls):
            return None
        ended = {task.call: task.phase for task in self.background.task_states(boundary)}
        teardown = False
        for at, call, identity in pending:
            task = self.background.tasks.get(call)
            if (at is None or task is None or call in self.background.unknown_calls or task.task != identity
                    or task.kind != 'Bash' or task.phase != 'pending' or task.invalid or task.undated_evidence
                    or task.called_at is None or not previous <= task.called_at < boundary
                    or not previous <= task.started < boundary or task.latest >= boundary or at < boundary
                    or task.other_evidence_at is None or task.other_evidence_at >= boundary):
                return None
            teardown = teardown or ended.get(call) != 'ended-by-relaunch'
        for task in self.background.task_states(boundary):
            if (task.call not in calls and task.call not in settled_calls
                    and task.started < boundary and task.phase not in ('ended', 'ended-by-relaunch')):
                return None  # an earlier launch's work no notice names: unaccounted for
        rest = self.children.project(super().state(), self.background, INPUT_IGNORED, ai_title,
                                     launched_at=boundary, settled_watches=set(settled_calls) | calls)
        if rest.pending_tools is None:
            return None
        return ClosedHistory((boundary, launch['pid'], launch['pool']), previous, len(pending), teardown,
                             tuple(rest.pending_tools), tuple(rest.active_tools), reason)

    def retire_consumed(self, state, scope):
        """Retire only the ordinary queue entries bound to a proved carrier turn or transcript transport.

        The walk retains each enqueue, so a later duplicate, carrier or launch change can bring it back."""
        if state.queued is None:
            return state
        completed = {turn.index for turn in state.completed_turns}
        consumed = {slot for slot, index in self.carrier_turns if index in completed}
        listed = [slot for slot in self.queue_slots if slot.phase in ('queued', 'pending')]
        queued = state.queued
        if (any(slot.enqueue in consumed for slot in listed)
                and sorted(slot.text for slot in listed) == sorted(queued)):
            queued = tuple(slot.text for slot in listed if slot.enqueue not in consumed)
        if scope is not None and (transcripts := self.task_queue.consumed_transcripts(scope)):
            # The textless pair can leave a separate unrecorded placeholder outside the ordinary slots.
            # A unique listed notice still accounts for its own one occurrence.
            occurrences = Counter(queued)
            listed_text = Counter(slot.text for slot in listed)
            retired = {slot.text for slot in listed if slot.enqueue in transcripts
                       and occurrences[slot.text] == listed_text[slot.text] == 1}
            if retired:
                queued = tuple(text for text in queued if text not in retired)
        return replace(state, queued=queued) if queued != state.queued else state

    def answering_notice(self) -> bool:
        """No turn is open, the program's own notice came within the grace and no assistant row has followed it.

        The program may be answering it: the record alone cannot say the seat is idle. A notice whose time cannot be
        read cannot be shown old, so it reads the same until an assistant row or a turn's end follows it.
        """
        if self.open is not None or not self.notice_unanswered:
            return False
        at = self.notice_at
        if at is None or at.tzinfo is None:
            return True
        return (self.clock() - at).total_seconds() < NOTICE_GRACE_SECONDS

    def take(self, entry: dict, *, line=None) -> None:
        if entry is self.unterminated:
            self.cache_calls.reset()
        else:
            self.cache_calls.observe(entry)
        # These errors prove an end only at the tail. Keep the open turn in the walk
        # so a subsequent row can still belong to it, including on cached appends.
        self.plan_limit_at = None
        if self.provider_error is not None:
            failure, leaf = self.provider_error
            if (failure.code not in ('server_error', 'connection_failed')
                    or not _provider_error_bookkeeping(entry, self.record.stem, leaf)):
                self.provider_error = None
        row, after_dequeue = entry, self.after_dequeue  # a textless dequeue counted before this row, if any
        if entry.get('type') == 'queue-operation' and not entry.get('isSidechain'):
            self.count_row(entry)  # before any reader, the ordinary queue or a private one, takes it
        self.after_refusal = None
        if self.open is not None:
            # Any later row, of any kind, even unfinished: the refusal is no longer the last.
            refused = self.open.pop('limit_refused', None)
            # The refusal that ended this turn's work, seen through complete uuid-less queue rows alone
            # (start_notice_turn).
            kept = self.open.pop('refused_end', None)
            self.after_refusal = refused or kept
            if (self.after_refusal is not None and entry is not self.unterminated and 'uuid' not in entry
                    and entry.get('type') == 'queue-operation' and not entry.get('isSidechain')):
                self.open['refused_end'] = self.after_refusal
        self.chain_parent = self.chain_tip  # the row a refusal here must continue (_limit_refused_mid_turn)
        self.chain_tip = self._chain_step(entry)
        watch_turn = self.open.get('watch_turn') if self.open is not None else None
        task_callback = self.open is not None and self.open.get('task_callback')
        if (entry is self.unterminated
                and (self.bash_relaunch.pending or self.bash_relaunch.after_link is not None
                     or self.remote_input.pending or self.grouped.pending or self.watch_completion.waiting
                     or watch_turn is not None or task_callback)):
            self.tools_known = False
            return
        kind = entry.get("type")
        at = when(entry.get('timestamp'))
        # A conflicting row in the turn revokes the opener's evidence, even if a later row switches back.
        # A new prompt bounds the old turn in user() and supplies its own evidence.
        if (self.open is not None and self.open.get('call_root')
                and (entry.get('version', ORDINARY_358) != ORDINARY_358
                     or entry.get('sessionId', self.record.stem) != self.record.stem
                     or entry.get('session_id', self.record.stem) != self.record.stem)
                and (kind != 'user' or prompt_text(entry, self.binding) is None)):
            del self.open['call_root']
            if 'call_starts' in self.open:
                self.tools_known = False
        if self.queued_compaction is not None and entry is not self.unterminated:
            self.observe_queued_compaction(entry, at)
        self.scheduled_text = None
        self.background.ordinal = None  # a row the ledger does not count places no task
        if entry is not self.unterminated:
            self.task_queue.ledger.observe(entry, at, line=line)  # every complete row, before any reader takes it
            self.background.ordinal = self.task_queue.ledger.count
            self.background.native_row(entry, at)  # its native terminal evidence alone, before the queue takes it
            head = next((slot.text for slot in self.queue_slots if slot.phase == 'queued'), None)
            self.scheduled_text = self.scheduled_fire.take(entry, head)
        duration = kind == 'system' and entry.get('subtype') == 'turn_duration'
        callback_end = False
        if self.task_queue.callback is not None:
            callback_end = self.task_queue.advance_callback(
                entry, at, complete=entry is not self.unterminated,
                metadata=entry.get('sessionId') == self.record.stem and data_flow_metadata(entry)
                and kind != 'derived-from')
        remote_disposition = self.remote_input.take(entry, at)
        if remote_disposition == 'unbound':
            self.tools_known = False
        opening_event = False
        if line is not None and entry is not self.unterminated:
            self.opening.take(line, entry, at)
            opening_event = self.opening.pending and self.opening.event_line == line
        grouped = (entry is not self.unterminated
                   and self.grouped.take(entry, at, queue_empty=not self.queued and self.open is None))
        private_relaunch = grouped or self.bash_relaunch.take(
            entry, at, queue_empty=not self.queued and self.open is None,
            line=line if entry is not self.unterminated else None)
        if private_relaunch and not grouped:
            self.grouped.interrupt(at)  # a row the grouped join did not read cannot lie inside it
        route = False
        if private_relaunch or entry is self.unterminated or line is None:
            self.ordinary.interrupt()
        else:
            route = self.ordinary.take(line, entry)
        if watch_turn is not None and watch_turn.version == ORDINARY_358:
            # Only the witness that judges the whole batch can let the lineage cross its routes.
            # Judge before advancing through that same witness. A failed link is never restored.
            if route:
                watch_turn.awaiting_route = True
                return
            if watch_turn.awaiting_route and self.ordinary.routes_proved_358 is not None:
                watch_turn.awaiting_route = False
                if not self.ordinary.routes_proved_358:
                    watch_turn.parent = None
        if (watch_turn is not None and not duration
                and not (kind == 'call-started' and self.call_start_accepted(entry, at))):
            watch_turn.advance(entry, at, self.record.stem)
            if kind in ('user', 'assistant'):
                message = entry.get('message')
                if (not isinstance(message, dict) or message.get('role') != kind
                        or not self.content_known(message.get('content'), kind)):
                    watch_turn.parent = None
        if route:
            return  # bookkeeping that bears on no input, turn or tool state; unproved, it holds the tools (state)
        if self.remote_control_startup.take(entry):
            return  # bridge status already joins this metadata to the root before its first turn
        watch_disposition = self.watch_completion.take(entry, at, queue_empty=not self.queued,
                                                        task_queue_empty=self.task_queue.pending is None)
        if kind in DATA_FLOW_ROWS:
            if kind == 'derived-from' and entry is not self.unterminated:
                self.task_queue.observe_lineage(entry)
            if private_relaunch or remote_disposition == 'event':
                return
            if opening_event and not data_flow_metadata(entry):
                self.opening_events.add(line)  # unknown tools unless this launch proves it (state)
                return
            if (not (data_flow_metadata(entry) or self.marked_read_bookkeeping(entry))
                    or self.metadata_session not in (None, entry['sessionId'])):
                if (entry is not self.unterminated and type(line) is int
                        and counted_remote_row(entry, self.record.stem)
                        and self.metadata_session in (None, entry.get('sessionId'))):
                    # Unknown tools still, unless a lifted reading (state); counted as the unknown mark its false was,
                    # so the progress walk reads the row as before.
                    self.counted_remote_rows.append(line)
                    self.__dict__['unknown_marks'] = self.__dict__.get('unknown_marks', 0) + 1
                else:
                    self.tools_known = False
                if mixed_remote_input(entry) and entry['sessionId'] == self.remote_input.session:
                    self.mixed_remote = True
            else:
                self.metadata_session = entry['sessionId']
            return
        entry = self.textless_dequeue.take(entry)
        # The record line of this row for the children's own placing (Children.at_line); an unfinished row has none.
        self.children.at_line = line if entry is not self.unterminated else None
        self.children.observe(entry)
        if not entry.get('isSidechain') and 'version' in entry:
            self.queue_version = row_version(entry)
        if self.after_dequeue is not row:
            self.after_dequeue = None  # cleared here, as before: a data-flow row above does not break the adjacency
        if self.hold is not None and not entry.get('isSidechain'):
            if entry is self.unterminated:
                self.hold.partial = True
            else:
                self.hold.watch(entry, measured=HOLD_VERSIONS)
                if after_dequeue is not None and self.hold.notice_carrier(entry, after_dequeue):
                    self.notice_left()
        if private_relaunch or watch_disposition != 'ordinary':
            if 'version' in entry:
                self.background.version = self.task_queue.version = row_version(entry)
            if watch_disposition == 'turn':
                self.refresh_watch_receipt = self.watch_completion.received
                self.start_notice_turn(at, refresh_input=entry)
            return
        private, evidence = self.task_queue.take(entry, at, complete=entry is not self.unterminated,
                                                 queue_empty=not self.queued)
        if private:
            if evidence is UNMEASURED_WAKE:
                self.start_notice_turn(at, refresh_input=entry)  # law: every-turn-accounted; no input, no receipt
                return
            if evidence is not None:
                notice, enqueued_at = evidence.notice, evidence.at
                if notice.kind == 'bash':
                    if kind == 'user':
                        if evidence.watch and (task := self.background.tasks.get(notice.call)) is not None:
                            self.refresh_watch_receipt = entry.get('uuid'), task, enqueued_at
                        self.start_notice_turn(at, watch=entry if evidence.watch else None, refresh_input=entry,
                                               delivered=evidence.watch)
                    else:
                        carrier = entry.get('version')  # the carrier's own: the admitted release where child binds
                        self.background.delivered_to_child(
                            notice, enqueued_at, self.children.compacted_at,
                            carrier if self.binding.admits('child', carrier) else LINKED_VERSION)
                elif notice.kind == 'killed' and evidence.follows and self.open is not None:
                    # A later kill of a batch carried together (QueueDrain): the program answers the whole batch in
                    # the one turn its first carrier opened, so this carrier joins that turn as its latest input.
                    # The batch is not the single measured chain: its turn is no completed notice
                    # (completed_notice_turn).
                    self.open.pop('terminal_notice', None)
                    self.refresh_input(entry, at)
                elif notice.kind == 'killed':
                    # The memory-pressure kill ended its task (TaskNoticeQueue.reaped_carrier). Its turn opens as a
                    # completion's does; a watch's kill delivers nothing, so it is never a watch turn.
                    opened = self.open is None
                    self.start_notice_turn(at, refresh_input=entry)
                    if opened:
                        self.open['terminal_notice'] = True  # a turn already open stays as it was read
                elif notice.kind in ('failed-bash', 'monitor'):
                    self.start_notice_turn(at, task_callback=True, refresh_input=entry)
                elif notice.kind == 'carrier' and evidence.follows and self.open is not None:
                    # A held later kill of a batch carried together: it joins the open turn and proves nothing, and
                    # that turn is no completed notice either (completed_notice_turn).
                    self.open.pop('terminal_notice', None)
                elif notice.kind == 'carrier':
                    opened = self.open is None
                    proved = self.task_queue.carrier_proved  # a turn opened on the old FIFO reading is no evidence
                    self.start_notice_turn(at, task_callback=True, refresh_input=entry if proved else None)
                    if opened:
                        self.open['carrier_slot'] = self.task_queue.carrier_slot
                else:
                    self.children.notice(notice, enqueued_at)
                    self.start_notice_turn(at, refresh_input=entry)
            return
        if kind == 'ai-title' and not ai_title(entry):
            self.tools_known = False
            return
        wall = None
        if kind == "assistant":
            info = rejected_limit_info(entry)
            uuid = entry.get("uuid")
            refusal_at = at if info is not None else None
            wall = limit_wall(info, f"limit:{uuid}" if isinstance(uuid, str) and uuid else f"limit:{len(self.walls)}", refusal_at)
            if wall is not None:
                self.walls.append(wall)  # the provider refused work at this limit, whichever branch asked
            if (reading := extra_usage_at_refusal(info, refusal_at)) is not None:
                self.extra_usage.append(reading)
        if not entry.get('isSidechain'):
            self.background.observe(entry, at)
        if kind == "queue-operation":
            self.queue(entry)
        elif entry.get("isSidechain"):
            self.tools_known = False  # this stream cannot prove all child/background execution ended
            message = entry.get("message", {})
            if kind == "assistant" and message.get("stop_reason") in ENDS_TURN and message.get("id") not in self.sidechain_ends:
                self.sidechain_ends.add(message.get("id"))
                self.subagent_turns += 1
        elif kind == "user":
            if self.open is not None:
                self.open.pop('provider_error_parent', None)
                self.open.pop('typed_request', None)
            self.user(entry)
        elif kind == 'attachment':
            self.usage_refusal_attachment(entry)
            self.typed_request_attachment(entry)
            if (text := queued_notice(entry)) is not None:
                self.consume_queued(text, receipt=entry)
        elif kind == "assistant":
            self.assistant(entry, plan_wall=wall is not None)
        elif duration:
            self.notice_input = None
            self.notice_unanswered = False
            if self.open is not None:
                slot = self.open.get('carrier_slot')
                if slot is not None:
                    proved = slot.last == at  # the ledger read this row first: its own linked end, or not
                else:
                    proved = (callback_end if task_callback else
                              watch_turn is None or watch_turn.ends(entry, at, self.record.stem))
                proved = proved and not self.open.get('reminder_unanswered')
                opened_departures = self.open.get('hold_departures')
                refresh_input = self.refresh_end_input(entry, at)
                self.end(at, completed=proved, native_end=proved)
                if slot is not None:
                    self.carrier_turns.append((slot, self.turns[-1].index))
                if refresh_input is not None:
                    self.refresh_closed = self.turns[-1], refresh_input, entry
                spans = self.task_queue.monitor_spans
                if task_callback and callback_end and spans and spans[-1].turn is None and spans[-1].last == at:
                    spans[-1].turn = self.turns[-1].index  # its completion stands only where a reading proves it
                if watch_turn is None and not task_callback:
                    self.complete_queue(entry)
                self.settle_hold(entry, opened_departures)  # any completed turn, a notice's included
        elif kind == 'call-started':
            self.call_started(entry, at)
        elif (kind == HISTORY_SUPPRESSION and self.queue_version == LINKED_VERSION
              and entry.get('sessionId') == self.record.stem and _history_suppression(entry)):
            self.refresh_history_note = True
        elif kind not in ('system', *INPUT_IGNORED):
            self.tools_known = False

    def start_notice_turn(self, at, *, watch=None, task_callback=False, refresh_input=None, delivered=False):
        if self.open is None:
            self.start_turn(dict(started=at, input='', usage={}, tools=[],
                                 reply='', model=None, subagents=self.subagent_turns))
            if refresh_input is not None:
                self.refresh_input(refresh_input, at)
            if task_callback:
                self.open['task_callback'] = True
            if (watch is not None and native_task_id(watch.get('uuid')) and native_task_id(watch.get('promptId'))
                    and dated_row(at, watch) is not None):
                self.last_input, self.last_input_at = '', at
                self.watch_input_id = watch['promptId']
                dequeued = literal(watch.get('version'), self.binding.versions('watch', DEQUEUE_VERSIONS))
                version = watch.get('version') if dequeued else TYPED_PASTE_VERSION
                self.open['watch_turn'] = _WatchTurn(self.watch_input_id, watch['uuid'], at, version=version)
                self.open['watch_notice'] = watch['uuid']
            elif self.watch_input_id is not None:
                self.last_input_at = self.watch_input_id = None
        elif not delivered or self.after_refusal is None or self.live_tools:
            # This native notice belongs to a separate root turn. Measured once, at a person's wall on 2.1.331, for the
            # DELIVERED notice row of the seat's own watch completion at this Bash delivery site (DELIVERED): the
            # provider's limit refusal (the mark, _limit_refused_mid_turn) ended the open turn's work, no tool was live
            # and only complete uuid-less queue rows came between, so that turn has no work the notice could hide.
            # Every other notice, an ordinary Bash completion's included, reads as before. Nothing here restores a
            # tool state already unknown or clears another hold.
            self.tools_known = False

    def refresh_root(self, row, at, *, meta=False) -> bool:
        version = self.binding.measured('root-turn', row.get('version'))
        return (row is not self.unterminated and version == LINKED_VERSION
                and linked_root(row, self.record.stem) and row.get('session_id', self.record.stem) == self.record.stem
                and row.get('isMeta', False) is meta and row.get('isVirtual', False) is False
                and native_task_id(row.get('uuid')) and dated_row(at, row) is not None)

    def call_root(self, row) -> bool:
        return (row is not self.unterminated and row.get('version') == ORDINARY_358
                and linked_root(row, self.record.stem) and row.get('session_id', self.record.stem) == self.record.stem
                and row.get('isVirtual', False) is False and row.get('isMeta', False) is False
                and isinstance(row.get('message'), dict) and row['message'].get('role') == row.get('type'))

    def call_start_accepted(self, row, at) -> bool:
        """Whether call_started takes ROW, a call-started row, as it stands now: its whole predicate, with no effect.
        A versionless notice takes its release from the root input of this open turn alone."""
        call, name = row.get('toolUseId'), row.get('name')
        return not (self.open is None or not self.open.get('call_root') or row is self.unterminated
                    or row.keys() != CALL_START_KEYS or row['sessionId'] != self.record.stem
                    or dated_row(at, row) is None or row['timestamp'][10:11] != 'T'
                    or not isinstance(call, str) or not TOOL_USE_ID.fullmatch(call)
                    or not isinstance(name, str) or not name.strip() or name == '?'
                    or not isinstance(row['input'], dict)
                    or not all(isinstance(row[k], str) and CALL_UUID.fullmatch(row[k])
                               for k in ('promptUuid', 'lastRowUuid'))
                    or call in self.started_calls or self.children.calls[call] or self.children.returns[call])

    def call_started(self, row, at) -> None:
        if not self.call_start_accepted(row, at):
            self.tools_known = False
            return
        call, name = row['toolUseId'], row['name']
        self.started_calls.add(call)
        self.open.setdefault('call_starts', {})[call] = ActiveTool(name, at)

    def refresh_input(self, row, at) -> None:
        message = row.get('message', {})
        if row.get('type') == 'user' and self.call_root(row):
            self.open['call_root'] = True
        if (row.get('type') == 'user' and self.refresh_root(row, at) and message.get('role') == 'user'
                and self.content_known(message.get('content'), 'user')):
            self.open['refresh_input'] = at

    def refresh_end_input(self, row, at) -> datetime | None:
        """Return this turn's input time when its latest root answer owns the native duration."""
        given = self.open.get('refresh_input')
        answer = self.open.get('refresh_answer')
        if (given is not None and answer is not None and not self.open.get('api_error')
                and self.refresh_root(row, at) and row['uuid'] != answer[0]
                and row.get('parentUuid') == answer[0] and given <= answer[1] <= at
                and type(row.get('durationMs')) is int and row['durationMs'] > 0):
            return given
        return None

    def start_turn(self, turn: dict) -> None:
        super().start_turn(turn)
        if self.hold is not None:
            turn['hold_departures'] = self.hold.departures  # a settling turn opens after the last departure

    def count_row(self, entry: dict) -> None:
        """Every queue row of the record, counted here, before any reader takes it, whichever one does (the ordinary
        queue, or privately a Bash relaunch, a watch completion or the task-notice queue): so an enqueue and its
        departure are always counted alike. Each dequeue is one departure, named or not; a popAll returns exactly
        the one item its text names to the draft, one departure; a remove is one departure, and while a hold is open
        only in the absorbed form measured on 2.1.331. Anything else cannot be accounted for."""
        operation, hold = entry.get('operation'), self.hold
        at = when(entry.get('timestamp'))
        content = entry.get('content')
        text = unwrap(content) if isinstance(content, str) else ''
        if operation == 'enqueue':
            self.since_empty[0] += 1
            if hold is not None:
                hold.items += 1
        elif operation == 'dequeue':
            self.since_empty[1] += 1
            if hold is not None:
                hold.depart(at)
                if not text.strip():
                    self.after_dequeue = entry
        elif operation == 'remove':
            self.since_empty[1] += 1
            if hold is not None and not (hold.exact_removal(entry, native_id=native_task_id,
                                                            version=self.queue_version, queued=self.queued)
                                         or self.notice_removed(entry, at)):
                hold.stick('a remove of an unmeasured form')
            elif hold is not None:
                hold.depart(at)
        elif operation == 'popAll' and text.strip():
            self.since_empty[1] += 1
            if hold is not None:
                hold.depart(at)
        else:
            self.unaccountable('a popAll naming no item' if operation == 'popAll' else 'an unknown queue operation')

    def notice_removed(self, entry: dict, at) -> bool:
        """A measured remove of the notice the task-notice queue took privately and holds pending (claude_background):
        its text that notice's, of the hold's session, timed after the notice was enqueued, and in one of the two
        forms that queue takes: a Bash notice delivered to the agent, or a notice other than a Monitor event absorbed
        mid-turn in the form measured on 2.1.331, both ids native and distinct, once per pair. Any other remove of a
        notice is none of these."""
        pending, hold = self.task_queue.pending, self.hold
        if (pending is None or entry.get('sessionId') != hold.session or entry.get('content') != pending.text
                or at is None or pending.at is None or not at > pending.at):
            return False
        if entry.get('reason') == 'delivered_to_agent':
            return (pending.notice.kind == 'bash'
                    and set(entry) == {'type', 'operation', 'timestamp', 'sessionId', 'content', 'reason'})
        command, delivery = entry.get('commandUuid'), entry.get('deliveryId')
        measured = (entry.get('reason') == ABSORBED and pending.notice.kind != 'monitor'
                    and self.queue_version == ABSORBED_VERSION and set(entry) == REMOVE_KEYS
                    and native_task_id(command) and native_task_id(delivery) and command != delivery
                    and (command, delivery) not in hold.removals)
        if measured:
            hold.removals.add((command, delivery))
        return measured

    def unaccountable(self, why: str) -> None:
        """A row the counts cannot take: an open hold can no longer close, and one opened later cannot either."""
        if self.hold is not None:
            self.hold.stick(why)
        else:
            self.unaccounted = self.unaccounted or why

    def queue(self, entry: dict) -> None:
        """A queue row the ordinary reader takes (count_row has counted it): an unrecorded enqueue opens or joins the
        hold; every other row is read as before."""
        if entry.get('isSidechain'):
            return
        operation, hold = entry.get('operation'), self.hold
        at = when(entry.get('timestamp'))
        if operation == 'enqueue' and not unwrap(entry.get('content') or '').strip():
            # Its text is not recorded: no text can ever take it, and it waits until the hold settles.
            if hold is None:
                self.hold = hold = QueueHold(self.since_empty[0], self.since_empty[1], entry.get('sessionId'),
                                             self.queue_version, at)
                if at is None or at.tzinfo is None:
                    hold.stick('an enqueue without a time')
                if self.queue_version not in HOLD_VERSIONS:
                    hold.stick('a version the queue was not measured on')
                if hold.departures > hold.items:
                    hold.stick('more departures than items')
                if self.unaccounted is not None:
                    hold.stick(self.unaccounted)
            else:
                hold.unrecorded += 1
            self.queued.append(UNRECORDED)
            return
        self.queue_known(entry)
        self.settle_empty()

    def take_numbered_rows(self, rows, skipped):
        """Apply each unreadable line before the next decoded row, without keeping a row-position index."""
        diagnostics = iter(skipped)
        gap = next(diagnostics, None)
        # One signature per row: a row's progress after it is the next row's before it, since nothing between two
        # rows of one walk (an unread line's unknown_tools included) changes the turn, its calls or its turns.
        before = self.progress_signature()
        for line, entry in rows:
            while gap is not None and gap[0] < line:
                self.unknown_tools(*gap)
                self.progress_tail = False  # an unread line may have been anything, a step included
                gap = next(diagnostics, None)
            marks = self.__dict__.get('unknown_marks', 0)
            try:
                self.take(entry, line=line)
            except (TypeError, ValueError, AttributeError, KeyError):
                self.unknown_tools()  # a row this reader could not take
            after = self.progress_signature()
            self.progress_step(entry, line, before, after, clean=self.__dict__.get('unknown_marks', 0) == marks)
            before = after
        while gap is not None:
            self.unknown_tools(*gap)
            self.progress_tail = False
            gap = next(diagnostics, None)

    def progress_signature(self):
        """The turn's progress as the walk holds it: the open turn itself, the turns recorded and completed, and the
        calls open, live and started. A change in it is a step; nothing else is."""
        starts = self.open.get('call_starts') if self.open is not None else None
        return (self.open, len(self.turns), len(self.completed_turns), tuple(self.pending), tuple(self.live_tools),
                tuple(starts or ()))

    def progress_step(self, entry, line, before, after, *, clean) -> None:
        """Walk the open turn's measured progress over one row the reader has just taken (Progress), from the
        progress signatures before and after it."""
        opened = self.open is not None and self.open is not before[0]
        if opened:  # a new turn: nothing of the previous one carries over
            self.progress_turn, self.progress_at, self.progress_line = len(self.turns), None, None
            self.progress_sequence, self.progress_trusted, self.progress_tail = 0, True, True
            self.progress_spent = False
        unfinished = self.progress_unfinished is not None and line == self.progress_unfinished
        if after[0] is before[0] and after[1:] == before[1:]:
            if not clean or unfinished:
                self.progress_tail = False
            return
        at = dated_row(when(entry.get('timestamp')), entry) if isinstance(entry, dict) else None
        measured = (clean and not unfinished and isinstance(line, int) and isinstance(entry, dict)
                    and entry.get('type') in STEP_KINDS and entry.get('isSidechain') is not True and at is not None)
        if not measured:
            self.progress_tail = False
            if not (opened and clean and not unfinished):
                self.progress_spent = True  # an unmeasured change: no older time stands for the rest of the turn
            return
        self.progress_sequence += 1
        self.progress_line, self.progress_tail = line, True
        if self.progress_at is None or at >= self.progress_at:
            self.progress_at, self.progress_trusted = at, True
        else:
            self.progress_trusted = False  # a clock regression: the step's identity moves, its time cannot

    def progress_mark(self) -> Progress | None:
        """The open turn's measured progress as walked so far, or None (Progress). An unfinished last line leaves
        its tail unknown."""
        if (self.open is None or self.progress_spent or self.progress_at is None
                or self.progress_turn != len(self.turns)):
            return None
        return Progress(self.progress_at, self.progress_turn, self.progress_sequence, self.progress_line,
                        self.progress_trusted, self.progress_tail and self.ends_newline)

    def unassigned_turns(self) -> tuple:
        """Each step of usage outside any open turn as one ledger turn: a negative index in first-seen order (stable
        as the record grows; an entry a turn later claimed keeps its place, empty), its own row's time as start and
        end, or none (no duration either way), no input, so it is charged to no order."""
        return tuple(Turn(index=-(position + 1), started=at, ended=at, input='', reply='', model=model, tokens=tokens,
                          timed=False)
                     for position, (tokens, at, model) in enumerate(self.unassigned.values()))

    def unknown_tools(self, *diagnostic) -> None:
        """A complete line of the record that could not be read, or a row not taken: it may have been an enqueue or a
        departure, so an open hold can no longer close, and one opened later cannot either. It may also have carried
        usage: one step of unknown usage, on the open turn, or outside every turn as unattributed (never zero)."""
        super().unknown_tools(*diagnostic)
        self.cache_calls.reset()
        step = ('unread', self.unread_steps)
        self.unread_steps += 1
        if self.open is not None:
            self.open["usage"][step] = Tokens.unknown()
        else:
            self.unassigned[step] = Tokens.unknown(), None, None  # no time, model or pool is inferred for it
        self.queued_compaction = self.plan_limit_at = None
        self.chain_tip = None  # an unread line, or a row not taken, may have been the chain's next row
        self.unaccountable('an unreadable row')

    def settle_empty(self) -> None:
        """Where the reader's own queue is empty and the rows prove it, as many departures as enqueues since the
        counts last started, every row counted alike (count_row), the counts start again from here. A known item
        that left the reader's queue by its text alone (a user row, an echo, a turn's end) proves nothing by itself:
        the same text may have been typed directly, and the item may still wait."""
        if (self.hold is None and self.unaccounted is None and self.since_empty[0] == self.since_empty[1]
                and not self.queued):
            self.since_empty = [0, 0]

    def notice_left(self) -> None:
        """The textless dequeue just read was a notice leaving with its own row: one textless item and its departure
        leave the hold together. Where nothing is left in it, the record has proved the queue empty."""
        hold = self.hold
        hold.items, hold.departures, hold.unrecorded = hold.items - 1, hold.departures - 1, hold.unrecorded - 1
        self.queued.remove(UNRECORDED)
        if hold.items == 0 and hold.departures == 0 and hold.stuck is None:
            self.hold = None
            self.queued.clear()
            self.queue_slots = [slot for slot in self.queue_slots if slot.phase not in ('queued', 'pending')]
            self.since_empty = [0, 0]

    def settle_hold(self, entry: dict, opened_departures) -> None:
        """A completed turn ends: the hold closes where it settles every item it holds."""
        hold = self.hold
        turn = self.turns[-1] if self.turns else None
        completed = bool(self.completed_turns) and self.completed_turns[-1] is turn
        if hold is None or not completed or not hold.settles(turn, opened_departures=opened_departures,
                                                             session=entry.get('sessionId')):
            return
        self.closed_holds.append((hold.opened_at, turn.ended))
        self.queued.clear()  # every item since the queue was last empty has departed
        self.queue_slots = [slot for slot in self.queue_slots if slot.phase not in ('queued', 'pending')]
        self.hold = None
        self.since_empty = [0, 0]

    def held_unrecorded(self, state):
        """The reading with the hold applied: an open hold keeps its item queued, and a settled one stands only where
        the ship's launches of this record show none joined while it waited."""
        if self.hold is None and not self.closed_holds:
            return state, None
        scope = claude_watch.joined_launches(self.record)
        joins = None if scope is None else [stamp for stamp, _ in scope[1]]
        held = self.hold is not None
        if held and joins is not None and self.hold.opened_at is not None and any(
                stamp > self.hold.opened_at for stamp in joins):
            self.hold.stick('a launch joined while it waited')
        for opened, closed in self.closed_holds:
            if (joins is None or opened is None or closed is None
                    or any(opened < stamp <= closed for stamp in joins)):
                held = True  # its settling cannot be checked against the launches, or a launch joined meanwhile
        if not held:
            return state, None
        queued = tuple(state.queued or ())
        if UNRECORDED not in queued:
            queued += (UNRECORDED,)
        return replace(state, queued=queued), UNRECORDED_HOLD

    def queue_known(self, entry: dict) -> None:
        """A message queued mid-turn; removed when the program takes it, often into the running turn itself."""
        if entry.get('operation') == 'popAll':
            text = draft_return_text(entry)
            matching = draft_return_slot(((slot.text, slot.phase) for slot in self.queue_slots), text)
            if matching is None:
                self.queue_error = 'popAll identity unresolved'
            else:
                slot = self.queue_slots[matching]
                self.queue_slots[matching] = replace(slot, phase='draft')
                self.queued.remove(slot.text)  # return one selected item to draft, never to consumed
            return
        text = unwrap(entry.get("content") or "")
        if entry.get("operation") == "enqueue":
            self.queued.append(text)
            at, session = when(entry.get('timestamp')), entry.get('sessionId')
            known = (self.queue_version in QUEUE_COMPLETION_VERSIONS
                     and set(entry) == {'type', 'operation', 'sessionId', 'timestamp', 'content'}
                     and isinstance(session, str) and bool(session) and bool(text.strip())
                     and at is not None and at.tzinfo is not None
                     and (not _notice_text(text) or background_notification(text) is not None))
            enqueue = self.task_queue.ledger.current if entry is not self.unterminated else None
            self.queue_slots.append(_QueueSlot(text, 'queued', at, session, known, enqueue=enqueue))
        elif entry.get("operation") in ("remove", "dequeue") and text in self.queued:
            self.queued.remove(text)
            self.consumed.append(text)
            matching = next((i for i, slot in enumerate(self.queue_slots)
                             if slot.phase not in ('echo', 'draft') and slot.text == text), None)
            if matching is not None:
                self.queue_slots[matching] = replace(self.queue_slots[matching], phase='echo')
        elif entry.get('operation') == 'dequeue' and 'content' not in entry:
            self.dequeue_textless(entry)
        elif entry.get('operation') not in ('enqueue', 'remove', 'dequeue'):
            # Uncertainty belongs to these candidates, not every later queue reading.
            # Keep their enqueue identity/time for a later native completion.
            self.queue_slots = [replace(slot, phase='pending', uncertain=True)
                                if slot.text.strip() == text.strip() and slot.phase not in ('echo', 'draft') else slot
                                for slot in self.queue_slots]

    def dequeue_textless(self, entry: dict) -> None:
        # An older pending slot could own this departure. Never skip it to use a newer enqueue.
        before = self.queue_slots
        self.queue_slots = [replace(slot, phase='pending') if slot.phase == 'queued' else slot for slot in before]
        index = next((i for i, slot in enumerate(before) if slot.phase in ('queued', 'pending')), None)
        if index is None:
            return
        head = before[index]
        at = when(entry.get('timestamp'))
        if (head.phase != 'queued' or head.text != _COMPACT_COMMAND or head.uncertain
                or self.hold is not None or self.unaccounted is not None
                or self.queue_version not in MANUAL_COMPACT_VERSIONS or entry is self.unterminated
                or entry.get('sessionId') != head.session or head.session != self.record.stem
                or set(entry) != {'type', 'operation', 'sessionId', 'timestamp'}
                or at is None or at.tzinfo is None or head.at is None or head.at.tzinfo is None
                or head.at >= at or self.last_queued_compaction is not None and at <= self.last_queued_compaction):
            return
        selected = self.queue_slots[index]
        others = frozenset(id(new) for old, new in zip(before, self.queue_slots) if old is not new and new is not selected)
        self.queued_compaction = _QueuedCompaction(selected, others, at, self.queue_version)

    def observe_queued_compaction(self, entry: dict, at: datetime | None) -> None:
        """Complete one textless departure only on its own command row and manual compaction boundary."""
        proof = self.queued_compaction
        kind = entry.get('type')
        if (entry.get('sessionId', proof.slot.session) != proof.slot.session
                or entry.get('version', proof.version) != proof.version or entry.get('isSidechain', False)):
            self.queued_compaction = None
            return
        if kind in INPUT_IGNORED or kind in DATA_FLOW_ROWS:
            return
        if kind == 'queue-operation' and entry.get('operation') == 'enqueue':
            return  # an enqueue after the departure cannot be the slot it took
        if kind == 'user' and linked_root(entry, proof.slot.session):
            content = _meta_text(entry)
            if entry.get('isCompactSummary') is True:
                return
            if isinstance(content, str) and content.startswith('<local-command-caveat>'):
                return
            message = entry.get('message')
            if (entry.get('isMeta', False) is False and entry.get('isVirtual', False) is False
                    and isinstance(message, dict) and message.get('role') == 'user'
                    and isinstance(message.get('content'), str) and _COMPACT_COMMAND_ROW.fullmatch(message['content'])
                    and proof.command_at is None and at is not None and at.tzinfo is not None and proof.at <= at):
                proof.command_at = at
            else:
                self.queued_compaction = None
                return
        elif (kind == 'system' and entry.get('subtype') == 'compact_boundary'
              and linked_root(entry, proof.slot.session)
              and isinstance(entry.get('compactMetadata'), dict)
              and entry['compactMetadata'].get('trigger') == 'manual'
              and proof.boundary_at is None and at is not None and at.tzinfo is not None and proof.at < at):
            proof.boundary_at = at
        else:
            self.queued_compaction = None
            return
        if proof.command_at is None or proof.boundary_at is None:
            return
        self.queued_compaction = None
        if proof.command_at >= proof.boundary_at:
            return
        self.queue_slots = [replace(slot, phase='queued') if id(slot) in proof.others else slot
                            for slot in self.queue_slots if slot is not proof.slot]
        self.queued.remove(proof.slot.text)
        self.consumed.append(proof.slot.text)
        self.last_queued_compaction = proof.at
        self.settle_empty()  # count_row already counted the one departure

    def complete_queue(self, entry: dict) -> None:
        """A native completed turn bounds the pending queue, never delivery or tool evidence."""
        at, session = when(entry.get('timestamp')), entry.get('sessionId')
        if (not literal(entry.get('version'), QUEUE_COMPLETION_VERSIONS) or not self.completed_turns
                or not self.completed_turns[-1].timed or at is None or at.tzinfo is None
                or not isinstance(session, str) or not session):
            return
        started = self.completed_turns[-1].started
        if started is None or started.tzinfo is None or started > at:
            return
        kept = []
        for slot in self.queue_slots:
            if (slot.phase in ('queued', 'pending') and slot.known and slot.session == session
                    and slot.at <= at and not _SLASH_COMMAND.fullmatch(slot.text)):
                self.queued.remove(slot.text)
            else:
                kept.append(slot)
        self.queue_slots = kept
        self.settle_empty()

    def content_known(self, content, role: str) -> bool:
        """Classify native blocks for execution proof, independently of accounting."""
        if role == 'user' and isinstance(content, str):
            return True
        if not isinstance(content, list):
            return False
        for block in content:
            if not isinstance(block, dict):
                return False
            kind = block.get('type')
            if kind == 'text':
                known = isinstance(block.get('text'), str)
            elif role == 'assistant' and kind in ('thinking', 'redacted_thinking'):
                known = isinstance(block.get('thinking' if kind == 'thinking' else 'data'), str)
            elif role == 'assistant' and kind == 'tool_use':
                call, name = block.get('id'), block.get('name')
                known = (isinstance(call, str) and bool(call) and call not in self.live_tools
                         and isinstance(name, str) and bool(name) and isinstance(block.get('input'), dict))
            elif role == 'user' and kind == 'tool_result':
                call = block.get('tool_use_id')
                known = (isinstance(call, str) and call in self.live_tools
                         and isinstance(block.get('is_error', False), bool)
                         and (isinstance(block.get('content', ''), str)
                              or self.content_known(block.get('content'), 'result')))
            elif role in ('user', 'result') and kind in ('image', 'document'):
                source = block.get('source')
                known = isinstance(source, dict) and (
                    source.get('type') == 'base64' and isinstance(source.get('data'), str)
                    or source.get('type') == 'url' and isinstance(source.get('url'), str)
                    or kind == 'document' and source.get('type') == 'text' and isinstance(source.get('data'), str)
                    or kind == 'document' and source.get('type') == 'content'
                    and (isinstance(source.get('content'), str) or self.content_known(source.get('content'), 'document')))
            elif role == 'document' and kind == 'image':
                known = self.content_known([block], 'result')
            elif role in ('user', 'result') and kind == 'search_result':
                known = (isinstance(block.get('source'), str) and isinstance(block.get('title'), str)
                         and self.content_known(block.get('content'), 'document'))
            elif role == 'result' and kind == 'tool_reference':
                known = isinstance(block.get('tool_name'), str)
            else:
                known = False
            if not known:
                return False
        return True

    def consume_queued(self, text: str, *, receipt=None) -> None:
        at = when(receipt['attachment']['timestamp']) if receipt is not None else None
        matching = next((i for i, slot in enumerate(self.queue_slots)
                         if slot.text.strip() == text.strip() and (receipt is None or
                            slot.known and slot.session == receipt.get('sessionId') and slot.at <= at)), None)
        if matching is not None:
            slot = self.queue_slots.pop(matching)
            if slot.phase not in ('echo', 'draft') and slot.text in self.queued:
                self.queued.remove(slot.text)
        self.settle_empty()

    def user(self, entry: dict) -> None:
        message = entry.get('message', {})
        if message.get('role', 'user') != 'user' or not self.content_known(message.get('content'), 'user'):
            self.tools_known = False
        scheduled = self.scheduled_text
        if _meta_user_text(entry, self.binding) and scheduled is None:
            at = when(entry.get('timestamp'))
            if self.open is None:
                self.start_notice_turn(at)
            else:
                self.open['reminder_unanswered'] = True
                self.open.pop('refresh_answer', None)
                # Only a complete, dated reminder linked to the preceding answer can keep this refresh input.
                previous = self.open.pop('refresh_end_marker', None)
                if ('refresh_input' in self.open and (previous is None or not self.refresh_root(entry, at, meta=True)
                        or entry.get('parentUuid') != previous[0] or entry['uuid'] == previous[0] or at < previous[1])):
                    del self.open['refresh_input']
            return
        text = scheduled if scheduled is not None else prompt_text(entry, self.binding)
        content = entry.get("message", {}).get("content")
        if user_notice(entry, self.binding):
            self.consume_queued(content)
            if self.open is None:
                self.notice_input = content
                self.notice_unanswered, self.notice_at = True, when(entry.get('timestamp'))
            return
        if isinstance(content, str) and content.startswith("<local-command-stdout>"):
            if match := set_model_match(content, self.binding.measured('model', entry.get('version'))):
                self.model = match.group(1)  # the display name, until the next assistant entry names the id
            if match := SET_EFFORT.search(content):
                self.effort = match.group(1)
            return
        if text is not None and text.startswith(INTERRUPTED):
            if self.open is not None:
                self.end(when(entry.get("timestamp")))
            return
        if text is not None:
            self.notice_input = None
            self.notice_unanswered = False
            self.orphan_auth = None
            self.last_input, self.last_input_at = text, when(entry.get("timestamp"))
            self.watch_input_id = None
            self.consume_queued(text)
            if self.open is not None:
                self.end(self.last_input_at, completed=False)  # a later prompt bounds accounting, not terminal evidence
            self.start_turn({"started": self.last_input_at, "input": text, "usage": {}, "tools": [],
                         "reply": "", "model": None, "subagents": self.subagent_turns})
            self.refresh_input(entry, self.last_input_at)
            session = entry.get('sessionId')
            version = entry.get('version')
            # The typed root an error may end: its version as either error gate reads it.
            if ((TERMINAL_ERROR_VERSION in (self.binding.measured('terminal-overload', version),
                                            self.binding.measured('usage-refusal', version)))
                    and entry.get('isSidechain') is False
                    and entry.get('isMeta', False) is False and message.get('role') == 'user'
                    and self.last_input_at is not None and isinstance(session, str) and session):
                self.open['terminal_error_session'] = session
                uuid = entry.get('uuid')
                if isinstance(uuid, str) and uuid and text.strip() and entry.get('isVirtual', False) is False:
                    self.open['usage_refusal_chain'] = [uuid]
                    self.open['provider_error_parent'] = uuid, 'user'
                    self.open['typed_root'] = uuid
                    if native_task_id(uuid):
                        self.open['typed_request'] = (uuid,)  # the root, then each lineage row (typed_request_attachment)
            return
        for block in entry.get("message", {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                if block.get('tool_use_id') in self.started_calls and not self.call_root(entry):
                    self.tools_known = False
                self.background.result(block.get('tool_use_id'), entry, block, when(entry.get('timestamp')),
                                       linked=linked_root(entry, self.record.stem))
                self.children.result(block.get('tool_use_id'), entry, block, when(entry.get('timestamp')))
                self.close_tool(block.get("tool_use_id"), when(entry.get("timestamp")), bool(block.get("is_error")))
                if self.open is not None and self._provider_error_root(entry):
                    self.open['provider_error_parent'] = entry['uuid'], 'user'

    def typed_request_attachment(self, entry: dict) -> None:
        """Extend a typed prompt's first-request lineage by the next measured context attachment
        (TYPED_REQUEST_ATTACHMENTS, in order, each the parent of the next). Only the whole lineage gives a provider
        error its parent; any other attachment ends it, and with it a parent the whole lineage gave. Each row continues
        the main chain directly (no row with a uuid between), and every id in it is distinct."""
        if self.open is None or (lineage := self.open.get('typed_request')) is None:
            return
        count, tip = len(lineage) - 1, lineage[-1]
        attachment, uuid = entry.get('attachment'), entry.get('uuid')
        if (count < len(TYPED_REQUEST_ATTACHMENTS) and isinstance(attachment, dict)
                and attachment.get('type') == TYPED_REQUEST_ATTACHMENTS[count] and entry.get('parentUuid') == tip
                and self.chain_parent is not None and self.chain_parent[0] == tip
                and native_task_id(uuid) and uuid not in lineage and entry is not self.unterminated
                and all(entry.get(key, False) is False for key in ('isMeta', 'isVirtual'))
                and self._provider_error_root(entry)):
            self.open['typed_request'] = (*lineage, uuid)
            if count + 1 == len(TYPED_REQUEST_ATTACHMENTS):
                self.open['provider_error_parent'] = uuid, 'attachment'
            return
        del self.open['typed_request']
        if self.open.get('provider_error_parent', (None, None))[1] == 'attachment':
            del self.open['provider_error_parent']  # the lineage it closed is no longer the chain's tip

    def usage_refusal_attachment(self, entry: dict) -> None:
        """Extend the bounded lineage from a typed root through measured context rows."""
        if self.open is None or not (chain := self.open.get('usage_refusal_chain')):
            return
        if (self.binding.measured('usage-refusal', entry.get('version')) == TERMINAL_ERROR_VERSION
                and entry.get('sessionId') == self.open['terminal_error_session']
                and usage_refusal_attachment_shape(entry, chain)):
            chain.append(entry['uuid'])
        else:
            del self.open['usage_refusal_chain']

    def assistant(self, entry: dict, *, plan_wall=False) -> None:
        """One entry per content block, all carrying the message's usage and stop reason.

        A stop reason alone cannot end a turn: the program may take a queued message into
        the same turn after an ``end_turn`` block. A measured terminal API error can end
        the simple turn that produced it without a duration row.
        """
        message = entry.get("message", {})
        self.notice_unanswered = False  # the program has answered: its reply row decides from here
        if (self.open is None and self.notice_input is not None
                and message.get('role') == 'assistant'
                and self.content_known(message.get('content'), 'assistant')):
            text, self.notice_input = self.notice_input, None
            self.orphan_auth = None
            self.start_turn({"started": when(entry.get('timestamp')), "input": text,
                             "usage": {}, "tools": [], "reply": "", "model": None,
                             "subagents": self.subagent_turns})
        # Claude Code 2.1.317: a synthetic assistant API error, then turn_duration.
        # Classify the native code, never login words quoted in a user's text.
        if self.open is not None and entry.get('isApiErrorMessage') is True:
            # The established overload path below owns those rows, including where it cannot prove an end.
            if not self.open.get('api_error') and not _overload_error(entry):
                failure = self._provider_error_end(entry, message)
                if failure is not None:
                    self.provider_error = failure, entry['uuid']
            self.open['api_error'] = True
            if _error_version(entry, self.binding) != TERMINAL_ERROR_VERSION and linked_root(entry, self.record.stem):
                self.open['error_hold'] = API_ERROR_UNMEASURED
        content = message.get('content')
        if self.open is not None:
            self.open.pop('provider_error_parent', None)
            self.open.pop('typed_request', None)
            if (entry.get('isApiErrorMessage', False) is False and entry.get('isSidechain') is False
                    and entry.get('error') is None and isinstance(message.get('model'), str) and message['model']
                    and message.get('role') == 'assistant' and self.content_known(content, 'assistant')
                    and any(b.get('type') == 'text' and b.get('text', '').strip() for b in content)):
                self.open['normal_output'] = True
                if self._provider_error_root(entry):
                    self.open['provider_error_parent'] = entry['uuid'], 'assistant'
            elif (entry.get('isApiErrorMessage', False) is False and entry.get('isSidechain') is False
                    and entry.get('error') is None and isinstance(message.get('model'), str) and message['model']
                    and message['model'] != SYNTHETIC_MODEL and message.get('role') == 'assistant'
                    and message.get('stop_reason') == 'end_turn' and self.content_known(content, 'assistant')
                    and isinstance(content, list) and content
                    and all(isinstance(b, dict) and b.get('type') == 'thinking' for b in content)
                    and self._provider_error_root(entry)):
                # As measured on 2.1.331: a reply cut off mid-stream after its thinking alone (form B's other parent).
                self.open['provider_error_parent'] = entry['uuid'], 'thinking'
        if (entry.get('isApiErrorMessage') is True and entry.get('error') == 'authentication_failed'
                and entry.get('isSidechain') is False
                and message.get('role') == 'assistant' and message.get('stop_reason') == 'stop_sequence'
                and isinstance(content, list) and content
                and all(isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str)
                        for b in content)):
            failure = TurnFailure(AUTHENTICATION, when(entry.get('timestamp')),
                                  kind=AUTHENTICATION, code='authentication_failed')
            if self.open is None:
                self.orphan_auth = failure
            else:
                self.open['auth_failure'] = failure
        if message.get('role', 'assistant') != 'assistant' or not self.content_known(message.get('content'), 'assistant'):
            self.tools_known = False
        if not _synthetic_model(entry, message):
            self.model = message.get("model") or self.model  # a native error envelope names no model that ran
        self.effort = entry.get("effort") or self.effort
        if self.open is None:
            if any(block.get('type') == 'tool_use' for block in message.get('content') or []):
                self.tools_known = False  # an out-of-turn call is not absent execution
                for block in message.get('content') or []:
                    if block.get('type') == 'tool_use':
                        self.background.unread_call(block.get('id'), block.get('name'))  # never handed to the walk
            self.cache_calls.reset()
            # Its usage is kept, as a turn's own steps are, but outside every turn: unattributed, never discarded.
            # A step a turn already counted is never counted again here. Its time is its own row's, or none.
            key = message.get("id") or entry.get("requestId") or entry.get("uuid") or ('row', len(self.unassigned))
            measured = usage_tokens(message.get("usage"))
            if key not in self.turn_steps and (key not in self.unassigned or measured.complete):
                # Only this row's own model, never one carried from an earlier turn: an unknown model is never priced
                # at another model's rate.
                own = message.get("model")
                model = own if isinstance(own, str) and own and not _synthetic_model(entry, message) else None
                self.unassigned[key] = measured, when(entry.get("timestamp")), model
            return
        answer_end = (message.get('stop_reason') == 'end_turn' and message.get('role') == 'assistant'
                      and entry.get('error') is None and self.content_known(content, 'assistant'))
        if answer_end:
            self.open.pop('reminder_unanswered', None)
        if 'refresh_input' in self.open:
            self.open.pop('refresh_answer', None)
            self.open.pop('refresh_end_marker', None)
            stamp = when(entry.get('timestamp'))
            if answer_end and self.refresh_root(entry, stamp):
                marker = entry['uuid'], stamp
                self.open['refresh_end_marker'] = marker  # a thinking-only end can parent a reminder
                if any(block.get('type') == 'text' and block.get('text', '').strip() for block in content):
                    self.open['refresh_answer'] = marker  # only outward text can own the final duration
        if plan_wall and 'watch_turn' in self.open:
            self.plan_limit_at = self._plan_limit_end(entry, message)
        terminal_at = self._terminal_error_end(entry, message)
        if terminal_at is None and (refused := self._limit_refused_mid_turn(entry, message)) is not None:
            self.open['limit_refused'] = refused  # until any later row of the turn (take)
        self.open["model"] = self.model
        key = message.get("id") or entry.get("requestId") or entry.get("uuid") or len(self.open["usage"])
        measured = usage_tokens(message.get("usage"))
        if key not in self.open["usage"] or measured.complete:
            self.open["usage"][key] = measured
        if measured.complete:
            self.cache_calls.block(entry, message, self.open, self.turn_steps)
        else:
            self.cache_calls.reject(self.open, key)
        self.turn_steps.add(key)
        if key in self.unassigned:
            # First seen outside every turn, now proved this turn's step: the turn counts it, and the outside entry
            # keeps its place (its index never moves) with nothing in it, so the step is never counted twice.
            _, at, model = self.unassigned[key]
            self.unassigned[key] = Tokens(), at, model
        for block in message.get("content") or []:
            if block.get("type") == "tool_use":
                name = block.get('name', '?')
                arguments = block.get('input')
                linked = linked_root(entry, self.record.stem)
                call = block.get('id')
                if call in self.started_calls:
                    # Children.observe already counted every block in this row. Input may change at permission time.
                    start = self.open.get('call_starts', {}).pop(call, None)
                    if (start is None or self.children.calls[call] != 1 or not self.call_root(entry)
                            or name != start.name):
                        self.tools_known = False
                child = self.children.call(call, name, arguments, when(entry.get('timestamp')),
                                           entry.get('version'), linked=linked)
                if (call in self.live_tools or name in ('Task', 'Agent') and not child
                        or arguments is not None and not isinstance(arguments, dict)
                        or name != 'Bash' and not child and isinstance(arguments, dict) and arguments.get('run_in_background')):
                    self.tools_known = False  # delegation remains opaque; measured Bash has its own lifetime
                self.background.call(call, name, arguments, when(entry.get('timestamp')),
                                     entry.get('version'), linked=linked, row_uuid=entry.get('uuid'),
                                     dated=dated_row(when(entry.get('timestamp')), entry) is not None)
                self.open_call(call, name, when(entry.get('timestamp')))
            elif block.get("type") == "text" and block.get("text"):
                self.open["reply"] = (self.open["reply"] + "\n\n" + block["text"]).strip()
        if terminal_at is not None:
            self.provider_error = None
            self.end(terminal_at, native_end=True)

    def _provider_error_root(self, entry: dict) -> bool:
        session = self.record.stem
        return (self.open.get('terminal_error_session') == session and linked_root(entry, session)
                and entry.get('version') == TERMINAL_ERROR_VERSION and native_task_id(entry.get('uuid'))
                and entry is not self.unterminated)

    def _provider_error_end(self, entry: dict, message: dict) -> TurnFailure | None:
        """The pinned interactive program emits these assistant rows after automatic retries stop.

        A retry has its own system/api_error form, or does not write a row. The assistant envelope alone
        does not prove this end for any other error or release.
        """
        parent, parent_kind = self.open.get('provider_error_parent', (None, None))
        at = dated_row(when(entry.get('timestamp')), entry)
        if (not self._provider_error_root(entry) or entry.get('session_id') != self.record.stem
                or entry.get('entrypoint') != 'cli' or entry.get('userType') != 'external'
                or entry.get('madeBy') != 'model' or at is None or at < self.open['started']
                or not native_task_id(parent) or parent != entry.get('parentUuid') or parent == entry['uuid']
                or entry.get('error') != 'server_error' or entry.get('quotaLimits') is not None
                or message.get('stop_details') is not None or message.get('diagnostics') is not None
                or not _error_envelope(entry, message) or usage_tokens(message.get('usage')) != Tokens()):
            return None
        if parent_kind == 'user' and 'apiError' not in entry and _failed_request_shape(entry, message):
            status = entry.get('apiErrorStatus')
            if 'apiErrorStatus' in entry and type(status) is not int:
                return None
            detail = 'The provider reported a server error.' if status is None else f'The provider returned HTTP {status}.'
            return TurnFailure(detail, at, code='server_error')
        # The measured connection forms continue the main chain directly: their parent is the last row with a uuid.
        adjacent = self.chain_parent is not None and self.chain_parent[0] == parent
        if parent_kind in ('user', 'attachment') and _unreached_request_shape(entry, message):
            # Measured on 2.1.331 after retries that never reached the provider. Its two measured parents: the
            # result of a tool (output as the existing rule gives it), or the last context attachment of a typed
            # prompt's first request, which proves the turn had no model output at all.
            if not adjacent:
                return None
            if parent_kind == 'user':
                if parent == self.open.get('typed_root'):
                    return None  # a typed prompt as the direct parent is unmeasured
                return TurnFailure(UNREACHED, at, code='connection_failed')
            lineage = self.open.get('typed_request', ())
            if (len(lineage) != len(TYPED_REQUEST_ATTACHMENTS) + 1 or lineage[-1] != parent or entry['uuid'] in lineage
                    or self.open['usage'] or self.open['tools'] or self.live_tools or self.open.get('normal_output')):
                return None
            return TurnFailure(UNREACHED, at, model_output=False, code='connection_failed')
        if (parent_kind in ('assistant', 'thinking') and (parent_kind == 'assistant' or adjacent)
                and entry.get('apiError') == 'connection_failed' and 'apiErrorStatus' not in entry
                and entry.get('truncatedAfterOutput') is True and entry.get('streamCutCause') == 'stale_connection'
                and entry.get('streamWatchdogGaveUp', False) is False and 'failedResponseHadNoToolCall' not in entry):
            return TurnFailure('The provider connection was lost mid-response.', at, model_output=True,
                               code='connection_failed')
        return None

    def _terminal_error_end(self, entry: dict, message: dict) -> datetime | None:
        session = self.open.get('terminal_error_session')
        if (session is None or entry.get('sessionId') != session
                or self.open['usage'] or self.open['tools'] or self.live_tools
                or not _terminal_api_error(entry, message, self.binding)):
            return None
        if not _overload_error(entry) and (entry is self.unterminated
                                          or not _usage_limit_refusal(entry, self.open.get('usage_refusal_chain', []))):
            return None
        at = when(entry.get('timestamp'))
        if at is not None and at >= self.open['started']:
            # Check background evidence separately. Unknown rows may independently limit
            # execution knowledge, and queued input still needs its own receipt.
            background = self.background.state(State(pending_tools=()))
            if background.pending_tools == ():
                return at
        return None

    def _chain_step(self, entry: dict):
        """The main-chain tip after ENTRY. Only a row without a uuid at all (queue operations, requests and their blobs,
        session metadata such as titles, names, modes, owner, latches, the last prompt and the bridge pointer) leaves
        it as it was. A complete root row of this session, user, assistant, attachment or system, becomes it. Every
        other row that carries a uuid, a sidechain's included, and an unfinished row end it: no predecessor is carried
        across it. As measured on 2.1.331, each refusal's parent is the row so found (Pike's topology check)."""
        uuid = entry.get('uuid')
        if entry is self.unterminated:
            return None
        if 'uuid' not in entry:
            return self.chain_tip
        if not isinstance(uuid, str) or not uuid:
            return None
        if (entry.get('isSidechain') is False and entry.get('sessionId') == self.record.stem
                and entry.get('type') in ('user', 'assistant', 'attachment', 'system')):
            return uuid, when(entry.get('timestamp'))
        return None

    def _limit_refused_mid_turn(self, entry: dict, message: dict) -> LimitRefused | None:
        """The provider's refusal at a subscription limit, as the open turn's own row, after the turn's earlier work,
        continuing the turn's own chain: its parent is the last complete main-chain row of this session before it,
        dated within the turn (_chain_step). It is the measured terminal envelope (terminal_api_error_shape) of a 429 carrying rejected-limit info in a refused
        window, without overage or a paused daily cap, on this record's own session and the measured version, dated
        within the turn, with no tool call live. _terminal_error_end ends only a turn with no earlier work; this
        names the later case for a pool move, never for turn accounting. Nothing about the refusal is guessed: any
        field out of form is None."""
        at, uuid = when(entry.get('timestamp')), entry.get('uuid')
        parent = self.chain_parent
        if (parent is None or entry.get('parentUuid') != parent[0] or parent[1] is None
                or parent[1] < self.open['started']):
            return None  # not the continuation of this turn's own proved chain
        if (entry is self.unterminated or self.live_tools or at is None or at < self.open['started']
                or not isinstance(uuid, str) or not uuid or entry.get('sessionId') != self.record.stem
                or entry.get('isSidechain') is not False or entry.get('apiErrorStatus') != 429
                or _error_version(entry, self.binding) != TERMINAL_ERROR_VERSION
                or not terminal_api_error_shape(entry, message)):
            return None
        info = rejected_limit_info(entry)
        window = info.get('rateLimitType') if isinstance(info, dict) else None
        if (isinstance(window, str) and window in REFUSED_WINDOWS and type(info.get('resetsAt')) is int
                and info.get('isUsingOverage') is False and info.get('dailyCapPaused', False) is False):
            return LimitRefused(at, f'limit:{uuid}')
        return None

    def _plan_limit_end(self, entry: dict, message: dict) -> datetime | None:
        if (entry is self.unterminated or self.open['usage'] or self.open['tools'] or self.live_tools
                or not terminal_api_error_shape(entry, message)):
            return None
        watch = self.open['watch_turn']
        if (watch.parent == entry.get('uuid') and watch.answered
                and _usage_limit_refusal(entry, [self.open['watch_notice']])):
            return watch.latest  # advance proved the row's version, root, parent and time
        return None

    def end(self, at: datetime | None, *, completed: bool = True, native_end: bool = False) -> None:
        self.notice_input = None
        self.notice_unanswered = False
        self.refresh_closed = None
        turn = self.close_turn()
        if turn.get('call_starts'):
            self.tools_known = False  # no later turn can supply the missing block
        self.record_turn(self.turn(turn, at, native_end=native_end),
                         at if completed and (not (turn.keys() & {'watch_turn', 'task_callback'}) or native_end) else None)

    def turn(self, turn, at, *, native_end=False, end_reason=None, failure=None):
        tokens = sum(turn["usage"].values(), Tokens()) if turn["usage"] else Tokens.unknown()
        amounts = turn.get("idle_writes")
        return _ClaudeTurn(
            index=len(self.turns),
            started=turn["started"] or at,
            ended=at or turn["started"],
            input=turn["input"],
            reply=turn["reply"],
            model=turn["model"],
            tokens=tokens,
            _claude_idle_rewrite=sum(amounts.values()) if amounts else None,
            _claude_terminal_notice=bool(turn.get('terminal_notice')) and turn['input'] == '',
            tools=tuple(turn["tools"]),
            subagent_turns=self.subagent_turns - turn["subagents"],
            failure=failure or turn.get('auth_failure'),
            end_reason=end_reason,
            successful=(False if turn.get('api_error') else
                        True if native_end and turn.get('normal_output') else None),
        )

    def marked_read_bookkeeping(self, entry) -> bool:
        """The ordinary reading knows no marked Read row: every reader but the one below keeps it tools-unknown."""
        return False


class _MarkedReadExecution(_Reader):
    """For the refresh fallback and the scoped inbox view only. A separate, uncached reread of
    execution that knows two measured 2.1.331 bookkeeping rows of the record's own session, which the quiet reader
    already proves. One is the plain row holding one native Read event marked no_message, alone
    (_marked_bookkeeping). The other is a compaction snapshot restating only such Reads already read so, earlier
    (_marked_read_restated; a Remote Control input in it is never counted here, so it stays unknown). Each still passes
    every other observer; nothing is dropped, and an unknown already set stays set. Every other data-flow form, another
    session or another writer stays tools-unknown, and data_flow_metadata, the receipt reader, the queues and the
    callbacks read these rows as before."""

    def __init__(self, record: Path, snapshot=None, binding=UNBOUND):
        self.root_version = None  # the last explicit version of a root row of the record's own session
        self.marked_reads = set()  # the marked Read events read alone in a plain row
        self.marked_rows = 0  # the rows this reading knew that the ordinary reading does not
        super().__init__(record, snapshot, binding)

    def take(self, entry: dict, *, line=None) -> None:
        if (isinstance(entry, dict) and linked_root(entry, self.record.stem)
                and isinstance(entry.get('version'), str) and entry['version']):
            self.root_version = entry['version']
        super().take(entry, line=line)

    def marked_read_bookkeeping(self, entry) -> bool:
        session = self.record.stem
        if (entry is self.unterminated or entry.get('sessionId') != session
                or self.binding.measured('remote-wake', self.root_version) != LINKED_VERSION):
            return False
        flagged = _marked_bookkeeping(entry, session)
        if flagged is not None and 'snapshot' not in entry and data_flow_metadata(flagged):
            reads = _marked_reads(entry, flagged)
            if not reads:
                return False  # a marked SendMessage row: not this reading's form
            self.marked_reads |= reads
        elif not _marked_read_restated(entry, session, self.marked_reads, set()):
            return False
        self.marked_rows += 1
        return True


class _InboxExecution(_MarkedReadExecution):
    """Uncached .331 inbox proof. Preserve every observer and name only the physical bookkeeping rows
    that the wake can account for independently of its ordinary receipt reading."""

    def __init__(self, record, snapshot, binding):
        self.notes = set()
        super().__init__(record, snapshot, binding)

    def marked_read_bookkeeping(self, entry):
        return self.root_version == LINKED_VERSION and super().marked_read_bookkeeping(entry)

    def take(self, entry, *, line=None):
        before = self.marked_rows
        super().take(entry, line=line)
        if self.marked_rows != before or (
                entry.get('type') == HISTORY_SUPPRESSION and self.queue_version == LINKED_VERSION
                and entry.get('sessionId') == self.record.stem and _history_suppression(entry)):
            self.notes.add(line)

    def inbox_hold(self, state, original):
        """Explain doubt before the queue overrides the tools. Only the ordinary notice proof may lift a queue."""
        if self.remote_input.pending:
            return 'remote input request unproved'
        if self.metadata_session is not None and self.children.sessions != {self.metadata_session}:
            return 'metadata session mismatch'
        startup = self.remote_control_startup
        if startup.linked and self.children.sessions - {startup.session}:
            return 'linked session mismatch'
        if self.children.added_doubt:
            return 'child doubt'
        if state.pending_tools is None and getattr(state, 'own_watch_completion', None) is None:
            return getattr(state, '_background_blocker', 'unresolved background task')
        if not self.notes:
            return 'no measured bookkeeping explains the tool doubt'
        if (self.root_version != LINKED_VERSION
                or state.turn_open is not False or state.queued != () or state.queue_error != original.queue_error
                or state.open_tool is not None or state.active_tools != original.active_tools
                or state.last_input_at != original.last_input_at or state.completed_turns != original.completed_turns):
            return 'completed turn or tool evidence changed'
        if getattr(state, 'own_watch_completion', None) is not None:
            return None
        if state.pending_tools == () and not state.active_tools:
            return None
        if state.pending_tools != ('Bash',) or len(state.active_tools) != 1:
            return 'other tools are active'
        called = state.active_tools[0].inbox_watch_started
        bg = self.background
        matches = [task for task in bg.tasks.values() if task.inbox_watch_started == called]
        if (called is None or len(matches) != 1 or matches[0].version != LINKED_VERSION
                or bg.unbound or bg.early or matches[0].call in bg.unknown_calls
                or matches[0].invalid or matches[0].undated_evidence
                or matches[0].phase != 'pending' or matches[0].watch is None
                or not matches[0].watch.exact_acknowledgement):
            return 'single acknowledged inbox watch unproved'
        return None


state = _Reader.read_state
turns = _Reader.read_turns
read = _Reader.read


@dataclass(frozen=True)
class _BoundOwner:
    """A bound reading's own reader, beside the unbound one: its key in a reading pass (reading_scope) and in the
    compaction cache, which also reads the state through it (compactions.read)."""

    binding: eligibility.Binding
    reading_fingerprint = staticmethod(children_fingerprint)

    def read_snapshot(self, record, snapshot):
        return _Reader.read_snapshot(record, snapshot, self.binding)


def read_bound(record: Path, binding=UNBOUND):
    """The state and turns of one reading under its binding; an unbound one is the ordinary read."""
    if not binding.key:
        return read(record)
    from . import reading_scope
    with json_record._read_lock:
        return reading_scope.read(_BoundOwner(binding), record,
                                  lambda: _Reader.read_snapshot(record, _Reader.parse_snapshot(record), binding))


class _Reading:
    """A reading method on the class, unbound as ever, or on a seat's adapter, bound where its binder proves it."""

    def __init__(self, function):
        self.function = function

    def __get__(self, instance, owner):
        def call(record, *args, **kwargs):
            binding = instance.binding(record) if instance is not None else UNBOUND
            return self.function(owner, record, binding, *args, **kwargs)
        return call



# -- the adapter -----------------------------------------------------------------------------

RULE = re.compile(r"^─{10,}")
BOX_START = re.compile(r"^❯[  ]?(.*)$")
MODE_LINE = re.compile(r"[○◐●◑] (\w+) · /effort")
# The working sign is one of the spinner's glyphs, a verb and the turn's running time. Past the first minute the
# time leads with minutes ("(1m 32s", 2.1.317; "(3m 38s", 2.1.325) and past the first hour with hours
# ("(1h 0m 43s", 2.1.325); "✽" is one of the glyphs (2.1.317). All measured on the ship's own seats,
# 15 November 2026.
WORKING = re.compile(r"esc to interrupt|^[*✻✶✳✢✽·⠂⠄⠆] \S+… \((?:\d+h )?(?:\d+m )?\d+s", re.M)
# The composer's bottom line names what the program runs in its background. Each form is matched whole and only
# on the version it was measured on. The original forms were captured on 15 November 2026:
#   2.1.317  with nothing in the background the mode is followed by its cycling hint; with work the hint gives
#            way to the count of shells, and of one monitor beside them. One feedback draft can appear beside
#            the cycling hint at rest or beside a single shell. A helper agent adds a hint beside the cycling hint
#            and a panel of its own below the line (a throwaway seat's capture);
#            for some thirty seconds after it ended, and for the first seconds after a launch, a hint alone
#   2.1.325  the same two bodies, each followed by the name of the session's published page; a helper agent
#            running in the background adds a panel of its own below the line, gone when the helper ends
#   2.1.331  the mover witness saw the cycling hint with no shell after restart and the manage hint
#            with one shell (its inbox watch) before and after manual compaction.
# Any other bottom line, or one that is not the screen's last, says nothing here.
BOTTOM_LINES = {
    "2.1.317": re.compile(r"  ⏵⏵ bypass permissions on(?: \(shift\+tab to cycle\)(?: · 1 feedback draft)?"
                          r"| · (?P<shells>[1-9]\d*) (?P<noun>shells?)"
                          r"(?:(?P<monitor>, 1 monitor)|(?<= · 1 shell) · 1 feedback draft)?)"),
    "2.1.325": re.compile(r"  ⏵⏵ bypass permissions on(?: \(shift\+tab to cycle\)"
                          r"| · (?P<shells>[1-9]\d*) (?P<noun>shells?)) · ⧉ \S+"),
    LINKED_VERSION: re.compile(r"  ⏵⏵ bypass permissions on(?: \(shift\+tab to cycle\)"
                               r"| · (?P<shells>1) (?P<noun>shell) · ↓ to manage)"),
}
SET_MODEL = re.compile(r"Set model to `?([^`]+?)`? and saved")
SESSION_MODEL = re.compile(r"Set model to `?([^`\r\n]+?)`? for this session only")
SET_EFFORT = re.compile(r"Set effort level to `?(\w+)`?")
QUEUED_PLACEHOLDER = "Press up to edit queued messages"
# Exact native IDs established in assistant rows. ModelPicker/account catalogs may override display names:
# a display-only command-output line never establishes identity or record confirmation.
MODEL_IDENTITIES = frozenset({'claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'})
# A conversation summary's writer and model, as the compaction reader measures them: MODEL_IDENTITIES on any measured
# 2.1 writer, and Fable 5.2 on the one writer it was measured on. MODEL_IDENTITIES itself is unchanged.
SUMMARY_FABLE, SUMMARY_FABLE_VERSION = 'claude-fable-5-2', '2.1.331'
# The one writer whose summaries may descend from the latest assistant through sibling tool-result rows.
SUMMARY_BRANCH_VERSION = '2.1.331'


def summary_model(model, version) -> bool:
    return model in MODEL_IDENTITIES or (model == SUMMARY_FABLE and version == SUMMARY_FABLE_VERSION)


def tool_results_only(row) -> bool:
    """A user row whose content is one or more tool results and nothing else."""
    message = row.get('message')
    blocks = message.get('content') if isinstance(message, dict) else None
    return (isinstance(blocks, list) and bool(blocks)
            and all(isinstance(block, dict) and block.get('type') == 'tool_result' for block in blocks))
CONTROL_VERSION = '2.1.331'
CONTROL_VERSIONS = frozenset({'2.1.317', CONTROL_VERSION})
MODEL_QUESTION = 'Switch model?'
NAMED_CONTROL_EFFORTS = frozenset({'low', 'medium', 'high', 'xhigh', 'max'})


def set_model_match(content: str, version: str | None):
    return SET_MODEL.search(content) or (SESSION_MODEL.search(content) if version == CONTROL_VERSION else None)


def screen_reader_boolean(value: str | None) -> bool | None:
    """2.1.317's tri-state env parser; an unrecognized token falls through to settings."""
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    if token in {'1', 'true', 'yes', 'on'}:
        return True
    if token in {'0', 'false', 'no', 'off'}:
        return False
    return None


def catalog_display(data: dict, target: str, *, launched: datetime, now: datetime,
                    unique_name: bool = False) -> tuple[str, int, int] | None:
    """A fresh persisted catalog candidate, not proof of the process's in-memory name or native ID."""
    try:
        if not isinstance(target, str) or not target:
            return None
        if type(data['version']) is not int or data['version'] != 2:
            return None
        fetched, stale = data['fetchedAt'], data['staleAt']
        if (type(fetched) is not int or type(stale) is not int
                or launched.tzinfo is None or now.tzinfo is None):
            return None
        start_ms, now_ms = int(launched.timestamp() * 1000), int(now.timestamp() * 1000)
        if not (0 <= fetched <= now_ms < stale and start_ms <= now_ms and start_ms < stale):
            return None
        rows = data['catalog']['config']['models']
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return None
        matching = [row for row in rows if row.get('id') == target]
        if len(matching) != 1:
            return None
        name = matching[0]['name']
        if not isinstance(name, str) or not name or len(name) > 200 or not all(c.isprintable() for c in name):
            return None
        if unique_name and sum(row.get('name') == name for row in rows) != 1:
            return None
        return name, fetched, stale
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None


def model_display(seat, target, launched):
    """A per-seat fresh catalog precondition, never a global display-name alias."""
    try:
        if launched is None or launched.version not in CONTROL_VERSIONS:
            return None
        candidate = launched.version == CONTROL_VERSION
        argv = launched.argv
        if ('--settings' in argv or '--setting-sources' not in argv
                or argv[argv.index('--setting-sources') + 1] != 'user'):
            return None
        settings_path = seat.home / 'settings.json'
        settings_raw = settings_path.read_bytes()
        settings = json.loads(settings_raw)
        if not isinstance(settings, dict) or 'modelPicker' in settings:
            return None
        # Managed settings may override a user's complete model-picker table. Their presence is
        # unsupported here; a missing or ambiguous catalog never falls back to the bundled table.
        if Path('/etc/claude-code').exists():
            return None
        candidates = []
        for path in (seat.home / 'cache' / 'model-catalog').glob('*.json'):
            raw = path.read_bytes()
            data = json.loads(raw)
            bound = catalog_display(data, target, launched=launched.when, now=datetime.now(timezone.utc),
                                    unique_name=candidate)
            if bound is not None:
                display, fetched, stale = bound
                candidates.append(dict(display=display, catalog=str(path), fetched=fetched, stale=stale,
                                       digest=hashlib.sha256(raw).hexdigest(),
                                       settings=hashlib.sha256(settings_raw).hexdigest()))
                if candidate:
                    candidates[-1].update(version=launched.version, target=target)
        if settings_path.read_bytes() != settings_raw:
            return None
        return candidates[0] if len(candidates) == 1 else None
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        return None


def control_suffix(record, origin):
    """Bounded complete rows after one unchanged native prefix, with no raw persistence."""
    try:
        if str(record) != origin['path']:
            return None
        bound = record_file.bound_of(record, 'claude')
        with record_file.Opened(record, bound) as stream:  # never a link, never without end
            before = stream.stat
            offset = origin['offset']
            if (type(offset) is not int or not 0 <= offset <= before.st_size <= bound
                    or (before.st_dev, before.st_ino) != (origin['device'], origin['inode'])):
                return None
            digest, left = hashlib.sha256(), offset
            while left:
                chunk = stream.read(min(left, 65536))
                if not chunk:
                    return None
                digest.update(chunk)
                left -= len(chunk)
            if digest.hexdigest() != origin['prefix']:
                return None
            # A large or partial suffix is unknown, not truncated into an apparent result.
            suffix = stream.read(2 * 1024 * 1024 + 1)
        if len(suffix) > 2 * 1024 * 1024 or suffix and not suffix.endswith(b'\n'):
            return None
        rows = [json.loads(line) for line in suffix.splitlines()]
        if any(not isinstance(row, dict) for row in rows):
            return None
        after = record.stat()
        if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            return None
        return rows
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def control_origin(record: Path | None, display: dict, *, launch: dict | None = None) -> dict | None:
    """Complete-row record boundary for an adapter-proved display binding."""
    if record is None:
        if launch is None or display.get('synthetic') is not True:
            return None
        return dict(path=None, device=None, inode=None, offset=0, prefix=hashlib.sha256(b'').hexdigest(),
                    display=display, first_record_launch=dict(launch))
    try:
        digest = hashlib.sha256()
        tail = b''
        bound = record_file.bound_of(record, 'claude')
        with record_file.Opened(record, bound) as stream:  # never a link, never without end
            before = stream.stat
            if before.st_size > bound:
                return None
            for chunk in iter(lambda: stream.read(65536), b''):
                digest.update(chunk)
                tail = chunk[-1:]
        after = record.stat()
        stamp = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if stamp(before) != stamp(after) or after.st_size and tail != b'\n':
            return None  # never begin inside a partial native row
        return dict(path=str(record), device=after.st_dev, inode=after.st_ino, offset=after.st_size,
                    prefix=digest.hexdigest(), display=display)
    except OSError:
        return None


def command_model_result(record: Path, origin: dict, value: str, display: str) -> str | None:
    """The established 2.1.317 result, also used by the synthetic adapter."""
    return command_result(record, origin, 'model', value, display)


def command_result(record: Path, origin: dict, name: str, value: str, display: str,
                   *, version: str | None = None, binding=UNBOUND) -> str | None:
    """A new exact local command/result triple linked by native parents."""
    try:
        before = record.stat()
        rows = control_suffix(record, origin)
        if rows is None:
            return None
        triples = []
        command_tag = f'<command-name>/{name}</command-name>'
        for index, row in enumerate(rows):
            content = row.get('message', {}).get('content')
            # Any second same-kind command makes ownership ambiguous, even if its target
            # happens to agree. A missing caveat/result cannot be filled from older history.
            if row.get('type') != 'user' or not isinstance(content, str) or command_tag not in content:
                continue
            if index == 0 or index + 1 >= len(rows):
                return None
            caveat, stdout = rows[index - 1], rows[index + 1]
            group = (caveat, row, stdout)
            prompt = row.get('promptId')
            identities = [item.get('uuid') for item in group]
            if (not isinstance(prompt, str) or not prompt
                    or any(not isinstance(identity, str) or not identity for identity in identities)
                    or len(set(identities)) != 3
                    or any(item.get('type') != 'user' or item.get('promptId') != prompt
                           or item.get('isSidechain') or item.get('isCompactSummary') for item in group)
                    or row.get('parentUuid') != identities[0] or stdout.get('parentUuid') != identities[1]
                    or caveat.get('isMeta') is not True):
                return None
            introduction = caveat.get('message', {}).get('content')
            output = stdout.get('message', {}).get('content')
            arguments = re.findall(r'<command-args>(.*?)</command-args>', content, re.S)
            if (not isinstance(introduction, str) or not introduction.startswith('<local-command-caveat>')
                    or arguments != [value] or not isinstance(output, str)
                    or not output.startswith('<local-command-stdout>')):
                return None
            if version == CONTROL_VERSION:
                session = row.get('sessionId')
                command = (f'{command_tag}\n            <command-message>{name}</command-message>\n'
                           f'            <command-args>{value}</command-args>')
                if (session != record.stem or content != command
                        or any(item.get('type') in ('user', 'queue-operation') for item in rows[:index - 1])
                        or any(item.get('sessionId') != session
                               or binding.measured(name, item.get('version')) != version
                               or item['message'].get('role') != 'user' for item in group)
                        or not introduction.endswith('</local-command-caveat>')
                        or not candidate_control_output(output, name, display)):
                    return None
            elif SET_MODEL.findall(output) != [display]:
                return None
            triples.append(group)
        after = record.stat()
        if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            return None
        return value if len(triples) == 1 else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def candidate_control_output(output: str, name: str, display: str) -> bool:
    end = '</local-command-stdout>'
    if not output.endswith(end):
        return False
    body = output[len('<local-command-stdout>'):-len(end)]
    if name == 'model':
        labels = (display, f'`{display}`')
        return body in {f'Set model to {label}{suffix}' for label in labels
                        for suffix in (' and saved as your default for new sessions', ' for this session only')}
    return re.fullmatch(
        rf'Set effort level to {re.escape(display)} '
        r'\((?:saved as your default for new sessions|this session only)\): [^\r\n]+', body) is not None


def styled_rows(text):
    """Decode SGR foreground cells; any other terminal escape leaves the frame unknown."""
    rows, letters, colors, foreground = [], [], [], None
    position = 0
    while position < len(text):
        char = text[position]
        if char == '\x1b':
            match = re.match(r'\x1b\[([0-9;]*)m', text[position:])
            if match is None:
                return None
            codes = [int(code or '0') for code in match[1].split(';')]
            index = 0
            while index < len(codes):
                code = codes[index]
                if code in (0, 39):
                    foreground = None
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    foreground = ('ansi', code)
                elif code in (38, 48):
                    if index + 2 < len(codes) and codes[index + 1] == 5:
                        if code == 38:
                            foreground = ('indexed', codes[index + 2])
                        index += 2
                    elif index + 4 < len(codes) and codes[index + 1] == 2:
                        if code == 38:
                            foreground = ('rgb', *codes[index + 2:index + 5])
                        index += 4
                    else:
                        return None
                elif code not in (1, 2, 3, 4, 7, 9, 22, 23, 24, 27, 29, 49, *range(40, 48), *range(100, 108)):
                    return None
                index += 1
            position += len(match[0])
            continue
        if char == '\n':
            rows.append((''.join(letters), tuple(colors)))
            letters, colors = [], []
        elif char.isprintable() or char == '\u00a0':
            letters.append(char)
            colors.append(foreground)
        else:
            return None
        position += 1
    if letters:
        rows.append((''.join(letters), tuple(colors)))
    return rows


SETTINGS = {
    "env": {"DISABLE_AUTOUPDATER": "1"},
    "promptSuggestionEnabled": False,
    "includeCoAuthoredBy": False,
    "autoMemoryEnabled": False,  # a seat keeps nothing of its own between conversations: what must survive is a post or a ship file
    # No approval prompts: a seat runs its program open, and a ship that wants a sandbox asks for one seat by seat. The
    # dialog that asks a person to accept that mode once is answered here, in the settings the program reads it from.
    "skipDangerousModePermissionPrompt": True,
    "permissions": {"allow": ["Bash(qd *)", "Bash(qd:*)"], "defaultMode": "bypassPermissions"},  # law: can-post
}
TRANSCRIPT_RETENTION_DAYS = 3650

AUTO_DEFAULT_TITLE = 'Make auto mode your default permission mode?'
AUTO_DEFAULT_DESCRIPTION = ('Auto mode lets Claude handle permission prompts automatically. Claude checks each tool call '
                            'for risky actions and prompt injection before executing, runs the ones it assesses as '
                            'lower-risk, and blocks the rest.')


def auto_default_offer(text: str) -> Interruption | None:
    """2.1.317's exact widget, including which of its two rows is selected."""
    lines = text.splitlines()
    titles = [i for i, line in enumerate(lines) if line.strip() == AUTO_DEFAULT_TITLE]
    if len(titles) != 1:
        return None
    at = titles[0]
    if not at or not RULE.match(lines[at-1]) or not re.search(r'Claude Code v2\.1\.317[ \t]*$', '\n'.join(lines[:at]), re.MULTILINE):
        return None
    body = [line.strip() for line in lines[at+1:] if line.strip()]
    if len(body) < 3 or ' '.join(body[:-2]) != AUTO_DEFAULT_DESCRIPTION:
        return None
    yes, no = body[-2:]
    if yes == '❯ Yes, set auto mode as my default permission mode' and no == 'No, keep bypass permissions':
        return Interruption('auto-mode default offer: select No', re.escape(AUTO_DEFAULT_TITLE), 'Down')
    if yes == 'Yes, set auto mode as my default permission mode' and no == '❯ No, keep bypass permissions':
        return Interruption('auto-mode default offer: confirm No', re.escape(AUTO_DEFAULT_TITLE), 'Enter')
    return None


def pool_account(pool: Pool) -> dict | None:
    """The account record beside a subscription's credential, and nothing else of the pool's state.

    Probed on 2.1.317: a home that does not yet know whose credential it holds opens Remote Control
    only on its second launch, so a seat's state is given the record before its first.
    """
    if pool.config_dir is None:
        return None
    try:
        account = json.loads((pool.config_dir / ".claude.json").read_text()).get("oauthAccount")
    except (OSError, json.JSONDecodeError):
        return None
    return account if isinstance(account, dict) else None


class ClaudeBox(Box):
    """2.1.317 may paint two spaces beyond the text area, including on blank rows."""

    def matches(self, shown: str | None, columns: int | None = None, slack: int = 0) -> bool:
        if shown is None or not columns or columns < 1:
            return super().matches(shown, columns, slack)
        if self.folded and re.fullmatch(self.folded, shown.strip()):
            return True
        from .types import _cells
        rows = []
        for row in shown.split('\n'):
            width = _cells(row)
            if width is not None:
                content = _cells(row.rstrip(' '))
                if width > columns + 2 or content is not None and content > columns:
                    return False
                if width > columns:
                    # Only ASCII spaces can occupy the two measured non-text columns. The content
                    # bound above proves these final cells are padding, not part of the input.
                    row = row[:len(row) - (width - columns)]
            rows.append(row)  # unsupported cell layouts retain the shared matcher's existing behavior
        return super().matches('\n'.join(rows), columns, slack)


LOGIN_QUESTION = Interruption("login", r"Select login method|Paste code here if prompted|Browser didn't open", key=None)
TRUST_QUESTION = Interruption("trust dialog", r"Do you trust the files in this folder\?", key=None)
PERMISSION_QUESTION = Interruption("permission prompt", r"Do you want to proceed\?|Allow once|Allow always", key=None)


def zai_settings(template, settings) -> dict:
    """WebFetch's domain lookup stays off, and no session is mirrored to claude.ai (2.1.331 user settings)."""
    for layer in (template, settings):
        if layer.get('skipWebFetchPreflight', True) is not True:
            raise ShipError('Z.ai Claude requires skipWebFetchPreflight to be true')
        if layer.get('autoUploadSessions', False) is not False:
            raise ShipError('Z.ai Claude refuses autoUploadSessions')
    return dict(skipWebFetchPreflight=True)


class ClaudeHarness(Harness):
    def __init__(self, program_pin: ProgramPin | None = None, binder: Callable | None = None):
        self.program_pin = program_pin
        self._binder = binder  # record -> claude_eligibility.Binding: a seat's own launch evidence (Seat._adapter_for)

    def with_program_pin(self, pin: ProgramPin) -> ClaudeHarness:
        return type(self)(pin, self._binder)

    def with_reading_binding(self, binder: Callable) -> ClaudeHarness:
        """This adapter, reading a seat's records under the admitted release its launches prove."""
        return type(self)(self.program_pin, binder)

    def binding(self, record) -> eligibility.Binding:
        if self._binder is None or record is None:
            return UNBOUND
        return self._binder(Path(record))

    def completed_notice_turn(self, state: State | None):
        """The last completed turn of STATE where the program's own completed notice opened it, or None: a proved
        2.1.331 memory-pressure kill on its single measured chain (TaskNoticeQueue.reaped_carrier), with no input of
        its own and nothing joined to it, timed from its carrier to its stated end. Only the service's restart for
        another caller reads it (Service.notice_restart); it proves no person input and dates none."""
        turns = state.completed_turns if state is not None else ()
        turn = turns[-1] if turns else None
        if (turn is None or not getattr(turn, '_claude_terminal_notice', False) or not turn.timed or turn.input != ''
                or turn.started is None or turn.ended is None or turn.started.tzinfo is None
                or turn.ended.tzinfo is None or turn.ended < turn.started):
            return None
        return turn

    @_Reading
    def read(cls, record, binding):
        return read_bound(Path(record), binding) if binding.key else Harness.read.__func__(cls, record)

    @_Reading
    def state(cls, record, binding):
        return (read_bound(Path(record), binding) if binding.key else Harness.read.__func__(cls, record))[0]

    @_Reading
    def turns(cls, record, binding):
        return (read_bound(Path(record), binding) if binding.key else Harness.read.__func__(cls, record))[1]

    @_Reading
    def inputs(cls, record, binding):
        return inputs(Path(record), binding)

    @_Reading
    def compactions(cls, record, binding):
        return compactions(Path(record), binding)

    def compaction_window(self, runtime, name, record, reading, launched):
        """Join the ordinary footer's sample to the current launch and model outside the reader cache."""
        from . import claude_statusline as footer

        version, model, _ = reading.context
        if version != launched.version:
            return None
        sample = footer.window_sample(runtime, name)
        window = sample.get('window')
        if type(window) is not int or not 0 < window <= 2**63 - 1:
            return None
        key = footer.window_key(name, launched.pid, launched.start, launched.at, launched.pool, version,
                                reading.conversation, record, model, window)
        if sample.get('key') == key:
            return key, window, sample.get('stamp')
        return None

    def selected_program(self) -> Path | None:
        """The verified runtime copy, if declared. Otherwise Claude resolves through PATH."""
        return self.program_pin.verified() if self.program_pin is not None else None

    def version(self, home: Path | None = None) -> str | None:
        program = self.selected_program() or self.program
        return program_version(("env", "DISABLE_AUTOUPDATER=1", str(program), "--version"))

    reading_fingerprint = staticmethod(children_fingerprint)
    native_status_stream = True
    box_geometry_known = True  # box_columns below declares the established text area

    def limit_refused_turn(self, record) -> LimitRefused | None:
        """For a pool move alone: the current reading's open turn ended in the provider's limit refusal, with every
        tool answered, none live and nothing background pending (LimitRefused). The ordinary cached reading, its
        state's private mark; None wherever it is not proved."""
        return getattr(self.state(record), '_limit_refused', None)

    def closed_history_turn(self, record) -> ClosedHistory | None:
        """For a pool move alone: every queue hold of the current reading proved history of the ended launch
        (ClosedHistory); None wherever not proved."""
        return getattr(self.state(record), '_closed_history', None)

    def background_notice_turn(self, record) -> BackgroundNotices | None:
        """For a person's move at a wall alone: every hold of the current reading one placed background-notice item,
        every active tool one registered background Bash task, and nothing else held (BackgroundNotices); None
        wherever not so."""
        return getattr(self.state(record), '_background_notices', None)

    def wall_limit_refused_turn(self, record) -> LimitRefused | None:
        """For a person's wall move alone: the open turn's checked limit refusal where its background work stands only
        as BackgroundNotices (the read path's own candidate, which the move completes with that full proof); None
        wherever not so. The ordinary mark (limit_refused_turn) is unchanged."""
        return getattr(self.state(record), '_wall_limit_refused', None)

    def background_notice_blocker(self, record) -> str | None:
        """Where the current reading holds its queue and names no BackgroundNotices: what else holds it, in fixed
        words (BACKGROUND_BLOCKERS); None otherwise."""
        return getattr(self.state(record), '_background_blocker', None)

    def unread_restart(self, record, state, launched):
        """Only the current launch may use this observation. It grants no reader gate."""
        stop, earliest = getattr(state, '_unread_restart', (None, None))
        if (not isinstance(stop, UnreadStop) or launched.harness != self.name or launched.version != GROUPED_VERSION
                or state.queue_error != GROUPED_UNREAD or launched.resume != record.stem):
            return None
        binding = self.binding(record)
        if not binding.admits('background-stop', GROUPED_VERSION) or 'bash-restart' in binding.gates:
            return None
        scope = claude_watch.joined_launches(record, binding, 'background-stop')
        if not scope:
            return None
        launch, history = scope
        if (len(history) < 2 or not history[-2][0] <= earliest <= stop.ended < history[-1][0] <= stop.written
                or any(launch.get(key) != getattr(launched, key) for key in
                       ('at', 'pane', 'pid', 'start', 'version', 'resume', 'harness'))):
            return None
        return stop

    def state_for_relaunch(self, record, launched_at):
        # This rare lifecycle read uses a fresh reader, never changes the cached record state.
        return _Reader(record, binding=self.binding(record)).state(launched_at=launched_at)

    @staticmethod
    def counted_background(state, launch, *, proved_tools=None):
        """Only this root's background projection, never an open or child tool."""
        if launch is None or getattr(state, 'input_hold', None) not in (None, MIXED_REMOTE_INPUT):
            return False
        if getattr(state, '_refresh_background', None) != state.active_tools:
            # Removing a registered watch from the idle view loses private marks.
            # Only that exact projection of the independently proved tools counts.
            if proved_tools is None:
                return False
            if proved_tools != state.active_tools and not any(
                    tool.inbox_watch_started is not None and proved_tools[:i] + proved_tools[i + 1:] == state.active_tools
                    for i, tool in enumerate(proved_tools)):
                return False
        if state.pending_tools is not None and state.pending_tools != tuple(tool.name for tool in state.active_tools):
            return False
        since = datetime.fromisoformat(launch.at)
        return all(tool.name == 'Bash' and tool.started is not None and since <= tool.started
                   and (tool.inbox_watch_started is None or since <= tool.inbox_watch_started <= tool.started)
                   for tool in state.active_tools)

    @staticmethod
    def counted_set_aside(state, counted, registered_call_at):
        """For the automatic counted decision, and the explicit counted route under the same conditions
        (handoff_refresh._earlier_route): STATE with the tools its counted projection (_counted_projection,
        COUNTED) proved the seat's own unfinished background work set aside, its pending tools then the rest's names;
        (state, None), or (state, why not). The watch whose call is REGISTERED_CALL_AT is never set aside. A tool of
        one form both owned and not (two shells of one start) is ambiguous and holds."""
        from collections import Counter
        if counted is None:
            return state, "its remaining tools are not proved to be this seat's own background work"
        projected, owned = counted
        if projected != state.active_tools or state.open_tool is not None:
            return state, 'its tools changed between the two readings'
        have, set_aside = Counter(state.active_tools), Counter(owned)
        if any(tool.inbox_watch_started == registered_call_at and tool.inbox_watch_started is not None
               for tool in set_aside) or any(count != have[tool] for tool, count in set_aside.items()):
            return state, "its remaining tools cannot be told apart from this seat's own background work"
        kept = tuple(tool for tool in state.active_tools if tool not in set_aside)
        return replace(state, active_tools=kept, pending_tools=tuple(tool.name for tool in kept)), None

    @staticmethod
    def closed_for_refresh(state: State, version: str | None):
        """The measured writer requires independent proof. Older writers keep the ordinary check."""
        if version != LINKED_VERSION and (version is None or getattr(state, '_refresh_version', None) != version):
            return NotImplemented
        return getattr(state, '_refresh_close', None)

    inbox_version = LINKED_VERSION

    def inbox_view(self, record, launch, state, *, receipts=False):
        """For a person's move or fixed wake alone. A separate walk must explain all the tool doubt.
        A wake must also account for every input skip at its own line. No shared state or receipt is changed."""
        if launch.version != LINKED_VERSION:
            return None, 'inbox tool proof unmeasured on this version'
        binding = self.binding(record)
        with json_record._read_lock:
            snapshot = claude_record.parse(record)
            if snapshot.skipped or not snapshot.ends_newline:
                return None, 'an unread or unfinished row'
            reader = _InboxExecution(record, snapshot, binding)
            view = reader.state(read_history_note=True)
            if reason := reader.inbox_hold(view, state):
                return None, reason
            if receipts and _recorded_inputs(record, snapshot, binding, inbox_notes=reader.notes).skip_counts:
                return None, 'other input evidence unresolved'
        return view, None

    @staticmethod
    def refresh_tools_at_rest(record, launch, *, snapshot=None) -> bool:
        """Reread execution evidence, including the measured history note. Where the ordinary reading cannot prove
        rest, a separate uncached reread that knows the measured marked Read rows (_MarkedReadExecution) may, with or
        without a history note, but only where it knew at least one of them and proves the same rest on its own."""
        if launch.version != LINKED_VERSION:
            return False

        def at_rest(state):
            return state.turn_open is False and state.pending_tools == () and not state.active_tools

        with json_record._read_lock:
            projected = snapshot is not None
            if not projected:
                snapshot = claude_record.parse(record)
            if not snapshot.ends_newline:
                return False
            reader = _Reader.for_snapshot(record, snapshot)
            if (projected or reader.refresh_history_note) and at_rest(reader.state(read_history_note=True)):
                return True
            reread = _MarkedReadExecution(record, snapshot)
            return reread.marked_rows > 0 and at_rest(reread.state(read_history_note=True))

    @staticmethod
    def refresh_handoff_turn(record, launch, order, handoff, report, *, matches_request, delivery, state, watch_rest,
                             ordinary_input_unknown=False, allow_remote=False, counted_reply=False,
                             self_turn=None, asked_at=None, earlier=None, restart=None, boot=None,
                             counted_aside=None):
        """A human-owned seat's handoff and report must fall in its own linked native turn. RESTART: the machine
        restart's settled notices STATE was read with (claude_restart.settle), given with EARLIER, and on the counted
        reply route wherever the check read them; the counted execution reading then reads them too. BOOT, (the boot's
        start, the verified prefix's row count) of that settlement, given with RESTART and EARLIER, lets the counted
        projection set aside what the machine ended (Children.owned_agents). COUNTED_ASIDE,
        given with EARLIER on the explicit counted route alone (handoff_refresh._counted_aside), sets aside in the
        counted execution reading the tools the counted projection proves the seat's own unfinished background work."""
        since = datetime.fromisoformat(launch.at)
        report_at = report.at if self_turn is None else asked_at
        if launch.version != LINKED_VERSION or not since <= order.at <= handoff.at < report_at:
            return 'its request and posts are not proved in order on the current launch', ()
        with json_record._read_lock:
            snapshot = claude_record.parse(record)
            reader = _Reader.for_snapshot(record, snapshot)
            if self_turn is None:
                # The proof is passed only where the automatic counted decision or the explicit counted route has one
                # (handoff_refresh._earlier_route): every other call keeps its exact positional form.
                counted = {'earlier': earlier} if earlier is not None else {}
                root = _refresh_request_root(snapshot, record, since, handoff.at, matches_request, delivery, reader,
                                             **counted)
            else:
                from .compactions import identity
                at = datetime.fromisoformat(self_turn['input_at'])
                matches = [i for i, (_, row) in enumerate(snapshot.rows)
                           if row.get('type') == 'user' and _refresh_root_at(row, Path(record).stem) == at
                           and (row.identity if isinstance(row, claude_record.ProjectedRow) else identity(row))
                           == self_turn['turn']]
                if not counted_reply or not since <= at <= handoff.at or len(matches) != 1:
                    return 'the last turn is not proved to be the self handoff turn', ()
                root = matches[0], None
            if root is None:
                return 'the request is not proved taken on this launch before the handoff', ()
            index, absorbed = root
            session = Path(record).stem
            prior_queue, attachments = _refresh_prior_queue(snapshot, reader.task_queue.ledger, absorbed)
            taken = tuple(_TakenNotice(lines, slot) for lines, slot in reader.task_queue.proved_dequeued_notices(
                snapshot, monitor_launch_scope(record)))
            proof, why = _refresh_native_turn(snapshot, session, index, handoff.at, report_at, prior_queue, attachments,
                                             allow_remote=allow_remote, taken=taken, self_release=self_turn is not None)
            if why is not None:
                return (_COUNTED_ROW_REASONS.get(why, why) if counted_reply else why), ()
            results, after_handoff, closed_at = proof
            before_request, why = _refresh_before_request(snapshot, session, index) if allow_remote else (set(), None)
            if why is not None:
                return (_COUNTED_ROW_REASONS.get(why, why) if counted_reply else why), ()
            remote_events = before_request | after_handoff
            positions = tuple(sorted(before_request)), tuple(sorted(after_handoff))
            if boot is not None and restart is not None and remote_events:
                # Under a settlement the counted readings lift only the measured Remote Control forms. Every row this
                # proof places, on either side of the receiving turn, must be the measured input-alone row or one of
                # those forms (counted_remote_row); another input, another item or a second response keeps holding.
                for line, row in snapshot.rows:
                    if (line in remote_events and _remote_input_event(row, session) is None
                            and not counted_remote_row(row, session)):
                        why = ('unclassified Remote Control row after the handoff' if line in after_handoff
                               else 'unclassified Remote Control row before the request turn')
                        return (_COUNTED_ROW_REASONS.get(why, why) if counted_reply else why), ()
            projected = None
            if remote_events:
                # Only this proof may omit these exact rows. Retain their physical positions in the
                # disposable snapshot so other native witnesses still see the same sequence.
                rows = [(line, dict(type='data-flow-records', v=1, sessionId=session, records=[]))
                        if line in remote_events else (line, row) for line, row in snapshot.rows]
                projected = replace(snapshot, rows=rows, readers={}, inputs={})
                if ordinary_input_unknown:
                    try:
                        later = person_inputs(record, (), snapshot=projected)
                    except ValueError:
                        return 'its person-input evidence cannot be read', ()
                    if any(at > handoff.at for at in later):
                        return 'its handoff is stale: the record shows the person typed after it', ()
                if getattr(state, 'input_hold', None) == MIXED_REMOTE_INPUT:
                    state = replace(state, input_hold=None)
            if counted_reply:
                # The receiving root and every row through the final duration
                # have now been proved. Replay execution in isolation, projecting
                # only the remote events that proof placed. A marked Read still
                # needs its own measured form. Any other unknown stays unknown.
                if getattr(state, 'input_hold', None):
                    return 'the ship cannot establish when the remaining input arrived', ()
                if getattr(state, 'error_hold', None):
                    return 'the ship cannot identify the error in the handoff turn', ()
                view = _MarkedReadExecution(record, projected or snapshot, binding=reader.binding)
                set_aside = None
                if earlier is not None and counted_aside is not None:
                    # The same counted projection and set-aside the automatic route makes, on this same disposable
                    # snapshot; the reading it is applied to must agree with the check's own STATE on its tools.
                    counted = _counted_projection(record, projected or snapshot, reader, state, earlier, since,
                                                  restart, boot)

                    def set_aside(observed):
                        if observed.active_tools != state.active_tools:
                            return observed, 'the two readings disagree about which tools are active'
                        return counted_aside(reader.background, observed, counted)
                why = _counted_execution_refusal(view, snapshot, state, launch, set_aside, restart,
                                                 boot if restart is not None else None)
                if why is not None:
                    return _counted_notice_refusal(state, why, restart), ()
                return None, positions
            if state.active_tools:
                candidates = [task for task in reader.background.tasks.values()
                              if task.call in results and task.version == LINKED_VERSION
                              and task.called_at >= report.at and task.watch is not None
                              and task.watch.exact_acknowledgement]
                if len(candidates) == 1:
                    options = {}
                    if earlier is not None:
                        options['counted'] = _counted_projection(record, projected or snapshot, reader, state, earlier,
                                                                 since, restart, boot)
                    why = watch_rest(reader.background, candidates[0], state, closed_at, **options)
                    return why, ((), ()) if why is not None else positions
            if (state.open_tool is not None or state.active_tools or state.pending_tools != ()
                    and not ClaudeHarness.refresh_tools_at_rest(record, launch, snapshot=projected)):
                reason = 'its tools are open or cannot all be read'
                return (f'{reason}: {state.queue_error}' if state.queue_error else reason), ()
            why = getattr(state, 'input_hold', None) or getattr(state, 'error_hold', None)
            return why, ((), ()) if why is not None else positions

    def human_wake_box_margin(self, pane_width: int) -> int:
        # 2.1.317: fixture non-text width 4, plus the conservative allowance 4.
        return 8

    def box_columns(self, pane_width: int) -> int:
        return pane_width - 4  # Claude Code 2.1.317: 76 text columns at pane width 80

    def check_tool_evidence(self, record: Path) -> dict:
        from .check_evidence import json_tools, claude_tools
        return json_tools(record, claude_tools)
    def model_identity(self, value: str | None, *, version: str | None = None) -> str | None:
        if not isinstance(value, str):
            return None
        if value in MODEL_IDENTITIES or (version == CONTROL_VERSION and value == 'claude-fable-5-2'):
            return value
        return None

    def record_model(self, record: Path) -> str | None:
        # A local-command result replaces State.model with a DISPLAY name. Even a display spelling
        # like a native ID is not identity evidence. Only the next main assistant's model field is.
        before = record_fingerprint(record)
        self.state(record)  # validate this adapter's current native record envelope before walking it
        binding = self.binding(record)
        model = None
        for row in inspect_entries(record):
            if row.get('isSidechain') or row.get('isCompactSummary') is True:
                continue
            message = row.get('message')
            if not isinstance(message, dict):
                continue
            version = binding.measured('model', row.get('version'))
            if row.get('type') == 'assistant' and message.get('model') is not None:
                model = self.model_identity(message['model'], version=version)
            elif row.get('type') == 'user':
                content = message.get('content')
                if (isinstance(content, str) and content.startswith('<local-command-stdout>')
                        and set_model_match(content, version)):
                    model = None
        return model if record_fingerprint(record) == before else None

    def _control_launch(self, seat, record, gate, launched):
        """The launch as a control's measured forms read it: an admitted release's as the measured one, for its gate."""
        if launched is None or self._binder is None:
            return launched
        try:
            binding = self.binding(record if record is not None else seat.lookup_record())
        except (OSError, ValueError, AttributeError, ShipError):
            return launched  # unproved: the launch reads on its own version, and an unmeasured one holds
        return (replace(launched, version=CONTROL_VERSION)
                if binding.admits(gate, launched.version) and not binding.preserved(gate) else launched)

    def model_control_origin(self, seat, record: Path | None, value: str) -> dict | None:
        if record is None:
            return None
        try:
            launched = self._control_launch(seat, record, 'model', seat.launched())
        except (OSError, ValueError):
            return None
        if launched is None or self.model_identity(value, version=launched.version) is None:
            return None
        display = model_display(seat, value, launched)
        return control_origin(record, display) if display is not None else None

    def model_control_result(self, seat, record: Path, value: str, origin: dict) -> str | None:
        launched = self._control_launch(seat, record, 'model', seat.launched())
        if launched is None or self.model_identity(value, version=launched.version) is None:
            return None
        if launched.version == CONTROL_VERSION:
            display = origin.get('display', {})
            label = display.get('display')
            if display.get('version') == CONTROL_VERSION and display.get('target') == value and isinstance(label, str):
                # The native command can save the model and invalidate its catalog cache. The
                # admission-time display remains the binding for the exact appended result.
                return command_result(record, origin, 'model', value, label, version=CONTROL_VERSION,
                                      binding=self.binding(record))
            return None
        current_display = model_display(seat, value, launched)
        if current_display is None or current_display != origin.get('display'):
            return None
        return command_model_result(record, origin, value, current_display['display'])

    def model_control_current(self, record: Path, origin: dict) -> bool | None:
        rows = control_suffix(record, origin)
        if rows is None:
            return None
        # Local commands are deliberately excluded from the ordinary prompt reader. They still
        # revoke answer currentness. No question-side native command envelope was measured, so a
        # newly written user/queue row here is unknown rather than assumed to be our own command.
        if any(row.get('type') in ('user', 'queue-operation') for row in rows):
            return None
        return True

    @staticmethod
    def request_bound_effort(version: str | None) -> bool:
        return version == CONTROL_VERSION

    def effort_control_origin(self, seat, record: Path | None, value: str) -> dict | None:
        if record is None or value not in NAMED_CONTROL_EFFORTS:
            return None
        return control_origin(record, dict(version=CONTROL_VERSION, target=value))

    def effort_control_result(self, seat, record: Path, value: str, origin: dict) -> str | None:
        if origin.get('display') != dict(version=CONTROL_VERSION, target=value):
            return None
        return command_result(record, origin, 'effort', value, value, version=CONTROL_VERSION,
                              binding=self.binding(record))

    def bound_control_current(self, seat, record: Path, control: Control, value: str, origin: dict) -> bool | None:
        launch = self._control_launch(seat, record, control.name, seat.launched())
        if launch is None:
            return None
        if launch.version == CONTROL_VERSION:
            display = (model_display(seat, value, launch) if control.name == 'model'
                       else dict(version=launch.version, target=value))
            if display is None or display != origin.get('display'):
                return None
        return self.model_control_current(record, origin)

    def control_context(self, seat, control: Control, value: str, screen: Screen,
                        *, version: str | None = None, question: str | None = None) -> ControlContext | None:
        target = self.control_target(control, value, version)
        if question is None or target is None and self._binder is None:
            return None
        launch = seat.launched()
        if launch is None or launch.version != version:
            return None
        launch = self._control_launch(seat, None, control.name, launch)  # an admitted release: its measured dialog
        version = launch.version
        target = self.control_target(control, value, version)
        if target is None:
            return None
        display = model_display(seat, value, launch)
        if display is None or (frame := seat.read_control_frame()) is None:
            return None
        geometry = frame.pane.width, frame.pane.height
        if (frame.cursor_visible is not False or (frame.pane.id, frame.pane.pid) != (launch.pane, launch.pid)
                or version != CONTROL_VERSION and geometry != (120, 40)):
            return None
        rows = styled_rows(frame.text)
        if rows is None or len(rows) != frame.pane.height:
            return None
        plain = '\n'.join(row[0] for row in rows) + '\n'
        if hashlib.sha256(screen.text.encode()).hexdigest() != question or self.screen(plain).box is not None:
            return None
        if version == CONTROL_VERSION:
            # A styled capture can retain trailing background cells omitted by the plain capture.
            if [row.rstrip(' ') for row, _ in rows] != [row.rstrip(' ') for row in screen.text.splitlines()]:
                return None  # physical/joined content or row count disagreement, including wraps
            return self.candidate_control_context(target, display, frame, rows, question)
        if plain.rstrip('\n') != screen.text.rstrip('\n'):
            return None
        label = f'Yes, switch to {display["display"]}'
        yes, no = rows[37], rows[38]
        if yes[0].rstrip(' ') != f'   ❯ 1. {label}' or no[0].rstrip(' ') != '     2. No, go back':
            return None
        if (yes[1][3] != ('indexed', 153)
                or any(color != ('indexed', 246) for color in yes[1][5:8])
                or any(color != ('indexed', 153) for color in yes[1][8:8 + len(label)])
                or any(color != ('indexed', 246) for color in no[1][5:8])
                or any(color is not None for color in no[1][8:8 + len('No, go back')])):
            return None
        titles = [index for index, row in enumerate(rows) if row[0].strip() == MODEL_QUESTION]
        if len(titles) != 1 or titles[0] >= 37:
            return None
        body = [row[0].strip() for row in rows[titles[0] + 1:37]]
        if body.count('Your next response will be slower and use more tokens') != 1:
            return None  # hook-replaced or otherwise unmeasured question bodies remain unknown
        # Positive measured selection/composer/cursor shape, not an absence-of-warning guess.
        if any('❯\u00a0' in row[0] or row[0].strip() == '─' * 120 for row in rows[36:39]):
            return None
        option_rows = [index for index, row in enumerate(rows)
                       if re.match(r'^\s*(?:❯\s*)?[0-9]+\. ', row[0])]
        if option_rows != [37, 38] or sum('❯' in row[0] for row in rows[titles[0]:]) != 1:
            return None
        scope = (frame.pane.id, frame.pane.pid, frame.pane.width, frame.pane.height,
                 display['catalog'], display['digest'], display['settings'], question,
                 hashlib.sha256(frame.text.encode()).hexdigest())
        return ControlContext(version, value, display['display'], screen_reader_off=True, focused=True,
                              composer_hidden=True, cursor_visible=False, yes_highlighted=True, scope=scope)

    def live_control_hold(self, control: Control, value: str, version: str | None) -> str | None:
        """Why a live change of CONTROL to VALUE on the running VERSION is held, naming the binding it lacks; None
        where the live path may go on. qd set and the service ask it before a seat is waited for or a transport is
        made, so a binding that cannot come is never waited on and its command never typed. Only this adapter declares
        it (read with getattr, so no other adapter and no shared reader file changes).

        A live model or effort change is bound only on the versions whose request, display, answer and confirmation
        were measured on the launch and its record (CONTROL_VERSIONS: 2.1.331's request-bound forms, 2.1.317's own).
        Every other version, an unknown one included, holds by name: no admitted release binds these gates
        (claude_eligibility.HELD_GATES), and nothing is credited by version alone or by a value already current."""
        if control.name not in ('model', 'effort') or version in CONTROL_VERSIONS:
            return None
        measured = ' and '.join(sorted(CONTROL_VERSIONS))
        return (f"Claude Code {version or '(version unknown)'} has no bound live {control.name} control: its request, "
                f"display, answer and confirmation are bound to the launch and record only on {measured}")

    def control_target(self, control: Control, value: str, version: str | None) -> str | None:
        if control.name == 'model' and version in CONTROL_VERSIONS:
            return self.model_identity(value, version=version)
        return None

    @staticmethod
    def candidate_control_context(target, display, frame, rows, question) -> ControlContext | None:
        from .types import _cells

        width = frame.pane.width
        label = display['display']
        yes = f'Yes, switch to {label}'
        dialog = ('▔' * width, f'  {MODEL_QUESTION}',
                  '  Your next response will be slower and use more tokens', '',
                  f'  This conversation is cached for the current model. Switching to {label}'
                  ' means the full history gets re-read.',
                  '', f'  ❯ 1. {yes}', '    2. No, go back', '', '  Enter to confirm · Esc to cancel')
        if (tuple(row.rstrip(' ') for row, _ in rows[-len(dialog):]) != dialog
                or any((cells := _cells(row)) is None or cells > width for row in dialog)):
            return None
        styled = frame.text.splitlines()
        selected, number = '\x1b[38;2;177;185;249m', '\x1b[38;2;153;153;153m'
        focus = f'  {selected}❯\x1b[39m {number}1. {selected}{yes}\x1b[39m'
        if (styled[-4].rstrip(' ') != focus
                or styled[-3].rstrip(' ') != f'    {number}2. \x1b[39mNo, go back'):
            return None
        scope = (frame.pane.id, frame.pane.pid, frame.pane.width, frame.pane.height,
                 display.get('catalog'), display.get('digest'), display.get('settings'), question,
                 hashlib.sha256(frame.text.encode()).hexdigest())
        return ControlContext(CONTROL_VERSION, target, label, screen_reader_off=True, focused=True,
                              composer_hidden=True, cursor_visible=False, yes_highlighted=True, scope=scope)

    def control_answer(self, control: Control, value: str, screen: Screen,
                       *, version: str | None = None, context: ControlContext | None = None) -> ControlAnswer | None:
        if (not isinstance(screen.interruption, ControlInterruption)
                or screen.interruption.control != control.name):
            return None
        target = self.control_target(control, value, version)
        if (not isinstance(context, ControlContext) or context.version != version or context.target != target
                or target is None or context.screen_reader_off is not True or context.focused is not True
                or context.composer_hidden is not True or context.cursor_visible is not False
                or context.yes_highlighted is not True
                or not context.scope or not context.display or len(context.display) > 200
                or not all(char.isprintable() for char in context.display)):
            return None
        if sum(line.strip(' \u00a0') == MODEL_QUESTION for line in screen.text.splitlines()) != 1:
            return None
        pattern = re.compile(r'^[ \u00a0]*(?P<cursor>❯[ \u00a0]*)?(?P<number>[0-9]+)\. (?P<text>.*?)[ \u00a0]*$')
        options = [match for line in screen.text.splitlines() if (match := pattern.fullmatch(line))]
        label = f'Yes, switch to {context.display}'
        yes = [option for option in options if option['text'] == label and option['number'] == '1']
        no = [option for option in options if option['text'] == 'No, go back' and option['number'] == '2']
        if len(options) != 2 or len(yes) != 1 or len(no) != 1:
            return None
        if not yes[0]['cursor'] or no[0]['cursor']:
            return None
        return ControlAnswer(control.name, value, label, ('Enter',))

    reads_queue_error = True
    """Claude Code, proven on 2.1.317."""

    efforts = EffortCapability()  # CLI vocabulary is not measured
    defaults = DefaultMetadata(model_default=True, model=SuggestedValue("claude-opus-5-5", "named"),
                               effort=SuggestedValue("max", "named"))

    name = "claude"
    display_name = 'Claude Code'
    setup = SetupMetadata(key_env="ANTHROPIC_API_KEY", fresh_after_compactions=2)
    native_provider = "anthropic"
    program = "claude"
    sign_in_command = ("claude", "auth", "login")
    sign_in_home_variable = "CLAUDE_CONFIG_DIR"
    sign_in_note = ("Current Claude Code docs place file-backed credentials in CLAUDE_CONFIG_DIR. "
                    "Use qd doctor to check whether the declared pool is ready.")
    sign_in_sources = ("https://code.claude.com/docs/en/cli-reference",
                       "https://code.claude.com/docs/en/authentication")
    home_variable = "CLAUDE_CONFIG_DIR"
    keys = Keys(submit="Enter", send_now=("C-x", "C-s"), interrupt="Escape")
    # From the installed 2.1.317 and 2.1.323, the same in both: the environment it builds for what it runs (CLAUDECODE, the session id, the
    # child-session and attended marks, its pid) and the session's private messaging socket and token. At its
    # start it reads CLAUDECODE, CLAUDE_CODE_CHILD_SESSION, CLAUDE_CODE_SESSION_ATTENDED and the session id as
    # a parent's. Measured on 2.1.317: with TMUX absent, an inherited CLAUDE_CODE_CHILD_SESSION turns transcript
    # saving off, so the seat keeps no record. With exactly these removed, 2.1.323 kept it (2.1.317 was measured
    # with every inherited CLAUDE_CODE_* removed). Its preferences, sign-in and privacy names are not among them.
    inherited_markers = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID",
                         "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_PID",
                         "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")

    def recorded_paste(self, text: str, record: Path, since: datetime) -> str:
        """Measured on 2.1.317 alone (13 November), two changes the program makes to a pasted payload as it records it:

        - a TAB is recorded as four spaces wherever it stands, in the queued entry, its removal and its
          attachment alike;
        - inside its own ``<pasted_content id=…>`` wrapper, a literal opening tag of the text, ``<pasted_content``,
          is escaped as ``<\\pasted_content``. Only the opening form is measured: a closing tag in the text has
          no form, so its message stays unconfirmed.

        Nothing else of the text changes. Queue rows carry no version, so the version is the program's own
        ``version`` field on the record's rows from ``since``: every one must name a measured version. None,
        or any other, leaves the payload as typed.
        """
        if "\t" not in text and PASTE_TAG not in text or self._paste_versions(record, since) != PASTE_FORM_VERSIONS:
            return text
        return text.replace("\t", "    ").replace(PASTE_TAG, PASTE_TAG_ESCAPED)

    def paste_ignored(self, text: str, record: Path, since: datetime) -> frozenset[str]:
        """Measured on 2.1.317 (13 November): the program drops a zero-width space (U+200B) from a paste, in the
        queued entry, its removal and its attachment alike. Its sanitiser treats the other format characters of
        ``PASTE_HIDDEN_FORMAT`` the same way, removing each unless its context keeps it, so the receipt removes
        exactly these from both sides before comparing; nothing else is ignored. Only for a payload that holds
        one, and under the same version scope as ``recorded_paste``.
        """
        if PASTE_HIDDEN_FORMAT.isdisjoint(text) or self._paste_versions(record, since) != PASTE_FORM_VERSIONS:
            return frozenset()
        return PASTE_HIDDEN_FORMAT

    def recorded_input_projection(self, forms: tuple[str, ...], record: Path,
                                  since: datetime) -> Callable[[Input], tuple[str, ...]] | None:
        """The 2.1.331 wrapped idle paste only, with its measured one-way projection."""
        projected = wrapped_paste_forms(forms)
        if projected == forms or self._paste_versions(record, since) != {TYPED_PASTE_VERSION}:
            return None
        return lambda item: projected if isinstance(item, TypedPaste) else ()

    @staticmethod
    def _paste_versions(record: Path, since: datetime) -> set[str | None]:
        return {version if isinstance(version := entry["version"], str) else None
                for entry in inspect_entries(record)
                if "version" in entry and (moment := when(entry.get("timestamp"))) is not None and moment >= since}
    reads_usage = True
    model_scoped_usage = True

    usage_interval = 300  # the account's other callers share the endpoint; a minute's reads were refused
    idle_usage = True  # usage(pool) reads the pool's own credential file: no seat needed
    credential_file = ".credentials.json"
    # refreshTokenExpiresAt ends the grant that renews access; only the human's login replaces it.
    grant_kind = "fixed"
    headline_window = (None, "5h")
    headline_fallback = (None, "7d")  # the provider reports no five-hour figure for some accounts
    remote_control = True
    human_tools = ('AskUserQuestion',)
    human_tool_policy = "AskUserQuestion is denied by the native permissions policy."

    person_quiet_reasons = (MIXED_REMOTE_INPUT, *UNKNOWN_ROW_REASONS)  # held by name in the quiet-time reading
    person_quiet_item_kinds = DATA_FLOW_ITEM_KINDS  # a refused row's item kinds, in watch's detail alone

    def person_inputs(self, record: Path, excluded: tuple[str, ...]) -> list[datetime]:
        try:
            return person_inputs(record, excluded, self.binding(record))
        except UnknownDataFlow as error:  # the desk's words, with the row's fixed label where it has one
            failure = ValueError(UNKNOWN_ROW if error.label is None else f'{UNKNOWN_ROW} [{error.label}]')
            failure.items = error.items  # its shape and item kinds, for qd watch's detail alone (person_quiet)
            raise failure from None

    def usage_scope(self, group: str | None, model: str | None) -> bool | None:
        from .claude_limits import FAMILIES, family
        if group is None:
            return True
        known = family(model)
        return group == known if known and group in FAMILIES.values() else None

    def is_headline(self, group: str | None, window: str) -> bool:
        return group is not None or window == WEEKLY_ALL or super().is_headline(group, window)

    def attribution_inputs(self, record: Path) -> list[Input]:
        from .claude_watch import inputs as watch_inputs
        return self.inputs(record) + watch_inputs(record)

    def inbox_watch_binding_dir(self, record: Path) -> Path | None:
        """Opt into durable watch evidence and locate the bindings beside this record."""
        return claude_watch.bindings_path(record)

    def inbox_watch_binding_state(self, path: Path, marker: dict):
        """What stands at a binding's name, as its reader judges it (claude_watch.binding_state)."""
        return claude_watch.binding_state(path, marker)

    def inbox_watch_binding_proves(self, text: str, marker: dict) -> bool:
        """New binding text would itself be retained by the reader (claude_watch.binding_proves)."""
        return claude_watch.binding_proves(text, marker)

    def inbox_watch_acknowledgement(self, record, launch, registered, previous, *, bound=None):
        binding = self.binding(record)
        if binding.measured('watch', launch.version) != LINKED_VERSION:
            return None
        scope = (claude_watch.joined_launches(record, binding, 'watch') if binding.key
                 else claude_watch.joined_launches(record))
        if scope is None or any(scope[0][key] != getattr(launch, key)
                                for key in ('at', 'pid', 'pane', 'pool', 'version')):
            return None
        ended = claude_watch.ship_ended(record)  # read before the record: an end proved earlier still holds
        with json_record._read_lock:
            # BOUND, from an inbox waiter at its offer alone, caps this read (claude_record.parse); none: as ever.
            snapshot = claude_record.parse(record) if bound is None else claude_record.parse(record, bound=bound)
            if not snapshot.ends_newline or snapshot.skipped:
                return None
            kept = snapshot.readers.get((_Reader, binding.key) if binding.key else _Reader)
            reader = (kept[0] if kept is not None and kept[1] == len(snapshot.rows)
                      else _Reader(record, snapshot, binding))
            return reader.background.watch_acknowledgement(launch.when, registered, previous, ended)

    def inbox_watch_rivalled(self, watch_calls, called_at, registered, record=None) -> bool:
        """Whether the watch called at CALLED_AT, known by that time alone, may not own the registration at
        REGISTERED: WATCH_CALLS (a reading's inbox-watch calls) is missing, holds no single call at that time, or holds
        another call that could own it (claude_background.watch_rivalled). A call whose saved watch the ship proves
        ended (inbox_watch_ended, of RECORD) is none; with no record, the reading alone rules."""
        return watch_rivalled(watch_calls, called_at, registered, claude_watch.ship_ended(record))

    def inbox_watch_ended(self, record) -> frozenset:
        """The watch calls whose saved watch the ship itself proves ended (claude_watch.ship_ended)."""
        return claude_watch.ship_ended(record)

    def inbox_watch_inventory(self, record, launch):
        """The record's inbox-watch calls for LAUNCH (BackgroundBash.watch_inventory), read as the acknowledgement
        is (inbox_watch_acknowledgement): None where the launch is not the record's joined one on the measured release
        or the record is not read whole."""
        binding = self.binding(record)
        if binding.measured('watch', launch.version) != LINKED_VERSION:
            return None
        scope = (claude_watch.joined_launches(record, binding, 'watch') if binding.key
                 else claude_watch.joined_launches(record))
        if scope is None or any(scope[0][key] != getattr(launch, key)
                                for key in ('at', 'pid', 'pane', 'pool', 'version')):
            return None
        with json_record._read_lock:
            snapshot = claude_record.parse(record)
            if not snapshot.ends_newline or snapshot.skipped:
                return None
            kept = snapshot.readers.get((_Reader, binding.key) if binding.key else _Reader)
            reader = (kept[0] if kept is not None and kept[1] == len(snapshot.rows)
                      else _Reader(record, snapshot, binding))
            return reader.background.watch_inventory(launch.when)

    def inbox_watch_retained(self, record, marker) -> str | None:
        """The call the saved binding of MARKER's generation names, where one is proved (claude_watch
        .retained_binding); None otherwise."""
        reading = claude_watch.retained_binding(record, marker)
        return reading[0] if reading is not None else None

    def inbox_watch_absorption(self, record, cwd, launch, state, proof, attempted_at):
        from .claude_watch import artifact_matches

        absorption = getattr(state, 'absorbed_watch', None)
        return (self.binding(record).measured('watch', launch.version) == LINKED_VERSION and absorption is not None
                and launch.when <= absorption.called_at
                and all(absorption.acknowledged_at <= at <= absorption.enqueued_at for at in attempted_at)
                and artifact_matches(cwd, record, absorption, proof))

    @staticmethod
    def _access_expiry(value: int | float) -> float:
        return float(value) / 1000 if value > 1e11 else float(value)

    def sign_in_metadata(self, path: Path) -> tuple[float, bool, datetime | None] | None:
        """The access deadline, refresh-key presence and optional end, from one metadata reading."""
        try:
            oauth = json.loads(path.read_text()).get("claudeAiOauth")
            if not isinstance(oauth, dict):
                return None
            access = oauth.get("expiresAt")
            end = oauth.get("refreshTokenExpiresAt")
            if (type(access) not in (int, float) or not math.isfinite(access)
                    or end is not None and (type(end) not in (int, float) or not math.isfinite(end))):
                return None
            return self._access_expiry(access), "refreshToken" in oauth, (
                datetime.fromtimestamp(end / 1000, timezone.utc) if end is not None else None)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            return None

    def freshness(self, path: Path) -> tuple[float, float] | None:
        try:
            oauth = json.loads(path.read_text()).get("claudeAiOauth")
            if isinstance(oauth, dict) and oauth.get("refreshToken"):
                expiry = oauth.get("expiresAt") or 0
                return self._access_expiry(expiry), path.stat().st_mtime
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return None

    def grant_expiry(self, path: Path) -> datetime | None:
        try:
            millis = (json.loads(path.read_text()).get("claudeAiOauth") or {}).get("refreshTokenExpiresAt")
            if isinstance(millis, (int, float)):
                return datetime.fromtimestamp(millis / 1000, timezone.utc)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            pass
        return None

    def build_home(self, home: Path, seat: SeatSpec, pool: Pool, ship_home: Path | None) -> Credential | None:
        self.check_defaults(seat, ship_home)
        seat_files.make_folder(home)  # never through a link its jail planted
        template = ship_template(ship_home, "settings.json")
        from . import claude_statusline
        defaults = merged(SETTINGS, {"statusLine": {
            "type": "command", "refreshInterval": 30,
            # The launch's resolved pool, which the footer corroborates against the seat's committed launch record.
            "command": shlex.join([sys.executable, "-I", "-S", str(Path(claude_statusline.__file__).resolve()),
                                   f"{claude_statusline.LAUNCH_POOL}{pool.name}"]),
        }})
        settings = merged(merged(defaults, template), seat.settings)
        settings = copy.deepcopy(merged(settings, {"env": SETTINGS["env"]}))  # the updater stays off
        if pool.provider == 'zai' and pool.paid_by_key:
            settings.update(zai_settings(template, seat.settings))
        if not seat.human_session:
            permissions = settings.setdefault('permissions', {})
            permissions['deny'] = list(dict.fromkeys([*permissions.get('deny', []), 'AskUserQuestion']))
        # The launch reads only its owned user settings. Enforce retention after the template and seat layers.
        settings["cleanupPeriodDays"] = TRANSCRIPT_RETENTION_DAYS
        durable.replace_file(home / "settings.json", json.dumps(settings, indent=2) + "\n")
        state_file = home / ".claude.json"
        # Read without following a link: a jailed home could plant one to an operator's file, which would be
        # merged here and written back where the jail reads it (seat_files.read_text reads a link as nothing).
        state = json.loads(text) if (text := seat_files.read_text(state_file)) else {}
        # The trust dialog and the one that asks a person to accept running without approval prompts, both answered
        # before the first launch: a fresh home opens without a dialog.
        state.update({"hasCompletedOnboarding": True, "bypassPermissionsModeAccepted": True,
                      # 2.1.317 writes this after No/keep bypass. A fresh-home startup-only
                      # probe proves it prevents that offer without enabling auto mode.
                      "hasSeenAutoDefaultNudge": True, "theme": state.get("theme", "dark")})
        if account := pool_account(pool):
            state["oauthAccount"] = account  # whose credential this is, known before the first launch
        cwd = str(seat.cwd) if seat.cwd else None
        if cwd:
            state.setdefault("projects", {}).setdefault(cwd, {})["hasTrustDialogAccepted"] = True
        durable.replace_file(state_file, json.dumps(state, indent=2) + "\n")
        return credential(pool, home / self.credential_file, "ANTHROPIC_API_KEY", adapter=self)

    def restart_opening(self, launched, record: Path) -> dict | None:
        from . import claude_opening
        return claude_opening.journal_opening(launched, record)

    def launch(self, seat: SeatSpec, pool: Pool, home: Path, brief: Path, resume: str | None, first: str | None) -> Launch:
        program = self.selected_program() or self.program
        argv = [str(program), "--setting-sources", "user", "--append-system-prompt-file", str(brief), "--name", seat.display]
        if seat.remote_control:
            argv += ["--remote-control", seat.display]  # the same session from the operator's phone, under the seat's name
        if seat.model:
            argv += ["--model", seat.model]
        if seat.effort:
            argv += ["--effort", seat.effort]
        if resume:
            argv += ["--resume", resume]
        if first:
            argv.append(first)
        env = {self.home_variable: str(home), "DISABLE_AUTOUPDATER": "1", **key_environment(pool, "ANTHROPIC_API_KEY")}
        if pool.provider == 'zai' and pool.paid_by_key:
            env.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
                       CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL='1')
        return Launch(tuple(argv), env)

    records = staticmethod(records)
    first_timestamp = staticmethod(first_timestamp)
    session_id = staticmethod(session_id)
    reader = staticmethod(_Reader.read)

    def startup_ready(self, home: Path | None) -> bool:
        if home is None:
            return False
        try:
            state = json.loads((home / '.claude.json').read_text())
            return isinstance(state, dict) and state.get('hasSeenAutoDefaultNudge') is True
        except (OSError, ValueError):
            return False  # the pre-offer composer is not readiness; no elapsed-time shortcut

    def dismissal_key_without_activity(self, screen: Screen) -> str | None:
        # This measured startup widget replaces the composer, so the generic
        # Screen reading cannot establish activity. Its exact decline choices
        # remain usable; no other notice or key inherits the exception.
        if (screen.box is not None or screen.unknown is not None or screen.starting
                or screen.fresh is not None):
            return None
        offer = auto_default_offer(screen.text)
        if offer is not None and screen.interruption == offer and offer.key in ('Down', 'Enter'):
            return offer.key
        return None

    def screen(self, text: str) -> Screen:
        lines = text.rstrip("\n").split("\n")
        box, queued = None, 1 if "ctrl+x ctrl+s to send now" in text else 0
        for index, line in enumerate(lines):
            start = BOX_START.match(line)
            if start and index and RULE.match(lines[index - 1]):
                body = [start.group(1)]
                for following in lines[index + 1:]:
                    if RULE.match(following):
                        break
                    body.append(following[2:] if following.startswith("  ") else following)
                body = trimmed(body)
                box = "\n".join(body).replace(" ", " ")
                if box.strip() == QUEUED_PLACEHOLDER:
                    box, queued = "", max(queued, 1)
                break
        mode = MODE_LINE.search(text)
        interruption = (auto_default_offer(text) or self.recognize(text)) if box is None else None  # prose never counts
        return Screen(text, box=box, working=bool(WORKING.search(text)), interruption=interruption,
                      queued=queued, shows={"effort": mode.group(1)} if mode else {})

    background_versions = frozenset(BOTTOM_LINES)
    # The new footer reports its shell count. It cannot settle unknown record evidence.
    background_rest_versions = background_versions - {LINKED_VERSION}

    @staticmethod
    def extra_shells(screen: Screen) -> bool:
        """A refusal only. A plural shell count cannot prove the single watch."""
        return re.fullmatch(r"  ⏵⏵ bypass permissions on · (?:[2-9]|[1-9][0-9]+) shells(?: · ↓ to manage)?",
                            screen.text.rstrip().split("\n")[-1]) is not None

    def background(self, screen: Screen, version: str | None) -> tuple[tuple[str, int], ...] | None:
        form = BOTTOM_LINES.get(version)
        lines = screen.text.rstrip().split("\n")
        found = form.fullmatch(lines[-1].rstrip()) if form is not None and screen.box is not None else None
        if found is None:
            return None
        shells, monitor = found["shells"], found.groupdict().get("monitor")
        if shells is None:
            return ()
        if found["noun"] != ("shell" if shells == "1" else "shells"):
            return None
        return (("shell", int(shells)), *((("monitor", 1),) if monitor else ()))

    def box(self, text: str) -> Box:
        """A paste folds when it is long or has three newlines or more (2.1.317). The placeholder counts the
        newlines, a trailing one too, and names no count at all for a paste without any."""
        newlines = text.count("\n")
        lines = rf" \+{newlines} lines" if newlines else ""
        # 2.1.317's literal composer wraps before a whole whitespace-delimited
        # word, including its hyphens; only a word wider than the text area splits.
        return ClaudeBox(text, folded=rf"\[Pasted text #\d+{lines}\]", wrap_hyphens=False)

    def controls(self) -> tuple[Control, ...]:
        return (
            Control("model", launch="--model <value>", session="/model {value}", confirmed_by="record"),
            Control("effort", launch="--effort <value>", session="/effort {value}", confirmed_by="screen"),
        )

    def interruptions(self) -> tuple[Interruption, ...]:
        return (
            ControlInterruption("switch-model confirmation", r"Switch model\?", control="model"),
            ControlInterruption("change-effort confirmation", r"(?m)^  Change effort level\? *$", control="effort"),
            LOGIN_QUESTION,
            TRUST_QUESTION,
            PERMISSION_QUESTION,
        )

    def check_account_questions(self) -> tuple[tuple[Interruption, str], ...]:
        return ((LOGIN_QUESTION, 'account-login'), (TRUST_QUESTION, 'account-trust'),
                (PERMISSION_QUESTION, 'account-permission'))


USAGE_URL = "https://api.anthropic.com/api/oauth/usage"


def usage(pool: Pool) -> Usage | None:
    """A subscription pool's utilization windows from the OAuth usage endpoint.

    A failed read is a Usage with no windows whose error says what came back: the HTTP
    status (with any Retry-After, kept also as ``retry_after``), a timeout, a network error
    or bad JSON. The reason never carries the token, another header or the response body.
    """
    now = datetime.now(timezone.utc)
    source = pool.config_dir / ".credentials.json" if pool.config_dir else None
    if source is None or not source.exists():
        return Usage((), now, "credential file missing", called=False)
    try:
        token = json.loads(source.read_text()).get("claudeAiOauth", {}).get("accessToken")
    except (OSError, ValueError, AttributeError):
        return Usage((), now, "credential file unreadable", called=False)
    if not token:
        return Usage((), now, "no access token in the credential file", called=False)
    request = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        raw = _printable(error.headers.get("Retry-After") if error.headers else None)
        return Usage((), now, f"HTTP {error.code}" + (f", retry-after {raw}" if raw else ""), retry_after=_retry_after(raw, now))
    except urllib.error.URLError as error:
        reason = error.reason
        return Usage((), now, "timeout" if isinstance(reason, TimeoutError) else f"network error: {type(reason).__name__}")
    except TimeoutError:
        return Usage((), now, "timeout")
    except OSError as error:
        return Usage((), now, f"network error: {type(error).__name__}")
    try:
        data = json.loads(body)
    except ValueError:
        return Usage((), now, "bad JSON")
    if not isinstance(data, dict):
        return Usage((), now, "bad JSON: not an object")
    from .claude_limits import snapshot
    return snapshot(data, now)


def _printable(value: str | None) -> str | None:
    """A header value fit for a reason: printable, short, or nothing."""
    if not value:
        return None
    value = value.strip()[:40]
    return value if value.isprintable() else None


def _retry_after(value: str | None, now: datetime) -> float | None:
    """Retry-After as seconds from now: delta-seconds or an HTTP-date; None when absent or unreadable."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - now).total_seconds())


ClaudeHarness.usage = staticmethod(usage)
