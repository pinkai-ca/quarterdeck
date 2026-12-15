"""A completed inbox reading is reused only while every input and its tail stand."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from types import SimpleNamespace
import time

import pytest

from quarterdeck import compaction, durable, post, refusal, service, service_inbox
from quarterdeck.ship import ShipError

from .test_accounting_gate import AgedClock


def moved(path):
    """What a change to a folder moves: its identity, size and modification times. Never its access time,
    which a read moves, and which crosses a second on a slow runner (GitHub, 3.12, 314605e7)."""
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@pytest.fixture
def inboxes(tmp_path, monkeypatch):
    folder = tmp_path / 'ship'
    runtime = folder / 'runtime'
    runtime.mkdir(parents=True)
    (folder / 'ship.toml').write_text('[ship]\n')
    store = post.Store(runtime)
    svc = SimpleNamespace(runtime=runtime, store=store,
                          ship=SimpleNamespace(seats={'worker': None, 'issuer': None}),
                          log=lambda *a, **kw: None)
    real_time_ns = time.time_ns  # bound before the shared time module's own is patched below
    clock = AgedClock(real_time_ns, 10_000_000_000, at=datetime(2032, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(service_inbox.time, 'time_ns', lambda: clock.ns)
    monkeypatch.setattr(post, 'now', lambda: clock.at)
    order = store.new('order', 'issuer', 'worker', 'synthetic', due='literal due time')
    for name in svc.ship.seats:
        refusal.path(runtime, name).parent.mkdir(parents=True, exist_ok=True)
        post.render_inbox(runtime, store, name)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    return svc, order, clock


def test_quiet_warm_pass_does_no_rendering_reading_or_writing(inboxes, monkeypatch):
    svc, _, _ = inboxes
    def unexpected(*a, **kw):
        pytest.fail('quiet inbox pass did work')
    monkeypatch.setattr(post, 'inbox_reading', unexpected)
    monkeypatch.setattr(post.post_dir, 'read_text', unexpected)
    monkeypatch.setattr(durable, 'replace_file', unexpected)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None


def test_full_render_deadline_is_independent_of_wall_time_and_partial_passes(inboxes, monkeypatch):
    svc, _, clock = inboxes
    started = monotonic = svc.inbox_full_due
    monkeypatch.setattr(service_inbox.time, 'monotonic', lambda: monotonic)
    service.Service.inboxes(svc)
    assert not svc.inbox_certificate.deadlines
    assert svc.inbox_full_due == started + 600

    calls = []
    fail = False
    original = post.inbox_reading

    def reading(store, name, **options):
        calls.append(name)
        if fail and name == 'worker':
            raise ShipError('synthetic inbox read failure')
        return original(store, name, **options)

    monkeypatch.setattr(post, 'inbox_reading', reading)
    monotonic = started + 300
    (svc.runtime / 'post' / 'inbox' / 'worker.md').unlink()
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert svc.inbox_full_due == started + 600

    calls.clear()
    monotonic = started + 599.999
    clock.at += timedelta(days=1)
    previous = svc.inbox_certificate
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is previous and calls == []

    monotonic = started + 600
    fail = True
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    assert svc.inbox_certificate is None
    assert svc.inbox_full_due == started + 600

    calls.clear()
    monotonic = started + 601
    fail = False
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    assert svc.inbox_certificate is not None and svc.inbox_full_due == started + 1201


@pytest.mark.parametrize('target', [
    'post/store', 'post/imports', 'post/addressed', 'post/forwarded',
    'trusted/worker/refusal.json', 'trusted/worker/compaction.json',
    'ship.toml', 'membership', 'inbox-content', 'inbox-removed', 'inbox-folder',
])
def test_each_input_alone_rebuilds(inboxes, monkeypatch, target):
    svc, order, _ = inboxes
    previous_store = svc.store
    runtime = svc.runtime
    inbox = runtime / 'post/inbox/worker.md'
    if target == 'membership':
        svc.ship.seats['new-seat'] = None
    elif target == 'ship.toml':
        (runtime.parent / target).write_text('[ship]\n# changed\n')
    elif target == 'inbox-content':
        inbox.write_text('out of date\n')
    elif target == 'inbox-removed':
        inbox.unlink()
    elif target == 'inbox-folder':
        parent = inbox.parent
        parent.rename(parent.with_name('previous-inbox'))
        parent.mkdir()
        for name in svc.ship.seats:
            (parent / f'{name}.md').write_text((parent.with_name('previous-inbox') / f'{name}.md').read_text())
    elif target == 'post/store':
        # The closing report goes to ANOTHER seat; worker's order still changes.
        post.Store(runtime).new('report', 'worker', 'issuer', 'done', re=order.id)
    elif target.endswith('/refusal.json'):
        path = runtime / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"format": 1, "seat": "worker", "events": []}')
    elif target.endswith('/compaction.json'):
        monkeypatch.setattr(service_inbox, 'forward_post',
                            SimpleNamespace(declared=lambda _: {'worker': 'worker@elsewhere'}))
        service.Service.inboxes(svc)
        previous_store = svc.store
        compaction.save(runtime, 'worker', compaction.new())
    else:
        path = runtime / target
        path.mkdir(parents=True)
        # Immutable ancillary records are published into their own directories.
        (path / 'unused.json').write_text('{}')
    calls, original = [], post.inbox_reading
    def read(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)
    monkeypatch.setattr(post, 'inbox_reading', read)
    service.Service.inboxes(svc)
    expected = {'worker'} if target in ('trusted/worker/refusal.json', 'inbox-content', 'inbox-removed') else {
        'worker', 'issuer', *({'new-seat'} if target == 'membership' else ())}
    assert set(calls) == expected and len(calls) == len(expected)
    if target == 'post/store':
        assert svc.store is previous_store, 'ordinary arrivals retain the incremental reader'
    elif target in ('ship.toml', 'membership', 'post/imports', 'post/addressed', 'post/forwarded',
                    'trusted/worker/compaction.json'):
        assert svc.store is not previous_store, 'projection changes require a fresh reader'
    assert inbox.read_text() == post.inbox_text(svc.store, 'worker')
    if target == 'post/store':
        assert '## Open (0)' in inbox.read_text() and 'closed by rep-' in inbox.read_text()


def test_a_question_answer_to_another_seat_rebuilds(inboxes):
    svc, _, _ = inboxes
    question = svc.store.new('question', 'issuer', 'worker', 'which?')
    service.Service.inboxes(svc)
    service.Service.inboxes(svc)
    svc.store.new('answer', 'worker', 'issuer', 'this one', re=question.id)
    service.Service.inboxes(svc)
    assert '## Open (1)' in (svc.runtime / 'post/inbox/worker.md').read_text()


@pytest.mark.parametrize('file', ['refusal.json', 'compaction.json'])
def test_existing_mutable_journal_edit_without_directory_change_rebuilds(inboxes, monkeypatch, file):
    svc, _, _ = inboxes
    if file == 'compaction.json':
        monkeypatch.setattr(service_inbox, 'forward_post',
                            SimpleNamespace(declared=lambda _: {'worker': 'worker@elsewhere'}))
    path = svc.runtime / 'trusted/worker' / file
    path.parent.mkdir(parents=True, exist_ok=True)
    value = ({'format': 1, 'seat': 'worker', 'events': []} if file == 'refusal.json'
             else compaction.new())
    path.write_text(json.dumps(value))
    service.Service.inboxes(svc)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    previous_store = svc.store
    directory = moved(path.parent)
    with path.open('a') as stream:
        stream.write(' ')
    assert moved(path.parent) == directory
    calls, original = [], post.inbox_reading
    def read(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)
    monkeypatch.setattr(post, 'inbox_reading', read)
    service.Service.inboxes(svc)
    if file == 'compaction.json':
        assert calls == ['worker', 'issuer']
        assert svc.store is not previous_store
    else:
        assert calls == ['worker']
        assert svc.store is previous_store


def test_import_and_addressed_publication_change_inbox_without_store_change(inboxes):
    svc, order, _ = inboxes
    runtime = svc.runtime
    original = moved(svc.store.dir)
    digest = hashlib.sha256((svc.store.dir / f'{order.id}.json').read_bytes()).hexdigest()
    imported = runtime / 'post/imports' / f'{order.id}.json'
    imported.parent.mkdir()
    imported.write_text(json.dumps(dict(origin='ship', context=True, sha256=digest)))
    service.Service.inboxes(svc)
    inbox = runtime / 'post/inbox/worker.md'
    assert '## Open (0)' in inbox.read_text()
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    addressed = runtime / 'post/addressed' / f'{order.id}.json'
    addressed.parent.mkdir()
    addressed.write_text(json.dumps(dict(format=1, id=order.id, sha256=digest)))
    service.Service.inboxes(svc)
    assert '## Open (1)' in inbox.read_text()
    assert moved(svc.store.dir) == original


@pytest.mark.parametrize('offset', [-1, 0, 1])
def test_recent_timestamps_never_become_a_certificate_by_aging(inboxes, offset):
    svc, _, clock = inboxes
    inputs = service_inbox.inputs(svc)
    newest = max(item.changed for item in (*inputs.projection, inputs.messages, *inputs.refusals.values(),
                                           inputs.folder, *inputs.outputs.values()))
    clock.ns = newest + post.POST_TIMESTAMP_TICK_NS + offset
    service.Service.inboxes(svc)
    assert (svc.inbox_certificate is not None) == (offset > 0)
    if offset <= 0:
        clock.ns = newest + post.POST_TIMESTAMP_TICK_NS + 1
        service.Service.inboxes(svc)
        assert svc.inbox_certificate is not None


def test_failed_pass_and_restart_have_no_certificate(inboxes, monkeypatch):
    svc, _, _ = inboxes
    real = post.inbox_reading
    svc.inbox_certificate = None
    calls = []
    def fail(*args, **kwargs):
        calls.append(args[1])
        raise ShipError('synthetic failed read')
    monkeypatch.setattr(post, 'inbox_reading', fail)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is None and calls == ['worker', 'issuer']
    monkeypatch.setattr(post, 'inbox_reading', real)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    restarted = SimpleNamespace(**{k: v for k, v in vars(svc).items() if k != 'inbox_certificate'})
    monkeypatch.setattr(post, 'inbox_reading', fail)
    service.Service.inboxes(restarted)
    assert restarted.inbox_certificate is None and len(calls) == 4


def test_change_during_render_remains_owed(inboxes, monkeypatch):
    svc, _, _ = inboxes
    svc.inbox_certificate = None
    original = post.inbox_reading
    def change(*args, **kwargs):
        data = original(*args, **kwargs)
        if args[1] == 'worker':
            svc.store.new('order', 'issuer', 'worker', 'arrived during rendering')
        return data
    monkeypatch.setattr(post, 'inbox_reading', change)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is None
    monkeypatch.setattr(post, 'inbox_reading', original)
    service.Service.inboxes(svc)
    assert 'arrived during rendering' in (svc.runtime / 'post/inbox/worker.md').read_text()


def test_received_tail_expires_at_its_exact_boundary_and_clock_reversal_rebuilds(inboxes, monkeypatch):
    svc, _, clock = inboxes
    at = datetime(2032, 1, 1, tzinfo=timezone.utc)
    note = post.Message('rep-clock', 'report', 'issuer', 'worker', at, 'tail entry')
    svc.store.write(note)
    clock.at = at + post.INBOX_TAIL_AGE - timedelta(seconds=1)
    service.Service.inboxes(svc)
    service.Service.inboxes(svc)
    path = svc.runtime / 'post/inbox/worker.md'
    assert 'tail entry' in path.read_text() and svc.inbox_certificate is not None
    clock.at = at + post.INBOX_TAIL_AGE
    service.Service.inboxes(svc)
    assert 'tail entry' in path.read_text()
    clock.at += timedelta(microseconds=1)
    service.Service.inboxes(svc)
    assert 'tail entry' not in path.read_text()
    service.Service.inboxes(svc)
    clock.at = at + post.INBOX_TAIL_AGE - timedelta(seconds=1)
    service.Service.inboxes(svc)
    assert 'tail entry' in path.read_text()


def test_unavailable_fingerprint_keeps_reading_every_pass(inboxes, monkeypatch):
    svc, _, _ = inboxes
    monkeypatch.setattr(service_inbox, 'inputs', lambda _: (_ for _ in ()).throw(OSError('synthetic')))
    for _ in range(2):
        service.Service.inboxes(svc)
        assert svc.inbox_certificate is None


def rendered_seats(monkeypatch):
    calls, original = [], post.inbox_reading

    def read(store, seat, **kwargs):
        calls.append(seat)
        return original(store, seat, **kwargs)

    monkeypatch.setattr(post, 'inbox_reading', read)
    return calls


def test_each_observation_stats_shared_ancestors_once(inboxes, monkeypatch):
    svc, _, _ = inboxes
    path_type = type(svc.runtime)
    original = path_type.lstat
    paths = []

    def lstat(path, *args, **kwargs):
        paths.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(path_type, 'lstat', lstat)
    first = service_inbox.inputs(svc)
    assert svc.runtime in paths and svc.runtime / 'post' in paths
    assert len(paths) == len(set(paths))
    count = len(paths)
    assert service_inbox.inputs(svc) == first
    assert paths[:count] == paths[count:]


def test_incremental_inboxes_match_full_render_bytes(inboxes, monkeypatch):
    svc, order, clock = inboxes
    monkeypatch.setattr(service_inbox, 'time', SimpleNamespace(monotonic=lambda: 1000, time_ns=lambda: clock.ns))
    svc.ship.seats['other'] = None
    svc.ship.seats['helper'] = SimpleNamespace(role='hand')
    paths = {name: svc.runtime / 'post/inbox' / f'{name}.md' for name in svc.ship.seats}
    for name in svc.ship.seats:
        refusal.path(svc.runtime, name).parent.mkdir(parents=True, exist_ok=True)
        post.render_inbox(svc.runtime, svc.store, name, open_only=name == 'helper')
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None

    def read_pass():
        with monkeypatch.context() as trace:
            calls = rendered_seats(trace)
            service.Service.inboxes(svc)
        return calls

    def check(step, expected):
        calls = read_pass()
        reference = post.Store(svc.runtime)
        for name, path in paths.items():
            fresh = post.inbox_text(reference, name, open_only=name == 'helper').encode('utf-8')
            assert path.read_bytes() == fresh, f'{step}: stale inbox bytes for {name}'
        assert calls == expected
        assert svc.inbox_certificate is not None
        assert read_pass() == []

    check('warm baseline', [])
    hand_order = svc.store.new('order', 'issuer', 'helper', 'Check the café menu')
    check('new hand order', ['helper'])
    assert hand_order.body in paths['helper'].read_text()
    svc.store.new('report', 'issuer', 'worker', 'Amendment addressed to the worker', re=order.id)
    check('amend order', ['worker'])
    report = svc.store.new('report', 'worker', 'ship', 'Finished', re=order.id)
    check('close worker order with a report to ship', ['worker'])
    assert f'closed by {report.short}' in paths['worker'].read_text()
    # A later arrival can carry an earlier timestamp and become the closing report.
    late = post.Message('rep-late', 'report', 'worker', 'other', clock.at - timedelta(seconds=1),
                        'Earlier closing report', re=order.id)
    svc.store.write(late)
    check('replace the chosen closure with a late reply', ['worker', 'other'])
    inbox = paths['worker'].read_text()
    assert f'closed by {late.short}' in inbox and 'Amendment addressed to the worker' in inbox

    question = svc.store.new('question', 'issuer', 'worker', 'Which?')
    check('ask question', ['worker'])
    svc.store.new('answer', 'worker', 'other', 'This one', re=question.id)
    check('answer question across seats', ['worker', 'other'])

    svc.store.new('report', 'helper', 'other', 'Menu checked', re=hand_order.id)
    check('close hand order', ['other', 'helper'])
    hand_inbox = paths['helper'].read_text()
    assert '## Open (0)' in hand_inbox and '## Received' not in hand_inbox
    assert hand_order.body not in hand_inbox

    refused = svc.store.new('order', 'issuer', 'worker', 'Body to withhold')
    check('new worker order', ['worker'])
    assert refused.body in paths['worker'].read_text()
    event = dict(stage='claimed', launch={}, turn=None, quarantined=[dict(message=refused.id)], notices=[])
    refusal.save(svc.runtime, 'worker', [event])
    check('refuse worker order', ['worker'])
    inbox = paths['worker'].read_text()
    assert 'withheld: refused by the provider' in inbox and refused.body not in inbox

    path = svc.store.dir / f'{order.id}.json'
    durable.replace_file(path, replace(order, to='issuer').to_json())
    check('atomically replace an order', list(svc.ship.seats))


def test_refusal_redaction_and_malformed_journal_fallback(inboxes, monkeypatch):
    svc, order, _ = inboxes
    calls = rendered_seats(monkeypatch)
    target = refusal.path(svc.runtime, 'worker')
    event = dict(stage='claimed', launch={}, turn=None, quarantined=[dict(message=order.id)], notices=[])
    refusal.save(svc.runtime, 'worker', [event])
    service.Service.inboxes(svc)
    assert calls == ['worker']
    inbox = svc.runtime / 'post/inbox/worker.md'
    assert 'withheld: refused by the provider' in inbox.read_text() and order.body not in inbox.read_text()

    calls.clear()
    target.write_text('{')
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer'] and svc.inbox_certificate is None
    assert post.UNREADABLE in inbox.read_text() and order.body not in inbox.read_text()

    calls.clear()
    refusal.save(svc.runtime, 'worker', [])
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer'] and svc.inbox_certificate is not None
    assert order.body in inbox.read_text()


def test_message_replacement_clears_old_recipient_and_renders_new_one(inboxes, monkeypatch):
    svc, order, _ = inboxes
    calls = rendered_seats(monkeypatch)
    path = svc.store.dir / f'{order.id}.json'
    durable.replace_file(path, order.to_json().replace('"to": "worker"', '"to": "issuer"'))
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    for name, expected in [('worker', False), ('issuer', True)]:
        text = (svc.runtime / 'post/inbox' / f'{name}.md').read_text()
        assert (order.body in text) is expected


def test_edit_to_a_skipped_output_during_a_pass_is_repaired(inboxes, monkeypatch):
    svc, _, _ = inboxes
    svc.store.new('order', 'issuer', 'worker', 'Targeted arrival')
    original = post.inbox_reading
    output = svc.runtime / 'post/inbox/issuer.md'

    def change(store, seat, **kwargs):
        assert seat == 'worker'
        output.write_text('A simultaneous edit')
        return original(store, seat, **kwargs)

    monkeypatch.setattr(post, 'inbox_reading', change)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is None
    monkeypatch.setattr(post, 'inbox_reading', original)
    service.Service.inboxes(svc)
    assert 'A simultaneous edit' not in output.read_text()


def test_settled_notice_rechecks_its_own_external_evidence(inboxes, monkeypatch):
    from quarterdeck import post_notices

    svc, _, clock = inboxes
    later_launch = None

    def launch(*args, **kwargs):
        return later_launch, None

    monkeypatch.setattr(post_notices, '_launch_times', launch)
    svc.store.new('report', 'ship', 'worker', 'moved to pool mine from theirs at its wall')
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    calls = rendered_seats(monkeypatch)
    later_launch = clock.at + timedelta(seconds=1)
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert 'settled by a later launch' in (svc.runtime / 'post/inbox/worker.md').read_text()


def test_a_context_only_report_closes_local_work_without_entering_its_recipients_inbox(inboxes, monkeypatch):
    svc, order, clock = inboxes
    runtime = svc.runtime
    message = post.Message('rep-context', 'report', 'worker@ship', 'issuer@ship', clock.at,
                           'A copied ancestor for reference only', re=order.id)
    raw = message.to_json()
    imported = runtime / 'post/imports' / f'{message.id}.json'
    imported.parent.mkdir()
    imported.write_text(json.dumps(dict(origin='peer', context=True, sha256=hashlib.sha256(raw.encode()).hexdigest())))
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    calls = rendered_seats(monkeypatch)
    durable.replace_file(svc.store.dir / f'{message.id}.json', raw)
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert svc.inbox_certificate is not None
    assert 'closed by rep-context' in (runtime / 'post/inbox/worker.md').read_text()
    assert message.body not in (runtime / 'post/inbox/issuer.md').read_text()


def test_new_forwarding_projection_replaces_both_seats_output(inboxes, monkeypatch):
    svc, order, _ = inboxes
    runtime = svc.runtime
    raw = (svc.store.dir / f'{order.id}.json').read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    forwarded = runtime / 'post/forwarded' / f'{order.id}.json'
    forwarded.parent.mkdir()
    forwarded.write_text(json.dumps({'format': 1, 'id': order.id, 'sha256': digest,
                                     'from': 'worker@ship', 'to': 'issuer@ship',
                                     'via': ['worker@ship', 'issuer@ship']}))
    addressed = runtime / 'post/addressed' / f'{order.id}.json'
    addressed.parent.mkdir()
    addressed.write_text(json.dumps(dict(format=1, id=order.id, sha256=digest)))
    calls = rendered_seats(monkeypatch)
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    assert order.body not in (runtime / 'post/inbox/worker.md').read_text()
    assert order.body in (runtime / 'post/inbox/issuer.md').read_text()


def test_first_refusal_can_create_its_own_directory(inboxes, monkeypatch):
    svc, order, _ = inboxes
    for name in svc.ship.seats:
        refusal.path(svc.runtime, name).parent.rmdir()
    refusal.path(svc.runtime, 'worker').parent.parent.rmdir()
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    calls = rendered_seats(monkeypatch)
    event = dict(stage='claimed', launch={}, turn=None, quarantined=[dict(message=order.id)], notices=[])
    refusal.save(svc.runtime, 'worker', [event])
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert svc.inbox_certificate is not None


def test_an_output_overwritten_after_our_write_does_not_certify(inboxes, monkeypatch):
    svc, _, _ = inboxes
    svc.store.new('order', 'issuer', 'worker', 'Targeted arrival')
    original = post.write_inbox

    def change(*args):
        path, written = original(*args)
        assert written
        path.write_text('A simultaneous edit to the selected inbox')
        return path, written

    monkeypatch.setattr(post, 'write_inbox', change)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is None
    monkeypatch.setattr(post, 'write_inbox', original)
    service.Service.inboxes(svc)
    assert 'Targeted arrival' in (svc.runtime / 'post/inbox/worker.md').read_text()


def test_malformed_import_projection_uses_the_regular_fallback(inboxes, monkeypatch):
    svc, _, clock = inboxes
    runtime = svc.runtime
    message = post.Message('rep-context', 'report', 'worker@ship', 'issuer@ship', clock.at, 'Copied message')
    raw = message.to_json()
    digest = hashlib.sha256(raw.encode()).hexdigest()
    imported = runtime / 'post/imports' / f'{message.id}.json'
    imported.parent.mkdir()
    imported.write_text(json.dumps(dict(origin='peer', context=True, sha256=digest)))
    addressed = runtime / 'post/addressed' / f'{message.id}.json'
    addressed.parent.mkdir()
    addressed.write_text('{}')
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    calls = rendered_seats(monkeypatch)
    durable.replace_file(svc.store.dir / f'{message.id}.json', raw)
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    assert svc.inbox_certificate is None
    addressed.write_text(json.dumps(dict(format=1, id=message.id, sha256=digest)))
    calls.clear()
    service.Service.inboxes(svc)
    assert calls == ['worker', 'issuer']
    assert svc.inbox_certificate is not None
    assert message.body in (runtime / 'post/inbox/issuer.md').read_text()


@pytest.mark.parametrize('age_offset, rendered', [
    (-timedelta(microseconds=1), ['worker']),
    (timedelta(), ['worker']),
    (timedelta(microseconds=1), []),
])
def test_settled_notice_dependency_ends_after_the_exact_tail_cutoff(inboxes, monkeypatch, age_offset, rendered):
    svc, _, clock = inboxes
    at = clock.at - post.INBOX_TAIL_AGE - age_offset
    notice = post.Message('rep-old-pool', 'report', 'ship', 'worker', at,
                          'moved to pool mine from theirs at its wall')
    svc.store.write(notice)
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None
    calls = rendered_seats(monkeypatch)

    service.Service.inboxes(svc)
    assert calls == rendered


def test_recent_notice_can_enter_the_byte_capped_tail_after_its_label_changes(inboxes, monkeypatch):
    from quarterdeck import post_notices

    svc, _, clock = inboxes
    launch = clock.at + timedelta(seconds=1)
    monkeypatch.setattr(post_notices, '_launch_times', lambda *args, **kwargs: (launch, None))
    notice = svc.store.new('report', 'ship', 'worker', 'moved to pool mine from theirs at its wall')
    headings = f'## Received ({post.INBOX_TAIL_MESSAGES})\n\n{post._older_line(1)}\n'
    line = '\n'.join(post._entry(notice, None)) + '\n'
    monkeypatch.setattr(post, 'INBOX_TAIL_BYTES', len((headings + line).encode()))
    target = svc.runtime / 'post/inbox/worker.md'
    service.Service.inboxes(svc)
    assert svc.inbox_certificate is not None and notice.body not in target.read_text()
    calls = rendered_seats(monkeypatch)

    launch = None
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert notice.body in target.read_text()


def test_untold_foreign_refusal_on_an_old_open_order_still_rechecks(inboxes, monkeypatch):
    svc, _, clock = inboxes
    foreign_exists = False
    monkeypatch.setattr(post, '_sender_seat', lambda store: lambda sender: foreign_exists)
    order = post.Message('ord-old-foreign', 'order', 'speaker@peer', 'worker',
                         clock.at - 2 * post.INBOX_TAIL_AGE, 'An old open order')
    svc.store.write(order)
    event = dict(stage='claimed', launch={}, turn=None, quarantined=[dict(message=order.id)], notices=[])
    refusal.save(svc.runtime, 'worker', [event])
    service.Service.inboxes(svc)
    target = svc.runtime / 'post/inbox/worker.md'
    assert refusal.NOT_TOLD in target.read_text()
    calls = rendered_seats(monkeypatch)

    foreign_exists = True
    service.Service.inboxes(svc)
    assert calls == ['worker']
    assert refusal.UNTOLD in target.read_text()


def check_inbox_counts(svc, bodies=0, **causes):
    """Finish one window and check every field, including zero counts."""
    from quarterdeck import service_timing
    timing = svc.service_timings
    timing.since -= service_timing.INTERVAL
    rows = []
    timing.publish(lambda event, **row: rows.append((event, row)))
    [(event, row)] = rows
    assert event == 'service-timing'
    expected = dict(cold=0, unknown=0, young=0, directory=0, file=0, absent_directory_time=0)
    expected.update(causes)
    assert row['inbox_store'] == dict(expected, body_reads=bodies, replacements=sum(causes.values()))
    assert all(type(count) is int for count in row['inbox_store'].values())


def test_store_replacements_classify_directory_creation_removal_and_replacement(inboxes):
    svc, _, _ = inboxes
    check_inbox_counts(svc, 1, cold=1)
    imports = svc.runtime / 'post/imports'
    imports.mkdir()
    service.Service.inboxes(svc)
    imports.rename(imports.with_name('previous'))
    imports.mkdir()
    service.Service.inboxes(svc)
    imports.rmdir()
    service.Service.inboxes(svc)
    check_inbox_counts(svc, 3, directory=3)
    service.Service.inboxes(svc)
    check_inbox_counts(svc)


def test_only_aged_absent_directories_can_count_as_inherited_time_alone(inboxes):
    svc, _, clock = inboxes
    check_inbox_counts(svc, 1, cold=1)
    folder = svc.runtime / 'post'

    # All three absent directories inherit one changed parent time.
    def move_parent_time():
        changed = clock.ns
        os.utime(folder, ns=(changed, changed))
        clock.ns = folder.stat().st_mtime_ns + post.POST_TIMESTAMP_TICK_NS

    move_parent_time()
    clock.ns += 1
    service.Service.inboxes(svc)
    check_inbox_counts(svc, 1, absent_directory_time=1)
    move_parent_time()
    (svc.runtime.parent / 'ship.toml').write_text('[ship]\n# new declaration\n')
    clock.ns += 1
    service.Service.inboxes(svc)
    check_inbox_counts(svc, 1, file=1)
    move_parent_time()  # exactly at the tick is still young
    service.Service.inboxes(svc)
    assert svc.inbox_projection is None
    check_inbox_counts(svc, 1, young=1)
    clock.ns += 1
    service.Service.inboxes(svc)
    check_inbox_counts(svc, 1, cold=1)


def test_inventory_counts_actual_bodies_on_append_replace_remove_and_reuse(inboxes, monkeypatch):
    svc, order, clock = inboxes
    check_inbox_counts(svc, 1, cold=1)
    store = svc.store
    reads = []
    original = post.post_dir.read_bytes

    def observe(path, *args, **kwargs):
        data = original(path, *args, **kwargs)
        if path.parent == store.dir:
            reads.append(path.name)
        return data

    monkeypatch.setattr(post.post_dir, 'read_bytes', observe)
    added = store.dir / 'ord-added.json'
    existing = store.dir / f'{order.id}.json'

    def refresh(*expected):
        # Distinct directory stamps even on a coarse filesystem.
        clock.pin()  # one exact time for the stamp and the reading ten seconds after it
        os.utime(store.dir, ns=(clock.ns, clock.ns))
        clock.ns += 10_000_000_000
        reads.clear()
        service.Service.inboxes(svc)
        assert svc.store is store
        assert sorted(reads) == sorted(path.name for path in expected)
        check_inbox_counts(svc, len(expected))

    durable.replace_file(added, replace(order, id=added.stem).to_json())
    refresh(added)
    refresh()  # same two entries, both bodies reused
    durable.replace_file(added, replace(order, id=added.stem, body='edited').to_json())
    refresh(added, existing)
    added.unlink()
    refresh(existing)


def test_imported_body_counts_once_and_suspended_delivery_is_excluded(inboxes, monkeypatch):
    svc, order, _ = inboxes
    check_inbox_counts(svc, 1, cold=1)
    path = svc.store.dir / f'{order.id}.json'
    imported = svc.runtime / 'post/imports' / path.name
    imported.parent.mkdir()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    imported.write_text(json.dumps(dict(origin='ship', context=False, sha256=digest)))
    reads = []
    original = post.post_dir.read_bytes

    def observe(source, *args, **kwargs):
        data = original(source, *args, **kwargs)
        if source == path:
            reads.append(source)
        return data

    def checkpoint(duty):
        assert duty == 'inboxes'
        if len(reads) == 1:
            with post.suspend_reading(), post.reading_pass(store=svc.store, fresh=True, filed_to='worker'):
                svc.store._cache_at = None
                svc.store._validated.clear()
                svc.store.all()

    svc._accounting_tick = True
    svc.mail_checkpoint = checkpoint
    monkeypatch.setattr(post.post_dir, 'read_bytes', observe)
    service.Service.inboxes(svc)
    assert reads == [path, path]
    check_inbox_counts(svc, 1, directory=1)


def test_incomplete_and_failed_passes_keep_only_work_done(inboxes, monkeypatch):
    svc, _, _ = inboxes
    check_inbox_counts(svc, 1, cold=1)
    (svc.store.dir / 'ignored.json').mkdir()
    with monkeypatch.context() as patch:
        def unavailable(_):
            raise OSError('inputs unavailable')
        patch.setattr(service_inbox, 'inputs', unavailable)
        service.Service.inboxes(svc)
    assert svc.inbox_certificate is None
    check_inbox_counts(svc, 1, unknown=1)

    def fail(_):
        raise RuntimeError('failed after reading')
    monkeypatch.setattr(post, 'render_inbox_reading', fail)
    with pytest.raises(RuntimeError, match='failed after reading'):
        service.Service.inboxes(svc)
    assert svc.inbox_certificate is None
    check_inbox_counts(svc, 1, cold=1)
    post.Store(svc.runtime).all()
    assert svc.service_timings.inbox_store is None


def test_parse_failure_counts_each_read_but_a_failed_open_counts_none(inboxes, monkeypatch):
    svc, order, _ = inboxes
    check_inbox_counts(svc, 1, cold=1)
    path = svc.store.dir / f'{order.id}.json'
    (svc.runtime / 'post/addressed').mkdir()
    path.write_text('{')
    with pytest.raises(json.JSONDecodeError):
        service.Service.inboxes(svc)
    # The failed inventory proof and the ordinary renderer each read the body.
    check_inbox_counts(svc, 2, directory=1)
    original = post.post_dir.read_text

    def unreadable(source, **kwargs):
        if source == path:
            raise PermissionError('unreadable')
        return original(source, **kwargs)

    monkeypatch.setattr(post.post_dir, 'read_text', unreadable)
    with pytest.raises(PermissionError):
        service.Service.inboxes(svc)
    check_inbox_counts(svc, 0, cold=1)
