"""Read the one HTML or DCWriter XML export selected by the desktop user."""
from collections import Counter
from pathlib import Path
import re
from threading import Lock
from typing import Any, Literal
from uuid import uuid4


MAX_EXPORT_BYTES = 16 * 1024 * 1024
MAX_BLOCKS = 100000


def _tag(node):
    name = node.tag if isinstance(node.tag, str) else ""
    return name.rsplit("}", 1)[-1]


def _xml_kind(node):
    name = _tag(node)
    if name in {"Element", "Item", "XTextElement"}:
        name = node.get("{http://www.w3.org/2001/XMLSchema-instance}type", name).split(":")[-1]
    return name.removeprefix("XText").lower()


def _row_children(node, wanted, stop):
    for child in node:
        kind = _xml_kind(child)
        if kind in wanted:
            yield child
        elif kind not in stop:
            yield from _row_children(child, wanted, stop)


def _xml_blocks(root):
    infos = [node for node in root.iter() if _tag(node) == "DocumentInfo"]
    if len(infos) > 1:
        raise ValueError("multiple_documents_in_export")
    if not infos and _tag(root) not in {"Document", "XTextDocument"}:
        raise ValueError("unsupported_document")
    # Some writers put Header/Body/Footer beside DocumentInfo, others nest them inside.
    owners = [root] + [node for node in infos if node is not root]
    sections = {}
    for owner in owners:
        for node in owner:
            name = _tag(node).lower()
            if name in {"header", "body", "footer"}:
                if name in sections:
                    raise ValueError("ambiguous_document_section")
                sections[name] = node
    if "body" not in sections:
        raise ValueError("document_body_missing")

    blocks = []
    table_count = 0
    tables = {"table", "tableelement", "elementtable"}
    rows = {"row", "elementtablerow", "tablerowelement", "tablerow"}
    cells = {"cell", "elementtablecell", "tablecellelement", "tablecell"}
    runs = {"textelement", "stringelement", "dropdownelement", "inputfield", "fieldelement",
            "text", "string", "dropdown"}
    def walk(node, section, position=None):
        nonlocal table_count
        kind = _xml_kind(node)
        if kind in tables:
            table_count += 1
            number = table_count
            for row_num, row in enumerate(_row_children(node, rows, tables), 1):
                for col_num, cell in enumerate(_row_children(row, cells, tables | rows), 1):
                    pos = {"table": number, "row": row_num, "column": col_num}
                    fragments = [part.get("Text", part.text or "") for part in _row_children(cell, runs, tables)]
                    blocks.append({"section": section, "kind": "cell", **pos,
                                   "text": "".join(fragments) if fragments else (cell.get("Text") or cell.text or "").strip()})
                    for child in cell:
                        walk(child, section, pos)
        elif kind in runs:
            attrs = {k: node.get(k)[:256] for k in ("Key", "Name", "ReadOnly", "MustInput") if k in node.attrib}
            field = bool(attrs) or kind in {"dropdownelement", "dropdown", "inputfield", "fieldelement"}
            if field or position is None:
                text = node.get("Text", node.text or "")
                blocks.append({"section": section, "kind": "field" if field else "text",
                               "text": text, **(position or {}), **({"attributes": attrs} if attrs else {})})
        else:
            for child in node:
                walk(child, section, position)
        if len(blocks) > MAX_BLOCKS:
            raise ValueError("too_many_document_blocks")

    for section, node in sections.items():
        walk(node, section)
    return blocks


def _html_blocks(root):
    blocks = []
    buffer = []
    table_count = 0
    boundaries = {"p", "div", "section", "article", "header", "footer", "li", "blockquote",
                  "h1", "h2", "h3", "h4", "h5", "h6", "br", "pre", "dt", "dd"}
    def hidden(node):
        style = "".join((node.get("style") or "").lower().split())
        return (_tag(node) in {"", "script", "style", "head", "template", "noscript"}
                or "hidden" in node.attrib or node.get("aria-hidden") == "true"
                or "display:none" in style or "visibility:hidden" in style)
    def flush():
        value = " ".join("".join(buffer).split())
        buffer.clear()
        if value:
            blocks.append({"section": "body", "kind": "text", "text": value})
    def visit(node, table=None, cell=None):
        nonlocal table_count
        if hidden(node):
            return
        name = _tag(node)
        if name == "table":
            if cell is None:
                flush()
            table_count += 1
            table = {"number": table_count, "row": 0, "column": 0}
            cell = None
        if name == "tr" and table is not None:
            table.update(row=table["row"] + 1, column=0)
        if name in {"td", "th"} and table is not None:
            table["column"] += 1
            cell = []
            block = {"section": "body", "kind": "cell", "table": table["number"],
                     "row": max(1, table["row"]), "column": table["column"], "text": ""}
            blocks.append(block)
            for attr in ("rowspan", "colspan"):
                if node.get(attr):
                    block[attr] = node.get(attr)[:16]
        if name in {"input", "textarea", "select"}:
            field_type = (node.get("type") or name).lower()
            if field_type in {"hidden", "password", "file"}:
                return
            if cell is None:
                flush()
            if name == "select":
                options = list(node.iter("option"))
                selected = [o for o in options if "selected" in o.attrib]
                if not selected and "multiple" not in node.attrib:
                    selected = options[:1]
                value = " ".join("".join(o.itertext()) for o in selected)
            elif name == "textarea":
                value = "".join(node.itertext())
            else:
                value = node.get("value", "")
            attrs = {k: node.get(k, "")[:256] for k in ("name", "type", "readonly", "required", "checked")
                     if k in node.attrib}
            pos = ({"table": table["number"], "row": table["row"], "column": table["column"]}
                   if table and cell is not None else {})
            blocks.append({"section": "body", "kind": "field", "text": value, "attributes": attrs, **pos})
            if cell is not None:
                cell.append(value)
            return
        if name in boundaries:
            if cell is None:
                flush()
            else:
                cell.append(" ")
        target = buffer if cell is None else cell
        if node.text and (table is None or cell is not None):
            target.append(node.text)
        for child in node:
            visit(child, table, cell)
            if child.tail and (table is None or cell is not None):
                target.append(child.tail)
        if name in {"td", "th"} and table is not None:
            block["text"] = " ".join("".join(cell).split())
        elif name in boundaries and cell is None:
            flush()
        if len(blocks) > MAX_BLOCKS:
            raise ValueError("too_many_document_blocks")

    visit(root)
    flush()
    return blocks


