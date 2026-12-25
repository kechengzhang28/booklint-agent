"""Read EPUB containers without extracting or rendering untrusted markup."""

from .container import (
    LIMIT,
    MAX_PARAGRAPHS,
    MAX_SPINE_ITEMS,
    MAX_TOTAL_XML_BYTES,
    MAX_UNCOMPRESSED_BYTES,
    MAX_XML_BYTES,
    MAX_ZIP_ENTRIES,
    MIME,
    open_epub,
    parse,
    resolve,
)
from .inspector import inspect_book
from .xhtml import BLOCKS, paragraphs

__all__ = [
    "BLOCKS",
    "LIMIT",
    "MAX_PARAGRAPHS",
    "MAX_SPINE_ITEMS",
    "MAX_TOTAL_XML_BYTES",
    "MAX_UNCOMPRESSED_BYTES",
    "MAX_XML_BYTES",
    "MAX_ZIP_ENTRIES",
    "MIME",
    "inspect_book",
    "open_epub",
    "paragraphs",
    "parse",
    "resolve",
]
