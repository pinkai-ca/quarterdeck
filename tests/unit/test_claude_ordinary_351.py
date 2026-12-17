"""Generated, structure only: 2.1.351's ordinary bookkeeping, as one ordinary turn's census measured it (kinds, key
sets and value types; no value of a record). An api-request-route row is neutral bookkeeping; session-owner gains
'via'; the request envelope gains 'account', 'echoWireToolInputs' and 'thread'. Each is read on 2.1.351 itself, in its
exact key set, of the record's own session. The two versionless forms are proved by the versioned rows around them;
an unresolved prefix, or one followed by another release, holds. The route row's credential is opaque: its key's
presence alone is checked, and no test gives it a value (None in a record, an object that refuses every use in
memory). Every older release reads as before.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import after_turn, claude, claude_background as background

from tests.contract import test_claude_own_watch as forms
from tests.unit.test_claude_grouped_restart import PRODUCTION, Untouchable

NEW = '2.1.351'
S = forms.SESSION
H = '1' * 64


def route(credential=None, **changes):
    row = dict(type='api-request-route', sessionId=S, credential=credential, provider='synthetic')
    row.update(changes)
    return row


def owner(**changes):
    row = dict(type='session-owner', sessionId=S, accountUuid='a', organizationUuid='o', via='v')
    row.update(changes)
    return row


def block(*, credential=None, leaf=forms.END):
    """The census's after-turn block: last-prompt, the six session rows with session-owner's 'via', then a route."""
    return [dict(type='last-prompt', sessionId=S, lastPrompt='x', leafUuid=leaf),
            dict(type='custom-title', sessionId=S, customTitle='t'),
            dict(type='agent-name', sessionId=S, agentName='n'),
            dict(type='mode', sessionId=S, mode='m'), dict(type='permission-mode', sessionId=S, permissionMode='p'),
            owner(), dict(type='atis-latch', sessionId=S, atis='l'), route(credential)]


def request(**changes):
    row = dict(type='api-request', sessionId=S, id='synthetic-request', timestamp=forms.stamp(5), version=NEW,
               querySource='repl_main_thread', shapeHash=H, params={}, keep=0, tail=[H], cacheControl=[],
               requestDigest=H, account='a', echoWireToolInputs=False, thread={})
    row.update(changes)
    return row


# -- the measured forms -------------------------------------------------------------------------------------------

def test_a_route_row_is_read_by_its_key_set_and_never_by_its_credential():
    assert background.route_row(route(Untouchable()), S), 'the opaque value is never used'
    for value in (None, 0, [], {}):
        assert background.route_row(route(value), S), 'presence alone: no type of it is asked'


@pytest.mark.parametrize('change', ['missing-credential', 'added-key', 'other-session', 'provider-type', 'other-kind'])
def test_any_other_route_form_is_not_bookkeeping(change):
    row = route(Untouchable())
    if change == 'missing-credential':
        del row['credential']
    elif change == 'added-key':
        row['synthetic'] = 'x'
    elif change == 'other-session':
        row['sessionId'] = 'other'
    elif change == 'provider-type':
        row['provider'] = 1
    else:
        row['type'] = 'api-request-rout'
    assert not background.route_row(row, S)


def test_session_owner_is_read_in_its_measured_2_1_351_form_only():
    assert background.owner_row_351(owner(), S)
    earlier = owner()
    del earlier['via']
    assert not background.owner_row_351(earlier, S), 'the earlier form is read as ever, elsewhere'
    assert not background.owner_row_351(owner(extra='x'), S) and not background.owner_row_351(owner(via=1), S)


def test_the_2_1_351_request_envelope_reads_only_where_the_reading_admits_that_release():
    assert background.main_thread_request(request(), S, {NEW})
    assert not background.main_thread_request(request(), S), 'the default set is 2.1.331 alone'
    older = {key: value for key, value in request().items() if key not in ('account', 'echoWireToolInputs', 'thread')}
    assert not background.main_thread_request(older, S, {NEW}), "2.1.331's key set is not 2.1.351's"
    assert background.main_thread_request(dict(older, version='2.1.331'), S), '2.1.331 reads as ever'
    for change in (dict(thread=[]), dict(echoWireToolInputs=0), dict(querySource='other'), dict(sessionId='other')):
        assert not background.main_thread_request(request(**change), S, {NEW})
    missing = request()
    del missing['account']
    assert not background.main_thread_request(missing, S, {NEW})


# -- proved by place ------------------------------------------------------------------------------------------------

def bookkeeping(rows):
    taken = background.OrdinaryBookkeeping(S)
    for line, row in enumerate(rows, 1):
        taken.take(line, row)
    return taken.held()


def versioned(version):
    return forms.row('user', 1, version, uuid=f'root-{version}', message=dict(role='user', content='x'))


def test_a_prefix_is_held_until_a_2_1_351_row_proves_it():
    prefix = [owner(), route()]
    assert bookkeeping(prefix) == [1, 2], 'an unresolved prefix holds'
    assert bookkeeping([*prefix, versioned(NEW)]) == []
    assert bookkeeping([*prefix, versioned('2.1.331')]) == [1, 2], 'another release never proves it'


def test_a_trailing_block_is_proved_only_by_a_2_1_351_turn_end_and_judged_again_by_the_next_row():
    assert bookkeeping([end(NEW), owner(), route()]) == []
    assert bookkeeping([end('2.1.331'), owner(), route()]) == [2, 3]
    assert bookkeeping([end(NEW), route(), versioned('2.1.331')]) == [2]


@pytest.mark.parametrize('between', ['root', 'other-session-end', 'sidechain-end', 'unrelated-row'])
def test_no_unrelated_versioned_row_proves_bookkeeping(between):
    """Only the session's own 2.1.351 turn end, followed by nothing but the measured after-end rows, proves a block
    that no later row has judged yet."""
    if between == 'root':
        rows = [versioned(NEW), route()]  # a 2.1.351 row, but no turn's end
    elif between == 'other-session-end':
        rows = [dict(end(NEW), sessionId='other'), route()]
    elif between == 'sidechain-end':
        rows = [dict(end(NEW), isSidechain=True), route()]
    else:
        rows = [end(NEW), dict(type='data-flow-records', sessionId=S, v=1, records=[]), route()]
    assert bookkeeping(rows) == [len(rows)]


# -- after a turn ---------------------------------------------------------------------------------------------------

def end(version):
    return forms.row('system', 3, version, subtype='turn_duration', uuid=forms.END)


def test_the_2_1_351_block_after_its_turn_end_is_whole_and_its_credential_untouched():
    assert after_turn._blocks('claude', end(NEW), block(credential=Untouchable())) is None


@pytest.mark.parametrize('change', ['earlier-release', 'no-route', 'owner-without-via', 'added-key', 'no-credential'])
def test_any_other_block_after_a_turn_refuses_as_before(change):
    rows, closing = block(), end(NEW)
    if change == 'earlier-release':
        closing = end('2.1.331')
    elif change == 'no-route':
        rows = rows[:-1]
    elif change == 'owner-without-via':
        del rows[5]['via']
    elif change == 'added-key':
        rows[-1]['extra'] = 'x'
    else:
        del rows[-1]['credential']
    assert after_turn._blocks('claude', closing, rows) is not None


# -- the readers, under an admitted 2.1.351 binding -----------------------------------------------------------------

def turn(*, routes=True, version=NEW):
    """One ordinary turn in the census's order (its pre-root block, the root, the reply, the end and its block),
    with or without its route rows."""
    head = [dict(type='custom-title', sessionId=S, customTitle='t'),
            dict(type='agent-name', sessionId=S, agentName='n'),
            dict(type='mode', sessionId=S, mode='m'), dict(type='permission-mode', sessionId=S, permissionMode='p'),
            owner(), dict(type='atis-latch', sessionId=S, atis='l')]
    head += [route()] if routes else []
    root = forms.typed(1, 'ordinary-prompt', 'An ordinary input.')
    root.update(version=version, uuid='ordinary-root', parentUuid=None)  # a native first root: its parent null
    reply = forms.row('assistant', 2, version, uuid='ordinary-reply', parentUuid='ordinary-root',
                      message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done.')]))
    closing = forms.row('system', 3, version, subtype='turn_duration', uuid=forms.END, parentUuid='ordinary-reply')
    tail = block()
    if not routes:
        tail = tail[:-1]
    return [*head, root, reply, closing, *tail]


def readings(tmp_path, rows):
    path = forms.record(tmp_path, rows)
    found = claude.inputs(path, PRODUCTION)
    return SimpleNamespace(found=found, state=claude.read_bound(path, PRODUCTION)[0],
                           history=claude.compactions(path, PRODUCTION))


def test_the_route_rows_of_an_ordinary_turn_change_no_reading(tmp_path):
    with_routes = readings(tmp_path / 'with', turn())
    without = readings(tmp_path / 'without', turn(routes=False))
    assert not with_routes.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert not with_routes.found.skip_counts['unknown', 'unknown row kind']
    assert dict(with_routes.found.skip_counts) == dict(without.found.skip_counts)
    assert [item.text for item in with_routes.found] == [item.text for item in without.found]
    assert with_routes.state.pending_tools == without.state.pending_tools
    assert with_routes.state.turns == without.state.turns
    assert getattr(with_routes.history, 'reason', None) == getattr(without.history, 'reason', None)


def earlier_turn():
    """A turn of the launch before, on 2.1.331: the record a restart onto 2.1.351 continues."""
    root = forms.typed(-3, 'earlier-prompt', 'An earlier input.')
    root.update(uuid='earlier-root', parentUuid=None)  # a native first root: its parent null (claude.py:1439)
    reply = forms.row('assistant', -2, '2.1.331', uuid='earlier-reply', parentUuid='earlier-root',
                      message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Done.')]))
    return [root, reply, forms.row('system', -1, '2.1.331', subtype='turn_duration', uuid='earlier-end',
                                   parentUuid='earlier-reply')]


def test_an_unresolved_prefix_holds_and_its_2_1_351_root_resolves_it(tmp_path):
    rows = earlier_turn() + turn()
    held = readings(tmp_path / 'prefix', rows[:10])  # the earlier turn, then the new launch's block before its root
    assert held.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 2  # its session-owner and its route
    assert held.state.pending_tools is None
    resolved = readings(tmp_path / 'root', rows[:11])
    assert not resolved.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


def test_bookkeeping_followed_by_another_release_holds_in_every_reader(tmp_path):
    rows = earlier_turn() + turn()
    rows[10]['version'] = '2.1.331'  # the root that would prove the block is of another release
    read = readings(tmp_path, rows)
    assert read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] >= 1
    assert read.state.pending_tools is None
    assert getattr(read.history, 'reason', None)


def test_each_append_reads_held_only_while_the_new_launchs_block_is_unproved(tmp_path):
    rows = earlier_turn() + turn()
    for size in range(3, len(rows) + 1):
        read = readings(tmp_path / str(size), rows[:size])
        unresolved = size <= 10 and any(background.route_row(row, S) or background.owner_row_351(row, S)
                                        for row in rows[:size])
        assert bool(read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]) == unresolved, size


def test_a_2_1_351_form_after_an_earlier_release_turn_is_never_bookkeeping_of_that_release(tmp_path):
    read = readings(tmp_path, earlier_turn() + [owner(), route()])
    assert read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] == 2
    assert read.state.pending_tools is None


def test_older_releases_read_their_own_bookkeeping_as_ever(tmp_path):
    earlier = dict(type='session-owner', sessionId=S, accountUuid='a', organizationUuid='o')
    read = readings(tmp_path, earlier_turn() + [earlier])
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert background.OrdinaryBookkeeping(S).take(1, earlier) is False


# -- malformed versions: never hashed, never admitted -------------------------------------------------------------

MALFORMED = ([NEW], {'v': NEW}, 2351, None)


@pytest.mark.parametrize('version', MALFORMED)
def test_a_malformed_end_version_never_raises_nor_selects_the_2_1_351_block(version):
    closing = end(NEW)
    closing['version'] = version
    assert after_turn._blocks('claude', closing, block()) is not None, 'the earlier block, which this is not'
    assert after_turn._blocks('claude', closing, []) is None, 'an empty tail as ever'
    codex = dict(type='event_msg', payload=dict(type='task_complete'), version=version)
    assert after_turn._blocks('codex', codex, []) is None
    assert after_turn._blocks('codex', codex, [dict(type='x')]) is not None, 'another program as before'


@pytest.mark.parametrize('version', MALFORMED)
def test_a_malformed_version_is_never_2_1_351_at_any_new_site(version):
    assert not background.literal(version, background.ORDINARY_VERSIONS)
    assert not background.main_thread_request(request(version=version), S, {NEW})
    taken = background.OrdinaryBookkeeping(S)
    assert taken.take(1, route()) and taken.take(2, dict(versioned(NEW), version=version)) is False
    assert taken.held() == [1], 'a malformed row proves nothing'
    joiner = background.GroupedRestart(SimpleNamespace(session=S, tasks={}, unknown_calls=set(),
                                                       seen=lambda task, at: None))
    turn_end = forms.row('system', 3, version, subtype='turn_duration', uuid=forms.END)
    assert joiner.take(turn_end, forms.AT, queue_empty=True) is False and joiner.phase == 'idle'
    from quarterdeck.harness import claude_watch
    assert claude_watch.grouped_proof((), version, forms.AT, forms.AT, True) == frozenset()


# -- full readers: nothing of these kinds passes unseen on 2.1.351 -------------------------------------------------

def held_everywhere(read):
    assert read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED] >= 1
    assert read.state.pending_tools is None
    reason = getattr(read.history, 'reason', None)
    assert reason and 'native origin missing' not in reason  # held by the bookkeeping, never by a malformed root


@pytest.mark.parametrize('change', ['owner-added-key', 'owner-other-session', 'owner-older-form', 'owner-via-type'])
def test_a_session_owner_other_than_the_measured_one_after_a_2_1_351_end_holds_every_reader(tmp_path, change):
    rows = turn()
    row = next(item for item in reversed(rows) if item.get('type') == 'session-owner')
    if change == 'owner-added-key':
        row['extra'] = 'x'
    elif change == 'owner-other-session':
        row['sessionId'] = 'other'
    elif change == 'owner-older-form':
        del row['via']
    else:
        row['via'] = 1
    held_everywhere(readings(tmp_path, rows))


@pytest.mark.parametrize('change', ['added-key', 'missing-account', 'other-session', 'thread-type'])
def test_a_2_1_351_request_other_than_the_measured_one_holds_every_reader(tmp_path, change):
    rows = turn()
    bad = request()
    if change == 'added-key':
        bad['extra'] = 'x'
    elif change == 'missing-account':
        del bad['account']
    elif change == 'other-session':
        bad['sessionId'] = 'other'
    else:
        bad['thread'] = []
    rows.insert(8, bad)  # after the root, inside its turn
    held_everywhere(readings(tmp_path, rows))


def test_the_measured_request_inside_the_turn_holds_nothing(tmp_path):
    rows = turn()
    rows.insert(8, request())
    read = readings(tmp_path, rows)
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


def test_an_older_session_owner_on_an_older_release_reads_as_ever(tmp_path):
    older = dict(type='session-owner', sessionId=S, accountUuid='a', organizationUuid='o')
    other = dict(older, sessionId='other')
    read = readings(tmp_path, earlier_turn() + [older, other])
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    assert not getattr(read.history, 'reason', None)


def test_a_prefix_with_no_version_yet_holds_every_reader(tmp_path):
    rows = [forms.queue('dequeue', 0), owner(), route()]  # no versioned row at all yet
    held_everywhere(readings(tmp_path, rows))


# -- no value kept; only a valid witness judges; a request with no version on a 2.1.351 turn --------------------

def test_the_bookkeeping_keeps_no_row_and_no_opaque_value():
    opaque = Untouchable()
    taken = background.OrdinaryBookkeeping(S)
    assert taken.take(1, route(opaque)) is True and taken.take(2, owner()) is False

    def kept(value, seen=()):
        if value is opaque:
            return True
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(kept(item) for item in value)
        if isinstance(value, dict):
            return any(kept(item) for item in value.values())
        return False
    assert not kept(vars(taken)), 'neither the row nor its credential stays in the reading'
    assert all(type(flag) in (int, bool) for entry in taken.pending for flag in entry)


@pytest.mark.parametrize('witness', ['other-session', 'added-key', 'missing-account'])
def test_a_request_that_is_not_a_valid_witness_proves_nothing(witness):
    bad = request()
    if witness == 'other-session':
        bad['sessionId'] = 'other'
    elif witness == 'added-key':
        bad['extra'] = 'x'
    else:
        del bad['account']
    assert bookkeeping([route(), owner(), bad]) == [1, 2, 3], 'the waiting rows still wait, and the request holds'
    assert bookkeeping([route(), owner(), request()]) == [], 'the measured request is a witness'


def unversioned_request():
    row = request()
    del row['version']
    return row


def test_a_request_without_a_version_holds_on_a_2_1_351_turn_and_reads_as_ever_elsewhere():
    assert bookkeeping([versioned(NEW), unversioned_request()]) == [2]
    assert bookkeeping([versioned(NEW), dict(request(), version=[NEW])]) == [2], 'a malformed version is none'
    assert bookkeeping([versioned('2.1.331'), unversioned_request()]) == []
    assert bookkeeping([unversioned_request()]) == [], 'with no witness yet, as ever'


def test_a_request_without_a_version_in_a_2_1_351_turn_holds_every_reader_and_not_in_an_older_one(tmp_path):
    rows = turn()
    rows.insert(8, unversioned_request())
    held_everywhere(readings(tmp_path / 'new', rows))
    older = earlier_turn()
    older.insert(1, unversioned_request())
    read = readings(tmp_path / 'older', older)
    assert not read.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


# -- real cached reads: appended and cold agree -------------------------------------------------------------------

def summary(read):
    return (sorted((key, count) for key, count in read.found.skip_counts.items()),
            [item.text for item in read.found], read.state.pending_tools, getattr(read.history, 'reason', None))


def appended(tmp_path, rows, extra):
    """Read ROWS (seeding every cache), append EXTRA to the same record and read again; then read the same rows cold,
    from a record no reading has seen."""
    path = forms.record(tmp_path / 'warm', rows)
    readings(tmp_path / 'warm', rows)  # the record as written: its readings now cached
    with path.open('a') as stream:
        stream.write(''.join(json.dumps(entry) + '\n' for entry in extra))
    warm = SimpleNamespace(found=claude.inputs(path, PRODUCTION), state=claude.read_bound(path, PRODUCTION)[0],
                           history=claude.compactions(path, PRODUCTION))
    cold = readings(tmp_path / 'cold', [*rows, *extra])
    return warm, cold


@pytest.mark.parametrize('extra', ['missing-id', 'missing-version', 'added-key', 'measured'])
def test_an_appended_request_reads_again_and_agrees_with_a_cold_read(tmp_path, extra):
    row = request()
    if extra == 'missing-id':
        del row['id']
    elif extra == 'missing-version':
        del row['version']
    elif extra == 'added-key':
        row['extra'] = 'x'
    warm, cold = appended(tmp_path, turn(), [row])
    assert summary(warm) == summary(cold)
    assert bool(warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]) == (extra != 'measured')


def test_a_prefix_resolved_by_an_appended_root_agrees_with_a_cold_read(tmp_path):
    rows = earlier_turn() + turn()
    warm, cold = appended(tmp_path, rows[:10], rows[10:11])
    assert summary(warm) == summary(cold)
    assert not warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
    warm, cold = appended(tmp_path / 'other', rows[:10], [dict(rows[10], version='2.1.331')])
    assert summary(warm) == summary(cold)
    assert warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


def test_an_appended_owner_reads_again_and_agrees_with_a_cold_read(tmp_path):
    warm, cold = appended(tmp_path, turn(), [owner(extra='x')])
    assert summary(warm) == summary(cold)
    assert warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


# -- a malformed version never raises, and a cached read still agrees with a cold one ------------------------------

MALFORMED = ([], [NEW], {'v': NEW}, 3, True)
MALFORMED_IDS = ['list', 'list-of-the-release', 'mapping', 'number', 'boolean']


def test_a_reader_keeps_a_version_only_as_its_own_literal_string():
    assert background.row_version(dict(version=NEW)) == NEW
    assert background.row_version({}) is None and background.row_version(dict(version=None)) is None  # as ever
    for version in MALFORMED:
        kept = background.row_version(dict(version=version))
        assert kept == background.MALFORMED_VERSION and kept not in (NEW, '2.1.331', '2.1.348')
        hash(kept)  # a later membership test never raises
    for helper in (background.linked_notice_origin, background.linked_user_notice):
        assert not helper(dict(type='user', version=[NEW]), versions=frozenset({NEW}))
    assert not background.recorded_task_notice_text(dict(type='user', version={}), versions=frozenset({NEW}))
    assert not background.bridge_status(dict(type='system', version=[]), None, frozenset({NEW}))


@pytest.mark.parametrize('version', MALFORMED, ids=MALFORMED_IDS)
def test_an_appended_request_of_a_malformed_version_holds_on_a_2_1_351_turn_warm_and_cold(tmp_path, version):
    warm, cold = appended(tmp_path, turn(), [request(version=version)])
    assert summary(warm) == summary(cold)
    assert warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


@pytest.mark.parametrize('version', MALFORMED, ids=MALFORMED_IDS)
def test_an_appended_request_of_a_malformed_version_reads_as_ever_on_an_older_turn_warm_and_cold(tmp_path, version):
    warm, cold = appended(tmp_path, earlier_turn(), [request(version=version)])
    assert summary(warm) == summary(cold)
    assert not warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]


@pytest.mark.parametrize('version', MALFORMED, ids=MALFORMED_IDS)
def test_queue_rows_after_a_malformed_version_carry_no_release_warm_and_cold(tmp_path, version):
    """Queue rows carry no version: the readers give them the last one they kept, never the malformed value."""
    extra = [request(version=version), forms.queue('enqueue', 6, content='Synthetic queued input.'),
             forms.queue('dequeue', 6.01)]
    warm, cold = appended(tmp_path, turn(), extra)
    assert summary(warm) == summary(cold)
    assert warm.found.skip_counts['bookkeeping', claude.ORDINARY_UNPROVED]
