"""Generated Claude discoveries across dates, cuts and overlapping journal readers."""

from dataclasses import replace
from datetime import timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import cli, daily_live, post, presentation, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck import release_rehearsal as rr, status_snapshot, watch
from quarterdeck.harness import claude_daily_dispatch as dispatch, claude_bounded_rehearsal as rehearsal
from quarterdeck.harness import claude_rehearsal_identity as identity, claude_release as releases
from tests.unit.test_claude_daily_dispatch import (
    PAIRS, START, Cut, cut_first_hold_post, cut_write, day, held, interrupted, next_day, offer_other,
    rehearsal_files, unexpected,
)
from tests.unit.test_status_snapshot_ordinary import published, status

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def strand(day, monkeypatch, kind):
    if kind == 'partial':
        cut_first_hold_post(day, monkeypatch)
    elif kind == 'unsent':
        held(day)
    elif kind == 'claimed':
        interrupted(day)
        # Lose the first acknowledgement of the hold after cleanup.
        write = post.Store.write

        def stop(store, message):
            write(store, message)
            raise Cut()

        with monkeypatch.context() as patch:
            patch.setattr(post.Store, 'write', stop)
            with pytest.raises(Cut):
                day.dispatch()
    else:
        cut_write(monkeypatch, day, day.digest + '.json' if kind == 'found' else 'identity.json')
    return day.read()


@pytest.mark.parametrize('kind', ['partial', 'unsent', 'claimed', 'found', 'binding'])
def test_only_new_release_runs_and_old_proof_stays_exact(day, monkeypatch, kind):
    old = strand(day, monkeypatch, kind)
    original = day.candidate
    old_files = rehearsal_files(day)
    old_files.pop(chain.folder(day.runtime, 'claude') / (day.digest + '.json'), None)
    messages, starts = day.messages(), len(day.starts)
    next_day(day)
    send = daily.deliver
    calls = []

    def observe(runtime, program, digest, *args, **kwargs):
        calls.append(digest)
        return send(runtime, program, digest, *args, **kwargs)

    monkeypatch.setattr(daily, 'deliver', observe)
    step = day.step()
    assert step.action == chain.REHEARSED and step.record.digest == day.candidate.sha256
    assert step.record.look_at == day.clock.wall.isoformat()
    assert step.record.spend == dict(rehearsal=dict(at=day.clock.wall.isoformat()))
    assert calls == [day.candidate.sha256] and len(day.starts) == starts + 2
    assert len(day.messages()) == len(messages) + 2 and all(m in day.messages() for m in messages)
    saved = day.read()
    assert saved.stage == chain.EXPIRED and saved.closure['at'] == day.clock.wall.isoformat()
    assert saved.closure['successor'] == step.record.digest and saved.closure['new_batch'] == 'b' * 32
    assert saved.look_at == START.isoformat() and saved.owner is None
    if old is not None:
        assert replace(saved, stage=old.stage, closure=None) == old
    else:
        assert saved.closure['prior'] == 'binding' and saved.identity['candidate']['digest'] == original.sha256
        assert not saved.spend and saved.timing is saved.hold is saved.report is None
    assert old_files.items() <= rehearsal_files(day).items()
    assert bool(saved.spend) == (kind == 'claimed')
    assert daily.attempted(day.runtime, 'claude', day.digest) == (kind == 'claimed')
    before = rehearsal_files(day), day.messages(), list(day.events)
    assert day.step().record == step.record
    day.candidate = original
    day.move(-86400)
    day.offer()
    assert day.step().record == saved
    assert (rehearsal_files(day), day.messages(), day.events) == before


