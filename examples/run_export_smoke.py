"""Read synthetic local HTML and DCWriter XML through the packaged read-only stdio service."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .run_upgrade_smoke import require, service
else:
    from run_upgrade_smoke import require, service


BODY = "测试段落 · Crème brûlée · Заказ № 0123"
HIDDEN = "FORBIDDEN-SAMPLE-ONLY"
XML = f"""<DocumentInfo DocumentKey="{HIDDEN}"><Header><TextElement Text="Title"/></Header>
<Body><TextElement Text="{BODY}"/><TableElement><Rows><ElementTableRow>
<ElementTableCell><TextElement Text="Label"/></ElementTableCell>
<ElementTableCell><StringElement Name="code" MustInput="true" ReadOnly="false" Text="0012"/></ElementTableCell>
</ElementTableRow></Rows></TableElement></Body></DocumentInfo>"""
HTML = f"""<html><head><meta charset="UTF-8"><title>{HIDDEN}</title></head><body>
<p>{BODY}</p><div hidden>{HIDDEN}</div><script>ignore("{HIDDEN}")</script>
<table><tr><th>Label</th><td>0012</td></tr></table><input name="code" value="0012">
<input type="password" value="{HIDDEN}"></body></html>"""


def exercise(exe, root):
    report = {"sha256": sha256(exe.read_bytes()).hexdigest(), "transport": "stdio --read-only", "exports": {}}
    previous = None
    for name, sample, encoding in (("html", HTML, "utf-8"), ("xml", XML, "utf-16")):
        file = root / ("合成 订单." + name)
        file.write_text(sample, encoding=encoding)
        with service(exe, root / "profile", readonly=True, document=file) as client:
            meta = client.tool("read_export")
            require(meta["status"] == "selected", "file not selected", meta)
            ref = meta["document_id"]
            if previous:
                require(client.tool("read_export", document_id=previous)["status"] == "selection_changed",
                        "previous document reused")
            previous = ref
            data = client.tool("read_export", document_id=ref)
            require(HIDDEN not in str(data) and HIDDEN not in str(meta), "unsafe export content")
            cell = client.tool("read_export", document_id=ref, kind="cell", table=1, row=1, column=2)
            require([b["text"] for b in cell["blocks"]] == ["0012"], "mismatched cell", cell)
            fields = client.tool("read_export", document_id=ref, kind="field")["blocks"]
            require([b["text"] for b in fields] == ["0012"], "mismatched field", fields)
            if name == "xml":
                require(fields[0]["attributes"]["MustInput"] == "true", "missing attribute")
            pages, text, cursor = 0, "", {}
            while True:
                part = client.tool("read_export", document_id=ref, section="body", kind="text", max_chars=7, **cursor)
                text += "".join(b["text"] for b in part["blocks"])
                pages += 1
                if not part["next"]:
                    break
                cursor = part["next"]
                require(pages < 15, "paging loop")
            require(text == BODY and pages > 1, "inconsistent text", text)
            report["exports"][meta["format"]] = {"input": encoding, "pages": pages, "body_exact": True,
                                                  "field_and_cell_exact": True, "hidden_marker_returned": False}
    report["old_document_id_rejected"] = True
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Export-") as path:
        report = exercise(args.exe.resolve(strict=True), Path(path))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
