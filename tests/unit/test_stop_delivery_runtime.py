"""The service's stop takes part only in its own runtime's deliveries.

A throwaway ship's delivery, run from a thread of the service with its journal nested under the service's runtime,
neither reserves, publishes, sets the service's delivery flag nor touches its pointer. The stop's refusal stays
global, and an unnamed or ambiguous runtime keeps the stop's present validation. Every case is generated here, from
synthetic files in a temporary folder: no program, service, ship or record is read.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import permutations
import json
import os
from signal import SIGTERM, getsignal
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import pending, shutdown

AT = datetime(2000, 1, 1, tzinfo=timezone.utc).isoformat()
SEAT = "synthetic-seat-zzzz"


def journal(runtime, name, *, reserve=True, runtime_for=None):
    """One prepared delivery journal under ``runtime``'s own layout; ``reserve`` applies the stop's reservation and
    publication as the service's own begin does (runtime_for names the runtime it states, None for none)."""
    proof = pending.Proof(runtime / "post/pending" / SEAT / f"{name}.json", {})
    fields = dict(seat=SEAT, identity=dict(pane="synthetic-pane-zzzz", pid=101, launch=AT, harness="fake"), at=AT,
                  since=AT, payload=f"synthetic payload {name}", phase="prepared", record=None, shown=None,
                  attempts=[f"{name}.json"], paste_boundary=shutdown.BEFORE_PASTE)
    if reserve:
        fields.update(shutdown.prepare(proof, runtime_for))
    proof.save(**fields)
    if reserve:
        shutdown.prepared(proof, runtime_for)
    return proof


def nested_runtime(origin):
    """A throwaway ship's runtime inside the service's own runtime, as the release qualification places it; it exists
    before anything is delivered there, and its journal folders do not yet."""
    nested = origin / "release-qualifications" / "qd-daily-live-0000000000000000" / "ship" / "runtime"
    nested.mkdir(parents=True, exist_ok=True)
    return nested


@contextmanager
def stop_installed(origin):
    origin.mkdir(parents=True, exist_ok=True)
    with shutdown.Stop(origin).installed():
        yield shutdown._controller


def state(origin):
    pointer = shutdown.pointer_path(origin)
    return dict(pointer=json.loads(pointer.read_text()) if pointer.exists() else None,
                delivering=shutdown._controller.delivering)


# -- participation: who the stop takes part with --------------------------------------------------------------------

def test_a_nested_runtimes_delivery_stands_outside_the_stop(tmp_path):
    origin = tmp_path / "origin"
    with stop_installed(origin):
        nested = nested_runtime(origin)
        proof = journal(nested, "nested", reserve=True, runtime_for=nested)
        assert "service_owner" not in proof.data and "delivery_token" not in proof.data
        original = proof.path.read_bytes()
        with shutdown.delivery(proof, nested):
            assert state(origin) == dict(pointer=None, delivering=False)
        assert state(origin) == dict(pointer=None, delivering=False)
        assert proof.path.read_bytes() == original


@pytest.mark.parametrize("named", ["unnamed", "origin", "nested-but-journal-elsewhere"])
def test_unknown_or_ambiguous_ownership_keeps_the_present_validation(tmp_path, named):
    """The fixed qualification's failure, kept wherever ownership is not plainly another runtime's: a journal outside
    the service's layout is refused before anything is typed."""
    origin = tmp_path / "origin"
    with stop_installed(origin):
        nested = nested_runtime(origin)
        proof = journal(nested, "nested", reserve=False)
        runtime = {"unnamed": None, "origin": origin, "nested-but-journal-elsewhere": tmp_path / "elsewhere"}[named]
        with pytest.raises(RuntimeError, match="not a confined regular runtime file"):
            with shutdown.delivery(proof, runtime):
                pytest.fail("a journal outside the service's layout entered the service's delivery")
        assert state(origin) == dict(pointer=None, delivering=False)


def test_a_journal_in_the_services_own_layout_is_the_services_whatever_runtime_is_named(tmp_path):
    origin = tmp_path / "origin"
    with stop_installed(origin):
        proof = journal(origin, "own", reserve=True, runtime_for=origin)
        with shutdown.delivery(proof, nested_runtime(origin)):
            assert state(origin)["delivering"] is True
            assert state(origin)["pointer"]["journal"] == proof.path.relative_to(origin).as_posix()
        assert state(origin) == dict(pointer=None, delivering=False)


@pytest.mark.parametrize("case", ["named-runtime-missing", "journal-folder-a-link", "journal-folder-not-a-folder",
                                  "named-runtime-a-link-to-the-services"])
