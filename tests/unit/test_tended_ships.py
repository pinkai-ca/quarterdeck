"""Direct fleet relationships from declarations."""

import os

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


def declare(project, name, *, tended_by=None, text="[ship]\n"):
    folder = fleet.address_folder(project, name)
    folder.mkdir(parents=True, exist_ok=True)
    if tended_by is not None:
        text = ship.edit(text, "ship", "tended_by", tended_by)
    (folder / "ship.toml").write_text(text)
    return folder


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

    def declaration_only(current, *, read_homes, check_tender):
        assert not read_homes and not check_tender
        validate(current, read_homes=read_homes, check_tender=check_tender)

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
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(third)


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
        ship.load(mission)
    tender = project / "ships" / "tender"
    tender.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)
    tender.unlink()
    declare(project, "tender", text='[ship]\nname = "Tender"\n[pools.broken]\nprovider = "unknown"\n')
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)
    declaration = tender / "ship.toml"
    declaration.unlink()
    declaration.symlink_to(foreign / "ship.toml")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)
    declaration.unlink()
    os.link(foreign / "ship.toml", declaration)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)


def test_only_a_real_project_office_can_tend_under_that_address(tmp_path):
    mission = declare(tmp_path, "mission", tended_by="office")
    template = tmp_path / "ships" / "office"
    template.mkdir()
    (template / "ship.toml").write_text(OFFICE)
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)
    declare(tmp_path, "office")
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        ship.load(mission)
    office = declare(tmp_path, "office", text=OFFICE)
    assert ship.load(mission).tended_by == "office"
    assert fleet.tended_ships(ship.load(office))["mission"].folder == mission


def test_disposable_relationship_requires_both_bound_folders_in_one_owned_scratch(tmp_path):
    tender = declare(tmp_path, "tender")
    mission = declare(tmp_path, "mission", tended_by="tender")
    pool_fence.mark(tmp_path)
    pool_fence.bind(tmp_path, tender, [], socket=None)
    with pytest.raises(ship.ShipError, match="both disposable ships to be bound"):
        ship.load(mission)
    assert not fleet.tended_ships(ship.load(tender))
    pool_fence.bind(tmp_path, mission, [], socket=None)
    assert ship.load(mission).tended_by == "tender"
    assert list(fleet.tended_ships(ship.load(tender))) == ["mission"]
    mission.rename(mission.with_name("old-mission"))
    declare(tmp_path, "mission", tended_by="tender")
    with pytest.raises(ship.ShipError, match="both disposable ships to be bound"):
        ship.load(mission)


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
        ship.load(mission)
    assert not fleet.tended_ships(ship.load(office))
