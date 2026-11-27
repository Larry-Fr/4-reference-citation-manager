# 格式映射与转换规则（format-mapping）

目标规范：**GB/T 7714—2015（顺序编码制）**、**APA 第 7 版（著者—出版年制）**、
**BibTeX**、**RIS**。转换 = 统一字段（canonical）→ 目标规范渲染；任何转换**不新增**
来源库中没有的元数据，缺什么就省略/标注什么。

`citation_tool.py convert` 用于独立文献库的确定性机械渲染；最终交付列表必须用
`render work_renum.json --to ...`，只输出 `cited=true` 并复用既有 `number`。中英文混排、
特例与人工校订由 LLM 复核。

## 1. 引用制式总览

| 维度 | GB/T 7714—2015 顺序编码制 | APA 7 著者—出版年制 |
|-|-|-|
| 正文标记 | 上标 `[n]`、`[n,m]`、`[n-m]`（连续 3+ 用连号） | `(Author, Year)`、`Author (Year)`、`(A & B, Year)`、`(A et al., Year)` |
| 文末列表 | 按首次出现顺序编号 | 按作者姓名字母序（中文按拼音/笔画） |
| 作者 | 前 3 作者 + `等`/`et al.` | 1–20 全列；21+ 前 19 + `...` + 末作者 |
| 年份 | `年` | `(年)` |
| 中英文混排 | 中文标点+中文作者，英文条目英文标点 | 同左 |

## 2. GB/T 7714—2015 渲染模板

按 `type` 分支；`[J]/[M]/[A]/[C]/[D]/[R]/[S]/[P]/[N]/[DB/OL]/[CP/OL]/[EB/OL]/[Z]`
为文献类型标识。

| type | 模板 |
|-|-|
| 期刊 `article` | `作者. 题名[J]. 刊名, 年, 卷(期): 页码.` |
| 会议 `inproceedings` | `作者. 题名[C]//会议名. 出版地: 出版社, 年: 页码.` |
| 专著 `book` | `作者. 书名[M]. 版次(第1版可省). 出版地: 出版社, 年: 页码.` |
| 析出 `incollection` | `作者. 题名[A]//编者. 文集名. 出版地: 出版社, 年: 页码.` |
| 学位论文 `thesis` | `作者. 题名[D]. 城市: 学校, 年.` |
| 报告 `report` | `作者. 题名[R]. 出版地: 机构, 年.` |
| 标准 `standard` | `发布机构. 标准号 标准名称[S]. 出版地: 出版社, 年.` |
| 专利 `patent` | `发明人. 专利名称: 专利号[P]. 公告日期.` |
| 报纸 `newspaper` | `作者. 题名[N]. 报纸名, 日期: 版次/页码.` |
| 数据集 `dataset` | `作者. 题名[DB/OL]. 来源, 年. URL.` |
| 软件 `software` | `作者. 题名[CP/OL]. 来源, 年. URL.` |
| 手册/小册子 `manual/booklet` | `作者. 题名[M]. 出版地: 出版者, 年: 页码.` |
| 电子资源 `electronic` | `作者. 题名[EB/OL]. (更新日期)[引用日期]. URL.` |
| 预印本 `preprint` | `作者. 题名[EB/OL]. arXiv:xxxx.xxxxx, 年. URL.`；若定稿采用正式版，应将 canonical 类型定为 `article` 并保留 arXiv 关系 |
| 其他 `other` | `作者. 题名[Z]. 出处, 年.` |

细节：
- 作者名：中文「姓+名」原样；英文「姓 首字母」，姓首字母大写，缩写后不加点（`Li S`）；
  连字符名各段保留首字母（`Ming-Wei`→`M W`）。3 作者以上前 3 名 + `, 等`/`, et al.`。
- 期号只读 `issue`；引用序号 `number` 不参与文献字段渲染；标准/专利/报告号读 `resource_number`。
- 页码用单个 `-`（输入 `--`、`–` 统一为 `-`）。
- DOI 可选追加：`DOI:10.xxxx/yyyy.`（有则加，无则不加）。
- 缺失字段直接省略该段，不写占位；在 uncertainty 标注。

