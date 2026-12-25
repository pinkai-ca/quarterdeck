"""Synthetic ordinary bookkeeping only. No request, delivery or restart admission follows from these rows."""
import json

import pytest

from quarterdeck.harness import after_turn, claude, claude_background as background
from tests.contract import test_claude_own_watch as forms
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_2331_launch_history_cache import modes
from tests.unit.test_claude_grouped_restart import COST, Untouchable
from tests.unit.test_claude_ordinary_351 import S, block, end, owner, readings, request, route, turn, versioned
from tests.unit.test_claude_ordinary_355 import taken

NEW = '2.1.358'


def test_only_the_next_ordinary_row_can_resolve_a_prefix():
    book = taken([owner(), route(Untouchable())])
    assert book.held() == [1, 2]
    book.take(3, versioned(NEW))
    assert book.held() == []
    assert not book.recognized and not book.unrecognized
    assert taken([end(NEW), owner(), route()]).held() == [2, 3]
    assert after_turn._blocks('claude', end(NEW), block()) is not None


@pytest.mark.parametrize('witness', [
    versioned('2.1.355'), versioned('2.1.357'), versioned('2.1.359'), versioned(NEW + '.0'),
    dict(versioned(NEW), version=[NEW]), dict(versioned(NEW), sessionId='other'),
    dict(versioned(NEW), isSidechain=True), dict(versioned(NEW), isSidechain=0),
    dict(versioned(NEW), type='unlisted'), dict(versioned(NEW), queueTranscriptOnly=True),
    end(NEW), request(version=NEW),
])
def test_no_other_release_or_unmeasured_context_proves_the_pair(witness):
    assert taken([owner(), route(), witness]).held()[:2] == [1, 2]


def test_conflicting_release_or_later_good_row_cannot_erase_a_hold():
    assert taken([end('2.1.351'), owner(), route(), versioned(NEW)]).held() == [2, 3]
    assert taken([end(NEW), owner(), route(), versioned('2.1.351')]).held() == [2, 3]
    assert taken([owner(), route(), versioned('2.1.357'), versioned(NEW)]).held() == [1, 2]


LONG = [*block(), route()]
SHORT = [block()[0], route(), route()]
CHECKPOINT = [*SHORT, dict(COST)]


@pytest.mark.parametrize('suffix', [LONG, SHORT, CHECKPOINT])
def test_exact_endings_confirm_only_the_waiting_rows(tmp_path, suffix):
    rows = turn(version=NEW)[:-len(block())]
    book = taken([linked(), end(NEW)], suffix[:-1], suffix[-1:])
    assert book.held() == [1] and book.pending
    opaque = [route(Untouchable()) if row['type'] == background.ROUTE_KIND else row for row in suffix]
    assert not taken([end(NEW)], opaque).held()
    assert after_turn._blocks('claude', end(NEW), suffix) is not None
    plain = readings(tmp_path / 'plain', rows)
    actual = readings(tmp_path / 'suffix', rows + suffix)
    assert actual.found.skip_counts == plain.found.skip_counts
    assert actual.state.pending_tools == plain.state.pending_tools
    assert getattr(actual.history, 'reason', None) == getattr(plain.history, 'reason', None)


@pytest.mark.parametrize('suffix', [LONG, SHORT])
def test_every_incomplete_ending_with_bookkeeping_waits(suffix):
    for size in range(len(suffix)):
        book = taken([end(NEW)], suffix[:size])
        assert book.held() == [line for line, *_ in book.pending]
    for index, row in enumerate(suffix):
        for damage in (dict(sessionId='other'), dict(extra=True), dict(version=NEW)):
            damaged = [*suffix[:index], dict(row, **damage), *suffix[index + 1:]]
            assert taken([end(NEW)], damaged).held()
    assert taken([end(NEW)], suffix, [route()]).held()
    assert taken([end(NEW)], suffix, [forms.queue('enqueue', 4)]).held()
    assert taken([end(NEW)], suffix, [dict(versioned(NEW), queueTranscriptOnly=True)]).held()
    assert taken([end(NEW)], suffix, [versioned('2.1.351')]).held()
    assert taken([end(NEW)], suffix, [versioned('2.1.355')]).recognized
    assert not taken([end(NEW)], suffix, [versioned(NEW)]).held()


