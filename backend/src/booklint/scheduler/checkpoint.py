"""Graph progress. Parent drafts advance independently under the same lease."""

import asyncio
from base64 import b64decode, b64encode

from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple

from ..agent.context import Context
from ..agent.review import Event, Review
from .sessions import Run, Sessions


class RunSaver(BaseCheckpointSaver):
    def __init__(self, store: Sessions, run: Run, state: Review):
        super().__init__()
        self.store = store
        self.run = run
        self.state = state
        self.latest = run.checkpoint
        if self.latest:
            state.context = Context.model_validate(self.latest.get("context", {}))
            state.events = [Event.model_validate(e) for e in self.latest["events"]]

    def config(self, key):
        return {
            "configurable": {
                "thread_id": str(self.run.id),
                "checkpoint_ns": "",
                "checkpoint_id": key,
            }
        }

    async def aget_tuple(self, config):
        if not self.latest:
            return None
        kind, blob = self.latest["graph"]
        checkpoint = self.serde.loads_typed((kind, b64decode(blob)))
        return CheckpointTuple(
            self.config(checkpoint["id"]),
            checkpoint,
            self.latest["metadata"],
            pending_writes=[],
        )

    async def aput(self, config, checkpoint, metadata, new_versions):
        kind, blob = self.serde.dumps_typed(checkpoint)
        snapshot = dict(
            base=self.state.base,
            context=self.state.context.model_dump(mode="json"),
            graph=[kind, b64encode(blob).decode("ascii")],
            metadata=metadata,
            events=[e.model_dump() for e in self.state.events],
            bases={k: d.base.version for k, d in self.state.team.drafts.items()}
            if self.state.team
            else {},
        )
        await asyncio.to_thread(self.store.save, self.run, snapshot)
        self.latest = snapshot
        return self.config(checkpoint["id"])

    async def aput_writes(self, config, writes, task_id, task_path=""):
        # Incomplete steps can replay. Draft writes use durable operation IDs.
        # EPUB publication happens in the transaction that closes the run.
        pass
