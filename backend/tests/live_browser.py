"""Opt-in browser acceptance. Use only against a disposable local Compose instance."""

import os
import re
from uuid import uuid4

from fixtures.epub_factory import Case, make_book
from fixtures.mixed_damage import Fault, damage
from live_review import contents
from playwright.sync_api import expect, sync_playwright


def main():
    url = f"http://127.0.0.1:{int(os.environ['BOOKLINT_E2E_PORT'])}"
    clean = make_book(
        Case("fog", "雾中小站", [["雾从河上升起。"], ["末班车抵达了小站。"]], "", 0, [])
    )
    original = damage(
        clean, (Fault("nav", "EPUB/nav.xhtml", b"chapter-2.xhtml", b"lost.xhtml"),)
    )
    title = "校对 " + uuid4().hex[:6]
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(12000)
        page.on("pageerror", lambda e: print("page error", str(e)[:200]))
        page.goto(url)

        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        button("添加书籍").click()
        page.get_by_text("上传 EPUB", exact=True).click()
        page.locator('input[type="file"]').set_input_files(
            dict(name="fog.epub", mimeType="application/epub+zip", buffer=original)
        )
        expect(page.locator(".chips")).to_contain_text("雾中小站")
        page.get_by_label("描述任务").fill(
            title
            + "。先调用 check 检查格式，再修复目录中失效跳转，仅修复此处。直接使用 preview_source，不委派。"
        )
        button("发送").click()
        page.locator(".agent-pane").wait_for()
        page.reload()
        page.locator("nav").get_by_text(title).click()
        page.locator(".agent-turn .ant-tag").filter(
            has_text=re.compile("已完成|已暂停")
        ).first.wait_for(timeout=240000)
        button("查看修改").wait_for(timeout=15000)
        with page.expect_download(timeout=30000) as event:
            button("下载 EPUB").click()
        assert contents(event.value.path().read_bytes()) == contents(clean)
        with page.expect_download() as event:
            page.get_by_text("下载 Markdown 报告").click()
        assert "雾中小站" in event.value.path().read_text(encoding="utf8")
        button("查看修改").click()
        expect(page.locator(".delta").first).to_contain_text("nav.xhtml")
        button("恢复到基准版本").click()
        button("确认恢复").click()
        expect(page.get_by_role("status")).to_contain_text("已恢复")
        page.mouse.click(12, 12)
        page.get_by_role("dialog").wait_for(state="hidden")
        button("允许修复").click()
        page.get_by_label("描述任务").fill(
            "仅检查。请使用 check 检查格式，简短报告，不修改，不委派。"
        )
        button("发送").click()
        page.locator(".agent-turn").nth(1).get_by_text(
            "已完成", exact=True
        ).first.wait_for(timeout=240000)
        expect(page.locator(".agent-turn").nth(1)).to_contain_text("仅检查")
        session = next(
            s
            for s in page.request.get(url + "/api/sessions").json()
            if s["title"].startswith(title)
        )
        runs = page.request.get(
            url + "/api/sessions/" + session["id"] + "/snapshot"
        ).json()["runs"]
        assert runs[1]["mode"] == "report" and runs[1]["result"]["version"] is None
        book_id = runs[0]["book_ids"][0]
        assert (
            page.request.get(f"{url}/api/books/{book_id}/download").body() == original
        )
        assert len(page.request.get(f"{url}/api/books/{book_id}/versions").json()) == 2
        page.context.set_offline(True)
        warning = page.get_by_text("事件流已断开", exact=False)
        warning.wait_for()
        page.context.set_offline(False)
        warning.wait_for(state="hidden", timeout=20000)
        button("书籍管理").click()
        button("书架视图").click()
        page.locator(".shelves .bookitem").first.wait_for()
        page.set_viewport_size({"width": 390, "height": 800})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        browser.close()
        print(
            "OK upload, chat, reload, repair, export, report, comparison, restore, shelf"
        )


if __name__ == "__main__":
    main()
