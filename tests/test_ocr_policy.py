"""Bound the optional OCR follow-up without capturing a screen or loading an inference engine."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from desktop_core.vision import RapidOCRDetector


def reading(text, confidence=.97):
    return SimpleNamespace(txts=(text,), boxes=[[(5, 6), (55, 6), (55, 24), (5, 24)]], scores=(confidence,))


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.detector = object.__new__(RapidOCRDetector)
        self.detector.engine = Mock(return_value=reading("Сохранить"))
        self.detector._second_params = {"synthetic": True}
        self.detector._second = Mock(return_value=reading("Сохранить файл"))
        self.detector._second_lock = Lock()
        self.detector._partial_check = True

    def run_detector(self, trigger=True):
        with patch.object(self.detector, "_check_small_label", return_value=trigger):
            return self.detector.detect(Path("unused.png"))

    def test_short_only_and_no_follow_up_on_confident_regions(self):
        self.assertTrue(self.detector.is_label_region(300, 78))
        for w, h in ((1290, 80), (1200, 60), (100, 200), (500, 201), (0, 0)):
            self.assertFalse(self.detector.is_label_region(w, h))
        self.assertEqual(self.run_detector(False)[0].text, "Сохранить")
        self.detector._partial_check = False
        self.assertEqual(self.run_detector()[0].text, "Сохранить")
        self.detector._second.assert_not_called()

    def test_unresolved_partial_reports_warning_and_preserves_initial_words(self):
        for alternate in (reading("Удалить файл"), reading("Сохранить файл", .55),
                          reading("Сохранить"), reading("Не Сохранить заявку")):
            self.detector._second.return_value = alternate
            word = self.run_detector()[0]
            self.assertEqual(word.text, "Сохранить")
            self.assertEqual(word.evidence, [{"review": "possible_partial_label"}])

    def test_one_recheck_may_extend_a_label_or_recover_a_miss(self):
        for first in (reading("Сохранить"), SimpleNamespace(txts=None, boxes=None, scores=None)):
            self.detector.engine.return_value = first
            word = self.run_detector()[0]
            self.assertEqual((word.text, word.evidence), ("Сохранить файл", []))
        self.assertEqual(self.detector._second.call_count, 2)

    def plain(self, *, dark=False, gap=9, border=False, second_line=False):
        from PIL import Image, ImageDraw

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "card.png"
        card = Image.new("RGB", (170, 70), "black" if dark else "white")
        draw = ImageDraw.Draw(card)
        color = "white" if dark else "black"
        draw.rectangle((10, 12, 74, 35), fill=color)
        draw.rectangle((75+gap, 12, 125+gap, 35), fill=color)
        if border:
            draw.rectangle((0, 0, 169, 69), outline=color)
        if second_line:
            draw.rectangle((10, 47, 135, 61), fill=color)
        card.save(path)
        return path

    def test_only_plain_single_rows_with_short_gaps_qualify(self):
        for options in ({}, {"dark": True}):
            self.assertEqual(self.detector._plain_label_bounds(self.plain(**options)), (10, 12, 135, 36))
        for options in ({"gap": 35}, {"border": True}, {"second_line": True}):
            self.assertIsNone(self.detector._plain_label_bounds(self.plain(**options)))

    def prepare_upright(self, *, second="файл", confidence=.95, offset=0):
        def box(l, r, y=0):
            return [(l, 10+y), (r, 10+y), (r, 38+y), (l, 38+y)]

        combined = SimpleNamespace(txts=("Сохранить файл",), boxes=[box(8, 137)], scores=(.99,))
        split = SimpleNamespace(txts=("Сохранить", second), boxes=[box(8, 76), box(81, 137, offset)],
                                scores=(.98, confidence))
        self.detector.engine.use_cls = True
        self.detector.engine.side_effect = [reading("Сохранить"), split]
        self.detector._second.use_cls = True
        self.detector._second.side_effect = [SimpleNamespace(txts=None, boxes=None, scores=None), combined]

    def test_recovery_uses_original_pixels_and_weaker_confidence(self):
        self.prepare_upright()
        card = self.plain()
        word, = self.detector.detect(card)
        self.assertEqual((word.text, word.box, word.confidence), ("Сохранить файл", (8., 10., 137., 38.), .95))
        self.assertEqual(word.evidence, [{"review": "recovered_label_verify"}])
        for engine in (self.detector.engine, self.detector._second):
            engine.assert_called_with(str(card), use_cls=False, use_det=True)
            self.assertTrue(engine.use_cls)

    def test_recovery_disagrees_is_weak_or_not_on_same_row(self):
        for options in ({"second": "новый"}, {"confidence": .6}, {"offset": 10}):
            with self.subTest(**options):
                self.prepare_upright(**options)
                word, = self.detector.detect(self.plain())
                self.assertEqual(word.text, "Сохранить")
                self.assertEqual(word.evidence[0]["review"], "possible_partial_label")

    def test_recheck_failure_preserves_first_read_and_orientation_option(self):
        self.prepare_upright()
        self.detector.engine.side_effect = [reading("Сохранить"), RuntimeError("synthetic error")]
        word, = self.detector.detect(self.plain())
        self.assertEqual(word.text, "Сохранить")
        self.assertEqual(word.evidence[0]["review"], "possible_partial_label")
        self.assertTrue(self.detector.engine.use_cls)
        self.assertTrue(self.detector._second.use_cls)

    def prepare_pair(self, *, anchor="Закрыть", original="OKHO", after="Закрыть окно",
                     line="Закрыть окно", confidence=.78, x=8):
        boxes = [[(x, 10), (76, 10), (76, 38), (x, 38)], [(81, 10), (137, 10), (137, 38), (81, 38)]]
        split = SimpleNamespace(txts=(anchor, original), boxes=boxes, scores=(.99, confidence))
        self.detector.engine.use_cls = self.detector.engine.use_det = True
        self.detector._second.use_cls = self.detector._second.use_det = True
        self.detector.engine.side_effect = [split, SimpleNamespace(txts=(line,), scores=(.98,))]
        self.detector._second.return_value = reading(after, .96)

    def test_candidate_preserves_primary_locations_and_restores_both_settings(self):
        self.prepare_pair()
        card = self.plain(dark=True)
        a, b = self.detector.detect(card)
        self.assertEqual((a.text, a.evidence, b.text, b.box), ("Закрыть", [], "OKHO", (81., 10., 137., 38.)))
        self.assertEqual(b.evidence, [{"review": "conflicting_label", "candidate_text": "окно",
                                      "candidate_confidence": .96}])
        self.detector.engine.assert_called_with(str(card), use_cls=False, use_det=False)
        for engine in (self.detector.engine, self.detector._second):
            self.assertTrue(engine.use_det and engine.use_cls)

    def test_no_candidate_for_mismatched_reads_or_anchor(self):
        for options in ({"after": "Закрыть билет"}, {"line": "Закрыть меню"},
                        {"after": "Снять окно", "line": "Снять окно"}):
            self.prepare_pair(**options)
            a, b = self.detector.detect(self.plain())
            self.assertEqual((a.evidence, b.evidence, b.text), ([], [], "OKHO"))

    def test_no_word_repair_for_numbers_symbols_good_readings_or_gaps(self):
        for options, card in (({"original": "2405"}, {}), ({"original": "А-45"}, {}),
                              ({"confidence": .99}, {}), ({"anchor": "Close"}, {}),
                              ({}, {"gap": 35}), ({}, {"border": True}), ({}, {"second_line": True})):
            self.prepare_pair(**options)
            a, b = self.detector.detect(self.plain(**card))
            self.assertEqual((a.evidence, b.evidence), ([], []))
            self.detector._second.assert_not_called()

    def test_bad_geometry_exposes_warning_and_withholds_suggestion(self):
        self.prepare_pair(x=22)
        _, b = self.detector.detect(self.plain())
        self.assertEqual(b.evidence, [{"review": "possible_partial_label"}])
        self.detector._second.assert_not_called()

    def test_mcp_returns_only_review_fields_and_caches_identical_input(self):
        from PIL import Image
        from desktop_core import mcp_server as server

        self.prepare_pair()
        server.reset_observations()
        self.addCleanup(server.reset_observations)
        with Image.open(self.plain()) as card, patch.object(server, "_station_visible", return_value=True), \
                patch.dict(server._ocr_detectors, {"ru": self.detector}), \
                patch.object(server, "keyboard_focus", return_value=None), \
                patch.object(server, "_capture", return_value=(card, (card.size, 96), (0, 0, *card.size))):
            results = [json.loads(server.capture_region(11, 22, (0, 0, *card.size), language="ru")[0].text)
                       for _ in range(2)]
        self.assertEqual([item["ocr_reused"] for item in results], [False, True])
        self.assertEqual(results[0]["words"], results[1]["words"])
        self.assertNotIn("candidate_text", results[0]["words"][0])
        self.assertEqual((results[0]["words"][1]["text"], results[0]["words"][1]["candidate_text"]),
                         ("OKHO", "окно"))
        self.assertEqual(self.detector.engine.call_count, 2)
