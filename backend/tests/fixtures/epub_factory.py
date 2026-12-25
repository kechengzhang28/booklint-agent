"""Generate original, reproducible EPUB 3 fixtures without external assets."""

import json
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


@dataclass(frozen=True)
class Case:
    slug: str
    title: str
    chapters: list[list[str]]
    query: str
    hits: int
    selected: list[int]
    replacement: str | None = None
    missing: bool = False


def load_case(path: Path) -> Case:
    fields = json.loads(path.read_text(encoding="utf8"))
    if "template" in fields:
        # One extra record beyond the 5,000-hit search cap.
        template = fields.pop("template")
        fields["chapters"] = [
            [
                template.format(index=i, level=80 + i % 37)
                for i in range(start, min(start + 1000, 5002))
            ]
            for start in range(1, 5002, 1000)
        ]
    return Case(**fields)


CASES = tuple(
    load_case(path) for path in sorted(Path(__file__).with_name("books").glob("*.json"))
)


def page(title: str, body: str) -> str:
    return f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN"><head><title>{escape(title)}</title></head><body>{body}</body></html>'


def make_book(case: Case) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as archive:

        def add(path: str, text: str):
            info = ZipInfo(path, (2025, 1, 1, 0, 0, 0))
            info.create_system = 3
            if path != "mimetype":
                info.compress_type = ZIP_DEFLATED
            archive.writestr(info, text.encode("utf8"))

        add("mimetype", "application/epub+zip")
        add(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        manifest = []
        spine = []
        links = []
        for index, chapter in enumerate(case.chapters, 1):
            path = f"chapter-{index}.xhtml"
            title = f"第 {index} 章"
            manifest.append(
                f'<item id="c{index}" href="{path}" media-type="application/xhtml+xml"/>'
            )
            spine.append(f'<itemref idref="c{index}"/>')
            links.append(f'<li><a href="{path}">{title}</a></li>')
            if not case.missing or index != len(case.chapters):
                body = "".join(f"<p>{line}</p>" for line in chapter)
                add("EPUB/" + path, page(title, body))
        add(
            "EPUB/nav.xhtml",
            page(
                "目录",
                f'<nav epub:type="toc"><h1>目录</h1><ol>{"".join(links)}</ol></nav>',
            ),
        )
        add(
            "EPUB/book.opf",
            f"""<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">https://example.org/booklint/{case.slug}</dc:identifier>
<dc:title>{escape(case.title)}</dc:title><dc:language>zh-CN</dc:language>
<dc:creator>BookLint 样书组</dc:creator><meta property="dcterms:modified">2025-01-01T00:00:00Z</meta>
</metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{"".join(manifest)}</manifest>
<spine>{"".join(spine)}</spine></package>""",
        )
    return output.getvalue()
