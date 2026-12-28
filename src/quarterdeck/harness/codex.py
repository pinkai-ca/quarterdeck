"""Codex: the rollout in ``sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl`` under its home.

Every line is ``{"timestamp", "type", "payload"}``. A turn opens with the event
``task_started`` and closes with ``task_complete`` (or ``turn_aborted``); the prompt is a
``response_item`` message from the user; tool calls are ``function_call`` and
``custom_tool_call`` items closed by their ``_output`` items; a ``token_count`` event
follows each model response with the usage of that response and the running total.
"""

from __future__ import annotations

from .. import seat_files, trusted_files
from ..record_location import resolve
from . import json_record, record_file, reader_stamp
from .base import SetupMetadata
from .capabilities import DefaultMetadata, EffortCapability, SuggestedValue

from collections import OrderedDict
from contextlib import contextmanager, nullcontext
import copy
import ctypes
import hashlib
from functools import lru_cache
import os
import sys
import threading
from time import time_ns
from dataclasses import dataclass
import json
import re
import tomllib
from datetime import date, datetime, time, timezone
from pathlib import Path

from .json_record import JsonLinesReader, input_reader, input_rows, records_matching
from .types import BoxScroll, Inputs, PasteClearRule, _cells
from . import codex_usage

from .. import durable
from ..ship import Pool, SeatSpec, literal
from .base import (Box, ship_template, trimmed, Input, Control, Credential, Harness, Interruption, Keys, Launch, RecordError, Screen, State, Tokens,
                   ToolCall, Turn, credential, entries, key_environment, program_version, when)

ENDS_TURN = {"task_complete", "turn_aborted"}
CALLS = {"function_call", "custom_tool_call"}
OUTPUTS = {"function_call_output", "custom_tool_call_output"}
INPUT_IGNORED = ('token_usage_record', 'world_state')


class EditorBox(Box):
    """0.166.0 inserts an editor row when a logical line ends at the right edge."""

    def wrapped_rows(self, columns, slack=0):
        rows = []
        lines = self.text.rstrip('\n').split('\n')
        for index, line in enumerate(lines):
            wrapped = Box(line, textwrap_ascii=True).wrapped_rows(columns, slack)
            if wrapped is None:
                return None
            rows.extend(wrapped)
            if index < len(lines) - 1 and _cells(wrapped[-1]) == columns:
                rows.append('')  # the same measured editor row the whole comparison requires
        return rows if self.matches('\n'.join(rows), columns, slack) else None

    def matches(self,shown,columns=None,slack=0):
        lines=self.text.rstrip('\n').split('\n')
        if shown is None or not columns or columns<1:
            return super().matches(shown,columns,slack)
        if self.folded and re.fullmatch(self.folded,shown.strip()):
            return True
        rows=shown.rstrip('\n').split('\n');at=0
        for index,line in enumerate(lines):
            start=at
            while at<len(rows):
                at+=1
                if Box(line,textwrap_ascii=True).matches('\n'.join(rows[start:at]),columns,slack):
                    break
                if not rows[at-1].strip(' '):
                    return False
            else:
                return False
            from .types import _cells
            if index<len(lines)-1 and _cells(rows[at-1].rstrip(' '))==columns:
                if at>=len(rows) or rows[at].strip(' '):
                    return False
                at+=1  # this one row is derived from the payload/geometry, never discarded generally
        return at==len(rows)


def compactions(record: Path):
    from .compactions import Compactions, read
    try:
        large = _stream(record)
    except OSError:
        return Compactions(reason='native compaction history unreadable or incomplete')
    if large is not None:
        return large.compactions
    return read(record, _interpreter, _Reader)


# Measured together on rollouts: task_started.model_context_window (also reported by token_count),
# turn_context.model and the compaction response's own usage, repeated in the checkpoint. 0.166.0
# names the model in the checkpoint's saved turn settings, 0.177.1 also names it in the usage record.
_COMPACTION_WINDOWS = {
    ('0.166.0', 'gpt-6.1-sol'): 475000,
    ('0.166.0', 'gpt-6.2-sol'): 475000,
    ('0.166.0', 'gpt-6-astra'): 258400,
    ('0.177.1', 'gpt-6.3-astra'): 258400,
}


class _CompactionUsage:
    """Keep just the current turn's structural joins and the preceding usage row's fingerprint."""

    def __init__(self):
        self.version = self.turn = self.root = self.window = self.model = self.previous = None

    def take(self, row, history):
        from .compactions import identity

        kind, payload = row['type'], row['payload']
        previous = self.previous
        self.previous = None
        if kind == 'session_meta':
            self.version = payload.get('cli_version')
        elif kind == 'event_msg':
            event = payload.get('type')
            if event == 'task_started':
                self.turn, self.root = payload.get('turn_id'), payload.get('root_turn_id')
                self.model = None
                self.window = payload.get('model_context_window')
            elif event == 'token_count':
                info = payload.get('info')
                if isinstance(info, dict) and 'model_context_window' in info:
                    window = info['model_context_window']
                    if type(window) is not int or window != self.window:
                        self.window = None
            elif event in ('task_complete', 'turn_aborted', 'model_reroute', 'thread_settings_applied'):
                self.turn = self.model = self.window = None
        elif kind == 'turn_context':
            model = payload.get('model')
            if (not self.same_turn(payload) or not isinstance(model, str) or not isinstance(self.version, str)
                    or (self.version, model) not in _COMPACTION_WINDOWS or self.model not in (None, model)):
                self.turn = self.model = self.window = None
            else:
                self.model = model
        elif kind == 'token_usage_record':
            self.previous = identity(payload)
        elif kind == 'compacted':
            history.sizes.append(self.size(row, previous, history.conversation))

    def same_turn(self, item):
        return (isinstance(self.turn, str) and self.turn and self.turn == item.get('turn_id')
                and isinstance(self.root, str) and self.root and self.root == item.get('root_turn_id'))

    def size(self, row, previous, conversation):
        from .compactions import Size, identity

        source = 'codex compaction input'
        if self.model is None or not _compacted_row(row):
            return Size(source)
        payload = row['payload']
        latest = payload['latest_token_usage_record']
        resume = payload['resume_metadata']
        settings = resume.get('previous_turn_settings')
        if (not self.same_turn(latest) or latest.get('session_id') != conversation
                or latest.get('thread_id') != conversation or resume.get('last_started_turn_id') != self.turn
                or not isinstance(settings, dict) or settings.get('model') != self.model
                or latest.get('model', self.model if self.version == '0.166.0' else None) != self.model):
            return Size(source)
        window = _COMPACTION_WINDOWS[self.version, self.model]
        if type(self.window) is not int or self.window != window:
            window = None
        # Input includes cached tokens. Output is the new summary. Neither the preceding turn's total
        # nor the cumulative account of responses measures what this compaction request received.
        usage = latest.get('usage')
        tokens = None
        if (previous == identity(latest) and latest.get('response_id') == payload['compaction_response_id']
                and isinstance(usage, dict) and {'input_tokens', 'output_tokens', 'total_tokens'} <= usage.keys()
                and usage_tokens(usage).complete):
            tokens = usage['input_tokens']
        return Size(source, self.model, tokens, window, self.version)


def _interpreter():
    from .compactions import History, identity

    class Interpret:
        """The compaction history, fed rows in turn and kept with the record, so an append feeds only its new
        rows (compactions.read); a row it refuses refuses the history, which then stays refused."""

        def __init__(self):
            self.history, self.checkpoints, self.native_turn, self.index = History(), set(), None, 0
            self.usage = _CompactionUsage()

        def feed(self, rows):
            for row in rows:
                index, self.index = self.index, self.index + 1
                kind, payload = row.get('type'), row.get('payload')
                if not isinstance(payload, dict):
                    raise ValueError('unknown native history')
                sub = payload.get('type')
                if kind == 'session_meta':
                    if index != 0 or any(payload.get(key) is not None for key in
                                         ('forked_from_id', 'history_base', 'parent_thread_id', 'subagent_history_start_ordinal')):
                        raise ValueError('native origin not complete')
                    self.history.conversation = payload['id']
                    self.history.origin = when(row.get('timestamp'))
                    if not isinstance(self.history.conversation, str) or payload.get('session_id', self.history.conversation) != self.history.conversation:
                        raise ValueError('native identity missing')
                elif self.history.conversation is None:
                    raise ValueError('native header missing')
                elif kind == 'compacted':
                    key = identity(row)
                    if not isinstance(payload.get('message'), str) or key in self.checkpoints:
                        raise ValueError('ambiguous checkpoint')
                    self.checkpoints.add(key)
                    self.history.work(row)
                elif kind == 'event_msg' and sub == 'task_started':
                    self.history.work(row, turn=True)
                    self.native_turn = payload.get('turn_id')
                elif kind == 'event_msg' and sub == 'task_complete':
                    self.history.complete = isinstance(self.native_turn, str) and bool(self.native_turn) and payload.get('turn_id') == self.native_turn
                elif kind == 'event_msg' and sub in ENDS_TURN:
                    self.history.work(row)  # an abort invalidates readiness; it is not the promised completion
                elif kind == 'response_item' and sub in CALLS:
                    self.history.work(row, call=payload.get('call_id'))
                elif kind == 'response_item' and sub == 'message' and payload.get('role') == 'user':
                    self.history.work(row)
                elif kind not in ('response_item', 'event_msg', 'turn_context', *INPUT_IGNORED):
                    raise ValueError('unknown native history')
                self.usage.take(row, self.history)

    return Interpret()


def records(home: Path) -> list[Path]:
    return records_matching(home, "sessions/*/*/*/rollout-*.jsonl")


def compressed_record_path(record: Path) -> Path | None:
    """The native compressor's replacement path, whose bytes our reader cannot interpret."""
    if record.suffix == '.jsonl' and record.name.startswith('rollout-'):
        return record.with_suffix('.jsonl.zst')
    return None


def first_timestamp(record: Path) -> datetime | None:
    if large := _stream(record):
        return large.first
    return next((when(e["timestamp"]) for e in entries(record) if e.get("timestamp")), None)


def session_id(record: Path) -> str | None:
    if large := _stream(record):
        return large.session
    for entry in entries(record):
        if entry.get("type") == "session_meta":
            return entry.get("payload", {}).get("id")
    return None


def usage_tokens(usage: object, *, legacy_synthetic: bool = False) -> Tokens:
    measured = Tokens.from_usage(usage, ("cached_input_tokens", "input_tokens", "cache_write_input_tokens", "output_tokens"),
                                 total="total_tokens")
    if not measured.complete:
        return Tokens.unknown()
    # Codex 0.166.0 copies the Responses API counts, including both cache classes
    # within input and reasoning within output. Older rollouts omit cache writes.
    input_tokens = measured.read_uncached
    if "input_tokens" in usage:
        if legacy_synthetic and usage.get("total_tokens") == input_tokens + measured.cache_written + measured.written:
            input_tokens += measured.cache_written  # the old fake writer left cache writes outside input
        uncached = input_tokens - measured.read_cached - measured.cache_written
    else:
        uncached = 0  # sparse legacy measurements carry only the classes they name
    tokens = Tokens.measured(read_cached=measured.read_cached, read_uncached=uncached,
                             cache_written=measured.cache_written, written=measured.written)
    reasoning = usage.get("reasoning_output_tokens", 0)
    if type(reasoning) is not int or not 0 <= reasoning <= tokens.written:
        return Tokens.unknown()
    # Native context estimates and context-window fills can carry only a total.
    # A total that does not reconcile cannot certify a billable breakdown.
    if "total_tokens" in usage and usage["total_tokens"] != tokens.total:
        return Tokens.unknown()
    return tokens


def _text(content: list | str | None) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(block.get("text", "") for block in content or [] if isinstance(block, dict))


EXIT_CODE = re.compile(r"[Ee]xit code:? (\d+)")


def _failed(output: str | list | None) -> bool:
    """A shell call's output carries its exit code, as JSON metadata or as text blocks that state it."""
    text = _text(output) if isinstance(output, list) else output
    if not isinstance(text, str):
        return False
    try:
        return bool(json.loads(text).get("metadata", {}).get("exit_code", 0))
    except (json.JSONDecodeError, AttributeError):
        match = EXIT_CODE.search(text)
        return bool(match and int(match.group(1)))


PROCESS_HEADER = re.compile(
    r'\A(?:Chunk ID: [^\n]+\n)?Wall time: [0-9]+(?:\.[0-9]+)? seconds\n'
    r'(?:Process exited with code (-?\d+)\n)?'
    r'(?:Process running with session ID (\d+)\n)?'
    r'(?:Original token count: \d+\n)?Output:(?:\n|\Z)')


def process_result(output) -> tuple[bool, str | None]:
    """Explicit terminal code or a live native handle; never search command stdout for proof."""
    if isinstance(output, list):
        if len(output) != 1 or not isinstance(output[0], dict) or output[0].get('type') not in ('input_text', 'output_text', 'text'):
            return False, None
        output = output[0].get('text')
    if not isinstance(output, str):
        return False, None
    try:
        value = json.loads(output)
    except ValueError:
        header = PROCESS_HEADER.match(output)
        if header is None:
            return False, None
        code, session = header.groups()
        return (code is not None and session is None), session if code is None else None
    if not isinstance(value, dict):
        return False, None
    meta = value.get('metadata') if isinstance(value.get('metadata'), dict) else {}
    code, session = value.get('exit_code', meta.get('exit_code')), value.get('session_id', meta.get('session_id'))
    if type(code) is int and session is None:
        return True, None
    if code is None and (type(session) is int and session > 0 or isinstance(session, str) and session.isdecimal()):
        return False, str(session)
    return False, None


def _input_relevant(row):
    kind, payload = row.get('type'), row.get('payload', {})
    if kind in INPUT_IGNORED or kind == 'compacted' and _compacted_row(row):
        return False
    if kind not in _Reader.kinds:
        return True
    if not isinstance(payload, dict):
        return kind in ('event_msg', 'response_item')
    return (kind == 'event_msg' and payload.get('type') in {'task_started', *ENDS_TURN}
            or kind == 'response_item' and payload.get('role') == 'user')


