"""Apply pre-approved patches to an in-memory copy. No filesystem writes."""

import posixpath
import re
from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from unicodedata import normalize
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree as xml

from .epub import inspect_book, open_epub, paragraphs, parse
from .epub.container import MAX_TOTAL_XML_BYTES, MIME, open_container
from .epub.deletion import (
    DeleteConflictError,
    DeletePatch,
    remove_files,
    validate_deletions,
)
from .epub.inspector import StructureError
from .epub.relocate import MovePatch, Reference, Relocation
from .epub.snapshot import Snapshot, version_of
from .epub.source import MAX_SOURCE_BYTES, TEXT_EXTENSIONS


@dataclass(frozen=True)
class Patch:
    version: str
    chapter: int
    paragraph: int
    start: int
    original: str
    replacement: str


@dataclass(frozen=True)
class SourcePatch:
    version: str
    path: str
    line: int
    column: int
    original: str
    replacement: str


@dataclass(frozen=True)
class CreatePatch:
    version: str
    path: str
    content: str


type Change = Patch | SourcePatch | CreatePatch | MovePatch | DeletePatch
MAX_CREATE_CHARS = 65536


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
        dest.writestr(
            "mimetype",
            updates["mimetype"] if "mimetype" in updates else src.read("mimetype"),
            compress_type=ZIP_STORED,
        )
        for info in src.infolist():
            if info.filename != "mimetype":
                content = (
                    updates[info.filename]
                    if info.filename in updates
                    else src.read(info)
                )
                dest.writestr(info, content)
        for path, content in updates.items():
            if path != "mimetype" and path not in src.NameToInfo:
                dest.writestr(path, content, compress_type=ZIP_DEFLATED)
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
    changes: list[Change]
    references: list[Reference] | None = None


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


def _replace_source(raw: bytes, changes: list[SourcePatch]) -> bytes:
    # Search normalizes line endings and skips the BOM. Keep both intact on write.
    text = raw.decode("utf-8")
    cursor = int(text.startswith("\ufeff"))
    if "\0" in text:
        raise ValueError("不支持二进制源码")
    breaks = re.finditer(r"\r\n?|\n", text)
    line = 1
    parts = []
    previous_end = 0
    for patch in changes:
        while line < patch.line:
            sep = next(breaks, None)
            if sep is None:
                raise ValueError("行号越界")
            cursor = sep.end()
            line += 1
        start = cursor + patch.column
        end = start + len(patch.original)
        if (
            patch.line < 1
            or patch.column < 0
            or not patch.original
            or any(c in patch.original + patch.replacement for c in "\r\n\0")
        ):
            raise ValueError("仅支持单行源码替换")
        if start < previous_end:
            raise PatchConflictError("补丁范围重叠")
        if (
            patch.original == patch.replacement
            or text[start:end] != patch.original
            or re.search(r"[\r\n]", text[max(cursor, previous_end) : start])
        ):
            raise ValueError("源码定位或原文不匹配")
        parts.extend((text[previous_end:start], patch.replacement))
        previous_end = end
    parts.append(text[previous_end:])
    result = "".join(parts).encode("utf-8")
    if len(result) > MAX_SOURCE_BYTES or result == raw:
        raise ValueError("源码超限或未改变")
    return result


def _verify_readability(data, result):
    def issues(report):
        return {
            (c["path"], c["reason"])
            for c in report.get("chapters", [])
            if c.get("warning")
        }

    before = inspect_book(data, tolerant=True)
    after = inspect_book(result)
    if before.get("status") != "container_only" and issues(after) - issues(before):
        raise ValueError("修改引入了无法读取的章节")


def _key(path: str):
    return normalize("NFC", path).casefold()


def _reserve(existing, path):
    parts = path.split("/")
    if (
        not 1 <= len(path) <= 512
        or any(part in {"", ".", ".."} or part.endswith((" ", ".")) for part in parts)
        or re.search(r'[\x00-\x1f\x7f\\:*?"<>|#%]', path)
        or (_key(parts[0]) == "meta-inf" and path != "META-INF/container.xml")
    ):
        raise ValueError("不支持的新增文件路径")
    key = _key(path)
    if (
        key in existing
        or any(name.startswith(key + "/") for name in existing)
        or any("/".join(key.split("/")[:i]) in existing for i in range(1, len(parts)))
    ):
        raise PatchConflictError("新增路径与已有文件或目录冲突")
    existing.add(key)


def _create_files(names: set[str], patches: list[CreatePatch]):
    existing = {_key(name) for name in names}
    additions = {}
    for patch in patches:
        path = patch.path
        if path != "mimetype" and not path.lower().endswith(TEXT_EXTENSIONS):
            raise ValueError("仅允许新增文本资源")
        _reserve(existing, path)
        if not 1 <= len(patch.content) <= MAX_CREATE_CHARS or "\0" in patch.content:
            raise ValueError("新增文件内容无效")
        additions[path] = patch.content.encode("utf-8")
    return additions


def _validate_content(path, updated):
    if path == "mimetype":
        if updated != MIME:
            raise ValueError("无效的 mimetype")
    elif (
        not path.lower().endswith((".txt", ".css"))
        and parse(updated).getroottree().docinfo.encoding.upper() != "UTF-8"
    ):
        raise ValueError("只支持 UTF-8 XML")


