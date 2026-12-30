"""The grading round's panel mark as one fixed operational alert: its exact wording, its boundaries on an injected
clock, recovery, its place among the alerts, and publications that never outlive the mark they were made from."""

from datetime import datetime, timedelta, timezone
import json
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_health, grading_panel as gp, headlines, operational_notices, presentation, servicectl
from quarterdeck import ship as shipmod, watch

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)


def mark(hands, age=0.0, now=NOW, **changes):
    return {'version': 1, 'at': (now - timedelta(seconds=age)).isoformat(), 'hands': hands, **changes}


def put(runtime, data=None, *, raw=None):
    path = runtime / gp.MARK
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw if raw is not None else json.dumps(data).encode())
    return path


def read(runtime, now=NOW):
    return gp.alert(runtime, now.timestamp())


def test_the_three_lines_are_fixed():
    assert (gp.EMPTY, gp.UNREADABLE, gp.STALE_TEXT) == (
        'grading: no hand on the panel', 'grading: panel state unreadable', 'grading: panel state stale')
    assert gp.MARK.as_posix() == 'status-marks/grading-panel.json' and gp.STALE == 900


def test_an_absent_mark_is_silent(tmp_path):
    assert read(tmp_path) is None and gp.alerts(tmp_path, NOW.timestamp()) == []


@pytest.mark.parametrize(('hands', 'expected'), [(0, gp.EMPTY), (1, None), (4, None), (None, gp.UNREADABLE)])
def test_a_fresh_count_clears_shows_empty_or_unreadable(tmp_path, hands, expected):
    put(tmp_path, mark(hands))
    assert read(tmp_path) == expected
    assert gp.alerts(tmp_path, NOW.timestamp()) == ([expected] if expected else [])


@pytest.mark.parametrize(('age', 'hands', 'expected'), [
    (900, 0, gp.EMPTY),            # fifteen minutes exactly is not yet stale
    (900.001, 0, gp.STALE_TEXT),
    (901, 3, gp.STALE_TEXT),       # a positive count past fifteen minutes clears nothing: stale
    (901, None, gp.STALE_TEXT),
    (-300, 0, gp.EMPTY),           # ahead of this clock within the skew
    (-300.001, 0, gp.UNREADABLE),  # further ahead: out of form, never fresh for ever
])
def test_the_fifteen_minute_and_skew_boundaries(tmp_path, age, hands, expected):
    put(tmp_path, mark(hands, age))
    assert read(tmp_path) == expected


@pytest.mark.parametrize('raw', [
    b'{not json', b'[]', b'null', b'\xff\xfe',
    json.dumps({'version': 1, 'at': NOW.isoformat()}).encode(),
    json.dumps(mark(0, extra='field')).encode(),
    json.dumps(mark(0, version=2)).encode(),
    json.dumps(mark(0, version=True)).encode(),
    json.dumps(mark(0, version='1')).encode(),
    json.dumps(mark(0, version=1.0)).encode(),
    json.dumps(mark(True)).encode(),
    json.dumps(mark(False)).encode(),
    json.dumps(mark(-1)).encode(),
    json.dumps(mark(1.5)).encode(),
    json.dumps(mark('0')).encode(),
    json.dumps(mark(0, at='2030-01-01T12:00:00')).encode(),  # no offset
    json.dumps(mark(0, at=7)).encode(),
    json.dumps(mark(0, at='yesterday')).encode(),
    ('{"version": 1, "at": "%s", "hands": 2, "hands": 0}' % NOW.isoformat()).encode(),  # a repeated key
    json.dumps(mark(0)).encode() + b' ' * gp.MAX_BYTES,  # too large
], ids=lambda raw: raw[:40].decode('utf-8', 'replace'))
def test_anything_malformed_is_unreadable_never_empty(tmp_path, raw):
    put(tmp_path, raw=raw)
    assert read(tmp_path) == gp.UNREADABLE


