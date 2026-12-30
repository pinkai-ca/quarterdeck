"""Private service scope readings after a lock owner has exited."""

import os
import select
import signal

import pytest

from quarterdeck import service_processes as scopes, servicectl, shutdown, write_bound
from quarterdeck.service_processes import capture
from tests.unit.test_stop_owner_lifetime import stand_in, stopping_clock
from tests.unit.test_stop_record import PID, START, stop  # noqa: F401 - fixture


def proc(root, pid, *, session=301, group=301, start="700", state="S", unit=None, parent=1, name="synthetic"):
    folder = root / str(pid)
    folder.mkdir(parents=True, exist_ok=True)
    fields = [state, str(parent), str(group), str(session), *(["0"] * 15), start]
    (folder / "stat").write_text(f"{pid} (synthetic service) " + " ".join(fields) + "\n")
    (folder / "comm").write_text(name + "\n")
    if unit is not None:
        (folder / "cgroup").write_text(f"0::/user.slice/{unit}\n")


def test_surviving_child_kinds_count_only_matching_live_identities(tmp_path, monkeypatch):
    monkeypatch.setattr(scopes, 'PROC', tmp_path)
    monkeypatch.setattr(scopes, 'monotonic', lambda: 0)
    commands = {
        302: [b'/private/agy', b'PRIVATE-ARGUMENT'],
        303: [b'/private/python3.14', b'-I', b'/private/tests/testrun.py'],
        304: [b'python3', b'-m', b'quarterdeck.accounting_slices', b'--worker', b'301'],
        305: [b'/private/unknown', b'PRIVATE-ARGUMENT'],
        306: [b'pytest'],  # a recycled pid with a different start
    }
    for pid, argv in commands.items():
        proc(tmp_path, pid, start='701' if pid == 306 else '700')
        (tmp_path / str(pid) / 'cmdline').write_bytes(b'\0'.join(argv) + b'\0')
    proc(tmp_path, 307)  # an unreadable command is counted, with an unknown kind
    members = dict.fromkeys((301, *commands, 307), '700')
    classify = scopes._child_kind

    def read_command(pid):
        assert pid != 306, 'a reused identity is excluded before sampling its command'
        return classify(pid)

    monkeypatch.setattr(scopes, '_child_kind', read_command)
    assert scopes._observed_children(301, members, 1) == ({
        'program': 1, 'test_tool': 1, 'reader_job': 1, 'unknown': 2,
    }, True)
    monkeypatch.setattr(scopes, 'OBSERVATION_LIMIT', 2)
    assert scopes._observed_children(301, members, 1) == ({'program': 1}, False)


def test_cgroup_reread_finds_a_member_born_after_the_owner_ended(tmp_path, monkeypatch):
    root, groups = tmp_path / "proc", tmp_path / "groups"
    unit = "qd-service-synthetic-00000001.scope"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    (folder / "cgroup.procs").write_text("301\n")
    (folder / "cgroup.events").write_text("populated 1\n")
    proc(root, 301, unit=unit)
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    bound = scopes.capture(301, "700")
    assert bound.read() == {301: "700"}
    proc(root, 301, state="Z", unit=unit)
    # A descendant's own session no longer matches: the cgroup is stronger.
    proc(root, 302, session=302, group=302, start="701", unit=unit + "/child")
    subgroup = folder / "child"
    subgroup.mkdir()
    (subgroup / "cgroup.procs").write_text("302\n")
    (folder / "cgroup.procs").write_text("")
    assert bound.read() == {302: "701"}
    assert bound.proof == f"processes re-read: cgroup {unit}"
    (subgroup / "cgroup.procs").write_text("")
    (folder / "cgroup.events").write_text("populated 0\n")
    assert bound.read() == {}


