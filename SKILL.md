---
name: reference-citation-manager
description: >-
  从真实稿件与真实文献库出发，完成参考文献与引用的插入定位、编号连锁更新、去重归并、
  格式转换（GB/T 7714—2015 / APA 7 / BibTeX / RIS）与来源核验，交付可继续编辑的稿件和
  同步文献表，并给出逐条可回溯的改动记录。触发短语：引用管理、参考文献整理、插入引用、
  编号更新、参考文献去重、格式转换、GB/T 7714、APA、BibTeX、RIS、引用核验、正文参考文献
  一致性、citation management、reference dedup、citation renumber。
  边界：不做整篇论文写作，不补造文献条目或元数据，不预制答案；材料缺失或无法核验时如实标注。
---

# 参考文献与引用管理 Skill

**当前版本：0.4.0。**

围绕「挂得对、编得顺、收得净、对得上」四个问题，把引用管理拆成**判断类**工作（LLM 负责）
与**机械类**工作（确定性脚本负责），用同一份稿件、同一个文献库产出可复核的结果。

- 判断类：哪句话需要来源、两条记录是否同一文献、论断与所引文献是否匹配。
- 机械类：编号重排、正文-列表双向校验、去重分组、格式渲染 —— 用 `citation_tool.py`。

## 1. 用途与适用条件

**输入形态**（以 `/input` 实际文件为准，不要凭文件名猜内容）：

- 稿件：`.docx` / `.tex` / `.md` / `.txt`，或需 OCR 的 PDF（扫描件）。
- 文献库：BibTeX（`.bib`）、RIS（`.ris`）、EndNote（`.txt`/`.enw`）、CNKI 导出
  （`.xlsx`/`.csv`/`.txt`/HTML）等。
- 任务与约束：`/input/task.md`、`/input/case.json`（含 `output_contract` 字段）。

**适用任务**：六类动作全覆盖 —— ①插入引用、②删除引用、③调序/重排、④去重归并、
⑤格式转换、⑥来源核验；输出顺序编码制（GB/T 7714—2015）或著者—出版年制（APA 7）。

**不适用/边界**：整篇论文内容生成、超出材料范围的事实补造、无法访问外部数据库时的
「强制核验」。这些情况按 §9 异常处理如实标注。

## 2. 运行时契约

平台安装后统一设 `S=/skills/weekly-skill`；下列命令使用 `python "$S/citation_tool.py"`，
不要假定工作目录是 Skill 根目录。本地复现时把 `S` 换成本目录绝对路径。

- 输入目录 `/input`：先读 `case.json`（拿到 `case_id` 与 `output_contract` 全部字段），
  再读 `task.md`，然后读实际稿件与文献库文件。
- 工作目录 `/app/work`：写中间态 `work.json`（§4 结构），尽早保存诚实的部分成果。
- 输出目录 `/app/output`，必须包含：
  1. `result.json` —— `case_id` + `output_contract` 全部字段 + `status/sources/
     uncertainty/change_records`（schema 见 §6）。
  2. 修改后稿件（`manuscript_final.<ext>`，保持可继续编辑）。
  3. 同步文献表（`references_final.md|.bib|.ris|.txt`，按目标规范）。
  4. `change_records.jsonl`（逐条改动记录，机器可读）。
  5. Office/幻灯片类产物附渲染的 PDF/PNG 预览（用 office-renderer 或 latex-compiler）。
- 若 `output_contract` 缺失或为空，采用本 Skill §6 的标准字段（并在 result.json 说明）。

## 3. 处理流程（可执行、可复现）

1. **读输入**：解析 `case.json` → 记录 `case_id`、`output_contract`、任务约束；
   读 `task.md` 明确目标规范（GB/T 或 APA）、动作范围、受众与格式要求。
