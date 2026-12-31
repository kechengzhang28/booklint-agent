"""Model contracts exercise a disposable workspace without any provider calls."""

import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from test_epub import sample
from test_workspace import _MemoryRepository

from booklint.storage import FileStore
from booklint.tools.agent import agent_catalog, run_agent_tool
from booklint.tools.revisions import BookContext
from booklint.workspace import BookWorkspace


@pytest.fixture
def book(tmp_path):
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    buf = BytesIO()
    with ZipFile(BytesIO(sample())) as src, ZipFile(buf, "w") as dst:
        for name in src.namelist():
            dst.writestr(
                name,
                src.read(name)
                .replace(b"<script>hidden</script>", b"")
                .replace("<p>风声起</p>".encode(), "<p>风声起风</p>".encode()),
            )
        dst.writestr("O/test.txt", "😀abc abc\r\naaaaaaaa")
    record = space.import_book("tenant", buf.getvalue())
    ctx = BookContext(space, "tenant", record.book_id)
    yield ctx
    assert ctx.load().version == record.current_version
    assert len(space.list_versions("tenant", record.book_id)) == 1


def preview(book, name, *items):
    return run_agent_tool(
        book,
        "preview_" + name,
        dict(expected_version=book.load().version, changes=list(items)),
    )


def test_allowlist(book):
    catalog = agent_catalog()
    assert {spec["name"] for spec in catalog} == {
        "inspect",
        "read",
        "list",
        "search",
        "check",
        "diff",
        "preview_text",
        "preview_source",
        "preview_create",
        "preview_move",
        "preview_delete",
    }
    assert "工作台" not in json.dumps(catalog, ensure_ascii=False)
    for name in ["edit", "commit_edits", "restore", "patches"]:
        assert run_agent_tool(book, name, {})["error"]["code"] == "unknown_tool"
    assert run_agent_tool(book, "inspect", {})["result"]["status"] == "ready"


def test_text_batch(book):
    item = dict(spine_index=1, paragraph=2, original="声", replacement="响")
    repeated = item | dict(original="风")
    error = preview(book, "text", repeated)["error"]
    assert [c["start"] for c in error["candidates"]] == [0, 3]
    assert preview(book, "text", repeated | dict(start=3))["ok"]
    later = item | dict(original="起", replacement="落")
    result = preview(book, "text", item, later)
    assert [c["start"] for c in result["result"]["changes"]] == [1, 2]
    error = preview(book, "text", item, later | dict(original="错"))["error"]
    assert error["change_index"] == 1 and error["code"] == "anchor_not_found"
    error = preview(book, "text", item, item)["error"]
    assert error["code"] == "overlap" and error["conflicts_with"] == 0
    assert (
        preview(book, "text", item | dict(start=0))["error"]["code"]
        == "offset_mismatch"
    )
    assert (
        preview(book, "text", item | dict(approved=True))["error"]["change_index"] == 0
    )


def test_disambiguate_source(book):
    item = dict(path="O/test.txt", line=1, original="abc", replacement="xyz")
    error = preview(book, "source", item)["error"]
    assert error["code"] == "anchor_ambiguous"
    assert [c["column"] for c in error["candidates"]] == [1, 5]
    assert error["candidates"][1]["before"] == "😀abc "
    selected = preview(book, "source", item | dict(column=5))
    assert selected["result"]["changes"][0]["column"] == 5
    unique = preview(book, "source", item | dict(original="abc abc"))
    assert unique["result"]["changes"][0]["column"] == 1
    repeated = preview(book, "source", item | dict(line=2, original="aa"))["error"]
    assert repeated["truncated"] and len(repeated["candidates"]) == 5


def test_file_tools_and_stale_version(book):
    assert preview(book, "move", dict(path="O/style.css", destination="O/new.css"))[
        "ok"
    ]
    assert preview(book, "create", dict(path="O/new.css", content="p{}"))["ok"]
    items = [dict(path="a.txt", content="1"), dict(path="O/style.css", content="2")]
    assert preview(book, "create", *items)["error"]["change_index"] == 1
    assert preview(book, "delete", dict(path="O/test.txt"))["ok"]
    assert not preview(book, "delete", dict(path="mimetype"))["ok"]
    result = run_agent_tool(
        book,
        "preview_delete",
        dict(expected_version="0" * 64, changes=[dict(path="missing")]),
    )
    assert (
        result["error"]["code"] == "stale_version"
        and result["error"]["change_index"] is None
    )


@pytest.mark.parametrize("old,new", [("chapter", "spine_index"), ("match", "original")])
def test_batch_rejects_legacy_fields(book, old, new):
    from pydantic import ValidationError

    from booklint.tools.revisions import Batch

    change = dict(spine_index=1, paragraph=1, start=0, original="风", replacement="雨")
    change[old] = change.pop(new)
    with pytest.raises(ValidationError):
        Batch(expected_version=book.load().version, changes=[change])


def test_source_search_to_preview(book):
    hit = run_agent_tool(
        book, "search", dict(scope="source", path="O/test.txt", query="😀")
    )["result"]["items"][0]
    assert hit["original"] == "😀" and "match" not in hit
    change = {k: hit[k] for k in ("path", "line", "column", "original")}
    assert preview(book, "source", change | dict(replacement="text"))["ok"]
