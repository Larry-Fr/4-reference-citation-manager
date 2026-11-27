# 来源核验与一致性检查清单（verification-checklist）

本清单回答「对得上」：每条引用是否真实存在、元数据是否准确、正文论断与所引文献是否
匹配。核验结果逐条写入 `verification`，汇总写入 result.json 的 `verification_report`。
**不得伪造核验结果**：没查到的就写 `unverified`，并给出已尝试的方法。

可执行命令：
- `python citation_tool.py verify refs.json --offline --out verification.json`：绝不联网，也不沿用
  输入中的 `verified`；全部输出 `status=unverified`、`verification.matched=null`。
- `python citation_tool.py verify refs.json --crossref --timeout 3 --out verification.json`：
  真实请求 `api.crossref.org/works/<doi>`；HTTP 200、返回 DOI 相同且题名相似度 ≥0.85 标
  `verified`。DOI 相同但题名截断、前缀截断或相似度为 0.40–0.85 时标 `ambiguous`，并写入
  `metadata_mismatch`；DOI 不同或题名明显无关标 `fabricated_or_unverifiable`。Crossref 404
  也标 `fabricated_or_unverifiable` 并写 `verification.reason=doi_not_found`，但证据含义仅为「Crossref 未找到」，仍应检查其他注册机构；
  无 DOI、超时、网络错误、429 及其他无效响应降级 `unverified`。不得把测试传输替身当作真实外部核验。

## 1. 条目真实性核验（每条文献都过）

优先级从高到低；前一步可判定即可停止，否则降级尝试下一步。

| 步骤 | 方法 | 成功标准 | 证据 |
|-|-|-|-|
| 1 | DOI 解析/Crossref | `https://api.crossref.org/works/<doi>`（或 `doi.org` 跳转）返回匹配记录，题名/作者/刊名/年一致 | HTTP 200 + 返回 JSON 摘要 |
| 2 | 数据库检索（无 DOI 时） | 以「题名+第一作者+年」查 Crossref/PubMed/CNKI，命中唯一且元数据一致 | 检索式 + 命中记录 ID/URL |
| 3 | 原文比对 | 文献库自带摘要/全文，或稿件附带原文 PDF：比对题名/作者/期刊/年/卷期页 | 原文页码/段落定位 |
| 4 | 仅库内自洽 | 库内字段完整但无外部可查 | `unverified` + 「仅库内自洽」 |

结果四态：
- `verified`：步骤 1/2/3 命中，元数据一致。
- `ambiguous`：外部记录部分匹配，例如 DOI 一致但题名截断/错配；需人工复核，不能指控编造。
- `unverified`：外部不可查（网络不可用、无 DOI、限流、检索无果），但库内自洽。
- `fabricated_or_unverifiable`：DOI 解析指向**另一篇**文献、Crossref 明确 404，或
  「题名+作者+刊名+年」检索零命中且原文库无此条 → 疑似编造/错配，**保留原条目并标记**，
  不改造、不删除。404 结论只限 Crossref，不排除其他 DOI 注册机构。

## 2. 元数据错配检测

对每条 `verified` 记录逐字段比对「库内值 vs 外部权威值」，不一致即记错配：

- DOI 解析回的作者/题名/刊名/年/卷期页 与库内不符 → `metadata_mismatch`，以权威值修正
  （在 change_records 记 format_convert/verify 动作 + 依据），修正前的值保留在 `raw`。
- DOI 属于该文但卷期页为空 → 允许用权威值**补齐**（动作=format_convert，依据=Crossref
  字段，注明来源）；DOI 空但检索命中 → 可补 DOI，同样注明来源。
- 检索命中的是**同名不同文** → 判 `ambiguous`，不替换，交人工。

## 3. 论断级引用匹配（每个引用点都过）

对正文每个引用点（citation point）做三查：

