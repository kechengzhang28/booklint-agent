"""Exercise relative references against both the original and final file trees."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from snapshot_fixture import snapshot
from test_epub import sample

from booklint.epub.container import parse
from booklint.epub.relocate import MovePatch
from booklint.patch import CreatePatch, PatchConflictError, apply_batch


def fixture(extra=None):
    files = {
        "O/b.xhtml": b"""<html><head><style>p{background:url(pic.png)}</style></head><body>
    <p id="end">pic.png</p><a href="#end">local</a><a href="a%201.xhtml?print=yes&amp;x=2#title">chapter</a>
    <a href="https://example.org/pic.png">web</a><img src="pic.png" style="background:url('pic.png')"/></body></html>""",
        "O/style.css": b"""@import "base.css"; /* url(pic.png) */ p{background:url(pic.png)} h1{content:"pic.png"}""",
        "O/base.css": b"p{color:gray}",
        "O/pic.png": b"binary",
        "O/toc.ncx": b'<ncx><content src="b.xhtml#end"/></ncx>',
        "O/icon.svg": b'<svg xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="pic.png"/></svg>',
        "O/audio.smil": b'<smil><text src="b.xhtml#end"/></smil>',
    }
    files.update(extra or {})
    out = BytesIO()
    with ZipFile(BytesIO(sample())) as src, ZipFile(out, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, files.pop(name, src.read(name)))
        for path, data in files.items():
            dst.writestr(path, data)
    return snapshot(out.getvalue())


def move(data, *pairs):
    return apply_batch(data, [MovePatch(data.version, a, b) for a, b in pairs])


def test_moving_both_ends_and_package():
    result = move(
        fixture(),
        ("O/pic.png", "Images/图.png"),
        ("O/style.css", "style.css"),
        ("O/b.xhtml", "O/text/end.xhtml"),
        ("O/book.opf", "package.opf"),
    )
    with ZipFile(BytesIO(result.snapshot.pack())) as z:
        assert z.read("Images/图.png") == b"binary"
        assert b'full-path="package.opf"' in z.read("META-INF/container.xml")
        assert b'href="O/text/end.xhtml"' in z.read("package.opf")
        assert b'href="O/a%201.xhtml"' in z.read("package.opf")
        for path in ("O/toc.ncx", "O/audio.smil"):
            assert b"text/end.xhtml#end" in z.read(path)
        assert b"../Images/%E5%9B%BE.png" in z.read("O/icon.svg")
        root = parse(z.read("O/text/end.xhtml"))
        assert root.find(".//p").text == "pic.png"
        assert [a.get("href") for a in root.iter("a")] == [
            "#end",
            "../a%201.xhtml?print=yes&x=2#title",
            "https://example.org/pic.png",
        ]
        image = "../../Images/%E5%9B%BE.png"
        assert root.find(".//img").get("src") == image
        assert image in root.find(".//img").get("style")
        assert image in root.find(".//style").text
        css = z.read("style.css").decode()
        assert '@import "O/base.css"' in css and 'url("Images/%E5%9B%BE.png")' in css
        assert "/* url(pic.png) */" in css and 'content:"pic.png"' in css


@pytest.mark.parametrize(
    ("source", "target", "error"),
    [
        ("O/b.xhtml", "../end.xhtml", ValueError),
        ("O/b.xhtml", "/end.xhtml", ValueError),
        ("O/b.xhtml", "META-INF/end.xhtml", ValueError),
        ("O/b.xhtml", "O/end.css", ValueError),
        ("O/b.xhtml", "O/A 1.xhtml", PatchConflictError),
        ("O/b.xhtml", "O/b.xhtml", PatchConflictError),
        ("O/b.xhtml", "O/pic.png/b.xhtml", PatchConflictError),
        ("absent.xml", "new.xml", ValueError),
        ("mimetype", "other", ValueError),
        ("META-INF/container.xml", "container.xml", ValueError),
    ],
)
def test_reject_invalid_move(source, target, error):
    with pytest.raises(error):
        move(fixture(), (source, target))


@pytest.mark.parametrize(
    "extra",
    [
        {"META-INF/encryption.xml": b"<a/>"},
        {"META-INF/signatures.xml": b"<a/>"},
        {"O/other.xhtml": b'<html xml:base="extra/"/>'},
        {"O/other.xhtml": b"<bad"},
    ],
)
def test_refuse_unsafe_scan(extra):
    with pytest.raises(ValueError):
        move(fixture(extra), ("O/b.xhtml", "end.xhtml"))


def test_batch_conflicts():
    data = fixture()
    with pytest.raises(PatchConflictError):
        move(data, ("O/b.xhtml", "end.xhtml"), ("O/a 1.xhtml", "END.xhtml"))
    with pytest.raises(PatchConflictError):
        move(data, ("O/b.xhtml", "end.xhtml"), ("O/b.xhtml", "other.xhtml"))
    with pytest.raises(ValueError):
        apply_batch(
            data,
            [
                MovePatch(data.version, "O/b.xhtml", "end.xhtml"),
                CreatePatch(data.version, "other.css", "p{}"),
            ],
        )
