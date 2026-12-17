"""Pure inspection of declared recipe steps. This module never opens a task store or window."""

from .recipe_spec import BranchResult, ControlValue, FileResult, Invoke, ReadFields, Recipe, SetText


# Match str.strip() in the runner, including U+0085 and the four ASCII
# separators. ECMAScript and Python disagree on the meaning of \s.
_NONBLANK = (r"[^\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a"
             r"\u2028\u2029\u202f\u205f\u3000]")


def parameter_schema(recipe: Recipe) -> dict:
    """Describe the whole parameters object for callers. This never takes its values."""
    required = sorted(recipe.parameter_names())
    identity = recipe.identity_parameters()
    properties = {}
    check = recipe.file_result()
    for name in required:
        field = {"type": "string", "maxLength": 16_384, "not": {"pattern": r"\u0000"}}
        if check and name == check.sha256_param:
            field = {"type": "string", "minLength": 64, "maxLength": 64, "pattern": "^[a-fA-F0-9]{64}$"}
        elif name in identity:
            field["pattern"] = _NONBLANK
        properties[name] = field
    if check and check.collision:
        # Setting a default here would collapse omission into an explicit decision.
        properties[check.collision.policy_param] = {"type": "string", "enum": ["stop", "overwrite"]}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


def _path_count(recipe: Recipe) -> int:
    # Successor IDs increase strictly. Count alternatives, including multiple
    # cases leading to one node, without enumerating exponentially many traces.
    counts = {"end": 1}
    for number in range(len(recipe.steps), 0, -1):
        step = recipe.steps[number - 1]
        if isinstance(step, Invoke) and isinstance(step.expect, BranchResult):
            counts[number] = sum(counts[case.next_step] for case in step.expect.cases)
        else:
            dest = next((n for n, _, _ in recipe.successors(number)), "end")
            counts[number] = counts[dest]
    return counts[1]


def _describe(number, step):
    info = {"step": number, "op": step.op, "provider": step.provider}
    if isinstance(step, SetText):
        info["input"] = step.value_param
    elif isinstance(step, ReadFields):
        info["equals"] = sorted(step.plan.parameter_names())
        info["fields"] = len(step.plan.fields)
        info["tables"] = len(step.plan.tables)
    elif isinstance(step, Invoke):
        result = step.expect
        info["expect"] = result.kind
        if step.method:
            info["method"] = step.method
        if step.routes:
            info["route_order"] = list(step.routes.order)
        if step.row_match:
            info["match_row"] = step.row_match.value_param
        if isinstance(result, BranchResult):
            info["cases"] = [
                {"case": case.name, "next": case.next_step, "scope": case.scope,
                 **({"equals": case.equals_param} if case.equals_param else {})}
                for case in result.cases
            ]
        elif isinstance(result, ControlValue):
            info["equals"] = result.value_param
        elif isinstance(result, FileResult):
            info["path"] = result.path_param
            info["sha256"] = result.sha256_param
            if result.collision:
                info["collision_policy"] = result.collision.policy_param
    return info


def _effects(steps):
    names = {item["op"] for item in steps}
    return {
        "enters_text": "set_text" in names,
        "invokes_control": "invoke" in names,
        "foreground_click": any(s.get("method") == "foreground_click" for s in steps),
        "reads_fields": "read_fields" in names,
        "file_result_declared": any(s.get("expect") == "file_sha256" for s in steps),
        "overwrite_option": any("collision_policy" in s for s in steps),
        "business_effect": "unknown",
    }


def preview_recipe(recipe: Recipe, *, cases: list[str] | None = None, details: bool = False) -> dict:
    """Describe the whole declaration and optionally a hypothetical, complete path.

    Even with a selected path the runner requires the whole recipe's parameters.
    Never emit selector text, recipe titles, window labels, file or argument values.
    """
    steps = [_describe(n, step) for n, step in enumerate(recipe.steps, 1)]
    file = recipe.file_result()
    optional = {}
    if file and file.collision:
        optional[file.collision.policy_param] = {
            "allowed": ["stop", "overwrite"],
            "omitted_on_conflict": "file_exists_policy_required",
            "stop_on_conflict": "file_exists_stop",
        }
    result = {
        "schema": "recipe-preview/v1", "mode": "static", "executed": False,
        "window_checked": False, "registration_checked": False,
        "content_trust": "untrusted_observed_data",
        "required": sorted(recipe.parameter_names()), "identity": sorted(recipe.identity_parameters()),
        "optional": optional, "path_count": _path_count(recipe),
        "possible_effects": _effects(steps),
        "branches": [
            {"step": step["step"], "cases": {c["case"]: c["next"] for c in step["cases"]}}
            for step in steps if "cases" in step
        ],
    }
    if file:
        result["file_preflight"] = {
            "path_parameter": file.path_param,
            "hash_parameter": file.sha256_param,
            "if_hash_matches": "already_satisfied",
        }
    selected = steps
    if cases is not None:
        indices = recipe.trace(cases)
        selected = [steps[n - 1] for n in indices]
        result["hypothetical_path"] = {
            "cases": list(cases), "steps": indices,
            "effects": _effects(selected), "last_operation": selected[-1]["op"],
        }
    if details:
        result["steps"] = selected
    return result
