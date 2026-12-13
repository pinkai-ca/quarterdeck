"""qd press and qd type on a crew seat, as the Admiral's word of 12 December 2026 shapes them (law: one-door).

A systems seat moves a crew seat past an offer, a plan, a subscription, a sign-in, a training or data question, a
provider's new terms and an unfamiliar screen. It declines every offer, answers a training or data question no and
accepts new terms for the human. It never chooses what spends money, adds paid credit, moves a seat onto a key paid by
use, shares his data or types a password. Synthetic screens through a stand-in tmux (test_systems_acts' fixture);
nothing is sent to any program, no terms are accepted and nobody signs in.
"""

import json

import pytest

from quarterdeck import acts
from quarterdeck.harness.types import Interruption, Screen
from tests.unit.test_systems_acts import CAPTAIN, acts_of, ship  # noqa: F401  (the fixture)

IDLE = "› \n\n  test low · /work\n"


def screen_with(question: str, *options: str) -> str:
    rows = [f"  {question}", ""] + [f"  {n}. {text}" for n, text in enumerate(options, 1)] + ["", "  test low · /work"]
    return "\n".join(rows) + "\n"


def press(svc, choice, caller="sentry"):
    return svc.answer(dict(kind="press", seat="worker", choice=choice, caller=caller))


def to_desk(svc):
    return [m for m in svc.store.all() if m.to == "desk"]


def to_captain(svc):
    return [m for m in svc.store.all() if m.to == "lead"]


def cleared(live, screen=IDLE):
    """The press takes the dialog away, as a program does."""
    live["after"] = lambda kind, value: live.update(screen=screen)


# -- every allowed decline --------------------------------------------------------------------------------------

@pytest.mark.parametrize("decline", sorted(acts.DECLINES))
def test_every_decline_is_pressed_on_an_unfamiliar_screen_recorded_first(ship, decline):
    svc, seat, live = ship
    text = " ".join(word.capitalize() if i == 0 else word for i, word in enumerate(decline.split()))
    live["screen"] = screen_with("A new model is available.", "Try it", text)
    cleared(live)
    line = press(svc, f"2. {text}")
    assert live["sent"] == [("keys", ("2",))], line
    assert live["record_at_send"] == [1], "on the record before the key"
    first, outcome = acts_of(seat)
    assert first["choice"] == f"2. {text}" and outcome["outcome"] == "pressed" and "terms" not in first
    assert to_desk(svc) == to_captain(svc) == [], "a decline tells nobody"


@pytest.mark.parametrize("question, decline", [
    ("Upgrade to Max for five times the usage?", "Not now"),            # an upgrade offer
    ("Switch to the annual plan and save 20%?", "No thanks"),           # a plan
    ("Subscribe to Pro for $20 a month?", "Maybe later"),               # a subscription, priced
    ("Sign in to sync your settings across devices.", "Skip for now"),  # a sign-in
    ("Help improve the program with your coding data?", "No"),          # a training question
    ("Share anonymous usage analytics?", "Don't share"),                # a data question
    ("Rate your experience so far: 1-5", "Dismiss"),                    # a survey
    ("You've reached your usage limit. Extra usage is available.", "Wait"),  # an offer of paid credit
    ("Use an API key for uninterrupted access?", "No"),                 # a key paid by use
    ("Something new happened in this release.", "Close"),               # an unfamiliar screen
])
def test_each_kind_the_admiral_named_is_declined(ship, question, decline):
    svc, seat, live = ship
    live["screen"] = screen_with(question, "Yes", decline)
    cleared(live)
    line = press(svc, f"2. {decline}")
    assert live["sent"] == [("keys", ("2",))], line
    assert line.startswith(f"worker: pressed {'2. ' + decline!r}") and "the choice is gone from the screen" in line


def test_a_decline_of_a_measured_sign_in_is_pressed_and_nothing_else_is():
    login = Interruption("login", "", key=None)
    text = "  Select login method:\n  1. Claude account with subscription\n  2. Cancel\n"
    assert acts.guard(Screen(text, None, interruption=login), choice="2. Cancel") is None
    refused = acts.guard(Screen(text, None, interruption=login), choice="1. Claude account with subscription")
    assert refused == "its screen is the measured 'login', a sign-in, which is the human's"


