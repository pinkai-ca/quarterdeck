"""Direct fleet relationships from declarations."""

import os
import sys

import pytest

from quarterdeck import fleet, pool_fence, ship

OFFICE = '''[ship]
kind = "office"
[pools.synthetic]
provider = "synthetic"
[sessions.office]
human = true
[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "synthetic"
'''


WATCHED = {"path": None, "opened": []}


def _audit(event, args):
    target = WATCHED["path"]
    if target is None or event != "open" or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    if os.path.realpath(os.fsdecode(args[0])) == target:
        WATCHED["opened"].append(args[0])


sys.addaudithook(_audit)  # inert unless a test names a path; audit hooks cannot be removed


def declare(project, name, *, tended_by=None, text="[ship]\n"):
    folder = fleet.address_folder(project, name)
    folder.mkdir(parents=True, exist_ok=True)
    if tended_by is not None:
        text = ship.edit(text, "ship", "tended_by", tended_by)
    (folder / "ship.toml").write_text(text)
    return folder


def prove(folder):
    """The strict proof a route that adds or uses the relation runs; ordinary load checks only the line."""
    declared = ship.load(folder)
    return fleet.tender_for(declared.folder, declared.tended_by)


def tree(project):
    return {
        path.relative_to(project): (path.lstat().st_mtime_ns, path.lstat().st_mode,
                                    path.read_bytes() if path.is_file() else None)
        for path in (project, *project.rglob("*"))
    }


def test_discovery_is_direct_read_only_and_follows_declaration_edits(tmp_path, monkeypatch):
    first = declare(tmp_path, "first", text='[ship]\nname = "First Ship"\n')
    second = declare(tmp_path, "second", tended_by="first")
    third = declare(tmp_path, "third", tended_by="second")
    declare(tmp_path, "drydock", tended_by="first")
    declare(tmp_path / "another-project", "foreign", tended_by="first")
    first_ship, second_ship = ship.load(first), ship.load(second)
    before = tree(tmp_path)
    validate = ship._validate

    def declaration_only(current, *, read_homes):
        assert not read_homes
        validate(current, read_homes=read_homes)

    with monkeypatch.context() as patch:
        patch.setattr(ship, "_validate", declaration_only)
        assert list(fleet.tended_ships(first_ship)) == ["second"]
        assert list(fleet.tended_ships(second_ship)) == ["third"]
    assert tree(tmp_path) == before

    declare(tmp_path, "third", tended_by="first")
    assert list(fleet.tended_ships(first_ship)) == ["second", "third"]
    assert not fleet.tended_ships(second_ship)
    (second / "ship.toml").write_text("[ship")
    assert list(fleet.tended_ships(first_ship)) == ["third"]
    (first / "ship.toml").unlink()
    assert not fleet.tended_ships(first_ship)
    assert ship.load(third).tended_by == "first"  # the declared line still loads; the relation is unproved
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(third)


@pytest.mark.parametrize("name", ["", " tender", "../tender", "ship@fleet", "mission", "forum", 1])
def test_tender_must_be_a_canonical_address(tmp_path, name):
    declare(tmp_path, "forum")
    mission = declare(tmp_path, "mission", tended_by=name)
    with pytest.raises(ship.ShipError, match="ship.tended_by"):
        ship.load(mission)


def test_tender_must_exist_in_the_same_project_and_have_a_usable_declaration(tmp_path):
    project = tmp_path / "project"
    foreign = declare(tmp_path / "external", "tender")
    mission = declare(project, "mission", tended_by="tender")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    tender = project / "ships" / "tender"
    tender.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    tender.unlink()
    declare(project, "tender", text='[ship]\nname = "Tender"\n[pools.broken]\nprovider = "unknown"\n')
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    declaration = tender / "ship.toml"
    declaration.unlink()
    declaration.symlink_to(foreign / "ship.toml")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    declaration.unlink()
    os.link(foreign / "ship.toml", declaration)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)


def test_only_a_real_project_office_can_tend_under_that_address(tmp_path):
    mission = declare(tmp_path, "mission", tended_by="office")
    template = tmp_path / "ships" / "office"
    template.mkdir()
    (template / "ship.toml").write_text(OFFICE)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    declare(tmp_path, "office")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        prove(mission)
    office = declare(tmp_path, "office", text=OFFICE)
    assert prove(mission).folder == office
    assert fleet.tended_ships(ship.load(office))["mission"].folder == mission


def test_disposable_relationship_requires_both_bound_folders_in_one_owned_scratch(tmp_path):
    tender = declare(tmp_path, "tender")
    mission = declare(tmp_path, "mission", tended_by="tender")
    pool_fence.mark(tmp_path)
    pool_fence.bind(tmp_path, tender, [], socket=None)
    with pytest.raises(ship.ShipError, match="both disposable ships to be bound"):
        prove(mission)
    assert not fleet.tended_ships(ship.load(tender))
    pool_fence.bind(tmp_path, mission, [], socket=None)
    assert prove(mission).folder == tender
    assert list(fleet.tended_ships(ship.load(tender))) == ["mission"]
    mission.rename(mission.with_name("old-mission"))
    declare(tmp_path, "mission", tended_by="tender")
    with pytest.raises(ship.ShipError, match="both disposable ships to be bound"):
        prove(mission)