def inputs(record: Path) -> list[Input]:
    if large := _stream(record):
        found = Inputs()
        found.extend(large.inputs)
        return found
    return _ordinary_inputs(record)


@input_reader(_input_relevant)
def _ordinary_inputs(record: Path) -> list[Input]:
    found = Inputs()
    _take_inputs(found, False, input_rows(record, _Reader.kinds, _Reader.label, found))
    return found


def _take_inputs(found, seen, rows):
    for line, row in rows:
        kind = row.get('type')
        if kind in INPUT_IGNORED or kind == 'compacted' and _compacted_row(row):
            continue  # normal metadata, not a program-format marker or receipt candidate
        if kind not in _Reader.kinds:
            found.skip(line, 'unknown', 'unknown row kind')
            continue
        try:
            payload = row.get("payload", {})
            if row.get("type") == "event_msg" and payload.get("type") in {"task_started", *ENDS_TURN}:
                seen = False
            if row.get("type") != "response_item" or payload.get("role") != "user":
                continue
            if payload.get('type') != 'message':
                found.skip(line, 'response_item', 'unknown user-message subtype')
                continue
            content = payload.get("content")
            if not isinstance(content, list):
                raise TypeError
            if not any(c.get('type') == 'input_text' for c in content):
                found.skip(line, 'response_item', 'no known input text')
                continue
            text = "\n".join(c["text"] for c in content if c.get("type") == "input_text")
            at = when(row.get("timestamp"))
            found.append(Input(text, at, "consumed" if seen else "accepted", at if seen else None))
            seen = True
        except (TypeError, ValueError, AttributeError, KeyError):
            found.skip(line, kind, 'malformed input row')
    return seen


REFUSAL_CODES = {'cyber_policy'}  # law: record-first -- the one native refusal form these records are known to carry


def _failure(error, at, inputs, output, refused_before):
    """A recorded turn error. Only a known refusal code is a refusal; a message alone is a provider error.

    The refusal form ends one turn, and it was measured both ways: some conversations refused every later turn,
    and others took the next turn normally. The row alone cannot tell them apart. So a turn the provider refused
    is a refused turn, and the conversation counts as refused only when the turn ended before it in this record,
    with no normally completed turn between, was refused too."""
    from .failures import words
    from .types import TurnFailure
    known = isinstance(error, dict) and isinstance(error.get('message'), str) and bool(error['message'].strip())
    code = error.get('codex_error_info') if isinstance(error, dict) else None
    code = code if isinstance(code, str) and code.isidentifier() and len(code) <= 64 else None
    refused = 'provider refusal' if refused_before else 'provider turn refusal'
    kind = refused if code in REFUSAL_CODES and known else 'provider error'
    return TurnFailure(words(error.get('message') if isinstance(error, dict) else None), at, inputs,
                       output if known else None, kind, code)


def _shape(value, fields):
    return (isinstance(value, dict) and value.keys() == fields.keys()
            and all(type(value[key]) is kind for key, kind in fields.items()))


def _compacted_row(row):
    """Measured checkpoint envelope; its retained history is not new execution/input."""
    if (not _shape(row, {'ordinal': int, 'payload': dict, 'timestamp': str, 'type': str})
            or row['type'] != 'compacted' or row['ordinal'] < 0 or when(row['timestamp']) is None):
        return False
    payload = row['payload']
    return (_shape(payload, {'compaction_response_id': str, 'first_window_id': str,
                            'latest_token_usage_record': dict, 'message': str,
                            'previous_window_id': str, 'replacement_history': list,
                            'replacement_history_metadata': list, 'resume_metadata': dict,
                            'retained_context': dict, 'window_id': str, 'window_number': int})
            and payload['window_number'] > 0
            and all(payload[key] for key in ('compaction_response_id', 'first_window_id',
                                            'previous_window_id', 'window_id')))


# Schemas name only fields the reader knows. Rehearsal uses these same names when
# reporting field types, even if a version gate fails before the nested checks.
COMPLETION_FIELDS = {'type': str, 'thread_id': str, 'turn_id': str, 'item': dict,
                     'started_at_ms': int, 'completed_at_ms': int}
COUNTED_FIELDS = {**COMPLETION_FIELDS, 'content_token_count': int}
ITEM_FIELDS = {
    'ContextCompaction': {'type': str, 'id': str},
    'UserMessage': {'type': str, 'id': str, 'client_id': str, 'content': list},
    'AgentMessage': {'type': str, 'id': str, 'phase': str, 'content': list},
    'Reasoning': {'type': str, 'id': str, 'raw_content': list, 'summary_text': list},
    'CommandExecution': {'type': str, 'id': str, 'command': list, 'cwd': str, 'duration': dict,
                         'exit_code': int, 'parsed_cmd': list, 'process_id': str, 'source': str,
                         'status': str, 'aggregated_output': str},
    'FileChange': {'type': str, 'id': str, 'changes': dict, 'status': str, 'stdout': str, 'stderr': str},
}
SLEEP_FIELDS = {'type': str, 'id': str, 'kind': str, 'durationMs': int}
SEARCH_FIELDS = {'type': str, 'id': str, 'kind': str, 'query': str, 'action': dict, 'results': list}
DURATION_FIELDS = {'secs': int, 'nanos': int}
MESSAGE_FIELDS = {'UserMessage': {'type': str, 'text': str, 'text_elements': list},
                  'AgentMessage': {'type': str, 'text': str}}


def completion_fields(item):
    kind = item.get('type')
    if kind == 'Extension':
        return SLEEP_FIELDS if item.get('kind') == 'clock.sleep' else SEARCH_FIELDS
    return ITEM_FIELDS.get(kind) if isinstance(kind, str) else None


def _extension_failure(item):
    """Only the measured sleep and web completion metadata, never tool results."""
    if item['kind'] == 'clock.sleep':
        return None if item['durationMs'] >= 0 else 'sleep-duration'
    if item['kind'] != 'web.search':
        return 'extension-kind'
    action = item['action']
    fields = {'type': str, 'url': str}
    if action.get('type') == 'findInPage':
        fields['pattern'] = str
    elif action.get('type') != 'openPage':
        return 'action-kind'
    if not _shape(action, fields):
        return 'action-shape'
    for result in item['results']:
        if not _shape(result, {'type': str, 'domain': str, 'ref_id': str,
                               'snippet': str, 'thumbnail_url': str, 'title': str, 'url': str}):
            return 'result-shape'
        if result['type'] != 'text_result':
            return 'result-kind'
    return None


# The record versions whose completion forms were measured on the subscription: 0.172.0's AgentMessage carries a
# content_token_count, as 0.177.1's does; 0.177.1's Reasoning carries its auto summary (one non-empty summary string per
# completed reasoning, raw content empty). Measured structure-only on gpt-6.2-sol, 11 December 2026.
# 0.178.0 and 0.180.0 completed commentary and final answers with the same count. Exec calls remain opaque.
COUNTED_VERSIONS = frozenset({'0.172.0', '0.177.1', '0.178.0', '0.180.0'})
SUMMARY_VERSIONS = frozenset({'0.177.1'})


def content_failure(kind, blocks):
    for block in blocks:
        if not _shape(block, MESSAGE_FIELDS[kind]):
            return 'content-shape'
        if block['type'] != ('text' if kind == 'UserMessage' else 'Text'):
            return 'content-kind'
    return None


def _completed_item(payload, version=None, *, dated=True):
    return completion_failure(payload, version, dated=dated) is None


def completion_failure(payload, version, *, dated):
    """First failed reader predicate, or None. Pure so rehearsal can report it without reading a turn.

    Completion metadata cannot close an opaque exec wrapper or its detached children.
    The caller has already dispatched an event_msg of type item_completed.
    """
    if not dated:
        return 'timestamp'
    counted = version in COUNTED_VERSIONS and isinstance(payload, dict) and 'content_token_count' in payload
    if not _shape(payload, COUNTED_FIELDS if counted else COMPLETION_FIELDS):
        if not counted and isinstance(payload, dict) and 'content_token_count' in payload:
            return 'count-version'
        return 'payload-shape'
    if not payload['thread_id']:
        return 'thread-id'
    if not payload['turn_id']:
        return 'turn-id'
    if payload['started_at_ms'] < 0:
        return 'start-negative'
    if payload['started_at_ms'] > payload['completed_at_ms']:
        return 'clock-order'
    item = payload['item']
    kind = item.get('type')
    if counted:
        if kind != 'AgentMessage':
            return 'count-kind'
        if payload['content_token_count'] < 0:
            return 'count-negative'
        if item.get('phase') not in ('commentary', 'final_answer'):
            return 'count-phase'
    fields = completion_fields(item)
    if fields is None:
        return 'item-kind'
    if kind == 'Extension' and not item.get('id'):
        return 'item-id'
    if not _shape(item, fields):
        return 'item-shape'
    if not item['id']:
        return 'item-id'
    if kind == 'Extension':
        return _extension_failure(item)
    if kind in MESSAGE_FIELDS:
        return content_failure(kind, item['content'])
    elif kind == 'Reasoning':
        if item['raw_content']:
            return 'raw-content'
        if item['summary_text']:
            if version not in SUMMARY_VERSIONS:
                return 'summary-version'
            if not all(isinstance(part, str) and part for part in item['summary_text']):
                return 'summary-part'
    elif kind == 'CommandExecution':
        if item['status'] not in ('completed', 'failed'):
            return 'command-status'
        if not item['process_id']:
            return 'process-id'
        if not item['command'] or not all(isinstance(part, str) for part in item['command']):
            return 'command'
        duration = item['duration']
        if not _shape(duration, DURATION_FIELDS):
            return 'duration-shape'
        if duration['secs'] < 0:
            return 'duration-seconds'
        if not 0 <= duration['nanos'] < 1_000_000_000:
            return 'duration-nanos'
    elif kind == 'FileChange' and item['status'] != 'completed':
        return 'file-status'
    return None


def _root_turn_id(payload: dict) -> str | None:
    identifier = payload.get('turn_id')
    if not isinstance(identifier, str) or not identifier or payload.get('root_turn_id', identifier) != identifier:
        return None
    attribution = payload.get('turn_attribution')
    if attribution is not None and (not isinstance(attribution, dict) or attribution.get('turn_id') != identifier
                                    or attribution.get('root_turn_id') != identifier
                                    or attribution.get('parent_turn_id') is not None):
        return None
    return identifier


