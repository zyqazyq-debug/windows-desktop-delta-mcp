"""Check WPF rich text paging, snapshot search and a scoped re-read via packaged read-only MCP."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .run_query_smoke import compile_wpf
    from .run_mcp_read_smoke import NATIVE_TEXT
    from .run_upgrade_smoke import service, app, events, require
else:
    from run_query_smoke import compile_wpf
    from run_mcp_read_smoke import NATIVE_TEXT
    from run_upgrade_smoke import service, app, events, require


def exercise(exe, root):
    fixture, folder = root / "Report.exe", root / "report"
    compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
    with service(exe, root / "profile", readonly=True) as reader, app(fixture, folder, "preview-rich") as w:
        view = reader.tool("inspect_window", **w, limit=1, include_metrics=True)
        first = view["observation_id"]
        docs = reader.tool("find_controls", observation_id=first, role="Document")
        require(docs["matching_count"] == 1, "WPF document missing", docs)
        selected = docs["elements"][0]["id"]
        button = reader.tool("find_controls", observation_id=first, role="Button", query="Review report", exact=True)
        require(button["matching_count"] == 1, "cannot find element beyond first result")
        parts, cursor = [], {}
        while True:
            page = reader.tool("read_element_text", observation_id=first, element_id=selected, limit=177, **cursor)
            require(page.get("status") == "observed" and not page["capture_limit_reached"], "missing text", page)
            if cursor:
                require(page["text_id"] == cursor["text_id"], "text changed between pages")
            parts.append(page["text"])
            if page["next_offset"] is None:
                break
            require(len(parts) <= 20, "too many pages")
            cursor = {"text_id": page["text_id"], "offset": page["next_offset"]}
        text = "".join(parts).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        require(text == NATIVE_TEXT.replace("\r\n", "\n") and len(parts) > 1, "paragraphs differ", len(text))
        branch = reader.tool("inspect_window", **w, observation_id=first, live_root_id=selected, include_metrics=True)
        require(branch.get("scope") == "subtree" and branch["action_snapshot"] is False, "subtree unavailable", branch)
        delta = reader.tool("inspect_window", **w, since_version=branch["version"], include_metrics=True)
        require(delta["mode"] == "delta" and not delta["upserted"] and not delta["removed_ids"],
                "subtree did not settle", delta)
        require(not events(folder), "read issued an action")
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "source": page["source"],
            "characters": len(text), "paragraphs": len(text.splitlines()), "pages": len(parts),
            "baseline_nodes": view["metrics"]["nodes_visited"], "branch_nodes": branch["metrics"]["nodes_visited"],
            "unchanged_delta": True, "action_count": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Reading-") as tmp:
        report = exercise(args.exe.resolve(strict=True), Path(tmp))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
