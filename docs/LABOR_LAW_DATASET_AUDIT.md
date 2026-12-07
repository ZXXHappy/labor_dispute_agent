# labor-law-cn 源码调研、数据审计与知识库适配设计

审计日期：2026-12-07。审计基线为上一阶段的[领域解耦审计](./DOMAIN_DECOUPLING_AUDIT.md)和当前真实源码。官方仓库：[yizhi-shi/labor-law-cn](https://github.com/yizhi-shi/labor-law-cn)；浅克隆目录为 `D:/work/labor-law-cn-audit`，位于本项目外；`origin` 为官方 HTTPS Git 地址，`--depth 1` 成功，`is-shallow-repository=true`。固定提交 **`751786201059a55816177936c358f6419e6801a6`**，提交时间 2026-11-10T11:56:44+08:00，提交说明为“fix: 3 处施行日期回填 flk 官方口径；条级切分继续收敛（残余 12 篇为 Word 自动编号限制）”。没有使用替代镜像仓库，没有安装 Agent Skill。

本轮仅进行源码阅读、全量文件统计、只读验证、官方样本核对和设计。没有修改业务代码，没有调用 Embedding 付费接口，没有入库、创建或修改正式 Milvus 集合，也没有执行采集、安装或元数据修复脚本。

## 1. 结论与接入原则

可采用该仓库作为**全量候选语料来源**，继续保留本项目的 Milvus、Embedding、Dense + BM25、RRF 和 Rerank。实际有 780 份索引文档、32,635 条解析记录，覆盖全国及 31 个省级行政区；规模适合当前工程。接入范围包含地方、历史、废止、尚未生效版本及修改决定，不设置固定法规白名单。质量核验决定记录能否用于回答及需要何种标注，不以“只保留核心法规”规避适配工作。

目前不能把未经处理的 JSON 直接全量投入正式回答：237 份 manifest 与索引有差异，227 份版本的 effective 早于公布日期，14 份有条号序列异常，31 份条文数组为空；解释（一）仍包含已部分废止的原文而没有条款级效力字段。数据应进入可审计的暂存与质量分层流程，修复后逐批发布，原件及历史版本保留。

## 2. 源码与许可分析

以下均根据固定提交的实际代码和文件核对，不只引用 README 的功能描述。

| 文件/位置 | 实际实现 | 复用结论与注意点 |
| --- | --- | --- |
| [README.md](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/README.md) | 说明 780 篇、版本、地域、CLI 与数据/代码双许可，声明地方政府规章和部门规范性文件未全覆盖。 | 作为项目说明；数量已重新统计，不把“全量”理解为所有中国劳动法律文件或全部历史版本。 |
| [SCHEMA.md](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/SCHEMA.md) | 定义 Markdown front matter、level/status 映射、id、日期、来源、version_group 等；effective 说明还允许未知时取公布日期。 | 复用字段命名和枚举映射，补充可靠性、失效期间、地域层级和条款效力；字段有值不等于已核实。 |
| [LICENSE](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/LICENSE) / [LICENSE-CODE](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/LICENSE-CODE) | 整理/索引/文档为 CC BY 4.0，脚本 MIT；MIT 版权声明为 2026 yizhi-shi and contributors。 | 复用整理数据时保留作者、仓库、提交和许可链接，说明本地校勘/转换；复制脚本保留 MIT 版权及许可。官方原文权利说明是上游声明，不能据此移除整理部分署名。 |
| [scripts/build_index.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/build_index.py#L114) | 扫描 Markdown，safe_load、normalize_fm、REQUIRED 检查；重算正文 sha256、去空白 chars、条文数组；按 version_group 建 related；生成 index/stats/CSV/INDEX。 | 可复用解析、规范化和版本互链的纯函数思想。--check 仅抑制部分写入，L195/L197/CSV/INDEX 仍会重写，且不做生成物差异失败判定；本轮未执行。 |
| [scripts/docx2md.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/docx2md.py#L141) | extract_articles 逐行识别中文“第…条”，保留 chapter/section，text 不含条号；跳过引用/图片/章标题，未识别为条号的行并入当前条；char_count 只去换行。 | 已结构化文档直接消费 JSON，不再运行 pandoc；此解析器作为对照和维护工具，不替换现有 PDF/DOCX/TXT 解析器。对“条之…”、阿拉伯条号、附录等边界需补测。 |
| [scripts/search.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/search.py#L49) | 标准库关键词计数：标题 +25、主题 +6、有效 +2、条文出现次数封顶计分，过滤 level/status/province/age/year；非 BM25/向量系统。 | 可参考枚举和条号 n/no；不接入其排序。零条文文档正文不会被全文扫描；--doc 模糊匹配直接选第一个候选，可能选历史版；--any 下有效性加分也可能保留未命中词的文档。 |
| [scripts/verify.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/verify.py#L52) | 检查文件存在、正文哈希、部分枚举、长度与错误标记、条文数量、核心标题、来源字符串。 | 已读后执行 --strict，退出码 0；它是有限的数据一致性校验，不是法律效力认证，详见第 5 节。 |
| [scripts/fetch_national.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/fetch_national.py#L312) / [scripts/flk_client.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/flk_client.py) | 按标题选择清单抓国家法规多个版本；列表/详情/官方目录树、原始 docx 缓存、Pandoc/旧 Word 转换，解析量与目录量差异只输出 warning。 | 可复用来源 ID、下载到原始文件的映射和缓存思路。上游采集本身有标题选择清单，本项目不能把它变成接入白名单；也不能据此声称全国法规无缺口。 |
| [scripts/fetch_local.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/fetch_local.py#L998) | 标题关键词检索、规则去噪，bbbs 去重；省份由制定机关代码/城市映射推定；本地缓存、旧 DOC 转换、断行/编号清理。done 已存在默认跳过。 | 复用地名映射和清洗函数前先验证，不把省份当城市范围；默认跳过旧文档不保证旧状态随修法更新。 |
| [scripts/fetch_mohrss.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/fetch_mohrss.py#L61) | 代码实际使用 HTTP IP 114.255.111.133 取部分内容，source 改写为规范的 mohrss HTTPS 地址；另有显式 SPECIALS/NORMATIVE_DOCS 与手工元数据、默认有效/公布日期兜底。 | 这是上游采集链的来源风险，不能因 source 看起来官方就认定实际传输已获官方验证。本轮未访问该 IP、未运行脚本；需保存 fetch_url/canonical_url 并对相关内容回官方复核。 |
| [scripts/fetch_gov_supplement.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/fetch_gov_supplement.py) | 从北京市政府转载的 1978/1981 国务院文件中分出 3 份正文；两个文档共用同一原始 HTML。 | 复用分项/附件映射思想，来源载体与规范文件应分开建模，不以原始文件一对一假设导入。 |
| [scripts/fix_metadata.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/fix_metadata.py#L113) / [scripts/restore_effective.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/scripts/restore_effective.py#L31) | 前者取正文最后一个施行日期、修复合并条号并加废止备注；后者优先恢复官方缓存/研究索引的版本施行日期，均会写 Markdown。 | 能说明为何必须区分原法与版本日期；不可未经核验整批运行。实际索引/manifest 仍有日期冲突，且 research/flk_cache 未随浅克隆提供。 |
| [.github/workflows/verify.yml](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/.github/workflows/verify.yml) / [tests/test_smoke.py](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/tests/test_smoke.py) | CI 执行 build_index --check、verify、10 个冒烟测试；哈希单元测试只取前 10 篇，条号/检索各少量样例。 | 可复用基础回归点，但须加全量元数据/条号/效力/附件/来源路径测试；当前 CI 不阻止下述质量问题。 |


## 3. 数据规模、地域及字段完整率（实测）

统计单位是索引中的**版本文档**，不是独立法律名称。一个法规多个修订版各占一份。索引、stats 的分类和状态汇总与独立计数一致；所有 Markdown 和文章 JSON 均实际遍历。

| 类别 | 文档数 |
| --- | --- |
| 法律 | 37 |
| 行政法规 | 43 |
| 司法解释 | 19 |
| 部门规章 | 71 |
| 地方性法规 | 589 |
| 规范性文件 | 10 |
| 修改废止决定 | 11 |
| 合计 | 780 |

| 上游原始状态标签 | 数量 | 本报告解释 |
| --- | --- | --- |
| 有效 | 524 | 抓取快照的文档级标签，不代表每款当前都有效 |
| 已修改 | 160 | 历史版本，保留；须补适用起止区间 |
| 已废止 | 93 | 保留以支持历史事实，不用于当前有效结论 |
| 尚未生效 | 3 | 3 份 effective 均为 2027-01-01，审计日仍在未来 |

状态来自 2026-11-10 数据快照，非本轮逐篇联网法律核验。尚未生效的三份为《中华人民共和国医疗保障法》《西藏自治区工会劳动法律监督条例》《河南省工会劳动法律监督条例》。


| 地域口径 | 数量 | 判定依据 |
| --- | --- | --- |
| 全国性候选 | 191 | 非地方性法规、province 为空且发布机关为全国性主体 |
| 省级（含直辖市、自治区） | 460 | 地方性法规 issuer 为所属省级人大/常委会，统一“人大常务委员会”等简称后统计 |
| 市/自治州等省以下层级 | 129 | 地方性法规 issuer 为省级机关之外的市/自治州等机关；本批无县/旗级制定机关命中 |
| 地方合计 | 589 | 31 个 province；province 字段本身无法区分上述层级 |

省/市层级为依据 issuer 的可复核推导，不是上游已有的 region_level 字段，也不等于完整适用范围；经济特区等特别适用范围须再读正文。省份分布如下：


| 省级行政区 | 文档数 |
| --- | --- |
| 上海市 | 12 |
| 云南省 | 24 |
| 内蒙古自治区 | 28 |
| 北京市 | 6 |
| 吉林省 | 21 |
| 四川省 | 13 |
| 天津市 | 17 |
| 宁夏回族自治区 | 10 |
| 安徽省 | 17 |
| 山东省 | 25 |
| 山西省 | 19 |
| 广东省 | 34 |
| 广西壮族自治区 | 10 |
| 新疆维吾尔自治区 | 14 |
| 江苏省 | 29 |
| 江西省 | 18 |
| 河北省 | 24 |
| 河南省 | 28 |
| 浙江省 | 26 |
| 海南省 | 18 |
| 湖北省 | 24 |
| 湖南省 | 18 |
| 甘肃省 | 8 |
| 福建省 | 21 |
| 西藏自治区 | 9 |
| 贵州省 | 19 |
| 辽宁省 | 39 |
| 重庆市 | 11 |
| 陕西省 | 19 |
| 青海省 | 7 |
| 黑龙江省 | 21 |

| 文本/结构指标 | 实测值与口径 |
| --- | --- |
| Markdown 文档 / JSON 文件 | 780 / 780；无缺失正文文件、无孤立文章 JSON、无未索引法规 Markdown |
| 全文非空白字符数 | 4,283,847；去 YAML 后正文，去所有空白，包含标题、目录、题注、条号、附件 |
| 全文字符数（含空白） | 4,463,706；去 YAML，不去正文空白 |
| 条文记录总数 | 32,635；不等于经法律校勘的真实法条总数，存在下述重复、遗漏和附件并入 |
| JSON text 总字符数 | 3,964,016（含换行）；char_count 合计 3,943,508（去换行）；两者均不含 no 条号 |
| 有条文记录的文档 | 749；只说明 articles 非空，不称为全部结构化完成 |
| 无条文记录的文档 | 31；均有非空 Markdown，很多本来使用“一、二”或数字分项，不能作为空法规删除 |
| 已发现条号序列异常文档 | 14；其中 13 份有 18 个序列缺口，2 份有重复/逆序，二者有 1 份重叠 |
| 未发现上述编号异常的非空结构化候选 | 735；仍需核对尾部遗漏、附件、内容与官方原件，不是完整性认证 |
| version_group | 614 组；137 组有多个版本，共 303 份文档；改名和未收录旧版本不能仅靠该字符串关联 |
| 原始载体 | 887 个 / 29,720,260 bytes；raw/flk 107、raw/local 697、raw/mohrss 81、raw/gov 2 |
| 原始文件类型 | 804 个扩展名 .docx、83 个 HTML；804 中只有 695 个 ZIP/OOXML 签名，109 个实际为 OLE 旧 DOC |
| data 目录总文件大小 | 32,368,077 bytes，包含 Markdown、重复生成的 JSON/CSV 等；不是唯一正文净大小 |

条文长度分布以 Python `len(text)` 为准，包括换行，分位数用 nearest rank：


| 区间/指标 | 条数/字符 |
| --- | --- |
| ≤100 字符 | 16520 |
| 101–300 | 14905 |
| 301–500 | 1091 |
| 501–1,000 | 110 |
| 1,001–2,200 | 7 |
| 2,201–8,192 | 1 |
| >8,192 | 1 |
| 最短 / 平均 / 最长 | 10 / 121.47 / 25,609 |
| P50 / P90 / P95 / P99 | 100 / 226 / 278 / 399 |

字段完整率区分“键存在”和“非空”。全国法规的 province 为空是预期值，不能算缺失省份；失效日期未提供则是真正的能力缺口。


| 字段 | 键存在 | 非空 | 说明 |
| --- | --- | --- | --- |
| promulgated | 780/780 | 780/780（100.00%） | 公布日期 |
| effective | 780/780 | 780/780（100.00%） | 生效日期原始字段 |
| source | 780/780 | 780/780（100.00%） | 官方来源 URL 字符串 |
| source_name | 780/780 | 780/780（100.00%） | 来源名 |
| issuer | 780/780 | 780/780（100.00%） | 制定机关 |
| retrieved | 780/780 | 780/780（100.00%） | 抓取日期 |
| province | 780/780 | 589/780（75.51%） | 省份（全库分母） |
| version_group | 780/780 | 780/780（100.00%） | 版本分组 |
| version_note | 780/780 | 123/780（15.77%） | 版本说明 |
| related | 780/780 | 303/780（38.85%） | 关联 ID |
| doc_number | 780/780 | 84/780（10.77%） | 文号 |
| notes | 780/780 | 106/780（13.59%） | 备注 |
| valid_to | 0/780 | 0/780（0.00%） | 失效日期/区间终点 |
| city | 0/780 | 0/780（0.00%） | 城市字段 |
| region_code | 0/780 | 0/780（0.00%） | 行政区编码 |
| version_id | 0/780 | 0/780（0.00%） | 独立版本 ID 字段 |

地方性法规 589/589 的 province 非空；source 的 780 个 URL 均为 HTTPS，按解析后的 hostname 边界检查均在政府/人大等域名内。**这是地址形式校验，不是 780 个链接的可访问性、实际抓取来源或法律效力认证。** 上游无失效日期及条款起止效力字段；status 无法替代它们。


| 来源 hostname | 文档数 |
| --- | --- |
| flk.npc.gov.cn | 696 |
| www.beijing.gov.cn | 3 |
| www.mohrss.gov.cn | 71 |
| rst.xinjiang.gov.cn | 1 |
| hrss.shandong.gov.cn | 1 |
| www.gov.cn | 6 |
| gdwsxf.gd.gov.cn | 1 |
| rsj.beijing.gov.cn | 1 |


## 4. 真实结构样本与文件关联

### 4.1 索引与条文样本

下例为《劳动合同法》索引中的**完整单条记录**，直接读取固定提交，没有修正其中 effective；保留这个不符合“修正版生效日期”语义的值，便于识别问题。

```json
{
  "id": "flk-2c909fdd678bf17901678bf74d7106b3",
  "title": "中华人民共和国劳动合同法",
  "short_title": "劳动合同法",
  "level": "法律",
  "level_code": 1,
  "issuer": "全国人民代表大会常务委员会",
  "doc_number": "",
  "promulgated": "2012-12-28",
  "effective": "2008-01-01",
  "status": "有效",
  "status_code": 3,
  "category": "社会法",
  "doc_type": "法律",
  "province": "",
  "topics": [
    "劳动合同"
  ],
  "source": "https://flk.npc.gov.cn/detail?id=2c909fdd678bf17901678bf74d7106b3",
  "source_name": "国家法律法规数据库",
  "retrieved": "2026-11-10",
  "sha256": "367ef46dcfad78b254e423e2cdf0be10eb7e21b00502d71984168d20a983f8c1",
  "chars": 11619,
  "articles": 98,
  "version_group": "中华人民共和国劳动合同法",
  "version_note": "2012-12-28 公布（有效）",
  "related": [],
  "notes": "",
  "age_groups": [
    "全年龄段（一般规则）",
    "临近退休/退休",
    "超龄/退休返聘"
  ],
  "path": "data/laws/中华人民共和国劳动合同法-2012.md"
}
```

对应 articles JSON 的外层结构及首个条文如下；仅为展示截取数组首元素，其余 97 条仍在源文件：


```json
{
  "id": "flk-2c909fdd678bf17901678bf74d7106b3",
  "title": "中华人民共和国劳动合同法",
  "articles": [
    {
      "no": "第一条",
      "n": 1,
      "chapter": "第一章　总　　则",
      "section": "",
      "text": "为了完善劳动合同制度，明确劳动合同双方当事人的权利和义务，保护劳动者的合法权益，构建和发展和谐稳定的劳动关系，制定本法。",
      "char_count": 60
    }
  ]
}
```

地方样本是索引中的《广东省工资支付条例》，下面为真实字段投影；完整记录还有与全国法规相同的其他字段。该例也体现“2016 修订版本却填原始施行日”的问题：


```json
{
  "id": "flk-4028abcc6127779301612845bb5c04fa",
  "title": "广东省工资支付条例",
  "issuer": "广东省人民代表大会常务委员会",
  "province": "广东省",
  "promulgated": "2016-09-29",
  "effective": "2005-05-01",
  "status": "有效",
  "articles": 64,
  "path": "data/local-regulations/广东省/广东省工资支付条例-2016.md"
}
```

非条文样本为 2025 年工资折算通知，articles 文件真实内容如下（不是缺失文件）：


```json
{
  "id": "mohrss-norm-2025-2",
  "title": "人力资源社会保障部关于职工全年月平均工作时间和工资折算问题的通知",
  "articles": []
}
```


### 4.2 字段含义


| 字段 | 实际含义和局限 |
| --- | --- |
| id | 上游版本文档 ID；flk- 后为数据库 bbbs；mohrss-/gov-/moe- 等为脚本自定 ID。不是跨版本 law_id，也不是条文 ID。 |
| title / short_title | 官方全称/常用简称；简称不保证唯一，不能直接选第一个匹配。 |
| level / level_code / doc_type / category | 整理者的规范类别、排序编码、文件类型、法律分类；代码 1–7 并非通用法律效力强弱排序；例如部分劳部发文件仍按部门规章分类。 |
| issuer / doc_number | 发布机关/文号；文号空缺很多，不能只靠文号去重。 |
| promulgated / effective / retrieved | 公布日期、原始生效字段、抓取日期。effective 存在原法/修订版/过渡期混淆，retrieved 不代表法律最后更新日期。 |
| status / status_code | 抓取时文档级标签：1 已废止、2 已修改、3 有效、4 尚未生效，不表示每款效力。 |
| province | 地方文档归属省份，不提供市、行政区编码或法条特别适用范围。 |
| topics / age_groups | 主题和年龄标签；有部分人工数据，也有标题/notes 关键词推导，只作召回辅助，不据此认定案件适用。 |
| source / source_name | 规范引用页面地址/来源显示名；未区分 canonical source 和实际 fetch transport。 |
| sha256 / chars / articles | Markdown 正文 UTF-8 哈希、去空白字符数、解析记录数；不是官方原件哈希，不能证明元数据或法律内容真伪。 |
| version_group / version_note / related | 按法规标题分组、版本说明、其他版本/关联文档 ID；related 由构建脚本合并同组兄弟，但没有明确 supersedes/repealed_by 或有效区间语义。 |
| notes / path | 人工说明或自动备注；仓库相对 Markdown 路径。notes 有部分废止提示，但不构成结构化条款过滤规则。 |
| articles 外层 id/title/articles | 重复索引的身份/标题，数组为空仍是有效数据载体；没有独立条文有效时间或来源页码。 |
| no / n | 显示条号（如第三十二条）/整数条号；重复和附录引用会产生歧义。 |
| chapter / section | 条文所属章/节文本；可作检索上下文；不保证所有法规都有章节。 |
| text / char_count | 不含条号的条文文本，换行拼接段落；char_count 仅去换行，不完全等于 len(text) 或全文 chars。 |


### 4.3 身份、正文与原件的关联

`data/index.json.documents[*].id` → `data/articles/<id>.json`；`path` → Markdown 的 YAML 和完整正文；YAML/索引 sha256 → **去掉 YAML 后的正文**。文章 JSON 是 Markdown 解析产物，不包含官方页码，也没有自带的原始文件路径。

FLK 全国文件通常对应 `raw/flk/<bbbs>.docx`，地方对应 `raw/local/<bbbs>.docx`；人社部文件需通过 `research/mohrss/index.json` 的 `items` 或 `normative_documents` 找 `raw_path`，不能只删 ID 前缀拼路径。780 份索引均可定位到至少一个已存在原件：767 份通过常见 ID 规则定位，另外 13 份通过研究索引及 gov 附件映射定位。例如 2025 工资折算通知对应 `raw/mohrss/gov-6995777.html`，1978 两份办法共用 `raw/gov/guowuyuan-1978-104.html`。

本次克隆没有 `research/national` 和 `research/flk_cache` 目录；manifest 的 note 虽提到研究抓取记录，但主 manifest 实际只有 id/title/level/日期/status/path/sha/source/articles/chars，**没有官方目录树计数、raw_path 或原件哈希**。原件存在不等于逐字完整性和传输来源已核实。


样本链的固定提交出处：[劳动合同法 Markdown](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/laws/%E4%B8%AD%E5%8D%8E%E4%BA%BA%E6%B0%91%E5%85%B1%E5%92%8C%E5%9B%BD%E5%8A%B3%E5%8A%A8%E5%90%88%E5%90%8C%E6%B3%95-2012.md)、[劳动合同法条文 JSON](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/articles/flk-2c909fdd678bf17901678bf74d7106b3.json)、[原始 Word 载体](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/raw/flk/2c909fdd678bf17901678bf74d7106b3.docx)、[人社部原件映射](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/research/mohrss/index.json)。


## 5. 质量问题与 verify.py 的真实边界

### 5.1 独立统计与校验结果

正文哈希不匹配 0；空 Markdown/空 text 记录 0；U+FFFD 替换字符 0；错误页标记 0；缺必需索引字段 0；条文 JSON 与实际 extract_articles 重跑结果不一致 0；无重复文档 ID、无 title+promulgated 重复、无整篇正文哈希重复，去空白全文哈希重复也为 0。上述重复口径均不排除同一法律多个版本的合法重复或跨文件重引条文。

这些“一致”也可能是同一解析器产生并验证同一种错误，不能替代原件校勘。

| 问题 | 实测与真实样本 | 风险/处理 |
| --- | --- | --- |
| manifest 漂移 | 237/780 份有至少一项差异；effective 233 份、sha256 5 份、articles 5 份，项目间可重叠 | 不可把 manifest 当唯一真相；记录每个来源版本的冲突，核验后生成本项目独立发布清单，不覆盖上游原件 |
| 版本日期混淆 | 227 份 effective 早于 promulgated；劳动合同法 2012 修订版填 2008-01-01，manifest 却为 2013-07-01 | 227 是异常候选，不能全自动改成公布日，也不能认定均属法律错误；分别保存原法与版本施行日期 |
| 过渡期日期误读 | 工时规定 effective=1997-05-01，正文第九条同时出现 1995-05-01 施行和企业最迟 1997-05-01 施行 | 不能对全文取最后一个日期；将一般生效时间与过渡适用分离 |
| 部分废止未结构化 | 解释（一）标有效、notes 为空、第三十二条第一款仍在；解释（二）第二十一条明确废止该款 | 须建立条款/款项级覆盖规则；不能禁用整篇解释（一），也不能把失效款带入当前有效回答 |
| 条号重复、逆序 | 职业技能鉴定规定重复第四/五条；失业保险金申领发放办法重复第十四/十五条，后者含附录重引条例内容 | 不能按 version_id+n 直接 upsert，否则覆盖条文；暂存采用 occurrence 路径，核对后区分真实条文、附录/引文 |
| 条号缺口 | 13 份文档共 18 个内部编号缺口，其中 12 份地方文档；具体清单见下表 | 可能是 Word 自动编号、合并正文或合法删条；不能简单填补文本；序列检查还不能发现末尾缺失 |
| 附件吞入末条 | 延迟退休决定第九条 text 长 25,609 字符，包含四个附表；社会保险档案规定第十六条 4,452 字符，包含归档附件 | 先识别附件再分块，不能都以末条名义引用。最长两条 UTF-8 分别 32,021 / 13,032 bytes，本样本未超现有 65,535 字节字段，但未来仍需检查 |
| 零条文 | 31 份有全文但 articles=[]；规范性文件中 9/10 为这种格式，包含 2008/2025 工资折算、劳动关系认定等重要通知 | 需要段落/分项通道，不能忽略，也不能伪造“第一条” |
| 实际采集来源 | 人社部脚本写入官方 source，实际可能通过未核实归属的 HTTP IP 获取 | 保存原件、真实抓取地址和官方规范地址，逐步官方回源比对；本轮不把这一链条认定为已证实的官方直取 |
| 文类/状态语义不充分 | 例如标题含“（失效）”的 2016 试点授权决定仍被标为有效；劳部发经济补偿办法按部门规章收录且 notes 指出其规范性文件属性 | 保留 source_level/status_raw，另审 derived 类别/效力；不要把所有异常用 hard delete 或改名掩盖 |

日期样本的官方核对：北京市政府公布的修改决定明确 2012 修法自 **2013-07-01** 施行；国家行政法规库工时规定第九条明确 **1995-05-01** 施行并另列延期截止；最高法解释（二）第二十一条明确解释（一）第三十二条第一款的废止。这里不是仅据发布日期大小猜测错误。[劳动合同法官方文本](https://www.beijing.gov.cn/zhengce/zhengcefagui/qtwj/201307/t20130701_780700.html)、[工时规定官方文本](https://xzfg.moj.gov.cn/front/law/detail?LawID=629)、[解释（二）官方全文](https://www.court.gov.cn/zixun/xiangqing/472691.html)。


| 法规 | 版本公布日 | 内部缺号 | 固定提交证据 |
| --- | --- | --- | --- |
| 失业保险金申领发放办法 | 2000-10-26 | 31 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/departmental-rules/%E5%A4%B1%E4%B8%9A%E4%BF%9D%E9%99%A9%E9%87%91%E7%94%B3%E9%A2%86%E5%8F%91%E6%94%BE%E5%8A%9E%E6%B3%95-2000.md) |
| 安徽省劳动力市场管理条例 | 2004-06-26 | 29 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%AE%89%E5%BE%BD%E7%9C%81/%E5%AE%89%E5%BE%BD%E7%9C%81%E5%8A%B3%E5%8A%A8%E5%8A%9B%E5%B8%82%E5%9C%BA%E7%AE%A1%E7%90%86%E6%9D%A1%E4%BE%8B-2004.md) |
| 吉林省劳动合同条例 | 2007-11-30 | 26 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%90%89%E6%9E%97%E7%9C%81/%E5%90%89%E6%9E%97%E7%9C%81%E5%8A%B3%E5%8A%A8%E5%90%88%E5%90%8C%E6%9D%A1%E4%BE%8B-2007.md) |
| 长沙市住房公积金管理条例 | 2009-05-29 | 20 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E6%B9%96%E5%8D%97%E7%9C%81/%E9%95%BF%E6%B2%99%E5%B8%82%E4%BD%8F%E6%88%BF%E5%85%AC%E7%A7%AF%E9%87%91%E7%AE%A1%E7%90%86%E6%9D%A1%E4%BE%8B-2009.md) |
| 江西省实施《中华人民共和国工会法》办法 | 2010-09-17 | 30, 46 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E6%B1%9F%E8%A5%BF%E7%9C%81/%E6%B1%9F%E8%A5%BF%E7%9C%81%E5%AE%9E%E6%96%BD%E3%80%8A%E4%B8%AD%E5%8D%8E%E4%BA%BA%E6%B0%91%E5%85%B1%E5%92%8C%E5%9B%BD%E5%B7%A5%E4%BC%9A%E6%B3%95%E3%80%8B%E5%8A%9E%E6%B3%95-2010.md) |
| 江西省劳动力市场管理条例 | 2010-11-29 | 16, 24 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E6%B1%9F%E8%A5%BF%E7%9C%81/%E6%B1%9F%E8%A5%BF%E7%9C%81%E5%8A%B3%E5%8A%A8%E5%8A%9B%E5%B8%82%E5%9C%BA%E7%AE%A1%E7%90%86%E6%9D%A1%E4%BE%8B-2010.md) |
| 贵州省劳动保障监察条例 | 2013-01-18 | 21, 22, 23, 24 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E8%B4%B5%E5%B7%9E%E7%9C%81/%E8%B4%B5%E5%B7%9E%E7%9C%81%E5%8A%B3%E5%8A%A8%E4%BF%9D%E9%9A%9C%E7%9B%91%E5%AF%9F%E6%9D%A1%E4%BE%8B-2013.md) |
| 杭州市企业工资集体协商条例 | 2014-04-11 | 9 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E6%B5%99%E6%B1%9F%E7%9C%81/%E6%9D%AD%E5%B7%9E%E5%B8%82%E4%BC%81%E4%B8%9A%E5%B7%A5%E8%B5%84%E9%9B%86%E4%BD%93%E5%8D%8F%E5%95%86%E6%9D%A1%E4%BE%8B-2014.md) |
| 宁夏回族自治区劳动保障监察条例 | 2016-05-27 | 11 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%AE%81%E5%A4%8F%E5%9B%9E%E6%97%8F%E8%87%AA%E6%B2%BB%E5%8C%BA/%E5%AE%81%E5%A4%8F%E5%9B%9E%E6%97%8F%E8%87%AA%E6%B2%BB%E5%8C%BA%E5%8A%B3%E5%8A%A8%E4%BF%9D%E9%9A%9C%E7%9B%91%E5%AF%9F%E6%9D%A1%E4%BE%8B-2016.md) |
| 山东省企业工资集体协商条例 | 2016-11-26 | 16 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%B1%B1%E4%B8%9C%E7%9C%81/%E5%B1%B1%E4%B8%9C%E7%9C%81%E4%BC%81%E4%B8%9A%E5%B7%A5%E8%B5%84%E9%9B%86%E4%BD%93%E5%8D%8F%E5%95%86%E6%9D%A1%E4%BE%8B-2016.md) |
| 吉林省劳动合同条例 | 2017-03-24 | 26 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%90%89%E6%9E%97%E7%9C%81/%E5%90%89%E6%9E%97%E7%9C%81%E5%8A%B3%E5%8A%A8%E5%90%88%E5%90%8C%E6%9D%A1%E4%BE%8B-2017.md) |
| 广州市实施《中华人民共和国工会法》办法 | 2019-06-04 | 12 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%B9%BF%E4%B8%9C%E7%9C%81/%E5%B9%BF%E5%B7%9E%E5%B8%82%E5%AE%9E%E6%96%BD%E3%80%8A%E4%B8%AD%E5%8D%8E%E4%BA%BA%E6%B0%91%E5%85%B1%E5%92%8C%E5%9B%BD%E5%B7%A5%E4%BC%9A%E6%B3%95%E3%80%8B%E5%8A%9E%E6%B3%95-2019.md) |
| 吉林省劳动合同条例 | 2024-11-27 | 26 | [来源](https://github.com/yizhi-shi/labor-law-cn/blob/751786201059a55816177936c358f6419e6801a6/data/local-regulations/%E5%90%89%E6%9E%97%E7%9C%81/%E5%90%89%E6%9E%97%E7%9C%81%E5%8A%B3%E5%8A%A8%E5%90%88%E5%90%8C%E6%9D%A1%E4%BE%8B-2024.md) |


零条文的分类：法律 2、行政法规 2、司法解释 6、部门规章 1、地方性法规 1、规范性文件 9、修改废止决定 10。多数是原本采用分项或短批复格式；“未做第…条切分”不等于“缺正文”。

### 5.2 verify 的实际能力

本轮在阅读源码后执行 `python scripts/verify.py --strict`，**退出码 0，输出 OK**；并未因此放弃独立审计。

| 检查项 | 实际能力 | 缺少什么 |
| --- | --- | --- |
| front matter | 检查 Markdown 开头为 ---；其余大多使用索引字段 | 不真正 safe_load 并全量验证 YAML，不逐字段核对 YAML 与索引；正文哈希也不覆盖元数据 |
| 文本/哈希 | 正文哈希、非空白长度至少 100、四类错误标记 | 不校验官方原件哈希、正文逐字一致性、附件结构或条文抽取完整性 |
| 条文 | JSON 存在、len(articles) 与索引数字一致 | 不验证 no/n 唯一、序列、char_count、内容、尾部漏条或附录误识别；0=0 会通过 |
| 日期 | 只对 promulgated 做 YYYY-MM-DD 正则 warning | 不验证 effective/失效日、真实日期合法性、版本期间或日期与 status 一致性 |
| 来源 | HTTPS 前缀；域名只是 `any(h in source)` 子串检查 | 不按 URL hostname 边界识别，未回源，不核验镜像传输；本轮另用 hostname 解析复核 |
| 状态 | 文档级枚举；核心 15 个标题允许有效或尚未生效 | 不核验官方现行效力、不处理部分废止、未来日期或司法解释优先关系 |
| 派生物 | 检查部分文件/索引关系 | 不读主 manifest/stats 做全量一致性校验，不验证原件映射 |

因此“verify --strict 通过”仅说明其既定有限检查通过；不能作为正式全量导入的唯一质量门槛。

## 6. 上一阶段核心缺口与业务覆盖

以下九项用于核对已知缺口，是评测样本，不是收录白名单。

| 上一阶段缺口 | 本仓库实际记录 | 接入结论 |
| --- | --- | --- |
| 劳动法 | 2009 历史版 / 2018 有效版，各 107 条 | 正文覆盖，版本施行日期需要核实，不能直接时间过滤 |
| 劳动争议解释（一） | 2020 版 54 条，标有效 | 覆盖；需部分废止规则 |
| 劳动争议解释（二） | 2025 版 21 条，2025-09-01 生效 | 覆盖；不能与名称相近的 2006 旧解释（二）混淆 |
| 工资支付暂行规定 | mohrss-431557，20 条 | 覆盖；来源传输链需核验 |
| 最低工资规定 | mohrss-431587，15 条 | 覆盖；不是地方具体最低工资金额表 |
| 职工工作时间规定 | FLK 1995 版，9 条 | 覆盖；effective 错取延期截止日，需修复 |
| 2025 工资折算通知 | mohrss-norm-2025-2，0 条，有完整正文；同时保留 2008 已废止通知 | 覆盖正文，必须使用段落通道并结构化替代关系 |
| 全国年节及纪念日放假办法 | 仅 2024 修改决定，0 条、正文 301 个非空白字符，没有重公布后的完整八条文本 | 只部分覆盖；须从官方来源补全文并与修改决定分别关联 |
| 不定时/综合工时审批办法 | mohrss-431561，8 条 | 覆盖全国基础；不能代替地方实际审批规则和企业审批事实 |

《放假办法》当前缺完整合并正文的核对依据是仓库 Markdown/空条文 JSON 的实际内容，对照中国政府网同页重新公布的完整八条文本；修改决定不能当作全文替代。[官方修改决定与重公布全文](https://app.www.gov.cn/govdata/gov/202411/12/521605/article.html)。


| 当前六类业务 | 可复用覆盖 | 尚需注意 |
| --- | --- | --- |
| 解除与终止 | 劳动合同法、实施条例、两部现行解释、医疗期等 | 历史版本、部分废止、继续履行与补偿试算仍分开处理 |
| 未签书面合同 | 劳动合同法第十/十四/八十二条、实施条例、解释（二） | 二倍工资例外、期间和新旧适用需可靠日期 |
| 试用期 | 劳动合同法第十九至二十一/八十三条、最低工资规定 | 试用工资基数、违法约定赔偿不走经济补偿 N 工具 |
| 欠薪 | 工资支付暂行规定、仲裁法、解释（一）、地方工资支付条例 | 省、市规则和时段，不把地方标准当全国统一标准 |
| 加班 | 劳动法、工时规定、工资折算、特殊工时、地方工资支付条例 | 节假日合并全文仍缺；具体年度调休表、地方工时实施规则未保证覆盖 |
| 调岗降薪 | 劳动合同法、解释（一）第四十三/四十四条及地方合同/工资规范 | 按实际合同、履行、举证和地域判断，不按主题标签自动下结论 |

语料还包含工伤、社保、安全生产等领域。计划全量接收通过核验的数据，与当前应用只对六类争议提供分析是两个层面；不删除相邻领域语料，也不因全量接入而自动扩大 MCP 专业工具或业务承诺。地方政府规章、地方规范性文件、具体工资标准、全部历史版本和案例仍有范围缺口，780 不是“劳动相关法律全部齐备”的证明。


## 7. 数据适配与唯一标识设计

### 7.1 三种输入，统一规范化输出

建议将未来适配器拆成纯解析/验证阶段和实际写入阶段：

1. **Structured JSON 输入**：通过 id 连接 index 与 articles，逐条验证身份、字段及条号，直接使用 text/no/n/chapter/section；不把 JSON 先转成 TXT 再用正则重识别。合并索引元数据，全文仍读取 Markdown/原件。多个知识源进入同一标准记录类型，而不是引入上游检索系统。
2. **零条文通知/决定输入**：读取 Markdown body，识别原有“一、二、三”“（一）”及数字分项，保留层级与原文偏移；按完整段落组合，必要时再按句切分。使用 `unit_kind=passage`、`section_path`、`paragraph_start/end`、`locator`。显示“二、日工资、小时工资的折算，第…段”，不能伪造“第一条”。31 份逐一判断是否另有可识别编号，不能一律当无结构长字符串。
3. **既有文件输入**：保留现有 [ingest.py](../backend/ingest.py) 和 [read_source/parse_articles](../backend/app/service/knowledge.py#L146) 的 PDF、DOCX、TXT 能力；读取后映射到同一规范化记录，再共享分块、校验、向量写入。旧路径和旧 ID 继续可读，不要求将原六份改成 Markdown。

标准输出至少含规范身份、版本、单元类型、原文正文、显示标签、定位信息、完整来源、地域/效力元数据及质量状态。数据清洗与法律效力审核分为两条独立结果，不能用解析成功代表适用有效。

### 7.2 超长条文与分块复用

现有 [_chunks](../backend/app/service/knowledge.py#L243) 支持按空行/段落切分、保留页码区间，但上游 JSON 把段落用**单个换行**连接。直接构造 Article 后调用 _chunks 的实测仍为 32,635 块，最长两条都没有切开；把已确认段落的单换行适配成边界后为 32,649 块，均不超 2,200 字符。不能只说“原函数已经支持长条”就跳过接口差异。

建议复用现有段落装箱逻辑，给 JSON 适配层传明确段落边界与原文 offset，而不是改动旧格式切分语义。对单段超长增加句/Token 上限兜底；法条引用 ID 与检索块 ID 分开。附件先单独建 `unit_kind=annex/table` 和附件名，表格块重复表头、保留行范围；第九条不能包办四个退休附表的引用。2,200 字符只是当前切分预算，最终还需校验实际 Token 和 UTF-8 字节上限。

### 7.3 法规、版本、条文、块四层身份

| 层级 | 建议标识 | 规则 |
| --- | --- | --- |
| 法规家族 | law_id，内部稳定 UUID/注册 ID | 用官方规范身份、机关和地域建立登记表；title/version_group/简称作别名，不能只哈希标题，避免同名异地或改名 |
| 法规版本 | version_id，登记的不可变版本身份 | 关联 law_id、官方源版本 ID、修订事件；日期待核验时仍保留独立源版本，不因错误 effective 合并。原法生效日与修订版生效日分开 |
| 原文条款/段落 | provision_id = version_id + locator | 例如 article/32/paragraph/1、section/2/paragraph/3、annex/1/table/1。条号不唯一时使用 source occurrence 暂存，校勘前禁止以同一条号覆盖 |
| 检索块 | chunk_id = SHA-256(version_id + provision_id + text_revision + chunk_policy_id + part + content_hash) | 不随文件名变动；分块政策、正文修订会生成新块，保留旧版本证据。向量缓存可按 embedding_model/dimension + 实际输入哈希复用 |

另保留 upstream_id、upstream_commit、source_artifact_id、content_revision、旧 source_file 与旧 citation_id 的映射。文本校勘不等于法律修订：同一法律版本的排版修正应保留校勘 revision，不人为新增一部法律。上游 commit 不加入所有 law_id，避免一次更新全库重新编号和向量化。

### 7.4 与原六份法规去重

原六份在数据集中均有对应的有效版本，条数分别一致。下表按相同条号剔除原条标题、去空白后逐字比较；其余差异不自动当成语义等价：

| 原文件 | 条数 | 与 JSON text 完全一致条数 | 差异条数 |
| --- | --- | --- | --- |
| 中华人民共和国劳动争议调解仲裁法_20071229.docx | 54 | 49 | 5 |
| 中华人民共和国劳动合同法_20121228.docx | 98 | 89 | 9 |
| 工伤保险条例_20101220.docx | 67 | 60 | 7 |
| 中华人民共和国劳动合同法实施条例.txt | 38 | 29 | 9 |
| 企业职工患病或非因工负伤医疗期规定.txt | 9 | 9 | 0 |
| 职工带薪年休假条例.txt | 10 | 8 | 2 |


差异中实测有旧解析器把下一章/节标题附在前条末尾，也有实施条例/年休假文本的“以下简称”短语及括号差异。故去重需 law_id+版本+条号配对、正文比较和人工校勘，不能用文件哈希不同就重复收录，也不能按标题相同直接覆盖。将六份登记为同一规范版本的不同 source_artifact：新集合只选经审定的规范文本嵌入，其他来源用于证据/历史读取；旧集合、原 PDF/DOCX/TXT、旧案中已保存的条文正文继续保留。

## 8. 新版 Milvus Schema 与过滤方案（设计，未执行）

建议建立新集合（例如 `labor_law_v4_1024_<release>`），验证后通过应用配置/明确的查询路由切换；不能原地修改 `labor_law_v3_1024`。当前 [KnowledgeBase 构造及固定 Schema 校验](../backend/app/service/knowledge.py#L304) 会拒绝与既有 identity/字段不一致的集合，需显式的新 Schema 版本适配，不能关闭校验强行混入。

### 8.1 检索块集合与独立原文目录

Milvus 仅存检索块和可过滤元数据；完整原文、原件哈希、校勘差异、条款效力事件、版本沿革及历史引用映射放在独立文档目录/关系存储，避免每个块重复保存超长全文。初期可采用受版本控制的 JSON catalog，正式更新再评审专用 SQLite 表；本轮不对案件数据库加表。

| 字段组 | 建议类型/内容 | 用途 |
| --- | --- | --- |
| 身份 | chunk_id VARCHAR(64) 主键；law_id/version_id/provision_id VARCHAR；part INT64 | 避免跨版本、重复条号和跨来源覆盖 |
| 文本与向量 | text VARCHAR（中文 analyzer）；dense FLOAT_VECTOR(1024)；sparse SPARSE_FLOAT_VECTOR | 保留 Dense FLAT/COSINE、BM25 函数、SPARSE_INVERTED_INDEX、RRF、Rerank；先不换 HNSW |
| 原文定位 | unit_kind、article_key、article_label、chapter/section、locator、source_artifact_id、offset_start/end；PDF pages | 支持条文、段落、附件和原格式页码；article_key 对无条文通知可空 |
| 显示/来源 | law_title、short_title、issuer、source_url、source_file、source_type、source_body_sha、upstream_id/commit、content_revision | 返回来源和对照原件；不把 YAML 正文哈希冒充 raw 哈希 |
| 地域 | region_level、province_code、city_code、region_codes/region_ancestors ARRAY<VARCHAR>、scope_verified BOOL | 全国/省/市层级与特区/自治适用范围；不是以 source 域名所在地判辖区 |
| 效力 | level_raw、norm_type_reviewed、status_raw、reviewed_status、version_valid_from INT64、version_valid_to_exclusive INT64 可空、end_state | 原始标签保留；查询使用核验结果；end_state=open/closed/unknown 区分暂无终点和终点缺失 |
| 条款适用 | provision_valid_from/to_exclusive、effectivity_review、transition_rule_id、date_filter_ready BOOL | 部分废止、延迟适用和过渡规则；未知值不能伪装为无限期有效 |
| 质量/更新 | quality_status、source_review_status、catalog_revision、chunk_policy_id、embedding_input_sha、embedding_model | 分清正文质量/来源/效力审核，支持增量、缓存、回退 |

字段长度按全库最大 UTF-8 字节测量再确定；标识字段容量也需根据完整 provision_id 验证。可对常用身份/地域/状态/时间字段建合适标量索引，所有枚举和值通过服务端构造。ARRAY 与标量过滤是 Milvus 2.6 已有能力。[2.6 过滤文档](https://milvus.io/docs/v2.6.x/boolean.md)、[2.6 ARRAY 文档](https://milvus.io/docs/v2.6.x/array_data_type.md)。

### 8.2 地域与时间过滤

1. 对每次咨询确定法律问题相关的日期、合同履行地/单位所在地等地域事实；暂不增加多争议点规划。日期/地域缺失时说明待确认，不让模型自动编造城市和案发时间。
2. 已知城市时，候选范围为全国规范 + 对应省规范 + 经范围核验确实适用于该城市的地方规范。全国祖先与本省祖先一并允许；只用 province 会把同省其他城市条例误用。全国/省/市不是简单排序分数，需按具体事项处理上位法和特别规则。
3. 时效条件使用经核验的**版本和条款**区间 `[valid_from, valid_to_exclusive)`，并检查过渡规则。无时点的当前咨询以本轮业务时点查询，历史咨询可以检索已修改/已废止文档在历史时点有效的内容；不能默认永久 `status=有效`。
4. end_state=open 表示审核确认截至目录核验时点未有终止信息，unknown 表示缺少可靠区间，二者不同；unknown 记录进入“待核验参考候选”，不据其下确定适用结论。历史适用区间不能简单用下一个 version_group 的公布日推算。
5. 同一组过滤表达式必须同时传给 Dense 和 BM25 的 AnnSearchRequest，再做 RRF 和 Rerank；过滤未贯穿两路，会让另一条召回路径泄漏异地/失效条款。用户文字不能直接拼入 filter 字符串，应使用受控枚举、经过校验的编码与参数模板。

概念性条件（不是可直接执行的现有代码）：`quality_ready AND region_scope_matches AND version_interval_contains(t) AND provision_interval_contains(t) AND transition_compatible`。需要范围未确定的比较查询时可显式扩大候选、逐项显示区域，而非以静默放宽过滤补足 top_k。检索不足时只说明资料不足，本轮不设计 Corrective RAG。

### 8.3 部分废止与元数据不完整

建立 `effectivity_event`：被作用 version/provision、事件类型、起止时点、依据法规/条文、官方来源、审核记录。解释（一）第三十二条第一款作为具体样本：从 2025-09-01 起失效，但第二款及其余条文不因此全部禁用。若一个检索块跨越两款，应重新拆成能够独立适用过滤的单元，或者对当前回答返回带明确失效标注的投影；不能只在 prompt 告诉模型“注意部分废止”。

原始状态/日期、校勘后的值、证据与审核时间并存。元数据补齐不要求删除历史正文；需要修复的记录先保留在暂存目录，修复后按质量规则进入正式检索，无固定法名白名单。不能因为缺少有效区间就把历史法规伪装成当前有效，也不能把全部历史记录永久排除。

## 9. 精确查条、MCP 与历史案件兼容

- [图内 lookup_law_article](../backend/app/service/tools.py#L16) 先按规范名/条号找来源；当前来源候选以 source_file 区分。未来先解析候选 law/version，再定位 provision；有多版本/重复条号/地域歧义时返回候选，不默选最旧或最新。查一条应取该版本完整正文，不把 chunk 的第一个片段当全文。
- [独立 MCP get_law_article](../backend/mcp_server.py#L20) 只有两个入参、直接按 law_name/条号查；保留 v1 的现有准确名称路径与旧结果。新数据的版本/时点查询可以在另行批准后增可选参数或 v2 工具，先评审协议与客户端兼容。本轮不更改协议。
- [ArticleResponse](../backend/app/schema/case.py#L8) 当前有 source_file/source_type/pages 和字符串 id，没有条款效力及 version_id。规划增量可选字段，继续接受历史响应；不要删除 estimate_compensation 或改动任何补偿结果判别类型。
- 旧引用是 `source_file::article_label`，[workflow 引用装配](../backend/app/service/workflow.py#L414) 还会用 law_name/article_number/source_file 取全文。建立 legacy_citation_id → 旧原件/历史投影映射；新引用使用版本与 locator。旧案已持久化的 articles.text 和页码优先按原结果展示，不以当前库重新解释旧结论。
- [文档下载路由](../backend/app/api/routes.py) 当前仅支持配置的 PDF/DOCX/TXT，不能把 source_file 换成 Markdown 后期待旧 `/api/documents/...` 自动能打开。为新数据设计按 source_artifact_id 解析的只读来源访问，限制在登记目录，并保留旧文件路由；元数据中区分 .docx 后缀与实际 OLE DOC，提供 Markdown 正文与原始附件的真实 MIME。
- LangGraph、案件并发、request_id、Turn、正式 Checkpoint 发布、SSE 与补偿工具在此方案中不需要换工作流拓扑。知识库版本应可追踪到新结果，历史结果继续从正式快照读取；以后扩展响应也须经过原有校验和正式发布路径。

## 10. 规模、Token、存储与耗时

### 10.1 离线试算口径

本轮没有向量化或 Milvus 写入。离线算法：不合并不同法条；长条按 JSON 段落装箱至 2,200 字符，单段超长仅作为估算使用硬分段兜底；31 份无条文文档按 Markdown 段落同预算装箱。为每块加“法规标题 + no + 章/节”的短上下文前缀来估算实际向量输入。附件尚未按最终表格策略修复、异常条文尚未重构，因此块数是**可复现的试算值，不是最终批准入库条数**。


| 指标 | 值 | 性质/依据 |
| --- | --- | --- |
| 条文单元 | 32635 | 文件实测，含现存异常 |
| 现有 _chunks 直接用于 JSON | 32635 | 离线实测，仍有 2 块 >2,200 |
| 适配段落边界后条文块 | 32649 | 离线实测，两条长条增加 14 块 |
| 另加零条文全文块 | 58 | 离线试算 |
| 全库总块数 | 32707 | 当前策略试算；修复/表格语义拆分后预计约 3.3 万，规划按 3.2–3.6 万容量，非固定上限 |
| 块正文字符 / UTF-8 bytes | 4,049,740 / 12,015,182 | 离线实测，不含检索前缀 |
| 带检索前缀字符 / bytes | 4,984,255 / 14,602,977 | 离线实测，前缀增加 934,515 字符 |
| 纯 JSON/Markdown 遍历和上述块预算生成 | 约 0.41 秒 | 本机本次一次测量；未计进程/库导入、法律校勘、网络或写库 |
| 单次最多 10 文本请求：跨文档装批 | 3,271 次 | ceil(32707/10)，不含重试与 Token 预算导致的拆批 |
| 逐文档装批（沿用当前调用方式） | 3,625 次 | sum(ceil(doc_chunks/10))，不含重试与 Token 拆批 |


当前 [BailianEmbeddings](../backend/app/service/knowledge.py#L95) 用 text-embedding-v3，LlamaIndex 每批 10 条，同步请求经限额线程池运行；1024 维保留。最终装批还需遵守供应商实时文本/批次 Token 限制；字符上限不等于精确 Token 上限。

### 10.2 Token 和费用估算

未使用该模型的精确 tokenizer，也未发请求拿 usage；以带前缀的 **4,984,255 字符 × 0.6–1.5 Token/字符** 做宽区间预算，约 **2,990,553–7,476,383 Token（299–748 万）**。该比例是对混合中文、数字、标点和表格的工程假设，不是实测换算；中间估值按 1 Token/字符约 498 万。重试、分项标题复制、表头重复和变更后重嵌入会增加消耗，应预留 20%–50%，最终以 API usage 为准。

核对阿里云官方向量化文档的北京区 text-embedding-v3 标价为 **0.0005 元/千输入 Token**；同步调用按该口径约 **1.50–3.74 元**，预留 50% 约 2.24–5.61 元。价格、地域、实际账号和计费平台在执行前再次确认；不把供应商异步 Batch 的折扣套用到当前同步 SDK 批量请求，二者不是同一种“批量”。[官方模型/价格说明](https://help.aliyun.com/zh/model-studio/embedding)。

入库不需要对每块调用 Rerank 或聊天模型：BM25 由 Milvus 生成，Rerank 保留在查询阶段。以上不含人工法律校勘、未来查询、Rerank、云主机/对象存储费用，不能把约几元 Embedding 费用当整个建设成本。

### 10.3 1024 维原始向量及工程开销

`32,707 × 1,024 × 4 = 133,967,872 bytes = 127.76 MiB`（float32，一块一个 dense vector）。这是精确算术，**不是 Milvus 总磁盘或总内存占用**。

| 部分 | 容量预算（估算，未建新索引实测） |
| --- | --- |
| Dense FLAT 索引及原始向量副本 | 约 128–256 MiB，取决于存储/加载阶段是否另有向量副本；保留原 FLAT，不引入图索引 |
| 检索文本、标量、标量索引、BM25 sparse/倒排字典 | 初始预留约 50–200 MiB；中文 analyzer、词项分布、保留字段长度影响很大，不能由向量维度反推 |
| 新集合加载增量 | 初始规划约 250–600 MiB，加上内部 segment/buffer/运行开销；须在隔离集合观测 RSS、索引大小、加载峰值 |
| 新数据的持久化、WAL、索引副本、回退/备份 | 为语料部分预留 1–3 GiB 磁盘；不含 Docker 镜像、既有卷及系统。最终按真实占用修订 |

本机只读观测（本次瞬时，不是新规模压测）：Windows 16 个逻辑处理器、16,891,371,520 bytes 物理内存；Docker 三容器共享显示 7.621 GiB 限额，standalone 261.2 MiB、etcd 41.36 MiB、MinIO 129.2 MiB，合计约 431.8 MiB。主集合仍是原小库；这些值不能证明全量入库后的峰值和并发性能。

Milvus 2.6 官方资源基线为 Standalone 8G RAM、建议 16G，建议至少 4 核，SSD/NVMe；继续沿用本项目 Standalone + etcd + MinIO 部署，先给 Docker/WSL 约 8 GiB 并关注主机其余应用占用，资源充裕时再上调；**不能因为 dense 向量只有 128 MiB，就把整个服务只分配 128 MiB**。[Milvus 2.6 资源要求](https://milvus.io/docs/v2.6.x/prerequisite-docker.md)、[现有 Compose](../deploy/milvus/compose.yaml)。

### 10.4 耗时估算与增量更新

本轮无实际 API 延时、吞吐或全量写库测量。以逐文档 3,625 请求、每请求 0.3–1.0 秒且串行估算，网络等待约 **18–60 分钟**；加上重试、节流、写入及建索引/加载，预留 **约 25–90 分钟**作首次工程演练预算。若真实速率限制低于假设，耗时可超出此区间。并发只在账号配额允许下用于入库执行器，和用户暂缓的“多查询并发检索”是不同功能，当前未实现任何一个。

更稳妥的公式为：`max(请求数 / 配额RPM × 60, 总Token / 配额TPM × 60, 请求数 × 平均延时 / 并发度) + 写库/索引时间`，再加失败重试。建议之后在获准的隔离库先用覆盖长条、地方、历史、通知的样本记录 usage 和延时，校准后再全量；这里的抽样用于校准，不限制最终语料范围。

增量机制：固定上游 commit/发布清单 → diff upstream_id 与 metadata/body hash → 元数据变化只更新 catalog/标量 → 正文或向量前缀变化按 embedding_input_sha 重嵌入 → 新版本新增，不覆盖旧版 → 每个版本块构建完成后发布 catalog generation → 最后清理被新政策取代的活动索引块，历史来源和可复现结果仍保留。来源撤回不等于法律废止；metadata 修正也不应触发全库重嵌入。更新须原子发布或以新集合/别名切换，不能半篇新半篇旧地被查询。

## 11. 推荐实施步骤及验收

| 步骤 | 交付与验收 |
| --- | --- |
| 1. 固定来源与全量候选暂存 | 保留全部 780 份来源与提交、许可、原件；按 ID 建映射，校验三类数据产物。不得直接删除旧六份或设法规白名单 |
| 2. 修复优先质量缺口 | 输出 manifest 237 份差异、日期 227 份候选、14 份编号问题、31 份非条文路由、附件与 OLE 原件清单；逐项带官方证据闭环。补放假办法合并全文 |
| 3. 审定 catalog 与四层 ID | 规范身份、版本、来源和条款效力/地域分离；建立原六份映射、有效区间置信/审核字段。先用 JSON 设计样例评审，不直接改案件数据库或工具协议 |
| 4. 实现双通道适配和独立来源服务 | JSON 直接复用、通知分项/段落、附件表格；旧 PDF/DOCX/TXT 路径保留；审查 source resolver 与响应可选字段设计 |
| 5. 新集合隔离演练 | 按新 Schema 建隔离集合；同一过滤贯穿 Dense/BM25/RRF/Rerank，校准 usage/延时/内存及索引；覆写/断点恢复/失败重试须可复现 |
| 6. 全量通过质量核验的记录入库 | 所有类别、地域、历史/废止/未来版本按质量状态处理；历史适用查询必须可用。待核验项在目录可见，有问题不冒充可用法律依据 |
| 7. 历史与工程回归后发布 | 旧查条/MCP/旧案引用、原始文件下载、正式 Checkpoint、幂等、同案串行、SSE 重连、超时和 Rerank 降级全部验证，再发布新库配置；保留旧集合回退 |

不实施任务规划、多争议点拆分、Corrective RAG；不使用上游 Skill/搜索器替换当前 Agent 工作流。来源采集和定时更新也需独立设计，不执行上游 WAF/IP 抓取脚本作为本阶段捷径。

## 12. 剩余问题与复核材料

1. 官方来源的逐字核验、失效区间和部分废止规则尚未完成；本轮只核查了典型官方样本，不能把所有 524 个“有效”记录自动认证。
2. `effective` 的语义混淆会直接影响历史案件，正文/manifest/索引冲突必须保留原始值和校勘依据；`fix_metadata`/`restore_effective` 不能无审查批量运行。
3. 非条文通知、附件、重复条号、旧 DOC 的输入/引用方案必须先落地；749 个非空条文数组不等于 749 份完全结构化。
4. 全量语料有明确主题/法域边界：地方规章、地区工资金额、年度调休安排、全部沿革和判例不齐全。新增来源应继续按统一质量标准扩展，不能借 README“全量”停止覆盖审计。
5. 本轮块数、Token、索引额外开销和耗时为解释了口径的规划数据；尚无真实全量检索质量、法律结论质量或并发性能证据。

独立统计与资源脚本、逐项原始结果均保留在项目外的 `D:/work/labor-law-cn-audit-analysis`；报告中的数字均由文件遍历生成。主要复核入口：[统计脚本](../../labor-law-cn-audit-analysis/audit_dataset.py)、[问题定位脚本](../../labor-law-cn-audit-analysis/investigate.py)、[深度比对脚本](../../labor-law-cn-audit-analysis/deep_checks.py)、[离线资源试算脚本](../../labor-law-cn-audit-analysis/resource_and_repro.py)、[全量统计结果](../../labor-law-cn-audit-analysis/statistics.json)、[真实样本与问题结果](../../labor-law-cn-audit-analysis/findings.json)、[深度比对结果](../../labor-law-cn-audit-analysis/deep_findings.json)、[资源试算结果](../../labor-law-cn-audit-analysis/resources.json)。这些脚本不修改上游数据；不要运行上游 build/fetch/fix/install 来复现本轮只读审计。

本项目本轮仅新增本报告；已比对 59 个本项目源码/配置文件哈希，变更数为 0；上游 19 个主数据/脚本/说明文件哈希也未变，外部克隆 `git status --short` 为空。正式案件与 Milvus 没有写操作，旧数据未删除。
