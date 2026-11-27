# -*- coding: utf-8 -*-
"""citation_tool 回归测试；仅使用 Python 标准库。"""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# 允许从 Skill 根目录直接运行：python -B tests/test_citation_tool.py
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import citation_tool as ct


class NonClosingStringIO(io.StringIO):
    def close(self):
        self.flush()


def ref(key, title="Title", **kwargs):
    base = {"entry_id": key, "key": key, "type": "article", "title": title,
            "authors": "Doe, Jane", "year": "2020", "journal": "J"}
    base.update(kwargs)
    return base


class RISRegressionTests(unittest.TestCase):
    def test_journal_sn_is_only_issn_and_does_not_merge_journal(self):
        text = """TY  - JOUR
ID  - R1
AU  - Doe, Jane
TI  - First article
JO  - Nature
PY  - 2020
VL  - 580
IS  - 1
SP  - 1
SN  - 0028-0836
DO  - 10.1000/one
ER  - 
TY  - JOUR
ID  - R2
AU  - Roe, Rick
TI  - Different article
JO  - Nature
PY  - 2020
VL  - 580
IS  - 1
SP  - 20
SN  - 0028-0836
DO  - 10.1000/two
ER  -
"""
        entries = ct.parse_ris(text)
        self.assertEqual(entries[0]["issn"], "0028-0836")
        self.assertEqual(entries[0]["isbn"], "")
        self.assertEqual(entries[1]["issn"], "0028-0836")
        self.assertEqual(entries[1]["isbn"], "")
        self.assertEqual(ct.dedupe(entries)["groups"], [])

    def test_book_sn_is_only_isbn(self):
        entry = ct.parse_ris("TY  - BOOK\nID - B1\nTI  - A book\nSN  - 978-0-00-000000-0\nER  -\n")[0]
        self.assertEqual(entry["isbn"], "978-0-00-000000-0")
        self.assertEqual(entry["issn"], "")


class BibTeXRegressionTests(unittest.TestCase):
    def test_double_quoted_single_line_and_multiline_values(self):
        text = r'''@article{q1, author = "Doe, Jane and Roe, Rick", title = "A quoted, title",
 journal = "J", year = "2020", pages = "1-2"}
@article{q2,
 author = "Smith, Ann",
 title = "A brace } inside quotes",
 journal = "Journal, With Comma",
 year = "2021"
}'''
        entries = ct.parse_bibtex(text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["title"], "A quoted, title")
        self.assertEqual(entries[0]["authors"], "Doe, Jane and Roe, Rick")
        self.assertEqual(len(ct.split_authors(entries[0]["authors"])), 2)
        self.assertEqual(entries[1]["title"], "A brace } inside quotes")
        self.assertEqual(entries[1]["journal"], "Journal, With Comma")

    def test_bibtex_output_uses_and_not_semicolon(self):
        e = ref("x", authors="Doe, Jane; Roe, Rick")
        output = ct.render_bibtex(e)
        self.assertIn("author = {Doe, Jane and Roe, Rick}", output)
        self.assertNotIn("Doe, Jane; Roe, Rick", output)
        self.assertEqual(ct.render_bibtex(e).count("booktitle"), 0)

    def test_latex_accents_school_and_institution_survive(self):
        text = r'''@phdthesis{t1, author={Garc{\'i}a, Ana and M{\"u}ller, Ben},
 title={A thesis}, school={MIT}, address={Cambridge}, year={2019}}
@techreport{r1, author={{World Health Organization}}, title={A report},
 institution={WHO Geneva}, year={2020}}'''
        thesis, report = ct.parse_bibtex(text)
        self.assertEqual(thesis["school"], "MIT")
        self.assertIn("García", ct.render_gbt7714(thesis))
        self.assertIn("Müller", ct.render_gbt7714(thesis))
        self.assertNotIn(r"\'", ct.render_gbt7714(thesis))
        self.assertEqual(report["institution"], "WHO Geneva")
        self.assertIn("WHO Geneva", ct.render_gbt7714(report))
        self.assertIn("PB  - MIT", ct.render_ris(thesis))
        self.assertIn("PB  - WHO Geneva", ct.render_ris(report))