@pytest.mark.parametrize('cut', ['binding', 'closed', 'found'])
@pytest.mark.parametrize('third', [False, True])
def test_interrupted_successor_can_resume_or_age_out(day, monkeypatch, cut, third):
    old = strand(day, monkeypatch, 'found')
    next_day(day)
    second = day.candidate
    cut_write(monkeypatch, day, dict(binding='identity.json', closed=day.digest + '.json',
                                     found=second.sha256 + '.json')[cut])
    assert not day.events and not day.messages()
    first = day.read()
    assert first.stage == (chain.FOUND if cut == 'binding' else chain.EXPIRED)
    path = identity._path(day.origin, second)
    binding = path.stat().st_ino, path.read_bytes()
    if third:
        next_day(day, version='2.1.348', batch='c')
    day.move(3)
    step = day.step()
    assert step.action == chain.REHEARSED and step.record.digest == day.candidate.sha256
    assert step.record.look_at == (START + timedelta(days=2 if third else 1)).isoformat()
    assert (path.stat().st_ino, path.read_bytes()) == binding
    assert day.read().stage == chain.EXPIRED and day.read().identity == old.identity
    if cut != 'binding':
        assert day.read() == first
    if third:
        skipped = chain.read(day.runtime, 'claude', second.sha256)
        assert skipped.stage == chain.EXPIRED and not skipped.spend
        assert skipped.closure['prior'] == ('found' if cut == 'found' else 'binding')
        assert skipped.closure['successor'] == step.record.digest
    assert len(day.starts) == len(day.messages()) == 2


@pytest.mark.parametrize('fault', ['archive', 'missing', 'binding', 'legacy', 'claim', 'marker',
                                   'older', 'same-bytes', 'batch', 'unverified', 'manual', 'unknown',
                                   'version', 'both', 'receipt', 'baseline', 'source'])
def test_no_closure_without_agreement(day, monkeypatch, fault):
    old = strand(day, monkeypatch, 'partial' if fault in ('unknown', 'marker') else
                 'found' if fault == 'claim' else 'binding')
    path = identity._path(day.origin, day.candidate)
    if fault == 'same-bytes':
        day.move(86400)
        day.offer(batch='b')
    else:
        older = fault in ('older', 'version', 'both')
        next_day(day, version='2.1.345' if older else '2.1.347', batch='a' if fault == 'batch' else 'b')
    if fault in ('archive', 'missing'):
        archive = day.source / f'first-{day.digest}.json'
        if fault == 'missing':
            archive.unlink()
        else:
            row = json.loads(archive.read_bytes())
            row['binding'] = 'f' * 64
            archive.write_text(json.dumps(row))
    if fault in ('binding', 'legacy', 'version', 'both', 'receipt', 'baseline', 'source'):
        row = json.loads(path.read_bytes())
        if fault == 'legacy':
            del row['discovery'], row['result'], row['source']
        elif fault in ('version', 'both'):
            row['identity']['candidate']['version'] = '2.1.344'
            if fault == 'both':
                fields = row['source']
                changed = releases.Candidate('2.1.344', fields['platform'], day.digest,
                                             fields['size'], fields['manifest'])
                row['receipt'] = identity._digest(changed.receipt())
        elif fault in ('receipt', 'baseline'):
            row[fault] = 'f' * 64
        elif fault == 'source':
            row['source']['size'] += 1
        else:
            row['discovery'] = 'f' * 64
        path.write_text(json.dumps(row))
    if fault in ('claim', 'marker'):
        name = (chain._marker_name(day.digest, chain.REHEARSING) if fault == 'claim'
                else chain._delivered_name(old, old.report['key']))
        chain._durable(chain.folder(day.runtime, 'claude'), name, dict(stage=chain.REHEARSING, token='f' * 32))
    if fault == 'manual':
        rr._claim(day.origin, rr.Result('manual', 'claude', True), SimpleNamespace(digest=day.candidate.sha256))
    if fault == 'unverified':
        day.update(binding='f' * 64)
    if fault == 'unknown':
        old.report['owner'].update(pid=909, start='100')
        day.store(old)
        start = chain.process_start

        def uncertain(pid):
            if pid == 909:
                raise PermissionError()
            return start(pid)

        monkeypatch.setattr(chain, 'process_start', uncertain)
    before = rehearsal_files(day), day.messages()
    monkeypatch.setattr(chain, 'advance', unexpected)
    step = day.step()
    assert step.action in ('mismatch', 'unreadable', 'outstanding', 'unknown')
    if fault == 'unknown':
        assert step.action == 'unknown'
    assert day.read() == old and (rehearsal_files(day), day.messages()) == before
    assert not day.events and not chain.expiry_lines(day.runtime)


