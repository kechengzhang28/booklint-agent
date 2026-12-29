"""Persist model attempts independently of checkpoints and final reports."""

import asyncio
from collections import defaultdict

from langchain_core.callbacks import BaseCallbackHandler


class ModelCalls(BaseCallbackHandler):
    ignore_chain = True
    ignore_agent = True

    def __init__(self, team, child_id=None):
        self.store = team.scheduler.store
        self.run_id = team.run.id
        self.child_id = child_id
        self.selection = team.selection

    def on_chat_model_start(self, serialized, messages, *, run_id, tags=None, **kwargs):
        role = "subagent" if self.child_id else "main"
        if "compression" in (tags or []):
            role = "compression"
        model_id = getattr(self.selection, role).id
        with self.store.cursor() as cur:
            cur.execute(
                """INSERT INTO agent_model_calls(tenant_id,run_id,call_id,child_id,role,model_id)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (self.store.tenant, self.run_id, run_id, self.child_id, role, model_id),
            )

    def on_llm_end(self, response, *, run_id, **kwargs):
        self.finish(run_id, "completed", response)

    def on_llm_error(self, error, *, run_id, response=None, **kwargs):
        status = "cancelled" if isinstance(error, asyncio.CancelledError) else "error"
        self.finish(run_id, status, response)

    def finish(self, call_id, status, response):
        # The scheduler invokes one chat prompt per callback run.
        groups = getattr(response, "generations", None)
        message = (
            getattr(groups[0][0], "message", None) if groups and groups[0] else None
        )
        counts = getattr(message, "usage_metadata", None) or {}
        inputs = counts.get("input_token_details") or {}
        outputs = counts.get("output_token_details") or {}
        with self.store.cursor() as cur:
            cur.execute(
                """UPDATE agent_model_calls SET ended_at=clock_timestamp(), status=%s,
                input_tokens=%s,output_tokens=%s,cache_read=%s,cache_creation=%s,reasoning=%s,requested_tools=%s
                WHERE tenant_id=%s AND run_id=%s AND call_id=%s AND ended_at IS NULL""",
                (
                    status,
                    counts.get("input_tokens"),
                    counts.get("output_tokens"),
                    inputs.get("cache_read"),
                    inputs.get("cache_creation"),
                    outputs.get("reasoning"),
                    [tool["name"] for tool in getattr(message, "tool_calls", [])],
                    self.store.tenant,
                    self.run_id,
                    call_id,
                ),
            )


def summarize(calls):
    result = {
        "calls": len(calls),
        "missing_calls": sum(
            c["input_tokens"] is None or c["output_tokens"] is None for c in calls
        ),
    }
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read",
        "cache_creation",
        "reasoning",
    ):
        values = [c[key] for c in calls if c[key] is not None]
        result[key] = sum(values) if len(values) == len(calls) else None
        if key in ("input_tokens", "output_tokens"):
            result["known_" + key] = sum(values) if values else None
    return result


def aggregate(calls):
    groups = defaultdict(list)
    for call in calls:
        groups[call["role"]].append(call)
    return {
        **summarize(calls),
        "roles": {role: summarize(items) for role, items in groups.items()},
    }


def read_calls(cur, tenant, ids):
    groups = defaultdict(list)
    if ids:
        for row in cur.execute(
            """SELECT run_id,call_id,child_id,role,model_id,started_at,ended_at,status,
            input_tokens,output_tokens,cache_read,cache_creation,reasoning,requested_tools
            FROM agent_model_calls WHERE tenant_id=%s AND run_id=ANY(%s::uuid[])
            ORDER BY started_at,call_id""",
            (tenant, ids),
        ).fetchall():
            groups[row["run_id"]].append(row)
    return groups
