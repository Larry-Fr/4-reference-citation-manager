# -*- coding: utf-8 -*-
"""Reversible DOCX numeric-citation extraction and conservative write-back.

Only the Python standard library is used.  The module deliberately has no CLI;
callers provide the updated unit text and retain responsibility for deciding
which numbers are citations.  Numeric brackets are ambiguous in plain text, so
``numbering.acknowledged_markers`` can explicitly exempt ``unit_id``/``marker``
pairs from citation handling.
"""

import copy
import io
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = "{" + W_NS + "}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_DOCUMENT_PART = "word/document.xml"
_FOOTNOTES_PART = "word/footnotes.xml"

# A marker is intentionally limited to decimal numbers, commas and hyphens.
# Years and other bracketed numbers remain candidates until acknowledged by the
# caller; the extractor must not guess their semantics.
_MARKER_BODY = r"\d+(?:\s*[,，\-–—]\s*\d+)*"
_LITERAL_RE = re.compile(r"\[" + _MARKER_BODY + r"\]")
_LITERAL_SEQUENCE_RE = re.compile(
    r"\s*\[" + _MARKER_BODY + r"\](?:\s*\[" + _MARKER_BODY + r"\])*\s*"
)
_SUP_CHARS_RE = re.compile(r"[\s\[\]\d,，\-–—]+")
_VISIBLE_TAGS = {
    W + "t", W + "tab", W + "br", W + "cr", W + "noBreakHyphen",
    W + "softHyphen", W + "ptab",
}


def _register_namespaces(data):
    """Retain source prefixes where ElementTree can do so."""
    seen = set()
    for event, item in ET.iterparse(io.BytesIO(data), events=("start-ns",)):
        prefix, uri = item
        if (prefix, uri) in seen:
            continue
        seen.add((prefix, uri))
        try:
            ET.register_namespace(prefix or "", uri)
        except ValueError:
            # Reserved/generated prefixes need not be preserved for validity.
            pass


def _run_text(run):
    """Return visible run text without discarding superscript formatting."""
    chunks = []
    for node in run.iter():
        if node.tag == W + "t":
            chunks.append(node.text or "")
        elif node.tag in (W + "tab", W + "ptab"):
            chunks.append("\t")
        elif node.tag in (W + "br", W + "cr"):
            chunks.append("\n")
        elif node.tag == W + "noBreakHyphen":
            chunks.append("-")
        elif node.tag == W + "softHyphen":
            chunks.append("\u00ad")
    return "".join(chunks)


def _is_superscript(run):
    vert = run.find(W + "rPr/" + W + "vertAlign")
    return vert is not None and vert.get(W + "val", "superscript") == "superscript"


def _is_sup_citation_run(run):
    text = _run_text(run)
    # Punctuation-only runs are retained as possible pieces of a multi-run
    # marker (for example superscript ``1``, ``,``, ``2``).  The paragraph
    # scanner requires the whole contiguous group to contain a digit.
    return bool(
        _is_superscript(run) and text.strip() and _SUP_CHARS_RE.fullmatch(text)
    )


def _sup_display(raw):
    """Normalize one superscript group to bracketed visible marker text.

    Already bracketed markers retain their internal spelling.  Bare Office
    superscript runs such as ``1``, ``,`` and ``2`` become ``[1,2]``.
    A sequence such as ``[1][2]`` remains two adjacent markers.
    """
    if _LITERAL_SEQUENCE_RE.fullmatch(raw):
        markers = [m.group(0) for m in _LITERAL_RE.finditer(raw)]
        return "".join(markers), markers
    compact = re.sub(r"\s+", "", raw)
    if compact.startswith("[") and compact.endswith("]"):
        compact = compact[1:-1]
    compact = compact.replace("[", "").replace("]", "")
    marker = "[" + compact + "]"
    return marker, [marker]


def _paragraph_kind(part, paragraph, parents):
    if part == _FOOTNOTES_PART:
        return "footnote"
    node = paragraph
    while node in parents:
        node = parents[node]
        if node.tag == W + "tc":
            return "table_cell"
    return "paragraph"


