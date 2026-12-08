"""Matrix closure and delivery evidence can arrive at different times."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import drill, human_wake, post


def test_each_human_watch_retires_after_its_own_orders_settle(tmp_path, monkeypatch):
    human = SimpleNamespace(human=True)
    ship = SimpleNamespace(runtime=tmp_path, seats={'one': human, 'two': human}, session_of=lambda spec: spec)
    exercise = drill.Drill(ship, None, patience=0.5)
    exercise.seats = lambda: []
    store = exercise.store
    new = store.new
    retire = drill.inbox_watch.retire
    queued, extra_input, retired = [], [], []

    def queue_first_report(kind, sender, to, body, **fields):
        if kind == 'report' and sender == 'one':
            message = store.prepare(kind, sender, to, body, **fields)
            queued.append(message)
            return message
        return new(kind, sender, to, body, **fields)

    class Clock:
        elapsed = 0.0

        def monotonic(self):
            return self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds
            if not extra_input:
                report, = queued
                assert store.is_open(store.get(report.re))
                assert post.watch_file(tmp_path, 'one').is_file()
                store.write(report)
                extra_input.append(new('report', 'two', 'one', 'synthetic additional input'))

    clock = Clock()

    def record_retirement(runtime, name, registration):
        open_recipients = {m.to for m in store.all() if m.kind == 'order' and store.is_open(m)}
        waiting = exercise.attempts.undelivered(store, name)
        retired.append((name, clock.elapsed, open_recipients, waiting))
        retire(runtime, name, registration)

    monkeypatch.setattr(store, 'new', queue_first_report)
    monkeypatch.setattr(drill, 'time', clock)
    monkeypatch.setattr(drill.inbox_watch, 'retire', record_retirement)
    exercise.matrix('synthetic')

    assert retired == [('one', 0.1, {'two'}, []), ('two', 0.1, set(), [])]
    extra_attempt, = exercise.attempts.for_message(extra_input[0].id)
    assert extra_attempt.result == 'watch'
    assert not any(post.watch_file(tmp_path, name).exists() for name in ship.seats)
    assert all(check.passed for check in exercise.checks), '\n'.join(map(str, exercise.checks))


def matrix(tmp_path, monkeypatch, *, settles=True, duplicate=False, result=None, publish_reports=None):
    ship = SimpleNamespace(runtime=tmp_path / 'runtime',
        seats={'one': None, 'two': None}, session_of=lambda _: SimpleNamespace(human=False))
    exercise = drill.Drill(ship, None, patience=0.1)
    exercise.seats = lambda: []
    attempts = []

    class Clock:
        elapsed = 0.0
        closed = False
        published = False

        def monotonic(self):
            return self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds
            orders = [message for message in exercise.store.all() if message.kind == 'order']
            if not attempts:
                for order in orders:
                    attempt = exercise.attempts.open(order, order.to, '%synthetic', 1, None)
                    attempts.append(attempt)
                    if result is not None:
                        exercise.attempts.close(attempt, result, 'synthetic unfinished receipt')
            # Reports become visible after the global wait's last predicate.
            if self.elapsed >= 0.2 and not self.closed:
                self.closed = True
                if publish_reports is None:
                    for order in orders:
                        exercise.store.new('report', order.to, order.sender, 'done', re=order.id)
                else:
                    publish_reports(exercise, orders)
            if settles and self.elapsed >= 0.25 and not self.published:
                self.published = True
                for attempt in attempts:
                    exercise.attempts.close(attempt, 'delivered', 'synthetic receipt published later')
                if duplicate:
                    extra = exercise.attempts.open(orders[0], orders[0].to, '%synthetic', 1, None)
                    exercise.attempts.close(extra, 'delivered', 'synthetic duplicate')

    clock = Clock()
    monkeypatch.setattr(drill, 'time', clock)
    return exercise, clock


@pytest.mark.parametrize('duplicate', [False, True])
def test_matrix_observes_late_attempt_after_report_at_global_deadline(tmp_path, monkeypatch, duplicate):
    exercise, clock = matrix(tmp_path, monkeypatch, duplicate=duplicate)
    exercise.matrix('synthetic')
    # Independently finish the publisher even if the old matrix has already returned.
    clock.sleep(0.1)
    assert all(attempt.result == 'delivered' for attempt in exercise.attempts.all())
    assert all(check.passed for check in exercise.checks) is not duplicate, '\n'.join(map(str, exercise.checks))
    assert all('closed by rep-' in check.detail for check in exercise.checks[:-1])


@pytest.mark.parametrize('result', [None, 'pending', 'blind'])
def test_matrix_receipt_timeout_is_bounded_and_names_actual_attempt_state(tmp_path, monkeypatch, result):
    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result=result)
    exercise.matrix('synthetic')
    assert clock.elapsed <= 0.300001
    assert [attempt.result for attempt in exercise.attempts.all()] == [result, result]
    for check in exercise.checks[:-1]:
        assert not check.passed
        assert f"attempts {[result or 'unfinished']}" in check.detail
        assert 'closed by rep-' in check.detail
    assert exercise.checks[-1].passed


def queue_reports(exercise, orders):
    for order in orders:
        report = exercise.store.prepare('report', order.to, order.sender, 'done', re=order.id)
        post.write_drop(exercise.ship.runtime, report)


def file_on_grace_sleep(clock, exercise, *, duplicate=False):
    advance = clock.sleep

    def sleep(seconds):
        if clock.elapsed >= 0.2:
            post.file_drops(exercise.store)
            if duplicate:
                order = next(message for message in exercise.store.all()
                             if message.kind == 'order' and message.sender == 'one')
                extra = exercise.attempts.open(order, order.to, '%synthetic', 1, None)
                exercise.attempts.close(extra, 'delivered', 'synthetic duplicate')
        advance(seconds)

    clock.sleep = sleep


@pytest.mark.parametrize('duplicate', [False, True])
def test_matrix_waits_for_a_matching_drop_and_counts_accepted_deliveries(tmp_path, monkeypatch, duplicate):
    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered',
                             publish_reports=queue_reports)
    file_on_grace_sleep(clock, exercise, duplicate=duplicate)
    exercise.matrix('synthetic')
    assert clock.elapsed == pytest.approx(0.3)
    assert sum(not check.passed for check in exercise.checks) == int(duplicate)
    assert all('matching report seen in drop' in check.detail for check in exercise.checks[:-1])
    assert exercise.checks[-1].detail == '2 of 2'


def test_matrix_observes_filing_during_the_drop_scan(tmp_path, monkeypatch):
    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered',
                             publish_reports=queue_reports)
    read_drop = exercise._report_in_drop

    def file_between_reads(order):
        if order.to == 'two':
            post.file_drops(exercise.store)
        return read_drop(order)

    monkeypatch.setattr(exercise, '_report_in_drop', file_between_reads)
    exercise.matrix('synthetic')
    assert all(check.passed for check in exercise.checks), '\n'.join(map(str, exercise.checks))
    assert clock.elapsed == pytest.approx(0.2)
    assert all('matching report seen in drop' not in check.detail for check in exercise.checks)


@pytest.mark.parametrize('case', ['missing', 'wrong-parent', 'wrong-sender', 'wrong-folder', 'wrong-kind',
                                  'wrong-id', 'wrong-filename', 'invalid-json', 'invalid-body', 'oversize'])
def test_matrix_does_not_wait_for_a_missing_or_invalid_drop(tmp_path, monkeypatch, case):
    def publish(exercise, orders):
        for order, unrelated in zip(orders, reversed(orders)):
            report = exercise.store.prepare('report', order.to, order.sender, 'done', re=order.id)
            folder = post.drop_dir(exercise.ship.runtime, order.to)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f'{report.id}.json'
            if case == 'missing':
                continue
            if case == 'wrong-folder':
                path = post.drop_dir(exercise.ship.runtime, order.sender) / path.name
                path.parent.mkdir(parents=True, exist_ok=True)
            elif case == 'wrong-filename':
                path = path.with_stem(path.stem[:-1] + ('1' if path.stem.endswith('0') else '0'))
            changes = {'wrong-parent': {'re': unrelated.id},
                       'wrong-sender': {'sender': order.sender}, 'wrong-kind': {'kind': 'ack'},
                       'wrong-id': {'id': 'rep-invalid'}, 'invalid-body': {'body': 12}}
            if case == 'oversize':
                report = replace(report, body='x' * post.DROP_MAX_BYTES)
            document = '{' if case == 'invalid-json' else replace(report, **changes.get(case, {})).to_json()
            path.write_text(document)

    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered', publish_reports=publish)
    exercise.matrix('synthetic')
    assert clock.elapsed == pytest.approx(0.2)
    assert not any(check.passed for check in exercise.checks)
    assert all('closed by nobody' in check.detail for check in exercise.checks[:-1])


def test_matrix_does_not_close_on_an_unfiled_drop_after_shared_grace(tmp_path, monkeypatch):
    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered',
                             publish_reports=queue_reports)
    exercise.matrix('synthetic')
    assert clock.elapsed == pytest.approx(0.3)
    assert not any(check.passed for check in exercise.checks)
    assert all('closed by nobody; matching report seen in drop' in check.detail for check in exercise.checks[:-1])
    assert exercise.checks[-1].detail == '0 of 2'


@pytest.mark.parametrize('late', ['report', 'receipt'])
def test_matrix_discards_evidence_after_an_overshooting_grace_wake(tmp_path, monkeypatch, late):
    exercise, clock = matrix(tmp_path, monkeypatch, settles=False,
                             result='delivered' if late == 'report' else None,
                             publish_reports=queue_reports if late == 'report' else None)
    advance = clock.sleep

    def sleep(seconds):
        if clock.elapsed >= 0.2:
            advance(seconds + 0.05)
            if late == 'report':
                post.file_drops(exercise.store)
            else:
                for attempt in exercise.attempts.all():
                    exercise.attempts.close(attempt, 'delivered', 'published after the deadline')
        else:
            advance(seconds)

    clock.sleep = sleep
    exercise.matrix('synthetic')
    assert clock.elapsed == pytest.approx(0.35)
    assert not any(check.passed for check in exercise.checks[:-1])
    assert exercise.checks[-1].detail == ('0 of 2' if late == 'report' else '2 of 2')


def test_matrix_rechecks_duplicates_while_another_report_is_waiting(tmp_path, monkeypatch):
    def publish(exercise, orders):
        first, second = orders
        exercise.store.new('report', first.to, first.sender, 'done', re=first.id)
        queue_reports(exercise, [second])

    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered', publish_reports=publish)
    file_on_grace_sleep(clock, exercise, duplicate=True)
    exercise.matrix('synthetic')
    first, second, summary = exercise.checks
    assert not first.passed and "attempts ['delivered', 'delivered']" in first.detail
    assert second.passed and summary.passed


def test_matrix_never_borrows_grace_for_an_order_missing_its_report(tmp_path, monkeypatch):
    def publish(exercise, orders):
        queue_reports(exercise, orders[:1])

    exercise, clock = matrix(tmp_path, monkeypatch, settles=False, result='delivered', publish_reports=publish)
    advance = clock.sleep

    def sleep(seconds):
        if clock.elapsed >= 0.2:
            post.file_drops(exercise.store)
            second = next(m for m in exercise.store.all() if m.kind == 'order' and m.sender == 'two')
            exercise.store.new('report', second.to, second.sender, 'done', re=second.id)
        advance(seconds)

    clock.sleep = sleep
    exercise.matrix('synthetic')
    first, second, summary = exercise.checks
    assert first.passed
    assert not second.passed and 'closed by nobody' in second.detail
    assert not summary.passed and summary.detail == '1 of 2'


@pytest.mark.parametrize('box,present,permitted', [
    ('', True, True),
    (human_wake.LINE, True, True),
    (human_wake.LINE + ' ', True, False),
    (human_wake.LINE + '\n', True, False),
    (human_wake.LINE + '\nordinary message', True, False),
    (' ' + human_wake.LINE, True, False),
    (human_wake.LINE[:-1], True, False),
    ('ordinary draft', True, False),
    (None, True, False),
    ('', False, False),
])
def test_matrix_human_box_allows_only_empty_or_exact_fixed_waking_line(tmp_path, box, present, permitted):
    screen = SimpleNamespace(box=box) if present else None
    seat = SimpleNamespace(name='desk', session=SimpleNamespace(human=True),
                           pane=lambda: SimpleNamespace(id='%synthetic'),
                           harness=SimpleNamespace(screen=lambda _: screen))
    exercise = drill.Drill(SimpleNamespace(runtime=tmp_path, seats={}),
                           SimpleNamespace(capture=lambda _: 'synthetic frame'), patience=0.1)
    exercise.seats = lambda: [seat]
    exercise.matrix('synthetic')
    check = exercise.checks[-1]
    assert check.name == 'synthetic: desk box has only permitted input'
    assert check.passed is permitted
