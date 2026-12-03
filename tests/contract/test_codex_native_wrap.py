"""Whole-box comparisons against drafts drawn by the pinned native composer."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck.door import Door
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.codex_editor import QUOTES, matches
from quarterdeck.tmux import Pane

from .test_padded_box import capture


FIXTURE = Path(__file__).parents[1] / 'fixtures/codex/0.166.0/wrap-geometry.json'
SAMPLES = json.loads(FIXTURE.read_text())['cases']


@pytest.mark.parametrize('sample', SAMPLES, ids=lambda s: f"{s['name']}-{s['pane_width']}")
def test_the_measured_composer_reaches_the_literal_box_comparison(sample):
    pane = Pane('%1', 'Measurement', 'draft', 123, sample['pane_width'], sample['pane_height'],
                False, False, None)
    frame = capture('codex', sample['box'], width=pane.width)
    harness = CodexHarness()
    seat = SimpleNamespace(harness=harness, pane=lambda: pane, read_pane=lambda: (pane, frame),
                           launched=lambda: SimpleNamespace(version='0.166.0', pane=pane.id, pid=pane.pid),
                           tmux=SimpleNamespace())
    door = Door(seat)
    screen = door.screen()
    assert screen.box == sample['box']
    assert harness.box_columns(pane.width) == sample['composer_columns']
    box = harness.box(sample['payload'])
    assert door.matches(box, screen)
    assert door.held_matches(box, screen)


@pytest.mark.parametrize('mark', list(QUOTES))
def test_measured_quote_layout_compares_literal_glyphs(mark):
    sample = next(s for s in SAMPLES if s['pane_width'] == 64 and
                  'inside-next-word' in s['name'] and mark in s['payload'])
    payload, box, columns = (sample[k] for k in ('payload', 'box', 'composer_columns'))
    assert matches(payload, box, columns)
    assert not matches(payload, box.replace(mark, "'"), columns)
    assert not matches(payload, box, columns + 2)