def _parse_paragraph(paragraph, part, unit_id, index, parents):
    style_node = paragraph.find(W + "pPr/" + W + "pStyle")
    style = style_node.get(W + "val") if style_node is not None else None
    runs = list(paragraph.iter(W + "r"))
    records = [{"element": run, "text": _run_text(run)} for run in runs]

    display_parts = []
    normal_parts = []
    normal_to_display = []
    candidates = []
    i = 0
    while i < len(records):
        run = records[i]["element"]
        if _is_sup_citation_run(run):
            j = i + 1
            while j < len(records) and _is_sup_citation_run(records[j]["element"]):
                j += 1
            raw = "".join(records[k]["text"] for k in range(i, j))
            if not any(ch.isdigit() for ch in raw):
                # A lone superscript comma/hyphen is ordinary visible text.
                text = records[i]["text"]
                display_start = len("".join(display_parts))
                display_parts.append(text)
                normal_parts.append(text)
                normal_to_display.extend(range(display_start, display_start + len(text)))
                i += 1
                continue
            display, markers = _sup_display(raw)
            start = len("".join(display_parts))
            normal_start = len("".join(normal_parts))
            cursor = start
            for marker in markers:
                candidates.append({
                    "unit_id": unit_id, "part": part, "marker": marker,
                    "start": cursor, "end": cursor + len(marker),
                    "source": "superscript",
                    "_normal_start": normal_start,
                    "_run_indices": list(range(i, j)),
                })
                cursor += len(marker)
            display_parts.append(display)
            i = j
            continue
        text = records[i]["text"]
        display_start = len("".join(display_parts))
        display_parts.append(text)
        normal_parts.append(text)
        normal_to_display.extend(range(display_start, display_start + len(text)))
        i += 1

    text = "".join(display_parts)
    normal = "".join(normal_parts)
    for match in _LITERAL_RE.finditer(normal):
        start = normal_to_display[match.start()]
        end = normal_to_display[match.end() - 1] + 1
        candidates.append({
            "unit_id": unit_id, "part": part, "marker": match.group(0),
            "start": start, "end": end, "source": "literal",
            "_normal_start": match.start(), "_normal_end": match.end(),
            "_run_indices": [],
        })
    candidates.sort(key=lambda c: (c["start"], c["end"]))
    unit = {
        "unit_id": unit_id, "part": part, "paragraph_index": index,
        "kind": _paragraph_kind(part, paragraph, parents),
        "style": style, "text": text,
    }
    return unit, candidates, records


def _public_candidate(candidate):
    return {k: v for k, v in candidate.items() if not k.startswith("_")}


def _extract_parts(path):
    with zipfile.ZipFile(path, "r") as archive:
        names = set(archive.namelist())
        if _DOCUMENT_PART not in names:
            raise ValueError("DOCX has no word/document.xml")
        part_names = [_DOCUMENT_PART]
        if _FOOTNOTES_PART in names:
            part_names.append(_FOOTNOTES_PART)
        part_data = {name: archive.read(name) for name in part_names}

    units = []
    candidates = []
    for part in part_names:
        _register_namespaces(part_data[part])
        root = ET.fromstring(part_data[part])
        parents = {child: parent for parent in root.iter() for child in parent}
        prefix = "P" if part == _DOCUMENT_PART else "F"
        for index, paragraph in enumerate(root.iter(W + "p"), 1):
            unit_id = "%s%04d" % (prefix, index)
            unit, found, _records = _parse_paragraph(
                paragraph, part, unit_id, index, parents
            )
            units.append(unit)
            candidates.extend(found)
    return part_names, units, candidates


def extract_docx(path):
    """Extract document and footnote paragraphs in stable document order.

    Superscript numeric runs are represented as ``[n]`` in ``unit.text`` while
    literal bracketed numbers remain unchanged.  Candidate offsets refer to the
    containing unit's displayed text and are zero-based, with an exclusive end.
    """
    path = os.fspath(path)
    part_names, units, candidates = _extract_parts(path)
    warnings = []
    for candidate in candidates:
        if candidate["source"] == "literal":
            warnings.append(
                "%s: literal %s is a citation candidate; acknowledge it to keep it plain"
                % (candidate["unit_id"], candidate["marker"])
            )
    return {
        "manuscript": {"units": units},
        "parts": part_names,
        "citation_candidates": [_public_candidate(c) for c in candidates],
        "warnings": warnings,
    }


