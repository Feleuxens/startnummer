"""Describe shirt colours as a smoothed Lab histogram of each person's torso."""

from collections.abc import Sequence

import cv2
import numpy as np

from startnummer.adapters.cache import DEFAULT_CACHE, ImageCache
from startnummer.core.types import PersonDetection

_BINS = (6, 14, 14)  # lightness is coarse because it changes with the hall's lighting
_MIN_PIXELS = 150


class ShirtColours:
    def __init__(self, cache: ImageCache | None = None) -> None:
        self._cache = cache or DEFAULT_CACHE

    def read(self, image_path: str, persons: Sequence[PersonDetection]) -> list[Sequence[float] | None]:
        if not persons:
            return []
        image = self._cache.load(image_path)
        return [self._describe(image, person) for person in persons]

    @staticmethod
    def _describe(image, person: PersonDetection) -> Sequence[float] | None:
        corners = (person.left_shoulder, person.right_shoulder, person.right_hip, person.left_hip)
        if any(corner is None for corner in corners):
            return None
        torso = np.array([(corner.x, corner.y) for corner in corners], dtype=np.float32)
        height, width = image.shape[:2]
        x1, y1 = np.maximum(np.floor(torso.min(axis=0)).astype(int), 0)
        x2, y2 = np.minimum(np.ceil(torso.max(axis=0)).astype(int) + 1, (width, height))
        if x2 <= x1 or y2 <= y1:
            return None
        crop = image[y1:y2, x1:x2]
        mask = np.zeros(crop.shape[:2], dtype=np.uint8)
        cv2.fillConvexPoly(mask, cv2.convexHull(np.round(torso - (x1, y1)).astype(np.int32)), 255)
        if cv2.countNonZero(mask) < _MIN_PIXELS:
            return None
        lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)
        histogram = cv2.calcHist([lab], [0, 1, 2], mask, list(_BINS), [0, 256] * 3)
        for axis in range(3):  # neighbouring shades should still count as similar
            padded = np.pad(histogram, [(1, 1) if i == axis else (0, 0) for i in range(3)])
            before, middle, after = (padded.take(range(start, start + _BINS[axis]), axis=axis) for start in range(3))
            histogram = before / 4 + middle / 2 + after / 4
        total = float(histogram.sum())
        return np.sqrt(histogram / total).ravel().tolist() if total else None
