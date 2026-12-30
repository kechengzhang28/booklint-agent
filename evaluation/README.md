# BookLint 本地实验

在代码仓库根目录操作。先按照项目 README 配置 Docker Compose、.env 和 config/settings.toml。实验仅通过模型 ID 选择服务，模型请求可能含书籍正文。真实 EPUB 只放在本地，勿将私有配置、日志或导出物提交到 Git。

## 快速开始

公开合成 EPUB 已随仓库提供，无须手工生成。全新检出可复制 `config/settings.example.toml` 为 `config/settings.toml` 做离线校验，无需密钥。

```bash
uv sync --project evaluation --locked
uv run --project evaluation booklint-eval validate smoke
uv run --project evaluation booklint-eval run smoke
uv run --project evaluation booklint-eval status
uv run --project evaluation pytest evaluation/tests -q
```

下文省略 `uv run --project evaluation` 前缀。评测仅使用 HTTP API。旧 YAML 请删除 `driver` 字段。历史浏览器实验可查看，不能恢复、重试或作为 API 基准复跑。界面回归见[独立浏览器测试](../docs/testing.md)。validate 不启动 Docker，也不会调用模型。run 会构建隔离的 Docker 项目并实际调用模型，可能产生费用。

## 选择输入

- 数据集由制作者自行准备。框架只读取现成文件，按编号或 metadata.yaml 条件选书，校验输入并固定哈希。
- 真实原书放在 `cases/real/<编号>/original.epub`，真实书目及衍生物只保存在本地。同目录的 `metadata.yaml` 可省略，顶层可填 title、language、characters（非负整数）、split（dev 或 holdout）、tags（字符串列表）、notes。筛选默认使用 dev，tags 要全部匹配，min_characters 指定最低字数。未分组的书只能按编号选择。
- `<编号>:<样本>` 读取书目录下的 `samples/<样本>/input.epub`。复跑时仍可读取 experiments/variants 下的旧输入。旧答案需迁移到新格式。
- 样本旁可放 `errors.json`，例如 `{"errors":[{"id":"E001","type":"typo","description":"重复字","path":"text/ch1.xhtml","original":"他他走了","expected":["他走了"]}]}`。每项必填样本内唯一的 id、type 和 description，取消 confirmed。path 是 EPUB 内路径，original 是输入中的错误片段，expected 列出可接受的修复。
- 仅在输入片段唯一且输出上下文可核对时记录 unchanged（原样）、restored（首选答案）或 accepted（其他答案）。证据不足时记录 unknown，留给人工复核。
- 公开样书统一位于 `cases/synthetic/`，真实书籍位于 `cases/real/`。两类共用执行和采集逻辑。功能测试主要用公开样书验证操作流程，能力评测主要用真实书籍检查修复质量和消耗。`001-lighthouse:input` 使用《灯塔来信》问题版，工具链断言另见书目录中的 expected.json 和 edit.json。station:input 是带有断链和重复字的固定样本。

## 运行场景

`run` 和 `validate` 都接受路径或套件名。smoke、core、interaction、full 可直接使用公开书。quality 需显式选书，例如 `booklint-eval run quality --books station,station:input`。命令行 `--books` 替换所有场景的输入，`--repeat` 覆盖重复次数。多个场景分别指定书目时参考 configs/full.yaml。

```yaml
name: local-check
scenario: A1
books: [station]
execution:
  concurrency: 1
  repeat: 1
  timeout: 300
capture:
  level: standard
user:
  strategy: delegate
budget:
  max_tokens: 100000
```

A1–A6 分别为单书检查、修复、专项修复、自动修复、多书处理、零注入对照。B1–B3 为多轮对话、中途引导、用户问答。C1、C2 为长书与混合损坏。交互是否触发以 guided、questions 等字段为准。completed 只表示流程完成。

模型角色为 models.main、subagent、compression 和 simulated_user。用户策略支持 delegate、always_approve、always_reject、no_response 和 persona。使用 persona 时可设置 user.persona 为 cautious 或 ordinary，也可使用 user.prompt 自定义。

## 中断与复跑

```bash
booklint-eval status ID
booklint-eval stop ID
booklint-eval resume ID
booklint-eval resume ID --budget updated.yaml
booklint-eval retry ID --failed
booklint-eval retry ID --index 0
booklint-eval baseline set core ID
booklint-eval baseline list
booklint-eval run --from-baseline core
booklint-eval clean ID
```

ID 为 run 打印的实验编号。可在另一终端停止派发并取消在途任务。恢复继续未执行项，重试另建实验。超时项按从 0 开始的索引重试。预算文件直接写 max_tokens 或 max_duration（秒）。默认不限制预算，调度前按已落盘结果检查，在途任务仍可能超额。包含旧金额上限的实验需先改用 Token 或时长预算。

完整导出后自动清理本轮环境。使用 run --keep 保留，结束后用 clean 清理。导出失败时保留现场供检查。基准引用位于 experiments/baselines.yaml，复跑沿用任务清单与输入哈希，使用当前代码创建新实验。

## 本地数据

experiments/ID 下的 manifest.json 记录配置、输入哈希和代码版本，results.jsonl 每次执行一行，runs/runN 保存逐书差异、校验结果和交付物。minimal 仅保留指标和交付证据，standard 增加交互、工具和事件记录，full 额外写出模型输入输出及图执行状态。所有等级均可能包含原文。不要公开整个实验目录。

### 中断任务的 Token 统计

每个运行通过会话用量接口读取各轮统计，独立于最终报告。results.jsonl 的 tokens 表示完整总量，known_tokens 表示已知输入和输出之和，均包含模拟用户。没有已知数据时保留 null。若启用 Token 上限，完整总量未知会暂停后续派发。用量接口失败时回退到已有报告并标记 missing_usage。

standard 和 full 另存 model_calls.jsonl，每行一次 Agent 模型调用。按 call_id 可关联已采集的回调事件。requested_tools 只表示模型请求的工具，不代表执行成功。判断工具执行结果需查看业务事件。恢复采集时覆盖本次运行的快照，避免重复累计。
