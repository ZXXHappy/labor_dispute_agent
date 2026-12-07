# 法规审核策略与 law_id 简化实施报告

> 本文保留审核和切分实验完成时的记录。父存储方案及“暂缓正式全量入库”的阶段状态已由 [MySQL 第二阶段报告](MILVUS_KNOWLEDGE_UPGRADE.md) 取代；434 部审核结果与三个 ID 不变。

日期：2026-12-07。本轮接续第一阶段数据治理和已开发的第二阶段组件，完成审核策略、标识、语料重建、父子持久化回归及 [真实切分实验](CHUNK_SIZE_EXPERIMENT.md)。**本文记录的阶段终点为暂缓正式全量 Embedding、Milvus 入库与运行切换；后续完成情况见页首第二阶段报告。**

## 1. 审核调整结果

使用项目外固定克隆 `D:/work/labor-law-cn-audit`，提交 `751786201059a55816177936c358f6419e6801a6`，生成时再次校验提交及工作区干净。没有重新采集上游、安装 Skill 或执行上游安装脚本。

| 指标 | 原始第一阶段 | 本轮最终 |
| --- | ---: | ---: |
| 上游记录 / 上游有效候选 | 780 / 524 | 780 / 524 |
| 官方补充完整文本 | 1 | 1 |
| 合格法规 | 279 | **434** |
| 其中 approved / approved_with_warnings | 279 / 0 | **278 / 156** |
| 待核验法规 | 246 | **91** |
| 明确排除历史 / 废止 / 未生效 | 160 / 93 / 3 | **160 / 93 / 3** |
| 全国 / 省级 / 市级合格法规 | 50 / 194 / 35 | **76 / 289 / 69** |
| 父文档 / 子块 | 13,208 / 13,211 | **19,233 / 19,237** |
| 法条 / 非条文段落父文档 | 13,151 / 57 | **19,123 / 110** |
| 原文字符总数 | 1,727,874 | **2,390,349** |

早期第一阶段的离线回归为 **199 passed、17 deselected，42.49 秒**，语料与读取模块专项 **35 passed，11.99 秒**；当时尚未执行真实 Milvus 验收。这些是历史阶段结果，后续全量入库与发布验收分别以 [第二阶段报告](MILVUS_KNOWLEDGE_UPGRADE.md) 和 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md) 为准。原第一阶段的独立过程报告已清理；其数量基线、排除原因及官方证据仍保留，旧日期拒绝策略和 `version_id` 设计不再作为运行规范。

原始 246 份待核验中，**仅因日期缺失被挡住的 143 份全部恢复**；另外恢复 12 份，合计 **155 份**。不是将 224 份缺施行日期与 124 份缺公布日期相加：这两个原因重叠，且有不少记录同时存在实质问题。原始基线快照见 [baseline.json](../data/legal_v4/review_adjustment/baseline.json)，155 份逐条恢复清单（含旧原因、现警告、隔离单元、证据和收录范围）见 [recovered.json](../data/legal_v4/review_adjustment/recovered.json)。

12 份其他恢复记录包括 3 份完成额外官方证据核对的全国文件，以及 9 份能够将异常附件、吞条或缺号与可靠主体分离的法规。原有最低工资规定因附件隔离警告从 approved 调整为 approved_with_warnings，并未失去原有 15 条合格正文；所以新警告数量不简单等于恢复数量。

### 核心门禁与警告的区别

核心条件仍要求上游为有效候选、有可靠官方现行版本证据、法规 ID/标题与版本对应、修订及部分废止关系闭环、地域准确、正文单元可核对。国家数据库 `sxx=3` 是必要证据之一，不能跳过版本身份和质量检查；同样接受政府、人社部、法院等官方来源的具体审核记录及证据哈希。

官方公布/施行日期缺失改为 `unconfirmed_promulgated` / `unconfirmed_effective` 警告。核心通过且有警告时为 `approved_with_warnings`，允许生成语料。不得以网站转载日期填法律日期；上游日期缺失但对应官方版本明确给出日期时记录补全依据。非空日期与官方版本不一致仍需解决，未来日期、历史版本和效力不明仍阻断。

当前合格法规中 149 份缺规范化官方施行日期、52 份缺规范化官方公布日期；这些缺失已显式保留，不影响 law_id。元数据警告不是免审核通道。

单元级处理包括重复/异常条号、附件误入末条、未识别下一条被前条吞入、表格及严重异常单元。无法可靠校勘则隔离，不猜条号、不补造正文。缺号警告明确标注未完整收录。**非条文附件跨多个段落时，其后所有附件段落持续隔离**，已补专项回归，避免附件尾部重新进入主体正文。

