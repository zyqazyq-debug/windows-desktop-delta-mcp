"""Exercise local OCR and its cache on generated words. Never capture a live screen or send any input."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from PyInstaller.archive.readers import CArchiveReader
import rapidocr

from desktop_core import mcp_server, vision
from examples.run_mcp_save_smoke import OCR_SAMPLES


def model_inventory(exe):
    archive = CArchiveReader(str(exe))
    files = {name: Path(name) for name in archive.toc if name.endswith(".onnx")}
    required = {"ch_PP-OCRv5_det_mobile.onnx", "eslav_PP-OCRv5_rec_mobile.onnx", "PP-OCRv6_det_small.onnx",
                "PP-OCRv6_rec_small.onnx", "ch_ppocr_mobile_v2.0_cls_mobile.onnx"}
    if not required.issubset({path.name for path in files.values()}):
        raise AssertionError("required OCR model missing from executable")
    report = {}
    for item, path in files.items():
        if path.name not in required:
            continue
        data = archive.extract(item)
        here = Path(vision.__file__ if path.parts[0] == "desktop_core" else rapidocr.__file__).parent
        source = here.joinpath(*path.parts[1:])
        if source.read_bytes() != data:
            raise AssertionError("model bytes differ for " + path.name)
        report[path.name] = sha256(data).hexdigest()
    return report


def test_card(language, text, font_file=None, size=46):
    font_file = font_file or ("msyh.ttc" if language.startswith("zh") else "segoeui.ttf")
    face = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / font_file), size)
    x, y, right, bottom = face.getbbox(text)
    card = Image.new("RGB", (right - x + 90, bottom - y + 58), "white")
    ImageDraw.Draw(card).text((45-x, 29-y), text, font=face, fill="black")
    return card


def read_card(language, text):
    card = test_card(language, text)
    rect = (0, 0, *card.size)

    def read():
        response = mcp_server.capture_region(1, 1, rect, language=language)
        return json.loads(response[0].text)

    with patch.object(mcp_server, "_capture", return_value=(card, (rect, 96), rect)), \
            patch.object(mcp_server, "keyboard_focus", return_value=None):
        start = perf_counter()
        first = read()
        elapsed = (perf_counter() - start) * 1000
        repeated = read()
    detected = "".join(w["text"] for w in first["words"])
    if detected.replace(" ", "") != text.replace(" ", ""):
        raise AssertionError((language, repr(text), repr(detected)))
    if first["ocr_reused"] or not repeated["ocr_reused"] or first["words"] != repeated["words"]:
        raise AssertionError("bad cache reuse")
    return {"text": detected, "elapsed_ms": round(elapsed, 1), "repeat_reused": True}


def sweep_russian():
    phrases = ["Сохранить файл", "Открыть", "Данные заказа", "Заказ 2405"]
    sizes = [14, 16, 18, 20, 22, 24, 28, 30, 32, 36, 40, 44, 46, 48, 52, 54, 64]
    fonts = ["segoeui.ttf", "arial.ttf"]
    detector = vision.RapidOCRDetector("ru")
    times, failed = [], []

    matched = 0
    with TemporaryDirectory() as temp, patch.object(
            detector, "_second_pass", wraps=detector._second_pass) as extra:
        path = Path(temp) / "word.png"
        for font in fonts:
            for size in sizes:
                for text in phrases:
                    test_card("ru", text, font, size).save(path)
                    previous_calls = extra.call_count
                    start = perf_counter()
                    words = detector.detect(path)
                    times.append(round((perf_counter() - start) * 1000, 1))
                    expected = text.replace(" ", "")
                    detected = "".join(w.text for w in words).replace(" ", "")
                    primary = detected
                    if extra.call_count > previous_calls:
                        primary = "".join(extra.call_args.args[1].txts or ()).replace(" ", "")
                    if primary == expected:
                        matched += 1
                        if detected != expected:
                            raise AssertionError("second pass damaged an accurate first read")
                    if detected != expected:
                        failed.append({"font": font, "size": size, "expected": text,
                                       "detected": "".join(w.text for w in words),
                                       "warnings": [e for w in words for e in w.evidence]})
        calls = extra.call_count
        for shade in ("white", "black"):
            Image.new("RGB", (326, 68), shade).save(path)
            if detector.detect(path) or extra.call_count != calls:
                raise AssertionError("blank card produced output or triggered another detector")
    return {"fonts": fonts, "sizes": sizes, "phrases": phrases, "total": len(times), "first_match": matched,
            "second_passes": calls, "final_match": len(times)-len(failed), "incomplete": failed,
            "median_ms": median(times), "blank_controls": 2}


def sweep_labels():
    phrases = {"zh-CN": ["保存文件", "订单查询", "查看详情"], "zh-TW": ["儲存檔案", "訂單查詢", "檢視詳細資料"],
               "en": ["Save file", "Order 2405", "Details"], "fr": ["Préférences", "Enregistrer", "Détails 2405"]}
    sizes = [14, 18, 24, 30, 36, 46, 52, 64]
    times, errors = [], []
    detector = vision.RapidOCRDetector("en", small_label=True)
    with TemporaryDirectory() as temp:
        path = Path(temp) / "label.png"
        for tag, labels in phrases.items():
            for size in sizes:
                for expected in labels:
                    card = test_card(tag, expected, size=size)
                    if not detector.is_label_region(*card.size):
                        raise AssertionError((tag, card.size))
                    card.save(path)
                    start = perf_counter()
                    text = "".join(w.text for w in detector.detect(path))
                    times.append(round((perf_counter() - start) * 1000, 1))
                    if text.replace(" ", "") != expected.replace(" ", ""):
                        errors.append({"language": tag, "size": size, "expected": expected, "detected": text})
    return {"phrases": phrases, "sizes": sizes, "match": len(times) - len(errors),
            "total": len(times), "median_ms": median(times), "incomplete": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    report = {"sha256": sha256(args.exe.read_bytes()).hexdigest(), "models": model_inventory(args.exe),
              "scope": "local source OCR, synthetic cards, packaged model byte comparison", "live_screen": False}
    mcp_server.reset_observations()
    with patch("socket.socket.connect", side_effect=AssertionError("network access during OCR")):
        report["samples"] = {tag: read_card(tag, label) for tag, label in OCR_SAMPLES.items()}
        if args.sweep:
            report["russian"] = sweep_russian()
            report["labels"] = sweep_labels()
            print(json.dumps({"russian": report["russian"], "labels": report["labels"]}))
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report["samples"]))


if __name__ == "__main__":
    main()
