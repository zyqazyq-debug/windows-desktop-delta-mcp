"""Observe post-invoke alternatives. Only a new, stable and unique match may advance."""

from time import monotonic, sleep

from .recipe_desktop import Review, confirmed_value, resolve


def _matches(expect, scope, observation, page_id, parameters, provider):
    hits = []
    for case in expect.cases:
        if (case.scope, case.page_id) != (scope, page_id):
            continue
        if case.marker:
            marker = resolve(
                observation.elements, case.marker, provider=provider,
                expected_page_id=case.page_id, current_page_id=page_id,
            )
            if marker is None or (case.equals_param and confirmed_value(marker) != parameters[case.equals_param]):
                continue
        hits.append(case)
    return hits


def before_branch(expect, observation, owned, page_id, parameters, provider):
    if owned:
        raise Review("unexpected_owned_window", len(owned))
    if _matches(expect, "same_window", observation, page_id, parameters, provider):
        raise Review("effect_already_present_before_invoke")


def continuation_guard(recipe, receipt, parameters):
    """A marker may change without changing the structural page ID."""
    choices = receipt.get("branch_choices")
    if not choices or choices[-1]["next_step"] != receipt["step"]:
        return None
    choice = choices[-1]
    step = recipe.steps[choice["step"] - 1]

    def check(observation, page_id):
        matches = _matches(step.expect, choice["scope"], observation, page_id, parameters, step.provider)
        if [hit.name for hit in matches] != [choice["case"]]:
            raise _stop("branch_changed", step, choice["scope"], page_id, matches)

    return check


def wait_branch(desktop, hwnd, step, parameters, timeout):
    expect = step.expect
    deadline = monotonic() + timeout
    previous = None
    scope, page_id, hits = None, None, []
    while True:
        windows = desktop.owned(hwnd)
        if len(windows) > 1:
            raise Review("ambiguous_owned_window", len(windows))
        scope = "owned_window" if windows else "same_window"
        window = next(iter(windows), hwnd)
        try:
            _, observation, page_id = desktop.snapshot(window, step.provider, deadline - monotonic())
            hits = _matches(expect, scope, observation, page_id, parameters, step.provider)
        except Review as exc:
            if exc.reason not in ("provider_not_ready", "provider_read_timeout"):
                raise
            page_id, hits = None, []
        if len(hits) > 1:
            raise _stop("ambiguous_branch", step, scope, page_id, hits)
        if hits:
            # Values and row identities must settle too. A structural page key can stay
            # unchanged while a virtualized list is still being populated.
            current = (window, hits[0].name, observation.fingerprint())
            if previous == current and desktop.owned(hwnd) == windows:
                return window, hits[0]
            previous = current
        else:
            previous = None
        left = deadline - monotonic()
        if left <= 0:
            if page_id in expect.loading_pages:
                reason = "branch_loading_timeout"
            elif page_id is None or hits or (scope == "same_window" and page_id == step.page_id):
                reason = "branch_unconfirmed"
            else:
                reason = "unknown_branch"
            raise _stop(reason, step, scope, page_id, hits)
        sleep(min(0.1, left))


def _stop(reason, step, scope, page_id, hits):
    return Review(reason, len(hits), evidence={
        "selector": step.target.model_dump(exclude_none=True),
        "provider": step.provider, "expected_page_ids": sorted({case.page_id for case in step.expect.cases}),
        "current_page_id": page_id, "scope": scope, "matching_count": len(hits),
        "matched_cases": [c.name for c in hits], "candidates": [], "truncated": False,
        "content_trust": "untrusted_observed_data",
    })
