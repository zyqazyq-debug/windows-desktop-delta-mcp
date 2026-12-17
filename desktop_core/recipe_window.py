"""Inspect recipes, candidate workflows and local history without running desktop actions."""

from datetime import datetime
import json
import sqlite3
import tkinter as tk
from tkinter import messagebox, ttk

from .map_catalog import application_label
from .recipe_store import RecipeStore


_TABS = ("verified", "drafts", "history", "versions")
_COLUMNS = {
    "verified": (("name", 455), ("app", 156), ("steps", 80)),
    "drafts": (("command", 440), ("observations", 145), ("steps", 90)),
    "history": (("name", 240), ("result", 160), ("when", 150), ("elapsed", 110)),
    "versions": (("task", 290), ("page", 162), ("rule", 190)),
}
_STORAGE_ERRORS = (KeyError, OSError, sqlite3.Error, ValueError)


def _step_label(i, step, s):
    if step["op"] == "read_fields":
        plan = step["plan"]
        names = [item["key"] for item in [*plan.get("fields", []), *plan.get("tables", [])]]
        return f"{i}. {s['read_fields']} · {', '.join(names)}"
    target = step["target"]
    selector = target.get("name") or target.get("automation_id")
    if within := target.get("within"):
        selector = (within.get("name") or within.get("automation_id")) + " / " + selector
    if row := step.get("row_match"):
        selector = f"[{row['value_param']}] {selector}"
    if step.get("value_param"):
        selector += " ← " + step["value_param"]
    check = step.get("expect", {}).get("kind", "readback")
    operation = step.get("method") or step["op"]
    if routes := step.get("routes"):
        operation = "map_routes"
        selector = routes["command_name"] + " (" + ", ".join(s[k] for k in routes["order"]) + ")"
    if collision := step.get("expect", {}).get("collision"):
        selector += f" ({s['collision']} · {collision['policy_param']})"
    return f"{i}. {s[operation]} · {selector} → {s[check]}"


