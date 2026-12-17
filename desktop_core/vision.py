"""Offline OCR and a pluggable image-region detector contract."""
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import Protocol

from .models import Element, Observation


class RegionDetector(Protocol):
    def detect(self, image: Path) -> list[Element]: ...


class RapidOCRDetector:
    @staticmethod
    def is_label_region(width, height):
        return 0 < height <= 160 and height <= width <= min(1280, 12 * height)

    def __init__(self, language="auto", *, small_label=False):
        import rapidocr
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        model_root = Path(rapidocr.__file__).parent / "models"
        models = {"Det": "PP-OCRv6_det_small.onnx", "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                  "Rec": "PP-OCRv6_rec_small.onnx"}
        params = {
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        for stage, filename in models.items():
            path = model_root / filename
            if not path.is_file():
                raise RuntimeError("offline_model_missing: install the pinned OCR extra with bundled weights")
            params[f"{stage}.model_path"] = str(path)
        self._second_params = None
        self._second = None
        self._second_lock = Lock()
        self._partial_check = language == "ru"
        if language == "ru":
            local = Path(__file__).with_name("ocr_models")
            east_slavic = local / "eslav_PP-OCRv5_rec_mobile.onnx"
            detector = local / "ch_PP-OCRv5_det_mobile.onnx"
            if not east_slavic.is_file() or not detector.is_file():
                raise RuntimeError("offline_russian_model_missing")
            params.update({"Rec.model_path": str(east_slavic), "Rec.lang_type": LangRec.ESLAV,
                           "Rec.model_type": ModelType.MOBILE, "Rec.ocr_version": OCRVersion.PPOCRV5})
            # Small Cyrillic labels can return no region or lose a word in the mobile detector.
            # Keep the same local recognizer and try the bundled v6 detector only on uncertain crops.
            self._second_params = {**params, "Det.limit_type": "min", "Det.limit_side_len": 160}
            params.update({"Det.model_path": str(detector), "Det.model_type": ModelType.MOBILE,
                           "Det.ocr_version": OCRVersion.PPOCRV5,
                           "Det.mean": [0.485, 0.456, 0.406], "Det.std": [0.229, 0.224, 0.225],
                           "Det.limit_type": "max", "Det.limit_side_len": 960})
        elif small_label:
            # RapidOCR normally enlarges the short side to 736 px, even for a tiny button.
            # Keep the general setting for pages, and as a fallback for an empty first reading.
            self._second_params = dict(params)
            params.update({"Det.limit_type": "min", "Det.limit_side_len": 160})
        self.engine = RapidOCR(params=params)

    @staticmethod
    def _check_small_label(image, result):
        from PIL import Image

        if result.boxes is not None and len(result.boxes) > 1:
            return False
        with Image.open(image) as card:
            width, height = card.size
            if width > 1280 or height > 240 or width < height or width > height * 12:
                return False
            if result.boxes is None or not len(result.boxes):
                low, high = card.convert("L").getextrema()
                return high - low >= 32
            # Only consider ink on the same baseline, at least one character outside the box.
            box = result.boxes[0]
            left, right = int(min(p[0] for p in box)), int(max(p[0] for p in box))
            top, bottom = max(0, int(min(p[1] for p in box))), min(height, int(max(p[1] for p in box)))
            if bottom <= top:
                return False
            for x1, x2 in ((0, left), (right, width)):
                if x2 - x1 >= bottom - top:
                    low, high = card.crop((x1, top, x2, bottom)).convert("L").getextrema()
                    if high - low >= 64:
                        return True
        return False

    @staticmethod
    def _plain_label_bounds(image):
        """Locate the ink of a single plain label within the supplied region."""
        from PIL import Image, ImageChops

        with Image.open(image) as source:
            if not RapidOCRDetector.is_label_region(*source.size):
                return None
            card = source.convert("RGB")
        width, height = card.size
        background = Image.new("RGB", card.size, card.getpixel((0, 0)))
        diff = ImageChops.difference(card, background)
        # Reject borders, background gradients and text close to an edge.
        for edge in ((0, 0, width, 3), (0, height-3, width, height),
                     (0, 0, 3, height), (width-3, 0, width, height)):
            if max(channel[1] for channel in diff.crop(edge).getextrema()) > 8:
                return None
        ink = diff.convert("L").point(lambda tone: 255 if tone >= 48 else 0)
        if not (bounds := ink.getbbox()):
            return None
        left, top, right, bottom = bounds
        h = bottom - top
        if h < 14 or right - left < 2*h:
            return None
        xs, ys = ink.crop(bounds).getprojection()
        if 0 in ys or max((len(gap) for gap in bytes(xs).split(b"\x01")), default=0) > h * .65:
            return None
        return bounds

    @staticmethod
    def _upright(engine, image, *, line_only=False):
        # RapidOCR's per-call options persist on the instance. Restore the
        # caller's setting even if recognition fails.
        prior = engine.use_cls, engine.use_det
        try:
            return engine(str(image), use_cls=False, use_det=not line_only)
        finally:
            engine.use_cls, engine.use_det = prior

    @staticmethod
    def _one_pair(boxes, bounds):
        first, last = boxes
        left, top, right, bottom = bounds
        height = bottom - top
        gap = min(p[0] for p in last) - max(p[0] for p in first)
        midlines = [sum(p[1] for p in box) / len(box) for box in (first, last)]
        return (-.25 * height <= gap <= .65 * height and abs(midlines[0]-midlines[1]) <= .25 * height
                and abs(min(p[0] for p in first)-left) <= .35 * height
                and abs(max(p[0] for p in last)-right) <= .35 * height)

    def _alternate_engine(self):
        if self._second is None:
            from rapidocr import RapidOCR

            self._second = RapidOCR(params=self._second_params)
        return self._second

    def _word_conflict(self, image, original):
        """Offer a comparison only for weak alphabetic words. Retain the original reading and boxes."""
        words, scores = original.txts, original.scores
        if (len(words or ()) != 2 or scores is None or len(scores) != 2
                or not all(1 <= len(w) <= 48 and w.isalpha() for w in words)):
            return {}
        weak = int(scores[0] > scores[1])
        strong = 1 - weak
        if (not .50 <= scores[weak] < .93 or not .92 <= scores[strong] <= 1
                or not any("А" <= c <= "я" for c in words[strong])):
            return {}
        bounds = self._plain_label_bounds(image)
        if not bounds:
            return {}
        if not self._one_pair(original.boxes, bounds):
            return {weak: [{"review": "possible_partial_label"}]}
        with self._second_lock:
            merged = self._upright(self._alternate_engine(), image)
            if (len(merged.txts or ()) != 1 or merged.scores is None or len(merged.scores) != 1
                    or not .94 <= merged.scores[0] <= 1):
                return {}
            pair = merged.txts[0].split()
            if (len(pair) != 2 or pair[strong] != words[strong] or pair[weak] == words[weak]
                    or not 1 <= len(pair[weak]) <= 48 or not pair[weak].isalpha()):
                return {}
            line = self._upright(self.engine, image, line_only=True)
        if (len(line.txts or ()) != 1 or line.txts[0].split() != pair or line.scores is None
                or len(line.scores) != 1 or not .94 <= line.scores[0] <= 1):
            return {}
        return {weak: [{"review": "conflicting_label", "candidate_text": pair[weak],
                        "candidate_confidence": min(float(merged.scores[0]), float(line.scores[0]))}]}

    def _recover_plain_label(self, image, original):
        """Last resort for a missing second word. Both detectors share one recognizer."""
        words = original.txts or ()
        if (len(words) != 1 or len(words[0].split()) != 1 or original.scores is None
                or len(original.scores) != 1 or not .92 <= float(original.scores[0]) <= 1):
            return original
        bounds = self._plain_label_bounds(image)
        if bounds is None:
            return original
        left, top, right, bottom = bounds
        merged = self._upright(self._second, image)
        if merged.boxes is None or len(merged.boxes) != 1 or len(merged.txts or ()) != 1:
            return original
        parts = merged.txts[0].split()
        if len(parts) != 2 or parts[0] != words[0] or not parts[1].isalpha():
            return original
        split = self._upright(self.engine, image)
        if (split.boxes is None or len(split.boxes) != 2 or list(split.txts or ()) != parts
                or not all(read.scores is not None and len(read.scores) == len(read.boxes) and
                           all(.92 <= float(score) <= 1 for score in read.scores) for read in (split, merged))):
            return original
        if not self._one_pair(split.boxes, bounds):
            return original
        polygon = [(float(x), float(y)) for x, y in merged.boxes[0]]
        xs, ys = zip(*polygon)
        if min(xs) > left+2 or max(xs) < right-2 or min(ys) > top+2 or max(ys) < bottom-2:
            return original
        confidence = min(float(original.scores[0]), float(merged.scores[0]), *map(float, split.scores))
        return SimpleNamespace(boxes=[polygon], txts=(" ".join(parts),), scores=(confidence,),
                               recovered_label=True)

    def _second_pass(self, image, original):
        with self._second_lock:
            alternate = self._alternate_engine()(str(image))
            if (self._partial_check and not alternate.txts
                    and (alternate.boxes is None or not len(alternate.boxes))):
                try:
                    return self._recover_plain_label(image, original)
                except (OSError, ValueError, RuntimeError):
                    return original
        if (alternate.boxes is None or not alternate.txts or alternate.scores is None
                or not len(alternate.scores) or min(alternate.scores) < .8):
            return original
        # Do not replace an existing reading with a contradictory or shorter interpretation.
        prior = "".join(original.txts or ()).replace(" ", "")
        text = "".join(alternate.txts).replace(" ", "")
        return alternate if (text.startswith(prior) or text.endswith(prior)) and len(text) > len(prior) else original

    def detect(self, image: Path) -> list[Element]:
        result = self.engine(str(image))
        conflicts = {}
        evidence = []
        if self._partial_check and result.boxes is not None and len(result.boxes) == 2:
            try:
                conflicts = self._word_conflict(image, result)
            except (OSError, ValueError, RuntimeError):
                pass  # Supplemental evidence is optional. Preserve the primary readings.
        elif (self._second_params and (self._partial_check or result.boxes is None or not len(result.boxes))
              and self._check_small_label(image, result)):
            previous = result
            result = self._second_pass(image, previous)
            if previous is result:
                evidence = [{"review": "possible_partial_label"}]
            elif getattr(result, "recovered_label", False):
                evidence = [{"review": "recovered_label_verify"}]
        if result.boxes is None:
            return []
        elements = []
        for i, (polygon, text, score) in enumerate(zip(result.boxes, result.txts, result.scores)):
            points = [[float(x), float(y)] for x, y in polygon]
            xs, ys = zip(*points)
            elements.append(Element(f"ocr:{i}", "text", text,
                (min(xs), min(ys), max(xs), max(ys)), "ocr", confidence=float(score), polygon=points,
                evidence=conflicts.get(i, evidence.copy())))
        return elements


def analyze_image(image: str | Path, detector: RegionDetector) -> Observation:
    from PIL import Image
    path = Path(image).resolve(strict=True)
    with Image.open(path) as im:
        width, height = im.size
    return Observation(f"image:{path.name}", width, height, detector.detect(path), screenshot=str(path),
                       metadata={"offline_inference": True, "actions_enabled": False})


def attach_ocr(obs: Observation, detector: RegionDetector) -> Observation:
    """Keep original evidence; connect contained OCR text to smallest UIA region."""
    if not obs.screenshot:
        raise ValueError("screenshot_required")
    for text in detector.detect(Path(obs.screenshot)):
        a, b, c, d = text.box
        containers = [e for e in obs.elements if e.source in {"uia", "win32"} and
                      e.box[0] <= a and e.box[1] <= b and e.box[2] >= c and e.box[3] >= d]
        if containers:
            parent = min(containers, key=lambda e: (e.box[2]-e.box[0])*(e.box[3]-e.box[1]))
            text.parent_id = parent.id
        obs.elements.append(text)
    return obs
