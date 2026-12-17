"""Refresh the embedded, offline example data in docs/learning-atlas.zh-CN.html.

This report has fixed labels for our synthetic windows. It never opens a local map database.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from .learning_scenarios import specifications


DOCS = Path(__file__).resolve().parents[1] / "docs"
SAMPLE = re.compile(r'(<script id="sample" type="application/json">)(.*?)(</script>)', re.S)
APPS = {name: set(config) for name, config in specifications().items() if name != "Outside"}


def number(n):
    if type(n) is not int or n < 0:
        raise ValueError("Invalid count")
    return n


def verified_counts(counts, names, pair=False):
    for k, v in counts.items():
        fields = k.split(" -> ")
        if len(fields) != (2 if pair else 1) or not all(n in names for n in fields):
            raise ValueError("Unknown fixture page")
        number(v)
    return counts


def data_point(record, clicks, elapsed):
    result = {}
    for key, names in APPS.items():
        data = record["applications"][key]
        truth = verified_counts(data["truth_page_counts"], names)
        observed = verified_counts(data["mapped_page_counts"], names)
        expected = verified_counts(data["truth_pair_counts"], names, True)
        edges = verified_counts(data["mapped_pair_counts"], names, True)
        merged = [n for group in data["merged_groups"] for n in group]
        if not all(n in names for n in merged):
            raise ValueError("Unexpected merged page")
        values = {field: [number(data[field][k]) for k in ("matched", "expected")]
                  for field in ("pages", "pairs", "commands")}
        if (values["pages"] != [len(truth.keys() & observed.keys()), len(truth)] or
                values["pairs"] != [len(expected.keys() & edges.keys()), len(expected)]):
            raise ValueError("Inconsistent application totals")
        result[key] = dict(truth=truth, observed=observed, expected=expected, edges=edges, merged=merged,
                           split=verified_counts(data["split_pages"], names), nodes=number(data["graph_nodes"]),
                           unknown=len(data["unmatched_nodes"]), **values)
    return dict(clicks=number(clicks), seconds=number(round(elapsed)), apps=result)


def build(base, study, device):
    if study["version"] != base["version"] or not re.fullmatch(
            r"[a-z0-9.]+", base["version"]):
        raise ValueError("Inconsistent report version")
    progress = study["progression"]
    timing = study["timing"]
    if not (progress["simulated_input"] and timing["simulated_input"] and len(progress["checkpoints"]) == 6):
        raise ValueError("Expected isolated observations")
    milestones = [data_point(c, c["clicks"], c["elapsed_seconds"]) for c in progress["checkpoints"]]
    result = dict(version=base["version"], stages=milestones, timing=[])
    if "dedicated_device" in study:
        physical = study["dedicated_device"]["run"]
        if (physical["simulated_input"] or physical["sha256"] != base["bootstrap"]["http"]["sha256"]
                or len(physical["checkpoints"]) != len(milestones)):
            raise ValueError("Expected an on-device study of the same binary")
        result["onsite"] = [data_point(c, c["clicks"], c["elapsed_seconds"]) for c in physical["checkpoints"]]
    for key in ("normal", "fast"):
        replay = base["isolated_replays"][key]
        if not replay["simulated_input"]:
            raise ValueError("Expected isolated replay")
        result[key] = data_point(replay, replay["total_clicks"], replay["active_seconds"])
    if not device and "dedicated_device" in base:
        device = base["dedicated_device"]["run"]
    if device:
        if device["simulated_input"] or device["sha256"] != base["bootstrap"]["http"]["sha256"]:
            raise ValueError("Expected a dedicated-device result for the same binary")
        result["device"] = data_point(device, device["total_clicks"], device["active_seconds"])
    for row in timing["rows"]:
        if row["framework"] not in {"WinForms", "WPF"}:
            raise ValueError("Unexpected framework")
        values = {k: number(row[k]) for k in ("delay_ms", "trials", "flash", "shortcuts", "arrived", "departed")}
        delays = [number(x) for x in row["elapsed_ms"]]
        if not delays or len(delays) != values["trials"]:
            raise ValueError("Inconsistent timing sample")
        result["timing"].append(dict(**values, system=row["framework"], low=min(delays), high=max(delays)))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=DOCS/"multi-app-results.json")
    parser.add_argument("--study", type=Path, default=DOCS/"multi-app-study.json")
    parser.add_argument("--device", type=Path, help="Optional output of run_learning_benchmark for this same EXE")
    parser.add_argument("--html", type=Path, default=DOCS/"learning-atlas.zh-CN.html")
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    doc = args.html.read_text(encoding="utf-8")
    data = build(read(args.base), read(args.study), read(args.device) if args.device else None)
    encoded = json.dumps(data, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    html, n = SAMPLE.subn(lambda x: x[1] + encoded + x[3], doc)
    if n != 1:
        raise ValueError("Expected one data block")
    args.html.write_bytes(html.encode("utf-8"))
    print("Report SHA-256", sha256(args.html.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
