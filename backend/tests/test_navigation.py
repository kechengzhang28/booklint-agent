"""Navigation diagnostics share ZIP and XML budgets with the inspector."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from snapshot_fixture import snapshot
from test_epub import sample

from booklint.tools.catalog import ListArgs, list_entries


def book(doc=None, *, ncx=False, chapter=None):
    path = "O/toc.ncx" if ncx else "O/Nav/toc.xhtml"
    attrs = (
        'media-type="application/x-dtbncx+xml"' if ncx else 'properties="nav scripted"'
    )
    item = f'<item id="nav" href="{path[2:]}" {attrs}/>'
    buf = BytesIO()
    with ZipFile(BytesIO(sample())) as src, ZipFile(buf, "w") as dest:
        for name in src.namelist():
            data = src.read(name)
            if name == "O/book.opf":
                data = data.replace(b"</manifest>", item.encode() + b"</manifest>")
            if name == "O/a 1.xhtml" and chapter:
                data = chapter.encode()
            dest.writestr(name, data)
        if doc is not None:
            dest.writestr(path, doc)
    return buf.getvalue()


def nav(data, **args):
    return list_entries(snapshot(data), ListArgs(view="navigation", **args))


def test_navigation_paths_ids_and_pagination():
    doc = """<html><body><a href="ignore.xhtml"/><nav id="top">
<a href="#top"/>
<a href="../a%201.xhtml#%E7%AB%A0"/>
<a href="../a%201.xhtml#absent"/>
<a href="../a%201.xhtml#double"/>
<a href="../missing.xhtml"/>
<a href="https://example.org/book"/>
<a href="../../../escape.xhtml"/>
<a href=""/>
</nav></body></html>"""
    data = book(
        doc,
        chapter='<html><body xml:id="章"><p id="double"/><p id="double"/></body></html>',
    )
    report = nav(data)
    assert [item["status"] for item in report["items"]] == [
        "present",
        "present",
        "missing_anchor",
        "duplicate_anchor",
        "missing_file",
        "external",
        "invalid_href",
        "invalid_href",
    ]
    issues = list_entries(snapshot(data), ListArgs(view="navigation_issues", limit=1))
    assert issues["total"] == 5 and issues["summary"] == report["summary"]
    assert issues["items"][0] == report["items"][2]
    result = nav(data, offset=1, limit=1)
    assert result["total"] == 8 and result["next_offset"] == 2
    assert result["summary"] == report["summary"]
    hit = result["items"][0]
    assert hit["line"] == 3 and hit["path"] == "O/Nav/toc.xhtml"
    assert hit["target"] == "O/a 1.xhtml" and hit["fragment"] == "章"


def test_ncx():
    data = book(
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap><navPoint><content src="b.xhtml"/><navPoint><content src="b.xhtml#missing"/></navPoint></navPoint></navMap></ncx>',
        ncx=True,
    )
    assert nav(data)["summary"] == {"present": 1, "missing_anchor": 1}


@pytest.mark.parametrize(
    ("doc", "status"),
    [
        (None, "missing_navigation"),
        ("<bad", "unreadable_navigation"),
        ("<html/>", "empty_navigation"),
        ('<nav><a href="../a%201.xhtml#anchor"/></nav>', "unreadable_target"),
        ('<nav xml:base="other/"><a href="a.xhtml"/></nav>', "unsupported_base"),
    ],
)
def test_incomplete_document(doc, status):
    assert nav(book(doc, chapter="<bad"))["summary"] == {status: 1}


def test_no_navigation():
    assert nav(sample())["summary"] == {"no_navigation": 1}


def test_limits(monkeypatch):
    monkeypatch.setattr("booklint.epub.navigation.MAX_NAV_ITEMS", 1)
    with pytest.raises(OverflowError):
        nav(book('<nav><a href="#a"/><a href="#b"/></nav>'))