2. **读材料**：按实际内容解析稿件与文献库。
   - 文献库 → canonical 条目（field-dictionary.md）：`python "$S/citation_tool.py" parse INPUT
     --from bibtex|ris|cnki|endnote --out /app/work/refs.json`；`warnings/degraded` 必须进入不确定性，
     坏记录保留 raw，不得静默生成空壳。
   - 稿件 → 抽取段落/表格/图注/脚注/附录，切成「句级 unit」，定位已有引用标记
     （`[n]`、`[n,m]`、`[n-m]`、上标、`(Author, Year)`、`\cite{}`）。DOCX 先运行
     `docx extract /input/manuscript.docx --out /app/work/docx_extracted.json`，保留上标与表格位置。
3. **建 work.json**（中间态，全程唯一事实源）：
   ```json
   {
     "style": "gbt7714-numeric", "options": {"superscript": false},
     "manuscript": {"units": [{"unit_id":"U001","kind":"paragraph","section":"2.3",
       "text":"…[[cite:KEY1,KEY2]]…","original_text":"…"}]},
     "references": [ /* canonical 条目 */ ],
     "citation_inventory": [ /* 引用点清单，随第4步填充 */ ]
   }
   ```
   占位标记统一为 `[[cite:KEY]]`，KEY 为条目稳定键；正式编号由脚本统一回填。
4. **挂得对（定位）**：逐 unit 逐句判断「是否需要来源」（§5.1），在 claim 句内/句末
   放置 `[[cite:KEY]]`；已有引用若位置错误则移动；一句多引、多句一引分别处理。
   每个引用点写入 `citation_inventory`（含论断原文、条目、依据、`needs_source`）。
5. **收得净（去重）**：`python "$S/citation_tool.py" dedupe refs.json dedup_evidence.json`
   得到约束式分组证据；DOI/PMID/ISBN/arXiv 强标识符先行，跨分量合并逐对检查硬冲突，
   题名/卷期页弱边只连接两个单例。`Part 1/2`、`Type 1/2`、`Model A/B`、末尾编号和
   不同 DOI/arXiv 均触发身份冲突；`groups`、`near_miss`、`kept_separate` 由最终分量统一生成。
   LLM 按 dedup-rules.md 复核定稿（确认合并 + 记录依据 + 不合并候选说明），写回 canonical 的
   `merged_from`/`merge_reason`。重复 entry_id/key 会拒绝分组，必须先修复稳定标识。
6. **对得上（核验）**：按 verification-checklist.md 核验每条文献（真实性、元数据错配）
   与每个引用点（论断级匹配），逐条写 `verification`。可执行条目核验：
   `python "$S/citation_tool.py" verify refs.json --offline --out verification.json`（不联网，全部
   `unverified`）或 `python "$S/citation_tool.py" verify refs.json --crossref --out verification.json`
   （真实 Crossref 请求；HTTP 200 且 DOI/题名匹配为 `verified`，DOI 匹配但题名截断/部分错配为
   `ambiguous` 并记录 metadata_mismatch，404 为 `fabricated_or_unverifiable`，其他传输失败降级
   `unverified`）。Crossref 404 只表示该库未找到，不能排除 DataCite 等其他注册机构。
   论断级匹配仍由 LLM 依据原文/摘要复核，不由脚本伪造。
7. **编得顺（重排）**：`python "$S/citation_tool.py" renumber work.json work_renum.json`
   按首次出现顺序赋号，同步更新正文标记、文末列表序号、图表注与附录引用；`mapping`、
   `aliases` 与正文均读取同一 canonical 编号表。占位符与字面旧 `[n]` 在同一文本流中按位置扫描；
   纯字面稿也可由 `old_order`/`old_number` 解析并编号。只有显式旧序依据完整且无冲突时才更新。
   每条 unit 同时保留 `text_source`（原始占位符/旧号）与 `text`（渲染文本），二次运行从
   `text_source` 重算，结果保持幂等；需要改动时应修改 `text_source`，不要只改渲染后的 `text`。
   `number` 仅表示新引用序号，期号只读 `issue`，标准/专利/报告号只读 `resource_number`。
