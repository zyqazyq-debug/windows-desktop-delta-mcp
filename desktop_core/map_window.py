"""Choose foreground applications and inspect their local, independent page graphs."""
from datetime import datetime
import os
import sqlite3
import tkinter as tk
from tkinter import messagebox, ttk

from .map_catalog import application_label


def processes():
    import pywintypes
    import win32gui
    import win32process
    from .map_observer import application_info

    pids = set()

    def collect(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                pids.add(win32process.GetWindowThreadProcessId(hwnd)[1])
        except (OSError, pywintypes.error):
            pass
        return True

    win32gui.EnumWindows(collect, None)
    choices = []
    for pid in pids - {os.getpid()}:
        try:
            key, name = application_info(pid)
        except ValueError:
            continue
        choices.append((f"{name}  ·  PID {pid}", (pid, key)))
    return sorted(choices, key=lambda pair: pair[0].casefold())


_COLUMNS = (("app", 186), ("state", 126), ("pages", 62), ("pairs", 82), ("named", 113),
            ("unresolved", 118), ("last_seen", 107))
_ERRORS = (ValueError, OSError, sqlite3.Error)


def _scrolled(parent, row, **options):
    pane = ttk.Frame(parent)
    pane.grid(row=row, column=0, columnspan=3, sticky="nsew")
    pane.columnconfigure(0, weight=1)
    pane.rowconfigure(0, weight=1)
    tree = ttk.Treeview(pane, style="Maps.Treeview", selectmode="browse", **options)
    tree.grid(row=0, column=0, sticky="nsew")
    for axis, orient, command, r, col, sticky in (
        ("y", "vertical", tree.yview, 0, 1, "ns"), ("x", "horizontal", tree.xview, 1, 0, "ew")
    ):
        scroll = ttk.Scrollbar(pane, command=command, orient=orient)
        scroll.grid(row=r, column=col, sticky=sticky)
        tree.configure(**{axis + "scrollcommand": scroll.set})
    return tree


class MapWindow:
    def __init__(self, root, atlas, strings):
        self.atlas = atlas
        self.window = tk.Toplevel(root)
        self.window.geometry("920x640")
        self.window.minsize(590, 490)
        self.revision = self.timer = self.current = None
        self.rows = {}
        self.paused = False
        self.row_key = None
        frame = ttk.Frame(self.window, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1, minsize=82)
        frame.rowconfigure(4, weight=3, minsize=60)
        self.intro = ttk.Label(frame, wraplength=860, justify="left")
        self.intro.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.choice = ttk.Combobox(frame, postcommand=self.refresh_choices)
        self.choice.grid(row=1, column=0, sticky="ew", padx=(0, 6), pady=(0, 10))
        self.choice.bind("<Return>", lambda _: self.begin())
        self.start = ttk.Button(frame, width=0, command=self.begin)
        self.start.grid(row=1, column=1, pady=(0, 10))
        self.stop = ttk.Button(frame, width=0, command=self.toggle_all)
        self.stop.grid(row=1, column=2, padx=(6, 0), pady=(0, 10))
        style = ttk.Style(root)
        style.configure("Maps.Treeview", rowheight=max(24, round(root.winfo_fpixels("20p"))))
        self.apps = _scrolled(frame, 2, columns=[key for key, _ in _COLUMNS[1:]], height=4)
        from tkinter import font
        heading = font.nametofont("TkHeadingFont")
        self.widths = [max(width, round(width * heading.metrics("linespace") / 16)) for _, width in _COLUMNS]
        self.apps.bind("<<TreeviewSelect>>", self.select)
        self.state = ttk.Label(frame, anchor="w", wraplength=860, justify="left")
        self.state.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 6))
        self.tree = _scrolled(frame, 4, show="tree", height=6)
        self.body_font = font.nametofont("TkDefaultFont")
        self.tree.column("#0", width=750, minwidth=640)
        self.tree.bind("<<TreeviewOpen>>", self.expand)
        self.heading_state = tk.BooleanVar(master=self.window, value=False)
        self.check = ttk.Checkbutton(frame, variable=self.heading_state, command=self.toggle_heading)
        self.check.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 2))
        self.explain = ttk.Label(frame, wraplength=860, justify="left")
        self.explain.grid(row=6, column=0, columnspan=3, sticky="ew")
        bar = ttk.Frame(frame)
        bar.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.resume = ttk.Button(bar, width=0, command=self.toggle_one)
        self.resume.pack(side="left")
        self.remove = ttk.Button(bar, width=0, command=self.forget)
        self.remove.pack(side="left", padx=8)
        self.clear = ttk.Button(bar, width=0, command=self.clear_map)
        self.clear.pack(side="right")
        frame.bind("<Configure>", self.resize)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _: self.close())
        self.refresh_choices()
        self.translate(strings)
        self.refresh()

    def resize(self, event):
        wrap = max(320, event.width - 30)
        for label in self.intro, self.state, self.explain:
            if int(label.cget("wraplength")) != wrap:
                label.configure(wraplength=wrap)

    def refresh_choices(self):
        self.choices = dict(processes())
        self.choice.configure(values=list(self.choices))

    def translate(self, strings):
        self.s = strings
        self.t = strings["learning"]
        self.window.title(strings["page_map"])
        self.start.configure(text=strings["map_start"])
        self.remove.configure(text=self.t["forget"])
        self.check.configure(text=self.t["check_headings"])
        self.explain.configure(text=self.t["heading_hint"])
        self.clear.configure(text=strings["map_clear"])
        from tkinter import font
        heading = font.nametofont("TkHeadingFont")
        for i, (key, _) in enumerate(_COLUMNS):
            col = key if i else "#0"
            label = self.t[key]
            self.apps.heading(col, text=label)
            width = max(self.widths[i], heading.measure(label) + 18)
            self.apps.column(col, width=width, minwidth=148 if not i else width,
                             anchor="center" if i else "w", stretch=not i)
        self.revision = self.row_key = None
        self.render()

    def _change(self, action, *args, **kwargs):
        try:
            action(*args, **kwargs)
            self.row_key = None
            self.render()
            return True
        except _ERRORS as exc:
            if str(exc) == "learning_list_full":
                message = self.t["limit"]
            elif action == self.atlas.start and isinstance(exc, ValueError) and str(exc) in (
                    "process_changed", "positive_process_id_required", "process_exited", "process_unavailable"):
                message = self.s["map_choose"]
            else:
                message = self.t["not_saved"]
            self.state.configure(text=message)
            return False

    def begin(self):
        choice = self.choice.get().strip()
        if choice in self.choices:
            pid, key = self.choices[choice]
        elif choice.isascii() and choice.isdecimal() and len(choice) <= 10:
            pid, key = int(choice), None
        else:
            self.state.configure(text=self.s["map_choose"])
            return
        if self._change(self.atlas.start, pid, expected_key=key):
            self.choice.set("")

    def toggle_all(self):
        self._change(self.atlas.pause_all, not self.paused)

    def select(self, _event=None):
        chosen = self.apps.selection()
        if chosen and chosen[0] != self.current:
            self._change(self.atlas.choose, chosen[0])

    def toggle_one(self):
        if row := self.rows.get(self.current):
            self._change(self.atlas.set_enabled, self.current, not row["enabled"])

    def toggle_heading(self):
        if row := self.rows.get(self.current):
            if not self._change(self.atlas.set_heading_check, self.current, self.heading_state.get()):
                self.heading_state.set(row.get("check_headings", False))

    def forget(self):
        app_id = self.current
        if (row := self.rows.get(app_id)) and messagebox.askyesno(
                self.t["forget"], self.t["confirm_forget"].format(name=application_label(row)),
                parent=self.window, default="no"):
            self._change(self.atlas.forget, app_id)

    def clear_map(self):
        current, revision = self.current, self.revision
        info = self.atlas.read_page_map(limit=1)
        if not current or current != info.get("app_id") or revision != (info.get("map_id"), info.get("revision")):
            self.state.configure(text=self.s["map_refresh_required"])
            return
        prompt = application_label(self.rows[current]) + "\n\n" + self.s["map_confirm_clear"].format(n=info["page_count"])
        if not messagebox.askyesno(self.s["map_clear"], prompt, parent=self.window, default="no"):
            return
        try:
            status = self.atlas.clear_selected(*revision)
            self.render()
        except _ERRORS:
            status = "error"
        self.state.configure(text=self.s["map_cleared" if status == "cleared" else "map_refresh_required"])

    def refresh(self):
        try:
            self.render()
        except _ERRORS:
            self.state.configure(text=self.t["error"])
        self.timer = self.window.after(850, self.refresh)

    def render(self):
        data = self.atlas.list_page_maps(limit=100)
        if data == self.row_key:
            return
        self.paused = data["paused"]
        self.rows = {row["app_id"]: row for row in data["applications"]}
        current = data["selected_app_id"]
        self.stop.configure(text=self.t["resume_all" if self.paused else "pause_all"],
                            state="normal" if self.rows else "disabled")
        self.intro.configure(text=self.t["paused_hint"] if self.paused else self.s["map_hint"])
        for key in self.apps.get_children():
            if key not in self.rows:
                self.apps.delete(key)
        for key, row in self.rows.items():
            label = application_label(row)
            state = self.s["map_states"][row["status"]]
            if row.get("reason") == "recording_elsewhere":
                state = self.t["elsewhere"]
            elif row["status"] == "stopped" and not row.get("reason"):
                state = self.t["paused"]
            last = row.get("last_seen_ms")
            values = (state, *(row.get(k, 0) for k in ("page_count", "pair_count", "named_routes", "unresolved_routes")),
                      datetime.fromtimestamp(last / 1000).strftime("%m-%d %H:%M") if last else "—")
            if not self.apps.exists(key):
                self.apps.insert("", "end", iid=key)
            self.apps.item(key, text=label, values=values)
        self.current = current
        row = self.rows.get(current)
        enabled = row and row["enabled"]
        self.resume.configure(text=self.s["map_stop" if enabled else "map_resume"],
                              state="normal" if row else "disabled")
        self.remove.configure(state="normal" if row else "disabled")
        self.check.configure(state="normal" if row and data["status"] == "ok" else "disabled")
        self.heading_state.set(bool(row and row.get("check_headings")))
        can_clear = row and (self.paused or not enabled) and row.get("page_count") and data["status"] == "ok"
        self.clear.configure(state="normal" if can_clear else "disabled")
        message = self.t["empty"]
        if row:
            if self.apps.selection() != (current,):
                self.apps.selection_set(current)
                self.apps.focus(current)
                self.apps.see(current)
            message = self.t["graph"].format(name=application_label(row), pages=row.get("page_count", 0),
                                             pairs=row.get("pair_count", 0))
            if row.get("limited"):
                message += " · " + self.s["map_limited"]
            if row.get("reason") and row["reason"] != "recording_elsewhere":
                message += " · " + row["reason"]
        if data["status"] == "error":
            message = self.t["error"]
        self.state.configure(text=message)
        if not row:
            self.tree.delete(*self.tree.get_children())
            self.revision = None
        elif (row["map_id"], row["revision"]) != self.revision:
            if not self.revision or self.revision[0] != row["map_id"]:
                self.tree.delete(*self.tree.get_children())
                self.revision = None
            if not self._load_graph(row):
                self.clear.configure(state="disabled")
                self.row_key = None
                return
        self.row_key = data

    def _load_graph(self, row):
        revision = (row["map_id"], row["revision"])
        pages, offset = [], 0
        while offset is not None:
            info = self.atlas.read_page_map(app_id=self.current, map_id=revision[0], offset=offset, limit=100,
                                            include_labels=True, review=True)
            if revision != (info.get("map_id"), info.get("revision")):
                return False
            pages.extend(info.get("pages", []))
            offset = info.get("next_offset")
        same = self.revision and self.revision[0] == revision[0]
        self.revision = revision
        self.related = {p["page_id"]: p.get("review", {}).get("similar_counters", []) for p in pages}
        expanded = {k for k in self.tree.get_children() if same and self.tree.item(k, "open")}
        y = self.tree.yview()[0] if same else 0
        self.tree.delete(*self.tree.get_children())
        self.labels = {}
        self.tree.column("#0", width=750)
        self.row_width = 750
        self.entry_labels = {e["entry_id"]: e["command"] for p in pages for e in p.get("entry_labels", ())}
        for i, page in enumerate(pages, 1):
            title = " / ".join(page["command_labels"]) or page["window_class"]
            self.labels[page["page_id"]] = f"{i}. {title}"
        for page in pages:
            pid = page["page_id"]
            title = f'{self.labels[pid]}  ·  {pid[:10]}  ·  ×{page["visits"]}'
            for issue in page.get("review", {}):
                title += "  ·  " + self.t[issue]
            if names := page.get("entry_labels"):
                title += " · " + " / ".join(t["command"] for t in names)
            if group := page.get("counter_family"):
                title += " · " + self.t["counter_group"].format(n=group["variants"], visits=group["visits"])
            self._fit_row(title)
            self.tree.insert("", "end", iid=pid, text=title, open=pid in expanded)
            self.tree.insert(pid, "end", iid=pid + "-pending")
            if pid in expanded:
                self.expand(key=pid)
        self.tree.yview_moveto(y)
        return True

    def _fit_row(self, text):
        width = self.body_font.measure(text) + 76
        if width > self.row_width:
            self.row_width = width
            self.tree.column("#0", width=width)

    def expand(self, _event=None, *, key=None):
        key = key or self.tree.focus()
        if not key or not self.revision or not self.tree.exists(key + "-pending"):
            return
        self.tree.delete(key + "-pending")
        for similar in self.related.get(key, ()):
            if similar in self.labels:
                self.tree.insert(key, "end", text=f'≈ {self.labels[similar]}  ·  {similar[:10]}')
        offset = 0
        while offset is not None:
            detail = self.atlas.read_page_map(key, self.revision[0], offset, 100, app_id=self.current, review=True)
            if detail.get("revision") != self.revision[1]:
                self.revision = self.row_key = None
                return
            for edge in detail.get("incoming", []):
                via = edge["via"] or {}
                command = via.get("name") or via.get("automation_id")
                if not edge["command_observed"]:
                    command = f'{self.t["unknown"]} ({command})' if command else self.t["unknown"]
                container = via.get("container")
                if container and container != command:
                    command = f"{container} / {command}"
                title = f'← {self.labels.get(edge["from"], "?")} · {command} ×{edge["visits"]}'
                self.tree.insert(key, "end", text=title)
                for context in edge.get("entry_contexts", ()):
                    parts = []
                    if origin := context.get("source_entry"):
                        parts.append(self.t["source_entry"] + " " + self.entry_labels.get(origin, origin[:10]))
                    if context.get("target_entry"):
                        parts.append(self.t["matched_entry"])
                    self.tree.insert(key, "end", text=f'    ↳ {" · ".join(parts)} ×{context["visits"]}')
                if edge.get("more_entry_contexts"):
                    self.tree.insert(key, "end", text="    … " + self.t["more_entries"])
                for intermediate in edge.get("possible_intermediate_pages", ()):
                    name = self.labels.get(intermediate, intermediate[:10])
                    self.tree.insert(key, "end", text=f'    ↳ {self.t["may_pass_through"]} {name}')
            for field in detail.get("fields", []):
                label = field.get("name") or field.get("automation_id", "")
                self.tree.insert(key, "end", text=f'{field["role"]}  {label}')
            offset = detail.get("next_offset")
        for child in self.tree.get_children(key):
            self._fit_row(self.tree.item(child, "text"))

    def close(self):
        if self.timer:
            self.window.after_cancel(self.timer)
        self.window.destroy()
