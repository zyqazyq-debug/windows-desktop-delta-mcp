import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from pydantic import ValidationError

from desktop_core.models import Element, Observation
from desktop_core.recipe_desktop import Review
from desktop_core.recipe_spec import ReadPlan, RowMatch
from desktop_core.structured import _typed, extract, match_row, read_fields
from examples.run_query_smoke import PARAMS, ROW, target


def cell(eid, aid, value="", role="Edit", parent=None, **locator):
    return Element(eid, role, value, (0, 0, 10, 10), "uia", parent_id=parent,
                   text_source="uia_value" if role == "Edit" else "control_name",
                   locator=dict(automation_id=aid, **locator))


def view(*items):
    return Observation("mock", 100, 100, list(items))


def record(n, number):
    return [cell(n, "row", role="Group"), cell(n+"-id", "number", number, parent=n),
            cell(n+"-v", "amount", "3.20", parent=n), cell(n+"-b", "details", "Details", "Button", n)]


class StructuredTests(unittest.TestCase):
    def test_exact_types(self):
        for raw, kind, value in [("0001", "text", "0001"), ("+4", "integer", 4),
                                 ("-01.20", "decimal", "-1.20"), ("2024-02-29", "date", "2024-02-29"),
                                 ("True", "boolean", True), ("0", "boolean", False)]:
            self.assertEqual(_typed(raw, kind), value)
        for raw, kind in [("1,234", "integer"), ("4e8", "decimal"), ("NaN", "decimal"),
                          ("2025-02-29", "date"), ("9007199254740992", "integer"), ("maybe", "boolean")]:
            with self.assertRaisesRegex(Review, "type_mismatch"):
                _typed(raw, kind)

    def test_control_state_and_empty_text_are_distinct_from_unavailable_or_optional(self):
        spec = ReadPlan(fields=[
            {"key": "ok", "attribute": "checked", "target": target("ok", "CheckBox"), "type": "boolean"},
            {"key": "choice", "attribute": "selected", "target": target("choice", "RadioButton"), "type": "boolean"},
            {"key": "note", "target": target("note")},
            {"key": "none", "target": target("missing"), "optional": True}])
        item = view(cell("a", "ok", role="CheckBox", checked=False),
                    cell("r", "choice", role="RadioButton", selected=True), cell("b", "note"))
        self.assertEqual(extract(item, spec, {})["fields"], {"ok": False, "choice": True, "note": "", "none": None})
        del item.elements[0].locator["checked"]
        with self.assertRaisesRegex(Review, "state_unavailable"):
            extract(item, spec, {})

    def test_missing_and_protected_are_not_captions(self):
        spec = ReadPlan(fields=[{"key": "id", "target": target("id")}])
        field = cell("e", "id", "secret", parent="g")
        group = cell("g", "container", role="Group", protected=True)
        with self.assertRaisesRegex(Review, "protected_control"):
            extract(view(group, field), spec, {})
        field.locator["protected"] = True
        with self.assertRaisesRegex(Review, "field_missing"):
            extract(view(field), spec, {})
        field.locator.clear()
        field.locator["automation_id"] = "id"
        field.text_source = "control_name"
        with self.assertRaisesRegex(Review, "field_value_unavailable"):
            extract(view(field), spec, {})

    def test_table_exact_lookup_is_scoped_paged_and_unambiguous(self):
        key = {"key": "id", "target": target("number")}
        other = {"key": "amount", "target": target("amount"), "type": "decimal"}
        table = {"key": "items", "row": ROW, "columns": [key, other], "limit": 1}
        snap = view(*record("a", "0027"), *record("b", "27"), cell("outside", "number", "27"))
        def read():
            return extract(snap, ReadPlan(tables=[table]), {"id": "27"})["tables"]["items"]
        first = read()
        self.assertEqual((first["observed_rows"], first["next_offset"], first["scope"]),
                         (2, 1, "observed_only"))
        self.assertEqual(first["rows"], [{"id": "0027", "amount": "3.20"}])
        key["equals_param"] = "id"
        self.assertEqual(read()["rows"], [{"id": "27", "amount": "3.20"}])
        snap.elements += record("c", "27")
        with self.assertRaisesRegex(Review, "ambiguous_row"):
            read()
        table["offset"] = 1
        with self.assertRaises(ValidationError):
            read()

    def test_row_match_cannot_pick_an_adjacent_or_malformed_row(self):
        spec = RowMatch(row=ROW, key=target("number"), value_param="number")
        nodes = record("a", "0027") + record("b", "27")
        self.assertEqual([e.id for e in match_row(nodes, spec, "27")], ["b-id", "b-v", "b-b"])
        with self.assertRaisesRegex(Review, "row_missing"):
            match_row(nodes, spec, "027")
        nodes.append(cell("c", "row", role="Group"))
        with self.assertRaisesRegex(Review, "row_key_unavailable"):
            match_row(nodes, spec, "27")

    def test_table_version_catches_a_reorder_or_an_edit_on_an_unseen_page(self):
        spec = ReadPlan(tables=[{"key": "rows", "row": ROW, "limit": 1, "columns": [
            {"key": "id", "target": target("number")}]}])
        a, b = record("A", "01"), record("B", "02")
        first = extract(view(*a, *b), spec, {})["tables"]["rows"]
        versions = {"rows": first["version"]}
        spec.tables[0].offset = 1
        next_page = extract(view(*a, *b), spec, {}, versions)
        self.assertEqual(next_page["tables"]["rows"]["rows"], [{"id": "02"}])
        with self.assertRaisesRegex(Review, "table_changed"):
            extract(view(*b, *a), spec, {}, versions)
        b[1].text = "03"
        with self.assertRaisesRegex(Review, "table_changed"):
            extract(view(*a, *b), spec, {}, versions)
        with self.assertRaisesRegex(ValueError, "missing_table_version"):
            read_fields(3, 4, "a"*64, "1"*24, spec)

    def test_two_stable_reads_no_unrequested_parameters_or_wrong_app(self):
        app, page = "a"*64, "1"*24
        desktop = Mock(app_id=app)
        spec = ReadPlan(fields=[{"key": "id", "target": target("id"), "equals_param": "number"}])
        desktop.snapshot.side_effect = [(4, view(cell("id", "id", value)), page)
                                        for value in ("pending", "002", "002")]
        with patch("desktop_core.structured.native_session", return_value=nullcontext(desktop)), \
             patch("desktop_core.structured.sleep"):
            self.assertEqual(read_fields(4, 9, app, page, spec, parameters={"number": "002"})["status"], "read")
            self.assertEqual(desktop.snapshot.call_count, 3)
            self.assertEqual(read_fields(4, 9, "b"*64, page, spec, parameters={"number": "002"})["reason"],
                             "application_mismatch")
            with self.assertRaises(ValueError):
                read_fields(4, 9, app, page, spec, parameters=PARAMS)
        desktop.dispatch.assert_not_called()
