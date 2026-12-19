"""One matching rule for timestamped input evidence from an already owned record."""

from datetime import datetime
from math import floor
from pathlib import Path
from typing import Callable

from .harness import get
from .harness.base import Harness, Input


# A change to a seat's standing orders since it last read them is carried at the head of its next message, between
# these two lines (brief_change). The message itself is unchanged: every matcher reads an input past this head.
BRIEF_HEAD = 'qd > your standing orders changed since you last read them'
BRIEF_HEAD_END = 'qd > end of the change to your standing orders'


def without_brief_head(text: str) -> str:
    """The input past a standing-orders head at its start, or the input as it is. Between its first line and its
    end line the head holds diff lines (each begins with a space, '+', '-' or '@@') or indented summary lines, so no
    line of it can be the end line."""
    stripped = text.lstrip()
    if not stripped.startswith(BRIEF_HEAD):
        return text
    _, end, rest = stripped.partition('\n' + BRIEF_HEAD_END + '\n')
    return rest if end else text


def same_text(recorded: str, wanted: str) -> bool:
    """The native input boundary rule, shared by receipts and native identity projection."""
    return without_brief_head(recorded).strip() == without_brief_head(wanted).strip()


def recorded_forms(harness: Harness, record: Path, payload: str, since: datetime) -> tuple[str, ...]:
    """The payload as typed, and the one form the adapter measured its program to record it in, if any."""
    paste = getattr(harness, "recorded_paste", None)  # a bare reader declares no form, as with the resolution
    form = paste(payload, record, since) if paste is not None else payload
    return (payload,) if form == payload else (payload, form)


def ignored(harness: Harness, record: Path, payload: str, since: datetime) -> frozenset[str]:
    """The characters the adapter measured its program to drop from this payload as it records a paste."""
    drop = getattr(harness, "paste_ignored", None)  # a bare reader declares none
    return drop(payload, record, since) if drop is not None else frozenset()


def without(text: str, chars: frozenset[str]) -> str:
    return "".join(char for char in text if char not in chars) if chars else text


def same_input(recorded: str, forms: tuple[str, ...], ignoring: frozenset[str] = frozenset()) -> bool:
    """The recorded text is one of the forms, once the ignored characters are removed from both sides alike."""
    return any(same_text(without(recorded, ignoring), without(form, ignoring)) for form in forms)


def message_forms(harness: Harness | None, record: Path | None, text: str | tuple[str, ...],
                  since: datetime) -> tuple[tuple[str, ...], frozenset[str]]:
    """The one rule every matcher reads a message by: each text as typed with the form the adapter measured its
    program to record it in, and the characters it drops, ignored on both sides. Without a reader or a record,
    the texts as typed alone.
    """
    texts = (text,) if isinstance(text, str) else tuple(text)
    if harness is None or record is None:
        return texts, frozenset()
    forms = tuple(form for each in texts for form in recorded_forms(harness, record, each, since))
    return forms, frozenset().union(*(ignored(harness, record, each, since) for each in texts))


def read_forms(harness: Harness | None, record: Path | None, text: str | tuple[str, ...],
               since: datetime) -> tuple[tuple[str, ...], frozenset[str]]:
    """``message_forms`` for a matcher that names a message among others: a record it cannot read leaves the
    texts as typed, as before the forms were read."""
    try:
        return message_forms(harness, record, text, since)
    except (OSError, ValueError):
        return message_forms(None, None, text, since)


def matcher(harness: Harness, record: Path, text: str | tuple[str, ...], since: datetime) -> Callable[[Input], bool]:
    """Match ordinary forms and any adapter projection scoped to an individual input carrier."""
    forms, ignoring = message_forms(harness, record, text, since)
    project = getattr(harness, "expected_input", None)
    prepare = getattr(harness, "recorded_input_projection", None)
    projected = prepare(forms, record, since) if prepare is not None else None
    literal = getattr(harness, "exact_input_text", False)

    def matches(item: Input) -> bool:
        expected = tuple(value for form in forms
                         if (value := project(item, form) if project is not None else form) is not None)
        if literal:
            return (any(without(item.text, ignoring) == without(form, ignoring) for form in expected)
                    or projected is not None and item.text in projected(item))
        return (same_input(item.text, expected, ignoring)
                or projected is not None and same_input(item.text, projected(item)))

    return matches


def confirmed(reader: str | Harness, record: Path, text: str | tuple[str, ...], since: datetime) -> str | None:
    """Exact fresh acceptance, queueing or consumption; untimed history proves nothing.

    ``text`` may name several forms of one message, its first and second delivery: any of them is its receipt.
    """
    return receipt(reader, record, text, since)[0]


def receipt(reader: str | Harness, record: Path, text: str | tuple[str, ...], since: datetime):
    """confirmed's outcome, with the input evidence it was read from: one reading of the record, so that a caller
    can tell an absence the reader read whole from one it could not (the evidence's own diagnostics)."""
    harness = get(reader) if isinstance(reader, str) else reader
    resolution = getattr(harness, "record_time_resolution", 0.0)
    if resolution > 0:
        # Native precision affects only this comparison, never the saved attempt.
        since = datetime.fromtimestamp(floor(since.timestamp() / resolution) * resolution, since.tzinfo)
    queued = False
    inputs = harness.inputs(record)
    matches = matcher(harness, record, text, since)
    for item in inputs:
        if item.at is None or item.at < since or not matches(item):
            continue
        if item.kind == "accepted":
            return "delivered", inputs
        if item.kind == "consumed" and item.consumed_at is not None and item.consumed_at >= item.at:
            return "delivered", inputs
        if item.kind == "queued":
            queued = True
    return ("queued" if queued else None), inputs