全部目录记录自动隔离单元 38 个，其中合格法规隔离 15 个；另有最低工资附件 3 单元人工排除，以及劳动争议解释（一）1 款明确失效内容删除。这些口径不同，不能直接相加成“排除法规数”。合格目录中 **13 部为部分收录**，不宣称这些法规全文完整；每个输出父文档自身仍是完整的有效法条/原文单元。

### 关键官方核对

| 对象 | 核对及结果 |
| --- | --- |
| 劳动合同法、劳动法、实施条例、劳动争议解释（一）（二） | 既有官方具体版本证据继续复用；另检查官方现行法律目录及最高法公布版本。未发现需要替换当前合格版本的新修订 |
| 解释（一）第三十二条 | 依 [最高法解释（二）第二十一条](https://www.court.gov.cn/fabu/xiangqing/472691.html)，自 2025-09-01 删除原第一款；父文档与所有子块均不含被删除内容，原第二款不重编号 |
| 工资支付暂行规定、最低工资规定、不定时与综合工时审批办法 | 保留既有官方全文核验；最低工资附件旧参数适用关系未闭环，继续排除 3 个附件单元，不通过警告放行 |
| 工资集体协商试行办法 | [北京市政府正文页](https://www.beijing.gov.cn/zhengce/zhengcefagui/qtwj/201705/t20170522_781175.html)明确有效，26 条逐条对照；不将页面 2017 转载日期当成法规日期 |
| 企业职工带薪年休假实施办法 | [人社部官方 PDF](https://www.mohrss.gov.cn/xxgk2020/gzk/gz/202112/P020211229590352867273.pdf)共 **19 条**，全部条文对比通过；仅忽略版面空白、NFKC 和 PDF 抽取的独立 X 标记；[2026 年政府转载人社部解答](https://www.beijing.gov.cn/fuwu/bmfw/sy/jrts/202604/t20260413_4580933.html)佐证仍在适用。已纠正此前审核笔记写成18条的错误 |
| 关于确立劳动关系有关事项的通知 | [广州人社2026现行政策汇编通知](https://rsj.gz.gov.cn/ywzt/ldgx/ldlscjg/ldgx/content/post_10801483.html)与[北京人社附载全国原文](https://rsj.beijing.gov.cn/xxgk/2024zcwj/202409/t20240905_3791004.html)交叉核对；不混入北京转发文件的地方补充。保留上游标点/署名排印差异，未冒称与官方转载逐字节相同 |
| 全国年节及纪念日放假办法 | 保留第一阶段从[中国政府网](https://app.www.gov.cn/govdata/gov/202411/12/521605/article.html)补充的完整现行八条，不重复下载、不使用修改决定冒充完整法规 |

发现三条已有专项记录引用了尚未落盘的网页证据时，生成门禁先拒绝，随后重新获取官方页面保存快照，重新计算哈希并核对，未绕过证据检查。原始 PDF/网页、来源和校勘笔记均保留在 [evidence/](../data/legal_v4/evidence/) 及 [reviews.json](../data/legal_v4/reviews.json)。

第二阶段此前已经对 445 份国家数据库候选执行同日独立刷新：330 成功、115 被 HTTP 302/WAF 挑战阻断；成功记录的状态、版本 ID、标题、日期和相关修改文件均未变化。103 份当前合格法规的刷新受阻，继续使用第一阶段同日保存的成功官方快照，未把挑战页当作效力证据。详见 [official_refresh.json](../data/legal_v4/review_adjustment/official_refresh.json)。**这不是对所有法规完成实时逐字校勘或穷尽修订的保证**；正式发布前仍需确认审核时点及更新情况。

### 剩余待核验

| 实质原因（可能重叠） | 待核验记录数 |
| --- | ---: |
| 官方现行效力/正文版本审核未闭环 | 71 |
| 官方状态未明确为现行有效 | 12 |
| 部分效力关系未解决 | 4 |
| 相关修改文件未审定 | 3 |
| 地方实际适用范围未确认 | 3 |
| 官方 ID/标题身份不匹配 | 2 |

完整 91 份及原因见 [remaining_pending.json](../data/legal_v4/review_adjustment/remaining_pending.json)。已重点补查仍未收录的《集体合同规定》《企业经济性裁减人员规定》《违反〈劳动法〉有关劳动合同规定的赔偿办法》：找到部分现行目录/官方转载，但[人社部清理通知的官方转载](https://rsj.sh.gov.cn/trlzyhshbzbgz_17256/20200617/t0035_1388285.html)曾提示与劳动合同法不一致并拟修订；缺少具体条款适用关系或可靠完整版本核验时不仓促放行。该“拟修订”提示不等于已经废止，故继续待核验。证据和判断见 [core_followup.json](../data/legal_v4/review_adjustment/core_followup.json)。

## 2. 三级标识与简单更新方式

| 标识 | 规则 | 保存位置 |
| --- | --- | --- |
| law_id | 直接取上游 `id`，无重复哈希 | 目录、父文档元数据、Milvus 子块 |
| provision_id | SHA256(UTF-8 紧凑 JSON 数组 `["provision", law_id, locator]`) | SQLite 父键、所有对应子块 |
| chunk_id | SHA256(UTF-8 紧凑 JSON 数组 `["chunk", provision_id, part, SHA256(original_text)]`) | Milvus 主键 |

JSON 数组提供无歧义字段编码；不将名称或公布日期作为唯一标识。`locator` 使用真实 `article:n`、`paragraph:n` 等来源定位，不伪造条号。相同输入重复生成 ID 和语料一致；父文档 ID 与日期无关，正文改变会影响对应子块 ID。law_id 标识上游具体记录，不承诺跨上游不同修订记录永久不变。

官方补充放假办法使用独立命名空间 **`official:gov-cn:521605:consolidated`**，基于官方公布页唯一记录号，不以法规名称/日期拼接作为身份。映射为逻辑来源文件名时仅替换冒号，官方原始链接另存 `source_url`。

`version_group`、原始状态和原始日期仍在 catalog 的 raw_metadata 中用于离线新旧版本识别。多份候选同时声称同一法规现行时不凭遍历顺序放行；生成器阻断歧义，独立门禁也拒绝同时出现多个现行记录。没有新增历史查询、多版本共存或效力区间数据库。

`generation` 仍保留：它是 catalog/父文档/子块/问题清单的文件内容摘要，用于保证 SQLite 与 Milvus 来自**同一审核批次**，不是法规版本 ID 或历史演化管理。法规修订时重新审核、生成和重建对应知识库，不在正式集合内保留历史文本。

## 3. 源码及组件调整

| 文件 | 实际职责与修改 |
| --- | --- |
| [legal_corpus.py](../backend/app/service/legal_corpus.py) | approved_with_warnings、日期警告、单元隔离、law_id 及无歧义父子哈希、同法当前记录去重、独立效力/证据/原文恢复门禁；同一官方 RCS 支持显式实验长度 |
| [knowledge.py](../backend/app/service/knowledge.py) | 新版 Schema 与父子业务元数据改为 law_id；名称目录接受两种合格状态；保留原生混合检索、Rerank、地域过滤、同步/异步和官方父文档恢复薄适配 |
| [legal_storage.py](../backend/app/service/legal_storage.py) | 保留官方 SQLStore + create_kv_docstore，独立 SQLite，同步/异步按需读取，batch=100，拒绝不同审核批次混用；无自定义 ORM 或序列化 |
| [legal_ingestion.py](../backend/app/service/legal_ingestion.py) | 写入字段及独立实体验收改为 law_id；既有有限并发、有限重试、批量、稳定主键、缓存及中断续传保留，本轮未执行正式全量路径 |
| [ingest.py](../backend/ingest.py) | prepare/validate 离线；付费 ingest 和持久化 audit 为显式命令，默认流程不扫描旧法律文件 |
| [document_parser.py](../backend/app/service/document_parser.py)、[law_parser.py](../backend/app/service/law_parser.py) | 保留已完成的职责拆分：通用 PDF/DOCX/TXT 解码与文字读取独立；法律名称/条号及必要旧兼容解析独立；未开发上传接口 |
| [test_legal_corpus.py](../tests/test_legal_corpus.py)、[test_legal_storage.py](../tests/test_legal_storage.py) | 新审核策略、日期补全/不影响 ID、三组无损切分、附件连续隔离、全量产物污染拦截、字节稳定；真实 SQLite 重启、1102键重复写入、同步/异步官方 Retriever 排序去重 |
| [test_flow.py](../tests/test_flow.py) | 删除已下线“默认扫描文件并继续入库”的 CLI 测试；其解析能力由 document_parser 测试保留，新 CLI 离线门禁测试迁到语料测试；其余旧运行依赖集成回归保留 |
| 原切分实验脚本（已退役） | 实验原始输入、结果和回执继续保存；SQLStore/MultiVectorRetriever 执行代码已移除，当前检索回归使用 [evaluate_legal_v4.py](../backend/evaluate_legal_v4.py) |
| [README](../README.md)、[语料说明](../data/legal_v4/README.md)、[原六份去重对照](../data/legal_v4/legacy_comparison.json) | 更新当前阶段边界、默认入口与 law_id，不再把旧文件流程当成新版默认能力 |

保留已引入依赖：`langchain-text-splitters==1.2.0`、`langchain-community==0.4.2`、`langchain-classic==1.1.0`（锁定依赖见 [uv.lock](../uv.lock)）；使用官方 Document、SQLStore、Document Store 和 MultiVectorRetriever。没有引入新调参框架或法规关系数据库。`langchain-community` 安装包目前发出 sunset 警告，依照用户明确指定组件继续使用，其未来迁移不在本轮扩展。

## 4. 全量产物与验收

已重新生成 [catalog.json](../data/legal_v4/catalog.json)、[provisions.json](../data/legal_v4/provisions.json)、[chunks.jsonl](../data/legal_v4/chunks.jsonl)、[issues.jsonl](../data/legal_v4/issues.jsonl)、[statistics.json](../data/legal_v4/statistics.json)。最终集中参数仍为 **1000 字符、零重叠**，依据真实实验的同等效果及较少子块选择。

| 长度口径 | P50 | P95 | P99 | 最大 |
| --- | ---: | ---: | ---: | ---: |
| 完整父文档正文 | 103 | 287 | 406 | 1541 |
| 子块原文 | 103 | 287 | 406 | 991 |
| 带上下文前缀文本 | 135 | 322 | 440 | 1030 |

最长检索文本 UTF-8 为 2,971 字节，未超过新版 text 字段 65,535 字节预算。短条直接输出一块，不合并不同法条。前缀独立保留，所有子块按 part 拼接可无损恢复父原文。

独立全量门禁确认：law_id 唯一且等于原始 ID；无 version_id 正式业务字段；无重复主键、孤立子块或缺失父块；父子法规、地域、正文与审核目录一致；未审核记录进入父文档数为零；官方证据哈希和具体版本身份全部复查；部分失效款项及待核验单元不在父子语料。摘要见 [independent_audit.json](../data/legal_v4/review_adjustment/independent_audit.json)。

测试结果：**全套 230 项通过**（含 16 项真实 Milvus 运行兼容回归）。最后补充“上游日期缺失可由同一官方记录补全”的用例和最终语料重建后，治理、解析及存储专项 **51 项通过**，含再次完整生成后五份文件逐字节一致。实际三组 Milvus 实验所有 SQLite 键、Milvus 实体/索引、父文档恢复、地域与真实 Rerank 验收通过，见 [切分报告](CHUNK_SIZE_EXPERIMENT.md)。

首次离线回归有 5 个本地 HTTP 超时测试被环境代理影响，设置本地 NO_PROXY 后全套通过；没有为适应代理改动业务超时逻辑。唯一保留警告为上述官方 SQLStore 所在依赖的 sunset 提示。

## 5. 测试资源清理与保留边界

检测到此前第二阶段仅完成 19 父文档/22 子块的 v4 演练，尚未全量入库。核对运行配置不指向它、集合 generation、Schema 和实际 22 实体、SQLite 单 namespace 19 键后，删除旧 ID 的测试集合 `labor_law_v4_1024`、测试父库 `data/legal_v4/provisions.db`、旧 storage 状态和测试验收文件；删除四份旧测试向量数组。先存下旧演练状态和费用证据，原请求回执保留为已失效演练记录，不供新版检索使用。

清理记录见 [resource_cleanup.json](../data/legal_v4/review_adjustment/resource_cleanup.json) 和 [superseded_pilot.json](../data/legal_v4/review_adjustment/superseded_pilot.json)。新 law_id 的三组 SQLite 均在独立实验目录，正式父库将与最终全量批次一同构建，避免与旧键混用。

正式服务仍使用 `labor_law_v3_1024`，本轮没有切换运行配置，因此没有删除对应集合或运行依赖，也没有清理其他任务创建的 timeout_demo 集合。原六份文件未恢复、未重新下载、未重新入库。它们不参与新版标准化流程。

案件数据库和 LangGraph Checkpoint 没有修改：只读核对仍为 cases=11、case_turns=5、case_commits=4、checkpoints=205。保留聊天、审核原件、许可证、署名、上游提交与校勘记录。未开发材料上传、Agent 地域识别、多争议规划、Corrective RAG 或新计算工具，未改 LangGraph 拓扑。

## 6. 下一步

本轮停止于标准化语料与真实小规模实验。待确认后才继续第二阶段正式全量 SQLStore 持久化、Embedding、v4 集合入库及独立全量实体验收；运行接入与旧运行资源最终下线仍需第三阶段发布。91 份待核验不因本次数量增加而自动放行，官方刷新被阻断、历史规章与新法关系及部分收录范围均继续显式保留。
