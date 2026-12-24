"""RTMO pose detector (Apache-2.0) on ONNX Runtime or OpenVINO.

The exported model includes duplicate removal and always sees 640x640 pixels.
"""

import cv2
import numpy as np

from startnummer.adapters.cache import DEFAULT_CACHE, ImageCache
from startnummer.adapters.detect.coco import person_detection
from startnummer.core.types import PersonDetection

_SIZE = 640
_PADDING = 114  # the grey the model was trained with


class RtmoDetector:
    def __init__(self, session, min_confidence: float = 0.3, cache: ImageCache | None = None) -> None:
        self._session = session
        self._min_confidence = min_confidence
        self._cache = cache or DEFAULT_CACHE

    def detect(self, image_path: str) -> list[PersonDetection]:
        image = self._cache.load(image_path)  # BGR, as the model expects
        height, width = image.shape[:2]
        scale = _SIZE / max(height, width)
        resized = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))))
        padded = np.full((_SIZE, _SIZE, 3), _PADDING, dtype=np.uint8)
        padded[: resized.shape[0], : resized.shape[1]] = resized
        boxes, keypoints = self._session.run(
            ["dets", "keypoints"], {"input": padded.transpose(2, 0, 1)[None].astype(np.float32)}
        )
        detections = []
        for (*box, confidence), points in zip(boxes[0].tolist(), keypoints[0].tolist(), strict=True):
            if confidence < self._min_confidence:
                continue
            limits = (width, height, width, height)
            detections.append(
                person_detection(
                    [min(max(value / scale, 0), limit) for value, limit in zip(box, limits, strict=True)],
                    [(x / scale, y / scale) for x, y, _ in points],
                    [score for _, _, score in points],
                    confidence,
                )
            )
        return detections
