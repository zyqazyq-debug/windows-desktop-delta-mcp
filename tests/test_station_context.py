"""A service window station must never look like a successful empty page."""
import asyncio
import json
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from desktop_core import mcp_server as server
from desktop_core.models import Observation


class StationTests(unittest.TestCase):
    def setUp(self):
        server.reset_observations()
        self.addCleanup(server.reset_observations)

    def test_context_only_never_enumerates_or_checks_foreground(self):
        with patch.object(server, "_station_visible", return_value=True), \
                patch("win32gui.EnumWindows") as enum, patch("win32gui.GetForegroundWindow") as fg:
            self.assertEqual(server.desktop_overview(context_only=True), {"status": "station_visible"})
            enum.assert_not_called()
            fg.assert_not_called()

    def test_read_unavailable_before_backend_screenshot_or_foreground(self):
        for opts, reason in (({"return_value": False}, "noninteractive_window_station"),
                             ({"side_effect": OSError("Secret fixture")}, "window_station_unknown")):
            with self.subTest(reason), patch.object(server, "_station_visible", **opts), \
                    patch("win32gui.EnumWindows") as enum, patch("win32gui.GetForegroundWindow") as fg, \
                    patch.object(server, "_capture") as capture, patch.object(server, "keyboard_focus") as focus, \
                    patch.object(server, "WindowsBackend") as backend, patch.object(server, "sleep") as sleep:
                expected = {"status": "unavailable", "reason": reason, "retryable": False}
                for reply in (server.desktop_overview(context_only=True), server.desktop_overview(99),
                              server.inspect_window(11, 99), server.inspect_window(11, 99, provider="win32"),
                              server.wait_for_owned_window(11, 99), server.wait_for_foreground_change(11, 99),
                              json.loads(server.capture_region(11, 99, (0, 0, 8, 8))[0].text)):
                    self.assertEqual(reply, expected)
                target = asyncio.run(server.wait_for_target(11, 99, query="Synthetic"))
                self.assertEqual(target, {**expected, "samples_this_call": 0, "elapsed_ms": 0})
                for method in (enum, fg, capture, focus, backend, sleep):
                    method.assert_not_called()
                self.assertFalse(server._frames or server._snapshots or server._view_versions)

    def test_station_loss_after_capture_rejects_input_tokens_once(self):
        observation = Observation("Test", 100, 100, [])
        backend = Mock()
        server._remember(backend, observation)
        server._frames.update({name: {"expires": monotonic()+20} for name in ("type", "click")})
        with patch.object(server, "_station_visible", return_value=False), \
                patch("win32gui.GetForegroundWindow") as fg, patch.object(server, "_capture") as capture, \
                patch.object(server, "send_left_click") as click, patch.object(server, "send_unicode") as type_text:
            for response in (server.act(observation.id, "field", "invoke"),
                             server.click_at("click", 1, 1), server.type_at_focus("type", "Demo")):
                self.assertEqual(response, {"status": "blocked", "reason": "noninteractive_window_station",
                                            "retryable": False})
            for method in (fg, capture, click, type_text, backend.execute):
                method.assert_not_called()
        self.assertFalse(server._snapshots or server._frames)

    def test_context_schema_remains_optional_and_read_only(self):
        async def context():
            tools = await server.create_server(read_only=True).list_tools()
            return next(tool for tool in tools if tool.name == "desktop_overview")
        tool = asyncio.run(context())
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertFalse(tool.inputSchema["properties"]["context_only"]["default"])
        self.assertFalse(tool.inputSchema.get("required"))
