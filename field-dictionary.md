# 字段清单与规范化（field-dictionary）

本文件定义本 Skill 的统一字段模型（canonical IR），以及 BibTeX / RIS / EndNote / CNKI
导出到该模型的映射与规范化规则。所有处理（去重、格式转换、核验）都基于 canonical 字段，
原始字段原样保留在 `raw` 中，便于回溯。

## 1. 统一字段（canonical fields）

| 字段 | 类型 | 必填 | 说明与规范化规则 |
|-|-|-|-|
| `entry_id` | str | 必填 | 工作集内稳定 ID（R001, R002…），全局唯一 |
| `key` | str | 必填 | 来源库稳定键（BibTeX key / RIS ID / 数据库编号）；去重后统一指向 canonical key |
| `canonical_key` | str | 必填 | 去重合并后的唯一键；未合并时 = key |
| `source_type` | enum | 必填 | `bibtex` / `ris` / `endnote` / `cnki` / `manual` / `unknown` |
| `source_file` | str | 建议 | 来源文件名（library.bib、refs.ris…） |
| `source_line` | int/str | 建议 | 来源文件中的定位（行号或记录序号） |
| `type` | enum | 必填 | 规范化文献类型，见 §3 |
| `lang` | enum | 建议 | `zh` / `en` / `other` / `mixed`，由题名/作者文字判断 |
| `authors` | str | 建议 | 规范化作者串（分隔符统一为 `; `；见 §4） |
| `editors` | str | 可选 | 编者串；RIS `A2` 独立保存，不与作者混合 |
| `author_role` | str | 可选 | 无作者而回退使用编者时标 `editor` |
| `title` | str | 必填 | 题名，去除首尾空白、统一全半角 |
| `title_alt` | str | 可选 | 平行题名/译名（中英互译、预印本标题等） |
| `proper_nouns` | list/str | 可选 | APA sentence case 需保留的专名；list 或以 `|` 分隔，不能穷尽时人工复核 |
| `journal` | str | 可选 | 刊名/会议名/书名（析出文献的母体） |
| `year` | str | 建议 | 出版年（4 位）；来源为空则留空，**不补造** |
| `date` | str | 可选 | 完整出版/公告日期 |
| `volume` | str | 可选 | 卷 |
| `issue` | str | 可选 | 期/号 |
| `number` | int/null | 输出 | 仅表示 `renumber` 后的新引用序号；渲染器绝不把它当期号、报告号或旧引用号 |
| `resource_number` | str | 可选 | 标准号、专利号或报告号，与引用序号、期号分离 |
| `pages` | str | 可选 | 页码，`--` 归一化为 `-` |
| `article_number` | str | 可选 | 文章号（电子期刊无页码时） |
| `doi` | str | 建议 | DOI，统一小写、去掉 `https://doi.org/` 前缀 |
| `url` | str | 可选 | 原文/电子资源 URL |
| `urldate` | str | 可选 | 电子资源引用日期；来源未提供时留空 |
| `issn` | str | 可选 | 连续出版物号，去连字符 |
| `isbn` | str | 可选 | 专著号，去连字符 |
| `publisher` | str | 可选 | 出版社/出版机构 |
| `school` | str | 可选 | 学位授予学校；BibTeX `school`，不得硬编码为 Unpublished |
| `institution` | str | 可选 | 技术报告发布机构；BibTeX `institution` |
| `place` | str | 可选 | 出版地/城市 |
| `edition` | str | 可选 | 版次 |
| `arxiv` | str | 可选 | arXiv/预印本编号（规范化为 `YYMM.NNNNN`，去 v 后缀） |
| `pmid` | str | 可选 | PubMed ID |
| `abstract` | str | 可选 | 摘要（用于论断级匹配与核验） |
| `keywords` | str | 可选 | 关键词（分隔符统一 `; `） |
| `merged_from` | list | 可选 | 被合并条目的 ID/键 |
| `merge_reason` | str | 可选 | 合并依据（判据代码，见 dedup-rules.md） |
| `status` | enum | 必填 | `verified` / `unverified` / `ambiguous` / `fabricated_or_unverifiable` / `incomplete` |
| `verification` | obj | 必填 | 核验结果 `{method, matched, note, evidence}`，见 verification-checklist.md |

## 2. 来源 → canonical 映射表

### 2.1 BibTeX

