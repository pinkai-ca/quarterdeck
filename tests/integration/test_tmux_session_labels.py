"""A private server shows the same window and alert before and after label setup."""

import shlex

import pytest

from quarterdeck import install, seat
from quarterdeck.headlines import WIDTH
from quarterdeck.ship import load


STOCK_LEFT = "[#{session_name}] "
BOUNDED_LEFT = "[#{=7:session_name}] "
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


def test_launch_fits_the_stock_label_without_renaming_the_session_or_window(drydock, tmux):
    ship = load(drydock)
    desk = seat.Seat(ship, ship.seat("desk"), tmux)
    desk.up()
    target = "=Office:"
    assert local(tmux, "status-left", target) == local(tmux, MARKER, target) == BOUNDED_LEFT
    assert effective(tmux, "status-left-length", target) == "10"
    assert tmux.run("display-message", "-pt", target, "#{T:status-left}") == "[Office] \n"
    assert [(pane.session, pane.window) for pane in tmux.panes("Office")] == [("Office", "Maeve")]
    command = shlex.join([str(seat.qd_bin() / "qd"), "--ship", str(ship.folder), "status", "--line"])
    assert right(tmux, target) == ("5", str(WIDTH), f"#({command})")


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
        assert local(tmux, "status-left", target) == local(tmux, MARKER, target) == BOUNDED_LEFT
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
    set_local(tmux, "status-left", BOUNDED_LEFT, "=Bridge:")
    set_local(tmux, MARKER, BOUNDED_LEFT, "=Bridge:")
    tmux.new_session("Crew", env={"QD_SHIP": str(ship.folder)})
    set_local(tmux, "status-format[0]", "Crew's local row", "=Crew:")
    set_local(tmux, "status-justify", "centre")
    assert effective(tmux, "status-left") == STOCK_LEFT

    assert any(proof.startswith("status lines of ") for proof in install.upgrade(ship, "HEAD", tmux))
    assert local(tmux, "status-left") == local(tmux, MARKER) == BOUNDED_LEFT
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
    assert effective(tmux, "status-left") == BOUNDED_LEFT
    for _ in range(2):
        assert install.upgrade(ship, "HEAD", tmux)[-1].endswith("; nothing to do")
        assert local(tmux, "status-left") == local(tmux, MARKER) == ""
        assert tmux.run("display-message", "-pt", TARGET, "#{T:status-left}") == "Inherited custom \n"
        assert right(tmux) == previous_right
        assert local(tmux, "status-left", "=Bridge:") == BOUNDED_LEFT
    assert tmux.panes(TITLE) == original

    tmux.run("set-option", "-gu", "status-left")
    install.upgrade(ship, "HEAD", tmux)
    assert local(tmux, "status-left") == local(tmux, MARKER) == BOUNDED_LEFT
    set_local(tmux, "status-left", STOCK_LEFT)  # explicit, including after Quarterdeck installed its own
    tmux.run("set-option", "-g", "status-left", "New global label ")
    for _ in range(2):
        install.upgrade(ship, "HEAD", tmux)
        assert local(tmux, "status-left") == STOCK_LEFT
        assert right(tmux) == previous_right


@pytest.mark.parametrize("scope,option,custom", [
    ("global", "status-left-length", "13"),
    ("global", "status-format[0]", "Inherited custom row"),
    ("global", "status-format[9]", "Another inherited row"),
    ("local", "status-left-length", "10"),
    ("local", "status-format[0]", None),
])
def test_managed_label_yields_to_width_and_row_customizations(drydock, tmux, scope, option, custom):
    tmux.new_session(TITLE, env={"QD_SHIP": str(drydock)})
    tmux.session_label(TITLE, drydock)
    assert local(tmux, "status-left") == local(tmux, MARKER) == BOUNDED_LEFT
    if custom is None:
        custom = tmux.run("show-options", "-gv", option).removesuffix("\n")
    if scope == "global":
        tmux.run("set-option", "-g", option, custom)
    else:
        set_local(tmux, option, custom)
    tmux.session_label(TITLE, drydock)
    assert local(tmux, "status-left") == local(tmux, MARKER) == ""
    assert effective(tmux, option) == custom


@pytest.mark.parametrize("marker", ["", "some-other-value"])
def test_reconciliation_leaves_an_unmarked_explicit_label_alone(drydock, tmux, marker):
    tmux.new_session(TITLE, env={"QD_SHIP": str(drydock)})
    set_local(tmux, "status-left", BOUNDED_LEFT)
    set_local(tmux, MARKER, marker)
    tmux.run("set-option", "-g", "status-left", "Custom ")
    tmux.session_label(TITLE, drydock)
    assert local(tmux, "status-left") == BOUNDED_LEFT
    assert local(tmux, MARKER) == marker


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
    assert local(tmux, "status-left", target) == BOUNDED_LEFT
    assert tmux.run("display-message", "-pt", target, "#{T:status-left}") == f"{rendered}\n"
    assert tmux.run("display-message", "-pt", target, "#{session_name}").strip() == title
