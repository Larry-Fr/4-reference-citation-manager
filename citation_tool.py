#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""citation_tool.py — 参考文献与引用管理 Skill 的确定性执行器（stdlib only, Python 3.8+）。

用途：把 LLM 容易出错的机械步骤（编号连锁更新、去重分组、格式转换、编号一致性检查）
交给确定性代码；LLM 只负责判断类工作（哪句话需要来源、两条记录是否同一文献、论断与
所引文献是否匹配）。所有输出均为 UTF-8。

子命令：
  parse     IN --from {bibtex,ris,cnki,endnote} --out OUT  canonical 解析与降级报告
  renumber  work.json out.json   按首次出现顺序重排；保留 text_source 以幂等复跑
  dedupe    refs.json out.json   对条目做分层判据分组，输出可解释的去重/不合并证据
  render    work.json --to {gbt7714,apa,bibtex,ris} [--out OUT]  仅渲染被引条目
  convert   IN --from {bibtex,ris,cnki,endnote} --to {gbt7714,apa,bibtex,ris} [--out OUT]
  check     work.json [--against references_final.md]  校验中间态及实际最终列表
  docx      extract/apply        标准库 DOCX 上标引用抽取与安全回写
  assemble/validate              装配并校验 result.json
  verify    refs.json [--offline|--crossref] [--out OUT]  诚实记录外部核验状态

