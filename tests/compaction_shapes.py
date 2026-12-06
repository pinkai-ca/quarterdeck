"""Synthetic native histories; no record body or identity is copied from a real seat."""

from datetime import datetime, timedelta, timezone
import json

AT = datetime(2030, 1, 1, tzinfo=timezone.utc)


def claude_reminder_turn(at, session, *, parent=None, blocks=False, thinking=True, prefix=False, input_row=True):
    """Generated linked turn with two more assistant ends after a native meta user row."""
    from quarterdeck.harness.claude_background import LINKED_VERSION

    rows = []

    def add(kind, **fields):
        offset = len(rows)
        row = dict(type=kind, timestamp=(at + timedelta(seconds=offset)).isoformat(), version=LINKED_VERSION,
                   isSidechain=False, sessionId=session, uuid=f'reminder-{offset}',
                   parentUuid=rows[-1]['uuid'] if rows else parent, **fields)
        rows.append(row)

    def answer(block):
        add('assistant', message=dict(role='assistant', model='synthetic', stop_reason='end_turn', content=[block]))

    if input_row:
        add('user', message=dict(role='user', content='Synthetic handoff request'))
    answer(dict(type='thinking', thinking='Synthetic first end') if thinking
           else dict(type='text', text='Synthetic first end'))
    reminder = 'Synthetic native reminder'
    add('user', isMeta=True, message=dict(role='user', content=[dict(type='text', text=reminder)] if blocks else reminder))
    if not prefix:
        answer(dict(type='thinking', thinking='Synthetic response thought'))
        answer(dict(type='text', text='Synthetic handoff response'))
    add('system', subtype='turn_duration', durationMs=1000)
    return rows


class Native:
    BOUNDARY_VERSION = '2.1.317'  # an automatic boundary's own version: one before 2.1.331, counted as ever
    def __init__(self, path, program, conversation='synthetic-conversation'):
        self.path, self.program, self.conversation = path, program, conversation
        self.rows, self.previous, self.serial = [], None, 0
        if program == 'codex':
            self.add('session_meta', payload=dict(id=conversation))
        self.begin()

    def add(self, kind, **values):
        self.serial += 1
        row = dict(type=kind, timestamp=(AT + timedelta(seconds=self.serial)).isoformat(), **values)
        if self.program == 'claude':
            row.update(uuid=f'synthetic-{self.conversation}-{self.serial}', parentUuid=self.previous,
                       sessionId=self.conversation, isSidechain=False)
            self.previous = row['uuid']
        self.rows.append(row)
        self.flush()
        return row

    def flush(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in self.rows))

    def begin(self, text='Synthetic task'):
        if self.program == 'claude':
            self.add('user', message=dict(role='user', content=text))
        else:
            self.turn_id = f'synthetic-turn-{self.serial}'
            self.add('event_msg', payload=dict(type='task_started', turn_id=self.turn_id))
            self.add('response_item', payload=dict(type='message', role='user', content=[dict(type='input_text', text=text)]))

    def compact(self):
        if self.program == 'claude':
            parent = self.previous
            # An automatic boundary counts only on a known measured version: where no earlier row names one, the
            # stand-in names an early one; otherwise it takes the history's, as a boundary with no field does.
            known = any(isinstance(earlier.get('version'), str) for earlier in self.rows)
            row = self.add('system', subtype='compact_boundary',
                           compactMetadata=dict(trigger='auto', preTokens=100, postTokens=10),
                           **({} if known else dict(version=self.BOUNDARY_VERSION)))
            row.update(parentUuid=None, logicalParentUuid=parent)
            self.flush()
        else:
            # The measured checkpoint envelope, with synthetic values: an ordinal and the full payload, so the reader
            # classifies it as a harmless checkpoint rather than leaving it unknown.
            self.compactions = getattr(self, 'compactions', 0) + 1
            number = self.compactions
            self.add('compacted', ordinal=number - 1, payload=dict(
                compaction_response_id=f'synthetic-compaction-{number}', first_window_id='synthetic-window-0',
                latest_token_usage_record={}, message='Synthetic summary',
                previous_window_id=f'synthetic-window-{number - 1}', replacement_history=[],
                replacement_history_metadata=[], resume_metadata={}, retained_context={},
                window_id=f'synthetic-window-{number}', window_number=number))

    def call(self):
        call = f'synthetic-call-{self.serial}'
        if self.program == 'claude':
            self.add('assistant', message=dict(id=f'synthetic-step-{self.serial}', model='synthetic',
                content=[dict(type='tool_use', id=call, name='Bash', input=dict(command='synthetic attestation'))], stop_reason='tool_use'))
        else:
            self.add('response_item', payload=dict(type='function_call', name='shell_command', call_id=call,
                                                  arguments=json.dumps(dict(command='synthetic attestation'))))
        self.call_id = call

    def result(self):
        if self.program == 'claude':
            self.add('user', message=dict(role='user', content=[dict(type='tool_result', tool_use_id=self.call_id, content='Synthetic result')]))
        else:
            self.add('response_item', payload=dict(type='function_call_output', call_id=self.call_id, output='Synthetic result'))

    def finish(self):
        if self.program == 'claude':
            self.add('assistant', message=dict(id=f'synthetic-final-{self.serial}', model='synthetic',
                                              content=[dict(type='text', text='Synthetic done')], stop_reason='end_turn'))
            self.add('system', subtype='turn_duration', durationMs=1000)
        else:
            self.add('response_item', payload=dict(type='message', role='assistant', content=[dict(type='output_text', text='Synthetic done')]))
            self.add('event_msg', payload=dict(type='task_complete', turn_id=self.turn_id))
