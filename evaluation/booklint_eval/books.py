import hashlib
import json
import os
import re
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    for base in [CASES / "synthetic", CASES / "real"]:
        for path in base.glob("*/original.epub"):
            slug = key(path.parent.name)
            if slug in folders:
                raise ValueError("Duplicate book ID: " + slug)
            folders[slug] = path.parent
    return folders


Text = Annotated[str, Field(min_length=1)]


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Text | None = None
    language: Text | None = None
    characters: int | None = Field(default=None, ge=0)
    split: Literal["dev", "holdout"] | None = None
    tags: list[Text] = Field(default_factory=list)
    notes: str | None = None


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Text
    type: Text
    description: Text
    path: Text | None = None
    original: Text | None = None
    expected: list[str] | None = None
    action: Literal["repair", "keep", "report"] | None = None

    @model_validator(mode="after")
    def action_fields(self):
        if self.action in ("keep", "report") and (
            not self.path or not self.original or self.expected is not None
        ):
            raise ValueError(
                "Protected entries require path and original without replacements"
            )
        if self.action == "repair" and (
            not self.path or not self.original or not self.expected
        ):
            raise ValueError(
                "Repair entries require path, original, and at least one replacement"
            )
        return self


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    errors: list[Answer]

    @model_validator(mode="after")
    def unique_ids(self):
        if len({e.id for e in self.errors}) != len(self.errors):
            raise ValueError("Duplicate error ID")
        return self


def answers(path):
    file = path.with_name("errors.json")
    if not file.exists():
        return []
    return Answers.model_validate_json(file.read_bytes()).errors


def metadata(folder):
    path = folder / "metadata.yaml"
    if not path.exists():
        return {}
    data = read(path)
    return Metadata.model_validate({} if data is None else data).model_dump(
        exclude_none=True
    )


def matches(record, filters):
    if not record.get("split") or record.get("split") != filters.get("split", "dev"):
        return False
    return (
        all(
            record.get(k) == v
            for k, v in filters.items()
            if k not in ("tags", "min_characters")
        )
        and record.get("characters", -1) >= filters.get("min_characters", -1)
        and set(filters.get("tags", [])) <= set(record.get("tags", []))
    )
