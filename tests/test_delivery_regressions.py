# -*- coding: utf-8 -*-
"""v0.4.0 评委缺陷回归：编号隔离、幂等、最终渲染、作者与脏输入。"""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import citation_tool as ct


def ref(key, title="Title", **kwargs):
    base = {"entry_id": key, "key": key, "type": "article", "title": title,
            "authors": "Doe, Jane", "year": "2020", "journal": "J"}
    base.update(kwargs)
    return base


class NumberSeparationTests(unittest.TestCase):
    def test_citation_number_never_becomes_issue_in_gbt_or_apa(self):
        entry = ref("P", "The PRISMA 2020 statement", journal="BMJ", volume="",
                    issue="", pages="n71", number=4, cited=True)
        for rendered in (ct.render_gbt7714(entry), ct.render_apa(entry)):
            self.assertNotIn("(4)", rendered)
            self.assertIn("n71", rendered)
        with_volume = dict(entry, volume="372", number=7)
        self.assertNotIn("12(7)", ct.render_gbt7714(dict(with_volume, volume="12")))

    def test_resource_number_is_preserved_for_standard_and_report(self):
        standard = ct.render_gbt7714(ref("S", type="standard", resource_number="GB/T 1-2020"))
        report = ct.render_gbt7714(ref("R", type="techreport", resource_number="R-7", number=3))
        self.assertIn("GB/T 1-2020", standard)
        self.assertIn("R-7", report)
        self.assertNotIn("(3)", report)


class IdempotencyAndAcknowledgementTests(unittest.TestCase):
    def test_placeholder_output_is_fully_idempotent(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "B[[cite:B]] A[[cite:A]]"}]},
                "references": [ref("A"), ref("B")]}
        first, mapping, check = ct.renumber_work(work)
        second, mapping2, check2 = ct.renumber_work(first)
        self.assertEqual(mapping, {"B": 1, "A": 2})
        self.assertEqual(first, second)
        self.assertEqual(mapping, mapping2)
        self.assertEqual(check, check2)
        self.assertTrue(check2["ok"])

    def test_pure_literal_output_is_fully_idempotent(self):
        work = {"old_order": ["A", "B", "C"],
                "manuscript": {"units": [{"unit_id": "U", "text": "先[3]，再[1]，后[2]。"}]},
                "references": [ref("A"), ref("B"), ref("C")]}
        first, _, _ = ct.renumber_work(work)
        second, mapping, check = ct.renumber_work(first)
        self.assertEqual(first, second)
        self.assertEqual(mapping, {"C": 1, "A": 2, "B": 3})
        self.assertTrue(check["ok"])

    def test_acknowledged_year_is_not_citation_and_does_not_block(self):
        work = {"old_order": ["A"], "numbering": {"acknowledged_markers": [
                    {"unit_id": "U", "marker": "[2021]", "reason": "year"}]},
                "manuscript": {"units": [{"unit_id": "U", "text": "证据[1]。发表于[2021]年。"}]},
                "references": [ref("A")]}
        new, _, check = ct.renumber_work(work)
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["suspicious_markers"][0]["acknowledged"])
        self.assertEqual(check["blocking_suspicious_markers"], [])
        self.assertEqual(new["numbering"]["literal_markers"][-1]["status"], "acknowledged")
        self.assertIn("[2021]", new["manuscript"]["units"][0]["text"])

    def test_footnote_forms_are_explicitly_unsupported_not_silent(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "claim[^1] and another²"}]},
                "references": [ref("A", number=1, cited=True)]}
        result = ct.check_numbering(work)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["unsupported_citation_forms"]), 2)