class DedupeRegressionTests(unittest.TestCase):
    def test_same_locator_but_different_title_and_doi_stays_separate(self):
        a = ref("A", "Original study", volume="580", issue="1", pages="1-10",
                journal="Nature", doi="10.1000/a")
        b = ref("B", "A wholly different study", volume="580", issue="1", pages="1-10",
                journal="Nature", doi="10.1000/b")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "doi_conflict")

    def test_same_locator_but_different_venue_stays_separate(self):
        a = ref("A", "Same work", volume="10", issue="2", pages="5-9", journal="Journal A", doi="")
        b = ref("B", "Same work", volume="10", issue="2", pages="5-9", journal="Journal B", doi="")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "same_locator_different_venue")

    def test_same_locator_and_different_title_without_doi_stays_separate(self):
        a = ref("A", "Original study", volume="580", issue="1", pages="1-10", journal="Nature", doi="")
        b = ref("B", "Unrelated title", volume="580", issue="1", pages="1-10", journal="Nature", doi="")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "same_locator_but_identity_conflict")

    def test_correction_is_not_merged_into_original(self):
        a = ref("A", "Attention is all you need", volume="10", issue="1", pages="1")
        b = ref("B", "Correction to: Attention is all you need", volume="10", issue="1", pages="1")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "correction_or_retraction_independent")

    def test_merged_pair_is_never_near_miss(self):
        a = ref("A", "Same work", doi="10.1000/same")
        b = ref("B", "Metadata title variant", doi="https://doi.org/10.1000/same")
        result = ct.dedupe([a, b])
        self.assertEqual(result["groups"][0]["members"], ["A", "B"])
        self.assertNotIn(["A", "B"], [r["pair"] for r in result["near_miss"]])
        self.assertIn("same_doi", result["groups"][0]["reasons"])

    def test_preprint_and_published_version_with_same_arxiv_merge_once(self):
        pre = ref("pre", "A model", type="preprint", journal="", year="2020", arxiv="2001.00001v1", doi="")
        pub = ref("pub", "A model", type="article", year="2021", arxiv="2001.00001v2",
                  doi="10.1000/pub", volume="2", pages="1-9")
        result = ct.dedupe([pre, pub])
        self.assertEqual(result["groups"][0]["reason"], "preprint_published_version")
        self.assertEqual(result["near_miss"], [])

    def test_preprint_and_published_may_have_different_dois(self):
        pre = ref("pre", "A model", type="preprint", journal="", year="2020",
                  arxiv="2001.00001", doi="10.48550/arxiv.2001.00001")
        pub = ref("pub", "A model", type="article", year="2021", arxiv="2001.00001",
                  doi="10.1000/pub", volume="2", pages="1-9")
        result = ct.dedupe([pre, pub])
        self.assertEqual(result["groups"][0]["reason"], "preprint_published_version")
        self.assertEqual(result["near_miss"], [])

    def test_cross_year_preprint_without_strong_id_requires_review(self):
        pre = ref("pre", "A model", type="preprint", journal="", year="2020", doi="")
        pub = ref("pub", "A model", type="article", year="2021", doi="10.1000/pub")
        result = ct.dedupe([pre, pub])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["near_miss"][0]["reason"], "same_author_title_different_year")