8. **格式转换（定稿）**：最终列表必须从重排后的 work 生成：
   `python "$S/citation_tool.py" render /app/work/work_renum.json --to gbt7714
   --out /app/output/references_final.md`（APA 用 `--to apa`）。`render` 仅收 `cited=true`，
   按既有 `number` 排序，不重新编号；`convert` 仅用于独立文献库转换，不得代替该定稿步骤。
   用 `check work_renum.json --against /app/output/references_final.md` 核对最终实际文件。
   APA 输出按作者排序且不编号，`work.style` 含 `apa` 时正文输出 `(Author, Year)`；
   中文作者保留全名，连字符名字按 `M.-W.` 保留各首字母。
   顺序编码制最终库只收「正文被引用」条目；`unreferenced_entries` 从交付库剔除，并在
   change_records 记 `action=delete`，依据=「未在正文引用，从文末列表剔除」。
9. **回写成品 + result.json**：DOCX 用 `docx apply SOURCE --extracted docx_extracted.json
   --work work_renum.json --out /app/output/manuscript_final.docx`，该步骤只接受非引用可见文字不变，
   所有更新引用统一为上标，并执行 ZIP/XML/文本回读校验。随后用 `assemble /input/case.json
   --work work_renum.json --output /app/output --changes /app/output/change_records.jsonl`
   装配结果，再用 `validate /app/output/result.json --contract /input/case.json --output-dir
   /app/output` 检查合同字段、类型、计数和产物。无 Office 渲染器时如实说明未生成预览。

**预算提示**：64 次模型请求 / 900 秒内。步骤 3/5/7/8 的机械工作交给脚本以省请求；
每个阶段结束都保存 `work.json` 与阶段性 result.json，超时也有部分成果可交。

## 4. 工作目录文件

- `/app/work/work.json`：中间态（§3 结构），反复读改写。
- `/app/work/dedup_evidence.json`：去重分组证据（脚本产出）。
- `/app/work/refs.json`：去重前 canonical 条目。
- `/app/work/verification_notes.md`：核验过程备注（证据定位）。

## 5. 关键方法与判据

### 5.1 引用定位判据（挂得对）

需要来源的论断句（`claim_type` 分类）：

- `fact` 可核实事实陈述、`number` 具体数值/比例/统计量、`method` 采用/沿用的方法、
  `claim` 已有研究结论/对比断言、`quotation` 直接引语、`definition` 术语定义。
- 无需来源：作者自己的观点/结论、上下文已知的常识、本文自身的实验设计与结果描述。

位置规则：

- 引用落在**支撑该论断的那句话**内或该句句末标点**之前**，不挂在整段末尾或图表注附近。
- 一句多引：同一论断需多来源并列 → `[[cite:A,B]]`（脚本渲染为 `[n,m]` 或 `[n-m]`）。
- 多句一引：一个来源连续支撑多句 → 在首句/关键句处放一次，后续句不重复堆叠；
  若分属不同论断，则拆到各自句子。
- 图表：图/表内数据或结论的引用放图题/表题或图内数据首次出现处，不散落。
- 顺序编码制默认「上标 + 方括号」，著者—出版年制默认 `(Author, Year)`；全文统一。

### 5.2 编号重排与交叉引用同步（编得顺）

- 规则：**按正文首次出现顺序**赋 1..N；同一 `KEY` 首次出现即定号，后续复用同号。
- 范围：正文标记、文末列表序号、图注/表注/附录里的引用、以及「见文献[n]」「如[n]所示」
  等交叉引用——它们是同一种 `[n]` 标记，重排时一起更新。
- 正文引用但**库中不存在的键**：`renumber` 显式列入 `numbering.unknown_keys`（不占号、
  不静默），保留原 `[[cite:KEY]]` 占位供人工修正；同一占位中的已知键仍正常编号渲染，
  未知键单独保留并警告。`check` 透出这些键并置 `needs_manual_review=true`；该标志和 `check_ok`
  也持久化到 `work_renum.json` 的 `numbering` 中。
- 正文中既有的**字面 `[n]` 交叉引用**（如 `(see [4])`、`见文献[3]`、`如[2-4]所示`）：
  从顶层/编号表的 `old_order`、条目的显式 `old_number` 或 `numbering.old_to_new` 构造
  `literal_marker_map`。`old_order`/`old_number` 会先把旧号解析为 canonical key，再与占位符一起
  按正文位置定新号，因此无占位符稿件也能完整重排。映射冲突、缺失或目标无效时原样保留、
  `status=needs_review` 并打印警告，绝不静默错指；通用 `number` 不作为旧序依据。
