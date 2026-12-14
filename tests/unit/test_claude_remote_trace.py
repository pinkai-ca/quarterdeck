"""How the release check's remote observation reaches its verdict, kept by structure alone (evidence.remote_trace).

Generated sequences in the measured shapes only: a baseline linked triple, a resumed launch's linked triple, a
continuation with a matching slug, the form 2.1.333 and 2.1.346 wrote on their resumed launches (a pointer, a fresh
status with no slug parented to a turn-duration row, a file-history snapshot, data-flow rows before and after it), and
each check's own failure. The trace's verdict is the first check bridge_connection or resumed_connection fails, and
'accepted' exactly when they connect; it keeps positions, fixed labels, counts and booleans, never a value.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness import claude_qualification_seat as seat
from quarterdeck.harness.claude_background import BRIDGE_STATUS_TEXT

from .test_claude_qualification_bridge_forms import BODY, EVENT, SESSION, measured, native

VERSION = '2.1.346'
LAUNCH = dict(pid=4242, at='2030-01-01T00:01:00+00:00', version=VERSION, resume=SESSION)
BASELINE = dict(pid=4141, at='2030-01-01T00:00:00+00:00', version='2.1.331', resume=None)
SLUG = 'generated-slug-words'
URL = 'https://example.invalid/code/session_' + BODY
EARLIER = 'event_' + '-'.join(('00000000', '0000', '4000', '8000', '000000000009'))
ELSEWHERE = 'event_' + '-'.join(('00000000', '0000', '4000', '8000', '000000000007'))


def prefix(*, slug=True):
    """The baseline's rows before the boundary: its own linked triple, a turn and its turn-duration close."""
    rows = [dict(row, version='2.1.331', timestamp='2030-01-01T00:00:01Z') if row.get('subtype') == 'bridge_status'
            else row for row in measured(event_id=EARLIER)]
    rows[2] = dict(rows[2], uuid='baseline-status')
    tail = dict(sessionId=SESSION, isSidechain=False, **({'slug': SLUG} if slug else {}))
    rows += [dict(type='assistant', uuid='turn-answer', parentUuid='baseline-status', **tail),
             dict(type='system', subtype='turn_duration', uuid='turn-close', parentUuid='turn-answer', **tail)]
    return rows


def pointer(body=BODY):
    return dict(type='bridge-session', sessionId=SESSION, bridgeSessionId='cse_' + body, lastSequenceNum=0,
                ownerAccountUuid='generated-account', ownerOrganizationUuid='generated-organization')


def status(*, parent='turn-close', uid='resumed-status', slug=None, url=URL, at='2030-01-01T00:01:01Z'):
    row = dict(type='system', subtype='bridge_status', sessionId=SESSION, uuid=uid, parentUuid=parent,
               isSidechain=False, version=VERSION, dataFlowOn=True, userType='external', entrypoint='cli',
               cwd='/generated/workspace', gitBranch='HEAD', isMeta=False, url=url, timestamp=at,
               content=BRIDGE_STATUS_TEXT + url)
    return dict(row, slug=slug) if slug is not None else row


def flow(*records, snapshot=False):
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=list(records),
                **({'snapshot': True} if snapshot else {}))


def link(event=EVENT, **extra):
    return dict(tool_name='RemoteControlLinked', event_id=event, **extra)


OTHER_RECORD = dict(tool_name='Bash', allowed=True, reason='generated')  # a data-flow record of another tool
HISTORY = dict(type='file-history-snapshot', sessionId=SESSION, isSnapshotUpdate=False, messageId='m')


def observed(*, early=OTHER_RECORD, late=OTHER_RECORD):
    """The resumed launch's form as 2.1.346 wrote it: a data-flow row, bookkeeping, the pointer, a fresh status with
    no slug parented to the turn's close, a file-history snapshot, and a later data-flow row."""
    return [flow(early), dict(type='cost-state', sessionId=SESSION), pointer(), status(), HISTORY, flow(late)]


