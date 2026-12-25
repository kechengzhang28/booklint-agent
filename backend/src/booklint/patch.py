"""Apply pre-approved patches to an in-memory copy. No filesystem writes."""

from dataclasses import dataclass
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from lxml import etree as xml

from .epub import inspect_book, open_epub, paragraphs, parse
from .epub.snapshot import Snapshot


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


def _rewrite_epub(src: ZipFile, updates: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as dest:
        dest.comment = src.comment
        dest.writestr("mimetype", src.read("mimetype"), compress_type=ZIP_STORED)
        for info in src.infolist():
            if info.filename != "mimetype":
                content = (
                    updates[info.filename]
                    if info.filename in updates
                    else src.read(info)
                )
                dest.writestr(info, content)
    return output.getvalue()


def _validate_target(before: dict, patch: Patch) -> tuple[list[dict], dict, str, int]:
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


class PatchConflictError(ValueError):
    """An edit intersects another range on the same base."""


@dataclass(frozen=True)
class Revision:
    data: bytes | Snapshot
    paths: list[str]
    changes: list[Patch]


def _edit(
    runs: list[list[tuple[xml._Element, str]]],
    chapter: dict,
    patch: Patch,
    line: str,
    end: int,
):
    start = patch.start
    replacement = patch.replacement
    if len(replacement) != len(patch.original):
        start, end, replacement = _trim_matching_edges(line, start, end, replacement)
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
    chapter["paragraphs"][patch.paragraph - 1] = line[:start] + replacement + line[end:]


MAX_BATCH = 100


def apply_batch(data: bytes | Snapshot, patches: list[Patch]) -> Revision:
    """Evaluate disjoint ranges right to left so all offsets refer to the base."""
    if not 1 <= len(patches) <= MAX_BATCH:
        raise ValueError("补丁数量超限")
    before = inspect_book(data)
    ordered = sorted(patches, key=lambda p: (p.chapter, p.paragraph, p.start))
    roots: dict[str, xml._Element] = {}
    runs_by_path: dict[str, list[list[tuple[xml._Element, str]]]] = {}
    previous = None
    with open_epub(data) as src:
        if {"META-INF/signatures.xml", "META-INF/encryption.xml"}.intersection(
            src.namelist()
        ):
            raise ValueError("不修改签名或加密书籍")
        for patch in reversed(ordered):
            if (
                previous
                and (patch.chapter, patch.paragraph)
                == (previous.chapter, previous.paragraph)
                and patch.start + len(patch.original) > previous.start
            ):
                raise PatchConflictError("补丁范围重叠")
            previous = patch
            _, chapter, line, end = _validate_target(before, patch)
            path = chapter["path"]
            if path not in roots:
                roots[path] = parse(src.read(path))
                if roots[path].getroottree().docinfo.encoding.upper() != "UTF-8":
                    raise ValueError("只支持 UTF-8 章节")
                runs_by_path[path] = []
                paragraphs(roots[path].find("./{*}body"), runs_by_path[path])
            _edit(runs_by_path[path], chapter, patch, line, end)
        updates = {
            path: xml.tostring(
                root.getroottree(), encoding="UTF-8", xml_declaration=True
            )
            for path, root in roots.items()
        }
        result = (
            data.revised(updates)
            if isinstance(data, Snapshot)
            else _rewrite_epub(src, updates)
        )
    after = inspect_book(result)
    for old, new in zip(before["chapters"], after["chapters"], strict=True):
        if old["paragraphs"] != new["paragraphs"] or new.get("warning"):
            raise ValueError("回读差异超出授权范围")
    return Revision(result, sorted(updates), ordered)


def apply_patch(data: bytes, patch: Patch) -> bytes:
    return apply_batch(data, [patch]).data
