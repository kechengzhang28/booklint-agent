"""Inspect OPF metadata, manifest resources, and spine chapters."""

import posixpath
from hashlib import sha256

from lxml import etree as xml

from .container import (
    MAX_PARAGRAPHS,
    MAX_SPINE_ITEMS,
    MAX_TOTAL_XML_BYTES,
    MAX_XML_BYTES,
    has_mime,
    open_container,
    open_snapshot,
    parse,
    resolve,
)
from .navigation import navigation
from .snapshot import Snapshot
from .xhtml import paragraphs


def _build_manifest(package):
    manifest = {}
    for item in package.findall("./{*}manifest/{*}item"):
        key = item.attrib["id"]
        if key in manifest:
            raise StructureError("重复资源 ID")
        manifest[key] = item
    return manifest


def _summarize_resources(opf, manifest, names):
    items = []
    for key, item in manifest.items():
        href = item.get("href", "")
        try:
            path = resolve(opf, href)
            status = "present" if path in names else "missing"
        except ValueError:
            path = href
            status = "external_or_invalid"
        items.append(
            {
                "id": key[:256],
                "path": path[:512],
                "media_type": item.get("media-type", "")[:128],
                "status": status,
            }
        )
    return items


def _read_spine_chapters(read_xml, package, opf, manifest, names):
    refs = package.findall("./{*}spine/{*}itemref")
    if len(refs) > MAX_SPINE_ITEMS:
        raise OverflowError("阅读顺序超限")
    if not refs:
        raise StructureError("无效的阅读顺序")
    chapters = []
    paragraph_count = 0
    for ref in refs:
        item = manifest[ref.attrib["idref"]]
        try:
            path = resolve(opf, item.attrib["href"])
        except ValueError as exc:
            raise StructureError("无效的章节路径") from exc
        chapter = {
            "path": path,
            "title": posixpath.basename(path),
            "paragraphs": [],
        }
        chapters.append(chapter)
        if item.get("media-type") != "application/xhtml+xml":
            chapter["reason"] = "unsupported_type"
            chapter["warning"] = "未检查：非 XHTML 资源"
            continue
        try:
            doc = read_xml(path)
            body = doc.find("./{*}body")
            if body is None:
                raise ValueError("缺少 body")
            lines = paragraphs(body)
            paragraph_count += len(lines)
            if paragraph_count > MAX_PARAGRAPHS:
                raise OverflowError()
            chapter["paragraphs"] = lines
            heading = body.find(".//{*}h1")
            chapter["title"] = (
                ("".join(heading.itertext()).strip() if heading is not None else "")
                or doc.findtext("./{*}head/{*}title")
                or chapter["title"]
            )
        except (KeyError, ValueError, xml.XMLSyntaxError):
            chapter["reason"] = (
                "missing_resource" if path not in names else "unreadable_xhtml"
            )
            chapter["warning"] = "读取失败：资源缺失、超限或 XHTML 无效"
    return chapters


def _count_resources(manifest):
    return {
        "total": len(manifest),
        "xhtml": sum(
            i.get("media-type") == "application/xhtml+xml" for i in manifest.values()
        ),
        "css": sum(i.get("media-type") == "text/css" for i in manifest.values()),
        "images": sum(
            i.get("media-type", "").startswith("image/") for i in manifest.values()
        ),
    }


class StructureError(ValueError):
    """Safe archive whose package cannot supply a reading order."""


def inspect_archive(data: bytes, *, tolerant=False):
    with open_container(data) as z:
        return _inspect(z, sha256(data).hexdigest(), tolerant=tolerant)


def inspect_book(
    data: Snapshot, *, resources_only=False, navigation_only=False, tolerant=False
):
    with open_snapshot(data) as z:
        return _inspect(
            z,
            data.version,
            resources_only=resources_only,
            navigation_only=navigation_only,
            tolerant=tolerant,
        )


def _inspect(
    z, version, *, resources_only=False, navigation_only=False, tolerant=False
):
    names = set(z.namelist())
    remaining = MAX_TOTAL_XML_BYTES

    def read_xml(path):
        nonlocal remaining
        size = z.getinfo(path).file_size
        remaining -= size
        if size > MAX_XML_BYTES or remaining < 0:
            raise OverflowError("XML 文档大小超限")
        return parse(z.read(path))

    stage = "mimetype"
    opf = None
    try:
        if not has_mime(z):
            raise StructureError("缺失或无效的 mimetype")
        stage = "container"
        container = read_xml("META-INF/container.xml")
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None:
            raise StructureError("缺少 rootfile")
        opf = rootfile.attrib["full-path"]
        stage = "package"
        package = read_xml(opf)
        manifest = _build_manifest(package)
        if navigation_only:
            return {
                "version": version,
                **navigation(opf, manifest, names, read_xml),
            }
        if resources_only:
            return {
                "version": version,
                "items": _summarize_resources(opf, manifest, names),
            }
        stage = "spine"
        chapters = _read_spine_chapters(read_xml, package, opf, manifest, names)
    except (KeyError, xml.XMLSyntaxError, StructureError) as exc:
        if not tolerant:
            raise StructureError(
                f"无法解析 {stage}，请用 list 的 container 视图检查文件"
            ) from exc
        return {
            "version": version,
            "status": "container_only",
            "stage": stage,
            "title": "待修复 EPUB",
            "opf": opf[:512] if opf else None,
            "entries": len(names),
            "spine": None,
            "paragraphs": None,
            "characters": None,
            "suggested_view": "container",
        }
    return {
        "version": version,
        "title": package.findtext("./{*}metadata/{*}title") or "未命名",
        "chapters": chapters,
        "language": package.findtext("./{*}metadata/{*}language"),
        "author": package.findtext("./{*}metadata/{*}creator"),
        "epub_version": package.get("version"),
        "opf": opf,
        "resources": _count_resources(manifest),
    }
