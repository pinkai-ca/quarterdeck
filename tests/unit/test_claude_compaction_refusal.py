"""A refused Claude compaction history says which row type and which check refused it, in fixed words, and the
measured 2.1.331 rows that refused a person's seat's count are read past for counting alone: a Remote Control input
event, alone in its data-flow row or restated in a compaction snapshot, and the program's history-suppression note in
its two measured forms. Every other form stays refused. Generated records only (tests/compaction_shapes.py); no row
of a real seat is copied."""

import json

import pytest

from quarterdeck.harness import claude, json_record
from tests.compaction_shapes import Native

from .test_compactions_incremental import candidate_boundary
from .test_compaction_status import ship_view  # noqa: F401 (fixture)

VERSION = '2.1.331'
EVENT = 'event_00000000-0000-4000-8000-{:012d}'
ACCOUNT = '-'.join(('0' * 8, '0000', '4000', '8000', '0' * 8 + 'abcd'))  # synthetic; built, so no id is written
SECRET = 'SYNTHETIC-PRIVATE-WORDS'  # a value that must never reach a reason


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    json_record._snapshots.clear()
    yield
    json_record._snapshots.clear()


def remote_input(n=1):
    return dict(tool_name='RemoteControlInput', event_id=EVENT.format(n))


def records(native, items, **extra):
    return dict(type='data-flow-records', v=1, sessionId=native.conversation, records=items, **extra)


def suppression(native, cause='migration', **extra):
    return dict(type='history-suppression', sessionId=native.conversation, ts='2030-01-01T00:10:00.000Z',
                cause=cause, **extra)


def desk_shaped(tmp_path):
    """The measured order, with synthetic values: a turn, an automatic boundary; a launch's suppression note (with an
    account, after a change of account), a remote input alone in its row; another boundary whose snapshot restates
    that input beside its bookkeeping; later launches' suppression notes; a later turn."""
    native = Native(tmp_path / 'record.jsonl', 'claude')
    for row in native.rows:
        row['version'] = VERSION
    native.call()
    native.result()
    native.finish()
    for row in native.rows:
        row.setdefault('version', VERSION)
    candidate_boundary(native, 'auto')
    native.begin('Synthetic second task')
    native.rows[-1]['version'] = VERSION
    native.rows.append(suppression(native, 'restored_owner_mismatch', vetoedAgainstAccountUuid=ACCOUNT))
    native.rows.append(records(native, [remote_input(1)]))
    native.finish()
    for row in native.rows:
        if 'uuid' in row:
            row.setdefault('version', VERSION)
    candidate_boundary(native, 'auto')
    native.rows.append(records(native, [
        dict(tool_name='RemoteControlLinked', event_id=EVENT.format(2)),
        dict(tool_name='Read', tool_use_id='toolu_synthetic1'),
        remote_input(1),
        dict(tool_name='Bash', tool_use_id='toolu_synthetic2'),
    ], snapshot=True))
    for _ in range(3):
        native.rows.append(suppression(native))
    native.begin('Synthetic third task')
    native.finish()
    for row in native.rows:
        if 'uuid' in row:
            row.setdefault('version', VERSION)
    native.flush()
    return native


def reread(native):
    native.flush()
    json_record._snapshots.clear()
    return claude.compactions(native.path)


def test_the_measured_desk_shape_reads_two_compactions(tmp_path):
    native = desk_shaped(tmp_path)
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 2


def test_the_measured_shape_read_through_appends_equals_a_whole_reading(tmp_path):
    native = desk_shaped(tmp_path)
    rows, native.rows = native.rows, []
    for row in rows:  # appended row by row, the kept interpretation fed only what each append adds
        native.rows.append(row)
        native.flush()
        claude.compactions(native.path)
    incremental = claude.compactions(native.path)
    json_record._snapshots.clear()
    whole = claude.compactions(native.path)
    assert (incremental.count, incremental.reason) == (whole.count, whole.reason) == (2, None)


def index(native, predicate):
    return next(n for n, row in enumerate(native.rows) if predicate(row))


def plain(row):
    return row.get('type') == 'data-flow-records' and 'snapshot' not in row


def snapshot(row):
    return row.get('type') == 'data-flow-records' and row.get('snapshot') is True


def suppressed(row):
    return row.get('type') == 'history-suppression'


DATA_FLOW = 'native compaction history refused at data-flow-records row: unknown native data-flow metadata'


def items(words):
    """The refused data-flow row's shape and item kinds, in fixed words, as qd watch's detail says them."""
    return f'{DATA_FLOW} ({words})'
SUPPRESSION = 'native compaction history refused at history-suppression row: unknown history suppression'