class RenderedReferenceTests(unittest.TestCase):
    def _work(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "B[[cite:B]] A[[cite:A]]"}]},
                "references": [ref("A", journal="BMJ", issue="", volume=""),
                               ref("B", journal="Nature", volume="12", issue=""),
                               ref("orphan")]}
        return ct.renumber_work(work)[0]

    def test_render_uses_cited_only_and_existing_numbers(self):
        work = self._work()
        text, entries = ct.render_work_references(work, "gbt7714")
        self.assertEqual([r["key"] for r in entries], ["B", "A"])
        self.assertEqual([line.split(".", 1)[0] for line in text.splitlines()], ["1", "2"])
        self.assertNotIn("orphan", text)
        self.assertNotIn("12(2)", text)
        deliverable = copy.deepcopy(work)
        deliverable["references"] = [r for r in deliverable["references"] if r.get("cited")]
        self.assertTrue(ct.check_numbering(deliverable, against=text)["ok"])

    def test_against_detects_tampered_final_file(self):
        work = self._work()
        text, _ = ct.render_work_references(work, "gbt7714")
        result = ct.check_numbering(work, against=text.replace("1. ", "9. ", 1))
        self.assertFalse(result["ok"])
        self.assertFalse(result["rendered_reference_check"]["matches"])

    def test_render_cli_count_and_check_against(self):
        configured = os.environ.get("CITATION_TEST_TMP")
        if configured:
            self._assert_render_cli(Path(configured), "render_%s_" % os.getpid())
        else:
            with tempfile.TemporaryDirectory() as tmp:
                self._assert_render_cli(Path(tmp), "render_")

    def _assert_render_cli(self, root, prefix):
        work_path = root / (prefix + "work.json")
        refs_path = root / (prefix + "refs.md")
        work_path.write_text(json.dumps(dict(self._work(), references=[
            r for r in self._work()["references"] if r.get("cited")])), encoding="utf-8")
        script = str(Path(ct.__file__).resolve())
        proc = subprocess.run([sys.executable, "-B", script, "render", str(work_path),
                               "--to", "gbt7714", "--out", str(refs_path)],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["rendered_count"], 2)
        checked = subprocess.run([sys.executable, "-B", script, "check", str(work_path),
                                  "--against", str(refs_path)], capture_output=True,
                                 text=True, encoding="utf-8")
        self.assertTrue(json.loads(checked.stdout)["ok"])


class AuthorAndApaTests(unittest.TestCase):
    def test_cjk_separators_and_full_names(self):
        for value in ("张三、李四", "张三 李四", "张三，李四", "张三; 李四"):
            with self.subTest(value=value):
                self.assertEqual(len(ct.split_authors(value)), 2)
        entry = ref("Z", authors="张三 and 李四", year="2021")
        self.assertEqual(ct.render_intext_apa(entry), "张三 & 李四, 2021")

    def test_hyphenated_given_names_keep_every_initial(self):
        entry = ref("H", authors="Devlin, Jacob and Chang, Ming-Wei and Lee, Kenton")
        self.assertIn("Chang M W", ct.render_gbt7714(entry))
        self.assertIn("Chang, M.-W.", ct.render_apa(entry))
        unicode_hyphen = ref("U", authors="Chang, Hyun‐Dong")
        self.assertIn("Chang, H.-D.", ct.render_apa(unicode_hyphen))

    def test_apa_sentence_case_preserves_acronyms_and_explicit_proper_nouns(self):
        entry = ref("B", "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding")
        self.assertIn("BERT: Pre-training of deep bidirectional transformers for language understanding.",
                      ct.render_apa(entry))
        protected = ref("P", "A Study of AlphaFold and Chinese Cohorts", proper_nouns=["AlphaFold"])
        self.assertIn("A study of AlphaFold and Chinese cohorts.", ct.render_apa(protected))

    def test_space_after_sentence_period_before_intext_citation(self):
        work = {"style": "apa7", "manuscript": {"units": [{"unit_id": "U", "text":
                    "A sentence.[[cite:A]]"}]}, "references": [ref("A")]}
        new, _, _ = ct.renumber_work(work)
        self.assertIn("A sentence. (Doe, 2020)", new["manuscript"]["units"][0]["text"])


