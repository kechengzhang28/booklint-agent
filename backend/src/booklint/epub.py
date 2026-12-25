"""Read EPUB containers without extracting or rendering untrusted markup."""

import posixpath
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as xml

LIMIT = 64 * 1024**2
MIME = b"application/epub+zip"
BLOCKS = {
    "p",
    "div",
    "li",
    "blockquote",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "td",
    "th",
    "figcaption",
    "dt",
    "dd",
    "section",
    "article",
    "body",
}


def parse(data):
    root = xml.fromstring(
        data, xml.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    )
    if (
        root.getroottree().docinfo.internalDTD
        and root.getroottree().docinfo.internalDTD.entities()
    ):
        raise ValueError("不支持自定义 XML 实体")
    return root


def resolve(base, href):
    url = urlsplit(href)
    path = unquote(url.path, errors="strict")
    name = posixpath.normpath(posixpath.join(posixpath.dirname(base), path))
    if (
        url.scheme
        or url.netloc
        or name.startswith(("/", "../"))
        or "\\" in name
        or not path
    ):
        raise ValueError("无效的资源路径")
    return name


def paragraphs(body, runs=None):
    # Flush on block boundaries while keeping adjacent inline runs together.
    parts = []

    def walk(el):
        tag = xml.QName(el).localname
        if tag in {"script", "style", "template"}:
            return
        boundary = tag in BLOCKS or tag == "br"
        if boundary and parts:
            yield parts.copy()
            parts.clear()
        if el.text:
            parts.append((el, "text"))
        for child in el:
            if isinstance(child.tag, str):
                yield from walk(child)
            if child.tail:
                parts.append((child, "tail"))
        if boundary and parts:
            yield parts.copy()
            parts.clear()

    lines = []
    for group in walk(body):
        text = "".join(getattr(node, attr) for node, attr in group)
        if text.strip():
            lines.append(text)
            if runs is not None:
                runs.append(group)
    return lines


@contextmanager
def open_epub(data):
    if len(data) > LIMIT:
        raise ValueError("文件超过 64 MiB")
    with ZipFile(BytesIO(data)) as z:
        entries = z.infolist()
        names = set(z.namelist())
        if len(entries) > 10000 or sum(i.file_size for i in entries) > 256 * 1024**2:
            raise ValueError("解压后大小或文件数量超限")
        if len(names) != len(entries) or any(
            i.flag_bits & 1
            or i.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            or i.filename.startswith("/")
            or ".." in i.filename.split("/")
            or "\\" in i.filename
            for i in entries
        ):
            raise ValueError("存在重复、加密或不安全的条目")
        if z.read("mimetype") != MIME:
            raise ValueError("无效的 EPUB 类型")
        yield z


def inspect_book(data, *, resources_only=False):
    with open_epub(data) as z:
        names = set(z.namelist())
        remaining = 32 * 1024**2

        def read(path):
            nonlocal remaining
            size = z.getinfo(path).file_size
            remaining -= size
            if size > 8 * 1024**2 or remaining < 0:
                raise ValueError("XML 文档大小超限")
            return parse(z.read(path))

        container = read("META-INF/container.xml")
        opf = container.find(".//{*}rootfile").attrib["full-path"]
        package = read(opf)
        manifest = {}
        for item in package.findall("./{*}manifest/{*}item"):
            key = item.attrib["id"]
            if key in manifest:
                raise ValueError("重复资源 ID")
            manifest[key] = item
        if resources_only:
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
            return {"version": sha256(data).hexdigest(), "items": items}
        chapters = []
        count = 0
        refs = package.findall("./{*}spine/{*}itemref")
        if not refs or len(refs) > 5000:
            raise ValueError("无效的阅读顺序")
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
                doc = read(path)
                body = doc.find("./{*}body")
                if body is None:
                    raise ValueError("缺少 body")
                lines = paragraphs(body)
                count += len(lines)
                if count > 150000:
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
        return {
            "version": sha256(data).hexdigest(),
            "title": package.findtext("./{*}metadata/{*}title") or "未命名",
            "chapters": chapters,
            "language": package.findtext("./{*}metadata/{*}language"),
            "author": package.findtext("./{*}metadata/{*}creator"),
            "epub_version": package.get("version"),
            "opf": opf,
            "resources": {
                "total": len(manifest),
                "xhtml": sum(
                    i.get("media-type") == "application/xhtml+xml"
                    for i in manifest.values()
                ),
                "css": sum(
                    i.get("media-type") == "text/css" for i in manifest.values()
                ),
                "images": sum(
                    i.get("media-type", "").startswith("image/")
                    for i in manifest.values()
                ),
            },
        }
