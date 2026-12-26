"""Shared exceptions, limits, and safe source-reading helpers for tools."""

from ..epub.container import open_container
from ..epub.snapshot import version_of

TEXT_EXTENSIONS = (
    ".xhtml",
    ".html",
    ".htm",
    ".opf",
    ".ncx",
    ".xml",
    ".css",
    ".svg",
    ".txt",
)
MAX_SOURCE_BYTES = 8 * 1024**2


class ToolError(ValueError):
    """Expected read failures safe to report to callers."""


def decode_source_lines(raw: bytes) -> list[str]:
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ToolError("仅支持 UTF-8 或带 BOM 的 UTF-16 源码") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def read_source_lines(data: bytes, path: str) -> tuple[str, list[str]]:
    if path != "mimetype" and not path.lower().endswith(TEXT_EXTENSIONS):
        raise ToolError("仅支持书内文本资源")
    with open_container(data) as z:
        if path not in z.namelist():
            raise ToolError("书内未找到该路径，请核对 list 返回值")
        if z.getinfo(path).file_size > MAX_SOURCE_BYTES:
            raise ToolError("资源超过 8 MiB")
        raw = z.read(path)
    return version_of(data), decode_source_lines(raw)
