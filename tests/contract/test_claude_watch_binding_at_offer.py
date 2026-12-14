"""A short inbox watch keeps its native acknowledgement bound: the seat's own waiter binds its live offered generation
just before it opens attempts (inbox_watch.retain_offered), through the existing checked writer (retain_binding), and
nothing else binds there. Synthetic Claude records and launches (test_claude_watch_resume_binding's)."""

import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, inbox_watch, install, post, post_dir, watch_broker
from quarterdeck.harness import claude_record, claude_watch, json_record, record_file

from .test_claude_own_watch import CALL, TASK, record, started_watch
from .test_claude_watch_resume_binding import current_seat, launch, register


@pytest.fixture
def waiter(tmp_path, monkeypatch):
    """A declared seat's own unjailed waiter, run by the ship's own installed copy (its interpreter and its loaded code
    both inside it), registered after the watch's native acknowledgement, between two service passes: no binding yet."""
    path = record(tmp_path, started_watch())
    current = [launch(path, -1)]
    seat = current_seat(path, current)
    seat.ship = SimpleNamespace(runtime=seat.ship.runtime, seats={'quill': object()}, folder=tmp_path / 'ship')
    venv = tmp_path / 'ship' / 'runtime' / 'venv'
    monkeypatch.setattr(copy_state, 'select', lambda folder: copy_state.Selection(venv / 'bin' / 'qd'))
    monkeypatch.setattr(install, 'running_from', lambda bin_dir: bin_dir == venv / 'bin')
    monkeypatch.setattr(inbox_watch, '__file__', str(venv / 'lib/python3/site-packages/quarterdeck/inbox_watch.py'))
    registration = register(seat, 2.5, monkeypatch)
    folder = claude_watch.bindings_path(path)
    return SimpleNamespace(seat=seat, path=path, registration=registration,
                           saved=folder / f"{registration['generation']}.json")


def offer(w, registration=None):
    with post.admission(w.seat.ship.runtime, w.seat.name):
        inbox_watch.retain_offered(w.seat, registration or w.registration)


def test_a_short_watch_between_passes_binds_its_acknowledgement_at_offer(waiter):
    w = waiter
    assert not w.saved.exists(), 'no service pass has bound it'
    offer(w)
    binding = json.loads(w.saved.read_text())
    assert (binding['generation'], binding['call'], binding['task']) == (w.registration['generation'], CALL, TASK)


def test_the_binding_matches_after_the_watch_has_ended(waiter):
    w = waiter
    offer(w)
    inbox_watch.retire(w.seat.ship.runtime, w.seat.name, w.registration)
    marker = inbox_watch._attempt_marker(w.seat.ship.runtime, w.registration['generation'])
    bound = claude_watch.retained_binding(w.path, marker)
    assert bound is not None and bound[:2] == (CALL, TASK)


def test_the_service_retention_after_it_finds_the_same_binding_and_writes_nothing(waiter):
    w = waiter
    offer(w)
    before = w.saved.read_bytes()
    with post.admission(w.seat.ship.runtime, w.seat.name):
        inbox_watch.retain_binding(w.seat)
    assert w.saved.read_bytes() == before


def test_only_the_offered_current_generation_binds(waiter, monkeypatch):
    w = waiter
    first = w.registration
    second = register(w.seat, 3.0, monkeypatch)  # the same watch registers anew: the first generation is past
    offer(w, first)
    assert not w.saved.exists()
    assert not (w.saved.parent / f"{second['generation']}.json").exists(), 'and nothing else in its place'


@pytest.mark.parametrize('fault', ['another pid', 'another start', 'another watch text', 'another generation'])
def test_a_registration_this_process_does_not_own_binds_nothing(waiter, fault):
    w = waiter
    registration = dict(w.registration)
    proof = json.loads(registration['proof'])
    fields = registration['watch'].split()
    if fault == 'another pid':
        registration['watch'] = f'{int(fields[0]) + 1} {fields[1]}\n'
    elif fault == 'another start':
        registration['proof'] = json.dumps(dict(proof, process_start='1'))
    elif fault == 'another watch text':
        registration['proof'] = json.dumps(dict(proof, watch='1 ' + fields[1] + '\n'))
    else:
        registration['generation'] = '0' * 32
    offer(w, registration)
    assert not w.saved.exists()