class _Reader(JsonLinesReader):
    kinds = ('event_msg', 'response_item', 'session_meta', 'turn_context')
    label = "Codex"

    @classmethod
    def read(cls, record):
        if large := _stream(record):
            return large.state, list(large.turns)
        return super().read(record)

    @staticmethod
    def _unfinished_row(snapshot, *, materialize=False):
        last = snapshot.last_row if snapshot is not None else None
        if last is None or last[0] <= snapshot.complete_lines:
            return None
        # The full walk may reparse a cached prefix. Use its row object when it does.
        rows = getattr(snapshot.rows, 'all', None)
        return rows()[-1][1] if materialize and rows is not None else last[1]

    @classmethod
    def read_snapshot(cls, record, snapshot):
        unfinished = cls._unfinished_row(snapshot)
        if unfinished is not None and (previous := snapshot.readers.get(cls)) is not None:
            fresh = snapshot.rows[previous[1]:]
            previous[0].unfinished = fresh[-1][1] if fresh else None
        state, turns = super().read_snapshot(record, snapshot)
        if unfinished is not None:
            payload = unfinished.get('payload')
            if (unfinished.get('type') == 'compacted'
                    or unfinished.get('type') == 'event_msg' and isinstance(payload, dict)
                    and payload.get('type') == 'item_completed'):
                from dataclasses import replace
                # This exact metadata row may still be extended by the native writer.
                state = replace(state, pending_tools=None)
        return state, turns

    def __init__(self, record, snapshot=None):
        self.unfinished = self._unfinished_row(snapshot, materialize=True)
        self.process_inputs = {}
        self.active_processes = {}
        self.orphan_failure = None  # an error ending no turn this record opened
        self.refused_before = False  # the last refused turn has had no normally completed turn after it
        self.unbound_inputs = []
        self.synthetic_record = False
        self.record_version = None
        super().__init__(record, snapshot)

    def state(self):
        state = super().state()
        if self.orphan_failure is not None and self.open is None:
            from dataclasses import replace
            state = replace(state, failure=self.orphan_failure)
        return state

    def take(self, entry: dict) -> None:
        kind = entry.get('type')
        if kind == 'compacted':
            if not _compacted_row(entry):
                self.tools_known = False
            if self.open is not None:
                self.open['model_output'] = True  # the program worked inside this turn
            return
        if kind in INPUT_IGNORED:
            return  # known non-execution metadata, independent of accounting format markers
        if kind not in ('session_meta', 'turn_context', 'event_msg', 'response_item'):
            self.tools_known = False
            return
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            self.tools_known = False
            return
        kind, sub, at = entry.get("type"), payload.get("type"), when(entry.get("timestamp"))
        if kind == "session_meta":
            self.record_version = payload.get('cli_version')
            self.synthetic_record = (payload.get("originator") == "qd-fakeharness"
                                     and payload.get("cli_version") == "fake")
        elif kind == "turn_context":
            self.model = payload.get("model") or self.model
            self.effort = payload.get("effort") or self.effort
        elif kind == "event_msg":
            self.event(sub, payload, at, whole=entry is not self.unfinished)
        elif kind == "response_item":
            self.item(sub, payload, at)

    def event(self, sub: str | None, payload: dict, at: datetime | None, *, whole: bool) -> None:
        if sub == 'item_completed':
            if not _completed_item(payload, self.record_version, dated=at is not None):
                self.tools_known = False
        elif sub == "task_started":
            self.orphan_failure = None
            self.unbound_inputs = []
            if self.open is not None:
                self.end(at, completed=False)
            self.start_turn({"started": at, "id": _root_turn_id(payload), "input": "", "tokens": Tokens(), "measurements": 0, "response": False,
                             "tools": [], "reply": "", "inputs": [], "model_output": False})
        elif sub == "token_count" and self.open is not None:
            info = payload.get("info")
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            self.open["tokens"] = self.open["tokens"] + usage_tokens(last, legacy_synthetic=self.synthetic_record)
            if isinstance(last, dict):
                counts = [last.get(k) for k in ('output_tokens', 'reasoning_output_tokens')]
                if any(type(n) is int and n > 0 for n in counts):
                    self.open['model_output'] = True  # the model produced something, shown or not
                elif any(type(n) is not int or n < 0 for n in counts) and self.open['model_output'] is not True:
                    self.open['model_output'] = None  # an unreadable count cannot prove no output
            elif info is not None and self.open['model_output'] is not True:
                self.open['model_output'] = None
            self.open["measurements"] += 1
            self.open["response"] = False
        elif sub in ENDS_TURN and self.open is not None:
            if payload.get("last_agent_message"):
                self.open["reply"] = payload["last_agent_message"]
                self.open["model_output"] = True
            if sub == 'task_complete' and payload.get('error') is not None:
                output = self.open['model_output']
                if output is not True and ('last_agent_message' not in payload or payload['last_agent_message'] is not None
                                           or not self.tools_known or at is None or self.open['started'] is None
                                           or at < self.open['started']):
                    output = None  # missing or odd fields are unknown, never zero output
                self.open['failure'] = self.refusal(_failure(payload['error'], at, tuple(self.open['inputs']), output,
                                                             self.refused_before))
            elif sub == 'task_complete':
                self.refused_before = False  # a normally completed turn: the conversation took it
            linked = self.open['id'] is not None and _root_turn_id(payload) == self.open['id']
            successful = (sub == 'task_complete' and payload.get('error') is None and whole
                          and linked and self.open['started'] is not None and at is not None
                          and self.open['started'] <= at)
            self.end(at, successful=True if successful else None)
        elif sub == 'task_complete' and payload.get('error') is not None:
            self.orphan_failure = self.refusal(_failure(payload['error'], at, tuple(self.unbound_inputs), None,
                                                        self.refused_before))  # no turn opened it
        elif sub in ('agent_message', 'agent_reasoning', 'agent_reasoning_raw_content') and self.open is not None:
            self.open['model_output'] = True
        elif sub not in ('task_started', 'token_count', *ENDS_TURN, 'user_message', 'agent_message',
                         'agent_reasoning', 'agent_reasoning_raw_content', 'context_compacted',
                         'thread_settings_applied', 'thread_goal_updated', 'model_reroute',
                         'model_verification', 'warning', 'deprecation_notice', 'plan_update',
                         'turn_diff', 'entered_review_mode', 'exited_review_mode'):
            self.tools_known = False

    def refusal(self, failure):
        """A refused turn makes the next refused turn, until a turn completes normally, a refused conversation.
        Any other error or an aborted turn neither counts nor clears it."""
        if failure.kind in ('provider refusal', 'provider turn refusal'):
            self.refused_before = True
        return failure

    def item(self, sub: str | None, payload: dict, at: datetime | None) -> None:
        if sub == 'message' and (payload.get('role') not in ('user', 'assistant', 'system', 'developer')
                                 or not isinstance(payload.get('content'), (str, list))):
            self.tools_known = False
        if sub == 'message' and isinstance(payload.get('content'), list):
            if any(not isinstance(block, dict) or block.get('type') not in
                   ('input_text', 'output_text', 'input_image', 'input_audio') for block in payload['content']):
                self.tools_known = False
        if sub == "message" and payload.get("role") == "user":
            text = _text(payload.get("content"))
            if text and not text.startswith('<') and self.open is None:
                self.unbound_inputs.append(Input(text, at))
            if text and not text.startswith("<") and self.open is not None:
                self.last_input, self.last_input_at = text, at
                self.open['inputs'].append(Input(text, at))
                if self.open["input"]:
                    self.consumed.append(text)  # a message taken into the running turn
                else:
                    self.open["input"] = text
        elif sub == "message" and payload.get("role") == "assistant" and self.open is not None:
            self.open["reply"] = _text(payload.get("content")) or self.open["reply"]
            self.open["response"] = True
            if _text(payload.get('content')):
                self.open['model_output'] = True
            elif self.open['model_output'] is False:
                self.open['model_output'] = None  # an assistant row without readable text is not proof of none
        elif sub == 'reasoning' and self.open is not None:
            self.open['model_output'] = True  # reasoning is model output, even without final text
        elif sub in CALLS:
            if self.open is not None:
                self.open["response"] = True
                self.open['model_output'] = True
            name = payload.get('name', '?')
            call = payload.get('call_id')
            if payload.get('status') not in (None, 'completed'):
                self.tool_gap('call-status')  # a streamed/in-flight call is not an established question wait
            arguments = None
            if sub == 'function_call':
                try:
                    arguments = json.loads(payload.get('arguments'))
                except (TypeError, ValueError):
                    pass
                if not isinstance(arguments, dict):
                    self.tool_gap('call-arguments')
            elif not isinstance(payload.get('input'), str):
                self.tool_gap('call-input')
            if isinstance(name, str):
                short = name.rsplit('.', 1)[-1]
                if short in ('spawn_agent', 'exec'):
                    self.tool_gap('opaque-call')  # opaque/delegated execution is not ended by a call's return
                if short in ('exec_command', 'write_stdin') and isinstance(call, str):
                    self.process_inputs[call] = (short, arguments or {})
            if isinstance(call, str) and call in self.live_tools:
                self.tool_gap('duplicate-call')
            self.open_call(payload.get('call_id'), name, at)
        elif sub in OUTPUTS:
            call = payload.get('call_id')
            if not isinstance(call, str) or not call or not isinstance(payload.get('output'), (str, list)):
                self.tool_gap('output-shape')
            elif call not in self.live_tools:
                self.tool_gap('output-unjoined')  # an unjoined result cannot certify the full execution set
            if self.open is not None and self.open["response"]:
                self.open["tokens"] += Tokens.unknown()
                self.open["measurements"] += 1
                self.open["response"] = False
            name = self.live_tools.get(call) if isinstance(call, str) else None
            keep = self.process_output(call, payload.get('output')) if isinstance(call, str) else False
            self.close_tool(call, at, _failed(payload.get("output")))
            if keep:
                self.live_tools[call] = name
        elif sub not in ('message', 'reasoning', 'compaction', 'compaction_summary', 'context_compaction',
                         'configuration_update', 'compaction_trigger', 'additional_tools'):
            self.tools_known = False  # a future execution item cannot disappear from exclusivity proof

    def tool_gap(self, reason):
        self.tools_known = False

    def process_output(self, call, output):
        info = self.process_inputs.pop(call, None)
        if info is None:
            return False
        name, arguments = info
        completed, session = process_result(output)
        if name == 'write_stdin':
            original = arguments.get('session_id')
            original = str(original) if type(original) is int or isinstance(original, str) else None
            if original not in self.active_processes or session is not None and session != original:
                self.tool_gap('session-unjoined')
            if completed:
                for origin in self.active_processes.pop(original, ()):
                    self.live_tools.pop(origin, None)
        if session is not None:
            self.active_processes.setdefault(session, set()).add(call)
            return True
        if not completed:
            self.tool_gap('process-unproved')
            return True
        return False

    def end(self, at: datetime | None, *, completed: bool = True, successful: bool | None = None) -> None:
        turn = self.close_turn()
        self.record_turn(
            Turn(
                index=len(self.turns),
                started=turn["started"] or at,
                ended=at or turn["started"],
                input=turn["input"],
                reply=turn["reply"],
                model=self.model,
                tokens=turn["tokens"] + (Tokens.unknown() if turn["response"] or not turn["measurements"] else Tokens()),
                tools=tuple(turn["tools"]),
                failure=turn.get('failure'),
                successful=successful,
            ), at if completed else None
        )


class ToolReport(_Reader):
    """An isolated reader for rehearsal rows. No file or published state."""

    def __init__(self):
        from types import SimpleNamespace
        super().__init__(None, SimpleNamespace(rows=(), skipped=(), last_row=None))

    def tool_gap(self, reason):
        self.failure = self.failure or reason
        if reason == 'opaque-call':
            self.opaque = True
        super().tool_gap(reason)

    def report(self, row):
        # Keep native state across rows. Only the diagnostics are per row.
        self.failure = None
        self.opaque = False
        self.tools_known = True
        self.take_rows((row,))
        if not self.tools_known and self.failure is None:
            if row.get('type') == 'response_item':
                return 'call-identity' if row['payload'].get('type') in CALLS else 'response-unknown'
            return 'event-unknown' if row.get('type') == 'event_msg' else 'row-unknown'
        return self.failure or 'none'


# Above the ordinary JSONL limit keep interpreter state, never the output rows.
# The checkpoint belongs to this process. An append must prove every earlier byte.
ROW_BYTES = 16 * record_file.MiB
STATE_BYTES = 96 * record_file.MiB
CACHE_BYTES = 256 * record_file.MiB
CACHE_RECORDS = 16


class _Invalid(RecordError):
    """A refusal specific to this generation, safe to repeat while its evidence stands."""


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError('duplicate JSON key')
    return row


def _structure(text):
    """Limit decoder expansion from numerous tiny containers. Ignore punctuation in strings."""
    if len(text) < 131072 or text.count(',') + text.count('[') + text.count('{') < 131072:
        return
    for count, _ in enumerate(re.finditer(r'"(?:[^"\\]++|\\.)*+"|[,\[{]', text)):
        if count >= 262144:
            raise _Invalid('Codex row structure exceeds its budget')


