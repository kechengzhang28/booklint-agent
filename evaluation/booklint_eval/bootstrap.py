"""Mounted exclusively inside disposable evaluation containers."""

import os
import sys

import uvicorn
from booklint import library

if __name__ == "__main__":
    os.environ["BOOKLINT_EVAL_CAPTURE"] = sys.argv[2]
    library.DEFAULT_TENANT_ID = sys.argv[1]
    uvicorn.run("booklint.app:app", host="0.0.0.0", port=8000, access_log=False)