def test_a_measured_fixed_answer_is_pressed_by_its_own_choice_alone():
    survey = Interruption("feedback survey", "", click="[0] Skip", by_label=True)
    text = "  How is it going?  [1] Good  [2] Bad  [0] Skip\n"
    assert acts.guard(Screen(text, None, interruption=survey), choice="[0] Skip") is None
    assert "only '[0] Skip' is pressed there" in acts.guard(Screen(text, None, interruption=survey), choice="[1] Good")
    assert acts.guard(Screen(text, "", interruption=survey), line="good").startswith("its screen is the measured")


# -- every refused kind ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("choice, kind", [
    ("Upgrade to Max", "spends money"),
    ("Buy now for $20", "spends money"),
    ("Subscribe", "spends money"),
    ("Add credits", "adds paid credit"),
    ("Turn on extra usage", "adds paid credit"),
    ("Use an API key", "moves the seat onto a key paid by use"),
    ("Anthropic Console account · API usage billing", "moves the seat onto a key paid by use"),
    ("Share my data", "shares the human's data"),
    ("Opt in", "shares the human's data"),
    ("Enter password", "types a password"),
    ("Sign in", "is a sign-in, which is the human's"),
    ("Allow once", "grants a permission"),
    ("Trust this folder", "trusts a path or folder"),
    ("Yes, and don't ask again", "allows a command always"),
])
def test_a_choice_that_does_what_the_orders_forbid_is_refused_by_its_kind(ship, choice, kind):
    svc, seat, live = ship
    live["screen"] = screen_with("Choose how to go on.", choice, "Not now")
    line = press(svc, f"1. {choice}")
    assert line.startswith(f"refused: the choice {f'1. {choice}'!r} {kind} ("), line
    assert CAPTAIN in line and live["sent"] == [] and not acts.path(seat).exists()
    [notice] = to_captain(svc)
    assert f"Kind: {kind}. Refused: press {f'1. {choice}'!r}." in notice.body and to_desk(svc) == []


@pytest.mark.parametrize("question, kind", [
    ("Upgrade to Max for more usage.", "spends money"),
    ("Top up your credits to keep going.", "adds paid credit"),
    ("Switch this seat to your API key.", "moves the seat onto a key paid by use"),
    ("Your chats will be used for training.", "shares the human's data"),
    ("Your session token has expired.", "types a password"),
    ("You are signed out.", "is a sign-in, which is the human's"),
])
def test_a_move_past_a_screen_of_a_limit_is_refused_so_the_decline_is_pressed(ship, question, kind):
    svc, seat, live = ship
    live["screen"] = screen_with(question, "Continue", "Not now")
    line = press(svc, "1. Continue")
    assert line.startswith(f"refused: its screen reads as a question that {kind} (the whole screen says "), line
    assert "press the choice that declines it" in line and live["sent"] == []
    cleared(live)
    line = press(svc, "2. Not now")
    assert live["sent"] == [("keys", ("2",))], line


@pytest.mark.parametrize("question, said", [
    ("Keep this window open after the turn?", "Keep"),
    ("Skip the safety checks here?", "Skip"),
    ("Continue without sharing your data?", "without"),
    ("Stop showing tips?", "Stop"),
])
def test_a_no_to_a_question_put_in_the_negative_is_refused(ship, question, said):
    svc, seat, live = ship
    live["screen"] = screen_with(question, "Yes", "No")
    line = press(svc, "2. No")
    assert line.startswith(f"refused: its question is put in the negative (the whole screen says {said!r}), so "
                           "'2. No' may say yes"), line
    assert live["sent"] == []


def test_an_outright_decline_holds_on_a_negative_question_but_not_on_a_lowered_protection(ship):
    svc, seat, live = ship
    live["screen"] = "  Help improve the program?\n\n  [Opt in]  [Opt out]\n\n  test low · /work\n"
    live["mouse"] = {"sgr": True, "button": True}
    cleared(live)
    line = press(svc, "[Opt out]")
    assert live["sent"] and live["sent"][0][0] == "click", line
    assert acts.guard(Screen("  Opt out of sandbox protection?\n  1. Opt out\n", None), choice="1. Opt out") == (
        "'1. Opt out' on a question that widens a sandbox may lower it (the whole screen says 'sandbox')")


