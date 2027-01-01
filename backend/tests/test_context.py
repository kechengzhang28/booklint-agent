import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from booklint.agent.context import (
    Context,
    working_messages,
)
from booklint.scheduler.policy import delivered_reports, summary_input
from booklint.scheduler.task_tools import task_tools


def turn(name, text, key):
    return [
        AIMessage(content="", tool_calls=[dict(name=name, id=key, args={})]),
        ToolMessage(content=text, tool_call_id=key, name=name),
    ]


def test_static_guidance():
    from booklint.agent.prompts import CHILD_PROMPT, GUIDANCE

    for prompt in (CHILD_PROMPT, GUIDANCE):
        assert "中文校对" in prompt and "目录与跳转" in prompt
        assert "load_skill" not in prompt
    assert "load_skill" not in {t.name for t in task_tools(Context())}


def test_unabridged_tool_result():
    messages = [HumanMessage(content="校对"), *turn("read", "正文" * 3000, "a")]
    assert working_messages(messages, "校对")[-1].text == "正文" * 3000
    assert "read_evidence" not in {t.name for t in task_tools(Context())}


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


def test_delivery_uses_ready_run_ids_only():
    history = [
        HumanMessage(content="async", id="child-a"),
        ToolMessage(
            name="wait_agent",
            tool_call_id="w",
            content='{"ready":[{"run_id":"child-b","summary":"child-c"}]}',
        ),
        ToolMessage(
            name="wait_agent",
            tool_call_id="e",
            status="error",
            content="invalid arguments",
        ),
    ]
    assert delivered_reports(history) == {"child-a", "child-b"}