class RenumberRegressionTests(unittest.TestCase):
    def test_mixed_known_unknown_and_aliases_share_one_numbering_source(self):
        work = {
            "manuscript": {"units": [
                {"unit_id": "U1", "text": "known/unknown[[cite:Aold,GHOST]]"},
                {"unit_id": "U2", "text": "B[[cite:B]]"},
            ]},
            "references": [ref("A", canonical_key="A", merged_from=["Aold"]), ref("B")],
        }
        new, mapping, check = ct.renumber_work(work)
        text = new["manuscript"]["units"][0]["text"]
        self.assertIn("[1]", text)
        self.assertIn("[[cite:GHOST]]", text)
        self.assertNotIn("Aold", text)
        self.assertEqual(mapping, {"A": 1, "B": 2})
        self.assertEqual(new["numbering"]["aliases"], {"Aold": 1})
        self.assertEqual([r["number"] for r in new["references"]], [1, 2])
        self.assertEqual(new["numbering"]["unknown_keys"], ["GHOST"])
        self.assertTrue(new["numbering"]["needs_manual_review"])
        self.assertFalse(new["numbering"]["check_ok"])
        self.assertTrue(check["needs_manual_review"])

    def test_cli_warns_for_unknown_key(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "x[[cite:A,GHOST]]"}]},
                "references": [ref("A")]}
        destination = NonClosingStringIO()

        def fake_open(path, mode="r", encoding=None):
            return destination if "w" in mode else io.StringIO(json.dumps(work))

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("builtins.open", side_effect=fake_open):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                ct.main(["renumber", "work.json", "out.json"])
        self.assertIn("WARNING", stderr.getvalue())
        self.assertIn("GHOST", stderr.getvalue())
        self.assertIn("[1]", json.loads(destination.getvalue())["manuscript"]["units"][0]["text"])

    def test_literal_cross_reference_uses_explicit_old_new_map(self):
        work = {
            "manuscript": {"units": [{"unit_id": "U", "text": "B[[cite:B]] A[[cite:A]] 见文献[2]"}]},
            "references": [ref("A", old_number=1), ref("B", old_number=2)],
        }
        new, _, check = ct.renumber_work(work)
        self.assertEqual(new["numbering"]["literal_marker_map"], {"1": 2, "2": 1})
        self.assertTrue(new["manuscript"]["units"][0]["text"].endswith("见文献[1]"))
        self.assertEqual(new["numbering"]["literal_markers"][0]["status"], "applied")
        self.assertFalse(check["needs_manual_review"])

    def test_literal_cross_reference_without_map_is_preserved_for_review(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "A[[cite:A]] 见文献[7]"}]},
                "references": [ref("A")]}
        new, _, check = ct.renumber_work(work)
        self.assertTrue(new["manuscript"]["units"][0]["text"].endswith("见文献[7]"))
        self.assertEqual(new["numbering"]["literal_marker_map"], {})
        self.assertTrue(check["needs_manual_review"])

    def test_invalid_explicit_old_new_target_is_not_applied(self):
        work = {"numbering": {"old_to_new": {"7": 99}},
                "manuscript": {"units": [{"unit_id": "U", "text": "A[[cite:A]] 见文献[7]"}]},
                "references": [ref("A")]}
        new, _, check = ct.renumber_work(work)
        self.assertEqual(new["numbering"]["literal_marker_map"], {})
        self.assertTrue(new["manuscript"]["units"][0]["text"].endswith("[7]"))
        self.assertTrue(check["needs_manual_review"])

    def test_apa_intext_author_year(self):
        work = {"style": "apa7", "manuscript": {"units": [
            {"unit_id": "U", "text": "claim[[cite:A,B]]"}]},
            "references": [ref("A", authors="Zhang, Bo and Zhu, Jun and Su, Hao", year="2020"),
                           ref("B", authors="World Health Organization", year="2021")]}
        new, _, _ = ct.renumber_work(work)
        text = new["manuscript"]["units"][0]["text"]
        self.assertIn("(World Health Organization, 2021; Zhang et al., 2020)", text)
        self.assertNotIn("[1]", text)
        self.assertEqual([r["key"] for r in new["references"]], ["B", "A"])


class CheckAndRenderingRegressionTests(unittest.TestCase):
    def test_year_and_sample_size_are_not_citations(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "来源[1]。发表于[2021]年，样本量为[500]。"}]},
                "references": [ref("A", number=1, cited=True)]}
        result = ct.check_numbering(work)
        self.assertTrue(result["continuous"])
        self.assertEqual(result["markers_without_entry"], [])
        self.assertEqual(result["max_marker"], 1)
        self.assertEqual({m["marker"] for m in result["suspicious_markers"]}, {"[2021]", "[500]"})

    def test_unknown_keys_and_orphans_prevent_overall_pass(self):
        work = {"manuscript": {"units": [{"unit_id": "U", "text": "x[[cite:A,GHOST]]"}]},
                "references": [ref("A"), ref("orphan")]}
        _, _, result = ct.renumber_work(work)
        self.assertTrue(result["continuous"])
        self.assertFalse(result["bidirectional_ok"])
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_manual_review"])
        self.assertEqual(result["unreferenced_entries"], ["orphan"])

    def test_corporate_author_is_not_split(self):
        e = ref("org", authors="World Health Organization", year="2020")
        self.assertEqual(ct.split_authors(e["authors"])[0]["family"], "World Health Organization")
        self.assertNotIn("Organization W H", ct.render_gbt7714(e))
        self.assertTrue(ct.render_apa(e).startswith("World Health Organization (2020)."))
        protected = ct.parse_bibtex("@book{o,author={{OpenAI}},title={Report},year={2020}}")[0]
        self.assertIn("{{OpenAI}}", ct.render_bibtex(protected))

    def test_gbt_empty_fields_and_et_al_have_clean_punctuation(self):
        e = ref("a", authors="A, One and B, Two and C, Three and D, Four",
                volume="70", issue="", pages="", journal="J")
        output = ct.render_gbt7714(e)
        self.assertNotIn("et al..", output)
        self.assertNotIn("70()", output)
        self.assertNotIn(", ,", output)
        self.assertNotIn(" .", output)
        conf = ref("c", type="inproceedings", journal="Proceedings", publisher="", place="", pages="")
        self.assertNotIn(". ,", ct.render_gbt7714(conf))
        self.assertNotIn("()", ct.render_apa(ref("x", volume="", issue="", pages="")))

    def test_apa_ampersand_thesis_and_sorting(self):
        e = ref("z", authors="Zhang, Bo and Zhu, Jun and Su, Hao")
        output = ct.render_apa(e)
        self.assertIn("Zhu, J., & Su, H.", output)
        thesis = ref("t", type="phdthesis", school="MIT", publisher="")
        apa_thesis = ct.render_apa(thesis)
        self.assertNotIn("Unpublished", apa_thesis)
        self.assertIn("Doctoral dissertation", apa_thesis)
        self.assertIn("MIT", apa_thesis)
        entries = [e, ref("a", authors="Adams, Amy")]
        self.assertEqual([x["key"] for x in sorted(entries, key=ct.apa_sort_key)], ["a", "z"])

    def test_cli_apa_is_unnumbered_and_author_sorted(self):
        bib = """@article{z,author={Zhang, Bo},title={Z},year={2020}}
@article{a,author={Adams, Amy},title={A},year={2020}}"""
        stdout = io.StringIO()
        with mock.patch("builtins.open", return_value=io.StringIO(bib)):
            with contextlib.redirect_stdout(stdout):
                ct.main(["convert", "refs.bib", "--from", "bibtex", "--to", "apa"])
        lines = stdout.getvalue().strip().splitlines()
        self.assertTrue(lines[0].startswith("Adams, A. (2020)."))
        self.assertFalse(lines[0].startswith("1. "))
        self.assertFalse(lines[1].startswith("2. "))


