"""The pool move past a person's own finished inbox watch beside the hold of unrecorded queued input, on one record.

The watch's completion notice is enqueued with its text, so it never opens the hold. Typing whose text the record does
not hold, queued before or after that notice, is held as queued input: a person's seat does not move at either entry,
since that input may be the person's own typing. The notice alone still lets it move."""
import pytest

from tests.contract.test_claude_own_watch_pool_move import COMPLETED, ENTRIES, case, forms, move  # noqa: F401


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('where', ['before-notice', 'after-notice'])
def test_unrecorded_typing_beside_the_watch_notice_still_holds_a_persons_seat(move, entry, where):
    unrecorded = forms.queue('enqueue', 9 if where == 'before-notice' else 11)  # no content: its text not recorded
    rows = COMPLETED[:-1] + [unrecorded, COMPLETED[-1]] if where == 'before-notice' else COMPLETED + [unrecorded]
    moved, _ = move(rows, entry)
    assert moved == []


@pytest.mark.parametrize('entry', ENTRIES)
def test_the_watch_notice_alone_still_moves_a_persons_seat(move, entry):
    moved, _ = move(COMPLETED, entry)
    assert moved == ['pool-oak']
