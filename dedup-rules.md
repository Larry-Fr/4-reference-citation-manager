# 去重与条目归并判据（dedup-rules）

目标：把同一篇文献的多种表现形式（中英文题名、预印本 vs 正式版、期刊 vs 会议版、
不同数据库导出）合并为一条，同时**绝不误合并**同名作者的不同文献。每个合并/不合并
决定都必须可解释、可回溯（记录判据代码 + 证据字段）。

## 1. 身份指纹（identity fingerprints）

对每条 canonical 记录计算：

| 指纹 | 说明 | 强度 |
|-|-|-|
| `doi` | 规范化 DOI（小写、去前缀） | 最强 |
| `arxiv` | arXiv 编号（`YYMM.NNNNN`，去 vN） | 强 |
| `pmid` | PubMed ID | 强 |
| `isbn` | ISBN（去连字符） | 强（专著） |
| `author_year` | 第一作者姓（中文用全名）+ 作者数 + 末作者姓（中文用全名）+ 年 | 中 |
| `title_norm` | 规范化题名（小写、去变音符/标点/停用词） | 中 |
| `locator` | 卷 + 期 + 起始页（页码取整数，去前导 0） | 强（期刊） |

## 2. 分层合并判据与约束式分组

> 合并的实质是「同一条 canonical 记录 + 一条 merge_reason」；所有成员 ID 记入
> `merged_from`，原始字段保留在 `raw`。合并后 metadata 取「信息最全 + 已核验」的记录。
> 判据命中只形成候选边，不允许无条件传递闭包。

1. **`same_doi`**：规范化 DOI 相同 → 同一文献；但勘误/撤回独立出版物除外。
2. **`same_arxiv` / `same_pmid` / `same_isbn`**：任一强标识符相同 → 同一文献；
   `same_isbn` 仅对图书、章节、学位论文、报告、会议等适用类型生效，ISSN 永不作为合并键。
3. **`same_year_vol_issue_page`**：**同一刊名/venue 下**年 + 卷/期 + 起始页完全相同，
   且 DOI 不冲突、题名相似度 ≥0.60、不是勘误/撤回 → 同一篇文章。判据要求
   `journal`/`venue` 非空且相同；不同刊、刊名缺失、DOI 不同或题名不同时**不**按此判据合并
   （宁可不合并也不误合并）。冲突候选进入 `near_miss`，不得同时进入 `groups`。
4. **`author_year_title_sim>=0.85`**：作者-年键相同 且 题名相似度 ≥ 0.85 → 同一文献
   （覆盖标点/大小写/副标题/数据库字段差异）。
5. **`zh_en_translation_candidate`**（需 LLM 确认，不自动执行）：脚本在中英文题名、相同中文作者、
   年卷期页一致但刊名不同的时候给出候选；再由 LLM 核对题名语义与期刊中英文对照。
   `doi_typo_suspected` 仅提示 DOI 一次编辑或相邻数值尾号，仍保持 DOI 冲突并人工核验。

判据 1–4 由 `citation_tool.py dedupe` 自动给出分组证据；判据 5 由 LLM 依据
「题名语义 + 作者 + 年 + 卷期页 + 期刊中英文对照」判断，并在 `merge_reason` 写明依据。

**分组算法硬约束：**

1. 条目 `entry_id/key` 必须唯一；重复 ID 会使序列化证据失去可区分性，脚本直接报错。
2. 先处理 DOI，再处理 PMID、适用类型的 ISBN、arXiv。两个既有分量若要连接，逐对检查所有
   跨分量成员；任一 DOI/PMID/ISBN/arXiv 冲突或勘误关系都会阻止整条桥接边。
3. 题名/作者-年/卷期页属于弱证据，只允许连接两个仍为单例的条目；不得把两个强标识符组
   或既有弱组继续传递合并。弱边被该规则拒绝时输出 `weak_edge_requires_singletons`。
4. 最终 `kept_separate` 由分量反推；任何同组成员对都从 `kept_separate` 和 `near_miss` 删除。
   低相似度且没有定位符/强标识符关系的无关对不进入 `near_miss`。

## 3. 预印本 vs 正式版

- 判据 1–4 命中且一条为 preprint（`type=preprint` 或仅有 `arxiv`）、另一条为已发表
  （有 journal/volume/pages/doi）→ 合并，**保留正式版为 canonical**；相同 arXiv 可跨年份，
  预印本 DOI 与正式版 DOI 不同不视为身份冲突。`arxiv` 与预印本标题存入
  `arxiv`、`title_alt`，`merge_reason` 写 `preprint_published_version`。
