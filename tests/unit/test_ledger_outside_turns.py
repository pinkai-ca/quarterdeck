"""Usage a record holds outside every turn (a negative turn index) is said apart wherever a person reads a count of
turns: the rollup tables, their CPU coverage and minutes, the unknown-pool notes and gaps, and the attribution lines
and counts. The sums, their + flags and every existing JSON value stay as they were; the outside entries are one
added count beside them (Row.outside, unknown_pool_outside, attribution_outside). Mixed and all-outside books."""

from __future__ import annotations

from quarterdeck import attribution_cache, crew_ledger, ledger as ledgermod, ledger_reading
from quarterdeck.harness import claude
from quarterdeck.harness.types import Tokens
from quarterdeck.ledger import OUTSIDE_NOTE, PLUS_NOTE, Ledger, Machine, Row
from quarterdeck.post import Store

from tests.unit.test_claude_unread_usage import OTHER, UNREADABLE, answer, duration, prompt, record_of, unassigned

def mixed(tmp_path):
    """Two outside entries (one measured, one unread) and two timed turns; the first turn measured for CPU."""
    rows = (answer(0.5, 'msg-outside', OTHER), prompt(1), answer(2, 'msg-one'), duration(3), UNREADABLE, prompt(4),
            answer(5, 'msg-two'), duration(6))
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    outside = unassigned(state)
    assert [t.index for t in outside] == [-1, -2] and [t.index for t in turns] == [0, 1]
    store, book = Store(tmp_path / 'post'), Ledger(tmp_path / 'ledger.sqlite')
    book.ingest('captain', 'fake', record, [outside[0], turns[0]], store, Machine(2.5, 1000, 3, 4096))
    book.ingest('captain', 'fake', record, [*outside, *turns], store)
    return book, [*outside, *turns]


def all_outside(tmp_path):
    record = record_of(tmp_path, answer(0.5, 'msg-outside', OTHER), UNREADABLE)
    state, turns = claude.read(record)
    outside = unassigned(state)
    assert list(turns) == [] and len(outside) == 2
    book = Ledger(tmp_path / 'ledger.sqlite')
    book.ingest('captain', 'fake', record, list(outside), Store(tmp_path / 'post'))
    return book, list(outside)


def table_line(lines, key):
    """The table line of KEY, its cells: the key, turns, four token sums, cost, tools, failures, minutes, CPU
    seconds, CPU turns and megabytes written."""
    [line] = [line for line in lines if line.startswith(f'{key:<30} ')]
    return line.split()


# -- the rollup: the same sums, the turns said apart --------------------------------------------------------------

def test_a_mixed_rollup_keeps_its_sums_and_counts_the_outside_entries_apart(tmp_path):
    book, everything = mixed(tmp_path)
    try:
        (row,) = book.rollup('seat')
        total = sum((t.tokens for t in everything), Tokens())
        assert (row.read_cached, row.read_uncached, row.cache_written, row.written) == (
            total.read_cached, total.read_uncached, total.cache_written, total.written), 'totals intact'
        assert (row.turns, row.outside, row.cpu_measured_turns, row.untimed) == (4, 2, 1, 2), 'JSON values unchanged'
        assert row.unmeasured == 1, 'the unread outside entry still flags the token sums'
        lines = ledger_reading.render_rollup(dict(by='seat', rows=[row]))
        figures = table_line(lines, 'captain')
        assert figures[1] == '2', 'the turns column counts the conversation turns'
        assert figures[-2] == '1/2' and figures[-3] == '2.5+', 'CPU coverage over conversation turns alone'
        assert not figures[9].endswith('+'), 'an outside entry is never timed, so it never flags the minutes'
        assert figures[2].endswith('+'), 'the unmeasured outside entry flags the token sum'
        assert f'usage entries outside turns: captain 2 · {OUTSIDE_NOTE}' in lines
    finally:
        book.close()