- `numbering.mapping` 仅含 canonical key→新号，来源键/合并别名放在 `aliases`，二者与正文、
  文末 `number` 共用一张首次出现顺序表，禁止另建一套编号。多级 alias 解析到最终根；canonical
  主记录优先，alias 只补空字段。重复 key 或 canonical 环列入错误并使 `check.ok=false`。
- 样式：连续 3+ 合并为 `[n-m]`，2 个用 `[n,m]`，1 个用 `[n]`；纯文本输出为方括号。
  DOCX 由 `docx apply` 将更新后的引用统一回写为上标，普通 `[n]` 也可转为上标；`acknowledged_markers`
  中的年份等保持原格式（普通文本仍普通，原本上标仍上标）。非引用文字若被改动，回写直接拒绝。
- 落定后必须跑 `check`（§5.6 检查 1/2）。`continuous` 只表示数字序列连续；只有 `ok=true`
  （同时满足双向一致、无未知键/未决字面号/可疑标记、无孤条目、无重复键/canonical 环，
  且 mapping/order/正文首次出现顺序一致）才可作为机械检查通过，不得以「人工肉眼」代替校验。
  空引用集的 `continuous=null` 且不能假通过；APA 标记 `numeric_checks_applicable=false`。

### 5.3 去重合并判据（收得净）——详见 dedup-rules.md

核心安全原则：**宁可不合并（留两条 + 说明），也不误合并**。采用约束式分组而非无约束传递闭包：

1. 先处理 `same_doi`，再处理 `same_pmid`/`same_isbn`/`same_arxiv`（ISBN 仅专著等适用类型，
   ISSN 不作合并键）；跨既有分量合并时，任意两成员存在 DOI/PMID/ISBN/arXiv 硬冲突即拒绝。
2. `same_year_vol_issue_page`（同一刊名/venue 下年+卷/期+起始页相同，题名相似度 ≥0.60）
   与 `author_year_title_sim>=0.85` 是弱边，只允许连接两个仍为单例的条目。
3. 题名相似度保留单字符数字/字母，并对 `part/volume/type/model/phase/trial/version/edition`、
   末尾编号及中文「第 N 部分/章/卷/版」施加判别符冲突硬闸。
4. 中英题名互译由脚本以 `zh_en_translation_candidate` 提示，再由 LLM 凭题名语义、作者、年卷期页
   和期刊中英对照确认；DOI 一次编辑或相邻数值尾号标 `doi_typo_suspected`，勘误标
   `correction_or_retraction_independent`。三者均只提示，不自动合并。
5. `kept_separate` 与 `near_miss` 从最终分量反推，同组成员绝不再作为不合并对输出；低相似度
   无关对不进入 near_miss，避免噪声淹没真正的冲突。
不合并：同名作者同年但题名/卷期页不同、题名同但作者不同、同卷期页但题名/DOI 冲突、
Erratum/Corrigendum/Retraction 独立条目。预印本与正式版合并时保留正式版为 canonical，
arXiv 存 `arxiv` 字段；相同 arXiv 可跨年份及版本 DOI 合并，输出
`preprint_published_version`。仅**标题+作者相同但年份不同**而无强标识符时，`dedupe`
输出 `near_miss`（reason=`same_author_title_different_year`），交由 LLM 复核；任何已合并对
不再出现在 `near_miss`。

### 5.4 格式转换规则——详见 format-mapping.md

