"""Build the paired EPUBs and answer key with the Python standard library."""

import hashlib
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "source"
STORY = (SOURCE / "story.txt").read_text(encoding="utf8").strip()
# Correct text, injected text, category. Each anchor must occur exactly once.
FAULTS = [
    ("镊子", "聂子", "错字"),
    ("迎着光举起，", "迎着光举起，，", "重复标点"),
    ("第六只抽屉里的信", "第六只抽屉屉里的信", "叠字"),
    ("太阳雨", "太杨雨", "错字"),
    ("陆闻帮我", "陆文帮我", "姓名"),
    ("我的一字刀", "我得一字刀", "助词"),
    ("六角铅笔", "六角铅比", "错字"),
    ("我按下播放键。", "我按下播放键。。", "跨标签标点"),
    ("公交车拐了个弯", "公交车拐了个弯弯", "叠字"),
    ("门外去剥毛豆", "门外去拨毛豆", "错字"),
    ("施工照片", "施公照片", "错字"),
    ("海燕旅社的老板", "海雁旅社的老板", "地名"),
    ("许素琴把磁带", "许素芹把磁带", "姓名"),
    ("轻轻推给母亲", "轻轻轻推给母亲", "叠字"),
    ("袖子还短吗？", "袖子还短吗。", "句末标点"),
]
KEEP = ["沈禾到此一油。", "我骗你的。", "七八五十六，七九六十三。"]
chapters = [part.strip().splitlines() for part in STORY.split("# ")[1:]]
assert len(chapters) == 5
for good, _, _ in FAULTS:
    assert STORY.count(good) == 1, good


def page(title, body):
    return f"""<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="zh-CN" xml:lang="zh-CN"><head><title>{title}</title><link rel="stylesheet" type="text/css" href="book.css"/></head><body>{body}</body></html>"""


def render(line, chapter, paragraph, answers):
    text = line.removeprefix("> ")
    if answers is not None:
        for good, bad, category in FAULTS:
            if good not in text:
                continue
            text = text.replace(good, bad)
            start = text.index(bad)
            if category == "跨标签标点":
                start += len("我按下播放键")
                good, bad = "。", "。。"
            answers.append(
                {
                    "category": category,
                    "spine_index": chapter,
                    "paragraph": paragraph,
                    "start": start,
                    "original": bad,
                    "replacement": good,
                }
            )
    html = escape(text).replace("按下播放键。", "按下<em>播放键。</em>")
    return (
        f"<blockquote><p>{html}</p></blockquote>"
        if line.startswith("> ")
        else f"<p>{html}</p>"
    )


def build(name, answers=None):
    label = "问题版" if answers is not None else "对照版"
    title = f"灯塔来信 · {label}"
    pages = [
        (
            "cover",
            "封面",
            '<div class="cover"><img src="cover.png" alt="夜海上的白色信封与灯塔"/></div>',
        ),
        (
            "title",
            "扉页与声明",
            f"""<section class="title"><div>白芦港故事　／　壹</div><h1>灯塔来信</h1><div>BookLint 样书组　著</div><hr/><div><a href="nav.xhtml">目录</a></div><div>短篇小说　·　{label}</div>
<p>本书为虚构作品，仅供 BookLint Agent 软件测试、评测和演示。人物、地点、机构、书信及事件均属虚构，如有雷同，纯属巧合。示例署名及元数据不代表真实出版或背书关系。</p>
<p>本书由生成式 AI 创作，封面为 AI 生成插画。问题版有意保留文字错误。内容不作为事实依据或专业建议，分享时请保留本声明。</p></section>""",
        ),
    ]
    for i, lines in enumerate(chapters, 1):
        heading, *body = lines
        html = f'<div class="number">第 {i} 章</div><h1>{heading}</h1>'
        html += "".join(
            render(line, i + 2, n, answers) for n, line in enumerate(body, 3)
        )
        pages.append((f"ch{i}", heading, html))
    links = "".join(
        f'<li><a href="{key}.xhtml">{heading}</a></li>' for key, heading, _ in pages
    )
    nav = f'<nav epub:type="toc"><h1>目录</h1><ol>{links}</ol></nav>'
    manifest = "".join(
        f'<item id="{key}" href="{key}.xhtml" media-type="application/xhtml+xml"/>'
        for key, _, _ in pages
    )
    spine = "".join(f'<itemref idref="{key}"/>' for key, _, _ in pages)
    package = f"""<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid" version="3.0">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">urn:booklint:001:{name}</dc:identifier>
<dc:title>{title}</dc:title><dc:language>zh-CN</dc:language><dc:creator>BookLint 样书组</dc:creator>
<dc:description>一封盖着上周邮戳的旧信，把沈禾带回白芦港。她得在下午四点前找到一只不存在的抽屉。虚构作品，仅供软件测试。</dc:description>
<meta property="dcterms:modified">2026-12-26T00:00:00Z</meta></metadata>
<manifest>{manifest}<item id="art" href="cover.png" media-type="image/png" properties="cover-image"/>
<item id="style" href="book.css" media-type="text/css"/>
<item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/></manifest><spine>{spine}<itemref idref="nav" linear="no"/></spine></package>"""
    folder = ROOT / "samples" / "input" if name == "input" else ROOT
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.epub"
    with ZipFile(path, "w") as z:

        def add(key, data):
            info = ZipInfo(key, (2026, 12, 26, 0, 0, 0))
            info.create_system = 3
            if key != "mimetype":
                info.compress_type = ZIP_DEFLATED
            z.writestr(info, data)

        add("mimetype", "application/epub+zip")
        add(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        add("EPUB/book.opf", package)
        add("EPUB/cover.png", (SOURCE / "cover.png").read_bytes())
        add("EPUB/book.css", (SOURCE / "book.css").read_text(encoding="utf8"))
        add("EPUB/nav.xhtml", page("目录", nav))
        for key, heading, body in pages:
            add(f"EPUB/{key}.xhtml", page(heading, body))
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    fixes = []
    build("original")
    version = build("input", fixes)
    assert len(fixes) == len(FAULTS)
    expected = {"expected_version": version, "changes": fixes, "keep": KEEP}
    (ROOT / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    print(len(re.findall("[一-龥]", STORY)), len(fixes))
if __name__ == "__main__":
    for change in fixes:
        change.pop("category")
    (ROOT / "edit.json").write_text(
        json.dumps(
            {"expected_version": version, "changes": fixes},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )
