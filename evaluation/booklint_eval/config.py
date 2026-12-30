import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .books import ROOT, answers, catalog, digest, key, matches, metadata, read
from .semantic import settings


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Execution(Strict):
    concurrency: PositiveInt = 1
    repeat: PositiveInt = 1
    timeout: PositiveInt = 3600


class User(Strict):
    strategy: Literal[
        "delegate", "always_approve", "always_reject", "no_response", "custom"
    ] = "delegate"
    reply: str | None = None


class Filter(Strict):
    language: str | None = None
    split: Literal["dev", "holdout"] = "dev"
    tags: list[str] = []
    min_characters: int | None = Field(default=None, ge=0)


class Task(Strict):
    name: str
    books: list[str] | Filter
    messages: list[str]
    mode: Literal["standard", "auto", "writing"] = "standard"
    permission: Literal["repair", "report"] = "repair"
    interaction: Literal["single", "multi_turn", "steer"] = "single"
    grouping: Literal["separate", "together"] = "separate"
    user: User = User()


class Config(Strict):
    name: str
    tasks: list[Task]
    models: dict[Literal["main", "subagent", "compression"], str] = {}
    execution: Execution = Execution()


def source(code):
    name, sep, variant = code.partition(":")
    folder = catalog().get(key(name))
    if folder is None:
        raise ValueError("Unknown book: " + name)
    return (
        folder / "samples" / key(variant) / "input.epub"
        if sep
        else folder / "original.epub"
    )


def models(cfg):
    specs = settings().resolve(**cfg["models"]).model_dump(mode="json")
    for spec in specs.values():
        spec.pop("base_url")
        spec.pop("api_key_env")
    return specs


def plan(config):
    path = (
        Path(config)
        if config.endswith((".yaml", ".yml"))
        else ROOT / "evaluation/configs" / (key(config) + ".yaml")
    )
    cfg = Config.model_validate(read(path))
    if (
        not re.fullmatch(r"[\w-]{1,64}", cfg.name)
        or not cfg.tasks
        or len({t.name for t in cfg.tasks}) != len(cfg.tasks)
    ):
        raise ValueError("Expected experiment slug and unique tasks")
    tasks = []
    hashes = {}
    for t in cfg.tasks:
        if (
            not t.name.strip()
            or not t.messages
            or any(not m.strip() for m in t.messages)
            or (t.interaction == "single") != (len(t.messages) == 1)
        ):
            raise ValueError(f"{t.name}: invalid messages")
        if (t.user.strategy == "custom") != (t.user.reply is not None) or (
            t.user.reply is not None and not t.user.reply.strip()
        ):
            raise ValueError("Only custom requires a nonempty reply")
        ids = t.books
        if isinstance(ids, Filter):
            filters = ids.model_dump(exclude_none=True)
            ids = sorted(
                n for n, p in catalog().items() if matches(metadata(p), filters)
            )
        if not ids or len(set(ids)) != len(ids):
            raise ValueError(f"{t.name}: expected distinct books")
        for n in ids:
            if n not in hashes:
                p = source(n)
                if not p.is_file():
                    raise ValueError("Unavailable input: " + n)
                answers(p)
                hashes[n] = digest(p.read_bytes())
        groups = [ids] if t.grouping == "together" else [[n] for n in ids]
        for group in groups:
            for i in range(cfg.execution.repeat):
                tasks.append({**t.model_dump(), "books": group, "repeat": i + 1})
    data = cfg.model_dump()
    return {
        "format": 2,
        "config": data,
        "models": models(data),
        "hashes": hashes,
        "tasks": tasks,
    }


def validate(config: str):
    data = plan(config)
    print(len(data["tasks"]), list(data["hashes"]))
