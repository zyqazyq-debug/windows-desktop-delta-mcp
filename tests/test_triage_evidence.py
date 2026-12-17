import unittest

from examples.triage_recipe_evidence import triage


class TriageEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.parents = [{"role": "Group", "name": name} for name in ("Order actions", "Shipment actions")]
        self.selector = {"role": "Button", "name": "Details"}
        self.evidence = {
            "content_trust": "untrusted_observed_data",
            "selector": self.selector,
            "truncated": False,
            "matching_count": 2,
            "candidates": [{"role": "Button", "name": "Details", "parent": parent} for parent in self.parents],
        }
        self.receipt = {"next_action": "review_evidence", "reason": "page_changed", "step": 2,
                        "phase": "not_dispatched", "evidence": self.evidence}

    def test_uses_only_a_unique_known_parent(self):
        candidate = triage(self.receipt, {"name": "Order actions"})
        self.assertEqual(candidate, {"decision": "propose_selector",
                         "selector": {**self.selector, "within": self.parents[0]}})
        self.assertNotIn("within", self.evidence["selector"])
        handoff = triage(self.receipt)
        self.assertEqual(handoff["decision"], "needs_ai")
        self.assertIn("within", handoff["proposal_format"]["selector_keys"])
        self.parents[1]["name"] = "Order actions"
        self.assertEqual(triage(self.receipt, self.parents[0])["decision"], "needs_ai")

    def test_routine_stops_do_not_become_ai_requests_or_automatic_retries(self):
        for reason, decision in (("ambiguous_row", "require_unique_key"), ("row_missing", "check_identifier"),
                                 ("branch_loading_timeout", "observe_without_replay"),
                                 ("field_identity_mismatch", "check_current_record"),
                                 ("interrupted_run", "reconcile_before_retry")):
            result = triage({**self.receipt, "reason": reason}, self.parents[0])
            self.assertEqual(result, {"decision": decision, "allow_replay": False})
        self.assertEqual(triage({"next_action": "review_recipe", "reason": "branch_not_verified"})["decision"],
                         "verify_path")
        packet = triage({**self.receipt, "reason": "unknown_branch"})
        self.assertEqual(packet["decision"], "needs_ai")
        self.assertIn("case_keys", packet["proposal_format"])

    def test_partial_evidence_and_prior_scope_cannot_authorize_a_new_target(self):
        self.evidence["truncated"] = True
        self.assertEqual(triage(self.receipt, self.parents[0])["decision"], "needs_ai")
        self.evidence["truncated"] = False
        self.receipt["phase"] = "awaiting_result"
        self.assertEqual(triage(self.receipt, self.parents[0])["decision"], "needs_ai")
        self.receipt["phase"] = "not_dispatched"
        self.selector["within"] = {"role": "Pane", "automation_id": "original"}
        self.assertEqual(triage(self.receipt, self.parents[0])["decision"], "needs_ai")
        self.selector["within"] = self.parents[0]
        self.assertEqual(triage(self.receipt, self.parents[0])["decision"], "needs_ai")
        self.receipt.pop("evidence")
        self.assertEqual(triage(self.receipt), {"decision": "needs_evidence"})
        self.receipt["next_action"] = "stop"
        self.assertEqual(triage(self.receipt), {"decision": "not_applicable"})
