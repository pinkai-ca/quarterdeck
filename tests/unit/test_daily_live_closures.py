"""Generated closure history and cuts around the real daily post and day marker."""

from datetime import timedelta, timezone
import json

import pytest

from quarterdeck import daily_live, daily_report, post, release_chain as chain
from quarterdeck.ship import ShipError
from tests.unit.test_daily_live import NOW, counting, no_readings, private_daily_slots, reading, ship


@pytest.fixture
def origin(tmp_path):
    origin = ship(tmp_path / "daily")
    origin.runtime.mkdir(exist_ok=True)
    return origin


def close(origin, key, when):
    at = when.astimezone(timezone.utc)
    row = chain.Record(
        "claude", "2.1.346", key * 64, (at - timedelta(days=1)).isoformat(), stage=chain.EXPIRED,
        hold=dict(stage=chain.FOUND, reason="generated hold before claim"),
        timing=dict(recipients=dict(engineering="engineer", captain="captain"),
                    delivery_at=None, completed_at=None, alarms={}),
        closure=dict(prior=chain.HELD, at=at.isoformat(), batch=None, successor="f" * 64,
                     version="2.1.347", look_at=at.isoformat(), new_batch="c" * 32, binding="d" * 64))
    with chain._locked(origin.runtime, row.program) as place:
        chain._write(place, row)
    return chain._expiry_line(chain.read(origin.runtime, row.program, row.digest))


def run(origin, days=0):
    message, failed = daily_live.run(origin, now=NOW + timedelta(days=days), readings=[])
    assert not failed
    return message.body if message else None


def test_carry_unseen_closures_through_midnight_and_a_missed_day(origin):
    older = close(origin, "a", NOW - timedelta(days=1))
    early = close(origin, "b", NOW - timedelta(minutes=5))
    first = run(origin)
    assert early in first and older not in first
    late = close(origin, "c", NOW + timedelta(minutes=10))
    tomorrow = close(origin, "d", NOW + timedelta(hours=2))
    assert run(origin) is None
    missed = close(origin, "e", NOW + timedelta(days=1, minutes=5))
    second = run(origin, 2)
    assert all(second.count(line) == 1 for line in (late, tomorrow, missed))
    assert early not in second and older not in second
    assert "expired:" not in run(origin, 3)
    assert len(chain.expiry_lines(origin.runtime)) == 5


@pytest.mark.parametrize("after_write", [False, True])
def test_filing_cut_reuses_exact_intent_and_does_not_consume_a_racing_closure(origin, tmp_path, monkeypatch, after_write):
    line = close(origin, "a", NOW)
    calls, runner = counting()
    write = post.Store.write
    saved = []

    def cut(store, message):
        saved.append(message)
        # Same printed line, different original digest. Even its timestamp predates publication.
        assert close(origin, "b", NOW) == line
        if after_write:
            write(store, message)
        raise OSError("cut")

    with monkeypatch.context() as patch:
        patch.setattr(post.Store, "write", cut)
        with pytest.raises(OSError, match="cut"):
            daily_live.run(origin, now=NOW, readings=[reading("codex")], runner=runner, scratch=tmp_path / "scratch")
    assert daily_live.last_reported(origin) is None
    assert post.Store(origin.runtime).all() == (saved if after_write else [])
    assert daily_live.run(origin, now=NOW, readings=[], runner=no_readings) == (saved[0], False)
    assert calls == ["codex"] and post.Store(origin.runtime).all() == saved
    assert saved[0].body.count(line) == 1 and run(origin) is None
    assert run(origin, 1).count(line) == 1
    assert line not in run(origin, 2)


def legacy(origin, day, *lines, mark=True):
    body = f"Daily live test for {day.date().isoformat()}.\n\n" + "".join(line + "\n" for line in lines)
    message = post.Store(origin.runtime).new("report", post.SHIP, "desk", body, subject="Daily live test")
    if mark:
        (origin.runtime / daily_live.REPORTED).write_text(json.dumps({"day": day.date().isoformat(),
                                                                     "report": message.id}))
    return message


@pytest.mark.parametrize("marker", ["current", "missing", "stale"])
def test_legacy_exact_filed_suffix_and_repair_before_checks(origin, marker, monkeypatch):
    earlier = close(origin, "a", NOW - timedelta(days=2))
    if marker == "stale":
        legacy(origin, NOW - timedelta(days=1))
    shown = close(origin, "b", NOW)
    actual = legacy(origin, NOW, shown, mark=marker == "current")
    late = close(origin, "c", NOW + timedelta(minutes=1))
    later = close(origin, "d", NOW + timedelta(hours=2))
    monkeypatch.setattr(daily_live.program_use, "collect", no_readings)
    assert daily_live.run(origin, now=NOW) == (None, False)
    assert daily_live.last_reported(origin) == (NOW.date(), actual.id)
    following = run(origin, 2)
    assert earlier not in following and shown not in following
    assert late in following and later in following
    assert "expired:" not in run(origin, 3)


def test_legacy_repeat_before_marker_day_cannot_block_later_filing(origin):
    earlier = NOW - timedelta(days=1)
    legacy(origin, earlier, mark=False)
    shown = close(origin, "a", NOW)
    legacy(origin, NOW, shown)
    legacy(origin, earlier, mark=False)  # Filed later, but covers the earlier day.
    late = close(origin, "b", NOW + timedelta(minutes=1))
    following = run(origin, 1)
    assert shown not in following and following.count(late) == 1
    assert run(origin, 1) is None


