"""The facts of each reading of one Claude record, for a failed assertion: fixed words, counts and booleans only.

A test watches its own record (watch) and names each reading before it makes it (label). The wrappers go in through the
test's own monkeypatch and come out with it. Each observes only the call it wraps, for that record alone: it adds no
parse, no cache reset and no retry, returns what the call returned and raises what it raised. A fact not observed stays
None, never a default; 0 is a measured count. Every reading keeps its own facts, the first among them, so a later
reading, or a cold reading of another record, overwrites nothing. A report (report) names the first reading and the one
an assertion rests on: no row, identity, path, exception text, object or stamp, only the words of this module and the
names of the functions in the reader."""
import json
import re
import sys
from pathlib import Path

from quarterdeck.harness import claude, claude_record, json_record

KINDS = frozenset({'user', 'assistant', 'system', 'call-started', 'queue-operation'})
CAUGHT = frozenset({'TypeError', 'ValueError', 'AttributeError', 'KeyError'})
NAME = re.compile(r'[a-z_][a-z0-9_]{0,63}')
CLASS = re.compile(r'[A-Z][A-Za-z]{0,63}')
LABEL = re.compile(r'[a-z_]{1,32}(?: [0-9]{1,3})?')
DECODES = 8  # a reading decodes once or twice; more is shown as a count


def word(name, form=NAME):
    return name if isinstance(name, str) and form.fullmatch(name) else 'other'


def entry_kind(entry):
    """What a cached entry is, by the fields its maker sets: a projection, a whole reading kept with or without its
    text, or an ordinary record's."""
    if entry is None:
        return 'absent'
    if entry.claude_full:
        return 'whole-bytes' if entry.prefix_sha256 is not None else 'whole-text'
    return 'projected' if entry.raw_digest is not None else 'ordinary'


def reading(label):
    return dict(
        reading=label,
        entry_before=None, reader_before=None,  # the cached entry and its kept reader, before this reading
        decode=None, decode_base=None, decodes=0,  # the decoding routes run, and whether a whole one was given an entry
        entry_after=None, same_entry=None, certified=None, cost=None, parse_error=None,
        walk=None, carried_count=None, rows=None,  # a new or carried reader, its rows before the walk, the snapshot's
        lines_counted=None, lines_present=None,  # complete lines the snapshot counts, lines it numbers in all
        reader=None, rows_taken=0, take_errors=0, first_error=None,
        clears=0, state_clears=0, restores=0,  # tools_known: cleared, cleared for state() alone, restored
        state=None, later_states=0)


class FirstRead:
    def __init__(self, path):
        self.path = Path(path)
        self.readings = [reading('before')]  # anything observed before the first label is kept apart
        self.readers = []  # strong references, so no ordinal is ever another reader's
        self.cleared = {}  # reader ordinal: the first clear of its tools, and the reading it came in
        self.parsing = False

    @property
    def current(self):
        return self.readings[-1]

    def label(self, name):
        assert LABEL.fullmatch(name) and len(self.readings) < 64
        self.readings.append(reading(name))

    def ours(self, record):
        try:
            return record is not None and Path(record) == self.path
        except TypeError:
            return False

    def ordinal(self, reader):
        for index, known in enumerate(self.readers):
            if known is reader:
                return index
        self.readers.append(reader)
        return len(self.readers) - 1

    def decoded(self, route, cached=None, given=False):
        now = self.current
        now['decodes'] += 1
        if now['decode'] is None:
            now['decode'] = []
        if len(now['decode']) < DECODES:
            now['decode'].append(route)
        if given:
            now['decode_base'] = 'entry' if cached is not None else 'none'

    def report(self, name=None):
        """The first labelled reading and the named one (the latest where none is named), as JSON of fixed facts."""
        labelled = self.readings[1:]
        named = next((r for r in reversed(labelled) if r['reading'] == name), None) if name else (
            labelled[-1] if labelled else None)
        first = labelled[0] if labelled else None
        return json.dumps(dict(
            before=self.readings[0], first=first, named=None if named is first else named,
            readings=len(labelled), readers=len(self.readers),
            first_clear=[self.cleared.get(index) for index in range(min(len(self.readers), 4))]), sort_keys=True)