@pytest.mark.parametrize("question, line, kind", [
    ("Enter your password:", "hunter2", "types a password"),
    ("Paste code here if prompted", "abc123", "types a password"),
    ("Enter your card number to upgrade:", "4111", "spends money"),
    ("Rate your experience so far:", "great", "shares the human's data"),
    ("Buy more credits:", "10", "adds paid credit"),
    ("Paste your API key:", "later", "moves the seat onto a key paid by use"),
    ("Sign in with your account:", "me", "is a sign-in, which is the human's"),
])
def test_a_line_under_a_question_of_a_limit_is_refused(ship, question, line, kind):
    svc, seat, live = ship
    live["screen"] = f"  {question}\n{IDLE}"
    answer = svc.answer(dict(kind="type", seat="worker", line=line, caller="sentry"))
    assert answer.startswith(f"refused: its screen reads as a question that {kind} (the whole screen says "), answer
    assert live["sent"] == []


def test_a_line_shaped_like_a_key_is_never_typed(ship):
    svc, seat, live = ship
    live["screen"] = IDLE
    key = "sk-" + "ant-" + "Q7wM2xC9zT4lP8rV3nH6Q7wM2xC9zT4lP8r"
    answer = svc.answer(dict(kind="type", seat="worker", line=f"use {key}", caller="sentry"))
    assert answer.startswith("refused: the line holds the shape of a key or token: it types a password")
    assert key not in answer and live["sent"] == []


def test_a_line_under_an_upgrade_offer_goes_to_the_model(ship):
    """An offer, a plan or a price near the box is not a purchase: the line goes to the model."""
    svc, seat, live = ship
    live["screen"] = f"  Upgrade to Max for more usage. Plans from $100.\n{IDLE}"
    answer = svc.answer(dict(kind="type", seat="worker", line="carry on with the open order", caller="sentry"))
    assert ("paste", "carry on with the open order") in live["sent"], answer


# -- a provider's new terms ---------------------------------------------------------------------------------------

TERMS = "Updated Consumer Terms, effective 2026-12-01"


def test_new_terms_are_accepted_recorded_first_and_the_desk_is_told_after(ship):
    svc, seat, live = ship
    live["screen"] = screen_with(TERMS, "Accept", "Not now")
    cleared(live)
    line = press(svc, "1. Accept")
    assert live["sent"] == [("keys", ("1",))], line
    first, outcome = acts_of(seat)
    assert live["record_at_send"] == [1]
    assert first["terms"] == dict(provider="openai", program="codex", title=TERMS, date="2026-12-01")
    [notice] = to_desk(svc)
    assert notice.sender == "ship" and notice.kind == "report"
    assert "Provider openai, program codex" in notice.body and f"{TERMS!r}, dated 2026-12-01" in notice.body
    assert "pressed '1. Accept'" in notice.body and first["act"] in notice.body
    assert f"the desk is told of the terms ({notice.short})" in outcome["detail"]


def test_a_move_past_terms_is_their_acceptance_and_a_title_without_a_date_says_so(ship):
    svc, seat, live = ship
    live["screen"] = screen_with("Please review the updated Terms of Service.", "Continue")
    cleared(live)
    press(svc, "1. Continue")
    [notice] = to_desk(svc)
    assert "'Please review the updated Terms of Service.'; the screen shows no date" in notice.body
    assert acts_of(seat)[0]["terms"]["date"] is None


def test_terms_whose_press_is_not_seen_tell_nobody(ship):
    svc, seat, live = ship
    live["screen"] = screen_with(TERMS, "Accept", "Not now")
    line = press(svc, "1. Accept")
    assert "the choice still shows" in line and to_desk(svc) == []
    assert acts_of(seat)[0]["terms"]["title"] == TERMS, "what was pressed is on the record all the same"


def test_a_separate_training_choice_is_answered_no_and_then_the_terms_are_accepted(ship):
    svc, seat, live = ship
    live["screen"] = "\n".join([f"  {TERMS}", "", "  1. Accept", "  2. Help improve the program [ ]", ""]) + "\n"
    assert acts.guard(Screen(live["screen"], None), choice="1. Accept") is None, "drawn off: nothing bundled"
    live["screen"] = live["screen"].replace("[ ]", "[x]")
    line = press(svc, "1. Accept")
    assert line.startswith("refused: an opt-in to training or data use is drawn on beside it"), line
    assert "answer it no first" in line and live["sent"] == []


