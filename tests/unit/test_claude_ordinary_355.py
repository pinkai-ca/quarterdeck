"""Generated, structure only: Claude Code 2.1.355's ordinary bookkeeping, recognized in the forms one disposable run
measured, and held all the same. Its session-owner rows take 2.1.351's form, its route rows the exact route key set,
and its request envelope 2.1.351's key set beside base, present exactly where keep is positive, a native id equal to
the immediately prior request's id in the same session. Recognition is a record of its own: it never proves a row,
never changes what is held, and never touches ORDINARY_VERSIONS, the grouped join or any admission. Its neighbours,
malformed versions and every older release read exactly as before.
"""
from __future__ import annotations

import pytest

from quarterdeck.harness import claude, claude_background as background

from tests.contract import test_claude_own_watch as forms
from tests.unit.test_claude_ordinary_351 import S, owner, readings, request, route, turn, versioned

RECOGNIZED = '2.1.355'
NEIGHBOURS = ('2.1.354', '2.1.356', '2.1.351', '2.1.353', '2.1.331', '2.1.355-1', '2.1.355.0', '2.1.3550')


def asked(*, keep=0, base=None, ident='req-1', version=RECOGNIZED, **changes):
    row = request(version=version, keep=keep, id=ident, **changes)
    if base is not None:
        row['base'] = base
    return row


def taken(*batches):
    """One bookkeeping, fed in order; several batches read as appended reads of one record."""
    book = background.OrdinaryBookkeeping(S)
    line = 0
    for rows in batches:
        for row in rows:
            line += 1
            book.take(line, row)
    return book


# -- the sets: recognition is apart from every admission ----------------------------------------------------------

def test_recognition_is_its_own_set_and_every_admission_keeps_2_1_351_alone():
    assert background.ORDINARY_RECOGNIZED_VERSIONS == frozenset({RECOGNIZED})
    assert background.ORDINARY_VERSIONS == frozenset({'2.1.351'})
    assert background.GROUPED_RESTART_VERSIONS == frozenset({'2.1.351'})
    assert not background.ORDINARY_VERSIONS & background.ORDINARY_RECOGNIZED_VERSIONS


# -- the request envelope's measured shape --------------------------------------------------------------------------

def test_the_measured_envelope_carries_base_exactly_where_keep_is_positive():
    assert background.request_shape_355(asked(keep=0), S)
    assert background.request_shape_355(asked(keep=3, base='req-0'), S)


@pytest.mark.parametrize('change', ['base-without-keep', 'keep-without-base', 'base-not-native', 'base-not-string',
                                    'extra-key', 'missing-account', 'other-session', 'keep-negative', 'keep-boolean',
                                    'id-not-string', 'tail-item-not-string', 'not-a-request'])
def test_any_other_envelope_is_not_the_measured_shape(change):
    row = asked(keep=2, base='req-0')
    if change == 'base-without-keep':
        row = asked(keep=0, base='req-0')
    elif change == 'keep-without-base':
        del row['base']
    elif change == 'base-not-native':
        row['base'] = 'not native'
    elif change == 'base-not-string':
        row['base'] = 7
    elif change == 'extra-key':
        row['synthetic'] = 'x'
    elif change == 'missing-account':
        del row['account']
    elif change == 'other-session':
        row['sessionId'] = 'other'
    elif change == 'keep-negative':
        row = asked(keep=-1)
    elif change == 'keep-boolean':
        row = asked(keep=True, base='req-0')
    elif change == 'id-not-string':
        row['id'] = 1
    elif change == 'tail-item-not-string':
        row['tail'] = [1]
    else:
        row['type'] = 'api-request-shape'
    assert not background.request_shape_355(row, S)


@pytest.mark.parametrize('version', NEIGHBOURS)
def test_no_neighbour_or_malformed_release_takes_the_measured_shape(version):
    assert not background.request_shape_355(asked(keep=0, version=version), S)
    assert not background.request_shape_355(asked(keep=2, base='req-0', version=version), S)


def test_the_stateless_request_readers_are_unchanged_on_2_1_355():
    """main_thread_request and request_shape_351 admit nothing new: recognition lives in the bookkeeping alone."""
    assert not background.request_shape_351(asked(keep=0), S)
    assert not background.main_thread_request(asked(keep=0), S, {RECOGNIZED})
    assert not background.main_thread_request(asked(keep=2, base='req-0'), S, {RECOGNIZED})


# -- the link to the immediately prior request, in order ------------------------------------------------------------