def _acknowledgements(updated_work):
    numbering = updated_work.get("numbering", {}) or {}
    raw = numbering.get("acknowledged_markers", []) or []
    result = set()
    if isinstance(raw, dict):
        expanded = []
        for unit_id, values in raw.items():
            if isinstance(values, str):
                values = [values]
            elif isinstance(values, dict):
                values = values.get("markers", [])
            expanded.extend({"unit_id": unit_id, "marker": value} for value in values)
        raw = expanded
    for item in raw:
        if isinstance(item, dict):
            unit_id = item.get("unit_id")
            marker = item.get("marker")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            unit_id, marker = item
        else:
            raise ValueError("acknowledged_markers entries need unit_id and marker")
        if not isinstance(unit_id, str) or not isinstance(marker, str):
            raise ValueError("acknowledged_markers unit_id and marker must be strings")
        result.add((unit_id, marker))
    return result


def _original_stream(unit, candidates, acknowledged):
    """Remove editable citation tokens, retaining every other visible character."""
    editable = [c for c in candidates if (unit["unit_id"], c["marker"]) not in acknowledged]
    ordinary = []
    tokens = []
    position = 0
    ordinary_length = 0
    for candidate in editable:
        if candidate["start"] < position:
            raise ValueError("overlapping citation candidates in " + unit["unit_id"])
        chunk = unit["text"][position:candidate["start"]]
        ordinary.append(chunk)
        ordinary_length += len(chunk)
        tokens.append({
            "offset": ordinary_length, "marker": candidate["marker"],
            "source": candidate["source"],
        })
        position = candidate["end"]
    ordinary.append(unit["text"][position:])
    return "".join(ordinary), tokens


def _updated_stream(unit, acknowledged):
    text = unit["text"]
    ordinary = []
    tokens = []
    position = 0
    ordinary_length = 0
    for match in _LITERAL_RE.finditer(text):
        marker = match.group(0)
        if (unit["unit_id"], marker) in acknowledged:
            continue
        chunk = text[position:match.start()]
        ordinary.append(chunk)
        ordinary_length += len(chunk)
        tokens.append({"offset": ordinary_length, "marker": marker, "source": "updated"})
        position = match.end()
    ordinary.append(text[position:])
    return "".join(ordinary), tokens


def _parent_map(element):
    return {child: parent for parent in element.iter() for child in parent}


def _normal_records(paragraph, preserved_superscripts=None):
    preserved_superscripts = preserved_superscripts or set()
    runs = list(paragraph.iter(W + "r"))
    records = []
    i = 0
    while i < len(runs):
        if _is_sup_citation_run(runs[i]):
            j = i + 1
            while j < len(runs) and _is_sup_citation_run(runs[j]):
                j += 1
            raw = "".join(_run_text(runs[k]) for k in range(i, j))
            if (any(ch.isdigit() for ch in raw) and
                    not any(id(runs[k]) in preserved_superscripts for k in range(i, j))):
                i = j
                continue
        text = _run_text(runs[i])
        if text:
            records.append({"element": runs[i], "text": text})
        i += 1
    return records


def _text_nodes(text):
    """Make w:t/w:tab/w:br nodes without literal control-character loss."""
    nodes = []
    buffer = []

    def flush():
        if buffer:
            value = "".join(buffer)
            node = ET.Element(W + "t")
            node.text = value
            if value[:1].isspace() or value[-1:].isspace():
                node.set(XML_SPACE, "preserve")
            nodes.append(node)
            del buffer[:]

    for char in text:
        if char in ("\t", "\n"):
            flush()
            nodes.append(ET.Element(W + ("tab" if char == "\t" else "br")))
        elif char == "-":
            # A regular hyphen is left as text; noBreakHyphen semantics need not
            # be introduced into text that did not already contain one.
            buffer.append(char)
        elif char == "\u00ad":
            flush()
            nodes.append(ET.Element(W + "softHyphen"))
        else:
            buffer.append(char)
    flush()
    return nodes


def _replace_run_text(run, text):
    visible = [node for node in run.iter() if node.tag in _VISIBLE_TAGS]
    if not visible:
        if text:
            raise ValueError("cannot add text to a run with no visible-text node")
        return
    parents = _parent_map(run)
    first = visible[0]
    parent = parents.get(first, run)
    index = list(parent).index(first)
    for node in visible:
        node_parent = parents.get(node)
        if node_parent is not None:
            node_parent.remove(node)
    for new_node in _text_nodes(text):
        parent.insert(index, new_node)
        index += 1


