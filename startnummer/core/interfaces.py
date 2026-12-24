"""Inference protocols and the normalized competition roster."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from startnummer.core.enums import NameOrder
from startnummer.core.models import Athlete, Race
from startnummer.core.record import AnalysisRecord
from startnummer.core.sports import Event
from startnummer.core.types import FaceDetection, OcrResult, PersonDetection


class RosterName(BaseModel):
    source_name: str
    order: NameOrder
    needs_review: bool = False


class EntryList(BaseModel):
    competition: str | None = None
    athletes: list[Athlete] = Field(default_factory=list)
    name_order: NameOrder = NameOrder.AUTO
    name_parsing: list[RosterName] = Field(default_factory=list)
    # Numbers are unique within a club only, as in a match between two teams.
    team_numbers: bool = False
    # Races named by the source. Import moves them to the album, where they can be renamed.
    races: list[Race] = Field(default_factory=list)

    def with_number(self, number: str) -> list[Athlete]:
        return [athlete for athlete in self.athletes if number in athlete.numbers]


@runtime_checkable
class EntryListParser(Protocol):
    # The adapter defines accepted source strings (for example a path or HTML).
    def parse(self, source: str) -> EntryList: ...


@runtime_checkable
class Detector(Protocol):
    # Person detections (box + pose keypoints) for bib/face ownership in
    # core.association. Keypoints are optional per joint; association falls
    # back to box heuristics for persons without them.
    def detect(self, image_path: str) -> list[PersonDetection]: ...


@runtime_checkable
class OcrReader(Protocol):
    # OCRs the full frame once; classifies tokens into bib candidates and name hints.
    # Boxes are in image coordinates; group_subjects does the person attribution.
    def read(self, image_path: str) -> OcrResult: ...


@runtime_checkable
class FaceEngine(Protocol):
    # Detects faces on the full frame; one detection (box + embedding) per face.
    # Boxes are in image coordinates; group_subjects does the person attribution.
    def detect(self, image_path: str) -> list[FaceDetection]: ...


@runtime_checkable
class ShirtReader(Protocol):
    # Describes each person's shirt colours, aligned with persons; None without a visible
    # torso. The dot product of two descriptions is their similarity, from 0 to 1.
    def read(self, image_path: str, persons: Sequence[PersonDetection]) -> list[Sequence[float] | None]: ...


@runtime_checkable
class CueDetector(Protocol):
    # Sport-relevant object cues visible in the frame ("baton", "hurdle", ...),
    # deduped. Consumed by SportModule.infer to refine the event.
    def detect(self, image_path: str) -> list[str]: ...


@runtime_checkable
class DisciplineClassifier(Protocol):
    # Returns a sport-specific Event (e.g. AthleticsEvent); None if undetermined.
    def classify(self, image_path: str) -> Event | None: ...


@runtime_checkable
class DescriptionBuilder(Protocol):
    # Builds the prose description (templated or VLM). Tags are derived in core.tagging.
    def describe(self, record: AnalysisRecord) -> str | None: ...