def _retained(*roots):
    """Measure the interpreter graph, counting an object shared by several views once."""
    seen = set()

    def measure(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        size = sys.getsizeof(value)
        if isinstance(value, dict):
            return size + sum(measure(k) + measure(v) for k, v in value.items())
        if isinstance(value, (list, tuple, set)):
            return size + sum(map(measure, value))
        if hasattr(value, '__dict__'):
            size += measure(vars(value))
        return size

    return sum(map(measure, roots))


class _Projection:
    def __init__(self, record):
        self.reader = _Reader(record, json_record._Snapshot('', (), [], [], None, 0, 0))
        self.interpreter = _interpreter()
        self.inputs = Inputs()
        self.positions = []
        self.seen = False
        self.rates = []
        self.first = self.session = None
        self.lines = self.offset = self.charge = self.pending = 0
        self.digest = hashlib.sha256()

    def measure(self, reading=None):
        try:
            self.charge = _retained(self, reading)
        except RecursionError:
            raise _Invalid('Codex retained state is too deeply nested') from None
        self.pending = 0
        if self.charge > STATE_BYTES:
            raise _Invalid('Codex retained state exceeds its budget')

    def feed(self, raw):
        self.lines += 1
        if not raw.strip():
            return
        try:
            text = raw.decode('utf-8')
            _structure(text)
            row = json.loads(text, object_pairs_hook=_unique)
            del text
            if not isinstance(row, dict) or not isinstance(row.get('payload'), dict):
                raise ValueError
            kind, payload = row.get('type'), row['payload']
            sub = payload.get('type')
            if self.session is None:
                self.session = payload.get('id')
                if kind != 'session_meta' or not isinstance(self.session, str) or not self.session:
                    raise ValueError
            elif kind == 'session_meta':
                raise ValueError
            if self.first is None and row.get('timestamp'):
                self.first = when(row['timestamp'])
            # The estimate schedules a recount only. Nothing discarded consumes the state budget.
            if kind == 'response_item' and sub in OUTPUTS:
                output = payload.get('output')
                if not isinstance(output, (str, list)) or not isinstance(payload.get('call_id'), str):
                    raise ValueError
                body = _text(output)
                if body.lstrip().startswith(('[', '{')):
                    _structure(body)
                self.pending += 512 + (len(raw) if payload['call_id'] in self.reader.process_inputs else 0)
            elif kind == 'response_item' and sub == 'function_call':
                if isinstance(arguments := payload.get('arguments'), str):
                    _structure(arguments)
                self.pending += 2048 + len(raw)
            elif kind != 'response_item' or sub != 'reasoning':
                self.pending += 1024 + len(raw)
            if kind == 'event_msg' and sub == 'token_count' and 'rate_limits' in payload:
                self.rates.append(dict(type=kind, timestamp=row.get('timestamp'),
                                       payload=dict(type=sub, rate_limits=payload['rate_limits'])))
            previous = len(self.inputs)
            self.seen = _take_inputs(self.inputs, self.seen, ((self.lines, row),))
            if self.inputs.skip_counts:
                raise ValueError
            if len(self.inputs) != previous:
                self.positions.append((self.lines, self.offset))
            self.interpreter.feed((row,))
            self.reader.take(row)
            if self.pending >= 4 * record_file.MiB:
                self.measure()
        except (ValueError, TypeError, AttributeError, LookupError, RecursionError, OverflowError):
            raise _Invalid(f'Codex record ambiguous or malformed at line {self.lines}') from None

    def result(self, record, source, stamp, previous):
        from .compactions import Compactions, PrefixProof, digest

        state = self.reader.state()
        history = self.interpreter.history
        if not history.turn or not history.origin:
            compacted = Compactions(reason='native compaction history unreadable or incomplete')
        else:
            prefix = PrefixProof(record, source, stamp, previous, bound=self.offset)
            compacted = Compactions(history.conversation, history.count, None, self.offset, self.digest.hexdigest(),
                                    digest(''.join(history.frontier).encode()), history.turn, history.complete,
                                    history.last_call, history.origin, prefix, state, tuple(history.sizes))
        return _Reading(stamp, self.digest.hexdigest(), self.first, self.session, state,
                        tuple(self.reader.turns), tuple(self.inputs),
                        tuple(self.rates), compacted)


@dataclass(frozen=True)
class _Reading:
    stamp: tuple
    digest: str
    first: datetime | None
    session: str
    state: State
    turns: tuple
    inputs: tuple
    rates: tuple
    compactions: object


@dataclass(frozen=True)
class _Checkpoint:
    binding: tuple
    stamp: tuple
    projection: _Projection | None
    reading: _Reading | None
    certified_at: int | None
    watch: object = None
    reason: str | None = None

    def current(self, started, checked, scans):
        if self.certified_at is not None and self.certified_at <= started <= checked:
            return True
        return self.watch is not None and scans is not None and scans.unchanged(self.watch)


_checkpoints = OrderedDict()
_cache_lock = threading.Lock()
_scan_lock = threading.Lock()


@lru_cache(maxsize=1)
def _reader_identity():
    # Code in a running copy is fixed. Another interpreter or reader starts cold.
    stamp = reader_stamp.files_stamp(reader_stamp.MODULES['codex'])
    if stamp is None:
        raise RecordError('Codex reader identity unavailable')
    return tuple(stamp[0]), stamp[1]


def _binding(record, source):
    """A lifecycle or reader change starts a new walk even when the file did not move."""
    marks = []
    root = seat_files.seat_root(record)
    if root:
        trusted = trusted_files.of_seat_folder(root[0])
        for name in (trusted_files.LAUNCH, trusted_files.LAUNCHES, trusted_files.RECORD, trusted_files.READERS):
            try:
                marks.append(json_record._stamp((trusted / name).lstat()))
            except FileNotFoundError:
                marks.append(None)
    return record, source, _Reader, _reader_identity(), tuple(marks)


def _blocks(fd, start, end, stop):
    while start < end:
        if stop is not None and stop.is_set():
            raise RecordError("Codex record scan stopped")
        block = os.pread(fd, min(record_file.MiB, end - start), start)
        if not block:
            raise _Invalid('Codex record ended during its reading')
        start += len(block)
        yield block


def _extend(fd, end, projection, stop):
    raw = bytearray()
    for block in _blocks(fd, projection.offset, end, stop):
        start = 0
        while start < len(block):
            newline = block.find(b'\n', start)
            until = len(block) if newline < 0 else newline
            if len(raw) + until - start > ROW_BYTES:
                raise _Invalid(f'Codex row {projection.lines + 1} exceeds {ROW_BYTES} bytes')
            raw.extend(block[start:until])
            if newline < 0:
                break
            projection.feed(raw)
            projection.digest.update(raw)
            projection.digest.update(b'\n')
            projection.offset += len(raw) + 1
            raw.clear()
            start = newline + 1


def _scan(record, source, fd, stamp, binding, old, stop):
    previous = None
    projection = None
    if (old and old.projection and old.binding == binding and old.stamp[:2] == stamp[:2]
            and old.stamp[2] <= stamp[2]):
        prefix = old.projection
        check = hashlib.sha256()
        for block in _blocks(fd, 0, prefix.offset, stop):
            check.update(block)
        if check.digest() == prefix.digest.digest():
            previous = prefix.offset, check.hexdigest()
            projection = prefix
    if projection is None:
        projection = _Projection(record)
    _extend(fd, stamp[2], projection, stop)
    reading = None
    if projection.offset == stamp[2] and projection.session:
        reading = projection.result(record, source, stamp, previous)
    projection.measure(reading)
    return projection, reading


def _verify(record, source, fd, stamp, binding):
    named, info = record_file.open_record(source)
    try:
        if (json_record._stamp(info) != stamp or resolve(record) != source
                or _binding(record, source) != binding
                or json_record._stamp(record_file.restat(fd)) != stamp):
            raise RecordError('Codex record or launch changed during its reading')
    finally:
        os.close(named)


def _save(record, entry):
    with _cache_lock:
        _checkpoints[record] = entry
        while (len(_checkpoints) > CACHE_RECORDS
               or sum(e.projection.charge for e in _checkpoints.values() if e.projection) > CACHE_BYTES):
            _checkpoints.popitem(last=False)


def _large(source):
    info = record_file._named_stat(source)
    return info is not None and info.st_size > record_file.LINES_BOUND


def _stream(record, *, worker=None):
    record = Path(record)
    source = resolve(record)
    if not _large(source):
        return None
    scans = getattr(_service, 'scans', None)
    with _scan_lock if scans is None else nullcontext():
        started = time_ns()
        fd, info = record_file.open_record(source)
        try:
            stamp = json_record._stamp(info)
            binding = _binding(record, source)
            checked = time_ns()
            with _cache_lock:
                old = _checkpoints.get(record)
                if old:
                    _checkpoints.move_to_end(record)
            if (old and old.binding == binding and old.stamp == stamp
                    and old.current(started, checked, scans)):
                _verify(record, source, fd, stamp, binding)
                entry = old
            else:
                if scans is not None:
                    scans.request(record, stamp, binding)
                # Only this scanner advances the interpreter. Existing readers own immutable results.
                with _cache_lock:
                    _checkpoints.pop(record, None)
                young = max(stamp[-2:]) + json_record._TIMESTAMP_TICK_NS >= started
                watch = worker.observe(fd) if young and worker else None
                reason = None
                try:
                    projection, reading = _scan(record, source, fd, stamp, binding, old,
                                                worker.stop if worker else None)
                except _Invalid as error:
                    projection = reading = None
                    reason = str(error)
                try:
                    _verify(record, source, fd, stamp, binding)
                except RecordError:
                    if projection and os.fstat(fd).st_size > stamp[2]:
                        # Growth mid-scan. Preserve work only as a candidate for full prefix
                        # hashing next time. It cannot supply even a negative observation.
                        _save(record, _Checkpoint(binding, stamp, projection, None, None))
                    raise
                if worker and worker.stop.is_set():
                    raise RecordError('Codex record scan stopped')
                if watch is not None and not worker.unchanged(watch):
                    raise RecordError('Codex record changed during its reading')
                certified = started if not young and started <= checked <= time_ns() else None
                entry = _Checkpoint(binding, stamp, projection, reading, certified, watch, reason)
                _save(record, entry)
            if entry.reason:
                raise _Invalid(entry.reason)
            if entry.reading is None:
                raise RecordError('Codex record incomplete at its final row or missing its header')
            return entry.reading
        finally:
            os.close(fd)


_service = threading.local()


class _Scans:
    """One service worker. A busy record gets at most one place behind the other records."""
    def __init__(self, defer):
        self.defer = defer
        self.queue = OrderedDict()
        self.watches = OrderedDict()
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.worker = None
        self.active = None

    def observe(self, fd):
        """Bridge a recent observation to the service without trusting a young timestamp.
        Any event, including overflow or lost watch, invalidates it. Without inotify a
        later scan must certify the file outside the timestamp tick.
        """
        try:
            libc = ctypes.CDLL(None)
            add = libc.inotify_add_watch
            events = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if events < 0:
                return None
        except (OSError, AttributeError):
            return None
        # Modify, attributes, self-delete and self-move on the actual open file.
        if add(events, os.fsencode(f'/proc/self/fd/{fd}'), 0xc06) < 0:
            os.close(events)
            return None
        key = object()
        with self.condition:
            self.watches[key] = events
            if len(self.watches) > CACHE_RECORDS:
                os.close(self.watches.popitem(last=False)[1])
        return key

    def unchanged(self, key):
        with self.condition:
            if key not in self.watches:
                return False
            try:
                os.read(self.watches[key], 4096)
            except BlockingIOError:
                return True
            except OSError:
                pass
            os.close(self.watches.pop(key))
            return False

    def request(self, record, stamp, binding):
        key = record, stamp, binding
        self.defer()
        with self.condition:
            if self.active != key and len(self.queue) < CACHE_RECORDS:
                self.queue[record] = key
                if self.worker is None:
                    worker = threading.Thread(target=self.run, name='record-scan', daemon=True)
                    try:
                        worker.start()
                    except RuntimeError:
                        self.queue.pop(record, None)
                        raise RecordError('Codex record scanner unavailable') from None
                    self.worker = worker
                self.condition.notify()
        raise RecordError('Codex record verification pending')

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.queue or self.stop.is_set())
                if self.stop.is_set():
                    return
                record, self.active = self.queue.popitem(last=False)
            try:
                _stream(record, worker=self)
            except OSError:
                pass  # a changed file must be checked anew on the next pass
            except Exception:
                # An unexpected decoder failure must neither grant evidence nor kill
                # the only worker. No exception detail can carry native record text.
                import logging
                logging.getLogger(__name__).error('Codex record scan failed, reading unknown')
            finally:
                with self.condition:
                    self.active = None
                    self.condition.notify_all()

    def close(self):
        self.stop.set()
        with self.condition:
            self.queue.clear()
            self.condition.notify_all()
        if self.worker is not None:
            self.worker.join()
        for fd in self.watches.values():
            os.close(fd)
        self.watches.clear()


@contextmanager
def background_scans(defer):
    """Service reads can use only an already verified current generation."""
    scans = _Scans(defer)
    _service.scans = scans
    try:
        yield scans
    finally:
        del _service.scans
        scans.close()


state = _Reader.read_state
turns = _Reader.read_turns
read = _Reader.read



# -- the adapter -----------------------------------------------------------------------------

BOX_START = re.compile(r"^› (.*)$")
# 0.166.0 at ultra effort draws its composer's first row with » in place of ›, measured with the empty box, an
# unsubmitted draft and a pasted three-line draft; low to max keep ›. Ultra is an effort the pinned program declares
# in its bundled model catalog. The alternate glyph is read only where the status line names ultra.
ULTRA_BOX_START = re.compile(r"^» (.*)$")
PLACEHOLDER = "Ask Codex to do anything"
_STATUS_EFFORT = r"(low|medium|high|xhigh|max|ultra)"
STATUS_LINE = re.compile(rf"^\s+(\S+) {_STATUS_EFFORT} · ")
# Fast mode adds the processing tier's name, lowercased, after the effort (status_surfaces.rs,
# model_with_reasoning_display_name: '{model} {effort} {tier}'). Measured on 0.177.1 on the subscription, structure only,
# with service_tier 'fast' from launch at 319x78: 'GPT-6.3-Astra max fast · …' at start, working and rest, the framed
# composer otherwise unchanged. Only that measured tier word is read, and only where the composer's 0.177.1 frame
# matches (CodexHarness.screen): an unframed screen with it reads as it always did. Any other tier name stays unknown.
FAST_STATUS_LINE = re.compile(rf"^\s+(\S+) {_STATUS_EFFORT} fast · ")
# 0.177.1 frames its composer between two full-width rules of ─ at column 0: one directly above the first `› ` row
# and one directly above the status row (measured empty, credential-free, at 120 columns). Composer rows are indented,
# so a rule typed into a draft never starts at column 0. 0.166.0 draws neither.
COMPOSER_RULE = re.compile(r"^─+$")
FRAME_UNMATCHED = "Codex composer frame not matched"
# Only a matched frame maps a display name to a declared model. The hyphenated names were measured on
# 0.177.1. In openai/codex rust-v0.180.0, codex-rs/tui/src/app_server_session.rs:3075 applies
# model_catalog.rs:40-72 to the catalog label. Each new row cites the release and models-manager/models.json.
SCREEN_MODEL_NAMES = {
    "GPT-6.2-Sol": "gpt-6.2-sol",
    "GPT-6.3-Astra": "gpt-6.3-astra",
    "GPT-6.2 Sol": "gpt-6.2-sol",  # cc8ab2ea5654c15673ca3095fee461c88429a0c3 lines 182,219
    "GPT-6.3 Astra": "gpt-6.3-astra",  # cc8ab2ea5654c15673ca3095fee461c88429a0c3 lines 4,44
}
# Only the composer checks a candidate against both rules. Other status readers keep the one-token forms.
_DISPLAY_NAMES = "|".join(map(re.escape, SCREEN_MODEL_NAMES))
_COMPOSER_STATUS = re.compile(rf"^\s+(\S+|{_DISPLAY_NAMES}) {_STATUS_EFFORT}( fast)? · ")
WORKING = re.compile(r"• Working \([^)]*esc to interrupt")  # the elapsed time reads 10s, then 1m 05s
# 0.177.1's activity row under the program's own task header instead of 'Working' (measured on the shuttle's seats,
# structure only): '• <header> (<elapsed> • esc to interrupt)', and after it the background-terminal note. It counts
# as working only as the nearest row above the composer (_activity_above), never anywhere in the transcript.
ACTIVITY = re.compile(r"^• \S.* \((?:\d+h )?(?:\d+m )?\d+s • esc to interrupt\)")


COUNT_FRAGMENT = re.compile(r"\d+\s+background\b")  # a count or a fragment of one, anywhere in a row
# A standalone terminal row, including a cut count or an unfamiliar noun with the native hint, can conflict
# with the placement below. Only the complete rest validators can read it as a count.
TERMINAL_ROW = re.compile(rf"^\s*{COUNT_FRAGMENT.pattern}(?:\s+terminals?\b)?(?:\s+running\b|.* · /ps\b|\s*$|…)")
# The live row in its measured form, the whole row: the standard 'Working' row or a task's activity row, its elapsed time
# and the interrupt marker once, then at most the program's own inline terminal note, whole or cut at the pane's width
# with '…' (measured on 0.166.0: '· 1 background terminal running · /ps to vie…' at 80 columns), singular for one.
LIVE_ROW = re.compile(r"• \S(?:.*\S)? \((?:\d+h )?(?:\d+m )?\d+s • esc to interrupt\)(?P<note>.*)")
TERMINAL_NOTE = re.compile(r" · (?P<count>[1-9]\d*) background (?P<noun>terminals?) running")
NOTE_TAIL = " · /ps to view · /stop to close"
# Newly measured on the unframed empty composer (fixed-label controls): the standard 'Working' row with one
# indented row under it, and a task's activity row with two, each then exactly PLACED_GAP blank rows to the composer.
PLACED_ROWS = {True: 1, False: 2}  # keyed by whether the live row is the standard 'Working' row
PLACED_GAP = 2
COUNT_ONLY = "count-only"  # no activity anywhere above, and one sole count: rest only through its measured validation