def test_an_unreadable_or_resolved_ambiguous_runtime_keeps_the_present_validation(tmp_path, case):
    """Outside the stop only where the relationship is positive on disk too; a reservation is then refused as before."""
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        if case == "named-runtime-missing":
            named = tmp_path / "missing" / "runtime"
        elif case == "named-runtime-a-link-to-the-services":
            named = tmp_path / "alias-runtime"
            os.symlink(origin, named)
        else:
            named = nested_runtime(origin)
            target = tmp_path / "outside-post"
            target.mkdir()
            if case == "journal-folder-a-link":
                os.symlink(target, named / "post")
            else:
                (named / "post").write_text("")
        proof = pending.Proof(named / "post/pending" / SEAT / "synthetic.json", {})
        reservation = shutdown.prepare(proof, named)
        assert reservation["service_owner"] == stop.owner  # it took part: the present validation decides
        with pytest.raises(RuntimeError, match="not a confined regular runtime file"):
            shutdown.prepared(proof, named)
        assert state(origin)["pointer"] is None


def test_the_services_runtime_named_through_a_link_is_still_its_own(tmp_path):
    origin = tmp_path / "origin"
    with stop_installed(origin):
        alias = tmp_path / "alias"
        os.symlink(origin, alias)
        nested = nested_runtime(origin)
        proof = journal(nested, "nested", reserve=False)
        with pytest.raises(RuntimeError, match="not a confined regular runtime file"):
            with shutdown.delivery(proof, alias):
                pytest.fail("the service's own runtime, named through a link, stood outside its stop")


@pytest.mark.parametrize("named", ["unnamed", "origin"])
def test_same_runtime_delivery_is_unchanged(tmp_path, named):
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        runtime = None if named == "unnamed" else origin
        proof = journal(origin, "own", reserve=True, runtime_for=runtime)
        assert proof.data["service_owner"] == stop.owner and proof.data["delivery_token"]
        published = state(origin)["pointer"]
        assert published["journal"] == proof.path.relative_to(origin).as_posix() and published["before_paste"]
        with shutdown.delivery(proof, runtime):
            assert state(origin) == dict(pointer=published, delivering=True)
        assert state(origin) == dict(pointer=None, delivering=False)


def test_without_an_installed_stop_nothing_takes_part(tmp_path):
    nested = nested_runtime(tmp_path / "origin")
    proof = journal(nested, "nested", reserve=True, runtime_for=nested)
    assert shutdown.prepare(proof, None) == {}
    with shutdown.delivery(proof, None):
        pass
    assert not shutdown.pointer_path(tmp_path / "origin").exists()


# -- the proof's own begin, as the service's ordinary delivery calls it -----------------------------------------------

@pytest.mark.parametrize("where", ["origin", "nested"])
def test_proof_begin_reserves_only_in_the_stops_own_runtime(tmp_path, monkeypatch, where):
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        runtime = origin if where == "origin" else nested_runtime(origin)
        bound = dict(pane="synthetic-pane-zzzz", pid=101, launch=AT)
        monkeypatch.setattr(pending, "current_identity", lambda seat: bound)
        seat = SimpleNamespace(name=SEAT, ship=SimpleNamespace(runtime=runtime), record=lambda: None)
        attempt = SimpleNamespace(seat=SEAT, pane=bound["pane"], pid=bound["pid"], launched_at=bound["launch"],
                                  path=runtime / "post/attempts" / SEAT / "synthetic-attempt-zzzz.json",
                                  message="synthetic-message-zzzz", at=AT, result="")
        proof = pending.Proof.begin(seat, attempt, "synthetic payload zzzz", before_paste=True, attempt_history=[])
        assert proof.data["paste_boundary"] == shutdown.BEFORE_PASTE
        if where == "origin":
            assert proof.data["service_owner"] == stop.owner
            assert state(origin)["pointer"]["journal"] == proof.path.relative_to(origin).as_posix()
        else:
            assert "service_owner" not in proof.data and "delivery_token" not in proof.data
            assert state(origin)["pointer"] is None


# -- interleavings: the service's own delivery and a nested one, in every order ---------------------------------------

EVENTS = ("origin-enter", "origin-exit", "nested-enter", "nested-exit")
ORDERS = [order for order in permutations(EVENTS)
          if order.index("origin-enter") < order.index("origin-exit")
          and order.index("nested-enter") < order.index("nested-exit")]
SIGNALS = (None, *range(len(EVENTS) + 1))  # no stop, or a SIGTERM before step i (len: after the last step)


def _step(origin, sections, event):
    """Enter or leave one section by hand, so that every order of entering and leaving runs in one thread."""
    side, action = event.split("-")
    if action == "enter":
        sections[side].__enter__()
        return None
    try:
        sections[side].__exit__(None, None, None)
    except SystemExit:
        return "exit"
    return None


