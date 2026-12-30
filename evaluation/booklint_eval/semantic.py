"""Resolve experiment models and invoke the simulated user."""

import os

from booklint.agent.models import create_model, load_settings
from dotenv import load_dotenv

from .books import ROOT


def settings():
    load_dotenv(ROOT / ".env")
    for name in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING", "LANGCHAIN_TRACING"):
        os.environ[name] = "false"
    return load_settings(ROOT / "config")


def invoke(model, prompt):
    spec = settings().resolve(model).main
    reply = create_model(spec).invoke(prompt)
    return reply.text, {"model": spec.id, "usage": reply.usage_metadata}
