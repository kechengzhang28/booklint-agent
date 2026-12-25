"""Apply one pre-approved patch to an in-memory copy. No filesystem writes."""

from dataclasses import dataclass
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from lxml import etree as xml

from .epub import inspect_book, paragraphs, parse


@dataclass(frozen=True)
class Patch:
    version: str
    chapter: int
    paragraph: int
    start: int
    original: str
    replacement: str


@dataclass(frozen=True)
class TextChange:
    node: xml._Element
    attr: str
    text: str
    left: int
    right: int
    replacement_offset: int


def _trim_matching_edges(
    line: str, start: int, end: int, replacement: str
) -> tuple[int, int, str]:
    # Preserve formatting when only a suffix or prefix changes across nodes.
    while replacement and start < end and line[start] == replacement[0]:
        replacement = replacement[1:]
        start += 1
    while replacement and start < end and line[end - 1] == replacement[-1]:
        replacement = replacement[:-1]
        end -= 1
    return start, end, replacement


def _collect_changes(
    paragraph_runs: list[tuple[xml._Element, str]],
    start: int,
    end: int,
    replacement: str,
) -> list[TextChange]:
    offset = 0
    changes: list[TextChange] = []
    for node, attr in paragraph_runs:
        text = getattr(node, attr)
        left, right = max(start, offset), min(end, offset + len(text))
        if left < right or (start == end and offset < start <= offset + len(text)):
            changes.append(
                TextChange(
                    node=node,
                    attr=attr,
                    text=text,
                    left=left - offset,
                    right=right - offset,
                    replacement_offset=left - start,
                )
            )
        offset += len(text)
    if not changes or (
        len(changes) > 1 and replacement and len(replacement) != end - start
    ):
        raise ValueError("跨标签修改需复核")
    return changes


def _rewrite_epub(src: ZipFile, target_path: str, updated_xml: bytes) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as dest:
        dest.comment = src.comment
        dest.writestr("mimetype", src.read("mimetype"), compress_type=ZIP_STORED)
        for info in src.infolist():
            if info.filename != "mimetype":
                content = (
                    updated_xml if info.filename == target_path else src.read(info)
                )
                dest.writestr(info, content)
    return output.getvalue()


def _validate_target(data: bytes, patch: Patch) -> tuple[list[dict], dict, str, int]:
    before = inspect_book(data)
    chapters = before["chapters"]
    if before["version"] != patch.version or not 1 <= patch.chapter <= len(chapters):
        raise ValueError("版本或章节不匹配")
    chapter = chapters[patch.chapter - 1]
    path = chapter["path"]
    if sum(c["path"] == path for c in chapters) != 1 or any(
        c.get("warning") for c in chapters
    ):
        raise ValueError("章节缺失、重复引用或未完整解析")
    if not 1 <= patch.paragraph <= len(chapter["paragraphs"]):
        raise ValueError("段落不存在")
    line = chapter["paragraphs"][patch.paragraph - 1]
    start = patch.start
    end = start + len(patch.original)
    if start < 0 or not patch.original or line[start:end] != patch.original:
        raise ValueError("原文不匹配")
    if patch.replacement == patch.original:
        raise ValueError("修改前后相同")
    return chapters, chapter, line, end


def apply_patch(data: bytes, patch: Patch) -> bytes:
    """Chapter and paragraph are 1-based. Start is a zero-based Unicode offset."""
    chapters, chapter, line, end = _validate_target(data, patch)
    path = chapter["path"]
    start = patch.start
    replacement = patch.replacement
    if len(replacement) != len(patch.original):
        start, end, replacement = _trim_matching_edges(line, start, end, replacement)

    with ZipFile(BytesIO(data)) as src:
        if (
            "META-INF/signatures.xml" in src.namelist()
            or "META-INF/encryption.xml" in src.namelist()
        ):
            raise ValueError("不修改签名或加密书籍")
        root = parse(src.read(path))
        tree = root.getroottree()
        if tree.docinfo.encoding.upper() != "UTF-8":
            raise ValueError("只支持 UTF-8 章节")
        runs: list[list[tuple[xml._Element, str]]] = []
        paragraphs(root.find("./{*}body"), runs)
        changes = _collect_changes(runs[patch.paragraph - 1], start, end, replacement)
        for change in changes:
            chunk = (
                replacement
                if len(changes) == 1
                else replacement[
                    change.replacement_offset : change.replacement_offset
                    + change.right
                    - change.left
                ]
            )
            setattr(
                change.node,
                change.attr,
                change.text[: change.left] + chunk + change.text[change.right :],
            )
        updated = xml.tostring(tree, encoding="UTF-8", xml_declaration=True)
        result = _rewrite_epub(src, path, updated)

    chapter["paragraphs"][patch.paragraph - 1] = line[:start] + replacement + line[end:]
    after = inspect_book(result)
    for old, new in zip(chapters, after["chapters"], strict=True):
        if old["paragraphs"] != new["paragraphs"] or new.get("warning"):
            raise ValueError("回读差异超出授权范围")
    return result
