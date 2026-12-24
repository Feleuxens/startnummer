"""YuNet face detection (MIT) with AuraFace or SFace embeddings (both Apache-2.0)."""

import cv2
import numpy as np

from startnummer.adapters.cache import DEFAULT_CACHE, ImageCache
from startnummer.core.association import select_faces
from startnummer.core.types import BoundingBox, FaceDetection

_STRIDES = (8, 16, 32)
_MAX_OVERLAP = 0.3  # between two boxes the detector proposes for one face
# Where eyes, nose, and mouth corners sit in the 112x112 crop both embedding models expect.
_TEMPLATE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]]
)


def align(image, landmarks):
    """Rotate, scale, and move a face so its landmarks fit the template (Umeyama's method)."""
    source, target = landmarks.mean(axis=0), _TEMPLATE.mean(axis=0)
    centred = landmarks - source
    u, stretch, vt = np.linalg.svd((_TEMPLATE - target).T @ centred / len(landmarks))
    sign = np.array([1.0, np.sign(np.linalg.det(u) * np.linalg.det(vt))])
    rotation = u @ np.diag(sign) @ vt
    scale = (stretch * sign).sum() / centred.var(axis=0).sum()
    matrix = np.hstack([scale * rotation, (target - scale * rotation @ source)[:, None]])
    return cv2.warpAffine(image, matrix, (112, 112))


class YuNetFaceEngine:
    """The detection session takes one fixed, square input of `size` pixels."""

    def __init__(
        self,
        detector,
        recognizer,
        *,
        size: int = 960,
        normalize: bool,  # AuraFace expects values from -1 to 1; SFace normalizes by itself
        min_confidence: float = 0.7,
        min_face_height: int = 80,  # px in the original image
        every_detection: bool = False,  # keep overlapping boxes, to choose thresholds later
        cache: ImageCache | None = None,
    ) -> None:
        self._detector, self._recognizer = detector, recognizer
        self._size, self._normalize = size, normalize
        self._min_confidence, self._min_face_height = min_confidence, min_face_height
        self._every_detection = every_detection
        self._cache = cache or DEFAULT_CACHE
        self._outputs = [f"{name}_{stride}" for stride in _STRIDES for name in ("cls", "obj", "bbox", "kps")]

    def _find(self, image):
        scale = self._size / max(image.shape[:2])
        height, width = (max(1, round(side * scale)) for side in image.shape[:2])
        padded = np.zeros((self._size, self._size, 3), dtype=np.uint8)
        method = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        padded[:height, :width] = cv2.resize(image, (width, height), interpolation=method)
        values = self._detector.run(self._outputs, {"input": padded.transpose(2, 0, 1)[None].astype(np.float32)})
        boxes, points, scores = [], [], []
        for index, stride in enumerate(_STRIDES):
            classes, objects, offsets, landmarks = (value[0] for value in values[index * 4 : index * 4 + 4])
            confidence = np.sqrt(np.clip(classes[:, 0], 0, 1) * np.clip(objects[:, 0], 0, 1))
            found = np.flatnonzero(confidence >= self._min_confidence)
            cells = self._size // stride
            origin = np.stack([found % cells, found // cells], axis=1).astype(np.float32)
            centre = (origin + offsets[found, :2]) * stride
            extent = np.exp(offsets[found, 2:4]) * stride
            boxes.append(np.hstack([centre - extent / 2, extent]))
            points.append((landmarks[found].reshape(-1, 5, 2) + origin[:, None]) * stride)
            scores.append(confidence[found])
        boxes, points, scores = np.concatenate(boxes), np.concatenate(points), np.concatenate(scores)
        if not len(boxes):
            return []
        kept = np.asarray(cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self._min_confidence, _MAX_OVERLAP))
        return [(boxes[i] / scale, points[i] / scale, float(scores[i])) for i in kept.reshape(-1)]

    def _embed(self, image, landmarks):
        face = cv2.cvtColor(align(image, landmarks), cv2.COLOR_BGR2RGB).astype(np.float32)
        if self._normalize:
            face = (face - 127.5) / 127.5
        vector = self._recognizer.run(None, {"data": face.transpose(2, 0, 1)[None]})[0][0]
        return (vector / max(float(np.linalg.norm(vector)), 1e-12)).tolist()

    def detect(self, image_path: str) -> list[FaceDetection]:
        image = self._cache.load(image_path)
        found = []
        for (x, y, width, height), landmarks, confidence in self._find(image):
            box = BoundingBox(*(int(round(float(v))) for v in (x, y, x + width, y + height)))
            if box.y2 - box.y1 >= self._min_face_height:
                found.append((FaceDetection(box, (), confidence), landmarks))
        if self._every_detection:
            chosen = found
        else:
            kept = {id(f) for f in select_faces([f for f, _ in found], self._min_confidence, self._min_face_height)}
            chosen = [pair for pair in found if id(pair[0]) in kept]
        return [face._replace(embedding=self._embed(image, landmarks)) for face, landmarks in chosen]
