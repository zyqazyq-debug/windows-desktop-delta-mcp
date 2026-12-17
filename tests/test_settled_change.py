"""No live desktop access. A fake clock labels each sample and lets a caller cancel."""
import asyncio
from contextlib import ExitStack
import json
import unittest
from unittest.mock import Mock, patch

from desktop_core import mcp_server as server
from desktop_core.models import Element, Observation


def node(key, text, role="Text", enabled=True, parent=None):
    return Element(key, role, text, (1, 1, 30, 20), "uia", enabled=enabled, parent_id=parent)


def screen(value="Empty", detail="No row", *, more=(), enabled=True, scoped=False):
    meta = {"title": "Fixture", "window_class": "Fixture", "backend": "uia"}
    if scoped:
        meta["scope_root"] = "state"
    return Observation("fixture", 320, 190, [node("state", value, enabled=enabled),
                       node("row", detail), *more], meta)


class SettledChangeTests(unittest.TestCase):
    def setUp(self):
        server.reset_observations()
        self.addCleanup(server.reset_observations)
        self.t = 0
        self.clock = lambda: self.t / 1000
        self.backend = Mock(hwnd=42, pid=17, backend="uia", last_enumerated=2)
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(server, "WindowsBackend", return_value=self.backend))
        self.patches.enter_context(patch.object(server, "monotonic", self.clock))
        self.patches.enter_context(patch.object(server.asyncio, "sleep", side_effect=self.advance))

    def advance(self, seconds):
        self.assertGreater(seconds, 0)
        self.t += max(1, round(seconds * 1000))

    def start(self, initial=None, **kw):
        self.backend.observe.return_value = initial or screen()
        self.baseline = server.inspect_window(42, 17, **kw)
        self.version = self.baseline["version"]
        self.backend.observe.reset_mock()
        return self.version

    def wait(self, *, version=None, **kw):
        options = dict(timeout_ms=1300, interval_ms=100, settle_ms=200, ready_text="Ready")
        options.update(kw)
        return server.wait_for_control_change(version or self.version, **options)

    def test_legacy_first_change_and_timeout_are_compatible(self):
        self.start()
        self.backend.observe.return_value = screen()
        empty = server.wait_for_control_change(self.version, timeout_ms=300)
        self.assertEqual(set(empty), {"status", "view"})
        self.assertEqual((empty["status"], empty["view"]["upserted"]), ("timeout", []))
        self.backend.observe.return_value = screen("Loading")
        hit = server.wait_for_control_change(self.version, timeout_ms=0)
        self.assertEqual((hit["status"], hit["view"]["upserted"][0]["text"]), ("changed", "Loading"))

    def test_skip_a_long_loading_pause_then_late_result(self):
        self.start()
        self.backend.observe.side_effect = lambda: (
            screen("Loading") if self.t < 600 else screen("Ready", "Partial" if self.t < 780 else "Final row"))
        result = self.wait(ready_role="text")
        view = result["view"]
        self.assertTrue(result["settled"])
        self.assertEqual((result["status"], view["mode"], view["base_version"]), ("changed", "delta", self.version))
        self.assertEqual([r["text"] for r in view["upserted"]], ["Ready", "Final row"])
        self.assertGreaterEqual(result["stable_for_ms"], 200)
        self.assertGreaterEqual(result["elapsed_ms"], 1000)
        self.assertEqual(result["samples_this_call"], self.backend.observe.call_count)
        self.assertEqual(len(server._view_versions), 2)
        self.assertEqual(len(server._snapshots), 2)
        self.assertEqual(server.find_controls(view["observation_id"], query="Final row")["matching_count"], 1)
        self.assertNotIn("Partial", json.dumps(result))

    def test_timeout_states_are_not_actionable(self):
        for expected, current in [
            ("unchanged", screen()),
            ("ready_target_missing", screen("Loading")),
            ("ready_target_missing", screen("Ready soon")),
            ("ready_target_disabled", screen("Ready", enabled=False)),
            ("ambiguous_ready_target", screen("Ready", more=[node("other", "Ready")])),
        ]:
            with self.subTest(expected):
                self.t = 0
                self.start()
                ids, versions = set(server._snapshots), set(server._view_versions)
                self.backend.observe.return_value = current
                result = self.wait(timeout_ms=400)
                self.assertEqual((result["status"], result["reason"]), ("timeout", expected))
                self.assertNotIn("view", result)
                self.assertEqual((set(server._snapshots), set(server._view_versions)), (ids, versions))
                self.assertNotIn("Ready", json.dumps(result))

    def test_stale_ready_target_must_disappear_or_be_disabled(self):
        self.start(screen("Ready", "Old"))
        self.backend.observe.return_value = screen("Ready", "Unrelated")
        self.assertEqual(self.wait(timeout_ms=400)["reason"], "ready_target_not_rearmed")
        self.backend.observe.side_effect = lambda: screen("Ready", "New", enabled=self.t >= 600)
        self.assertEqual(self.wait()["status"], "changed")

    def test_duplicate_can_be_resolved_without_guessing(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen(
            "Ready", more=[node("other", "Ready")] if self.t < 300 else [])
        hit = self.wait()
        self.assertTrue(hit["settled"])
        self.assertGreaterEqual(hit["elapsed_ms"], 500)
        self.assertEqual([r["id"] for r in hit["view"]["upserted"]], ["state"])

    def test_role_and_text_must_both_match_the_same_control(self):
        self.start()
        self.backend.observe.return_value = screen("Ready", more=[node("other", "Ready", "Button")])
        self.assertEqual(self.wait(ready_role="Edit")["reason"], "ready_target_missing")
        self.assertTrue(self.wait(ready_role="button")["settled"])

    def test_new_baseline_is_never_substituted_for_stability(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen("Loading" if self.t < 150 else "Empty")
        self.assertEqual(self.wait(ready_text=None)["reason"], "reverted")

    def test_content_after_preview_restarts_timing(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen("Ready", "r" * 540 + str(self.t))
        reply = self.wait(timeout_ms=400)
        self.assertEqual(reply["reason"], "not_stable")
        self.assertNotIn("view", reply)

    def test_changed_without_explicit_predicate(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen("Phase 1" if self.t < 100 else "Phase 2")
        reply = self.wait(ready_text=None)
        self.assertTrue(reply["settled"])
        self.assertGreaterEqual(reply["elapsed_ms"], 300)
        self.assertEqual(reply["view"]["upserted"][0]["text"], "Phase 2")

    def test_220ms_placeholder_needs_readiness_not_just_200ms_of_quiet(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen("Loading" if self.t < 220 else "Empty")
        quiet_only = self.wait(ready_text=None, interval_ms=250)
        self.assertEqual(quiet_only["view"]["upserted"][0]["text"], "Loading")
        self.t = 0
        checked = self.wait(interval_ms=250)
        self.assertEqual(checked["reason"], "reverted")
        self.assertNotIn("view", checked)

    def test_missing_parent_must_not_look_like_an_empty_panel(self):
        self.start(screen(more=[node("item", "Empty", parent="state")]))
        page = server.inspect_window(42, 17, observation_id=self.baseline["observation_id"], parent_id="state")
        current = screen()
        current.elements = [node("replacement", "Ready")]
        self.backend.observe.return_value = current
        self.assertEqual(self.wait(version=page["version"]),
                         {"status": "resync_required", "reason": "parent_unavailable"})

    def test_many_samples_do_not_evict_versions_or_observations(self):
        self.start()
        self.backend.observe.side_effect = lambda: screen("Loading" if self.t < 7400 else "Ready")
        outcome = self.wait(timeout_ms=9000)
        self.assertGreater(outcome["samples_this_call"], 64)
        self.assertEqual(outcome["view"]["base_version"], self.version)
        self.assertEqual(len(server._snapshots), 2)
        self.assertEqual(len(server._view_versions), 2)

    def test_station_loss_while_waiting_stops_before_next_read(self):
        self.start()
        self.backend.observe.return_value = screen("Loading")
        with patch.object(server, "_station_visible", side_effect=[True, False]):
            reply = self.wait()
        self.assertEqual(reply, {"status": "unavailable", "reason": "noninteractive_window_station",
                                 "retryable": False})
        self.assertEqual(self.backend.observe.call_count, 1)
        self.assertEqual(len(server._snapshots), 1)

    def test_replaced_scope_is_never_returned_as_a_fresh_page(self):
        self.start()
        self.backend.backend = "win32"
        self.backend.observe.return_value = screen("Ready")
        outcome = self.wait()
        self.assertEqual(outcome["status"], "resync_required")
        self.assertNotIn("view", outcome)

    def test_other_mcp_calls_can_finish_during_a_wait(self):
        self.start()
        self.backend.observe.return_value = screen("Loading")

        async def run():
            entered = asyncio.Event()
            parked = asyncio.Event()

            async def pause(_):
                entered.set()
                await parked.wait()

            instance = server.create_server(read_only=True)
            with patch.object(server.asyncio, "sleep", side_effect=pause):
                pending = asyncio.create_task(instance.call_tool("wait_for_control_change", {
                    "since_version": self.version, "timeout_ms": 500, "settle_ms": 200, "ready_text": "Ready"}))
                await asyncio.wait_for(entered.wait(), 2)
                try:
                    _, state = await asyncio.wait_for(
                        instance.call_tool("desktop_overview", {"context_only": True}), 2)
                    self.assertEqual(state, {"status": "station_visible"})
                    self.assertFalse(pending.done())
                finally:
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending

        asyncio.run(run())
        self.assertEqual(set(server._view_versions), {self.version})
        self.assertEqual(len(server._snapshots), 1)

    def test_guard_requires_complete_scoped_page(self):
        self.start(limit=1)
        self.assertEqual(self.wait()["reason"], "ready_requires_complete_page")
        self.backend.observe.assert_not_called()
        self.start(offset=1)
        self.assertEqual(self.wait()["status"], "resync_required")
        self.start(limit=2)
        self.backend.observe.return_value = screen("Ready", more=[node("hidden", "Ready")])
        self.assertEqual(self.wait()["reason"], "ready_requires_complete_page")

    def test_scope_stays_inside_region(self):
        self.start(region=(0, 0, 80, 80))
        outside = node("elsewhere", "Ready")
        outside.box = (200, 100, 250, 120)
        self.backend.observe.return_value = screen("Loading", more=[outside])
        result = self.wait()
        self.assertEqual(result["reason"], "ready_target_missing")
        self.assertNotIn("elsewhere", json.dumps(result))

    def test_live_subtree_never_widens_and_cannot_dispatch(self):
        self.start()
        scoped = Mock(hwnd=42, pid=17, backend="uia", last_enumerated=2, scope_key="bound-node")
        scoped.observe.return_value = screen(scoped=True)
        scoped.subtree.return_value = scoped
        self.backend.subtree.return_value = scoped
        anchor = server.inspect_window(42, 17, observation_id=self.baseline["observation_id"], live_root_id="state")
        scoped.observe.side_effect = lambda: screen("Ready", scoped=True)
        hit = self.wait(version=anchor["version"])
        self.backend.observe.assert_not_called()
        self.assertTrue(hit["view"]["version"].startswith("sub:"))
        ref = hit["view"]["observation_id"]
        self.assertEqual(server.act(ref, "row", "set_text")["reason"], "full_window_observation_required")
        self.assertEqual(self.wait(version=hit["view"]["version"])["reason"], "subtree_observation_expired")

    def test_session_reset_during_poll_cannot_publish_a_snapshot(self):
        self.start()

        def reset():
            server.reset_observations()
            return screen("Ready")

        self.backend.observe.side_effect = reset
        self.assertEqual(self.wait()["status"], "resync_required")
        self.assertFalse(server._snapshots)
        self.assertFalse(server._view_versions)

    def test_window_loss_after_partial_reply_returns_no_content(self):
        self.start()
        self.backend.observe.side_effect = [screen("Loading"), ValueError("SYN-HIDDEN-PIECE")]
        result = self.wait()
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("SYN-HIDDEN-PIECE", json.dumps(result))
        self.assertEqual(len(server._view_versions), 1)

    def test_cancellation_leaves_only_the_base(self):
        self.start()
        self.backend.observe.return_value = screen("Ready")
        with patch.object(server.asyncio, "sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                self.wait()
        self.assertEqual(set(server._view_versions), {self.version})
        self.assertEqual(set(server._snapshots), {self.baseline["observation_id"]})

    def test_bad_parameters_rejected_before_observing(self):
        self.start()
        for args in ({"interval_ms": 80}, {"settle_ms": 60}, {"settle_ms": 5001}, {"settle_ms": 0},
                     {"settle_ms": 200, "timeout_ms": 190}, {"ready_text": " "}, {"ready_text": "x"*241},
                     {"ready_text": None, "ready_role": "Text"}, {"ready_role": ""}):
            with self.subTest(args), self.assertRaises(ValueError):
                self.wait(**args)
        self.backend.observe.assert_not_called()

    def test_tool_keeps_name_permissions_and_new_optional_inputs(self):
        async def tools():
            return {t.name: t for t in await server.create_server(read_only=True).list_tools()}
        tool = asyncio.run(tools())["wait_for_control_change"]
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertEqual(tool.inputSchema["required"], ["since_version"])
        self.assertTrue({"settle_ms", "ready_text", "ready_role"} <= set(tool.inputSchema["properties"]))
        self.assertEqual(tool.inputSchema["properties"]["settle_ms"]["default"], 0)
