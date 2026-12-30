"""The ``[rig_lease]`` table of ``projects.toml`` (#165): the lease url and which machine is which rig box."""

from __future__ import annotations

import pytest

from remoteos.gateway.manifest import (
    ManifestError,
    RigLeaseTable,
    add_machine,
    load_manifest,
    parse_manifest,
    remove_machines,
    rename_machine,
)

URL = "http://lease.test:8890/rig-lease.json"
PROJECT = {"host": "dev1", "account": "a", "config": "~/x.json", "machines": ["linux-strih", "linux-cam1"]}
TEXT = f'''[projects.one]
host = "dev1"
account = "a"
config = "~/x.json"
machines = ["linux-strih", "linux-cam1", "linux-cam2"]

[rig_lease]              # the broadcast boxes
url = "{URL}"

[rig_lease.machines]
strih-a = "linux-strih"
'''


def parse(table) -> RigLeaseTable | None:
    return parse_manifest({"projects": {"one": PROJECT}, "rig_lease": table}).rig_lease


def test_the_table_is_optional():
    assert parse_manifest({"projects": {"one": PROJECT}}).rig_lease is None


def test_the_table_gives_the_url_and_the_boxes():
    table = parse({"url": URL, "machines": {"strih-a": "linux-strih"}})
    assert table == RigLeaseTable(url=URL, machines={"strih-a": "linux-strih"})


BOXES = {"strih-a": "linux-strih"}


@pytest.mark.parametrize("pace", [0, 0.1, 2.5, 5, 1000])
def test_the_pace_of_a_copy_can_be_set(pace):
    assert parse({"url": URL, "machines": BOXES}).copy_mb_per_s == 5
    assert parse({"url": URL, "machines": BOXES, "copy_mb_per_s": pace}).copy_mb_per_s == pace


@pytest.mark.parametrize("pace", [-1, 0.05, 1001, True, "5", [5], float("nan"), float("inf")])
def test_a_wrong_pace_is_refused(pace):
    with pytest.raises(ManifestError, match="copy_mb_per_s"):
        parse({"url": URL, "machines": BOXES, "copy_mb_per_s": pace})


@pytest.mark.parametrize(
    "table, word",
    [
        ("x", "table"),
        ({"url": URL}, "machines"),
        ({"machines": {"strih-a": "linux-strih"}}, "url"),
        ({"url": "ftp://x/y", "machines": {"strih-a": "linux-strih"}}, "url"),
        ({"url": "http://user:pw@x/y", "machines": {"strih-a": "linux-strih"}}, "url"),
        ({"url": 5, "machines": {"strih-a": "linux-strih"}}, "url"),
        ({"url": URL, "machines": {}}, "machines"),
        ({"url": URL, "machines": ["linux-strih"]}, "machines"),
        ({"url": URL, "machines": {"strih-a": "bad name"}}, "machines"),
        ({"url": URL, "machines": {"strih-a": 5}}, "machines"),
        ({"url": URL, "machines": {"Bad Box": "linux-strih"}}, "machines"),
        ({"url": URL, "machines": {"strih-a": "linux-strih", "strih-b": "linux-strih"}}, "twice"),
        ({"url": URL, "machines": {"strih-a": "linux-strih"}, "extra": 1}, "extra"),
    ],
)
def test_a_wrong_table_is_refused(table, word):
    with pytest.raises(ManifestError, match=word) as caught:
        parse(table)
    assert "rig_lease" in str(caught.value) and "pw" not in str(caught.value)


def test_a_direct_project_routes_only_its_rig_boxes_through_the_gateway():
    table = {"url": URL, "machines": {"strih-a": "linux-strih", "stream-a": "linux-not-here"}}
    projects = {"one": PROJECT, "two": {**PROJECT, "config": "~/y.json", "mode": "direct"}}
    manifest = parse_manifest({"projects": projects, "rig_lease": table})
    assert manifest.routed(manifest.projects["one"]) == ("linux-strih", "linux-cam1")
    assert manifest.routed(manifest.projects["two"]) == ("linux-strih",)
    without = parse_manifest({"projects": projects})
    assert without.routed(without.projects["two"]) == ()


@pytest.fixture
def path(tmp_path):
    file = tmp_path / "projects.toml"
    file.write_text(TEXT, encoding="utf-8")
    return file


def test_the_text_edits_of_other_machines_keep_the_table(path):
    add_machine(path, "one", "linux-new")
    rename_machine(path, "linux-cam1", "linux-cam9")
    remove_machines(path, ["linux-cam2"])
    manifest = load_manifest(path)
    assert manifest.projects["one"].machines == ("linux-strih", "linux-cam9", "linux-new")
    assert manifest.rig_lease == RigLeaseTable(url=URL, machines={"strih-a": "linux-strih"})


@pytest.mark.parametrize("dry_run", [True, False])
def test_removing_or_renaming_a_rig_box_is_refused_while_the_table_names_it(path, dry_run):
    """Else the table would name a machine that is gone, and the box would lose its protection silently."""
    with pytest.raises(ManifestError, match=r"linux-strih.*\[rig_lease\.machines\]"):
        remove_machines(path, ["linux-cam1", "linux-strih"], dry_run=dry_run)
    with pytest.raises(ManifestError, match=r"linux-strih.*\[rig_lease\.machines\]"):
        rename_machine(path, "linux-strih", "linux-other", dry_run=dry_run)
    assert path.read_text(encoding="utf-8") == TEXT


# -- a project's further names (#228) --------------------------------------------------------------


def two(**aliases):
    """Projects ``one`` and ``two``, each with the aliases given for it."""
    projects = {name: {**PROJECT, "config": f"~/{name}.json"} for name in ("one", "two")}
    for name, value in aliases.items():
        projects[name]["aliases"] = value
    return parse_manifest({"projects": projects}).projects


def test_an_alias_is_a_further_name_and_not_another_consumer():
    projects = two(one=["new-one"])
    assert projects["one"].names == ("one", "new-one") and projects["two"].names == ("two",)
    assert projects["one"].consumer == "one@dev1" and set(projects) == {"one", "two"}


@pytest.mark.parametrize("value", ["new-one", [1], [""], ["a b"], ["-x"], {"a": 1}])
def test_a_wrong_alias_is_refused(value):
    with pytest.raises(ManifestError, match="aliases must be"):
        two(one=value)


@pytest.mark.parametrize(
    "aliases", [{"one": ["two"]}, {"one": ["TWO"]}, {"two": ["one"]}, {"one": ["one"]}, {"one": ["n"], "two": ["N"]}]
)
def test_a_name_of_two_projects_is_refused(aliases):
    with pytest.raises(ManifestError, match="already a name of"):
        two(**aliases)


def test_an_edit_of_the_machines_keeps_the_aliases(tmp_path):
    path = tmp_path / "projects.toml"
    path.write_text(TEXT.replace('config = "~/x.json"', 'config = "~/x.json"\naliases = ["new-one"]'), encoding="utf-8")
    assert add_machine(path, "one", "linux-cam3")
    project = load_manifest(path).projects["one"]
    assert project.aliases == ("new-one",) and project.machines[-1] == "linux-cam3"
