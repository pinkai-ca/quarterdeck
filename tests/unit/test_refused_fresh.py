"""Generated observations of a refused fresh start of a person's seat, shown while that launch cannot hear.
Nothing is launched, typed or woken."""

from datetime import datetime, timedelta, timezone
import inspect
import json
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, headlines, post, refused_fresh as rf, service, watch

T0 = datetime(2026, 12, 13, 8, 52, 5, tzinfo=timezone.utc)
L1 = SimpleNamespace(pane='%72', pid=359989, at='2026-12-12T11:33:44+00:00', harness='claude')
L2 = SimpleNamespace(pane='%73', pid=400000, at='2026-12-14T10:00:00+00:00', harness='claude')


@pytest.fixture
def desk(tmp_path, monkeypatch):
    state = SimpleNamespace(launch=L1, armed=False)
    trusted = tmp_path / 'trusted' / 'desk'
    trusted.mkdir(parents=True)
    seat = SimpleNamespace(name='desk', trusted=trusted, session=SimpleNamespace(human=True),
                           ship=SimpleNamespace(runtime=tmp_path), launched=lambda: state.launch)
    monkeypatch.setattr(compaction, 'key_for', lambda launched: dict(pane=launched.pane, pid=launched.pid,
                                                                      at=launched.at) if launched else None)
    monkeypatch.setattr(post, 'watch_reading', lambda runtime, name: post.WatchReading(state.armed))
    monkeypatch.setattr(post, 'now', lambda: T0)
    state.seat = seat
    return state


@pytest.mark.parametrize('dimension, words, expected', [
    ('tools-unknown', 'refused: desk asking turn ended with tool state unknown; request retired', 'tool state unknown'),
    ('post-busy', None, 'post busy'),
    (None, "refused: desk superseded by the person's later input; no deferred restart", 'superseded by later input'),
    (None, 'refused: desk asking turn unknown or superseded by later input', 'asking turn not proved'),
    ('undecided', 'refused: something new', 'refused'),
    (None, None, 'refused'),
])
def test_one_fixed_class_never_the_words(dimension, words, expected):
    assert rf.classify(dimension, words) == expected


def test_recorded_at_the_refusal_with_its_launch_and_moment(desk):
    rf.record(desk.seat, 'queued', 'tool state unknown')
    data = json.loads(rf.path(desk.seat).read_text())
    assert data == dict(format=1, launch=dict(pane='%72', pid=359989, at=L1.at), at=T0.isoformat(),
                        route='queued', reason='tool state unknown')
    assert rf.words(desk.seat) == 'desk: fresh start refused at 08:52 UTC (tool state unknown)'


def test_a_reason_outside_the_fixed_classes_is_never_kept(desk):
    rf.record(desk.seat, 'direct', 'refused: Synthetic private words 7f3a')
    assert json.loads(rf.path(desk.seat).read_text())['reason'] == 'refused'
    assert 'Synthetic' not in rf.path(desk.seat).read_text()


def test_a_crew_seat_or_an_unknown_route_records_nothing(desk):
    desk.seat.session.human = False
    rf.record(desk.seat, 'queued', 'post busy')
    assert not rf.path(desk.seat).exists()
    desk.seat.session.human = True
    rf.record(desk.seat, 'elsewhere', 'post busy')
    assert not rf.path(desk.seat).exists()


def test_recording_never_raises(desk, monkeypatch):
    from quarterdeck import durable
    monkeypatch.setattr(durable, 'replace_file', lambda *a: (_ for _ in ()).throw(OSError('disk')))
    rf.record(desk.seat, 'queued', 'post busy')  # the refusal's own answer stands; nothing raises here