def test_an_all_outside_rollup_shows_no_turn_and_says_why(tmp_path):
    book, everything = all_outside(tmp_path)
    try:
        (row,) = book.rollup('seat')
        assert (row.turns, row.outside, row.cpu_measured_turns) == (2, 2, 0)
        lines = ledger_reading.render_rollup(dict(by='seat', rows=[row]))
        figures = table_line(lines, 'captain')
        assert figures[1] == '0' and figures[-2] == '-' and figures[-3] == '-'
        assert not figures[9].endswith('+')
        assert f'usage entries outside turns: captain 2 · {OUTSIDE_NOTE}' in lines
    finally:
        book.close()


def test_a_book_with_no_outside_entry_reads_as_before(tmp_path):
    record = record_of(tmp_path, prompt(1), answer(2, 'msg-one'), duration(3))
    state, turns = claude.read(record)
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        book.ingest('captain', 'fake', record, turns, Store(tmp_path / 'post'))
        (row,) = book.rollup('seat')
        assert row.outside == 0 and row.turns == 1
        lines = ledger_reading.render_rollup(dict(by='seat', rows=[row]))
        assert table_line(lines, 'captain')[1] == '1' and not any('outside turns' in line for line in lines)
    finally:
        book.close()


def test_the_json_reading_carries_the_outside_count_beside_its_unchanged_fields(tmp_path):
    book, _ = mixed(tmp_path)
    try:
        data = ledger_reading.collect(book, by='seat')
        (row,) = data['rows']
        assert (row.turns, row.outside) == (4, 2)
        assert 0 <= data['unknown_pool_outside'] <= data['unknown_pool_turns']
    finally:
        book.close()


# -- attribution, notes and the crew view -------------------------------------------------------------------------

def attribution(turn, status='unassociated', reason=attribution_cache.OUTSIDE_TURNS):
    return dict(seat='captain', turn=turn, status=status, orders=[], reason=reason, evidence=[])


def test_outside_entries_are_one_attribution_line_per_seat_never_a_turn_number():
    row = Row(ledgermod.UNATTRIBUTED, 3, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0, untimed=2, outside=2)
    lines = ledger_reading.render_rollup(dict(by='order', rows=[row], attribution=[
        attribution(-1), attribution(-2), attribution(0, reason='synthetic gap')]))
    assert f'attribution unassociated: captain 2 usage entries outside turns · none proved · {attribution_cache.OUTSIDE_TURNS}' in lines
    assert 'attribution unassociated: captain turn 0 · none proved · synthetic gap' in lines
    assert not any('turn -' in line for line in lines)


def test_the_unknown_pool_note_says_the_outside_entries_apart():
    base = dict(incomplete_records=[], unread_spans=[])
    mixed_notes = ledger_reading.notes(dict(base, unknown_pool_turns=3, unknown_pool_outside=1))
    assert mixed_notes[0].startswith('2 turns with unknown pool attribution: ')
    assert mixed_notes[1] == f'1 usage entry outside turns with unknown pool attribution: {OUTSIDE_NOTE}'
    alone = ledger_reading.notes(dict(base, unknown_pool_turns=1, unknown_pool_outside=1))
    assert alone[:1] == [f'1 usage entry outside turns with unknown pool attribution: {OUTSIDE_NOTE}']
    assert ledger_reading.notes(dict(base, unknown_pool_turns=2))[0].startswith('2 turns with unknown pool'), \
        'a reading from before the added count reads as before'


def gaps(unknown, outside):
    return dict(unknown_pool_turns=unknown, unknown_pool_outside=outside, unreadable_records=0, unread_spans=0,
                stream_row_limits=0)


def test_the_crew_gap_line_says_the_outside_entries_apart():
    assert crew_ledger._gap_line(gaps(3, 1)) == 'gaps: 2 turns with unknown pool · 1 usage entry outside turns with unknown pool'
    assert crew_ledger._gap_line(gaps(2, 2)) == 'gaps: 2 usage entries outside turns with unknown pool'
    assert crew_ledger._gap_line(gaps(0, 0)) is None


