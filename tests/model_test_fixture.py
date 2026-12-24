"""Fake models for model tests. Results depend on the model name, so setups differ."""

import os
import time
from functools import partial

from startnummer.core.types import BibRead, BoundingBox, FaceDetection, OcrResult, PersonDetection

# Recognizable in any file, database, or log that should never contain it.
FACE_MARKER = 0.123456789


class People:
    def __init__(self, model):
        self.confidence = 0.9 if model == "yolo11n-pose" else 0.35

    def detect(self, path):
        return [PersonDetection(BoundingBox(0, 0, 100, 200), confidence=self.confidence)]


class Faces:
    def detect(self, path):
        return [FaceDetection(BoundingBox(30, 10, 70, 95), [FACE_MARKER, 1.0], 0.9)]


class Numbers:
    def __init__(self, model):
        self.confidence = 0.7 if model == "ppocrv6-small" else 0.96

    def read(self, path):
        return OcrResult([BibRead(BoundingBox(35, 90, 65, 120), "12", self.confidence)], [])


def load(model, wait, cache_mb, faces_enabled):
    if model == "rtmo-m":
        os._exit(7)
    time.sleep(wait)
    return People(model), Numbers(model), Faces() if faces_enabled else None


def factory(model_run, setup, *, wait=0.0):
    return partial(load, model_run.model, wait)


slow_factory = partial(factory, wait=60)
