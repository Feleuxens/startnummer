"""The models and thresholds an album is analyzed with."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Task(StrEnum):
    PEOPLE = "people"
    FACES = "faces"
    NUMBERS = "numbers"


class PersonModel(StrEnum):
    YOLO11N = "yolo11n-pose"
    RTMO_S = "rtmo-s"
    RTMO_M = "rtmo-m"


class FaceModel(StrEnum):
    BUFFALO_L = "buffalo_l"
    YUNET_AURAFACE = "yunet-auraface"
    YUNET_SFACE = "yunet-sface"


class NumberModel(StrEnum):
    PPOCR_SMALL = "ppocrv6-small"
    PPOCR_MEDIUM = "ppocrv6-medium"


class ModelInfo(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: str
    task: Task
    label: str
    license: str
    # Whether the published license allows commercial use without buying another one.
    commercial_use: bool
    note: str = ""


MODELS = (
    ModelInfo(
        id=PersonModel.YOLO11N,
        task=Task.PEOPLE,
        label="YOLO11n pose",
        license="AGPL-3.0",
        commercial_use=False,
        note="Commercial use needs an Ultralytics license unless you meet the AGPL's terms.",
    ),
    ModelInfo(id=PersonModel.RTMO_S, task=Task.PEOPLE, label="RTMO-s", license="Apache-2.0", commercial_use=True),
    ModelInfo(id=PersonModel.RTMO_M, task=Task.PEOPLE, label="RTMO-m", license="Apache-2.0", commercial_use=True),
    ModelInfo(
        id=FaceModel.BUFFALO_L,
        task=Task.FACES,
        label="InsightFace buffalo_l",
        license="Non-commercial research only",
        commercial_use=False,
        note="Commercial use needs a license from InsightFace.",
    ),
    ModelInfo(
        id=FaceModel.YUNET_AURAFACE,
        task=Task.FACES,
        label="YuNet + AuraFace",
        license="MIT + Apache-2.0",
        commercial_use=True,
    ),
    ModelInfo(
        id=FaceModel.YUNET_SFACE,
        task=Task.FACES,
        label="YuNet + SFace",
        license="MIT + Apache-2.0",
        commercial_use=True,
    ),
    ModelInfo(
        id=NumberModel.PPOCR_SMALL,
        task=Task.NUMBERS,
        label="PP-OCRv6 small",
        license="Apache-2.0",
        commercial_use=True,
    ),
    ModelInfo(
        id=NumberModel.PPOCR_MEDIUM,
        task=Task.NUMBERS,
        label="PP-OCRv6 medium",
        license="Apache-2.0",
        commercial_use=True,
    ),
)

# Confidence and similarity scales differ between models, so each keeps its own value.
# These come from tuning on real albums, mostly track and field, and are used when switching to a
# model. An installation that never saved a setup keeps the values in Thresholds.
PERSON_CONFIDENCE = {PersonModel.YOLO11N: 0.8, PersonModel.RTMO_S: 0.29, PersonModel.RTMO_M: 0.51}
FACE_CONFIDENCE = {FaceModel.BUFFALO_L: 0.72, FaceModel.YUNET_AURAFACE: 0.58, FaceModel.YUNET_SFACE: 0.64}
FACE_SIMILARITY = {FaceModel.BUFFALO_L: 0.42, FaceModel.YUNET_AURAFACE: 0.44, FaceModel.YUNET_SFACE: 0.59}


class Thresholds(BaseModel):
    """What counts as a detection or a match.

    The lower bounds are also what a model test keeps, so any allowed value can be tried
    without running the models again.
    """

    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)
    person_confidence: float = Field(default=0.25, ge=0.1, le=0.9)
    face_confidence: float = Field(default=0.7, ge=0.5, le=0.95)
    face_height: int = Field(default=80, ge=40, le=400)  # pixels in the original photo
    face_similarity: float = Field(default=0.45, ge=0.2, le=0.9)
    number_reading: float = Field(default=0.5, ge=0.3, le=0.95)
    number_confidence: float = Field(default=0.8, ge=0.5, le=0.99)
    # Placeholders until tuned against real matches.
    shirt_similarity: float = Field(default=0.55, ge=0.3, le=0.95)
    shirt_margin: float = Field(default=0.2, ge=0.05, le=0.5)


LOWEST = Thresholds(
    **{
        name: next(rule.ge for rule in field.metadata if hasattr(rule, "ge"))
        for name, field in Thresholds.model_fields.items()
    }
)
DEFAULT_THRESHOLDS = Thresholds()

FaceImageSize = Literal[640, 960, 1280]


class Preset(BaseModel):
    """Models with the values they were tuned with together."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: str
    label: str
    person_model: PersonModel
    face_model: FaceModel
    number_model: NumberModel
    face_image_size: FaceImageSize
    number_image_size: int
    # Only tuned values. Shirt colours are missing, as no team match was tuned.
    thresholds: dict[str, float]


