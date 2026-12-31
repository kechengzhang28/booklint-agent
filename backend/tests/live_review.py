"""Explicit live exercise using only a generated book in a disposable repository."""

import asyncio
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from fixtures.epub_factory import Case, make_book
from fixtures.mixed_damage import Fault, damage

from booklint.agent.models import load_settings
from booklint.scheduler.runtime import Scheduler
from booklint.storage import FileStore, PostgresBookRepository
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
    repo = PostgresBookRepository(os.environ["TEST_DATABASE_URL"])
    repo.init_schema()
    tenant = uuid4().hex
    space = BookWorkspace(FileStore(root), repo)
    record = space.import_book(tenant, original)
    settings = load_settings(Path("config"))
    scheduler = Scheduler(space, tenant, settings)
    store = scheduler.store
    session = store.create("live review")
    store.submit(
        session,
        [record.book_id],
        "检查这本书的目录跳转，修复失效链接。不得改动其他内容。",
        "repair",
        settings.default_model,
    )
    asyncio.run(scheduler.execute(store.claim()))
    book = BookContext(space, tenant, record.book_id)
    if contents(space.download_bytes(tenant, book.load())) != contents(clean):
        raise RuntimeError("修复结果与完好样书不一致")
    if space.download_bytes(tenant, book.load(record.original_version)) != original:
        raise RuntimeError("原书变化")
    print("OK: original intact, working revision matches all pristine entries")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        exercise(Path(directory))
