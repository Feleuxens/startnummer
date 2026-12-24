"""Fake models for tuning. The readings depend on the model, so one combination is clearly best."""

import os
from pathlib import Path

from startnummer.core.analysis_setup import Task
from startnummer.core.types import BibRead, BoundingBox, FaceDetection, OcrResult, PersonDetection
from tests.model_test_fixture import FACE_MARKER


class Model:
    def __init__(self, variant):
        self.variant = variant

    def detect(self, path):
        if self.variant.task is Task.PEOPLE:
            return [PersonDetection(BoundingBox(0, 0, 100, 200), confidence=0.9)]
        return [FaceDetection(BoundingBox(30, 10, 70, 95), [FACE_MARKER, 1.0], 0.9)]

    def read(self, path):
        assert Path(path).is_file()
        # The small model is unsure about the right number, and surer of a wrong one.
        reads = [BibRead(BoundingBox(35, 90, 65, 120), "12", 0.7 if self.variant.model == "ppocrv6-small" else 0.96)]
        return OcrResult(reads, [])


def load(variant, backend):
    if variant.model == "rtmo-m":
        os._exit(7)
    return Model(variant)


class Broken(Model):
    def read(self, path):
        raise RuntimeError("no result")


def load_broken(variant, backend):
    return Broken(variant)
