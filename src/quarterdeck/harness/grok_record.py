"""The native Grok ACP update stream, read through the shared JSON-lines walk."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from .json_record import JsonLinesReader, RecordError, entries, input_reader, object_lines, records_matching, when
from .types import Input, Inputs, Tokens, ToolCall, Turn

METHODS = ("session/update", "_x.ai/session/update")
USD_TICKS = 10**10


def timestamp(value) -> datetime | None:
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value, timezone.utc) if math.isfinite(value) else None
        except (OverflowError, OSError, ValueError):
            return None
    return when(value)


def update(row: dict) -> dict | None:
    if row.get("method") not in METHODS:
        return None
    params = row.get("params")
    value = params.get("update") if isinstance(params, dict) else None
    return value if isinstance(value, dict) else None


def records(home: Path) -> list[Path]:
    return records_matching(home, "sessions/*/*/updates.jsonl")


def first_timestamp(record: Path) -> datetime | None:
    """Join-only creation time: every native row must agree with the UUIDv7 folder."""
    try:
        identity = UUID(record.parent.name)
        if identity.version != 7:
            return None
        created = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=identity.int >> 80)
    except (ValueError, OverflowError):
        return None
    skipped = []
    rows = object_lines(record, lambda *reason: skipped.append(reason))
    if skipped or not rows:
        return None
    for _, row in rows:
        if update(row) is None or row["params"].get("sessionId") != record.parent.name:
            return None
    return created


def session_id(record: Path) -> str | None:
    for row in entries(record):
        if update(row) is not None:
            value = row["params"].get("sessionId")
            if isinstance(value, str) and value:
                return value
    return None


def text_content(value: object) -> str | None:
    if isinstance(value, dict) and value.get("type") == "text" and isinstance(value.get("text"), str):
        return value["text"]
    return None


@input_reader(lambda row: (update(row) or {}).get("sessionUpdate") == "user_message_chunk")
def inputs(record: Path) -> Inputs:
    result = Inputs()
    rows = object_lines(record, result.skip)
    if rows and not any(update(row) is not None for _, row in rows):
        raise RecordError("no Grok updates in this record: another program's file")
    for number, row in rows:
        event = update(row)
        if event is None or event.get("sessionUpdate") != "user_message_chunk":
            continue
        text, at = text_content(event.get("content")), timestamp(row.get("timestamp"))
        if text is None or at is None:
            result.skip(number, "user_message_chunk", "text or timestamp unreadable")
        else:
            result.append(Input(text, at))
    return result


def usage_tokens(usage: object) -> Tokens:
    fields = ("cachedReadTokens", "inputTokens", "cacheCreationTokens", "outputTokens")
    if not isinstance(usage, dict) or not all(field in usage for field in fields):
        return Tokens.unknown()
    measured = Tokens.from_usage(usage, fields)
    if not measured.complete or measured.read_cached > measured.read_uncached:
        return Tokens.unknown()
    if measured.cache_written:
        return Tokens.unknown()  # nonzero creation's relationship to inputTokens is unmeasured
    return replace(measured, read_uncached=measured.read_uncached - measured.read_cached)


def cost_complete(usage: object) -> bool:
    return (isinstance(usage, dict) and usage.get("costIsPartial", False) is False
            and usage.get("usageIsIncomplete", False) is False)


def positive_ticks(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def completion_ticks(row: dict, event: dict, at: datetime | None) -> int | None:
    """A durable ACP PromptUsage total. False completeness flags are omitted on the wire."""
    if (row.get("method") != "_x.ai/session/update" or at is None
            or event.get("stop_reason") != "end_turn" or event.get("error_kind") is not None):
        return None
    usage = event.get("usage")
    if not cost_complete(usage):
        return None
    ticks = usage.get("costUsdTicks")
    if not positive_ticks(ticks):
        return None  # zero can stand for an unreported cost
    models = usage.get("modelUsage", {})
    if not isinstance(models, dict) or not all(cost_complete(model) for model in models.values()):
        return None
    # Older rows can omit every model cost. If the breakdown does state costs,
    # require it to account for the total. It cannot substitute for the total.
    stated = [model["costUsdTicks"] for model in models.values() if "costUsdTicks" in model]
    if stated and (len(stated) != len(models) or not all(map(positive_ticks, stated)) or sum(stated) != ticks):
        return None
    return ticks


def usage_model(usage: object) -> str | None:
    models = usage.get("modelUsage") if isinstance(usage, dict) else None
    if isinstance(models, dict) and len(models) == 1:
        model, value = next(iter(models.items()))
        if isinstance(model, str) and model and isinstance(value, dict):
            return model
    return None  # mixed or absent model evidence is not the previous turn's model


@dataclass
class Call:
    started: datetime | None
    result: ToolCall
    finished: bool = False
    turn: int | None = None
    slot: int = 0


class Reader(JsonLinesReader):
    label = "Grok"

    @classmethod
    def identifies(cls, row: dict) -> bool:
        return update(row) is not None

    def __init__(self, record: Path, snapshot=None):
        self.execution_seen = False
        self.calls: dict[str, Call] = {}
        self.completed_prompts: dict[str, tuple[int, int | None]] = {}
        super().__init__(record, snapshot)

    def start_turn(self, turn: dict) -> None:
        super().start_turn({**turn, "calls": []})

    def ensure_turn(self):
        """Keep ended native work even when its initiating input was unavailable."""
        self.execution_seen = True
        if self.open is None:
            self.start_turn(dict(input="", started=None, reply="", tools=[]))

    def take(self, row: dict) -> None:
        event, at = update(row), timestamp(row.get("timestamp"))
        if event is None:
            self.tools_known = False
            return
        kind = event.get("sessionUpdate")
        if kind == "user_message_chunk":
            text = text_content(event.get("content"))
            if text is None:
                self.tools_known = False
                return
            if self.open is not None:
                self.end(None)  # retained accounting, never an invented completion
            self.last_input, self.last_input_at = text, at
            metadata = event.get('_meta')
            model = metadata.get('modelId') if isinstance(metadata, dict) else None
            self.model = model if isinstance(model, str) and model.strip() else None
            self.start_turn(dict(input=text, started=at, reply="", tools=[]))
            self.execution_seen = True
        elif kind == "agent_message_chunk":
            text = text_content(event.get("content"))
            if text is not None:
                self.ensure_turn()
                self.open["reply"] += text
        elif kind == "agent_thought_chunk":
            self.ensure_turn()
        elif kind == "tool_call":
            call, name = event.get("toolCallId"), event.get("title")
            if not isinstance(call, str) or not call:
                self.tools_known = False
                return
            if not isinstance(name, str) or not name:
                name = "?"
                self.tools_known = False
            if call not in self.calls:
                self.ensure_turn()
                self.open_call(call, name, at)
                self.calls[call] = Call(at, ToolCall(name, None, None), slot=len(self.open["calls"]))
                self.open["calls"].append(call)
            elif self.calls[call].result.name != name:
                self.tools_known = False
            if event.get("status") in ("completed", "failed"):
                self.finish_call(call, at, event["status"] == "failed")
        elif kind == "tool_call_update":
            if event.get("status") in ("completed", "failed"):
                self.finish_call(event.get("toolCallId"), at, event["status"] == "failed")
        elif kind == "turn_completed":
            prompt = event.get("prompt_id")
            ticks = None
            if isinstance(prompt, str) and prompt:
                if prompt.strip():
                    ticks = completion_ticks(row, event, at)
                previous = self.completed_prompts.get(prompt)
                if previous is not None:
                    index, prior_ticks = previous
                    if prior_ticks is not None and prior_ticks != ticks:
                        self.completed_prompts[prompt] = index, None
                        self.revise_turn(index, recorded_cost=None)
                    return
                self.completed_prompts[prompt] = len(self.turns), ticks
            self.ensure_turn()
            self.end(at, event, ticks=ticks)
        elif kind == "retry_state":
            # A rate-limited retry names no window and no reset, and the program retries it: it does
            # not prove the subscription spent. The live weekly dialog and the meter are separate evidence.
            pass
        elif kind == "config_option_update":
            for option in event.get("configOptions", []):
                value = option.get("currentValue")
                if isinstance(value, str) and option.get("id") == "model":
                    self.model = value
                elif isinstance(value, str) and option.get("id") == "reasoning_effort":
                    self.effort = value
        elif kind not in ("plan", "available_commands_update", "session_info_update"):
            self.tools_known = False

    def finish_call(self, call, at, failed):
        item = self.calls.get(call) if isinstance(call, str) else None
        if item is None:
            self.tools_known = False
            return
        if item.finished:
            if item.result.failed != failed:
                self.tools_known = False
            return
        seconds = (at - item.started).total_seconds() if at and item.started else None
        item.result = ToolCall(item.result.name, seconds if seconds is not None and seconds >= 0 else None, failed)
        item.finished = True
        self.live_tools.pop(call, None)
        self.pending.pop(call, None)
        if item.turn is not None:
            previous = self.turns[item.turn]
            tools = list(previous.tools)
            tools[item.slot] = item.result
            self.revise_turn(item.turn, tools=tuple(tools))

    def revise_turn(self, index, **changes):
        revised = replace(self.turns[index], **changes)
        self.turns[index] = revised
        self.completed_turns = [revised if turn.index == index else turn for turn in self.completed_turns]

    def end(self, at, event=None, *, ticks=None):
        if self.open is None:
            return
        value = self.close_turn()
        event = event or {}
        calls = [self.calls[call] for call in value["calls"]]
        for item in calls:
            item.turn = len(self.turns)
        # Billing's modelUsage keys do not name the selected running model.
        model = usage_model(event.get("usage"))
        self.record_turn(Turn(
            len(self.turns), value["started"], at, value["input"], value["reply"], model,
            usage_tokens(event.get("usage")), tuple(item.result for item in calls), subagent_turns=None,
            timed=at is not None, recorded_cost=ticks / USD_TICKS if ticks is not None else None,
        ), at)

    def state(self):
        state = super().state()
        if self.open is None and self.live_tools:
            state = replace(state, pending_tools=None)  # ended root does not supply a missing tool result
        return replace(state, turn_open=self.open is not None if self.execution_seen else None)


# The three consecutive 1.0.77 updates while a tool is running. Paths are opaque
# strings. Neither a checkpoint nor the end of compaction ends a tool or a turn.
_COMPACT = (
    ('auto_compact_started', dict(context_window=int, percentage=int, tokens_used=int, reason=str)),
    ('compaction_checkpoint', dict(checkpoint_file=str, checkpoint_id=str, created_at=str,
                                   prompt_index_at_compaction=int, schema_version=int)),
    ('auto_compact_completed', dict(elapsed_ms=int, tokens_after=int, tokens_before=int, summary_preview=type(None))),
)


class LimitReader(Reader):
    """A separate incremental proof for a covered composer. Do not broaden ordinary idle or billing."""

    def __init__(self, record, snapshot=None):
        self.step = 0
        super().__init__(record, snapshot)

    @classmethod
    def read_snapshot(cls, record, snapshot):
        state, turns = super().read_snapshot(record, snapshot)
        if not snapshot.ends_newline or snapshot.line_count != len(snapshot.rows):
            state = replace(state, pending_tools=None)
        return state, turns

    def take(self, row):
        event = update(row) or {}
        kind = event.get('sessionUpdate')
        if not event or row['params'].get('sessionId') != self.record.parent.name:
            self.tools_known = False
        if self.step or kind == _COMPACT[0][0]:
            expected, fields = _COMPACT[self.step]
            if (kind == expected and self.open is not None and len(self.live_tools) == 1
                    and self.pending.keys() == self.live_tools.keys()
                    and event.keys() == fields.keys() | {'sessionUpdate'}
                    and all(type(event[name]) is typ for name, typ in fields.items())):
                self.step = (self.step + 1) % len(_COMPACT)
                return
            self.tools_known = False
            self.step = 0
        if kind in ('tool_call', 'tool_call_update'):
            call = event.get('toolCallId')
            item = self.calls.get(call) if isinstance(call, str) else None
            if (not isinstance(call, str) or not call.strip()
                    or kind == 'tool_call_update' and item is None
                    or item and 'title' in event and event['title'] != item.result.name
                    or item and item.finished and (kind == 'tool_call'
                                                   or event.get('status') not in ('completed', 'failed'))):
                self.tools_known = False
        if kind == 'agent_message_chunk' and text_content(event.get('content')) is None:
            self.tools_known = False
        if kind == 'turn_completed' and self.open is None:
            self.tools_known = False
        super().take(row)

    def state(self):
        state = super().state()
        if self.step:
            state = replace(state, pending_tools=None)
        if (not self.turns or any(not t.timed or t.started is None or t.ended is None
                                  or not t.input or t.ended < t.started for t in self.turns)):
            state = replace(state, queue_error='input or turn completion unproved')
        return state
