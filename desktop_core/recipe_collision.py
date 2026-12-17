"""Recognize and confirm a native Save As overwrite for one preflighted file."""

from functools import lru_cache
from pathlib import Path, PureWindowsPath
from time import monotonic, sleep

from .mcp_server import inspect_output_file
from .recipe_desktop import Review, resolve


@lru_cache(maxsize=1)
def _overwrite_template():
    import win32api
    import win32con

    # The legacy Windows common file dialog formats this localized system string
    # with the destination name. A similarly worded arbitrary Yes/No prompt must stop.
    module = win32api.LoadLibraryEx(
        str(Path(win32api.GetSystemDirectory()) / "comdlg32.dll"), 0, win32con.LOAD_LIBRARY_AS_DATAFILE
    )
    try:
        return win32api.LoadString(module, 257)
    finally:
        win32api.FreeLibrary(module)


def _overwrite_message(text, path):
    prompt = text.replace("\r\n", "\n")
    # .NET Framework's legacy SaveFileDialog raises its own MessageBox. These
    # FileDialogOverwritePrompt resources receive the full path, including the drive.
    if PureWindowsPath(path).is_absolute() and prompt in (
        f"文件 {path} 已存在。\n是否替换文件?",
        f"File {path} already exists.\nDo you want to replace it?",
    ):
        return True
    template = _overwrite_template().replace("\r\n", "\n")
    if template.count("%1") != 1:
        return False
    return any(prompt == template.replace("%1", name) for name in (path, PureWindowsPath(path).name))


def _same_file(initial, now, *, compare_hash):
    keys = ("file_id", "size_bytes", "last_write_unix_ns")
    if compare_hash:
        keys += ("sha256",)
    return initial.get("status") == now.get("status") == "observed" and all(
        initial.get(key) is not None and initial[key] == now.get(key) for key in keys
    )


def _confirm_control(observation, rule, path):
    if observation.metadata.get("window_class") != "#32770":
        raise Review("overwrite_prompt_unrecognized")
    nodes = observation.elements
    yes = resolve(nodes, rule.confirm_target)
    if (
        yes is None
        or yes.role != "Button"
        or yes.locator.get("automation_id") != "6"
        or not yes.enabled
        or "invoke" not in yes.actions
        or not any(n.role == "Button" and n.locator.get("automation_id") == "7" for n in nodes)
    ):
        raise Review("overwrite_controls_unconfirmed")
    message_target = getattr(rule, "message_target", None)
    messages = [resolve(nodes, message_target)] if message_target else nodes
    if (
        sum(bool(n and n.role in {"Static", "Text"} and _overwrite_message(n.text, path)) for n in messages)
        != 1
    ):
        raise Review("overwrite_message_unconfirmed")
    return yes


def resolve_collision(desktop, save_hwnd, previous_owned, check, parameters, timeout, persist, *, initial):
    """Return the confirmation dispatch ticket. Every repeat of the request is file-read-only."""
    import win32gui

    rule = check.collision
    policy = parameters.get(rule.policy_param)
    if policy != "overwrite":
        raise Review("file_exists_stop" if policy == "stop" else "file_exists_policy_required")
    if initial.get("status") != "observed" or not initial.get("sha256"):
        raise Review("overwrite_file_unconfirmed")
    path = parameters[check.path_param]
    deadline = monotonic() + timeout
    candidate = None
    while True:
        new = desktop.owned(save_hwnd) - previous_owned
        if len(new) > 1:
            raise Review("ambiguous_owned_window", len(new))
        if candidate is not None and candidate not in new:
            raise Review("overwrite_prompt_changed")
        if new:
            candidate = next(iter(new))
            try:
                _, observation, current_page = desktop.snapshot(candidate, "win32", deadline - monotonic())
            except Review as exc:
                if exc.reason != "provider_not_ready":
                    raise
            else:
                if current_page == rule.confirmation_page_id:
                    yes = _confirm_control(observation, rule, path)
                    break
        if not _same_file(initial, inspect_output_file(path), compare_hash=False):
            raise Review("overwrite_file_changed")
        left = deadline - monotonic()
        if left <= 0:
            raise Review("overwrite_prompt_unconfirmed")
        sleep(min(0.08, left))

    def recheck():
        if (
            desktop.owned(save_hwnd) - previous_owned != {candidate}
            or win32gui.GetForegroundWindow() != candidate
        ):
            raise Review("overwrite_prompt_changed")
        if not _same_file(initial, inspect_output_file(path, include_sha256=True), compare_hash=True):
            raise Review("overwrite_file_changed")
        if monotonic() > deadline:
            raise Review("overwrite_prompt_unconfirmed")

    persist()
    return desktop.dispatch(
        candidate,
        observation,
        yes,
        "invoke",
        "",
        max(0, deadline - monotonic()),
        "win32",
        before_send=recheck,
    )
