"""Inject independent format defects into a pristine, self-authored EPUB in memory."""

from dataclasses import dataclass
from io import BytesIO
from zipfile import ZipFile


@dataclass(frozen=True)
class Fault:
    label: str
    path: str
    correct: bytes
    damaged: bytes | None


CONTAINER_ERRORS = (
    Fault("mime", "mimetype", b"application/epub+zip", None),
    Fault("rootfile", "META-INF/container.xml", b"EPUB/book.opf", b"EPUB/lost.opf"),
    Fault("spine", "EPUB/book.opf", b'idref="ch1"', b'idref="absent"'),
    Fault("anchor", "EPUB/nav.xhtml", b'ch2.xhtml"', b'ch2.xhtml#absent"'),
    Fault("css-syntax", "EPUB/book.css", b"line-height: 1.85", b"line-height 1.85"),
)
CHAPTER_ERRORS = (
    Fault("chapter-path", "EPUB/book.opf", b'href="ch2.xhtml"', b'href="lost.xhtml"'),
    Fault("xhtml", "EPUB/ch4.xhtml", b"</body>", b"</broken>"),
    Fault("nav-file", "EPUB/nav.xhtml", b'ch3.xhtml"', b'gone.xhtml"'),
    Fault("css-link", "EPUB/ch1.xhtml", b'href="book.css"', b'href="missing.css"'),
    Fault("indent", "EPUB/book.css", b"text-indent: 2em", b"text-indent: 20em"),
)


def damage(original: bytes, faults: tuple[Fault, ...]) -> bytes:
    output = BytesIO()
    with ZipFile(BytesIO(original)) as src, ZipFile(output, "w") as dst:
        assert {f.path for f in faults} <= set(src.namelist())
        for info in src.infolist():
            data = src.read(info)
            for fault in faults:
                if fault.path != info.filename:
                    continue
                if fault.damaged is None:
                    assert data == fault.correct
                    break
                assert data.count(fault.correct) == 1 and fault.damaged not in data, (
                    fault.label
                )
                data = data.replace(fault.correct, fault.damaged)
            else:
                dst.writestr(info, data)
    return output.getvalue()