CASES = {
    # (rows after the boundary, the prefix's slug, registration, expected verdict)
    'continuation with its slug': (lambda: [pointer(), status(slug=SLUG), HISTORY], True, native(), 'accepted'),
    'linked triple after the boundary': (lambda: [pointer(), status(), flow(link())], True, native(), 'accepted'),
    'the observed form': (observed, False, native(), 'continuation slug'),
    'the observed form, an early record a link': (lambda: observed(early=link(allowed=True)), False, native(),
                                                  'no valid linked triple'),
    'a link at its place in another shape': (lambda: [pointer(), status(), flow(link(allowed=True))], True, native(),
                                             'no valid linked triple'),
    'a valid triple and a link elsewhere': (lambda: [flow(link(ELSEWHERE)), pointer(), status(), flow(link())], True,
                                            native(), 'link not after its status'),
    'a replayed link': (lambda: [pointer(), status(), flow(link(EARLIER))], True, native(), 'link replayed'),
    'a status before the launch': (lambda: [pointer(), status(at='2030-01-01T00:00:30Z', slug=SLUG)], True, native(),
                                   'status not fresh'),
    'no pointer': (lambda: [status(slug=SLUG)], True, native(), 'pointer count'),
    'two pointers': (lambda: [pointer(), status(slug=SLUG), pointer()], True, native(), 'pointer count'),
    'a pointer without its status': (lambda: [pointer(), HISTORY], True, native(), 'status not adjacent'),
    'a status not right after its pointer': (lambda: [pointer(), HISTORY, status(slug=SLUG)], True, native(),
                                             'status not adjacent'),
    'a status id seen before': (lambda: [pointer(), status(uid='baseline-status', slug=SLUG)], True, native(),
                                'status id repeated'),
    'a missing parent': (lambda: [pointer(), status(parent='nowhere', slug=SLUG)], True, native(),
                         'continuation parent'),
    'a disagreeing slug': (lambda: [pointer(), status(slug='other-generated-slug')], True, native(),
                           'continuation slug disagrees'),
    'another bridge in the url': (lambda: [pointer(), status(slug=SLUG, url=URL[:-1] + 'Z')], True, native(),
                                  'continuation url'),
    'a pointer of another bridge': (lambda: [pointer(BODY[:-1] + 'Z'), status(slug=SLUG)], True, native(),
                                    'continuation pointer'),
    'no registration': (lambda: [pointer(), status(slug=SLUG)], True, None, 'no registration'),
    'another process registered': (lambda: [pointer(), status(slug=SLUG)], True, dict(native(), pid=1), 'unregistered'),
}


@pytest.mark.parametrize('name', CASES)
def test_the_traced_verdict_is_the_first_check_the_reader_fails_and_accepted_exactly_when_it_connects(name):
    build, slugged, remote, expected = CASES[name]
    rows = [*prefix(slug=slugged), *build()]
    start = len(prefix(slug=slugged))
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, remote, start)
    assert trace['verdict'] == expected and trace['verdict'] in evidence.REMOTE_TRACE_VERDICTS
    if remote is not None:
        connected = evidence.resumed_connection(rows, SESSION, LAUNCH, remote, start)
        assert (connected is not None) == (expected == 'accepted'), connected


@pytest.mark.parametrize('rows, expected', [
    (lambda: measured(), 'accepted'),
    (lambda: measured()[:3], 'no linked triple'),
    (lambda: [*measured(), *measured()[1:]], 'several linked triples'),
])
def test_without_a_boundary_the_trace_follows_bridge_connection(rows, expected):
    launch = dict(BASELINE, version='2.1.331', at='2030-01-01T00:00:00+00:00')
    seen = rows()
    trace = evidence.remote_trace(seen, SESSION, launch, dict(native(), pid=launch['pid']), 0)
    assert trace['verdict'] == expected
    connected = evidence.bridge_connection(seen, SESSION, launch, dict(native(), pid=launch['pid']))
    assert (connected is not None) == (expected == 'accepted')