def _source_batch(data, changes: list[SourcePatch | CreatePatch]) -> Revision:
    patches = sorted(
        (p for p in changes if isinstance(p, SourcePatch)),
        key=lambda p: (p.path, p.line, p.column),
    )
    creates = sorted(
        (p for p in changes if isinstance(p, CreatePatch)), key=lambda p: p.path
    )
    ordered = creates + patches
    version = version_of(data)
    if any(p.version != version for p in ordered):
        raise ValueError("版本不匹配")
    updates = {}
    budget = MAX_TOTAL_XML_BYTES
    with open_container(data) as src:
        names = set(src.namelist())
        additions = _create_files(names, creates)
        if (
            "mimetype" not in (names | additions.keys())
            or {"META-INF/signatures.xml", "META-INF/encryption.xml"} & names
        ):
            raise ValueError("缺少 mimetype 或书籍包含签名、加密声明")
        for path, group in groupby(patches, key=lambda p: p.path):
            if path not in names or (
                path != "mimetype" and not path.lower().endswith(TEXT_EXTENSIONS)
            ):
                raise ValueError("仅允许已有文本资源")
            size = src.getinfo(path).file_size
            budget -= size
            if size > MAX_SOURCE_BYTES or budget < 0:
                raise ValueError("源码大小超限")
            updates[path] = _replace_source(src.read(path), list(group))
        contents = updates | additions
        for path, content in contents.items():
            _validate_content(path, content)
        result = (
            data.revised(updates, additions=additions)
            if isinstance(data, Snapshot)
            else _rewrite_epub(src, contents)
        )
    _verify_readability(data, result)
    with open_container(result) as archive:
        if any(archive.read(path) != content for path, content in contents.items()):
            raise ValueError("源码回读不一致")
    return Revision(result, sorted(contents), ordered)


def _plan_moves(names, patches, version):
    if {"META-INF/signatures.xml", "META-INF/encryption.xml"} & names:
        raise ValueError("不修改签名或加密书籍")
    existing = {_key(name) for name in names}
    moves = {}
    for p in patches:
        if p.version != version or p.path not in names or p.path.endswith("/"):
            raise ValueError("移动来源或版本无效")
        if p.path in moves:
            raise PatchConflictError("重复移动同一文件")
        if any(
            _key(path.split("/")[0]) in {"meta-inf", "mimetype"}
            for path in (p.path, p.destination)
        ):
            raise ValueError("不允许移动保留文件")
        if (
            posixpath.splitext(p.path)[1].lower()
            != posixpath.splitext(p.destination)[1].lower()
        ):
            raise ValueError("不允许修改扩展名")
        _reserve(existing, p.destination)
        moves[p.path] = p.destination
    return Relocation(moves)


def _move_batch(data, patches):
    before = inspect_book(data)
    with open_epub(data) as src:
        plan = _plan_moves(set(src.namelist()), patches, version_of(data))
        try:
            updates = plan.scan(src)
        except (ValueError, OverflowError) as exc:
            raise StructureError(
                "无法安全更新引用，请检查 XML、CSS、路径和引用基准"
            ) from exc
        if isinstance(data, Snapshot):
            result = data.revised(updates).moved(plan.moves)
        else:
            output = BytesIO()
            with ZipFile(output, "w") as dest:
                dest.comment = src.comment
                for info in src.infolist():
                    name = info.filename
                    contents = updates[name] if name in updates else src.read(info)
                    dest.writestr(
                        plan.moves.get(name, name),
                        contents,
                        compress_type=info.compress_type,
                    )
            result = output.getvalue()
    after = inspect_book(result)
    for a, c in zip(before["chapters"], after["chapters"], strict=True):
        if (
            plan.moves.get(a["path"], a["path"]) != c["path"]
            or a["paragraphs"] != c["paragraphs"]
            or a.get("reason") != c.get("reason")
        ):
            raise ValueError("移动改变了阅读顺序或正文")
    paths = sorted(set(updates) | plan.moves.keys() | set(plan.moves.values()))
    return Revision(result, paths, patches, plan.references)


def _delete_batch(data, patches, deletes):
    edits = [p for p in patches if isinstance(p, SourcePatch)]
    if len(edits) + len(deletes) != len(patches):
        raise StructureError("删除只允许与明确的源码替换同批执行")
    before, targets = validate_deletions(data, deletes)
    if any(p.path in targets for p in edits):
        raise DeleteConflictError("同一文件不能同时修改和删除")
    staged = _source_batch(data, edits) if edits else Revision(data, [], [])
    result = remove_files(staged.data, before, targets)
    return Revision(
        result, sorted(targets.union(staged.paths)), [*staged.changes, *deletes]
    )


def apply_batch(data: bytes | Snapshot, patches: list[Change]) -> Revision:
    """All offsets in a batch refer to the same immutable base."""
    if not 1 <= len(patches) <= MAX_BATCH:
        raise ValueError("补丁数量超限")
    deletes = [p for p in patches if isinstance(p, DeletePatch)]
    if deletes:
        return _delete_batch(data, patches, deletes)
    moves = [p for p in patches if isinstance(p, MovePatch)]
    if moves:
        if len(moves) != len(patches):
            raise ValueError("移动操作需单独提交")
        return _move_batch(data, moves)
    sources = [p for p in patches if isinstance(p, (SourcePatch, CreatePatch))]
    if sources:
        if len(sources) != len(patches):
            raise ValueError("源码与正文补丁必须分批")
        return _source_batch(data, sources)
    return _paragraph_batch(data, patches)


def _paragraph_batch(data, patches):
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
