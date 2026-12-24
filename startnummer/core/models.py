"""Shared athlete, subject, event, and confidence models."""

from collections.abc import Iterable
from enum import StrEnum
from typing import NamedTuple, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from startnummer.core.enums import Source

T = TypeVar("T")


class Confident[T](BaseModel):
    # Inferred value with its confidence [0, 1] and provenance.
    value: T
    confidence: float = Field(ge=0.0, le=1.0)
    source: Source
    note: str | None = None


class BaseDiscipline(StrEnum):
    pass


class Athlete(BaseModel):
    """Roster data; match confidence belongs to Subject.athlete."""

    name: str
    bib: str | None = None
    # Numbers also worn during the same match, for example after a jersey change.
    other_bibs: list[str] = Field(default_factory=list)
    club: str | None = None
    year_birth: int | None = None
    # Canonical slugs such as "100m" or "long_jump", interpreted by each sport.
    entered_events: list[str] = Field(default_factory=list)
    athlete_id: UUID | None = None  # optional roster identity

    @property
    def numbers(self) -> set[str]:
        return {number for number in (self.bib, *self.other_bibs) if number}

    def wearing(self, numbers: Iterable[str]) -> "Athlete":
        """This person with the number read in the photo, if they changed it during the match."""
        seen = set(numbers)
        if self.bib in seen:
            return self
        worn = next((number for number in self.other_bibs if number in seen), None)
        if worn is None:
            return self
        others = [number for number in (self.bib, *self.other_bibs) if number and number != worn]
        return self.model_copy(update={"bib": worn, "other_bibs": others})

    def same_person(self, other: "Athlete") -> bool:
        """Compare name and number; two teams can repeat both, so known clubs must agree too."""
        if self.name != other.name or (self.club and other.club and self.club != other.club):
            return False
        return (self.bib or None) == (other.bib or None) or bool(
            (self.other_bibs or other.other_bibs) and self.numbers == other.numbers
        )


class Race(BaseModel):
    """One race of a running event. Photos and roster entries refer to its ID."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    id: str
    source_name: str = ""  # published name; empty for a race added during review
    name: str | None = None  # replaces the published name in the interface and captions

    @property
    def label(self) -> str:
        return self.name or self.source_name


class RankingKind(StrEnum):
    GENDER = "gender"
    OVERALL = "overall"
    AGE_GROUP = "age_group"


class Placing(BaseModel):
    """A published rank. Results stay separate from the roster, linked by bib."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    bib: str
    race: str
    kind: RankingKind
    rank: int = Field(ge=1)
    # "men", "women", "boys", "girls", or the category as published.
    category: str = ""


class CaptionNameOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_name: str = Field(min_length=1, max_length=200)
    caption_name: str = Field(min_length=1, max_length=200)

    @field_validator("source_name", "caption_name")
    @classmethod
    def trim_name(cls, value):
        value = " ".join(value.split())
        if not value:
            raise ValueError("Enter a full name")
        return value


class Subject(BaseModel):
    """One detected person and their OCR, propagated bibs, and roster match."""

    bibs: list[Confident[str]] = Field(default_factory=list)
    athlete: Confident[Athlete] | None = None
    identity_edited: bool = False  # also preserves an explicit removal of a bib
    added_manually: bool = False
    excluded_from_caption: bool = False


class SportEvent(BaseModel):
    # Marker base for per-sport event models. Subclasses add a Literal sport
    # discriminator plus sport-specific fields.
    pass


class TagNamespace(StrEnum):
    CLUB = "club"
    DISCIPLINE = "discipline"


class Tag(NamedTuple):
    namespace: TagNamespace
    value: str  # human-readable label