def chain():
    return [asked(keep=0, ident='req-1'), asked(keep=1, base='req-1', ident='req-2'),
            asked(keep=2, base='req-2', ident='req-3')]


def test_a_chain_from_a_first_request_is_recognized_link_by_link():
    book = taken(chain())
    assert book.recognized == [1, 2, 3] and book.unrecognized == []


def test_a_first_request_that_carries_base_links_to_nothing():
    book = taken([asked(keep=1, base='req-0', ident='req-1')])
    assert book.recognized == [] and book.unrecognized == [1]


def test_base_must_equal_the_immediately_prior_request_not_an_earlier_one():
    rows = chain()
    rows[2]['base'] = 'req-1'  # an earlier request's id, not the immediately prior one's
    book = taken(rows)
    assert book.recognized == [1, 2] and book.unrecognized == [3]


def test_nothing_carries_over_an_unresolved_predecessor():
    rows = [asked(keep=0, ident='req-1'), asked(keep=1, base='wrong', ident='req-2'),
            asked(keep=1, base='req-2', ident='req-3')]
    book = taken(rows)
    assert book.recognized == [1] and book.unrecognized == [2, 3], 'req-2 was not resolved, so req-3 cannot link'


@pytest.mark.parametrize('between', ['2.1.351-request', '2.1.331-request', 'unversioned-request'])
def test_a_foreign_or_unversioned_request_between_breaks_the_link(between):
    if between == 'unversioned-request':
        foreign = asked(keep=0, ident='req-2')
        del foreign['version']
    else:
        foreign = asked(keep=0, ident='req-2', version=between.split('-')[0])
    book = taken([asked(keep=0, ident='req-1'), foreign, asked(keep=1, base='req-2', ident='req-3'),
                  asked(keep=1, base='req-1', ident='req-4')])
    assert 1 in book.recognized and 3 in book.unrecognized and 4 in book.unrecognized
    assert 2 not in book.recognized


def test_another_sessions_request_neither_links_nor_breaks_the_chain():
    other = asked(keep=0, ident='req-x', sessionId='other')
    book = taken([asked(keep=0, ident='req-1'), other, asked(keep=1, base='req-1', ident='req-2')])
    assert book.recognized == [1, 3] and book.unrecognized == []


def test_an_appended_read_keeps_the_prior_request():
    rows = chain()
    book = taken(rows[:1], rows[1:])
    assert book.recognized == [1, 2, 3]


def test_a_mixed_release_boundary_starts_a_fresh_chain():
    """The baseline's 2.1.331 turn, then the candidate's first request (keep 0, no base), then its linked chain."""
    book = taken([versioned('2.1.331'), asked(keep=0, ident='req-1'), asked(keep=1, base='req-1', ident='req-2')])
    assert book.recognized == [2, 3]


@pytest.mark.parametrize('version', NEIGHBOURS)
def test_a_neighbour_chain_is_never_recognized(version):
    rows = [asked(keep=0, ident='req-1', version=version), asked(keep=1, base='req-1', ident='req-2', version=version)]
    book = taken(rows)
    assert book.recognized == [] and book.unrecognized == []


# -- session-owner and route rows: recognized by a 2.1.355 witness, held all the same ------------------------------

def test_owner_and_route_rows_before_a_2_1_355_witness_are_recognized_and_still_held():
    book = taken([owner(), route(), asked(keep=0, ident='req-1')])
    assert book.recognized == [1, 2, 3]
    assert book.held() == [1, 2], 'recognized, never proved: both stay held'


def test_an_owner_or_route_out_of_form_is_unrecognized_and_held():
    book = taken([owner(extra='x'), route(extra='x'), asked(keep=0, ident='req-1')])
    assert book.unrecognized == [1, 2] and book.recognized == [3]
    assert book.held() == [2], 'as before: the route row holds, an owner of no measured form reads as ever'


def test_rows_waiting_at_the_end_are_neither_recognized_nor_released():
    book = taken([versioned(RECOGNIZED), owner(), route()])
    assert book.recognized == [] and book.held() == [2, 3]


@pytest.mark.parametrize('version', NEIGHBOURS[:5])
def test_what_is_held_is_the_same_as_before_on_every_release(version):
    """Recognition adds a record; the held lines are exactly the 2.1.351 rules' on every release."""
    rows = [owner(), route(), versioned(version), owner(), route()]
    book = taken(rows)
    assert book.recognized == []
    expected = [] if version == '2.1.351' else [1, 2]
    assert book.held()[:len(expected)] == expected


# -- the readers: the same holds, with the recognized word for recognized rows --------------------------------------

