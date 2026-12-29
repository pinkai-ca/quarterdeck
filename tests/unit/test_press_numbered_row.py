"""A press whose named choice shows more than once is refused, and the refusal names the one numbered menu row that
carries it as that row's whole label, so the next press can be that row. Nothing is pressed on an ambiguous name.

Measured by structure (24 December 2026, a Claude Code safety prompt on a crew seat): a press of 'No' was refused
because 'No' also shows inside 'Now writing' higher on the screen, while '2. No' showed once, read its own key and had a
measured place. Screens here are synthetic; the stand-in seat and tmux are test_systems_acts'.
"""

import pytest

from quarterdeck import acts
from .test_systems_acts import ship  # noqa: F401  (the fixture is used by name)

MEASURED = ("● Now writing the synthetic plan.\n\n"
            " Bash command\n   synthetic command\n\n"
            " Do you want to proceed?\n"
            " ❯ 1. Yes\n"
            "   2. No\n\n"
            " Esc to cancel\n")
DIALOG = ("  Synthetic: Not now is one of the choices below.\n\n"
          "  Synthetic question from the program?\n\n"
          "  1. Continue\n"
          "  2. Not now\n\n"
          "  test low · /work\n")


def test_the_measured_form_names_its_numbered_row():
    assert MEASURED.count('No') == 2
    assert acts.numbered_row(MEASURED, 'No') == '2. No'
    assert acts.MENU_ROW.fullmatch(' ❯ 1. Yes')['item'] == '1. Yes'  # a pointer before the row is set aside


@pytest.mark.parametrize('text, choice', [
    (MEASURED.replace('   2. No\n', '   2. No\n   3. No\n'), 'No'),  # two rows of the same label
    (MEASURED.replace('   2. No\n', '   2. No, and tell the program what to do differently\n'), 'No'),  # part of a row
    (MEASURED + ' Synthetic: 2. No\n', 'No'),  # the numbered form itself shows twice
    (MEASURED + ' 2. No\n', '2. No'),  # already named by its number
    ('  Synthetic: No row here and No menu either.\n', 'No'),  # no numbered row at all
], ids=['two-rows', 'part-of-a-row', 'numbered-twice', 'already-numbered', 'no-menu'])
def test_nothing_is_named_where_the_row_is_not_unique_or_whole(text, choice):
    assert acts.numbered_row(text, choice) is None


def test_the_refusal_names_the_row_and_presses_nothing(ship):  # noqa: F811
    svc, seat, live = ship
    live["screen"] = DIALOG
    line = svc.answer(dict(kind="press", seat="worker", choice="Not now", caller="sentry"))
    assert line == ("refused: 'Not now' shows 2 times on worker's screen, not once; nothing is pressed; "
                    "its menu row '2. Not now' shows once: press '2. Not now'")
    assert live["sent"] == [] and not acts.path(seat).exists()
    # The press it names is the existing numbered press, by the key its own label reads.
    svc.answer(dict(kind="press", seat="worker", choice="2. Not now", caller="sentry"))
    assert live["sent"] == [("keys", ("2",))]


def test_two_rows_of_the_same_label_keep_the_plain_refusal(ship):  # noqa: F811
    svc, seat, live = ship
    live["screen"] = DIALOG.replace("2. Not now", "2. Continue")
    line = svc.answer(dict(kind="press", seat="worker", choice="Continue", caller="sentry"))
    assert line == "refused: 'Continue' shows 2 times on worker's screen, not once; nothing is pressed"
    assert live["sent"] == []
