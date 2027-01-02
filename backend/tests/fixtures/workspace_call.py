"""Persistent JSONL worker run inside the disposable Compose app via docker exec."""

import json
import sys
from typing import Any, TypedDict

from lxml.etree import XMLSyntaxError

from booklint.library import create_workspace, current_tenant
from booklint.storage import VersionConflictError
from booklint.tools import TOOLS, run_tool
from booklint.tools.revisions import Batch, BookContext, commit_edits


class WorkerResponse(TypedDict, total=False):
    result: Any
    error: str
    detail: str


def main():
    output = sys.stdout
    # Keep library prints off the JSONL response stream.
    sys.stdout = sys.stderr
    space = create_workspace()
    tenant = current_tenant()
    try:
        for raw in sys.stdin:
            if not raw.strip():
                continue
            key, name, params = json.loads(raw)
            book = BookContext(space, tenant, key)
            payload: WorkerResponse
            try:
                if name == "commit":
                    result = commit_edits(book, Batch.model_validate(params))
                else:
                    schema, _ = TOOLS[name]
                    result = run_tool(book, name, schema.model_validate(params))[
                        "result"
                    ]
            except (ValueError, XMLSyntaxError, VersionConflictError) as exc:
                payload = {"error": type(exc).__name__, "detail": str(exc)}
            else:
                payload = {"result": result}
            output.write(json.dumps(payload) + "\n")
            output.flush()
    finally:
        space.repository.close()


if __name__ == "__main__":
    main()
