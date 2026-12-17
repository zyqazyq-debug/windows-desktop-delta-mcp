"""Batch capture is passive, fallible and subject to normal two-sample confirmation."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from desktop_core.map_observer import command_regions, confirmed_view
from desktop_core.page_map import structure
from desktop_core.passive_cache import _snapshot, cached_view, _PROPERTIES


ROLES = {i: role for i, role in enumerate((
    "Window", "Button", "Text", "Group", "TitleBar", "MenuItem", "MenuBar", "Edit", "Document",
    "Custom", "List", "Table", "ComboBox", "Tree", "TreeItem", "DataGrid", "DataItem", "Pane", "ToolBar",
))}


class Node:
    def __init__(self, role, *children, aid="", name=None, native=None, pid=17, protected=False):
        self.CachedControlType = next((i for i, name in ROLES.items() if name == role), -1)
        self.CachedProcessId, self.CachedNativeWindowHandle = pid, native
        self.CachedIsPassword, self.CachedIsOffscreen = protected, False
        self.CachedAutomationId = aid
        self.CachedClassName, self.CachedIsEnabled = "Demo", True
        self.CachedBoundingRectangle = SimpleNamespace(left=-300, right=-30, top=100, bottom=280)
        self.children, self.name = children, name
        self.reads = 0

    def GetCachedChildren(self):
        return (SimpleNamespace(Length=len(self.children), GetElement=self.children.__getitem__)
                if self.children else None)

    @property
    def CurrentName(self):
        if self.name is None:
            raise AssertionError("Unexpected label request")
        self.reads += 1
        return self.name


def root(*children):
    return Node("Window", *children, native=11)


def scene(name):
    return _snapshot(root(Node("Button", aid="go", name=name)), ROLES, 11, 17)


class CaptureTests(unittest.TestCase):
    def test_no_unrestricted_label_read_or_value_in_the_cache(self):
        self.assertNotIn("Name", _PROPERTIES)
        self.assertNotIn("Value", _PROPERTIES)
        label = Node("Text")
        go = Node("Button", label, aid="go", name="Go", native=23)
        go.CachedBoundingRectangle = SimpleNamespace(left=-290, top=125, right=-200, bottom=175)
        tree = root(Node("Text"), Node("ToolBar", go))
        result = _snapshot(tree, ROLES, 11, 17)
        self.assertEqual(result.metadata["title"], "")
        self.assertIsNone(result.screenshot)
        self.assertEqual((go.reads, label.reads), (1, 0))
        fields, handles = structure(result)
        self.assertEqual(handles, {23: ("Button", "go", "Go")})
        self.assertEqual(command_regions(result, fields), [((10, 25, 100, 75), ("Button", "go", "Go", "ToolBar"), 23)])
        self.assertTrue(all(not el.actions for el in result.elements))

    def test_unknown_or_untrusted_subtree_never_returns_partial_fields(self):
        invalid = [Node(role) for role in ("Edit", "Document", "Custom", "List", "Table", "ComboBox",
                                          "Tree", "TreeItem", "DataGrid", "DataItem", "Unknown", "Window")]
        invalid += [Node("Text", protected=True), Node("Button", protected=True),
                    Node("Group", pid=18), Node("Text", native=11)]
        hidden = Node("Button", aid="other")
        hidden.CachedIsOffscreen = True
        invalid.append(hidden)
        deep = Node("Text")
        for _ in range(18):
            deep = Node("Pane", deep)
        invalid.extend([deep, Node("Group", *(Node("Text") for _ in range(96)))])
        for child in invalid:
            with self.subTest(role=child.CachedControlType):
                first = Node("Button", aid="go")
                self.assertIsNone(_snapshot(root(first, child), ROLES, 11, 17))
                self.assertEqual(first.reads, 0)

    def test_blank_root_caption_only_or_invalid_bounds_fall_back(self):
        self.assertIsNone(_snapshot(root(), ROLES, 11, 17))
        self.assertIsNone(_snapshot(root(Node("Button")), ROLES, 11, 17))
        self.assertIsNone(_snapshot(root(Node("TitleBar", Node("Button", aid="close"))), ROLES, 11, 17))
        tree = root(Node("Button", aid="a"))
        self.assertIsNone(_snapshot(tree, ROLES, 99, 17))
        tree.CachedClassName = "#32770"
        self.assertIsNone(_snapshot(tree, ROLES, 11, 17))
        tree.CachedClassName = "Demo"
        tree.CachedBoundingRectangle.bottom = 0
        self.assertIsNone(_snapshot(tree, ROLES, 11, 17))

    def test_foreground_and_pid_checked_before_and_after_com(self):
        with (patch("pywinauto.uia_defines.IUIA") as provider,
              patch("win32gui.GetForegroundWindow", return_value=11) as fg,
              patch("win32gui.IsWindowVisible", return_value=True),
              patch("win32gui.IsWindowEnabled", return_value=True),
              patch("win32gui.IsIconic", return_value=False),
              patch("win32process.GetWindowThreadProcessId", return_value=(42, 18)) as owner):
            self.assertIsNone(cached_view(11, 17))
            provider.assert_not_called()
            owner.return_value = (42, 17)
            client = provider.return_value
            client.known_control_type_ids = ROLES
            label = Node("Button", aid="go", name="Go")
            client.iuia.ElementFromHandleBuildCache.return_value = root(label)
            for sequence, reads in [([11, 19], 0), ([11, 11, 19], 1), ([11, 11, 11], 1)]:
                fg.side_effect = sequence
                label.reads = 0
                result = cached_view(11, 17)
                self.assertEqual(result is not None, sequence[-1] == 11)
                self.assertEqual(label.reads, reads)


class ConfirmationTests(unittest.TestCase):
    def sample(self, values, fallback=(), checks=True, previous=None):
        self.backend, self.batch, self.wait = Mock(hwnd=11), Mock(side_effect=values), Mock(return_value=True)
        self.backend.observe.side_effect = fallback
        current = Mock(return_value=True) if checks is True else Mock(side_effect=checks)
        return confirmed_view(self.backend, previous, self.wait, batch=self.batch, still_current=current)

    def test_fast_path_also_requires_two_independent_observations(self):
        result = self.sample([scene("New"), scene("New")])
        self.assertFalse(result[-1])
        self.assertEqual(self.batch.call_count, 2)
        self.backend.observe.assert_not_called()
        self.wait.assert_not_called()
        self.assertIsNone(self.sample([scene("A"), scene("B"), scene("C")]))

    def test_slow_path_restores_confirmation_and_does_not_invent_shortcut(self):
        before = self.sample([scene("Before"), scene("Before")])[-2]
        settled = self.sample([scene("Brief"), None], [scene("After"), scene("After")], previous=before)
        self.assertTrue(settled[-1])
        self.wait.assert_called_once()
        for failure in (None, OSError("unsupported")):
            self.assertFalse(self.sample([failure], [scene("After"), scene("After")])[-1])
            self.wait.assert_called_once()
            self.assertEqual(self.backend.observe.call_count, 2)

    def test_withdrawal_never_falls_through_to_another_provider(self):
        for seq in ([False], [True, False], [True, True, False], [True, True, True, False]):
            self.assertIsNone(self.sample([scene("Pending"), scene("Pending")], checks=seq))
            self.backend.observe.assert_not_called()
        self.assertIsNone(self.sample([None], checks=[True, False]))
        self.backend.observe.assert_not_called()