@pytest.mark.parametrize("offset", [0, 1], ids=["marker-day", "later-day"])
def test_legacy_repeat_from_marker_day_stops_migration(origin, offset):
    legacy(origin, NOW)
    legacy(origin, NOW + timedelta(days=1), mark=False)
    legacy(origin, NOW + timedelta(days=offset), mark=False)
    marker = origin.runtime / daily_live.REPORTED
    before = marker.read_bytes()
    with pytest.raises(ShipError, match="multiple reports for one day"):
        run(origin, 2)
    assert marker.read_bytes() == before and not (origin.runtime / daily_report.FILING).exists()
    assert len(post.Store(origin.runtime).all()) == 3


@pytest.mark.parametrize("reason", ["ambiguous", "missing", "short", "duplicate", "wrong-day", "unmatched"])
def test_legacy_evidence_must_be_unique_and_exact(origin, reason):
    line = close(origin, "a", NOW)
    message = legacy(origin, NOW, line + ("!" if reason == "unmatched" else ""))
    marker = origin.runtime / daily_live.REPORTED
    if reason == "ambiguous":
        close(origin, "b", NOW)
    elif reason == "missing":
        (post.Store(origin.runtime).dir / f"{message.id}.json").unlink()
    elif reason == "short":
        marker.write_text(marker.read_text().replace(message.id, message.short))
    elif reason == "duplicate":
        legacy(origin, NOW, mark=False)
    elif reason == "wrong-day":
        marker.write_text(json.dumps(dict(day=(NOW - timedelta(days=1)).date().isoformat(), report=message.id)))
    before = marker.read_bytes()
    with pytest.raises(ShipError, match="daily live report"):
        run(origin, 1)
    assert marker.read_bytes() == before and not (origin.runtime / daily_report.FILING).exists()


def unreadable(*args):
    raise chain.Unreadable("cannot read journal")


@pytest.mark.parametrize("migrate", [False, True])
def test_initial_outage_preserves_original_history_boundary_once(origin, monkeypatch, migrate):
    midnight = NOW.replace(hour=0)
    older = close(origin, "a", midnight - timedelta(seconds=1))
    if migrate:
        legacy(origin, NOW - timedelta(days=1), older)
        legacy(origin, NOW)
    eligible = close(origin, "b", midnight)
    with monkeypatch.context() as patch:
        patch.setattr(chain, "records", unreadable)
        for offset in range(1 if migrate else 0, 3):
            warning = run(origin, offset)
            assert "claude release chain unreadable" in warning and "expired:" not in warning
    # The two closures straddle the original midnight but share the same UTC date.
    recovery = (NOW + timedelta(days=3)).astimezone(timezone.utc)
    recovered, failed = daily_live.run(origin, now=recovery, readings=[])
    assert not failed and older not in recovered.body and recovered.body.count(eligible) == 1
    # A later arrival outside the good snapshot stays eligible even with a pre-baseline timestamp.
    arrival = close(origin, "c", midnight - timedelta(minutes=2))
    following = run(origin, 4)
    assert following.count(arrival) == 1 and eligible not in following and older not in following
    assert "expired:" not in run(origin, 5)


def test_initial_outage_cannot_adopt_an_unverified_legacy_suffix(origin, monkeypatch):
    shown = close(origin, "a", NOW)
    legacy(origin, NOW, shown)
    with monkeypatch.context() as patch:
        patch.setattr(chain, "records", unreadable)
        with pytest.raises(ShipError, match="cannot verify legacy closures"):
            run(origin, 1)
    assert not (origin.runtime / daily_report.FILING).exists()
    assert shown not in run(origin, 1)


def test_chain_error_reports_warning_without_acknowledging_unread_closures(origin, monkeypatch):
    run(origin)
    late = close(origin, "a", NOW + timedelta(minutes=3))

    with monkeypatch.context() as patch:
        patch.setattr(chain, "records", unreadable)
        warning = run(origin, 1)
    assert "claude release chain unreadable" in warning and late not in warning
    assert late in run(origin, 2) and late not in run(origin, 3)


def test_interrupted_next_report_cannot_skip_a_missing_predecessor(origin, monkeypatch):
    run(origin)
    first = daily_live.last_reported(origin)
    with monkeypatch.context() as patch:
        patch.setattr(post.Store, "write", no_readings)
        with pytest.raises(AssertionError, match="already reported"):
            run(origin, 1)
    (post.Store(origin.runtime).dir / f"{first[1]}.json").unlink()
    with pytest.raises(ShipError, match="predecessor"):
        run(origin, 1)
    assert not post.Store(origin.runtime).all() and daily_live.last_reported(origin) == first


def test_damaged_accounting_cannot_be_replaced_by_legacy_matching(origin):
    run(origin)
    path = origin.runtime / daily_report.FILING
    saved = json.loads(path.read_text())
    saved["data"]["failed"] = True
    path.write_text(json.dumps(saved))
    with pytest.raises(ShipError, match="damaged filing"):
        run(origin, 1)
    assert len(post.Store(origin.runtime).all()) == 1


def test_same_day_settled_needs_no_new_scan_and_disputed_post_blocks(origin, monkeypatch):
    run(origin)
    with monkeypatch.context() as patch:
        patch.setattr(post.Store, "all", no_readings)
        patch.setattr(chain, "records", no_readings)
        patch.setattr(daily_live.shipmod, "fence", no_readings)
        assert run(origin) is None
    _, identifier = daily_live.last_reported(origin)
    path = post.Store(origin.runtime).dir / f"{identifier}.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ShipError, match="differs"):
        run(origin, 1)
