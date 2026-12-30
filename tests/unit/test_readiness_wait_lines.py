"""Every wait of a crew seat's readiness explains itself in one fixed-field line of the service's log.

The first arm (explicit and clearance), the waiting rearm (a busy screen included) and the first gate's return to
waiting each write one 'readiness-wait' line from that very decision's own readings: the program and its release, the
bound window, the capture's outcome, the arm or wait word, the counted waiting-input lift, the record's rest and, at
the gate, the idle proof's witness. Nothing else changes: the same decisions, words, deadlines, notices and starts,
an immediate refusal and a counted start write no wait line, a line equal to the last one is not written again, and a
line that cannot be written holds nothing. Everything runs through the real service pass, compaction tick and
delivery hold, on synthetic records (tests.compaction_shapes), synthetic names and a synthetic clock; the screens are
the fixture's own stand-in reader, as in tests/unit/test_ready_before_delivery.py.
"""

import json

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, servicectl
from quarterdeck.harness.base import Screen

from .test_crew_ready_at_break import clearance, crew, threshold, to_ship  # noqa: F401
from .test_ready_before_delivery import (SCREEN_UNREAD, UNREAD, UNREADABLE, end_turn, explicit_waiting, journal,
                                         screen, unmeasured, unreadable)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FIELDS = {'at', 'event', 'seat', 'route', 'program', 'release', 'capture', 'width', 'height', 'word', 'lift', 'record',
          'witness'}
VALUES = dict(route=set(compaction.WAIT_ROUTES), capture={'read', 'busy', 'failed', 'absent', 'not-evaluated'},
              word={*compaction.SETTLING, 'other'}, lift={*compaction.WAIT_LIFTS, 'unknown'},
              record={'rest', 'incomplete', 'unknown', 'other', *compaction.RECORD_DIMENSIONS},
              witness={'not-evaluated', 'unknown', *compaction.WITNESSES.values()})


def lines(w):
    path = w.runtime / 'log' / 'service.jsonl'
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [row for row in rows if row.get('event') == compaction.WAIT_EVENT]


def bounded(row):
    """Fixed fields only, each in its bounded set: no screen, record or message content, no exception's text."""
    assert set(row) == FIELDS
    for name, allowed in VALUES.items():
        assert row[name] in allowed, (name, row[name])
    for name in ('width', 'height'):
        assert row[name] in ('unknown', 'unbound', 'not-evaluated') or type(row[name]) is int and 0 < row[name] <= 10000
    assert row['release'] in ('unknown', 'not-evaluated') or row['release'].replace('.', '').isdigit()
    assert 'synthetic' not in json.dumps({k: v for k, v in row.items() if k != 'seat'})
    return row


def window(w, monkeypatch, version='0.180.0', width=318, height=71):
    """The launch record names VERSION and the bound pane has the crew's size, as a real launch would."""
    path = w.seat.trusted / 'launch.json'
    data = json.loads(path.read_text())
    data['version'] = version
    path.write_text(json.dumps(data))
    pane = w.seat.tmux.pane('%1')
    for name, value in dict(width=width, height=height, in_mode=False).items():
        monkeypatch.setattr(pane, name, value, raising=False)


def test_the_explicit_first_arm_s_wait_is_explained_from_its_own_reading(crew, monkeypatch):
    w = crew
    window(w, monkeypatch)
    _, hand, _, said = explicit_waiting(w, monkeypatch)
    assert said.startswith(f'readiness waits for its screen to read at rest ({UNREAD})'), 'the decision, unchanged'
    assert journal(w)['attestation']['waiting']['word'] == UNREAD
    [row] = lines(w)
    bounded(row)
    assert (row['route'], row['program'], row['release']) == ('arm-explicit', w.program, '0.180.0')
    assert (row['capture'], row['width'], row['height'], row['word']) == ('read', 318, 71, UNREAD)
    assert (row['lift'], row['record'], row['witness']) == ('not-evaluated', 'turn-open', 'not-evaluated')
    assert row['seat'] == w.seat.name