def test_the_observed_form_is_kept_by_position_label_and_agreement():
    rows = [*prefix(slug=False), *observed()]
    start = len(prefix(slug=False))
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), start)
    assert (trace['boundary'], trace['rows_after'], trace['earlier_links']) == (start, 6, 1)
    assert trace['pointers'] == dict(omitted=0, entries=[dict(
        at=3, measured=True, own_session=True, same_bridge=True, next='system bridge_status',
        after='file-history-snapshot')])
    assert trace['statuses'] == dict(omitted=0, entries=[dict(
        at=4, after_pointer=True, fresh=True, shape=True, shape_without_slug=True, url_names_bridge=True,
        id_valid=True, id_unique=True, slug='absent', parent='unique', parent_before=True, parent_at=0,
        parent_kind='system turn_duration', parent_own_session=True, parent_sidechain_false=True,
        parent_slug='absent', slug_agrees_parent=None, slug_agrees_earlier=None, earlier_slugged_rows=0)])
    assert trace['data_flow'] == dict(omitted=0, entries=[
        dict(at=1, items=1, links=0, link_shaped=0, replayed=0, snapshot=False),
        dict(at=6, items=1, links=0, link_shaped=0, replayed=0, snapshot=False)])
    assert trace['links'] == dict(total=0, link_shaped=0, replayed=0, rows=0, rows_at=[], rows_omitted=0)


def test_a_missing_status_and_a_status_of_another_shape_are_told_apart():
    start = len(prefix())
    missing = evidence.remote_trace([*prefix(), pointer(), HISTORY], SESSION, LAUNCH, native(), start)
    assert missing['statuses']['entries'] == [] and missing['pointers']['entries'][0]['next'] == 'file-history-snapshot'
    odd = dict(status(slug=SLUG), extra=True)
    shaped = evidence.remote_trace([*prefix(), pointer(), odd], SESSION, LAUNCH, native(), start)
    entry = shaped['statuses']['entries'][0]
    assert (entry['after_pointer'], entry['shape'], entry['slug']) == (True, False, 'valid')


def test_slug_agreement_with_the_parent_and_the_earlier_rows():
    start = len(prefix())
    trace = evidence.remote_trace([*prefix(), pointer(), status(slug='other-generated-slug')], SESSION, LAUNCH,
                                  native(), start)
    entry = trace['statuses']['entries'][0]
    assert (entry['slug'], entry['parent_slug'], entry['slug_agrees_parent'], entry['slug_agrees_earlier'],
            entry['earlier_slugged_rows']) == ('valid', 'present', False, False, 2)


def test_each_list_is_bounded_and_says_how_much_it_left_out():
    rows = [*prefix(), *[row for _ in range(10) for row in (pointer(), status(slug=SLUG))]]
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), len(prefix()))
    assert len(trace['pointers']['entries']) == evidence.TRACE_ROWS and trace['pointers']['omitted'] == 2
    assert len(trace['statuses']['entries']) == evidence.TRACE_ROWS and trace['statuses']['omitted'] == 2
    assert trace['verdict'] == 'pointer count'


@pytest.mark.parametrize('name', CASES)
def test_the_trace_keeps_no_value(name):
    build, slugged, remote, _ = CASES[name]
    rows = [*prefix(slug=slugged), *build()]
    raw = json.dumps(evidence.remote_trace(rows, SESSION, LAUNCH, remote, len(prefix(slug=slugged))))
    for value in (SESSION, BODY, EVENT, EARLIER, 'example.invalid', SLUG, 'generated-account', 'turn-close',
                  'resumed-status', 'baseline-status', '/generated/workspace', 'Bash', 'RemoteControlLinked'):
        assert value not in raw


# ---- the observation keeps it, and nothing of the verdict changes -------------------------------------------------