PRESETS = (
    Preset(
        id="best",
        label="Best result",
        person_model=PersonModel.RTMO_M,
        face_model=FaceModel.BUFFALO_L,
        number_model=NumberModel.PPOCR_SMALL,
        face_image_size=960,
        number_image_size=1600,
        thresholds={
            "person_confidence": 0.51,
            "face_confidence": 0.72,
            "face_height": 201,
            "face_similarity": 0.42,
            "number_reading": 0.95,
            "number_confidence": 0.62,
        },
    ),
    Preset(
        id="commercial",
        label="Commercial use",
        person_model=PersonModel.RTMO_S,
        face_model=FaceModel.YUNET_SFACE,
        number_model=NumberModel.PPOCR_SMALL,
        face_image_size=1280,
        number_image_size=1600,
        thresholds={
            "person_confidence": 0.29,
            "face_confidence": 0.64,
            "face_height": 207,
            "face_similarity": 0.59,
            "number_reading": 0.95,
            "number_confidence": 0.79,
        },
    ),
)


class AnalysisSetup(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)
    person_model: PersonModel = PersonModel.YOLO11N
    face_model: FaceModel = FaceModel.BUFFALO_L
    number_model: NumberModel = NumberModel.PPOCR_SMALL
    # Longest side a photo is reduced to before a model sees it. Mostly affects speed.
    face_image_size: FaceImageSize = 960
    number_image_size: int = Field(default=2500, ge=640, le=6000)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    # Values for the models that aren't selected, so switching back restores them.
    saved: dict[PersonModel | FaceModel, dict[str, float]] = Field(default_factory=dict, max_length=6)

    @model_validator(mode="after")
    def known_values(self):
        for model, values in self.saved.items():
            allowed = {"person_confidence"} if model in set(PersonModel) else {"face_confidence", "face_similarity"}
            if set(values) - allowed:
                raise ValueError("Unknown threshold for this model")
            Thresholds(**values)
        return self

    def using(
        self,
        person_model: PersonModel | None = None,
        face_model: FaceModel | None = None,
        number_model: NumberModel | None = None,
    ) -> "AnalysisSetup":
        """The same setup with other models, each with its own saved or default thresholds."""
        person = person_model or self.person_model
        face = face_model or self.face_model
        own = self.thresholds
        saved = {
            **self.saved,
            self.person_model: {"person_confidence": own.person_confidence},
            self.face_model: {"face_confidence": own.face_confidence, "face_similarity": own.face_similarity},
        }
        values = {
            "person_confidence": PERSON_CONFIDENCE[person],
            "face_confidence": FACE_CONFIDENCE[face],
            "face_similarity": FACE_SIMILARITY[face],
            **saved.pop(person, {}),
            **saved.pop(face, {}),
        }
        return self.model_copy(
            update={
                "person_model": person,
                "face_model": face,
                "number_model": number_model or self.number_model,
                "thresholds": own.model_copy(update=values),
                "saved": saved,
            }
        )