def test_no_substitution_for_the_exact_end_link_fields_order_or_checkpoint():
    for change in (dict(isSidechain=True), dict(isSidechain=0), dict(sessionId='other'), dict(version='2.1.355'),
                   dict(uuid='other'), dict(timestamp=None), dict(queueTranscriptOnly=True)):
        assert taken([dict(end(NEW), **change)], SHORT).held()
    for index, key in enumerate(('lastPrompt', 'customTitle', 'agentName', 'mode', 'permissionMode', 'via', 'atis')):
        row = dict(LONG[index])
        row['other'] = row.pop(key)
        assert taken([end(NEW)], LONG[:index], [row], LONG[index + 1:]).held()
        assert taken([end(NEW)], LONG[:index], [dict(LONG[index], **{key: 1})], LONG[index + 1:]).held()
    assert taken([end(NEW)], LONG[:2], LONG[2:4][::-1], LONG[4:]).held()
    assert taken([end(NEW)], LONG, [COST]).held()
    for extra in (dict(COST, sessionId='other'), dict(COST, extra=True), dict(COST, totalCostUSD=False),
                  dict(versioned(NEW), isSidechain=True), forms.queue('dequeue', 5)):
        assert taken([end(NEW)], SHORT, [extra]).held() == [3, 4]
    assert taken([end(NEW)], CHECKPOINT, [COST]).held() == [3, 4]
    book = taken([end(NEW)], SHORT[:2])
    book.take(5, route())
    assert book.held() == [3, 5]


@pytest.mark.parametrize('bad', [
    owner(via=1), owner(extra=True), owner(sessionId='other'), route(sessionId='other'),
    route(provider=[]), route(extra=True), {k: v for k, v in route().items() if k != 'credential'},
])
def test_wrong_shape_or_session_stays_held_beside_an_exact_pair(bad):
    assert taken([bad, owner(), route(), versioned(NEW)]).held() == [1]


def test_six_exact_rows_do_not_settle_two_mismatched_requests():
    rows = [owner(), route(), versioned(NEW)] * 3
    mismatch = request(version=NEW, keep=1, base='req-1')
    book = taken(rows, [mismatch, request(version=NEW, thread=[]), versioned(NEW)])
    assert book.held() == [10, 11]
    assert not book.recognized and not book.unrecognized
    assert not background.request_shape_351(request(version=NEW), S)
    assert not background.request_shape_355(mismatch, S)
    assert not background.main_thread_request(request(version=NEW), S, {NEW})


def test_a_request_mismatch_and_an_unknown_kind_hold_independently(tmp_path):
    rows = turn(version=NEW)[:-len(block())]
    clean = readings(tmp_path / 'pair', rows)
    assert not clean.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    mismatch = request(version=NEW, keep=1, base='req-1')
    unknown = dict(type='unlisted', sessionId=S)
    for index, (extra, count) in enumerate([([mismatch], 1), ([unknown], 0), ([mismatch, unknown], 1)]):
        read = readings(tmp_path / str(index), rows + extra)
        assert read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == count
        assert read.state.pending_tools is None
        assert getattr(read.history, 'reason', None)


def test_an_ordinary_pair_and_measured_requests_preserve_the_same_turn(tmp_path):
    rows = turn(version=NEW)[:-len(block())]
    plain = readings(tmp_path / 'plain', rows[-3:])
    measured = readings(tmp_path / 'measured', rows[:-2] + [start(), linked()] + rows[-2:])
    assert measured.found.skip_counts == plain.found.skip_counts
    assert [entry.text for entry in measured.found] == [entry.text for entry in plain.found]
    assert measured.state.pending_tools == plain.state.pending_tools
    assert measured.state.turns == plain.state.turns
    assert getattr(measured.history, 'reason', None) == getattr(plain.history, 'reason', None)