def test_an_armed_watch_or_a_new_launch_clears_it_and_unknown_does_not(desk):
    rf.record(desk.seat, 'queued', 'post busy')
    desk.armed = None
    rf.observe(desk.seat)
    assert rf.path(desk.seat).exists()  # an unknown watch is no recovery
    desk.armed = True
    rf.observe(desk.seat)
    assert not rf.path(desk.seat).exists()
    desk.armed = False
    rf.record(desk.seat, 'queued', 'post busy')
    desk.launch = L2
    assert rf.words(desk.seat) is None  # an earlier launch's refusal is never shown
    rf.observe(desk.seat)
    assert not rf.path(desk.seat).exists()


def test_an_unreadable_record_is_shown_and_never_cleared(desk):
    rf.path(desk.seat).write_text('{')
    assert rf.words(desk.seat) == 'desk: fresh start refusal record unreadable'
    desk.armed = True
    rf.observe(desk.seat)
    assert rf.path(desk.seat).exists()


def test_shown_only_while_that_seat_cannot_hear():
    shown = 'desk: fresh start refused at 08:52 UTC (tool state unknown)'
    facts = watch.Facts('ok', 94, 5, 0, needs_human=['desk'], unarmed=['desk'], wake_holds={'desk': 94},
                        fresh_refusals=[shown])
    line = facts.line()
    items = line.split(headlines.SEPARATOR)
    assert items[:2] == ['desk cannot hear you. Type into it', '94 waiting'] and shown in items  # the truthful count
    assert headlines.details(facts)[1] == shown
    assert "for name in holds" in inspect.getsource(watch._facts).split("values['fresh_refusals']", 1)[1][:200]
    document = headlines.recover_document(json.loads(json.dumps(headlines.cache_document(facts))))
    assert headlines.render(document) == line  # the independently refreshed line says the same


def test_the_service_records_every_queued_route(desk, monkeypatch):
    recorded = []
    monkeypatch.setattr(rf, 'record', lambda seat, route, reason, filed_against=None: recorded.append((route, reason)))
    stand_in = SimpleNamespace(seat=lambda name: desk.seat, request_wait=('tools-unknown', 'x'),
                               log=lambda *a, **k: None)
    note = service.Service.note_refused_fresh
    note(stand_in, dict(kind='relaunch', seat='desk', resume=False), {}, 'refused: desk asking turn ended')
    note(stand_in, dict(kind='relaunch', seat='desk', resume=False), {'expected_handoff': 'ord-1'}, 'refused: x')
    note(stand_in, dict(kind='refresh', seat='desk'), {}, 'refused: x')
    note(stand_in, dict(kind='fresh-ready', seat='desk'), {}, 'refused: x')
    note(stand_in, dict(kind='relaunch', seat='desk', resume=True), {}, 'refused: a restart')  # not a fresh start
    note(stand_in, dict(kind='relaunch', seat='desk', resume=False), {}, 'desk started fresh')  # applied
    note(stand_in, dict(kind='relaunch', seat='desk', resume=False), {}, None)  # still waiting
    assert recorded == [('queued', 'tool state unknown'), ('counted', 'tool state unknown'),
                        ('counted', 'tool state unknown'), ('manual', 'tool state unknown')]


def test_the_direct_and_systems_paths_record_their_refusal():
    from quarterdeck import cli, desk_hearing
    direct = inspect.getsource(cli.relaunch)
    assert "refused_fresh.record(seat, 'direct'" in direct and 'if not resume:' in direct
    systems = inspect.getsource(desk_hearing.act)
    assert "refused_fresh.record(seat, 'systems', reason, filed_against=meta.get('target_launch'))" in systems
    assert 'if step == FRESH:' in systems
    assert 'Service.note_refused_fresh(self, data, meta, answer)' in inspect.getsource(service.Service._requests)


def test_a_stale_request_never_stands_as_a_later_launchs_refusal(desk):
    old = dict(pane=L1.pane, pid=L1.pid, at=L1.at, harness='claude', start='1')
    desk.launch = L2
    rf.record(desk.seat, 'queued', 'post busy', filed_against=dict(pane=L2.pane, pid=L2.pid, at=L2.at))
    kept = rf.path(desk.seat).read_text()
    rf.record(desk.seat, 'queued', 'tool state unknown', filed_against=old)  # filed against the launch before
    assert rf.path(desk.seat).read_text() == kept  # the later launch's own refusal is neither hidden nor replaced
    assert rf.words(desk.seat) == 'desk: fresh start refused at 08:52 UTC (post busy)'
    rf.record(desk.seat, 'queued', 'tool state unknown', filed_against='not a launch')
    assert rf.path(desk.seat).read_text() == kept