def test_a_2_1_355_turn_holds_as_before_and_names_its_recognized_rows(tmp_path):
    read = readings(tmp_path, turn(version=RECOGNIZED))
    recognized = read.found.skip_counts['bookkeeping', claude.ORDINARY_RECOGNIZED]
    unproved = read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert recognized == 2, 'the owner and route before its root, judged by its 2.1.355 rows'
    assert unproved == 2, 'the owner and route after its end wait unjudged, as before'
    assert read.state.pending_tools is None, 'held: the tools read unknown, as before'
    assert getattr(read.history, 'reason', None), 'the history refuses, as before'


@pytest.mark.parametrize('version', ('2.1.354', '2.1.356'))
def test_a_neighbour_turn_reads_exactly_as_before(tmp_path, version):
    read = readings(tmp_path, turn(version=version))
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_RECOGNIZED]
    assert read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 4
    assert read.state.pending_tools is None


def test_a_2_1_351_turn_reads_exactly_as_before(tmp_path):
    read = readings(tmp_path, turn())
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_RECOGNIZED]
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


def test_the_recognized_word_is_fixed_and_apart_from_the_unproved_one():
    assert claude.ORDINARY_RECOGNIZED == 'recognized 2.1.355 bookkeeping, held'
    assert claude.ORDINARY_UNPROVED == 'unproved 2.1.351 bookkeeping'
    assert forms.SESSION == S


# -- malformed identifiers: total, unproved, no continuity through them ---------------------------------------------

LONE_SURROGATE = '\ud800'  # what the JSON reader makes of an escaped lone surrogate: a str that cannot be encoded


def test_the_link_digest_is_only_for_a_native_id_and_never_raises():
    assert background._id_digest('req-1') is not None
    for value in (LONE_SURROGATE, 'not native', '', None, 7):
        assert background._id_digest(value) is None


@pytest.mark.parametrize('ident', [LONE_SURROGATE, 'not native', 'ab' + LONE_SURROGATE])
def test_a_request_with_a_malformed_id_is_unrecognized_and_links_nothing(ident):
    book = taken([asked(keep=0, ident=ident), asked(keep=1, base='req-1', ident='req-2')])
    assert book.recognized == [] and book.unrecognized == [1, 2], 'nothing continues through an unusable predecessor'
    assert book.held() == []


def test_a_base_that_cannot_be_encoded_is_unrecognized_without_an_exception():
    book = taken([asked(keep=0, ident='req-1'), asked(keep=1, base=LONE_SURROGATE, ident='req-2')])
    assert book.recognized == [1] and book.unrecognized == [2]


def test_after_a_malformed_gap_a_fresh_chain_is_recognized_across_an_appended_read():
    first = [asked(keep=0, ident='req-1'), asked(keep=1, base='req-1', ident=LONE_SURROGATE)]
    later = [asked(keep=1, base='req-1', ident='req-3'), asked(keep=0, ident='req-4'),
             asked(keep=1, base='req-4', ident='req-5')]
    book = taken(first, later)
    assert book.recognized == [1, 4, 5] and book.unrecognized == [2, 3]


def test_another_sessions_unproved_2_1_351_request_neither_breaks_the_chain_nor_changes_its_verdict():
    foreign = request(keep=0, id='req-x', sessionId='other')  # 2.1.351's version, another session: unproved as ever
    book = taken([asked(keep=0, ident='req-1'), foreign, asked(keep=1, base='req-1', ident='req-2')])
    assert book.recognized == [1, 3]
    assert book.held() == [2], 'the old held verdict of the other session\'s request stands'


def test_this_sessions_unproved_2_1_351_request_still_breaks_the_chain():
    malformed = request(keep=0, id='req-x', extra='x')  # 2.1.351's version, this session, out of its shape
    book = taken([asked(keep=0, ident='req-1'), malformed, asked(keep=1, base='req-1', ident='req-2')])
    assert book.recognized == [1] and book.unrecognized == [3] and book.held() == [2]


def test_the_reader_stays_total_on_a_malformed_identifier_in_a_record(tmp_path):
    rows = turn(version=RECOGNIZED) + [asked(keep=0, ident=LONE_SURROGATE),
                                       asked(keep=1, base=LONE_SURROGATE, ident='req-2')]
    read = readings(tmp_path, rows)
    # The 2.1.355 requests after the end judge its waiting owner and route too: all four recognized, all still held.
    assert read.found.skip_counts['bookkeeping', claude.ORDINARY_RECOGNIZED] == 4
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert read.state.pending_tools is None
