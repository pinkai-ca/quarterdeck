"""A manual compaction's summary dated before its own boundary, as 2.1.331 writes it (measured 13 Dec 2026: 25 to
696 ms in 25 of 29 manual compactions across this ship's and its tended ships' Claude seats, structure only).

The check required the summary to be no earlier than its boundary, so manual-compact, and own-watch after it, held.
The summary may now lead its exact parent boundary by at most 1 s (696 ms measured, 304 ms stated margin). The
4 outliers of 240 s or more stay refused, and the reactive (auto) compaction keeps its rule unchanged.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification_evidence as native
from tests.unit.test_claude_qualification import (AT, candidate_rows, fields, jsonl, old_rows, root, row, world)
from tests.unit.test_compactions_incremental import candidate_boundary

BOUNDARY = 21  # seconds after AT, as candidate_rows dates its manual boundary


def manual(world, lead_ms, *, parent='compact'):
    case = forms.BY_NAME['manual-compact']
    data = fields(world, case)
    rows = old_rows() + candidate_rows()
    summary = next(item for item in rows if item.get('uuid') == 'summary')
    summary['timestamp'] = (AT + timedelta(seconds=BOUNDARY) - timedelta(milliseconds=lead_ms)).isoformat()
    summary['parentUuid'] = parent
    data['record'] = jsonl(rows)
    return native.matches(case, forms.Artifact(world.candidate.version, world.candidate.sha256),
                          forms.canonical(data))


@pytest.mark.parametrize('lead_ms', [-1000, 0, 25, 163, 261, 696, 1000])
def test_a_manual_summary_within_the_bound_of_its_boundary_passes(world, lead_ms):
    assert manual(world, lead_ms)


@pytest.mark.parametrize('lead_ms', [1001, 1500, 240_000])
def test_a_manual_summary_past_the_bound_is_refused(world, lead_ms):
    assert not manual(world, lead_ms)


def test_the_parent_stays_exact(world):
    assert not manual(world, 163, parent='queued-reply')


def test_a_reactive_summary_keeps_its_rule_no_earlier_than_its_boundary(world):
    case = forms.BY_NAME['reactive-compact']
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    data = fields(world, case)
    rows = candidate_rows()[:-2]
    boundary = row('system', BOUNDARY, 'auto', subtype='compact_boundary', logicalParentUuid='queued-reply')
    history = SimpleNamespace(rows=rows, compact=lambda: rows.append(boundary))
    candidate_boundary(history, 'auto')['version'] = world.candidate.version
    summary = root(22, 'synthetic-summary', 'summary', 'auto') | {'isCompactSummary': True}
    rows.append(summary)
    data['record'] = jsonl(rows)
    assert native.matches(case, artifact, forms.canonical(data))
    summary['timestamp'] = (AT + timedelta(seconds=BOUNDARY) - timedelta(milliseconds=5)).isoformat()
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl(rows)}))