def collector(tmp_path, rows, start, *, pointer_file=True):
    sessions = tmp_path / 'sessions'
    sessions.mkdir(exist_ok=True)
    if pointer_file:
        (sessions / f"{LAUNCH['pid']}.json").write_text(json.dumps(native()))
    record = ''.join(json.dumps(row) + '\n' for row in rows)
    head = ''.join(json.dumps(row) + '\n' for row in rows[:start]).encode()
    stub = SimpleNamespace(launch=LAUNCH, prefix=('record', 1, SESSION, head), remote_prefix=None, remote={},
                           same_prefix=lambda snapshot, saved: True, seat=SimpleNamespace(home=tmp_path),
                           required=[])
    stub.require_launch = lambda: stub.required.append(True)
    stub._trace = lambda *args: seat.Collector._trace(stub, *args)
    stub._remote_observation = lambda found: seat.Collector._remote_observation(stub, found)
    return stub, (None, dict(record=record, session=SESSION))


@pytest.mark.parametrize('name, branch', [('the observed form', 'no proved connection'),
                                          ('continuation with its slug', 'connected')])
def test_the_observation_keeps_its_trace_beside_its_unchanged_branch(tmp_path, name, branch):
    build, slugged, _, expected = CASES[name]
    rows = [*prefix(slug=slugged), *build()]
    stub, found = collector(tmp_path, rows, len(prefix(slug=slugged)))
    seat.Collector.remote_observation(stub, found, stage='candidate resume')
    kept = stub.remote['candidate resume']
    assert kept['branch'] == branch and kept['trace']['verdict'] == expected
    assert bool(stub.required) == (branch == 'connected')


def test_a_trace_that_cannot_be_made_changes_nothing(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError('generated')

    monkeypatch.setattr(evidence, 'remote_trace', broken)
    build, slugged, _, _ = CASES['continuation with its slug']
    rows = [*prefix(slug=slugged), *build()]
    stub, found = collector(tmp_path, rows, len(prefix(slug=slugged)))
    remote, event, reason = seat.Collector.remote_observation(stub, found, stage='candidate resume')
    assert stub.remote['candidate resume']['branch'] == 'connected' and event is not None and reason is None
    assert stub.remote['candidate resume']['trace'] == dict(verdict='unreadable')


def test_without_a_native_pointer_the_trace_still_reads_the_rows(tmp_path):
    rows = [*prefix(), pointer(), status(slug=SLUG)]
    stub, found = collector(tmp_path, rows, len(prefix()), pointer_file=False)
    seat.Collector.remote_observation(stub, found, stage='candidate resume')
    kept = stub.remote['candidate resume']
    assert kept['branch'] == 'bridge rows without native pointer'
    assert kept['trace']['verdict'] == 'no registration' and kept['trace']['statuses']['entries'][0]['slug'] == 'valid'


def test_a_link_past_the_kept_rows_is_still_counted_and_placed():
    """The only link at the tenth data-flow row: past the eight rows kept in detail, never lost from its total."""
    flows = [flow(OTHER_RECORD) for _ in range(9)]
    rows = [*prefix(), pointer(), status(slug=SLUG), *flows, flow(link())]
    start = len(prefix())
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), start)
    assert len(trace['data_flow']['entries']) == evidence.TRACE_ROWS and trace['data_flow']['omitted'] == 2
    assert trace['links'] == dict(total=1, link_shaped=1, replayed=0, rows=1, rows_at=[len(rows) - start],
                                  rows_omitted=0)
    assert trace['verdict'] == 'no valid linked triple'
    assert evidence.resumed_connection(rows, SESSION, LAUNCH, native(), start) is None


def test_link_positions_are_bounded_apart_from_the_rows_detail():
    rows = [*prefix(), pointer(), status(slug=SLUG), *[flow(link()) for _ in range(10)]]
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), len(prefix()))
    assert (trace['links']['total'], trace['links']['rows'], len(trace['links']['rows_at']),
            trace['links']['rows_omitted']) == (10, 10, 8, 2)


