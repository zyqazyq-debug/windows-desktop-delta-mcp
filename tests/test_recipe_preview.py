"""Run with unittest. No live Windows handles, maps, task database or MCP servers."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from desktop_core.recipe_preview import parameter_schema, preview_recipe
from desktop_core.recipe_spec import Recipe
from examples.preview_recipe import MAX_BYTES, _decode, _demo


ROOT = Path(__file__).resolve().parents[1]
MARK = "DO_NOT_ECHO"
APP = "a" * 64
PAGE = "b" * 24
OTHER = "c" * 24
BUTTON = {"role": "Button", "name": MARK, "automation_id": "1"}
TEXT = {"role": "Edit", "name": MARK, "automation_id": "1148"}


def recipe(*steps):
    return Recipe.model_validate(dict(name=MARK, app_id=APP, steps=list(steps)))


def run_cli(*args, raw=b""):
    return subprocess.run(
        [sys.executable, "-B", "-m", "examples.preview_recipe", *args], input=raw,
        cwd=ROOT, capture_output=True, timeout=15,
    )


class PreviewTests(unittest.TestCase):
    def _compare_policy(self, model, examples):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch

        from jsonschema import Draft202012Validator
        from desktop_core.recipes import Recipes

        spec = parameter_schema(model)
        Draft202012Validator.check_schema(spec)
        validator = Draft202012Validator(spec)
        store = Mock()
        executor = Recipes(store)
        uid = "00000000-0000-4000-8000-000000000001"
        # A busy lock stops the real runner immediately after parameter validation.
        with patch("desktop_core.recipes.application_lock", return_value=nullcontext(False)), \
                patch("desktop_core.recipes.native_session", side_effect=AssertionError) as desktop:
            for i, (params, expected) in enumerate(examples):
                with self.subTest(index=i):
                    self.assertEqual(validator.is_valid(params), expected)
                    try:
                        result = executor._run("run", uid, 1, 1, model, params, 0)
                    except ValueError:
                        self.assertFalse(expected)
                    else:
                        self.assertEqual(result["status"], "busy")
                        self.assertTrue(expected)
            self.assertEqual(store.mock_calls, [])
            desktop.assert_not_called()

    def test_schema_query_matches_validation_without_dispatch(self):
        params = dict(query="part", number="X")
        cases = [(params, True), ({}, False), (dict(params, extra="X"), False),
                 (dict(query="part"), False), (dict(number="X"), False),
                 (dict(params, query=""), True), (dict(params, number=""), False),
                 (dict(params, query="X"*16384), True), (dict(params, query="X"*16385), False),
                 (dict(params, query="a\0b"), False), (dict(params, number="\0"), False)]
        for char in (" ", "\t", "\n", "\x1c", "\x85", "\u00a0", "\u2000", "\u202f", "\u3000",
                     "\ufeff", "\u200b", "零", "0"):
            cases.append((dict(params, number=char), bool(char.strip())))
        self._compare_policy(_demo(), cases)

    def test_schema_file_matches_validation_and_has_no_policy_default(self):
        path = dict(op="set_text", value_param="output", page_id=PAGE, target=TEXT, provider="win32")
        save = dict(op="invoke", page_id=PAGE, provider="win32", target=BUTTON,
                    expect=dict(kind="file_sha256", path_param="output", sha256_param="digest"))
        params = dict(output="fictional", digest="Aa" * 32)
        self._compare_policy(recipe(path, save), [(params, True), (dict(params, existing="stop"), False)])
        save["expect"]["collision"] = dict(policy_param="existing", confirmation_page_id=OTHER,
                                            confirm_target=dict(role="Button", automation_id="6"))
        model = recipe(path, save)
        spec = parameter_schema(model)
        self.assertNotIn("default", spec["properties"]["existing"])
        self.assertNotIn(MARK, json.dumps(spec))
        cases = [(params, True), (dict(params, existing="stop"), True), (dict(params, existing="overwrite"), True),
                 (dict(params, existing=""), False), (dict(params, existing="yes"), False),
                 (dict(params, digest="a"*63), False), (dict(params, digest="b"*65), False),
                 (dict(params, digest="G"*64), False), (dict(params, digest="0"*64+"\n"), False)]
        self._compare_policy(model, cases)

    def test_schema_does_not_relax_arguments_on_short_branch(self):
        from jsonschema import Draft202012Validator

        ordinary = json.loads(run_cli("--demo", "--case", "empty").stdout)
        with_schema = json.loads(run_cli("--demo", "--case", "empty", "--schema").stdout)
        self.assertNotIn("parameter_schema", ordinary)
        schema = with_schema.pop("parameter_schema")
        self.assertEqual(ordinary, with_schema)
        self.assertEqual(schema, parameter_schema(_demo()))
        self.assertEqual(schema["required"], ["number", "query"])
        validate = Draft202012Validator(schema).is_valid
        for bad in ([], None, dict(query="part", number=0), dict(query=False, number="X")):
            self.assertFalse(validate(bad))

    def test_schema_without_arguments_accepts_only_empty_object(self):
        from jsonschema import Draft202012Validator

        read = dict(op="read_fields", page_id=PAGE, plan=dict(fields=[dict(key="value", target=TEXT)]))
        schema = parameter_schema(recipe(read))
        self.assertNotIn(MARK, json.dumps(schema))
        validate = Draft202012Validator(schema).is_valid
        self.assertTrue(validate({}))
        self.assertFalse(validate(dict(value="unrequested")))
        self.assertFalse(validate(None))

    def test_no_desktop_imports(self):
        script = """
