from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from desktop_core.models import Element, Observation
from desktop_core.recipe_collision import _overwrite_message, resolve_collision
from desktop_core.recipe_desktop import Review
from desktop_core.recipe_spec import Target


def control(role, text, automation_id):
    return Element(
        automation_id,
        role,
        text,
        (0, 0, 50, 30),
        "win32",
        actions=["invoke"] if role == "Button" else [],
        locator={"automation_id": automation_id},
    )


class CollisionTests(unittest.TestCase):
    def setUp(self):
        self.path = r"C:\samples\December.txt"
        self.initial = dict(
            status="observed", file_id="123", size_bytes=11, last_write_unix_ns=456, sha256="ab" * 32
        )
        self.parameters = {"target": self.path, "on_exists": "overwrite", "expected": "ed" * 32}
        self.rule = SimpleNamespace(
            policy_param="on_exists",
            confirmation_page_id="known",
            confirm_target=Target(role="Button", automation_id="6"),
        )
        self.check = SimpleNamespace(collision=self.rule, path_param="target", sha256_param="expected")
        self.nodes = [
            control("Button", "Yes", "6"),
            control("Button", "No", "7"),
            control("Static", "December.txt already exists.\r\nDo you want to replace it?", "65535"),
        ]
        self.observation = Observation("target", 80, 80, self.nodes, {"window_class": "#32770"})
        self.desktop = Mock()
        self.desktop.owned.return_value = {2}
        self.desktop.snapshot.return_value = (2, self.observation, "known")
        self.events = []

        def dispatch(*args, before_send):
            before_send()
            self.events.append("invoke")
            return "ticket"

        self.desktop.dispatch.side_effect = dispatch
        self.inspector = self.start_patch(
            "desktop_core.recipe_collision.inspect_output_file", return_value=self.initial
        )
        self.foreground = self.start_patch("win32gui.GetForegroundWindow", return_value=2)
        self.start_patch(
            "desktop_core.recipe_collision._overwrite_template",
            return_value="%1 already exists.\nDo you want to replace it?",
        )

    def start_patch(self, name, **kwargs):
        patcher = patch(name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def resolve(self, timeout=1, previous=None):
        return resolve_collision(
            self.desktop,
            1,
            set() if previous is None else previous,
            self.check,
            self.parameters,
            timeout,
            lambda: self.events.append("persist"),
            initial=self.initial,
        )

    def test_confirm_once_with_prior_journal_and_fresh_file_identity(self):
        self.assertEqual(self.resolve(), "ticket")
        self.assertEqual(self.events, ["persist", "invoke"])
        self.inspector.assert_called_once_with(self.path, include_sha256=True)
        self.assertEqual(
            self.desktop.dispatch.call_args.args[:4], (2, self.observation, self.nodes[0], "invoke")
        )

    def test_requires_explicit_overwrite_policy(self):
        for policy in (None, "stop", "yes"):
            with self.subTest(policy=policy):
                self.parameters["on_exists"] = policy
                with self.assertRaisesRegex(Review, "file_exists_"):
                    self.resolve()
        self.desktop.snapshot.assert_not_called()
        self.assertFalse(self.events)

    def test_unrelated_prompt_or_different_filename_never_confirm(self):
        for text in (
            "Delete December.txt?",
            "PreviousDecember.txt already exists.\nDo you want to replace it?",
            r"C:\other\December.txt" + " already exists.\nDo you want to replace it?",
        ):
            with self.subTest(text=text):
                self.nodes[2].text = text
                with self.assertRaisesRegex(Review, "overwrite_message_unconfirmed"):
                    self.resolve()
        self.assertFalse(self.events)

    def test_expected_message_may_name_the_full_path(self):
        self.assertTrue(
            _overwrite_message(self.path + " already exists.\r\nDo you want to replace it?", self.path)
        )

    def test_framework_resource_text_requires_exact_full_path_in_chinese_and_english(self):
        for text in (
            f"文件 {self.path} 已存在。\r\n是否替换文件?",
            f"File {self.path} already exists.\r\nDo you want to replace it?",
        ):
            with self.subTest(text=text):
                self.assertTrue(_overwrite_message(text, self.path))
                self.assertFalse(_overwrite_message(text.replace(self.path, "December.txt"), self.path))
                self.assertFalse(_overwrite_message(text, r"C:\other\December.txt"))
                self.assertFalse(_overwrite_message(text + " Delete other files?", self.path))

    def test_unknown_page_and_preexisting_prompt_never_confirm(self):
        self.desktop.snapshot.return_value = (2, self.observation, "other")
        with self.assertRaisesRegex(Review, "overwrite_prompt_unconfirmed"):
            self.resolve(0)
        self.desktop.snapshot.reset_mock()
        with self.assertRaisesRegex(Review, "overwrite_prompt_unconfirmed"):
            self.resolve(0, previous={2})
        self.desktop.snapshot.assert_not_called()
        self.assertFalse(self.events)

    def test_ambiguous_or_changed_owner_cannot_send_confirmation(self):
        self.desktop.owned.return_value = {2, 3}
        with self.assertRaisesRegex(Review, "ambiguous_owned_window"):
            self.resolve()
        self.assertFalse(self.events)
        self.desktop.owned.side_effect = [{2}, {3}]
        with self.assertRaisesRegex(Review, "overwrite_prompt_changed"):
            self.resolve()
        self.assertEqual(self.events, ["persist"])

    def test_updated_file_after_save_request_or_lost_foreground_aborts(self):
        self.inspector.return_value = {**self.initial, "sha256": self.parameters["expected"]}
        with self.assertRaisesRegex(Review, "overwrite_file_changed"):
            self.resolve()
        self.foreground.return_value = 99
        with self.assertRaisesRegex(Review, "overwrite_prompt_changed"):
            self.resolve()
        self.assertNotIn("invoke", self.events)

    def test_two_affirmative_controls_are_ambiguous(self):
        self.nodes.append(control("Button", "Another Yes", "6"))
        with self.assertRaisesRegex(Review, "ambiguous_control"):
            self.resolve()
        self.assertFalse(self.events)
