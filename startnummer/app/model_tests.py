"""Compare models and thresholds on a saved album, without touching its review."""

from datetime import datetime, timedelta
from itertools import product
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from startnummer.adapters.db.model_tests import ModelTestStore
from startnummer.adapters.runtime import Backend
from startnummer.app.contracts import Input
from startnummer.app.operations import analysis_setup, worker_health
from startnummer.core.analysis_setup import (
    AnalysisSetup,
    FaceImageSize,
    FaceModel,
    NumberModel,
    PersonModel,
    Task,
    Thresholds,
)
from startnummer.core.batch import Conflict, Photo, now
from startnummer.core.comparison import PhotoOutcome, Score, reference_for

MAX_SETUPS = 36
MAX_KEPT = 100


class Saved(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class ModelTestRequest(Input):
    batch_id: UUID
    person_models: list[PersonModel] = Field(min_length=1)
    face_models: list[FaceModel] = Field(min_length=1)
    number_models: list[NumberModel] = Field(min_length=1)
    devices: list[Backend] = Field(min_length=1)
    face_image_size: FaceImageSize = 960
    number_image_size: int = Field(default=2500, ge=640, le=6000)
    # How long the finished test stays open for trying thresholds.
    keep_minutes: int = Field(default=30, ge=5, le=240)

    @field_validator("person_models", "face_models", "number_models", "devices")
    @classmethod
    def once_each(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Choose each option once")
        if Backend.AUTO in values:
            raise ValueError("Choose a specific device")
        return values

    @model_validator(mode="after")
    def limited(self):
        count = len(self.person_models) * len(self.face_models) * len(self.number_models) * len(self.devices)
        if count > MAX_SETUPS:
            raise ValueError(f"Choose at most {MAX_SETUPS} combinations")
        return self


class ModelRun(Saved):
    """One model reading the whole album on one device."""

    task: Task
    model: str
    device: Backend
    state: Literal["waiting", "running", "done", "failed"] = "waiting"
    load_seconds: float | None = None
    ms_per_photo: float | None = None
    error: str | None = None


class TestedSetup(Saved):
    device: Backend
    setup: AnalysisSetup
    # Counts with the thresholds in setup; None if one of its models failed.
    score: Score | None = None


class ModelTestDocument(Saved):
    album_name: str
    photos: int
    reference_photos: int
    keep_minutes: int
    phase: str = "queued"
    completed: int = 0  # photos read by the current model
    runs: list[ModelRun]
    setups: list[TestedSetup]
    # Threshold changes the administrator chose to keep.
    kept: list[TestedSetup] = Field(default_factory=list)
    expires_at: datetime | None = None
    error: str | None = None


class ModelTest(ModelTestDocument):
    id: UUID
    batch_id: UUID
    state: Literal["queued", "running", "open", "closed", "failed"]
    created_at: datetime


class ModelTestOverview(Saved):
    tests: list[ModelTest]
    devices: list[Backend]
    worker_reachable: bool


class Evaluation(Input):
    setup: int = Field(ge=0, lt=MAX_SETUPS)
    thresholds: Thresholds


class EvaluatedPhoto(PhotoOutcome):
    photo_id: UUID


class EvaluationResult(Saved):
    score: Score
    photos: list[EvaluatedPhoto]


def model_runs(setups: list[TestedSetup]) -> list[ModelRun]:
    """Each model once per device, whatever number of setups share it."""
    runs = {}
    for tested in setups:
        for task, model in models_of(tested.setup).items():
            runs.setdefault((tested.device, task, model), ModelRun(task=task, model=model, device=tested.device))
    return list(runs.values())


def models_of(setup: AnalysisSetup) -> dict[Task, str]:
    return {
        Task.PEOPLE: setup.person_model.value,
        Task.FACES: setup.face_model.value,
        Task.NUMBERS: setup.number_model.value,
    }


def view(row) -> ModelTest:
    return ModelTest(id=row.id, batch_id=row.batch_id, state=row.state, created_at=row.created_at, **row.document)


class ModelTests:
    def __init__(self, store, settings, client):
        self.store, self.settings, self.client = store, settings, client
        self.records = ModelTestStore(store)

    def overview(self, owner_id) -> ModelTestOverview:
        health = worker_health(self.settings.worker_url, self.settings.worker_secret)
        return ModelTestOverview(
            tests=[view(row) for row in self.records.list(owner_id)],
            devices=health.devices,
            worker_reachable=health.reachable,
        )

    def start(self, owner_id, request: ModelTestRequest) -> ModelTest:
        batch = self.store.get(owner_id, request.batch_id)
        health = worker_health(self.settings.worker_url, self.settings.worker_secret)
        if not health.reachable:
            raise Conflict("The analysis worker is unavailable; start it before testing models")
        if missing := [device.value for device in request.devices if device not in health.devices]:
            raise Conflict(f"This worker cannot use: {', '.join(missing)}")
        base = analysis_setup(self.store, owner_id).setup.model_copy(
            update={"face_image_size": request.face_image_size, "number_image_size": request.number_image_size}
        )
        combinations = product(request.devices, request.person_models, request.face_models, request.number_models)
        setups = [
            TestedSetup(device=device, setup=base.using(person, face, number).model_copy(update={"saved": {}}))
            for device, person, face, number in combinations
        ]
        document = ModelTestDocument(
            album_name=batch.album.name,
            photos=len(batch.photos),
            reference_photos=sum(_has_reference(photo, batch.roster) for photo in batch.photos),
            keep_minutes=request.keep_minutes,
            runs=model_runs(setups),
            setups=setups,
        )
        return view(self.records.create(owner_id, request.batch_id, document.model_dump(mode="json")))

    def evaluate(self, owner_id, test_id, body: Evaluation) -> EvaluationResult:
        self._open(owner_id, test_id, body)
        return EvaluationResult.model_validate(
            self.client.evaluate(owner_id, test_id, body.setup, body.thresholds.model_dump())
        )

    def keep(self, owner_id, test_id, body: Evaluation) -> ModelTest:
        test = self._open(owner_id, test_id, body)
        if len(test.kept) >= MAX_KEPT:
            raise Conflict("This test already keeps the maximum number of results")
        result = self.evaluate(owner_id, test_id, body)
        tested = test.setups[body.setup]
        kept = TestedSetup(
            device=tested.device,
            setup=tested.setup.model_copy(update={"thresholds": body.thresholds}),
            score=result.score,
        )
        document = ModelTestDocument.model_validate(self.records.get(owner_id, test_id).document)
        document.kept.append(kept)
        if not self.records.save(test_id, document.model_dump(mode="json"), expected="open"):
            raise Conflict("This model test was closed")
        return view(self.records.get(owner_id, test_id))

    def _open(self, owner_id, test_id, body) -> ModelTest:
        test = view(self.records.get(owner_id, test_id))
        if test.state != "open":
            raise Conflict("This model test is no longer open; start it again to try other thresholds")
        if body.setup >= len(test.setups) or test.setups[body.setup].score is None:
            raise Conflict("This setup has no results")
        return test

    def close(self, owner_id, test_id) -> ModelTest:
        # The worker notices within a second and ends the process that holds the face data.
        self.records.close(owner_id, test_id)
        return view(self.records.get(owner_id, test_id))

    def delete(self, owner_id, test_id) -> None:
        self.records.delete(owner_id, test_id)


def _has_reference(photo: Photo, roster) -> bool:
    return reference_for(photo, roster) is not None


def closing_time(minutes: int) -> datetime:
    return now() + timedelta(minutes=minutes)


class HttpOpenTest:
    """HTTP client for the worker's open model test."""

    def __init__(self, url: str, secret: str):
        self.url, self.secret = url.rstrip("/"), secret

    def evaluate(self, owner_id, test_id, setup, thresholds):
        try:
            response = httpx.post(
                f"{self.url}/model-tests/{owner_id}/{test_id}",
                headers={"Authorization": "Bearer " + self.secret},
                json={"setup": setup, "thresholds": thresholds},
                timeout=120,
                trust_env=False,
            )
            if response.status_code == 409:
                raise Conflict(response.json()["detail"])
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise Conflict("The worker holding this model test is unavailable") from exc
