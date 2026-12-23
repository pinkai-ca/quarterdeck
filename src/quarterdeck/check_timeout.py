"""Why a minimal check's task did not finish in time, read once at its first failed wait (law: record-first).

The ordinary minimal check waits for its task's report and then for the task turn's end. Where the program's adapter
supplies a check-only deadline reading (``capabilities.check_deadline_reader``), the first of those waits to fail, and
only that one, reads two things, each once. First the adapter reads the check seat's joined record and names the last
stage it proves for the turn of the check's exact confirmed input. Then one screen frame is captured through the
seat's door and named by its class.

Both are added to the failing row as fixed words: no prompt, box text, reply, output, path, record name, id, model,
tool name or error text. A stage or class the reading cannot prove is unknown, and a stage the adapter returns outside
``STAGES`` is unknown too. Nothing here changes a step, result, reason, wait, launch, delivery or teardown, and a
failed reading raises nothing and is never retried. A program whose adapter supplies no reading is not diagnosed.
"""

from __future__ import annotations

from .harness.capabilities import check_deadline_reader, screen_forms

STAGES = {
    'input-only': 'only the confirmed input',
    'planner-reply': 'a planner reply after it',
    'tool-pending': 'a tool pending',
    'tool-completed': 'a tool completed',
    'ended': 'its turn ended',
    'unknown': 'unknown',
}
SCREENS = {
    'unreadable': 'unreadable',
    'working': 'working sign shown',
    'empty-idle': 'empty box, no working sign',
    'box-text': 'box holds text',
    'question-login': 'account-holder question: login',
    'question-trust': 'account-holder question: workspace trust',
    'question-training': 'account-holder question: training data',
    'question-permission': 'account-holder question: permission',
    'known-prompt': 'a known prompt in place of the box',
    'layout-unknown': 'layout unknown',
    'starting': 'start-up frame',
    'no-box': 'no input box read',
    'unproved': 'box read, idle unproved',
}
QUESTIONS = {'account-login': 'question-login', 'account-trust': 'question-trust',
             'account-training': 'question-training', 'account-permission': 'question-permission'}


def account_reason(harness, screen) -> str | None:
    """Only an adapter's own descriptor supplies an account question classification, from the frame given."""
    if screen is None or screen.interruption is None:
        return None
    forms = screen_forms(harness.name)
    questions = harness.check_account_questions()
    if forms is not None:
        questions += forms.ACCOUNT_QUESTIONS
    return next((reason for descriptor, reason in questions if screen.interruption is descriptor), None)


def reader_for(seat, minimal: bool):
    """The adapter's check-only deadline reading for a minimal check, or None: the full check is never diagnosed."""
    if not minimal:
        return None
    return check_deadline_reader(getattr(getattr(seat, 'harness', None), 'name', None))


def record_stage(reader, seat, payload_text: str) -> str:
    """The adapter's one reading of the record; anything raised, or any answer outside STAGES, is unknown."""
    try:
        stage = reader(seat, payload_text)
    except Exception:  # unreadable stays unknown, whatever the reading raised
        return 'unknown'
    return stage if isinstance(stage, str) and stage in STAGES else 'unknown'


def screen_class(door) -> str:
    """One frame through the seat's door, captured once; a failed capture is unreadable, never captured again."""
    try:
        screen = door.screen()
        if screen is None:
            return 'unreadable'
        if screen.interruption is not None:
            return QUESTIONS.get(account_reason(door.harness, screen), 'known-prompt')
        if screen.unknown:
            return 'layout-unknown'
        if screen.starting:
            return 'starting'
        if screen.working is True:
            return 'working'
        if screen.box is None:
            return 'no-box'
        if screen.box == '' and screen.working is False:
            return 'empty-idle'
        return 'box-text' if screen.box else 'unproved'
    except Exception:
        return 'unreadable'


def words(stage: str, screen: str) -> str:
    return f" · at the deadline: record: {STAGES.get(stage, STAGES['unknown'])}; screen: {SCREENS.get(screen, SCREENS['unreadable'])}"


class Diagnosis:
    """At most one reading per check: the first failed wait takes it, and every later one adds nothing."""

    def __init__(self, seat, door, payload_text: str, reader):
        self.seat, self.door, self.payload_text, self.reader, self.taken = seat, door, payload_text, reader, False

    def at_deadline(self) -> str:
        if self.taken:
            return ''
        self.taken = True  # before reading: a failed reading is never retried
        stage = record_stage(self.reader, self.seat, self.payload_text)
        return words(stage, screen_class(self.door))
