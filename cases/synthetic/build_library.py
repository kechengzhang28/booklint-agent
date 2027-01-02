"""Rebuild public controls and variants. Never read cases/real."""

import json
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from build_shorts import ROOT, build, short_books


def read_book(path):
    with ZipFile(path) as z:
        return {
            name: z.read(name).decode()
            for name in z.namelist()
            if name.endswith((".xhtml", ".css"))
        }


def annotate(path, repairs, checks):
    files = read_book(path)
    rows = []
    for i, (kind, description, good, bad) in enumerate(repairs, 1):
        (name,) = [n for n, t in files.items() if bad in t]
        rows.append(
            {
                "id": f"E{i:03}",
                "action": "repair",
                "type": kind,
                "description": description,
                "path": name,
                "original": bad,
                "expected": [good],
            }
        )
    for i, (action, kind, anchor, description) in enumerate(checks, 1):
        (name,) = [n for n, t in files.items() if anchor in t]
        rows.append(
            {
                "id": f"C{i:03}",
                "action": action,
                "type": kind,
                "description": description,
                "path": name,
                "original": anchor,
            }
        )
    path.with_name("errors.json").write_text(
        json.dumps({"errors": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
        newline="\n",
    )


def metadata(folder, title, genre, lang):
    files = read_book(folder / "original.epub")
    text = "".join(
        "".join(p.itertext())
        for name, body in files.items()
        if name.startswith("EPUB/ch")
        for p in ET.fromstring(body).findall(".//{*}p")
        if "虚构作品，仅供测试" not in "".join(p.itertext())
    )
    count = len(re.findall(r"[\u3400-\u9fff]", text))
    print(folder.name, count)
    (folder / "metadata.yaml").write_text(
        f"title: {title}\nlanguage: {lang}\ncharacters: {count}\ntags: [synthetic, {genre}]\n",
        encoding="utf8",
        newline="\n",
    )


def book(slug, title, genre, checks, faults, *, lang="zh-CN", css=""):
    body = (ROOT / slug / "source.txt").read_text(encoding="utf8")
    chapters = []
    for part in body.strip().split("# ")[1:]:
        heading, *lines = part.strip().splitlines()
        chapters.append(
            (
                heading,
                "\n".join(
                    line if line.startswith("<") else f"<p>{line}</p>"
                    for line in lines
                    if line
                ),
            )
        )
    folder = ROOT / slug
    build(slug, title, chapters, faults, lang=lang, css=css)
    metadata(folder, title, genre, lang)
    annotate(folder / "original.epub", [], checks)
    annotate(folder / "samples/input/input.epub", faults, checks)


def main():
    book(
        "009-night-bus",
        "山城末班车",
        "fiction",
        [
            ("keep", "fact", "十个，还在。", "保留实际清点数"),
            ("keep", "style", "隔一会儿碰一下，隔一会儿又碰一下", "保留有意反复"),
        ],
        [
            ("typo", "成语", "面面相觑", "面面相虚"),
            ("name", "售票员姓名", "余小满上前一拧", "余小曼上前一拧"),
            ("duplicate", "删除衍字", "转弯，窗外", "转弯，窗窗外"),
            ("punctuation", "句末标点", "小圆圈。", "小圆圈。。"),
            ("typo", "错字", "自告奋勇", "自告愤勇"),
            ("duplicate", "衍字", "钥匙，嘱咐", "钥匙，嘱嘱咐"),
            ("omission", "缺字", "电话号码", "电话号"),
        ],
    )
    book(
        "010-old-house",
        "旧宅修缮手记",
        "essay",
        [
            ("keep", "style", "自个儿上街吃碗凉面", "保留口语"),
            ("keep", "fact", "母亲很爽快地说，靠西", "柜子与床方位不同"),
        ],
        [
            ("ocr", "形近字", "粗糙的纹路", "粗糙的蚊路"),
            ("duplicate", "衍字", "挂蚊帐", "挂蚊蚊帐"),
            ("ocr", "形近字", "两条长凳", "两条长登"),
            ("typo", "成语", "五颜六色", "五颜六涩"),
            ("punctuation", "重复标点", "拿去洗了。", "拿去洗了。。"),
            ("typo", "错字", "一本正经", "一本正径"),
            ("omission", "缺字", "石灰，我说", "石，我说"),
        ],
    )

    book(
        "011-trust",
        "交换与信任",
        "translation",
        [
            ("report", "term", "互报期待", "比较第一、四章译法，列出位置和语境"),
            ("keep", "term", "互惠预期", "保留两种表述"),
        ],
        [
            ("typo", "成语", "严丝合缝", "严丝合逢"),
            ("duplicate", "衍字", "账簿上还得", "账簿上上还得"),
            ("punctuation", "问号", "守了信吗？", "守了信吗？？"),
            ("omission", "缺字", "一只大汤锅", "一只大汤"),
            ("typo", "错字", "所剩无几", "所剩无己"),
            ("duplicate", "衍字", "愿意再请", "愿意再再请"),
            ("punctuation", "重复标点", "纸角卷了起来。", "纸角卷了起来。。"),
            ("ocr", "形近字", "干燥和让", "干躁和让"),
            ("duplicate", "衍字", "背柴的人", "背柴柴的人"),
            ("typo", "错字", "遮雨的短檐", "遮雨的短沿"),
            ("duplicate", "衍字", "一包二十张", "一包二十十张"),
        ],
    )
    book(
        "012-forest",
        "从种子到森林",
        "science",
        [
            (
                "report",
                "term",
                "胸高直径",
                "对读第三章胸径与第四章胸高直径，指出同一量的不同写法，保留两处",
            ),
            ("keep", "term", "叫胸径", "保留专业简称"),
            ("keep", "fact", "一米六处量，瘤上方", "测量高度的例外"),
            ("keep", "term", "薄薄的种皮", "保留果皮和种皮的区别"),
        ],
        [
            ("duplicate", "衍字", "根尖碰到", "根尖碰碰到"),
            ("ocr", "形近字", "幼树安安稳稳", "幻树安安稳稳"),
            ("typo", "错字", "一根短竹竿", "一根短竹杆"),
            ("punctuation", "重复逗号", "橡子，放在", "橡子，，放在"),
            ("duplicate", "衍字", "幼苗度过", "幼幼苗度过"),
            ("punctuation", "重复标点", "若只在正午来一趟，", "若只在正午来一趟，，"),
            ("typo", "错字", "倒木身上", "倒目身上"),
            ("duplicate", "衍字", "一大簇卷曲", "一大簇簇卷曲"),
            ("typo", "错字", "随机分出几组", "随即分出几组"),
        ],
    )

    book(
        "013-lake",
        "湖上日錄",
        "classical",
        [
            ("keep", "style", "水大長", "保留古义"),
            ("keep", "style", "舟行則分，舟止則合", "保留对举"),
            ("keep", "fact", "半身入水", "不按水位推算树高"),
        ],
        [
            ("ocr", "形近字", "舊圖一幅", "舊圖一輻"),
            ("ocr", "形近字", "問桂樹", "間桂樹"),
            ("ocr", "形近字", "夜半聞雨", "夜半間雨"),
            (
                "web",
                "删除网页提示",
                "<p>午後雨作",
                "<p>上一頁　加入書架　下一頁</p>\n<p>午後雨作",
            ),
            ("duplicate", "重字", "小兒持竹竿", "小兒持持竹竿"),
            ("punctuation", "重复标点", "張目而已。", "張目而已。。"),
            ("ocr", "形近字", "舊扇骨代之", "舊扇骨伐之"),
            ("duplicate", "衍字", "紙鳶尾", "紙鳶鳶尾"),
        ],
        lang="zh-Hant",
    )

    book(
        "014-weekly",
        "小镇周刊",
        "periodical",
        [
            ("keep", "style", "每月租金八十元，水费另计", "保留刊内分类广告"),
            ("keep", "style", "本报下周增出儿童画页", "保留本报启事"),
        ],
        [
            (
                "web",
                "移除网页导航",
                "<p>记者沿水印",
                "<p>返回首页 | 上一篇 | 下一篇</p>\n<p>记者沿水印",
            ),
            (
                "web",
                "移除站外弹窗",
                "<p>棚上有一只",
                "<p>下载客户端，解锁剩余全文</p>\n<p>棚上有一只",
            ),
            ("duplicate", "衍字", "夹在信里交换", "夹在在信里交换"),
            ("duplicate", "衍字", "收音设备", "收音音设备"),
            ("typo", "错字", "满满当当", "满满挡挡"),
            ("punctuation", "重复标点", "得拿菜篮子垫一垫。", "得拿菜篮子垫一垫。。"),
            ("ocr", "形近字", "晾衣绳", "晾衣蝇"),
            ("duplicate", "衍字", "戏院的旧海报", "戏院的旧旧海报"),
            ("typo", "错字", "心照不宣", "心照不喧"),
        ],
    )

    book(
        "015-woodwork",
        "木工入门",
        "manual",
        [
            ("keep", "layout", "margin-left: 4em", "保留旁注边距"),
            ("keep", "fact", "<td>180</td><td>90</td>", "保留表格尺寸"),
        ],
        [
            ("layout", "恢复正文缩进", "text-indent: 2em", "text-indent: 12em"),
            ("markup", "恢复强调", "<strong>方向箭头</strong>", "**方向箭头**"),
            ("layout", "拆分编号题", "一样长？</p>\n<p>二、", "一样长？二、"),
            (
                "nav",
                "纠正第三课指向",
                'chapter-7.xhtml">第三课',
                'chapter-2.xhtml">第三课',
            ),
            ("typo", "错字", "不约而同", "不约而铜"),
            ("duplicate", "衍字", "模型放在平整", "模型放在在平整"),
            (
                "punctuation",
                "重复标点",
                "入口有没有突出的挡条。",
                "入口有没有突出的挡条。。",
            ),
            ("typo", "错字", "轮廓短", "轮阔短"),
            ("duplicate", "衍字", "尺寸变化", "尺寸变变化"),
        ],
        css="p.body { text-indent: 2em; }\n.note { margin-left: 4em; }\n",
    )

    book(
        "016-north-bank",
        "北岸来客",
        "fiction",
        [
            ("keep", "name", "父亲姓沈，她跟母亲姓", "保留不同姓氏"),
            (
                "report",
                "fact",
                "陆平作怪，逗得妹妹抬头",
                "对照第二节布老虎与结尾照片背注，提示回忆差异，勿改写",
            ),
            ("keep", "fact", "没有听见掌声", "保留结尾证词"),
            ("keep", "name", "一条叫永安，一条叫安平", "保留两个船名"),
        ],
        [
            ("name", "人物姓名", "我给陶青禾写了封长信", "我给陶清禾写了封长信"),
            ("duplicate", "衍字", "录音机，机身", "录音机，机机身"),
            ("typo", "错字", "花篮扎底座", "花篮扎底坐"),
            ("punctuation", "句末标点", "早上好的声音。", "早上好的声音。。"),
            ("omission", "缺字", "把剪刀换到左手", "把剪刀换到左"),
            ("typo", "成语", "严丝合缝地对上", "严丝合逢地对上"),
            ("duplicate", "衍字", "闹钟不响", "闹钟不不响"),
            ("typo", "错字", "震耳欲聋", "震耳欲笼"),
            ("typo", "错字", "不耐烦起来", "不奈烦起来"),
            ("duplicate", "衍字", "两只白桶", "两只白白桶"),
            ("punctuation", "重复标点", "转了好一会儿，", "转了好一会儿，，"),
            ("typo", "错字", "一本蒙着", "一本朦着"),
            ("duplicate", "衍字", "星期三我轮休", "星期三我我轮休"),
            ("typo", "错字", "踮起脚，在窗框", "惦起脚，在窗框"),
            ("punctuation", "重复标点", "白球鞋，鞋带", "白球鞋，，鞋带"),
            ("duplicate", "衍字", "叫住一辆三轮车", "叫住一辆三轮轮车"),
            ("duplicate", "衍字", "一架白色的飞机", "一架白色的的飞机"),
            ("punctuation", "重复标点", "开始打呼噜？", "开始打呼噜？？"),
            ("typo", "错字", "饼干盒的声音", "饼干合的声音"),
            ("duplicate", "衍字", "葡萄藤，", "葡葡萄藤，"),
            ("typo", "错字", "过了几天，我跟老俞", "过了几天，我跟老愉"),
            ("duplicate", "衍字", "两根平行的横线", "两根平行的横横线"),
            ("punctuation", "重复标点", "响起一段手风琴。", "响起一段手风琴。。"),
            ("duplicate", "衍字", "热茶的大娘", "热茶的的大娘"),
            ("typo", "错字", "折得四四方方", "折得四四芳芳"),
            ("duplicate", "衍字", "院子里多出", "院子里多多出"),
            ("punctuation", "重复标点", "朝饭铺跑去。", "朝饭铺跑去。。"),
        ],
    )

    short_faults = {}

    def add_short(slug, title, chapters, faults, **options):
        build(slug, title, chapters, faults, **options)
        short_faults[slug] = faults

    short_books(add_short)
    controls = [
        ("灯塔来信", "fiction", []),
        ("雾中小站", "smoke", []),
        ("河口潮汐观测日志", "stress", []),
        (
            "纸箱里的雨声",
            "fiction",
            [
                ("keep", "style", "其它材料见附录", "保留原词"),
                ("keep", "fact", "那天我只见到三箱货", "保留对白"),
                ("keep", "fact", "我肩上足有六十斤", "不从收入倒推重量"),
                ("keep", "fact", "仓库里有五箱货", "保留清点数"),
            ],
        ),
        (
            "桥上的选择",
            "translation",
            [
                ("report", "term", "伦理动机", "列出与道德动机的两处语境"),
                ("keep", "term", "道德动机", "保留原文"),
                ("keep", "term", "镜头动机", "区分异义"),
            ],
        ),
        ("果园夜校讲义", "manual", [("keep", "markup", "两个星号（**）", "保留示例")]),
        (
            "雨棚下的印刷所",
            "essay",
            [("keep", "layout", "text-indent: 6em", "保留诗行缩进")],
        ),
        (
            "石橋雜記",
            "classical",
            [
                ("keep", "style", "莫忙，莫忙", "保留反复"),
                ("keep", "style", "喫茶去", "保留匾额"),
            ],
        ),
    ]
    for i, (title, genre, checks) in enumerate(controls, 1):
        (folder,) = ROOT.glob(f"{i:03}-*")
        metadata(folder, title, genre, "zh-Hant" if i == 8 else "zh-CN")
        path = folder / "samples/input/input.epub"
        if i in (2, 3):
            continue
        if i == 1:
            data = json.loads((folder / "expected.json").read_text("utf8"))
            checks = [("keep", "style", anchor, "保留原文") for anchor in data["keep"]]
            repairs = []
            categories = {
                "错字": "typo",
                "助词": "typo",
                "叠字": "duplicate",
                "姓名": "name",
                "地名": "name",
                "重复标点": "punctuation",
                "跨标签标点": "punctuation",
                "句末标点": "punctuation",
            }
            for change in data["changes"]:
                kind = change["category"]
                category = categories[kind]
                good, bad = change["replacement"], change["original"]
                if kind == "跨标签标点":
                    good, bad = "播放键。</em>", "播放键。</em>。"
                repairs.append((category, kind, good, bad))
        else:
            repairs = short_faults[folder.name]
        if checks:
            annotate(folder / "original.epub", [], checks)
        annotate(path, repairs, checks)


if __name__ == "__main__":
    main()
