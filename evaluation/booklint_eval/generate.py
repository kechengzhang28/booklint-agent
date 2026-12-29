import random
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from .books import OUT, catalog, info, key, open_container, parse, read, save


def damage(data, types, seed, proposals):
    rng = random.Random(seed)
    changes = []
    with open_container(data) as source:
        files = {n: source.read(n) for n in source.namelist()}
        names = [n for n in files if n.endswith(".xhtml")]
        for kind in types:
            rng.shuffle(names)
            for path in names:
                text = files[path].decode()
                pattern = {
                    "nav": r'href="([^"#]+\.xhtml)',
                    "duplicate": r">([^<>&]{3,30}[\u4e00-\u9fff])",
                    "punctuation": r"(。)",
                    "missing": r"([\u4e00-\u9fff]{6})",
                    "similar": r"([已未日人])",
                }[kind]
                hits = [
                    m
                    for m in re.finditer(pattern, text)
                    if not any(
                        p == path and m.start(1) < start + len(o) and start < m.end(1)
                        for p, o, _, _, start in proposals
                    )
                ]
                if not hits or (kind == "nav" and "nav" not in text):
                    continue
                match = rng.choice(hits)
                old = match[1]
                new = {
                    "nav": "missing.xhtml",
                    "duplicate": old + old[-1],
                    "punctuation": "，，",
                    "missing": old[:-1],
                    "similar": old.translate(str.maketrans("已未日人", "己末曰入")),
                }[kind]
                proposals.append((path, old, new, kind, match.start(1)))
                break
            else:
                raise ValueError(f"No candidate: {kind}")
        for path, old, new, kind, pos in sorted(proposals, key=lambda p: (p[0], -p[4])):
            text = files[path].decode()
            if (
                not old
                or old == new
                or pos < 0
                or text[pos : pos + len(old)] != old
                or any(c in new for c in "<>&")
            ):
                raise ValueError("Invalid or overlapping anchor")
            updated = text[:pos] + new + text[pos + len(old) :]
            parse(updated.encode())
            files[path] = updated.encode()
            changes.append(
                {
                    "id": len(changes) + 1,
                    "path": path,
                    "kind": kind,
                    "original": old,
                    "injected": new,
                    "expected": [old],
                    "offset": pos,
                    "context": text[max(pos - 30, 0) : pos + len(old) + 30],
                    "confirmed": kind in ("duplicate", "nav"),
                }
            )
        buf = BytesIO()
        with ZipFile(buf, "w") as target:
            for entry in source.infolist():
                target.writestr(entry, files[entry.filename])
    with open_container(buf.getvalue()) as result:
        if any(result.read(n) != v for n, v in files.items()):
            raise ValueError("Round trip failed")
    return buf.getvalue(), changes


def generate(config: Path):
    cfg = read(config)
    folder = catalog()[cfg["book"]]
    data = (folder / "original.epub").read_bytes()
    key(cfg["variant"])
    if cfg["variant"] == "input":
        raise ValueError("Reserved variant name")
    dest = OUT / "variants" / folder.name / key(cfg["variant"])
    if dest.exists():
        raise FileExistsError(dest)
    seed = cfg.get("seed", 0)
    types = cfg.get("types", ["duplicate"])
    proposals = []
    usage = {}
    if cfg.get("semantic"):
        from .semantic import suggest

        proposals, usage = suggest(data, cfg)
    output, errors = damage(data, types, seed, proposals)
    dest.mkdir(parents=True)
    (dest / "input.epub").write_bytes(output)
    save(
        dest / "errors.json",
        {
            "generator_version": 1,
            "seed": seed,
            "types": types,
            "usage": usage,
            "before": info(data),
            "after": info(output),
            "errors": errors,
        },
    )
    print(dest)
