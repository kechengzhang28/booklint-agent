from io import BytesIO
from zipfile import ZipFile

import pytest
from fixtures.epub_factory import CASES, Case, make_book
from snapshot_fixture import snapshot

from booklint.epub import inspect_book
from booklint.patch import Patch, apply_batch
from booklint.tools import run_tool
from booklint.tools.search import SearchArgs


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.slug)
def test_samples(case: Case):
    data = make_book(case)
    assert data == make_book(case)
    data = snapshot(data)
    book = inspect_book(data)
    assert book["title"] == case.title
    assert len(book["chapters"]) == len(case.chapters)
    args = SearchArgs(query=case.query)
    result = run_tool(data, "search", args)["result"]
    assert result["total"] == case.hits
    assert result["skipped"] == int(case.missing)
    assert result["truncated"] == (case.slug == "07-limit")
    if case.slug == "07-limit":
        assert result["next_offset"] == 20
        last = run_tool(data, "search", SearchArgs(query=case.query, offset=4980))[
            "result"
        ]
        assert last["next_offset"] is None and len(last["items"]) == 20
        assert "5000" in last["items"][-1]["context"]
    patches = [
        Patch(
            book["version"],
            hit["spine_index"],
            hit["paragraph"],
            hit["start"],
            case.query,
            case.replacement or "，",
        )
        for index, hit in enumerate(result["items"], 1)
        if index in case.selected or case.missing
    ]
    if case.missing:
        with pytest.raises(ValueError, match="未完整解析"):
            apply_batch(data, patches)
    elif patches:
        revised = apply_batch(data, patches)
        remaining = run_tool(revised.snapshot, "search", args)["result"]
        assert remaining["total"] == case.hits - len(case.selected)
        if case.slug == "05-context":
            assert remaining["items"][0]["paragraph"] == 3
        if case.slug == "04-inline":
            with ZipFile(BytesIO(revised.snapshot.pack())) as archive:
                assert (
                    "<em>借风，</em>明日"
                    in archive.read("EPUB/chapter-1.xhtml").decode()
                )
