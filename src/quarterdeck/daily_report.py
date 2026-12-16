"""File one immutable daily live report, carrying forward exactly the closures it showed."""

from datetime import date, datetime
from hashlib import sha256
import json
import re

from . import durable, post, post_dir, release_chain as chain
from .ship import ShipError

SUBJECT = "Daily live test"
FILING = "daily-live-filing"


def _require(ok, reason):
    if not ok:
        raise ShipError(f"daily live report: {reason}")


def _day(message, desk):
    header = re.fullmatch(r"Daily live test for (\d{4}-\d{2}-\d{2})\.", message.body.partition("\n")[0])
    _require(header and message.at.utcoffset() is not None and message.id.startswith("rep-")
             and post.id_sender(message.id) == post.SHIP
             and (message.kind, message.sender, message.to, message.subject) == ("report", post.SHIP, desk, SUBJECT),
             "conflicting filed report")
    try:
        return date.fromisoformat(header[1])
    except ValueError:
        raise ShipError("daily live report: invalid covered day") from None


def _legacy_suffix(message, day, rows):
    """Only the old writer's exact trailing lines can identify closures for its covered day."""
    lines = message.body.splitlines()
    selected = {}
    while lines and " expired: " in lines[-1] and "(superseded by " in lines[-1]:
        line = lines.pop()
        matches = [key for key, (_, when, text) in rows.items() if when == day and text == line]
        _require(len(matches) == 1 and matches[0] not in selected, "ambiguous legacy closure suffix")
        selected[matches[0]] = rows[matches[0]][0]
    _require(not any(" expired: " in line and "(superseded by " in line for line in lines),
             "conflicting legacy closure suffix")
    suffix = "".join(text + "\n" for key, (_, _, text) in rows.items() if key in selected)
    _require(message.body.endswith(suffix), "inconsistent legacy closure order")
    return selected


def _marker(day, message):
    return {"day": day.isoformat(), "report": message.id}


