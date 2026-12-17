"""A bounded, transactional SQLite graph for one application on this machine."""
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
import re
from time import time_ns

from .entry_context import entry_key
from .models import digest


MAX_PAGES, MAX_EDGES, MAX_FIELDS = 1024, 8192, 256
MAX_PATTERNS = 4096
MAX_CONTEXTS = 8192
EVIDENCE_PRIORITY = ("invoke_observed", "pointer_observed", "menu_observed", "focus_observed", "window_sequence")
_COUNTER = re.compile(r"\s*(?:\(\d{1,9}\)|（\d{1,9}）|\[\d{1,9}\])$")


def _counter_family(row):
    """A review hint only. Never weaken the page ID or a verified selector."""
    items = json.loads(row["fields"])
    changed = False
    for item in items:
        if item.get("role") not in {"Button", "MenuItem", "TabItem"} or not item.get("automation_id"):
            continue
        label = item.get("name", "")
        base = _COUNTER.sub("", label)
        if base and base != label:
            item["name"] = base
            changed = True
    if changed:
        return digest([row["window_class"], row["owned_window"], items])
    return None


@dataclass
class _Review:
    pages: dict
    routes: dict
    commands: dict
    counters: dict = field(default_factory=dict)
    matched: set = field(default_factory=set)


def _review_routes(rows):
    """Flag A → C when the same A command also leads to B and B → C has no command.

    This can be a real branch. Keep both observations and ask for review before drafting.
    Never combine different triggers, applications, or actual manual B → C paths.
    """
    flags = defaultdict(dict)
    names, destinations = defaultdict(set), defaultdict(set)
    silent, manual = defaultdict(set), defaultdict(set)
    for row in rows:
        via = json.loads(row["via"]) or {}
        source, dest = row["src"], row["dest"]
        if row["seen"]:
            manual[dest].add(source)
        elif row["sequence"] and not via:
            silent[dest].add(source)
        if row["seen"] and (via.get("automation_id") or via.get("name")):
            names[source, dest].add(row["via"])
            destinations[source, row["via"]].add(dest)
        else:
            flags[dest]["unconfirmed_entry"] = True
    for (_, dest), commands in names.items():
        if len(commands) > 1:
            flags[dest]["multiple_entries"] = True
    for dest, sources in silent.items():
        sources.difference_update(manual.get(dest, ()))
    direct, suspect = {}, {}
    for (source, via), targets in destinations.items():
        if len(targets) < 2:
            continue
        intermediates = set()
        for dest in targets:
            if dest not in silent:
                continue
            middle = (silent[dest] & targets) - {source, dest}
            if middle:
                flags[dest]["possible_skipped_page"] = True
                direct[source, dest, via] = tuple(sorted(middle)[:4])
                intermediates.update(middle)
        if intermediates:
            suspect[source, digest(json.loads(via))] = tuple(sorted(intermediates)[:4])
    return _Review(flags, direct, suspect)


