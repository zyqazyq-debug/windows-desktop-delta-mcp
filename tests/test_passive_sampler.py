"""Sampling decisions without a desktop, input hook, screenshot or real text provider."""
from types import SimpleNamespace
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

from desktop_core.map_observer import (confirmed_view, related_handoff, sample_delay, ForegroundVisit,
                                       holding_click, short_click, window_transition, physical_coordinates,
                                       pointer_command)
from desktop_core.models import Element, Observation
from desktop_core.windows import WindowsBackend, _learning_control


def view(label, *, value=""):
    edit = Element("q", "Edit", value, (1, 1, 80, 25), "uia", ["set_text"], text_source="uia_value",
                   locator={"automation_id": "query"})
    button = Element("b", "Button", label, (1, 30, 90, 59), "uia", ["invoke"], text_source="control_name")
    return Observation("test", 100, 100, [button, edit], {"window_class": "Example"})


class PassiveSamplerTests(unittest.TestCase):
    def test_thread_dpi_context_never_changes_process_and_restores_on_error(self):
        dpi = Mock(side_effect=[None, 38, 19])
        user32 = SimpleNamespace(SetThreadDpiAwarenessContext=dpi)
        with patch("desktop_core.map_observer.ctypes.windll", new=SimpleNamespace(user32=user32)):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                with physical_coordinates():
                    raise RuntimeError("cancelled")
            self.assertEqual(dpi.call_count, 3)
            dpi.assert_called_with(38)
            user32.SetThreadDpiAwarenessContext = None
            with physical_coordinates():
                pass

    def test_pointer_and_native_control_must_agree(self):
        left, right = ("Button", "a", "A"), ("Button", "b", "B")
        regions = [((0, 0, 20, 20), left, 9), ((20, 0, 40, 20), right, 11)]
        child = Mock(return_value=False)
        self.assertEqual(pointer_command(regions, (15, 15), 1, 9, child), left)
        self.assertIsNone(pointer_command(regions, (15, 15), 1, 11, child))
        self.assertIsNone(pointer_command(regions, (15, 15), 1, 15, child))
        self.assertEqual(pointer_command(regions, (20, 15), 1, 11, child), right)
        child.return_value = True
        self.assertEqual(pointer_command(regions, (15, 15), 1, 15, child), left)
        child.assert_called_with(9, 15)
        shared = [((0, 0, 20, 20), left, None), ((0, 0, 20, 20), right, None)]
        self.assertIsNone(pointer_command(shared, (1, 2), 1, 1, child))
        self.assertEqual(pointer_command(shared[:1], (1, 2), 1, 1, child), left)

    def test_click_acceleration_only_for_a_recent_known_command(self):
        hint = (1., "pointer_observed", ("Button", "go", "Go"))
        self.assertTrue(holding_click(True, 1., 1.12))
        self.assertFalse(holding_click(False, 1., 1.05))
        self.assertFalse(holding_click(True, 1., 1.6))
        self.assertTrue(short_click(True, hint, 1., 1.2))
        self.assertFalse(short_click(False, hint, 1., 1.2))
        self.assertFalse(short_click(True, None, 1., 1.2))
        self.assertFalse(short_click(True, (1., "focus_observed", hint[2]), 1., 1.2))
        self.assertFalse(short_click(True, hint, 1.1, 1.2))
        self.assertFalse(short_click(True, hint, 1., 2.1))

    def test_related_handoff_requires_owner_and_pid_and_stops_on_takeover(self):
        stop = Event()
        with patch("win32gui.GetForegroundWindow", side_effect=[0, 42, 43, 44, 45]) as focus, \
                patch("win32process.GetWindowThreadProcessId", side_effect=[(0, 8), (0, 8), (0, 9), (0, 8)]), \
                patch("win32gui.GetWindow", side_effect=[7, 4]):
            self.assertTrue(related_handoff(7, 88, 7, 8, stop))
            self.assertTrue(related_handoff(7, 43, 7, 8, stop))
            self.assertFalse(related_handoff(7, 44, 7, 8, stop))
            self.assertFalse(related_handoff(7, 88, 7, 8, stop))
            self.assertFalse(related_handoff(7, 88, 8, 8, stop))
            stop.set()
            self.assertFalse(related_handoff(7, 88, 7, 8, stop))
            self.assertEqual(focus.call_count, 5)

    def test_owned_dialog_return_preserves_command_with_hidden_owner(self):
        via = ("pointer_observed", ("Button", "ok", "Confirm"))
        self.assertEqual(window_transition(1, 88, 2, 1, via), (False, via))
        self.assertEqual(window_transition(2, 1, 1, 88, via), (False, via))
        self.assertEqual(window_transition(2, 1, 3, 4, via), (False, None))
        self.assertEqual(window_transition(1, 88, 2, 88, None), (True, None))

    def test_confirm_changed_structure_but_do_not_count_values(self):
        backend, ready = Mock(hwnd=2), Mock(return_value=True)
        backend.observe.side_effect = [view("Start"), view("Start", value="A"), view("Start", value="B")]
        first = confirmed_view(backend, None, ready)
        self.assertIsNotNone(first)
        self.assertFalse(first[-1])
        next_view = confirmed_view(backend, first[-2], ready)
        self.assertFalse(next_view[-1])
        self.assertEqual(next_view[-2], first[-2])
        self.assertEqual(backend.observe.call_args_list, [call(learning=True)] * 3)
        ready.assert_called_once_with()

    def test_transient_shape_is_never_a_confirmed_route(self):
        backend = Mock(hwnd=3)
        backend.observe.side_effect = [view("Before"), view("Before")]
        last = confirmed_view(backend, None, lambda: True)[-2]
        backend.observe.side_effect = [view("Not ready"), view("Done"), view("Done")]
        result = confirmed_view(backend, last, lambda: True)
        self.assertTrue(result[-1])
        self.assertEqual(result[0].elements[0].text, "Done")
        partial = view("Before")
        partial.elements = partial.elements[1:]
        backend.observe.side_effect = [partial, view("Done"), view("Done")]
        self.assertFalse(confirmed_view(backend, last, lambda: True)[-1])
        backend.observe.side_effect = [view(s) for s in ("A", "B", "C")]
        self.assertIsNone(confirmed_view(backend, None, lambda: True))

    def test_pause_or_focus_change_interrupts_confirmation(self):
        backend = Mock(hwnd=2)
        backend.observe.return_value = view("Start")
        self.assertIsNone(confirmed_view(backend, None, lambda: False))
        backend.observe.assert_called_once_with(learning=True)
        lib = Mock()
        visit = ForegroundVisit(lib, "app", Mock())
        with patch("win32gui.GetForegroundWindow", return_value=7), patch.object(visit, "break_route") as cut:
            self.assertFalse(visit.update("Demo", 0, [], hwnd=2))
            cut.assert_called_once()
        lib.eligible.assert_not_called()

    def test_idle_and_slow_windows_back_off(self):
        self.assertLess(sample_delay(0, .01), sample_delay(2, .01))
        self.assertGreaterEqual(sample_delay(3, .01), 1)
        self.assertGreaterEqual(sample_delay(0, .65), 1.3)
        self.assertLessEqual(sample_delay(3, 80), 3)

    def test_skip_content_and_protected_fields_without_touching_their_provider(self):
        for role in ("Document", "Window", "Text", "ListItem", "DataItem", "Table"):
            self.assertEqual(_learning_control(None, role, False), ("", "", "control_name", []))
        self.assertEqual(_learning_control(None, "Edit", True), ("", "", "control_name", []))
        control = SimpleNamespace(element_info=SimpleNamespace(name="Open report"))
        self.assertEqual(_learning_control(control, "Button", False)[0], "Open report")
        backend = object.__new__(WindowsBackend)
        backend.backend, backend.screenshots = "uia", True
        with self.assertRaisesRegex(ValueError, "without_screenshots"):
            backend.observe(learning=True)

    def test_no_text_pattern_read_even_when_an_edit_contains_private_text(self):
        class Sensitive:
            @property
            def DocumentRange(self):
                raise AssertionError("unexpected document read")

        control = SimpleNamespace(iface_text=Sensitive(), element_info=SimpleNamespace(automation_id="q"),
                                  iface_value=SimpleNamespace(CurrentIsReadOnly=False, CurrentValue="Sensitive"))
        name, _, source, actions = _learning_control(control, "Edit", False)
        self.assertEqual((name, source, actions), ("", "uia_value", ["set_text"]))
        control.iface_value.CurrentIsReadOnly = True
        self.assertEqual(_learning_control(control, "Edit", False)[1], "")
        control.iface_value.CurrentIsReadOnly = False
        control.element_info.automation_id = ""
        self.assertEqual(_learning_control(control, "Edit", False)[1], "")
