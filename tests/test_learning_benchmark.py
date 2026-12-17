"""The observer never sees these labels. Test the independent scorer against known errors."""
import unittest
from collections import Counter, defaultdict

from examples.learning_scenarios import score, summary, specifications, STEPS


def row(page, *commands, via=""):
    return dict(page=page, commands=[{"id": k, "label": text} for k, text in commands], via=via)


def node(event, *edges, n=1):
    fields = [{"role": "Button", "automation_id": c["id"], "name": c["label"], "count": 1}
              for c in event["commands"]]
    fields.append({"role": "Button", "name": "System caption", "count": 1})
    incoming = [{"from": src, "visits": count, "command_observed": bool(command),
                 "via": {"automation_id": command}} for src, command, count in edges]
    return {"fields": fields, "incoming": incoming, "page": {"visits": n}}


class LearningScoreTests(unittest.TestCase):
    def test_alternate_entries_and_a_missing_transient_view(self):
        a = row("A", ("open", "Open"), ("other", "Alternate"))
        b = row("B", ("back", "Back"), via="open")
        quick = row("Flash", ("skip", "Skip"), via="other")
        pages = {"a": node(a, ("b", "back", 1), n=2),
                 "b": node(b, ("a", "open", 1), ("a", "other", 1), n=2)}
        result = score([[a, b, dict(a, via="back"), quick, dict(b, via="@timer")]], pages)
        self.assertEqual(result["missed_pages"], ["Flash"])
        self.assertEqual((result["pairs"]["expected"], result["pairs"]["matched"]), (4, 2))
        self.assertEqual(result["pairs"]["extra_visits"], 1)
        self.assertEqual(result["unexpected_commands"], ["A -> B via other"])
        self.assertEqual(result["commands"]["matched"], 2)
        self.assertEqual(result["absent_pairs"], ["A -> Flash", "Flash -> B"])
        self.assertFalse(result["unmatched_nodes"])

    def test_split_merge_wrong_link_and_no_credit_for_switches(self):
        a = row("A", ("open", "Open"))
        b = row("B", ("ok", "OK"), via="open")
        c = dict(b, page="C")
        tags1 = row("T", ("close", "Tags (1)"))
        tags2 = row("T", ("close", "Tags (2)"))
        pages = {"a": node(a), "b": node(b, ("a", "open", 2), n=2),
                 "t1": node(tags1, ("a", "open", 1)), "t2": node(tags2)}
        report = score([[a, b], [c], [tags1], [tags2]], pages)
        self.assertEqual(report["merged_groups"], [["B", "C"]])
        self.assertEqual(report["split_pages"], {"T": 2})
        self.assertEqual(report["pages"]["matched"], 2)
        self.assertEqual(report["unresolved_endpoint_visits"], 2)
        self.assertEqual(report["unexpected_pairs"], ["A -> T"])
        self.assertEqual(report["pairs"]["matched"], 0)
        self.assertEqual(report["pairs"]["expected"], 1)

    def test_all_fixture_paths_are_reachable_and_expected_totals_exclude_the_decoy(self):
        spec = specifications()
        current = dict.fromkeys(spec, "home")
        visits, segments = Counter(), defaultdict(list)
        for name, steps in STEPS:
            config = spec[name]
            page = current[name]
            rows, owner = [], None

            def event(view, via):
                visits[name, view] += 1
                commands = [(c["id"], c["label"].format(n=visits[name, view])) for c in config[view]["buttons"]]
                return row(view, *commands, via=via)

            rows.append(event(page, "@focus"))
            for key in steps.split():
                dest = next(c["destination"] for c in config[page]["buttons"] if c["id"] == key)
                if dest == "@back":
                    dest, owner = owner, None
                elif config[dest].get("modal"):
                    owner = page
                self.assertIn(dest, config)
                page = dest
                rows.append(event(page, key))
                if config[page].get("delay"):
                    page = config[page]["after"]
                    rows.append(event(page, "@timer"))
            view_config = config[page]
            current[name] = (view_config["backgroundTo"] if view_config.get("backgroundVia") == steps.split()[-1]
                             else page)
            segments[name].append(rows)
        self.assertTrue(all(page == "home" for page in current.values()))
        self.assertEqual({(n, p) for n, group in spec.items() for p in group}, set(visits))
        total = summary({n: score(group, {}) for n, group in segments.items() if n != "Outside"})
        self.assertEqual([total[k]["expected"] for k in ("pages", "pairs", "commands")], [22, 37, 36])
        self.assertEqual([total[k]["expected_visits"] for k in ("pages", "pairs", "commands")], [61, 52, 49])
