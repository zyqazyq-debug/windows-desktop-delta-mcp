"""Offline OCR and a pluggable image-region detector contract."""
from pathlib import Path
from typing import Protocol

from .models import Element, Observation


class RegionDetector(Protocol):
    def detect(self, image: Path) -> list[Element]: ...


class RapidOCRDetector:
    def __init__(self, language="auto"):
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
        if language == "ru":
            local = Path(__file__).with_name("ocr_models")
            east_slavic = local / "eslav_PP-OCRv5_rec_mobile.onnx"
            detector = local / "ch_PP-OCRv5_det_mobile.onnx"
            if not east_slavic.is_file() or not detector.is_file():
                raise RuntimeError("offline_russian_model_missing")
            params.update({"Rec.model_path": str(east_slavic), "Rec.lang_type": LangRec.ESLAV,
                           "Rec.model_type": ModelType.MOBILE, "Rec.ocr_version": OCRVersion.PPOCRV5,
                           "Det.model_path": str(detector), "Det.model_type": ModelType.MOBILE,
                           "Det.ocr_version": OCRVersion.PPOCRV5,
                           "Det.mean": [0.485, 0.456, 0.406], "Det.std": [0.229, 0.224, 0.225],
                           "Det.limit_type": "max", "Det.limit_side_len": 960})
        self.engine = RapidOCR(params=params)

    def detect(self, image: Path) -> list[Element]:
        result = self.engine(str(image))
        if result.boxes is None:
            return []
        elements = []
        for i, (polygon, text, score) in enumerate(zip(result.boxes, result.txts, result.scores)):
            points = [[float(x), float(y)] for x, y in polygon]
            xs, ys = zip(*points)
            elements.append(Element(f"ocr:{i}", "text", text,
                (min(xs), min(ys), max(xs), max(ys)), "ocr", confidence=float(score), polygon=points))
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
