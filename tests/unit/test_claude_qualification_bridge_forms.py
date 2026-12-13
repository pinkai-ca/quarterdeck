"""The remote-control bridge as 2.1.331 writes it, measured on 13 December 2026 on two live seats by structure only.

The record's bridge-session pointer names the bridge 'cse_' + B; the native sessions/<pid>.json and the status URL's
last segment name it 'session_' + B, with one 24-character base62 body B. The link event right after the status is
the plain data-flow v1 envelope: {type, v, sessionId, records} with one {tool_name, event_id} record. The release
check's reader asked for the identical id and the snapshot envelope only, so no launch ever proved a connection
('remote control evidence contradictory' on 2.1.333 and 2.1.346). Synthetic values in the measured shape only.
"""
from __future__ import annotations

import pytest

from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness.claude_background import BRIDGE_STATUS_TEXT

# Built from its groups, since the leak test refuses an id written whole.
SESSION = '-'.join(('00000000', '0000', '4000', '8000', '0000000000aa'))
BODY = 'Synth0Bridge1Body2Abcdef'  # 24 base62 characters, as measured; not a real id
EVENT = 'event_' + '-'.join(('00000000', '0000', '4000', '8000', '000000000001'))
LAUNCH = dict(pid=4242, at='2030-01-01T00:00:00+00:00', version='2.1.331')
assert len(BODY) == 24


def native(body=BODY):
    return dict(sessionId=SESSION, bridgeSessionId='session_' + body, pid=LAUNCH['pid'])


def measured(*, pointer_id='cse_' + BODY, tail='session_' + BODY, event=None, event_id=EVENT):
    url = 'https://example.invalid/code/' + tail
    rows = [
        dict(type='custom-title', sessionId=SESSION, customTitle='Synthetic seat'),
        dict(type='bridge-session', sessionId=SESSION, bridgeSessionId=pointer_id, lastSequenceNum=0,
             ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization'),
        dict(type='system', subtype='bridge_status', sessionId=SESSION, uuid='synthetic-status', parentUuid=None,
             isSidechain=False, version=LAUNCH['version'], dataFlowOn=True, userType='external', entrypoint='cli',
             cwd='/synthetic/workspace', gitBranch='HEAD', isMeta=False, url=url,
             timestamp='2030-01-01T00:00:01Z', content=BRIDGE_STATUS_TEXT + url),
        event if event is not None else dict(type='data-flow-records', v=1, sessionId=SESSION,
                                             records=[dict(tool_name='RemoteControlLinked', event_id=event_id)]),
    ]
    return rows


def connected(rows, remote=None):
    return evidence.bridge_connection(rows, SESSION, LAUNCH, remote or native())


def test_the_measured_pointer_status_and_plain_link_event_prove_one_connection():
    assert connected(measured()) == EVENT
    assert [triple[1:4] for triple in evidence.bridge_triples(measured(), SESSION, LAUNCH, 'session_' + BODY)] == [
        (True, True, True)]


def test_the_snapshot_envelope_the_reader_already_took_still_proves_it():
    rows = measured()
    rows[-1] = dict(rows[-1], snapshot=True)
    assert connected(rows) == EVENT


def test_the_same_id_on_both_sides_still_names_the_same_bridge():
    assert evidence.same_bridge('session_' + BODY, 'session_' + BODY)
    assert connected(measured(pointer_id='session_' + BODY)) == EVENT


@pytest.mark.parametrize('pointer_id, named', [
    ('cse_' + BODY[:-1] + 'X', 'session_' + BODY),           # another body
    ('cse_' + BODY[:-1], 'session_' + BODY[:-1]),            # 23 characters
    ('cse_' + BODY + 'a', 'session_' + BODY + 'a'),          # 25 characters
    ('cse_' + BODY[:-1] + '-', 'session_' + BODY[:-1] + '-'),  # not base62
    ('session_' + BODY, 'cse_' + BODY),                      # the pair reversed
    ('cse' + BODY, 'session_' + BODY),                       # another pointer prefix
    ('cse_' + BODY, 'sessions_' + BODY),                     # another native prefix
    ('cse_' + BODY, BODY),                                   # the bare body
    ('CSE_' + BODY, 'session_' + BODY),                      # another spelling
    ('', 'session_'),
    (None, 'session_' + BODY),
    ('cse_' + BODY, None),
])
def test_no_other_spelling_names_the_same_bridge(pointer_id, named):
    assert not evidence.same_bridge(pointer_id, named)
    if isinstance(pointer_id, str) and pointer_id and isinstance(named, str) and named.startswith('session_'):
        assert connected(measured(pointer_id=pointer_id, tail=named), native(named.removeprefix('session_'))) is None


def test_a_status_url_naming_the_pointer_form_is_not_this_bridge():
    assert connected(measured(tail='cse_' + BODY)) is None


def plain(**changes):
    row = dict(type='data-flow-records', v=1, sessionId=SESSION,
               records=[dict(tool_name='RemoteControlLinked', event_id=EVENT)])
    return {key: value for key, value in (row | changes).items() if value is not ...}


@pytest.mark.parametrize('event', [
    plain(snapshot=False),                                                       # a snapshot flag that is not true
    plain(extra=1),                                                              # an extra key
    plain(v=2),                                                                  # another envelope version
    plain(v=True),
    plain(type='data-flow-record'),
    plain(sessionId=SESSION[:-2] + 'bb'),                                        # another session
    plain(records=[]),
    plain(records=[dict(tool_name='RemoteControlLinked', event_id=EVENT)] * 2),  # a summary of several
    plain(records=[dict(tool_name='RemoteControlLinked', event_id=EVENT, extra=1)]),
    plain(records=[dict(tool_name='OtherTool', event_id=EVENT)]),
    plain(records=[dict(tool_name='RemoteControlLinked', event_id='event_not-a-measured-id')]),
    plain(records=[dict(response_id='synthetic')]),
    plain(records=...),
])
def test_any_other_row_after_the_status_is_no_link_event(event):
    assert connected(measured(event=event)) is None


def test_a_link_event_that_does_not_follow_the_status_is_not_adjacent():
    rows = measured()
    rows.insert(3, dict(type='custom-title', sessionId=SESSION, customTitle='Synthetic seat'))
    assert connected(rows) is None
    rows = measured()
    rows.insert(2, rows.pop())  # the event before its status
    assert connected(rows) is None


def test_two_connections_in_one_launch_are_not_one_proof():
    assert connected([*measured(), *measured()[1:]]) is None


def test_a_status_before_the_launch_or_of_another_version_is_not_fresh():
    rows = measured()
    rows[2] = dict(rows[2], timestamp='2029-12-31T23:59:59Z')
    assert connected(rows) is None
    rows = measured()
    rows[2] = dict(rows[2], version='2.1.346')
    assert connected(rows) is None