def test_a_populated_cgroup_without_readable_identities_cannot_prove_an_exit(tmp_path, monkeypatch):
    root, groups = tmp_path / "proc", tmp_path / "groups"
    unit = "qd-service-synthetic-00000002.scope"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    (folder / "cgroup.procs").write_text("")
    (folder / "cgroup.events").write_text("populated 1\n")
    proc(root, 301, unit=unit)
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    with pytest.raises(scopes.Uncertain, match="populated"):
        scopes.capture(301, "700").read()


def test_an_unreadable_cgroup_uses_the_owned_session_and_labels_the_stop(tmp_path, monkeypatch):
    def unreadable(_):
        raise PermissionError("synthetic unavailable cgroup")
    monkeypatch.setattr(scopes, "cgroup", unreadable)
    with stand_in(tmp_path, response="exit") as (runtime, child):
        stopping_clock(monkeypatch, child, response="exit")
        proof = servicectl.stop(runtime)
        assert proof.startswith("service stopped")
        assert f"processes re-read: session {child.pid} (service cgroup unavailable: PermissionError)" in proof
        assert child.poll() == 0


def test_a_cgroup_that_becomes_unreadable_falls_back_to_the_captured_session(tmp_path, monkeypatch):
    root, groups = tmp_path / "proc", tmp_path / "groups"
    unit = "qd-service-synthetic-00000003.scope"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    proc(root, 301, unit=unit)
    proc(root, 302, start="701")
    proc(root, 303, session=303, group=303)
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    bound = scopes.capture(301, "700")
    assert bound.read() == {301: "700", 302: "701"}
    assert bound.proof == "processes re-read: session 301 (service cgroup unavailable: FileNotFoundError)"