def _simple_text_run(run):
    return all(
        child.tag == W + "rPr" or child.tag in _VISIBLE_TAGS
        for child in list(run)
    )


def _delete_run_or_text(run, parents):
    if _simple_text_run(run):
        parent = parents.get(run)
        if parent is not None:
            parent.remove(run)
    else:
        _replace_run_text(run, "")


def _delete_normal_range(paragraph, start, end):
    records = _normal_records(paragraph)
    cursor = 0
    touched = []
    for record in records:
        run_start = cursor
        run_end = cursor + len(record["text"])
        cursor = run_end
        left = max(start, run_start)
        right = min(end, run_end)
        if left >= right:
            continue
        local_left = left - run_start
        local_right = right - run_start
        new_text = record["text"][:local_left] + record["text"][local_right:]
        if new_text:
            _replace_run_text(record["element"], new_text)
        else:
            touched.append(record["element"])
    if cursor < end:
        raise ValueError("citation marker no longer aligns with source runs")
    parents = _parent_map(paragraph)
    for run in touched:
        _delete_run_or_text(run, parents)


def _split_run(run, offset, parent):
    text = _run_text(run)
    if not 0 < offset < len(text):
        raise ValueError("invalid run split")
    if not _simple_text_run(run):
        raise ValueError("cannot safely split a complex run containing non-text objects")
    left = copy.deepcopy(run)
    right = copy.deepcopy(run)
    _replace_run_text(left, text[:offset])
    _replace_run_text(right, text[offset:])
    index = list(parent).index(run)
    parent.remove(run)
    parent.insert(index, left)
    parent.insert(index + 1, right)
    return left, right


def _citation_rpr(template):
    rpr = copy.deepcopy(template) if template is not None else ET.Element(W + "rPr")
    for vert in list(rpr.findall(W + "vertAlign")):
        rpr.remove(vert)
    vert = ET.Element(W + "vertAlign")
    vert.set(W + "val", "superscript")
    rpr.append(vert)
    return rpr


def _new_citation_run(marker, template):
    run = ET.Element(W + "r")
    run.append(_citation_rpr(template))
    text = ET.Element(W + "t")
    text.text = marker
    run.append(text)
    return run


def _insert_markers(paragraph, offset, markers, citation_template, preserved_superscripts=None):
    records = _normal_records(paragraph, preserved_superscripts=preserved_superscripts)
    parents = _parent_map(paragraph)
    total = sum(len(record["text"]) for record in records)
    if not 0 <= offset <= total:
        raise ValueError("updated citation offset is outside ordinary text")
    anchor = None
    template = citation_template
    if not records:
        parent = paragraph
        index = 1 if len(paragraph) and paragraph[0].tag == W + "pPr" else 0
    elif offset == total:
        anchor = records[-1]["element"]
        parent = parents[anchor]
        index = list(parent).index(anchor) + 1
        if template is None:
            template = anchor.find(W + "rPr")
    else:
        cursor = 0
        for record in records:
            next_cursor = cursor + len(record["text"])
            if cursor <= offset < next_cursor:
                anchor = record["element"]
                parent = parents[anchor]
                local = offset - cursor
                if template is None:
                    template = anchor.find(W + "rPr")
                if local:
                    _left, right = _split_run(anchor, local, parent)
                    anchor = right
                index = list(parent).index(anchor)
                break
            cursor = next_cursor
        else:
            raise ValueError("could not locate insertion point in source runs")
    for marker in markers:
        parent.insert(index, _new_citation_run(marker, template))
        index += 1


def _group_tokens(tokens):
    groups = {}
    for token in tokens:
        groups.setdefault(token["offset"], []).append(token)
    return groups


def _modification_count(original, updated):
    """Count semantic edits plus literal-to-superscript conversions."""
    old_groups = _group_tokens(original)
    new_groups = _group_tokens(updated)
    count = 0
    for offset in set(old_groups) | set(new_groups):
        old = old_groups.get(offset, [])
        new = new_groups.get(offset, [])
        shared = min(len(old), len(new))
        for i in range(shared):
            if old[i]["marker"] != new[i]["marker"]:
                count += 1
            elif old[i]["source"] == "literal":
                count += 1
        count += abs(len(old) - len(new))
    return count


