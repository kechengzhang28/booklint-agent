from functools import partial
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from snapshot_fixture import snapshot

from booklint.app import app
from booklint.epub import MIME, inspect_book
from booklint.patch import Patch, apply_batch
from booklint.tools import TOOLS, ToolError, run_tool


def sample(broken=False):
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("mimetype", MIME)
        z.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="O/book.opf"/></rootfiles></container>',
        )
        z.writestr(
            "O/book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf"><metadata><title>样书</title></metadata><manifest><item id="b" href="b.xhtml" media-type="application/xhtml+xml"/><item id="a" href="a%201.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>',
        )
        z.writestr(
            "O/a 1.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>风<em>声</em>起</p><script>hidden</script><p>风声起</p></body></html>',
        )
        if not broken:
            z.writestr("O/b.xhtml", "<html><body><p>尾声</p></body></html>")
        z.writestr("O/style.css", "p{color:green}")
    return buf.getvalue()


def test_inspect():
    assert [c["paragraphs"] for c in inspect_book(snapshot(sample()))["chapters"]] == [
        ["风声起", "风声起"],
        ["尾声"],
    ]


def test_missing():
    assert inspect_book(snapshot(sample(True)))["chapters"][1]["warning"]


def test_invalid():
    assert (
        TestClient(app).post("/api/epub/validate", content=b"broken").status_code == 422
    )


def test_patch():
    data = snapshot(sample())
    version = inspect_book(data)["version"]
    out = apply_batch(data, [Patch(version, 1, 1, 2, "起", "落")]).snapshot
    assert inspect_book(out)["chapters"][0]["paragraphs"] == ["风声落", "风声起"]
    with ZipFile(BytesIO(data.pack())) as src, ZipFile(BytesIO(out.pack())) as dst:
        assert dst.testzip() is None
        assert dst.namelist()[0] == "mimetype"
        assert "<em>声</em>" in dst.read("O/a 1.xhtml").decode()
        for path in src.namelist():
            if path != "O/a 1.xhtml":
                assert src.read(path) == dst.read(path)


@pytest.mark.parametrize("old", ["风声", "错", ""])
def test_refuse(old):
    data = snapshot(sample())
    with pytest.raises(ValueError):
        apply_batch(data, [Patch(inspect_book(data)["version"], 1, 1, 0, old, "云")])
    with pytest.raises(ValueError):
        apply_batch(data, [Patch("stale", 1, 1, 0, "风", "云")])


def valid_sample():
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("mimetype", MIME)
        z.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr(
            "book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:e07b203b-45ee-40fb-b5f4-22496700aaaa</dc:identifier><dc:title>风声</dc:title><dc:language>zh</dc:language><meta property="dcterms:modified">2025-01-01T00:00:00Z</meta></metadata><manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest><spine><itemref idref="a"/></spine></package>',
        )
        z.writestr(
            "a.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="zh" xml:lang="zh"><head><title>风声</title></head><body><nav epub:type="toc"><ol><li><a href="#one">第一章</a></li></ol></nav><p id="one">风<em>声，</em>，起。</p></body></html>',
        )
    return buf.getvalue()


def test_cross_node():
    data = snapshot(valid_sample())
    v = inspect_book(data)["version"]
    out = apply_batch(data, [Patch(v, 1, 2, 0, "风声", "雨点")]).snapshot
    with ZipFile(BytesIO(out.pack())) as z:
        assert "雨<em>点，</em>，起。" in z.read("a.xhtml").decode()


def test_review(monkeypatch):
    data = snapshot(valid_sample())
    from fastapi import HTTPException

    from booklint.validation import validated

    revised = apply_batch(
        data, [Patch(inspect_book(data)["version"], 1, 2, 2, "，，", "，")]
    ).snapshot
    results = iter(
        [
            [],
            [],
            [],
            [{"level": "WARNING", "code": "X", "message": "new", "locations": []}],
        ]
    )
    monkeypatch.setattr("booklint.validation.check", lambda _: next(results))
    response = validated(data.pack(), working_copy=revised.pack())
    assert (
        inspect_book(snapshot(response.body))["chapters"][0]["paragraphs"][1]
        == "风声，起。"
    )
    with pytest.raises(HTTPException) as error:
        validated(data.pack(), working_copy=revised.pack())
    assert error.value.status_code == 422


