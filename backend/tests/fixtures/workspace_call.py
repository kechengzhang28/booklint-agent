"""Run only inside the disposable Compose app via docker exec, without HTTP."""

import json
import sys

from lxml.etree import XMLSyntaxError

from booklint.library import create_workspace, current_tenant
from booklint.storage import VersionConflictError
from booklint.tools import TOOLS, run_tool
from booklint.tools.revisions import Batch, BookContext, commit_edits


def main():
    key, name, params = json.load(sys.stdin)
    book = BookContext(create_workspace(), current_tenant(), key)
    try:
        if name == "commit":
            result = commit_edits(book, Batch.model_validate(params))
        else:
            schema, _ = TOOLS[name]
            result = run_tool(book, name, schema.model_validate(params))["result"]
    except (ValueError, XMLSyntaxError, VersionConflictError) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}))
    else:
        print(json.dumps({"result": result}))
    finally:
        book.space.repository.close()


if __name__ == "__main__":
    main()
