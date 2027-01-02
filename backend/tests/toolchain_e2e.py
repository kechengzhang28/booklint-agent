"""Explicit Docker E2E suite. Run with uv run --project backend pytest backend/tests/toolchain_e2e.py."""

import json
import os
import secrets
import subprocess
import threading
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4
from zipfile import ZipFile

import httpx2
import pytest
from fixtures.epub_factory import CASES, make_book
from fixtures.mixed_damage import CHAPTER_ERRORS, CONTAINER_ERRORS, damage
from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "cases" / "synthetic" / "001-lighthouse"
INPUT = CASE / "samples" / "input" / "input.epub"
E2E_IMAGE_ENV = "BOOKLINT_E2E_IMAGE"
WORKER_CALL_TIMEOUT_SECONDS = 600
WORKER_STOP_TIMEOUT_SECONDS = 15
WORKER_KILL_TIMEOUT_SECONDS = 5
WORKER_SCRIPT = (Path(__file__).with_name("fixtures") / "workspace_call.py").read_text(
    encoding="utf8"
)


class WorkerResponse(TypedDict, total=False):
    result: Any
    error: str
    detail: str


class WorkspaceWorker:
    """Reuse one docker exec Python process and DB pool per isolated Compose stack."""

    def __init__(
        self,
        command_factory: Callable[[], list[str]],
        *,
        cwd: Path,
        env,
        timeout: float = WORKER_CALL_TIMEOUT_SECONDS,
    ):
        self._command_factory = command_factory
        self._cwd = cwd
        self._env = env
        self._timeout = timeout
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_process(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                self._command_factory(),
                cwd=self._cwd,
                env=self._env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf8",
                bufsize=1,
            )
        return self._proc

    def call(self, key: str, name: str, params: dict[str, Any]) -> WorkerResponse:
        proc = self._ensure_process()
        assert proc.stdin is not None and proc.stdout is not None
        timed_out = threading.Event()
        lock = threading.Lock()
        pending = True

        def on_timeout() -> None:
            # Ensure a late callback cannot terminate the shared worker after this call returns.
            with lock:
                if not pending:
                    return
                timed_out.set()
                with suppress(OSError):
                    proc.terminate()

        watchdog = threading.Timer(self._timeout, on_timeout)
        watchdog.daemon = True
        watchdog.start()
        try:
            proc.stdin.write(json.dumps([key, name, params]) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        finally:
            with lock:
                pending = False
            watchdog.cancel()
        if timed_out.is_set():
            self.close()
            raise TimeoutError(
                f"workspace worker timed out after {self._timeout}s calling {name}"
            )
        if not line:
            stderr = proc.stderr.read() if proc.stderr is not None else ""
            code = proc.poll()
            self.close()
            raise RuntimeError(f"workspace worker exited ({code}): {stderr.strip()}")
        return json.loads(line)

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        if proc.stdin is not None:
            with suppress(OSError):
                proc.stdin.close()
        try:
            proc.wait(timeout=WORKER_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=WORKER_KILL_TIMEOUT_SECONDS)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def prebuilt_image() -> str | None:
    return os.environ.get(E2E_IMAGE_ENV, "").strip() or None


def write_image_override(directory: Path, image: str) -> Path:
    override_file = directory / "image.override.yaml"
    quoted = json.dumps(image)
    override_file.write_text(
        f"services:\n  migrate:\n    image: {quoted}\n  app:\n    image: {quoted}\n",
        encoding="utf8",
    )
    return override_file


def verify_prebuilt_image(image: str) -> None:
    # Fail fast instead of falling back to a registry pull when the image tag is wrong.
    subprocess.run(
        ["docker", "image", "inspect", image],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )


def ensure_images(compose: Callable) -> None:
    # CI prebuilds and loads the shared image once via Buildx; local runs build on demand.
    if prebuilt_image() is None:
        compose("build", "app", "migrate")


@contextmanager
def isolated_stack(tmp_path_factory, *, external=False):
    # Never inherit the developer's project, credentials, host port or data volumes.
    compose_dir = tmp_path_factory.mktemp("compose")
    env_file = compose_dir / "empty.env"
    env_file.touch()
    image = prebuilt_image()
    override_file = None
    if image is not None:
        verify_prebuilt_image(image)
        override_file = write_image_override(compose_dir, image)
    manifest = "compose.yaml"
    project = "booklint-e2e-" + uuid4().hex[:12]

    def compose_prefix() -> list[str]:
        files = ["-f", str(ROOT / manifest)]
        if override_file is not None:
            files.extend(["-f", str(override_file)])
        return [
            "docker",
            "compose",
            "--env-file",
            str(env_file),
            *files,
            "-p",
            project,
        ]

    env = {
        **os.environ,
        "BOOKLINT_PORT": "0",
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "BOOKLINT_DB_PASSWORD": secrets.token_hex(24),
    }
    worker = WorkspaceWorker(
        lambda: [
            *compose_prefix(),
            "exec",
            "-T",
            "app",
            "python",
            "-u",
            "-c",
            WORKER_SCRIPT,
        ],
        cwd=ROOT,
        env=env,
    )

    def compose(*args, capture=False, binary=False, payload=None):
        if args and args[0] in {"stop", "down"}:
            # Close the worker before stopping app or tearing down the stack so no DB sessions linger.
            worker.close()
        return subprocess.run(
            [*compose_prefix(), *args],
            cwd=ROOT,
            env=env,
            check=True,
            text=not binary,
            input=payload,
            capture_output=capture,
            timeout=600,
        ).stdout

    compose.internal = worker.call
    try:
        if external:
            # Only the fixture owns the server. Run the application stack without a db service.
            compose("up", "-d", "--wait", "db")
            host = project + "-db-1"
            password = secrets.token_hex(24)
            compose(
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                payload=f"CREATE ROLE external_app LOGIN PASSWORD '{password}';",
            )
            env.update(
                BOOKLINT_DB_USER="external_app",
                DATABASE_URL=f"postgresql://external_app:{password}@{host}/booklint",
                MIGRATE_DATABASE_URL=f"postgresql://postgres:{env['POSTGRES_PASSWORD']}@{host}/booklint",
            )
            manifest = "compose.external.yaml"
        yield compose
    finally:
        worker.close()
        manifest = "compose.yaml"
        if override_file is not None:
            # Preserve the shared prebuilt image for subsequent stacks such as storage_e2e.py.
            compose("down", "--volumes")
        else:
            compose("down", "--volumes", "--rmi", "local")


@dataclass(frozen=True)
class Stack:
    address: str
    compose: Callable

    def book(self, key):
        return Stack(self.address + "/" + key, self.compose)


def start_stack(compose):
    # Fail fast instead of silently triggering a cold Compose build when a prebuilt image is set.
    build_flag = "--no-build" if prebuilt_image() else "--build"
    compose("up", build_flag, "-d", "--wait", "--wait-timeout", "120")
    address = compose("port", "app", "8000", capture=True).strip()
    assert address.startswith("127.0.0.1:")
    return Stack(f"http://{address}/api/books", compose)


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    with isolated_stack(tmp_path_factory) as compose:
        yield start_stack(compose)


def request(url, body=None, *, status=200, book_version=None):
    raw = isinstance(body, bytes)
    payload = body if raw or body is None else json.dumps(body).encode()
    # Read the complete response before closing the connection. urllib sends
    # Connection: close, which can reset large transfers across Docker Desktop.
    response = httpx2.request(
        "GET" if body is None else "POST",
        url,
        content=payload,
        headers={"Content-Type": "application/epub+zip" if raw else "application/json"},
        timeout=150,
        trust_env=False,
    )
    assert response.status_code == status, (
        url,
        response.status_code,
        response.content[:512],
    )
    if response.headers.get("content-type", "").startswith("application/epub+zip"):
        data = response.content
        if book_version:
            assert response.headers["X-Book-Version"] == book_version
            assert response.headers["X-EPUB-SHA256"] == sha256(data).hexdigest()
        return data
    return response.json()


def tool(url, name, **params):
    if name == "diff":
        return request(url.address + "/compare", params)
    if name == "inspect" and not params:
        return request(url.address)
    return internal(url, name, params)


def commit(url, batch, expected=None):
    return internal(url, "commit", batch, expected)


def internal(url, name, params, expected=None):
    answer = url.compose.internal(url.address.rsplit("/", 1)[1], name, params)
    if expected == "invalid":
        assert answer.get("error") in {
            "ValueError",
            "ToolError",
            "StructureError",
            "XMLSyntaxError",
        }, answer
    else:
        assert answer.get("error") == expected, answer
    return answer if expected else answer["result"]


def locate(url, answers):
    changes = []
    for expected in answers["changes"]:
        result = tool(url, "search", query=expected["original"])
        assert result["version"] == answers["expected_version"]
        (hit,) = [
            item
            for item in result["items"]
            if (item["spine_index"], item["paragraph"], item["start"])
            == (expected["spine_index"], expected["paragraph"], expected["start"])
        ]
        page = tool(
            url, "read", spine_index=hit["spine_index"], start=hit["paragraph"], limit=1
        )
        assert page["version"] == result["version"]
        assert (
            page["items"][0]["text"][hit["start"] : hit["end"]] == expected["original"]
        )
        changes.append(
            {key: hit[key] for key in ("spine_index", "paragraph", "start", "original")}
            | {"replacement": expected["replacement"]}
        )
    return dict(expected_version=answers["expected_version"], changes=changes)


def assert_diff(url, base, target):
    for view, count in [("resource", 5), ("paragraph", 14), ("patch", 15), ("all", 19)]:
        rows = []
        while True:
            page = tool(
                url,
                "diff",
                base=base,
                target=target,
                view=view,
                offset=len(rows),
                limit=10,
            )
            assert page["total"] == count
            rows.extend(page["items"])
            if page["next_offset"] is None:
                break
            assert page["items"] and page["next_offset"] == len(rows) < count
        assert len(rows) == count
        assert {row["path"] for row in rows} == {
            f"EPUB/ch{i}.xhtml" for i in range(1, 6)
        }


def assert_export(data):
    # The title page and package identify the input edition. Only story chapters should change.
    with (
        ZipFile(BytesIO(data)) as output,
        ZipFile(CASE / "original.epub") as clean,
        ZipFile(INPUT) as source,
    ):
        assert output.testzip() is None
        assert set(output.namelist()) == set(source.namelist())
        for path in source.namelist():
            if path.startswith("EPUB/ch"):
                actual = etree.fromstring(output.read(path))
                expected = etree.fromstring(clean.read(path))
                assert etree.tostring(actual, method="c14n") == etree.tostring(
                    expected, method="c14n"
                ), path
            else:
                assert output.read(path) == source.read(path), path


def test_lighthouse(api):
    source = INPUT.read_bytes()
    answers = json.loads((CASE / "expected.json").read_text(encoding="utf8"))
    created = request(api.address, source)
    url = api.book(created["book_id"])
    base = created["current_version"]
    assert base == answers["expected_version"] == sha256(source).hexdigest()
    assert tool(url, "inspect")["spine"]["readable"] == 8
    entries = tool(url, "list", view="spine")["items"]
    assert [x["path"] for x in entries[2:7]] == [
        f"EPUB/ch{i}.xhtml" for i in range(1, 6)
    ]
    assert tool(url, "check")["summary"]["total"] == 0
    assert tool(url, "search", query="不存在的灯塔编号XYZ")["items"] == []
    batch = locate(url, answers)
    preview = tool(url, "edit", **batch)
    assert len(preview["changes"]) == 15
    # Declining a preview means never invoking the internal commit operation.
    assert tool(url, "diff")["total"] == 0
    assert len(request(url.address + "/versions")) == 1
    overlap = dict(batch, changes=batch["changes"] * 2)
    commit(url, overlap, expected="PatchConflictError")
    assert tool(url, "inspect")["version"] == base
    saved = commit(url, batch)
    target = saved["version"]
    assert target != base and saved["changes"] == preview["changes"]
    commit(url, batch, expected="VersionConflictError")
    assert len(request(url.address + "/versions")) == 2
    assert_diff(url, base, target)
    for keep in answers["keep"]:
        assert tool(url, "search", query=keep)["total"] >= 1
    assert (
        tool(url, "read", spine_index=5, start=4, limit=1)["items"][0]["text"]
        == "我按下播放键。先是一声鹅叫。"
    )
    assert tool(url, "check")["summary"]["total"] == 0
    data = request(url.address + "/download", book_version=target)
    assert_export(data)
    assert request(url.address + "/download?version=" + base) == source
    assert (
        request(url.address + "/restore", dict(expected_version=target, version=base))[
            "version"
        ]
        == base
    )
    assert request(url.address + "/download", book_version=base) == source
    assert (
        request(url.address + "/download?version=" + target, book_version=target)
        == data
    )
    assert len(request(url.address + "/versions")) == 2


def test_truncated_search(api):
    case = next(c for c in CASES if c.slug == "07-limit")
    url = api.book(request(api.address, make_book(case))["book_id"])
    page = tool(url, "search", query=case.query, offset=4980)
    assert page["truncated"] and page["total"] == 5000 and page["next_offset"] is None
    assert tool(url, "search", query=case.query, spine_index=6)["total"] == 1


def test_missing_chapter(api):
    case = next(c for c in CASES if c.slug == "08-missing")
    book = request(api.address, make_book(case))
    url = api.book(book["book_id"])
    hit = tool(url, "search", query=case.query)["items"][0]
    change = {
        key: hit[key] for key in ("spine_index", "paragraph", "start", "original")
    }
    commit(
        url,
        dict(
            expected_version=book["current_version"],
            changes=[change | {"replacement": "，"}],
        ),
        expected="invalid",
    )
    assert tool(url, "diff")["total"] == 0


def test_export_rejects_broken_link(api):
    case = next(c for c in CASES if c.slug == "03-comma")
    buffer = BytesIO()
    with ZipFile(BytesIO(make_book(case))) as source, ZipFile(buffer, "w") as target:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "EPUB/nav.xhtml":
                data = data.replace(b'chapter-1.xhtml"', b'chapter-1.xhtml#absent"')
            target.writestr(entry, data)
    book = request(api.address, buffer.getvalue())
    url = api.book(book["book_id"])
    hit = tool(url, "search", query=case.query)["items"][0]
    change = {
        key: hit[key] for key in ("spine_index", "paragraph", "start", "original")
    }
    saved = commit(
        url,
        dict(
            expected_version=book["current_version"],
            changes=[change | {"replacement": "，"}],
        ),
    )
    assert tool(url, "check")["summary"]["error"] > 0
    request(url.address + "/download", status=422)
    assert tool(url, "inspect")["version"] == saved["version"]
    assert (
        request(url.address + "/download?version=" + book["original_version"])
        == buffer.getvalue()
    )


def test_container_diagnostics(api):
    buf = BytesIO()
    with ZipFile(INPUT) as source, ZipFile(buf, "w") as target:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "META-INF/container.xml":
                data = data.replace(b"EPUB/book.opf", b"EPUB/lost.opf")
            target.writestr(entry, data)
    book = request(api.address, buf.getvalue())
    url = api.book(book["book_id"])
    info = tool(url, "inspect")
    assert info["stage"] == "package" and info["opf"] == "EPUB/lost.opf"
    entries = tool(url, "list", view="container")["items"]
    assert "EPUB/book.opf" in {item["path"] for item in entries}
    assert tool(url, "search", query="lost.opf", scope="source")["total"] == 1
    assert tool(url, "read", path="EPUB/book.opf")["items"]
    assert tool(url, "check")["status"] == "issues_found"
    assert request(url.address + "/download") == buf.getvalue()

    hit = tool(url, "search", query="lost.opf", scope="source")["items"][0]
    change = {key: hit[key] for key in ("path", "line", "column", "original")}
    batch = dict(
        expected_version=book["current_version"],
        changes=[change | {"replacement": "book.opf"}],
    )
    assert tool(url, "edit", **batch)["paths"] == ["META-INF/container.xml"]
    assert request(url.address + "/download") == buf.getvalue()
    saved = commit(url, batch)
    commit(url, batch, expected="VersionConflictError")
    assert tool(url, "diff")["items"] == [
        dict(kind="resource", path=hit["path"], status="modified")
    ]
    assert tool(url, "inspect")["opf"] == "EPUB/book.opf"
    assert tool(url, "check")["summary"]["total"] == 0
    with (
        ZipFile(BytesIO(request(url.address + "/download"))) as fixed,
        ZipFile(INPUT) as reference,
    ):
        assert {p: fixed.read(p) for p in fixed.namelist()} == {
            p: reference.read(p) for p in reference.namelist()
        }
    assert (
        request(url.address + "/download?version=" + book["original_version"])
        == buf.getvalue()
    )
    assert saved["version"] != book["original_version"]


def test_create_mimetype(api):
    buf = BytesIO()
    with ZipFile(INPUT) as src, ZipFile(buf, "w") as dest:
        for entry in src.infolist():
            if entry.filename != "mimetype":
                dest.writestr(entry, src.read(entry))
    original = buf.getvalue()
    book = request(api.address, original)
    url = api.book(book["book_id"])
    base = book["current_version"]
    assert tool(url, "inspect")["stage"] == "mimetype"
    batch = dict(
        expected_version=base,
        changes=[dict(op="create", path="mimetype", content="application/epub+zip")],
    )
    assert tool(url, "edit", **batch)["paths"] == ["mimetype"]
    assert request(url.address + "/download") == original
    target = commit(url, batch)["version"]
    assert tool(url, "diff")["items"] == [
        dict(kind="resource", path="mimetype", status="added")
    ]
    assert tool(url, "check")["summary"]["total"] == 0
    with (
        ZipFile(BytesIO(request(url.address + "/download"))) as fixed,
        ZipFile(INPUT) as src,
    ):
        assert (
            fixed.namelist()[0] == "mimetype"
            and fixed.getinfo("mimetype").compress_type == 0
        )
        assert {p: fixed.read(p) for p in fixed.namelist()} == {
            p: src.read(p) for p in src.namelist()
        }
    request(url.address + "/restore", dict(expected_version=target, version=base))
    assert request(url.address + "/download") == original


def test_repair_navigation(api):
    buf = BytesIO()
    with ZipFile(INPUT) as source, ZipFile(buf, "w") as dest:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "EPUB/nav.xhtml":
                data = data.replace(b"ch1.xhtml", b"lost.xhtml").replace(
                    b"ch2.xhtml", b"ch2.xhtml#absent"
                )
            dest.writestr(info, data)
    book = request(api.address, buf.getvalue())
    url = api.book(book["book_id"])
    nav = tool(url, "list", view="navigation")
    assert nav["summary"] == {"present": 5, "missing_anchor": 1, "missing_file": 1}
    changes = []
    for item in nav["items"]:
        if item["status"] == "present":
            continue
        hit = tool(
            url, "search", scope="source", path=item["path"], query=item["href"]
        )["items"][0]
        change = {k: hit[k] for k in ("path", "line", "column", "original")}
        changes.append(
            change
            | dict(
                replacement="ch1.xhtml"
                if item["status"] == "missing_file"
                else "ch2.xhtml"
            )
        )
    batch = dict(expected_version=nav["version"], changes=changes)
    assert tool(url, "edit", **batch)["paths"] == ["EPUB/nav.xhtml"]
    assert tool(url, "list", view="navigation")["summary"] == nav["summary"]
    commit(url, batch)
    assert tool(url, "list", view="navigation")["summary"] == {"present": 7}
    assert tool(url, "check")["summary"]["total"] == 0
    with (
        ZipFile(BytesIO(request(url.address + "/download"))) as result,
        ZipFile(INPUT) as source,
    ):
        assert result.read("EPUB/nav.xhtml") == source.read("EPUB/nav.xhtml")


def damaged_stylesheet():
    buffer = BytesIO()
    with ZipFile(INPUT) as source, ZipFile(buffer, "w") as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "EPUB/book.css":
                data = data.replace(b"line-height: 1.85", b"line-height 1.85").replace(
                    b"text-indent: 2em", b"text-indent: 20em"
                )
            target.writestr(info, data)
    return buffer.getvalue()


def source_change(url, version, path, original, replacement):
    result = tool(url, "search", scope="source", path=path, query=original)
    assert result["version"] == version and result["total"] == 1
    hit = result["items"][0]
    line = tool(url, "read", path=path, start=hit["line"], limit=1)["items"][0]
    assert line["text"][hit["column"] : hit["end_column"]] == original
    return {key: hit[key] for key in ("path", "line", "column", "original")} | {
        "replacement": replacement
    }


def repair_stage(url, base, changes):
    batch = dict(expected_version=base, changes=changes)
    preview = tool(url, "edit", **batch)
    assert preview["paths"] == sorted({change["path"] for change in changes})
    assert tool(url, "inspect")["version"] == base
    saved = commit(url, batch)
    assert saved["changes"] == preview["changes"]
    commit(url, batch, expected="VersionConflictError")
    return saved["version"]


def repair_declaration(url, version, path, original, replacement):
    change = source_change(url, version, path, original, replacement)
    saved = repair_stage(url, version, [change])
    assert tool(url, "search", scope="source", path=path, query=original)["total"] == 0
    return saved


def test_repair_css(api):
    damaged = damaged_stylesheet()
    book = request(api.address, damaged)
    url = api.book(book["book_id"])
    base = book["current_version"]
    report = tool(url, "check")
    assert report["summary"]["error"] > 0, report
    location = next(
        loc
        for issue in report["items"]
        if issue["level"] == "ERROR"
        for loc in issue["locations"]
        if loc["path"].endswith(".css")
    )
    path = location["path"]
    assert path == "EPUB/book.css"
    line = tool(url, "read", path=path, start=location["line"], limit=1)["items"][0]
    assert "line-height 1.85" in line["text"], report
    first = repair_declaration(url, base, path, "line-height 1.85", "line-height: 1.85")
    # The valid but excessive indent is a fixture-specific editorial defect.
    assert tool(url, "check")["summary"]["total"] == 0
    chapter = tool(url, "read", path="EPUB/ch1.xhtml", limit=1)["items"][0]["text"]
    assert 'href="book.css"' in chapter
    indents = tool(url, "search", scope="source", path=path, query="text-indent")
    assert indents["version"] == first and indents["total"] == 2
    rules = [
        tool(url, "read", path=path, start=hit["line"], limit=1)["items"][0]["text"]
        for hit in indents["items"]
    ]
    assert rules[0].startswith("p {") and "text-indent: 20em" in rules[0]
    assert "blockquote p, .title p" in rules[1] and "text-indent: 0" in rules[1]
    final = repair_declaration(
        url, first, path, "text-indent: 20em", "text-indent: 2em"
    )
    assert tool(url, "diff", view="resource")["items"] == [
        dict(kind="resource", path=path, status="modified")
    ]
    assert tool(url, "diff", view="paragraph")["total"] == 0
    assert tool(url, "check")["summary"]["total"] == 0
    with (
        ZipFile(
            BytesIO(request(url.address + "/download", book_version=final))
        ) as fixed,
        ZipFile(INPUT) as reference,
    ):
        assert {n: fixed.read(n) for n in fixed.namelist()} == {
            n: reference.read(n) for n in reference.namelist()
        }
    assert request(url.address + "/download?version=" + base) == damaged


def test_move_chapter_and_stylesheet(api):
    original = INPUT.read_bytes()
    book = request(api.address, original)
    url = api.book(book["book_id"])
    base = book["current_version"]
    chapter = "EPUB/Text/Chapter 1.xhtml"
    css = "EPUB/Styles/book.css"
    batch = dict(
        expected_version=base,
        changes=[
            dict(op="move", path="EPUB/ch1.xhtml", destination=chapter),
            dict(op="move", path="EPUB/book.css", destination=css),
        ],
    )
    preview = tool(url, "edit", **batch)
    assert any(
        r["path"] == "EPUB/ch1.xhtml" and r["replacement"] == "../Styles/book.css"
        for r in preview["references"]
    )
    assert request(url.address + "/download") == original
    saved = commit(url, batch)
    assert saved["references"] == preview["references"]
    commit(url, batch, expected="VersionConflictError")
    assert tool(url, "list", view="navigation")["summary"] == {"present": 7}
    changes = {i["path"]: i["status"] for i in tool(url, "diff")["items"]}
    assert changes[chapter] == "added" and changes["EPUB/ch1.xhtml"] == "removed"
    assert any(
        r["replacement"] == "Text/Chapter%201.xhtml" for r in saved["references"]
    )
    assert any(issue["code"] == "PKG-010" for issue in tool(url, "check")["items"])
    request(url.address + "/download", status=422)
    target = "EPUB/Text/Chapter-1.xhtml"
    rename = dict(
        expected_version=saved["version"],
        changes=[dict(op="move", path=chapter, destination=target)],
    )
    assert tool(url, "edit", **rename)["reference_count"] >= 2
    saved = commit(url, rename)
    chapter = target
    assert tool(url, "list", view="navigation")["summary"] == {"present": 7}
    report = tool(url, "check")
    assert report["summary"]["total"] == 0, report["items"]
    with (
        ZipFile(
            BytesIO(request(url.address + "/download", book_version=saved["version"]))
        ) as moved,
        ZipFile(BytesIO(original)) as src,
    ):
        assert moved.read(css) == src.read("EPUB/book.css")
        assert b"../Styles/book.css" in moved.read(chapter)
        for path in ["EPUB/nav.xhtml", "EPUB/book.opf"]:
            assert b"Text/Chapter-1.xhtml" in moved.read(path)
        assert (
            "EPUB/ch1.xhtml" not in moved.namelist()
            and "EPUB/book.css" not in moved.namelist()
        )
    request(
        url.address + "/restore", dict(expected_version=saved["version"], version=base)
    )
    assert request(url.address + "/download") == original


def test_delete_stylesheet(api):
    manifest = '<item id="legacy" href="legacy.css" media-type="text/css"/>'
    link = '<link rel="stylesheet" type="text/css" href="legacy.css"/>'
    target = "EPUB/legacy.css"
    buf = BytesIO()
    with ZipFile(INPUT) as source, ZipFile(buf, "w") as out:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "EPUB/book.opf":
                data = data.replace(b"</manifest>", manifest.encode() + b"</manifest>")
            if info.filename == "EPUB/ch1.xhtml":
                data = data.replace(b"</head>", link.encode() + b"</head>")
            out.writestr(info, data)
        out.writestr(target, b".legacy { color: red; }")
    original = buf.getvalue()
    book = request(api.address, original)
    url = api.book(book["book_id"])
    base = book["current_version"]
    batch = dict(expected_version=base, changes=[dict(op="delete", path=target)])
    for path, query in [("EPUB/book.opf", manifest), ("EPUB/ch1.xhtml", link)]:
        for operation in ("edit", "commit"):
            blocked = internal(url, operation, batch, expected="DeleteConflictError")
            assert target in blocked["detail"] and path in blocked["detail"]
        hit = tool(url, "search", scope="source", path=path, query=query)["items"][0]
        batch["changes"].append(
            {k: hit[k] for k in ("path", "line", "column", "original")}
            | dict(replacement="")
        )
    preview = tool(url, "edit", **batch)
    assert preview["paths"] == ["EPUB/book.opf", "EPUB/ch1.xhtml", target]
    assert len(request(url.address + "/versions")) == 1
    assert request(url.address + "/download") == original
    saved = commit(url, batch)
    assert saved["changes"] == preview["changes"]
    commit(url, batch, expected="VersionConflictError")
    assert (
        dict(kind="resource", path=target, status="removed")
        in tool(url, "diff", view="resource")["items"]
    )
    assert tool(url, "diff", view="paragraph")["total"] == 0
    assert tool(url, "check")["summary"]["total"] == 0
    with (
        ZipFile(
            BytesIO(request(url.address + "/download", book_version=saved["version"]))
        ) as fixed,
        ZipFile(INPUT) as src,
    ):
        assert {p: fixed.read(p) for p in fixed.namelist()} == {
            p: src.read(p) for p in src.namelist()
        }
    request(
        url.address + "/restore", dict(expected_version=saved["version"], version=base)
    )
    assert request(url.address + "/download") == original


def assert_mixed_export(url, base, version, damaged, original, faults):
    assert tool(url, "inspect")["status"] == "ready"
    assert tool(url, "list", view="navigation")["summary"] == {"present": 7}
    assert tool(url, "check")["summary"]["total"] == 0
    diff = tool(url, "diff", view="resource", base=base, target=version)
    assert {item["path"] for item in diff["items"]} == {f.path for f in faults}
    exported = request(url.address + "/download", book_version=version)
    with ZipFile(BytesIO(exported)) as fixed, ZipFile(BytesIO(original)) as clean:
        assert fixed.namelist() == clean.namelist()
        assert fixed.getinfo("mimetype").compress_type == 0
        assert all(fixed.read(path) == clean.read(path) for path in clean.namelist())
    assert request(url.address + "/download?version=" + base) == damaged
    request(url.address + "/restore", dict(expected_version=version, version=base))
    assert request(url.address + "/download") == damaged
    assert (
        request(url.address + "/download?version=" + version, book_version=version)
        == exported
    )


def test_mixed_container_damage(api):
    original = (CASE / "original.epub").read_bytes()
    damaged = damage(original, CONTAINER_ERRORS)
    book = request(api.address, damaged)
    url = api.book(book["book_id"])
    base = book["current_version"]
    info = tool(url, "inspect")
    assert info["status"] == "container_only" and info["stage"] == "mimetype"
    names = {item["path"] for item in tool(url, "list", view="container")["items"]}
    assert "mimetype" not in names and "EPUB/book.opf" in names
    package = [
        dict(op="create", path="mimetype", content="application/epub+zip"),
        source_change(
            url, base, "META-INF/container.xml", "EPUB/lost.opf", "EPUB/book.opf"
        ),
        source_change(url, base, "EPUB/book.opf", 'idref="absent"', 'idref="ch1"'),
    ]
    # The spine error is masked until both earlier checks succeed.
    for count in (1, 2):
        partial = dict(expected_version=base, changes=package[:count])
        for operation in ("edit", "commit"):
            internal(url, operation, partial, expected="invalid")
        assert len(request(url.address + "/versions")) == 1
        assert request(url.address + "/download") == damaged
    first = repair_stage(url, base, package)
    assert tool(url, "inspect")["status"] == "ready"
    assert tool(url, "list", view="navigation_issues")["summary"] == {
        "present": 6,
        "missing_anchor": 1,
    }
    assert (
        tool(url, "check", path="EPUB/book.css", severity="error")["filtered_total"] > 0
    )
    request(url.address + "/download", status=422)
    final = repair_stage(
        url,
        first,
        [
            source_change(
                url, first, "EPUB/nav.xhtml", "ch2.xhtml#absent", "ch2.xhtml"
            ),
            source_change(
                url, first, "EPUB/book.css", "line-height 1.85", "line-height: 1.85"
            ),
        ],
    )
    assert_mixed_export(url, base, final, damaged, original, CONTAINER_ERRORS)


def test_mixed_chapter_damage(api):
    original = (CASE / "original.epub").read_bytes()
    damaged = damage(original, CHAPTER_ERRORS)
    book = request(api.address, damaged)
    url = api.book(book["book_id"])
    base = book["current_version"]
    info = tool(url, "inspect")
    assert info["status"] == "partial" and info["spine"]["failed"] == 2
    assert {i["path"]: i["reason"] for i in info["exceptions"]} == {
        "EPUB/lost.xhtml": "missing_resource",
        "EPUB/ch4.xhtml": "unreadable_xhtml",
    }
    assert tool(url, "list", view="navigation_issues")["summary"] == {
        "present": 6,
        "missing_file": 1,
    }
    changes = [
        source_change(url, base, "EPUB/book.opf", "lost.xhtml", "ch2.xhtml"),
        source_change(url, base, "EPUB/ch4.xhtml", "</broken>", "</body>"),
        source_change(url, base, "EPUB/nav.xhtml", "gone.xhtml", "ch3.xhtml"),
        source_change(url, base, "EPUB/ch1.xhtml", "missing.css", "book.css"),
    ]
    invalid = changes[:-1] + [changes[-1] | {"column": 0}]
    commit(url, dict(expected_version=base, changes=invalid), expected="invalid")
    assert (
        len(request(url.address + "/versions")) == 1
        and request(url.address + "/download") == damaged
    )
    first = repair_stage(url, base, changes)
    assert tool(url, "check")["summary"]["total"] == 0
    # Use the fixture's layout baseline, not a general rule about indentation.
    final = repair_stage(
        url,
        first,
        [
            source_change(
                url, first, "EPUB/book.css", "text-indent: 20em", "text-indent: 2em"
            )
        ],
    )
    assert_mixed_export(url, base, final, damaged, original, CHAPTER_ERRORS)
