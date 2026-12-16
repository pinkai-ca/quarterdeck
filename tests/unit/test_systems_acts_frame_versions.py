"""The typing guard reads OpenCode's and pi's own input frame alone only on a launched version whose frame was measured.

The frame is matched by its layout. A later release that draws the same footer and rules, with a permission question
above the box and no top frame or key hint, would have that question skipped. So the frame is named only where the
seat's own launch recorded a version in its adapter's TYPING_FRAME_VERSIONS (OpenCode 1.19.5; pi 0.74.2 and 0.79.0);
an unmeasured, unknown or unreadable version reads the whole screen, as before the frame existed. The screens are the
measured fixtures with synthetic words drawn in, and the newer versions are synthetic; nothing is sent to any program.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import acts
from quarterdeck.harness import composer_frames, opencode as opencode_adapter, pi as pi_adapter
from quarterdeck.harness.opencode import OpenCodeHarness
from quarterdeck.harness.pi import PiHarness
from quarterdeck.harness.types import Screen

FIXTURES = Path(__file__).parents[1] / "fixtures"
LINE = "Continue from exactly where it stopped and finish the order."
WORDS = "I will write the file, run the command, then edit the tool settings."
SCREENS = {
    "opencode": ((FIXTURES / "opencode/1.19.5/idle.txt").read_text(), "     READY", "     "),
    "pi": ((FIXTURES / "pi/0.79.0/idle-256.txt").read_text(), " Sample reply.", " "),
}
HARNESSES = {"opencode": OpenCodeHarness, "pi": PiHarness}


def screen(program: str) -> str:
    """The measured idle screen with the model's reply replaced by words that read as granting a permission."""
    text, reply, indent = SCREENS[program]
    assert reply in text
    return text.replace(reply, indent + WORDS, 1)


def guarded(program: str, version):
    return acts.guard(HARNESSES[program]().screen(screen(program)), line=LINE, program=program, version=version)


def test_the_measured_versions_are_named_beside_each_adapters_frame_reader():
    assert opencode_adapter.TYPING_FRAME_VERSIONS == ("1.19.5",)
    assert pi_adapter.TYPING_FRAME_VERSIONS == ("0.74.2", "0.79.0")


@pytest.mark.parametrize("program,version", [("opencode", "1.19.5"), ("pi", "0.74.2"), ("pi", "0.79.0")])
def test_a_measured_version_takes_the_line_under_its_own_frame(program, version):
    text = screen(program)
    assert acts._kind(text) is not None, "the whole screen reads as a permission"
    shown = HARNESSES[program]().screen(text)
    assert acts.typing_frame(shown, program, version) is not None
    assert guarded(program, version) is None


@pytest.mark.parametrize("program,version", [
    ("opencode", "1.19.6"), ("opencode", "1.20.0"), ("opencode", "2.0.0"),
    ("pi", "0.79.1"), ("pi", "0.80.0"), ("pi", "1.0.0"),
])
def test_an_unmeasured_newer_version_reads_the_whole_screen_and_refuses_under_the_models_words(program, version):
    rows = screen(program).rstrip("\n").split("\n")
    assert composer_frames.typing_frame(program, rows, version) is None
    assert acts.typing_frame(HARNESSES[program]().screen(screen(program)), program, version) is None
    reason = guarded(program, version)
    assert reason is not None and "the whole screen says" in reason
    assert "the program's own input frame" not in reason


@pytest.mark.parametrize("version", [None, "", "unknown", " 1.19.5", "1.19.5 ", "v1.19.5", "1.19", 1.195, b"1.19.5"],
                         ids=["none", "empty", "word", "lead", "trail", "prefixed", "short", "number", "bytes"])
@pytest.mark.parametrize("program", ["opencode", "pi"])
def test_an_unreadable_version_reads_the_whole_screen(program, version):
    rows = screen(program).rstrip("\n").split("\n")
    assert composer_frames.typing_frame(program, rows, version) is None
    reason = guarded(program, version)
    assert reason is not None and "the whole screen says" in reason


def test_a_version_measured_for_the_other_program_names_no_frame():
    assert guarded("opencode", "0.79.0") is not None
    assert guarded("pi", "1.19.5") is not None


def _launch(harness, version, argv=()):
    return SimpleNamespace(pane="%synthetic", pid=123, at="synthetic time", harness=harness, version=version,
                           argv=list(argv))


@pytest.mark.parametrize("launch,expected", [
    (_launch("opencode", "1.19.5"), "1.19.5"),
    (_launch("opencode", None), None),
    (_launch("opencode", 1.195), None),
    (_launch("pi", "0.79.0"), None),  # a launch read as another program's
    (_launch("unnamed", "1.19.5"), None),  # a launch read as no program's
    (None, None),
], ids=["own", "none", "not-text", "other-program", "unknown-program", "no-launch"])
def test_the_launched_version_is_the_seats_own_launch_of_its_own_program(launch, expected):
    seat = SimpleNamespace(harness=SimpleNamespace(name="opencode"))
    assert acts.launched_version(seat, launch) == expected


def test_a_launch_without_a_named_program_is_read_by_its_argv():
    seat = SimpleNamespace(harness=SimpleNamespace(name="pi"))
    program = PiHarness().program
    assert acts.launched_version(seat, SimpleNamespace(version="0.79.0", argv=[f"/synthetic/{program}"])) == "0.79.0"
    assert acts.launched_version(seat, SimpleNamespace(version="0.79.0", argv=["/synthetic/unnamed"])) is None
    assert acts.launched_version(seat, SimpleNamespace(version="0.79.0", argv=[])) is None


@pytest.mark.parametrize("version", ["1.19.5", "1.20.0", None])
def test_qd_type_gives_the_guard_the_seats_launched_version(monkeypatch, version):
    seen = {}
    pane = SimpleNamespace(id="%synthetic")
    shown = Screen("", box="", working=False)
    launched = _launch("opencode", version)
    seat = SimpleNamespace(name="synthetic", harness=SimpleNamespace(name="opencode"), launched=lambda: launched)
    monkeypatch.setattr("quarterdeck.door.Door", lambda _: SimpleNamespace())
    monkeypatch.setattr(acts, "authority", lambda *args: None)
    monkeypatch.setattr(acts, "_frame", lambda *args: (pane, shown))

    def guard(screen, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(acts, "guard", guard)
    monkeypatch.setattr(acts, "_settled", lambda *args: (pane, None))
    result = acts.type_line(SimpleNamespace(ship=None), seat, "payload", None)
    assert result.startswith("refused:") and "nothing is typed" in result
    assert seen == dict(line="payload", program="opencode", version=version)