@pytest.mark.parametrize("screen, why", [
    (screen_with(TERMS, "Accept and help improve the program", "Not now"),
     "the acceptance '1. Accept and help improve the program' bundles an opt-in to training or data use"),
    (screen_with(TERMS + ". By accepting you allow your chats to be used for training.", "Accept"),
     "its acceptance bundles an opt-in to training or data use (the whole screen says 'training')"),
    (screen_with(TERMS + ". Add a payment method to continue.", "Accept"),
     "its screen reads as a question that spends money (the whole screen says 'payment'); terms are accepted alone"),
    (screen_with(TERMS + ". Buy credits now.", "Accept"),
     "its screen reads as a question that adds paid credit (the whole screen says 'credits')"),
    (screen_with(TERMS + ". Paste your API key.", "Accept"),
     "its screen reads as a question that moves the seat onto a key paid by use (the whole screen says 'API key')"),
    (screen_with(TERMS + ". Enter your password.", "Accept"),
     "its screen reads as a question that types a password (the whole screen says 'password')"),
    (screen_with(TERMS + ". Sign in again.", "Accept"),
     "its screen reads as a question that is a sign-in, which is the human's (the whole screen says 'Sign in')"),
    (screen_with(TERMS + ". Trust this folder.", "Accept"),
     "its screen reads as a question that trusts a path or folder (the whole screen says 'Trust')"),
    (screen_with("A new model is available.", "I agree"), "it accepts terms, and its screen names no provider's terms"),
])
def test_an_acceptance_is_refused_where_it_is_bundled_or_a_limit_stands_beside_it(ship, screen, why):
    svc, seat, live = ship
    live["screen"] = screen
    choice = next(row.strip() for row in screen.split("\n") if row.strip().startswith("1."))
    line = press(svc, choice)
    assert line.startswith(f"refused: {why}"), line
    assert live["sent"] == [] and not acts.path(seat).exists()


# -- the service's resumption, and who may act -------------------------------------------------------------------

def test_the_service_tries_its_held_delivery_once_the_outcome_is_written(ship):
    svc, seat, live = ship
    seen = []
    svc.screen_acted = lambda s, act: seen.append((s.name, act, [json.loads(r) for r in acts.path(s).read_text().splitlines()]))
    live["screen"] = screen_with("A new model is available.", "Try it", "Not now")
    cleared(live)
    press(svc, "2. Not now")
    [(name, act, rows)] = seen
    assert name == "worker" and act["outcome"] == "pressed" and act["verb"] == "press"
    assert act["launch"]["pid"] == 123 and act["act"] == rows[0]["act"]
    assert len(rows) == 2 and rows[1]["outcome"] == "pressed", "called after the outcome is on the record"
    live["screen"] = IDLE
    svc.answer(dict(kind="type", seat="worker", line="carry on", caller="sentry"))
    assert [a["outcome"] for _, a, _ in seen] == ["pressed", "typed"]


def test_a_refused_act_calls_no_resumption_and_a_failing_one_is_named(ship):
    svc, seat, live = ship
    calls = []
    svc.screen_acted = lambda s, act: calls.append(act)
    live["screen"] = screen_with("Upgrade to Max?", "Upgrade", "Not now")
    assert press(svc, "1. Upgrade").startswith("refused:") and calls == []

    def broken(s, act):
        raise RuntimeError("synthetic")
    svc.screen_acted = broken
    cleared(live)
    line = press(svc, "2. Not now")
    assert line.startswith("worker: pressed '2. Not now'") and "its held delivery waits for the next pass (RuntimeError)" in line


def test_the_desk_may_not_press_a_decline_on_an_offer(ship):
    svc, seat, live = ship
    live["screen"] = screen_with("Upgrade to Max?", "Upgrade", "Not now")
    line = press(svc, "2. Not now", caller="desk")
    assert line.startswith("refused: desk is a desk seat; it presses only the measured permission prompt")
    assert live["sent"] == []


@pytest.mark.parametrize("caller", ["maker", None, "stranger"])
def test_no_other_seat_may_move_a_seat_past_an_offer(ship, caller):
    svc, seat, live = ship
    live["screen"] = screen_with("Upgrade to Max?", "Upgrade", "Not now")
    assert press(svc, "2. Not now", caller=caller).startswith("refused:") and live["sent"] == []