def _live_row(line: str) -> bool:
    """A whole row in LIVE_ROW's measured form: one interrupt marker, and no count fragment but the one of the measured
    terminal note after it, its noun agreeing. A fragment or a quoted marker in the title is ambiguous, never live."""
    found = LIVE_ROW.fullmatch(line.rstrip(" "))
    if found is None or line.count("esc to interrupt") != 1:
        return False
    note = found["note"]
    if COUNT_FRAGMENT.search(line[:found.start("note")]) or len(COUNT_FRAGMENT.findall(note)) > 1:
        return False
    if not note:
        return True
    counted = TERMINAL_NOTE.match(note)
    if counted is None or counted["noun"] != ("terminal" if counted["count"] == "1" else "terminals"):
        return False
    whole = counted.group(0) + NOTE_TAIL
    return note == whole or (note.endswith("…") and len(note) > len(counted.group(0))
                             and whole.startswith(note[:-1]))


def _unframed_rest_suffix(lines: list[str], start_at: int) -> bool:
    """The measured unframed suffix under the empty composer of the indented controls: the placeholder, a blank row, a
    standard status row and the unframed footer, last."""
    return (lines[start_at].rstrip(" ") == "› " + PLACEHOLDER and lines[start_at + 1:start_at + 2] == [""]
            and start_at + 3 == len(lines) - 1 and bool(STATUS_LINE.match(lines[start_at + 2]))
            and lines[start_at + 3].rstrip(" ") == UNFRAMED_FOOTER.rstrip(" "))


def _composer_activity(lines: list[str], start_at: int):
    """What the rows above the composer (never the draft, which is the composer's own rows) say of the program's
    activity: True, False, None where it cannot be placed, or COUNT_ONLY.

    One live row can stand nearest the composer past the rule and blank rows, or above its measured indented
    details on the plain empty composer. Check all its rows for conflicting counts and the whole history for
    activity markers. Count prose elsewhere says nothing about activity. A standalone terminal row outside
    the measured status position is ambiguous even in history."""
    at = start_at - 1
    framed = at >= 0 and bool(COMPOSER_RULE.match(lines[at].rstrip(" ")))
    if framed:
        at -= 1
    blanks = 0
    while at >= 0 and not lines[at].strip():
        blanks += 1
        at -= 1
    indented = 0
    while at >= 0 and lines[at].startswith("  ") and lines[at].strip() and indented <= max(PLACED_ROWS.values()):
        indented += 1
        at -= 1
    head = at if at >= 0 else None
    live = head is not None and _live_row(lines[head])
    if live and indented:
        live = (indented == PLACED_ROWS[bool(WORKING.match(lines[head]))] and blanks == PLACED_GAP and not framed
                and _unframed_rest_suffix(lines, start_at))
    above = lines[:start_at]
    marked = [index for index, line in enumerate(above)
              if "esc to interrupt" in line or WORKING.search(line) or ACTIVITY.match(line.rstrip(" "))]
    terminals = [index for index, line in enumerate(above) if TERMINAL_ROW.match(line)]
    if live:
        # _live_row already checks the title and inline note. No count may appear in its details.
        if marked != [head] or terminals or any(COUNT_FRAGMENT.search(line) for line in above[head + 1:]):
            return None
        return True
    if marked:
        return None
    if not terminals:
        return False
    # Two blanks on the plain composer, one blank and the upper rule on the framed one.
    # _screen validates the entire form, including the gap, before allowing rest.
    return COUNT_ONLY if terminals == [start_at - 3] else None


def _background_166(lines: list[str]) -> tuple[tuple[str, int], ...] | None:
    """0.166.0's measured empty composer at rest, with its native terminal count row in its one place, or none."""
    if (len(lines) < 7 or lines[-4] != '› ' + PLACEHOLDER or lines[-3] != ''
            or not re.fullmatch(r'  \S+ (?:low|medium|high|xhigh|max) · \S.*', lines[-2])
            or lines[-1] != '  ? for shortcuts' or lines[-6:-4] != ['', '']):
        return None
    # A count or near-form anywhere else is not this measured native status row.
    counts = [(at, line) for at, line in enumerate(lines)
              if re.match(r'^\s*\d+\s+background\b', line)]
    if not counts:
        return None if 'background' in lines[-7].casefold() else ()
    if len(counts) != 1 or counts[0][0] != len(lines) - 7:
        return None
    found = re.fullmatch(r'  ([1-9]\d*) background (terminals?) running · /ps to view · /stop to close',
                         counts[0][1])
    if found is None or found[2] != ('terminal' if found[1] == '1' else 'terminals'):
        return None
    return (('terminal', int(found[1])),)


def _activity_above(lines: list[str], start_at: int) -> bool:
    """The nearest row above the composer's first row, past blank rows and the frame's own rule, is an activity row."""
    at = start_at - 1
    if at >= 0 and COMPOSER_RULE.match(lines[at].rstrip(" ")):
        at -= 1
    while at >= 0 and not lines[at].strip():
        at -= 1
    return at >= 0 and bool(ACTIVITY.match(lines[at].rstrip(" ")))
# Complete logo captured on 0.166.0, not a Braille character class. Its position
# varies with pane size; a ready composer may still have this logo above it.
STARTUP_LOGO = (
    '⣀⣤⣤⣤⣀⣀',
    '⣠⣶⣿⣿⣿⣿⣿⣿⣿⣿⣦⣤⣤⣤⣤⣤⣤⡀',
    '⢀⣾⣿⣿⠿⠋⠉⠉⢉⣭⣿⣿⣿⣿⣿⠿⣿⣿⣿⣿⣷⣄',
    '⣀⣾⣿⣿⠃ ⣀⣴⣾⣿⣿⡿⠟⠋ ⣀⡀ ⠈⠙⢿⣿⣿⣧',
    '⣀⣶⣿⣿⣿⣿⡇ ⢸⣿⣿⡿⠛⠉⢀⣠⣴⣿⣿⣿⣷⣦⣀⠈⢻⣿⣿⡇',
    '⣰⣿⣿⡿⢿⣿⣿⡇ ⢸⣿⣿⢀⣤⣶⣿⣿⣿⠟⠛⠻⣿⣿⣿⣿⣮⣿⣿⡷',
    '⢰⣿⣿⡟⠁⢸⣿⣿⡇ ⢸⣿⣿⣿⣿⠿⠿⣿⣿⣿⣦⣄⡀⠈⠛⠿⣿⣿⣿⣧⡀',
    '⣾⣿⣿⠃ ⢸⣿⣿⡇ ⢸⣿⣿⠋⠁  ⠈⠙⢻⣿⣿⣿⣶⣤⡀ ⠹⢿⣿⣷⡄',
    '⢸⣿⣿⣇ ⠸⣿⣿⣷⣦⣼⣿⣿      ⢸⣿⣿⠻⢿⣿⣿⡇ ⠘⣿⣿⣿',
    '⠈⢿⣿⣿⣦⡀⠈⠛⠿⣿⣿⣿⣿⣄⡀  ⢀⣠⣼⣿⣿  ⣿⣿⡇  ⣿⣿⣿⠇',
    '⢻⣿⣿⣿⣷⣦⣀⠈⠙⠻⣿⣿⣿⣶⣶⣿⣿⣿⣿⣿  ⣿⣿⡇ ⣠⣿⣿⣿',
    '⢸⣿⣿⡿⢿⣿⣿⣿⣦⣠⣴⣿⣿⣿⡿⠟⠋⢸⣿⣿  ⣿⣿⣷⣴⣿⣿⣿⠃',
    '⠘⣿⣿⣷ ⠈⠛⢿⣿⣿⣿⠿⠋⠉ ⣠⣴⣿⣿⣿  ⣿⣿⣿⣿⣿⠟⠁',
    '⠻⣿⣿⣿⣤⣀ ⠈⠉ ⢀⣤⣶⣿⣿⣿⠿⠟⠁ ⣰⣿⣿⡟⠋⠁',
    '⠈⠿⣿⣿⣿⣿⣶⣾⣿⣿⣿⣿⠟⠋⠁  ⣠⣼⣿⣿⡟',
    '⠙⠛⠛⠛⠻⠛⢿⣿⣿⣿⣿⣷⣾⣿⣿⣿⡿⠏',
    '⠈⠙⠛⠿⠿⠿⠿⠛⠉',
)


SERVICE_TIERS = ('fast', 'standard')  # the declared choices of the live tier: --speed=fast and --speed=standard
CONTROL_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')  # 0.177.1's catalog levels, as /model takes them
MODEL_SLUG = re.compile(r'[a-z0-9][a-z0-9.-]{0,63}')


@dataclass(frozen=True)
class FramedScreen(Screen):
    """A screen read through a matched 0.177.1 composer frame: its rules' width and the model name as shown."""

    frame_width: int = 0
    shown_model: str = ""


@dataclass(frozen=True)
class _FramedCapture(FramedScreen):
    """The door also supplied the pane width and it matched both rules."""


@dataclass(frozen=True)
class _PlainCapture(Screen):
    """The width supplied by the door for a plain composer. No rule or row length establishes it."""

    frame_width: int = 0


UNFRAMED_FOOTER = "  ← for agents · ? for shortcuts"
# While a turn runs with text in the box, 0.177.1 draws this hint where the footer stood (measured, unframed fast).
QUEUE_HINT = "  tab to queue message"


def _unframed_fast(text: str) -> bool:
    """0.177.1's fast-mode composer as measured on seats that draw no frame (structure only, at 319x78), in its two forms.

    Empty, at rest (five seats): the box's one row, one blank row, the fast status row, and the agents footer as the
    last row. With text in the box (a throwaway seat: one row, three, twelve, a pasted summary, and the door's own
    message ending in a newline): the program blanks the footer's row instead, so the box's rows, one blank row, the
    fast status row, and that blank row last; while a turn runs that row holds the queue hint (QUEUE_HINT), read only
    beside the working sign. Every box row after the first is indented two, with the text's own indentation after,
    or blank; the
    first is the box's own row and holds text, never the placeholder. Any other arrangement, a frame's rule, the older
    footer, a footer beside text, a row after the blanked footer, is no measured fast form and is read as without the
    tier."""
    lines = [line.rstrip() for line in text.rstrip().split("\n")]
    status = lines[-2] if lines[-1:] in ([UNFRAMED_FOOTER], [QUEUE_HINT]) and len(lines) > 1 else lines[-1]
    if len(lines) < 4 or not FAST_STATUS_LINE.match(status):
        return False
    effort = FAST_STATUS_LINE.match(status).group(2)
    box_start = ULTRA_BOX_START if effort == "ultra" else BOX_START
    if lines[-1] == UNFRAMED_FOOTER:  # the empty form alone shows the footer: text beside it is no measured form
        found = box_start.match(lines[-4])
        if lines[-3] != "" or not found or found.group(1).rstrip(" ") != PLACEHOLDER:
            return False
        return not any(COMPOSER_RULE.match(line) for line in lines[-6:])
    return _unframed_fast_draft(text, box_start)


def _unframed_fast_draft(text: str, box_start: re.Pattern) -> bool:
    """The measured form with text in the box: ..., box rows, blank, fast status, the blanked footer row last."""
    # Only the capture's own final newline is dropped, so the blanked row stands whether it holds spaces or nothing.
    rows = [line.rstrip() for line in (text[:-1] if text.endswith("\n") else text).split("\n")]
    last = rows[-1] if rows else None
    if last not in ("", QUEUE_HINT):
        return False
    if len(rows) < 5 or not FAST_STATUS_LINE.match(rows[-2]) or rows[-3] != "":
        return False
    at = len(rows) - 4
    while at >= 0 and not box_start.match(rows[at]):
        if rows[at] != "" and not rows[at].startswith("  "):
            return False  # neither a box row (indented two, its own indentation after) nor blank: no box above the status
        at -= 1
    # The footer's row: blank at rest, or the queue hint while the program shows it works, by 'Working' or by its
    # activity row under a task header right above the composer.
    if last == QUEUE_HINT and at >= 0 and not (WORKING.search(text) or _activity_above(rows, at)):
        return False
    if at < 0 or box_start.match(rows[at]).group(1).rstrip(" ") in ("", PLACEHOLDER):
        return False  # the placeholder is the empty form, which shows its footer
    return not any(COMPOSER_RULE.match(row) for row in rows[max(0, at - 1):])


def _framed_end(lines: list[str], start_at: int, status_at: int) -> tuple[int | None, bool]:
    """Where the composer's rows end, and whether a lone column-0 rule makes the reading uncertain.

    The frame is the same column-0 rule directly above the status row and directly above the box's first
    row, both drawn at the pane's width. The capture joins soft wraps (-J), so no row's length witnesses that
    width: the captured pane's own width does, and screen_at_width checks it. Then only the lower rule is
    excluded, and every other row, rules in a draft included, stays content. Two rules that differ hold
    (None). With no rule on either side the unframed 0.166.0 reading stands; with one rule alone it stands as
    well, but uncertain (True): the caller holds it wherever it would read empty.
    """
    lower = status_at - 1
    rule = lines[lower].rstrip(" ") if lower > start_at else ""
    upper = lines[start_at - 1].rstrip(" ") if start_at > 0 else ""
    found = [row for row in (upper, rule) if COMPOSER_RULE.match(row)]
    if len(found) == 2:
        return (lower, False) if upper == rule else (None, False)
    return status_at, bool(found)