@pytest.mark.parametrize('side', ['old', 'new'])
@pytest.mark.parametrize('location', ['attempts', 'qualifications'])
def test_uncertain_attempt_cannot_prove_absence(day, monkeypatch, side, location):
    old = strand(day, monkeypatch, 'found')
    next_day(day)
    digest = day.digest if side == 'old' else day.candidate.sha256
    # The attempts are read as a folder, every key of the digest at once; the admission by its own path.
    path = (day.runtime / rr.EVIDENCE / 'claude' / 'attempts' if location == 'attempts'
            else day.source / 'qualifications' / digest)
    before = rehearsal_files(day)
    seen = []
    lstat, listdir = Path.lstat, rr.os.listdir

    def uncertain(target):
        if target == path:
            seen.append(target)
            raise OSError('generated read failure')
        return lstat(target)

    def unlisted(target='.'):
        if isinstance(target, (str, Path)) and Path(target) == path:  # a folder read by descriptor is not it
            seen.append(target)
            raise OSError('generated read failure')
        return listdir(target)

    monkeypatch.setattr(chain, 'advance', unexpected)
    with monkeypatch.context() as patch:
        if location == 'attempts':
            patch.setattr(rr.os, 'listdir', unlisted)
        else:
            patch.setattr(Path, 'lstat', uncertain)
        step = day.step()
    assert seen and step.action == 'unreadable' and day.read() == old
    assert not identity._path(day.origin, day.candidate).exists()
    assert before == rehearsal_files(day) and not day.events and not day.messages()


def test_late_marker_with_no_complete_ack_remains_disputed(day, monkeypatch):
    old = strand(day, monkeypatch, 'partial')
    key = old.report['key']
    chain._durable(chain.folder(day.runtime, 'claude'), chain._delivered_name(old, key),
                   dict(key=key, token=old.report['owner']['token'],
                        completed_at=chain.rehearsal_deadline(old).isoformat()))
    next_day(day)
    assert day.step().action == 'mismatch' and old == day.read() and not day.starts


def test_complete_rehearsal_marker_wins_before_supersession(day, monkeypatch):
    cut_write(monkeypatch, day, 'done.json')
    assert day.read().stage == chain.REHEARSING
    next_day(day)
    assert day.step().action == chain.REHEARSED
    assert day.read().stage == chain.REHEARSED and day.read().closure is None
    assert not chain.expiry_lines(day.runtime) and len(day.starts) == 4


@pytest.mark.parametrize('kind', ['binding', 'found', 'partial'])
def test_boundary_is_the_original_deadline(day, monkeypatch, kind):
    old = strand(day, monkeypatch, kind)
    with releases._directory(day.runtime) as root, releases._state_folder(root) as folder:
        releases._preserve_first(folder, releases._read_state(folder.path))
    day.move(60 if kind == 'partial' else 1800)
    offer_other(day)
    assert day.step().action == chain.REHEARSED
    closed = day.read()
    assert closed.closure['at'] == day.clock.wall.isoformat()
    assert closed.stage == chain.EXPIRED
    if old:
        assert day.clock.wall == chain.rehearsal_deadline(old)
    for change in (dict(version=closed.version), dict(successor=day.digest), dict(prior='unknown'),
                   dict(at=START.isoformat()), dict(new_batch='a' * 32, batch='a' * 32)):
        bad = replace(closed, closure={**closed.closure, **change})
        with pytest.raises(chain.Unreadable):
            chain._validate(chain._fields(bad), 'claude', day.digest)


@pytest.mark.parametrize('kind', ['binding', 'found', 'unsent'])
def test_only_the_declared_program_can_expire(day, monkeypatch, kind):
    strand(day, monkeypatch, kind)
    next_day(day)
    assert day.step().action == chain.REHEARSED
    closed = day.read()
    assert closed.stage == chain.EXPIRED
    prior = chain.HELD if kind == 'unsent' else chain.FOUND
    for program in ('codex', 'grok', 'opencode', 'unknown'):
        other = replace(closed, program=program)
        original = replace(other, stage=prior, closure=None)
        assert chain._validate(chain._fields(original), program, other.digest) == original
        with pytest.raises(chain.Unreadable):
            chain._validate(chain._fields(other), program, other.digest)
        with chain._locked(day.runtime, program) as place:
            chain._write(place, other)
        assert chain.status(day.runtime, program) == [f'{program} release chain unreadable']
    line, = chain.expiry_lines(day.runtime)
    assert line.startswith('claude 2.1.346 expired:')
    assert chain.expiry_lines(day.runtime, day=day.clock.wall) == [line]


