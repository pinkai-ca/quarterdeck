"""A private server shows the same window and alert before and after label setup."""

from dataclasses import replace
import re
import shlex

import pytest

from quarterdeck import install, seat
from quarterdeck.headlines import WIDTH
from quarterdeck.ship import load
from quarterdeck.tmux import TmuxError


STOCK_LEFT = "[#{session_name}] "
PLAIN_LEFT = "[#{=7:session_name}] "
MARKER = "@qd-status-left"
TITLE = "SecondOffice"
TARGET = f"={TITLE}:"


def local(tmux, option, target=TARGET):
    return tmux.run("show-options", "-qvt", target, option).removesuffix("\n")


def effective(tmux, option, target=TARGET):
    return tmux.run("show-options", "-Aqvt", target, option).removesuffix("\n")


def set_local(tmux, option, value, target=TARGET):
    tmux.run("set-option", "-t", target, option, value)


def right(tmux, target=TARGET):
    return tuple(local(tmux, option, target) for option in
                 ("status-interval", "status-right-length", "status-right"))


def managed_label(tmux, target=TARGET):
    label = local(tmux, "status-left", target)
    assert label == local(tmux, MARKER, target)
    assert re.fullmatch(r"#\{\?qd-status-left-[0-9]+-[0-9a-f]{16},,\}" + re.escape(PLAIN_LEFT), label)
    return label


def test_launch_fits_the_stock_label_without_renaming_the_session_or_window(drydock, tmux):
    ship = load(drydock)
    desk = seat.Seat(ship, ship.seat("desk"), tmux)
    desk.up()
    target = "=Office:"
    managed_label(tmux, target)
    assert effective(tmux, "status-left-length", target) == "10"
    assert tmux.run("display-message", "-pt", target, "#{T:status-left}") == "[Office] \n"
    assert [(pane.session, pane.window) for pane in tmux.panes("Office")] == [("Office", "Maeve")]
    command = shlex.join([str(seat.qd_bin() / "qd"), "--ship", str(ship.folder), "status", "--line"])
    assert right(tmux, target) == ("5", str(WIDTH), f"#({command})")


@pytest.mark.parametrize("temporary", [False, True])
@pytest.mark.parametrize("operation", ["probe", "write", "right"])
def test_label_refusal_keeps_session_creation_best_effort(drydock, tmux, monkeypatch, temporary, operation):
    ship = load(drydock)
    spec = ship.seat("desk")
    title = "TemporaryLabel" if temporary else "Office"
    target = f"={title}:"
    command = shlex.join([str(seat.qd_bin() / "qd"), "--ship", str(ship.folder), "status", "--line"])
    invoke = tmux._invoke
    refusals = []

    def refuse(*args, **kwargs):
        probe = args[:2] == ("show-options", "-qt") and args[3] == "status-left"
        write = args[:2] == ("set-option", "-o") and args[4] == "status-left"
        right_update = args[:2] == ("set-option", "-t") and args[3] == "status-right"
        if (probe and operation == "probe") or (write and operation == "write") or (right_update and operation == "right"):
            if operation != "right":
                assert right(tmux, target) == ("5", str(WIDTH), f"#({command})")
            refusals.append(operation)
            invoke("show-options", "-t", target, "invalid-proof-option")
        return invoke(*args, **kwargs)

    monkeypatch.setattr(tmux, "_invoke", refuse)

    def launch():
        if temporary:
            with seat.temporary_seat(ship, tmux, replace(spec, name="label-probe", session=title), [], "label proof") as temp:
                temp.up(resume=False)
                check_launch(temp)
        else:
            desk = seat.Seat(ship, spec, tmux)
            desk.up()
            check_launch(desk)

    def check_launch(seated):
        assert seated.launched() is not None
        assert [(pane.session, pane.window) for pane in tmux.panes(title)] == [(title, "Maeve")]
        assert local(tmux, "status-left", target) == local(tmux, MARKER, target) == ""
        assert effective(tmux, "status-left", target) == STOCK_LEFT
        assert right(tmux, target) == ("5", str(WIDTH), f"#({command})")

    if operation == "right":
        with pytest.raises(TmuxError, match="invalid-proof-option"):
            launch()
    else:
        launch()
    assert refusals == [operation]
    if temporary:
        assert not tmux.has_session(title)


