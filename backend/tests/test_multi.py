"""Multi-book authorization, independent publication and report replay."""

import asyncio
import json
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fixtures.epub_factory import Case, make_book
from langchain_core.messages import AIMessage
from test_interaction import answer, tool
from test_review import Script, edit
from test_scheduler import job as job

from booklint.scheduler.access import read_ranges
from booklint.scheduler.scope import catalog, confirm
from booklint.scheduler.sessions import Sessions
from booklint.sessions import get_scheduler, router


def second(sched):
    return sched.space.import_book(
        sched.store.tenant,
        make_book(
            Case("other", "第二本", [["他迫不急待地出发了。", "第二段"]], "", 0, [])
        ),
    )


def client_for(sched):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_scheduler] = lambda: sched
    return TestClient(app)


def test_references(job):
    sched, book = job
    other = second(sched)
    store = sched.store
    session = store.create("references")
    ids = [book.book_id, other.book_id]
    assert len(catalog(store)["items"]) == 2
    assert catalog(Sessions(store.repo, uuid4().hex))["items"] == []
    with client_for(sched) as client:
        url = f"/api/sessions/{session}"
        assert client.put(url + "/references", json={"book_ids": ids}).is_success
        assert client.post(url + "/runs", json={"prompt": "both"}).is_success
        assert client.post(
            url + "/runs", json={"prompt": "single", "book_ids": [ids[0], ids[0]]}
        ).is_success
        assert client.post(
            url + "/runs", json={"prompt": "clear", "book_ids": []}
        ).is_success
        assert client.post(url + "/runs", json={"prompt": "none"}).is_success
        assert (
            client.post(
                url + "/runs", json={"prompt": "bad", "book_ids": [*ids, "bad"]}
            ).status_code
            == 404
        )
    snapshot = store.snapshot(session)
    assert snapshot["selected"] == []
    assert [row["sent_books"] for row in snapshot["runs"]] == [ids, ids[:1], [], []]
    assert all(
        "book_id" not in row
        and row["mode"] == "report"
        and row["autonomy"] == "standard"
        for row in snapshot["runs"]
    )


