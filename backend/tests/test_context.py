import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from booklint.agent.context import (
    PAGE,
    Context,
    ContextBudgetError,
    SummaryError,
    cost,
    fit,
    page,
    visible_skills,
)
from booklint.scheduler.notes import Change, ConflictError, apply_changes
from booklint.scheduler.task_tools import task_tools


def test_multi_edit():
    assert (
        apply_changes(
            "ABC",
            [
                Change(original="A", replacement="B"),
                Change(original="B", replacement=""),
                Change(original=None, replacement="1"),
                Change(original=None, replacement="2"),
            ],
        )
        == "BC12"
    )
    for original, code in [("aa", "ambiguous"), ("xy", "not_found"), ("bc", "overlap")]:
        with pytest.raises(ConflictError) as caught:
            apply_changes(
                "aaabc",
                [
                    Change(original="ab", replacement=""),
                    Change(original=original, replacement=""),
                ],
            )
        assert caught.value.code == code and caught.value.index == 1


def turn(name, text, key):
    return [
        AIMessage(content="", tool_calls=[dict(name=name, id=key, args={})]),
        ToolMessage(content=text, tool_call_id=key, name=name),
    ]


def test_skill_scope_and_reloading():
    context = Context()
    skill = next(t for t in task_tools(None, context) if t.name == "load_skill")
    assert not skill.invoke({"name": "../../config/settings.toml"})["ok"]
    data = skill.invoke({"name": "navigation"})
    assert "目录" in data["body"]
    context.visible = set(visible_skills(turn("load_skill", json.dumps(data), "a")))
    assert skill.invoke({"name": "navigation"})["already_loaded"]
    context.visible.clear()
    assert skill.invoke({"name": "navigation"}) == data


def test_budget():
    context = Context(plan=[{"description": "核实地名", "status": "in_progress"}])
    original = HumanMessage(content="不得修改地名")
    messages = [original, *turn("read", "原文" * 3000, "a"), *turn("check", "ok", "b")]

    async def unexpected(_):
        pytest.fail("unnecessary model call")

    result = asyncio.run(fit(context, messages, 900, 4096, unexpected))
    assert result[0] == original
    assert json.loads(result[2].text)["ref"] == 2
    assert result[-1].tool_call_id == "b"
    assert len(messages[2].text) == 6000
    large = asyncio.run(fit(context, messages, 8000, 4096, unexpected))
    assert json.loads(large[2].text)["next"] == PAGE
    assert page(messages[2], 2, PAGE, PAGE)["text"] == messages[2].text[PAGE : 2 * PAGE]
    with pytest.raises(ContextBudgetError):
        asyncio.run(fit(context, messages, 1, 4096, unexpected))


def test_incremental_summary():
    original = HumanMessage(content="只读，不改标点")
    messages = [
        HumanMessage(content="处理目录" * 1500),
        AIMessage(content="ok"),
        original,
    ]
    for i in range(10):
        messages += turn("read", "xyz", str(i))
        messages[-2].content = "发现" * 200
    inputs = []

    async def generate(data):
        inputs.append(data)
        return "已核实目录"

    context = Context()
    result = asyncio.run(fit(context, messages, 1900, 4096, generate))
    assert original in result and cost(result) <= 1900
    assert len(inputs) > 1 and '"4":"read"' in result[0].text
    assert result[-1].tool_call_id == "9"
    before = context.consumed
    for i in range(10, 15):
        messages += turn("search", "xyz", str(i))
        messages[-2].content = "发现" * 200

    async def fail(_):
        return ""

    with pytest.raises(SummaryError):
        asyncio.run(fit(context, messages, 1900, 4096, fail))
    assert context.consumed == before and context.summary == "已核实目录"
    asyncio.run(fit(context, messages, 1900, 4096, generate))
    assert context.consumed > before and "已核实目录" in inputs[-1]