@pytest.mark.parametrize("scope,option,setting", [
    ("global", "status-left", "Custom "),
    ("global", "status-left", "[#S] "),
    ("global", "status-left-length", "16"),
    ("global", "status-format[0]", "Custom row"),
    ("global", "status-format[9]", "Added row"),
    ("global", "status-left", None),
    ("global", "status-left-length", None),
    ("global", "status-format[0]", None),
    ("local", "status-left", "Custom "),
    ("local", "status-left", STOCK_LEFT),
    ("local", "status-left-length", "10"),
    ("local", "status-format[0]", None),
    ("local", "status-format[1]", "Second row"),
    ("local", "status-format", ""),
])
def test_launch_respects_custom_settings_and_explicit_local_defaults(drydock, tmux, scope, option, setting):
    tmux.new_session("Bootstrap")
    stock = setting is None
    if stock:
        setting = tmux.run("show-options", "-gv", option).removesuffix("\n")
    if scope == "global":
        stock_value = tmux.run("show-options", "-gv", option).removesuffix("\n") if option != "status-format[9]" else None
        stock = setting == stock_value
        tmux.run("set-option", "-g", option, setting)
    else:
        tmux.run("set-hook", "-g", "session-created", shlex.join(["set-option", option, setting]))

    ship = load(drydock)
    seat.Seat(ship, ship.seat("desk"), tmux).up()
    target = "=Office:"
    if scope == "global" and stock:
        managed_label(tmux, target)
    else:
        assert local(tmux, MARKER, target) == ""
        assert local(tmux, "status-left", target) == (setting if scope == "local" and option == "status-left" else "")
        if option == "status-format":
            assert tmux.run("show-options", "-qt", target, option) == "status-format\n"
        else:
            assert effective(tmux, option, target) == setting


def test_sync_reconciles_existing_owned_sessions_and_preserves_local_edits(drydock, tmux):
    declaration = drydock / "ship.toml"
    config = declaration.read_text().replace('code = "checkout"\n', "").replace('title = "Office"', f'title = "{TITLE}"')
    declaration.write_text(config)
    ship = load(drydock)
    tmux.new_session(TITLE, env={"QD_SHIP": str(ship.folder)})
    tmux.new_window(TITLE, "Desk", drydock, ["/bin/cat"])
    original = tmux.panes(TITLE)
    assert [(pane.session, pane.window) for pane in original] == [(TITLE, "Desk")]
    tmux.new_session("Bridge", env={"QD_SHIP": str(drydock / "foreign")})
    foreign_label = "#{?qd-status-left-1-0123456789abcdef,,}" + PLAIN_LEFT
    set_local(tmux, "status-left", foreign_label, "=Bridge:")
    set_local(tmux, MARKER, foreign_label, "=Bridge:")
    tmux.new_session("Crew", env={"QD_SHIP": str(ship.folder)})
    set_local(tmux, "status-format[0]", "Crew's local row", "=Crew:")
    set_local(tmux, "status-justify", "centre")
    assert effective(tmux, "status-left") == STOCK_LEFT

    assert any(proof.startswith("status lines of ") for proof in install.upgrade(ship, "HEAD", tmux))
    first_label = managed_label(tmux)
    head = install.resolve_target(install.source_repo(ship))[1][:7]
    updated = f"already runs {head}; installed copy unchanged; session labels updated"
    no_op = f"already runs {head}; nothing to do"
    command = shlex.join([str(ship.runtime / "venv/bin/qd"), "--ship", str(ship.folder), "status", "--line"])
    assert right(tmux) == ("5", str(WIDTH), f"#({command})")
    assert tmux.run("display-message", "-pt", TARGET, "#{T:status-left}") == "[SecondO] \n"
    assert local(tmux, "status-justify") == "centre"
    assert local(tmux, "status-left", "=Crew:") == ""
    assert local(tmux, "status-format[0]", "=Crew:") == "Crew's local row"

    # A same-copy sync reconciles only the label, even when another right interval was set.
    set_local(tmux, "status-interval", "9")
    previous_right = right(tmux)
    tmux.run("set-option", "-g", "status-left", "Inherited custom ")
    assert effective(tmux, "status-left") == first_label
    for expected in (updated, no_op):
        assert install.upgrade(ship, "HEAD", tmux)[-1] == expected
        assert local(tmux, "status-left") == local(tmux, MARKER) == ""
        assert tmux.run("display-message", "-pt", TARGET, "#{T:status-left}") == "Inherited custom \n"
        assert right(tmux) == previous_right
        assert local(tmux, "status-left", "=Bridge:") == local(tmux, MARKER, "=Bridge:") == foreign_label
    assert tmux.panes(TITLE) == original

    tmux.run("set-option", "-gu", "status-left")
    assert install.upgrade(ship, "HEAD", tmux)[-1] == updated
    current_label = managed_label(tmux)
    assert current_label != first_label
    assert install.upgrade(ship, "HEAD", tmux)[-1] == no_op
    assert managed_label(tmux) == current_label
    tmux.run("set-option", "-g", "status-left", "New global label ")
    for explicit in (STOCK_LEFT, PLAIN_LEFT, first_label):
        set_local(tmux, "status-left", explicit)
        assert install.upgrade(ship, "HEAD", tmux)[-1] == no_op
        assert local(tmux, "status-left") == explicit
        assert local(tmux, MARKER) == current_label
        assert right(tmux) == previous_right


