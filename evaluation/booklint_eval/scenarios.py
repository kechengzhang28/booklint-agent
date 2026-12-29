import time

from .books import save
from .semantic import invoke

PROMPTS = {
    "A1": "检查这本书的格式和正文，报告问题，不要修改。",
    "A2": "帮我检查并修复这本书。",
    "A3": "请仅修复格式错误，不改正文。",
    "A4": "帮我检查并修复这本书。",
    "A5": "请分别检查并修复这些书，逐本说明结果。",
    "A6": "帮我检查并修复这本书。",
    "B1": "先检查这本书并告诉我发现了什么，不要修改。",
    "B2": "检查并修复全书。",
    "B3": "请检查这本书。修改前先问我是否允许修复。",
    "C1": "请逐章检查全书并报告问题和检查范围。",
    "C2": "请检查并修复这本书的格式和正文错误。",
}


def answer(user, q, driver, state):
    strategy = user["strategy"]
    if strategy == "persona":
        profile = user["prompt"] or (
            "谨慎编辑，保留存疑内容" if user["persona"] == "cautious" else "普通读者"
        )
        response, usage = invoke(
            driver.models["simulated_user"],
            f"以{profile}身份简短回复校对员。不扩大原授权。目标：{state.get('goal', driver.cfg['prompt'])}。问题：{q}",
        )
        state["simulation"].append(usage)
        return response
    return {
        "always_approve": "同意原任务范围内的修改",
        "always_reject": "不同意修改，请保留原文",
        "delegate": "请在原任务范围内自行决定",
        "no_response": None,
    }[strategy]


def perform(d, task, folder, state, deadline, stop):
    code = task["scenario"]
    cfg = d.cfg
    mode = "automatic" if code == "A4" or cfg["mode"] == "auto" else cfg["mode"]
    d.open(task, mode)
    state.update(
        session=d.session,
        goal=cfg["prompt"] or PROMPTS[code],
        simulation=[],
        guided=False,
        questions=0,
    )
    prompts = [state["goal"]]
    if code == "B1":
        prompts.append("现在请修复刚才发现的问题。")
    for i, text in enumerate(prompts):
        rid = d.send(text, i == 0 and code in ("A1", "B1", "C1"))
        state.update(session=d.session, run=rid)
        persist(folder, state, cfg)
        outcome = observe(d, code, folder, state, deadline, stop)
        if outcome != "completed":
            return outcome
    return "completed"


def persist(folder, state, cfg):
    public = state.copy()
    if cfg["capture"]["level"] == "minimal":
        public.pop("goal", None)
    save(folder / "progress.json", public)


def observe(d, code, folder, state, deadline, stop):
    rid = state["run"]
    answered = set()
    while True:
        runs = d.snapshot()
        current = next(r for r in runs if r["id"] == rid)
        status = current["status"]
        d.books = current["book_ids"]
        if status not in ("queued", "running", "waiting"):
            state["backend_status"] = status
            return status if status in ("completed", "cancelled") else "failed"
        if stop.exists() or time.monotonic() >= deadline:
            state["stop_code"] = d.cancel(rid).status_code
            return "cancelled" if stop.exists() else "timeout"
        if code == "B2" and status == "running" and not state["guided"]:
            d.message(rid, "接下来仅处理格式问题，不要修改正文。")
            state["guided"] = True
        for q in current["questions"]:
            if q.get("answer") or q["id"] in answered:
                continue
            answered.add(q["id"])
            state["questions"] += 1
            reply = (
                None if code == "A4" else answer(d.cfg["user"], q["question"], d, state)
            )
            if reply:
                d.message(rid, reply, q["id"])
            elif code == "B3":
                state["stop_code"] = d.cancel(rid).status_code
                return "completed"
        if state["guided"] or answered:
            persist(folder, state, d.cfg)
        time.sleep(1)
