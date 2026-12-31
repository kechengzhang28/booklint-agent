"""Extract readable paragraphs from XHTML bodies while tracking text runs."""

from lxml import etree as xml

BLOCKS = {
    "p",
    "div",
    "li",
    "blockquote",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "td",
    "th",
    "figcaption",
    "dt",
    "dd",
    "section",
    "article",
    "body",
}


def paragraphs(body, runs=None):
    # Flush on block boundaries while keeping adjacent inline runs together.
    parts = []

    def walk(el):
        tag = xml.QName(el).localname
        if tag in {"script", "style", "template"}:
            return
        boundary = tag in BLOCKS or tag == "br"
        if boundary and parts:
            yield parts.copy()
            parts.clear()
        if el.text:
            parts.append((el, "text"))
        for child in el:
            if isinstance(child.tag, str):
                yield from walk(child)
            if child.tail:
                parts.append((child, "tail"))
        if boundary and parts:
            yield parts.copy()
            parts.clear()

    lines = []
    for group in walk(body):
        text = "".join(getattr(node, attr) for node, attr in group)
        if text.strip():
            lines.append(text)
            if runs is not None:
                runs.append(group)
    return lines