class VerificationRegressionTests(unittest.TestCase):
    def test_offline_never_preserves_fabricated_verified_status(self):
        result = ct.verify_entries([ref("A", status="verified", doi="10.1000/a")], crossref=False)
        entry = result["references"][0]
        self.assertEqual(entry["status"], "unverified")
        self.assertEqual(entry["verification"]["method"], "offline")
        self.assertIsNone(entry["verification"]["matched"])

    def test_crossref_failure_is_unverified(self):
        def fail(doi, timeout):
            raise OSError("offline")
        result = ct.verify_entries([ref("A", doi="10.1000/a")], crossref=True, fetcher=fail)
        self.assertEqual(result["references"][0]["status"], "unverified")
        self.assertEqual(result["verification_report"]["verified"], 0)

    def test_only_matching_crossref_response_is_verified(self):
        def match(doi, timeout):
            return {"DOI": doi, "title": ["Title"]}
        result = ct.verify_entries([ref("A", doi="10.1000/a")], crossref=True, fetcher=match)
        self.assertEqual(result["references"][0]["status"], "verified")
        self.assertTrue(result["references"][0]["verification"]["matched"])


class ConstructedCaseTests(unittest.TestCase):
    """五个小型端到端构造案例；夹具在测试中生成，不含正式评测答案。"""

    def test_case_1_shared_journal_sn_does_not_collapse_library(self):
        ris = """TY  - JOUR
ID  - N1
AU  - Adams, Amy
TI  - First study
JO  - Nature
PY  - 2020
SN  - 0028-0836
DO  - 10.1000/n1
ER  -
TY  - JOUR
ID  - N2
AU  - Brown, Ben
TI  - Second study
JO  - Nature
PY  - 2021
SN  - 0028-0836
DO  - 10.1000/n2
ER  -
TY  - BOOK
ID  - B1
AU  - World Health Organization
TI  - Monograph
PY  - 2019
SN  - 978-0-00-000000-0
ER  -
"""
        entries = ct.parse_ris(ris)
        self.assertEqual([e["issn"] for e in entries[:2]], ["0028-0836"] * 2)
        self.assertEqual(entries[2]["isbn"], "978-0-00-000000-0")
        self.assertEqual(entries[2]["issn"], "")
        self.assertEqual(ct.dedupe(entries)["groups"], [])
        apa = sorted((ct.render_apa(e) for e in entries))
        self.assertTrue(all("Unpublished" not in line for line in apa))

    def test_case_2_mixed_bibtex_values_and_latex_metadata(self):
        bib = r'''@article{q,author="Garc{\'i}a, Ana and Roe, Rick",title="Quoted, {nested {title}}",journal="J",year="2020"}
@phdthesis{t,author={M{\"u}ller, Ben},title={Thesis},school={MIT},year={2019}}
@techreport{r,author={{OpenAI}},title={Report},institution={OpenAI},year={2021}}'''
        article, thesis, report = ct.parse_bibtex(bib)
        self.assertEqual(article["title"], "Quoted, nested title")
        self.assertIn("García", ct.render_gbt7714(article))
        self.assertIn("school = {MIT}", ct.render_bibtex(thesis))
        self.assertIn("institution = {OpenAI}", ct.render_bibtex(report))
        self.assertIn("{{OpenAI}}", ct.render_bibtex(report))
        self.assertNotIn("Unpublished", ct.render_apa(thesis))

    def test_case_3_alias_unknown_and_literal_cross_reference_roundtrip(self):
        work = {
            "manuscript": {"units": [{"unit_id": "U", "text":
                "B[[cite:B]]；A[[cite:Aold,GHOST]]；旧文见[1]。"}]},
            "references": [ref("A", old_number=1, merged_from=["Aold"]), ref("B", old_number=2)],
        }
        new, mapping, check = ct.renumber_work(work)
        text = new["manuscript"]["units"][0]["text"]
        self.assertEqual(mapping, {"B": 1, "A": 2})
        self.assertEqual(new["numbering"]["aliases"], {"Aold": 2})
        self.assertIn("A[2][[cite:GHOST]]", text)
        self.assertTrue(text.endswith("旧文见[2]。"))
        self.assertEqual(new["numbering"]["literal_marker_map"], {"1": 2, "2": 1})
        self.assertTrue(check["needs_manual_review"])
        self.assertFalse(check["ok"])

    def test_case_4_conflicting_candidates_and_cross_year_review(self):
        a = ref("A", "Shared title", journal="J1", volume="8", issue="1", pages="3-8", doi="")
        b = ref("B", "Shared title", journal="J2", volume="8", issue="1", pages="3-8", doi="")
        pre = ref("pre", "A model", type="preprint", year="2020", journal="", doi="")
        pub = ref("pub", "A model", year="2021", doi="10.1000/pub")
        result = ct.dedupe([a, b, pre, pub])
        reasons = {(tuple(r["pair"]), r["reason"]) for r in result["near_miss"]}
        self.assertIn((("A", "B"), "same_locator_different_venue"), reasons)
        self.assertIn((("pre", "pub"), "same_author_title_different_year"), reasons)
        self.assertEqual(result["groups"], [])

    def test_case_5_default_offline_verify_and_clean_apa(self):
        entries = [ref("Z", authors="Zhang, Bo and Zhu, Jun and Su, Hao", volume="70", issue="", pages=""),
                   ref("A", authors="Adams, Amy", status="verified", doi="10.1000/a")]
        rendered = [ct.render_apa(e) for e in sorted(entries, key=ct.apa_sort_key)]
        self.assertTrue(rendered[0].startswith("Adams, A."))
        self.assertIn("Zhu, J., & Su, H.", rendered[1])
        self.assertFalse(any(line.startswith(("1. ", "2. ")) for line in rendered))
        result = ct.verify_entries(entries)
        self.assertEqual(result["verification_report"], {
            "verified": 0, "unverified": 2, "fabricated_or_unverifiable": 0})
        self.assertTrue(all(e["status"] == "unverified" for e in result["references"]))


