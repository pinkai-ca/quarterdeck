"""Codex 0.166.0 draws its box with » at ultra effort; see tests/fixtures/codex/0.166.0/ultra-README.md."""

from __future__ import annotations

import pytest

from quarterdeck.harness.codex import CodexHarness

from tests.conftest import FIXTURES

SCREENS = FIXTURES / "codex" / "0.166.0"


def raw(name: str) -> str:
    return (SCREENS / f"{name}.txt").read_text()


@pytest.mark.parametrize("name,model", [("ultra-idle", "GPT-6-Astra"), ("ultra-idle-80x24", "GPT-6-Astra"),
                                        ("ultra-idle-catalog-slug", "gpt-6.2-astra")])
def test_an_idle_seat_at_ultra_shows_an_empty_box(name, model):
    s = CodexHarness().screen(raw(name))
    assert s.box == "" and s.working is False and not s.starting and s.interruption is None
    assert s.shows == {"model": model, "effort": "ultra"}


def test_an_unsubmitted_draft_at_ultra_is_the_box():
    s = CodexHarness().screen(raw("ultra-draft"))
    assert s.box == "draft probe text" and s.working is False and s.shows["effort"] == "ultra"


def test_a_pasted_draft_at_ultra_keeps_its_lines():
    harness = CodexHarness()
    text = "paste line one\npaste line two\npaste line three"
    s = harness.screen(raw("ultra-paste-3-lines"))
    assert s.box == text and harness.box(text).matches(s.box)


@pytest.mark.parametrize("name,effort", [("max-idle", "max"), ("xhigh-idle", "xhigh")])
def test_max_and_xhigh_keep_the_ordinary_glyph(name, effort):
    s = CodexHarness().screen(raw(name))
    assert s.box == "" and s.shows["effort"] == effort


@pytest.mark.parametrize("name,swap", [
    ("ultra-idle", ("» Ask", "› Ask")),      # the ordinary glyph under an ultra status line
    ("ultra-draft", ("» draft", "› draft")),
    ("max-idle", ("› Ask", "» Ask")),        # the alternate glyph under any other effort
    ("xhigh-idle", ("› Ask", "» Ask")),
    ("idle", ("› Ask", "» Ask")),
])
def test_each_glyph_is_read_only_with_the_effort_that_draws_it(name, swap):
    text = raw(name)
    assert text.count(swap[0]) == 1
    assert CodexHarness().screen(text.replace(*swap)).box is None


def test_a_working_seat_at_ultra_is_open_and_keeps_its_echoes():
    """Fabricated from the native low-effort working screen; the echoes above Working are not measured at ultra."""
    harness = CodexHarness()
    s = harness.screen(raw("ultra-working-fabricated"))
    assert s.working and s.box == "" and s.interruption is None and s.shows["effort"] == "ultra"
    assert s.echoes == harness.screen(raw("working")).echoes


def test_background_terminals_are_not_read_from_an_unmeasured_ultra_screen():
    harness = CodexHarness()
    s = harness.screen(raw("ultra-idle"))
    assert harness.background(s, "0.166.0") is None
    assert harness.background(harness.screen(raw("idle")), "0.166.0") == ()
