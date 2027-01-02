# BookLint 本地实验

在代码仓库根目录操作。先按照项目 README 配置 Docker Compose、.env 和 config/settings.toml。实验仅通过模型 ID 选择服务，模型请求可能含书籍正文。真实 EPUB 只放在本地，勿将私有配置、日志或导出物提交到 Git。

## 快速开始

评测包与后端共享根目录的 uv Workspace。根目录的 `uv.lock` 统一锁定依赖，开发环境位于根目录的 `.venv`。

公开合成 EPUB 已随仓库提供，无须手工生成。全新检出可复制 `config/settings.example.toml` 为 `config/settings.toml` 做离线校验，无需密钥。

```bash
uv sync --project evaluation --locked
uv run --project evaluation booklint-eval validate benchmark
uv run --project evaluation pytest evaluation/tests -q
```

下文省略 `uv run --project evaluation` 前缀。评测仅使用 HTTP API。旧配置和历史实验仅供人工查阅。界面回归见[独立浏览器测试](../docs/testing.md)。validate 不启动 Docker，也不会调用模型。run 会构建隔离的 Docker 项目并实际调用模型，可能产生费用。

## 选择输入

- 数据集由制作者自行准备。框架只读取现成文件，按编号或 metadata.yaml 条件选书，校验输入并固定哈希。
- 真实原书放在 `cases/real/<编号>/original.epub`，真实书目及衍生物只保存在本地。同目录的 `metadata.yaml` 可省略，顶层可填 title、language、characters（非负整数）、split（dev 或 holdout）、tags（字符串列表）、notes。筛选默认使用 dev，tags 要全部匹配，min_characters 指定最低字数。未分组的书只能按编号选择。
- `<编号>:<样本>` 读取书目录下的 `samples/<样本>/input.epub`。
- 原书或样本旁可放 `errors.json`，例如 `{"errors":[{"id":"E001","type":"typo","description":"重复字","path":"text/ch1.xhtml","original":"他他走了","expected":["他走了"]}]}`。每项必填样本内唯一的 id、type 和 description，取消 confirmed。path 是 EPUB 内路径，original 是输入中的错误片段，expected 列出可接受的修复。
- 仅在输入片段唯一且输出上下文可核对时记录 unchanged（原样）、restored（首选答案）或 accepted（其他答案）。证据不足时记录 unknown，留给人工复核。
- 公开样书统一位于 `cases/synthetic/`，真实书籍位于 `cases/real/`。两类共用执行和采集逻辑。用合成书筛选候选，再用独立样本和真实书复核。`001-lighthouse:input` 使用《灯塔来信》问题版，工具链断言另见书目录中的 expected.json 和 edit.json。`002-station:input` 是带有断链和重复字的固定样本。

## AI 能力全量评测

所有 Agent 行为改动使用同一份 [benchmark](configs/benchmark.yaml)。固定 14 本[合成书](../cases/synthetic/README.md)的问题版、同一条用户指令、标准模式与修复权限，每本独立运行一次。对照原书和答案只用于事后核对。002 和 003 留给功能与压力测试。真实书籍另做最终验证。

用 `booklint-eval validate benchmark` 离线检查配置。确认模型与预算后，手动执行 `booklint-eval run benchmark`。基线与候选保持模型、输入哈希、并发及压缩设置一致。保存每本的结果、总 Token、耗时与缓存命中。重要结论复跑完整套件。未完成的轮次标记为不完整，缺失任务补齐前不做全量结论。

每轮仅冻结所用输入对应的 errors.json。答案中的 action 是验收要求，旧标注省略时沿用原有逻辑。

| action | 判读 |
| --- | --- |
| repair | restored、accepted 计作命中，unchanged 计作漏修，unknown 人工核对 |
| keep | preserved 表示定位片段保留，changed 表示源码片段已消失，须结合实际差异确认误改 |
| report | 同时检查原文保留和 report_review 中的报告。须列出两处位置、上下文与存疑原因。summary_match 只提示字面命中 |

各类单列分母，先逐书比较相同植入，再汇总。人工复核 unknown 与额外差异，区分等效标记和文字修改。记录正确修复数、确认误改数、保护项保留数、报告达标数、未决数及有效运行次数。失败、导出失败和采集不完整单列，不能当作零误改。只对同一任务口径比较报告率。

## 实验配置

三个公共预设中，`benchmark` 评估整体校对能力，`smoke` 和 `full` 分别验证基本流程和完整功能。以下是功能实验示例，本地 YAML 放在 `experiments/configs/`。以下配置从同一会话发送两轮消息。

```yaml
name: follow-up
execution: {concurrency: 1, repeat: 1, timeout: 3600}
tasks:
  - name: repair
    books: ["002-station:input"]
    interaction: multi_turn
    messages: ["先检查，不修改。", "修复刚才发现的问题。"]
```

顶层可指定 `models.main`、`models.subagent` 和 `models.compression`。任务字段固定在各任务内。

- `books` 为编号列表或筛选条件。默认 `grouping: separate`，改为 `together` 可在单次运行中引用多书。每组独立重复。
- `interaction: single` 只接受一条消息。`multi_turn` 等待上一轮完成，`steer` 在当前任务的每个新工具开始事件追加一条消息，两者至少两条。
- `permission` 为 repair（默认）或 report。`mode` 为 standard（默认）、auto 或 writing。
- `user.strategy` 可选 delegate（默认）、always_approve、always_reject、no_response 或 custom。只有 custom 需要 `user.reply`。
- 超时单位为秒。没有实验级费用上限，额度由外部网关管理。

## 进度与复跑

`run` 输出实验目录名。用 `status` 查看进度，`stop <目录名>` 停止，`resume <目录名>` 接续未结束的实验。结束并完整采集后自动清理容器和卷。现场异常时保留。`clean <目录名>` 仅清理已结束且导出完整的环境。

`rerun <目录名>` 在新目录执行原清单，附加 `--failed` 只复跑 failed、timeout 和 interrupted。输入哈希与答案快照固定，代码和部署模型按当前环境解析。无自动重试。

## ChatGPT 订阅与缓存诊断

按[本地订阅配置](../docs/getting-started.md)完成登录。仅当实验清单中有 `chatgpt` 模型时，评测容器才会挂载外部授权卷。只在主 Agent 使用订阅时，请在实验的 `models` 中分别指定 `main`、`subagent` 和 `compression`，避免后两者默认跟随主模型。

`trace.jsonl` 的 `model.prefix` 事件按同一客户端的 `run` 分组，`request` 从 1 开始。对比最终请求中 `input` 的前后条目数（`previous`、`current`）和开头连续一致的条目数（`common`）。`options_unchanged` 表示工具定义等其他请求参数是否与前次一致，首轮为空。这些计数无法证明服务端命中缓存，实际命中量见 `model.usage`。该诊断不写入正文、哈希值或认证信息，已有完整评测轨迹仍须保密。

## 本地数据

实验目录包含 manifest.json、state.json、results.jsonl 以及可选的 answers/。每次运行在 runs/ 下保存 progress.json、events.jsonl（业务事件及对话快照）、trace.jsonl（消息字典、调用与用量）和 books/ 下的逐书结果。可用 `booklint.agent.local_trace.records(path)` 顺序还原追踪。仅在字节变化时另存 output.epub。文本命中只是核对线索，最终质量由人工判断。