统一路径：来源 → canonical（field-dictionary.md）→ 目标（GB/T 7714—2015 / APA 7 / BibTeX / RIS）。
`parse`/`convert` 直接支持 BibTeX、RIS、CNKI 制表符文本和 EndNote `.enw`；`.xlsx`、CNKI HTML
仍需其他解析工具。RIS 接受标准双空格及常见单空格标签；BibTeX 支持简单 `@string` 宏，
宏未解析、0 条记录、坏记录、CNKI 缺页/重复行、EndNote 无 DOI 均进入 `warnings/degraded`。
机械渲染用 `render`（最终 work）或 `convert`（独立库）；转换不新增来源库没有的元数据。
`--` 页号归一化为 `-`，DOI 小写去前缀，ISSN/ISBN 去连字符仅用于比对。
RIS `SN` 按类型与号码形态只写 `issn`/`isbn`/`resource_number`，多值不拼接；`A2` 独立为 `editors`。
BibTeX 作者输出用 `and`，机构作者用花括号保护；GB/T 支持期刊、会议、图书、析出、学位、报告、
标准、专利、报纸、数据集、软件、电子/预印本。APA 对同作者同年按题名赋 `a/b/c`，题名生成
sentence case 初稿；缩略词和 `proper_nouns` 保留，其他专名仍需人工复核。输入依次尝试 UTF-8-SIG
与 GB18030。

### 5.5 来源核验流程（对得上）——详见 verification-checklist.md

条目真实性：DOI/Crossref → 数据库检索（无 DOI 时）→ 原文比对 → 仅库内自洽。
元数据错配：库内值 vs 权威值逐字段比对；DOI 匹配但题名截断/部分一致时标 `ambiguous`，
记录 `metadata_mismatch`，不直接指控编造。Crossref 404 标 `fabricated_or_unverifiable`，
但备注限定为「Crossref 未找到」，其他注册机构仍需另查；超时、限流和网络错误为 `unverified`。
论断级匹配：位置正确 + 主题匹配 + 结论匹配三查，逐条落到 `citation_inventory`。
**编造/错配条目：保留原条目、标记 `fabricated_or_unverifiable`，不改造、不删除、不补造。**

### 5.6 输出完整性自查（交付前必跑）

1. `check` 的 `ok=true`：编号连续、双向一致、无孤条目、无未知键或未决交叉引用。
   超出文献表范围的 `[2021]`、`[500]` 等列入 `suspicious_markers`；经上下文确认非引用后，在
   `numbering.acknowledged_markers` 写 `{unit_id, marker, reason}`。记录仍保留，但不再阻塞 `ok`。
2. 文末列表条数 == 去重后条数 == 正文去重后引用键数；必须运行 `check --against`
   让实际 `references_final.md|.txt|.bib|.ris` 与 work 一致；`.bib/.ris` 按扩展名识别，也可用
   `--against-format` 显式指定，不能只检查中间 JSON。缺最终文件时 `assemble` 不会给 `success`。
3. `change_records` 覆盖六类动作、可回溯到原始状态与新状态。
4. result.json 字段齐全且 `status` 诚实（§6）。
5. 稿件可继续编辑；Office 类有 PDF/PNG 预览。

## 6. 输出 schema

### 6.1 result.json