## 3. APA 7 渲染模板

| type | 模板 |
|-|-|
| 期刊 `article` | `Author, A. A., & Author, B. B. (Year). Title. Journal, Vol(Issue), pages. https://doi.org/xxx` |
| 会议 `inproceedings` | `Author, A. A. (Year). Title. In Editor (Ed.), Proceedings title (pp. x–y). Publisher.` |
| 专著 `book` | `Author, A. A. (Year). Title (ed.). Publisher.` |
| 学位论文 `thesis` | `Author, A. A. (Year). Title [Doctoral dissertation / Master's thesis / Thesis]. University.` |
| 报告 `report` | `Author, A. A. (Year). Title (Report No. xxx). Organization.` |
| 电子资源 `electronic` | `Author, A. A. (Year). Title. URL` |

细节：
- 作者「姓, 名首字母.」；英文用 `&`，中文名全名并列；连字符名保留为 `M.-W.`；21+ 前 19 + `...` + 末作者。
- 标题生成 sentence case 初稿：首词和冒号后首词大写，缩略词及 `proper_nouns` 保留；专名识别不完整，须人工复核。
- 文末列表按作者字母序（中文按拼音），同一作者按年升序，同作者同年按题名字母序并依次赋
  `a/b/c`；该后缀由 `renumber` 同步到正文，由 `convert --to apa` 同步到文末列表。
  `convert --to apa` 默认执行该排序且**不加阿拉伯数字编号**；`--sort input` 可显式保留输入顺序。
- 正文著者—出版年标记：`work.style` 含 `apa` 时由 `renumber` 直接生成；1 作者
  `(A, 2020)`；2 作者 `(A & B, 2020)`；3+ 作者 `(A et al., 2020)`；中文姓名保留全名，如
  `(张三 & 李四, 2021)`，中文 3+ 作者 `(张三等, 2020)`。括号前非空白字符自动补一个空格。

## 4. BibTeX 输出

- 类型映射见 field-dictionary.md §3。
- 字段映射：`author/title/journal/year/volume/number/pages/doi/url/publisher/address/
  eprint/abstract/keywords`（booktitle 用于会议）。
- 值一律 `{...}` 包裹；中文与特殊字符保持 UTF-8；输入同时接受 `{...}` 与 `"..."` 单行/多行值。
- 多作者以 BibTeX `and` 连接；机构作者额外用花括号保护；会议只写 `booktitle`，不与 `journal`
  双写；学位论文/报告分别保留 `school`/`institution`。
- key：无冲突时沿用来源 key；冲突时 `firstauthor+year+title 前 3 词`。

## 5. RIS 输出

- 类型映射：article→JOUR、inproceedings→CONF、book/manual/booklet→BOOK、incollection→CHAP、
  thesis→THES、report→RPRT、standard→STAND、patent→PAT、newspaper→NEWS、dataset→DATA、
  software→COMP、electronic/preprint→ELEC、other→GEN。
- 标签：`TY`、多 `AU`、`TI`、`JO`、`PY`、`VL`、`IS`、`SP`、`EP`、`DO`、`UR`、
  `PB`、`AB`、`KW`、`ER  -`。
- `SN` 按类型输出：期刊取 `issn`，图书/章节/学位/会议取 `isbn`，报告可取 `resource_number`，
  不得同时写两种，也不得把非 ISBN 报告号伪装为 `isbn`。编者写入 `A2`，不并入 `AU`。
- `SP`/`EP` 分开输出；学位论文 `school`、报告 `institution` 回写 `PB`。
- 每记录以 `ER  - ` 结束（RIS 末尾空行分隔）。

## 6. 转换校验（转换后必做）

1. 逐字段回查：目标输出里的每个值都能在 canonical/raw 找到来源，无新增值。
2. 计数一致：目标列表条数 == 去重后且被引条数；交付时运行 `check work_renum.json --against
   references_final.md`，逐非空行核对实际文件，不只检查中间 JSON。
3. 抽样人工比对 1–2 条（GB/T 中文条目、英文条目各一）。
4. 中英文标点不混：一条记录内标点风格一致（由 `lang` 决定）。