# 0.177.1's status line at rest, as its source composes it: the default items model-with-reasoning (with the
# measured fast tier where it is on), current-dir and thread-name, joined by ' · '. Read only where it wraps, and only
# as a whole.
STATUS_FIELDS = re.compile(r"(\S+) (low|medium|high|xhigh|max|ultra)(?: fast)? · ([~/]\S*)(?: · (\S.*))?")
# The activity row's own elapsed form (status_indicator_widget.rs: '(5s', '(1m 05s', '(1h 02m 05s', then ')' or the
# interrupt hint). The program draws that row above the composer, never in the status area; a row under the status
# that carries it is activity however its marker or interrupt key reads, never more of a thread title.
ACTIVITY_ELAPSED = re.compile(r"\((?:\d+s|\d+m \d{2}s|\d+h \d{2}m \d{2}s)(?:\)| • )")
# A wrapped row's first piece: up to a space, or through a '/' or '-' that stands before a letter or sign (the program
# breaks a path there, never before a digit), or the whole rest.
_PIECE = re.compile(r"[^ ]*?(?:[/-](?=[^\d ])|(?= )|$)")


def _status_wrapped(rows: list[str], frame_width: int | None) -> bool:
    """Whether the status row and the rows under it are that line's own wrap, as the program makes it.

    Measured with the source (status_line.rs, wrapping.rs): the rows sit two columns in from the frame, the text is
    filled first-fit to the width left, breaking at spaces, and inside the path after a '/' or '-' that stands before
    a non-digit. So each row but the last ended because the next piece would not fit, and the rows, joined back at
    their breaks, read as the status fields. Indented text that is not that wrap holds.

    What this proves is the wrap's shape, not the title: the thread name is free text the reader cannot know, so once
    it has begun, a further row of the right width reads as more of it. An activity row never does: it is refused by
    its marker or by its own elapsed form, and the program draws it above the composer in any case.
    """
    if frame_width is None or frame_width <= 2:
        return False
    width = frame_width - 2
    texts = [row[2:] for row in rows]
    if any(not row.startswith('  ') or not text or text[0] == ' ' for row, text in zip(rows, texts)):
        return False
    widths = [_cells(text) for text in texts]
    if any(cells is None or cells > width for cells in widths):
        return False
    if any(text.startswith('•') or ACTIVITY_ELAPSED.search(text) for text in texts[1:]):
        return False  # an activity row, marked or not, is never a wrapped status field

    def joins(index: int, joined: str):
        if index == len(texts):
            yield joined
            return
        piece = _cells(_PIECE.match(texts[index])[0])
        if piece is None:
            return
        previous = widths[index - 1]
        if texts[index - 1][-1] in '/-' and not texts[index][0].isdigit() and previous + piece > width:
            yield from joins(index + 1, joined + texts[index])  # broken inside a word or path
        if previous + 1 + piece > width:
            yield from joins(index + 1, joined + ' ' + texts[index])  # broken at a space

    return any(STATUS_FIELDS.fullmatch(joined) for joined in joins(1, texts[0]))


def _row_class(line: str, width: int | None) -> str:
    """A footer-area row as a fixed class: blank, rule, two-space indented text (no wider than the pane), wide,
    other indentation or unindented."""
    if line == '':
        return 'blank'
    if COMPOSER_RULE.match(line.strip()):
        return 'rule'  # a rule, at any indentation, is never a continuation
    if re.fullmatch(r'  \S.*', line):
        cells = _cells(line)
        if cells is None:
            return 'unmeasured'
        return 'indented-2' if width is not None and cells <= width else 'wide'
    return 'other-indent' if line.startswith(' ') else 'unindented'


def _footer_shape(screen) -> dict:
    """The rows between a resting composer's status row and its last row, as classes and bounded cell counts."""
    lines = [line.rstrip() for line in screen.text.rstrip().split('\n')]
    width = getattr(screen, 'frame_width', None)
    start = next((i for i in range(len(lines) - 1, -1, -1) if BOX_START.match(lines[i])), None)
    if start is None or start + 2 >= len(lines):
        return dict(width=width, status=None, count=None, rows=[])
    between = lines[start + 3:-1]
    return dict(width=width, status=_bounded_cells(lines[start + 2]), count=min(len(between), 99),
                rows=[dict(cls=_row_class(line, width), cells=_bounded_cells(line)) for line in between[:4]])


def _bounded_cells(line: str) -> int | str:
    """A row's display cells, bounded; 'unknown' where the width cannot be measured (0 is only the empty row)."""
    cells = _cells(line)
    return 'unknown' if cells is None else min(cells, 999)


def _background_177_steps(screen, lines: list[str]) -> tuple[tuple[tuple[str, int], ...] | None, str]:
    """The 0.177.1 rest reading and the first of its checks that failed, as a fixed label ('passed' when none did).

    The one implementation: CodexHarness._background_177 returns its reading, and the fixed qualification's
    diagnostics record its label, so the two cannot drift apart.
    """
    if not isinstance(screen, FramedScreen):
        return None, 'type'
    if lines[-1:] != ['  ← for agents · ? for shortcuts']:
        return None, 'footer'
    start = next((i for i in range(len(lines) - 1, -1, -1) if BOX_START.match(lines[i])), None)
    if start is None or start < 3 or lines[start] != '› ' + PLACEHOLDER:
        return None, 'placeholder'
    if start + 2 >= len(lines):
        return None, 'status'
    upper = start - 1
    if not COMPOSER_RULE.match(lines[upper]) or lines[start + 1] != lines[upper]:
        return None, 'rules'
    if not (STATUS_LINE.match(lines[start + 2]) or FAST_STATUS_LINE.match(lines[start + 2])):  # framed: fast is read
        return None, 'status'
    if lines[upper - 1] != '':
        return None, 'rest-gap'
    # Measured: the status row, then at most two two-space indented rows no wider than the frame, then the footer
    # last. One row at a short workspace path; two at the qualification's own disposable path. Those rows must be the
    # status line's own wrap (_status_wrapped): any other indented text, an activity line among it, holds.
    between = lines[start + 3:-1]
    if (len(between) > 2 or any(_row_class(line, screen.frame_width) != 'indented-2' for line in between)
            or between and not _status_wrapped([lines[start + 2], *between], screen.frame_width)):
        return None, 'continuation'
    if any('esc to interrupt' in line for line in lines):
        return None, 'activity'  # program activity, measured on rows the working pattern does not always match
    row = upper - 2
    counts = [at for at, line in enumerate(lines) if re.match(r'^\s*\d+\s+background\b', line)]
    if counts:
        if counts != [row]:
            return None, 'count-location'
        found = re.fullmatch(r'  ([1-9]\d*) background (terminals?) running · /ps to view · /stop to close', lines[row])
        if found is None or found[2] != ('terminal' if found[1] == '1' else 'terminals'):
            return None, 'count-form'  # any other count form holds: no label is guessed
        return (('terminal', int(found[1])),), 'passed'
    if lines[row] != '':
        return None, 'rest-row'  # only the measured blank rest row names nothing
    return (), 'passed'


def _background_178_steps(screen):
    """In both measured captures the live terminal occupied row 41 until process exit.

    Only three status rows were measured in the frame. Shorter framed statuses must start at row 46
    and leave only blanks below, or the hold remains. Counts, terminal text and activity always refuse
    a framed rest reading. A plain status ends at row 48 and leaves any padding above.
    """
    lines = [row.rstrip(' ') for row in screen.text.removesuffix('\n').split('\n')]
    if len(lines) != 50:
        return None, 'height'
    if not isinstance(screen, (_PlainCapture, _FramedCapture)) or screen.frame_width != 80:
        return None, 'width'
    if lines[44] != '› ' + PLACEHOLDER:
        return None, 'placeholder'
    if lines[49] != UNFRAMED_FOOTER:
        return None, 'footer'
    if any(COUNT_FRAGMENT.search(row) or 'background terminal' in row for row in lines):
        return None, 'count'
    if any('esc to interrupt' in row or ACTIVITY_ELAPSED.search(row) for row in lines):
        return None, 'activity'
    if any(lines[40:43]):
        return None, 'rest-gap'
    if isinstance(screen, _FramedCapture):
        rules = [i for i, row in enumerate(lines) if COMPOSER_RULE.fullmatch(row.strip())]
        if rules != [43, 45] or not lines[43] == lines[45] == '─' * screen.frame_width:
            return None, 'rules'
        if any(re.search(r'\bterminals?\b', row, re.IGNORECASE) for row in lines):
            return None, 'count'
        status = lines[46:49]
        while status and not status[-1]:
            status.pop()
    else:
        if lines[43] or lines[45]:
            return None, 'rest-gap'
        # Only the plain form permits padding before the status.
        start = next((i for i in range(46, 49) if lines[i]), 49)
        status = lines[start:49]
    if not status or not STATUS_LINE.match(status[0]):
        return None, 'status'
    if (any(_row_class(row, screen.frame_width) != 'indented-2' for row in status)
            or not _status_wrapped(status, screen.frame_width)):
        return None, 'continuation'
    if screen.queued or screen.unknown or screen.interruption or screen.starting or screen.fresh:
        return None, 'obstruction'
    return (), 'passed'


# 0.180.0's resting composer, measured once on the subscription as structure only, in the release rehearsal's live
# geometry: an 80-column pane with 50 rows, the program framed at the pane's width. Counting from zero, rows 37 to 41
# and 43 are blank, identical 80-cell rules stand on rows 44 and 46 around the placeholder on row 45. Below the frame
# stand three two-space indented rows: the composer's status on row 47 (77 cells), its one wrapped continuation on
# row 48 and a last row of 79 cells on row 49. Row 42 is the background row, in one of three measured forms.
BACKGROUND_180_VERSION = '0.180.0'
BACKGROUND_180_GEOMETRY = (80, 50)  # the Door's pane width and height, both as measured
BACKGROUND_180_ROW = 42
BACKGROUND_180_COUNTS = {  # the whole count row, as 0.177.1 draws it, measured for two and then one live terminal
    1: '  1 background terminal running · /ps to view · /stop to close',
    2: '  2 background terminals running · /ps to view · /stop to close',
}
INITIAL_180_CELLS = 19  # before the first input: an indented row of 19 cells that names no terminal
STATUS_180_CELLS = 77
LAST_180_CELLS = 79
# Row 48 is the status text's wrapped tail, so its length moves with what the status shows (11 cells before the first
# turn, 34 and 35 after one, as measured). It is read by its place and class: two spaces, then 1 to 78 cells.
CONTINUATION_180_CONTENT = (1, 78)


def _observed_class(line: str) -> str:
    """A row's class as the 0.180.0 observation classed it, in its order: the status forms (STATUS_LINE and the fast
    tier), the footer, activity and a terminal count each have a class of their own, so an indented row is one that is
    none of them."""
    if not line:
        return 'blank'
    if COMPOSER_RULE.fullmatch(line.strip()):
        return 'rule'
    if line == '› ' + PLACEHOLDER:
        return 'placeholder'
    if BOX_START.match(line):
        return 'box'
    if STATUS_LINE.match(line) or FAST_STATUS_LINE.match(line):
        return 'status'
    if line == UNFRAMED_FOOTER:
        return 'footer'
    if 'esc to interrupt' in line or ACTIVITY_ELAPSED.search(line):
        return 'activity'
    if COUNT_FRAGMENT.search(line) or 'background terminal' in line:
        return 'terminal'
    if line.startswith('• '):
        return 'bullet'
    if re.fullmatch(r'  \S.*', line):
        return 'indented-2'
    return 'other-indent' if line.startswith(' ') else 'unindented'


def _background_180_form(lines: list[str]) -> tuple[str | None, str]:
    """The measured 0.180.0 form of a 50-row capture's text ('initial', 'counted' or 'ended'), or None with the first
    check that failed. Text only: the screen's type, the pane and the launch are judged by the caller.

    Measured with no terminal before the first input, with two and then one live exec session after the turn ended,
    and after both had ended. Row 42 held an indented row of 19 cells that names no terminal ('initial'), the whole
    count row for two, then one ('counted'), and blank once both had ended ('ended'), a form of its own. Row 47 was 77
    cells and row 49 79 in all four. Row 48, the status's wrapped tail, is read by place and class alone, never as
    evidence of rest: that comes from the absence of activity and of any other terminal row. Any other row, width,
    count, class or geometry is no measured form.
    """
    if len(lines) != BACKGROUND_180_GEOMETRY[1]:
        return None, 'height'
    if lines[45] != '› ' + PLACEHOLDER:
        return None, 'placeholder'
    rules = [i for i, row in enumerate(lines) if COMPOSER_RULE.fullmatch(row.strip())]
    if rules != [44, 46] or not lines[44] == lines[46] == '─' * BACKGROUND_180_GEOMETRY[0]:
        return None, 'rules'
    if any(lines[37:42]) or lines[43]:
        return None, 'rest-gap'
    status, continuation, last = lines[47:50]
    found = _COMPOSER_STATUS.match(status)
    # The status as far as measured: the composer's own status row, no fast tier, classed indented and 77 cells.
    if not found or found.group(3) or _observed_class(status) != 'indented-2' or _cells(status) != STATUS_180_CELLS:
        return None, 'status'
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    least, most = CONTINUATION_180_CONTENT
    content = _cells(continuation[2:])  # None where a grapheme's width is not established: unknown, never a tail
    if (_observed_class(continuation) != 'indented-2' or _COMPOSER_STATUS.match(continuation)
            or continuation[2:].startswith('•') or content is None or not least <= content <= most):
        return None, 'continuation'  # an activity row never stands in the status area, marked or not
    # The program's queue preview, its items and its queue hint are never read as the status's tail. No reading shows
    # one there; each is refused by name rather than passing as an ordinary indented row.
    if (any(header in continuation for header in CODEX_PREVIEW) or continuation[2:].lstrip().startswith(CODEX_ITEM)
            or QUEUE_HINT.strip() in continuation):
        return None, 'continuation'
    if (_observed_class(last) != 'indented-2' or _COMPOSER_STATUS.match(last)
            or _cells(last) != LAST_180_CELLS):
        return None, 'last-row'
    # Every row, whatever class it would take first (a status, a box, a placeholder): no class masks the markers.
    if any('esc to interrupt' in row or ACTIVITY_ELAPSED.search(row) for row in lines):
        return None, 'activity'
    # Measured: no count fragment and no 'background terminal' anywhere else. The transcript's own words are free
    # text, the typed order's among them, so nothing more is asked of it.
    if any(COUNT_FRAGMENT.search(row) or 'background terminal' in row
           for at, row in enumerate(lines) if at != BACKGROUND_180_ROW):
        return None, 'count-location'
    row = lines[BACKGROUND_180_ROW]
    if row == '':
        form = 'ended'
    elif row in BACKGROUND_180_COUNTS.values():
        form = 'counted'
    elif _observed_class(row) == 'terminal':
        return None, 'count-form'  # never guessed: only the two measured counts are read
    elif _observed_class(row) == 'indented-2' and _cells(row) == INITIAL_180_CELLS:
        form = 'initial'
    else:
        return None, 'rest-row'
    return form, 'passed'


