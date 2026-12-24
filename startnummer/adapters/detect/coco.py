"""Turn COCO-17 pose keypoints into the joints association needs."""

from collections.abc import Sequence

from startnummer.core.types import BoundingBox, Keypoint, PersonDetection

_NOSE, _L_EYE, _R_EYE, _L_EAR, _R_EAR = 0, 1, 2, 3, 4
_L_SHOULDER, _R_SHOULDER, _L_HIP, _R_HIP = 5, 6, 11, 12

MIN_KEYPOINT_CONFIDENCE = 0.5


def person_detection(
    box: Sequence[float],
    points: Sequence[Sequence[float]],
    scores: Sequence[float],
    confidence: float,
    min_keypoint_confidence: float = MIN_KEYPOINT_CONFIDENCE,
) -> PersonDetection:
    """Keypoints below the minimum become None; the head falls back to eye or ear midpoints."""

    def kp(index: int) -> Keypoint | None:
        if index >= len(points) or index >= len(scores) or scores[index] < min_keypoint_confidence:
            return None
        x, y = points[index]
        return Keypoint(float(x), float(y))

    head = kp(_NOSE) or _midpoint(kp(_L_EYE), kp(_R_EYE)) or _midpoint(kp(_L_EAR), kp(_R_EAR))
    return PersonDetection(
        box=BoundingBox(*(int(round(v)) for v in box)),
        head=head,
        left_shoulder=kp(_L_SHOULDER),
        right_shoulder=kp(_R_SHOULDER),
        left_hip=kp(_L_HIP),
        right_hip=kp(_R_HIP),
        confidence=confidence,
    )


def _midpoint(a: Keypoint | None, b: Keypoint | None) -> Keypoint | None:
    if a is not None and b is not None:
        return Keypoint((a.x + b.x) / 2, (a.y + b.y) / 2)
    return a or b