def test_the_owned_process_group_is_available_when_the_session_is_not_owned(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    proc(root, 301, session=300)
    proc(root, 302, session=300, start="701")
    monkeypatch.setattr(scopes, "PROC", root)
    bound = scopes.capture(301, "700")
    assert bound.read() == {301: "700", 302: "701"}
    assert bound.proof == "processes re-read: process group 301 (service cgroup unavailable: FileNotFoundError)"


def test_a_tmux_server_in_the_cgroup_is_left_with_everything_under_it(tmp_path, monkeypatch):
    root, groups = tmp_path / "proc", tmp_path / "groups"
    unit = "qd-service-synthetic-00000004.scope"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    (folder / "cgroup.procs").write_text("301\n302\n303\n304\n305\n")
    (folder / "cgroup.events").write_text("populated 1\n")
    proc(root, 301, unit=unit)
    proc(root, 302, start="702", unit=unit, name="tmux: server")
    proc(root, 303, start="703", unit=unit, parent=302)  # a pane
    proc(root, 304, start="704", unit=unit, parent=303)  # the pane's program
    proc(root, 305, start="705", unit=unit)  # a plain detached member
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    bound = scopes.capture(301, "700")
    assert bound.read() == {301: "700", 305: "705"}
    assert bound.servers == {302: "702"}
    assert bound.spared() == "a tmux server is in the service's scope (pid 302); left running with its panes"


def _end(pid, start):
    """Teardown of a stand-in this test started: by its exit event, the timeout only a guard."""
    if shutdown.process_gone(dict(pid=pid, start=start)):
        return
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        if not shutdown.process_gone(dict(pid=pid, start=start)):
            os.kill(pid, signal.SIGKILL)
            assert select.select([descriptor], [], [], 20)[0]
    finally:
        os.close(descriptor)


def test_the_stop_leaves_a_tmux_server_in_its_scope_and_ends_a_plain_detached_member(tmp_path, monkeypatch):
    with stand_in(tmp_path, response="exit", detach=("plain", "server")) as (runtime, child):
        plain = int(child.stdout.readline())
        server, pane = map(int, child.stdout.readline().split())
        members = {pid: shutdown.process_start(pid) for pid in (plain, server, pane)}
        send = os.kill
        try:
            assert (scopes.PROC / str(server) / "comm").read_text() == "tmux: server\n"
            assert all(os.getsid(pid) == child.pid for pid in members), "each is in the owner's session"
            parent = {pid: int((scopes.PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
                      for pid in members}
            assert parent[plain] != child.pid and parent[server] != child.pid, "detached, not in its tree"
            assert parent[pane] == server
            child.descendants[plain] = members[plain]  # the one the stop may signal besides its owner
            stopping_clock(monkeypatch, child, response="exit")
            result = servicectl.stop(runtime)
            assert result.startswith("service stopped")
            assert "its remaining children were killed" in result
            assert (f"a tmux server is in the service's scope (pid {server}); left running with its panes"
                    in result)
            assert shutdown.process_gone(dict(pid=plain, start=members[plain]))
            assert not shutdown.process_gone(dict(pid=server, start=members[server]))
            assert not shutdown.process_gone(dict(pid=pane, start=members[pane]))
            assert child.poll() == 0 and not servicectl.locked(runtime)
        finally:
            monkeypatch.setattr(os, "kill", send)
            for pid in (server, pane, plain):
                _end(pid, members[pid])


def test_an_owner_gone_before_capture_is_an_empty_scope_only_once_the_lock_is_free(tmp_path, monkeypatch):
    monkeypatch.setattr(scopes, "PROC", tmp_path / "proc")  # no reading of the owner: it has ended
    gone = 999999999  # above pid_max: the real /proc proves it gone too
    held = [True]
    monkeypatch.setattr(servicectl, "alive", lambda runtime: held[0])
    with pytest.raises(FileNotFoundError):
        scopes.capture(gone, "700")  # without the runtime nothing proves it was a service that ended
    with pytest.raises(FileNotFoundError):
        scopes.capture(gone, "700", runtime=tmp_path)  # a lock still held refuses
    held[0] = False
    bound = scopes.capture(gone, "700", runtime=tmp_path)
    assert bound.read() == {} and bound.read() == {}
    assert bound.proof == "its owner ended before its scope was read" and not bound.servers


def test_an_owner_that_ends_before_its_scope_is_bound_is_stopped_not_refused(tmp_path, monkeypatch):
    with stand_in(tmp_path, response="exit") as (runtime, child):
        native_kill, bind = os.kill, scopes.capture
        signals = []

        def ended_before_capture(pid, start, **kwargs):
            assert pid == child.pid and servicectl.locked(runtime)
            native_kill(child.pid, signal.SIGTERM)
            child.wait(timeout=20)  # its exit is the event; the timeout only guards the test
            return bind(pid, start, **kwargs)

        monkeypatch.setattr(scopes, "capture", ended_before_capture)
        monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append((pid, sig)))
        result = servicectl.stop(runtime)
        assert result.startswith(f"service stopped · pid {child.pid} · its owner ended before its scope was read")
        assert signals == [] and child.poll() == 0 and not servicectl.locked(runtime)


def vanishing(monkeypatch, pid):
    """``pid`` is listed, then reaped between its /proc file's open and read: the kernel answers ESRCH there."""
    real = scopes.process

    def process(asked):
        if asked == pid:
            raise ProcessLookupError(3, "No such process")
        return real(asked)
    monkeypatch.setattr(scopes, "process", process)


def cgroup_scope(tmp_path, monkeypatch, unit, members):
    root, groups = tmp_path / "proc", tmp_path / "groups"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    (folder / "cgroup.procs").write_text("".join(f"{pid}\n" for pid in members))
    (folder / "cgroup.events").write_text("populated 1\n")
    for pid, start in members.items():
        proc(root, pid, start=start, unit=unit)
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    return scopes.capture(301, "700")


def test_a_member_that_vanishes_between_the_listing_and_its_read_is_skipped_as_ended(tmp_path, monkeypatch):
    unit = "qd-service-synthetic-00000005.scope"
    bound = cgroup_scope(tmp_path, monkeypatch, unit, {301: "700", 302: "701"})
    vanishing(monkeypatch, 302)
    assert bound.read() == {301: "700"}
    assert bound.proof == f"processes re-read: cgroup {unit}", "the cgroup itself was read: no fallback"


@pytest.mark.parametrize("last", ["zombie", "exiting", "vanished", "empty"])
def test_last_member_is_not_empty_scope_proof_while_populated(tmp_path, monkeypatch, last):
    unit = "qd-service-synthetic-00000007.scope"
    bound = cgroup_scope(tmp_path, monkeypatch, unit, {301: "700"})
    assert bound.read() == {301: "700"}
    if last == "empty":
        (bound.folder / "cgroup.procs").write_text("")
    elif last == "vanished":
        vanishing(monkeypatch, 301)
    elif last == "exiting":
        # Only the state changes between the two process readings.
        current = scopes.cgroup

        def exiting(pid):
            folder = current(pid)
            proc(scopes.PROC, pid, state="Z", unit=unit)
            return folder

        monkeypatch.setattr(scopes, "cgroup", exiting)
    else:
        proc(scopes.PROC, 301, state="Z", unit=unit)
    with pytest.raises(scopes.Uncertain, match="populated without readable live identities") as caught:
        bound.read()
    assert isinstance(caught.value, scopes.Emptying) == (last != "vanished")
    (bound.folder / "cgroup.events").write_text("populated 0\n")
    assert bound.read() == {} and not bound.used_fallback


@pytest.mark.parametrize("change", ["group", "session", "unit"])
def test_changed_membership_cannot_prove_exit_even_if_events_clear(tmp_path, monkeypatch, change):
    unit = "qd-service-synthetic-00000008.scope"
    bound = cgroup_scope(tmp_path, monkeypatch, unit, {301: "700"})
    assert bound.read() == {301: "700"}
    current = scopes.cgroup

    def changed(pid):
        if change == "unit":
            proc(scopes.PROC, pid, state="Z", unit="qd-service-other-00000009.scope")
        else:
            proc(scopes.PROC, pid, state="Z", unit=unit, **{change: 999})
        return current(pid)

    monkeypatch.setattr(scopes, "cgroup", changed)
    (bound.folder / "cgroup.events").write_text("populated 0\n")
    with pytest.raises(scopes.Uncertain, match="membership changed during reading"):
        bound.read()


@pytest.fixture
def releasing(tmp_path, monkeypatch, stop):
    """Run the real stop and scope reader. Each sleep advances the fixture to the next event."""
    unit = "qd-service-synthetic-00000010.scope"
    root, groups = tmp_path / "proc", tmp_path / "groups"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    stop.listing, stop.events = folder / "cgroup.procs", folder / "cgroup.events"
    stop.listing.write_text(f"{PID}\n")
    stop.events.write_text("populated 1\n")

    def member(pid, state, start):
        proc(root, pid, unit=unit, session=PID, group=PID, state=state, start=start)

    stop.member = member
    member(PID, "S", START)
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    monkeypatch.setattr(scopes, "capture", capture)  # replace the stop clock fixture's stub
    stop.exit = 100
    stop.changes = {}
    stop.owner_states = []
    sleep = servicectl.time.sleep

    def gone(identity):
        state, start, *_ = scopes.process(identity["pid"])
        if identity["pid"] == PID:
            stop.owner_states.append(state)
        return state in scopes.EXITED or start != identity["start"]

    def advance(seconds):
        assert seconds > 0 and len(stop.sleeps) < 50
        sleep(seconds)
        if stop.ms == stop.unlock:
            member(PID, "R", START)
            stop.listing.write_text("")
        if stop.ms == stop.exit:
            member(PID, "Z", START)
        if stop.ms in stop.changes:
            stop.changes[stop.ms]()

    monkeypatch.setattr(shutdown, "process_gone", gone)
    monkeypatch.setattr(servicectl.time, "sleep", advance)
    return stop


@pytest.mark.parametrize("clear", [100, 150])
def test_released_running_owner_then_zombie_waits_only_for_population(releasing, clear):
    # The lock is free at 50 with R, no listed member and populated 1. At Z the flag may already be clear.
    releasing.changes[clear] = lambda: releasing.events.write_text("populated 0\n")
    assert "service stopped" in releasing.run()
    assert releasing.owner_states.index("R") < releasing.owner_states.index("Z")
    assert releasing.ms == clear and releasing.actions == [(PID, signal.SIGTERM, 0)]


def test_first_scope_read_cannot_wait_or_signal_without_a_prior_reading(releasing):
    releasing.listing.write_text("")
    with pytest.raises(servicectl.ShipError, match="exit cannot be confirmed"):
        releasing.run()
    assert not releasing.sleeps and not releasing.actions


def test_recheck_accepts_the_collected_scope_after_owner_exit(releasing):
    def collect():
        releasing.listing.unlink()
        releasing.events.unlink()
        releasing.events.parent.rmdir()

    releasing.changes[150] = collect
    assert "service cgroup ended with it" in releasing.run()
    assert releasing.ms == 150 and not releasing.killed


@pytest.mark.parametrize("clear", [200, None])
def test_late_child_is_ended_then_the_final_read_waits_for_its_exit(releasing, monkeypatch, clear):
    child, began = PID + 1, "501"
    kill = write_bound.kill

    def arrive():
        releasing.member(child, "S", began)
        releasing.listing.write_text(f"{child}\n")

    def end(known, **kwargs):
        assert known == {PID: START, child: began}
        kill(known, **kwargs)
        releasing.member(child, "Z", began)

    monkeypatch.setattr(write_bound, "kill", end)
    releasing.changes[150] = arrive
    if clear is None:  # No second exit grace for the final reading.
        with pytest.raises(servicectl.ShipError, match="exit cannot be confirmed"):
            releasing.run()
        assert releasing.ms == releasing.unlock + servicectl.EXIT_SETTLE * 1000
    else:
        releasing.changes[clear] = lambda: releasing.events.write_text("populated 0\n")
        assert "remaining children were killed" in releasing.run()
        assert releasing.ms == clear
    assert releasing.actions == [(PID, signal.SIGTERM, 0), ({PID: START, child: began}, 150)]


@pytest.mark.parametrize("loss", ["listing", "folder", "changed", "vanished", "unreadable", "start", "events"])
def test_exit_recheck_cannot_use_an_empty_session_or_unproved_member(releasing, loss):
    def invalidate():
        # The original private session has only a zombie and would incorrectly authorize success.
        releasing.events.write_text("populated 0\n")
        if loss == "listing":
            releasing.listing.unlink()
        elif loss == "folder":
            folder = releasing.listing.parent
            folder.rename(folder.with_suffix(".old"))
            folder.mkdir()
            releasing.listing.write_text("")
            releasing.events.write_text("populated 0\n")
        elif loss == "changed":
            releasing.member(PID, "Z", "999")
        elif loss == "events":
            releasing.events.write_text("populated 1\npopulated 0\n")
        else:
            releasing.listing.write_text(f"{PID + 1}\n")
            if loss == "unreadable":
                (scopes.PROC / str(PID + 1) / "stat").mkdir(parents=True)
            elif loss == "start":
                releasing.member(PID + 1, "S", "malformed")

    releasing.changes[150] = invalidate
    with pytest.raises(servicectl.ShipError, match="exit cannot be confirmed"):
        releasing.run()
    assert releasing.ms == 150 and not releasing.killed


def test_a_member_that_vanishes_during_the_fallback_read_is_skipped_as_ended(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    proc(root, 301)
    proc(root, 302, start="701")
    proc(root, 303, start="702")
    monkeypatch.setattr(scopes, "PROC", root)
    bound = scopes.capture(301, "700")
    vanishing(monkeypatch, 302)
    assert bound.read() == {301: "700", 303: "702"}
    assert bound.proof == "processes re-read: session 301 (service cgroup unavailable: FileNotFoundError)"


def test_a_membership_that_changes_mid_read_in_any_other_way_stays_uncertain(tmp_path, monkeypatch):
    bound = cgroup_scope(tmp_path, monkeypatch, "qd-service-synthetic-00000006.scope", {301: "700", 302: "701"})
    real, seen = scopes.process, []

    def reused(asked):
        found = real(asked)
        if asked == 302:
            seen.append(asked)
            if len(seen) == 2:
                return found[0], "799", *found[2:]  # the pid read again names another process
        return found
    monkeypatch.setattr(scopes, "process", reused)
    with pytest.raises(scopes.Uncertain, match="membership changed during reading"):
        bound.read()


def test_a_pid_reaped_mid_read_is_gone_for_the_stop(monkeypatch):
    class Reaped:
        def __init__(self, *_):
            pass

        def read_text(self):
            raise ProcessLookupError(3, "No such process")
    monkeypatch.setattr(shutdown, "Path", Reaped)
    assert shutdown.process_gone(dict(pid=302, start="701"))


def collected_world(tmp_path, monkeypatch, number):
    """A bound scope whose cgroup folder holds the owner, 301, and a second process of its session, 302, which only
    a fallback to the session would report."""
    root, groups = tmp_path / "proc", tmp_path / "groups"
    unit = f"qd-service-synthetic-0000000{number}.scope"
    folder = groups / "user.slice" / unit
    folder.mkdir(parents=True)
    (folder / "cgroup.procs").write_text("301\n")
    (folder / "cgroup.events").write_text("populated 1\n")
    proc(root, 301, unit=unit)
    proc(root, 302, start="702")  # of the owner's session, outside the cgroup
    monkeypatch.setattr(scopes, "PROC", root)
    monkeypatch.setattr(scopes, "CGROUPS", groups)
    return root, folder, unit


def test_a_scope_folder_read_in_this_stop_and_gone_after_its_owner_reads_as_empty(tmp_path, monkeypatch):
    """systemd removes a --collect scope's folder once it is empty: after the owner's exit the last re-read meets
    ENOENT on the folder itself. Read earlier in this stop and gone with its owner, it is an empty scope, not an
    unavailable one: no fallback to the session."""
    root, folder, unit = collected_world(tmp_path, monkeypatch, 5)
    bound = scopes.capture(301, "700")
    assert bound.read() == {301: "700"} and bound.proof == f"processes re-read: cgroup {unit}"
    folder.joinpath("cgroup.procs").unlink()
    folder.joinpath("cgroup.events").unlink()
    folder.rmdir()  # removed while its owner still lives: proves nothing, and falls back as before
    assert bound.read() == {301: "700", 302: "702"}
    assert bound.proof == "processes re-read: session 301 (service cgroup unavailable: FileNotFoundError)"
    proc(root, 301, state="Z", unit=unit)  # the owner has exited
    assert bound.read() == {}
    assert bound.proof == f"processes re-read: cgroup {unit} (service cgroup ended with it)"
    (root / "301").joinpath("stat").unlink()
    (root / "301").joinpath("comm").unlink()
    (root / "301").joinpath("cgroup").unlink()
    (root / "301").rmdir()  # reaped
    assert bound.read() == {} and bound.proof.endswith("(service cgroup ended with it)")


def test_a_scope_folder_never_read_in_this_stop_still_falls_back(tmp_path, monkeypatch):
    root, folder, unit = collected_world(tmp_path, monkeypatch, 6)
    bound = scopes.capture(301, "700")
    for name in ("cgroup.procs", "cgroup.events"):
        folder.joinpath(name).unlink()
    folder.rmdir()
    proc(root, 301, state="Z", unit=unit)
    assert bound.read() == {302: "702"}, 'never read here: gone proves nothing, the session is read instead'
    assert bound.proof == "processes re-read: session 301 (service cgroup unavailable: FileNotFoundError)"