- 仅有 arXiv 号、无正式版 → 保留为 `preprint`，不臆造期刊信息。
- 正式版字段冲突（如 arXiv 版页码与期刊版不同）→ 以正式版为准，差异记入 `uncertainty`。
- 判据 3/4 未命中（例如预印本与正式版**年份不同**）时，`dedupe` 会在「标题+作者相同、
  年份不同」时输出 `near_miss`（reason=`same_author_title_different_year`），LLM 复核
  后再决定是否按 `preprint_published_version` 合并，不再静默跳过。

## 4. 防误合并（同名作者不同文献）

以下情况**不合并**，并记入 `kept_separate` / `near_miss`：

| 情形 | 判定 | 处置 |
|-|-|-|
| 同一第一作者 + 同一年，但题名相似度 < 0.85 | 不同文献 | 保留两条，`near_miss` 记录 `same_author_year_different_title` |
| 题名相同（含通用书名），作者集不同 | 不同版本/不同作品 | 保留两条，标注 `title_same_author_diff` |
| 作者-年-题名相同，但卷/期/页不同 | 疑似纠错/更正/重复发表 | **不自动合并**，`status=ambiguous`，标记「疑似重复，需人工确认」 |
| 两条记录具有不同 arXiv/DOI/PMID，或适用类型的不同 ISBN | 强身份标识符冲突 | 阻止弱边及跨分量桥接；只有相同 DOI 或同一预印本—正式版 arXiv 的明确例外可覆盖相应 DOI 差异 |
| 同一预印本被拆成不同会议/期刊版本（conference vs journal） | 可能同一内容不同版本 | 判据 3/4 命中才合并；否则并列保留并互见 |
| Erratum / Corrigendum / Retraction | 独立出版物 | 保留独立条目，标 `correction_or_retraction_independent`；即使年份或作者列表不同，也按去勘误前缀后的题名和卷期页给出提示 |

**原则：宁可不合并（留两条 + 说明），也不误合并。** 误合并比漏合并严重。

## 5. 相似度与规范化细节

- 题名相似度 = max(词元 Jaccard, 字符 3-gram Jaccard)，阈值 0.85；由脚本计算并写入证据。
  词元集合保留所有字母数字单字符，不再丢弃 `1/2`、`A/B`、`X/Y/Z`。
- **判别符硬闸**：在停用词删除前抽取 `part/vol/volume/book/chapter/section/phase/stage/trial/
  type/model/version/edition/no + 编号`，并检查题名末尾数字、罗马数字、单字母及中文
  「第 N 部分/章/节/卷/版」。两边同类判别符不同则相似度封顶 0.5，不能达到自动合并阈值。
- 规范化题名：NFKC → 小写 → 去变音符 → 去标点 → 去停用词（the/a/an/and/or/of/in/on/
  for/to/with/de/la/le/des/und/der/die/das）→ 折叠空白。
- DOI：NFKC、casefold、去 `doi.org`/`doi:` 前缀；去句末点号、分号、冒号及全角标点。
  右括号仅在不配对时删除，保留 `10.xxxx/foo(bar)` 等合法内部结构。
- 起始页：`re.search(r"\d+")` 后转 int（去前导 0），`034201` ≡ `34201`。
- 中英文作者无法离线可靠互译（如「张三」vs「Zhang, San」）：不依赖作者名做跨语言判据，
  改用 DOI / 卷期页 / 题名语义；无法确认时保持两条，交由人工。

## 6. 输出结构

```json
{
  "groups": [{"members": ["E1","E2"], "reason": "same_doi",
              "reasons": ["same_doi"],
              "decisions": [{"pair": ["E1","E2"], "reason": "same_doi",
                              "matched_by": "same_doi"}],
              "evidence": {"doi": ["10.x/y"], "arxiv": [], "author_year": ["zhang|2|li|2021"]}}],
  "near_miss": [{"pair": ["E1","E3"], "title_sim": 0.31,
                 "reason": "same_author_year_different_title_or_locator",
                 "note": "同名作者同年但题名/卷期页不同，默认不合并"}],
  "kept_separate": [{"pair": ["E1","E3"],
                     "reason": "same_author_year_different_title_or_locator"}]
}
```

`groups`、`near_miss` 与 `kept_separate` 按最终成员对互斥；同一成员对不得既合并又作为不合并
候选。组内每个实际合并边均写入 `decisions`，全部主原因写入 `reasons`，保留 `reason` 作为首个原因
以兼容旧调用方。被硬冲突阻止的跨分量边不会出现在 `decisions`，对应冲突保留在 `kept_separate`。

LLM 据此定稿：对每个 `groups` 成员确认合并（写 `merge_reason` + 证据），
对每个 `near_miss` 明确「不合并 + 原因」，最终写入 result.json 的 `dedup_report`。
