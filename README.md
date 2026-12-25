# booklint-agent

本地 EPUB 检查与修复应用，正在开发中。当前支持单本 EPUB 只读预览、按阅读顺序切换章节和全文精确搜索。尚未接入自动校对、模型或持久化书库。

## Docker 部署

安装支持 Compose 2.20.2 或更高版本的 Docker。在仓库根目录首次部署时创建 `.env`，将 `POSTGRES_PASSWORD` 设置为随机密码。已有配置时跳过这一步。也可用下面的命令生成（文件已存在时拒绝覆盖）。

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
```

```sh
docker compose up -d --build --wait
docker compose ps
```

打开 [BookLint](http://127.0.0.1:18080) 或 [健康检查](http://127.0.0.1:18080/api/health)。在 `.env` 新起一行设置 `BOOKLINT_PORT=18081` 可更换端口，重新执行启动命令生效。当前版本没有登录功能，仅限本机访问。

- 应用容器以非 root 用户运行，前端由 FastAPI 托管。书库卷挂载在 `/data`，供后续使用。
- PostgreSQL 17 的服务名为 `db`，数据库名为 `booklint`，仅容器网络可访问。当前只部署数据库，尚无业务表或应用数据库连接。健康检查分别检测 HTTP 服务和数据库就绪状态。
- `POSTGRES_PASSWORD` 是数据库首次初始化时使用的管理员密码。请妥善保存，修改环境变量不会更新已有数据库中的密码。
- 使用 `docker compose logs --tail 100` 排查故障。使用 `docker compose down` 停止并保留数据卷。添加 `-v` 会删除数据卷。

## 源码启动（开发用）

准备 Python 3.12、uv、Node.js 24 或 26 和 pnpm 11.25.0。在仓库根目录执行以下命令。

```sh
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run --project backend --locked booklint
```

访问 [本地应用](http://127.0.0.1:8000) 查看连接状态。按 Ctrl+C 停止。下次启动只需最后一条命令。前端有改动时重新构建。

## 开发

- `backend/` 包含 Python 应用和测试。开发时在此目录运行 `uv run uvicorn booklint.app:app --reload`。
- `frontend/` 包含 React 和 TypeScript 界面。另开终端在此目录运行 `pnpm dev`，访问 Vite 输出的地址。开发服务器将 `/api` 请求代理至本机 8000 端口。
- Vite 构建时会清空并重新生成 `backend/src/booklint/static/`。该目录仅存放生成文件。

参阅[贡献指南](CONTRIBUTING.md)。

## EPUB 预览与修改内核

在首页选择 EPUB。浏览器将文件发送到当前服务的 POST /api/epub/inspect，服务在内存中解析，返回版本摘要和纯文本。界面编号为阅读顺序号与段落号（均从 1 开始）。搜索仅覆盖成功读取的 XHTML，未读取条目在章节列表中标记。预览不执行书内脚本，也不还原原书排版。

文件上限 64 MiB，最多 10000 个 ZIP 条目，解压总量上限 256 MiB。每个 XML 文档最多 8 MiB，解析预算共 32 MiB，最多 5000 个阅读条目和 15 万段。暂不支持加密书籍或自定义 XML 实体。

### 校验与导出

Docker 内置 EPUBCheck 5.4.0。源码模式下另需 Java，并将环境变量 `EPUBCHECK_JAR` 指向官方发行包中的 epubcheck.jar，保留相邻 lib 目录。校验过程使用临时副本，单次限时 60 秒。校验器不可用时仍可阅读，停止导出。

- 点击「用 EPUBCheck 校验原书」查看错误和警告，页面最多显示 50 条。
- 在重复标点复核区查看连续中文逗号、句号及上下文（前 100 个非重叠匹配）。确认后只合并选中的一对标点。每次从原书生成独立副本，不累计先前修改。
- 导出时回读全部正文并运行修订前后两次 EPUBCheck。修订版仍有错误、致命问题或新增警告时拒绝下载。警告按代码、消息及资源路径计数，不因行号变化而重复计入。

后端 `booklint.patch.apply_patch` 按版本、章节、段落、从零开始的 Unicode 字符偏移及原文校验单个补丁。支持 UTF-8 文本节点以及跨标签等长替换、删除和可定位到单节点的差异。修改章节会重新序列化，标签保留但不保证字节完全相同。拒绝签名、加密、未完整读取或无法确定跨标签格式归属的修改。HTTP 接口仅开放上述重复标点规则。

## 开发者工作台

打开 [工作台](http://127.0.0.1:18080/dev)，选择 EPUB，保留参数 `{}` 并运行只读工具 `inspect`。结果包括书籍版本、元数据、按阅读顺序统计的解析状态、资源数量、段落数和字符数。字符按成功提取的正文 Unicode 码点统计，包含空格和标点。最多列出 5 个异常条目。阅读条目与实际章节不一定一一对应。

工具耗时仅统计后端函数执行，总耗时还包括上传和响应处理。输出大小按格式化 JSON 的 UTF-8 字节数计算。历史仅保留在当前页面，切换文件后仍可点选旧结果，不会重新执行。页面刷新即清空。文件随执行请求上传，服务端不保存。

工作台的 `list` 工具可分页查看阅读顺序（spine）、OPF 声明的资源（resources）或未读取的阅读条目（exceptions）。例如 `{"view":"spine","offset":0,"limit":10}` 返回前十条。offset 从 0 开始，limit 默认为 20，最大 50。next_offset 为 null 表示已到末页。spine_index 始终从 1 开始，筛选后不重排。资源视图仅核对本地文件是否存在，不抓取外链，不能替代 EPUBCheck。

在 list 结果中展开「选择条目」，或直接调用 `read`。正文示例 `{"spine_index":1,"start":2,"limit":3}` 从第二段读取三段。源码示例 `{"path":"META-INF/container.xml"}` 按行返回文本，支持 UTF-8 和带 BOM 的 UTF-16，换行统一为 LF。路径必须是当前 EPUB 内部的文本文件，不访问外部文件。默认最多 10 段或行、4000 个字符，上限为 100 段或行、12000 个字符。续读时将返回的 next.start 和 next.column 覆盖原参数，column 是从零开始的 Unicode 码点偏移。next 为 null 表示读取完毕。