NEAR_MISSES = {
    # A remote input beside response entries is the mixed form: still held, never read past.
    'remote input beside a response': (plain, lambda row: row['records'].append(
        dict(response_id='msg_synthetic1', listed=True)),
        items('plain row: 1 Remote Control input, 1 unmeasured item')),
    'two remote inputs in a plain row': (plain, lambda row: row['records'].append(remote_input(3)),
                                         items('plain row: 2 Remote Control input')),
    'a remote input with an extra field': (plain, lambda row: row['records'][0].update(no_message=True),
                                           items('plain row: 1 unmeasured item')),
    'a remote input whose event id is not an event id': (plain, lambda row: row['records'][0].update(
        event_id=SECRET), items('plain row: 1 unmeasured item')),
    'a plain row with an extra key': (plain, lambda row: row.update(extra=SECRET), DATA_FLOW),
    'a snapshot with an unmeasured item': (snapshot, lambda row: row['records'].append(dict(tool_name=SECRET)), items(
        'snapshot row: 1 Remote Control link, 1 Remote Control input, 2 tool reference, 1 unmeasured item')),
    'a snapshot not set true': (snapshot, lambda row: row.update(snapshot=1), DATA_FLOW),
    'another suppression cause': (suppressed, lambda row: row.update(cause=SECRET), SUPPRESSION),
    'an account beside a migration': (lambda row: suppressed(row) and row['cause'] == 'migration',
                                      lambda row: row.update(vetoedAgainstAccountUuid=ACCOUNT), SUPPRESSION),
    'a mismatch without its account': (lambda row: suppressed(row) and 'vetoedAgainstAccountUuid' in row,
                                       lambda row: row.pop('vetoedAgainstAccountUuid'), SUPPRESSION),
    'an account that is not an id': (lambda row: suppressed(row) and 'vetoedAgainstAccountUuid' in row,
                                     lambda row: row.update(vetoedAgainstAccountUuid=SECRET), SUPPRESSION),
    'a suppression time that is not a time': (suppressed, lambda row: row.update(ts=SECRET), SUPPRESSION),
    'a suppression with an extra key': (suppressed, lambda row: row.update(extra=SECRET), SUPPRESSION),
    'a suppression of another conversation': (
        suppressed, lambda row: row.update(sessionId='synthetic-other-conversation'),
        'native compaction history refused at history-suppression row: mixed native conversation'),
}


@pytest.mark.parametrize('case', list(NEAR_MISSES))
def test_near_misses_stay_refused_and_say_where_in_fixed_words(tmp_path, case):
    which, change, reason = NEAR_MISSES[case]
    native = desk_shaped(tmp_path)
    change(native.rows[index(native, which)])
    reading = reread(native)
    assert (reading.count, reading.reason) == (None, reason), case
    assert SECRET not in reading.reason


@pytest.mark.parametrize('version', ['2.1.330', None])
def test_another_version_reads_none_of_the_new_forms(tmp_path, version):
    native = desk_shaped(tmp_path)
    for row in native.rows:
        if 'version' in row:
            if version is None:
                del row['version']
            else:
                row['version'] = version
    reading = reread(native)
    assert reading.count is None and reading.reason.startswith(claude.HISTORY_REFUSED)


@pytest.mark.parametrize('change, reason', [
    (lambda rows: rows.append(dict(type=SECRET, sessionId='synthetic-conversation')),
     'native compaction history refused at unknown row: unknown native history'),
    (lambda rows: rows.append(dict(type='system', subtype='compact_boundary', uuid='synthetic-x',
                                   sessionId='synthetic-conversation', parentUuid=None,
                                   logicalParentUuid='synthetic-missing', compactMetadata=dict(trigger='auto'))),
     'native compaction history refused at system compact_boundary row: missing native parent history'),
    (lambda rows: rows.append(dict(type='system', subtype=SECRET, uuid='synthetic-x', isSidechain=False,
                                   sessionId='synthetic-conversation', parentUuid='synthetic-missing')),
     'native compaction history refused at system row: missing native parent history'),
    (lambda rows: rows.append(dict(type='user', isSidechain=SECRET)),
     'native compaction history refused at user row: unknown root history identity'),
    (lambda rows: rows.append(dict(type='assistant', uuid='synthetic-y', parentUuid=rows[-1]['uuid'],
                                   sessionId='synthetic-conversation', message=SECRET)),
     'native compaction history refused at assistant row: row shape'),
])
def test_each_check_is_named_with_the_row_type_and_no_value(tmp_path, change, reason):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    change(native.rows)
    reading = reread(native)
    assert (reading.count, reading.reason) == (None, reason)
    assert SECRET not in reading.reason


