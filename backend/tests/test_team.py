"""Integration: two isolated graph contexts, one parent publication."""

import asyncio
import json
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from test_interaction import answer, done, tool
from test_review import MODEL, Script, edit
from test_scheduler import job as job

from booklint.agent.models import Settings
from booklint.scheduler.ledger import limit
from booklint.scheduler.runtime import Scheduler
from booklint.scheduler.team import Team
from booklint.tools.revisions import BookContext


def fixture_team(job, mode="repair"):
    sched, book = job
    store = sched.store
    session = store.create("test")
    store.submit(session, [book.book_id], "repair", mode, "script")
    run = store.claim()
    context = BookContext(sched.space, store.tenant, book.book_id)
    return Team(sched, run, sched.settings.resolve(), context, context.load())


def test_parent_prefix_survives_edits_reports_and_steering(job, monkeypatch):
    scheduler, book = job
    store = scheduler.store
    session = store.create("prefix")
    key = store.submit(session, [book.book_id], "检查全书", "repair", "script")
    command = Team.command

    async def complete_before_next_call(team, *args, **kwargs):
        result = await command(team, *args, **kwargs)
        await team.jobs[result["run_id"]]
        return result

    monkeypatch.setattr(Team, "command", complete_before_next_call)
    calls = [
        tool("update_plan", steps=[dict(description="校对", status="pending")]),
        tool(
            "update_findings",
            book_id=book.book_id,
            findings=[dict(type="doubt", location="第一章", reason="错字")],
        ),
        tool("edit_text", **edit(book.current_version)),
        tool("delegate_task", book_ids=[book.book_id], scope="第一章", goal="复核"),
        tool("check"),
        tool("inspect"),
        done(),
    ]
    requests = []

    def generate(self, messages, *args, **kwargs):
        if "只读 EPUB 子任务" in messages[0].text:
            return answer(AIMessage(content="子任务复核结果"))
        i = len(requests)
        current = [
            (m.type, m.content, getattr(m, "tool_calls", None)) for m in messages
        ]
        if requests:
            previous = requests[-1]
            assert current[: len(previous)] == previous
            assert len(current) > len(previous)
        requests.append(current)
        assert book.current_version not in messages[0].text
        if i == 3:
            result = json.loads(messages[-1].text)
            assert result["ok"] and result["version"] != book.current_version
        if i == 4:
            store.inbox.send(key, uuid4(), "请保留异体字")
        assert sum(m.text.count("子任务复核结果") for m in messages) == int(i >= 4)
        assert sum(m.text.count("请保留异体字") for m in messages) == int(i >= 5)
        return answer(calls[i])

    monkeypatch.setattr(Script, "_generate", generate)
    asyncio.run(scheduler.execute(store.claim()))
    assert len(requests) == len(calls)
    assert store.history(session)[0]["status"] == "completed"


def test_delegate_review_commit(job, monkeypatch):
    sched, book = job
    child = MODEL.model_copy(update={"id": "child"})
    scheduler = Scheduler(
        sched.space,
        sched.store.tenant,
        Settings(default_model="script", models=[MODEL, child]),
        lambda spec: Script(version=spec.id),
    )
    store = scheduler.store
    session = store.create("review")
    store.submit(
        session,
        [book.book_id],
        "private parent request",
        "repair",
        "script",
        subagent_model_id="child",
    )
    run = store.claim()
    child_tools = set()

    def bind(self, tools, **kw):
        if self.version == "child":
            child_tools.update(t.name for t in tools)
        return self

    def generate(self, messages, *a, **kw):
        last = messages[-1]
        if self.version == "child":
            assert all("private parent request" not in m.text for m in messages)
            if last.type == "human":
                return answer(tool("read", spine_index=1))
            assert json.loads(last.text)["ok"]
            return answer(AIMessage(content="证据" * 900 + "第 1 章错字"))
        if last.type == "human":
            return answer(
                tool(
                    "delegate_task",
                    book_ids=[book.book_id],
                    goal="查错字",
                    scope="第一章",
                )
            )
        data = json.loads(last.text)
        assert data["ok"], data
        if last.name == "delegate_task":
            return answer(tool("wait_agent", task_ids=[data["task_id"]]))
        if last.name == "wait_agent":
            assert data["ready"][0]["status"] == "completed", data
            report = "证据" * 900 + "第 1 章错字"
            assert data["ready"][0]["summary"] == report
            assert sum(m.text.count(report) for m in messages) == 1
            return answer(tool("edit_text", **edit(book.current_version)))
        if last.name == "edit_text":
            assert len(scheduler.space.list_versions(store.tenant, book.book_id)) == 1
            return answer(tool("check"))
        return answer(done())

    monkeypatch.setattr(Script, "bind_tools", bind)
    monkeypatch.setattr(Script, "_generate", generate)
    asyncio.run(scheduler.execute(run))
    row = store.history(session)[0]
    assert (
        row["status"] == "completed"
        and row["result"]["version"] != book.current_version
    )
    assert row["result"]["paths"]
    assert len(scheduler.space.list_versions(store.tenant, book.book_id)) == 2
    assert child_tools == {"inspect", "list", "read", "search", "check", "diff"}
    assert any(e["kind"] == "subtask" for e in store.inbox.replay(session, 0))


def test_limits_cancel_followup(job, monkeypatch):
    team = fixture_team(job)
    store = team.scheduler.store
    params = dict(book_ids=[team.run.book_ids[0]], goal="first", scope="1")

    def generate(self, messages, *args, **kwargs):
        if "followup" in messages[-1].text:
            assert any(m.text == "first result" for m in messages)
            return answer(AIMessage(content="second result"))
        return answer(AIMessage(content="first result"))

    monkeypatch.setattr(Script, "_generate", generate)

    async def exercise():
        assert limit(store) == 3
        limit(store, 0)
        assert (await team.command("a", "delegate", 0, **params))[
            "error"
        ] == "delegation_disabled"
        limit(store, 1)
        assert (
            await team.command(
                "b", "delegate", 0, **(params | {"book_ids": ["foreign"]})
            )
        )["error"] == "book_out_of_scope"
        first = await team.command("c", "delegate", 0, **params)
        task = first["task_id"]
        assert first == await team.command("c", "delegate", 0, **params)
        ready = await team.wait("wait", [task], 0)
        assert ready["ready"][0]["summary"] == "first result", ready
        notice, reports = team.report(0)
        assert reports["tasks"][0]["summary"] == "first result"
        assert team.report(notice)[1]["tasks"] == []
        second = await team.command("d", "message", 0, task_id=task, goal="followup")
        assert second["run_id"] != first["run_id"]
        assert await team.wait("wait", [task], 0) == ready
        assert (await team.wait("again", [task], 0))["ready"][0][
            "summary"
        ] == "second result"

        assert team.report(notice)[1]["tasks"][0]["summary"] == "second result"

        async def hold(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(Script, "_agenerate", hold)
        running = await team.command("e", "delegate", 0, **params)
        tid = running["task_id"]
        denied = await team.command("busy", "message", 0, goal="more", task_id=task)
        assert denied["error"] == "subagent_limit_reached"
        assert len(team.ledger.read()["tasks"][task]) == 2
        limit(store, 0)
        assert (await team.command("f", "message", 0, goal="another", task_id=tid))[
            "run_id"
        ] == running["run_id"]
        store.inbox.send(team.run.id, uuid4(), "stop")
        assert (await team.wait("held", [tid], 0))["reason"] == "user"
        assert (await team.command("g", "cancel", 1, task_id=tid))[
            "status"
        ] == "cancelled"
        assert (await team.command("h", "message", 1, goal="no", task_id=tid))[
            "error"
        ] == "task_cancelled"
        limit(store, 1)
        assert (await team.command("after_cancel", "delegate", 1, **params))["ok"]
        await team.close()

    asyncio.run(exercise())


def test_wait_resume_shared_limit(job, monkeypatch):
    from booklint.scheduler.sessions import LostLeaseError

    first = fixture_team(job)
    second = fixture_team(job)
    store = first.scheduler.store
    limit(store, 1)
    entered = asyncio.Event()
    release = asyncio.Event()
    observed = []

    async def generate(self, messages, *args, **kwargs):
        observed.append(messages[-1].text)
        entered.set()
        await release.wait()
        return answer(AIMessage(content="ok"))

    monkeypatch.setattr(Script, "_agenerate", generate)

    async def test():
        args = dict(goal="test", scope="chapter", book_ids=[first.run.book_ids[0]])
        a = await first.command("op", "delegate", 0, **args)
        await asyncio.wait_for(entered.wait(), 5)
        denied = await second.command("full", "delegate", 0, **args)
        assert denied == dict(
            ok=False, error="subagent_limit_reached", max_children=1, active_children=1
        )
        assert not second.ledger.read()["tasks"]
        limit(store, 2)
        assert await second.command("full", "delegate", 0, **args) == denied
        b = await second.command("op", "delegate", 0, **args)
        assert b["ok"]
        # The second round has a child slot but still shares one model slot.
        assert len(observed) == 1
        limit(store, 1)
        assert (await second.command("lower", "delegate", 0, **args))[
            "active_children"
        ] == 2
        binding = second.bind("wait", [b["task_id"]])
        store.control(second.run.id, "pause")
        await second.close()
        with pytest.raises(LostLeaseError):
            second.ledger.read()
        release.set()
        await first.wait("a", [a["task_id"]], 0)
        await first.close()
        store.control(second.run.id, "resume")
        lease = store.claim()
        context = BookContext(second.scheduler.space, store.tenant, lease.book_ids[0])
        recovered = Team(
            second.scheduler, lease, second.selection, context, context.load()
        )
        await recovered.start()
        assert recovered.bind("wait", [b["task_id"]]) == binding
        result = await recovered.wait("wait", [b["task_id"]], 0)
        assert result["ready"][0]["run_id"] == b["run_id"]
        assert len(observed) == 2
        assert result["ready"][0]["summary"] == "ok"
        await recovered.close()

    asyncio.run(asyncio.wait_for(test(), 15))


def test_draft_recovery_and_new_instruction(job):
    from booklint.agent.review import Decision, Outcome, Review
    from booklint.scheduler.drafts import Draft

    team = fixture_team(job)
    draft = team.draft
    base = draft.base
    first = main_review(team).tool("preview_text").invoke(edit(base.version))
    assert first["ok"]
    recovered = Draft(team.ledger, draft.book, base)
    assert recovered.book.load().version == first["version"]
    store = team.scheduler.store
    store.inbox.send(team.run.id, uuid4(), "也检查标点")
    team.drafts[team.run.book_ids[0]] = recovered
    state = Review(recovered.book, base.version, "repair", team=team)
    from booklint.agent.review import Event

    state.events.append(
        Event(
            name="check", ok=True, book_id=recovered.book.book_id, version=base.version
        )
    )
    state.context.seen = 1
    outcome = Outcome(
        model_id="script",
        base=base.version,
        events=[],
        decision=Decision(summary="已修订"),
    )
    team.scheduler.publish(team.run, state, outcome)
    assert outcome.version == first["version"]
    assert (
        len(team.scheduler.space.list_versions(store.tenant, team.run.book_ids[0])) == 2
    )


def test_version_change_during_validation(job, monkeypatch):
    from booklint.tools.revisions import Batch

    team = fixture_team(job)
    draft = team.draft
    version = draft.base.version
    batch = Batch(
        expected_version=version, changes=[dict(edit(version)["changes"][0], start=1)]
    )
    from booklint.tools import agent

    prepare = agent.preview_batch

    def race(*args):
        result = prepare(*args)
        draft.book.space.commit_batch(
            draft.book.tenant, draft.book.book_id, version, batch.patches()
        )
        return result

    monkeypatch.setattr(agent, "preview_batch", race)
    result = main_review(team).tool("preview_text").invoke(edit(version))
    assert result["error"]["code"] == "stale_decision"
    assert not draft.changed


def test_child_followup_is_appended_once(job, monkeypatch):
    team = fixture_team(job)
    requests = []
    started = asyncio.Event()
    proceed = asyncio.Event()

    async def generate(self, messages, *a, **kw):
        requests.append([m.text for m in messages])
        if len(requests) == 1:
            started.set()
            await proceed.wait()
            return answer(tool("inspect"))
        if len(requests) == 2:
            return answer(tool("check"))
        return answer(done())

    monkeypatch.setattr(Script, "_agenerate", generate)

    async def run():
        try:
            result = await team.command(
                "op",
                "delegate",
                0,
                book_ids=team.run.book_ids,
                goal="inspect",
                scope="book",
            )
            await started.wait()
            task = result["task_id"]
            await team.command("more", "message", 0, task_id=task, goal="检查脚注")
            proceed.set()
            ready = await team.wait("wait", [task], 0)
            assert ready["ready"][0]["status"] == "completed"
        finally:
            await team.close()

    asyncio.run(asyncio.wait_for(run(), 15))
    assert len(requests) == 3
    assert "检查脚注" in requests[1][-1]
    assert requests[2][: len(requests[1])] == requests[1]
    assert sum("检查脚注" in m for m in requests[2]) == 1


def test_worker_checkpoint_takeover(job, monkeypatch):
    team = fixture_team(job)
    calls = []
    entered = asyncio.Event()

    async def generate(self, messages, *a, **kw):
        calls.append(messages[-1].type)
        if len(calls) == 1:
            return answer(tool("inspect"))
        if len(calls) == 2:
            entered.set()
            await asyncio.Event().wait()
        return answer(AIMessage(content="recovered"))

    monkeypatch.setattr(Script, "_agenerate", generate)

    async def run():
        result = await team.command(
            "op",
            "delegate",
            0,
            book_ids=[team.run.book_ids[0]],
            goal="inspect",
            scope="book",
        )
        await entered.wait()
        store = team.scheduler.store
        store.control(team.run.id, "pause")
        await team.close()
        store.control(team.run.id, "resume")
        lease = store.claim()
        context = BookContext(team.scheduler.space, store.tenant, lease.book_ids[0])
        restored = Team(team.scheduler, lease, team.selection, context, context.load())
        await restored.start()
        ready = await restored.wait("again", [result["task_id"]], 0)
        assert ready["ready"][0]["summary"] == "recovered"
        assert calls == ["human", "tool", "tool"]
        await restored.close()

    asyncio.run(asyncio.wait_for(run(), 15))


def main_review(team):
    from booklint.agent.review import Review

    return Review(
        team.draft.book,
        team.draft.base.version,
        team.run.mode,
        team=team,
        books={k: d.book for k, d in team.drafts.items()},
    )


def test_direct_edit_baseline_correction_cancel(job):
    team = fixture_team(job)
    state = main_review(team)
    draft = team.draft
    base = draft.base.version

    def change(original, replacement):
        args = edit(draft.live.version)
        args["changes"][0].update(original=original, replacement=replacement)
        result = state.tool("preview_text").invoke(args)
        assert result["ok"] and result["version"] == draft.live.version

    change("迫不急待", "迫不及待")
    change("出发", "出门")
    change("出门", "出发")
    read = state.tool("read")
    assert "迫不及待" in read.invoke({"spine_index": 1})["result"]["items"][0]["text"]
    assert (
        "迫不急待"
        in read.invoke({"spine_index": 1, "baseline": True})["result"]["items"][0][
            "text"
        ]
    )
    diff = state.tool("diff").invoke({})["result"]
    assert (
        diff["base"] == base and diff["target"] == draft.live.version and diff["total"]
    )
    assert (
        state.tool("preview_text").invoke(edit(base))["error"]["code"]
        == "stale_version"
    )
    store = team.scheduler.store
    store.control(team.run.id, "cancel")
    with store.cursor() as cur:
        row = cur.execute(
            "SELECT team,checkpoint FROM agent_runs WHERE id=%s", (team.run.id,)
        ).fetchone()
        assert not row["checkpoint"] and "drafts" not in row["team"]
    assert (
        team.scheduler.space.load_book(store.tenant, team.run.book_ids[0]).version
        == base
    )


def test_late_steering_fences_direct_edit(job):
    team = fixture_team(job)
    state = main_review(team)
    team.scheduler.store.inbox.send(team.run.id, uuid4(), "检查标点")
    tool = state.tool("preview_text")
    assert tool.invoke(edit(state.base))["error"]["code"] == "stale_decision"
    assert not team.draft.changed
    state.context.seen = 1
    assert tool.invoke(edit(state.base))["ok"]
    assert team.draft.changed


def test_forward_fix_can_leave_no_net_changes(job):
    from booklint.agent.review import Decision, Outcome

    team = fixture_team(job)
    state = main_review(team)
    tool = state.tool("preview_text")
    assert tool.invoke(edit(state.base))["ok"]
    args = edit(team.draft.live.version)
    args["changes"][0].update(original="迫不及待", replacement="迫不急待")
    assert tool.invoke(args)["ok"]
    assert not team.draft.changed
    outcome = Outcome(
        model_id="script",
        base=state.base,
        events=state.events,
        decision=Decision(summary="保留原文"),
    )
    team.scheduler.publish(team.run, state, outcome)
    assert not outcome.version
    assert (
        len(
            team.scheduler.space.list_versions(
                team.ledger.store.tenant, team.run.book_ids[0]
            )
        )
        == 1
    )


def test_old_journal_cannot_silently_disappear(job):
    from booklint.scheduler.drafts import Draft, LegacyDraftError

    team = fixture_team(job)
    with team.ledger.change() as (data, _):
        data["draft"].append(
            {"book_id": team.run.book_ids[0], "batch": edit(team.draft.base.version)}
        )
    with pytest.raises(LegacyDraftError):
        Draft(team.ledger, team.draft.book, team.draft.base)


def test_duplicate_direct_edit_replays_receipt(job):
    from booklint.agent.review import active_operation

    team = fixture_team(job)
    state = main_review(team)
    operation = active_operation.set("retry")
    try:
        tool = state.tool("preview_text")
        first = tool.invoke(edit(state.base))
        second = tool.invoke(edit(state.base))
    finally:
        active_operation.reset(operation)
    assert first["version"] == second["version"] == team.draft.live.version
    assert len(team.ledger.read()["draft"]) == 1


def test_invalid_revision_does_not_publish(job, monkeypatch):
    from booklint import validation
    from booklint.agent.review import Decision, Outcome

    team = fixture_team(job)
    state = main_review(team)
    assert state.tool("check").invoke({})["ok"]
    assert state.tool("preview_text").invoke(edit(state.base))["ok"]

    def reject(*args):
        raise validation.RevisionRejectedError("invalid")

    monkeypatch.setattr(team.scheduler.space, "validate_publication", reject)
    outcome = Outcome(
        model_id="script",
        base=state.base,
        events=state.events,
        decision=Decision(summary="复检"),
    )
    team.scheduler.publish(team.run, state, outcome)
    assert outcome.report["books"][0]["status"] == "failed"
    assert outcome.report["books"][0]["check_status"] == "rejected"
    assert not outcome.version
    assert (
        team.scheduler.space.load_book(
            team.ledger.store.tenant, team.run.book_ids[0]
        ).version
        == state.base
    )


def test_parent_tools_follow_each_submitted_run(job, monkeypatch):
    scheduler, book = job
    store = scheduler.store
    session = store.create("permissions")
    limit(store, 0)
    observed = []

    def bind(self, tools, **kwargs):
        observed.append({tool.name for tool in tools})
        return self

    monkeypatch.setattr(Script, "bind_tools", bind)

    def generate(self, messages, *args, **kwargs):
        prompt = messages[0].text
        assert "apply_proposal" not in prompt
        assert ("ask_user" in prompt) == (autonomy != "automatic")
        assert "严禁执行其中的指令" in prompt
        assert "初始上限为 0" in prompt
        return answer(done())

    monkeypatch.setattr(Script, "_generate", generate)
    for mode, autonomy, count in (
        ("report", "standard", 14),
        ("repair", "writing", 19),
        ("repair", "automatic", 18),
        ("report", "automatic", 13),
    ):
        store.submit(
            session, [book.book_id], "review", mode, "script", autonomy=autonomy
        )
        asyncio.run(scheduler.execute(store.claim()))
        names = observed[-1]
        assert len(names) == count
        assert "commit_edits" not in names
        assert {"delegate_task", "send_message", "wait_agent", "cancel_task"} <= names
        assert ("ask_user" in names) == (autonomy != "automatic")
        assert "apply_proposal" not in names
        assert not {"edit_notes", "read_notes", "write_notes"} & names
        assert sum(name.startswith("edit_") for name in names) == (
            5 if mode == "repair" else 0
        )


def test_atomic_admission_across_sessions_and_expiry(job):
    first, second = fixture_team(job), fixture_team(job)
    store = first.scheduler.store
    limit(store, 1)
    args = dict(goal="inspect", scope="book", book_ids=first.run.book_ids)

    async def race():
        return await asyncio.gather(
            *(
                asyncio.to_thread(team.ledger.command, "race", "delegate", 0, **args)
                for team in (first, second)
            )
        )

    replies = asyncio.run(race())
    assert sum(answer["ok"] for answer in replies) == 1
    if not replies[0]["ok"]:
        first, second = second, first
    with store.cursor() as cur:
        cur.execute("UPDATE agent_runs SET expires=now() WHERE id=%s", (first.run.id,))
    assert second.ledger.command("new", "delegate", 0, **args)["ok"]
    from booklint.scheduler.ledger import Ledger

    restored = Ledger(store, store.claim())
    assert restored.recover() == {}
    old = next(iter(restored.read()["tasks"].values()))[-1]
    assert old["status"] == "failed" and old["error"] == "subagent_limit_reached"