class Filing:
    """The marker commits a prepared snapshot. A cut on either side of post.write reuses that snapshot."""

    def __init__(self, runtime, marker, desk, moment):
        self.runtime, self.marker = runtime, runtime / marker
        self.store = post.Store(runtime)
        self.desk, self.moment = desk, moment
        self.reported, self.older, self.pending = {}, {}, {}
        self.previous = None

    def _snapshot(self, first=None):
        """Read each program as a unit. Never advance past an unreadable or changed closure."""
        zone = self.moment.tzinfo
        if first is not None:
            # Preserve the original midnight even if the next reading has a different UTC offset.
            cutoff = datetime.combine(first, datetime.min.time(), zone)
            self.pending = dict.fromkeys(chain.EXPIRING_REHEARSALS, cutoff.isoformat())
        known = self.older | self.reported
        rows, warnings = {}, []
        for program in chain.EXPIRING_REHEARSALS:
            try:
                current, earlier = {}, {}
                baseline = datetime.fromisoformat(self.pending[program]) if program in self.pending else None
                for row in chain.records(self.runtime, program):
                    if row.stage == chain.EXPIRED:
                        key = f"{program}/{row.digest}"
                        fingerprint = sha256(chain.canonical([row.version, row.look_at, row.closure])).hexdigest()
                        at = datetime.fromisoformat(row.closure["at"])
                        if baseline is not None and at < baseline:
                            earlier[key] = fingerprint
                        current[key] = fingerprint, at.astimezone(zone).date(), chain._expiry_line(row)
                if any(key not in current or current[key][0] != value for key, value in known.items()
                       if key.startswith(program + "/")):
                    raise ValueError
                self.older.update(earlier)
                self.pending.pop(program, None)
                rows.update(current)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                warnings.append(f"{program} release chain unreadable")
        return rows, warnings

    def _verify(self, message, *, publish=False):
        path = self.store.dir / f"{message.id}.json"
        if publish and not post_dir.exists(path):
            self.store.write(message)
        try:
            actual = post_dir.read_bytes(path)
        except FileNotFoundError:
            raise ShipError("daily live report: missing filed post") from None
        _require(actual == message.to_json().encode(), "filed post differs from the saved report")

    def _save(self, message, selected, failed, *, adopted=False):
        data = dict(message=message.to_json(), previous=self.previous, reported=self.reported,
                    selected=selected, older=self.older, pending=self.pending, failed=failed, adopted=adopted)
        durable.replace_file(self.runtime / FILING, json.dumps({
            "data": data, "sha256": sha256(chain.canonical(data)).hexdigest()}) + "\n")
        self._finish(message, data)

    def _finish(self, message, data):
        day = _day(message, self.desk)
        target = _marker(day, message)
        settled = self.previous == target
        _require(settled or self.previous == data["previous"], "day marker and filing disagree")
        if not settled and self.previous:
            # The intent can outlive the process that checked this predecessor.
            identifier = self.previous["report"]
            _require(post.id_sender(identifier) == post.SHIP, "invalid predecessor")
            try:
                prior = post.Message.from_json(post_dir.read_text(self.store.dir / f"{identifier}.json"))
                _require(_marker(_day(prior, self.desk), prior) == self.previous, "predecessor changed")
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                raise ShipError("daily live report: unreadable predecessor") from None
        self._verify(message, publish=not settled and not data["adopted"])
        if not settled:
            durable.replace_file(self.marker, json.dumps(target) + "\n")
        self.previous = target
        self.older, self.pending = data["older"], data["pending"]
        self.reported = data["reported"] | data["selected"]

    def _migrate(self):
        """Once only, look beyond even a present marker for a filed but unmarked legacy post."""
        first = date.fromisoformat(self.previous["day"]) if self.previous else None
        reports = {}
        for message in self.store.all():
            if (message.kind, message.sender, message.to, message.subject) != ("report", post.SHIP, self.desk, SUBJECT):
                continue
            day = _day(message, self.desk)
            if first is not None and day < first:
                continue  # The covered day sets the boundary even for a post filed late.
            _require(day not in reports, "multiple reports for one day")
            reports[day] = message
        _require(self.store.inventory_complete(), "incomplete post inventory")
        if first is not None:
            _require(first in reports and reports[first].id == self.previous["report"], "missing predecessor report")
        elif reports:
            first = max(reports)
        else:
            return
        latest = max(reports)
        _require(sum(day > first for day in reports) <= 1 and
                 all(message.at < reports[latest].at for day, message in reports.items() if day != latest),
                 "conflicting later reports")
        rows, warnings = self._snapshot(first)
        if warnings and any("(superseded by " in reports[day].body for day in (first, latest)):
            raise ShipError("daily live report: cannot verify legacy closures, " + ", ".join(warnings))
        if first != latest:
            self._verify(reports[first])
            self.reported = _legacy_suffix(reports[first], first, rows)
        message = reports[latest]
        self._verify(message)
        self._save(message, _legacy_suffix(message, latest, rows), False, adopted=True)

    def _saved(self):
        try:
            raw = (self.runtime / FILING).read_text()
        except FileNotFoundError:
            return None
        try:
            saved = json.loads(raw)
            data = saved["data"]
            _require(saved["sha256"] == sha256(chain.canonical(data)).hexdigest(), "damaged filing")
            message = post.Message.from_json(data["message"])
            return message, data, _day(message, self.desk)
        except (TypeError, ValueError, KeyError, AttributeError):
            raise ShipError("daily live report: unreadable filing") from None

    def settled(self, reported):
        """Same-day fast path without fencing, locking, scanning history or starting checks."""
        saved = self._saved()
        if saved is None:
            return False
        message, _, day = saved
        if reported != (day, message.id):
            return False
        self._verify(message)
        return True

    def recover(self, reported):
        """Finish any cut before deciding whether today's checks are due."""
        if reported:
            self.previous = {"day": reported[0].isoformat(), "report": reported[1]}
        saved = self._saved()
        if saved is None:
            self._migrate()
        else:
            message, data, day = saved
            pending = reported != (day, message.id)
            self._finish(message, data)
            if pending and not data["adopted"] and day == self.moment.date():
                return message, data["failed"]
        if self.previous and date.fromisoformat(self.previous["day"]) >= self.moment.date():
            return None, False
        return None

    def file(self, body, failed):
        rows, warnings = self._snapshot(self.moment.date() if self.previous is None else None)
        selected = {}
        for key, (value, day, line) in rows.items():
            if self.previous is None and day != self.moment.date():
                continue
            if key not in self.older and key not in self.reported:
                selected[key] = value
                body += line + "\n"
        body += "".join(line + "\n" for line in warnings)
        message = self.store.prepare("report", post.SHIP, self.desk, body, subject=SUBJECT)
        self._save(message, selected, failed)
        return message, failed
