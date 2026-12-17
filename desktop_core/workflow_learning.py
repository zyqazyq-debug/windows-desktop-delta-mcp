"""Bounded, passive workflow suggestions. Only structural descriptors cross the storage boundary."""

from collections import Counter
from hashlib import blake2b
import secrets
from time import monotonic

from .models import digest

STRONG = {"pointer_observed", "invoke_observed", "menu_observed"}
MAX_TRANSITIONS = 4
MAX_GAP = 60


def _edits(observation, fields, secret):
    # One ephemeral keyed fingerprint per uniquely addressable, editable control.
    # A new observer cannot correlate the previous session's values.
    admitted = Counter()
    for (role, aid, _), count in fields:
        if role == "Edit" and aid:
            admitted[aid] += count
    counts = Counter(n.locator.get("automation_id") for n in observation.elements if n.role == "Edit")
    result = {}
    for node in observation.elements:
        key = node.locator.get("automation_id")
        if (node.role != "Edit" or not key or counts[key] != 1 or admitted[key] != 1
                or "set_text" not in node.actions or not node.enabled or node.locator.get("protected")
                or node.text_source != "uia_value"):
            continue
        result[key] = blake2b(node.text.encode("utf-8"), key=secret, digest_size=16).digest()
    return result


class SequenceObserver:
    """Keep an unbroken suffix of observed transitions; never join independent graph edges."""

    def __init__(self):
        self.secret = secrets.token_bytes(16)
        self.clear()

    def clear(self):
        self.window = self.page = None
        self.inputs = {}
        self.changes = set()
        self.trail = []
        self.last_transition = 0

    def sample(self, hwnd, owner, observation, fields, page, evidence, via):
        if not hwnd or observation is None:
            self.clear()
            return []
        current = _edits(observation, fields, self.secret)
        if self.window == hwnd and self.page == page:
            self.changes.update(key for key in current if key in self.inputs and self.inputs[key] != current[key])
            self.inputs = current
            return []
        scope = "same_window" if hwnd == self.window else "owned_window" if owner == self.window else None
        now = monotonic()
        if now - self.last_transition > MAX_GAP:
            self.trail = []
        eligible = (
            self.page and self.page != page and scope and evidence in STRONG and via
            and via.get("role") in {"Button", "MenuItem"}
            and (via.get("automation_id") or via.get("name"))
            and len(self.changes) <= 2
        )
        if eligible:
            # Retain the longest observed suffix with no repeated page.
            # For A -> B -> C -> A -> B -> C the second A -> B -> C is
            # evidence too. Clearing the whole trail would discard it.
            for index, item in enumerate(self.trail):
                if item["src"] == page:
                    self.trail = self.trail[index + 1:]
                    break
            self.trail = self.trail[-(MAX_TRANSITIONS - 1):] + [{
                "src": self.page, "dest": page, "scope": scope, "via": via, "inputs": sorted(self.changes),
            }]
        else:
            self.trail = []
        self.window, self.page, self.inputs, self.changes = hwnd, page, current, set()
        self.last_transition = now
        return [self.trail[n:] for n in range(len(self.trail))]


def _unique(fields, target):
    return sum(f["count"] for f in fields if all(f.get(k) == v for k, v in target.items())) == 1


def proposal(app_id, trail, visits, sources, alternatives, *, limited=False, possible_skips=None,
             ambiguous_entries=None):
    """Compile a candidate only when every navigation step has a unique structural explanation."""
    from pydantic import ValidationError
    from .recipe_spec import Recipe

    result = {
        "candidate_id": digest(trail), "observations": visits, "transitions": len(trail),
        "path": trail, "requires_verification": True, "verifies": "navigation_only",
        "status": "needs_review",
    }

    def blocked(reason):
        return {**result, "reason": reason}

    if limited:
        # An unrelated long page must not suppress a usable, independently checked draft.
        result["warning"] = "map_incomplete"

    steps = []
    params = []
    for index, edge in enumerate(trail):
        via = edge["via"]
        src, dest = edge["src"], edge["dest"]
        command = (src, digest(via))
        if possible_skips and (middle := possible_skips.get(command)):
            return {**blocked("possible_skipped_page"), "step": index + 1,
                    "possible_intermediate_pages": list(middle)}
        if ambiguous_entries and (src in ambiguous_entries or dest in ambiguous_entries):
            # A remembered entry is historical evidence, never a precondition that
            # the recipe engine can assert against the current screen.
            return {**blocked("distinct_entries"), "step": index + 1}
        fields = sources.get(src)
        if fields is None:
            return blocked("incomplete_or_native_dialog_source")
        for aid in edge["inputs"]:
            target = {"role": "Edit", "automation_id": aid}
            if not _unique(fields, target):
                return blocked("ambiguous_parameter")
            param = "input" + str(len(params) + 1)
            params.append(param)
            steps.append({"op": "set_text", "page_id": src, "target": target, "value_param": param})
        selector = {k: via[k] for k in ("role", "automation_id", "name") if via.get(k)}
        step = {"op": "invoke", "page_id": src, "target": selector}
        menu = via["role"] == "MenuItem"
        if menu:
            if (edge["scope"] != "owned_window" or via.get("container") != "MenuBar"
                    or not via.get("name") or not via.get("automation_id", "").isdigit()):
                return blocked("menu_route_needs_review")
            step["routes"] = {"dest_page_id": dest, "command_name": via["name"],
                              "order": ["menu"], "source_pages": [src]}
        elif not _unique(fields, selector):
            return blocked("ambiguous_command")
        outcomes = alternatives.get(command, {})
        if len(outcomes) > 1:
            result["observed_destinations"] = len(outcomes)
            if menu or index != len(trail) - 1 or min(outcomes.values()) < 2 or len(outcomes) > 8:
                return blocked("branch_needs_review")
            step["expect"] = {"kind": "branch", "cases": [
                {"name": "result_" + str(n), "scope": scope, "page_id": page, "next_step": "end"}
                for n, (page, scope) in enumerate(sorted(outcomes), 1)
            ]}
        else:
            step["expect"] = {"kind": "page_change" if edge["scope"] == "same_window" else "owned_window",
                              "page_id": dest}
        steps.append(step)
    try:
        recipe = Recipe.model_validate({
            "name": " / ".join(edge["via"].get("name") or edge["via"]["automation_id"] for edge in trail)[:160],
            "source": "observation", "app_id": app_id, "steps": steps,
        })
    except ValidationError:
        return blocked("unsupported_transition")
    return {**result, "status": "candidate", "parameters": params,
            "draft": recipe.model_dump(exclude_none=True)}