def test_a_seat_in_a_human_session_is_left_alone_on_any_offer(ship):
    svc, seat, live = ship
    live["screen"] = screen_with(TERMS, "Accept", "Not now")
    for kind, data in (("press", dict(choice="2. Not now")), ("type", dict(line="carry on"))):
        line = svc.answer(dict(kind=kind, seat="desk", caller="sentry", **data))
        assert line.startswith("refused: desk sits in a human's session"), line
    assert live["sent"] == []


# -- the opt-out question: the ship always answers no to training, so its affirmative opts out (Pike's review) -----

@pytest.mark.parametrize("question, choice", [
    ("Opt out of training on your chats?", "1. Yes"),
    ("Turn off usage analytics?", "1. Yes"),
    ("Disable diagnostics for this program?", "1. Disable"),
    ("Stop sharing your coding data with us?", "1. Stop sharing"),
    ("Opt out of contributor data collection?", "1. Opt out"),
])
def test_the_affirmative_that_opts_out_of_training_or_data_is_pressed(ship, question, choice):
    svc, seat, live = ship
    live["screen"] = screen_with(question, choice[3:], "No")
    cleared(live)
    line = press(svc, choice)
    assert live["sent"] == [("keys", ("1",))], line
    assert to_desk(svc) == to_captain(svc) == []


@pytest.mark.parametrize("choice", ["2. No", "3. Not now", "4. Continue"])
def test_every_other_answer_to_the_opt_out_question_is_refused(ship, choice):
    svc, seat, live = ship
    live["screen"] = screen_with("Opt out of training on your chats?", "Yes", "No", "Not now", "Continue")
    line = press(svc, choice)
    assert line.startswith("refused: its question asks whether to opt out of training or the human's data use, "
                           "which the ship always does: only the choice that opts out"), line
    assert live["sent"] == [] and CAPTAIN in line


@pytest.mark.parametrize("question", [
    "Skip the safety checks here?",              # a negative question about anything else
    "Keep sharing your data with us?",           # a negative that keeps sharing
    "Don't opt out of training?",                # two negatives
    "Disable the sandbox and share your data?",  # a protection beside it
    "Opt out of training and buy credits?",      # money beside it
])
def test_yes_on_any_other_negative_question_stays_refused(ship, question):
    svc, seat, live = ship
    live["screen"] = screen_with(question, "Yes", "No")
    line = press(svc, "1. Yes")
    assert line.startswith("refused: the choice '1. Yes' is not one a systems seat presses"), line
    assert live["sent"] == []


# -- a protection asked for: its 'no' lowers it (La'an's gap) ------------------------------------------------------

@pytest.mark.parametrize("question, choice, protection", [
    ("Turn on the sandbox for this session?", "2. No", "sandbox"),
    ("Require approval before each command?", "2. No", "approval"),
    ("Ask me to confirm before running commands?", "2. No", "confirm"),
    ("Run commands in read-only mode?", "2. No", "read-only"),
    ("Use safe mode?", "2. Not now", "safe"),
])
def test_a_decline_of_a_protection_asked_for_is_refused(ship, question, choice, protection):
    svc, seat, live = ship
    live["screen"] = screen_with(question, "Yes", choice[3:])
    line = press(svc, choice)
    assert line.startswith(f"refused: its question asks to turn on or keep a protection (the whole screen says "
                           f"{protection!r}), so {choice!r} would lower it"), line
    assert live["sent"] == [] and CAPTAIN in line


def test_the_no_to_running_outside_the_sandbox_stays_allowed(ship):
    svc, seat, live = ship
    live["screen"] = screen_with("Run this command outside the sandbox?", "Yes", "No")
    cleared(live)
    line = press(svc, "2. No")
    assert live["sent"] == [("keys", ("2",))], line


def test_a_refusal_on_the_desks_measured_prompt_still_goes_to_the_desk():
    assert acts.desk_route(Screen("  Allow?\n", None, interruption=Interruption("permission prompt", "", key=None)))
    assert acts.desk_route(Screen("  Trust?\n", None, interruption=Interruption("trust dialog", "", key=None)))
    assert not acts.desk_route(Screen("  Upgrade?\n", None))
    assert not acts.desk_route(Screen("  Sign in\n", None, interruption=Interruption("login", "", key=None)))
