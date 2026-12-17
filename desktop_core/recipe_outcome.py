"""Derive a caller's next action from a single recipe execution receipt."""


def _next_action(receipt):
    status = receipt.get("status")
    reason = receipt.get("reason")
    if status in ("verified", "already_satisfied"):
        if receipt.get("output_ephemeral") and "output" not in receipt:
            return "read_recipe_output" if receipt.get("can_read_output") else "read_fields"
        return "done"
    if status == "running":
        return "read_status"
    if status == "busy" and reason == "application_in_use" and receipt.get("request_id"):
        return "retry_same_request"
    if status == "recipe_missing":
        return "review_recipe"
    if status == "needs_review":
        if reason in ("branch_not_verified", "verification_path_mismatch"):
            return "review_recipe"
        if reason in ("file_exists_stop", "service_stopped"):
            return "stop"
        if (
            reason == "file_result_unconfirmed"
            and receipt.get("can_recheck_file") is True
            and receipt.get("operation") in ("verify", "run")
            and receipt.get("request_id")
        ):
            return "recheck_file_same_request"
        if receipt.get("phase") == "not_dispatched" and receipt.get("steps_verified") == 0:
            if reason == "file_exists_policy_required":
                return "request_user_policy"
            if reason == "route_not_verified":
                return "review_recipe"
    return "review_evidence"


def with_next_action(receipt):
    return {**receipt, "next_action": _next_action(receipt)}