@pytest.mark.parametrize('deciding', [
    versioned(NEW), forms.row('assistant', 2, NEW), forms.row('attachment', 2, NEW),
    forms.row('system', 2, NEW, subtype='compact_boundary'),
    dict(type='api-request-shape', version=NEW, sessionId=S),
])
def test_only_measured_ordinary_kinds_can_resolve_exact_rows(deciding):
    assert taken([owner(), route(), deciding]).held() == []
    assert taken([owner(), route(), dict(deciding, version='2.1.357')]).held() == [1, 2]


def start(ident='first'):
    return request(version=NEW, id=ident)


def linked(base='first', ident='second'):
    return request(version=NEW, id=ident, keep=1, base=base)


def test_only_the_immediate_predecessor_links_and_zero_keep_resets():
    rows = [start(), linked(), linked('second', 'third'), start('reset'), linked('reset', 'next')]
    book = taken(rows[:1], rows[1:4], rows[4:])
    assert not book.held() and not book.recognized and not book.unrecognized
    assert taken([start(), linked(), linked('first', 'third')]).held() == [3]
    assert taken([start(), start('reset'), linked()]).held() == [3]
    assert taken([linked(), start(), linked()]).held() == [1]


@pytest.mark.parametrize('change', [
    dict(keep=True), dict(keep=-1), dict(keep=0), dict(base='bad value'), dict(base=None),
    dict(id='bad value'), dict(id='first'), dict(id=[]), dict(timestamp=[]), dict(querySource='other'), dict(tail=[]),
    dict(tail=['bad']), dict(shapeHash='bad'), dict(requestDigest='bad'), dict(cacheControl={}),
    dict(account=None), dict(thread=[]), dict(params=[]), dict(echoWireToolInputs=0), dict(extra=True),
])
def test_a_malformed_request_cannot_continue_or_supply_a_link(change):
    bad = dict(linked(), **change)
    book = taken([start(), bad, linked('second', 'third'), start('reset'), linked('reset', 'next')])
    assert book.held() == [2, 3]


@pytest.mark.parametrize('key', ['base', 'thread', 'echoWireToolInputs', 'account', 'id', 'sessionId', 'version'])
def test_incomplete_requests_cannot_be_bridged(key):
    bad = linked()
    del bad[key]
    assert taken([start(), bad, linked()]).held() == [2, 3]


@pytest.mark.parametrize('version', ['2.1.351', '2.1.355', '2.1.357', '2.1.359', NEW + '-rc'])
def test_no_cross_release_link_in_either_direction(version):
    other = dict(start(), version=version)
    assert taken([other, linked()]).held() == [2]
    assert taken([start(), other, linked()]).held() == [3]
    assert taken([start(), versioned(version), linked()]).held() == [3]
    book = taken([start(), dict(linked(), version=version)])
    assert book.held() == ([2] if version == '2.1.351' else [])
    assert not book.recognized
    assert book.unrecognized == ([2] if version == '2.1.355' else [])


def test_a_foreign_request_is_held_and_never_supplies_this_sessions_link():
    foreign = dict(start('foreign'), sessionId='elsewhere')
    assert taken([start(), foreign, linked()]).held() == [2]
    assert taken([start(), foreign, linked('foreign')]).held() == [2, 3]


