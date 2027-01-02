# BookLint Agent 测试书库

| 目录 | 用途 |
| --- | --- |
| [synthetic/](synthetic/README.md) | 公开自制样书，用于功能回归、全量校对能力评测与演示。虚构声明仅适用于此目录。 |
| `real/` | 真实书籍及衍生样本，主要用于本地能力评测。已由 Git 忽略，请勿提交。 |

两个目录共用[数据集格式](../evaluation/README.md)。书籍编号在两个目录间必须唯一。
`<书籍编号>/original.epub` 是原书，`metadata.yaml` 可选。
`<书籍编号>/samples/<样本编号>/input.epub` 是测试副本，可附同目录的 `errors.json`。
例如 [灯塔来信](synthetic/001-lighthouse/README.md) 的原书编号是 `001-lighthouse`，问题版为 `001-lighthouse:input`。
自制书可附带构建源码和专用测试断言。上传时只提供待测 EPUB。
