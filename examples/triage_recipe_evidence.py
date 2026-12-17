"""Classify routine stops before asking for interpretation. Never dispatch, retry or update rules."""


_DECISIONS = {
    "branch_not_verified": "verify_path",
    "verification_path_mismatch": "check_expected_path",
    "ambiguous_row": "require_unique_key",
    "row_missing": "check_identifier",
    "row_key_unavailable": "check_key_column",
    "value_unconfirmed": "check_current_record",
    "field_identity_mismatch": "check_current_record",
    "branch_loading_timeout": "observe_without_replay",
    "branch_unconfirmed": "observe_without_replay",
    "fields_not_settled": "observe_without_replay",
    "unexpected_owned_window": "inspect_dialog",
    "ambiguous_owned_window": "inspect_dialog",
    "interrupted_run": "reconcile_before_retry",
    "interrupted_after_dispatch_intent": "reconcile_before_retry",
    "dispatch_not_confirmed": "reconcile_before_retry",
    "dispatch_outcome_unknown": "reconcile_before_retry",
    "variant_binding_mismatch": "review_current_binding",
}


def triage(receipt, expected_parent=None):
    """Propose a narrower selector or return the evidence an upstream AI would need."""
    if receipt.get("next_action") in ("review_recipe", "review_evidence") and receipt.get("reason") in _DECISIONS:
        return {"decision": _DECISIONS[receipt["reason"]], "allow_replay": False}
    if receipt.get("next_action") != "review_evidence":
        return {"decision": "not_applicable"}
    evidence = receipt.get("evidence")
    if not isinstance(evidence, dict) or evidence.get("content_trust") != "untrusted_observed_data":
        return {"decision": "needs_evidence"}

    handoff = {
        "decision": "needs_ai",
        "reason": receipt.get("reason"),
        "step": receipt.get("step"),
        "phase": receipt.get("phase"),
        "evidence": evidence,
        "proposal_format": {
            "selector_keys": ["role", "name", "automation_id", "within"],
            "within_keys": ["role", "name", "automation_id"],
        },
    }
    if receipt.get("reason") in {"ambiguous_branch", "unknown_branch", "branch_changed"}:
        handoff["proposal_format"] = {"case_keys": ["name", "page_id", "scope", "marker", "equals_param", "next_step"]}
        return handoff
    candidates = evidence.get("candidates", [])
    selector = evidence.get("selector") or {}
    if (
        receipt.get("phase") != "not_dispatched"
        or receipt.get("reason") not in {"ambiguous_control", "page_changed"}
        or evidence.get("truncated") is not False
        or len(candidates) < 2
        or len(candidates) != evidence.get("matching_count")
        or not isinstance(expected_parent, dict)
        or not (expected_parent.get("name") or expected_parent.get("automation_id"))
    ):
        return handoff
    if any(key not in {"role", "name", "automation_id"} or not isinstance(value, str) or not value
           for key, value in expected_parent.items()):
        return handoff

    matches = []
    for candidate in candidates:
        parent = candidate.get("parent") or {}
        if not parent.get("role") or any(not parent.get(key) for key in expected_parent):
            return handoff
        if all(parent[key] == value for key, value in expected_parent.items()):
            matches.append(parent)
    if len(matches) != 1 or not selector.get("role") or not (selector.get("name") or selector.get("automation_id")):
        return handoff
    within = {"role": matches[0]["role"], **expected_parent}
    # A second "within" would replace an existing ancestor constraint.
    if selector.get("within"):
        return handoff
    return {"decision": "propose_selector", "selector": {**selector, "within": within}}