import sys
from examples.preview_recipe import _demo, preview_recipe
assert preview_recipe(_demo())["executed"] is False
assert not set(sys.modules) & {
    "desktop_core.windows", "desktop_core.recipe_store", "desktop_core.recipe_desktop",
    "desktop_core.recipes", "desktop_core.mcp_server", "win32gui", "pywinauto", "sqlite3"
}
"""
        subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, timeout=15, check=True)

    def test_all_demo_cases_match_executor_paths(self):
        demo = _demo()
        whole = preview_recipe(demo)
        self.assertFalse(whole["executed"] or whole["window_checked"] or whole["registration_checked"])
        self.assertEqual(whole["path_count"], 6)
        self.assertEqual(whole["identity"], ["number"])
        self.assertEqual(whole["required"], ["number", "query"])
        self.assertNotIn("steps", whole)
        self.assertNotIn("hypothetical_path", whole)
        branches = whole["branches"][0]["cases"]
        self.assertEqual(set(branches), {"one", "empty", "conflict", "multi", "upgraded", "prompt"})
        for name in branches:
            with self.subTest(name=name):
                path = preview_recipe(demo, cases=[name], details=True)
                actual = path["hypothetical_path"]
                self.assertEqual(actual["steps"], demo.trace([name]))
                self.assertEqual(actual["steps"], [item["step"] for item in path["steps"]])
                self.assertTrue(path["possible_effects"]["reads_fields"])
                effects = actual["effects"]
                self.assertEqual(effects["reads_fields"], name not in ("empty", "conflict"))
                self.assertTrue(effects["enters_text"] and effects["invokes_control"])
                self.assertEqual(effects["business_effect"], "unknown")
                self.assertEqual(path["required"], whole["required"])

    def test_complete_path_required(self):
        for choices in ([], ["foo"], ["one", "multi"]):
            with self.assertRaises(ValueError):
                preview_recipe(_demo(), cases=choices)

    def test_exponential_shared_paths_remain_small(self):
        steps = []
        for step in range(1, 17):
            cases = [dict(name="case_" + str(i), page_id=PAGE,
                          marker=dict(role="Text", automation_id=str(i)),
                          next_step="end" if step == 16 else step + 1) for i in range(8)]
            steps.append(dict(op="invoke", target=BUTTON, page_id=PAGE, expect=dict(kind="branch", cases=cases)))
        result = preview_recipe(recipe(*steps), cases=["case_1"] * 16)
        self.assertEqual(result["path_count"], 8 ** 16)
        self.assertEqual(result["hypothetical_path"]["steps"], list(range(1, 17)))
        self.assertLess(len(json.dumps(result)), 5000)

    def test_identity_without_action(self):
        read = dict(op="read_fields", page_id=PAGE, plan=dict(
            fields=[dict(key="value", target=TEXT, equals_param="code")],
            tables=[dict(key="rows", row=dict(role="DataItem"),
                         columns=[dict(key="amount", target=TEXT, equals_param="amount")])]))
        obj = preview_recipe(recipe(read), details=True)
        effects = obj["possible_effects"]
        self.assertFalse(effects["enters_text"] or effects["invokes_control"])
        self.assertTrue(effects["reads_fields"])
        self.assertEqual(obj["identity"], ["amount", "code"])
        self.assertEqual(obj["steps"][0]["tables"], 1)
        self.assertEqual(obj["path_count"], 1)
        for raw in (APP, PAGE, MARK, "1148"):
            self.assertNotIn(raw, json.dumps(obj))

    def test_file_collision_distinguishes_omission_from_explicit_stop(self):
        path = dict(op="set_text", value_param="output", page_id=PAGE, target=TEXT, provider="win32")
        save = dict(op="invoke", page_id=PAGE, provider="win32", target=BUTTON,
                    expect=dict(kind="file_sha256", path_param="output", sha256_param="digest"))
        basic = preview_recipe(recipe(path, save))
        self.assertTrue(basic["possible_effects"]["file_result_declared"])
        self.assertFalse(basic["possible_effects"]["overwrite_option"])
        self.assertEqual(basic["optional"], {})
        save["expect"]["collision"] = dict(policy_param="existing", confirmation_page_id=OTHER,
                                            confirm_target=dict(role="Button", automation_id="6"))
        out = preview_recipe(recipe(path, save), details=True)
        self.assertTrue(out["possible_effects"]["overwrite_option"])
        policy = out["optional"]["existing"]
        self.assertEqual(policy["allowed"], ["stop", "overwrite"])
        self.assertEqual(policy["omitted_on_conflict"], "file_exists_policy_required")
        self.assertEqual(policy["stop_on_conflict"], "file_exists_stop")
        self.assertEqual(out["file_preflight"]["if_hash_matches"], "already_satisfied")
        self.assertEqual(out["required"], ["digest", "output"])
        self.assertEqual(out["steps"][1]["sha256"], "digest")
        self.assertNotIn(MARK, json.dumps(out))

    def test_toolbar_and_menu_order(self):
        action = dict(op="invoke", target=BUTTON, method="foreground_click", page_id=PAGE,
                      routes=dict(dest_page_id=OTHER, source_pages=[PAGE],
                                  command_name=MARK, order=["toolbar", "menu"]),
                      expect=dict(kind="owned_window", page_id=OTHER))
        out = preview_recipe(recipe(action), details=True)
        self.assertEqual(out["steps"][0]["route_order"], ["toolbar", "menu"])
        self.assertTrue(out["possible_effects"]["foreground_click"])
        self.assertNotIn(MARK, json.dumps(out))

    def test_reject_ambiguous_or_oversized_json(self):
        raw = _demo().model_dump_json().encode()
        self.assertEqual(_decode(b"\xef\xbb\xbf" + raw), _demo())
        for payload in (b'{"foo":1,"foo":2}', b'{"name":NaN}', b"[" * 1100, b"\xff",
                        raw.replace(b'{"name"', b'{"name":"bad","name"'), b' ' * MAX_BYTES + raw):
            with self.assertRaises((ValueError, RecursionError)):
                _decode(payload)

    def test_cli_does_not_echo_invalid_inputs(self):
        for options, payload in [(["--demo", "--case", MARK], b""),
                                 (["--" + MARK], b""), ([], b'{"secret":"DO_NOT_ECHO"}')]:
            sent = run_cli(*options, raw=payload)
            self.assertEqual(sent.returncode, 2)
            self.assertEqual(sent.stderr, b"")
            self.assertNotIn(MARK.encode(), sent.stdout)
            error = json.loads(sent.stdout)
            self.assertFalse(error["executed"])
            self.assertIn("error", error)

    def test_cli_definition_and_demo_match(self):
        args = ["--case", "multi", "--steps"]
        example = run_cli("--demo", *args)
        incoming = run_cli(*args, raw=_demo().model_dump_json().encode())
        self.assertEqual((example.returncode, incoming.returncode), (0, 0))
        self.assertFalse(example.stderr or incoming.stderr)
        a, b = json.loads(example.stdout), json.loads(incoming.stdout)
        self.assertEqual(a.pop("input"), "fictional_demo")
        self.assertEqual(b.pop("input"), "definition")
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
