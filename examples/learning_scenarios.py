"""Independent truth labels and scoring for the owned multi-application UI fixtures."""
from collections import Counter, defaultdict


def page(title, *commands, **options):
    return dict(title=title, buttons=[dict(id=key, label=label, destination=dest)
                                      for key, label, dest in commands], **options)


def specifications():
    # The title and the semantic view key are for the test application only.
    # The recorder receives its PID, never this definition or its event log.
    return {
        "Orders": {
            "home": page("Order desk", ("orders", "Browse orders", "list"),
                         ("recent", "Recent orders", "list"), ("search", "Find an order", "find"),
                         ("options", "Preferences", "settings"), backgroundVia="ok", backgroundTo="detail"),
            "list": page("Orders", ("details", "View order", "detail"), ("close", "Close list", "home")),
            "detail": page("Order summary", ("print", "Print preview", "preview"),
                           ("close", "Return to list", "list")),
            "preview": page("Preview", ("dismiss", "Close preview", "@back"), modal=True),
            "find": page("Search", ("apply", "Run search", "busy"), ("quit", "Cancel search", "home"), edit=True),
            "busy": page("Searching", ("abort", "Cancel request", "home"), delay=480, after="results"),
            "results": page("Search results", ("reset", "Clear results", "find"),
                            ("home", "Exit results", "home")),
            "settings": page("Preferences", ("ok", "Apply preferences", "home")),
        },
        "Stock": {
            "home": page("Stock manager", ("catalog", "Inventory", "list"),
                         ("new", "Receive stock", "entry"), ("history", "Movements", "history")),
            "list": page("Current stock", ("item", "Show item", "item"), ("back", "Back to stock", "home")),
            "item": page("Item details", ("audit", "Check quantity", "check"), ("back", "Return to inventory", "list")),
            "check": page("Check quantity", ("ok", "Finish audit", "@back"), modal=True),
            "entry": page("New receipt", ("submit", "Save receipt", "flash"),
                          ("cancel", "Discard receipt", "home"), edit=True),
            "flash": page("Receipt staged", ("review", "Review receipt", "entry"), delay=44, after="done"),
            "done": page("Receipt accepted", ("close", "Finish receipt", "home")),
            "history": page("Movements", ("return", "Close movements", "home")),
        },
        "Notes": {
            "home": page("Notebook", ("work", "Work notes", "work"), ("local", "Personal notes", "personal"),
                         ("new", "Create note", "edit"), ("tags", "Tags", "tags")),
            # Identical controls, different static headings. A structural match alone cannot tell them apart.
            "work": page("Work notes", ("return", "Close notebook", "home")),
            "personal": page("Personal notes", ("return", "Close notebook", "home")),
            "edit": page("New note", ("preview", "Preview note", "review"), ("cancel", "Discard note", "home"), edit=True),
            "review": page("Note preview", ("done", "Finish note", "home")),
            "tags": page("Tags", ("close", "Close tags ({n})", "home")),
        },
        "Outside": {
            "home": page("Excluded", ("skip", "Unlisted action", "other")),
            "other": page("Unlisted page", ("close", "Unlisted close", "home")),
        }
    }


# Each row starts a fresh foreground segment. Orders refreshes from home to detail once
# while another application is active. That hidden transition must never be learned.
STEPS = (
    ("Orders", "orders details print dismiss close close"),
    ("Stock", "catalog item audit ok back back"),
    ("Notes", "new preview done tags close"),
    ("Outside", "skip close"),
    ("Stock", "new submit close history return"),
    ("Orders", "recent details close close search apply reset quit options ok"),
    ("Notes", "work return local return tags close"),
    ("Stock", "new cancel catalog back"),
    ("Orders", "close close search apply home"),
    ("Notes", "new cancel"),
)


def signature(labels):
    return tuple(sorted(labels))


def _pair(edge):
    return " -> ".join(edge)