@pytest.mark.parametrize('fault', ['jailed', 'undeclared', 'copy unusable', 'checkout ship', 'another interpreter',
                                   'code loaded from elsewhere'])
def test_a_waiter_outside_its_own_unjailed_installed_code_binds_nothing(waiter, monkeypatch, fault):
    w = waiter
    if fault == 'jailed':
        monkeypatch.setattr(watch_broker, 'needed', lambda runtime: True)
    elif fault == 'undeclared':
        w.seat.ship.seats = {}
    elif fault == 'copy unusable':
        monkeypatch.setattr(copy_state, 'select', lambda folder: copy_state.Selection(warning='synthetic'))
    elif fault == 'checkout ship':
        monkeypatch.setattr(copy_state, 'select', lambda folder: copy_state.Selection(checkout=True))
    elif fault == 'another interpreter':
        monkeypatch.setattr(install, 'running_from', lambda bin_dir: False)
    else:  # the installed interpreter, running code imported from a checkout
        monkeypatch.setattr(inbox_watch, '__file__', '/synthetic/checkout/src/quarterdeck/inbox_watch.py')
    offer(w)
    assert not w.saved.exists()


@pytest.mark.parametrize('fault', ['watch file of another pid', 'proof of another start', 'proof of another watch',
                                   'marker offered', 'marker of another start', 'marker of another watch'])
def test_the_checked_writer_binds_only_where_the_canonical_registration_is_this_waiters(waiter, fault):
    """The argument agrees, but what the registration's files on disk say does not: the writer itself refuses."""
    w = waiter
    runtime, token = w.seat.ship.runtime, w.registration['generation']
    watch_path, proof_path = post.watch_file(runtime, 'quill'), inbox_watch.proof_path(runtime, 'quill')
    marker_path = inbox_watch.unoffered_path(runtime, token)
    if fault == 'watch file of another pid':
        fields = watch_path.read_text().split()
        watch_path.write_text(f'{int(fields[0]) + 1} {fields[1]}\n')
    elif fault.startswith('proof'):
        proof = json.loads(proof_path.read_text())
        proof.update(process_start='1') if 'start' in fault else proof.update(watch='1 x\n')
        proof_path.write_text(json.dumps(proof) + '\n')
    elif fault == 'marker offered':
        marker_path.rename(marker_path.with_name(f'.watch-{token}-offered'))
    else:
        marker = json.loads(marker_path.read_text())
        marker.update(process_start='1') if 'start' in fault else marker.update(watch='1 x\n')
        marker_path.write_text(json.dumps(marker) + '\n')
    offer(w)
    assert not w.saved.exists()


def test_the_service_retention_keeps_its_own_checks_without_a_waiter(waiter):
    """The service passes no waiter: an offered marker, which the waiter path refuses, still binds there as before."""
    w = waiter
    marker = inbox_watch.unoffered_path(w.seat.ship.runtime, w.registration['generation'])
    marker.rename(marker.with_name(f".watch-{w.registration['generation']}-offered"))
    with post.admission(w.seat.ship.runtime, w.seat.name):
        inbox_watch.retain_binding(w.seat)
    assert w.saved.exists()


@pytest.mark.parametrize('fault', ['no acknowledgement', 'another pane', 'launch changed'])
def test_what_the_checked_writer_cannot_prove_binds_nothing(waiter, monkeypatch, fault):
    w = waiter
    if fault == 'no acknowledgement':
        monkeypatch.setattr(type(w.seat.harness), 'inbox_watch_acknowledgement', lambda *a, **k: None)
    elif fault == 'another pane':
        w.seat.pane = lambda: SimpleNamespace(id='%99', pid=1, dead=False, in_mode=False)
    else:
        w.seat.launched = lambda: None
    offer(w)
    assert not w.saved.exists()


# -- the first proven binding stands, published whole ---------------------------------------------------------------

class Proxy:
    """inbox_watch's view of os, one call stood in: nothing else in the process is touched."""

    def __getattr__(self, name):
        return getattr(os, name)


