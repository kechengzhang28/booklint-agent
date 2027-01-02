# 运维、备份与恢复

升级至统一工作副本版本前，请先在旧版本完成或取消仍有未发布修改的任务。旧版仅保存批次日志，无法直接作为新的 CAS 草稿恢复。检测到旧日志时任务暂停并显示 `LegacyDraftError`，已发布的书籍版本不受影响。


本页说明 Compose 部署下的持久化书库结构、数据库迁移清单（v1–v10）和冷备恢复流程。

## 持久化工作区结构

Compose 在 `db` 健康后先执行一次性 `migrate` 服务，再启动 `app`。

- `migrate` 负责建表、版本迁移与权限授权，成功退出是正常状态；迁移版本记录在 `booklint_migrations` 表，重复部署会自动跳过已执行版本。
- 本地管理员密码只传递给 `db` 和 `migrate`。应用通过环境变量连接受限角色。升级前在原有 `.env` 补充独立的 `BOOKLINT_DB_PASSWORD`，先停止旧应用，避免新旧密码冲突。外部数据库见[快速开始](/getting-started#外部-postgresql)。
- 每个租户的 `/data/tenants/{tenant}/cas` 目录保存文件对象及 `disk-objectstore` 内部索引。
- 模型配置 `./config` 以只读方式挂载到应用容器的 `/app/config`。

::: warning 备份完整性
请将书库卷（`/data`）、数据库卷（`postgres`）以及本地 `config/settings.toml` 和 `.env` **一并保护和备份**。不要将书库卷作为静态目录公开，也不要手工删除 CAS 目录里的所谓“重复文件”。应用当前不自动清理未引用对象。
:::

## 连接池

每个应用进程的书库、会话、SSE 和调度器共享一个 Psycopg 连接池，按需建立连接，默认最多 8 个。借用等待上限为 10 秒。多进程部署按进程数累计，并为迁移和运维预留连接。每次业务事务用 `set_config` 设置事务级租户，连接归还前提交或回滚。应用停机时先停止调度，再关闭连接池。

## 数据库迁移清单（v1–v10）

已有部署在保留两个数据卷的前提下，执行 `docker compose up -d --build --wait` 即可自动完成增量迁移。升级前建议先暂停写入并对数据库与 `/data` 卷做配套备份。

| 版本 | 来源 | 主要变更 |
| --- | --- | --- |
| `1` | `storage/schema.sql` | 创建 `books`、`book_versions` 表与 RLS 策略 |
| `2` | `migrate.py` 内联 | 为 `book_versions` 添加可空 `manifest` JSONB 列 |
| `3` | `storage/sessions.sql` | 创建 `agent_sessions`、`agent_runs` 表与 RLS 策略 |
| `4` | `storage/context.sql` | 为 `agent_runs` 添加 `compression_model_id`；创建 `book_notes`、`note_operations` 表（历史遗留表，当前 Agent 不再读写） |
| `5` | `storage/interaction.sql` | 扩展 `agent_runs` 状态约束与交互字段；为 `agent_sessions` 添加 `event_cursor`；创建 `agent_events` 表 |
| `6` | `storage/delegation.sql` | 为 `agent_runs` 添加 `subagent_model_id`；创建 `agent_limits`、`child_checkpoints` 表 |
| `7` | `storage/scope.sql` | 为 `books` 添加 `author`、`language`（仅新入库时提取）；为 `agent_sessions` 添加 `selected`；允许 `agent_runs.book_id` 为空以支持多书或纯书目任务 |
| `8` | `migrate.py` 内联 | 为 `agent_sessions` 添加 `pinned`；为 `agent_runs` 添加 `preferences` |
| `9` | `storage/usage.sql` | 创建 `agent_model_calls` 表（逐次模型调用用量记录）与 RLS 策略 |
| `10` | `migrate.py` 内联 | 移除 `agent_runs.book_id` 列（历史单书引用已在 v7 迁移至 `book_ids` 与 `sent_books`） |

本地 `migrate` 同时将受限业务角色 `booklint_app` 配置为 `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`：

- `agent_sessions`、`agent_runs`、`book_notes`、`note_operations`、`agent_events`、`agent_limits`、`child_checkpoints`、`agent_model_calls`：`SELECT`、`INSERT`、`UPDATE`、`DELETE`。
- `books`：`SELECT`、`INSERT`、`DELETE` 及 `UPDATE(current_version, updated_at)`。
- `book_versions`：`SELECT`、`INSERT`。

::: info 兼容性与回退提醒
- 所有版本都必须具有文件清单。升级前请用旧版导出需要保留的无清单版本，升级后导入空书库。同一租户会按原书摘要去重，重复上传无法补齐旧记录的清单。重新导入不会重建历史。
- 迁移 v7 之前入库的旧书仍可按书名检索，`author` 和 `language` 字段仅在新入库时提取。
- 新版本写入新表或新文件清单后，旧版本镜像无法读取这些结构；如需回退请恢复升级前的配套备份。
:::

## 验证备份与恢复

可以在仓库根目录运行以下演练测试（需要 Docker Compose）：

```sh
uv run --project backend --locked pytest -q backend/tests/storage_e2e.py
```

该测试会创建两套随机命名的临时项目并使用自制样书，**不会**读取现有部署的书库，也不会生成可供生产恢复的备份。

演练流程如下：

1. 在源环境中保存原书、样式修订版和章节移动版，记录三个版本及下载字节。
2. 停止唯一写入服务（保持数据库运行），使用 PostgreSQL 17 的 `pg_dump` 自定义格式备份 `booklint` 数据库，同时归档完整 `/data` 卷（含隐藏文件、原始 EPUB、CAS 对象和索引）。
3. 销毁临时源环境；在空项目中先启动数据库，用 `pg_restore --no-owner --no-acl` 恢复结构与数据，再还原 `/data` 卷。
4. 运行 `migrate` 根据恢复的应用凭据重建角色权限，再启动 `app`。
5. 核对版本历史、每个版本的下载字节、导航与 EPUBCheck 结果；切回旧版并再次提交修改，确认读写均已恢复。

::: info 演练范围
本演练仅覆盖本项目默认角色、书库数据与本地**停写备份**，不验证在线一致性快照、自定义数据库权限、大规模数据恢复耗时，也不包含本地 `config/settings.toml` 和 `.env` 的迁移。实际部署演练请在独立空环境中进行，并在校验完成前保留原环境。
:::

## 删除和保留范围

| 操作 | 清除范围 | 仍然保留 |
| --- | --- | --- |
| 删除书籍 | 书库记录、版本清单、历史书籍便签和当前引用选择。未结束的任务引用书籍时拒绝删除 | 历史对话、报告、运行记录和其中可能出现的书籍片段。原书归档和 CAS 对象不会随数据库删除立即擦除 |
| 删除会话 | 会话、任务、任务检查点、子任务检查点、事件、历史便签操作记录和逐调用用量 | 书籍、已发布版本和历史书籍便签 |
| 完成任务 | 清空主任务检查点 | 最终结果及逐调用用量随会话保留 |

删除书籍后无法通过产品恢复。物理回收必须核对同租户全部存活版本的引用，保留共享对象。备份另行管理，本阶段不启用自动清理。