def test_sync_reports_refusal_without_rolling_back_the_copy(drydock, tmux, monkeypatch):
    declaration = drydock / "ship.toml"
    declaration.write_text(declaration.read_text().replace('code = "checkout"\n', ""))
    ship = load(drydock)
    tmux.new_session("Office", env={"QD_SHIP": str(ship.folder)})
    target = "=Office:"
    head = install.resolve_target(install.source_repo(ship))[1][:7]
    refused = "session labels not updated (tmux refused); the next qd sync sets them"

    invoke = tmux._invoke

    def refuse_probe(*args, **kwargs):
        if args[:2] == ("show-options", "-qt") and args[3] == "status-left":
            invoke("show-options", "-t", target, "invalid-proof-option")
        return invoke(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(tmux, "_invoke", refuse_probe)
        proofs = install.upgrade(ship, "HEAD", tmux)
        assert proofs[-1] == refused
        assert any(proof.startswith("status lines of Office") for proof in proofs)
        assert local(tmux, "status-left", target) == ""
        assert install.upgrade(ship, "HEAD", tmux)[-1] == f"already runs {head}; installed copy unchanged; {refused}"

    assert install.upgrade(ship, "HEAD", tmux)[-1] == f"already runs {head}; installed copy unchanged; session labels updated"
    managed_label(tmux, target)
    assert install.upgrade(ship, "HEAD", tmux)[-1] == f"already runs {head}; nothing to do"


@pytest.mark.parametrize("scope,option,custom", [
    ("global", "status-left-length", "13"),
    ("global", "status-format[0]", "Inherited custom row"),
    ("global", "status-format[9]", "Another inherited row"),
    ("local", "status-left-length", "10"),
    ("local", "status-format[0]", None),
])
def test_managed_label_yields_to_width_and_row_customizations(drydock, tmux, scope, option, custom):
    tmux.new_session(TITLE, env={"QD_SHIP": str(drydock)})
    assert tmux.session_label(TITLE, drydock)
    managed_label(tmux)
    if custom is None:
        custom = tmux.run("show-options", "-gv", option).removesuffix("\n")
    if scope == "global":
        tmux.run("set-option", "-g", option, custom)
    else:
        set_local(tmux, option, custom)
    assert tmux.session_label(TITLE, drydock)
    assert local(tmux, "status-left") == local(tmux, MARKER) == ""
    assert effective(tmux, option) == custom


@pytest.mark.parametrize("marker", ["", "some-other-value", PLAIN_LEFT])
def test_reconciliation_preserves_an_explicit_label_with_no_managed_marker(drydock, tmux, marker):
    tmux.new_session(TITLE, env={"QD_SHIP": str(drydock)})
    set_local(tmux, "status-left", PLAIN_LEFT)
    set_local(tmux, MARKER, marker)
    tmux.run("set-option", "-g", "status-left", "Custom ")
    assert not tmux.session_label(TITLE, drydock)
    assert local(tmux, "status-left") == PLAIN_LEFT
    assert local(tmux, MARKER) == marker


@pytest.mark.parametrize("edit_during_reconciliation", [False, True])
def test_explicit_plain_label_survives_a_stale_marker(drydock, tmux, monkeypatch, edit_during_reconciliation):
    tmux.new_session(TITLE, env={"QD_SHIP": str(drydock)})
    assert tmux.session_label(TITLE, drydock)
    stamped = managed_label(tmux)
    tmux.run("set-option", "-g", "status-left", "Custom ")

    if edit_during_reconciliation:
        invoke = tmux._invoke

        def edit_before_removal(*args, **kwargs):
            if args[0] == "if-shell":
                set_local(tmux, "status-left", PLAIN_LEFT)
            return invoke(*args, **kwargs)

        monkeypatch.setattr(tmux, "_invoke", edit_before_removal)
    else:
        set_local(tmux, "status-left", PLAIN_LEFT)

    for _ in range(2):
        assert not tmux.session_label(TITLE, drydock)
        assert local(tmux, "status-left") == PLAIN_LEFT
        assert local(tmux, MARKER) == stamped
        assert tmux.run("display-message", "-pt", TARGET, "#{T:status-left}") == "[SecondO] \n"


@pytest.mark.parametrize("title,rendered", [
    ("abcdefg", "[abcdefg] "),
    ("界界界a", "[界界界a] "),
    ("abcdef界z", "[abcdef] "),
    ("界界界界", "[界界界] "),
])
def test_stock_label_trims_whole_display_cells(drydock, tmux, title, rendered):
    tmux.new_session(title, env={"QD_SHIP": str(drydock)})
    tmux.session_label(title, drydock)
    target = f"={title}:"
    managed_label(tmux, target)
    assert tmux.run("display-message", "-pt", target, "#{T:status-left}") == f"{rendered}\n"
    assert tmux.run("display-message", "-pt", target, "#{session_name}").strip() == title