class ParsingAndCandidateTests(unittest.TestCase):
    def _work(self):
        return {"old_order": ["A", "B", "C"],
                "manuscript": {"units": [{"unit_id": "U1", "text": "A[[cite:A]] B[[cite:B]] C[[cite:C]]"}]},
                "references": [ref("A"), ref("B"), ref("C")]}

    def test_bibtex_macro_resolution_and_malformed_entry_report(self):
        raw = ('@string{nat="Nature"}\n'
               '@article{ok,author={LeCun, Yann},title={Deep learning},journal=nat,year={2015}}\n'
               '@article{bad,author={Smith, John\ntitle={Broken,journal={J},year={2019}}')
        report = ct.parse_bibtex(raw, with_report=True)
        self.assertEqual(report["references"][0]["journal"], "Nature")
        self.assertTrue(report["degraded"])
        self.assertTrue(any(w["type"] == "malformed_or_empty_bibtex_entry" for w in report["warnings"]))
        bad = next(e for e in report["references"] if e["key"] == "bad")
        self.assertIn("bibtex", bad["raw"])

    def test_single_space_ris_and_empty_input_warning(self):
        report = ct.parse_ris("TY - JOUR\nID - R1\nAU - Doe, Jane\nTI - A title\nJO - J\nPY - 2020\nER - \n",
                              with_report=True)
        self.assertEqual(report["references"][0]["title"], "A title")
        self.assertFalse(report["degraded"])
        empty = ct.parse_ris("not ris", with_report=True)
        self.assertTrue(empty["degraded"])
        self.assertEqual(empty["warnings"][0]["type"], "no_ris_entries_parsed")

    def test_correction_with_new_year_and_short_author_list_is_still_explained(self):
        original = ref("O", "Global Prevalence of Myopia", authors="Holden, Brien A. and Fricke, Tim",
                       year="2016", journal="Ophthalmology", volume="123", issue="5",
                       pages="1036-1042", doi="10.1/a")
        correction = ref("C", "Correction: Global Prevalence of Myopia", authors="Holden, Brien A.",
                         year="2017", journal="Ophthalmology", volume="123", issue="5",
                         pages="1036-1042", doi="10.1/b")
        result = ct.dedupe([original, correction])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "correction_or_retraction_independent")

    def test_translation_and_doi_typo_are_review_candidates_not_merges(self):
        zh = ref("Z", "大数据研究", authors="李国杰 and 程学旗", year="2012",
                 journal="中国科学院院刊", volume="27", issue="6", pages="647-657")
        en = ref("E", "Big data research", authors="李国杰 and 程学旗", year="2012",
                 journal="Bulletin of Chinese Academy of Sciences", volume="27", issue="6", pages="647-657")
        result = ct.dedupe([zh, en])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "zh_en_translation_candidate")
        a = ref("A", "Deep learning", authors="LeCun, Yann", year="2015", journal="Nature",
                volume="521", issue="7553", pages="436-444", doi="10.1038/nature14539")
        b = dict(a, entry_id="B", key="B", doi="10.1038/nature14540")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "doi_typo_suspected")


    def test_nested_old_order_is_preserved_for_numeric_and_apa_reruns(self):
        for style in ("gbt7714-numeric", "apa7"):
            with self.subTest(style=style):
                work = self._work()
                work.pop("old_order")
                work["numbering"] = {"old_order": ["A", "B", "C"]}
                work["style"] = style
                first = ct.renumber_work(work)[0]
                second = ct.renumber_work(first)[0]
                self.assertEqual(first, second)

    def test_docx_compatible_literal_separators_are_renumbered(self):
        work = {"old_order": ["A", "B", "C"],
                "manuscript": {"units": [{"unit_id": "U", "text": "B[2] A[1] C[3] 联合[1, 3] 区间[1—3] 中文[2，3]"}]},
                "references": [ref("A"), ref("B"), ref("C")]}
        new, _, check = ct.renumber_work(work)
        text = new["manuscript"]["units"][0]["text"]
        self.assertIn("联合[2,3]", text)
        self.assertIn("区间[1-3]", text)
        self.assertIn("中文[1,3]", text)
        self.assertTrue(check["ok"], check)

    def test_apa_requires_every_reference_to_appear_in_text(self):
        work = self._work()
        work["style"] = "apa7"
        work["manuscript"]["units"] = [{"unit_id": "U", "text": "x[[cite:A]]"}]
        work["references"] = [ref("A")]
        work = ct.renumber_work(work)[0]
        references, _ = ct.render_work_references(work, "apa")
        self.assertTrue(ct.check_numbering(work, against=references)["ok"])
        work["manuscript"]["units"][0]["text"] = "正文引用已完全删除"
        result = ct.check_numbering(work, against=references)
        self.assertFalse(result["ok"])
        self.assertEqual(result["apa_missing_in_text"], ["A"])

    def test_acknowledged_in_range_marker_does_not_count_as_coverage(self):
        work = {"numbering": {"acknowledged_markers": [
                    {"unit_id": "U", "marker": "[1]", "reason": "label"}]},
                "manuscript": {"units": [{"unit_id": "U", "text": "只有非引用标记[1]。"}]},
                "references": [dict(ref("A"), cited=True, number=1)]}
        result = ct.check_numbering(work)
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing_in_text"], [1])

    def test_render_rejects_non_integer_duplicate_or_gapped_numbers(self):
        for numbers in (("10", "2"), (1, 1), (1, 3), (0, 2)):
            with self.subTest(numbers=numbers):
                work = {"manuscript": {"units": []}, "references": [
                    dict(ref("A"), cited=True, number=numbers[0]),
                    dict(ref("B"), cited=True, number=numbers[1])]}
                with self.assertRaises(ValueError):
                    ct.render_work_references(work, "gbt7714")

    def test_check_against_supports_bibtex_and_ris(self):
        work = ct.renumber_work(self._work())[0]
        for dst in ("bibtex", "ris"):
            with self.subTest(dst=dst):
                text, _ = ct.render_work_references(work, dst)
                result = ct.check_numbering(work, against=text, against_format=dst)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["rendered_reference_check"]["rendered_count"], 3)


