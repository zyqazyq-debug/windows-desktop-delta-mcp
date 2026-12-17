"""A compact MCP surface for running previously verified tasks on matching layouts."""

from typing import Any

from .recipe_spec import Provider
from .recipe_store import request_key, validate_task_key


class TaskRunner:
    def __init__(self, recipes):
        self.recipes = recipes
        self.store = recipes.store

    def list_tasks(self, offset: int = 0, limit: int = 20) -> dict[str, Any]:
        """List bound tasks by layout, including their required and optional string arguments."""
        bindings, next_offset = self.store.list_bindings(offset, limit)
        tasks = []
        for binding in bindings:
            recipe = self.store.load(binding["recipe_id"])
            if not recipe:
                continue
            item = {k: binding[k] for k in ("task_key", "name", "app_id", "page_id", "provider")}
            item["required"] = sorted(recipe.parameter_names())
            result = recipe.file_result()
            if result and result.collision:
                item["optional"] = {result.collision.policy_param: ["stop", "overwrite"]}
            tasks.append(item)
        return {"tasks": tasks, "next_offset": next_offset, "content_trust": "untrusted_observed_data"}

    def task_windows(self, task_key: str, pid: int | None = None) -> dict[str, Any]:
        """Find visible windows of registered apps for a task. No titles, control text or focus changes."""
        import pywintypes
        import win32api
        import win32con
        import win32gui
        import win32process
        from .map_observer import application_key

        apps = self.store.bound_app_ids(task_key)
        windows = []
        if not apps:
            return {"windows": []}
        seen = {}

        def collect(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                process = win32process.GetWindowThreadProcessId(hwnd)[1]
                if pid is not None and pid != process:
                    return True
                if process not in seen:
                    handle = win32api.OpenProcess(0x1000, False, process)
                    try:
                        seen[process] = application_key(handle)
                    finally:
                        handle.Close()
                if seen[process] in apps and win32process.GetWindowThreadProcessId(hwnd)[1] == process:
                    windows.append({
                        "hwnd": hwnd, "pid": process, "app_id": seen[process],
                        "foreground": win32gui.GetForegroundWindow() == hwnd,
                        "enabled": bool(win32gui.IsWindowEnabled(hwnd)), "minimized": bool(win32gui.IsIconic(hwnd)),
                        "owned": bool(win32gui.GetWindow(hwnd, win32con.GW_OWNER)),
                    })
            except (OSError, pywintypes.error):
                pass
            return True

        win32gui.EnumWindows(collect, None)
        return {"windows": windows}

    async def run_task(
        self, task_key: str, request_id: str, hwnd: int, pid: int, parameters: dict[str, str],
        provider: Provider = "uia", timeout_ms: int = 3000,
    ) -> dict[str, Any]:
        """Run the verified task for this live entry layout. Reuse the same UUID and arguments on retries."""
        validate_task_key(task_key)
        uid = request_key(request_id)
        previous = self.store.read_recipes(request_id=uid)
        if previous["status"] == "unknown_request":
            apps = self.store.bound_app_ids(task_key, provider)
            if not apps:
                return {"status": "no_match", "next_action": "review_recipe"}
            match = await self.recipes._select_variant(task_key, hwnd, pid, provider, apps)
            if match["status"] != "matched":
                return {**match, "next_action": "review_recipe"}
            recipe_id, page = match["recipe_id"], match["page_id"]
        else:
            # Never reselect a workflow on a dialog or new layout after dispatch.
            if previous.get("operation") != "run" or previous.get("variant_task_key") != task_key:
                return {"status": "request_conflict", "next_action": "review_evidence"}
            recipe_id, page = previous["recipe_id"], previous["variant_page_id"]
            recipe = self.store.load(recipe_id)
            if not recipe or recipe.steps[0].provider != provider:
                return {"status": "request_conflict", "next_action": "review_evidence"}
        result = await self.recipes.run_recipe(uid, hwnd, pid, recipe_id, parameters, timeout_ms, task_key, page)
        return _task_receipt(result)

    def read_task_status(self, request_id: str) -> dict[str, Any]:
        """Look up a task receipt without sending any actions or reading its window."""
        result = self.store.read_recipes(request_id=request_id)
        if result.get("operation") != "run" or "variant_task_key" not in result:
            return {"status": "unknown_request"}
        return _task_receipt(result)

    def read_task_output(
        self, request_id: str, hwnd: int, pid: int, parameters: dict[str, str], timeout_ms: int = 3000,
    ) -> dict[str, Any]:
        """Recover live output only if the original inputs, app, layout and record identity still match."""
        if self.read_task_status(request_id)["status"] != "verified":
            return {"status": "unavailable", "reason": "no_verified_output"}
        return self.recipes.read_recipe_output(request_id, hwnd, pid, parameters, timeout_ms)


def _task_receipt(receipt):
    if receipt.get("next_action") == "read_recipe_output":
        return {**receipt, "next_action": "read_task_output"}
    if receipt.get("next_action") == "read_fields":
        return {**receipt, "next_action": "review_evidence", "reason": "identity_guard_required"}
    return receipt
