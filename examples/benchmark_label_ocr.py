"""Paired, warm timing of the two local detector settings on synthetic compact UI labels."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from desktop_core.vision import RapidOCRDetector
from examples.check_offline_models import model_inventory, test_card
from examples.run_mcp_save_smoke import OCR_SAMPLES


def benchmark():
    labels = [(language, text, size) for size in (18, 30, 46)
              for language, text in OCR_SAMPLES.items() if language != "ru"]
    engines = {"general": RapidOCRDetector("en"), "label": RapidOCRDetector("en", small_label=True)}
    readings = []
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "label.png"
        test_card("en", "Ready", size=25).save(path)
        for engine in engines.values():
            engine.detect(path)
        for pos, (language, text, size) in enumerate(labels):
            card = test_card(language, text, size=size)
            if not RapidOCRDetector.is_label_region(*card.size):
                raise AssertionError("not a label region")
            card.save(path)
            row = {"language": language, "size": size, "dimensions": list(card.size)}
            order = tuple(engines) if pos % 2 == 0 else tuple(reversed(engines))
            for name in order:
                start = perf_counter()
                result = engines[name].detect(path)
                elapsed = (perf_counter() - start) * 1000
                text_out = "".join(w.text for w in result).replace(" ", "")
                row[name] = {"matched": text_out == text.replace(" ", ""), "ms": round(elapsed, 1)}
            readings.append(row)
    summary = {k: {"median_ms": round(median(row[k]["ms"] for row in readings), 1),
                   "matches": sum(row[k]["matched"] for row in readings)} for k in engines}
    return {"scope": "warm source detector only, alternate order, no frame cache", "samples": readings,
            "summary": summary, "n": len(readings)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    model_inventory(args.exe)
    with patch("socket.socket.connect", side_effect=AssertionError("network activity during benchmark")):
        result = benchmark()
    result["sha256"] = sha256(args.exe.read_bytes()).hexdigest()
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
