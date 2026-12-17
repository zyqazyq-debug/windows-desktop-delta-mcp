"""Opt-in evidence for structurally identical destination pages.

Only an already observed, unique navigation command can supply the comparison.
No user-supplied text or inferred headings. No provider text enters the graph.
"""
from .models import digest


def entry_label(hint, last_view, hwnd, now):
    if not last_view or last_view[0] != hwnd or not hint:
        return ""
    when, evidence, key = hint
    if (evidence not in {"pointer_observed", "invoke_observed", "menu_observed"}
            or not 0 <= now-when <= 1.2 or len(key) not in (3, 4)):
        return ""
    role, aid, name = key[:3]
    if (role not in {"Button", "MenuItem", "TabItem"} or not aid or not name or
            not 2 <= len(name) <= 72 or not name.isprintable() or name.strip() != name
            or not any(c.isalpha() for c in name)):
        return ""
    # Existing graph fields only. An unrecognized menu item or a non-unique command
    # is never a reason to issue a text comparison.
    if (key[:3], 1) not in last_view[2] or sum(
            n for f, n in last_view[2] if f[0] == role and (f[1] == aid or f[2] == name)) != 1:
        return ""
    return name


def heading_candidate(obs):
    """Only a unique, visible, shallow heading above the command area."""
    if not obs.elements or obs.metadata.get("window_class") == "#32770":
        return None
    root = obs.elements[0]
    if root.role != "Window" or root.locator.get("protected"):
        return None
    nodes = {node.id: node for node in obs.elements}
    if len(nodes) != len(obs.elements):
        return None
    headings, tops = [], []
    for node in obs.elements[1:]:
        if node.role not in ("Text", "Button", "TabItem", "MenuItem"):
            continue
        if node.locator.get("protected"):
            continue
        left, top, right, bottom = node.box
        if not (0 <= left < right <= obs.width and 0 <= top < bottom <= obs.height):
            continue
        parent = nodes.get(node.parent_id)
        for _ in range(4):
            if not parent or parent is root or parent.role not in ("Pane", "Group") or parent.locator.get("protected"):
                break
            parent = nodes.get(parent.parent_id)
        if parent is not root:
            continue
        if node.role == "Text":
            if bottom <= obs.height / 3:
                headings.append(node)
        elif node.locator.get("automation_id"):
            tops.append(top)
    if not tops:
        return None
    matches = [n for n in headings if n.box[3] <= min(tops)]
    return matches[0] if len(matches) == 1 else None


def matches_heading(obs, pid, name, resolve):
    """Ask the provider for equality at one element. Never ask for its Name or Text."""
    if not name or (node := heading_candidate(obs)) is None:
        return False
    try:
        from pywinauto.uia_defines import IUIA
        uia = IUIA()
        el = resolve(node.id)
        if (el.CurrentProcessId != pid or el.CurrentIsPassword or el.CurrentIsOffscreen
                or el.CurrentControlType != uia.known_control_types["Text"]):
            return False
        x, y = obs.metadata["origin_screen_pixels"]
        rect = el.CurrentBoundingRectangle
        if (rect.left-x, rect.top-y, rect.right-x, rect.bottom-y) != node.box:
            return False
        condition = uia.build_condition(process=pid, title=name, control_type="Text")
        return bool(el.FindFirst(uia.UIA_dll.TreeScope_Element, condition))
    except Exception:
        return False


def entry_key(page_id, name):
    return digest(["entry-heading-v1", page_id, name])[:24]


def entry_context(page_id, previous, evidence, via, observation):
    """No inference from historical routes. Attach a local key only to this witnessed transition."""
    if (not previous or previous == page_id or not observation or not via or
            evidence not in {"pointer_observed", "invoke_observed", "menu_observed"}
            or via.get("role") not in {"Button", "TabItem", "MenuItem"}
            or not via.get("name") or not via.get("automation_id")):
        return ""
    if observation.metadata.get("entry_match") != digest(via["name"]):
        return ""
    return entry_key(page_id, via["name"])
