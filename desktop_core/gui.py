"""Windows GUI launcher and optional stdio entry point."""
import argparse
import os
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from .i18n import CHOICES, LANGUAGES, catalog, system_language
from .local_service import DEFAULT_PORT, LocalService
from .settings import read_setting, write_setting
from .document_reader import SelectedExport


BG = "#f4f6f7"
PANEL = "#ffffff"
INK = "#172b35"
MUTED = "#445861"
ACCENT = "#09665d"
ERROR = "#983721"
FONT = "Microsoft YaHei UI"
MONO = "Consolas"


def read_port():
    try:
        port = int(read_setting("port"))
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    return DEFAULT_PORT


class ServiceWindow:
    def __init__(self, root, port, allow_actions=None, document=None):
        self.root = root
        self.service = None
        self.closing = False
        self.last_state = None
        self.feedback_timer = None
        self.documents = SelectedExport()
        self.selected_name = tk.StringVar()
        self.startup_document = document
        self.allow_actions = tk.BooleanVar(value=read_setting("allow-actions") == "1"
                                           if allow_actions is None else allow_actions)
        preference = read_setting("language")
        self.preference = preference if preference in CHOICES else "auto"
        self.labels = {key: tk.StringVar() for key in ("subtitle", "language", "port", "address",
                       "prompt_title", "copy_url", "copy_prompt", "copy_cli", "allow_actions",
                       "export_label", "choose_export", "clear_export")}
        self.port = tk.StringVar(value=str(port))
        self.address = tk.StringVar()
        self.state = tk.StringVar()
        self.feedback = tk.StringVar()
        root.configure(bg=BG)
        root.option_add("*Font", (FONT, 10))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        style = ttk.Style(root)
        style.configure("Delta.TButton", padding=(10, 6))
        style.configure("Delta.TEntry", padding=5)

        page = tk.Frame(root, bg=BG, padx=24, pady=18)
        page.grid(sticky="nsew")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(3, weight=1)
        header = tk.Frame(page, bg=BG)
        header.grid(row=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        tk.Label(header, text="Windows Desktop Delta", bg=BG, fg=INK,
                 font=("Segoe UI", 20, "bold")).grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, 16))
        tk.Label(header, textvariable=self.labels["language"], bg=BG, fg=MUTED,
                 anchor="w").grid(row=0, column=1, sticky="w")
        self.language_box = ttk.Combobox(header, name="language_picker", state="readonly", width=21)
        self.language_box.grid(row=1, column=1, sticky="e")
        self.language_box.bind("<<ComboboxSelected>>", self.change_language)
        tk.Label(page, textvariable=self.labels["subtitle"], bg=BG, fg=MUTED).grid(row=1, sticky="w", pady=(0, 12))

        panel = tk.Frame(page, bg=PANEL, padx=16, pady=12, highlightthickness=1,
                         highlightbackground="#cad3d6")
        panel.grid(row=2, sticky="ew")
        panel.columnconfigure(1, weight=1)
        self.state_label = tk.Label(panel, textvariable=self.state, bg=PANEL,
                                    fg=ACCENT, font=(FONT, 11, "bold"))
        self.state_label.grid(row=0, column=0, columnspan=2, sticky="w")
        self.toggle = ttk.Button(panel, command=self.toggle_service, style="Delta.TButton")
        self.toggle.grid(row=0, column=2, sticky="e")
        tk.Label(panel, textvariable=self.labels["port"], bg=PANEL, fg=MUTED).grid(row=1, column=0, sticky="w", pady=8)
        self.port_box = ttk.Entry(panel, textvariable=self.port, font=(MONO, 11),
                                  width=8, style="Delta.TEntry")
        self.port_box.grid(row=1, column=1, sticky="w", padx=10)
        self.access_box = ttk.Checkbutton(panel, textvariable=self.labels["allow_actions"],
                                          variable=self.allow_actions, command=self.save_access)
        self.access_box.grid(row=1, column=2, sticky="w")
        tk.Label(panel, textvariable=self.labels["address"], bg=PANEL, fg=MUTED).grid(row=2, column=0, sticky="w")
        self.url_box = ttk.Entry(panel, textvariable=self.address, state="readonly", width=38,
                                 font=(MONO, 11), style="Delta.TEntry")
        self.url_box.grid(row=2, column=1, sticky="ew", padx=(10, 12))
        self.copy_url = ttk.Button(panel, textvariable=self.labels["copy_url"], command=lambda: self.copy("url"),
                                   style="Delta.TButton")
        self.copy_url.grid(row=2, column=2)
        tk.Label(panel, textvariable=self.labels["export_label"], bg=PANEL, fg=MUTED).grid(
            row=3, column=0, sticky="w", pady=(9, 0))
        ttk.Entry(panel, textvariable=self.selected_name, state="readonly", style="Delta.TEntry").grid(
            row=3, column=1, sticky="ew", padx=(10, 12), pady=(9, 0))
        file_bar = tk.Frame(panel, bg=PANEL)
        file_bar.grid(row=3, column=2, pady=(9, 0))
        ttk.Button(file_bar, textvariable=self.labels["choose_export"], command=self.choose_document).pack(side="left")
        self.clear_button = ttk.Button(file_bar, textvariable=self.labels["clear_export"],
                                       command=self.clear_document, state="disabled")
        self.clear_button.pack(side="left", padx=(3, 0))

        connect = tk.Frame(page, bg=BG)
        connect.grid(row=3, sticky="nsew", pady=(18, 0))
        connect.columnconfigure(0, weight=1)
        connect.rowconfigure(1, weight=1)
        tk.Label(connect, textvariable=self.labels["prompt_title"], bg=BG, fg=INK,
                 font=(FONT, 12, "bold")).grid(sticky="w")
        self.prompt_box = tk.Text(connect, height=8, width=57, wrap="word", padx=12, pady=10,
                                  relief="flat", bg=PANEL, fg=INK, highlightthickness=1,
                                  highlightbackground="#cad3d6", highlightcolor=ACCENT,
                                  spacing1=2, font=(FONT, 10), state="disabled")
        self.prompt_box.grid(row=1, sticky="nsew", pady=(7, 10))

        bar = tk.Frame(page, bg=BG)
        bar.grid(row=4, sticky="ew")
        self.copy_prompt = ttk.Button(bar, textvariable=self.labels["copy_prompt"], command=lambda: self.copy("prompt"),
                                      style="Delta.TButton")
        self.copy_prompt.pack(side="left")
        self.copy_cli = ttk.Button(bar, textvariable=self.labels["copy_cli"], command=lambda: self.copy("cli"),
                                   style="Delta.TButton")
        self.copy_cli.pack(side="left", padx=8)
        tk.Label(page, textvariable=self.feedback, bg=BG, fg=MUTED, anchor="w",
                 wraplength=530, justify="left").grid(row=5, sticky="ew", pady=(9, 0))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.port_box.bind("<Return>", lambda _: self.start() if not self.running() else None)
        self.change_language()
        self.start()
        root.after(120, self.refresh)

    def save_access(self):
        if not write_setting("allow-actions", "1" if self.allow_actions.get() else "0"):
            self.feedback.set(self.strings["save_access_error"])

    def choose_document(self):
        path = filedialog.askopenfilename(parent=self.root, title=self.strings["choose_export"],
                                          filetypes=[(self.strings["export_label"], "*.xml *.html *.htm")])
        if path:
            self.load_document(path)

    def load_document(self, path):
        try:
            descriptor = self.documents.open(path)
        except (OSError, ValueError, SyntaxError, LookupError, RecursionError):
            self.feedback.set(self.strings["export_error"])
            return
        self.selected_name.set(descriptor["name"])
        self.clear_button.configure(state="normal")
        self.feedback.set(self.strings["export_ready"])

    def clear_document(self):
        self.documents.clear()
        self.selected_name.set("")
        self.clear_button.configure(state="disabled")
        self.feedback.set(self.strings["export_cleared"])

    def change_language(self, event=None):
        if event is not None:
            self.preference = CHOICES[self.language_box.current()]
        language = system_language() if self.preference == "auto" else self.preference
        self.strings = catalog(language)
        self.root.title("Windows Desktop Delta · " + self.strings["window_title"])
        for key, label in self.labels.items():
            label.set(self.strings[key])
        self.language_box.configure(values=(self.strings["auto"], *LANGUAGES.values()))
        self.language_box.current(CHOICES.index(self.preference))
        state = self.last_state or "stopped"
        self.last_state = None
        self.render(state)
        if event is not None and not write_setting("language", self.preference):
            self.feedback.set(self.strings["save_language_error"])
        self.root.update_idletasks()
        self.root.minsize(self.root.winfo_reqwidth(), self.root.winfo_reqheight())

    def running(self):
        return self.service is not None and self.service.thread.is_alive()

    def start(self):
        if self.running() or self.closing:
            return
        try:
            port = int(self.port.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            self.feedback.set(self.strings["invalid_port"])
            self.port_box.focus_set()
            return
        self.service = LocalService(port, self.allow_actions.get(), self.documents)
        self.service.start()
        self.last_state = None
        self.render("starting")

    def toggle_service(self):
        if self.running():
            self.service.stop()
            self.render("stopping")
        else:
            self.start()

    def refresh(self):
        if not self.running() and self.closing:
            self.root.destroy()
            return
        if self.running():
            state = ("stopping" if self.service.stop_requested.is_set() else
                     "ready" if self.service.ready else "starting")
        else:
            state = "error" if self.service and self.service.error else "stopped"
        self.render(state)
        self.root.after(120, self.refresh)

    def render(self, state):
        if self.last_state == state:
            return
        self.last_state = state
        if self.feedback_timer:
            self.root.after_cancel(self.feedback_timer)
            self.feedback_timer = None
        ready = state == "ready"
        idle = state in {"error", "stopped"}
        self.state.set(self.strings[state])
        self.state_label.configure(fg=ERROR if state == "error" else ACCENT if ready else MUTED)
        self.port_box.configure(state="normal" if idle else "readonly")
        self.access_box.configure(state="normal" if idle else "disabled")
        self.toggle.configure(text=self.strings["start" if idle else "stop"],
                              state="disabled" if state == "stopping" else "normal")
        self.address.set(self.service.url if ready else "")
        self.prompt_box.configure(state="normal")
        self.prompt_box.delete("1.0", "end")
        if ready:
            access = self.strings["control_scope" if self.service.allow_actions else "read_scope"]
            self.prompt_box.insert("1.0", self.strings["prompt"].format(url=self.service.url) + "\n" + access)
        self.prompt_box.configure(state="disabled")
        for button in (self.copy_url, self.copy_prompt, self.copy_cli):
            button.configure(state="normal" if ready else "disabled")
        if state == "error":
            message = self.strings[self.service.error].format(port=self.service.port, detail=self.service.detail)
        else:
            message = self.strings[state + "_hint"]
        if ready and self.service.port != read_port():
            if not write_setting("port", str(self.service.port)):
                message = self.strings["save_port_error"]
        self.feedback.set(message)
        if ready and self.startup_document:
            path, self.startup_document = self.startup_document, None
            self.load_document(path)

    def copy(self, kind):
        if not self.service or not self.service.ready:
            return
        url = self.service.url
        content = {"url": url, "prompt": self.prompt_box.get("1.0", "end-1c"),
                   "cli": f"codex mcp add windows-desktop-delta --url {url}"}[kind]
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
        except tk.TclError:
            self.feedback.set(self.strings["clipboard_error"])
            return
        self.feedback.set(self.strings["copied_" + kind])
        if self.feedback_timer:
            self.root.after_cancel(self.feedback_timer)
        self.feedback_timer = self.root.after(3500, lambda: self.feedback.set(self.strings["ready_hint"]))

    def close(self):
        self.closing = True
        if self.running():
            self.service.stop()
            self.render("stopping")
        else:
            self.root.destroy()


def main():
    import multiprocessing
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description="Windows Desktop Delta MCP")
    parser.add_argument("--mcp", action="store_true", help="Serve MCP on stdio")
    parser.add_argument("--port", type=int, help="Initial local HTTP port for the GUI")
    access = parser.add_mutually_exclusive_group()
    access.add_argument("--read-only", action="store_true", help="Expose only read tools")
    access.add_argument("--allow-actions", action="store_true", help="Enable the desktop action tools")
    parser.add_argument("--document", help="Select one exported HTML or DCWriter XML file")
    args = parser.parse_args()
    if args.mcp:
        from .mcp_server import run_stdio
        run_stdio(read_only=args.read_only, document=args.document)
        return

    for stream in ("stdout", "stderr"):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
    import ctypes
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    allow_actions = True if args.allow_actions else False if args.read_only else None
    ServiceWindow(root, args.port if args.port is not None else read_port(), allow_actions, args.document)
    root.mainloop()


if __name__ == "__main__":
    main()
