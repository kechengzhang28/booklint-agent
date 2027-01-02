"""Build paired short EPUBs from original chapters and single-location substitutions."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).parent
CONTAINER = """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def publication(slug, title, chapters, *, css="", lang="zh-CN"):
    folder = ROOT / slug
    # Keep publication identifiers independent of catalog numbering.
    identifier = slug.split("-", 1)[1]
    folder.mkdir(exist_ok=True)
    files = {"mimetype": "application/epub+zip", "META-INF/container.xml": CONTAINER}
    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    ]
    spine, links = [], []
    style = ""
    if css:
        files["EPUB/book.css"] = css
        manifest.append('<item id="style" href="book.css" media-type="text/css"/>')
        style = '<link rel="stylesheet" href="book.css" type="text/css"/>'

    def page(heading, body):
        return f"""<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}" lang="{lang}">
<head><title>{heading}</title>{style}</head>
<body><h1>{heading}</h1>
{body}
</body></html>"""

    for i, (heading, body) in enumerate(chapters, 1):
        name = f"chapter-{i}.xhtml"
        manifest.append(
            f'<item id="c{i}" href="{name}" media-type="application/xhtml+xml"/>'
        )
        spine.append(f'<itemref idref="c{i}"/>')
        links.append(f'<li><a href="{name}">{heading}</a></li>')
        if i == 1:
            body = f"<p>{title} · 虚构作品，仅供测试</p>\n" + body
        files["EPUB/" + name] = page(heading, body)
    files["EPUB/nav.xhtml"] = page(
        "目录", f'<nav epub:type="toc"><ol>{"".join(links)}</ol></nav>'
    )
    files[
        "EPUB/book.opf"
    ] = f"""<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">https://example.org/booklint/{identifier}</dc:identifier>
<dc:title>{title}</dc:title><dc:language>{lang}</dc:language>
<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
</metadata><manifest>{"".join(manifest)}</manifest><spine>{"".join(spine)}</spine></package>"""

    return files


def write(path, files):
    with ZipFile(path, "w") as book:
        for name, text in files.items():
            info = ZipInfo(name)
            # Match the published archives even when building on Unix.
            info.create_system = 0
            book.writestr(
                info,
                text,
                compress_type=0 if name == "mimetype" else ZIP_DEFLATED,
            )


def build(slug, title, chapters, faults, *, css="", lang="zh-CN"):
    folder = ROOT / slug
    files = publication(slug, title, chapters, css=css, lang=lang)
    write(folder / "original.epub", files)
    variant(folder / "samples/input", files.copy(), faults)


def variant(sample, files, faults):
    sample.mkdir(parents=True, exist_ok=True)
    for _, _, good, bad in faults:
        (path,) = [name for name, text in files.items() if good in text]
        if files[path].count(good) != 1:
            raise ValueError(good)
        files[path] = files[path].replace(good, bad)
    write(sample / "input.epub", files)


