"""The per-record accounting notice names the error's type in fixed words. All synthetic.

A record that cannot be read for accounting is told once in the service's log, with its seat, its basename and the
error's text, as before. Its notice now also carries error_type: the exact name of a type the shared allowlist holds
(accounting_health.record_failure_types: the record file's RecordError, PastBound and Refused, FileNotFoundError,
PermissionError and OSError), or the one fixed word OTHER_RECORD_FAILURE for any other subclass, whose own name is
never written. Retries, suppression and writes are unchanged, and so is the onset notice report_failure writes from
the same shared helper.
"""

from __future__ import annotations

import sqlite3

import pytest

from quarterdeck import accounting_health
from quarterdeck.harness import record_file
from quarterdeck.service import ACCOUNT_RETRY
from .test_ledger_pass_boundaries import world, writes


class SyntheticRecordFault(OSError):
    """An OSError subclass the allowlist does not hold."""


class SyntheticPastBoundFault(record_file.PastBound):
    """A subclass of an allowed type: only an exact type is named."""


def account_notices(w):
    return [data for event, data in w.logs if event == 'error' and data.get('step') == 'account']


@pytest.mark.parametrize('error', [record_file.RecordError('synthetic undecodable record q'),
                                   record_file.PastBound('synthetic record past its bound q'),
                                   record_file.Refused('synthetic record not a plain file q'),
                                   FileNotFoundError('synthetic record gone q'),
                                   PermissionError('synthetic record denied q'),
                                   OSError('synthetic transient reading q')],
                         ids=lambda error: type(error).__name__)
def test_a_known_type_is_named_exactly(tmp_path, monkeypatch, error):
    w = world(tmp_path, monkeypatch)
    w.sources[w.paths[0]] = error
    w.svc.account()
    (notice,) = account_notices(w)
    assert notice == dict(step='account', seat=w.seat.name, record=w.paths[0].name, error=str(error),
                          error_type=type(error).__name__)


@pytest.mark.parametrize('error', [SyntheticRecordFault('synthetic odd fault q'), IsADirectoryError('synthetic q'),
                                   SyntheticPastBoundFault('synthetic subclass q')],
                         ids=lambda error: type(error).__name__)
def test_any_other_subclass_gets_the_one_fixed_word_and_never_its_own_name(tmp_path, monkeypatch, error):
    w = world(tmp_path, monkeypatch)
    w.sources[w.paths[0]] = error
    w.svc.account()
    (notice,) = account_notices(w)
    assert notice['error_type'] == accounting_health.OTHER_RECORD_FAILURE == 'other'
    assert type(error).__name__ not in notice['error_type'] and notice['error'] == str(error)


def test_a_repeated_error_is_still_told_once(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch)
    svc, record = w.svc, w.paths[0]
    w.sources[record] = record_file.PastBound('synthetic record past its bound q')
    svc.account()
    trace = []
    svc.ledger.db.set_trace_callback(trace.append)
    for _ in range(3):  # past the retry minute each time: read again, the same failure, nothing told or rewritten
        w.clock.now += ACCOUNT_RETRY + 1
        trace.clear()
        svc.account()
        assert writes(trace) == []
    assert w.reads.count(record) == 4
    (notice,) = account_notices(w)
    assert notice['error_type'] == 'PastBound'
    # The same text from another type is the same failure as before: suppression keys on the text alone.
    w.sources[record] = OSError('synthetic record past its bound q')
    w.clock.now += ACCOUNT_RETRY + 1
    svc.account()
    assert len(account_notices(w)) == 1
    # A changed text is a new failure, told once with its own type.
    w.sources[record] = FileNotFoundError('synthetic record gone q')
    w.clock.now += ACCOUNT_RETRY + 1
    svc.account()
    assert [notice['error_type'] for notice in account_notices(w)] == ['PastBound', 'FileNotFoundError']


def test_the_onset_notice_names_exactly_what_it_named_before():
    """report_failure's own list moved into the shared helper unchanged: the record file's RecordError is not on it,
    so its onset is still named by the fallback word, as is any subclass."""
    known = accounting_health.failure_types()
    assert accounting_health.error_type(sqlite3.OperationalError('synthetic'), known) == 'OperationalError'
    assert accounting_health.error_type(record_file.PastBound('synthetic'), known) == 'PastBound'
    assert accounting_health.error_type(record_file.Refused('synthetic'), known) == 'Refused'
    assert accounting_health.error_type(record_file.RecordError('synthetic'), known) == 'Exception'
    assert accounting_health.error_type(SyntheticRecordFault('synthetic'), known) == 'Exception'
    value_fault = type('SyntheticValueFault', (ValueError,), {})('synthetic')
    assert accounting_health.error_type(value_fault, known) == 'Exception'
    assert len(known) == 20