def test_a_directory_a_link_or_a_pipe_is_unreadable_and_never_blocks(tmp_path):
    path = tmp_path / gp.MARK
    path.parent.mkdir(parents=True)
    path.mkdir()
    assert read(tmp_path) == gp.UNREADABLE
    path.rmdir()
    target = tmp_path / 'elsewhere.json'
    target.write_text(json.dumps(mark(0)))
    path.symlink_to(target)
    assert read(tmp_path) == gp.UNREADABLE  # a link is not followed
    path.unlink()
    os.mkfifo(path)  # no writer: a blocking open would wait for ever
    assert read(tmp_path) == gp.UNREADABLE


@pytest.mark.skipif(os.geteuid() == 0, reason='a file with no permissions is still readable to root')
def test_a_mark_that_cannot_be_opened_is_unreadable(tmp_path):
    put(tmp_path, mark(0)).chmod(0)
    assert read(tmp_path) == gp.UNREADABLE


def test_no_text_of_the_file_is_ever_shown(tmp_path):
    secret = 'synthetic words from the file'
    for data in (mark(0, at=secret), mark(secret), {secret: 1}):
        put(tmp_path, data)
        line = read(tmp_path)
        assert line == gp.UNREADABLE and secret not in line
        facts = watch.Facts('ok', 0, 0, 0, grading_panel=gp.alerts(tmp_path, NOW.timestamp()))
        assert secret not in facts.line() and secret not in ' '.join(headlines.details(facts))


def test_the_line_recovers_with_the_mark(tmp_path):
    put(tmp_path, mark(0))
    assert read(tmp_path) == gp.EMPTY
    put(tmp_path, mark(2))
    assert read(tmp_path) is None
    assert read(tmp_path, NOW + timedelta(minutes=16)) == gp.STALE_TEXT
    put(tmp_path, raw=b'{half')
    assert read(tmp_path) == gp.UNREADABLE
    put(tmp_path, mark(1, now=NOW + timedelta(minutes=16)))
    assert read(tmp_path, NOW + timedelta(minutes=16)) is None
    (tmp_path / gp.MARK).unlink()
    assert read(tmp_path) is None


# Its place among the alerts

def test_the_line_shows_whole_and_low_after_the_operational_holds():
    facts = watch.Facts('ok', 0, 0, 0, needs_human=['alpha'], grading_panel=[gp.EMPTY])
    deck = headlines.sections(facts)
    assert gp.EMPTY in [group.summary for group in deck.lower]
    assert gp.EMPTY not in [group.summary for group in deck.immediate]
    items = facts.line().split(headlines.SEPARATOR)
    person = next(index for index, item in enumerate(items) if 'alpha' in item)
    assert gp.EMPTY in items and items.index(gp.EMPTY) > person
    assert gp.EMPTY in headlines.details(facts)


def test_a_crowded_line_keeps_its_budget_and_never_cuts_the_grading_line():
    many = [f'synthetic hold {n}' for n in range(40)]
    facts = watch.Facts('ok', 0, 0, 0, needs_human=['alpha'], manual_fresh=many, model_mismatches=many,
                        grading_panel=[gp.STALE_TEXT])
    line = facts.line()
    assert headlines.columns(line) <= headlines.WIDTH
    shown = [item for item in line.split(headlines.SEPARATOR) if item.startswith('grading')]
    assert shown in ([], [gp.STALE_TEXT])
    assert gp.STALE_TEXT in headlines.details(facts)


# The real reading: a mark file read by watch.facts, with no grading field put into the facts

@pytest.fixture
def running_service(tmp_path):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    declaration = shipmod.load(tmp_path)
    declaration.runtime.mkdir()
    lock = servicectl.acquire_lock(declaration.runtime)
    servicectl.write_heartbeat(declaration.runtime)
    servicectl.write_pass(declaration.runtime, 'pass')
    try:
        yield declaration
    finally:
        lock.close()