def _background_180_steps(screen):
    """The 0.180.0 rest reading, the first of its checks that failed as a fixed label ('passed' when none did), and
    the measured form it read (None when none).

    Both rest forms ('initial', 'ended') parse at rest without any launch and need only the door's own width witness
    (_FramedCapture). A count rests only through the door's launch-bound capture of this exact version, pane and
    form (codex_screen_forms.background_capture): the version-free parse leaves it unknown.
    """
    from .codex_screen_forms import BackgroundCapture
    lines = [row.rstrip(' ') for row in screen.text.removesuffix('\n').split('\n')]
    if len(lines) != BACKGROUND_180_GEOMETRY[1]:
        return None, 'height', None
    if not isinstance(screen, FramedScreen) or screen.frame_width != BACKGROUND_180_GEOMETRY[0]:
        return None, 'width', None
    form, label = _background_180_form(lines)
    if form is None:
        return None, label, None
    if form == 'counted':
        if not (type(screen) is BackgroundCapture and screen.version == BACKGROUND_180_VERSION):
            return None, 'launch', None
    elif type(screen) is not _FramedCapture:
        return None, 'width', None
    if screen.queued or screen.unknown or screen.interruption or screen.starting or screen.fresh:
        return None, 'obstruction', None
    if form == 'counted':
        count = next(n for n, text in BACKGROUND_180_COUNTS.items() if text == lines[BACKGROUND_180_ROW])
        return (('terminal', count),), 'passed', form
    return (), 'passed', form


def _starting(lines: list[str]) -> bool:
    """The observed initial header, logo and untouched placeholder, before a ready footer."""
    rows = [line.rstrip() for line in lines if line.strip()]
    if len(rows) < 21 or rows[0] != "  >_ OpenAI Codex (v0.166.0)" or not rows[1].startswith("     "):
        return False
    cwd = rows[1][5:]
    if not cwd.startswith(("/", "~/")):
        return False
    body = rows[2:]
    if body[0] == "  permissions: YOLO mode":
        body = body[1:]
    if tuple(line.strip() for line in body[:len(STARTUP_LOGO)]) != STARTUP_LOGO:
        return False
    tail = body[len(STARTUP_LOGO):]
    if not tail or tail[0] != "› " + PLACEHOLDER:
        return False
    return (tail[1:] == ["  ? for shortcuts"] or
            len(tail) == 3 and tail[2] == "  ? for shortcuts" and
            re.fullmatch(r"  \S+ default · " + re.escape(cwd), tail[1]) is not None)


DEFAULT_MODEL = "gpt-6-astra"
DEFAULT_EFFORT = "medium"
LOGIN_QUESTION = Interruption("login", r"Sign in with ChatGPT|Welcome to Codex|Log in", key=None)
APPROVAL_QUESTION = Interruption("approval prompt", r"Allow command\?|Approve\?|Yes, proceed", key=None)


CONFIG = """\
model = {model}
model_reasoning_effort = {effort}
approval_policy = "never"
sandbox_mode = "danger-full-access"
allow_login_shell = false
project_doc_max_bytes = 0
check_for_update_on_startup = false

[projects.{cwd}]
trust_level = "trusted"

[features]
memories = false
shell_snapshot = false

[tui]
notifications = false
"""
# features.memories: the program's own memory across conversations, off: a seat keeps nothing of its own
# between conversations, and what must survive is a post or a file of the ship's.
# allow_login_shell: off. The program's commands, and the shell snapshot it sources before each, would otherwise come
# from a login shell, which reads the startup files of HOME: the operator's own, since a seat inherits his HOME. Those
# brought the sudo helper, and a sudo() function that raises a password prompt on his screen, into every command.


def config_text(config: dict) -> str:
    """Write parsed configuration without losing unrelated TOML values or table scopes."""
    def quote(text: str) -> str:
        # JSON escapes the C0 controls; TOML also forbids literal DEL. Keep astral
        # characters literal: JSON's surrogate-pair escapes are invalid TOML scalars.
        return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")

    def key(name: str) -> str:
        return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else quote(name)

    def value(item: object) -> str:
        if isinstance(item, str):
            return quote(item)
        if isinstance(item, dict):
            return "{ " + ", ".join(f"{key(k)} = {value(v)}" for k, v in item.items()) + " }"
        if isinstance(item, list):
            return "[" + ", ".join(value(v) for v in item) + "]"
        if isinstance(item, (datetime, date, time)):
            return item.isoformat()
        return literal(item)

    def table(items: dict, path: tuple[str, ...] = ()) -> list[str]:
        lines = ["", "[" + ".".join(key(k) for k in path) + "]"] if path else []
        lines += [f"{key(k)} = {value(v)}" for k, v in items.items() if not isinstance(v, dict)]
        for name, item in items.items():
            if isinstance(item, dict):
                lines += table(item, (*path, name))
        return lines

    return "\n".join(table(config)) + "\n"


