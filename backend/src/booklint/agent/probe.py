"""Development-only tool calling check. Never opens a book or exposes the EPUB tools."""

import argparse
import asyncio
import secrets
import sys
from decimal import Decimal
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from .models import ConfigurationError, ModelSpec, create_model, load_settings

MAX_GRAPH_STEPS = 8
TIMEOUT_SECONDS = 90
MILLION = 1_000_000


class Usage(BaseModel):
    input_tokens: int | None
    output_tokens: int | None
    estimated_usd: Decimal | None


class Report(BaseModel):
    model_id: str
    passed: bool
    tool_calls: int
    calls: list[Usage]
    estimated_usd: Decimal | None


def usage(message: AIMessage, spec: ModelSpec) -> Usage:
    counts = message.usage_metadata or {}
    inputs = counts.get("input_tokens")
    outputs = counts.get("output_tokens")
    cost = None
    if (
        inputs is not None
        and outputs is not None
        and spec.input_usd_per_million is not None
        and spec.output_usd_per_million is not None
    ):
        cost = (
            inputs * spec.input_usd_per_million + outputs * spec.output_usd_per_million
        ) / MILLION
    return Usage(input_tokens=inputs, output_tokens=outputs, estimated_usd=cost)


async def probe(spec: ModelSpec, instructions: str = "") -> Report:
    nonce = secrets.token_hex(12)

    @tool
    def read_test_code() -> str:
        """Return the test code needed to verify the model connection."""
        return nonce

    system = "You are Booklint's connection tester. Only the read_test_code tool is available."
    if instructions:
        system += "\nInstance instructions:\n" + instructions
    graph = create_agent(
        model=create_model(spec), tools=[read_test_code], system_prompt=system
    )
    request = "Call read_test_code once. Return only the exact code from its result, without formatting."
    async with asyncio.timeout(TIMEOUT_SECONDS):
        result = await graph.ainvoke(
            {"messages": [{"role": "user", "content": request}]},
            config={"recursion_limit": MAX_GRAPH_STEPS},
        )
    messages = result["messages"]
    tools = [m for m in messages if isinstance(m, ToolMessage)]
    calls = [usage(m, spec) for m in messages if isinstance(m, AIMessage)]
    costs = [c.estimated_usd for c in calls if c.estimated_usd is not None]
    passed = (
        len(tools) == 1
        and tools[0].content == nonce
        and isinstance(messages[-1], AIMessage)
        and messages[-1].text.strip() == nonce
    )
    return Report(
        model_id=spec.id,
        passed=passed,
        tool_calls=len(tools),
        calls=calls,
        estimated_usd=sum(costs, Decimal(0))
        if costs and len(costs) == len(calls)
        else None,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument("--model")
    args = parser.parse_args()
    try:
        settings = load_settings(args.config_dir)
        spec = settings.resolve(main=args.model).main
        report = asyncio.run(probe(spec, settings.instructions))
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        # Provider exceptions can echo credentials or prompt contents.
        print(f"模型验证失败 ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(report.model_dump_json(indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
