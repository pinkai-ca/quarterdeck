"""The baseline's startup attachments, stamped up to a millisecond before the reserved root prompt they hang from.

Generated from the seventh witness's measured shapes (row kinds, parent links and offsets only): the root user prompt
at the submit boundary, then environment and model attachments 1 ms before it, deferred_tools_delta and
agent_listing_delta at it, each parented to the one before; then the reply and the timed end. Only the root's own
startup attachment child may lead it, by 1 ms at most; every other parent order and chronology check stands."""

import json

import pytest

from quarterdeck.harness import claude_qualification_evidence as evidence

from .test_claude_qualification import SESSION, end, response, root, row

def attachment(second, uid, parent, kind):
    return row('attachment', second, uid, parent, attachment={'type': kind, 'synthetic': {}})


def measured(*, lead=0.001, kinds=('environment', 'model', 'deferred_tools_delta', 'agent_listing_delta')):
    """The measured chain: the first two attachments LEAD seconds before the root, the next two at it."""
    first = root(1, 'synthetic-root', evidence.BASELINE)
    rows, parent = [first], first['uuid']
    for index, kind in enumerate(kinds):
        uid = f'synthetic-attachment-{index}'
        rows.append(attachment(1 - lead if index < 2 else 1, uid, parent, kind))
        parent = uid
    rows += [response(2, 'synthetic-reply', parent), end(3, 'synthetic-end', 'synthetic-reply')]
    return rows


@pytest.fixture
def launch():
    from .test_claude_qualification import moment
    return dict(at=moment(0), version='2.1.317')


def closed(rows, launch):
    return evidence.baseline_turn_closed(rows, SESSION, launch, 0)


def test_the_measured_chain_closes_the_turn(launch):
    assert closed(measured(), launch) is True


def test_the_chain_at_the_root_time_closes_as_before(launch):
    assert closed(measured(lead=0), launch) is True


def test_two_milliseconds_early_still_contradicts(launch):
    with pytest.raises(ValueError, match='contradictory linked row'):
        closed(measured(lead=0.002), launch)


@pytest.mark.parametrize('kind', ['skill_listing', 'session_context', 'date', 'queued_command'])
def test_another_attachment_kind_a_millisecond_early_still_contradicts(launch, kind):
    with pytest.raises(ValueError, match='contradictory linked row'):
        closed(measured(kinds=(kind, 'model', 'deferred_tools_delta', 'agent_listing_delta')), launch)


def test_a_later_startup_attachment_before_its_own_parent_still_contradicts(launch):
    rows = measured(lead=0)
    # The model attachment a millisecond before its environment parent: only the root's own child may lead.
    rows[2]['timestamp'] = (evidence.when(rows[1]['timestamp']) - evidence.STARTUP_LEAD).isoformat()
    with pytest.raises(ValueError, match='contradictory linked row'):
        closed(rows, launch)


def test_a_startup_attachment_after_another_row_of_the_turn_gets_no_lead(launch):
    first = root(1, 'synthetic-root', evidence.BASELINE)
    thinking = response(1.5, 'synthetic-thinking', first['uuid'])
    early = attachment(1.499, 'synthetic-attachment', thinking['uuid'], 'environment')
    rows = [first, thinking, early, response(2, 'synthetic-reply', early['uuid']),
            end(3, 'synthetic-end', 'synthetic-reply')]
    with pytest.raises(ValueError, match='contradictory linked row'):
        closed(rows, launch)


def test_an_attachment_with_an_unbound_parent_never_joins_the_chain(launch):
    rows = measured()
    rows[1]['parentUuid'] = 'synthetic-elsewhere'  # the environment attachment hangs from no row of this turn
    assert closed(rows, launch) is False, 'the turn is not proved; nothing is read past the broken link'


def test_the_lead_is_the_readers_own_millisecond():
    from datetime import timedelta
    from quarterdeck.harness.claude_background import LATE_ATTACHMENT_LEAD
    assert evidence.STARTUP_LEAD == LATE_ATTACHMENT_LEAD == timedelta(milliseconds=1)
    assert evidence.STARTUP_ATTACHMENTS == ('environment', 'model', 'deferred_tools_delta', 'agent_listing_delta')


