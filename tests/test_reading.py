import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop_core import mcp_server as mcp
from desktop_core.document_reader import SelectedExport
from desktop_core.models import Element, Observation
from desktop_core.windows import _bounded_text


def node(key, role, text="", parent=None):
    return Element(key, role, text, (1, 1, 12, 14), "uia", parent_id=parent)


class UnicodeTextTests(unittest.TestCase):
    def test_provider_cap_counts_utf16_without_splitting_a_character(self):
        self.assertEqual(_bounded_text("A😀B", 2), ("A", True))
        self.assertEqual(_bounded_text("A😀B", 3), ("A😀", True))
        self.assertEqual(_bounded_text("😀", 2), ("😀", False))


def tree(nodes, window_class="Chrome_WidgetWin_1"):
    return Observation("test-window", 100, 100, nodes, {"backend": "uia", "window_class": window_class, "title": "Fixture"})


class SnapshotReadingTests(unittest.TestCase):
    def setUp(self):
        mcp.reset_observations()
        self.shell = tree([node("root", "Window"), node("p", "Pane", parent="root")])
        self.content = tree([node("root", "Window"), node("d", "Document", parent="root"),
                             node("n", "Text", "long " * 150 + "Straße", "d"),
                             node("b", "Button", "Save", "root")])
        self.backend = Mock(hwnd=42, pid=17, backend="uia")

    def inspect(self, *observations, **args):
        self.backend.observe.side_effect = observations
        with patch.object(mcp, "WindowsBackend", return_value=self.backend):
            return mcp.inspect_window(42, 17, **args)

    @patch.object(mcp, "sleep")
    def test_retry_once_on_shell_and_cached_lookup_never_resamples(self, delay):
        result = self.inspect(self.shell, self.content, limit=1)
        self.assertEqual((result["samples_this_call"], result["web_content"]), (2, "document_observed"))
        delay.assert_called_once_with(0.35)
        ref = result["observation_id"]
        found = mcp.find_controls(ref, "STRASSE", role="text", root_id="d")
        self.assertEqual(found["matching_count"], 1)
        self.assertIn("Straße", found["elements"][0]["text"])
        self.assertGreater(found["elements"][0]["text_offset"], 0)
        self.assertEqual(mcp.find_controls(ref, "Save", root_id="d")["status"], "no_match_in_snapshot")
        self.assertEqual(mcp.find_controls(ref, "save", exact=True)["elements"][0]["id"], "b")
        self.assertEqual(mcp.inspect_window(42, 17, observation_id=ref)["samples_this_call"], 0)
        self.assertEqual(self.backend.observe.call_count, 2)
        self.assertEqual(ref, self.content.id)

    @patch.object(mcp, "sleep")
    def test_shell_is_reported_and_existing_poll_does_not_repeat_delay(self, delay):
        first = self.inspect(self.shell, self.shell)
        self.assertEqual((first["web_content"], first["samples_this_call"]), ("shell_only", 2))
        delta = self.inspect(self.content, since_version=first["version"])
        self.assertEqual(delta["metadata_changes"]["web_content"], "document_observed")
        self.assertEqual(delta["samples_this_call"], 1)
        delay.assert_called_once()

    @patch.object(mcp, "sleep")
    def test_ready_document_and_non_chromium_each_take_one_sample(self, delay):
        self.assertEqual(self.inspect(self.content)["samples_this_call"], 1)
        regular = tree(self.shell.elements, "RichEditEditor")
        self.assertNotIn("web_content", self.inspect(regular))
        delay.assert_not_called()

    @patch.object(mcp, "sleep")
    def test_second_sample_losing_target_never_returns_actionable_old_tree(self, _):
        with self.assertRaisesRegex(ValueError, "window_process_changed"):
            self.inspect(self.shell, ValueError("window_process_changed"))
        self.assertFalse(mcp._snapshots)

    def test_text_pages_pin_one_reading_and_expired_ids_fail(self):
        first = self.inspect(self.content)
        ref = first["observation_id"]
        self.backend.element_text.return_value = ("First\nSecond", "uia_text_pattern", False)
        one = mcp.read_element_text(ref, "d", limit=8)
        self.assertEqual(one["text"], "First\n")
        two = mcp.read_element_text(ref, "d", offset=one["next_offset"], text_id=one["text_id"])
        self.assertEqual(two["text"], "Second")
        self.backend.element_text.assert_called_once()
        self.assertEqual(mcp.read_element_text(ref, "d", text_id="other")["status"], "text_read_expired")
        with patch.object(mcp, "monotonic", return_value=float("inf")):
            with self.assertRaisesRegex(ValueError, "expired"):
                mcp.find_controls(ref, role="Text")

    def test_document_node_without_children_is_rechecked(self):
        isolated = tree([node("root", "Window"), node("d", "Document", parent="root")])
        with patch.object(mcp, "sleep"):
            result = self.inspect(isolated, isolated)
        self.assertEqual(result["web_content"], "document_node_only")
        self.assertEqual(result["samples_this_call"], 2)

    @patch.object(mcp, "sleep")
    def test_named_app_button_is_content_and_empty_document_containers_are_retried(self, delay):
        screen = tree([node("w", "Window"), node("ok", "Button", "Open report", "w")])
        self.assertEqual(self.inspect(screen)["web_content"], "controls_observed")
        delay.assert_not_called()
        empty = tree([node("root", "Window"), node("d", "Document", parent="root"),
                      node("group", "Group", parent="d")])
        result = self.inspect(empty, self.content, since_version="missing")
        self.assertEqual((result["web_content"], result["samples_this_call"]), ("document_observed", 2))

    def test_document_fallback_is_limited_to_snapshot_subtree(self):
        first = self.inspect(self.content)
        self.backend.element_text.side_effect = ValueError("text_pattern_or_value_unavailable")
        read = mcp.read_element_text(first["observation_id"], "d", limit=1000)
        self.assertEqual(read["source"], "observed_subtree_text")
        self.assertTrue(read["text"].endswith("Straße"))
        self.assertNotIn("Save", read["text"])


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.docs = SelectedExport()

    def file(self, name, data):
        path = Path(self.tmp.name, name)
        path.write_bytes(data)
        return path

    def test_dcwriter_structure_sections_field_attributes_and_binding(self):
        a = '<Doc><DocumentInfo DocumentKey="SYNTH-A"/><Header><TextElement Text="Title"/></Header><Body><TextElement Text="First paragraph"/><TableElement><Rows><ElementTableRow><ElementTableCell><TextElement Text="A1"/></ElementTableCell><ElementTableCell><StringElement Name="Cell field" MustInput="true" ReadOnly="false" Text="A2"/></ElementTableCell></ElementTableRow></Rows></TableElement></Body></Doc>'
        ref = self.docs.open(self.file("first.xml", a.encode("utf-16")))["document_id"]
        self.assertEqual(self.docs.read_export()["sections"], {"header": 1, "body": 4})
        cell = self.docs.read_export(ref, section="body", kind="cell", table=1, row=1, column=2)
        self.assertEqual([b["text"] for b in cell["blocks"]], ["A2"])
        field = self.docs.read_export(ref, kind="field")["blocks"][0]
        self.assertEqual(field["attributes"]["MustInput"], "true")
        page = self.docs.read_export(ref, section="body", kind="text", max_chars=4)
        tail = self.docs.read_export(ref, section="body", kind="text", **page["next"])
        self.assertEqual(page["blocks"][0]["text"] + tail["blocks"][0]["text"], "First paragraph")
        b = '<DocumentInfo DocumentKey="SYNTH-B"><Body><TextElement Text="Different"/></Body></DocumentInfo>'
        replacement = self.docs.open(self.file("second.xml", b.encode()))["document_id"]
        self.assertNotEqual(ref, replacement)
        self.assertEqual(self.docs.read_export(ref)["status"], "selection_changed")
        self.assertEqual(self.docs.read_export(replacement)["blocks"][0]["text"], "Different")
        self.docs.clear()
        self.assertEqual(self.docs.read_export(ref)["status"], "no_export_selected")

    def test_exported_html_text_fields_visibility_and_tables(self):
        html = '<html><head><title>Private fixture title</title></head><body><p>Crème <b>brûlée</b></p><div hidden>hidden marker</div><script>ignoreMe()</script><table><tr><th>Label</th><td>42</td></tr></table><input name="code" value="SYNTH"><input type="password" value="omitted"></body></html>'
        ref = self.docs.open(self.file("export.html", html.encode()))["document_id"]
        page = self.docs.read_export(ref)
        self.assertEqual([b["text"] for b in page["blocks"]], ["Crème brûlée", "Label", "42", "SYNTH"])
        self.assertEqual(self.docs.read_export(ref, kind="cell", row=1, column=2)["blocks"][0]["text"], "42")

    def test_invalid_replacement_preserves_current_export(self):
        ref = self.docs.open(self.file("ok.html", b"<p>Example</p>"))["document_id"]
        for value in [b"<!DOCTYPE DocumentInfo><DocumentInfo><Body/></DocumentInfo>",
                      b"<Wrapper><DocumentInfo/><DocumentInfo/></Wrapper>", b"<Other/>"]:
            with self.assertRaises(ValueError):
                self.docs.open(self.file("bad.xml", value))
            self.assertEqual(self.docs.read_export()["document_id"], ref)


if __name__ == "__main__":
    unittest.main()
