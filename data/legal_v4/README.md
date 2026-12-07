# 标准化法律语料（现行有效文本）

审核时点：2026-12-07。第二阶段已采用 MySQL + SQLAlchemy 替代原父存储，实施与验收结果见 [第二阶段报告](../../docs/MILVUS_KNOWLEDGE_UPGRADE.md)。当前运行接入与发布结果见 [第三阶段报告](../../docs/KNOWLEDGE_UPGRADE_PHASE3.md)。原 16 部法规切分实验数据另存 [chunk_size/](../../evaluation/chunk_size/)，不重做参数搜索。

来源：[yizhi-shi/labor-law-cn](https://github.com/yizhi-shi/labor-law-cn)，固定提交 `751786201059a55816177936c358f6419e6801a6`。感谢原仓库贡献者整理原始文件、Markdown 和结构化法条。上游数据按 [CC BY 4.0](LICENSE) 署名，处理代码许可证副本见 [LICENSE-CODE](LICENSE-CODE)。

本项目的变更包括官方效力与日期核验、地域标准化、部分废止款项剔除、附件分离、放假办法官方合并全文补充、原文父文档及带检索前缀的子块生成。校勘不回写上游；新增文本来源与修改依据均保留。

| 文件 | 用途 |
| --- | --- |
| [catalog.json](catalog.json) | 全部 781 个版本记录，保留原始元数据、官方状态、证据、审核结论、日期校勘、地域和允许的父文档哈希 |
| [provisions.json](provisions.json) | 通过门禁的完整原文父文档；不含失效款项及待核验附件 |
| [chunks.jsonl](chunks.jsonl) | 允许后续入库的检索子块；`original_text` 为原文片段，`text` 为前缀加原文 |
| [issues.jsonl](issues.jsonl) | 排除、待核验和单元级剔除记录，原因可重复出现 |
| [statistics.json](statistics.json) | 全量实测统计及长度分布 |
| [reviews.json](reviews.json) | 带证据哈希和具体操作的人工校勘记录；不是法规白名单 |
| [evidence/](evidence/) | 官方接口详情及网页/PDF 快照；HTTP 200 的挑战页不能作为审核通过依据 |
| [supplements.json](supplements.json)、[supplements/](supplements/) | 官方公布的放假办法完整现行文本及结构化八条 |
| [legacy_comparison.json](legacy_comparison.json) | 原六份文件与规范法规版本的去重对照，不复制旧文件或建立旧引用兼容数据 |
| [storage.json](storage.json) | 本批次 MySQL 数据库、Milvus 集合及验收状态；不是法规历史版本系统 |
| [persistence_audit.json](persistence_audit.json) | 两库实际全量实体与标准化语料逐字段比对结果 |
| [embedding_usage_v2.jsonl](embedding_usage_v2.jsonl) | 本阶段真实请求的供应商用量回执；不包含从原实验缓存复用的再次计费 |

`approved` 和 `approved_with_warnings` 允许形成父文档与子块；`pending` 和 `excluded` 均不得写库。当前合格 434 部，待核验 91 部，明确排除 256 个无效版本。官方当前状态、具体版本身份、修改关系、地域和正文为核心门禁；单纯缺公布或施行日期仅作警告，不能代替官方效力证据。未核验附件或异常单元隔离，目录明确标注部分收录。

`law_id` 直接复用上游 ID，官方补充文本使用独立命名空间。`provision_id` 是法规定义单元定位的确定性哈希，`chunk_id` 是父 ID、part、正文哈希的确定性哈希；不再生成 `version_id`。目录保留原始版本信息供离线审核，不提供历史版本检索。最终切分仍为 1000 字符、零重叠，依据真实对照实验选择。

司法解释（一）第三十二条父文档仅保留原第二款；没有将其改称原第一款。最低工资规定附件已与第十五条分离，因旧计算参数适用性尚待核验，本轮不生成附件父文档或子块。

原文恢复使用 `provision_id` 查找完整父文档。不得把 `text` 的检索前缀作为法规原文，也不得把单个长条子块作为完整法条。

复现命令（项目根目录，先安装锁定依赖）：

```powershell
uv sync --extra dev
.venv/Scripts/python.exe -m backend.ingest prepare --source D:/work/labor-law-cn-audit --as-of 2026-12-07
.venv/Scripts/python.exe -m backend.ingest validate
```

生成使用本地证据快照，不自动联网更新。确需重新核验时单独运行官方证据获取入口，并重新审核日期、修订和部分废止关系后重新生成：

```powershell
.venv/Scripts/python.exe -m backend.verify_legal_sources --source D:/work/labor-law-cn-audit
```

默认复用成功缓存；`--retry-failed` 只重试未取得官方 JSON 的记录，不能刷新已经成功缓存的效力结论。后续更新应使用新的证据目录和新的生成产物，不能把本次快照当成永久有效性保证。

数据治理基线和最终调整见 [审核与 ID 报告](../../docs/KNOWLEDGE_REVIEW_AND_IDS.md) 和 [切分实验报告](../../docs/CHUNK_SIZE_EXPERIMENT.md)。第一阶段的数量及日期拒绝策略已被后续结果取代，独立过程报告已清理，基线证据继续保留。
