"""Offline restore drill. Only random Compose projects and self-authored data."""

from toolchain_e2e import (
    CASE,
    isolated_stack,
    request,
    source_change,
    start_stack,
    tool,
)

DB = ("exec", "-T", "db")
VOLUME = ("run", "--rm", "-T", "--no-deps", "app", "tar", "-C", "/data")


def backup(compose):
    # Stop the only writer for the entire paired snapshot. Never print archive bytes.
    compose("stop", "app")
    dump = compose(
        *DB, "pg_dump", "-U", "postgres", "-Fc", "booklint", binary=True, capture=True
    )
    books = compose(*VOLUME, "-cf", "-", ".", binary=True, capture=True)
    return dump, books


def restore(compose, dump, books):
    compose("build", "app", "migrate")
    compose("up", "-d", "--wait", "db")
    compose(
        *DB,
        "pg_restore",
        "--exit-on-error",
        "--no-owner",
        "--no-acl",
        "-U",
        "postgres",
        "-d",
        "booklint",
        binary=True,
        payload=dump,
    )
    compose(*VOLUME, "-xf", "-", binary=True, payload=books)
    # migrate re-creates the restricted application role from the restored volume.
    return start_stack(compose)


def test_cold_restore(tmp_path_factory):
    original = (CASE / "original.epub").read_bytes()
    with isolated_stack(tmp_path_factory) as source:
        api = start_stack(source)
        book = request(api, original)
        url = api + "/" + book["book_id"]
        base = book["current_version"]
        change = source_change(
            url, base, "EPUB/book.css", "line-height: 1.85", "line-height: 1.9"
        )
        first = request(
            url + "/patches", dict(expected_version=base, changes=[change])
        )["version"]
        second = request(
            url + "/patches",
            dict(
                expected_version=first,
                changes=[
                    dict(
                        op="move",
                        path="EPUB/ch1.xhtml",
                        destination="EPUB/Text/first.xhtml",
                    )
                ],
            ),
        )["version"]
        versions = request(url + "/versions")
        assert len(versions) == 3
        downloads = {
            v: request(url + "/download?version=" + v, book_version=v)
            for v in (base, first, second)
        }
        assert downloads[base] == original
        dump, books = backup(source)
    # The original instance and both its volumes are gone before restore begins.
    with isolated_stack(tmp_path_factory) as fresh:
        url = restore(fresh, dump, books) + "/" + book["book_id"]
        assert tool(url, "inspect")["version"] == second
        assert request(url + "/versions") == versions
        for version, expected in downloads.items():
            assert (
                request(url + "/download?version=" + version, book_version=version)
                == expected
            )
        assert tool(url, "list", view="navigation_issues")["total"] == 0
        assert tool(url, "check")["summary"]["total"] == 0
        request(url + "/restore", dict(expected_version=second, version=first))
        change = source_change(
            url, first, "EPUB/book.css", "line-height: 1.9", "line-height: 2"
        )
        saved = request(
            url + "/patches", dict(expected_version=first, changes=[change])
        )
        assert len(request(url + "/versions")) == 4
        assert tool(url, "inspect")["version"] == saved["version"]
        assert (
            request(url + "/download", book_version=saved["version"])
            != downloads[first]
        )
        assert request(url + "/download?version=" + base) == original
