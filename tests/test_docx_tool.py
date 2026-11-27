# -*- coding: utf-8 -*-
"""DOCX 回归测试；运行时生成合成 Word 夹具，不依赖附件或 Office。"""

import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import docx_tool

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _test_directory():
    base = os.environ.get("CITATION_TEST_TMP")
    return Path(base if base and os.path.isdir(base) else tempfile.gettempdir())


def _run(text, superscript=False, bold=False):
    props = ""
    if superscript:
        props += '<w:vertAlign w:val="superscript"/>'
    if bold:
        props += "<w:b/>"
    rpr = "<w:rPr>%s</w:rPr>" % props if props else ""
    escaped = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return '<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % (rpr, escaped)


def _paragraph(*runs, **kwargs):
    style = kwargs.get("style")
    ppr = '<w:pPr><w:pStyle w:val="%s"/></w:pPr>' % style if style else ""
    return "<w:p>%s%s</w:p>" % (ppr, "".join(runs))


def _make_fixture(path):
    """生成 17 段、1 表、7 处上标及普通 [5] 的最小 DOCX。"""
    body = [
        _paragraph(_run("近视防控研究的证据现状", bold=True), style="Heading1"),
        _paragraph(_run("1 引言")),
        _paragraph(_run("全球近视负担"), _run("1", True), _run("。青少年防控"),
                   _run("2", True), _run("。科研评价"), _run("3", True), _run("。")),
        _paragraph(_run("2 方法")),
        _paragraph(_run("PRISMA 声明"), _run("4", True), _run("，另见文献"),
                   _run("[5]"), _run("。")),
        _paragraph(_run("表 1 纳入研究"), style="Caption"),
    ]
    table = ('<w:tbl><w:tblPr/><w:tblGrid/><w:tr>' +
             "".join("<w:tc>%s</w:tc>" % _paragraph(_run(h, bold=True))
                     for h in ("研究", "样本量", "随访")) + "</w:tr><w:tr>" +
             "".join("<w:tc>%s</w:tc>" % _paragraph(_run(v))
                     for v in ("Holden 2016", "142", "36")) + "</w:tr></w:tbl>")
    body.extend([table,
        _paragraph(_run("注：样本量"), _run("6", True), _run("。")),
        _paragraph(_run("3 结果")),
        _paragraph(_run("深度学习表现"), _run("7", True), _run("。")),
        _paragraph(_run("4 讨论")),
        _paragraph(_run("遵循著录标准"), _run("8", True), _run("。")),
    ])
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body>' + "".join(body) + '<w:sectPr/></w:body></w:document>')
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/word/document.xml" ContentType='
                     '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                     '</Types>')
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("word/document.xml", document)


def _replace_candidates(extracted, unit_id, mapping):
    unit = next(u for u in extracted["manuscript"]["units"] if u["unit_id"] == unit_id)
    text = unit["text"]
    candidates = [c for c in extracted["citation_candidates"] if c["unit_id"] == unit_id]
    for candidate in sorted(candidates, key=lambda c: c["start"], reverse=True):
        replacement = mapping.get(candidate["marker"], candidate["marker"])
        text = text[:candidate["start"]] + replacement + text[candidate["end"]:]
    return text


def _ordinary_by_unit(extracted):
    result = {}
    for unit in extracted["manuscript"]["units"]:
        text = unit["text"]
        candidates = [c for c in extracted["citation_candidates"]
                      if c["unit_id"] == unit["unit_id"]]
        for candidate in sorted(candidates, key=lambda c: c["start"], reverse=True):
            text = text[:candidate["start"]] + text[candidate["end"]:]
        result[unit["unit_id"]] = text
    return result