def _serialize(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def apply_docx(source_path, extracted, updated_work, output_path):
    """Apply updated ``[n]`` markers while protecting all other visible text.

    The unit sequence must exactly match ``extracted``.  Existing literal numeric
    citations are eligible for conversion to superscript.  Acknowledged markers
    are treated as ordinary text: they keep their original formatting and are
    never renumbered or promoted.
    The output is reopened and checked before the result is returned.
    """
    source_path = os.fspath(source_path)
    output_path = os.fspath(output_path)
    try:
        original_units = extracted["manuscript"]["units"]
        updated_units = updated_work["manuscript"]["units"]
    except (KeyError, TypeError) as exc:
        raise ValueError("extracted and updated_work need manuscript.units") from exc
    if len(original_units) != len(updated_units):
        raise ValueError("updated manuscript.units count does not match extracted")
    for original, updated in zip(original_units, updated_units):
        if original.get("unit_id") != updated.get("unit_id"):
            raise ValueError("updated manuscript.units order or unit_id does not match extracted")
        if not isinstance(updated.get("text"), str):
            raise ValueError("updated unit %s has no string text" % original.get("unit_id"))

    # Refuse a stale extraction or a different source rather than writing edits
    # into structurally similar but unrelated paragraphs.
    current_parts, current_units, current_candidates = _extract_parts(source_path)
    if current_parts != extracted.get("parts"):
        raise ValueError("source DOCX parts do not match extracted parts")
    current_public = [
        {"unit_id": u["unit_id"], "text": u["text"], "style": u["style"], "kind": u["kind"]}
        for u in current_units
    ]
    supplied_public = [
        {"unit_id": u["unit_id"], "text": u["text"], "style": u["style"], "kind": u["kind"]}
        for u in original_units
    ]
    if current_public != supplied_public:
        raise ValueError("source DOCX content does not match extracted manuscript")

    acknowledged = _acknowledgements(updated_work)
    candidates_by_unit = {}
    for candidate in current_candidates:
        candidates_by_unit.setdefault(candidate["unit_id"], []).append(candidate)

    plans = {}
    modified_count = 0
    units_changed = 0
    for original, updated in zip(original_units, updated_units):
        unit_id = original["unit_id"]
        old_ordinary, old_tokens = _original_stream(
            original, candidates_by_unit.get(unit_id, []), acknowledged
        )
        new_ordinary, new_tokens = _updated_stream(updated, acknowledged)
        if old_ordinary != new_ordinary:
            raise ValueError(
                "non-citation visible text changed in %s; refusing DOCX write" % unit_id
            )
        plans[unit_id] = (old_tokens, new_tokens)
        changes = _modification_count(old_tokens, new_tokens)
        modified_count += changes
        if changes or original["text"] != updated["text"]:
            units_changed += 1

    with zipfile.ZipFile(source_path, "r") as archive:
        infos = archive.infolist()
        payloads = {info.filename: archive.read(info.filename) for info in infos}
    if set(current_parts) - set(payloads):
        raise ValueError("a required DOCX part is missing")

    roots = {}
    unit_elements = {}
    for part in current_parts:
        _register_namespaces(payloads[part])
        root = ET.fromstring(payloads[part])
        roots[part] = root
        prefix = "P" if part == _DOCUMENT_PART else "F"
        for index, paragraph in enumerate(root.iter(W + "p"), 1):
            unit_elements["%s%04d" % (prefix, index)] = paragraph

    for original, updated in zip(original_units, updated_units):
        unit_id = original["unit_id"]
        paragraph = unit_elements[unit_id]
        unit_candidates = candidates_by_unit.get(unit_id, [])
        citation_template = None
        for candidate in unit_candidates:
            if candidate["source"] == "superscript":
                records = list(paragraph.iter(W + "r"))
                if candidate["_run_indices"]:
                    citation_template = records[candidate["_run_indices"][0]].find(W + "rPr")
                    if citation_template is not None:
                        citation_template = copy.deepcopy(citation_template)
                    break

        # Literal ranges use offsets in the normal (non-superscript-citation)
        # stream.  Descending deletion keeps all remaining offsets valid.
        literals = [
            c for c in unit_candidates if c["source"] == "literal" and
            (unit_id, c["marker"]) not in acknowledged
        ]
        for candidate in sorted(literals, key=lambda c: c["_normal_start"], reverse=True):
            _delete_normal_range(
                paragraph, candidate["_normal_start"], candidate["_normal_end"]
            )

        superscript_runs = set()
        records = list(paragraph.iter(W + "r"))
        preserved_superscripts = set()
        for candidate in unit_candidates:
            if candidate["source"] != "superscript":
                continue
            if (unit_id, candidate["marker"]) in acknowledged:
                preserved_superscripts.update(id(records[index]) for index in candidate["_run_indices"])
            else:
                superscript_runs.update(candidate["_run_indices"])
        parents = _parent_map(paragraph)
        for index in sorted(superscript_runs, reverse=True):
            _delete_run_or_text(records[index], parents)

        _old_tokens, new_tokens = plans[unit_id]
        groups = _group_tokens(new_tokens)
        for offset in sorted(groups, reverse=True):
            markers = [token["marker"] for token in groups[offset]]
            _insert_markers(paragraph, offset, markers, citation_template,
                            preserved_superscripts=preserved_superscripts)

    for part, root in roots.items():
        payloads[part] = _serialize(root)
    parent_dir = os.path.dirname(os.path.abspath(output_path))
    if not os.path.isdir(parent_dir):
        os.makedirs(parent_dir)
    with zipfile.ZipFile(output_path, "w") as archive:
        for info in infos:
            # Reusing ZipInfo retains per-part metadata and compression method.
            archive.writestr(copy.copy(info), payloads[info.filename])

    readback = {
        "zip_reopen": False, "xml_reopen": False,
        "unit_count_match": False, "text_match": False,
        "non_citation_text_match": False, "all_citations_superscript": False,
        "acknowledged_markers_unchanged": False,
    }
    with zipfile.ZipFile(output_path, "r") as archive:
        bad_part = archive.testzip()
        if bad_part is not None:
            raise ValueError("output ZIP CRC validation failed for " + bad_part)
        for part in current_parts:
            ET.fromstring(archive.read(part))
    readback["zip_reopen"] = True
    readback["xml_reopen"] = True

    out_parts, out_units, out_candidates = _extract_parts(output_path)
    readback["unit_count_match"] = len(out_units) == len(updated_units)
    readback["text_match"] = (
        out_parts == current_parts and
        [u["text"] for u in out_units] == [u["text"] for u in updated_units]
    )
    out_by_unit = {}
    for candidate in out_candidates:
        out_by_unit.setdefault(candidate["unit_id"], []).append(candidate)
    ordinary_ok = True
    superscript_ok = True
    acknowledged_unchanged = True
    for original, updated in zip(original_units, updated_units):
        unit_id = original["unit_id"]
        old_ordinary, _old = _original_stream(
            original, candidates_by_unit.get(unit_id, []), acknowledged
        )
        out_unit = next(u for u in out_units if u["unit_id"] == unit_id)
        new_ordinary, new_tokens = _original_stream(
            out_unit, out_by_unit.get(unit_id, []), acknowledged
        )
        if old_ordinary != new_ordinary:
            ordinary_ok = False
        expected = {(t["offset"], t["marker"]) for t in plans[unit_id][1]}
        actual = {(t["offset"], t["marker"]) for t in new_tokens}
        if expected != actual:
            ordinary_ok = False
        original_sources = {(c["marker"], c["source"])
                            for c in candidates_by_unit.get(unit_id, [])}
        for candidate in out_by_unit.get(unit_id, []):
            key = (unit_id, candidate["marker"])
            if key in acknowledged:
                if (candidate["marker"], candidate["source"]) not in original_sources:
                    acknowledged_unchanged = False
            elif candidate["source"] != "superscript":
                superscript_ok = False
    readback["non_citation_text_match"] = ordinary_ok
    readback["all_citations_superscript"] = superscript_ok
    readback["acknowledged_markers_unchanged"] = acknowledged_unchanged
    if not all(readback.values()):
        raise ValueError("output readback validation failed: " + json.dumps(readback, ensure_ascii=False))

    return {
        "modified_count": modified_count,
        "unit_count": len(updated_units),
        "units_changed": units_changed,
        "output_path": os.path.abspath(output_path),
        "readback": readback,
    }


__all__ = ["extract_docx", "apply_docx"]
