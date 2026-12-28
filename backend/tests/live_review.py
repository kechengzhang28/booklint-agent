"""Explicit live exercise using only a generated book in a disposable repository."""

import asyncio
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fixtures.epub_factory import Case, make_book
from fixtures.mixed_damage import Fault, damage
from test_workspace import _MemoryRepository

from booklint.agent.models import create_model, load_settings
from booklint.agent.review import review_book
from booklint.storage import FileStore
from booklint.tools.revisions import BookContext
from booklint.workspace import BookWorkspace


def contents(data):
    with ZipFile(BytesIO(data)) as archive:
        return {p: archive.read(p) for p in archive.namelist()}


def exercise(root):
    clean = make_book(
        Case("fog", "雾中小站", [["雾从河上升起。"], ["末班车抵达了小站。"]], "", 0, [])
    )
    fault = Fault("nav", "EPUB/nav.xhtml", b"chapter-2.xhtml", b"lost.xhtml")
    original = damage(clean, (fault,))
    space = BookWorkspace(FileStore(root), _MemoryRepository())
    record = space.import_book("demo", original)
    book = BookContext(space, "demo", record.book_id)
    settings = load_settings(Path("config"))
    spec = settings.resolve().main
    outcome = asyncio.run(
        review_book(
            book,
            spec,
            create_model(spec),
            "检查这本书的目录跳转，修复失效链接。不得改动其他内容。",
            mode="repair",
            instructions=settings.instructions,
        )
    )
    print(outcome.model_dump_json(indent=2))
    if not outcome.version or contents(
        space.download_bytes("demo", book.load())
    ) != contents(clean):
        raise RuntimeError("修复结果与完好样书不一致")
    if space.download_bytes("demo", book.load(record.original_version)) != original:
        raise RuntimeError("原书变化")
    print("OK: original intact, working revision matches all pristine entries")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        exercise(Path(directory))