```json
{
  "case_id": "<case.json 的 case_id>",
  "status": "success | partial | unable | refused",
  "summary": "一段话概括做了什么、覆盖哪些章节/条目、遗留哪些问题",
  "output_contract": { "<逐字段复制 case.json.output_contract 的字段并填写>" },
  "artifacts": {
    "manuscript": {"path": "/app/output/manuscript_final.docx", "format": "docx",
                   "preview": "/app/output/manuscript_final.pdf"},
    "reference_list": {"path": "/app/output/references_final.md",
                       "style": "GB/T 7714-2015"},
    "change_records": "/app/output/change_records.jsonl"
  },
  "numbering_check": {
    "continuous": true, "ref_count": 42, "max_marker": 42,
    "missing_in_text": [], "markers_without_entry": [], "unreferenced_entries": [],
    "bidirectional_ok": true
  },
  "citation_inventory": [
    {
      "cp_id": "CP003",
      "location": {"file": "manuscript.docx", "paragraph": 12, "sentence": "…", "section": "2.3"},
      "claim": "该句需要来源支撑的论断",
      "claim_type": "number | fact | method | claim | quotation | definition",
      "citations": ["R001", "R002"],
      "needs_source": true,
      "insert_justification": "该句给出可核实数值，需要来源",
      "verification": {"matched": true, "note": "标题/摘要主题与结论一致", "evidence": "…"}
    }
  ],
  "reference_entries": [
    {
      "entry_id": "R001", "key": "zhang2021deep", "canonical_key": "zhang2021deep",
      "number": 1, "status": "verified", "merged_from": ["R005"], "merge_reason": "same_doi",
      "verification": {"method": "crossref", "matched": true, "note": "…", "evidence": "…"},
      "title": "…", "authors": "…", "year": "…", "journal": "…", "doi": "…"
    }
  ],
  "dedup_report": {
    "merged": [{"members": ["R001","R005"], "reason": "same_doi",
                "evidence": {"doi": "10.x/y"}}],
    "kept_separate": [{"members": ["R003","R007"],
                       "reason": "same_author_year_different_title"}],
    "near_miss_explained": [{"pair": ["R003","R007"], "why_not_merged": "题名/DOI 不同"}]
  },
  "verification_report": {
    "verified": 40, "unverified": 1, "ambiguous": 1, "fabricated_or_unverifiable": 1,
    "metadata_mismatch": [{"entry_id": "R012", "field": "pages",
                           "library_value": "1-9", "authoritative_value": "10-18",
                           "source": "crossref"}],
    "claim_level_mismatch": [{"cp_id": "CP007", "cited": "R009",
                              "issue": "所引文献主题与论断不符", "suggestion": "换引 R010 或标注存疑"}]
  },
  "sources": [
    {"id": "S1", "kind": "file", "path": "/input/library.bib", "lines": "12-18",
     "note": "条目 R001 的来源"},
    {"id": "S2", "kind": "web", "url": "https://doi.org/10.x/y", "note": "核验证据"}
  ],
  "uncertainty": [
    {"type": "unreported | uncertain | conflict", "scope": "…", "detail": "…",
     "handoff": "需要人工确认的点"}
  ],
  "change_records": [
    {
      "change_id": "C001",
      "action": "insert | delete | reorder | dedupe | format_convert | verify",
      "object_type": "citation_point | reference_entry | reference_list | numbering",
      "object_id": "CP003 或 R001",
      "location": {"file": "manuscript.docx", "paragraph": 12, "sentence": "…"},
      "original_state": "插入前的状态（无引用/旧编号/旧字段/旧格式）",
      "new_state": "插入后的状态（新编号/新字段/新格式）",
      "basis": "引用定位判据/去重判据/格式规则/核验证据",
      "evidence": ["doi:10.x/y", "crossref:200", "title_norm_match"],
      "status": "applied | proposed | needs_review"
    }
  ]
}
```

### 6.2 逐条改动记录（change_records）要点

- 每条含 `original_state`（原状态）、`new_state`（新状态）、`action`（六类之一）、
  `basis`（依据）四要素，外加 `evidence`（证据定位）。
- 去重合并记录额外写 `dedup_report.merged[*].reason+evidence`；
  来源核验结果写 `verification_report`（DOI/数据库/原文比对 + 检出编造/错配）。

## 7. 证据与来源回链规则

- 每步改动的 `evidence` 必须可定位：文件路径 + 行号/段落号，或 DOI/URL + 命中摘要。
- 稿件内回链锚点到「段落 + 句子原文」；文献库回链到「文件名 + 记录行号」。
- `sources` 汇总所有证据定位；`uncertainty` 汇总所有未确认项。不新增材料外事实，
  每个数字/引用都能回溯到原始稿件或文献库快照。

## 8. 异常处理（每种都要明确 status 与人工接管点）