约定占位标记：正文中用 [[cite:KEY1,KEY2]] 表示一处引用；KEY 为条目稳定键
（BibTeX key / RIS 序号 / entry_id），去重后统一映射到 canonical key。
"""

import argparse
import json
import os
import re
import sys
import unicodedata
from collections import OrderedDict
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

CJK = re.compile(r"[\u4e00-\u9fff]")
VERSION = "0.4.0"

# ---------------------------------------------------------------- normalization

def norm_ws(s):
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = s.replace("\u00a0", " ").replace("\u3000", " ")
    return re.sub(r"\s+", " ", s).strip()


def strip_diacritics(s):
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


_LATEX_ACCENTS = {
    "'": "\u0301", "`": "\u0300", '"': "\u0308", "^": "\u0302",
    "~": "\u0303", "=": "\u0304", ".": "\u0307",
}


def latex_to_unicode(s):
    """还原常见 BibTeX/LaTeX 转义；不臆造字符，也不移除作者保护花括号。"""
    if not s:
        return ""
    s = str(s)

    def accented(m):
        accent, char = m.group(1), m.group(2)
        return unicodedata.normalize("NFC", char + _LATEX_ACCENTS[accent])

    # 依次覆盖 {\\'i}、\\'{i}、\\'i，避免留下半个分组花括号。
    accent = r"['`\"^~=.]"
    s = re.sub(r"\{\\(" + accent + r")\s*\{?([A-Za-z])\}?\}", accented, s)
    s = re.sub(r"\\(" + accent + r")\s*\{([A-Za-z])\}", accented, s)
    s = re.sub(r"\\(" + accent + r")\s*([A-Za-z])", accented, s)
    for command, char in (("ss", "ß"),("ae", "æ"), ("AE", "Æ"),
                          ("o", "ø"), ("O", "Ø"), ("aa", "å"), ("AA", "Å")):
        s = re.sub(r"\\" + command + r"\b", char, s)
    return (s.replace(r"\&", "&").replace(r"\%", "%")
             .replace(r"\_", "_").replace(r"\#", "#").replace(r"\$", "$"))


def _without_braces(s):
    s = norm_ws(latex_to_unicode(s))
    # 仅移除成对的 BibTeX 分组括号；双引号值里的孤立 "}" 是正文，不得删除。
    stack, paired = [], set()
    for i, c in enumerate(s):
        if c == "{":
            stack.append(i)
        elif c == "}" and stack:
            opening = stack.pop()
            paired.add(opening)
            paired.add(i)
    return "".join(c for i, c in enumerate(s) if i not in paired)


def normalize_doi(s):
    """规范化 DOI，并移除文献表句末标点而非 DOI 内部的合法字符。"""
    if not s:
        return None
    s = norm_ws(s).casefold()
    s = re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", s)
    s = re.sub(r"^doi:\s*", "", s)
    s = s.strip("<> \"'")
    # 句点、分号等不承担 DOI 配对结构，可直接去掉。右括号/右方括号仅在不配对时
    # 作为句末包装符删除，保留 10.xxxx/foo(bar) 这类合法 DOI。
    s = re.sub(r"[\s.,;:!?，。；：！？]+$", "", s)
    pairs = (("(", ")"), ("[", "]"), ("{", "}"), ("（", "）"), ("【", "】"))
    changed = True
    while changed and s:
        changed = False
        for opening, closing in pairs:
            if s.endswith(closing) and s.count(closing) > s.count(opening):
                s = s[:-1].rstrip()
                s = re.sub(r"[\s.,;:!?，。；：！？]+$", "", s)
                changed = True
    return s or None


def normalize_arxiv(s):
    if not s:
        return None
    s = norm_ws(s).lower()
    m = re.search(r"(\d{4}\.\d{4,5})(v\d+)?", s)
    if m:
        return m.group(1)
    return None


def normalize_issn_isbn(s):
    if not s:
        return None
    s = norm_ws(s).upper().replace("-", "").replace(" ", "")
    return s or None


def normalize_title(s):
    if not s:
        return ""
    s = norm_ws(s).lower()
    s = strip_diacritics(s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", " ", s)
    s = re.sub(r"\b(the|a|an|and|or|of|in|on|for|to|with|de|la|le|des|und|der|die|das)\b",
               " ", s)
    return re.sub(r"\s+", " ", s).strip()


def shingles(s, k=3):
    s = "".join(s.split())
    if len(s) < k:
        return {s}
    return {s[i:i + k] for i in range(len(s) - k + 1)}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_DISCRIMINATOR_RE = re.compile(
    r"\b(part|vol|volume|book|chapter|section|phase|stage|trial|type|model|version|edition|no)\.?\s*"
    r"([0-9]+|[ivx]+|[a-z])\b", re.I)
_CJK_DISCRIMINATOR_RE = re.compile(r"第([一二三四五六七八九十百0-9]+)(部分|章|节|卷|版)")


def _discriminator_value(value):
    return str(int(value)) if value.isdigit() else value.casefold()


def _title_discriminators(normalized_title):
    """抽取会改变作品身份的编号，避免高字符相似度淹没 Part 1/Part 2。"""
    keyed = {}
    for match in _DISCRIMINATOR_RE.finditer(normalized_title):
        keyed.setdefault(match.group(1).casefold(), set()).add(
            _discriminator_value(match.group(2)))
    for match in _CJK_DISCRIMINATOR_RE.finditer(normalized_title):
        keyed.setdefault("cjk_" + match.group(2), set()).add(match.group(1))
    trailing = None
    match = re.search(r"(?:^|\s)([0-9]+|[ivx]+|[a-z])$", normalized_title)
    if match:
        trailing = _discriminator_value(match.group(1))
    else:
        match = re.search(r"(?<=[\u4e00-\u9fff])([0-9]+)$", normalized_title)
        if match:
            trailing = _discriminator_value(match.group(1))
    return keyed, trailing


def _discriminator_conflict(t1, t2):
    keyed1, trailing1 = _title_discriminators(t1)
    keyed2, trailing2 = _title_discriminators(t2)
    for kind in set(keyed1) & set(keyed2):
        if keyed1[kind] != keyed2[kind]:
            return True
    return bool(trailing1 is not None and trailing2 is not None and trailing1 != trailing2)


def title_similarity(t1, t2):
    raw1 = re.sub(r"\s+", " ", re.sub(r"[^\w\u4e00-\u9fff]+", " ",
                  strip_diacritics(norm_ws(t1)).casefold())).strip()
    raw2 = re.sub(r"\s+", " ", re.sub(r"[^\w\u4e00-\u9fff]+", " ",
                  strip_diacritics(norm_ws(t2)).casefold())).strip()
    t1, t2 = normalize_title(t1), normalize_title(t2)
    if not t1 or not t2:
        return 0.0
    if t1 == t2:
        return 1.0
    # 单字符数字/字母是作品编号的重要判别符，不得从词元集合中删除。
    a = {w for w in t1.split() if any(c.isalnum() for c in w)}
    b = {w for w in t2.split() if any(c.isalnum() for c in w)}
    if not a or not b:
        return 0.0
    tok = jaccard(a, b)
    chr_ = jaccard(shingles(t1), shingles(t2))
    similarity = max(tok, chr_)
    # 即使字符 3-gram 很高，Part/Type/Model/末尾编号冲突也必须触发硬闸。
    if _discriminator_conflict(raw1, raw2) or _discriminator_conflict(t1, t2):
        return min(similarity, 0.5)
    return similarity


_CORPORATE_RE = re.compile(
    r"\b(organization|organisation|association|committee|commission|council|ministry|"
    r"university|institute|institution|corporation|company|agency|foundation|consortium|"
    r"collaboration|department|openai|deepmind|ipcc|ieee|acm|who)\b", re.I)
_CORPORATE_CJK_RE = re.compile(r"(组织|机构|委员会|协会|大学|研究院|研究所|公司|基金会|部$)")


def _author_tokens(s):
    """仅在花括号外拆分 and/;/&/中文顿号，避免拆散受保护机构作者。"""
    tokens, buf = [], []
    depth = 0
    i = 0
    chinese_commas = bool(CJK.search(s))
    while i < len(s):
        c = s[i]
        if c == "{":
            depth += 1
        elif c == "}" and depth:
            depth -= 1
        is_and = False
        if depth == 0 and c.isspace():
            m = re.match(r"\s+and\s+", s[i:], re.I)
            if m:
                is_and = True
                i += m.end()
        if depth == 0 and not is_and and (c in ";&；、" or (c in ",，" and chinese_commas)):
            is_and = True
            i += 1
        if is_and:
            token = norm_ws("".join(buf))
            if token:
                tokens.append(token)
            buf = []
            continue
        buf.append(c)
        i += 1
    token = norm_ws("".join(buf))
    if token:
        tokens.append(token)
    expanded = []
    for token in tokens:
        # CNKI/手工著录常用单个空格分隔 2–4 字中文姓名；机构名不满足该形态。
        if (CJK.search(token) and re.fullmatch(
                r"[\u4e00-\u9fff]{2,4}(?:\s+[\u4e00-\u9fff]{2,4})+", token)):
            expanded.extend(re.split(r"\s+", token))
        else:
            expanded.append(token)
    return expanded


def _is_corporate_author(name, protected=False):
    plain = name.replace("{", "").replace("}", "").strip()
    return bool(protected or _CORPORATE_RE.search(plain) or _CORPORATE_CJK_RE.search(plain)
                or (len(plain) > 1 and plain.isupper()))


def split_authors(s):
    """把作者串拆成 dict 列表，支持 BibTeX ``and``、RIS 分号及机构作者。

    ``{{World Health Organization}}`` 等花括号保护值，以及含机构关键词的名称，
    始终保持一个完整作者，不拆成 ``Organization, W. H.``。
    """
    if not s:
        return []
    s = norm_ws(latex_to_unicode(s))
    if not s:
        return []
    out = []
    for raw in _author_tokens(s):
        p = norm_ws(raw)
        if not p:
            continue
        protected = len(p) >= 2 and p.startswith("{") and p.endswith("}")
        p = p[1:-1].strip() if protected else p
        p = re.sub(r"^(Prof\.|Dr\.|M\.?D\.|Ph\.?D\.)\s+", "", p, flags=re.I)
        if _is_corporate_author(p, protected):
            out.append({"family": _without_braces(p), "given": "", "corporate": True})
            continue
        p = _without_braces(p)
        if not p:
            continue
        if CJK.search(p):
            out.append({"family": p[0], "given": p[1:]})
        elif "," in p:  # family, given
            family, _, given = p.partition(",")
            out.append({"family": norm_ws(family), "given": norm_ws(given)})
        else:
            toks = p.split()
            if len(toks) == 1:
                out.append({"family": toks[0], "given": ""})
            else:
                out.append({"family": toks[-1], "given": " ".join(toks[:-1])})
    return [a for a in out if a["family"]]


def _author_identity_name(author):
    full = author["family"] + author["given"] if CJK.search(author["family"] + author["given"]) else author["family"]
    return full.lower()


def author_key(authors):
    if not authors:
        return ""
    first = _author_identity_name(authors[0])
    last = _author_identity_name(authors[-1])
    return f"{first}|{len(authors)}|{last}"


# ---------------------------------------------------------------- fingerprints

def identity_keys(e):
    """返回条目的分层身份指纹。e 为 canonical 字段 dict。"""
    keys = {}
    doi = normalize_doi(e.get("doi"))
    arxiv_source = e.get("arxiv") or e.get("eprint") or ""
    url = e.get("url") or ""
    if not arxiv_source and "arxiv.org" in url.lower():
        arxiv_source = url
    arx = normalize_arxiv(arxiv_source)
    pmid = norm_ws(e.get("pmid"))
    isbn = normalize_issn_isbn(e.get("isbn"))
    if doi:
        keys["doi"] = doi
    if arx:
        keys["arxiv"] = arx
    if pmid:
        keys["pmid"] = pmid
    if isbn:
        keys["isbn"] = isbn

    authors = split_authors(e.get("authors") or e.get("author") or "")
    year = str(e.get("year") or "").strip()
    keys["author_year"] = f"{author_key(authors)}|{year}" if authors or year else ""

    vol = norm_ws(e.get("volume"))
    issue = norm_ws(e.get("issue"))
    pages = norm_ws(e.get("pages") or e.get("page"))
    m = re.search(r"\d+", pages)
    start_page = str(int(m.group(0))) if m else ""
    keys["locator"] = f"{vol}|{issue}|{start_page}"
    keys["title_norm"] = normalize_title(e.get("title") or "")
    return keys


# ---------------------------------------------------------------- dedupe

BOOK_TYPES = {"book", "monograph", "m", "incollection", "inbook", "chap",
              "thesis", "phdthesis", "mastersthesis", "d", "report",
              "techreport", "rprt", "r", "conf"}
CORRECTION_RE = re.compile(r"\b(correction|erratum|errata|retraction|corrigendum)\b", re.I)


def _one_edit_apart(left, right):
    """只识别一次替换/插入/删除；DOI 仍保持冲突，不据此自动合并。"""
    if left == right:
        return False
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        if sum(a != b for a, b in zip(left, right)) == 1:
            return True
        # 报告样例 nature14539/nature14540 实际相差两个字符，但数值尾号相邻；
        # 仅作为人工核验提示，绝不改变 DOI 冲突硬闸。
        ml, mr = re.search(r"^(.*?)(\d+)$", left), re.search(r"^(.*?)(\d+)$", right)
        return bool(ml and mr and ml.group(1) == mr.group(1) and
                    len(ml.group(2)) == len(mr.group(2)) and
                    abs(int(ml.group(2)) - int(mr.group(2))) == 1)
    if len(left) > len(right):
        left, right = right, left
    i = j = 0
    skipped = False
    while i < len(left) and j < len(right):
        if left[i] == right[j]:
            i, j = i + 1, j + 1
        elif not skipped:
            skipped = True
            j += 1
        else:
            return False
    return True


def _is_preprint(e):
    typ = (e.get("type") or "").lower()
    if typ == "preprint":
        return True
    has_published_locator = bool(e.get("journal") and
                                 (e.get("volume") or e.get("pages") or e.get("doi")))
    return bool((e.get("arxiv") or e.get("eprint")) and not has_published_locator)


def dedupe(entries):
    """约束式分组：强标识符优先，弱边只连单例，任何组内硬冲突都阻止合并。

    ``groups``、``near_miss`` 与 ``kept_separate`` 由同一最终分量生成；不会再出现
    一对条目既在同一合并组、又被声明为必须分开的自相矛盾输出。
    """
    eids = [e.get("entry_id") or e.get("key") or f"E{i}" for i, e in enumerate(entries)]
    id_positions = {}
    for i, eid in enumerate(eids):
        id_positions.setdefault(eid, []).append(i)
    duplicate_ids = {eid: indexes for eid, indexes in id_positions.items() if len(indexes) > 1}
    if duplicate_ids:
        detail = "; ".join(f"{eid} at indexes {indexes}" for eid, indexes in duplicate_ids.items())
        raise ValueError("dedupe 条目 entry_id/key 必须唯一；重复标识: " + detail)
    count = len(entries)
    parents = list(range(count))
    fps = [identity_keys(e) for e in entries]
    pair_info = {}
    separate_records = []
    separate_keys = set()
    merge_edges = []

    def find(x):
        while parents[x] != x:
            parents[x] = parents[parents[x]]
            x = parents[x]
        return x

    def pair_key(i, j):
        return (i, j) if i < j else (j, i)

    def separate(i, j, reason, note, sim=None, near=True):
        i, j = pair_key(i, j)
        key = (i, j, reason)
        if key in separate_keys:
            return
        separate_keys.add(key)
        rec = {"pair": [eids[i], eids[j]], "reason": reason, "note": note,
               "near": bool(near), "indices": (i, j)}
        if sim is not None:
            rec["title_sim"] = round(sim, 3)
        separate_records.append(rec)

    def components():
        result = {}
        for i in range(count):
            result.setdefault(find(i), []).append(i)
        return result

    def conflict_between(roots):
        members = components()
        left, right = (list(roots)[0], list(roots)[1])
        for i in members[left]:
            for j in members[right]:
                info = pair_info[pair_key(i, j)]
                if info.get("hard"):
                    return i, j, info["hard"]
        return None

    def union(i, j, matched_by):
        ra, rb = find(i), find(j)
        if ra == rb:
            return False
        blocker = conflict_between({ra, rb})
        if blocker:
            bi, bj, hard = blocker
            separate(bi, bj, hard["reason"],
                     hard["note"] + "；该冲突同时阻止两个既有分量传递合并",
                     pair_info[pair_key(bi, bj)]["sim"])
            return False
        parents[rb] = ra
        preprint_pair = _is_preprint(entries[i]) != _is_preprint(entries[j])
        reason = "preprint_published_version" if preprint_pair else matched_by
        merge_edges.append({"pair": [eids[i], eids[j]], "reason": reason,
                            "matched_by": matched_by})
        return True

    # 第一遍只计算成对证据，不修改分组。hard 冲突即使用于日志降噪，也始终参与分量门禁。
    for i in range(count):
        for j in range(i + 1, count):
            ei, ej = entries[i], entries[j]
            a, b = fps[i], fps[j]
            ya = str(ei.get("year") or "").strip()
            yb = str(ej.get("year") or "").strip()
            sim = title_similarity(ei.get("title"), ej.get("title"))
            authors_i = split_authors(ei.get("authors") or ei.get("author") or "")
            authors_j = split_authors(ej.get("authors") or ej.get("author") or "")
            author_only_i = author_key(authors_i)
            author_only_j = author_key(authors_j)
            same_author = bool(author_only_i and author_only_j and author_only_i == author_only_j)

            doi_same = bool(a.get("doi") and a.get("doi") == b.get("doi"))
            doi_conflict = bool(a.get("doi") and b.get("doi") and a.get("doi") != b.get("doi"))
            arxiv_same = bool(a.get("arxiv") and a.get("arxiv") == b.get("arxiv"))
            arxiv_conflict = bool(a.get("arxiv") and b.get("arxiv") and
                                  a.get("arxiv") != b.get("arxiv"))
            pmid_same = bool(a.get("pmid") and a.get("pmid") == b.get("pmid"))
            pmid_conflict = bool(a.get("pmid") and b.get("pmid") and a.get("pmid") != b.get("pmid"))
            both_books = ((ei.get("type") or "").lower() in BOOK_TYPES and
                          (ej.get("type") or "").lower() in BOOK_TYPES)
            isbn_same = bool(both_books and a.get("isbn") and a.get("isbn") == b.get("isbn"))
            isbn_conflict = bool(both_books and a.get("isbn") and b.get("isbn") and
                                 a.get("isbn") != b.get("isbn"))
            preprint_pair = _is_preprint(ei) != _is_preprint(ej)

            vol_a, vol_b = norm_ws(ei.get("volume")), norm_ws(ej.get("volume"))
            iss_a = norm_ws(ei.get("issue"))
            iss_b = norm_ws(ej.get("issue"))
            start_a = a["locator"].split("|")[2]
            start_b = b["locator"].split("|")[2]
            venue_a = norm_ws(ei.get("journal") or ei.get("venue") or ei.get("booktitle") or ei.get("container"))
            venue_b = norm_ws(ej.get("journal") or ej.get("venue") or ej.get("booktitle") or ej.get("container"))
            same_venue = bool(venue_a and venue_b and venue_a == venue_b)
            same_year_vol_issue_page = bool(
                ya and yb and ya == yb and start_a and start_a == start_b and
                ((vol_a and vol_b and vol_a == vol_b) or
                 (iss_a and iss_b and iss_a == iss_b)))
            same_locator = bool(same_year_vol_issue_page and same_venue)
            same_vol_issue_page = bool(
                start_a and start_a == start_b and
                ((vol_a and vol_b and vol_a == vol_b) or
                 (iss_a and iss_b and iss_a == iss_b)))
            locator_venue_conflict = bool(
                same_year_vol_issue_page and venue_a and venue_b and not same_venue)
            correction = bool(CORRECTION_RE.search((ei.get("title") or "") + " " + (ej.get("title") or "")))
            correction_title_i = re.sub(
                r"^\s*(?:correction|erratum|errata|retraction|corrigendum)(?:\s+to)?\s*[:\-]?\s*",
                "", ei.get("title") or "", flags=re.I)
            correction_title_j = re.sub(
                r"^\s*(?:correction|erratum|errata|retraction|corrigendum)(?:\s+to)?\s*[:\-]?\s*",
                "", ej.get("title") or "", flags=re.I)
            correction_related = bool(correction and same_venue and same_vol_issue_page and
                                      normalize_title(correction_title_i) == normalize_title(correction_title_j))
            same_author_year = bool(a["author_year"] and a["author_year"] == b["author_year"])
            strong = []
            if doi_same:
                strong.append((0, "same_doi"))
            if pmid_same:
                strong.append((1, "same_pmid"))
            if isbn_same:
                strong.append((2, "same_isbn"))
            if arxiv_same:
                strong.append((3, "same_arxiv"))
            candidate = bool(strong or same_locator or (same_author and sim >= 0.85) or correction_related)
            hard = None

            if correction and candidate:
                hard = {"reason": "correction_or_retraction_independent",
                        "note": "勘误/更正/撤回是独立出版物，不自动合并"}
            elif (doi_conflict and not (arxiv_same and preprint_pair) and not doi_same and
                  same_author_year and same_venue and sim >= 0.95 and
                  _one_edit_apart(a["doi"], b["doi"])):
                hard = {"reason": "doi_typo_suspected",
                        "note": "作者、题名与出处一致，DOI 相差一次编辑或数值尾号相邻；疑似录入笔误，人工核验后处理"}
            elif doi_conflict and not (arxiv_same and preprint_pair) and not doi_same:
                hard = {"reason": "doi_conflict",
                        "note": "DOI 冲突；即使题名、作者或卷期页相近也不自动合并"}
            elif pmid_conflict and not (doi_same or pmid_same):
                hard = {"reason": "pmid_conflict", "note": "PMID 冲突，不自动合并"}
            elif arxiv_conflict and not (doi_same or arxiv_same):
                hard = {"reason": "arxiv_conflict",
                        "note": "arXiv 标识符冲突，不按作者题名弱证据自动合并"}
            elif isbn_conflict and not (doi_same or isbn_same):
                hard = {"reason": "isbn_conflict", "note": "适用文献类型的 ISBN 冲突，不自动合并"}
            elif not strong and same_locator and sim < 0.60:
                hard = {"reason": "same_locator_but_identity_conflict",
                        "note": "同刊同年卷/期页但题名不同，疑似勘误或重复发表，需人工确认"}
            elif not strong and locator_venue_conflict:
                cjk_pair = bool(CJK.search(ei.get("title") or "")) != bool(CJK.search(ej.get("title") or ""))
                if cjk_pair and same_author:
                    hard = {"reason": "zh_en_translation_candidate",
                            "note": "中英文题名、相同作者及年卷期页提示双语著录候选；刊名不同，须人工确认且不自动合并"}
                else:
                    hard = {"reason": "same_locator_different_venue",
                            "note": "年卷/期起始页相同但刊名/会议名不同，不按弱特征强合并"}
            elif not strong and same_author and sim >= 0.85 and ya and yb and ya != yb:
                hard = {"reason": "same_author_title_different_year",
                        "note": "标题+作者相同但年份不同，疑似预印本 vs 正式版，需人工复核"}
            elif not strong and sim >= 0.95 and authors_i and authors_j and not same_author:
                hard = {"reason": "title_same_author_diff",
                        "note": "题名相同但作者集不同，默认保留为不同作品"}

            locator_conflict = bool(a["locator"].strip("|") and b["locator"].strip("|") and
                                    a["locator"] != b["locator"] and same_venue)
            if not strong and not hard and same_author_year and sim >= 0.85 and locator_conflict:
                hard = {"reason": "same_author_year_title_different_locator",
                        "note": "作者-年-题名相近但卷/期/页冲突，疑似更正或重复发表"}

            weak = None
            if not strong and not hard:
                if same_locator:
                    weak = (0, f"same_year_vol_issue_page={a['locator']}")
                elif same_author_year and sim >= 0.85:
                    weak = (1, f"author_year_title_sim={sim:.2f}")

            info = {"sim": sim, "strong": strong, "weak": weak, "hard": hard,
                    "candidate": candidate, "same_author_year": same_author_year}
            pair_info[(i, j)] = info
            meaningful = bool(candidate or locator_venue_conflict or
                              (same_author_year and sim >= 0.40))
            if hard and meaningful:
                separate(i, j, hard["reason"], hard["note"], sim)
            elif not strong and not hard and not weak and same_author_year and sim >= 0.40:
                separate(i, j, "same_author_year_different_title_or_locator",
                         "同名作者同年但题名/卷期页不同，默认不合并", sim)

    # 第二遍处理强边。DOI 分量先形成；后续 arXiv 等边若会把冲突 DOI 分量桥接起来，将被拒绝。
    strong_edges = []
    for (i, j), info in pair_info.items():
        if info["hard"]:
            continue
        for priority, matched_by in info["strong"]:
            strong_edges.append((priority, i, j, matched_by))
    for _, i, j, matched_by in sorted(strong_edges):
        union(i, j, matched_by)

    # 第三遍处理弱边：两个端点都必须仍是单例，禁止弱证据把既有强组或弱组连成大片。
    weak_edges = []
    for (i, j), info in pair_info.items():
        if info["weak"]:
            priority, matched_by = info["weak"]
            weak_edges.append((priority, -info["sim"], i, j, matched_by))
    for _, _, i, j, matched_by in sorted(weak_edges):
        ra, rb = find(i), find(j)
        members = components()
        if len(members[ra]) != 1 or len(members[rb]) != 1:
            separate(i, j, "weak_edge_requires_singletons",
                     "弱题名/卷期页证据仅允许连接两个单例，需人工复核", pair_info[(i, j)]["sim"])
            continue
        union(i, j, matched_by)

    final_components = components()
    out_groups = []
    for root, idxs in final_components.items():
        if len(idxs) < 2:
            continue
        member_set = {eids[k] for k in idxs}
        edges = [edge for edge in merge_edges
                 if edge["pair"][0] in member_set and edge["pair"][1] in member_set]
        reasons = list(dict.fromkeys(edge["reason"] for edge in edges))
        out_groups.append({
            "members": [eids[i] for i in idxs],
            "reason": reasons[0] if reasons else None,
            "reasons": reasons,
            "decisions": edges,
            "evidence": {
                "doi": sorted({fps[i].get("doi") for i in idxs if fps[i].get("doi")}),
                "arxiv": sorted({fps[i].get("arxiv") for i in idxs if fps[i].get("arxiv")}),
                "author_year": sorted({fps[i].get("author_year") for i in idxs if fps[i].get("author_year")}),
            },
        })

    # 从最终分量反推 kept_separate；同组内任何 separate 记录均不得泄漏到输出。
    kept_separate, near_miss = [], []
    for rec in separate_records:
        i, j = rec["indices"]
        if find(i) == find(j):
            continue
        clean = {k: v for k, v in rec.items() if k not in ("near", "indices")}
        kept_separate.append(clean)
        if rec["near"]:
            near_miss.append(dict(clean))
    out_groups.sort(key=lambda g: g["members"][0])
    return {"groups": out_groups, "near_miss": near_miss, "kept_separate": kept_separate}


# ---------------------------------------------------------------- BibTeX / RIS

def _is_escaped(text, i):
    backslashes = 0
    i -= 1
    while i >= 0 and text[i] == "\\":
        backslashes += 1
        i -= 1
    return bool(backslashes % 2)


def _iter_bibtex_entries(text):
    """按 ``@type{key, ...}`` 切分，正确跳过引号与嵌套花括号。"""
    i, n = 0, len(text)
    entry_re = re.compile(r"@(\w+)\s*\{")
    while i < n:
        m = entry_re.search(text, i)
        if not m:
            return
        typ = m.group(1)
        j = m.end()
        depth, key_end = 0, None
        in_quote = False
        k = j
        while k < n:
            c = text[k]
            if c == '"' and not _is_escaped(text, k):
                in_quote = not in_quote
            elif not in_quote and c == "{":
                depth += 1
            elif not in_quote and c == "}":
                if depth == 0:
                    break
                depth -= 1
            elif not in_quote and depth == 0 and c == ",":
                key_end = k
                break
            k += 1
        if key_end is None:
            i = j
            continue
        key = text[j:key_end].strip()
        body_start = key_end + 1
        depth, k = 0, body_start
        in_quote = False
        while k < n:
            c = text[k]
            if c == '"' and not _is_escaped(text, k):
                in_quote = not in_quote
            elif not in_quote and c == "{":
                depth += 1
            elif not in_quote and c == "}":
                if depth == 0:
                    break
                depth -= 1
            k += 1
        body = text[body_start:k]
        if typ.lower() not in ("comment", "string", "preamble"):
            yield typ, key, body
        i = k + 1


def _clean_bib_value(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"' and not _is_escaped(value, len(value) - 1):
        return value[1:-1].strip()
    if len(value) >= 2 and value[0] == "{" and value[-1] == "}":
        depth = 0
        wraps_all = True
        for i, c in enumerate(value):
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0 and i != len(value) - 1:
                    wraps_all = False
                    break
        if wraps_all:
            return value[1:-1].strip()
    return value


def parse_bibtex(text, with_report=False):
    """解析 BibTeX；可选返回宏、坏记录和空壳条目的显式降级报告。"""
    entries, warnings = [], []
    text = re.sub(r"(?m)^\s*%.*$", "", text)
    macros = {}
    for match in re.finditer(
            r'@string\s*\{\s*([A-Za-z][\w:-]*)\s*=\s*(?:\{([^{}]*)\}|"((?:[^"\\]|\\.)*)")\s*\}',
            text, re.I | re.S):
        macros[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    for typ, key, body in _iter_bibtex_entries(text):
        fields = {}
        cur, brace_depth, in_quote = None, 0, False
        buf = []
        i = 0
        n = len(body)
        while i < n:
            c = body[i]
            if c == '"' and not _is_escaped(body, i):
                in_quote = not in_quote
            elif not in_quote and c == "{":
                brace_depth += 1
            elif not in_quote and c == "}":
                brace_depth = max(0, brace_depth - 1)
            if brace_depth == 0 and not in_quote and c == ",":
                if cur:
                    fields[cur.lower()] = latex_to_unicode(_clean_bib_value("".join(buf)))
                cur, buf = None, []
                i += 1
                continue
            if cur is None:
                eq = body.find("=", i)
                if eq >= 0:
                    cur = body[i:eq].strip().lower()
                    i = eq + 1
                    continue
            buf.append(c)
            i += 1
        if cur:
            fields[cur.lower()] = latex_to_unicode(_clean_bib_value("".join(buf)))
        for field, value in list(fields.items()):
            if value in macros:
                fields[field] = latex_to_unicode(macros[value])
            elif (field in ("journal", "booktitle", "publisher", "institution", "school") and
                  re.fullmatch(r"[a-z][\w:-]*", value or "")):
                warnings.append({"type": "unresolved_bibtex_macro", "entry_id": key,
                                 "field": field, "value": value})
        entry = _bibtex_to_canonical(typ.lower(), key, fields)
        if not entry["title"] and (not entry["authors"] or not entry["year"] or not entry["journal"]):
            warning = {"type": "malformed_or_empty_bibtex_entry", "entry_id": key,
                       "note": "关键字段为空或记录花括号损坏；保留 raw，禁止当作完整条目"}
            warnings.append(warning)
            entry["raw"] = {"bibtex": "@%s{%s,%s}" % (typ, key, body)}
            entry["status"] = "incomplete"
            entry["parse_warnings"] = [warning]
        entries.append(entry)
    if not entries and text.strip():
        warnings.append({"type": "no_bibtex_entries_parsed",
                         "note": "输入非空但未解析出条目；检查括号记录、损坏花括号或编码"})
    return {"references": entries, "warnings": warnings,
            "degraded": bool(warnings)} if with_report else entries


def _bibtex_to_canonical(typ, key, f):
    plain = lambda name: _without_braces(f.get(name, ""))
    return {
        "entry_id": key,
        "key": key,
        "source_type": "bibtex",
        "type": typ,
        "authors": norm_ws(latex_to_unicode(f.get("author") or f.get("editor") or "")),
        "editors": norm_ws(latex_to_unicode(f.get("editor") or "")),
        "author_role": "editor" if not f.get("author") and f.get("editor") else "",
        "title": plain("title"),
        "journal": plain("journal") or plain("booktitle"),
        "year": plain("year") or plain("date")[:4],
        "date": plain("date"),
        "volume": plain("volume"),
        "issue": plain("number") or plain("issue"),
        "resource_number": plain("number") if typ.lower() in (
            "techreport", "report", "rprt", "standard", "patent") else "",
        "pages": plain("pages"),
        "article_number": plain("article_number") or plain("eid"),
        "edition": plain("edition"),
        "urldate": plain("urldate"),
        "doi": plain("doi"),
        "url": plain("url"),
        "issn": plain("issn"),
        "isbn": plain("isbn"),
        "publisher": plain("publisher"),
        "school": plain("school"),
        "institution": plain("institution"),
        "place": plain("address"),
        "arxiv": plain("eprint"),
        "pmid": plain("pmid"),
        "abstract": plain("abstract"),
        "keywords": plain("keywords"),
    }


def parse_ris(text, with_report=False):
    """解析标准双空格及常见单空格 RIS 标签，并保留续行。"""
    entries, cur, warnings, last_tag = [], None, [], None
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        match = re.match(r"^([A-Z0-9]{2})\s+-\s?(.*)$", line)
        if match:
            tag, value = match.group(1), match.group(2).strip()
            if tag == "TY":
                if cur is not None:
                    warnings.append({"type": "ris_missing_ER", "note": "上一条记录缺少 ER，已结束该记录"})
                    entries.append(_ris_to_canonical(cur))
                cur = {"_type": value.upper()}
            elif tag == "ER":
                if cur is not None:
                    entries.append(_ris_to_canonical(cur))
                    cur = None
            elif cur is not None:
                cur.setdefault(tag, []).append(value)
            last_tag = tag if cur is not None else None
        elif cur is not None and last_tag and line[:1].isspace():
            cur[last_tag][-1] += " " + line.strip()
    if cur is not None:
        warnings.append({"type": "ris_missing_ER", "note": "文件末尾记录缺少 ER，已保留但需复核"})
        entries.append(_ris_to_canonical(cur))
    if not entries and text.strip():
        warnings.append({"type": "no_ris_entries_parsed", "note": "输入非空但未解析出 TY/ER 记录"})
    return {"references": entries, "warnings": warnings,
            "degraded": bool(warnings)} if with_report else entries


def _looks_like_issn(value):
    compact = normalize_issn_isbn(value) or ""
    return bool(re.fullmatch(r"\d{7}[\dX]", compact))


def _looks_like_isbn(value):
    compact = normalize_issn_isbn(value) or ""
    return bool(re.fullmatch(r"(?:\d{13}|\d{9}[\dX])", compact))


def _ris_to_canonical(r):
    g = lambda t: " ".join(r.get(t, []))
    ris_type = (r.get("_type") or "").upper()
    editor_text = "; ".join(r.get("A2", []))
    author_values = r.get("AU", [])
    # A2 是次级作者/编者，不得静默并入 AU；仅在 AU 缺失时回退并显式记录角色。
    au = "; ".join(author_values) if author_values else editor_text
    sn_values = [norm_ws(v) for v in r.get("SN", []) if norm_ws(v)]
    book_type = ris_type in ("BOOK", "CHAP", "THES", "RPRT", "CONF")
    isbn = next((v for v in sn_values if book_type and _looks_like_isbn(v)), "")
    issn = next((v for v in sn_values if not book_type and _looks_like_issn(v)), "")
    routed = {v for v in (isbn, issn) if v}
    report_number = next((v for v in sn_values if ris_type in ("RPRT", "CONF") and v not in routed), "")
    unmapped_sn = [v for v in sn_values if v not in routed and v != report_number]
    an = g("AN")
    date = g("PY") or g("Y1") or ""
    return {
        "entry_id": g("ID") or an,
        "key": g("ID") or an,
        "source_type": "ris",
        "type": ris_type,
        "authors": au.strip("; "),
        "editors": editor_text,
        "author_role": "editor" if not author_values and editor_text else "",
        "title": g("TI") or g("T1"),
        "journal": g("JO") or g("JF") or g("T2") or g("BT"),
        "year": date[:4],
        "date": date,
        "volume": g("VL"),
        "issue": g("IS"),
        "resource_number": report_number,
        "pages": g("SP") + ("-" + g("EP") if g("EP") else ""),
        "doi": g("DO"),
        "url": g("UR") or g("L1") or g("L2"),
        "issn": issn,
        "isbn": isbn,
        "unmapped_sn": unmapped_sn,
        "publisher": g("PB"),
        "school": g("PB") if ris_type == "THES" else "",
        "institution": g("PB") if ris_type == "RPRT" else "",
        "place": g("CY") or g("PP"),
        "arxiv": "",
        "pmid": an if ris_type == "JOUR" and an.isdigit() else "",
        "abstract": g("AB") or g("N2"),
        "keywords": g("KW"),
    }


def parse_cnki(text, with_report=False):
    """解析带中文表头的 CNKI 制表符导出，保留行号并报告重复/缺字段。"""
    lines = text.splitlines()
    if not lines or "题名" not in lines[0].split("\t"):
        report = {"references": [], "degraded": True, "warnings": [
            {"type": "cnki_header_missing", "note": "需要包含题名、作者等列名的制表符表头"}]}
        return report if with_report else []
    headers = [h.strip() for h in lines[0].split("\t")]
    entries, warnings, seen = [], [], {}
    for line_number, line in enumerate(lines[1:], 2):
        if not line.strip():
            continue
        values = line.split("\t")
        row = {header: values[i].strip() if i < len(values) else ""
               for i, header in enumerate(headers)}
        signature = tuple(row.get(h, "") for h in headers)
        if signature in seen:
            warnings.append({"type": "cnki_duplicate_row", "line": line_number,
                             "same_as_line": seen[signature]})
            continue
        seen[signature] = line_number
        key = "CNKI%04d" % (len(entries) + 1)
        for field in ("题名", "作者", "年"):
            if not row.get(field):
                warnings.append({"type": "cnki_missing_field", "line": line_number, "field": field})
        if not row.get("页码"):
            warnings.append({"type": "cnki_missing_pages", "line": line_number})
        entries.append({
            "entry_id": key, "key": key, "source_type": "cnki", "type": "article",
            "authors": row.get("作者", "").replace(";", "; "), "title": row.get("题名", ""),
            "journal": row.get("刊名", ""), "year": row.get("年", ""),
            "volume": row.get("卷", ""), "issue": row.get("期", ""),
            "pages": row.get("页码", ""), "doi": row.get("DOI", ""),
            "source_line": line_number, "status": "imported",
        })
    return {"references": entries, "warnings": warnings,
            "degraded": bool(warnings)} if with_report else entries


def parse_endnote(text, with_report=False):
    """解析 EndNote tagged .enw；重复 %A 保留为多个作者，DOI 缺失显式告警。"""
    entries, warnings = [], []
    records = re.split(r"(?m)(?=^%0\s)", text)
    for record in records:
        if not record.strip():
            continue
        fields = {}
        for line in record.splitlines():
            match = re.match(r"^%([0-9A-Za-z])\s?(.*)$", line)
            if match:
                fields.setdefault(match.group(1), []).append(match.group(2).strip())
        if not fields:
            continue
        key = "ENW%04d" % (len(entries) + 1)
        get = lambda tag: " ".join(fields.get(tag, []))
        if not get("T"):
            warnings.append({"type": "endnote_missing_title", "entry_id": key})
        if not get("R"):
            warnings.append({"type": "endnote_no_doi", "entry_id": key,
                             "note": "未提供 DOI；不等于文献不存在"})
        entries.append({
            "entry_id": key, "key": key, "source_type": "endnote",
            "type": "article" if "journal" in get("0").lower() else "book",
            "authors": "; ".join(fields.get("A", [])), "title": get("T"),
            "journal": get("J"), "year": get("D")[:4], "volume": get("V"),
            "issue": get("N"), "pages": get("P"), "doi": get("R"),
            "publisher": get("I"), "url": get("U"), "status": "imported",
        })
    if not entries and text.strip():
        warnings.append({"type": "no_endnote_entries_parsed"})
    return {"references": entries, "warnings": warnings,
            "degraded": bool(warnings)} if with_report else entries


# ---------------------------------------------------------------- rendering

def _pages_of(e):
    p = norm_ws(e.get("pages") or e.get("page") or "")
    return p.replace("--", "-").replace("–", "-")


def _authors_list(e):
    return split_authors(e.get("authors") or e.get("author") or "")


def _display_family(family):
    family = norm_ws(family)
    if family.isupper() or family.islower():
        return family[:1].upper() + family[1:].lower()
    return family  # 保留 LeCun、DiMaio、OpenAI 等内部大小写


def _given_initials(given, apa=False):
    """逐词及连字符分段取首字母；APA 保留 M.-W.，GB/T 输出 M W。"""
    words = []
    for word in norm_ws(given).split():
        parts = [p for p in re.split(r"[-‐‑‒–]", word) if p]
        if not parts:
            continue
        if apa and len(parts) > 1:
            words.append("-".join(p[0].upper() + "." for p in parts))
        else:
            words.extend(p[0].upper() + ("." if apa else "") for p in parts)
    return " ".join(words)


def _short_authors_gbt(authors, lang):
    if not authors:
        return ""
    names = []
    for a in authors:
        if a.get("corporate"):
            names.append(a["family"])
        elif CJK.search(a["family"] + a["given"]):
            names.append(a["family"] + a["given"])
        else:
            inits = _given_initials(a["given"])
            names.append((_display_family(a["family"]) + " " + inits).strip())
    if len(names) > 3:
        tail = "等" if lang == "zh" else "et al."
        return ", ".join(names[:3]) + ", " + tail
    return ", ".join(names)


def _apa_authors(authors):
    if not authors:
        return ""
    parts = []
    for a in authors:
        if a.get("corporate"):
            parts.append(a["family"])
        elif CJK.search(a["family"] + a["given"]):
            parts.append(a["family"] + a["given"])
        else:
            fam = _display_family(a["family"])
            inits = _given_initials(a["given"], apa=True)
            parts.append((fam + (", " + inits if inits else "")).strip())
    if len(parts) <= 20:
        if len(parts) == 1:
            return parts[0]
        if any(CJK.search(p) for p in parts):
            return ", ".join(parts)
        return ", ".join(parts[:-1]) + ", & " + parts[-1]
    return ", ".join(parts[:19]) + ", ... " + parts[-1]


def apa_sort_key(e):
    authors = _authors_list(e)
    first = strip_diacritics(authors[0]["family"]).lower() if authors else ""
    author_names = " ".join(strip_diacritics(a["family"]).lower() for a in authors)
    year = str(e.get("year") or "9999")
    return first, author_names, year, normalize_title(e.get("title"))


def _alpha_suffix(index):
    """0→a、25→z、26→aa，供 APA 同作者同年消歧。"""
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(ord("a") + rem) + out
    return out


def annotate_apa_year_suffixes(entries):
    """返回带 ``_apa_year_suffix`` 的副本；同作者同年按题名排序赋 a/b/c。"""
    copies = [dict(e) for e in entries]
    groups = {}
    for i, entry in enumerate(copies):
        year = str(entry.get("year") or "").strip()
        if not year:
            continue
        authors = _authors_list(entry)
        signature = tuple((strip_diacritics(a["family"]).casefold(),
                           strip_diacritics(a["given"]).casefold()) for a in authors)
        groups.setdefault((signature, year), []).append(i)
    for indexes in groups.values():
        if len(indexes) < 2:
            continue
        ordered = sorted(indexes, key=lambda i: (normalize_title(copies[i].get("title")), i))
        for rank, i in enumerate(ordered):
            copies[i]["_apa_year_suffix"] = _alpha_suffix(rank)
    return copies


def _intext_author_name(author):
    full = author["family"] + author["given"]
    return full if CJK.search(full) else author["family"]


def render_intext_apa(e, year_suffix=None):
    """生成 APA 7 括号内著者—出版年标记；中文姓名保留全名。"""
    authors = _authors_list(e)
    suffix = e.get("_apa_year_suffix", "") if year_suffix is None else year_suffix
    year = (str(e.get("year") or "").strip() or "n.d.") + suffix
    if not authors:
        label = norm_ws(e.get("title")) or "Unknown"
    elif len(authors) == 1:
        label = _intext_author_name(authors[0])
    elif len(authors) == 2:
        label = _intext_author_name(authors[0]) + " & " + _intext_author_name(authors[1])
    else:
        first = _intext_author_name(authors[0])
        label = first + ("等" if CJK.search(first) else " et al.")
    return f"{label}, {year}"


def _clean_segment(s):
    return norm_ws(s).strip(" ,;，。")


def _sentence(s):
    s = _clean_segment(s).rstrip(".")
    return s + "." if s else ""


def _join_sentences(parts, final_dot=True):
    cleaned = [_clean_segment(p) for p in parts if _clean_segment(p)]
    if not cleaned:
        return ""
    out = " ".join(_sentence(p) for p in cleaned[:-1])
    last = _sentence(cleaned[-1]) if final_dot else cleaned[-1]
    return (out + " " + last).strip()


def _publication_line(e, year, pages=True):
    place = _clean_segment(e.get("place"))
    publisher = _clean_segment(e.get("publisher"))
    publishing = ": ".join(x for x in (place, publisher) if x)
    line = ", ".join(x for x in (publishing, _clean_segment(year)) if x)
    pg = _pages_of(e) if pages else ""
    if pg:
        line += (": " if line else "") + pg
    return line


def render_gbt7714(e):
    authors = _authors_list(e)
    lang = "zh" if CJK.search(e.get("title") or "") else "en"
    author_text = _short_authors_gbt(authors, lang).rstrip(".")
    title = _clean_segment(e.get("title"))
    year = str(e.get("year") or "").strip()
    typ = (e.get("type") or "").lower()
    doi = normalize_doi(e.get("doi"))
    number = _clean_segment(e.get("resource_number"))

    if typ in ("article", "jour", "j"):
        head = ". ".join(x for x in (author_text, title + "[J]" if title else "") if x)
        journal = _clean_segment(e.get("journal"))
        vol, iss = _clean_segment(e.get("volume")), _clean_segment(e.get("issue"))
        voliss = vol + (f"({iss})" if iss else "") if vol else (f"({iss})" if iss else "")
        detail = ", ".join(x for x in (journal, year, voliss) if x)
        pg = _pages_of(e) or _clean_segment(e.get("article_number"))
        detail += (": " if detail else "") + pg if pg else ""
    elif typ in ("inproceedings", "conference", "conf", "c"):
        head = ". ".join(x for x in (author_text, (title + "[C]//" if title else "") +
                                     _clean_segment(e.get("journal") or e.get("booktitle"))) if x)
        detail = _publication_line(e, year)
    elif typ in ("incollection", "inbook", "chap", "chapter", "a"):
        editors = _short_authors_gbt(split_authors(e.get("editors") or ""), lang).rstrip(".")
        container = _clean_segment(e.get("journal") or e.get("booktitle") or e.get("container"))
        if editors and editors != author_text:
            container = ". ".join(x for x in (editors, container) if x)
        head = ". ".join(x for x in (author_text, (title + "[A]//" if title else "") + container) if x)
        detail = _publication_line(e, year)
    elif typ in ("book", "monograph", "manual", "booklet", "m"):
        head = ". ".join(x for x in (author_text, title + "[M]" if title else "") if x)
        detail = _publication_line(e, year)
        edition = _clean_segment(e.get("edition"))
        if edition:
            detail = ", ".join(x for x in (edition, detail) if x)
    elif typ in ("phdthesis", "mastersthesis", "thesis", "thes", "d"):
        head = ". ".join(x for x in (author_text, title + "[D]" if title else "") if x)
        school = _clean_segment(e.get("school") or e.get("publisher"))
        publishing = ": ".join(x for x in (_clean_segment(e.get("place")), school) if x)
        detail = ", ".join(x for x in (publishing, year) if x)
    elif typ in ("techreport", "report", "rprt", "r"):
        report_title = title + (f" ({number})" if number else "")
        head = ". ".join(x for x in (author_text, report_title + "[R]" if title else "") if x)
        institution = _clean_segment(e.get("institution") or e.get("publisher"))
        publishing = ": ".join(x for x in (_clean_segment(e.get("place")), institution) if x)
        detail = ", ".join(x for x in (publishing, year) if x)
    elif typ in ("standard", "stand", "s"):
        standard_title = title + (f": {number}" if number else "")
        head = ". ".join(x for x in (author_text, standard_title + "[S]" if title else "") if x)
        detail = _publication_line(e, year, pages=False)
    elif typ in ("patent", "pat", "p"):
        patent_title = title + (f": {number}" if number else "")
        head = ". ".join(x for x in (author_text, patent_title + "[P]" if title else "") if x)
        detail = _clean_segment(e.get("date") or year)
    elif typ in ("newspaper", "news", "n"):
        head = ". ".join(x for x in (author_text, title + "[N]" if title else "") if x)
        detail = ", ".join(x for x in (_clean_segment(e.get("journal")),
                                      _clean_segment(e.get("date") or year), _pages_of(e)) if x)
    elif typ in ("dataset", "data", "database"):
        head = ". ".join(x for x in (author_text, title + "[DB/OL]" if title else "") if x)
        source = _clean_segment(e.get("journal") or e.get("publisher"))
        detail = ", ".join(x for x in (source, year, _clean_segment(e.get("url"))) if x)
    elif typ in ("software", "computer program", "cp"):
        head = ". ".join(x for x in (author_text, title + "[CP/OL]" if title else "") if x)
        source = _clean_segment(e.get("journal") or e.get("publisher"))
        detail = ", ".join(x for x in (source, year, _clean_segment(e.get("url"))) if x)
    elif typ in ("misc", "electronic", "web", "eb/ol", "online", "elec", "preprint"):
        head = ". ".join(x for x in (author_text, title + "[EB/OL]" if title else "") if x)
        source = _clean_segment(e.get("journal"))
        if not source and e.get("arxiv"):
            source = "arXiv:" + norm_ws(e.get("arxiv"))
        access = f"[{_clean_segment(e.get('urldate'))}]" if e.get("urldate") else ""
        detail = ", ".join(x for x in (source, year, access, _clean_segment(e.get("url"))) if x)
    else:
        head = ". ".join(x for x in (author_text, title + "[Z]" if title else "") if x)
        detail = ", ".join(x for x in (_clean_segment(e.get("journal") or e.get("publisher")), year) if x)
    return _join_sentences((head, detail, "DOI:" + doi if doi else ""))


_APA_PROTECTED_WORDS = {
    "chinese", "english", "american", "european", "african", "asian",
    "nature", "science", "lancet", "oecd", "who", "cnki", "wanfang",
    "crossref", "arxiv", "python", "windows", "linux",
}


def apa_sentence_case(title, proper_nouns=None):
    """APA 题名的确定性 sentence case 初稿；显式 proper_nouns 与首字母缩略词保留。

    自动规则不能完整识别专名，因此调用方仍需人工复核；canonical 原题名字段不被改写。
    """
    if not title or CJK.search(title):
        return title
    protected = set(_APA_PROTECTED_WORDS)
    if proper_nouns:
        values = proper_nouns if isinstance(proper_nouns, (list, tuple, set)) else str(proper_nouns).split("|")
        protected.update(str(v).strip().casefold() for v in values if str(v).strip())
    result = []
    first_word = True
    after_colon = False
    for piece in re.split(r"(\s+)", title):
        match = re.search(r"[A-Za-z]", piece)
        if not match:
            result.append(piece)
            after_colon = after_colon or ":" in piece
            continue
        start = match.start()
        prefix, word, suffix = piece[:start], piece[start:], ""
        trail = re.search(r"[^A-Za-z\-']", word)
        if trail:
            suffix = word[trail.start():]
            word = word[:trail.start()]
        lower = word.casefold()
        acronym = bool(len(word) > 1 and (word.isupper() or any(c.isupper() for c in word[1:])))
        if acronym or lower in protected:
            converted = word
        elif first_word or after_colon:
            converted = word[:1].upper() + word[1:].lower()
        else:
            converted = word.lower()
        result.append(prefix + converted + suffix)
        first_word = False
        after_colon = ":" in suffix
    return "".join(result)


def render_apa(e):
    authors = _authors_list(e)
    author_text = _apa_authors(authors)
    year = (str(e.get("year") or "").strip() or "n.d.") + str(e.get("_apa_year_suffix") or "")
    title = apa_sentence_case(_clean_segment(e.get("title")), e.get("proper_nouns"))
    doi = normalize_doi(e.get("doi"))
    url = _clean_segment(e.get("url"))
    typ = (e.get("type") or "").lower()
    prefix = " ".join(x for x in (author_text, f"({year}).") if x)

    if typ in ("article", "jour", "j"):
        journal = _clean_segment(e.get("journal"))
        vol, iss = _clean_segment(e.get("volume")), _clean_segment(e.get("issue"))
        voliss = vol + (f"({iss})" if iss else "") if vol else (f"({iss})" if iss else "")
        source = ", ".join(x for x in (journal, voliss, _pages_of(e)) if x)
    elif typ in ("inproceedings", "conference", "conf", "c"):
        conf = _clean_segment(e.get("journal") or e.get("booktitle"))
        source = ". ".join(x for x in (("In " + conf) if conf else "", _clean_segment(e.get("publisher"))) if x)
    elif typ in ("book", "monograph", "m"):
        source = _clean_segment(e.get("publisher"))
    elif typ in ("phdthesis", "mastersthesis", "thesis", "thes", "d"):
        label = ("Doctoral dissertation" if typ in ("phdthesis", "thes") else
                 "Master's thesis" if typ == "mastersthesis" else "Thesis")
        title += f" [{label}]" if title else f"[{label}]"
        source = _clean_segment(e.get("school") or e.get("publisher"))
    elif typ in ("techreport", "report", "rprt", "r"):
        source = _clean_segment(e.get("institution") or e.get("publisher"))
    else:
        source = _clean_segment(e.get("journal"))
    link = "https://doi.org/" + doi if doi else url
    return (_join_sentences((prefix, title, source), final_dot=True) +
            ((" " + link) if link else ""))


def _bibtex_authors(e):
    rendered = []
    for a in _authors_list(e):
        if a.get("corporate"):
            rendered.append("{" + a["family"] + "}")
        else:
            rendered.append(a["family"] + (", " + a["given"] if a["given"] else ""))
    return " and ".join(rendered)


def render_bibtex(e):
    source_type = (e.get("type") or "").lower()
    typ = {"article": "article", "jour": "article", "j": "article",
           "newspaper": "article", "news": "article",
           "inproceedings": "inproceedings", "conference": "inproceedings", "conf": "inproceedings",
           "incollection": "incollection", "inbook": "inbook", "chap": "incollection",
           "chapter": "incollection", "book": "book", "monograph": "book",
           "manual": "book", "booklet": "book", "phdthesis": "phdthesis", "thes": "phdthesis",
           "mastersthesis": "mastersthesis", "thesis": "phdthesis", "techreport": "techreport",
           "report": "techreport", "rprt": "techreport", "standard": "misc", "patent": "misc",
           "dataset": "misc", "software": "misc", "misc": "misc", "elec": "misc"}.get(
        source_type, "misc")
    key = e.get("key") or e.get("entry_id") or "ref"
    lines = [f"@{typ}{{{key},"]
    authors = _bibtex_authors(e)
    if authors:
        lines.append(f"  author = {{{authors}}},")
    if typ in ("incollection", "inbook") and e.get("editors"):
        lines.append(f"  editor = {{{e.get('editors')}}},")
    container_field = "booktitle" if typ in ("inproceedings", "incollection", "inbook") else "journal"
    fmap = [("title", "title"), (container_field, "journal"), ("year", "year"),
            ("volume", "volume"), ("number", "issue"), ("pages", "pages"),
            ("doi", "doi"), ("url", "url"), ("issn", "issn"), ("isbn", "isbn"),
            ("publisher", "publisher"), ("address", "place"), ("eprint", "arxiv"),
            ("edition", "edition"), ("urldate", "urldate"),
            ("abstract", "abstract"), ("keywords", "keywords")]
    if typ in ("phdthesis", "mastersthesis"):
        fmap.append(("school", "school"))
    elif typ == "techreport":
        fmap.append(("institution", "institution"))
    for bf, cf in fmap:
        if bf == "number" and e.get("resource_number"):
            v = norm_ws(e.get("resource_number"))
        elif bf == "doi":
            v = normalize_doi(e.get(cf)) or ""
        else:
            v = norm_ws(e.get(cf))
        if v:
            lines.append(f"  {bf} = {{{v}}},")
    lines.append("}")
    return "\n".join(lines)


def render_ris(e):
    typ = {"article": "JOUR", "jour": "JOUR", "j": "JOUR",
           "newspaper": "NEWS", "news": "NEWS",
           "inproceedings": "CONF", "conference": "CONF", "conf": "CONF",
           "incollection": "CHAP", "inbook": "CHAP", "chap": "CHAP", "chapter": "CHAP",
           "book": "BOOK", "monograph": "BOOK", "manual": "BOOK", "booklet": "BOOK",
           "phdthesis": "THES", "thes": "THES", "mastersthesis": "THES", "thesis": "THES",
           "techreport": "RPRT", "report": "RPRT", "rprt": "RPRT", "standard": "STAND",
           "patent": "PAT", "dataset": "DATA", "software": "COMP",
           "misc": "ELEC", "elec": "ELEC"}.get(
        (e.get("type") or "").lower(), "ELEC")
    lines = [f"TY  - {typ}"]
    key = norm_ws(e.get("key") or e.get("entry_id"))
    if key:
        lines.append("ID  - " + key)
    for a in split_authors(e.get("authors") or ""):
        lines.append("AU  - " + (a["family"] + ", " + a["given"] if a["given"] else a["family"]))
    for a in split_authors(e.get("editors") or ""):
        lines.append("A2  - " + (a["family"] + ", " + a["given"] if a["given"] else a["family"]))
    for tag, cf in [("TI", "title"), ("JO", "journal"), ("PY", "year"),
                    ("VL", "volume"), ("IS", "issue"), ("DO", "doi"),
                    ("UR", "url"), ("AB", "abstract"), ("KW", "keywords")]:
        v = (normalize_doi(e.get(cf)) or "") if cf == "doi" else norm_ws(e.get(cf))
        if v:
            lines.append(f"{tag}  - {v}")
    publisher = e.get("publisher")
    if typ == "THES":
        publisher = e.get("school") or publisher
    elif typ == "RPRT":
        publisher = e.get("institution") or publisher
    if norm_ws(publisher):
        lines.append("PB  - " + norm_ws(publisher))
    if typ in ("BOOK", "CHAP", "THES", "CONF"):
        sn = norm_ws(e.get("isbn"))
    elif typ == "RPRT":
        sn = norm_ws(e.get("isbn") or e.get("resource_number"))
    elif typ in ("STAND", "PAT"):
        sn = norm_ws(e.get("resource_number"))
    else:
        sn = norm_ws(e.get("issn"))
    if sn:
        lines.append("SN  - " + sn)
    pages = _pages_of(e)
    if pages:
        start, sep, end = pages.partition("-")
        lines.append("SP  - " + start)
        if sep and end:
            lines.append("EP  - " + end)
    lines.append("ER  - ")
    return "\n".join(lines)


# ---------------------------------------------------------------- renumbering

CITE_RE = re.compile(r"\[\[cite:([^\]]+)\]\]")
MARKER_BODY = r"\d+(?:\s*[-–—,，]\s*\d+)*"
LITERAL_CITE_RE = re.compile(r"\[(" + MARKER_BODY + r")\]")


def _range_text(nums):
    nums = sorted({int(n) for n in nums})
    if not nums:
        return ""
    parts, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        if j - i >= 2:
            parts.append(f"{nums[i]}-{nums[j]}")
        elif j - i == 1:
            parts.append(f"{nums[i]},{nums[j]}")
        else:
            parts.append(str(nums[i]))
        i = j + 1
    return ",".join(parts)


def _detect_literal_markers(units):
    """检测字面旧 ``[n]``；仅完整 old→new 映射可自动更新。"""
    out = []
    for u in units:
        text = u.get("text", "")
        t = CITE_RE.sub("", text)
        for m in LITERAL_CITE_RE.finditer(t):
            s = max(0, m.start() - 30)
            e = min(len(t), m.end() + 30)
            out.append({
                "unit_id": u.get("unit_id", ""),
                "marker": m.group(0),
                "context": t[s:e],
            })
    return out


def _is_apa_style(work):
    style = str(work.get("style") or work.get("options", {}).get("style") or "").lower()
    return "apa" in style or "author-year" in style or "author_year" in style


def _marker_numbers(marker):
    body = marker.strip("[]")
    nums = []
    for part in re.split(r"[,，]", body):
        range_parts = re.split(r"[-–—]", part, maxsplit=1)
        if len(range_parts) == 2:
            start, end = range_parts
            try:
                a, b = int(start.strip()), int(end.strip())
            except ValueError:
                return []
            if b < a or b - a > 10000:
                return []
            nums.extend(range(a, b + 1))
        else:
            try:
                nums.append(int(part))
            except ValueError:
                return []
    return nums


def _literal_old_to_new(work, canonical, num):
    """仅从显式旧序号/旧顺序构造映射；无依据时不猜、不改写。"""
    result = {}
    numbering = work.get("numbering", {})
    old_order = work.get("old_order") or numbering.get("old_order") or []
    if isinstance(old_order, list):
        for old, key in enumerate(old_order, 1):
            ck = canonical.get(key, key)
            if ck in num:
                result[old] = num[ck]
    for ref in work.get("references", []):
        old = ref.get("old_number")
        try:
            old = int(old)
        except (TypeError, ValueError):
            continue
        key = ref.get("key") or ref.get("entry_id")
        ck = canonical.get(key, key)
        if ck in num:
            result[old] = num[ck]
    explicit = numbering.get("old_to_new", {})
    valid_new = set(num.values())
    if isinstance(explicit, dict):
        for old, new in explicit.items():
            try:
                old, new = int(old), int(new)
                if old > 0 and new in valid_new:
                    result[old] = new
            except (TypeError, ValueError):
                continue
    return result


def _literal_old_to_key(work, canonical, ref_keys):
    """把旧序号解析到 canonical key；冲突旧号不猜测、不进入自动映射。"""
    resolved, conflicts = {}, set()

    def add(old, key):
        try:
            old = int(old)
        except (TypeError, ValueError):
            return
        if old <= 0:
            return
        ck = canonical.get(key, key)
        if ck not in ref_keys:
            return
        if old in resolved and resolved[old] != ck:
            conflicts.add(old)
        else:
            resolved[old] = ck

    numbering = work.get("numbering", {})
    old_order = work.get("old_order") or numbering.get("old_order") or []
    if isinstance(old_order, list):
        for old, key in enumerate(old_order, 1):
            add(old, key)
    for ref in work.get("references", []):
        add(ref.get("old_number"), ref.get("key") or ref.get("entry_id"))
    for old in conflicts:
        resolved.pop(old, None)
    return resolved, sorted(conflicts)


def _consolidate_references(references):
    """解析多级 canonical 链；主记录优先，alias 仅补空字段，环与重复键显式报错。"""
    canonical = {}
    targets = {}
    grouped = OrderedDict()
    source_seen = {}
    duplicates = []
    canonical_errors = []

    def duplicate_record(key, records):
        return {"key": key, "records": [
            {"entry_id": r.get("entry_id") or r.get("key"),
             "title": r.get("title") or "", "doi": normalize_doi(r.get("doi"))}
            for r in records]}

    for ref in references:
        rk = ref.get("key") or ref.get("entry_id")
        ck = ref.get("canonical_key") or rk
        if not rk or not ck:
            continue
        source_seen.setdefault(rk, []).append(ref)
        targets.setdefault(rk, ck)

    for rk, records in source_seen.items():
        if len(records) > 1:
            duplicates.append(duplicate_record(rk, records))

    resolved_roots = {}
    cycle_members = set()

    def resolve(root):
        path, positions = [], {}
        current = root
        while current in targets and targets[current] != current:
            if current in positions:
                cycle = path[positions[current]:] + [current]
                cycle_members.update(cycle)
                canonical_errors.append({"type": "canonical_cycle", "keys": cycle})
                return current
            positions[current] = len(path)
            path.append(current)
            current = targets[current]
        return current

    for rk in targets:
        resolved_roots[rk] = resolve(rk)
    # 环及其上游指向都没有可证明的唯一主记录；逐条保留并阻止 ok。
    for rk in targets:
        if rk in cycle_members or resolved_roots.get(rk) in cycle_members:
            resolved_roots[rk] = rk

    for ref in references:
        rk = ref.get("key") or ref.get("entry_id")
        if rk not in resolved_roots:
            continue
        ck = resolved_roots[rk]
        canonical[rk] = ck
        grouped.setdefault(ck, []).append(ref)

    ref_by_key = OrderedDict()
    for ck, records in grouped.items():
        primaries = [r for r in records if (r.get("key") or r.get("entry_id")) == ck]
        if len(primaries) > 1 and not any(d["key"] == ck for d in duplicates):
            duplicates.append(duplicate_record(ck, primaries))
        if primaries:
            primary = primaries[0]
        else:
            primary = max(enumerate(records),
                          key=lambda item: (sum(v not in (None, "", [], {}) for v in item[1].values()),
                                            -item[0]))[1]
        merged = dict(primary)
        for alias in records:
            if alias is primary:
                continue
            for field, value in alias.items():
                if field in ("key", "entry_id", "canonical_key"):
                    continue
                if merged.get(field) in (None, "", [], {}) and value not in (None, "", [], {}):
                    merged[field] = value
        merged_from = list(primary.get("merged_from") or [])
        for alias in records:
            ak = alias.get("key") or alias.get("entry_id")
            if ak and ak != ck and ak not in merged_from:
                merged_from.append(ak)
        if merged_from:
            merged["merged_from"] = merged_from
        ref_by_key[ck] = merged
        for old in merged_from:
            canonical.setdefault(old, ck)
    return canonical, ref_by_key, duplicates, canonical_errors


CITATION_TOKEN_RE = re.compile(
    r"\[\[cite:(?P<keys>[^\]]+)\]\]|\[(?P<literal>" + MARKER_BODY + r")\]")


def renumber_work(work):
    """统一扫描占位符与字面旧号，按正文首次出现顺序从 canonical 数据源赋号。

    纯字面 ``[n]`` 通过 ``old_order``/``old_number`` 参与首次出现排序；无可靠映射的
    标记原样保留并强制人工复核。canonical 主记录优先于 alias，重复键显式阻止通过。
    """
    units = work["manuscript"]["units"]
    numbering_input = work.get("numbering", {}) or {}
    acknowledged_markers = list(numbering_input.get("acknowledged_markers", []) or [])
    acknowledged = {(a.get("unit_id"), a.get("marker")) for a in acknowledged_markers
                    if isinstance(a, dict)}
    # text_source 保留原始键占位符和旧号；text 仅为渲染结果，保证二次运行幂等。
    source_units = [dict(u, text=u.get("text_source", u.get("text", ""))) for u in units]
    canonical, ref_by_key, duplicate_keys, canonical_errors = _consolidate_references(
        work.get("references", []))
    ref_keys = set(ref_by_key)
    literal_key_map, literal_key_conflicts = _literal_old_to_key(work, canonical, ref_keys)

    seen_canonical = OrderedDict()
    unknown = []
    # 同一正则按位置扫描两类标记，避免先扫占位符再扫字面号而破坏真实首次出现顺序。
    for u in source_units:
        text = u.get("text", "")
        for match in CITATION_TOKEN_RE.finditer(text):
            if match.group("keys") is not None:
                keys = [k.strip() for k in match.group("keys").split(",") if k.strip()]
                for key in keys:
                    ck = canonical.get(key, key)
                    if ck in ref_keys:
                        seen_canonical.setdefault(ck, None)
                    elif key not in unknown:
                        unknown.append(key)
            else:
                if (u.get("unit_id", ""), match.group(0)) in acknowledged:
                    continue
                for old in _marker_numbers(match.group(0)):
                    ck = literal_key_map.get(old)
                    if ck in ref_keys:
                        seen_canonical.setdefault(ck, None)

    num = {ck: i + 1 for i, ck in enumerate(seen_canonical.keys())}
    mapping = dict(num)
    aliases = {key: num[ck] for key, ck in canonical.items()
               if key != ck and ck in num}
    apa = _is_apa_style(work)
    apa_suffix = {}
    if apa:
        cited_keys = list(seen_canonical.keys())
        annotated = annotate_apa_year_suffixes([ref_by_key[ck] for ck in cited_keys])
        apa_suffix = {ck: e.get("_apa_year_suffix", "") for ck, e in zip(cited_keys, annotated)}

    def apa_labels(cks):
        labels = {render_intext_apa(ref_by_key[ck], apa_suffix.get(ck, ""))
                  for ck in cks if ck in ref_by_key}
        return "(" + "; ".join(sorted(labels)) + ")" if labels else ""

    def spaced_apa(rendered, source, start):
        if not rendered.startswith("(") or start <= 0:
            return rendered
        previous = source[start - 1]
        return (" " + rendered) if not previous.isspace() and previous not in "([{（【" else rendered

    def repl(m):
        ks = [x.strip() for x in m.group(1).split(",") if x.strip()]
        nums, cks, unknown_here = [], [], []
        for k in ks:
            ck = canonical.get(k, k)
            if ck in num:
                nums.append(num[ck])
                cks.append(ck)
            else:
                unknown_here.append(k)
        if apa and cks:
            rendered = spaced_apa(apa_labels(cks), m.string, m.start())
        else:
            rendered = "[" + _range_text(nums) + "]" if nums else ""
        return rendered + "".join(f"[[cite:{k}]]" for k in unknown_here)

    old_to_new = _literal_old_to_new(work, canonical, num)
    for conflicted_old in literal_key_conflicts:
        old_to_new.pop(conflicted_old, None)
    literal_markers = _detect_literal_markers(source_units)
    for rec in literal_markers:
        is_acknowledged = (rec["unit_id"], rec["marker"]) in acknowledged
        rec["status"] = "acknowledged" if is_acknowledged else "needs_review"
        rec["replacement"] = rec["marker"]
        rec["resolved_keys"] = [literal_key_map[n] for n in _marker_numbers(rec["marker"])
                                if n in literal_key_map]
        if is_acknowledged:
            rec["resolved_keys"] = []

    new_units = []
    for u, source_unit in zip(units, source_units):
        original = source_unit.get("text", "")
        unit_records = [r for r in literal_markers if r["unit_id"] == u.get("unit_id", "")]

        def literal_repl(m):
            if (u.get("unit_id", ""), m.group(0)) in acknowledged:
                return m.group(0)
            old_nums = _marker_numbers(m.group(0))
            rec = next((r for r in unit_records if r["marker"] == m.group(0) and
                        r["status"] == "needs_review" and r["replacement"] == r["marker"]), None)
            if not old_nums or not all(n in old_to_new for n in old_nums):
                return m.group(0)
            if apa:
                cks = [literal_key_map.get(n) for n in old_nums]
                if not all(cks):
                    return m.group(0)
                replacement = spaced_apa(apa_labels(cks), m.string, m.start())
            else:
                replacement = "[" + _range_text(old_to_new[n] for n in old_nums) + "]"
            if rec is not None:
                rec["status"] = "applied"
                rec["replacement"] = replacement
            return replacement

        nu = dict(u)
        nu["text_source"] = original
        with_literals = LITERAL_CITE_RE.sub(literal_repl, original)
        nu["text"] = CITE_RE.sub(repl, with_literals)
        new_units.append(nu)

    ordered_refs = []
    for ck in seen_canonical.keys():
        rr = dict(ref_by_key[ck])
        rr["number"] = num[ck]
        rr["cited"] = True
        if apa and apa_suffix.get(ck):
            rr["_apa_year_suffix"] = apa_suffix[ck]
        ordered_refs.append(rr)
    cited_keys = set(seen_canonical.keys())
    for ck, ref in ref_by_key.items():
        if ck not in cited_keys:
            rr = dict(ref)
            rr["number"] = None
            rr["cited"] = False
            ordered_refs.append(rr)
    if apa:
        # APA 正文不使用这些内部数字；文末 canonical 顺序按作者—年—题名排列。
        ordered_refs.sort(key=apa_sort_key)

    new_work = dict(work)
    new_work["manuscript"] = dict(work["manuscript"], units=new_units)
    new_work["references"] = ordered_refs
    new_work["numbering"] = {
        "mapping": mapping,
        "aliases": aliases,
        "order": list(seen_canonical.keys()),
        "unknown_keys": unknown,
        "literal_markers": literal_markers,
        "literal_marker_map": {str(old): new for old, new in sorted(old_to_new.items())},
        "literal_key_conflicts": literal_key_conflicts,
        "duplicate_canonical_keys": duplicate_keys,
        "canonical_errors": canonical_errors,
        "acknowledged_markers": acknowledged_markers,
        "style": "apa-author-year" if apa else "numeric",
    }
    for inherited in ("old_order", "old_to_new"):
        if inherited in numbering_input:
            new_work["numbering"][inherited] = numbering_input[inherited]
    check = check_numbering(new_work)
    new_work["numbering"]["needs_manual_review"] = check["needs_manual_review"]
    new_work["numbering"]["check_ok"] = check["ok"]
    return new_work, mapping, check


def _extract_marker_details(text, max_marker=None):
    nums, suspicious = set(), []
    t = CITE_RE.sub("", text)
    for m in LITERAL_CITE_RE.finditer(t):
        values = _marker_numbers(m.group(0))
        nonpositive = [n for n in values if n <= 0]
        accepted = [n for n in values if n > 0 and (max_marker is None or n <= max_marker)]
        ignored = [n for n in values if n > 0 and max_marker is not None and n > max_marker]
        nums.update(accepted)
        if ignored:
            suspicious.append({"marker": m.group(0), "numbers": ignored,
                               "reason": "outside_reference_range_not_counted_as_citation"})
        if nonpositive:
            suspicious.append({"marker": m.group(0), "numbers": nonpositive,
                               "reason": "nonpositive_number_not_valid_citation"})
    return nums, suspicious


FOOTNOTE_MARKER_RE = re.compile(r"\[\^\d+\]|\{\{footnote(?::[^}]*)?\}\}|[¹²³⁴⁵⁶⁷⁸⁹⁰]+")


def _extract_markers(text):
    return _extract_marker_details(text)[0]


def check_numbering(work, against=None, against_format=None):
    units = work["manuscript"]["units"]
    refs = work.get("references", [])
    cited = [r for r in refs if r.get("cited", r.get("number") is not None)]
    uncited = [r for r in refs if not r.get("cited", r.get("number") is not None)]
    n = len(cited)
    numbering = work.get("numbering", {}) or {}
    acknowledged_markers = list(numbering.get("acknowledged_markers", []) or [])
    acknowledged = {(a.get("unit_id"), a.get("marker")): a for a in acknowledged_markers
                    if isinstance(a, dict)}
    used, suspicious = set(), []
    for u in units:
        text = u.get("text", "")
        nums, ignored = _extract_marker_details(text, max_marker=n)
        for match in LITERAL_CITE_RE.finditer(CITE_RE.sub("", text)):
            if (u.get("unit_id", ""), match.group(0)) in acknowledged:
                for value in _marker_numbers(match.group(0)):
                    nums.discard(value)
        used |= nums
        for record in ignored:
            record["unit_id"] = u.get("unit_id", "")
            ack = acknowledged.get((record["unit_id"], record["marker"]))
            if ack:
                record["acknowledged"] = True
                record["acknowledgement_reason"] = ack.get("reason", "")
        suspicious.extend(ignored)
    expected = set(range(1, n + 1))
    apa = _is_apa_style(work) or numbering.get("style") == "apa-author-year"
    gaps = [] if apa else sorted(expected - used)
    dupes = [] if apa else sorted(used - expected)
    literal_markers = numbering.get("literal_markers", [])
    unresolved_literals = [m for m in literal_markers
                           if m.get("status") != "applied" and
                           (m.get("unit_id", ""), m.get("marker")) not in acknowledged]
    blocking_suspicious = [m for m in suspicious if not m.get("acknowledged")]
    unsupported_citation_forms = [
        {"unit_id": u.get("unit_id", ""), "marker": match.group(0),
         "reason": "footnote_or_unicode_superscript_requires_specialized_workflow"}
        for u in units for match in FOOTNOTE_MARKER_RE.finditer(CITE_RE.sub("", u.get("text", "")))]
    unknown_keys = numbering.get("unknown_keys", [])
    _, _, detected_duplicates, detected_canonical_errors = _consolidate_references(refs)
    duplicate_keys = list(numbering.get("duplicate_canonical_keys", []))
    for record in detected_duplicates:
        if record not in duplicate_keys:
            duplicate_keys.append(record)
    canonical_errors = list(numbering.get("canonical_errors", []))
    for record in detected_canonical_errors:
        if record not in canonical_errors:
            canonical_errors.append(record)
    literal_key_conflicts = numbering.get("literal_key_conflicts", [])
    listed_numbers = [r.get("number") for r in cited]
    numeric_numbers = [number for number in listed_numbers if isinstance(number, int) and number > 0]
    list_consistent = bool(n > 0 and len(numeric_numbers) == n and
                           len(set(numeric_numbers)) == n and
                           sorted(numeric_numbers) == list(range(1, n + 1)))

    apa_missing_in_text = []
    if apa:
        all_text = "\n".join(u.get("text", "") for u in units)
        annotated = annotate_apa_year_suffixes(cited)
        for original, rendered in zip(cited, annotated):
            label = render_intext_apa(rendered)
            if label not in all_text:
                apa_missing_in_text.append(original.get("canonical_key") or
                                           original.get("key") or original.get("entry_id"))

    numbering_errors = []
    mapping = numbering.get("mapping")
    order = numbering.get("order")
    if isinstance(mapping, dict):
        expected_mapping = {(r.get("canonical_key") or r.get("key") or r.get("entry_id")): r.get("number")
                            for r in cited}
        if mapping != expected_mapping:
            numbering_errors.append("mapping_does_not_match_reference_numbers")
        if isinstance(order, list):
            expected_order = [key for key, _ in sorted(mapping.items(), key=lambda item: item[1])]
            if order != expected_order:
                numbering_errors.append("order_does_not_match_mapping")
    if not apa and isinstance(order, list):
        observed_order = []
        for unit in units:
            text = CITE_RE.sub("", unit.get("text", ""))
            for match in LITERAL_CITE_RE.finditer(text):
                if (unit.get("unit_id", ""), match.group(0)) in acknowledged:
                    continue
                for number in _marker_numbers(match.group(0)):
                    if 1 <= number <= n and number not in observed_order:
                        observed_order.append(number)
        expected_numeric_order = [mapping[key] for key in order if isinstance(mapping, dict) and key in mapping]
        if observed_order != expected_numeric_order:
            numbering_errors.append("text_first_appearance_order_mismatch")

    numeric_consistent = bool(n > 0 and not gaps and not dupes and list_consistent)
    consistent = bool(n > 0 and list_consistent and not apa_missing_in_text) if apa else numeric_consistent
    needs_review = bool(unresolved_literals or unknown_keys or blocking_suspicious or duplicate_keys or
                        canonical_errors or literal_key_conflicts or numbering_errors or
                        unsupported_citation_forms)
    bidirectional = bool(consistent and not needs_review and not uncited)
    result = {
        "continuous": None if apa or n == 0 else numeric_consistent,
        "numeric_checks_applicable": not apa,
        "ref_count": n,
        "max_marker": max(used) if used else 0,
        "missing_in_text": gaps,
        "markers_without_entry": dupes,
        "apa_missing_in_text": apa_missing_in_text,
        "suspicious_markers": suspicious,
        "blocking_suspicious_markers": blocking_suspicious,
        "acknowledged_markers": acknowledged_markers,
        "unsupported_citation_forms": unsupported_citation_forms,
        "unreferenced_entries": sorted(
            (r.get("canonical_key") or r.get("key") or r.get("entry_id")) for r in uncited),
        "bidirectional_ok": bidirectional,
        "literal_markers": literal_markers,
        "unknown_keys": unknown_keys,
        "duplicate_canonical_keys": duplicate_keys,
        "canonical_errors": canonical_errors,
        "literal_key_conflicts": literal_key_conflicts,
        "numbering_errors": numbering_errors,
        "needs_manual_review": needs_review,
        "ok": bidirectional,
        "style": "apa-author-year" if apa else "numeric",
        "checks_not_performed": (["apa_intext_author_year_semantic_matching"] if apa else []),
    }
    if against is not None:
        rendered_check = check_rendered_references(work, against, dst=against_format)
        result["rendered_reference_check"] = rendered_check
        if not rendered_check["matches"]:
            result["ok"] = False
            result["bidirectional_ok"] = False
            result["needs_manual_review"] = True
    return result


def render_work_references(work, dst):
    """从 renumber 后的唯一 work 数据源渲染被引条目，不重新发明编号。"""
    references = [dict(r) for r in work.get("references", []) if r.get("cited") is True]
    numbers = [r.get("number") for r in references]
    if any(type(number) is not int or number <= 0 for number in numbers):
        raise ValueError("render 要求每个被引条目的 number 均为正整数；请先运行 renumber/check")
    if sorted(numbers) != list(range(1, len(references) + 1)):
        raise ValueError("render 要求被引条目 number 唯一且连续；请先运行 renumber/check")
    if dst == "apa":
        references = annotate_apa_year_suffixes(references)
        references.sort(key=apa_sort_key)
        return "\n".join(render_apa(r) for r in references), references
    references.sort(key=lambda r: r["number"])
    if dst == "gbt7714":
        return "\n".join(f"{r['number']}. {render_gbt7714(r)}" for r in references), references
    if dst == "bibtex":
        return "\n\n".join(render_bibtex(r) for r in references), references
    if dst == "ris":
        return "\n\n".join(render_ris(r) for r in references), references
    raise ValueError("不支持的文末渲染格式: " + str(dst))


def check_rendered_references(work, actual_text, dst=None):
    """核对实际最终文件；BibTeX/RIS 比较完整多行文本，条目数按记录头统计。"""
    if dst is None:
        dst = "apa" if _is_apa_style(work) or work.get("numbering", {}).get("style") == "apa-author-year" else "gbt7714"
    expected_text, references = render_work_references(work, dst)
    expected_lines = [line.strip() for line in expected_text.splitlines() if line.strip()]
    actual_lines = [line.strip() for line in actual_text.splitlines() if line.strip()]
    if dst == "bibtex":
        rendered_count = len(re.findall(r"(?m)^\s*@\w+\s*[({]", actual_text))
    elif dst == "ris":
        rendered_count = len(re.findall(r"(?m)^TY\s+-", actual_text))
    else:
        rendered_count = len(actual_lines)
    return {
        "style": dst,
        "expected_count": len(references),
        "rendered_count": rendered_count,
        "count_match": rendered_count == len(references),
        "matches": actual_lines == expected_lines,
    }


# ---------------------------------------------------------------- result assembly


def _read_jsonl(path):
    records = []
    with open(path, "r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: 非法 JSONL: {exc}")
    return records


def assemble_result(case, work, output_dir, change_records_path=None,
                    status=None, uncertainty=None):
    """装配 result.json；保留原 output_contract 字段，不伪造人工判断。"""
    contract = case.get("output_contract", {}) or {}
    result = dict(contract)
    result["case_id"] = case.get("case_id", "")
    result["output_contract"] = contract
    sources = []
    for role in ("manuscript_path", "library_path"):
        values = contract.get(role, [])
        if isinstance(values, str):
            values = [values]
        for value in values:
            sources.append({"role": role, "path": value})
    result["sources"] = sources
    result["uncertainty"] = list(uncertainty or [])
    changes = _read_jsonl(change_records_path) if change_records_path else []
    result["change_records"] = changes
    result["change_record_count"] = len(changes)
    check = None
    if isinstance(work, dict) and "manuscript" in work and "numbering" in work:
        default_style = "apa" if _is_apa_style(work) else "gbt7714"
        candidates = [("references_final.md", default_style),
                      ("references_final.txt", default_style),
                      ("references_final.bib", "bibtex"),
                      ("references_final.ris", "ris")]
        found = next(((name, dst) for name, dst in candidates
                      if os.path.isfile(os.path.join(output_dir, name))), None)
        if found:
            reference_path = os.path.join(output_dir, found[0])
            against, against_format = _read_text(reference_path), found[1]
        else:
            against, against_format = "", default_style
            result["uncertainty"].append({"type": "missing_final_reference_list",
                                          "detail": "未找到 references_final.md/.txt/.bib/.ris"})
        check = check_numbering(work, against=against, against_format=against_format)
        result["citation_check"] = check
        result["reference_list_count_actual"] = check["rendered_reference_check"]["rendered_count"]
        if check["needs_manual_review"]:
            result["uncertainty"].append({
                "type": "citation_manual_review", "unknown_keys": check["unknown_keys"],
                "blocking_suspicious_markers": check["blocking_suspicious_markers"],
                "numbering_errors": check["numbering_errors"]})
    derived_status = "success" if (check is None or check["ok"]) and not result["uncertainty"] else "partial"
    if status == "success" and derived_status != "success":
        result["uncertainty"].append({"type": "status_override_rejected",
                                      "detail": "citation/uncertainty 未通过，不能强制 success"})
    result["status"] = status if status and status != "success" else derived_status
    result["skill_version"] = VERSION
    result["contract_validation"] = validate_result(result, case, output_dir=output_dir)
    if not result["contract_validation"]["ok"] and result["status"] == "success":
        result["status"] = "partial"
    return result


def validate_result(result, case, output_dir=None):
    """校验合同字段、类型、case_id、数量与必需修改记录。"""
    contract = case.get("output_contract", {}) or {}
    required = list(contract) + ["case_id", "status", "sources", "uncertainty", "change_records"]
    report = {"missing_fields": [key for key in required if key not in result],
              "invalid_types": [], "contract_mismatch": [], "count_mismatch": [],
              "missing_artifacts": []}
    if result.get("case_id") != case.get("case_id"):
        report["contract_mismatch"].append("case_id")
    for key in ("sources", "uncertainty", "change_records"):
        if key in result and not isinstance(result[key], list):
            report["invalid_types"].append(key + ":expected_list")
    if result.get("status") not in ("success", "partial", "failed", "unable", "refused"):
        report["invalid_types"].append("status:expected_success_partial_failed")
    if contract.get("require_change_records") and not result.get("change_records"):
        report["count_mismatch"].append("change_records_empty")
    check = result.get("citation_check")
    if result.get("status") == "success" and isinstance(check, dict) and not check.get("ok"):
        report["contract_mismatch"].append("status_success_with_failed_citation_check")
    actual_count = result.get("reference_list_count_actual")
    if isinstance(check, dict) and actual_count is not None and actual_count != check.get("ref_count"):
        report["count_mismatch"].append("reference_list_count")
    if output_dir:
        artifact_names = []
        def collect_artifacts(value):
            if isinstance(value, str):
                artifact_names.append(value)
            elif isinstance(value, list):
                for item in value:
                    collect_artifacts(item)
            elif isinstance(value, dict):
                if value.get("path"):
                    collect_artifacts(value["path"])
                else:
                    for item in value.values():
                        collect_artifacts(item)
        collect_artifacts(result.get("artifacts", []))
        for name in artifact_names:
            if name and not os.path.isfile(os.path.join(output_dir, os.path.basename(name))):
                report["missing_artifacts"].append(name)
    report["ok"] = not any(report[key] for key in
                           ("missing_fields", "invalid_types", "contract_mismatch",
                            "count_mismatch", "missing_artifacts"))
    return report


# ---------------------------------------------------------------- verification

def _offline_verification(e, note="未进行外部核验；仅库内检查"):
    rr = dict(e)
    rr["status"] = "unverified"
    rr["verification"] = {"method": "offline", "matched": None,
                          "status": "unverified", "note": note, "evidence": []}
    return rr


def _crossref_message(doi, timeout):
    url = "https://api.crossref.org/works/" + urlparse.quote(doi, safe="")
    req = urlrequest.Request(url, headers={"User-Agent": "reference-citation-manager/" + VERSION})
    with urlrequest.urlopen(req, timeout=timeout) as response:
        if response.status != 200:
            return None
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("message")


def verify_entries(entries, crossref=False, timeout=3.0, fetcher=None):
    """核验条目；严格区分外部不存在、传输失败与元数据部分错配。

    ``fetcher`` 仅供回归测试注入传输层；离线模式绝不访问网络，也不沿用输入中的
    ``verified`` 状态。DOI 匹配但题名截断时标 ``ambiguous``，不轻率判为编造。
    """
    output = []
    counts = {"verified": 0, "unverified": 0, "fabricated_or_unverifiable": 0}
    if crossref:
        counts["ambiguous"] = 0
        counts["doi_not_found"] = 0
        counts["metadata_mismatch"] = []

    def external_record(entry, status, note, doi, matched):
        rr = dict(entry)
        rr["status"] = status
        rr["verification"] = {
            "method": "crossref", "matched": matched, "status": status, "note": note,
            "evidence": ["https://api.crossref.org/works/" + urlparse.quote(doi, safe="")],
        }
        return rr

    for entry in entries:
        if not crossref:
            rr = _offline_verification(entry)
            output.append(rr)
            counts["unverified"] += 1
            continue
        doi = normalize_doi(entry.get("doi"))
        if not doi:
            rr = _offline_verification(entry, "无 DOI，未获得 Crossref 外部证据")
            output.append(rr)
            counts["unverified"] += 1
            continue
        try:
            message = (fetcher or _crossref_message)(doi, timeout)
            if not message:
                raise ValueError("Crossref 无匹配记录")
            returned_doi = normalize_doi(message.get("DOI"))
            remote_title = (message.get("title") or [""])[0]
            local_title = entry.get("title") or ""
            sim = title_similarity(local_title, remote_title)
            local_norm, remote_norm = normalize_title(local_title), normalize_title(remote_title)
            local_tokens = set(local_norm.split())
            remote_tokens = set(remote_norm.split())
            prefix_truncated = bool(local_norm and remote_norm and
                                    (remote_norm.startswith(local_norm + " ") or
                                     local_norm.startswith(remote_norm + " ")))
            truncated = bool(prefix_truncated or (local_norm and remote_norm and
                             ((len(local_norm) >= 12 and local_norm in remote_norm) or
                              (len(remote_norm) >= 12 and remote_norm in local_norm) or
                              (len(local_tokens) >= 3 and local_tokens < remote_tokens) or
                              (len(remote_tokens) >= 3 and remote_tokens < local_tokens))))

            if returned_doi != doi:
                rr = external_record(entry, "fabricated_or_unverifiable",
                                     "Crossref 返回记录的 DOI 与库内条目不一致", doi, False)
                counts["fabricated_or_unverifiable"] += 1
            elif local_title and remote_title and sim >= 0.85:
                rr = external_record(entry, "verified", "Crossref HTTP 200，DOI 与题名匹配", doi, True)
                counts["verified"] += 1
            elif not local_title or not remote_title or sim >= 0.40 or truncated:
                note = "Crossref DOI 匹配，但题名不完整或部分错配，需人工复核"
                rr = external_record(entry, "ambiguous", note, doi, None)
                mismatch = {"entry_id": entry.get("entry_id") or entry.get("key"),
                            "field": "title", "library_value": local_title,
                            "authoritative_value": remote_title, "title_sim": round(sim, 3),
                            "source": "crossref"}
                rr["verification"]["metadata_mismatch"] = [mismatch]
                counts["ambiguous"] += 1
                counts["metadata_mismatch"].append(mismatch)
            else:
                rr = external_record(entry, "fabricated_or_unverifiable",
                                     "Crossref DOI 匹配，但题名指向不同作品", doi, False)
                counts["fabricated_or_unverifiable"] += 1
        except urlerror.HTTPError as exc:
            if exc.code == 404:
                rr = external_record(entry, "fabricated_or_unverifiable",
                                     "Crossref 404：未找到该 DOI；不代表其他注册机构不存在", doi, False)
                rr["verification"]["reason"] = "doi_not_found"
                counts["doi_not_found"] += 1
                counts["fabricated_or_unverifiable"] += 1
            else:
                rr = _offline_verification(entry, f"Crossref HTTP {exc.code}，未核验")
                rr["verification"]["method"] = "crossref"
                counts["unverified"] += 1
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError,
                urlerror.URLError) as exc:
            rr = _offline_verification(entry, "Crossref 查询失败，未核验：" + str(exc))
            rr["verification"]["method"] = "crossref"
            counts["unverified"] += 1
        output.append(rr)
    return {"references": output, "verification_report": counts}


# ---------------------------------------------------------------- CLI

def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return handle.read()
    except UnicodeDecodeError:
        with open(path, "r", encoding="gb18030") as handle:
            return handle.read()


def _read_json(path):
    return json.loads(_read_text(path))


def _parse_source(path, source_type):
    text = _read_text(path)
    parser = {"bibtex": parse_bibtex, "ris": parse_ris,
              "cnki": parse_cnki, "endnote": parse_endnote}[source_type]
    return parser(text, with_report=True)


def _write_text(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _write_json(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _main(argv=None):
    ap = argparse.ArgumentParser(description="参考文献与引用管理确定性执行器")
    ap.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("renumber")
    p.add_argument("work_in")
    p.add_argument("out")

    p = sub.add_parser("dedupe")
    p.add_argument("refs_in")
    p.add_argument("out")

    p = sub.add_parser("parse", help="解析 BibTeX/RIS/CNKI/EndNote 为 canonical JSON 并报告降级")
    p.add_argument("input")
    p.add_argument("--from", dest="src", required=True,
                   choices=["bibtex", "ris", "cnki", "endnote"])
    p.add_argument("--out", required=True)

    p = sub.add_parser("convert")
    p.add_argument("input")
    p.add_argument("--from", dest="src", required=True,
                   choices=["bibtex", "ris", "cnki", "endnote"])
    p.add_argument("--to", dest="dst", required=True,
                   choices=["gbt7714", "apa", "bibtex", "ris"])
    p.add_argument("--out")
    p.add_argument("--sort", choices=["input", "author"],
                   help="文末排序；APA 默认 author，其他格式默认 input")

    p = sub.add_parser("check")
    p.add_argument("work_in")
    p.add_argument("--against", help="核对由 render 生成的最终 references 文件")
    p.add_argument("--against-format", choices=["gbt7714", "apa", "bibtex", "ris"],
                   help="最终文件格式；省略时按 .md/.txt、.bib、.ris 扩展名推断")

    p = sub.add_parser("render", help="仅从 renumber 后的 work 渲染被引条目")
    p.add_argument("work_in")
    p.add_argument("--to", dest="dst", required=True,
                   choices=["gbt7714", "apa", "bibtex", "ris"])
    p.add_argument("--out")

    docx_parser = sub.add_parser("docx", help="标准库 DOCX 引用抽取与安全回写")
    docx_actions = docx_parser.add_subparsers(dest="docx_action", required=True)
    p = docx_actions.add_parser("extract")
    p.add_argument("input")
    p.add_argument("--out", required=True)
    p = docx_actions.add_parser("apply")
    p.add_argument("source")
    p.add_argument("--extracted", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--out", required=True)

    p = sub.add_parser("assemble", help="从 case/work/change_records 装配并校验 result.json")
    p.add_argument("case")
    p.add_argument("--work", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--changes")
    p.add_argument("--status", choices=["success", "partial", "failed"])

    p = sub.add_parser("validate", help="按原始 case.json 校验 result.json")
    p.add_argument("result")
    p.add_argument("--contract", required=True)
    p.add_argument("--output-dir")

    p = sub.add_parser("verify")
    p.add_argument("refs_in")
    p.add_argument("out", nargs="?")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="不联网，全部标 unverified")
    mode.add_argument("--crossref", action="store_true", help="真实请求 Crossref，失败降级 unverified")
    p.add_argument("--out", dest="out_option")
    p.add_argument("--timeout", type=float, default=3.0)

    args = ap.parse_args(argv)

    if args.cmd == "renumber":
        work = _read_json(args.work_in)
        new_work, mapping, check = renumber_work(work)
        _write_json(args.out, new_work)
        numbering = new_work.get("numbering", {})
        unknown = numbering.get("unknown_keys", [])
        duplicate_keys = numbering.get("duplicate_canonical_keys", [])
        canonical_errors = numbering.get("canonical_errors", [])
        literal_key_conflicts = numbering.get("literal_key_conflicts", [])
        literal = numbering.get("literal_markers", [])
        if duplicate_keys:
            print("WARNING: 文献库存在重复 key/canonical key，已阻止机械检查通过: "
                  + ", ".join(d["key"] for d in duplicate_keys), file=sys.stderr)
        if literal_key_conflicts:
            print("WARNING: 同一旧序号映射到多个条目，相关字面号未自动更新: "
                  + ", ".join(str(n) for n in literal_key_conflicts), file=sys.stderr)
        if canonical_errors:
            print("WARNING: canonical_key 存在环或无效链，已逐条保留并阻止机械检查通过",
                  file=sys.stderr)
        if unknown:
            print("WARNING: 正文引用了文献库中不存在的键（未占号，保留占位待人工处理）: "
                  + ", ".join(unknown), file=sys.stderr)
        if literal:
            pending = [m for m in literal if m.get("status") not in ("applied", "acknowledged")]
            if pending:
                markers = list(dict.fromkeys(m["marker"] for m in pending))
                print("WARNING: 字面 [n] 缺少完整 old→new 映射，已保留原样，必须人工复核: "
                      + ", ".join(markers), file=sys.stderr)
            applied = [m for m in literal if m.get("status") == "applied"]
            if applied:
                print("INFO: 已按 literal_marker_map 更新字面交叉引用: "
                      + ", ".join(f"{m['marker']}→{m['replacement']}" for m in applied), file=sys.stderr)
        print(json.dumps({
            "mapping": mapping,
            "aliases": numbering.get("aliases", {}),
            "literal_marker_map": numbering.get("literal_marker_map", {}),
            "check": check,
            "unknown_keys": unknown,
            "literal_markers": literal,
        }, ensure_ascii=False, indent=2))

    elif args.cmd == "dedupe":
        entries = _read_json(args.refs_in)
        if isinstance(entries, dict):
            entries = entries.get("references", entries.get("entries", []))
        if not isinstance(entries, list):
            raise ValueError("dedupe 输入必须是条目数组，或含 references/entries 数组的对象")
        result = dedupe(entries)
        _write_json(args.out, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))

    elif args.cmd == "parse":
        parsed = _parse_source(args.input, args.src)
        parsed["source"] = {"path": args.input, "type": args.src}
        _write_json(args.out, parsed)
        print(json.dumps({"entry_count": len(parsed["references"]),
                          "warnings": parsed["warnings"], "degraded": parsed["degraded"]},
                         ensure_ascii=False, indent=2))

    elif args.cmd == "convert":
        parsed = _parse_source(args.input, args.src)
        entries = parsed["references"]
        for warning in parsed["warnings"]:
            print("WARNING: " + json.dumps(warning, ensure_ascii=False), file=sys.stderr)
        render = {"gbt7714": render_gbt7714, "apa": render_apa,
                  "bibtex": render_bibtex, "ris": render_ris}[args.dst]
        if args.dst == "apa":
            entries = annotate_apa_year_suffixes(entries)
        sort_mode = args.sort or ("author" if args.dst == "apa" else "input")
        if sort_mode == "author":
            entries = sorted(entries, key=apa_sort_key)
        if args.dst == "apa":
            out = "\n".join(render(e) for e in entries)  # APA 7 文末表不编号
        elif args.dst == "gbt7714":
            out = "\n".join(f"{i+1}. {render(e)}" for i, e in enumerate(entries))
        else:
            out = "\n\n".join(render(e) for e in entries)
        if args.out:
            _write_text(args.out, out)
        else:
            print(out)

    elif args.cmd == "check":
        work = _read_json(args.work_in)
        against = _read_text(args.against) if args.against else None
        against_format = args.against_format
        if args.against and against_format is None:
            suffix = os.path.splitext(args.against)[1].lower()
            against_format = {".bib": "bibtex", ".ris": "ris"}.get(suffix)
        print(json.dumps(check_numbering(work, against=against, against_format=against_format),
                         ensure_ascii=False, indent=2))

    elif args.cmd == "render":
        work = _read_json(args.work_in)
        out, references = render_work_references(work, args.dst)
        if args.out:
            _write_text(args.out, out + ("\n" if out else ""))
            print(json.dumps({"rendered_count": len(references), "output": args.out,
                              "style": args.dst}, ensure_ascii=False))
        else:
            print(out)

    elif args.cmd == "docx":
        from docx_tool import extract_docx, apply_docx
        if args.docx_action == "extract":
            extracted = extract_docx(args.input)
            _write_json(args.out, extracted)
            print(json.dumps({"unit_count": len(extracted["manuscript"]["units"]),
                              "citation_candidates": len(extracted["citation_candidates"]),
                              "warnings": extracted["warnings"]}, ensure_ascii=False, indent=2))
        else:
            result = apply_docx(args.source, _read_json(args.extracted),
                                _read_json(args.work), args.out)
            print(json.dumps(result, ensure_ascii=False, indent=2))

    elif args.cmd == "assemble":
        case = _read_json(args.case)
        work = _read_json(args.work)
        result = assemble_result(case, work, args.output, change_records_path=args.changes,
                                 status=args.status)
        destination = os.path.join(args.output, "result.json")
        _write_json(destination, result)
        validation = validate_result(result, case, output_dir=args.output)
        print(json.dumps({"result": destination, "validation": validation}, ensure_ascii=False, indent=2))

    elif args.cmd == "validate":
        result = _read_json(args.result)
        case = _read_json(args.contract)
        print(json.dumps(validate_result(result, case, output_dir=args.output_dir),
                         ensure_ascii=False, indent=2))

    elif args.cmd == "verify":
        entries = _read_json(args.refs_in)
        if isinstance(entries, dict):
            entries = entries.get("references", entries.get("entries", []))
        if not isinstance(entries, list):
            raise ValueError("verify 输入必须是条目数组，或含 references/entries 数组的对象")
        result = verify_entries(entries, crossref=args.crossref, timeout=args.timeout)
        destination = args.out_option or args.out
        if destination:
            _write_json(destination, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv=None):
    """CLI 入口：0=命令已执行（结果可含人工复核项），2=输入/IO 错误，1=未预期错误。"""
    try:
        _main(argv)
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
        exit_code, error = 2, exc
    except Exception as exc:  # CLI 边界给出可诊断错误；库函数仍原样抛出编程错误。
        exit_code, error = 1, exc
    print(json.dumps({
        "status": "error", "exit_code": exit_code,
        "error_type": type(error).__name__, "message": str(error),
    }, ensure_ascii=False), file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