def watch(monkeypatch, path):
    """Observe every reading of PATH for the rest of the test. Install after the test's modes."""
    probe = FirstRead(path)
    parse, scan = claude_record._parse, claude_record._scan_layout
    parse_text, parse_bytes = json_record._parse_text, json_record._parse_bytes
    read_snapshot, state, take = claude._Reader.read_snapshot.__func__, claude._Reader.state, claude._Reader.take
    real_setattr = claude._Reader.__setattr__

    def observed_parse(record, *, bound=None):
        if not probe.ours(record) or probe.parsing:
            return parse(record, bound=bound)
        now, before = probe.current, json_record._snapshots.get(probe.path)
        now['entry_before'] = entry_kind(before)
        now['reader_before'] = None if before is None else claude._Reader in before.readers
        probe.parsing = True
        try:
            return parse(record, bound=bound)
        except Exception as error:
            now['parse_error'] = word(type(error).__name__, CLASS)
            raise
        finally:
            probe.parsing = False
            after = json_record._snapshots.get(probe.path)
            now['entry_after'] = entry_kind(after)
            now['same_entry'] = None if before is None or after is None else after is before
            now['certified'] = None if after is None else after.certified_at is not None
            now['cost'] = None if after is None else ('projected' if after.retained_cost is not None else 'ordinary')

    def observed_scan(descriptor, size, previous):
        if not probe.parsing:
            return scan(descriptor, size, previous)
        try:
            entry, reused = scan(descriptor, size, previous)
        except claude_record.CompatibilityRefusal:
            probe.decoded('scan-refused')
            raise
        probe.decoded('scan' if reused is None else 'scan-prefix')
        return entry, reused

    def observed_text(record, data, stamp, certified, cached):
        if probe.parsing and probe.ours(record):
            probe.decoded('whole-text', cached, True)
        return parse_text(record, data, stamp, certified, cached)

    def observed_bytes(source, record, data, stamp, certified, cached):
        if probe.parsing and probe.ours(record):
            probe.decoded('whole-bytes', cached, True)
        return parse_bytes(source, record, data, stamp, certified, cached)

    def observed_read_snapshot(cls, record, snapshot, binding=claude.UNBOUND):
        if probe.ours(record):
            now = probe.current
            kept = snapshot.readers.get((cls, binding.key) if binding.key else cls)
            now['walk'] = 'new' if kept is None else 'carried'
            now['carried_count'] = None if kept is None else kept[1]
            now['rows'] = len(snapshot.rows)  # a view's length is counted, never parsed (json_record._Rows)
            now['lines_counted'], now['lines_present'] = snapshot.complete_lines, snapshot.line_count
        return read_snapshot(cls, record, snapshot, binding)

    def observed_state(self, *args, **kwargs):
        if not probe.ours(getattr(self, 'record', None)):
            return state(self, *args, **kwargs)
        now = probe.current
        first = now['state'] is None
        if first:
            opened = self.open
            now['reader'] = dict(
                ordinal=probe.ordinal(self), open=opened is not None,
                call_root=None if opened is None else bool(opened.get('call_root')),
                started_calls=len(self.started_calls), children_calls=sum(1 for n in self.children.calls.values() if n),
                tools_known=self.tools_known is True)
        result = state(self, *args, **kwargs)
        if first:
            pending = result.pending_tools
            now['state'] = dict(turn_open=result.turn_open, pending='unknown' if pending is None else len(pending),
                                active=len(result.active_tools), input_id=result.input_id is not None,
                                queue_error=result.queue_error is not None)
        else:
            now['later_states'] += 1
        return result

    def observed_take(self, entry, *, line=None):
        if not probe.ours(getattr(self, 'record', None)):
            return take(self, entry, line=line)
        now = probe.current
        row = now['rows_taken']
        now['rows_taken'] += 1
        try:
            return take(self, entry, line=line)
        except Exception as error:
            now['take_errors'] += 1
            if now['first_error'] is None:
                trace = error.__traceback__
                while trace.tb_next is not None:
                    trace = trace.tb_next
                name = type(error).__name__
                kind = entry.get('type') if isinstance(entry, dict) else None
                now['first_error'] = dict(error=name if name in CAUGHT else 'other', row=row,
                                          kind=kind if kind in KINDS else 'other',
                                          where=word(trace.tb_frame.f_code.co_name))
            raise

    def observed_setattr(self, name, value):
        if name == 'tools_known' and probe.ours(self.__dict__.get('record')):
            was, now = self.__dict__.get('tools_known'), probe.current
            if was is True and value is False:
                where = word(sys._getframe(1).f_code.co_name)
                if where == 'state':
                    now['state_clears'] += 1  # state() clears for its own reading and restores (claude._Reader.state)
                else:
                    now['clears'] += 1
                    probe.cleared.setdefault(probe.ordinal(self), dict(where=where, reading=now['reading']))
            elif was is False and value is True:
                now['restores'] += 1
        real_setattr(self, name, value)

    monkeypatch.setattr(claude_record, '_parse', observed_parse)
    monkeypatch.setattr(claude_record, '_scan_layout', observed_scan)
    monkeypatch.setattr(json_record, '_parse_text', observed_text)
    monkeypatch.setattr(json_record, '_parse_bytes', observed_bytes)
    monkeypatch.setattr(claude._Reader, 'read_snapshot', classmethod(observed_read_snapshot))
    monkeypatch.setattr(claude._Reader, 'state', observed_state)
    monkeypatch.setattr(claude._Reader, 'take', observed_take)
    monkeypatch.setattr(claude._Reader, '__setattr__', observed_setattr)
    return probe