class SelectedExport:
    """Only the GUI or the stdio launcher can select a file. The MCP method accepts an opaque ID."""
    def __init__(self):
        self._lock = Lock()
        self._selection = None

    def clear(self):
        with self._lock:
            self._selection = None

    def open(self, path):
        from lxml import etree
        target = Path(path)
        suffix = target.suffix.lower()
        if suffix not in {".xml", ".html", ".htm"} or not target.is_file():
            raise ValueError("select_html_or_xml_file")
        with target.open("rb") as src:
            raw = src.read(MAX_EXPORT_BYTES + 1)
        if len(raw) > MAX_EXPORT_BYTES:
            raise ValueError("export_size_limit")
        if suffix == ".xml":
            parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
            root = etree.fromstring(raw, parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError("xml_doctype_unsupported")
            blocks, fmt = _xml_blocks(root), "dcwriter_xml"
        else:
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                data = raw.decode("utf-16").encode("utf-8")
                encoding = "utf-8"
            else:
                data = raw
                match = re.search(br"<meta\b[^>]{0,400}\bcharset\s*=\s*['\"]?([a-zA-Z0-9._-]+)", raw[:8192], re.I)
                encoding = match[1].decode("ascii") if match and not raw.startswith(b"\xef\xbb\xbf") else "utf-8"
            root = etree.fromstring(data, etree.HTMLParser(no_network=True, encoding=encoding))
            if root is None:
                raise ValueError("empty_html_export")
            blocks, fmt = _html_blocks(root), "html_export"
        descriptor = {"document_id": uuid4().hex, "name": target.name, "format": fmt,
                      "sections": dict(Counter(b["section"] for b in blocks)),
                      "kinds": dict(Counter(b["kind"] for b in blocks))}
        with self._lock:
            self._selection = descriptor, blocks
        return descriptor.copy()

    def read_export(self, document_id: str | None = None, section: str | None = None,
                    kind: Literal["text", "cell", "field"] | None = None, table: int | None = None,
                    row: int | None = None, column: int | None = None, offset: int = 0,
                    char_offset: int = 0, limit: int = 12, max_chars: int = 2000) -> dict[str, Any]:
        """Describe the selected local export, then pass its document_id to page through text, fields or table cells (1-based coordinates). No paths accepted."""
        with self._lock:
            selection = self._selection
        if selection is None:
            return {"status": "no_export_selected"}
        descriptor, blocks = selection
        if document_id is None:
            return {"status": "selected", **descriptor, "content_trust": "untrusted_observed_data"}
        if document_id != descriptor["document_id"]:
            return {"status": "selection_changed"}
        if min(offset, char_offset) < 0 or not 1 <= limit <= 50 or not 1 <= max_chars <= 8192:
            raise ValueError("invalid_export_page")
        if any(n is not None and n < 1 for n in (table, row, column)):
            raise ValueError("table_coordinates_start_at_one")
        criteria = {"section": section, "kind": kind, "table": table, "row": row, "column": column}
        matches = [b for b in blocks if all(v is None or b.get(k) == v for k, v in criteria.items())]
        if char_offset and (offset >= len(matches) or char_offset >= len(matches[offset]["text"])):
            raise ValueError("invalid_character_offset")
        result = []
        available = max_chars
        index = offset
        while index < len(matches) and len(result) < limit and available > 0:
            block = matches[index]
            value = block["text"]
            text = value[char_offset:char_offset + available]
            result.append({**block, "text": text, "char_offset": char_offset})
            available -= len(text)
            char_offset += len(text)
            if char_offset < len(value):
                break
            index += 1
            char_offset = 0
        next_page = {"offset": index, "char_offset": char_offset} if index < len(matches) else None
        return {"status": "observed", "document_id": document_id, "source": descriptor["format"],
                "matching_count": len(matches), "blocks": result, "next": next_page,
                "content_trust": "untrusted_observed_data"}