def service_bind(w):
    with post.admission(w.seat.ship.runtime, w.seat.name):
        inbox_watch.retain_binding(w.seat)


@pytest.mark.parametrize('first, second', [('service', 'offer'), ('offer', 'service')])
def test_the_first_binding_stands_for_both_writers(waiter, first, second):
    w = waiter
    (service_bind if first == 'service' else offer)(w)
    saved = w.saved.read_bytes()
    stamp = w.saved.stat().st_ino
    (service_bind if second == 'service' else offer)(w)
    assert w.saved.read_bytes() == saved and w.saved.stat().st_ino == stamp, 'never replaced'


def test_an_existing_well_formed_binding_of_other_evidence_is_never_overwritten(waiter):
    w = waiter
    offer(w)
    conflicting = json.dumps(dict(json.loads(w.saved.read_text()), process_start='1')) + '\n'
    w.saved.write_text(conflicting)
    offer(w)
    service_bind(w)
    assert w.saved.read_text() == conflicting


# -- a malformed binding is restored by a later proven write -------------------------------------------------------

def marker_of(w):
    return inbox_watch._attempt_marker(w.seat.ship.runtime, w.registration['generation'])


def proved_bytes(w):
    """The complete binding this waiter proves, published once and then taken back off the name."""
    offer(w)
    raw = w.saved.read_bytes()
    w.saved.unlink()
    return raw


def leftovers(w):
    return sorted(p.name for p in w.saved.parent.iterdir() if p.name != w.saved.name)