def _add_plain_year_marker(source, destination, superscript=False):
    with zipfile.ZipFile(str(source), "r") as archive:
        infos = archive.infolist()
        payloads = {info.filename: archive.read(info.filename) for info in infos}
    root = ET.fromstring(payloads["word/document.xml"])
    paragraph = list(root.iter(W + "p"))[16]
    if superscript:
        for value, is_sup in ((" 年份 ", False), ("[2021]", True), (" 保留。", False)):
            run = ET.Element(W + "r")
            if is_sup:
                props = ET.SubElement(run, W + "rPr")
                align = ET.SubElement(props, W + "vertAlign")
                align.set(W + "val", "superscript")
            text = ET.SubElement(run, W + "t")
            text.text = value
            paragraph.append(run)
    else:
        run = ET.Element(W + "r")
        text = ET.SubElement(run, W + "t")
        text.text = " 年份 [2021] 保留。"
        paragraph.append(run)
    ET.register_namespace("w", W[1:-1])
    payloads["word/document.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(str(destination), "w") as archive:
        for info in infos:
            archive.writestr(info, payloads[info.filename])


class DocxToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = _test_directory() / ("docx_fixture_%s.docx" % uuid.uuid4().hex)
        _make_fixture(cls.source)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.source.unlink()
        except FileNotFoundError:
            pass

    def setUp(self):
        self.tmp = _test_directory()
        self.prefix = "docx_tool_%s_" % uuid.uuid4().hex
        self._created = []

    def tearDown(self):
        for path in self._created:
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def _path(self, name):
        path = self.tmp / (self.prefix + name)
        self._created.append(path)
        return path

    def test_extracts_seven_superscripts_and_literal_five(self):
        extracted = docx_tool.extract_docx(str(self.source))
        self.assertEqual(extracted["parts"], ["word/document.xml"])
        self.assertEqual(len(extracted["manuscript"]["units"]), 17)
        superscript = [c for c in extracted["citation_candidates"] if c["source"] == "superscript"]
        literal = [c for c in extracted["citation_candidates"] if c["source"] == "literal"]
        self.assertEqual([c["marker"] for c in superscript],
                         ["[1]", "[2]", "[3]", "[4]", "[6]", "[7]", "[8]"])
        self.assertEqual([c["marker"] for c in literal], ["[5]"])
        self.assertIn("[1]", extracted["manuscript"]["units"][2]["text"])
        self.assertIn("[5]", extracted["manuscript"]["units"][4]["text"])
        self.assertEqual(extracted["manuscript"]["units"][0]["style"], "Heading1")
        self.assertEqual(extracted["manuscript"]["units"][5]["style"], "Caption")
        self.assertTrue(any(u["kind"] == "table_cell" for u in extracted["manuscript"]["units"]))

    def test_renumber_insert_and_preserve_docx_structure(self):
        extracted = docx_tool.extract_docx(str(self.source))
        updated = copy.deepcopy(extracted)
        mapping = {"[1]": "[3]", "[2]": "[2]", "[3]": "[1]", "[4]": "[5]",
                   "[5]": "[4]", "[6]": "[7]", "[7]": "[6]", "[8]": "[8]"}
        for unit_id in ("P0003", "P0005", "P0013", "P0015", "P0017"):
            unit = next(u for u in updated["manuscript"]["units"] if u["unit_id"] == unit_id)
            unit["text"] = _replace_candidates(extracted, unit_id, mapping)
        next(u for u in updated["manuscript"]["units"] if u["unit_id"] == "P0003")["text"] += "[9]"

        output = self._path("renumbered.docx")
        result = docx_tool.apply_docx(str(self.source), extracted, updated, str(output))
        self.assertEqual(result["unit_count"], 17)
        self.assertEqual(result["modified_count"], 7)
        self.assertTrue(all(result["readback"].values()), result["readback"])
        with zipfile.ZipFile(str(output), "r") as archive:
            self.assertIsNone(archive.testzip())
            root = ET.fromstring(archive.read("word/document.xml"))
        self.assertEqual(len(list(root.iter(W + "p"))), 17)
        self.assertEqual(len(list(root.iter(W + "tbl"))), 1)
        styles = [node.get(W + "val") for node in root.iter(W + "pStyle")
                  if node.get(W + "val") in ("Heading1", "Caption")]
        self.assertEqual(styles, ["Heading1", "Caption"])
        written = docx_tool.extract_docx(str(output))
        self.assertEqual([u["text"] for u in written["manuscript"]["units"]],
                         [u["text"] for u in updated["manuscript"]["units"]])
        self.assertTrue(all(c["source"] == "superscript" for c in written["citation_candidates"]))
        self.assertIn("[9]", [c["marker"] for c in written["citation_candidates"]])
        self.assertTrue(any(c["unit_id"] == "P0005" for c in written["citation_candidates"]
                            if c["marker"] == "[4]"))
        self.assertEqual(_ordinary_by_unit(written), _ordinary_by_unit(extracted))

    def test_acknowledged_year_stays_plain(self):
        source = self._path("with_year.docx")
        _add_plain_year_marker(self.source, source)
        extracted = docx_tool.extract_docx(str(source))
        updated = copy.deepcopy(extracted)
        updated["numbering"] = {"acknowledged_markers": [{"unit_id": "P0017", "marker": "[2021]"}]}
        output = self._path("acknowledged.docx")
        result = docx_tool.apply_docx(str(source), extracted, updated, str(output))
        self.assertTrue(result["readback"]["acknowledged_markers_unchanged"])
        written = docx_tool.extract_docx(str(output))
        years = [c for c in written["citation_candidates"] if c["marker"] == "[2021]"]
        self.assertEqual(len(years), 1)
        self.assertEqual(years[0]["source"], "literal")
        with zipfile.ZipFile(str(output), "r") as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        year_runs = [run for run in root.iter(W + "r")
                     if "[2021]" in "".join(t.text or "" for t in run.iter(W + "t"))]
        self.assertEqual(len(year_runs), 1)
        self.assertIsNone(year_runs[0].find(W + "rPr/" + W + "vertAlign"))

    def test_acknowledged_superscript_stays_unchanged_during_other_renumber(self):
        source = self._path("with_sup_year.docx")
        _add_plain_year_marker(self.source, source, superscript=True)
        extracted = docx_tool.extract_docx(str(source))
        updated = copy.deepcopy(extracted)
        updated["numbering"] = {"acknowledged_markers": [{"unit_id": "P0017", "marker": "[2021]"}]}
        unit = next(u for u in updated["manuscript"]["units"] if u["unit_id"] == "P0017")
        unit["text"] = _replace_candidates(extracted, "P0017", {"[8]": "[9]"})
        output = self._path("acknowledged_sup.docx")
        result = docx_tool.apply_docx(str(source), extracted, updated, str(output))
        self.assertTrue(result["readback"]["acknowledged_markers_unchanged"])
        written = docx_tool.extract_docx(str(output))
        year = next(c for c in written["citation_candidates"] if c["marker"] == "[2021]")
        self.assertEqual(year["source"], "superscript")
        self.assertIn("[9]", [c["marker"] for c in written["citation_candidates"]])

    def test_non_citation_text_change_is_rejected(self):
        extracted = docx_tool.extract_docx(str(self.source))
        updated = copy.deepcopy(extracted)
        updated["manuscript"]["units"][0]["text"] += " 非法改动"
        output = self._path("must_not_exist.docx")
        with self.assertRaisesRegex(ValueError, "non-citation visible text changed"):
            docx_tool.apply_docx(str(self.source), extracted, updated, str(output))
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
