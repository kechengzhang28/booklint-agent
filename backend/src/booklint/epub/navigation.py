"""Resolve packaged navigation links without fetching external resources."""

from collections import Counter
from urllib.parse import unquote, urlsplit

from lxml import etree as xml

from .container import resolve

MAX_NAV_ITEMS = 10000
MAX_LOCATION = 512
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _ids(root):
    result = Counter()
    for node in root.iter():
        for anchor in {node.get("id"), node.get(XML_ID)}:
            if anchor:
                result[anchor] += 1
    return result


def _target(source, href, names, read_xml, indices):
    if not href.strip():
        return {"status": "invalid_href"}
    try:
        url = urlsplit(href)
        if url.scheme or url.netloc:
            return {"status": "external"}
        target = resolve(source, href) if url.path else source
        fragment = unquote(url.fragment, errors="strict")
    except ValueError:
        return {"status": "invalid_href"}
    details = dict(
        target=target[:MAX_LOCATION],
        fragment=fragment[:MAX_LOCATION],
        target_truncated=max(len(target), len(fragment)) > MAX_LOCATION,
    )
    if target not in names or target.endswith("/"):
        return dict(**details, status="missing_file")
    if not fragment:
        return dict(**details, status="present")
    if target not in indices:
        try:
            indices[target] = _ids(read_xml(target))
        except (ValueError, xml.XMLSyntaxError):
            indices[target] = None
    anchors = indices[target]
    if anchors is None:
        return dict(**details, status="unreadable_target")
    count = anchors[fragment]
    status = (
        "missing_anchor"
        if not count
        else "duplicate_anchor"
        if count > 1
        else "present"
    )
    return dict(**details, status=status)


def _links(root, ncx):
    if ncx:
        for node in root.iter("{*}content"):
            yield node, node.get("src", "")
    else:
        for node in root.iter("{*}a"):
            if any(
                parent.tag in ("nav", "{http://www.w3.org/1999/xhtml}nav")
                for parent in node.iterancestors()
            ):
                yield node, node.get("href", "")


def _document(opf, item, ncx, names, read_xml, indices):
    href = item.get("href", "")
    try:
        path = resolve(opf, href)
    except ValueError:
        yield dict(
            path=opf[:MAX_LOCATION],
            path_truncated=len(opf) > MAX_LOCATION,
            href=href[:MAX_LOCATION],
            status="invalid_navigation",
        )
        return
    source = dict(path=path[:MAX_LOCATION], path_truncated=len(path) > MAX_LOCATION)
    if path not in names:
        yield dict(**source, status="missing_navigation")
        return
    try:
        root = read_xml(path)
    except (ValueError, xml.XMLSyntaxError):
        yield dict(**source, status="unreadable_navigation")
        return
    indices[path] = _ids(root)
    has_base = root.find(".//{*}base[@href]") is not None
    found = False
    for node, link in _links(root, ncx):
        found = True
        if has_base or node.base is not None:
            result = {"status": "unsupported_base"}
        else:
            result = _target(path, link, names, read_xml, indices)
        yield dict(
            **source,
            line=node.sourceline,
            href=link[:MAX_LOCATION],
            href_truncated=len(link) > MAX_LOCATION,
            **result,
        )
    if not found:
        yield dict(**source, status="empty_navigation")


def navigation(opf, manifest, names, read_xml):
    items = []
    indices = {}
    for item in manifest.values():
        ncx = item.get("media-type") == "application/x-dtbncx+xml"
        if not ncx and "nav" not in item.get("properties", "").split():
            continue
        for entry in _document(opf, item, ncx, names, read_xml, indices):
            if len(items) >= MAX_NAV_ITEMS:
                raise OverflowError("导航条目超限")
            items.append(dict(id=len(items) + 1, **entry))
    if not items:
        items.append(
            dict(
                id=1,
                path=opf[:MAX_LOCATION],
                path_truncated=len(opf) > MAX_LOCATION,
                status="no_navigation",
            )
        )
    return {"items": items, "summary": dict(Counter(i["status"] for i in items))}
