"""Measure the synthetic payloads written by run_task_server_smoke.py --samples FILE."""

import argparse
import json
from pathlib import Path

import tiktoken


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.samples.read_text(encoding="utf-8"))
    encoder = tiktoken.get_encoding("o200k_base")
    stats = {}
    for name, value in data.items():
        if name in ("read_only", "full", "tasks"):
            value = [{k: t[k] for k in ("name", "description", "inputSchema")} for t in value]
        compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        stats[name] = {"bytes": len(compact.encode("utf-8")), "tokens": len(encoder.encode_ordinary(compact))}
    report = {"encoding": "o200k_base", "format": "compact UTF-8 JSON",
              "tools_include": ["name", "description", "inputSchema"], "captures": stats}
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
