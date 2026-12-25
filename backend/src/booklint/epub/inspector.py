"""Inspect OPF metadata, manifest resources, and spine chapters."""

import posixpath

from lxml import etree as xml

from ..epub.snapshot import version_of
from .container import (
    MAX_PARAGRAPHS,
    MAX_SPINE_ITEMS,
    MAX_TOTAL_XML_BYTES,
    MAX_XML_BYTES,
    open_epub,
    parse,
    resolve,
)
from .xhtml import paragraphs


def _build_manifest(package):
    manifest = {}
    for item in package.findall("./{*}manifest/{*}item"):
        key = item.attrib["id"]
        if key in manifest:
            raise ValueError("重复资源 ID")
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
    if not refs or len(refs) > MAX_SPINE_ITEMS:
        raise ValueError("无效的阅读顺序")
    chapters = []
    paragraph_count = 0
    for ref in refs:
        item = manifest[ref.attrib["idref"]]
        path = resolve(opf, item.attrib["href"])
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


def inspect_book(data, *, resources_only=False):
    with open_epub(data) as z:
        names = set(z.namelist())
        remaining = MAX_TOTAL_XML_BYTES

        def read_xml(path):
            nonlocal remaining
            size = z.getinfo(path).file_size
            remaining -= size
            if size > MAX_XML_BYTES or remaining < 0:
                raise ValueError("XML 文档大小超限")
            return parse(z.read(path))

        container = read_xml("META-INF/container.xml")
        opf = container.find(".//{*}rootfile").attrib["full-path"]
        package = read_xml(opf)
        manifest = _build_manifest(package)
        version = version_of(data)

        if resources_only:
            return {
                "version": version,
                "items": _summarize_resources(opf, manifest, names),
            }

        chapters = _read_spine_chapters(read_xml, package, opf, manifest, names)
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