def test_a_status_is_read_as_it_stands_and_without_its_slug():
    """As 51 (no slug) and 281 (a slug) were: the triples read the first and not the second, the continuation both."""
    start = len(prefix())
    for slug, raw_shape, triple_status in ((None, True, True), (SLUG, False, None)):
        rows = [*prefix(), pointer(), status(slug=slug)]
        entry = evidence.remote_trace(rows, SESSION, LAUNCH, native(), start)['statuses']['entries'][0]
        assert (entry['shape'], entry['shape_without_slug']) == (raw_shape, True)
        triples = evidence.triple_positions(rows, SESSION, LAUNCH, 'session_' + BODY, start=start)['triples']
        assert triples[0]['status'] == (None if triple_status is None else start + 2)


def test_parent_agreement_stays_unknown_when_either_has_no_slug():
    start = len(prefix(slug=False))
    with_slug = evidence.remote_trace([*prefix(slug=False), pointer(), status(slug=SLUG)], SESSION, LAUNCH, native(),
                                      start)['statuses']['entries'][0]
    assert (with_slug['parent_slug'], with_slug['slug_agrees_parent'], with_slug['slug_agrees_earlier']) == (
        'absent', None, None)
    without = evidence.remote_trace([*prefix(), pointer(), status()], SESSION, LAUNCH, native(),
                                    len(prefix()))['statuses']['entries'][0]
    assert (without['parent_slug'], without['slug_agrees_parent'], without['slug_agrees_earlier']) == (
        'present', None, None)


@pytest.mark.parametrize('name', [name for name, case in CASES.items() if case[2] is not None])
def test_parity_with_the_reader_on_every_row_left_out(name):
    """The trace duplicates the reader's checks; with any one row after the boundary left out it still agrees."""
    build, slugged, remote, _ = CASES[name]
    head, tail = prefix(slug=slugged), build()
    for left in range(len(tail)):
        rows = [*head, *tail[:left], *tail[left + 1:]]
        verdict = evidence.remote_trace(rows, SESSION, LAUNCH, remote, len(head))['verdict']
        connected = evidence.resumed_connection(rows, SESSION, LAUNCH, remote, len(head))
        assert (verdict == 'accepted') == (connected is not None), (name, left, verdict)


def test_link_items_are_counted_apart_from_the_rows_that_carry_them():
    rows = [*prefix(), pointer(), status(slug=SLUG), flow(link(), link(ELSEWHERE))]
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), len(prefix()))
    assert trace['links'] == dict(total=2, link_shaped=2, replayed=0, rows=1, rows_at=[3], rows_omitted=0)
    assert trace['data_flow']['entries'][0]['links'] == 2


def test_earlier_links_count_every_record_and_replay_reads_membership():
    head = [*prefix(), flow(link(EARLIER))]  # the same earlier link written twice
    rows = [*head, pointer(), status(), flow(link(EARLIER))]
    trace = evidence.remote_trace(rows, SESSION, LAUNCH, native(), len(head))
    assert trace['earlier_links'] == 2 and trace['links']['replayed'] == 1
    assert trace['verdict'] == 'link replayed'
    assert evidence.resumed_connection(rows, SESSION, LAUNCH, native(), len(head)) is None


@pytest.mark.parametrize('parent', ['missing', 'repeated', 'later'])
def test_an_unobserved_parent_leaves_its_slug_unknown(parent):
    head = prefix()
    tail = [pointer(), status(parent='turn-close' if parent != 'missing' else 'nowhere', slug=SLUG)]
    if parent == 'repeated':
        head = [*head, dict(head[-1])]
    if parent == 'later':
        head = prefix()[:-1]
        tail = [*tail, prefix()[-1]]
    entry = evidence.remote_trace([*head, *tail], SESSION, LAUNCH, native(), len(head))['statuses']['entries'][0]
    assert (entry['parent_slug'], entry['slug_agrees_parent'], entry['parent_before']) == ('unknown', None, False)