def later_rows():
    """The measured record's rows after the startup attachments, by kind and keys (values synthetic): an empty
    data-flow row, the request shape, two request blobs, the request, the last prompt and the metadata again."""
    from .test_claude_qualification import moment
    meta = [dict(type='custom-title', sessionId=SESSION, customTitle='Synthetic'),
            dict(type='agent-name', sessionId=SESSION, agentName='Synthetic'),
            dict(type='mode', sessionId=SESSION, mode='normal'),
            dict(type='permission-mode', sessionId=SESSION, permissionMode='default'),
            dict(type='session-owner', sessionId=SESSION, accountUuid='a', organizationUuid='o'),
            dict(type='atis-latch', sessionId=SESSION, atis='')]
    return [dict(type='data-flow-records', v=1, sessionId=SESSION, records=[]),
            dict(type='api-request-shape', sessionId=SESSION, timestamp=moment(1.055), version='2.1.317',
                 shapeHash='synthetic', shape={}),
            dict(type='api-request-blob', sessionId=SESSION, message={'role': 'user'}),
            dict(type='api-request-blob', sessionId=SESSION, message={'role': 'system'}),
            dict(type='api-request', sessionId=SESSION, timestamp=moment(1.055), version='2.1.317'),
            dict(type='last-prompt', sessionId=SESSION, lastPrompt=evidence.BASELINE, leafUuid='synthetic-root'),
            *meta]


def test_the_measured_later_rows_meet_no_further_baseline_check(launch):
    rows = measured()
    rows = rows[:5] + later_rows() + rows[5:]  # between the startup attachments and the reply, as in the record
    assert evidence.baseline_input_index(rows, SESSION, launch, 0, evidence.when(rows[0]['timestamp'])) == 0
    assert closed(rows, launch) is True
    data = dict(launch=dict(launch, resume=None), session=SESSION,
                record=''.join(json.dumps(row) + '\n' for row in rows))
    assert evidence._joined(data, data['launch']) and evidence.baseline_joined(data)


# The candidate's turns go through evidence._chain (wrapped-paste, root-turn, queue, task and compaction cases): the
# same rule holds there, from each turn's own root prompt. Rows from second 10 carry the candidate version.
def candidate_turn(*, lead=0.001, kinds=('environment', 'model', 'deferred_tools_delta', 'agent_listing_delta')):
    first = root(11, 'synthetic-candidate-root', evidence.QUEUE)
    rows, parent = [first], first['uuid']
    for index, kind in enumerate(kinds):
        uid = f'synthetic-candidate-attachment-{index}'
        rows.append(attachment(11 - lead if index < 2 else 11, uid, parent, kind))
        parent = uid
    return rows + [response(12, 'synthetic-candidate-reply', parent),
                   end(13, 'synthetic-candidate-end', 'synthetic-candidate-reply')]


@pytest.fixture
def candidate_launch():
    from .test_claude_qualification import CANDIDATE_VERSION, moment
    return dict(at=moment(10), version=CANDIDATE_VERSION)


def chain(rows, launch):
    return evidence._chain(rows, launch, SESSION, evidence.QUEUE)


def test_the_candidate_chain_closes_with_the_measured_lead(candidate_launch):
    rows = candidate_turn()
    found = chain(rows, candidate_launch)
    assert [row['uuid'] for row in found] == [row['uuid'] for row in rows]
    assert evidence._ended(found)


def test_the_candidate_chain_at_the_root_time_closes_as_before(candidate_launch):
    assert len(chain(candidate_turn(lead=0), candidate_launch)) == 7


def test_the_candidate_chain_refuses_two_milliseconds(candidate_launch):
    assert chain(candidate_turn(lead=0.002), candidate_launch) == []


@pytest.mark.parametrize('kind', ['skill_listing', 'session_context', 'date', 'queued_command'])
def test_the_candidate_chain_refuses_another_kind_a_millisecond_early(candidate_launch, kind):
    assert chain(candidate_turn(kinds=(kind, 'model', 'deferred_tools_delta', 'agent_listing_delta')),
                 candidate_launch) == []


def test_a_later_candidate_attachment_before_its_own_parent_is_refused(candidate_launch):
    rows = candidate_turn(lead=0)
    rows[2]['timestamp'] = (evidence.when(rows[1]['timestamp']) - evidence.STARTUP_LEAD).isoformat()
    assert chain(rows, candidate_launch) == []