| BibTeX 字段 | canonical | 备注 |
|-|-|-|
| 引用键（`@type{key,`） | `key`, `entry_id` | — |
| `author` / `editor` | `authors` / `editors` | editor 独立保存；仅无 author 时回退为 authors 并标 `author_role=editor` |
| `title` | `title` | — |
| `journal` / `booktitle` | `journal` | article→journal；inproceedings→booktitle |
| `year` / `date` | `year` | date 取前 4 位 |
| `volume` | `volume` | — |
| `number` / `issue` | `issue` / `resource_number` | 期刊期号写 issue；标准号、专利号、报告号写 resource_number；均不作旧引用号 |
| `pages` | `pages` | `--` → `-` |
| `doi` | `doi` | 小写去前缀 |
| `url` | `url` | — |
| `issn` / `isbn` | `issn` / `isbn` | 去连字符 |
| `publisher` | `publisher` | — |
| `school` | `school` | 学位论文独立保留，不等同 `publisher` |
| `institution` | `institution` | 技术报告独立保留 |
| `address` | `place` | — |
| `eprint`（arXiv 类） | `arxiv` | 去 vN 后缀 |
| `pmid` | `pmid` | — |
| `abstract` | `abstract` | — |
| `keywords` | `keywords` | — |
| entry type | `type` | 见 §3 映射 |

### 2.2 RIS

| RIS 标签 | canonical | 备注 |
|-|-|-|
| `ID` / `AN` | `key`, `entry_id` | — |
| `TY` | `type` | JOUR/CONF/BOOK/CHAP/THES/RPRT/ELEC… |
| `AU` / `A2` | `authors` / `editors` | A2 独立为编者；仅 AU 为空时回退为作者并标 `author_role=editor` |
| `TI` / `T1` | `title` | — |
| `JO` / `JF` / `T2` / `BT` | `journal` | — |
| `PY` / `Y1` | `year` | 取前 4 位 |
| `VL` | `volume` | — |
| `IS` | `issue` | — |
| `SP`–`EP` | `pages` | 合成 `SP-EP` |
| `DO` | `doi` | — |
| `UR` / `L1` / `L2` | `url` | — |
| `SN` | `issn` / `isbn` / `resource_number` | 按类型与号码形态路由：期刊取首个 ISSN 形态值；图书等取首个 ISBN 形态值；报告号等写入 `resource_number`；多值不拼接，未路由值保留在 `unmapped_sn` |
| `PB` | `publisher` | — |
| `CY` / `PP` | `place` | — |
| `AB` / `N2` | `abstract` | — |
| `KW` | `keywords` | — |

### 2.3 EndNote（.txt / .enw 导出）

EndNote 导出常用字段名（`%0`, `%A`, `%T`, `%J`, `%D`, `%V`, `%N`, `%P`, `%R`(DOI),
`%U`, `%@`(ISSN/ISBN), `%I`(publisher), `%C`(place), `%X`(abstract), `%K`(keywords),
`%0` 首行即类型标记）。映射与 RIS 同义替换：`%R`→doi、`%@`→issn/isbn、`%I`→publisher、
`%C`→place、`%X`→abstract、`%K`→keywords、`%D`→year。自动解析器覆盖 `%0/%A/%T/%J/%D/%V/
%N/%P/%R/%U/%I`，其余字段须由 Agent 按表补充并记录来源。

### 2.4 CNKI / 中文库导出（EndNote 或 NoteExpress 文本）

常见中文字段名，需做一次中文键名→canonical 的映射：

| 中文键名（可能变体） | canonical |
|-|-|
| `作者` / `Author` / `AU` | `authors` |
| `题名` / `标题` / `Title` / `TI` | `title` |
| `刊名` / `来源` / `Journal` / `JO` | `journal` |
| `年份` / `年` / `Year` / `PY` | `year` |
| `卷` / `Volume` / `VL` | `volume` |
| `期` / `Issue` / `IS` | `issue` |
| `页码` / `Pages` / `SP` | `pages` |
| `DOI` | `doi` |
| `摘要` / `Abstract` | `abstract` |
| `关键词` / `Keywords` | `keywords` |
| `文献类型` / `文献类型标识` | `type`（映射到 §3） |

