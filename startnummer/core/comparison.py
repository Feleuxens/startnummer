"""Score an analysis against the photos the photographer already approved."""

from collections.abc import Sequence
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from startnummer.core.batch import Photo
from startnummer.core.description import named_athletes
from startnummer.core.enums import Status
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete
from startnummer.core.record import AnalysisRecord


class Reference(NamedTuple):
    """The people an approved caption names, and others in the photo that count neither way."""

    expected: list[Athlete]
    ignored: list[Athlete]


class NamedPerson(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    name: str
    bib: str | None = None
    club: str | None = None


class PhotoOutcome(BaseModel):
    """What one setup makes of one photo. Shown while a test is open, never saved."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    people: list[NamedPerson] = Field(default_factory=list)
    # Numbers read with enough confidence on people who weren't matched.
    numbers: list[str] = Field(default_factory=list)
    needs_review: bool = False
    failed: bool = False
    # None when the photo has no approved caption to compare with.
    correct: int | None = None
    wrong: int | None = None
    missed: int | None = None


class Score(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    photos: int = 0
    failed: int = 0
    needs_review: int = 0
    people_named: int = 0
    # The rest covers approved photos only.
    reference_photos: int = 0
    correct: int = 0
    wrong: int = 0
    missed: int = 0


def reference_for(photo: Photo, roster: EntryList) -> Reference | None:
    if not photo.approved or photo.analysis is None or not roster.athletes:
        return None
    subjects = photo.analysis.record.subjects
    named = named_athletes(subjects)
    others = [subject.athlete.value for subject in subjects if subject.athlete is not None]
    listed = [a for a in named if any(a.same_person(entry) for entry in roster.athletes)]
    return Reference(listed, [a for a in others if not any(a.same_person(b) for b in listed)])


def photo_outcome(record: AnalysisRecord, reference: Reference | None, min_number_confidence: float) -> PhotoOutcome:
    people = named_athletes(record.subjects)
    failed = record.status is Status.FAILED
    outcome = PhotoOutcome(
        people=[NamedPerson(name=a.name, bib=a.bib, club=a.club) for a in people],
        numbers=sorted(
            {
                bib.value
                for subject in record.subjects
                if subject.athlete is None
                for bib in subject.bibs
                if bib.confidence >= min_number_confidence
            }
        ),
        needs_review=record.status is not Status.AUTO and not failed,
        failed=failed,
    )
    if reference is not None:
        found = [a for a in reference.expected if any(a.same_person(b) for b in people)]
        known = [*reference.expected, *reference.ignored]
        outcome.correct = len(found)
        outcome.missed = len(reference.expected) - len(found)
        outcome.wrong = sum(not any(a.same_person(b) for b in known) for a in people)
    return outcome


def score(outcomes: Sequence[PhotoOutcome]) -> Score:
    compared = [outcome for outcome in outcomes if outcome.correct is not None]
    return Score(
        photos=len(outcomes),
        failed=sum(outcome.failed for outcome in outcomes),
        needs_review=sum(outcome.needs_review for outcome in outcomes),
        people_named=sum(len(outcome.people) for outcome in outcomes),
        reference_photos=len(compared),
        correct=sum(outcome.correct or 0 for outcome in compared),
        wrong=sum(outcome.wrong or 0 for outcome in compared),
        missed=sum(outcome.missed or 0 for outcome in compared),
    )