def test_adapter_requires_its_daily_route_and_a_newer_numeric_version(day, monkeypatch):
    strand(day, monkeypatch, 'found')
    next_day(day, version='2.1.1000')
    assert day.step().action == chain.REHEARSED
    closed = day.read()
    assert closed.stage == chain.EXPIRED and closed.closure['version'] == '2.1.1000'
    other = replace(closed, identity=dict(closed.identity, route='manual'))
    with pytest.raises(chain.Unreadable):
        chain._validate(chain._fields(other), 'claude', day.digest)
    for version in ('2.1.9999999', '2.1.01000', '2.1.9', '2.1.347-preview', '2.1.346'):
        changed = replace(closed, closure=dict(closed.closure, version=version))
        with pytest.raises(chain.Unreadable):
            chain._validate(chain._fields(changed), 'claude', day.digest)


@pytest.mark.parametrize('conflict', ['lock', 'changed', 'unbounded', 'running'])
def test_entry_and_projection_recheck_the_old_row(day, monkeypatch, conflict):
    old = strand(day, monkeypatch, 'partial' if conflict == 'running' else 'found')
    if conflict == 'unbounded':
        old = replace(old, timing=None)
        day.store(old)
    if conflict == 'running':
        old.report['owner'].update(pid=909, start='100')
        day.store(old)
        start = chain.process_start
        monkeypatch.setattr(chain, 'process_start', lambda pid: '100' if pid == 909 else start(pid))
    next_day(day)
    project = dispatch._project

    def overlap(*args):
        if conflict == 'lock':
            with chain._locked(day.runtime, 'claude') as place:
                assert place is not None
                return project(*args)
        if conflict == 'changed':
            day.store(replace(old, timing=None))
        return project(*args)

    monkeypatch.setattr(dispatch, '_project', overlap)
    monkeypatch.setattr(chain, 'advance', unexpected)
    assert day.step().action == dict(lock='lock-busy', changed='outstanding', unbounded='outstanding',
                                     running='overdue')[conflict]
    assert day.read().stage == old.stage and not day.events
    assert not identity._path(day.origin, day.candidate).exists()


def test_alarm_guard_and_stale_dispatcher_never_send_after_closure(day, monkeypatch):
    old = strand(day, monkeypatch, 'partial')
    old.timing['alarms']['dispatching'] = old.report['owner']['token']
    day.store(old)
    next_day(day)
    with daily.alarm_guard(day.runtime, old):
        assert day.step().action == 'alarm-pending'
        assert day.read() == old and not day.starts
    assert day.step().action == chain.REHEARSED
    saved = day.read()
    assert saved.stage == chain.EXPIRED and saved.timing == old.timing
    assert len(day.messages()) == 5  # one original, two alarms before closure and two new
    before = day.messages(), rehearsal_files(day)
    day.move(-86400)
    pairs = tuple(PAIRS.items())
    monkeypatch.setattr(daily, 'deliver', unexpected)
    for record, action in ((old, 'changed'), (saved, 'mismatch')):
        assert daily.report_held(day.runtime, record, recipients=pairs, settlement=unexpected,
                                 now=day.clock.now).action == action
    checked = daily.check_owners(day.runtime, 'claude', recipients=pairs, now=day.clock.now)
    assert all(step.record != saved for step in checked)
    monkeypatch.setattr(chain, 'check_owners', lambda *a, **kw: [chain.Step('gone', old)])
    assert daily.check_owners(day.runtime, 'claude', recipients=pairs, now=day.clock.now)[-1].action == 'changed'
    assert before == (day.messages(), rehearsal_files(day))


def test_stale_projection_and_lower_entry_after_clock_rollback(day, monkeypatch):
    candidate = day.candidate
    old = strand(day, monkeypatch, 'found')
    route, look = rehearsal.chain_route(), chain.Look(START)
    binding = identity._binding(day.origin, candidate, look, route)
    next_day(day)
    assert day.step().action == chain.REHEARSED
    closed = day.read()
    day.candidate = candidate
    day.move(-86400)
    day.offer()
    pairs = tuple(PAIRS.items())
    before = rehearsal_files(day)
    with dispatch._source(day.runtime) as source:
        pass
    assert dispatch._project(day.origin, source, candidate, binding, pairs, old, {}).action == 'changed'
    assert dispatch._project(day.origin, source, candidate, binding, pairs, closed, {}).action == chain.EXPIRED
    step = chain.advance(day.runtime, route, candidate=chain.Artifact(**old.identity['candidate']),
                         baseline=chain.Artifact(**old.identity['baseline']), code=old.identity['code'], look=look,
                         rehearse=unexpected, report=unexpected, entry='daily', now=day.clock.now,
                         ceiling=chain.REHEARSED, bounded_recipients=pairs)
    assert step.action == chain.EXPIRED and step.record == closed and rehearsal_files(day) == before


