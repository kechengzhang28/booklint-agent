"""Validate removal against the retained files of one candidate version."""

from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urlsplit
from zipfile import ZipFile

from .container import open_epub, parse, resolve
from .inspector import StructureError, inspect_book
from .relocate import Relocation
from .snapshot import Snapshot, version_of


@dataclass(frozen=True)
class DeletePatch:
    version: str
    path: str


class DeleteConflictError(ValueError):
    """A retained file still needs the target, or two changes conflict."""


def _protected(archive, book):
    protected = {book["opf"], *(ch["path"] for ch in book["chapters"])}
    package = parse(archive.read(book["opf"]))
    for item in package.findall("./{*}manifest/{*}item"):
        if (
            "nav" in item.get("properties", "").split()
            or item.get("media-type") == "application/x-dtbncx+xml"
        ):
            protected.add(resolve(book["opf"], item.attrib["href"]))
    return protected


def validate_deletions(data, patches):
    version = version_of(data)
    before = inspect_book(data)
    targets = set()
    with open_epub(data) as archive:
        names = set(archive.namelist())
        if {"META-INF/signatures.xml", "META-INF/encryption.xml"} & names:
            raise StructureError("不删除签名或加密书籍的文件")
        protected = _protected(archive, before)
        for patch in patches:
            path = patch.path
            if patch.version != version or path not in names or path.endswith("/"):
                raise StructureError("删除来源或版本无效")
            if path in targets:
                raise DeleteConflictError("同一文件不能重复删除")
            if (
                path.split("/")[0].casefold() in {"mimetype", "meta-inf"}
                or path in protected
                or path.lower().endswith(".opf")
            ):
                raise StructureError(
                    f"禁止删除保留文件、包文档、导航或阅读顺序中的章节：{path}"
                )
            targets.add(path)
    return before, targets


def _omit(data, targets):
    if isinstance(data, Snapshot):
        return data.without(targets)
    output = BytesIO()
    with open_epub(data) as src, ZipFile(output, "w") as dst:
        dst.comment = src.comment
        for info in src.infolist():
            if info.filename not in targets:
                dst.writestr(info, src.read(info))
    return output.getvalue()


def _document_types(archive, opf):
    # A manifest may declare XHTML, SVG or CSS without a conventional suffix.
    types = {opf: "xml"}
    package = parse(archive.read(opf))
    for item in package.findall("./{*}manifest/{*}item"):
        href = item.attrib["href"]
        url = urlsplit(href)
        if url.scheme or url.netloc:
            continue
        path = resolve(opf, href)
        media = item.get("media-type", "").lower()
        if media == "text/css":
            types[path] = "css"
        elif media.endswith("+xml") or media in {
            "text/html",
            "application/xml",
            "text/xml",
        }:
            types[path] = "xml"
    return types


def remove_files(data, before, targets):
    result = _omit(data, targets)

    def check(source, target):
        if target in targets:
            raise DeleteConflictError(f"不能删除 {target}，{source[:512]} 仍引用该文件")

    # Only incoming edges from retained documents can become dangling links.
    with open_epub(result) as archive:
        try:
            Relocation({}, check_target=check).scan(
                archive, types=_document_types(archive, before["opf"])
            )
        except DeleteConflictError:
            raise
        except (ValueError, OverflowError) as exc:
            raise StructureError(
                "无法完整核对保留文件的引用，已拒绝删除。请检查 XML、CSS、脚本和引用基准"
            ) from exc
    after = inspect_book(result)
    if before["opf"] != after["opf"] or before["chapters"] != after["chapters"]:
        raise StructureError("删除批次不能改变包路径、阅读顺序或正文")
    return result
