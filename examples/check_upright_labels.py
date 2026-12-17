"""Additional fixed Cyrillic labels and negative controls. No desktop or network access."""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageOps

from .check_offline_models import model_inventory, test_card
from desktop_core.vision import RapidOCRDetector


def compact(text):
    return "".join(text.split())


def trial():
    detector = RapidOCRDetector("ru")
    phrases = ("Закрыть окно", "Открыть папку", "Текущий отчёт", "Просмотр заказа",
               "Новая запись", "Печать отчёта")
    fonts = ("segoeui.ttf", "arial.ttf", "calibri.ttf")
    sizes = (17, 23, 31, 41, 53, 61)
    result = dict(samples=0, before_matched=0, after_matched=0, changed=0, regressions=0, wrong_extensions=0,
                  negative_cards=0, new_merges=0, negative_checks=0, disagreements=[],
                  alternatives=0, correct_alternatives=0, wrong_alternatives=0,
                  missed_without_candidate_warnings=0, warnings_on_exact=0)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "fixture.png"
        for dark, font, size, expected in product((False, True), fonts, sizes, phrases):
            im = test_card("ru", expected, font, size)
            if dark:
                im = ImageOps.invert(im)
            im.save(path)
            # Compare the same original reading with and without the new
            # last resort. The old branch returns its original on a miss.
            with patch.object(detector, "_recover_plain_label", wraps=detector._recover_plain_label) as retry:
                words = detector.detect(path)
            after = "".join(w.text for w in words)
            before = "".join(retry.call_args.args[1].txts or ()) if retry.called else after
            if any(not engine.use_cls or not engine.use_det for engine in (detector.engine, detector._second)
                   if engine is not None):
                raise AssertionError("Orientation state leaked between images")
            was_ok = compact(before) == compact(expected)
            now_ok = compact(after) == compact(expected)
            changed = compact(before) != compact(after)
            result["samples"] += 1
            result["before_matched"] += int(was_ok)
            result["after_matched"] += int(now_ok)
            result["changed"] += int(changed)
            result["regressions"] += int(was_ok and not now_ok)
            result["wrong_extensions"] += int(changed and not now_ok)
            proposed = "".join(w.evidence[0].get("candidate_text", w.text) if w.evidence else w.text for w in words)
            option = compact(proposed) != compact(after)
            result["alternatives"] += int(option)
            result["correct_alternatives"] += int(option and compact(proposed) == compact(expected))
            result["wrong_alternatives"] += int(option and compact(proposed) != compact(expected))
            warned = any(w.evidence for w in words)
            result["missed_without_candidate_warnings"] += int(not now_ok and not option and warned)
            result["warnings_on_exact"] += int(now_ok and warned)
            if not now_ok or changed or option:
                result["disagreements"].append(dict(font=font, size=size, dark=dark, expected=expected,
                                                    before=before, after=after, candidate=proposed if option else None))
        for font, size, dark in product(fonts, (22, 46, 64), (False, True)):
            left = test_card("ru", "Сохранить", font, size)
            right = test_card("ru", "Удалить", font, size)
            # Two adjacent buttons, two rows and a label with a frame.
            pair = Image.new("RGB", (left.width+right.width, max(left.height, right.height)), "white")
            pair.paste(left)
            pair.paste(right, (left.width, 0))
            rows = Image.new("RGB", (max(left.width, right.width), left.height+right.height), "white")
            rows.paste(left)
            rows.paste(right, (0, left.height))
            for card in (pair, rows, ImageOps.expand(left, 2, "black")):
                if dark:
                    card = ImageOps.invert(card)
                card.save(path)
                result["negative_cards"] += 1
                if detector._plain_label_bounds(path) is None:
                    result["negative_checks"] += 1
                words = detector.detect(path)
                if any(e.get("review") in {"recovered_label_verify", "conflicting_label"}
                       for w in words for e in w.evidence):
                    result["new_merges"] += 1
    result["ok"] = (result["regressions"] == result["wrong_extensions"] == result["new_merges"]
                    == result["wrong_alternatives"] == 0
                    and result["negative_checks"] == result["negative_cards"])
    return result


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--exe", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    model_inventory(args.exe)
    with patch("socket.socket.connect", side_effect=AssertionError("network during label test")):
        data = trial()
    data.update(scope="offline source OCR using packaged weights, synthetic UI only",
                sha256=sha256(args.exe.read_bytes()).hexdigest())
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: value for key, value in data.items() if key != "disagreements"}))
    raise SystemExit(int(not data["ok"]))


if __name__ == "__main__":
    main()