@pytest.mark.parametrize('kind,wording', [('found', 'expired: not started'), ('binding', 'expired: not started'),
                                          ('partial', 'expired: report not delivered')])
def test_closure_date_in_zone_and_missed_daily_report(day, monkeypatch, kind, wording):
    strand(day, monkeypatch, kind)
    next_day(day)
    assert day.step().action == chain.REHEARSED
    line, = chain.expiry_lines(day.runtime)
    assert wording in line and line in chain.status(day.runtime, 'claude', now=day.clock.now)
    # The UTC closure on the second belongs to the third locally. Both timers catch up after midnight.
    local = day.clock.wall.astimezone(timezone(timedelta(hours=9)))
    assert local.day == 3 and local.hour == 2
    monkeypatch.setattr(daily_live, 'desk_name', lambda ship: 'desk')
    monkeypatch.setattr(daily_live.shipmod, 'fence', lambda ship: None)
    for offset in (0, 1, 2):
        args = dict(now=local + timedelta(days=offset), readings=[], runner=unexpected)
        message, failed = daily_live.run(day.origin, **args)
        assert not failed and message.to == 'desk'
        assert message.body.splitlines().count(line) == int(offset == 1)
        assert daily_live.run(day.origin, **args) == (None, False)


def test_normal_status_and_saved_status_show_closure(published, monkeypatch):
    ship, _, clock, initial = published
    assert 'rehearsal_closures' not in initial
    at = (START + timedelta(days=1)).isoformat()
    record = chain.Record('claude', '2.1.346', 'a' * 64, START.isoformat(), stage=chain.EXPIRED,
                          hold=dict(stage=chain.FOUND, reason='generated hold before claim'),
                          timing=dict(recipients=PAIRS, delivery_at=None, completed_at=None, alarms={}),
                          closure=dict(prior=chain.HELD, at=at, batch=None, successor='b' * 64,
                                       version='2.1.347', look_at=at, new_batch='c' * 32, binding='d' * 64))
    with chain._locked(ship.runtime, 'claude') as place:
        chain._write(place, record)
    line, = chain.expiry_lines(ship.runtime)
    assert 'expired: report not delivered' in line
    detailed = cli.cmd_status(SimpleNamespace(json=False, line=False))
    assert line in detailed.render(detailed.data)
    reading = watch.status_reading(ship, SimpleNamespace())
    status_snapshot.publish(ship, reading, wall=clock[0], monotonic=clock[1],
                            framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
    monkeypatch.setattr(watch, 'status_reading', unexpected)
    served = status()
    assert served['reading']['mode'] == 'served' and served['rehearsal_closures'] == [line]


@pytest.mark.parametrize('fault', ['gone', 'drift'])
def test_closed_predecessor_requires_its_exact_reserved_successor(day, monkeypatch, fault):
    strand(day, monkeypatch, 'found')
    next_day(day)
    cut_write(monkeypatch, day, day.digest + '.json')
    old = day.read()
    assert old.stage == chain.EXPIRED
    path = identity._path(day.origin, day.candidate)
    if fault == 'gone':
        path.unlink()
    else:
        fields = json.loads(path.read_bytes())
        fields['instance'] = 'f' * 64
        path.write_text(json.dumps(fields))
    before = rehearsal_files(day)
    assert day.step().action == ('unreadable' if fault == 'gone' else 'mismatch')
    assert day.read() == old and before == rehearsal_files(day) and not day.events


def test_partial_intent_must_still_match_its_hold(day, monkeypatch):
    old = strand(day, monkeypatch, 'partial')
    path = identity._path(day.origin, day.candidate).parent / ('hold-' + old.report['key'])
    intent, = path.glob('*.json')
    message = json.loads(intent.read_bytes())
    message['body'] = 'unrelated generated report'
    intent.write_text(json.dumps(message))
    next_day(day)
    before = rehearsal_files(day), day.messages()
    assert day.step().action == 'mismatch'
    assert day.read() == old and before == (rehearsal_files(day), day.messages()) and not day.events
