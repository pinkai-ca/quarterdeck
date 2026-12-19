"""Usage a Claude record holds that the reader cannot read stays unknown, and usage outside every turn stays counted.

Law: every-turn-accounted. An unreadable line, or a row the reader could not take, inside a turn is one step of
unknown usage on that turn (shown with '+', never priced as complete). An assistant row outside every open turn keeps
its usage as an unattributed ledger turn (a negative index, charged to no order), and an unreadable line there is one
unknown step. Generated rows only; Codex is unchanged.
"""

from datetime import timedelta
import json

from quarterdeck import attribution_cache, ledger as ledgermod
from quarterdeck.harness import claude, codex
from quarterdeck.harness.synthetic_record import CodexShape
from quarterdeck.harness.types import Tokens
from quarterdeck.ledger import Ledger
from quarterdeck.post import Store
from tests.contract.test_claude_2331_background import AT, SESSION, duration, prompt, row

USAGE = dict(input_tokens=10, output_tokens=5, cache_read_input_tokens=3, cache_creation_input_tokens=2)
OTHER = dict(input_tokens=7, output_tokens=4, cache_read_input_tokens=0, cache_creation_input_tokens=0)
MEASURED = claude.usage_tokens(USAGE)


def answer(second, message, usage=USAGE):
    return row('assistant', second, message=dict(
        role='assistant', id=message, type='message', model='claude-synthetic', stop_reason='end_turn',
        content=[dict(type='text', text='Synthetic answer.')], usage=usage))


def record_of(tmp_path, *parts, name='unread'):
    path = tmp_path / name / f'{SESSION}.jsonl'  # the session's own record name, as the reader expects
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w') as stream:
        for part in parts:
            stream.write(part if isinstance(part, str) else json.dumps(part) + '\n')
    return path


UNREADABLE = '{"type": "assistant", "message": {not json\n'


def unassigned(state):
    return getattr(state, 'unassigned_usage', ())


# -- inside a turn ------------------------------------------------------------------------------------------------

def test_an_unreadable_line_inside_a_turn_is_one_unknown_step_of_that_turn(tmp_path):
    state, turns = claude.read(record_of(tmp_path, prompt(0), UNREADABLE, answer(1, 'msg-one'), duration(2)))
    assert len(turns) == 1
    tokens = turns[0].tokens
    assert tokens.unmeasured == 1 and not tokens.complete  # shown with '+', never priced as complete
    assert (tokens.read_uncached, tokens.written) == (MEASURED.read_uncached, MEASURED.written)  # read steps kept
    assert unassigned(state) == ()


def test_a_row_the_reader_could_not_take_inside_a_turn_is_unknown_too(tmp_path, monkeypatch):
    original = claude._Reader.take

    def take(self, entry, *, line=None):
        if entry.get('syntheticRaise'):
            raise ValueError('generated row the reader cannot take')
        return original(self, entry, line=line)
    monkeypatch.setattr(claude._Reader, 'take', take)
    broken = dict(answer(1.5, 'msg-broken'), syntheticRaise=True)
    state, turns = claude.read(record_of(tmp_path, prompt(0), answer(1, 'msg-one'), broken, duration(2)))
    assert len(turns) == 1 and turns[0].tokens.unmeasured == 1
    assert turns[0].tokens.written == MEASURED.written  # the measured step stays, never counted twice


def test_a_whole_turn_read_cleanly_is_unchanged(tmp_path):
    state, turns = claude.read(record_of(tmp_path, prompt(0), answer(1, 'msg-one'), duration(2)))
    assert len(turns) == 1 and turns[0].tokens == MEASURED and turns[0].tokens.complete
    assert unassigned(state) == ()


# -- outside every turn --------------------------------------------------------------------------------------------

def test_an_assistant_row_outside_every_turn_keeps_its_usage_unattributed(tmp_path):
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), answer(3, 'msg-outside', OTHER), prompt(4),
            answer(5, 'msg-two'), duration(6))
    state, turns = claude.read(record_of(tmp_path, *rows))
    assert [turn.index for turn in turns] == [0, 1] and all(turn.tokens == MEASURED for turn in turns)
    (outside,) = unassigned(state)
    assert outside.index == -1 and outside.input == '' and outside.timed is False and outside.seconds is None
    assert outside.tokens == claude.usage_tokens(OTHER) and outside.model == 'claude-synthetic'
    assert outside.started == outside.ended == AT + timedelta(seconds=3)


