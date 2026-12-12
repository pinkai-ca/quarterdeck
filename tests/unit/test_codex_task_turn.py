"""The launch case's whole-read join of its one task turn, on generated Codex records in the measured form.

Codex 0.166.0 and 0.177.1, measured credential-free on a local model, record a pasted, submitted qd order without
its final newline and with every interior line break. The join reads that by the receipt's own rule.
"""
from datetime import datetime, timedelta, timezone

import pytest

from quarterdeck import input_receipt, post_message as pm
from quarterdeck.harness import codex_cases, codex_qualification_diagnostics as diagnostics
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.synthetic_record import CodexShape

NATIVE = CodexHarness()
AT = datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc)
SHORT, OTHER, NEAR = (format(n, '06x') for n in (0x0A1B2C, 0x0D0E0F, 0x0A1B2D))  # generated, never a runtime id


def order(body='Reply with the single word ready.\nDo nothing else.', short=SHORT):
    return pm.Message(id=f'ord-20261211-2230-ship-{short}', kind='order', sender='ship', to='qd-check-codex-0000',
                      at=AT, body=body, subject='qd check minimal')


def record(tmp_path, *inputs):
    shape = CodexShape(tmp_path / 'codex', tmp_path, 'generated-session', 'generated-model')
    for text in inputs:
        shape.begin(text, 'generated-model', 'high')
        shape.end('ready')
    return shape.path


def joined(path, message):
    _, turns = NATIVE.read(path)
    return turns, codex_cases._task_turns(NATIVE, path, turns, message, AT - timedelta(days=1))


def test_the_measured_form_joins_its_one_turn_although_the_exact_comparison_does_not(tmp_path):
    message = order()
    typed = pm.typed([message])
    assert typed.endswith('\n') and typed.rstrip('\n').count('\n') == 3
    turns, matches = joined(record(tmp_path, typed.rstrip('\n')), message)
    assert [turn.input for turn in turns if turn.input in pm.delivered_forms(message)] == []  # the 22:13 hold
    assert len(matches) == 1 and matches[0].input == typed.rstrip('\n') and matches[0].ended is not None


def test_the_input_as_typed_still_joins(tmp_path):
    message = order()
    _, matches = joined(record(tmp_path, pm.typed([message])), message)
    assert len(matches) == 1


@pytest.mark.parametrize('change', [
    lambda text: text.replace('single word', 'single  word'),  # an interior space
    lambda text: text.replace('ready.\nDo', 'ready. Do'),  # an interior line break taken away
    lambda text: text.replace('ready.\nDo', 'ready.\n\nDo'),  # an interior line break added
    lambda text: text.replace(SHORT, NEAR),  # another order's id
    lambda text: text[:-5],  # cut short
], ids=['interior space', 'line break removed', 'line break added', 'other id', 'truncated'])
def test_an_interior_difference_never_joins(tmp_path, change):
    message = order()
    _, matches = joined(record(tmp_path, change(pm.typed([message]).rstrip('\n'))), message)
    assert matches == []


def test_another_order_s_turn_never_joins(tmp_path):
    other = order(body='Reply with the single word ready.', short=OTHER)
    _, matches = joined(record(tmp_path, pm.typed([other]).rstrip('\n')), order())
    assert matches == []


def test_two_turns_of_the_same_input_are_not_one_task_turn(tmp_path):
    text = pm.typed([order()]).rstrip('\n')
    _, matches = joined(record(tmp_path, text, text), order())
    assert len(matches) == 2  # the driver requires exactly one


def test_the_join_uses_the_receipt_s_rule_and_no_other():
    assert codex_cases._task_turns.__code__.co_names.count('same_input') == 1
    assert input_receipt.same_text('a\nb', 'a\nb\n') and not input_receipt.same_text('a\nb', 'a b\n')


def test_the_phase_default_reason_is_unchanged():
    """The driver names an absent repeat join, an unmatched and an ambiguous task turn on top of this default."""
    observed = diagnostics.Observation()
    observed.observe('first-joined-record', ())
    assert observed.reason == 'record-unjoined-or-unfinished'
