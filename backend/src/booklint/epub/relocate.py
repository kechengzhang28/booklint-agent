"""Resolve links in their original location, then rebase both ends of each edge."""

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import tinycss2
from lxml import etree as xml
from tinycss2.serializer import serialize_string_value

from .container import MAX_TOTAL_XML_BYTES, MAX_XML_BYTES, parse, resolve

MAX_REFERENCES = 10000
MAX_PREVIEW = 100
MAX_LINK_LENGTH = 4096
XML_TYPES = (
    ".xml",
    ".xhtml",
    ".html",
    ".htm",
    ".opf",
    ".ncx",
    ".svg",
    ".smil",
    ".smi",
    ".pls",
)
LINK_ATTRS = {
    "href",
    "src",
    "poster",
    "data",
    "longdesc",
    "cite",
    "action",
    "formaction",
    "background",
    "usemap",
    "textref",
}
CSS_ATTRS = {
    "style",
    "fill",
    "stroke",
    "filter",
    "mask",
    "clip-path",
    "marker-start",
    "marker-end",
    "marker-mid",
}


@dataclass(frozen=True)
class MovePatch:
    version: str
    path: str
    destination: str


@dataclass(frozen=True)
class Reference:
    path: str
    original: str
    replacement: str


@dataclass
class Relocation:
    moves: dict[str, str]
    references: list[Reference] = field(default_factory=list)

    check_target: Callable[[str, str], None] | None = None

    def record(self, path, old, new):
        if new != old:
            if len(self.references) >= MAX_REFERENCES:
                raise OverflowError("引用更新数量超限")
            if max(len(old), len(new)) > MAX_LINK_LENGTH:
                raise OverflowError("引用长度超限")
            self.references.append(Reference(path, old, new))
        return new

    def link(self, source, href):
        if not href or href.startswith("#"):
            return href
        if href != href.strip() or any(c in href for c in "\r\n\t"):
            raise ValueError("引用中含有不明确的空白")
        url = urlsplit(href)
        if url.scheme or url.netloc or not url.path:
            return href
        old = resolve(source, href)
        if self.check_target:
            self.check_target(source, old)
            return href
        new = self.moves.get(old, old)
        origin = posixpath.dirname(source)
        folder = posixpath.dirname(self.moves.get(source, source))
        if old == new and origin == folder:
            return href
        path = quote(posixpath.relpath("/" + new, "/" + folder), safe="/-._~")
        suffix = href[len(url.path) :]
        if resolve(self.moves.get(source, source), path + suffix) != new:
            raise ValueError("无法验证移动后的引用")
        return self.record(source, href, path + suffix)

    def css(self, source, text):
        count = len(self.references)
        tokens = tinycss2.parse_component_value_list(text)
        try:
            self._tokens(source, tokens)
            return tinycss2.serialize(tokens) if len(self.references) > count else text
        except RecursionError as exc:
            raise ValueError("CSS 嵌套过深") from exc

    def _tokens(self, source, tokens):
        importing = False
        for token in tokens:
            if token.type in {"comment", "whitespace"}:
                continue
            if token.type == "error":
                raise ValueError("无法安全解析 CSS 引用")
            if token.type == "url" or (importing and token.type == "string"):
                self._css_url(source, token)
            elif token.type == "function":
                if self.check_target and token.lower_name in {
                    "image-set",
                    "-webkit-image-set",
                    "image",
                }:
                    raise ValueError("不支持复杂 CSS 图像引用")
                if token.lower_name == "url":
                    args = [
                        a
                        for a in token.arguments
                        if a.type not in {"comment", "whitespace"}
                    ]
                    if len(args) != 1 or args[0].type != "string":
                        raise ValueError("无法解析 CSS URL")
                    self._css_url(source, args[0])
                else:
                    self._tokens(source, token.arguments)
            elif token.type.endswith(" block"):
                self._tokens(source, token.content)
            importing = token.type == "at-keyword" and token.lower_value == "import"

    def _css_url(self, source, token):
        value = self.link(source, token.value)
        if value != token.value:
            literal = '"' + serialize_string_value(value) + '"'
            token.representation = f"url({literal})" if token.type == "url" else literal
            token.value = value

    def _attribute(self, source, tag, name, value):
        if source == "META-INF/container.xml" and name == "full-path":
            if self.check_target:
                self.check_target(source, value)
            return self.record(source, value, self.moves.get(value, value))
        if name == "style" or (name in CSS_ATTRS and "url(" in value.lower()):
            return self.css(source, value)
        if name == "srcset":
            raise ValueError("暂不支持 srcset 引用")
        if name in LINK_ATTRS and (name != "data" or tag == "object"):
            return self.link(source, value)
        return value

    def _check_dynamic(self, node, tag):
        if not self.check_target:
            return
        if tag == "script" or any(
            xml.QName(key).localname.lower().startswith("on") for key in node.attrib
        ):
            raise ValueError("脚本引用无法安全核对")
        if tag == "meta" and node.get("http-equiv", "").lower() == "refresh":
            raise ValueError("不支持动态跳转")
        if tag == "item" and "scripted" in node.get("properties", "").split():
            raise ValueError("不支持脚本文档")

    def xml_document(self, source, raw):
        count = len(self.references)
        root = parse(raw)
        tree = root.getroottree()
        if self.check_target and tree.xpath(
            '//processing-instruction("xml-stylesheet")'
        ):
            raise ValueError("无法核对 XML 样式表处理指令")
        if tree.docinfo.encoding.upper() != "UTF-8":
            raise ValueError("仅支持 UTF-8 引用文档")
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            tag = xml.QName(node).localname
            self._check_dynamic(node, tag)
            if (
                tag == "base" and node.get("href") is not None
            ) or "{http://www.w3.org/XML/1998/namespace}base" in node.attrib:
                raise ValueError("暂不支持自定义引用基准")
            for key, value in list(node.attrib.items()):
                updated = self._attribute(source, tag, xml.QName(key).localname, value)
                if updated != value:
                    node.set(key, updated)
            if tag == "style" and node.text:
                node.text = self.css(source, node.text)
        if len(self.references) == count:
            return raw
        return xml.tostring(
            tree,
            encoding="UTF-8",
            xml_declaration=raw.lstrip(b"\xef\xbb\xbf").startswith(b"<?xml"),
        )

    def scan(self, archive, *, types: dict[str, str] | None = None):
        types = types or {}
        remaining = MAX_TOTAL_XML_BYTES
        updates = {}
        for path in archive.namelist():
            if path not in types and not path.lower().endswith((*XML_TYPES, ".css")):
                continue
            size = archive.getinfo(path).file_size
            remaining -= size
            if size > MAX_XML_BYTES or remaining < 0:
                raise OverflowError("引用文档超限")
            raw = archive.read(path)
            if (
                types.get(path, "css" if path.lower().endswith(".css") else "xml")
                == "css"
            ):
                updated = self.css(path, raw.decode("utf-8")).encode("utf-8")
            else:
                try:
                    updated = self.xml_document(path, raw)
                except xml.XMLSyntaxError as exc:
                    raise ValueError("无法解析引用文档") from exc
            if updated != raw:
                if len(updated) > MAX_XML_BYTES:
                    raise OverflowError("更新后文档超限")
                updates[path] = updated
        return updates