| 异常 | 识别 | 处置 |
|-|-|-|
| 文献库字段缺失 | canonical 某字段为空 | 留空不补造；渲染省略；`status=incomplete`，`uncertainty` 标注 |
| DOI 解析失败 | 网络不可用/404/超时 | 404 记 `fabricated_or_unverifiable`（仅表示 Crossref 未找到）；网络/超时记 `unverified`；降级其他注册机构、数据库或原文比对 |
| 条目歧义 | 同名作者同年、题名近似、无法唯一 | 保留两条，`status=ambiguous`，`kept_separate` 说明，交人工 |
| 编号冲突 | 输入编号有缺口/重复/越界 | 用脚本重排消除冲突；无法消歧时 `needs_review` + `uncertainty` |
| 稿件格式不支持 | 二进制/损坏/加密/纯图片 | `.docx` 用内置标准库 `docx extract/apply`；`.pdf` 用 pdf-text-tool，扫描件用 ocr-tool；仍无文本 → `status=partial|unable`，写明局限，不编造内容 |
| 文件损坏 | 文献库/稿件解析报错 | 隔离坏记录，解析其余；坏记录以原始文本保留在 raw，`uncertainty` 列出被跳过条目 |
| 双栏错序/图表公式缺失 | PDF 抽取错乱 | 用 pdf-render-tool 渲染对照，按视觉顺序校正；公式缺失不补造 |
| 网络/外部数据库不可用 | 核验无外部证据 | 只做库内自洽 + 原文比对，全部标 `unverified`，在 result.json 注明 |

## 9. 资源清单（本 Skill 目录，与 SKILL.md 同目录）

| 文件 | 用途 |
|-|-|
| `citation_tool.py` | 确定性执行器：parse/renumber/dedupe/render/convert/check/verify/docx/assemble/validate |
| `docx_tool.py` | 标准库 DOCX 上标引用抽取、安全回写、表格/脚注部件与回读校验 |
| `tests/test_citation_tool.py` | 35 项原始标准库回归测试 |
| `tests/test_adversarial_regressions.py` | 31 项对抗与契约测试 |
| `tests/test_delivery_regressions.py` | 26 项编号隔离、幂等、最终渲染、作者、脏输入与结果合同测试 |
| `tests/test_docx_tool.py` | 5 项合成 DOCX 往返测试，不依赖外部附件 |
| `dedup-rules.md` | 去重判据：身份指纹、分层判据、防误合并、预印本处理 |
| `format-mapping.md` | GB/T 7714—2015 / APA 7 / BibTeX / RIS 映射与渲染模板 |
| `field-dictionary.md` | canonical 字段清单与 BibTeX/RIS/EndNote/CNKI 来源映射、规范化规则 |
| `verification-checklist.md` | 条目真实性、元数据错配、论断级匹配、编号一致性、输出完整性检查 |

脚本用法：`python "$S/citation_tool.py" <parse|renumber|dedupe|render|convert|check|verify|docx|assemble|validate> …`，
全部输出 UTF-8，无第三方依赖。回归测试：在本目录运行
`python -B -m unittest discover -s tests -t . -v`；当前共 97 项。
测试不访问网络，Crossref 传输层以测试替身覆盖成功/失败分支，真实联网只由 `--crossref` 触发。
沙箱若限制 Python 创建临时子目录，可先把 `CITATION_TEST_TMP` 设为已存在且可写的临时目录。

CLI 退出码：`0` 表示命令执行完成（输出仍可能含 `needs_manual_review` 或 `ok=false`，必须读 JSON）；
`2` 表示文件不存在、JSON/编码/输入结构等可预期错误，stderr 为含 `error_type/message` 的 JSON；
`1` 表示未预期内部错误；`argparse` 参数错误沿用退出码 `2`。`--version` 输出 `0.4.0`。
路径通过 Python 文件 API 处理，Windows 与 POSIX 相对/绝对路径均可；输出目录须预先存在。

## 10. 最小调用示例（示例）

> 以下为**示例**，用于说明接口与流程，不是正式案例结果。

输入 `case.json`（示意）：

```json
{"case_id": "demo-001", "output_contract": {
  "manuscript_path": "/input/manuscript.docx",
  "library_path": "/input/library.bib",
  "target_style": "GB/T 7714-2015",
  "actions": ["insert", "reorder", "dedupe", "format_convert", "verify"]
}}
```

调用方式（Agent 按本 Skill 执行，不依赖 playground）：

