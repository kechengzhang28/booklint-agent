import json
import os
import subprocess
from collections import Counter, OrderedDict
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .epub.inspector import inspect_archive

WAIT_SECONDS = 65
MAX_REPORTS = 128
MAX_REPORT_BYTES = 128 * 1024
_runner = Lock()
_cache_lock = Lock()
_reports: OrderedDict[tuple[bytes, bytes], bytes] = OrderedDict()


class CheckUnavailableError(Exception):
    pass


class RevisionRejectedError(ValueError):
    pass


@lru_cache(maxsize=4)
def _jar_digest(path, stat_key):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def _cached(key):
    with _cache_lock:
        if key not in _reports:
            return None
        _reports.move_to_end(key)
        return _reports[key]


def check(data):
    jar = os.getenv("EPUBCHECK_JAR")
    if not jar:
        raise CheckUnavailableError("未配置 EPUBCheck")
    try:
        path = Path(jar).resolve()
        info = path.stat()
        version = _jar_digest(
            path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        )
        key = (version, sha256(data).digest())
        # A warm download must not wait behind an unrelated Java process.
        if (report := _cached(key)) is not None:
            return json.loads(report)
        if not _runner.acquire(timeout=WAIT_SECONDS):
            raise CheckUnavailableError("等待 EPUBCheck 超时，请稍后重试")
        try:
            if (report := _cached(key)) is not None:
                return json.loads(report)
            issues = _run(data, str(path))
            report = json.dumps(issues, ensure_ascii=False).encode()
            if len(report) <= MAX_REPORT_BYTES:
                with _cache_lock:
                    _reports[key] = report
                    if len(_reports) > MAX_REPORTS:
                        _reports.popitem(last=False)
            return issues
        finally:
            _runner.release()
    except OSError as exc:
        raise CheckUnavailableError("无法访问 EPUBCheck 或临时目录") from exc


def _run(data, jar):
    with TemporaryDirectory() as folder:
        book = Path(folder) / "book.epub"
        report = Path(folder) / "report.json"
        book.write_bytes(data)
        try:
            process = subprocess.run(
                ["java", "-Xmx384m", "-jar", jar, str(book), "--json", str(report)],
                timeout=60,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            messages = json.loads(report.read_text("utf8"))["messages"]

            def clean(value):
                return (
                    value.replace(book.as_uri(), "book.epub")
                    .replace(str(book), "book.epub")
                    .replace(book.as_posix(), "book.epub")
                )

            issues = [
                {
                    "code": m["ID"],
                    "level": m["severity"],
                    "message": clean(m["message"]),
                    "locations": [
                        {
                            "path": clean(loc.get("path") or ""),
                            "line": loc.get("line"),
                            "column": loc.get("column"),
                        }
                        for loc in m.get("locations", [])
                    ],
                }
                for m in messages
                if m["severity"] in {"FATAL", "ERROR", "WARNING"}
            ]
            if process.returncode not in (0, 1) or (process.returncode and not issues):
                raise ValueError()
            return issues
        except (OSError, subprocess.TimeoutExpired, KeyError, ValueError, TypeError):
            raise CheckUnavailableError(
                "EPUBCheck 未完成，请检查运行环境或稍后重试"
            ) from None


def summarize(issues):
    return {"issues": issues[:50], "total": len(issues)}


def warnings(issues):
    return Counter(
        (i["code"], i["message"], tuple(loc.get("path") for loc in i["locations"]))
        for i in issues
        if i["level"] == "WARNING"
    )


def validate_archive(data):
    inspect_archive(data)
    return summarize(check(data))


def validate_revision(original, revised, *, parent=None):
    """Require exportability against the original and no regression vs the parent."""
    before = check(original)
    after = check(revised)
    if any(i["level"] != "WARNING" for i in after):
        raise RevisionRejectedError("修订版仍有错误，已停止导出。")
    remaining = warnings(after)
    if remaining - warnings(before) or (
        remaining and parent is not None and remaining - warnings(check(parent))
    ):
        raise RevisionRejectedError("修订版新增警告，已停止导出。")
    return len(before), len(after)
