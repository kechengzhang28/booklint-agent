"""Resolve experiment models."""

import os

from booklint.agent.models import load_settings
from dotenv import load_dotenv

from .books import ROOT


def settings():
    load_dotenv(ROOT / ".env")
    for name in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING", "LANGCHAIN_TRACING"):
        os.environ[name] = "false"
    return load_settings(ROOT / "config")
