# -*- coding: utf-8 -*-
"""v0.4.0 对抗性回归测试；所有文献与结果均为合成测试夹具。"""

import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib import error as urlerror

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import citation_tool as ct


def ref(key, title="Title", **kwargs):
    base = {"entry_id": key, "key": key, "type": "article", "title": title,
            "authors": "Doe, Jane", "year": "2020", "journal": "J"}
    base.update(kwargs)
    return base


class TitleDiscriminatorTests(unittest.TestCase):
    def test_part_type_model_and_trailing_letter_conflicts(self):
        pairs = [
            ("Deep learning for cancer: Part 1", "Deep learning for cancer: Part 2"),
            ("Type 1 diabetes cohort", "Type 2 diabetes cohort"),
            ("Model A for prediction", "Model B for prediction"),
            ("A study of X in Y", "A study of X in Z"),
        ]
        for left, right in pairs:
            with self.subTest(left=left):
                self.assertLessEqual(ct.title_similarity(left, right), 0.5)

    def test_chinese_discriminators_and_single_character_titles(self):
        self.assertLessEqual(ct.title_similarity("机制研究 第1部分", "机制研究 第2部分"), 0.5)
        self.assertLessEqual(ct.title_similarity("研究1", "研究2"), 0.5)
        self.assertEqual(ct.title_similarity("A", "B"), 0.0)

    def test_identical_discriminator_allows_metadata_variants(self):
        self.assertEqual(ct.title_similarity("Deep learning for cancer: Part 1",
                                             "Deep learning for cancer part 1"), 1.0)


class ConstrainedDedupeTests(unittest.TestCase):
    def test_four_discriminator_pairs_never_merge(self):
        entries = [
            ref("PART1", "Deep learning for cancer: Part 1"),
            ref("PART2", "Deep learning for cancer: Part 2"),
            ref("MODELA", "Model A for prediction"),
            ref("MODELB", "Model B for prediction"),
            ref("TYPE1", "Type 1 diabetes cohort"),
            ref("TYPE2", "Type 2 diabetes cohort"),
            ref("STUDYX", "A study of X in Y"),
            ref("STUDYZ", "A study of X in Z"),
        ]
        result = ct.dedupe(entries)
        self.assertEqual(result["groups"], [])

    def test_strong_components_cannot_be_bridged_over_doi_conflicts(self):
        entries = [
            ref("STUDYX", "A study of X in Y", doi=""),
            ref("STUDYZ", "A study of X in Z", doi=""),
            ref("PRE", "A study of X in Y", type="preprint", journal="",
                arxiv="2001.00001v1", doi="10.1/a"),
            ref("PUB", "A study of X in Y", year="2021", arxiv="2001.00001v2", doi="10.1/b"),
            ref("DOIA", "Preprint metadata variant", authors="Roe, Rick", doi="10.1/a"),
            ref("DOIB", "Published metadata variant", authors="Roe, Rick", doi="10.1/b"),
            ref("OTHER", "Another export", authors="Roe, Rick", doi="10.1/b"),
        ]
        result = ct.dedupe(entries)
        groups = [set(group["members"]) for group in result["groups"]]
        self.assertIn({"PRE", "DOIA"}, groups)
        self.assertIn({"PUB", "DOIB", "OTHER"}, groups)
        self.assertFalse(any("STUDYX" in group or "STUDYZ" in group for group in groups))
        self.assertFalse(any({"PRE", "PUB"}.issubset(group) for group in groups))
        for record in result["kept_separate"]:
            pair = set(record["pair"])
            self.assertFalse(any(pair.issubset(group) for group in groups))

    def test_different_arxiv_ids_block_weak_title_merge(self):
        entries = [
            ref("A", "Same work", type="preprint", journal="", arxiv="2001.00001v1", doi=""),
            ref("B", "Same work", type="preprint", journal="", arxiv="2001.00002v1", doi=""),
        ]
        result = ct.dedupe(entries)
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "arxiv_conflict")

    def test_duplicate_entry_ids_are_rejected_before_grouping(self):
        entries = [ref("X", "Same work", doi="10.1/a"),
                   ref("X", "Same work", doi="10.1/b"),
                   ref("Y", "Same work", doi="10.1/a")]
        with self.assertRaisesRegex(ValueError, "X"):
            ct.dedupe(entries)

    def test_doi_sentence_punctuation_and_prefix_merge(self):
        variants = ["10.1039/D2TA00001A.", "https://doi.org/10.1039/d2ta00001a",
                    "DOI: 10.1039/d2ta00001a；"]
        entries = [ref(f"R{i}", "Same work", doi=value) for i, value in enumerate(variants)]
        result = ct.dedupe(entries)
        self.assertEqual(result["groups"][0]["members"], ["R0", "R1", "R2"])
        self.assertEqual(ct.normalize_doi("10.1000/foo(bar)"), "10.1000/foo(bar)")
        self.assertEqual(ct.normalize_doi("10.1000/foo)."), "10.1000/foo")

    def test_unrelated_same_author_year_pairs_do_not_flood_near_miss(self):
        result = ct.dedupe([ref("A", " entirely unrelated alpha "),
                            ref("B", "completely different omega")])
        self.assertEqual(result["near_miss"], [])


