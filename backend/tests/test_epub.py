from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from booklint.app import app
from booklint.epub import MIME, inspect_book
from booklint.patch import Patch, apply_patch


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
    r = TestClient(app).post("/api/epub/inspect", content=sample())
    assert r.status_code == 200
    assert [c["paragraphs"] for c in r.json()["chapters"]] == [
        ["风声起", "风声起"],
        ["尾声"],
    ]


def test_missing():
    assert inspect_book(sample(True))["chapters"][1]["warning"]


def test_invalid():
    assert (
        TestClient(app).post("/api/epub/inspect", content=b"broken").status_code == 422
    )


def test_patch():
    data = sample()
    version = inspect_book(data)["version"]
    out = apply_patch(data, Patch(version, 1, 1, 2, "起", "落"))
    assert inspect_book(out)["chapters"][0]["paragraphs"] == ["风声落", "风声起"]
    with ZipFile(BytesIO(data)) as src, ZipFile(BytesIO(out)) as dst:
        assert dst.testzip() is None
        assert dst.namelist()[0] == "mimetype"
        assert "<em>声</em>" in dst.read("O/a 1.xhtml").decode()
        for path in src.namelist():
            if path != "O/a 1.xhtml":
                assert src.read(path) == dst.read(path)


@pytest.mark.parametrize("old", ["风声", "错", ""])
def test_refuse(old):
    data = sample()
    with pytest.raises(ValueError):
        apply_patch(data, Patch(inspect_book(data)["version"], 1, 1, 0, old, "云"))
    with pytest.raises(ValueError):
        apply_patch(data, Patch("stale", 1, 1, 0, "风", "云"))