@pytest.mark.parametrize('writer', ['offer', 'service'])
@pytest.mark.parametrize('kind', ['empty', 'cut short', 'not an object', 'missing fields'])
def test_a_malformed_binding_is_replaced_by_a_newly_proved_complete_one(waiter, writer, kind):
    w = waiter
    raw = proved_bytes(w)
    malformed = {'empty': b'', 'cut short': raw[:len(raw) // 2], 'not an object': b'[1]\n',
                 'missing fields': b'{"format": 1, "synthetic": "earlier"}\n'}[kind]
    w.saved.write_bytes(malformed)
    assert claude_watch.retained_binding(w.path, marker_of(w)) is None, 'malformed bytes are no binding'
    (offer if writer == 'offer' else service_bind)(w)
    assert w.saved.read_bytes() == raw and claude_watch.retained_binding(w.path, marker_of(w))[:2] == (CALL, TASK)
    assert leftovers(w) == []


@pytest.mark.parametrize('writer', ['offer', 'service'])
def test_a_proved_binding_is_preserved_as_it_stands(waiter, writer):
    w = waiter
    offer(w)
    before, inode = w.saved.read_bytes(), w.saved.stat().st_ino
    (offer if writer == 'offer' else service_bind)(w)
    assert w.saved.read_bytes() == before and w.saved.stat().st_ino == inode


def at_publication(w, monkeypatch, act):
    """ACT runs just before the writer's re-read at publication (its second look at the name)."""
    real = type(w.seat.harness).inbox_watch_binding_state
    looks = []

    def state(self, path, marker):
        looks.append(path)
        if len(looks) == 2:
            act(path)
        return real(self, path, marker)
    monkeypatch.setattr(type(w.seat.harness), 'inbox_watch_binding_state', state)
    return looks


@pytest.mark.parametrize('how', ['renamed into place', 'rewritten in place'])
def test_a_good_winner_at_publication_stands(waiter, monkeypatch, how):
    w = waiter
    raw = proved_bytes(w)
    winner = (json.dumps(dict(json.loads(raw), synthetic='winner')) + '\n').encode()
    w.saved.write_bytes(b'')

    def win(path):
        if how == 'renamed into place':
            other = path.with_name('.synthetic-winner')
            other.write_bytes(winner)
            os.replace(other, path)
        else:
            path.write_bytes(winner)
    looks = at_publication(w, monkeypatch, win)
    offer(w)
    assert len(looks) == 2 and w.saved.read_bytes() == winner and leftovers(w) == []


def test_other_malformed_bytes_written_at_publication_stand(waiter, monkeypatch):
    w = waiter
    proved_bytes(w)
    w.saved.write_bytes(b'')
    at_publication(w, monkeypatch, lambda path: path.write_bytes(b'{"format": 1'))
    offer(w)
    assert w.saved.read_bytes() == b'{"format": 1' and leftovers(w) == []


def test_a_malformed_binding_gone_at_publication_is_published_once_by_the_no_replace_rename(waiter, monkeypatch):
    w = waiter
    raw = proved_bytes(w)
    w.saved.write_bytes(b'')
    at_publication(w, monkeypatch, lambda path: path.unlink())
    renames = Renames()
    monkeypatch.setattr(inbox_watch, 'post_dir', renames)
    monkeypatch.setattr(inbox_watch, 'os', NoLink())
    offer(w)
    assert w.saved.read_bytes() == raw and leftovers(w) == [] and len(renames.calls) == 1


def test_a_winner_after_a_malformed_binding_is_gone_at_publication_stands(waiter, monkeypatch):
    w = waiter
    proved_bytes(w)
    w.saved.write_bytes(b'')
    at_publication(w, monkeypatch, lambda path: path.unlink())

    def winner(destination, fd):
        Path(w.saved.parent / destination).write_text('{"format": 1, "synthetic": "winner"}\n')
    monkeypatch.setattr(inbox_watch, 'post_dir', Renames(before=winner))
    offer(w)
    assert json.loads(w.saved.read_text()) == {'format': 1, 'synthetic': 'winner'} and leftovers(w) == []


@pytest.mark.parametrize('doubt', ['a link', 'a fifo', 'a folder', 'past the bound', 'a second name', 'unreadable'])
def test_a_binding_read_in_doubt_is_never_replaced(waiter, doubt):
    w = waiter
    proved_bytes(w)
    folder = w.saved.parent
    if doubt == 'a link':
        (folder / '.synthetic-target').write_bytes(b'')
        w.saved.symlink_to(folder / '.synthetic-target')
    elif doubt == 'a fifo':
        os.mkfifo(w.saved)
    elif doubt == 'a folder':
        w.saved.mkdir()
    elif doubt == 'past the bound':
        w.saved.write_bytes(b'{' + b' ' * claude_watch.BINDING_BOUND + b'}')
    elif doubt == 'a second name':
        w.saved.write_bytes(b'')
        os.link(w.saved, folder / '.synthetic-second-name')
    else:
        w.saved.write_bytes(b'')
        w.saved.chmod(0)
    before = os.lstat(w.saved)
    others = leftovers(w)
    try:
        offer(w)
        service_bind(w)
        after = os.lstat(w.saved)
    finally:
        if doubt == 'unreadable':
            w.saved.chmod(0o600)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    assert leftovers(w) == others, 'no temporary is left'


def test_a_malformed_binding_is_not_replaced_by_bytes_the_reader_would_not_prove(waiter, monkeypatch):
    w = waiter
    proved_bytes(w)
    w.saved.write_bytes(b'')
    monkeypatch.setattr(claude_watch, 'BINDING_BOUND', 8)  # the new binding is larger than the reader would take
    offer(w)
    service_bind(w)
    assert w.saved.read_bytes() == b'' and leftovers(w) == []


def test_the_reader_and_the_writer_judge_a_binding_by_one_rule(waiter):
    w = waiter
    raw = proved_bytes(w)
    marker = marker_of(w)
    assert claude_watch.binding_verdict(raw, marker)[0] == 'proved'
    assert claude_watch.binding_verdict(raw[:-2], marker) == ('malformed', None)
    assert claude_watch.binding_verdict(b'', marker) == ('malformed', None)
    conflicting = (json.dumps(dict(json.loads(raw), process_start='1')) + '\n').encode()
    assert claude_watch.binding_verdict(conflicting, marker) == ('conflicting', None)
    w.saved.write_bytes(conflicting)
    assert claude_watch.retained_binding(w.path, marker) is None, 'a conflicting binding is retained by no one'
    w.saved.write_bytes(raw)
    assert claude_watch.retained_binding(w.path, marker) == claude_watch.binding_verdict(raw, marker)[1]


class Renames:
    """inbox_watch's view of post_dir, its no-replace rename stood in: nothing else in the process is touched."""

    def __init__(self, before=None, after=None):
        self.before, self.after, self.calls = before, after, []

    def __getattr__(self, name):
        return getattr(post_dir, name)

    def _rename_noreplace(self, source, destination, source_fd, destination_fd):
        self.calls.append((source, destination, source_fd == destination_fd))
        if self.before:
            self.before(destination, destination_fd)
        post_dir._rename_noreplace(source, destination, source_fd, destination_fd)
        if self.after:
            self.after(source, destination, destination_fd)


class NoLink(Proxy):
    @staticmethod
    def link(*args, **kwargs):
        raise AssertionError('a binding is never hard-linked')


def test_a_concurrent_winner_at_publication_stands_and_no_temporary_is_left(waiter, monkeypatch):
    w = waiter

    def winner(destination, fd):  # the other writer published first
        Path(w.saved.parent / destination).write_text('{"format": 1, "synthetic": "winner"}\n')
    renames = Renames(before=winner)
    monkeypatch.setattr(inbox_watch, 'post_dir', renames)
    monkeypatch.setattr(inbox_watch, 'os', NoLink())
    offer(w)
    assert json.loads(w.saved.read_text()) == {'format': 1, 'synthetic': 'winner'}
    assert [p.name for p in w.saved.parent.iterdir()] == [w.saved.name]
    assert [(destination, same) for _, destination, same in renames.calls] == [(w.saved.name, True)]


@pytest.mark.parametrize('writer', ['offer', 'service'])
def test_a_published_binding_has_one_name_at_publication_before_cleanup(waiter, monkeypatch, writer):
    """Right after the rename, before the temporary's removal runs, the binding is one file with one link, and the
    temporary's name is already gone: there is no moment with a second name, which the reader refuses."""
    w = waiter
    seen = []

    def one_link(source, destination, fd):
        info = os.stat(destination, dir_fd=fd, follow_symlinks=False)
        seen.append((info.st_nlink, os.path.lexists(w.saved.parent / source), stat.S_ISREG(info.st_mode)))
        seen.append(claude_watch.retained_binding(w.path, marker_of(w)) is not None)
    monkeypatch.setattr(inbox_watch, 'post_dir', Renames(after=one_link))
    monkeypatch.setattr(inbox_watch, 'os', NoLink())
    (offer if writer == 'offer' else service_bind)(w)
    assert seen == [(1, False, True), True], 'one name, no temporary, read as a binding at once'
    assert leftovers(w) == []


def test_an_interrupted_write_exposes_no_binding_and_leaves_no_temporary(waiter, monkeypatch):
    w = waiter
    class Interrupted(Proxy):
        @staticmethod
        def write(fd, data):
            os.write(fd, data[:len(data) // 2])  # part of the binding reaches the temporary, then the write fails
            raise OSError('synthetic interruption')
    monkeypatch.setattr(inbox_watch, 'os', Interrupted())
    offer(w)
    assert not w.saved.exists()
    assert not w.saved.parent.exists() or list(w.saved.parent.iterdir()) == []


def test_a_temporary_left_by_a_killed_writer_is_no_binding(waiter):
    w = waiter
    w.saved.parent.mkdir(parents=True, exist_ok=True)
    (w.saved.parent / f'.{w.saved.name}.1.0123456789abcdef.tmp').write_text('{"format": 1, "partial"')
    marker = inbox_watch._attempt_marker(w.seat.ship.runtime, w.registration['generation'])
    assert claude_watch.retained_binding(w.path, marker) is None
    offer(w)
    assert claude_watch.retained_binding(w.path, marker) is not None, 'the real binding is still published'


# -- the offer parses no record it cannot bound ---------------------------------------------------------------------

def test_a_record_at_the_bound_binds_at_offer(waiter, monkeypatch):
    w = waiter
    monkeypatch.setattr(inbox_watch, 'OFFER_RECORD_BOUND', w.path.stat().st_size)
    offer(w)
    assert w.saved.exists()


def test_a_record_over_the_bound_is_never_parsed_at_offer(waiter, monkeypatch):
    w = waiter
    monkeypatch.setattr(inbox_watch, 'OFFER_RECORD_BOUND', w.path.stat().st_size - 1)
    monkeypatch.setattr(type(w.seat.harness), 'inbox_watch_acknowledgement',
                        lambda *a, **k: pytest.fail('an oversized record was parsed at the offer'))
    offer(w)
    assert not w.saved.exists()


def test_the_service_keeps_its_own_parse_whatever_the_offer_bound(waiter, monkeypatch):
    w = waiter
    monkeypatch.setattr(inbox_watch, 'OFFER_RECORD_BOUND', 1)
    service_bind(w)
    assert w.saved.exists()


def test_a_record_that_grows_during_the_offer_parse_binds_nothing(waiter, monkeypatch):
    w = waiter
    original = type(w.seat.harness).inbox_watch_acknowledgement

    def growing(self, record, *args, **kwargs):
        assert kwargs == {'bound': inbox_watch.OFFER_RECORD_BOUND}, 'the offer passes its bound to the parse'
        found = original(self, record, *args, **kwargs)
        with open(record, 'a') as stream:
            stream.write('{"type": "file-history-delta"}\n')
        return found
    monkeypatch.setattr(type(w.seat.harness), 'inbox_watch_acknowledgement', growing)
    offer(w)
    assert not w.saved.exists()


def test_an_unreadable_record_size_binds_nothing_at_offer(waiter, monkeypatch):
    w = waiter
    monkeypatch.setattr(inbox_watch, 'record_fingerprint', lambda record: ((False, 0, 0, 0, 0, 0), (False, 0, 0, 0, 0, 0)))
    offer(w)
    assert not w.saved.exists()


# -- the bound holds at the parse itself, on every open --------------------------------------------------------------

def test_a_record_grown_past_the_bound_after_the_check_is_refused_at_open_before_a_byte_is_read(waiter, monkeypatch):
    w = waiter
    size = w.path.stat().st_size
    monkeypatch.setattr(inbox_watch, 'OFFER_RECORD_BOUND', size - 1)
    real = inbox_watch.record_fingerprint
    # The check before the parse still sees the old size; the file the parse opens is past the bound.
    monkeypatch.setattr(inbox_watch, 'record_fingerprint',
                        lambda record: ((True, 1, size - 2, 1, 1, 1), real(record)[1]))
    monkeypatch.setattr(claude_record, '_scan_layout', lambda *a: pytest.fail('a byte past the bound was read'))
    offer(w)
    assert not w.saved.exists()


def test_a_retry_reopens_under_the_same_bound(waiter, monkeypatch):
    w = waiter
    monkeypatch.setattr(inbox_watch, 'OFFER_RECORD_BOUND', w.path.stat().st_size + 64)
    scans, same = [], claude_record._same_stamp
    scan = claude_record._scan_layout

    def counted(descriptor, size, previous):
        scans.append(size)
        return scan(descriptor, size, previous)

    def changed_once(*args):
        if len(scans) == 1:  # the first opening saw the record change: it grows past the bound before the retry
            with open(w.path, 'a') as stream:
                stream.write('{"type": "file-history-delta", "padding": "' + 'x' * 128 + '"}\n')
            return False
        return same(*args)
    monkeypatch.setattr(claude_record, '_scan_layout', counted)
    monkeypatch.setattr(claude_record, '_same_stamp', changed_once)
    offer(w)
    assert not w.saved.exists() and len(scans) == 1, 'the retry was refused at its own open'


def test_the_offer_bound_costs_no_other_reader_its_cached_reading_and_changes_no_ordinary_parse(waiter):
    w = waiter
    first = claude_record.parse(w.path)
    with pytest.raises(record_file.PastBound):
        claude_record.parse(w.path, bound=w.path.stat().st_size - 1)
    assert json_record._snapshots.get(Path(w.path)) is not None, 'the cached reading is kept'
    again = claude_record.parse(w.path)
    assert again.rows == first.rows and claude_record.parse(w.path, bound=None).rows == first.rows


def test_a_zero_length_write_cannot_loop_and_publishes_nothing(waiter, monkeypatch):
    w = waiter

    class Stalled(Proxy):
        @staticmethod
        def write(fd, data):
            return 0
    monkeypatch.setattr(inbox_watch, 'os', Stalled())
    offer(w)
    assert not w.saved.exists()
    assert not w.saved.parent.exists() or list(w.saved.parent.iterdir()) == []