class LiteralAndCanonicalTests(unittest.TestCase):
    def test_pure_literal_old_order_assigns_all_five_references(self):
        keys = ["A", "B", "C", "D", "E"]
        work = {
            "old_order": keys,
            "manuscript": {"units": [{"unit_id": "U", "text": "[1] [2] [3-4] [5] [1,3]"}]},
            "references": [ref(key) for key in keys],
        }
        new, mapping, check = ct.renumber_work(work)
        self.assertEqual(mapping, {key: i + 1 for i, key in enumerate(keys)})
        self.assertEqual(check["ref_count"], 5)
        self.assertTrue(check["ok"], check)
        self.assertTrue(all(m["status"] == "applied"
                            for m in new["numbering"]["literal_markers"]))

    def test_pure_literal_reordering_uses_first_appearance(self):
        work = {
            "old_order": ["A", "B", "C", "D"],
            "manuscript": {"units": [{"unit_id": "U", "text": "先[3]，再[1]，后[2,4]。"}]},
            "references": [ref(key) for key in ["A", "B", "C", "D"]],
        }
        new, mapping, check = ct.renumber_work(work)
        self.assertEqual(mapping, {"C": 1, "A": 2, "B": 3, "D": 4})
        self.assertEqual(new["manuscript"]["units"][0]["text"], "先[1]，再[2]，后[3,4]。")
        self.assertTrue(check["ok"], check)

    def test_mixed_placeholder_and_literal_share_first_appearance_order(self):
        work = {
            "old_order": ["P", "W"],
            "manuscript": {"units": [{"unit_id": "U", "text":
                                      "W[[cite:W]]；旧见[1]；P[[cite:P]]"}]},
            "references": [ref("W"), ref("P")],
        }
        new, mapping, check = ct.renumber_work(work)
        self.assertEqual(mapping, {"W": 1, "P": 2})
        self.assertEqual(new["manuscript"]["units"][0]["text"], "W[1]；旧见[2]；P[2]")
        self.assertTrue(check["ok"], check)

    def test_conflicting_old_number_mapping_is_not_guessed(self):
        work = {
            "old_order": ["A"],
            "manuscript": {"units": [{"unit_id": "U", "text": "旧[1] [[cite:B]]"}]},
            "references": [ref("A"), ref("B", old_number=1)],
        }
        new, _, check = ct.renumber_work(work)
        self.assertEqual(new["numbering"]["literal_key_conflicts"], [1])
        self.assertIn("旧[1]", new["manuscript"]["units"][0]["text"])
        self.assertFalse(check["ok"])

    def test_conflicting_old_number_is_never_rewritten(self):
        work = {
            "old_order": ["A"],
            "manuscript": {"units": [{"unit_id": "U", "text": "[[cite:X]]; [[cite:B]]; old[1]"}]},
            "references": [ref("A"), ref("B", old_number=1), ref("X")],
        }
        new, _, check = ct.renumber_work(work)
        self.assertTrue(new["manuscript"]["units"][0]["text"].endswith("old[1]"))
        self.assertNotIn("1", new["numbering"]["literal_marker_map"])
        self.assertEqual(new["numbering"]["literal_markers"][0]["status"], "needs_review")
        self.assertFalse(check["ok"])

    def test_generic_number_is_not_treated_as_old_citation_number(self):
        work = {
            "manuscript": {"units": [{"unit_id": "U", "text": "old[2], then[1]"}]},
            "references": [ref("A", "Work A", number="2"), ref("B", "Work B", number="1")],
        }
        new, _, check = ct.renumber_work(work)
        self.assertEqual(new["manuscript"]["units"][0]["text"], "old[2], then[1]")
        self.assertEqual(new["numbering"]["literal_marker_map"], {})
        self.assertFalse(check["ok"])

    def test_multilevel_aliases_resolve_to_one_root(self):
        work = {
            "manuscript": {"units": [{"unit_id": "U", "text": "[[cite:A]] [[cite:B]] [[cite:C]]"}]},
            "references": [ref("A", "Alias A", canonical_key="B"),
                           ref("B", "Alias B", canonical_key="C"),
                           ref("C", "Canonical C")],
        }
        new, mapping, check = ct.renumber_work(work)
        self.assertEqual(mapping, {"C": 1})
        self.assertEqual(new["numbering"]["aliases"], {"A": 1, "B": 1})
        self.assertEqual(len(new["references"]), 1)
        self.assertEqual(new["references"][0]["title"], "Canonical C")
        self.assertTrue(check["ok"], check)

    def test_canonical_cycle_is_preserved_separately_and_blocks_ok(self):
        work = {
            "manuscript": {"units": [{"unit_id": "U", "text": "[[cite:A]] [[cite:B]] [[cite:X]]"}]},
            "references": [ref("A", canonical_key="B"), ref("B", canonical_key="A"),
                           ref("X", canonical_key="A")],
        }
        new, _, check = ct.renumber_work(work)
        self.assertEqual(len(new["references"]), 3)
        self.assertTrue(new["numbering"]["canonical_errors"])
        self.assertFalse(check["ok"])

    def test_canonical_metadata_wins_over_alias_and_alias_not_duplicated(self):
        primary = ref("R1", "Complete canonical title", journal="Full Journal", volume="8")
        alias = ref("R5", "Alias short", canonical_key="R1", journal="", volume="")
        work = {"manuscript": {"units": [{"unit_id": "U", "text":
                                          "A[[cite:R1]] B[[cite:R5]]"}]},
                "references": [primary, alias]}
        new, _, check = ct.renumber_work(work)
        self.assertEqual(len(new["references"]), 1)
        self.assertEqual(new["references"][0]["title"], "Complete canonical title")
        self.assertEqual(new["references"][0]["journal"], "Full Journal")
        self.assertEqual(new["numbering"]["aliases"], {"R5": 1})
        self.assertTrue(check["ok"], check)

    def test_duplicate_canonical_key_blocks_green_check(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "x[[cite:D1]]"}]},
                "references": [ref("D1", "First different work", doi="10.1/a"),
                               ref("D1", "Second different work", doi="10.1/b")]}
        new, _, check = ct.renumber_work(work)
        self.assertFalse(check["ok"])
        self.assertEqual(new["numbering"]["duplicate_canonical_keys"][0]["key"], "D1")


