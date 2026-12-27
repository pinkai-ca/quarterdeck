"""Immutable message identity, JSON and delivered envelopes shared with attribution.

Store listing, publication and transport live in post; this module only interprets
message values and their exact typed forms.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Collection

KINDS = ("order", "report", "question", "answer", "ack")
REPLY_VERB = {"order": "report", "question": "answer"}


def timer_unit(name: str) -> bool:
    """A unit name or its stem, retained as a label. No unit lookup."""
    return (isinstance(name, str) and 0 < len(name) <= 255 and name not in ('.', '..')
            and re.fullmatch(r'(?:[A-Za-z0-9_.@:-]|\\x[0-9a-fA-F]{2})+', name) is not None)


def short_of(message_id: str) -> str:
    """``ord-7f3a`` for ``ord-20261106-2101-desk-7f3a``: the kind and the hash."""
    return f"{message_id[:3]}-{message_id.rsplit('-', 1)[1]}"


@dataclass(frozen=True)
class Message:
    id: str
    kind: str
    sender: str
    to: str
    at: datetime
    body: str
    re: str | None = None
    subject: str | None = None
    due: str | None = None
    speed: str | None = None
    # A local display and delivery hint, outside immutable message identity.
    timer: str | None = field(default=None, compare=False, metadata={"omit_if_none": True})

    @property
    def short(self) -> str:
        """``ord-7f3a``: the kind and the hash, enough to name a message in a pane."""
        return short_of(self.id)

    @property
    def obligation(self) -> bool:
        return self.kind in REPLY_VERB

    def to_json(self) -> str:
        data = asdict(self)
        del data["timer"]  # both marked and unmarked posts use the original wire format
        data["from"] = data.pop("sender")
        data["at"] = self.at.isoformat()
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "Message":
        data = json.loads(text)
        data["sender"] = data.pop("from")
        data["at"] = datetime.fromisoformat(data["at"])
        if 'timer' in data:
            raise ValueError('a timer label is not part of a message')
        return cls(**data)


SECOND = "qd > second delivery of {id}; you may have it already: act on it once"


def line_ends(text: str) -> str:
    """The text with each line's end spaces taken off, as the door types it.

    No program's box can show whether a line ends in a space: a composer that paints its padding (two adapters'
    composers do, measured) shows spaces past every line, and the door's box comparison refuses a payload whose
    line ends in one rather than guess (harness.types._box_matches). Typed without them, such a message is
    confirmed like any other; the stored file keeps them, and qd thread prints it whole."""
    return '\n'.join(line.rstrip(' ') for line in text.split('\n'))


def typed(messages: list[Message], *, second: Collection[str] = (), whole: bool = False) -> str:
    """Messages under their envelopes; whole preserves the exact thread body.

    A second delivery keeps its explicit line before the unchanged envelope. Ordinary delivery types the body
    without its end spaces, and each line without its own (``line_ends``); thread reading can request the whole body.
    """
    return _typed(messages, second=second, whole=whole)


def _typed(messages: list[Message], *, second: Collection[str] = (), whole: bool = False,
           legacy: bool = False, ends: bool = True) -> str:
    parts = []
    for message in messages:
        header = f"qd > {message.kind} from {message.sender} · {message.short}"
        if message.re:
            header += f" · re {short_of(message.re)}"
        if message.subject:
            header += f" · {message.subject}"
        if message.timer:
            header += f" · timer {message.timer}"
        if message.due:
            header += f" · due {message.due}"
        footer = ""
        if legacy:
            footer = f"\nqd > inbox: post/inbox/{message.to}.md"
        if message.obligation:
            footer = f"\nqd > reply: qd post {REPLY_VERB[message.kind]} --re {message.short}"
            if legacy:
                footer += f" · inbox: post/inbox/{message.to}.md"
        again = SECOND.format(id=message.id) + "\n" if message.id in second else ""
        body = message.body if whole else message.body.rstrip()
        part = f"{again}{header}\n{body}{footer}"
        parts.append(line_ends(part) if ends and not whole else part)
    return "\n".join(parts) + "\n"


def delivered_forms(message: Message) -> tuple[str, ...]:
    """Current first/second deliveries; then the same as typed before their line ends were taken off, for a delivery
    typed before that; then their legacy inbox-footer forms, for old receipts."""
    forms = (typed([message]), typed([message], second=(message.id,)),
             _typed([message], ends=False), _typed([message], second=(message.id,), ends=False),
             _typed([message], legacy=True, ends=False), _typed([message], second=(message.id,), legacy=True, ends=False))
    if message.timer is not None:
        # A surviving older watch or a rolled-back service prints the original header.
        forms += delivered_forms(replace(message, timer=None))
    return tuple(dict.fromkeys(forms))