@pytest.mark.parametrize('field, value, check', [
    ('row', dict(extra=SECRET), 'row fields'),
    ('row', dict(content=SECRET), 'fixed row values'),
    ('row', dict(timestamp=SECRET), 'row time'),
    ('metadata', dict(preCompactOrganizationsCoverStart=SECRET), 'organisations cover start'),
    ('metadata', dict(unmeasured=SECRET), 'metadata fields'),
    ('metadata', dict(postTokens=SECRET), 'token counts'),
    ('metadata', dict(preCompactOrganizations=[]), 'organisations'),
    ('metadata', dict(preservedMessages=SECRET), 'preserved messages shape'),
])
def test_an_automatic_boundary_names_its_failed_check(tmp_path, field, value, check):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    for row in native.rows:
        row['version'] = VERSION
    row = candidate_boundary(native, 'auto')
    (row if field == 'row' else row['compactMetadata']).update(value)
    reading = reread(native)
    assert reading.reason == ('native compaction history refused at system compact_boundary row: unknown automatic '
                              f'compaction boundary ({check})')
    assert SECRET not in reading.reason


def test_a_refusal_keeps_its_words_across_appends(tmp_path):
    native = desk_shaped(tmp_path)
    claude.compactions(native.path)
    native.rows.append(suppression(native, SECRET))
    native.flush()
    assert claude.compactions(native.path).reason == SUPPRESSION
    native.begin('Synthetic later task')
    native.flush()
    assert claude.compactions(native.path).reason == SUPPRESSION, 'refused rows stay in the history, with their words'


def test_any_other_failure_is_still_the_fixed_unreadable_words(tmp_path):
    native = desk_shaped(tmp_path)
    native.path.write_text(native.path.read_text() + '{"type": "user", "partial"')  # no final newline
    json_record._snapshots.clear()
    reading = claude.compactions(native.path)
    assert (reading.count, reading.reason) == (None, 'native compaction history unreadable or incomplete')


@pytest.mark.parametrize(('kind', 'check', 'label'), [
    ('data-flow-records', 'unknown native data-flow metadata', 'data-flow-records'),
    ('history-suppression', 'unknown history suppression', 'history-suppression'),
    ('unknown', 'unknown native history', ''),
    ('system', 'missing native parent history', None),
    ('system compact_boundary', 'unknown automatic compaction boundary (row fields)', 'system compact_boundary'),
    ('system compact_boundary', 'unknown automatic compaction boundary (row time)', None),
], ids=['data-flow', 'suppression', 'unknown-name', 'missing-parent', 'boundary-fields', 'boundary-time'])
def test_the_reason_reaches_status_and_the_detailed_watch(ship_view, monkeypatch, kind, check, label):
    from quarterdeck import compaction, watch
    from quarterdeck.seat import Seat
    ship, tmux, add = ship_view
    seat, native = add('worker')
    if kind == 'data-flow-records':
        native.rows.append(records(native, [dict(tool_name=SECRET)]))
    elif kind == 'history-suppression':
        native.rows.append(suppression(native, SECRET))
    elif kind == 'unknown':
        native.rows.append(dict(type=SECRET, sessionId=native.conversation))
    elif kind == 'system':
        native.add('system', subtype=SECRET)['parentUuid'] = 'synthetic-missing-parent'
    else:
        for row in native.rows:
            row['version'] = VERSION
        boundary = candidate_boundary(native, 'auto')
        boundary['extra' if label else 'timestamp'] = SECRET
    native.flush()
    compaction.tick(seat)

    detail = f'compaction count unknown: native compaction history refused at {kind} row: {check}'
    summary = detail
    if kind == 'data-flow-records':
        detail += ' (plain row: 1 unmeasured item)'  # qd watch's detail alone; status says the check alone
    if label is not None:
        summary = 'compaction count unknown: its record has a row of a kind the ship does not know yet'
        if label:
            summary += f' [{label}]'
    assert compaction.status(seat) == detail
    seat = Seat(ship, ship.seat(seat.name), tmux)
    detailed = watch.render_full(watch.seat_reading(seat))
    facts = watch.facts(ship, tmux)
    assert f'  {detail}' in detailed
    assert facts.compactions == [f'{seat.name}: {summary}']
    line = facts.line()
    expected_line = '1 compaction reading' if check.endswith('(row time)') else summary
    assert expected_line in line

    loads = []
    load = compaction.load

    def observed_load(runtime, name):
        loads.append(name)
        return load(runtime, name)

    monkeypatch.setattr(compaction, 'load', observed_load)
    status = watch.status_reading(ship, tmux, collected=facts)
    assert loads == [seat.name]
    assert status['seats'][0].compaction == summary
    table = watch.render_table(status)
    assert f'  {summary}' in table
    if summary != detail:
        assert detail not in '\n'.join(table) and detail not in line
    assert SECRET not in '\n'.join([*detailed, *table, line])