def test_cached_and_fresh_receipts_agree_at_each_append(tmp_path):
    rows = turn(version=NEW)
    initial, reply = rows[7:8], rows[8]
    record = forms.record(tmp_path / 'cached', initial)
    claude.inputs(record)
    for index, (row, count) in enumerate([(owner(), 1), (route(), 2), (reply, 0), (start(), 0), (linked(), 0),
                                           (linked(), 1), (start(), 1), (linked(), 1), (rows[9], 1),
                                           (owner(), 2), (route(), 3)]):
        initial.append(row)
        with record.open('a') as stream:
            stream.write(json.dumps(row) + '\n')
        cached = claude.inputs(record)
        fresh = claude.inputs(forms.record(tmp_path / str(index), initial))
        assert cached.skip_counts == fresh.skip_counts
        assert cached.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == count


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
def test_unbound_receipts_rewalk_only_for_decisions_and_existing_reasons(tmp_path, monkeypatch, mode, keep_rows):
    modes(monkeypatch, mode, keep_rows)
    root, reply, closing = turn(version=NEW)[7:10]
    rows = [root]
    record = forms.record(tmp_path / 'cached', rows)
    original = claude._recorded_inputs
    walks = []

    def counted(path, *args, **kwargs):
        if path == record:
            walks.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(claude, '_recorded_inputs', counted)
    claude.inputs(record)
    assert len(walks) == 1

    def append(batch, count, *, rewalk=True, binding=claude.UNBOUND):
        rows.extend(batch)
        write(record, batch, 'a')
        before = len(walks)
        cached = claude.inputs(record, binding)
        assert len(walks) == before + int(rewalk)
        fresh = claude.inputs(forms.record(tmp_path / str(len(rows)), rows), binding)
        assert cached == fresh and cached.diagnostics() == fresh.diagnostics()
        assert cached.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == count

    append([reply], 0, rewalk=False)
    append([closing, *SHORT[:1]], 0, rewalk=False)
    append([route()], 1)
    append([route()], 0)
    append([COST], 0)
    append([block()[1]], 2)  # normally inert, but breaks the short proof
    append([dict(reply, isSidechain=True)], 2, rewalk=False)
    append([reply], 0)
    append([reply, reply], 0, rewalk=False)
    append([owner(), route(), reply], 0)
    append([start()], 0)
    append([closing, *LONG], 0)
    append([dict(reply, version='2.1.351')], 3)
    append([reply], 3, rewalk=False)
    append([dict(reply, version='2.1.331')], 3)
    bound = claude.eligibility.Binding(NEW, '0' * 64, {'root-turn'})
    claude.inputs(record, bound)
    append([reply], 3, binding=bound)


@pytest.mark.parametrize('deciding', [dict(versioned(NEW), queueTranscriptOnly=True), end(NEW),
                                     forms.row('assistant', 4, '2.1.355'), forms.row('assistant', 4, '2.1.359')])
def test_a_provisionally_proved_block_is_still_pending_on_append(tmp_path, deciding):
    rows = [end(NEW), *CHECKPOINT]
    path = forms.record(tmp_path / 'cached', rows)
    assert not claude.inputs(path).skip_counts
    for index, extra in enumerate(([forms.queue('dequeue', 4)], [deciding], [versioned(NEW)])):
        rows.extend(extra)
        write(path, extra, 'a')
        cached = claude.inputs(path)
        fresh = claude.inputs(forms.record(tmp_path / str(index), rows))
        assert cached.diagnostics() == fresh.diagnostics()
        assert sum(n for (kind, _), n in cached.skip_counts.items() if kind == 'bookkeeping') == 2


def test_an_older_end_proof_and_a_rebuilt_cache_reconsider_new_witnesses(tmp_path):
    rows = [end('2.1.351'), owner(), route()]
    path = forms.record(tmp_path, rows)
    assert not claude.inputs(path).skip_counts
    reply = turn(version=NEW)[8]
    write(path, [reply], 'a')
    assert claude.inputs(path).skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 2
    write(path, [end(NEW), *SHORT])
    assert not claude.inputs(path).skip_counts
    with path.open('a') as stream:
        stream.write(json.dumps(COST))
    assert claude.inputs(path).skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 2
    with path.open('a') as stream:
        stream.write('\n')
    assert not claude.inputs(path).skip_counts
    write(path, [dict(reply, version='2.1.351')], 'a')
    assert claude.inputs(path).skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 2