def test_a_new_launchs_refusal_just_after_an_old_one_is_shown(desk):
    rf.record(desk.seat, 'queued', 'post busy')  # of L1
    desk.launch = L2
    assert rf.words(desk.seat) is None  # the old one is never shown for the new launch
    rf.record(desk.seat, 'direct', 'input waiting')  # of L2, a moment later
    assert rf.words(desk.seat) == 'desk: fresh start refused at 08:52 UTC (input waiting)'
    rf.observe(desk.seat)
    assert rf.path(desk.seat).exists()  # the pass keeps it: it is this launch's


def test_the_service_passes_the_request_origin(desk, monkeypatch):
    seen = []
    monkeypatch.setattr(rf, 'record', lambda seat, route, reason, filed_against=None: seen.append(filed_against))
    stand_in = SimpleNamespace(seat=lambda name: desk.seat, request_wait=None, log=lambda *a, **k: None)
    origin = dict(pane='%72', pid=359989, at=L1.at)
    service.Service.note_refused_fresh(stand_in, dict(kind='relaunch', seat='desk', resume=False), dict(origin=origin),
                                       'refused: x')
    service.Service.note_refused_fresh(stand_in, dict(kind='refresh', seat='desk'), {}, 'refused: x')
    assert seen == [origin, None]


def _at(items, *forms):
    """Where a category stands in the line, in either of its forms: its full item, or its compact count."""
    return next(index for index, item in enumerate(items) if any(form in item for form in forms))


def test_a_refusal_ranks_after_the_human_holds_sign_in_and_login_with_its_full_detail():
    refused = 'desk: fresh start refused at 08:52 UTC (post busy)'
    facts = watch.Facts('ok', 0, 0, 0, needs_human=['human-seat'], seat_holds=['hold-seat: synthetic hold'],
                        sign_in_failures=['sign-in synthetic'], login=[('login-seat', 'tomorrow')],
                        fresh_refusals=[refused])
    items = facts.line().split(headlines.SEPARATOR)
    order = [_at(items, 'human-seat', 'need human'), _at(items, 'hold-seat', 'seat held'),
             _at(items, 'sign-in synthetic', 'sign-in failure'), _at(items, 'login-seat', 'login needed'),
             _at(items, refused, 'fresh start refused')]
    assert order == sorted(order) and len(set(order)) == len(order)
    assert refused in headlines.details(facts)  # its full detail
    document = headlines.recover_document(json.loads(json.dumps(headlines.cache_document(facts))))
    assert headlines.render(document) == facts.line()  # the independently refreshed line says the same


def test_more_than_one_refusal_is_counted_compactly_and_named_in_full_in_the_details():
    refusals = ['desk: fresh start refused at 08:52 UTC (post busy)', 'office: fresh start refused at 09:10 UTC (refused)']
    facts = watch.Facts('ok', 0, 0, 0, login=[('login-seat', 'tomorrow')], fresh_refusals=refusals)
    line = facts.line()
    items = line.split(headlines.SEPARATOR)
    assert '2 fresh starts refused' in items or all(refusal in line for refusal in refusals)
    assert _at(items, 'login-seat', 'login needed') < _at(items, *refusals, 'fresh starts refused')
    assert all(refusal in headlines.details(facts) for refusal in refusals)
    crowded = [f'seat-{n}: fresh start refused at 08:52 UTC (post busy)' for n in range(40)]
    compact = watch.Facts('ok', 0, 0, 0, fresh_refusals=crowded).line()
    assert '40 fresh starts refused' in compact.split(headlines.SEPARATOR)  # the compact count when crowded