def test_usage_outside_a_turn_never_takes_an_earlier_turns_model_or_its_price(tmp_path):
    from quarterdeck.harness.key_prices import priced
    nameless = answer(3, 'msg-outside', OTHER)
    del nameless['message']['model']
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), nameless)
    state, turns = claude.read(record_of(tmp_path, *rows))
    (outside,) = unassigned(state)
    assert turns[0].model == 'claude-synthetic' and outside.model is None
    rate = dict(currency='USD', unit='million_tokens', input=3.0, output=15.0, cache_read=0.3, cache_write=3.75)
    launch_price = dict(key_rates={'claude-synthetic': rate}, basis='key')
    assert priced(turns[0], launch_price).cost is not None  # the earlier turn is priced at its own model's rate
    assert priced(outside, launch_price).cost is None  # the unknown model stays unpriced, never at that rate


def test_repeated_rows_of_one_step_outside_a_turn_count_once(tmp_path):
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), answer(3, 'msg-outside', OTHER),
            answer(3.1, 'msg-outside', OTHER))
    state, _ = claude.read(record_of(tmp_path, *rows))
    assert [turn.tokens for turn in unassigned(state)] == [claude.usage_tokens(OTHER)]


def test_an_unreadable_line_outside_every_turn_is_one_unattributed_unknown_step(tmp_path):
    state, turns = claude.read(record_of(tmp_path, prompt(0), answer(1, 'msg-one'), duration(2), UNREADABLE))
    assert len(turns) == 1 and turns[0].tokens.complete
    (outside,) = unassigned(state)
    assert outside.tokens == Tokens.unknown() and outside.index == -1
    assert outside.started is None and outside.ended is None and outside.model is None  # nothing inferred for it


def test_a_step_seen_outside_a_turn_then_inside_one_is_counted_by_the_turn_alone(tmp_path):
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), answer(3, 'msg-shared', OTHER), prompt(4),
            answer(5, 'msg-shared', OTHER), duration(6), answer(7, 'msg-after', OTHER))
    state, turns = claude.read(record_of(tmp_path, *rows))
    assert turns[1].tokens == claude.usage_tokens(OTHER)
    first, after = unassigned(state)
    assert (first.index, first.tokens) == (-1, Tokens())  # keeps its place, empty: never counted twice
    assert (after.index, after.tokens) == (-2, claude.usage_tokens(OTHER))


def test_a_step_a_turn_counted_is_not_counted_again_outside_it(tmp_path):
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), answer(2.5, 'msg-one'))  # a late copy of the turn's step
    state, turns = claude.read(record_of(tmp_path, *rows))
    assert turns[0].tokens == MEASURED and unassigned(state) == ()


def test_an_append_reads_as_a_whole_reading_does(tmp_path):
    first = (prompt(0), answer(1, 'msg-one'), duration(2), answer(3, 'msg-outside', OTHER))
    later = (UNREADABLE, prompt(4), answer(5, 'msg-two'), duration(6))
    warm = record_of(tmp_path, *first, name='warm')
    claude.read(warm)  # cached before the append
    with warm.open('a') as stream:
        for part in later:
            stream.write(part if isinstance(part, str) else json.dumps(part) + '\n')
    cold = record_of(tmp_path, *first, *later, name='cold')
    (warm_state, warm_turns), (cold_state, cold_turns) = claude.read(warm), claude.read(cold)
    assert unassigned(warm_state) == unassigned(cold_state) and len(unassigned(cold_state)) == 2
    assert [t.tokens for t in warm_turns] == [t.tokens for t in cold_turns]


# -- the ledger ---------------------------------------------------------------------------------------------------

def test_the_ledger_counts_unassigned_usage_once_unattributed_and_reports_unknown_steps(tmp_path):
    rows = (prompt(0), answer(1, 'msg-one'), duration(2), answer(3, 'msg-outside', OTHER), UNREADABLE, prompt(4),
            answer(5, 'msg-two'), duration(6))
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    store = Store(tmp_path / 'post')
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        everything = [*unassigned(state), *turns]
        assert book.ingest('captain', 'fake', record, everything, store) == 4
        assert book.ingest('captain', 'fake', record, everything, store) == 0, 'read twice, counted once'
        stored = dict(book.db.execute('SELECT turn, order_id FROM turns WHERE record = ?', (str(record),)).fetchall())
        assert stored == {-2: ledgermod.UNATTRIBUTED, -1: ledgermod.UNATTRIBUTED, 0: stored[0], 1: stored[1]}
        (seat,) = book.rollup('seat')
        total = sum((t.tokens for t in everything), Tokens())
        assert (seat.read_cached, seat.read_uncached, seat.cache_written, seat.written) == (
            total.read_cached, total.read_uncached, total.cache_written, total.written)
        assert total.unmeasured == 1  # the unreadable line outside every turn, never zero
        assert book.db.execute('SELECT SUM(unmeasured) FROM turns').fetchone()[0] == 1
    finally:
        book.close()