@pytest.mark.parametrize("order", ORDERS, ids="+".join)
@pytest.mark.parametrize("signal_at", SIGNALS, ids=lambda value: "no-stop" if value is None else f"stop-before-{value}")
def test_every_order_and_stop_keeps_the_services_pointer_and_flag_its_own(tmp_path, order, signal_at):
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        nested = nested_runtime(origin)
        own = journal(origin, "own", reserve=True, runtime_for=origin)
        published = state(origin)["pointer"]
        other = journal(nested, "nested", reserve=True, runtime_for=nested)
        other_bytes = other.path.read_bytes()
        sections = dict(origin=shutdown.delivery(own, origin), nested=shutdown.delivery(other, nested))
        inside = dict(origin=False, nested=False)
        expected_pointer = published  # published by the service's own begin, before its section
        stopped = None  # 'immediate' (the handler's own exit), 'deferred', then 'exit' when the origin left
        for index in range(len(order) + 1):
            if signal_at == index and stopped is None:
                try:
                    getsignal(SIGTERM)(SIGTERM, None)
                    stopped = "deferred"
                except SystemExit:
                    stopped = "immediate"
                assert stopped == ("deferred" if inside["origin"] else "immediate")
            if index == len(order):
                break
            event = order[index]
            side, action = event.split("-")
            if action == "enter" and side == "origin" and stop.requested:
                # A stop already requested ends the service before a new section of its own begins.
                break
            outcome = _step(origin, sections, event)
            inside[side] = action == "enter"
            if side == "nested":
                assert outcome is None  # a nested section never ends the service, nor turns a stop into an exit
            elif action == "exit":
                assert outcome == ("exit" if stop.requested else None)
                # The service's own exit clears its pointer, or leaves it for the stopper after a requested stop.
                expected_pointer = published if stop.requested else None
            # The service's pointer and flag follow the service's own section alone.
            assert stop.delivering is inside["origin"]
            assert state(origin)["pointer"] == expected_pointer
        assert other.path.read_bytes() == other_bytes
        assert "service_owner" not in other.data
        for side in ("origin", "nested"):
            if inside[side]:
                try:
                    sections[side].__exit__(None, None, None)
                except SystemExit:
                    pass


def test_a_nested_delivery_on_a_service_thread_leaves_the_services_delivery_alone(tmp_path):
    """The shape of the release check: the service delivers on its main thread while a nested delivery runs on a thread
    of its own; their exits overlap both ways."""
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        nested = nested_runtime(origin)
        own = journal(origin, "own", reserve=True, runtime_for=origin)
        published = state(origin)["pointer"]
        other = journal(nested, "nested", reserve=True, runtime_for=nested)
        entered, leave, done, errors = threading.Event(), threading.Event(), threading.Event(), []

        def nested_delivery():
            try:
                with shutdown.delivery(other, nested):
                    entered.set()
                    leave.wait(5)
            except BaseException as error:  # noqa: BLE001  reported to the main thread
                errors.append(type(error).__name__)
            finally:
                done.set()

        worker = threading.Thread(target=nested_delivery)
        worker.start()
        assert entered.wait(5)
        with shutdown.delivery(own, origin):
            assert stop.delivering is True
            leave.set()  # the nested delivery leaves while the service's own is in flight
            assert done.wait(5)
            assert stop.delivering is True and state(origin)["pointer"] == published
        worker.join(5)
        assert errors == [] and state(origin) == dict(pointer=None, delivering=False)


def test_a_stop_during_only_a_nested_delivery_is_not_deferred_and_the_nested_one_is_refused(tmp_path):
    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        nested = nested_runtime(origin)
        other = journal(nested, "nested", reserve=True, runtime_for=nested)
        with shutdown.delivery(other, nested):
            with pytest.raises(SystemExit):
                getsignal(SIGTERM)(SIGTERM, None)
            assert stop.requested and not stop.stop_deferred
        assert shutdown.requested()  # the refusal stays global: the door withholds the next paste
        assert state(origin) == dict(pointer=None, delivering=False)


def test_the_door_withholds_a_nested_delivery_before_its_paste_while_the_service_stops(tmp_path):
    from quarterdeck.door import Door

    origin = tmp_path / "origin"
    with stop_installed(origin) as stop:
        nested = nested_runtime(origin)
        other = journal(nested, "nested", reserve=True, runtime_for=nested)
        stop.requested = True
        seat = SimpleNamespace(name=SEAT, ship=SimpleNamespace(runtime=nested), harness=None, tmux=None)
        door = Door(seat)
        door._deliver = lambda *args, **kwargs: pytest.fail("a nested delivery was typed while the service stopped")
        result = door.deliver("synthetic payload nested", proof=other)
        assert (result.result, result.detail) == ("withheld", "service stopping before paste")
        assert state(origin) == dict(pointer=None, delivering=False)


def test_the_door_names_the_seats_own_runtime_to_the_stop(tmp_path, monkeypatch):
    from quarterdeck.door import Door, Delivery

    seen = []

    @contextmanager
    def delivery(proof, runtime=None):
        seen.append(runtime)
        yield

    monkeypatch.setattr(shutdown, "delivery", delivery)
    nested = nested_runtime(tmp_path / "origin")
    seat = SimpleNamespace(name=SEAT, ship=SimpleNamespace(runtime=nested), harness=None, tmux=None)
    door = Door(seat)
    door._deliver = lambda *args, **kwargs: Delivery("typed", "synthetic")
    assert door.deliver("synthetic payload", proof=SimpleNamespace(data={})).result == "typed"
    assert seen == [nested]
