"""Deletion removes only explicit entries, never cascades to linked resources."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from snapshot_fixture import snapshot
from test_epub import sample

from booklint.epub.deletion import DeleteConflictError, DeletePatch
from booklint.patch import CreatePatch, SourcePatch, apply_batch


def fixture(extra=None, manifest=""):
    files = {
        "O/a 1.xhtml": b"<html><body><p>Hello</p></body></html>",
        "O/old.png": b"shared",
        "O/keep.png": b"shared",
        "O/empty/": b"",
    }
    files.update(extra or {})
    output = BytesIO()
    with ZipFile(BytesIO(sample())) as src, ZipFile(output, "w") as dest:
        for name in src.namelist():
            content = files.pop(name, src.read(name))
            if name == "O/book.opf":
                content = content.replace(
                    b"</manifest>", manifest.encode() + b"</manifest>"
                )
            dest.writestr(name, content)
        for name, content in files.items():
            dest.writestr(name, content)
    return snapshot(output.getvalue())


def remove(data, *paths):
    return apply_batch(data, [DeletePatch(data.version, path) for path in paths])


@pytest.mark.parametrize(
    "path",
    [
        "mimetype",
        "META-INF/container.xml",
        "O/book.opf",
        "O/a 1.xhtml",
        "O/b.xhtml",
        "O/empty/",
        "../old.png",
        "not-there.png",
    ],
)
def test_reject_protected_or_missing(path):
    with pytest.raises(ValueError):
        remove(fixture(), path)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("O/style.css", 'p{background:url("old.png?size=3#i")}'),
        ("O/style.css", '@import "old.png";'),
        ("O/sub/page.xhtml", '<html><body><img src="../%6Fld.png"/></body></html>'),
        ("O/page.xhtml", '<html><body style="background:url(old.png)"/></html>'),
        ("O/toc.ncx", '<ncx><content src="old.png"/></ncx>'),
        (
            "O/icon.svg",
            '<svg xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="old.png"/></svg>',
        ),
        ("O/audio.smil", '<smil><text src="old.png"/></smil>'),
    ],
)
def test_retained_reference_blocks_deletion(name, content):
    with pytest.raises(DeleteConflictError) as exc:
        remove(fixture({name: content}), "O/old.png")
    assert name in str(exc.value) and "O/old.png" in str(exc.value)


def test_omit_together_without_cascade():
    data = fixture(
        {
            "O/style.css": "p{background:url(old.png)}",
            "O/keep.css": "/*url(old.png)*/ p{background:url(https://a.example/old.png)}",
        }
    )
    result = remove(data, "O/style.css", "O/old.png")
    assert result.paths == ["O/old.png", "O/style.css"]
    with (
        ZipFile(BytesIO(result.snapshot.pack())) as z,
        ZipFile(BytesIO(data.pack())) as old,
    ):
        assert set(z.namelist()) == set(old.namelist()) - set(result.paths)
        assert all(z.read(n) == old.read(n) for n in z.namelist())


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("O/page.xhtml", "<html><script>run()</script></html>"),
        ("O/page.xhtml", "<broken"),
        ("O/page.xhtml", '<html><img srcset="old.png"/></html>'),
        ("O/page.xhtml", '<html xml:base="sub/"/>'),
        ("META-INF/encryption.xml", "<e/>"),
        ("META-INF/signatures.xml", "<s/>"),
    ],
)
def test_incomplete_scan_rejects_deletion(path, content):
    with pytest.raises(ValueError):
        remove(fixture({path: content}), "O/old.png")


def test_delete_conflicts():
    data = fixture()
    version = data.version
    delete = DeletePatch(version, "O/style.css")
    with pytest.raises(DeleteConflictError):
        apply_batch(data, [delete, delete])
    with pytest.raises(DeleteConflictError):
        apply_batch(data, [delete, SourcePatch(version, "O/style.css", 1, 0, "p", "a")])
    with pytest.raises(ValueError):
        apply_batch(data, [delete, CreatePatch(version, "new.css", "p{}")])
    with pytest.raises(ValueError):
        apply_batch(
            data, [delete, SourcePatch(version, "O/a 1.xhtml", 1, 15, "Hello", "Bye")]
        )


def test_navigation_cannot_be_deleted_with_manifest_edit():
    item = '<item id="nav" properties="nav" href="nav.xhtml" media-type="application/xhtml+xml"/>'
    data = fixture({"O/nav.xhtml": "<html/>"}, item)
    version = data.version
    with ZipFile(BytesIO(data.pack())) as z:
        column = z.read("O/book.opf").decode().index(item)
    with pytest.raises(ValueError):
        apply_batch(
            data,
            [
                DeletePatch(version, "O/nav.xhtml"),
                SourcePatch(version, "O/book.opf", 1, column, item, ""),
            ],
        )


@pytest.mark.parametrize(
    ("media", "content"),
    [
        ("text/css", "p{background:url(old.png)}"),
        ("application/xhtml+xml", '<html><img src="old.png"/></html>'),
    ],
)
def test_extensionless_reference(media, content):
    item = f'<item id="extra" href="extra" media-type="{media}"/>'
    data = fixture({"O/extra": content}, item)
    with pytest.raises(DeleteConflictError, match="O/extra"):
        remove(data, "O/old.png")
