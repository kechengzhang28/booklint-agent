import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

import typer
import yaml
from booklint.epub.container import open_container, parse
from booklint.validation import check
from fastapi import HTTPException
from lxml.etree import XMLSyntaxError

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "cases"
OUT = ROOT / "experiments"
books = typer.Typer()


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


def info(data):
    result = {"sha256": digest(data), "bytes": len(data)}
    try:
        with open_container(data) as z:
            opf = parse(z.read(next(p for p in z.namelist() if p.endswith(".opf"))))
            result.update(
                version=opf.get("version"),
                chapters=len(opf.findall(".//{*}itemref")),
                images=sum(
                    i.get("media-type", "").startswith("image/")
                    for i in opf.findall(".//{*}item")
                ),
            )
            for k in ["title", "creator", "language"]:
                result[k] = opf.findtext(".//{*}metadata/{*}" + k)
            result["characters"] = sum(
                len("".join(b.itertext()).strip())
                for p in z.namelist()
                if p.endswith((".xhtml", ".html"))
                for b in parse(z.read(p)).findall(".//{*}body")
            )
    except (ValueError, StopIteration, BadZipFile, XMLSyntaxError, KeyError) as e:
        result["error"] = type(e).__name__
    try:
        result["epubcheck"] = check(data)
    except (HTTPException, OSError) as e:
        result["check_error"] = getattr(e, "detail", type(e).__name__)
    return result


def index(folder):
    path = folder / "metadata.yaml"
    manual = read(path).get("manual", {}) if path.exists() else {}
    record = {
        "id": folder.name,
        "automatic": info((folder / "original.epub").read_bytes()),
        "manual": manual,
    }
    path.write_text(yaml.safe_dump(record, allow_unicode=True), encoding="utf8")
    return record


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
    return (
        read(path)
        if path.exists()
        else {"automatic": info((folder / "original.epub").read_bytes()), "manual": {}}
    )


def matches(record, filters):
    a = record["automatic"]
    m = record["manual"]
    return (
        all(
            m.get(k, a.get(k)) == v
            for k, v in filters.items()
            if k not in ("tags", "min_characters")
        )
        and a.get("characters", -1) >= filters.get("min_characters", -1)
        and set(filters.get("tags", [])) <= set(m.get("tags", []))
    )


@books.command()
def add(path: Path):
    folder = CASES / "real" / ("real-" + uuid4().hex[:12])
    data = path.read_bytes()
    with open_container(data):
        pass
    folder.mkdir(parents=True)
    (folder / "original.epub").write_bytes(data)
    typer.echo(index(folder)["id"])


@books.command("list")
def listing():
    for name, p in catalog().items():
        typer.echo(f"{name} {metadata(p)['automatic'].get('title')}")


@books.command()
def inspect(name: str, refresh: bool = False):
    p = catalog()[key(name)]
    typer.echo(yaml.safe_dump(index(p) if refresh else metadata(p), allow_unicode=True))