class RenderingAndRisTests(unittest.TestCase):
    def test_gbt_covers_reported_cold_types(self):
        expected = {
            "incollection": "[A]//", "standard": "[S]", "patent": "[P]",
            "dataset": "[DB/OL]", "software": "[CP/OL]", "newspaper": "[N]",
            "manual": "[M]", "booklet": "[M]",
        }
        for typ, label in expected.items():
            with self.subTest(typ=typ):
                output = ct.render_gbt7714(ref("X", "A work", type=typ, resource_number="NO-1"))
                self.assertIn(label, output)
                self.assertNotIn("[Z]", output)

    def test_ris_editors_multiple_sn_and_report_number_are_routed(self):
        text = """TY  - CHAP
ID  - C1
AU  - Author, Alice
A2  - Editor, Edward
TI  - Chapter
SN  - 978-0-00-000000-0
ER  -
TY  - JOUR
ID  - D1
AU  - Doe, Jane
TI  - Article
SN  - 1111-2222
SN  - 3333-4444
ER  -
TY  - RPRT
ID  - R1
AU  - Roe, Rick
TI  - Report
SN  - NHA-2022-07
ER  -
"""
        chapter, article, report = ct.parse_ris(text)
        self.assertEqual(chapter["authors"], "Author, Alice")
        self.assertEqual(chapter["editors"], "Editor, Edward")
        self.assertEqual(article["issn"], "1111-2222")
        self.assertEqual(article["unmapped_sn"], ["3333-4444"])
        self.assertEqual(report["isbn"], "")
        self.assertEqual(report["resource_number"], "NHA-2022-07")

    def test_apa_doi_has_sentence_dot(self):
        output = ct.render_apa(ref("A", volume="2", pages="45-56", doi="10.1000/a"))
        self.assertIn("45-56. https://doi.org/10.1000/a", output)

    def test_apa_same_author_year_suffix_and_word_spacing(self):
        work = {"style": "apa7", "manuscript": {"units": [{"unit_id": "U", "text":
                                                           "control[[cite:A,B]]"}]},
                "references": [ref("A", "Alpha", authors="Smith, Ann; Lee, Bo", year="2023"),
                               ref("B", "Beta", authors="Smith, Ann; Lee, Bo", year="2023")]}
        new, _, check = ct.renumber_work(work)
        text = new["manuscript"]["units"][0]["text"]
        self.assertIn("control (Smith & Lee, 2023a; Smith & Lee, 2023b)", text)
        rendered = {r["key"]: ct.render_apa(r) for r in new["references"]}
        self.assertIn("(2023a)", rendered["A"])
        self.assertIn("(2023b)", rendered["B"])
        self.assertTrue(check["ok"], check)
        self.assertFalse(check["numeric_checks_applicable"])
        self.assertIsNone(check["continuous"])