class CodexHarness(Harness):
    """Read Codex rollout JSONL and the terminal composer."""

    box_geometry_known = True  # box_columns below declares the established text area
    # 0.166.0: after paste, the composer shows the bottom rows. Its up-arrow
    # occupies the first visible row's one reserved right cell, outside the text.
    box_scroll = BoxScroll(mark='↑', anchor='bottom')

    def model_identity(self, value: str | None, *, version: str | None = None) -> str | None:
        # 0.166.0's footer displays the native id in title case (GPT-6-Astra).
        # Keep every character except case significant; the inherited record_model
        # reads turn_context.model through this same identity rule before screen fallback.
        value = super().model_identity(value, version=version)
        return value.casefold() if value is not None else None

    def check_tool_evidence(self, record: Path) -> dict:
        from .check_evidence import json_tools, codex_tools
        return json_tools(record, codex_tools)

    compactions = staticmethod(compactions)

    human_tools = ('request_user_input', 'request_user_input_async')
    human_tool_policy = "Native synchronous and asynchronous request_user_input tools are disabled, including plan mode."

    reads_usage = background_usage = True
    refuses_planted_instructions = True  # OpenAI's safeguard refuses work on a reader's planted instructions
    usage_from_records = staticmethod(codex_usage.read)

    def headline_windows(self):
        return ((None, "5h"), (None, "7d"))

    efforts = EffortCapability()  # CLI vocabulary is not measured; 0.166.0's is in capabilities.effort_facts
    defaults = DefaultMetadata(model_default=True, model=SuggestedValue(DEFAULT_MODEL, "named"),
                               effort=SuggestedValue(DEFAULT_EFFORT, "named"))
    effort_selectors = ("model_reasoning_effort",)
    selection_templates = ("config.toml",)

    name = "codex"
    display_name = 'Codex'
    setup = SetupMetadata(key_env="OPENAI_API_KEY", fresh_after_compactions=2)
    native_provider = "openai"
    program = "codex"
    sign_in_command = ("codex", "login")
    sign_in_note = ("Current docs place file-backed sign-in under CODEX_HOME (the directory must already exist), "
                    "but keyring/auto can use OS storage. Native storage selection is unknown; ask the person "
                    "how to sign in to the declared file-backed directory. No home-specific command is established here.")
    sign_in_sources = ("https://learn.chatgpt.com/docs/auth?surface=cli",
                       "https://learn.chatgpt.com/docs/config-file/environment-variables")
    credential_file = "auth.json"
    home_variable = "CODEX_HOME"
    keys = Keys(submit="Enter", send_now=None, interrupt="Escape")

    def freshness(self, path: Path) -> tuple[float, float] | None:
        try:
            tokens = json.loads(path.read_text()).get("tokens")
            if isinstance(tokens, dict) and tokens.get("refresh_token"):
                return (0.0, path.stat().st_mtime)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return None

    def build_home(self, home: Path, seat: SeatSpec, pool: Pool, ship_home: Path | None) -> Credential | None:
        self.check_defaults(seat, ship_home)
        seat_files.make_folder(home)  # never through a link its jail planted
        runtime = home.parents[2]  # runtime/seats/<seat>/home
        cwd = seat.cwd or runtime.parent
        defaults = tomllib.loads(CONFIG.format(model=literal(seat.model or DEFAULT_MODEL),
                                               effort=literal(seat.effort or DEFAULT_EFFORT), cwd=literal(str(cwd))))
        if seat.model_mode == "program-default":
            defaults.pop("model")
        if seat.effort_mode == "program-default":
            defaults.pop("model_reasoning_effort")
        config = ship_template(ship_home, "config.toml")
        for key, value in defaults.items():
            if isinstance(value, dict):
                config[key] = {**value, **config.get(key, {})}
            else:
                config.setdefault(key, value)
        config.update(copy.deepcopy(seat.settings))
        # Full access, and no login shell, are required policy, including when a template selects a profile.
        for scope in [config, *config.get("profiles", {}).values()]:
            scope["sandbox_mode"] = "danger-full-access"  # law: can-post
            scope["approval_policy"] = "never"
            scope["allow_login_shell"] = False  # no command reads the operator's login startup files
            features = scope.setdefault("features", {})
            features["shell_snapshot"] = False  # and no snapshot of a login shell is kept
            # The native compressor replaces cold JSONL files with .jsonl.zst, which this reader cannot use.
            features["local_thread_store_compression"] = False
            scope.pop("sandbox_workspace_write", None)
            if not seat.human_session:
                scope.setdefault('tools', {})['experimental_request_user_input'] = {'enabled': False}
        durable.replace_file(home / "config.toml", config_text(config))
        return credential(pool, home / self.credential_file, "OPENAI_API_KEY")

    def launch(self, seat: SeatSpec, pool: Pool, home: Path, brief: Path, resume: str | None, first: str | None) -> Launch:
        argv = [self.program, "--no-daemon", "-c", f"developer_instructions={json.dumps(brief.read_text())}",
                "-c", "features.local_thread_store_compression=false"]
        if not seat.human_session:
            argv += ['-c', 'tools.experimental_request_user_input.enabled=false']
        if seat.model:
            argv += ["-m", seat.model]
        if seat.effort:
            argv += ["-c", f"model_reasoning_effort={json.dumps(seat.effort)}"]
        if resume:
            argv += ["resume", resume]
        if first:
            argv.append(first)
        env = {self.home_variable: str(home), **key_environment(pool, "OPENAI_API_KEY")}
        return Launch(tuple(argv), env)

    inputs = staticmethod(inputs)
    records = staticmethod(records)
    first_timestamp = staticmethod(first_timestamp)
    session_id = staticmethod(session_id)
    reader = staticmethod(read)

    @classmethod
    def read(cls, record):
        # A presentation's ordinary file fingerprint excludes launch and reader changes.
        if _large(resolve(Path(record))):
            return cls.reader(record)
        return super().read(record)

    @staticmethod
    def stream_alarm(name, record):
        """Metadata only, including when the watch must not read this conversation."""
        started = time_ns()
        source = resolve(record)
        info = record_file._named_stat(source)
        if info is None or info.st_size <= record_file.LINES_BOUND:
            return None
        stamp = json_record._stamp(info)
        binding = _binding(record, source)
        detail = 'stream verification pending'
        with _cache_lock:
            entry = _checkpoints.get(record)
        if entry and entry.binding == binding and entry.stamp == stamp:
            if entry.current(started, time_ns(), getattr(_service, 'scans', None)):
                detail = entry.reason or ('streamed' if entry.reading else 'incomplete final row or missing header')
            elif entry.reason:
                detail = f'last scan: {entry.reason}'
            elif entry.reading:
                return f'{name}: record {info.st_size / record_file.MiB:.1f} MiB, last scan streamed. Start it fresh at a natural break.'
        size = info.st_size / record_file.MiB
        if detail == 'streamed':
            return f'{name}: record {size:.1f} MiB, streamed. Start it fresh at a natural break.'
        return f'{name}: record {size:.1f} MiB, reading unknown ({detail})'

    def screen_at_width(self, text: str, width: int) -> Screen:
        """The ordinary reading, held where it read a composer frame whose rules are not the captured pane's width.

        Only the door's admission reading has the pane's width; the capture joins soft wraps, so the frame's own
        rows cannot witness it. A matched frame of any other width is an unknown layout, its model name as shown.
        """
        screen = self.screen(text)
        if isinstance(screen, FramedScreen) and screen.frame_width != width:
            return Screen(text, box=None, unknown=FRAME_UNMATCHED,
                          shows={**screen.shows, "model": screen.shown_model})
        # Preserve the door's width witness separately from the rule length visible to screen(text).
        if (screen.box == '' and screen.working is False and type(width) is int
                and width == 80 and text.removesuffix('\n').count('\n') == 49):
            if type(screen) is FramedScreen:
                return _FramedCapture(**vars(screen))
            if type(screen) is Screen:
                return _PlainCapture(**vars(screen), frame_width=width)
        return screen

    def screen(self, text: str) -> Screen:
        """The box is the last ``› `` block above the status line, blank lines inside it and all (``» `` at ultra).

        A status row with the measured fast tier is read only through a matched 0.177.1 frame, or in the measured
        unframed form (_unframed_fast); anywhere else the screen is read exactly as it would be without that row's tier
        being known."""
        read, tiered = self._screen(text, fast=True)
        if tiered and not isinstance(read, FramedScreen) and not _unframed_fast(text):
            return self._screen(text, fast=False)[0]
        return read

    def _screen(self, text: str, *, fast: bool) -> tuple[Screen, bool]:
        """The screen, and whether its status row was read by the fast tier."""
        lines = text.rstrip("\n").split("\n")
        shows = {}
        tiered = False
        box = None
        start_at = None  # the composer's first row, where one was found
        frame = None  # (rule width, model name as shown) of a matched composer frame
        # Search upward once per glyph, even if several rows look like display names without a frame.
        arrows = {}
        for status_at in range(len(lines) - 1, -1, -1):
            status = _COMPOSER_STATUS.match(lines[status_at])
            if not status or (status.group(3) and not fast):
                continue
            model, effort, tier = status.groups()
            box_start = ULTRA_BOX_START if effort == "ultra" else BOX_START
            first = arrows.get(box_start, status_at)
            if first is not None and first >= status_at:
                first = next((i for i in range(status_at - 1, -1, -1) if box_start.match(lines[i])), None)
                arrows[box_start] = first
            end_at, lone = _framed_end(lines, first, status_at) if first is not None else (status_at, False)
            if " " in model and (end_at is None or end_at == status_at):
                continue  # outside a matched frame this row was never a status, including on the Fast pass
            start_at = first
            tiered = tier is not None
            shows = {"model": model, "effort": effort}
            if start_at is not None:
                if end_at is None:  # two rules that do not match: never read as a box
                    return Screen(text, box=None, unknown=FRAME_UNMATCHED, shows=shows), tiered
                if end_at < status_at:
                    frame = (len(lines[end_at].rstrip(" ")), shows["model"])
                    shows["model"] = SCREEN_MODEL_NAMES.get(shows["model"], shows["model"])
                    # and its tier: the measured fast word, or none, which is the standard tier (measured live)
                    shows["service_tier"] = "fast" if tiered else "standard"
                body = [box_start.match(lines[start_at]).group(1)] + [l[2:] if l.startswith("  ") else l for l in lines[start_at + 1:end_at]]
                body = trimmed(body)
                box = "" if len(body) == 1 and body[0].rstrip(" ") == PLACEHOLDER else "\n".join(body)
                if lone and not box.strip():  # a lone rule beside what would read empty: a possible partial frame
                    return Screen(text, box=None, unknown=FRAME_UNMATCHED, shows=shows), tiered
            break
        else:
            if _starting(lines):
                return Screen(text, box=None, starting=True), False
        # With a composer, its rows above say it (_composer_activity: placed, absent, or unplaced and so unknown);
        # without one the screen's box is unread and the reading is as before.
        working = _composer_activity(lines, start_at) if start_at is not None else bool(WORKING.search(text))
        if working == COUNT_ONLY:
            # A count with no activity rests only as the full measured rest form, its live terminal hold kept by
            # background(): the framed 0.177.1 form or the 0.166.0 one. Anything else is unknown, never rest.
            rows = [line.rstrip() for line in text.rstrip().split("\n")]
            if frame is not None:
                provisional = FramedScreen(text, box=box, working=False, shows=shows, frame_width=frame[0],
                                           shown_model=frame[1])
                counted = _background_177_steps(provisional, rows)[0] if box == "" else None
            else:
                counted = _background_166(rows) if box == "" else None
            working = False if counted else None  # the sole count, read and counted by its measured form, or unknown
        read = dict(box=box, working=working, interruption=self.recognize(text) if box is None else None,
                    shows=shows, echoes=self.echoes(lines) if working else ())
        if frame is not None:
            return FramedScreen(text, **read, frame_width=frame[0], shown_model=frame[1]), tiered
        return Screen(text, **read), tiered

    background_rest_versions = frozenset({'0.166.0', '0.177.1', '0.178.0', '0.180.0'})
    background_versions = background_rest_versions | {'0.172.0'}

    def background(self, screen: Screen, version: str | None) -> tuple[tuple[str, int], ...] | None:
        """0.166.0 names live terminals above the resting composer, not in the transcript.

        Measured with zero, one and two live exec sessions, and after both ended. The
        count disappears on process exit before the handles are drained. No terminal
        is a shell proved to be this seat's own inbox watch: even one stays work.
        """
        if version not in self.background_versions or screen.box != '' or screen.working is not False:
            return None
        if version == '0.178.0':
            return _background_178_steps(screen)[0]
        if version == '0.180.0':
            return _background_180_steps(screen)[0]
        lines = [line.rstrip() for line in screen.text.rstrip().split('\n')]
        if version == '0.172.0':
            return self._background_172(lines)
        if version == '0.177.1':
            return self._background_177(screen, lines)
        return _background_166(lines)

    @staticmethod
    def footer_shape(screen: Screen) -> dict:
        """The footer-area shape the wrapped status readings judge, for diagnostics: classes and counts, no text."""
        return _footer_shape(screen)

    def background_failure(self, screen: Screen | None, version: str | None) -> str:
        """Why background() read nothing, as a fixed label, through its own gates and steps; 'passed' if it did."""
        if version not in self.background_versions:
            return 'version'
        if screen is None:
            return 'no-screen'
        if screen.box != '':
            return 'box'
        if screen.working is not False:
            return 'activity'
        if version == '0.178.0':
            return _background_178_steps(screen)[1]
        if version == '0.180.0':
            return _background_180_steps(screen)[1]
        if version == '0.177.1':
            return _background_177_steps(screen, [line.rstrip() for line in screen.text.rstrip().split('\n')])[1]
        return 'passed' if self.background(screen, version) is not None else 'form'

    @staticmethod
    def _background_177(screen: Screen, lines: list[str]) -> tuple[tuple[str, int], ...] | None:
        """0.177.1's framed composer at rest names live terminals two rows above its upper rule.

        Measured on the subscription: the whole count row stands above one blank row and the matched frame while a
        terminal runs, and that row is blank again once it ends; the footer is last. Only the exact count row, or the
        exact blank row, in that place is read. Any other row there, a count elsewhere, or a row carrying the
        program's 'esc to interrupt' activity marker is no measured rest form. A status title that says background
        is not activity.
        """
        return _background_177_steps(screen, lines)[0]

    @staticmethod
    def _background_172(lines: list[str]) -> tuple[tuple[str, int], ...] | None:
        """The empty native footer, with a one- or two-line model and directory status."""
        if lines[-1:] != ['  ← for agents · ? for shortcuts']:
            return None
        if any(re.match(r'^\s*\d+\s+background\b', line) for line in lines):
            return None
        for status_rows in (1, 2):
            status = len(lines) - 1 - status_rows
            if status < 4 or lines[status - 4:status] != ['', '', '› ' + PLACEHOLDER, '']:
                continue
            if not re.fullmatch(r'  \S+ (?:low|medium|high|xhigh|max) · (?:/|~/)\S.*', lines[status]):
                continue
            if status_rows == 2 and not re.fullmatch(r'  \S.*', lines[status + 1]):
                continue
            if status > 4 and 'background' in lines[status - 5].casefold():
                return None
            return ()
        return None

    @staticmethod
    def echoes(lines: list[str]) -> tuple[str, ...]:
        """The inputs shown above ``• Working``: the turn's own prompt, and anything queued behind it."""
        found: list[list[str]] = []
        block: list[str] | None = None
        for line in lines:
            if WORKING.search(line):
                break
            start = BOX_START.match(line)
            if start:
                block = [start.group(1)]
                found.append(block)
            elif block is not None and (line.startswith("  ") or not line.strip()):
                block.append(line[2:] if line.startswith("  ") else "")
            else:
                block = None
        return tuple("\n".join(b).strip("\n") for b in found)

    def human_wake_box_margin(self, pane_width: int) -> int:
        return 3  # ordinary prefix plus measured right inset/cursor reserve

    def box_columns(self, pane_width: int) -> int:
        # 0.166.0 ordinary composer: LIVE_PREFIX_COLS=2, right inset=1.
        return pane_width - 3

    def box(self, text: str) -> Box:
        """A long paste folds to ``[Pasted Content N chars]``, N its whole length (0.166.0); a short one shows whole."""
        return EditorBox(text, folded=rf"\[Pasted Content {len(text)} chars\]", textwrap_ascii=True)

    paste_clear_rules = (PasteClearRule('codex-0.166.0-logical-line-clear', '0.166.0', ('C-a','C-k','BSpace')),)

    def paste_clear_keys(self,text,screen,columns,version,cursor):
        from .types import _cells
        rule=self.paste_clear_rule(version)
        if (rule is None or not text or text.endswith(' ')
                or not self.box(text).matches(screen.box,columns) or (screen.box or '').startswith('[Pasted')
                or any(_cells(line) is None for line in text.split('\n'))):
            return None
        content=text.rstrip('\n');trailing=len(text)-len(content)
        last=content.split('\n')[-1];width=_cells(last)
        if not last or width>=columns:
            return None  # end-of-line cursor wrapping is not a clear-path proof
        rows=screen.text.split('\n')
        status=next((i for i in range(len(rows)-1,-1,-1) if STATUS_LINE.match(rows[i])),None)
        if status is None:return None
        row=next((i for i in range(status-1,-1,-1) if rows[i].strip(' ')),None)
        expected=(2,row+trailing) if row is not None and trailing else (width+2,row)
        if row is None or rows[row][2:].rstrip(' ')!=last or cursor!=expected or cursor[1]>=status:
            return None
        # Native 0.166.0, measured unsubmitted with cursor at the paste's end:
        # kill the current logical line, then its preceding separator, once per line.
        return rule.keys(len(text.split('\n')))

    def controls(self) -> tuple[Control, ...]:
        # 0.177.1's own inline form of /model (model_command.rs, measured live on 12 December): each part is checked
        # against the model catalog before anything is applied, a bad one draws an error row and sends nothing, and
        # the change is for the session only. Only that measured version is ever sent one (session_command).
        return (
            Control("model", launch="-m <value>", session="/model {value}", confirmed_by="screen"),
            Control("effort", launch="-c model_reasoning_effort=<value>", session="/model --reasoning={value}",
                    confirmed_by="screen"),
            Control("service_tier", launch="settings.service_tier", session="/model --speed={value}",
                    confirmed_by="screen"),
        )

    live_control_versions = frozenset({'0.177.1'})
    decisive_controls = True  # a control is typed only where the screen shows its current value whole

    def session_command(self, control: Control, value: str, version: str | None) -> str | None:
        """The measured in-session command for VALUE on VERSION, or None: no other version, and no value outside the
        control's declared choices, is ever typed (the bare /fast toggle, and anything after it, never)."""
        if version not in self.live_control_versions or control.session is None or self.control_value_error(
                control, value) is not None:
            return None
        return control.command(value)

    def written_value_error(self, control: Control, value: str) -> str | None:
        """A model and the tier are checked before they are written; an effort keeps the launch's own validation
        (0.166.0's vocabulary, none to persistent, and any other name as a custom effort), so CONTROL_EFFORTS bounds
        only what a live command carries."""
        if control.name in ('model', 'service_tier'):
            return self.control_value_error(control, value)
        return None

    def control_value_error(self, control: Control, value: str) -> str | None:
        """Why VALUE is not one of CONTROL's declared live choices on 0.177.1; None when it is. Checked before it is
        ever interpolated into a command."""
        if control.name == 'service_tier':
            return None if value in SERVICE_TIERS else f"service_tier is one of {', '.join(SERVICE_TIERS)}"
        if control.name == 'effort':
            return None if value in CONTROL_EFFORTS else f"effort is one of {', '.join(CONTROL_EFFORTS)}"
        if control.name == 'model':
            return (None if MODEL_SLUG.fullmatch(value) and self.model_identity(value) is not None
                    else 'a model is named by its catalog slug')
        return 'no such control'

    def declared_setting(self, key: str, value: str):
        """The ship file's form of a program setting qd set writes: standard is the key's absence, which a fresh launch
        was measured to start at the default tier; fast is written as fast."""
        from ..ship import REMOVED, ShipError

        if key != 'service_tier':
            return None
        if value not in SERVICE_TIERS:
            raise ShipError(f"service_tier is one of {', '.join(SERVICE_TIERS)}")
        return REMOVED if value == 'standard' else value

    def confirms(self, control: Control, value: str, screen: Screen, state) -> bool | None:
        """The status row of a matched 0.177.1 composer frame alone decides: its model, its effort and whether it
        carries the fast tier. Anything else, an unframed, cut or stale screen included, is unknown (None)."""
        if control.name not in ('model', 'effort', 'service_tier'):
            return super().confirms(control, value, screen, state)
        if not isinstance(screen, FramedScreen) or screen.unknown or screen.box is None:
            return None
        shown = screen.shows.get(control.name)
        if shown is None:
            return None
        if control.name == 'model':
            # One identity on both sides: case alone is folded, every other character counts (gpt-6.3-astra is never
            # gpt-63-astra), and the row's display name was mapped only by SCREEN_MODEL_NAMES.
            shown_identity, wanted = self.model_identity(shown), self.model_identity(value)
            if shown_identity is None or wanted is None:
                return None
            return shown_identity == wanted
        return shown == value

    def interruptions(self) -> tuple[Interruption, ...]:
        return (
            Interruption("model picker", r"Select Model and Effort", key="Escape"),
            Interruption("daybreak notice", r"Daybreak", key="Escape"),
            LOGIN_QUESTION,
            APPROVAL_QUESTION,
        )

    def check_account_questions(self) -> tuple[tuple[Interruption, str], ...]:
        return ((LOGIN_QUESTION, 'account-login'), (APPROVAL_QUESTION, 'account-permission'))
