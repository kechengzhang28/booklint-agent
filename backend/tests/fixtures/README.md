# EPUB 回归测试数据

在仓库根目录运行 `uv run --project backend pytest -q backend/tests/test_sample_books.py`。测试通过 `epub_factory.py` 在内存中构造 EPUB，无需预先生成文件。人工演练请使用 [完整案例](../../../cases/README.md)。

每本书的正文和预期结果存放在 `books/*.json`。chapters 按章节和段落排列，允许内联 XHTML。selected 使用从 1 开始的命中序号。07-limit 用模板生成 5001 条记录，08-missing 故意省略最后一个章节文件。

| 文件 | 书名 | 搜索词 | 预期结果 |
| --- | --- | --- | --- |
| 01-clean.json | 雨停之后 | ，， | 0 处，不改 |
| 02-typo.json | 候船室的钟 | 在见 | 1 处，改为“再见” |
| 03-comma.json | 灯塔来信 | ，， | 1 处，改为单个逗号 |
| 04-inline.json | 借风的人 | ，， | 1 处，保留强调标签内的逗号，删掉外侧逗号 |
| 05-context.json | 旧字模 | 桥下下游 | 2 处，仅把第一段改为“桥下游”，保留第三段引文 |
| 06-batch.json | 岛上三夜 | 。。 | 3 章共 4 处，一次提交，预期 3 个资源和 4 个段落变化 |
| 07-limit.json | 潮位观测簿 | 潮位 | 5001 条记录，正文搜索返回前 5000 条，truncated 为 true。限定 spine_index 为 6 可找到末条 |
| 08-missing.json | 缺页的航海日记 | ，， | 有 1 处命中，但第二章缺失，skipped 为 1。保留原书，拒绝修改 |

EPUBCheck 5.4.0 对 01 至 07 未报告错误或警告，08 有意缺少 EPUB/chapter-2.xhtml，预期 RSC-001。格式检查不判断错别字和标点。上述样书用于功能回归，不作为独立的模型质量评测集。