class VerificationSemanticsTests(unittest.TestCase):
    def test_crossref_404_is_scoped_but_429_is_unverified(self):
        def http_404(doi, timeout):
            raise urlerror.HTTPError("https://api.crossref.org", 404, "Not Found", {}, None)

        def http_429(doi, timeout):
            raise urlerror.HTTPError("https://api.crossref.org", 429, "Rate Limited", {}, None)

        missing = ct.verify_entries([ref("X", doi="10.1/missing")], crossref=True,
                                    fetcher=http_404)["references"][0]
        limited = ct.verify_entries([ref("X", doi="10.1/missing")], crossref=True,
                                    fetcher=http_429)["references"][0]
        self.assertEqual(missing["status"], "fabricated_or_unverifiable")
        self.assertEqual(limited["status"], "unverified")

    def test_doi_match_with_truncated_title_is_ambiguous_not_fabricated(self):
        full_title = "A Programmable Dual-RNA Guided DNA Endonuclease in Adaptive Bacterial Immunity"
        local = ref("T", "A Programmable Dual-RNA Guided DNA Endonuclease", doi="10.1/real")

        def match(doi, timeout):
            return {"DOI": doi, "title": [full_title]}

        result = ct.verify_entries([local], crossref=True, fetcher=match)
        entry = result["references"][0]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(result["verification_report"]["ambiguous"], 1)
        self.assertEqual(result["verification_report"]["metadata_mismatch"][0]["field"], "title")

    def test_short_prefix_title_is_also_ambiguous(self):
        result = ct.verify_entries(
            [ref("S", "CRISPR", doi="10.1/s")], crossref=True,
            fetcher=lambda doi, timeout: {"DOI": doi,
                                          "title": ["CRISPR genome editing in human cells"]})
        self.assertEqual(result["references"][0]["status"], "ambiguous")

    def test_doi_pointing_to_unrelated_work_remains_fabricated(self):
        def mismatch(doi, timeout):
            return {"DOI": doi, "title": ["Actual unrelated publication"]}

        result = ct.verify_entries([ref("M", "Completely different title", doi="10.1/m")],
                                   crossref=True, fetcher=mismatch)
        self.assertEqual(result["references"][0]["status"], "fabricated_or_unverifiable")


