"""YOLO pose detector (ultralytics, yolo11n-pose). Returns person detections
with the keypoints association needs: head (nose, falling back to eye/ear
midpoints) plus shoulders and hips for the torso quad. Keypoints below
min_keypoint_confidence come back as None and association uses its box
fallback for that person.
"""

from startnummer.adapters.cache import DEFAULT_CACHE, ImageCache
from startnummer.adapters.detect.coco import MIN_KEYPOINT_CONFIDENCE, person_detection
from startnummer.adapters.runtime import BackendUnavailable
from startnummer.core.types import PersonDetection

try:
    import torch
    from ultralytics import YOLO
except ImportError as exc:  # pragma: no cover - import guard for the worker extra
    raise ImportError("YoloDetector requires a device extra: cpu, intel, nvidia, or apple") from exc


def _resolve_device(device: str) -> str:
    if device != "auto":
        return device
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class YoloDetector:
    def __init__(
        self,
        model: str = "yolo11n-pose.pt",
        min_confidence: float = 0.25,
        min_keypoint_confidence: float = MIN_KEYPOINT_CONFIDENCE,
        device: str = "auto",
        cache: ImageCache | None = None,
        require_coreml_ne: bool = False,
    ) -> None:
        # Weights auto-download on first use (needs network).
        self._model = YOLO(model)
        self._min_confidence = min_confidence
        self._min_kp = min_keypoint_confidence
        self._device = _resolve_device(device)
        self._cache = cache or DEFAULT_CACHE
        self._require_coreml_ne = require_coreml_ne
        if require_coreml_ne:
            from PIL import Image

            # Check the library's CPU fallback before it sees any album input.
            with Image.new("RGB", (640, 640)) as blank:
                self._model(blank, conf=self._min_confidence, device=self._device, verbose=False, save=False)
            self._verify_coreml()

    def _verify_coreml(self):
        import coremltools as ct

        native_model = self._model.predictor.model.backend.model
        if native_model.compute_unit != ct.ComputeUnit.CPU_AND_NE:
            raise BackendUnavailable("CoreML pose initialization fell back to CPU; use the explicit MPS pose option")

    def detect(self, image_path: str) -> list[PersonDetection]:
        image = self._cache.load(image_path)  # BGR; ultralytics accepts arrays directly
        results = self._model(image, conf=self._min_confidence, device=self._device, verbose=False)
        if self._require_coreml_ne:
            self._verify_coreml()
        detections: list[PersonDetection] = []
        for result in results:
            keypoints = result.keypoints
            xy = keypoints.xy.tolist() if keypoints is not None else []
            conf = keypoints.conf.tolist() if keypoints is not None and keypoints.conf is not None else []
            found = zip(result.boxes.xyxy.tolist(), result.boxes.conf.tolist(), strict=True)
            for i, (box, confidence) in enumerate(found):
                points = xy[i] if i < len(xy) else []
                scores = conf[i] if i < len(conf) else []
                detections.append(person_detection(box, points, scores, confidence, self._min_kp))
        return detections