class MapStore:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, timeout=3, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self._totals = None
        self._review_cache = None
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2):
                    raise ValueError("unsupported_page_map_version")
                if version == 0:
                    self.db.execute("""CREATE TABLE pages (
                        page_id TEXT PRIMARY KEY, window_class TEXT NOT NULL, owned_window INTEGER NOT NULL,
                        field_count INTEGER NOT NULL, fields TEXT NOT NULL, visits INTEGER NOT NULL)""")
                    self.db.execute("""CREATE TABLE edges (
                        src TEXT REFERENCES pages, dest TEXT REFERENCES pages, evidence TEXT NOT NULL,
                        via TEXT NOT NULL, visits INTEGER NOT NULL, PRIMARY KEY(src,dest,evidence,via))""")
                    self.db.execute("CREATE TABLE state (revision INTEGER NOT NULL, limited INTEGER NOT NULL)")
                    self.db.execute("INSERT INTO state VALUES (0,0)")
                    self.db.execute("PRAGMA user_version=1")
                if version < 2:
                    self.db.execute("""CREATE TABLE patterns (
                        id TEXT PRIMARY KEY, trajectory TEXT NOT NULL, length INTEGER NOT NULL,
                        visits INTEGER NOT NULL)""")
                    self.db.execute("PRAGMA user_version=2")
                # Auxiliary tables keep the v2 graph readable by earlier builds. Old rows have no invented time.
                self.db.execute("""CREATE TABLE IF NOT EXISTS page_seen (
                    page_id TEXT PRIMARY KEY REFERENCES pages ON DELETE CASCADE, last_seen_ms INTEGER NOT NULL)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS route_seen (
                    src TEXT REFERENCES pages ON DELETE CASCADE, dest TEXT REFERENCES pages ON DELETE CASCADE,
                    via TEXT NOT NULL, last_seen_ms INTEGER NOT NULL, PRIMARY KEY(src,dest,via))""")
                self.db.execute("CREATE INDEX IF NOT EXISTS incoming_routes ON edges(dest,src,via)")
                # Supplemental, application-local observations only. No heading string, edit
                # value or additional command text. Older clients still see the v2 graph.
                self.db.execute("""CREATE TABLE IF NOT EXISTS route_contexts (
                    dest TEXT REFERENCES pages ON DELETE CASCADE, src TEXT REFERENCES pages ON DELETE CASCADE,
                    selector TEXT NOT NULL, source_entry TEXT NOT NULL, target_entry TEXT NOT NULL,
                    visits INTEGER NOT NULL, PRIMARY KEY(dest,src,selector,source_entry,target_entry))""")
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def clear(self, expected_revision):
        """Clear one paused application's map only if the reviewed revision is still current."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT revision FROM state").fetchone()[0] != expected_revision:
                return False
            self.db.execute("DELETE FROM patterns")
            self.db.execute("DELETE FROM edges")
            self.db.execute("DELETE FROM pages")
            self.db.execute("UPDATE state SET limited=0,revision=revision+1")
        return True

    def page_count(self):
        return self.db.execute("SELECT count(*) FROM pages").fetchone()[0]

    def _add_context(self, key):
        updated = self.db.execute("""UPDATE route_contexts SET visits=visits+1
            WHERE dest=? AND src=? AND selector=? AND source_entry=? AND target_entry=?""", key)
        if not updated.rowcount:
            if self.db.execute("SELECT count(*) FROM route_contexts").fetchone()[0] >= MAX_CONTEXTS:
                return False
            self.db.execute("INSERT INTO route_contexts VALUES (?,?,?,?,?,1)", key)
        return True

    def visit(self, page_id, window_class, owned, fields, previous, evidence, via, patterns=(), *,
              source_entry="", target_entry=""):
        stamp = time_ns() // 1_000_000
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            changed = self.db.execute("UPDATE pages SET visits=visits+1 WHERE page_id=?", (page_id,))
            limited = len(fields) > MAX_FIELDS
            if not changed.rowcount:
                if self.page_count() >= MAX_PAGES:
                    self.db.execute("UPDATE state SET limited=1,revision=revision+1 WHERE limited=0")
                    return False
                self.db.execute("INSERT INTO pages VALUES (?,?,?,?,?,1)", (page_id, window_class, int(owned),
                    len(fields), json.dumps(fields[:MAX_FIELDS], ensure_ascii=False)))
            self.db.execute("INSERT OR REPLACE INTO page_seen VALUES (?,?)", (page_id, stamp))
            # A different local process may have cleared its paused copy between our observations.
            if previous is not None and not self.db.execute("SELECT 1 FROM pages WHERE page_id=?", (previous,)).fetchone():
                previous, patterns = None, ()
            if previous is not None:
                key = (previous, page_id, evidence, json.dumps(via, sort_keys=True, ensure_ascii=False))
                updated = self.db.execute("""UPDATE edges SET visits=visits+1
                    WHERE src=? AND dest=? AND evidence=? AND via=?""", key)
                if not updated.rowcount:
                    if self.db.execute("SELECT count(*) FROM edges").fetchone()[0] < MAX_EDGES:
                        self.db.execute("INSERT INTO edges VALUES (?,?,?,?,1)", key)
                    else:
                        limited = True
                        key = None
                if key:
                    self.db.execute("INSERT OR REPLACE INTO route_seen VALUES (?,?,?,?)",
                                    (previous, page_id, key[3], stamp))
                    if source_entry or target_entry:
                        observed = (page_id, previous, digest(key[3]), source_entry, target_entry)
                        if not self._add_context(observed):
                            limited = True
            for trail in patterns:
                identity = digest(trail)
                updated = self.db.execute("UPDATE patterns SET visits=visits+1 WHERE id=?", (identity,))
                if not updated.rowcount:
                    if self.db.execute("SELECT count(*) FROM patterns").fetchone()[0] >= MAX_PATTERNS:
                        limited = True
                        break
                    self.db.execute("INSERT INTO patterns VALUES (?,?,?,1)",
                                    (identity, json.dumps(trail, ensure_ascii=False), len(trail)))
            self.db.execute("UPDATE state SET revision=revision+1,limited=max(limited,?)", (int(limited),))
        return True

    def candidates(self, app_id, minimum, offset, limit):
        from .workflow_learning import proposal

        with self.db:
            self.db.execute("BEGIN")
            revision, limited = self.db.execute("SELECT revision,limited FROM state").fetchone()
            patterns = [(json.loads(item["trajectory"]), item["visits"]) for item in self.db.execute(
                "SELECT trajectory,visits FROM patterns ORDER BY length DESC,visits DESC,id")]
            findings = self._review(revision) if patterns else None
            conflicts = findings.commands if findings else {}
            ambiguous = ({k for k, v in findings.pages.items() if v.get("distinct_entries")}
                         if findings else set())
            sources = {row["page_id"]: json.loads(row["fields"]) for row in self.db.execute(
                "SELECT page_id,fields FROM pages WHERE field_count<=? AND window_class!='#32770'", (MAX_FIELDS,))}
        outcomes = {}
        for trail, count in patterns:
            if len(trail) == 1:
                item = trail[0]
                group = outcomes.setdefault((item["src"], digest(item["via"])), {})
                dest = (item["dest"], item["scope"])
                group[dest] = max(group.get(dest, 0), count)
        values, seen = [], set()
        for trail, count in patterns:
            if count < minimum:
                continue
            suggestion = proposal(app_id, trail, count, sources, outcomes, limited=bool(limited),
                                  possible_skips=conflicts, ambiguous_entries=ambiguous)
            key = digest(suggestion.get("draft", trail))
            if key not in seen:
                values.append(suggestion)
                seen.add(key)
        return {"revision": revision, "limited": bool(limited), "count": len(values),
                "candidates": values[offset:offset+limit],
                "next_offset": offset + limit if offset + limit < len(values) else None}

    def _summary(self):
        revision, limited = self.db.execute("SELECT revision,limited FROM state").fetchone()
        if self._totals is not None and self._totals["revision"] == revision:
            return self._totals.copy()
        pages, visits = self.db.execute("SELECT COUNT(*),COALESCE(SUM(visits),0) FROM pages").fetchone()
        pairs = self.db.execute("SELECT COUNT(*) FROM (SELECT 1 FROM edges GROUP BY src,dest)").fetchone()[0]
        routes, transitions, commands = self.db.execute("""
            SELECT COUNT(*), COALESCE(SUM(n),0), COALESCE(SUM(named),0) FROM (
                SELECT sum(visits) AS n, max(CASE WHEN evidence IN ('invoke_observed','pointer_observed','menu_observed')
                    AND (coalesce(json_extract(via,'$.automation_id'),'')!=''
                      OR coalesce(json_extract(via,'$.name'),'')!='') THEN 1 ELSE 0 END) AS named
                FROM edges GROUP BY src,dest,via)""").fetchone()
        self._totals = dict(page_count=pages, page_visits=visits, pair_count=pairs, edge_count=routes,
                            transition_visits=transitions, named_routes=commands, unresolved_routes=routes-commands,
                            last_seen_ms=self.db.execute("SELECT MAX(last_seen_ms) FROM page_seen").fetchone()[0],
                            revision=revision, limited=bool(limited))
        return self._totals.copy()

    def _review(self, revision):
        if self._review_cache and self._review_cache[0] == revision:
            return self._review_cache[1]
        rows = self.db.execute("""
            SELECT src,dest,via,max(CASE WHEN evidence IN ('invoke_observed','pointer_observed','menu_observed')
                THEN 1 ELSE 0 END) AS seen, max(evidence='window_sequence') AS sequence
            FROM edges GROUP BY src,dest,via""")
        review = _review_routes(rows)
        for page_id, count in self.db.execute("""
                SELECT dest,count(DISTINCT target_entry) FROM route_contexts
                WHERE target_entry<>'' GROUP BY dest"""):
            review.matched.add(page_id)
            if count > 1:
                review.pages[page_id]["distinct_entries"] = count
        families = defaultdict(list)
        rows = self.db.execute("""SELECT page_id,fields,window_class,owned_window,visits FROM pages WHERE field_count<=?
            AND (instr(fields,'(') OR instr(fields,'（') OR instr(fields,']"'))
            ORDER BY rowid""", (MAX_FIELDS,))
        for row in rows:
            if key := _counter_family(row):
                families[key].append((row["page_id"], row["visits"]))
        for family_id, members in families.items():
            if len(members) > 1:
                ids, counts = zip(*members)
                group = {"family_id": family_id[:24], "variants": len(ids), "visits": sum(counts)}
                for pid in ids:
                    review.counters[pid] = group
                    review.pages[pid]["similar_counters"] = [other for other in ids[:5] if other != pid][:4]
        self._review_cache = revision, review
        return self._review_cache[1]

    def _entry_labels(self, page_id):
        keys = {row[0] for row in self.db.execute("""SELECT DISTINCT target_entry FROM route_contexts
            WHERE dest=? AND target_entry<>'' ORDER BY target_entry LIMIT 4""", (page_id,))}
        labels = {}
        for row in self.db.execute("SELECT DISTINCT via FROM edges WHERE dest=?", (page_id,)):
            name = (json.loads(row[0]) or {}).get("name")
            if name and (token := entry_key(page_id, name)) in keys:
                labels[token] = " ".join(name.split())[:40]
        return [{"entry_id": k, "command": labels[k]} for k in sorted(labels)]

    def read(self, page_id, offset, limit, include_labels=False, review=False):
        columns = ("page_id,window_class,owned_window,field_count,visits,"
                   "(SELECT last_seen_ms FROM page_seen WHERE page_seen.page_id=pages.page_id) AS last_seen_ms")
        def summary(row):
            data = {**dict(row), "owned_window": bool(row["owned_window"])}
            if review:
                data["review"] = {k: list(v) if isinstance(v, list) else v
                                  for k, v in findings.pages.get(row["page_id"], {}).items()}
                if group := findings.counters.get(row["page_id"]):
                    data["counter_family"] = group.copy()
                if include_labels and row["page_id"] in findings.matched:
                    data["entry_labels"] = self._entry_labels(row["page_id"])
            if include_labels and page_id is None:
                items = json.loads(data.pop("fields"))
                items.sort(key=lambda f: not f.get("automation_id"))
                labels = dict.fromkeys(" ".join(f["name"].split())[:32] for f in items
                                       if f.get("role") in ("Button", "MenuItem", "TabItem") and f.get("name"))
                data["command_labels"] = list(labels)[:2]
            return data
        with self.db:
            self.db.execute("BEGIN")
            result = self._summary()
            findings = self._review(result["revision"]) if review else None
            if page_id is None:
                if include_labels:
                    columns += ",fields"
                rows = self.db.execute(f"SELECT {columns} FROM pages ORDER BY rowid LIMIT ? OFFSET ?", (limit, offset))
                result["pages"] = [summary(row) for row in rows]
                total = result["page_count"]
            else:
                page = self.db.execute(f"SELECT {columns},fields FROM pages WHERE page_id=?", (page_id,)).fetchone()
                if page is None:
                    return {**result, "status": "page_missing"}
                result["page"] = summary(page)
                fields = json.loads(result["page"].pop("fields"))
                result["fields"] = fields[offset:offset+limit]
                rows = self.db.execute("""SELECT src,group_concat(evidence) AS signals,via,sum(visits) AS visits,
                    (SELECT last_seen_ms FROM route_seen s WHERE s.src=edges.src AND s.dest=edges.dest
                        AND s.via=edges.via) AS last_seen_ms FROM edges
                    WHERE dest=? GROUP BY src,via ORDER BY min(rowid) LIMIT ? OFFSET ?""", (page_id, limit, offset))
                result["incoming"] = []
                for row in rows:
                    signals = row["signals"].split(",")
                    primary = next((s for s in EVIDENCE_PRIORITY if s in signals), signals[0])
                    via = json.loads(row["via"])
                    named = bool(primary in EVIDENCE_PRIORITY[:3] and via and (via.get("automation_id") or via.get("name")))
                    result["incoming"].append({"from": row["src"], "evidence": primary, "signals": sorted(signals),
                                               "via": via, "command_observed": named, "last_seen_ms": row["last_seen_ms"],
                                               "visits": row["visits"]})
                    if findings:
                        contexts = self.db.execute("""SELECT source_entry,target_entry,visits
                            FROM route_contexts WHERE dest=? AND src=? AND selector=?
                            ORDER BY visits DESC,source_entry,target_entry LIMIT 9""",
                            (page_id, row["src"], digest(row["via"]))).fetchall()
                        if contexts:
                            result["incoming"][-1]["entry_contexts"] = [
                                {k: v for k, v in dict(c).items() if v} for c in contexts[:8]]
                            if len(contexts) > 8:
                                result["incoming"][-1]["more_entry_contexts"] = True
                    if findings and (middle := findings.routes.get((row["src"], page_id, row["via"]))):
                        result["incoming"][-1]["possible_intermediate_pages"] = list(middle)
                routes = self.db.execute("SELECT count(*) FROM (SELECT 1 FROM edges WHERE dest=? GROUP BY src,via)", (page_id,))
                total = max(len(fields), routes.fetchone()[0])
            result["next_offset"] = offset+limit if offset+limit < total else None
            return result