CNKI 导出常为 Excel(.xlsx)/CSV/HTML；优先用 scientific-python（pandas/openpyxl）读取，
若不可用则用文本工具解析，无法解析的列在 `raw` 保留并标注 `unparsed`。

## 3. 文献类型规范化（type）

| canonical type | BibTeX | RIS | GB/T 标识 | 中文 |
|-|-|-|-|-|
| `article` | article | JOUR | `[J]` | 期刊文章 |
| `inproceedings` | inproceedings/conference | CONF | `[C]` | 会议论文 |
| `book` | book | BOOK | `[M]` | 专著 |
| `incollection` | incollection | CHAP | `[A]`/`[M]//` | 析出文献/章节 |
| `thesis` | phdthesis/mastersthesis | THES | `[D]` | 学位论文 |
| `report` | techreport | RPRT | `[R]` | 报告 |
| `standard` | manual/misc(标注) | STAND | `[S]` | 标准 |
| `patent` | patent/misc(标注) | PAT | `[P]` | 专利 |
| `newspaper` | newspaper/article(标注) | NEWS | `[N]` | 报纸文章 |
| `dataset` | dataset/misc(标注) | DATA | `[DB/OL]` | 数据集 |
| `software` | software/misc(标注) | COMP | `[CP/OL]` | 软件 |
| `manual` / `booklet` | manual/booklet | BOOK | `[M]` | 手册/小册子 |
| `electronic` | online/misc/webpage | ELEC | `[EB/OL]` | 电子资源 |
| `preprint` | preprint/misc(eprint) | ELEC/UNPB | `[EB/OL]`/`[J]`(已发表) | 预印本 |
| `other` | misc | GEN | `[Z]` | 其他 |

未知类型默认 `other`→`[Z]`，并在 `uncertainty` 标注。

## 4. 作者规范化

- 分隔符统一为 `; `（BibTeX `and`、RIS 多 `AU`、中文 `、`/`，`/`；` → `; `）；连续的 2–4 字中文姓名也允许以单空格分隔。
- 英文 `Family, Given` 与 `Given Family` 统一解析为 `Family, Given`；连字符名逐段取首字母，GB/T 为 `M W`，APA 为 `M.-W.`。
- 中文名：内部拆为姓与名以便兼容旧结构，但正文著者—年标记和渲染使用完整姓名，不只输出姓。
- 机构作者（如 "WHO"、"World Health Organization"、"OpenAI"）整体视为一个作者串，不拆分；
  BibTeX 输出以 `{...}` 保护机构名，含机构关键词的未加括号输入也按机构识别。
- BibTeX 作者值可用 `and`、RIS 可用多 `AU`；输出 BibTeX 时多作者分隔符必须是 `and`，
  不得直接沿用 canonical 的分号。
- 常见 LaTeX 重音（如 `Garc{\'i}a`、`M{\"u}ller`）解析时还原为 Unicode，保留 LeCun/DiMaio
  等内部大小写。
- 佚名（Anon./匿名）保留原样并在 `uncertainty` 标注。
- 仅作者数用于去重键与渲染截断（GB/T 取前 3 作者 + 等/et al.，APA 取前 20），**不删除原始作者**。

## 5. 缺失字段处理（不得补造）

- 缺 `year`：格式转换时输出 `[年份不详]` 或省略，`status=incomplete`，不猜年份。
- 缺 `doi`：核验改走「题名+作者+刊名」检索或原文比对；仍失败 → `unverified`。
- 缺 `authors`：去重键退化为题名+年，合并置信度降级，标记 `ambiguous`。
- 缺 `pages`/`volume`/`issue`：渲染省略对应位置，`uncertainty` 标注「字段缺失」。
- 任何缺失字段**保持为空**，不在文档/文末列表中写占位假值（如 `0`、`N/A` 编造具体值）。

## 6. 全半角与标点

- 输入阶段 `NFKC` 归一化；`\u3000`、`\u00a0` → 空格；连续空白折叠为单个空格。
- 中文文献标点按 GB/T 7714—2015 使用中文标点（`.` 在中文条目中可统一为 `.`，视目标期刊而定；
  本 Skill 默认 GB/T 布局用中文逗号/句号，英文条目用英文标点）。
- DOI 一律小写并去句末标点；不配对的右括号视为包装符，成对括号内部结构保留。
  ISSN/ISBN 去连字符仅用于比对，渲染时按目标格式决定是否回填连字符。
