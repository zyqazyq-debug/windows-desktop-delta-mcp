"""Small command-only UIA trees immediately after an observed click.

No screenshot, input, window caption, free text, edit value or UIA name cache.
Any unsupported control or inconsistent tree returns to the regular observer.
"""
from .entry_context import matches_heading
from .models import Element, Observation
from .page_map import COMMAND_ROLES


# A cached edit would not include the short-lived value needed by SequenceObserver.
# Do not shortcut data containers, unknown providers, owned child windows or native dialogs.
_SIMPLE = COMMAND_ROLES | {"Window", "TitleBar", "MenuBar", "Pane", "Group", "Text", "Image",
                           "ToolBar", "Tab", "Separator", "StatusBar", "ProgressBar", "Menu"}
_PROPERTIES = ("ProcessId", "ControlType", "ClassName", "NativeWindowHandle", "IsEnabled",
               "IsOffscreen", "IsPassword", "AutomationId", "BoundingRectangle")
_MAX_NODES = 96


def _snapshot(root, roles, hwnd, pid, *, heading=""):
    if (root.CachedNativeWindowHandle != hwnd or not root.CachedIsEnabled or
            not root.CachedClassName or root.CachedClassName == "#32770"):
        return None
    rect = root.CachedBoundingRectangle
    if rect.left >= rect.right or rect.top >= rect.bottom:
        return None
    elements, pending, references = [], [], {}
    native_ids = set()
    queue = [(root, None, 0, False)]
    has_command = False
    while queue:
        node, parent, depth, chrome = queue.pop()
        role = roles.get(node.CachedControlType)
        if (role not in _SIMPLE or depth > 16 or node.CachedProcessId != pid or
                node.CachedIsPassword or node.CachedIsOffscreen or (role == "Window") != (depth == 0)):
            return None
        native = node.CachedNativeWindowHandle
        if native:
            if native in native_ids:
                return None
            native_ids.add(native)
        bounds = node.CachedBoundingRectangle
        box = (bounds.left-rect.left, bounds.top-rect.top, bounds.right-rect.left, bounds.bottom-rect.top)
        key = "uia:batch:" + str(len(elements))
        aid = node.CachedAutomationId or ""
        chrome = chrome or role == "TitleBar"
        element = Element(key, role, "", box, "uia", enabled=bool(node.CachedIsEnabled),
                          parent_id=parent, text_source="control_name",
                          locator={"handle": native, "protected": False, "automation_id": aid})
        elements.append(element)
        if heading and role == "Text":
            references[key] = node
        if role in COMMAND_ROLES:
            pending.append((element, node))
            has_command |= bool(aid and not chrome and bounds.left < bounds.right and bounds.top < bounds.bottom)
        children = node.GetCachedChildren()
        if children:
            size = children.Length
            if size < 0 or len(elements) + len(queue) + size > _MAX_NODES:
                return None
            queue.extend((children.GetElement(j), key, depth+1, chrome) for j in reversed(range(size)))
    if not has_command:
        return None
    # Do not request Name for the full tree. Only read command labels after validating
    # every node and its ancestry. The caller still requires a second matching sample.
    for element, node in pending:
        element.text = node.CurrentName or ""
    obs = Observation(f"windows:{pid}:{hwnd}", rect.right-rect.left, rect.bottom-rect.top, elements, {
        "origin_screen_pixels": [rect.left, rect.top], "backend": "uia", "title": "",
        "window_class": root.CachedClassName, "learning_batch": True,
    })
    if heading and matches_heading(obs, pid, heading, references.__getitem__):
        obs.metadata["batch_match"] = True
    return obs


def cached_view(hwnd, pid, *, heading=""):
    from pywinauto.uia_defines import IUIA
    import win32gui
    import win32process

    def bound():
        return (win32gui.GetForegroundWindow() == hwnd and win32gui.IsWindowVisible(hwnd)
                and win32gui.IsWindowEnabled(hwnd) and not win32gui.IsIconic(hwnd)
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)

    if not bound():
        return None
    a = IUIA()
    req = a.iuia.CreateCacheRequest()
    req.TreeScope = a.UIA_dll.TreeScope_Subtree
    req.TreeFilter = a.iuia.RawViewCondition
    for prop in _PROPERTIES:
        req.AddProperty(getattr(a.UIA_dll, "UIA_" + prop + "PropertyId"))
    root = a.iuia.ElementFromHandleBuildCache(hwnd, req)
    if not bound():
        return None
    result = _snapshot(root, a.known_control_type_ids, hwnd, pid, heading=heading)
    return result if bound() else None