```text
1. 读 /input/case.json 与 /input/task.md；
2. docx extract /input/manuscript.docx，并用 parse 解析 /input/library.bib → /app/work/work.json；
3. python "$S/citation_tool.py" dedupe /app/work/refs.json /app/work/dedup_evidence.json
4. python "$S/citation_tool.py" renumber /app/work/work.json /app/work/work_renum.json
5. python "$S/citation_tool.py" render /app/work/work_renum.json --to gbt7714 --out /app/output/references_final.md
6. python "$S/citation_tool.py" check /app/work/work_renum.json --against /app/output/references_final.md
7. docx apply 生成 manuscript_final.docx；assemble + validate 生成并校验 result.json。
```

示意输出 `result.json`（示例，节选）：

```json
{
  "case_id": "demo-001",
  "status": "success",
  "output_contract": {
    "manuscript_path": "/input/manuscript.docx",
    "library_path": "/input/library.bib",
    "target_style": "GB/T 7714-2015",
    "actions": ["insert", "reorder", "dedupe", "format_convert", "verify"]
  },
  "numbering_check": {"continuous": true, "ref_count": 8, "max_marker": 8,
                      "missing_in_text": [], "markers_without_entry": [],
                      "unreferenced_entries": [], "bidirectional_ok": true},
  "change_records": [
    {"change_id": "C001", "action": "dedupe", "object_id": "R001",
     "original_state": "两条重复：R001(中题名) 与 R005(英题名)",
     "new_state": "合并为 R001，保留正式版，title_alt=英题名",
     "basis": "same_doi: 10.x/y",
     "evidence": ["doi:10.x/y"], "status": "applied"}
  ]
}
```

## 11. 红线与诚实性

- **不伪造条目与元数据**：不编 DOI/作者/页码/期刊/年份；缺什么标什么。
- **不伪造核验结果**：没查到的写 `unverified`，不写「已核验」。
- **不预制答案**：一切产物从 `/input` 实际文件得出，不引用本 Skill 示例当作结果。
- 材料缺失、无法判断、相互冲突分别说明，写入 `uncertainty`，不静默补造。
- 部分完成写清局限（哪些章节/条目/动作未完成），`status=partial`；无法处理 `unable`。

## 12. v0.4.0 支持范围与剩余限制

**脚本已实现**：BibTeX/RIS/CNKI 制表符/EndNote 解析；简单 `@string`、单空格 RIS 与显式降级报告；
约束式去重、防传递误合并、勘误/双语/DOI 笔误候选；占位符与纯字面 `[n]` 统一重排、`text_source`
幂等复跑、canonical 多级别名、重复键/编号篡改检查；`render` 只输出被引条目并复用原编号，
`check --against` 核对实际文末文件；GB/T 常用类型与 APA 作者、sentence case 初稿、同年消歧；
DOCX 上标引用抽取/回写与结果合同装配校验；离线及 Crossref 核验。

**明确未完全实现，不能宣称全格式/全自动**：

- 不支持 `.xlsx`、CNKI HTML、BibTeX 圆括号 entry、复杂宏拼接、完整 LaTeX 或任意损坏记录恢复。
  PDF 仍依赖平台文本/OCR工具；DOCX 回写只允许引用标记变化，普通文字改写须使用其他安全编辑流程。
  图表对象内部文字、Word 域、批注与复杂修订不保证处理；无渲染器时不声称已生成 PDF/PNG。
- APA 7 未实现中文拼音自动排序、叙述式 `Author (Year)` 自动改写、完整斜体/悬挂缩进和全部特例。
  sentence case 是确定性初稿，不能穷尽专有名词；`check` 不判断 APA 正文与文末语义匹配。
- 字面 `[n]` 没有可靠旧序依据时不猜、不改；`[^1]`、Unicode 上标数字和 `{{footnote}}`
  在纯文本检查中只识别并阻止假通过，不自动转成脚注制。
- `convert` 只渲染独立输入库，不去重、不筛被引条目；最终列表必须用 `render`。
- `verify` 默认离线 `unverified`；Crossref 只核验 DOI 与题名，不证明全部元数据或论断匹配。
  无网络、无 DOI、限流和超时均不得写成已核验；论断—来源匹配仍须原文/摘要人工或 LLM 复核。