def short_books(build):
    build(
        "004-warehouse",
        "纸箱里的雨声",
        [
            (
                "一　交班",
                """<p>雨从廊檐上泼下来，仓库里的秤砣敲着秤盘。小迟把门抵在膝盖上，等老师傅收伞。</p>
<p>清点时，仓库里有五箱货。五箱都盖了蓝戳，最上面那箱被雨水洇出了一圈浅紫。</p>
<p>她迫不及待地拆开牛皮纸。里面只有一张清单，末行用铅笔写着“其它材料见附录”。</p>
<p>附录却不在。她把五箱货又挨个儿摸了一遍，指甲缝里沾满了蓝泥。</p>""",
            ),
            (
                "二　夜班",
                """<p>十年后，仓库改成了戏院。老同事们坐在舞台边，一人守着一只搪瓷茶缸。</p>
<p>“那天我只见到三箱货。”守夜人说，“雨声那么响，我把卷帘门落下去的时候，还以为有人在鼓掌。”</p>
<p>小迟翻开账簿。那日每斤两角，收了八元。老师傅却笑着说：“那一趟，我肩上足有六十斤！”</p>
<p>一阵掌声从幕布后面传来。她合上了账簿，把空茶缸倒扣在木凳上。</p>""",
            ),
        ],
        [
            ("typo", "纠正成语中的错字", "迫不及待", "迫不急待"),
            ("duplicate", "删除重复的字", "一只搪瓷茶缸", "一只搪搪瓷茶缸"),
            ("punctuation", "删除重复句号", "倒扣在木凳上。", "倒扣在木凳上。。"),
        ],
    )

    build(
        "005-motives",
        "桥上的选择",
        [
            (
                "一　夜路",
                """<p>桥头没有人。你拾到一封信，绕了两条街，把它放回收件人的门缝。走回桥上时，末班车已经开走了。</p>
<p>本讲把出于对他人应尽的责任而行动的理由称为“道德动机”（moral motive）。送信者既不期待报酬，也不知道失主是谁。</p>
<p>把结果和理由混为一谈，就很难解释这样的选择。我们先把那封信搁在桌上。</p>""",
            ),
            (
                "二　回程",
                """<p>让我们回到第一讲的桥头。假如桥边有一家照相馆，橱窗里贴着归还失物可以领钱的告示，情形会怎样？</p>
<p>前文所说的“伦理动机”（moral motive），仍指因自觉对旁人负有责任而采取行动的理由。它可以与获奖的愿望并存。</p>
<p>讨论课上，学生把这个故事改编成短片。导演让演员在桥上停了七秒。这里的镜头动机，是让观众看清告示上那行小字。</p>""",
            ),
        ],
        [
            ("typo", "纠正成语用字", "混为一谈", "混为一淡"),
            ("duplicate", "删除重复指示词", "告示上那行小字", "告示上那那行小字"),
        ],
    )

    build(
        "006-orchard",
        "果园夜校讲义",
        [
            (
                "一　给树编号",
                """<p>我们借了半亩梨园做夜校的教室。开课时，先给每棵树钉一块木牌。木牌上只写编号，树名留给后来的人猜。</p>
<p>请记住，<strong>编号不能复用</strong>。树移走了，旧号也随它一同退休。</p>
<p>走到最北边的石墙前，收起铅笔，依次回答下面两个问题。</p>
<p>（一）哪棵树最先落叶？</p>
<p>（二）它和水井相距几步？</p>
<p>把答案写在纸背，向内折两折。明年秋天再来拆信。</p>""",
            ),
            (
                "二　记录花期",
                """<p>记录花期时，<strong>只记亲眼看见的花</strong>。隔壁班送来的照片可贴在末页，不能据此补填日期。</p>
<p>上周的记录里，<strong>一号树</strong>开了第一朵花。抄写员在花字旁边画了一只毛茸茸的蜂。</p>
<p>请把日期填在方格里，把天气写在格外。雨水打湿纸张时，用干布轻轻吸走水分。</p>
<p>附记：在纯文本里，输入两个星号（**）表示这一栏暂缺。</p>""",
            ),
        ],
        [
            (
                "markup",
                "恢复行内强调",
                "<strong>编号不能复用</strong>",
                "**编号不能复用**",
            ),
            (
                "layout",
                "分开两个编号问题",
                "哪棵树最先落叶？</p>\n<p>（二）",
                "哪棵树最先落叶？（二）",
            ),
            ("markup", "恢复第二讲的强调", "<strong>一号树</strong>", "**一号树**"),
            ("omission", "补全缺字", "隔壁班送来的照片", "隔壁班送来的照"),
        ],
    )

    build(
        "007-rainpress",
        "雨棚下的印刷所",
        [
            (
                "一　纸",
                """<p class="prose">城南的印刷所只有一层，屋顶搭着雨棚。每逢落雨，铅字工就拿一张废报纸，去找棚顶新添的漏洞。</p>
<p class="prose">废报纸有一面是空的。他把有字的一面朝下，等第一滴水落在纸上。</p>
<p class="prose">到了傍晚，纸上就有了一幅星图。</p>""",
            ),
            (
                "二　诗",
                """<p class="prose">诗人来取样张，特意叮嘱我，末行要缩进六个字，恰好落在上一行的“雨”字下面。</p>
<div class="verse"><p>沿着屋檐听那雨</p><p class="echo">滴答</p></div>
<p class="prose">我把样张别在窗边。天晴了，棚上的水还在往下落。</p>""",
            ),
        ],
        [
            (
                "layout",
                "恢复普通正文首行缩进",
                "text-indent: 2em;",
                "text-indent: 20em;",
            ),
            ("punctuation", "删除多余逗号", "到了傍晚，纸上", "到了傍晚，，纸上"),
        ],
        css="".join(
            f".space-{i} {{\n  margin-top: {i / 10:g}em;\n  margin-bottom: 0;\n}}\n\n"
            for i in range(1, 30)
        )
        + ".verse p { text-indent: 0; }\n.verse .echo { text-indent: 6em; }\n\np.prose {\n  text-indent: 2em;\n}\n",
    )

    build(
        "008-oldprint",
        "石橋雜記",
        [
            (
                "上　過橋",
                """<p>余少時居橋西，窗外有一株老槐。每歲春深，賣花者過橋，聲自水面來，未見其人，先聞其笑。</p>
<p>祖母常曰：「莫忙，莫忙，花還未開哩。」言畢，取小剪刀一柄，將舊曆裁作書籤。</p>
<p>橋東茶肆有匾，題作「喫茶去」。匾下置長凳二，往來行人皆可坐。</p>""",
            ),
            (
                "下　歸舟",
                """<p>客歲歸來，老槐已伐，獨石橋如故。舟子問余何往，余指橋西，舟子笑而不答。</p>
<p>及至岸邊，始知茶肆已遷。壁上墨書「明日開張」，雨痕斑駁，想已閱數年矣。</p>
<p>夜半聞櫓聲，披衣出視，惟見一燈，漸遠漸小，終沒於蘆花深處。</p>""",
            ),
        ],
        [
            ("duplicate", "删除意外叠字", "賣花者過橋", "賣花者過過橋"),
            (
                "web",
                "清除网页翻页提示",
                "<p>及至岸邊",
                "<p>點擊下一頁繼續閱讀</p>\n<p>及至岸邊",
            ),
            ("ocr", "纠正形近字", "夜半聞櫓聲", "夜半間櫓聲"),
        ],
        lang="zh-Hant",
    )
