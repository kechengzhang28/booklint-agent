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
    store.submit(session, book.book_id, "repair", mode, "script")
    run = store.claim()
    context = BookContext(sched.space, store.tenant, book.book_id)
    return Team(sched, run, sched.settings.resolve(), context, context.load())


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
        book.book_id,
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
                return answer(tool("preview_text", **edit(book.current_version)))
            assert json.loads(last.text)["ok"]
            return answer(AIMessage(content="第 1 章错字"))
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
            return answer(
                tool("read_proposal", proposal_id=data["ready"][0]["proposals"][0])
            )
        if last.name == "read_proposal":
            assert data["items"][0]["change"]["original"] == "迫不急待"
            proposal = json.loads(
                next(m.text for m in messages if m.name == "wait_agent")
            )["ready"][0]["proposals"][0]
            return answer(tool("review_proposal", proposal_id=proposal, accept="all"))
        if last.name == "review_proposal":
            assert data["counts"]["applied"] == 1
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
    assert {"load_skill", "read_proposal", "preview_text"} <= child_tools
    assert not child_tools & {
        "delegate_task",
        "update_plan",
        "write_notes",
        "read_notes",
        "ask_user",
        "review_proposal",
        "commit_edits",
    }
    assert not scheduler.children
    assert any(e["kind"] == "subtask" for e in store.inbox.replay(session, 0))


def test_limits_cancel_followup(job, monkeypatch):
    team = fixture_team(job)
    store = team.scheduler.store
    params = dict(book_ids=[team.run.book_id], goal="first", scope="1")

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
        second = await team.command("d", "message", 0, task_id=task, goal="followup")
        assert second["run_id"] != first["run_id"]
        assert await team.wait("wait", [task], 0) == ready
        assert (await team.wait("again", [task], 0))["ready"][0][
            "summary"
        ] == "second result"
        team.scheduler.children.add("occupied")
        queued = await team.command("e", "delegate", 0, **params)
        tid = queued["task_id"]
        assert (await team.command("f", "message", 0, goal="another", task_id=tid))[
            "run_id"
        ] == queued["run_id"]
        store.inbox.send(team.run.id, uuid4(), "stop")
        assert (await team.wait("held", [tid], 0))["reason"] == "user"
        assert (await team.command("g", "cancel", 1, task_id=tid))[
            "status"
        ] == "cancelled"
        assert (await team.command("h", "message", 1, goal="no", task_id=tid))[
            "error"
        ] == "task_cancelled"
        await team.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["report", "repair"])
def test_atomic_review(job, mode):
    team = fixture_team(job, mode)
    draft = team.draft
    version = draft.frames[0].version
    with team.ledger.change() as (data, parent):
        for name in ["a", "b"]:
            data["proposals"][name] = dict(
                task_id="t",
                run_id="r",
                batch=dict(
                    expected_version=version,
                    changes=[dict(edit(version)["changes"][0], start=1)],
                ),
                states=["pending"],
                frame=0,
                seen=0,
            )

    def accept(op, key="a"):
        return draft.review(op, key, 0, "all", [], [])

    if mode == "report":
        assert accept("first")["error"] == "report_only"
        assert (
            draft.review("reject", "a", 0, [], ["001"], [])["counts"]["rejected"] == 1
        )
        return
    assert (
        draft.review("bad", "a", 0, ["001"], ["001"], [])["error"]
        == "invalid_selection"
    )
    from booklint.scheduler.proposals import describe, expand_details

    page = describe(team.ledger.read()["proposals"]["a"], items=["001"])
    assert (
        expand_details(page, draft.frames[0])["items"][0]["context"]["before"] == "他"
    )
    first = accept("first")
    assert first == accept("first") and first["counts"]["applied"] == 1
    assert accept("duplicate", "b")["counts"]["resolved"] == 1
    assert len(draft.frames) == 2
    assert draft.book.load().version != version
    assert (
        len(
            team.scheduler.space.list_versions(
                team.ledger.store.tenant, team.run.book_id
            )
        )
        == 1
    )


