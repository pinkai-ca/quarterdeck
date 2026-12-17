"""A seat's report or answer to itself stays filed and is never selected for delivery, on any path."""

from dataclasses import replace

import pytest

from quarterdeck import post


@pytest.mark.parametrize(('sender', 'to', 'own'), [
    ('reader', 'reader', True),
    ('reader@first', 'reader@second', False),
    ('reader@other', 'reader', False),
    ('reader', 'reader@other', False),
    ('reader', 'writer', False),
], ids=['local', 'two-ships', 'from-another-ship', 'to-another-ship', 'other-seat'])
@pytest.mark.parametrize('kind', ['report', 'answer', 'order', 'question', 'ack'])
def test_only_a_local_seats_report_or_answer_to_itself_is_a_self_reply(tmp_path, kind, sender, to, own):
    message = replace(post.Store(tmp_path / 'runtime').prepare(kind, 'reader', 'reader', 'Synthetic body'),
                      sender=sender, to=to)
    assert post.self_reply(message) is (own and kind in ('report', 'answer'))


@pytest.mark.parametrize('for_launch', [False, True], ids=['delivery', 'launch'])
def test_selection_leaves_out_self_replies_and_keeps_other_work(tmp_path, for_launch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    notes = store.new('order', 'reader', 'reader', 'Synthetic ordinary self-order, still open')
    question = store.new('question', 'reader', 'reader', 'Synthetic question to itself, still open')
    done = store.new('order', 'reader', 'reader', 'Synthetic self-order it reports on')
    asked = store.new('question', 'reader', 'reader', 'Synthetic question it answers')
    own_report = store.new('report', 'reader', 'reader', 'Synthetic report on its own order', re=done)
    own_answer = store.new('answer', 'reader', 'reader', 'Synthetic answer to itself', re=asked)
    task = store.new('order', 'writer', 'reader', 'Synthetic task')
    other_report = store.new('report', 'writer', 'reader', 'Synthetic report from another seat')
    waiting = [m.id for m in attempts.undelivered(store, 'reader', for_launch=for_launch)]
    assert own_report.id not in waiting and own_answer.id not in waiting
    assert {notes.id, question.id, task.id, other_report.id} <= set(waiting)
    assert store.get(own_report.id) == own_report and store.get(own_answer.id) == own_answer, 'still filed'
    assert {own_report.id, own_answer.id} <= {m.id for m in store.for_seat('reader')}


def test_the_operator_watch_never_offers_a_self_reply(tmp_path):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    store.new('report', 'reader', 'reader', 'Synthetic own report')
    assert post.operator_ready(runtime, 'reader') is None
    work = store.new('order', 'writer', 'reader', 'Synthetic order')
    messages, opened, _ = post.operator_ready(runtime, 'reader')
    assert messages == [work]
    post.printed(runtime, opened)