@contextlib.contextmanager
def cli_workspace():
    """可用 CITATION_TEST_TMP 指定已存在的沙箱可写目录；默认使用系统临时目录。"""
    configured = os.environ.get("CITATION_TEST_TMP")
    if configured:
        yield Path(configured)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)


class CliContractTests(unittest.TestCase):
    def test_missing_file_and_malformed_json_have_diagnostic_exit_2(self):
        with cli_workspace() as root:
            missing = root / "不存在的文献.json"
            output = root / "输出.json"
            command = [sys.executable, "-B", str(Path(ct.__file__).resolve()),
                       "dedupe", str(missing), str(output)]
            proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["error_type"], "FileNotFoundError")

            bad = root / "坏输入.json"
            bad.write_text("{not json", encoding="utf-8")
            proc = subprocess.run(command[:-2] + [str(bad), str(output)],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["error_type"], "JSONDecodeError")
            self.assertFalse(output.exists())

    def test_cli_version_and_posix_style_relative_paths(self):
        with cli_workspace() as root:
            (root / "refs.bib").write_text(
                "@article{a,author={Adams, Amy},title={A},year={2020}}", encoding="utf-8")
            script = str(Path(ct.__file__).resolve())
            version = subprocess.run([sys.executable, "-B", script, "--version"],
                                     capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(version.returncode, 0)
            self.assertIn(ct.VERSION, version.stdout)
            proc = subprocess.run([sys.executable, "-B", script, "convert", "refs.bib",
                                   "--from", "bibtex", "--to", "apa", "--out", "out.txt"],
                                  cwd=str(root), capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((root / "out.txt").read_text(encoding="utf-8").startswith("Adams, A."))


if __name__ == "__main__":
    unittest.main(verbosity=2)