def crew(rows, counted, outside, unknown=(0, 0)):
    return crew_ledger.render(dict(by='order', crews=[dict(
        crew='beta', available=True, reason=None, last_accounting=None, running_read=False, accounting_pending=None,
        newest_turn_end=None, newest_turn_end_unavailable='no turn has ended', gaps=gaps(*unknown),
        rows=[crew_ledger._row(row, None) for row in rows],
        attribution=dict.fromkeys(crew_ledger.ATTRIBUTION_COUNTED, 0) | counted,
        attribution_outside=dict.fromkeys(crew_ledger.ATTRIBUTION_COUNTED, 0) | outside)]))


def test_the_crew_view_counts_attribution_and_turns_apart_mixed_and_all_outside():
    mixed_row = Row(ledgermod.UNATTRIBUTED, 3, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0, untimed=2, outside=2)
    lines = crew([mixed_row], dict(unassociated=3), dict(unassociated=2), unknown=(1, 1))
    assert 'attribution: 1 unassociated (turns)' in lines and 'attribution: 2 unassociated usage entries outside turns' in lines
    assert table_line(lines, ledgermod.UNATTRIBUTED)[1] == '1'
    assert 'gaps: 1 usage entry outside turns with unknown pool' in lines
    assert f'usage entries outside turns: {ledgermod.UNATTRIBUTED} 2 · {OUTSIDE_NOTE}' in lines
    alone = crew([Row(ledgermod.UNATTRIBUTED, 2, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0, untimed=2, outside=2)],
                 dict(unassociated=2), dict(unassociated=2))
    assert 'attribution: 2 unassociated usage entries outside turns' in alone
    assert not any(line.endswith('(turns)') for line in alone)


def test_the_crew_readings_carry_the_added_counts(tmp_path):
    book, _ = mixed(tmp_path)
    try:
        read = crew_ledger._readings(book, 'order')
        assert set(read['attribution_outside']) == set(crew_ledger.ATTRIBUTION_COUNTED)
        assert 0 <= read['gaps']['unknown_pool_outside'] <= read['gaps']['unknown_pool_turns']
        assert sum(row.outside for row in read['rows']) == 2
    finally:
        book.close()


# -- the key's spend --------------------------------------------------------------------------------------------

def test_a_keys_unpriced_count_says_its_outside_entries_apart(tmp_path):
    from types import SimpleNamespace
    from datetime import timedelta
    from quarterdeck.ship import Pool
    from tests.contract.test_claude_2331_background import AT

    rows = (answer(0.5, 'msg-outside', OTHER), prompt(1), answer(2, 'msg-one'), duration(3), UNREADABLE)
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        book.ingest('captain', 'paid', record, [*unassigned(state), *turns], Store(tmp_path / 'post'))
        pool = Pool('paid', 'anthropic', api_key='keys:anthropic')
        ship = SimpleNamespace(pools={'paid': pool})
        now = AT + timedelta(hours=1)
        since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        spent, unpriced, outside = book.key_spend_triple(ship, pool, since)
        assert book.key_spend(ship, pool, since) == (spent, unpriced), 'the pair API reads the same aggregate'
        assert outside == 1, 'the dated outside entry; the undated one has no end to fall in the period'
        (line,) = ledger_reading.key_spends(ship, book, now)
        assert '(1 usage entry outside turns with no price)' in line
        assert (f'({unpriced - outside} turns with no price)' in line) is (unpriced - outside > 0)
    finally:
        book.close()


# -- the span note and the notes of an outside-only book -------------------------------------------------------

def test_a_span_after_outside_usage_counts_ledger_entries_and_guesses_no_split(tmp_path):
    book, everything = mixed(tmp_path)
    try:
        from pathlib import Path
        record = Path(next(iter(book.db.execute('SELECT DISTINCT record FROM turns')))[0])
        assert book.ingested(record) == 4, 'two turns and two entries outside turns, as stored'
        book.mark_unread_span(record, 'captain', 'fake', 130 * 1024 * 1024, 128 * 1024 * 1024,
                              '2032-04-05T07:00:00+00:00')
        (span,) = book.unread_spans()
        assert span['counted'] == 4, 'the stored evidence is kept as it is'
        note = ledger_reading.span_note(span)
        assert note.endswith('; 4 ledger entries counted before it (usage outside turns may be among them), its turns '
                             'since unknown')
        one = ledger_reading.span_note(dict(span, counted=1))
        assert '; 1 ledger entry counted before it (usage outside turns may be among them),' in one
    finally:
        book.close()


