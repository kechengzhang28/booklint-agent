"""Read-only list tool: paginated spine, resources, and exception views."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..epub import inspect_book
from ..epub.container import open_container
from ..epub.snapshot import version_of


class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal[
        "container",
        "spine",
        "resources",
        "navigation",
        "navigation_issues",
        "exceptions",
    ] = Field(
        default="spine",
        description="ZIP 条目、阅读顺序、OPF 资源、导航目标或未读取条目",
    )
    offset: int = Field(default=0, ge=0, description="跳过的条目数，从 0 开始")
    limit: int = Field(default=20, ge=1, le=50, description="单页条目上限")


def list_entries(data: bytes, args: ListArgs):
    """分页查找章节、文件或导航问题。包结构损坏时用 container，正文用 read。"""
    if args.view == "container":
        with open_container(data) as archive:
            names = archive.namelist()
            end = args.offset + args.limit
            items = []
            for path in names[args.offset : end]:
                info = archive.getinfo(path)
                items.append(
                    dict(
                        path=path[:512],
                        path_truncated=len(path) > 512,
                        size_bytes=info.file_size,
                        compression="stored" if info.compress_type == 0 else "deflate",
                    )
                )
            return dict(
                version=version_of(data),
                view=args.view,
                offset=args.offset,
                total=len(names),
                items=items,
                next_offset=end if end < len(names) else None,
            )
    book = inspect_book(
        data,
        resources_only=args.view == "resources",
        navigation_only=args.view in {"navigation", "navigation_issues"},
    )
    if args.view == "navigation_issues":
        items = [i for i in book["items"] if i["status"] not in {"present", "external"}]
    elif args.view in {"resources", "navigation"}:
        items = book["items"]
    else:
        items = []
        for index, ch in enumerate(book["chapters"], 1):
            reason = ch.get("reason")
            if args.view == "exceptions" and not reason:
                continue
            items.append(
                {
                    "spine_index": index,
                    "title": ch["title"][:128],
                    "path": ch["path"][:512],
                    "paragraphs": None if reason else len(ch["paragraphs"]),
                    "reason": reason,
                }
            )
    end = args.offset + args.limit
    return {
        **({"summary": book["summary"]} if "summary" in book else {}),
        "version": book["version"],
        "view": args.view,
        "offset": args.offset,
        "total": len(items),
        "items": items[args.offset : end],
        "next_offset": end if end < len(items) else None,
    }
