"""Supplementary, fixture-only scoring. Never change the historical structural score.

The recorder sees no truth definitions or event log. This scorer runs *after* collecting
the map, resolves a collision only through observed context records, and never allocates
visits to an endpoint by the incoming button alone.
"""
from collections import Counter, defaultdict

from .learning_scenarios import signature


def reviewed(segments, pages, spec):
    truth = defaultdict(set)
    expected = [Counter(), Counter(), Counter()]
    for segment in segments:
        prev = None
        for step in segment:
            name = step["page"]
            truth[signature((c["id"], c["label"]) for c in step["commands"])].add(name)
            expected[0][name] += 1
            if prev:
                pair = (prev["page"], name)
                expected[1][pair] += 1
                if any(c["id"] == step["via"] for c in prev["commands"]):
                    expected[2][(*pair, step["via"])] += 1
            prev = step

    observed = [Counter(), Counter(), Counter()]
    direct, contexts = {}, {}
    ambiguous = set()
    confirmed_entries = 0
    for pid, data in pages.items():
        buttons = signature((f["automation_id"], f.get("name", "")) for f in data["fields"]
                            if f["role"] == "Button" and f.get("automation_id") for _ in range(f["count"]))
        names = truth.get(buttons, set())
        if len(names) == 1:
            direct[pid] = next(iter(names))
            observed[0][direct[pid]] += data["page"]["visits"]
        elif len(names) > 1 and data["review"].get("distinct_entries", 0) > 1:
            # Require a reversible token-to-heading assignment from actual matched
            # arrivals. Duplicate titles or contradictory matches are not credited.
            candidates = defaultdict(set)
            for edge in data["incoming"]:
                label = (edge.get("via") or {}).get("name")
                if not edge["command_observed"] or not label:
                    continue
                for item in edge.get("entry_contexts", ()):
                    token = item.get("target_entry")
                    if token:
                        candidates[token].add(label)
            for token, labels in candidates.items():
                matches = [n for n in names if spec[n]["title"] in labels]
                if len(labels) == len(matches) == 1:
                    contexts[pid, token] = matches[0]
                else:
                    ambiguous.add((pid, token))

    unresolved = 0
    for pid, data in pages.items():
        arrivals = 0
        for edge in data["incoming"]:
            source = edge["from"]
            rows = list(edge.get("entry_contexts", ()))
            other = edge["visits"] - sum(item["visits"] for item in rows)
            if other < 0:
                raise ValueError("context counts exceed observed route visits")
            if other:
                rows.append({"visits": other})
            for row in rows:
                n = row["visits"]
                if row.get("target_entry"):
                    confirmed_entries += n
                a = direct.get(source) or contexts.get((source, row.get("source_entry")))
                b = direct.get(pid) or contexts.get((pid, row.get("target_entry")))
                if b and pid not in direct:
                    observed[0][b] += n
                    arrivals += n
                if not (a and b):
                    unresolved += n
                    continue
                observed[1][a, b] += n
                via = edge.get("via") or {}
                if edge["command_observed"] and (command := via.get("automation_id") or via.get("name")):
                    observed[2][a, b, command] += n
        if arrivals > data["page"]["visits"]:
            raise ValueError("context counts exceed observed page visits")

    result = dict(confirmed_entries=confirmed_entries, ambiguous_tokens=len(ambiguous),
                  resolved_pages=sorted(set(contexts.values())), unresolved_endpoint_visits=unresolved)
    for key, target, actual in zip(("pages", "pairs", "commands"), expected, observed):
        shared = target & actual
        result[key] = dict(matched=len(shared), expected=len(target), matched_visits=shared.total(),
                           expected_visits=target.total(), extra_visits=(actual-target).total())
    return result


def assess(episodes, maps, specs):
    apps = {name: reviewed(episodes[name], pages, specs[name]) for name, pages in maps.items()}
    result = {metric: {k: sum(item[metric][k] for item in apps.values())
                       for k in ("matched", "expected", "matched_visits", "expected_visits", "extra_visits")}
              for metric in ("pages", "pairs", "commands")}
    return {"method": "structure plus witnessed matching headings; historical route evidence only",
            "applications": apps, "summary": result}