| 检查 | 问题 | 通过标准 |
|-|-|-|
| 位置正确 | 引用是否落在「真正需要来源的那句话/那个位置」？ | 引用紧邻论断句（句内或句末标点前），不是整段末尾挂一个 |
| 主题匹配 | 所引文献的主题/对象是否与论断一致？ | 论断关键词与文献题名/摘要/关键词有对应（列出对应词） |
| 结论匹配 | 所引文献的结论是否支撑该论断？ | 摘要/结论段与论断一致；不一致则标记「存疑」 |

判定矩阵：

| 情形 | 处置 |
|-|-|
| 论断具体（数据/方法/已有结论/定义/直接引语），无来源 | 挂新引用：选库中主题+结论最匹配的一条，动作=insert，依据=关键词/摘要对应；无合适条目则标记「需要补文献」 |
| 论断有来源，但文献主题不符 | 动作=verify + reorder（换更合适的条目）或标注「引用存疑」，不硬改 |
| 整段末尾一个引用覆盖多句论断 | 拆到具体论断句（一句多引/多句一引分别处理），动作=insert/reorder |
| 论断为常识/作者自己的观点，无需来源 | 不插入，`needs_source=false`，写明理由 |

每条结论都落到 `citation_inventory`（引用点清单），含：段落/句号定位、论断原文、
引用条目 ID、`claim_type`、`needs_source`、插入/保留依据、匹配证据。

## 4. 编号与交叉引用一致性（编得顺）

`citation_tool.py check` 输出。顺序编码制机械总通过须同时满足 `continuous=true`、
`bidirectional_ok=true`、`needs_manual_review=false`、`ok=true`；APA 的 `continuous=null` 且
`numeric_checks_applicable=false`，不检查数字序列，但仍须满足其余门禁。只看 `continuous` 不足以交付。

1. **连续性**：正文最大编号 == 文末列表条数 N，且 1..N 无缺失、无越界。超出 N 的
   `[2021]`、`[500]` 等只列入 `suspicious_markers`，不计入引用集合与连续性；确认非引用后在
   `numbering.acknowledged_markers` 记录 `{unit_id, marker, reason}`，保留证据但解除阻塞。
   `[^1]`、Unicode 上标数字、`{{footnote}}` 列入 `unsupported_citation_forms`，不静默通过。
2. **双向一致**：正文每个编号在文末有对应条目；文末每条都被正文引用（孤条目列出并使
   `bidirectional_ok=false`）。未知键、未决字面号、可疑数字、重复 key、canonical 环、mapping/order
   篡改和正文首次出现顺序冲突均阻止 `ok=true`；独立 `check` 会重新检测重复键，不依赖上游标志。
   `[0]` 等非法编号列入 `suspicious_markers`；空引用集 `continuous=null`，不作空集假通过。
3. **交叉引用同步**：正文中的「见文献[3]」「如[2-4]所示」「图注[5]」「附录[6]」
   等标记与重排后编号一致（同一套 `[n]` 模式，随重排一起更新）。
4. **样式统一**：全文统一为上标或方括号（顺序编码制）；DOCX 用 `docx apply` 统一上标并回读校验；
   著者—出版年制则统一 `(Author, Year)` 形式与 et al. 规则。
5. **实际文件核对**：最终列表由 `render` 生成，再运行 `check work_renum.json --against
   references_final.md`；`rendered_reference_check.matches=false` 会阻止 `ok=true`。

## 5. 输出完整性自查（交付前）

- [ ] result.json 含 `case_id` + `output_contract` 全部字段 + `status/sources/
      uncertainty/change_records`；由 `assemble` 装配并用 `validate --contract` 检查。
- [ ] 修改后稿件可继续编辑（.docx/.tex/.md），Office 类有 PDF/PNG 预览。
- [ ] 同步文献表（目标规范格式 + 去重后条目）已写出。
- [ ] 逐条改动记录（change_records）覆盖全部动作（插入/删除/重排/去重/格式转换/核验）。
- [ ] 去重报告解释每个合并与每个不合并候选。
- [ ] 核验报告覆盖每条文献与每个引用点。
- [ ] `status` 诚实：全部完成=success；部分=partial（写明局限）；无法判断=unable；拒答=refused。
- [ ] 未确认项列入 `uncertainty`（未报告/不确定/冲突三选一或并列）。