class CheckGateTests(unittest.TestCase):
    def test_tampered_mapping_and_zero_marker_fail(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "A[[cite:A]]"}]},
                "references": [ref("A")]}
        new, _, check = ct.renumber_work(work)
        self.assertTrue(check["ok"])
        tampered = copy.deepcopy(new)
        tampered["numbering"]["mapping"]["A"] = 99
        result = ct.check_numbering(tampered)
        self.assertFalse(result["ok"])
        self.assertIn("mapping_does_not_match_reference_numbers", result["numbering_errors"])

        zero = copy.deepcopy(new)
        zero["manuscript"]["units"][0]["text"] += " [0]"
        result = ct.check_numbering(zero)
        self.assertFalse(result["ok"])
        self.assertEqual(result["suspicious_markers"][0]["numbers"], [0])

    def test_standalone_check_detects_duplicate_keys(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "[1,2]"}]},
                "references": [ref("D", "First", doi="10.1/a", number=1, cited=True),
                               ref("D", "Second", doi="10.1/b", number=2, cited=True)]}
        result = ct.check_numbering(work)
        self.assertFalse(result["ok"])
        self.assertEqual(result["duplicate_canonical_keys"][0]["key"], "D")

    def test_empty_numeric_work_does_not_pass_vacuously(self):
        result = ct.check_numbering({"manuscript": {"units": []}, "references": []})
        self.assertIsNone(result["continuous"])
        self.assertFalse(result["ok"])


class CliPipelineTest(unittest.TestCase):
    @contextlib.contextmanager
    def cli_workspace(self):
        configured = os.environ.get("CITATION_TEST_TMP")
        if configured:
            yield Path(configured)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                yield Path(tmp)

    def test_constructed_cli_chain_and_gb18030_input(self):
        with self.cli_workspace() as root:
            script = Path(ct.__file__).resolve()
            bib = "@article{a,author={Doe, Jane},title={Title},year={2020},doi={10.1000/a.}}\n"
            (root / "refs.bib").write_bytes(bib.encode("gb18030"))
            work = {"old_order": ["a"], "manuscript": {"units": [{"unit_id": "U", "text": "正文[1]"}]},
                    "references": [ref("a", doi="10.1000/a.")]}
            (root / "work.json").write_text(json.dumps(work), encoding="utf-8")
            (root / "refs.json").write_text(json.dumps(work["references"]), encoding="utf-8")
            commands = [
                ["dedupe", "refs.json", "dedupe.json"],
                ["renumber", "work.json", "out.json"],
                ["check", "out.json"],
                ["convert", "refs.bib", "--from", "bibtex", "--to", "gbt7714", "--out", "refs.txt"],
                ["verify", "refs.json", "--offline", "--out", "verify.json"],
            ]
            for args in commands:
                proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(script)] + args,
                                      cwd=str(root), capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(proc.returncode, 0, (args, proc.stderr))
            checked = json.loads(subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(script), "check", "out.json"],
                cwd=str(root), capture_output=True, text=True, encoding="utf-8").stdout)
            self.assertTrue(checked["ok"], checked)
            self.assertIn("DOI:10.1000/a.", (root / "refs.txt").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((root / "verify.json").read_text(encoding="utf-8"))[
                                 "references"][0]["status"], "unverified")


if __name__ == "__main__":
    unittest.main(verbosity=2)
