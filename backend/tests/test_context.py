import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from booklint.agent.context import (
    Context,
    visible_skills,
    working_messages,
)
from booklint.scheduler.notes import Change, ConflictError, apply_changes
from booklint.scheduler.policy import summary_input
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
    skill = next(t for t in task_tools(None, None, context) if t.name == "load_skill")
    assert not skill.invoke({"name": "../../config/settings.toml"})["ok"]
    data = skill.invoke({"name": "navigation"})
    assert "目录" in data["body"]
    context.visible = set(visible_skills(turn("load_skill", json.dumps(data), "a")))
    assert skill.invoke({"name": "navigation"})["already_loaded"]
    context.visible.clear()
    assert skill.invoke({"name": "navigation"}) == data


def test_unabridged_tool_result():
    messages = [HumanMessage(content="校对"), *turn("read", "正文" * 3000, "a")]
    assert working_messages(messages, "校对")[-1].text == "正文" * 3000
    assert "read_evidence" not in {t.name for t in task_tools(None, None, Context())}


@pytest.mark.parametrize("retained", [True, False])
def test_summary_is_not_an_instruction(retained):
    history = [
        HumanMessage(
            content="历史材料", additional_kwargs={"lc_source": "summarization"}
        )
    ]
    if retained:
        history.append(HumanMessage(content="校对"))
    history.extend(turn("check", "ok", "a"))
    messages = working_messages(history, "校对")
    assert isinstance(messages[0], AIMessage)
    assert [m.text for m in messages if isinstance(m, HumanMessage)] == ["校对"]
    assert messages[-1].tool_call_id == "a"


def test_oversized_turn_keeps_explicit_evidence_boundaries():
    messages = [
        HumanMessage(content="校对"),
        *turn("read", "开头" + "正文" * 9000 + "末尾", "a"),
    ]
    text = summary_input(messages, 4096)
    assert "开头" in text and "末尾" in text and "已省略" in text
    assert len(text) < 8192
    assert "已省略" not in summary_input(messages, 32768)