def score(segments, pages):
    """Only credit an unambiguous semantic endpoint and a genuinely observed pair. Count repeated visits too."""
    truth = defaultdict(set)
    expected_pages, expected_pairs, expected_routes = Counter(), Counter(), Counter()
    for segment in segments:
        previous = None
        for event in segment:
            name = event["page"]
            expected_pages[name] += 1
            truth[signature((c["id"], c["label"]) for c in event["commands"])].add(name)
            if previous is not None:
                src = previous["page"]
                expected_pairs[src, name] += 1
                trigger = next((c["id"] for c in previous["commands"] if c["id"] == event["via"]), None)
                if trigger is not None:
                    expected_routes[src, name, trigger] += 1
            previous = event

    observed, observed_pairs, observed_routes = Counter(), Counter(), Counter()
    matches, split = {}, Counter()
    reviews = defaultdict(list)
    collisions, unknown, unresolved_edges, missing_commands = set(), [], 0, 0
    for pid, page_info in pages.items():
        # Every fixture button has an AutomationId. Localized caption-bar buttons do not.
        labels = signature((f["automation_id"], f.get("name", "")) for f in page_info["fields"]
                           if f["role"] == "Button" and f.get("automation_id") for _ in range(f["count"]))
        matched = truth.get(labels, set())
        for flag in page_info.get("review", {}):
            reviews[flag].append(" / ".join(sorted(matched)) or "?")
        if len(matched) == 1:
            name = next(iter(matched))
            matches[pid] = name
            split[name] += 1
            observed[name] += page_info["page"]["visits"]
        elif matched:
            collisions.add(tuple(sorted(matched)))
        else:
            unknown.append(list(labels))
    for dest, page_info in pages.items():
        for incoming in page_info["incoming"]:
            src = incoming["from"]
            n = incoming["visits"]
            if src not in matches or dest not in matches:
                unresolved_edges += n
                continue
            pair = matches[src], matches[dest]
            observed_pairs[pair] += n
            via = incoming.get("via") or {}
            if incoming.get("command_observed") and (via.get("automation_id") or via.get("name")):
                observed_routes[(*pair, via.get("automation_id") or via["name"])] += n
            else:
                missing_commands += n
    ambiguous = set().union(*collisions)
    missed = sorted(set(expected_pages) - set(observed) - ambiguous)

    def metric(expected, seen):
        shared = expected & seen
        return dict(expected=len(expected), matched=len(shared), expected_visits=expected.total(),
                    matched_visits=shared.total(), recorded_visits=seen.total(),
                    extra_visits=(seen-expected).total())

    bad = sorted(_pair(edge) for edge in set(observed_pairs) - set(expected_pairs))
    wrong = sorted(_pair((a, b)) + " via " + trigger for a, b, trigger in set(observed_routes)-set(expected_routes))
    return dict(pages=metric(expected_pages, observed), pairs=metric(expected_pairs, observed_pairs),
                commands=metric(expected_routes, observed_routes), missed_pages=missed,
                merged_groups=[list(x) for x in sorted(collisions)],
                split_pages={k: v for k, v in split.items() if v > 1}, unmatched_nodes=unknown,
                review_flags={key: sorted(values) for key, values in sorted(reviews.items())},
                absent_pairs=sorted(_pair(e) for e in set(expected_pairs) - set(observed_pairs)),
                unexpected_pairs=bad, unexpected_commands=wrong,
                unresolved_endpoint_visits=unresolved_edges, unnamed_trigger_visits=missing_commands,
                graph_nodes=len(pages), graph_route_groups=sum(len(v["incoming"]) for v in pages.values()),
                graph_page_visits=sum(v["page"]["visits"] for v in pages.values()),
                truth_page_counts=dict(sorted(expected_pages.items())),
                mapped_page_counts=dict(sorted(observed.items())),
                truth_pair_counts={_pair(k):v for k,v in sorted(expected_pairs.items())},
                mapped_pair_counts={_pair(k):v for k,v in sorted(observed_pairs.items())},
                missing_named_commands=sorted(_pair([a, b]) + " via " + trigger
                                              for a,b,trigger in set(expected_routes)-set(observed_routes)))


def summary(reports):
    result = {key: {field: sum(r[key][field] for r in reports.values())
                    for field in ("expected", "matched", "expected_visits", "matched_visits", "recorded_visits",
                                  "extra_visits")}
              for key in ("pages", "pairs", "commands")}
    for key in ("graph_nodes", "graph_route_groups", "graph_page_visits", "unresolved_endpoint_visits",
                "unnamed_trigger_visits"):
        result[key] = sum(row[key] for row in reports.values())
    for key in ("merged_groups", "missed_pages", "split_pages", "unmatched_nodes", "unexpected_pairs",
                "unexpected_commands"):
        result[key] = sum(len(row[key]) for row in reports.values())
    return result