def test_watch_facts_reads_the_mark_file_into_the_displayed_line(running_service):
    declaration = running_service
    assert gp.EMPTY not in watch.facts(declaration, SimpleNamespace()).line()  # no mark: silent
    put(declaration.runtime, mark(0, now=datetime.now(timezone.utc)))
    facts = watch.facts(declaration, SimpleNamespace())
    assert facts.grading_panel == [gp.EMPTY]
    assert gp.EMPTY in facts.line().split(headlines.SEPARATOR)
    put(declaration.runtime, mark(2, now=datetime.now(timezone.utc)))  # a hand is back
    facts = watch.facts(declaration, SimpleNamespace())
    assert facts.grading_panel == [] and 'grading:' not in facts.line()


# Publications: the fast line and its longer-lived fallback never outlive the mark. Every clock is injected: the
# publications, the marks and the presentation module read one wall and one monotonic clock.

@pytest.fixture
def publication(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    declaration = shipmod.load(tmp_path)
    declaration.runtime.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    start = operational_notices.writer_start(pid)
    clock = [time.time_ns(), time.monotonic_ns()]
    monkeypatch.setattr(presentation, 'time', SimpleNamespace(time_ns=lambda: clock[0], monotonic_ns=lambda: clock[1]))
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (pid, 0))
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(accounting_health, 'reading', lambda runtime: None)
    monkeypatch.setattr(presentation, 'service_lead', lambda runtime: 'service ok')

    def publish(alerts):
        """A publication made at this instant of the injected clock, carrying these alerts."""
        line = watch.Facts('ok', 0, 0, 0, grading_panel=list(alerts)).line()
        data = dict(format=1, wall=clock[0], written=clock[0], monotonic=clock[1], pid=pid, process_start=start,
                    line=line, operational_notices=[], grading_panel=list(alerts), accounting=None,
                    ledger_recovery=[], retirement=None, ship=presentation.fingerprint(declaration.file),
                    framework=presentation.framework_stamp())
        (declaration.runtime / presentation.NAME).write_text(json.dumps(data))
        return line

    def shown():
        cached = presentation.cached_line(declaration.folder)
        with monkeypatch.context() as aged:
            aged.setattr(presentation, 'fresh', lambda *args: False)  # the longer-lived fallback
            fallback = presentation.published_reading(declaration.folder, status_refresh=30)
        return cached, fallback

    def write(hands, age=0):
        put(declaration.runtime, mark(hands, age, now=datetime.fromtimestamp(clock[0] / 1e9, timezone.utc)))

    def advance(seconds):
        clock[0] += seconds * 1_000_000_000
        clock[1] += seconds * 1_000_000_000

    return SimpleNamespace(runtime=declaration.runtime, publish=publish, shown=shown, write=write, advance=advance,
                           now=lambda: clock[0] / 1e9)


@pytest.mark.parametrize(('start', 'change', 'after'), [
    (0, 'return', None),              # a hand is back: the published empty line never wins
    (0, 'unreadable', gp.UNREADABLE),
    (0, 'stale', gp.STALE_TEXT),      # the file unchanged, fifteen minutes pass
    (2, 'stale', gp.STALE_TEXT),      # no published all-clear outlives fifteen minutes
    (2, 'zero', gp.EMPTY),
])
def test_a_publication_never_outlives_the_mark_it_was_made_from(publication, start, change, after):
    world = publication
    world.write(start, age=850 if change == 'stale' else 0)
    before = [gp.EMPTY] if start == 0 else []
    line = world.publish(before)
    assert world.shown() == (line, (line, None))
    if change == 'return':
        world.write(2)
    elif change == 'zero':
        world.write(0)
    elif change == 'unreadable':
        put(world.runtime, raw=b'{half written')
    else:
        world.advance(60)  # the mark is now 910 s old
    world.publish(before)  # a publication as fresh as can be, still carrying the earlier reading
    assert gp.alerts(world.runtime, world.now()) == ([after] if after else [])
    assert world.shown() == (None, (None, None))
    current = world.publish([after] if after else [])
    assert world.shown() == (current, (current, None))
