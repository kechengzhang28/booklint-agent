"""Safe ZIP container opening, path resolution, and XML parsing limits."""

import posixpath
import stat
from contextlib import contextmanager
from io import BytesIO
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as xml

from .snapshot import Snapshot

LIMIT = 64 * 1024**2
MAX_ZIP_ENTRIES = 10000
MAX_UNCOMPRESSED_BYTES = 256 * 1024**2
MAX_XML_BYTES = 8 * 1024**2
MAX_TOTAL_XML_BYTES = 32 * 1024**2
MAX_SPINE_ITEMS = 5000
MAX_PARAGRAPHS = 150000
MIME = b"application/epub+zip"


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


@contextmanager
def open_container(data):
    if isinstance(data, Snapshot):
        if (
            len(data.files) > MAX_ZIP_ENTRIES
            or sum(e.size for e in data.files.values()) > MAX_UNCOMPRESSED_BYTES
        ):
            raise ValueError("解压后大小或文件数量超限")
        with data.open() as archive:
            yield archive
        return
    if len(data) > LIMIT:
        raise ValueError("文件超过 64 MiB")
    with ZipFile(BytesIO(data)) as z:
        entries = z.infolist()
        names = set(z.namelist())
        if (
            len(entries) > MAX_ZIP_ENTRIES
            or sum(i.file_size for i in entries) > MAX_UNCOMPRESSED_BYTES
        ):
            raise ValueError("解压后大小或文件数量超限")
        if len(names) != len(entries) or any(
            stat.S_ISLNK(i.external_attr >> 16)
            or i.orig_filename != i.filename
            or ":" in i.filename.split("/")[0]
            or any(
                part in {"", ".", ".."}
                for part in i.filename.removesuffix("/").split("/")
            )
            or i.flag_bits & 1
            or i.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            or "\\" in i.filename
            for i in entries
        ):
            raise ValueError("存在重复、加密或不安全的条目")
        if not (
            "META-INF/container.xml" in names
            or any(n.lower().endswith(".opf") for n in names)
            or has_mime(z)
        ):
            raise ValueError("无法识别 EPUB 容器")
        yield z


def has_mime(archive):
    return (
        "mimetype" in archive.namelist()
        and archive.getinfo("mimetype").file_size == len(MIME)
        and archive.read("mimetype") == MIME
    )


@contextmanager
def open_epub(data):
    with open_container(data) as archive:
        if not has_mime(archive):
            raise ValueError("无效的 EPUB 类型")
        yield archive