def call_tool(name, **args):
    model, _ = TOOLS[name]
    return run_tool(snapshot(sample(True)), name, model.model_validate(args))["result"]


def test_inspect_tool():
    result = call_tool("inspect")
    assert result["spine"] == {"total": 2, "readable": 1, "failed": 1, "skipped": 0}
    assert result["exceptions"][0]["spine_index"] == 2
    assert result["paragraphs"] == 2 and result["characters"] == 6
    assert "chapters" not in result
    with pytest.raises(ValidationError):
        call_tool("inspect", path="test")


def test_list_views():
    call = partial(call_tool, "list")
    first = call(limit=1)
    assert first["items"][0]["path"] == "O/a 1.xhtml"
    assert first["next_offset"] == 1
    last = call(offset=1)
    assert last["next_offset"] is None
    errors = call(view="exceptions")
    assert errors["items"] == last["items"]
    assert errors["items"][0]["spine_index"] == 2
    resources = call(view="resources")
    assert resources["version"] == first["version"]
    assert [r["status"] for r in resources["items"]] == ["missing", "present"]
    assert call(offset=10)["items"] == []
    for invalid in [
        {"view": "files"},
        {"limit": 51},
        {"offset": -1},
        {"limit": True},
        {"path": "other"},
    ]:
        with pytest.raises((ToolError, ValidationError)):
            call(**invalid)


def test_read_views():
    call = partial(call_tool, "read")
    first = call(spine_index=1, max_chars=2)
    assert first["items"] == [{"number": 1, "column": 0, "text": "风声"}]
    rest = call(spine_index=1, **first["next"])
    assert [i["text"] for i in rest["items"]] == ["起", "风声起"]
    assert rest["next"] is None
    source = call(path=first["path"])
    assert source["version"] == first["version"]
    assert "<em>声</em>" in source["items"][0]["text"]
    assert call(path="O/style.css")["items"][0]["text"] == "p{color:green}"
    assert call(spine_index=1, start=2, limit=1)["items"][0]["number"] == 2
    for bad in [
        {},
        {"spine_index": 2},
        {"spine_index": 0},
        {"spine_index": 1, "path": "O/style.css"},
        {"path": "../app.py"},
        {"path": "/etc/passwd.xml"},
        {"spine_index": 1, "column": 99},
        {"path": "O/style.css", "max_chars": 12001},
    ]:
        with pytest.raises((ToolError, ValidationError)):
            call(**bad)