def test_search_then_authorize(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("discovery")
    key = store.submit(session, None, "找书", "report", "script", autonomy="automatic")
    steps = iter(
        [
            tool("search_library", request_access=True),
            tool("check"),
            AIMessage(content="ok"),
        ]
    )
    monkeypatch.setattr(Script, "_generate", lambda *args, **kw: answer(next(steps)))
    asyncio.run(sched.supervise(store.claim()))
    row = store.history(session)[0]
    assert row["status"] == "waiting", row
    token = row["access_request"]["id"]
    assert row["book_ids"] == []
    with pytest.raises(LookupError):
        confirm(store, key, token, ["outside"])
    confirm(store, key, token, [book.book_id])
    with pytest.raises(LookupError):
        confirm(store, key, token, [book.book_id])
    asyncio.run(sched.execute(store.claim()))
    row = store.history(session)[0]
    assert row["sent_books"] == [] and row["book_ids"] == [book.book_id]
    assert row["grants"][0]["book_ids"] == [book.book_id]
    assert row["result"]["report"]["books"][0]["status"] == "checked"


def test_batch_and_delivery(job, monkeypatch):
    sched, first = job
    other = second(sched)
    ids = [first.book_id, other.book_id]
    store = sched.store
    validate = sched.space.validate_publication

    def fail_second(tenant, base, content):
        if base.record.book_id == ids[1]:
            raise ValueError("invalid revision")
        return validate(tenant, base, content)

    monkeypatch.setattr(sched.space, "validate_publication", fail_second)
    session = store.create("batch")
    key = store.submit(session, ids, "repair", "repair", "script")
    actions = iter(
        [
            tool("check"),
            tool("check", book_id="third"),
            tool("check", book_id=ids[0]),
            tool("check", book_id=ids[1]),
            tool("search", query="不存在", book_id=ids[0]),
            tool("read", spine_index=1, limit=1, book_id=ids[1]),
            tool(
                "update_findings",
                book_id=ids[0],
                findings=[
                    dict(type="doubt", location="第 1 章", reason="译名待核对"),
                    dict(type="incomplete", location="插图", reason="文字难辨"),
                ],
            ),
            tool("read", spine_index=1, book_id=ids[0]),
            tool("edit_text", book_id=ids[0], **edit(first.current_version)),
            tool("read", spine_index=1, book_id=ids[0]),
            tool("search", query="不存在", book_id=ids[0]),
            tool("edit_text", book_id=ids[1], **edit(other.current_version)),
        ]
    )
    results = []

    def generate(self, messages, *args, **kwargs):
        if messages[-1].type == "tool":
            results.append(json.loads(messages[-1].text))
        item = next(actions, None)
        if item:
            return answer(item)
        return answer(AIMessage(content="## 修订\n\n- **校对**"))

    monkeypatch.setattr(Script, "_generate", generate)
    asyncio.run(sched.execute(store.claim()))
    assert [x["error"]["code"] for x in results[:2]] == [
        "book_required",
        "book_out_of_scope",
    ]
    row = store.history(session)[0]
    report = row["result"]["report"]
    a, b = report["books"]
    assert a["status"] == "published" and b["status"] == "failed", report
    assert row["result"]["decision"]["summary"].startswith("## 修订")
    assert (
        a["coverage"]["observed"]
        == a["coverage"]["modified"]
        == a["coverage"]["reread"]
        == [1]
    )
    assert a["coverage"]["searches"] == 2
    queries = [e for e in a["coverage"]["evidence"] if e["name"] == "search"]
    assert len({e["version"] for e in queries}) == 2
    assert all(
        e["evidence"]["hits"] == 0 and e["evidence"]["scanned"]["complete"] == [1]
        for e in queries
    )
    assert b["coverage"]["partial"] == [1]
    assert len(sched.space.list_versions(store.tenant, ids[1])) == 1
    with client_for(sched) as client:
        url = f"/api/sessions/runs/{key}"
        md = client.get(url + "/report.md")
        assert md.status_code == 200 and a["version"] in md.text
        assert "译名待核对" in md.text and a["findings"] and not b["findings"]
        assert (
            client.post(url + "/bundle", json={"book_ids": ["outside"]}).status_code
            == 409
        )
        result = client.post(url + "/bundle", json={"book_ids": ids})
        assert result.status_code == 200
        with ZipFile(BytesIO(result.content)) as archive:
            assert archive.read("report.md") == md.content
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["files"][0]["book_id"] == ids[0]
            assert manifest["omitted"][0]["book_id"] == ids[1]


def test_ranges():
    def read(start, end):
        return dict(
            name="read",
            version="v1",
            ok=True,
            evidence=dict(
                chapter=1,
                start=start,
                column=0,
                next={"start": end, "column": 0} if end else None,
                total=3,
            ),
        )

    assert read_ranges([read(1, 2), read(3, None)]) == ([], [1])
    assert read_ranges([read(2, None), read(1, 3), read(1, 3)]) == ([1], [])
    assert read_ranges([read(1, 2), dict(read(2, None), version="v2")]) == ([], [1])


def test_no_ticket_in_final_reply():
    from booklint.agent.review import Decision

    assert (
        not {"coverage", "doubts", "preview_id", "previews", "keep_draft"}
        & Decision.model_fields.keys()
    )


def test_cross_book_child(job, monkeypatch):
    sched, a = job
    b = second(sched)
    ids = [a.book_id, b.book_id]
    store = sched.store
    session = store.create("children")
    store.submit(session, ids, "compare", "repair", "script")
    steps = iter(
        [
            tool("read", book_id=ids[0], spine_index=1),
            tool("read", book_id=ids[1], spine_index=1),
            tool("preview_text", book_id=ids[1], **edit(b.current_version)),
            AIMessage(content="compare"),
        ]
    )
    parent = []
    ready = {}

    def generate(self, messages, *args, **kwargs):
        if "只读 EPUB 子任务" in messages[0].text:
            if messages[-1].type == "tool":
                assert json.loads(messages[-1].text)["ok"]
            return answer(next(steps))
        last = messages[-1]
        if last.type == "human":
            return answer(
                tool("delegate_task", goal="compare", scope="all", book_ids=ids)
            )
        payload = json.loads(last.text)
        assert payload["ok"], payload
        parent.append(last.name)
        if last.name == "delegate_task":
            return answer(tool("wait_agent", task_ids=[payload["task_id"]]))
        if last.name == "wait_agent":
            ready.update(payload["ready"][0])
            assert ready["status"] == "completed", ready
            return answer(tool("check", book_id=ids[0]))
        if last.name == "check" and parent.count("check") == 1:
            return answer(tool("check", book_id=ids[1]))
        if last.name == "check":
            return answer(
                tool("apply_proposal", proposal_id=ready["proposals"][0], items="all")
            )
        return answer(AIMessage(content="ok"))

    monkeypatch.setattr(Script, "_generate", generate)
    asyncio.run(sched.execute(store.claim()))
    arow, brow = store.history(session)[0]["result"]["report"]["books"]
    assert arow["coverage"]["observed"] == brow["coverage"]["observed"] == [1]
    assert arow["status"] == "checked" and brow["status"] == "published"
    assert len(sched.space.list_versions(store.tenant, ids[0])) == 1
    assert len(sched.space.list_versions(store.tenant, ids[1])) == 2


def test_logical_access_after_multiple_edits(monkeypatch):
    from types import SimpleNamespace

    from booklint.scheduler import access

    monkeypatch.setattr(access, "inspect_book", lambda _: {"chapters": [{"path": "a"}]})
    frame = SimpleNamespace(version="v3", snapshot=None)
    team = {
        "draft": [dict(book_id=key, paths=["a"]) for key in ("book", "other", "book")]
    }

    def event(revision, baseline=False):
        return dict(
            name="read",
            version=f"v{revision}",
            ok=True,
            evidence=dict(
                chapter=1,
                path="a",
                revision=revision,
                baseline=baseline,
                start=1,
                column=0,
                total=1,
            ),
        )

    events = [event(1), event(2, True), dict(name="read", ok=False, error="failed")]
    record = access.coverage("book", frame, events, team)
    assert (
        record["reread"] == [] and record["modified"] == [1] and record["failures"] == 1
    )
    assert access.coverage("book", frame, [*events, event(2)], team)["reread"] == [1]
    query = dict(
        name="search", ok=True, evidence=dict(hits=0, scanned={"complete": [1]})
    )
    assert access.coverage("book", frame, [query], team)["observed"] == []


def test_historical_markdown():
    from booklint.scheduler.report import report_details

    assert "存疑 · 一 · 旧报告" in report_details(
        dict(doubts=[dict(location="一", reason="旧报告")], coverage={"goals": {}})
    )


@pytest.mark.parametrize(
    "failure", [None, "RevisionRejectedError", "CheckUnavailableError"]
)
def test_publication_without_agent_check(job, monkeypatch, failure):
    from booklint import validation

    validate = job[0].space.validate_publication
    if failure:

        def reject(*args):
            raise getattr(validation, failure)("invalid")

        monkeypatch.setattr(job[0].space, "validate_publication", reject)

    sched, book = job
    store = sched.store
    session = store.create("no check")
    store.submit(session, [book.book_id], "repair", "repair", "script")
    steps = iter(
        [
            tool("edit_text", **edit(book.current_version)),
            AIMessage(content="**修改草稿**"),
        ]
    )
    monkeypatch.setattr(
        Script, "_generate", lambda *args, **kwargs: answer(next(steps))
    )
    if failure == "CheckUnavailableError":
        run = store.claim()
        asyncio.run(sched.supervise(run))
        assert (
            sched.space.load_book(store.tenant, book.book_id).version
            == book.current_version
        )
        monkeypatch.setattr(sched.space, "validate_publication", validate)
        store.control(run.id, "resume")
    asyncio.run(sched.execute(store.claim()))
    result = store.history(session)[0]["result"]
    row = result["report"]["books"][0]
    assert result["decision"]["summary"] == "**修改草稿**"
    assert row["coverage"]["modified"] == [1]
    current = sched.space.load_book(store.tenant, book.book_id).version
    if failure == "RevisionRejectedError":
        assert row["status"] == "failed" and row["error"] == failure
        assert row["check_status"] == "rejected"
        assert current == book.current_version
    else:
        assert row["status"] == "published" and row["check_status"] == "checked"
        assert current == row["version"] != book.current_version