def test_the_plus_and_unpriced_notes_of_an_outside_only_book_name_the_entries(tmp_path):
    book, _ = all_outside(tmp_path)
    try:
        (row,) = book.rollup('seat')
        assert row.unmeasured >= 1 and row.unpriced >= 1
        lines = ledger_reading.render_rollup(dict(by='seat', rows=[row]))
        assert PLUS_NOTE.replace('has turns beside it', 'has turns or usage entries outside turns beside it') in lines
        assert '- means no established cost; unpriced turns or usage entries outside turns are counted in JSON' in lines
    finally:
        book.close()


def test_a_book_of_turns_alone_keeps_the_notes_as_they_were():
    row = Row('captain', 1, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0, unmeasured=1, unpriced=1)
    lines = ledger_reading.render_rollup(dict(by='seat', rows=[row]))
    assert PLUS_NOTE in lines and '- means no established cost; unpriced turns are counted in JSON' in lines


def test_a_shared_key_sums_each_pools_triple_and_every_subset_stays_within_its_total(tmp_path):
    from types import SimpleNamespace
    from datetime import timedelta
    from quarterdeck.ship import Pool
    from tests.contract.test_claude_2331_background import AT

    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        for name in ('one', 'two'):
            rows = (answer(0.5, f'msg-outside-{name}', OTHER), prompt(1), answer(2, f'msg-{name}'), duration(3))
            record = record_of(tmp_path, *rows, name=name)
            state, turns = claude.read(record)
            book.ingest('captain', name, record, [*unassigned(state), *turns], Store(tmp_path / 'post'))
        one = Pool('one', 'anthropic', api_key='keys:anthropic')
        two = Pool('two', 'anthropic', api_key='keys:anthropic')
        ship = SimpleNamespace(pools={'one': one, 'two': two})
        since = (AT + timedelta(hours=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        triples = [book.spend_triple(name, since) for name in ('one', 'two')]
        assert all(outside == 1 and 0 <= outside <= unpriced for _, unpriced, outside in triples)
        assert [book.spend(name, since) for name in ('one', 'two')] == [triple[:2] for triple in triples]
        spent, unpriced, outside = book.key_spend_triple(ship, one, since)
        assert (unpriced, outside) == (sum(t[1] for t in triples), 2) and book.key_spend(ship, two, since) == (
            spent, unpriced)
        total, subset = book.unknown_pool()
        assert 0 <= subset <= total
    finally:
        book.close()


def test_an_old_books_undecided_cost_counts_as_unpriced_in_the_outside_subset_too(tmp_path, monkeypatch):
    """With no cost evidence table (an old book), completeness is cost > 0, which a NULL cost leaves undecided: the
    count reads it as unpriced, and the outside subset reads it the same way."""
    from datetime import timedelta
    from tests.contract.test_claude_2331_background import AT

    rows = (answer(0.5, 'msg-outside', OTHER), prompt(1), answer(2, 'msg-one'), duration(3))
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        book.ingest('captain', 'paid', record, [*unassigned(state), *turns], Store(tmp_path / 'post'))
        monkeypatch.setattr(book.costs, 'present', lambda: False)
        assert book.costs.complete() == 'cost > 0'
        since = (AT + timedelta(hours=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        cost, unpriced, outside = book.spend_triple('paid', since)
        nulls = book.db.execute('SELECT COUNT(*), SUM(turn < 0) FROM turns WHERE cost IS NULL OR cost <= 0').fetchone()
        assert (unpriced, outside) == (nulls[0], nulls[1]) and outside == 1
        assert book.spend('paid', since) == (cost, unpriced)
    finally:
        book.close()