def test_search_content_and_source():
    first = call_tool("search", query="风声", limit=1)
    assert first["total"] == 2
    assert first["skipped"] == 1
    assert first["truncated"] is False
    assert first["next_offset"] == 1
    hit = first["items"][0]
    assert hit == {
        "spine_index": 1,
        "path": "O/a 1.xhtml",
        "paragraph": 1,
        "start": 0,
        "end": 2,
        "original": "风声",
        "context": "风声起",
    }

    # Verify content hit is reproducible with read.
    reproduced = call_tool(
        "read",
        spine_index=hit["spine_index"],
        start=hit["paragraph"],
        column=hit["start"],
        max_chars=len(hit["original"]),
        limit=1,
    )
    assert reproduced["items"][0]["text"] == hit["original"]

    second = call_tool("search", query="风声", offset=1, limit=1)
    assert second["next_offset"] is None
    assert second["items"][0]["paragraph"] == 2

    # Source search finds markup and CSS, and reproduces via read.
    source_hit = call_tool("search", query="color:green", scope="source")
    assert source_hit["total"] == 1
    assert source_hit["items"][0]["path"] == "O/style.css"
    reproduced_src = call_tool(
        "read",
        path=source_hit["items"][0]["path"],
        start=source_hit["items"][0]["line"],
        column=source_hit["items"][0]["column"],
        max_chars=len("color:green"),
        limit=1,
    )
    assert reproduced_src["items"][0]["text"] == "color:green"

    # Empty result and invalid parameter combinations.
    empty = call_tool("search", query="不存在")
    assert empty["total"] == 0 and empty["items"] == [] and empty["next_offset"] is None
    for bad in [
        {"query": ""},
        {"query": "风", "scope": "content", "path": "O/style.css"},
        {"query": "风", "scope": "source", "spine_index": 1},
        {"query": "风", "spine_index": 2},
        {"query": "风", "spine_index": 99},
        {"query": "风", "scope": "source", "path": "../app.py"},
        {"query": "风", "limit": 51},
    ]:
        with pytest.raises((ToolError, ValidationError)):
            call_tool("search", **bad)


def test_check_tool(monkeypatch):
    from fastapi import HTTPException

    fake_issues = [
        {
            "code": "W1",
            "level": "WARNING",
            "message": "warn",
            "locations": [{"path": "O/a 1.xhtml", "line": 3, "column": 1}],
        },
        {
            "code": "F1",
            "level": "FATAL",
            "message": "fatal",
            "locations": [{"path": "O/b.xhtml", "line": 1, "column": 1}],
        },
        {
            "code": "E1",
            "level": "ERROR",
            "message": "error",
            "locations": [{"path": "O/a 1.xhtml", "line": 1, "column": 2}],
        },
    ]
    monkeypatch.setattr("booklint.validation.check", lambda _: fake_issues)

    call_check = partial(call_tool, "check")
    first = call_check(limit=2)
    assert first["status"] == "issues_found"
    assert first["summary"] == {"total": 3, "fatal": 1, "error": 1, "warning": 1}
    assert [i["code"] for i in first["items"]] == ["F1", "E1"]
    assert first["next_offset"] == 2

    only_a = call_check(path="O/a 1.xhtml")
    assert [i["code"] for i in only_a["items"]] == ["E1", "W1"]
    assert only_a["filtered_total"] == 2

    only_warn = call_check(severity="warning")
    assert [i["code"] for i in only_warn["items"]] == ["W1"]

    for bad in [{"severity": "info"}, {"limit": 51}, {"offset": -1}]:
        with pytest.raises((ToolError, ValidationError)):
            call_check(**bad)

    monkeypatch.setattr("booklint.validation.check", lambda _: [])
    clean = call_check()
    assert clean["status"] == "ok" and clean["summary"]["total"] == 0

    def fail_unavailable(_):
        raise HTTPException(503, "未配置 EPUBCheck")

    monkeypatch.setattr("booklint.validation.check", fail_unavailable)
    with pytest.raises(HTTPException) as error:
        call_check()
    assert error.value.status_code == 503


def test_batch_rejects_incomplete_chapter():
    data = snapshot(sample(True))
    with pytest.raises(ValueError, match="未完整解析"):
        apply_batch(data, [Patch(inspect_book(data)["version"], 1, 1, 2, "起", "落")])


def test_mixed_cross_node_batch():

    data = snapshot(valid_sample())
    version = inspect_book(data)["version"]
    changes = [
        Patch(version, 1, 2, 0, "风声", "雨点"),
        Patch(version, 1, 2, 2, "，，", "，"),
    ]
    result = apply_batch(data, changes)
    assert inspect_book(result.snapshot)["chapters"][0]["paragraphs"][1] == "雨点，起。"
    assert result.paths == ["a.xhtml"]
    with pytest.raises(ValueError):
        apply_batch(data, [Patch("stale", 1, 2, 0, "风声", "雨点"), changes[1]])