def test_the_clearance_the_busy_rearm_and_the_gate_each_explain_their_wait_once(crew, monkeypatch):
    w = crew
    window(w, monkeypatch)
    request = threshold(w)
    hand, _ = clearance(w, request)
    unreadable(w, monkeypatch)
    w.source[0].finish()
    w.svc.compactions()
    first = [bounded(row) for row in lines(w)]
    assert [row['route'] for row in first] == ['arm-clearance'] and first[0]['word'] == SCREEN_UNREAD
    assert first[0]['record'] == 'rest' and journal(w)['attestation']['waiting']['word'] == SCREEN_UNREAD

    screen(w, monkeypatch, working=True)  # legible, a turn drawn: the rearm waits on BUSY
    w.svc.compactions()
    w.svc.compactions()  # the same wait again: no second line
    rows = lines(w)
    assert [row['route'] for row in rows] == ['arm-clearance', 'rearm'] and rows[-1]['word'] == compaction.BUSY
    assert journal(w)['attestation']['waiting']['word'] == compaction.BUSY and not w.calls

    real, mode = compaction.rearm_waiting, {'working': False, 'unknown': None}
    monkeypatch.setattr(w.seat.harness, 'screen',
                        lambda _: Screen('synthetic', '', working=mode['working'], unknown=mode['unknown']))

    def rest_then_unread(*args, **kwargs):
        mode.update(working=False, unknown=None)
        real(*args, **kwargs)
        mode.update(working=None, unknown=UNREADABLE)  # the gate's own reading, after the arm on this same pass
    monkeypatch.setattr(compaction, 'rearm_waiting', rest_then_unread)
    w.svc.compactions()
    rows = [bounded(row) for row in lines(w)]
    assert [row['route'] for row in rows] == ['arm-clearance', 'rearm', 'gate']
    gate = rows[-1]
    assert gate['word'] == SCREEN_UNREAD and gate['witness'] in compaction.WITNESSES.values()
    assert gate['lift'] == 'not-evaluated' and gate['record'] == 'rest'
    data = journal(w)
    assert data['attestation']['waiting']['word'] == SCREEN_UNREAD and data['ready'] is None, 'waits again, unchanged'
    assert not w.calls and handoff_refresh.records(w.runtime) == [] and to_ship(w) == []


def test_a_counted_start_writes_no_further_wait_line(crew, monkeypatch):
    w = crew
    _, hand, _, _ = explicit_waiting(w, monkeypatch, read=unmeasured)
    end_turn(w)
    screen(w, monkeypatch, working=None, box='synthetic typed')
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'], 'the counted lift starts it, as before'
    assert [row['route'] for row in lines(w)] == ['arm-explicit'], 'only the arm\'s own earlier wait'


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_refusal_writes_no_wait_line_and_keeps_its_words(crew, monkeypatch):
    w = crew
    explicit_waiting(w, monkeypatch, read=unmeasured)
    end_turn(w)
    screen(w, monkeypatch, working=None, box='synthetic typed')
    monkeypatch.setattr(delivery_hold, 'publication', lambda *args, **kwargs: None)
    w.svc.compactions()
    assert journal(w)['attestation']['refused'] == 'readiness refused: composer not empty'
    assert [row['route'] for row in lines(w)] == ['arm-explicit'] and not w.calls


def test_a_line_that_cannot_be_written_holds_nothing(crew, monkeypatch):
    w = crew

    def refused(*args, **kwargs):
        raise OSError('generated log refusal')
    monkeypatch.setattr(servicectl, 'append_log', refused)
    _, _, _, said = explicit_waiting(w, monkeypatch)
    assert said.startswith(f'readiness waits for its screen to read at rest ({UNREAD})')
    assert journal(w)['attestation']['waiting']['word'] == UNREAD and lines(w) == []
    assert compaction.WAIT_EVENT not in json.dumps(journal(w)), 'the journal keeps its shape'


def test_missing_evidence_is_named_unknown_or_not_evaluated():
    seat = type('Seat', (), dict(name='worker', spec=type('Spec', (), dict(harness='codex'))))()
    fields = compaction._wait_fields(seat, 'rearm', compaction.BUSY)
    assert (fields['release'], fields['capture'], fields['width'], fields['height']) == ('not-evaluated',) * 4
    assert (fields['lift'], fields['record'], fields['witness']) == ('not-evaluated', 'unknown', 'not-evaluated')
    door = type('Door', (), dict(captured_pane=None, capture_failed=True, capture_busy=False))()
    launched = type('Launched', (), dict(version='free text', pane='%1', pid=1))()
    fields = compaction._wait_fields(seat, 'elsewhere', 'free text', door=door, launched=launched, lift='other',
                                     witness='free text')
    assert (fields['route'], fields['release'], fields['capture'], fields['width']) == ('unknown', 'unknown', 'failed',
                                                                                         'unknown')
    assert (fields['word'], fields['lift'], fields['witness']) == ('other', 'unknown', 'unknown')
    other = type('Pane', (), dict(id='%2', pid=1, width=318, height=71))()
    door.captured_pane = other
    assert compaction._wait_fields(seat, 'gate', compaction.BUSY, door=door, launched=launched)['width'] == 'unbound'