class ResultContractTests(unittest.TestCase):
    def test_assemble_preserves_contract_and_validate_detects_tampering(self):
        configured = os.environ.get("CITATION_TEST_TMP")
        if configured:
            self._assert_result_contract(Path(configured))
        else:
            with tempfile.TemporaryDirectory() as tmp:
                self._assert_result_contract(Path(tmp))

    def _assert_result_contract(self, root):
        case = {"case_id": "C", "output_contract": {
            "manuscript_path": "/input/manuscript.md", "target_style": "GB/T",
            "require_change_records": True}}
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "x[[cite:A]]"}]},
                "references": [ref("A")]}
        work = ct.renumber_work(work)[0]
        references, _ = ct.render_work_references(work, "gbt7714")
        (root / "references_final.md").write_text(references, encoding="utf-8")
        changes = root / "change_records.jsonl"
        changes.write_text(json.dumps({"target": "U", "action": "renumber"}) + "\n", encoding="utf-8")
        result = ct.assemble_result(case, work, str(root), str(changes))
        self.assertEqual(result["target_style"], "GB/T")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["reference_list_count_actual"], 1)
        self.assertTrue(ct.validate_result(result, case, str(root))["ok"])
        del result["target_style"]
        report = ct.validate_result(result, case, str(root))
        self.assertFalse(report["ok"])
        self.assertIn("target_style", report["missing_fields"])

    def test_assemble_missing_artifacts_or_changes_cannot_report_success(self):
        configured = os.environ.get("CITATION_TEST_TMP")
        if configured:
            self._assert_incomplete_result(Path(configured))
        else:
            with tempfile.TemporaryDirectory() as tmp:
                self._assert_incomplete_result(Path(tmp))

    def _assert_incomplete_result(self, root):
        for name in ("references_final.md", "references_final.txt", "references_final.bib", "references_final.ris"):
            path = root / name
            if path.exists():
                path.unlink()
        case = {"case_id": "C", "output_contract": {"require_change_records": True}}
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "x[[cite:A]]"}]},
                "references": [ref("A")]}
        work = ct.renumber_work(work)[0]
        result = ct.assemble_result(case, work, str(root), status="success")
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["citation_check"]["ok"])
        self.assertEqual(result["reference_list_count_actual"], 0)
        self.assertFalse(result["contract_validation"]["ok"])
        result["status"] = "success"
        report = ct.validate_result(result, case, str(root))
        self.assertFalse(report["ok"])
        self.assertIn("status_success_with_failed_citation_check", report["contract_mismatch"])


    def test_cnki_and_endnote_are_canonical_and_report_gaps(self):
        cnki = ("题名\t作者\t刊名\t年\t卷\t期\t页码\tDOI\n"
                "研究\t张三;李四\t中华眼科杂志\t2021\t57\t3\t\t\n"
                "研究\t张三;李四\t中华眼科杂志\t2021\t57\t3\t\t\n")
        report = ct.parse_cnki(cnki, with_report=True)
        self.assertEqual(len(report["references"]), 1)
        self.assertEqual(len(ct.split_authors(report["references"][0]["authors"])), 2)
        self.assertEqual({w["type"] for w in report["warnings"]},
                         {"cnki_missing_pages", "cnki_duplicate_row"})
        enw = "%0 Journal Article\n%T Deep learning\n%A LeCun, Yann\n%A Bengio, Yoshua\n%D 2015\n"
        report = ct.parse_endnote(enw, with_report=True)
        self.assertEqual(len(ct.split_authors(report["references"][0]["authors"])), 2)
        self.assertEqual(report["warnings"][0]["type"], "endnote_no_doi")


if __name__ == "__main__":
    unittest.main()