@pytest.mark.parametrize("office_disposable", [False, True])
def test_disposable_relationship_refuses_an_ordinary_peer_or_a_separate_scratch(tmp_path, office_disposable):
    office = declare(tmp_path, "office", text=OFFICE)
    mission = declare(tmp_path, "mission", tended_by="office")
    if office_disposable:
        pool_fence.mark(tmp_path)
        pool_fence.bind(tmp_path, office, [], socket=None)
    mission.parent.chmod(0o700)
    pool_fence.mark(mission.parent)
    pool_fence.bind(mission.parent, mission, [], socket=None)
    with pytest.raises(ship.ShipError, match="same owned scratch"):
        prove(mission)
    assert not fleet.tended_ships(ship.load(office))


def test_ordinary_load_checks_only_the_line_and_never_opens_the_tender(tmp_path):
    tender = declare(tmp_path, "tender", text="[ship")
    mission = declare(tmp_path, "mission", tended_by="tender")
    WATCHED["path"] = os.path.realpath(tender / "ship.toml")
    try:
        for text in ("[ship", '[ship]\nkey_from_a_newer_release = 1\n[table_from_a_newer_release]\nkey = 1\n'):
            (tender / "ship.toml").write_text(text)
            WATCHED["opened"].clear()
            loaded = ship.load(mission)
            ship._validate(loaded)
            assert loaded.tended_by == "tender" and WATCHED["opened"] == []
        assert prove(mission).folder == tender  # a newer release's keys leave the declaration usable
        assert WATCHED["opened"], "the audit sees the strict proof open the tender"
        (tender / "ship.toml").write_text("[ship")
        with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
            prove(mission)
    finally:
        WATCHED["path"] = None


def test_a_declaration_edit_proves_a_relation_it_adds_and_discovery_skips_an_unproved_one(tmp_path):
    first = declare(tmp_path, "first", text='[ship]\nname = "First"\n')
    mission = declare(tmp_path, "mission")
    before = (mission / "ship.toml").read_bytes()
    for name in ("missing", "absent"):
        with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
            ship.set_value(ship.load(mission), "ship", "tended_by", name)
        assert (mission / "ship.toml").read_bytes() == before
    declare(tmp_path, "broken", text="[ship")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.set_value(ship.load(mission), "ship", "tended_by", "broken")
    for name in ("mission", "forum", "../first"):
        with pytest.raises(ship.ShipError, match="ship.tended_by"):
            ship.set_value(ship.load(mission), "ship", "tended_by", name)
    assert (mission / "ship.toml").read_bytes() == before
    assert "tended_by" in ship.set_value(ship.load(mission), "ship", "tended_by", "first")
    assert list(fleet.tended_ships(ship.load(first))) == ["mission"]
    (first / "ship.toml").write_text('[ship]\nname = "First"\n[pools.broken]\nprovider = "unknown"\n')
    assert ship.load(mission).tended_by == "first"
    assert ship.set_value(ship.load(mission), "ship", "name", "Mission").startswith("ship.toml")  # unrelated edit
    (first / "ship.toml").write_text('[ship]\nname = "First"\n')
    assert list(fleet.tended_ships(ship.load(first))) == ["mission"]
    (mission / "ship.toml").write_text('[ship]\nname = "Mission"\ntended_by = "first"\n')
    pool_fence.mark(tmp_path)
    pool_fence.bind(tmp_path, mission, [], socket=None)
    assert not fleet.tended_ships(ship.load(first))  # an unproved relation is skipped, not an error


def test_a_write_decides_from_the_files_own_text_never_a_stale_loaded_ship(tmp_path):
    first = declare(tmp_path, "first", text='[ship]\nname = "First"\n')
    mission = declare(tmp_path, "mission", tended_by="first")
    stale = ship.load(mission)
    (mission / "ship.toml").write_text("[ship]\n")
    (first / "ship.toml").write_text("[ship")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.set_value(stale, "ship", "tended_by", "first")  # the file adds it back: proved, and refused
    assert (mission / "ship.toml").read_text() == "[ship]\n"
    untended = ship.load(mission)
    (mission / "ship.toml").write_text('[ship]\ntended_by = "first"\n')
    assert "ship.name" in ship.set_value(untended, "ship", "name", "Mission")  # the file keeps it: not re-proved
    assert ship.load(mission).tended_by == "first"


def test_create_proves_a_tender_its_text_introduces_before_any_folder(tmp_path):
    declare(tmp_path, "broken", text="[ship")
    first = declare(tmp_path, "first", text='[ship]\nname = "First"\n')
    for name in ("broken", "absent"):
        folder = tmp_path / "ships" / f"new-{name}"
        with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
            ship.create(folder, f'[ship]\ntended_by = "{name}"\n', "orders\n")
        assert not folder.exists()
    created = ship.create(tmp_path / "ships" / "new", '[ship]\ntended_by = "first"\n', "orders\n",
                          identity={"user.name": "Example", "user.email": "example@example.invalid"})
    assert created.tended_by == "first" and list(fleet.tended_ships(ship.load(first))) == ["new"]
