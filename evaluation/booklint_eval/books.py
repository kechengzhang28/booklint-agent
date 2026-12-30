import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import yaml

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "cases"
OUT = ROOT / "experiments"


def key(s):
    if not re.fullmatch("[a-zA-Z0-9_-]{1,100}", s):
        raise ValueError("Invalid identifier")
    return s


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(".tmp-" + uuid4().hex)
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf8")
    os.replace(tmp, path)


def read(path):
    text = path.read_text(encoding="utf8")
    return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def catalog():
    folders = {}
    for base in [CASES, CASES / "synthetic", CASES / "real"]:
        for path in base.glob("*/original.epub"):
            slug = key(path.parent.name)
            if slug in folders:
                raise ValueError("Duplicate book ID: " + slug)
            folders[slug] = path.parent
    return folders


def metadata(folder):
    path = folder / "metadata.yaml"
    return (read(path) or {}) if path.exists() else {}


def matches(record, filters):
    a = record.get("automatic", {})
    m = record.get("manual", {})
    return (
        all(
            m.get(k, a.get(k)) == v
            for k, v in filters.items()
            if k not in ("tags", "min_characters")
        )
        and a.get("characters", -1) >= filters.get("min_characters", -1)
        and set(filters.get("tags", [])) <= set(m.get("tags", []))
    )