def _when(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M:%S") if ms else "—"


class RecipeWindow:
    def __init__(self, root, strings, store=None, atlas=None):
        self.store = store or RecipeStore()
        self.atlas = atlas
        self.offset, self.next_offset = 0, None
        self.window = tk.Toplevel(root)
        self.window.geometry("850x505")
        self.window.minsize(590, 340)
        self.window.bind("<Escape>", lambda _: self.window.destroy())
        self.window.bind("<F5>", lambda _: self.load(self.offset))
        frame = ttk.Frame(self.window, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.tabs = ttk.Notebook(frame)
        self.tabs.grid(row=0, column=0, sticky="nsew")
        style = ttk.Style(root)
        style.configure("Tasks.Treeview", rowheight=max(25, round(root.winfo_fpixels("20p"))))
        self.trees = {}
        for name, headers in _COLUMNS.items():
            page = ttk.Frame(self.tabs, padding=(6, 8, 6, 6))
            self.tabs.add(page, text=name)
            page.columnconfigure(0, weight=1)
            page.rowconfigure(0, weight=1)
            tree = ttk.Treeview(page, columns=[key for key, _ in headers[1:]],
                                style="Tasks.Treeview", selectmode="browse")
            tree.grid(row=0, column=0, sticky="nsew")
            for i, (key, width) in enumerate(headers):
                tree.column(key if i else "#0", width=width, minwidth=80 if i else 180,
                            anchor="w" if not i else "center", stretch=not i)
            for orient, command, row, col, sticky in (
                ("vertical", tree.yview, 0, 1, "ns"), ("horizontal", tree.xview, 1, 0, "ew")
            ):
                scroll = ttk.Scrollbar(page, command=command, orient=orient)
                scroll.grid(row=row, column=col, sticky=sticky)
                tree.configure(**{("y" if row == 0 else "x") + "scrollcommand": scroll.set})
            tree.bind("<<TreeviewOpen>>", self.expand)
            tree.bind("<<TreeviewSelect>>", self.select)
            self.trees[name] = tree
        self.tree = self.trees["verified"]
        self.status = ttk.Label(frame, anchor="w", justify="left", wraplength=790)
        self.status.grid(row=1, column=0, sticky="ew", pady=(10, 9))
        frame.bind("<Configure>", lambda e: self.status.configure(wraplength=max(250, e.width - 34)))
        bar = ttk.Frame(frame)
        bar.grid(row=2, column=0, sticky="ew")
        self.previous = ttk.Button(bar, width=3, command=lambda: self.load(max(0, self.offset - 20)))
        self.next = ttk.Button(bar, width=3, command=lambda: self.load(self.next_offset))
        self.reload = ttk.Button(bar, command=lambda: self.load(self.offset))
        self.copy = ttk.Button(bar, command=self.copy_id, width=0)
        self.extra = ttk.Button(bar, command=self.more, width=0)
        for button in (self.previous, self.next, self.reload):
            button.pack(side="left", padx=(0, 5))
        self.copy.pack(side="right")
        self.tabs.bind("<<NotebookTabChanged>>", self.switch)
        self.translate(strings)

    def switch(self, _event):
        name = _TABS[self.tabs.index("current")]
        if getattr(self, "tab", None) != name:
            self.load(0)

    def translate(self, strings):
        self.map_limited = strings["map_limited"]
        self.skip_label = strings["learning"]["possible_skipped_page"]
        self.distinct_label = strings["learning"]["distinct_entries"]
        self.s = strings["recipe_ui"]
        self.window.title(strings["recipes"])
        for i, (name, headers) in enumerate(_COLUMNS.items()):
            self.tabs.tab(i, text=self.s[name])
            for index, (key, _) in enumerate(headers):
                self.trees[name].heading(key if index else "#0", text=self.s[key])
        self.previous.configure(text=self.s["previous"], width=0)
        self.next.configure(text=self.s["next"], width=0)
        self.reload.configure(text=self.s["refresh"], width=0)
        self.clipboard_error = strings["clipboard_error"]
        self.load(self.offset)

    def load(self, offset):
        if offset is None:
            return
        self.tab = _TABS[self.tabs.index("current")]
        self.tree = self.trees[self.tab]
        self.offset, self.next_offset = offset, None
        self.tree.delete(*self.tree.get_children())
        self.items = {}
        self.details = {}
        self.hint = ""
        self.extra.pack_forget()
        self.extra.configure(state="disabled")
        if self.tab in ("history", "versions"):
            self.extra.configure(text=self.s["copy_evidence" if self.tab == "history" else "rollback"])
            self.extra.pack(side="right", padx=6)
        label = {"drafts": "copy_draft", "history": "copy_request"}.get(self.tab, "copy")
        self.copy.configure(state="disabled", text=self.s[label])
        try:
            getattr(self, "_load_" + self.tab)(offset)
        except _STORAGE_ERRORS:
            self.hint = self.s["error"]
        self.status.configure(text=self.hint)
        self.previous.configure(state="normal" if offset else "disabled")
        self.next.configure(state="normal" if self.next_offset is not None else "disabled")

    def _load_verified(self, offset):
        result = self.store.read_recipes(offset=offset, limit=20)
        self.next_offset = result["next_offset"]
        for item in result["recipes"]:
            key = item["recipe_id"]
            self.items[key] = item
            self.tree.insert("", "end", iid=key, text=item["name"], values=(item["app_id"][:12], item["steps"]))
            self.tree.insert(key, "end", iid=key + "-pending")
        self.hint = self.s["verified_hint" if self.items else "empty"]

    def _review_reason(self, item):
        if item["reason"] == "distinct_entries":
            return self.distinct_label
        if item["reason"] == "possible_skipped_page":
            return self.skip_label + " · " + ", ".join(k[:10] for k in item["possible_intermediate_pages"])
        return item["reason"]

    def _load_drafts(self, offset):
        source = ""
        self.draft_map_id = None
        if self.atlas and hasattr(self.atlas, "list_page_maps"):
            maps = self.atlas.list_page_maps(limit=100)
            app_id = maps.get("selected_app_id")
            source = next((application_label(r) for r in maps["applications"] if r["app_id"] == app_id), "")
            if getattr(self, "draft_app", None) != app_id:
                self.offset = offset = 0
            self.draft_app = app_id
            result = self.atlas.read_workflow_candidates(app_id=app_id, offset=offset, limit=20) if app_id else {}
        else:
            result = self.atlas.read_workflow_candidates(offset=offset, limit=20) if self.atlas else {}
        self.draft_map_id = result.get("map_id")
        self.next_offset = result.get("next_offset")
        for item in result.get("candidates", []):
            key = item["candidate_id"]
            self.items[key] = item
            draft = item.get("draft")
            title = draft["name"] if draft else self.s["needs_review"] + " · " + self._review_reason(item)
            self.tree.insert("", "end", iid=key, text=title,
                             values=(item["observations"], len(draft["steps"]) if draft else "—"))
            if draft:
                self.tree.insert(key, "end", iid=key + "-pending")
        self.hint = self.s["draft_hint" if self.items else "draft_empty"]
        if source:
            self.hint = source + " · " + self.hint
        if result.get("limited"):
            self.hint = self.map_limited + " · " + self.hint

    def _stats(self, data):
        summary = data["summary"]
        return self.s["stats"].format(n=summary["runs"], ok=summary["verified"], bad=summary["needs_review"],
                                       ms=summary["average_ms"] if summary["average_ms"] is not None else "—")

    def _load_history(self, offset):
        result = self.store.read_recipe_history(offset=offset, limit=20)
        self.next_offset = result["next_offset"]
        for item in result["recent"]:
            key = item["request_id"]
            self.items[key] = item
            outcome = self.s.get(item["status"], item["status"])
            label = item["name"] or item.get("recipe_id", key)[:12]
            elapsed = item.get("elapsed_ms")
            self.tree.insert("", "end", iid=key, text=label, values=(
                outcome, _when(item.get("started_ms")), f"{elapsed} ms" if elapsed is not None else "—"))
        self.hint = self._stats(result) if self.items else self.s["history_empty"]

    def _load_versions(self, offset):
        bindings, self.next_offset = self.store.list_bindings(offset, 20)
        for index, item in enumerate(bindings):
            key = "task-" + str(index)
            self.items[key] = item
            self.tree.insert("", "end", iid=key, text=item["task_key"],
                             values=(item["page_id"][:12], item["name"]))
            self.tree.insert(key, "end", iid=key + "-pending")
        self.hint = self.s["version_hint" if self.items else "versions_empty"]

    def expand(self, _event):
        key = self.tree.focus()
        if not key or not self.tree.exists(key + "-pending"):
            return
        try:
            if self.tab == "versions":
                self._versions(key)
                return
            recipe = (self.items[key]["draft"] if self.tab == "drafts" else
                      self.store.read_recipes(recipe_id=key)["definition"])
            self.tree.delete(key + "-pending")
            for i, step in enumerate(recipe["steps"], 1):
                row = self.tree.insert(key, "end", text=_step_label(i, step, self.s))
                for case in step.get("expect", {}).get("cases", []):
                    dest = self.s["end"] if case["next_step"] == "end" else case["next_step"]
                    self.tree.insert(row, "end", text=f"{case['name']} → {dest}", values=(case["page_id"][:12],))
        except _STORAGE_ERRORS:
            self.status.configure(text=self.s["error"])

    def _versions(self, key):
        item = self.items[key]
        scope = {name: item[name] for name in ("app_id", "task_key", "provider", "page_id")}
        data = self.store.read_variant_history(**scope, limit=100)
        if data["current"]["recipe_id"] != item["recipe_id"]:
            self.load(self.offset)
            self.status.configure(text=self.s["changed_elsewhere"])
            return
        self.tree.delete(key + "-pending")
        for change in data["changes"]:
            prior = change["prior_recipe_id"]
            label = self.store.read_recipes(recipe_id=prior)["definition"]["name"]
            node = self.tree.insert(key, "end", text=change["changed_utc"][:19].replace("T", " ") + " UTC",
                                    values=(prior[:12], label))
            self.details[node] = {**scope, "expected_recipe_id": item["recipe_id"],
                                  "expected_revision": data["current"]["revision"],
                                  "verification_request_id": change["prior_request_id"], "prior": prior}

    def _keys(self):
        selected = self.tree.selection()
        if not selected:
            return None, None
        key = selected[0]
        while self.tree.parent(key):
            key = self.tree.parent(key)
        return key, selected[0]

    def select(self, _event=None):
        if _event and _event.widget != self.tree:
            return
        key, row = self._keys()
        item = self.items.get(key)
        self.copy.configure(state="normal" if item and (self.tab != "drafts" or "draft" in item) else "disabled")
        self.extra.configure(state="disabled")
        if not item:
            self.status.configure(text=self.hint)
            return
        try:
            if self.tab == "verified":
                data = self.store.read_recipe_history(key, limit=1)
                detail = self.store.read_recipes(recipe_id=key)
                source = detail["definition"].get("source")
                origin = self.s.get(source, self.s["unspecified"])
                text = self._stats(data) + "  ·  " + self.s["origin"].format(source=origin)
                if detail["verified_paths"]:
                    text += "  ·  " + self.s["proofs"].format(n=len(detail["verified_paths"]))
            elif self.tab == "history":
                path = " → ".join(item.get("path", []))
                text = "  ·  ".join(filter(None, (self.s.get(item.get("operation"), ""),
                    self.s["step_number"].format(n=item.get("step", 0)), path, item.get("reason"))))
                if item["status"] == "needs_review":
                    self.extra.configure(state="normal")
            elif self.tab == "versions":
                text = self.hint
                if row in self.details:
                    info = self.details[row]
                    text = f"{info['expected_recipe_id'][:12]} → {info['prior'][:12]}  ·  {self.s['version_hint']}"
                    if info["prior"] != info["expected_recipe_id"]:
                        self.extra.configure(state="normal")
            else:
                text = self.hint if "draft" in item else self._review_reason(item)
            self.status.configure(text=text)
        except _STORAGE_ERRORS:
            self.status.configure(text=self.s["error"])

    def _copy(self, text, success):
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
            self.status.configure(text=self.s[success])
        except tk.TclError:
            self.status.configure(text=self.clipboard_error)

    def copy_id(self):
        key, row = self._keys()
        if key not in self.items:
            return
        item = self.items[key]
        if self.tab == "drafts":
            if "draft" in item:
                # A different graph may have been selected, cleared or updated since this tab was opened.
                try:
                    latest = self.atlas.read_workflow_candidates(map_id=self.draft_map_id, offset=self.offset,
                                                                 limit=20)
                    unchanged = self.draft_map_id and any(
                        row["candidate_id"] == key and row.get("draft") == item["draft"]
                        for row in latest.get("candidates", []))
                except _STORAGE_ERRORS:
                    unchanged = False
                if not unchanged:
                    self.copy.configure(state="disabled")
                    self.status.configure(text=self.s["draft_stale"])
                    return
                self._copy(json.dumps(item["draft"], ensure_ascii=False, indent=2), "draft_copied")
        elif self.tab == "history":
            self._copy(key, "request_copied")
        else:
            self._copy(self.details[row]["prior"] if row in self.details else item["recipe_id"], "copied")

    def more(self):
        key, row = self._keys()
        try:
            if self.tab == "history" and key:
                receipt = self.store.read_recipes(request_id=key)
                packet = {name: receipt[name] for name in (
                    "reason", "step", "phase", "steps_verified", "verified_steps", "branch_choices",
                    "matching_count", "evidence", "next_action") if name in receipt}
                self._copy(json.dumps(packet, ensure_ascii=False, indent=2), "evidence_copied")
            elif self.tab == "versions" and row in self.details:
                change = self.details[row].copy()
                prior = change.pop("prior")
                description = self.s["confirm_rollback"].format(task=change["task_key"], rule=prior[:12])
                if not messagebox.askyesno(self.s["rollback"], description, parent=self.window, default="no"):
                    return
                result = self.store.change_recipe_variant(**change)
                self.load(self.offset)
                self.status.configure(text=self.s["restored" if result["status"] == "changed" else "changed_elsewhere"])
        except _STORAGE_ERRORS:
            self.status.configure(text=self.s["error"])
