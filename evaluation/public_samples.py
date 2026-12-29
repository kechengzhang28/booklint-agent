import sys
from pathlib import Path

sys.path.insert(0, str(Path("backend/tests").resolve()))
from booklint_eval.books import save
from booklint_eval.generate import damage
from fixtures.epub_factory import Case, make_book


def write(slug, title, chapters):
    folder = Path("cases/synthetic") / slug
    folder.mkdir(parents=True, exist_ok=True)
    data = make_book(Case(slug, title, chapters, "", 0, []))
    (folder / "original.epub").write_bytes(data)
    return data


data = write(
    "station",
    "雾中小站",
    [
        ["雾从河上升起。", "守站人林禾点亮了信号灯。"],
        ["林和收好了灯。", "末班车抵达了小站。"],
    ],
)
output, errors = damage(data, ["nav", "duplicate"], 1, [])
folder = Path("cases/synthetic/station")
(folder / "input.epub").write_bytes(output)
save(folder / "errors.json", {"errors": errors})
write(
    "long",
    "河口潮汐观测日志",
    [
        [
            f"第{i * 80 + j + 1}次观测，水位为{(i * 13 + j) % 23 + 10}厘米。记录员沿北岸检查木桩，确认航标完整后返回小站。"
            for j in range(80)
        ]
        for i in range(36)
    ],
)