def test_selection_all_pages():
    from booklint.scheduler.proposals import choose, describe

    proposal = dict(
        states=["pending"] * 55,
        batch=dict(
            expected_version="1" * 64,
            changes=[dict(original="X", replacement="Y", start=i) for i in range(55)],
        ),
    )
    page = describe(proposal, offset=50)
    assert page["total"] == 55 and len(page["items"]) == 5
    assert choose(proposal, ["g001"], [], [])[0] == {f"{i:03d}" for i in range(1, 56)}
    yes, no = choose(proposal, "all", ["001"], ["055"])
    assert len(yes) == 53 and "055" not in yes and no == {"001"}
    with pytest.raises(ValueError):
        choose(proposal, "all", ["unknown"], [])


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
        args = dict(goal="test", scope="chapter", book_ids=[first.run.book_id])
        a = await first.command("op", "delegate", 0, **args)
        await asyncio.wait_for(entered.wait(), 5)
        b = await second.command("op", "delegate", 0, **args)
        await asyncio.sleep(0.3)
        assert len(observed) == 1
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
        context = BookContext(second.scheduler.space, store.tenant, lease.book_id)
        recovered = Team(
            second.scheduler, lease, second.selection, context, context.load()
        )
        await recovered.start()
        assert recovered.bind("wait", [b["task_id"]]) == binding
        result = await recovered.wait("wait", [b["task_id"]], 0)
        assert result["ready"][0]["run_id"] == b["run_id"]
        assert len(observed) == 2
        await recovered.close()

    asyncio.run(asyncio.wait_for(test(), 15))


def test_draft_recovery_and_new_instruction(job):
    from booklint.agent.review import Decision, Outcome, Review
    from booklint.scheduler.proposals import Draft

    team = fixture_team(job)
    draft = team.draft
    base = draft.frames[0]
    change = dict(edit(base.version)["changes"][0], start=1)
    with team.ledger.change() as (data, _):
        for name in ("one", "two"):
            data["proposals"][name] = dict(
                task_id="t",
                run_id="r",
                batch=dict(expected_version=base.version, changes=[change]),
                states=["pending"],
                frame=0,
                seen=0,
            )
    first = draft.review("op", "one", 0, "all", [], [])
    recovered = Draft(team.ledger, draft.book, base)
    assert recovered.book.load().version == first["version"]
    assert recovered.review("op", "one", 0, "all", [], []) == first
    store = team.scheduler.store
    store.inbox.send(team.run.id, uuid4(), "保留原文")
    assert recovered.review("new", "two", 0, "all", [], [])["error"] == "stale_decision"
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
        decision=Decision(summary="保留原文", preview_id=None),
    )
    team.scheduler.publish(team.run, state, outcome)
    assert outcome.draft_discarded and not outcome.version
    assert len(team.scheduler.space.list_versions(store.tenant, team.run.book_id)) == 1


def test_review_conflict_rolls_back(job):
    team = fixture_team(job)
    draft = team.draft
    version = draft.frames[0].version
    change = dict(edit(version)["changes"][0], start=1)
    with team.ledger.change() as (data, _):
        data["proposals"]["p"] = dict(
            task_id="t",
            run_id="r",
            frame=0,
            states=["pending"] * 2,
            batch=dict(expected_version=version, changes=[change, change]),
        )
    result = draft.review("op", "p", 0, "all", [], [])
    assert not result["ok"]
    assert team.ledger.read()["proposals"]["p"]["states"] == ["pending"] * 2
    assert len(draft.frames) == 1


def test_version_change_during_validation(job, monkeypatch):
    from booklint.scheduler import proposals
    from booklint.tools.revisions import Batch

    team = fixture_team(job)
    draft = team.draft
    version = draft.frames[0].version
    batch = Batch(
        expected_version=version, changes=[dict(edit(version)["changes"][0], start=1)]
    )
    with team.ledger.change() as (data, _):
        data["proposals"]["p"] = dict(
            task_id="t",
            run_id="r",
            frame=0,
            states=["pending"],
            batch=batch.model_dump(),
        )
    prepare = proposals.prepare

    def race(*args):
        result = prepare(*args)
        draft.book.space.commit_batch(
            draft.book.tenant, draft.book.book_id, version, batch.patches()
        )
        return result

    monkeypatch.setattr(proposals, "prepare", race)
    result = draft.review("op", "p", 0, "all", [], [])
    assert result["error"] == "stale_decision"
    assert team.ledger.read()["proposals"]["p"]["states"] == ["pending"]
    assert len(draft.frames) == 1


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
            book_ids=[team.run.book_id],
            goal="inspect",
            scope="book",
        )
        await entered.wait()
        store = team.scheduler.store
        store.control(team.run.id, "pause")
        await team.close()
        store.control(team.run.id, "resume")
        lease = store.claim()
        context = BookContext(team.scheduler.space, store.tenant, lease.book_id)
        restored = Team(team.scheduler, lease, team.selection, context, context.load())
        await restored.start()
        ready = await restored.wait("again", [result["task_id"]], 0)
        assert ready["ready"][0]["summary"] == "recovered"
        assert calls == ["human", "tool", "tool"]
        await restored.close()

    asyncio.run(asyncio.wait_for(run(), 15))
