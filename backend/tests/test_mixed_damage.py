"""Pairwise and all-at-once repair with known corrections, without Docker or a model."""

from io import BytesIO
from itertools import combinations
from pathlib import Path
from zipfile import ZipFile

import pytest
from fixtures.mixed_damage import CHAPTER_ERRORS, CONTAINER_ERRORS, damage
from snapshot_fixture import snapshot

from booklint.patch import CreatePatch, SourcePatch, apply_batch
from booklint.tools.catalog import ListArgs, list_entries
from booklint.tools.inspect import InspectArgs, inspect
from booklint.tools.search import SearchArgs, search

ORIGINAL = (
    Path(__file__).resolve().parents[2]
    / "cases"
    / "synthetic"
    / "001-lighthouse"
    / "original.epub"
)
FAULTS = CONTAINER_ERRORS + CHAPTER_ERRORS


def cases():
    for first, second in combinations(FAULTS, 2):
        yield pytest.param((first, second), id=f"{first.label}-{second.label}")
    yield pytest.param(FAULTS, id="all-ten")


def assert_diagnosis(data, info, labels):
    for label, stage in (
        ("mime", "mimetype"),
        ("rootfile", "package"),
        ("spine", "spine"),
    ):
        if label in labels:
            assert info["status"] == "container_only" and info["stage"] == stage
            return
    failed = len(labels & {"chapter-path", "xhtml"})
    assert info["status"] == ("partial" if failed else "ready")
    assert info["spine"]["failed"] == failed
    issues = list_entries(data, ListArgs(view="navigation_issues"))
    assert issues["total"] == len(labels & {"anchor", "nav-file"})


@pytest.mark.parametrize("faults", tuple(cases()))
def test_combined_repair(faults):
    clean = ORIGINAL.read_bytes()
    data = snapshot(damage(clean, faults))
    info = inspect(data, InspectArgs())
    assert_diagnosis(data, info, {f.label for f in faults})
    version = info["version"]
    patches = []
    for fault in faults:
        path = fault.path
        if fault.damaged is None:
            patches.append(CreatePatch(version, path, "application/epub+zip"))
            continue
        correct = fault.correct
        query = fault.damaged.decode()
        matches = search(data, SearchArgs(scope="source", path=path, query=query))
        assert matches["total"] == 1 and matches["version"] == version
        hit = matches["items"][0]
        patches.append(
            SourcePatch(
                version, path, hit["line"], hit["column"], query, correct.decode()
            )
        )
    result = apply_batch(data, patches)
    assert set(result.paths) == {f.path for f in faults}
    assert inspect(result.snapshot, InspectArgs())["status"] == "ready"
    assert (
        list_entries(result.snapshot, ListArgs(view="navigation_issues"))["total"] == 0
    )
    with (
        ZipFile(BytesIO(result.snapshot.pack())) as fixed,
        ZipFile(BytesIO(clean)) as reference,
    ):
        assert fixed.namelist() == reference.namelist()
        assert all(
            fixed.read(name) == reference.read(name) for name in reference.namelist()
        )
