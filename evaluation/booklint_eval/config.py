from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveFloat, PositiveInt

from .books import OUT, ROOT, catalog, digest, key, matches, metadata, read
from .semantic import settings


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Execution(Strict):
    concurrency: PositiveInt = 1
    repeat: PositiveInt = 1
    timeout: PositiveInt = 3600


class Budget(Strict):
    max_tokens: PositiveInt | None = None
    max_cost_usd: PositiveFloat | None = None
    max_duration: PositiveInt | None = None


class Capture(Strict):
    level: Literal["minimal", "standard", "full"] = "standard"


class User(Strict):
    strategy: Literal[
        "always_approve", "always_reject", "delegate", "no_response", "persona"
    ] = "delegate"
    persona: Literal["ordinary", "cautious"] | None = None
    prompt: str | None = None


class Config(Strict):
    name: str = "custom"
    driver: Literal["browser", "api"] = "api"
    mode: Literal["auto", "standard", "writing"] = "standard"
    prompt: str = ""
    scenario: str = ""
    scenarios: list[str] = []
    books: list[str] | dict = []
    samples: dict[str, list[str]] = {}
    models: dict[
        Literal["main", "subagent", "compression", "generator", "simulated_user"], str
    ] = {}
    user: User = User()
    execution: Execution = Execution()
    budget: Budget = Budget()
    capture: Capture = Capture()


def source(code):
    name, _, variant = code.partition(":")
    folder = catalog()[key(name)]
    if variant == "input":
        return folder / "input.epub"
    if variant:
        return OUT / "variants" / name / key(variant) / "input.epub"
    return folder / "original.epub"


def plan(config, books=None, repeat=None):
    path = (
        Path(config)
        if config.endswith((".yaml", ".yml"))
        else ROOT / "evaluation/configs" / (key(config) + ".yaml")
    )
    raw = read(path)
    if books:
        raw["books"] = books.split(",")
    if repeat is not None:
        raw.setdefault("execution", {})["repeat"] = repeat
    cfg = Config.model_validate(raw)
    if bool(cfg.scenario) == bool(cfg.scenarios):
        raise ValueError("Choose scenario or scenarios")
    names = cfg.scenarios or [cfg.scenario]
    names = ["A2" if n == "proofread" else n for n in names]
    if set(names) - {"A1", "A2", "A3", "A4", "A5", "A6", "B1", "B2", "B3", "C1", "C2"}:
        raise ValueError("Unknown scenario")
    if len(set(names)) != len(names):
        raise ValueError("Repeated scenario; use execution.repeat")
    if cfg.user.persona and cfg.user.prompt:
        raise ValueError("Choose persona or prompt")
    pool = settings()
    models = pool.resolve(
        **{
            k: v
            for k, v in cfg.models.items()
            if k in ("main", "subagent", "compression")
        }
    ).model_dump(mode="json")
    for role in ("generator", "simulated_user"):
        models[role] = pool.resolve(cfg.models.get(role)).main.model_dump(mode="json")
    for role, spec in models.items():
        spec.pop("base_url")
        spec.pop("api_key_env")
        if role == "generator" or (
            role == "simulated_user" and cfg.user.strategy != "persona"
        ):
            continue
        if cfg.budget.max_cost_usd and None in (
            spec["input_usd_per_million"],
            spec["output_usd_per_million"],
        ):
            raise ValueError("Missing prices: " + role)
    ids = cfg.books
    if isinstance(ids, dict):
        ids = sorted(n for n, p in catalog().items() if matches(metadata(p), ids))
    if not ids:
        raise ValueError("No matching books; specify --books")
    if set(cfg.samples) - set(names):
        raise ValueError("Unknown sample scenario")
    for n in ids:
        if not source(n).is_file():
            raise ValueError("Unavailable input: " + n)
    hashes = {n: digest(source(n).read_bytes()) for n in ids}
    tasks = []
    for name in names:
        if name == "A5" and len(hashes) < 2:
            raise ValueError("A5 requires two books")
        groups = [ids] if name == "A5" else [[n] for n in ids]
        if not books and name in cfg.samples:
            selected = cfg.samples[name]
            if not selected or not set(selected) <= set(ids):
                raise ValueError(f"{name}: invalid sample selection")
            groups = [selected] if name == "A5" else [[n] for n in selected]
        for group in groups:
            if name == "A5" and len({hashes[n] for n in group}) < 2:
                raise ValueError("A5 requires two distinct inputs")
            for _ in range(cfg.execution.repeat):
                tasks.append({"scenario": name, "books": group})
    return {
        "config": cfg.model_dump(),
        "models": models,
        "hashes": hashes,
        "tasks": tasks,
    }


def validate(config: str, books: str = "", repeat: int | None = None):
    data = plan(config, books, repeat)
    print(len(data["tasks"]), list(data["hashes"]))
