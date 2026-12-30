import typer
import yaml
from filelock import FileLock

from .books import OUT, ROOT, digest, key, read, save
from .runner import loadrows, project, verify
from .semantic import settings

baseline = typer.Typer()


def references():
    p = OUT / "baselines.yaml"
    return read(p) if p.is_file() else {}


def frozen(name):
    folder = project(name)
    data = read(folder / "manifest.json")
    if read(folder / "state.json")["status"] != "finished" or len(
        loadrows(folder)
    ) != len(data["tasks"]):
        raise ValueError("Experiment is unfinished")
    return data


@baseline.command("set")
def assign(label: str, name: str):
    frozen(name)
    with FileLock(OUT / "baseline.lock"):
        mapping = references()
        mapping[key(label)] = name
        save(OUT / "baselines.yaml", mapping)


@baseline.command("list")
def listing():
    print(yaml.safe_dump(references()))


def restore(label):
    name = references()[key(label)]
    data = frozen(name)
    verify(data)
    if data.get("scenario_version") and data["scenario_version"] != digest(
        (ROOT / "evaluation/booklint_eval/scenarios.py").read_bytes()
    ):
        raise ValueError("Scenario version mismatch")
    # Older manifests also recorded the dataset preparation model.
    data["models"].pop("generator", None)
    data["config"].get("models", {}).pop("generator", None)
    for role, spec in data["models"].items():
        current = settings().resolve(spec["id"]).main.model_dump(mode="json")
        if any(current[k] != v for k, v in spec.items()):
            raise ValueError("Model changed: " + role)
    data["baseline"] = name
    return data