def test_negative_rows_are_unattributed_and_take_no_machine_measurement(tmp_path):
    rows = (answer(0.5, 'msg-outside', OTHER), prompt(1), answer(2, 'msg-one'), duration(3))
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    (outside,) = unassigned(state)
    assert ledgermod.attribution(Store(tmp_path / 'post'), 'captain', outside) == ledgermod.UNATTRIBUTED
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        book.ingest('captain', 'fake', record, [outside, *turns], Store(tmp_path / 'post'),
                    ledgermod.Machine(2.5, 1000, 3, 4096))
        cpu = dict(book.db.execute('SELECT turn, cpu_seconds FROM turns').fetchall())
        assert cpu[-1] is None and cpu[0] == 2.5  # the conversation's own turn keeps the meter
    finally:
        book.close()


def test_the_attribution_replay_leaves_negative_rows_unassociated_and_out_of_turn_intervals(tmp_path):
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        cache = attribution_cache.Attribution(book.db)
        row_ = dict(record='synthetic', turn=-1, seat='captain', started=AT.isoformat(), ended=AT.isoformat())
        assert cache.replay_row('synthetic', row_, [row_], {'captain': []}, None, [], None) == 1
        status, reason = book.db.execute(
            'SELECT status, reason FROM turn_attribution WHERE turn = -1').fetchone()
        assert status == 'unassociated' and reason == attribution_cache.OUTSIDE_TURNS
    finally:
        book.close()


# -- what an ordinary reread after the sync can change in an existing ledger -----------------------------------------

def test_an_ordinary_reread_changes_only_the_expected_values(tmp_path):
    """Before the mend, the reader summed this turn from its read rows alone, complete, and a key price priced it;
    the step outside every turn was dropped. After the sync, an ordinary reread of the same record changes exactly:
    the turn's unmeasured count and its price (cost unknown, its price basis gone), and adds
    the negative-index rows. Its index, seat, pool, times, token sums, tools and machine figures stay."""
    from dataclasses import replace
    rows = (prompt(0), UNREADABLE, answer(1, 'msg-one'), duration(2), answer(3, 'msg-outside', OTHER))
    record = record_of(tmp_path, *rows)
    state, turns = claude.read(record)
    (turn,) = turns
    before = replace(turn, tokens=replace(turn.tokens, unmeasured=0), cost=0.25, cost_basis='key', cost_steps=())
    store = Store(tmp_path / 'post')
    book = Ledger(tmp_path / 'ledger.sqlite')
    try:
        assert book.ingest('captain', 'fake', record, [before], store, ledgermod.Machine(2.5, 1000, 3, 4096)) == 1
        columns = [c[1] for c in book.db.execute('PRAGMA table_info(turns)')]
        old = dict(zip(columns, book.db.execute('SELECT * FROM turns WHERE turn = 0').fetchone()))
        old_cost = book.db.execute('SELECT recorded_cost, cost_basis FROM turn_costs WHERE turn = 0').fetchone()
        assert (old['cost'], old['unmeasured'], old_cost) == (0.25, 0, (None, 'key'))  # as key_prices.priced files it
        # the reread after the sync: the reader's own turns, priced as the service prices them (an incomplete turn
        # gets no price), and its unassigned usage
        assert book.ingest('captain', 'fake', record, [*unassigned(state), turn], store) == 2
        new = dict(zip(columns, book.db.execute('SELECT * FROM turns WHERE turn = 0').fetchone()))
        changed = {name for name in columns if old[name] != new[name]}
        assert changed == {'cost', 'unmeasured'}, changed
        assert (new['cost'], new['unmeasured']) == (None, 1)
        assert book.db.execute('SELECT recorded_cost, cost_basis FROM turn_costs WHERE turn = 0').fetchone() == (
            None, None)  # no price for an incomplete turn: its cost no longer counts as known
        added = book.db.execute('SELECT turn, order_id, unmeasured FROM turns WHERE turn < 0').fetchall()
        assert added == [(-1, ledgermod.UNATTRIBUTED, 0)]
        assert book.db.execute('SELECT COUNT(*) FROM turns').fetchone()[0] == 2  # nothing deleted, nothing doubled
    finally:
        book.close()


# -- Codex is unchanged ---------------------------------------------------------------------------------------------

def test_codex_reading_is_unchanged(tmp_path):
    shape = CodexShape(tmp_path / 'codex', tmp_path, 'generated-session', 'generated-model')
    shape.begin('generated input', 'generated-model', 'high')
    shape.end('generated reply')
    before = codex.turns(shape.path)
    state = codex.state(shape.path)
    assert getattr(state, 'unassigned_usage', ()) == ()
    with shape.path.open('a') as stream:
        stream.write('{not json\n')
    assert [t.index for t in codex.turns(shape.path)] == [t.index for t in before]
