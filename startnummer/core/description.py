"""Captions with German/English discipline phrases and optional meet context."""

from collections.abc import Mapping

from startnummer.core.enums import Lang, Source
from startnummer.core.models import Athlete, Placing, Subject
from startnummer.core.record import Album, AnalysisRecord
from startnummer.core.sports import get
from startnummer.core.sports.running import RunningEvent, race_label

DEFAULT_MIN_CONFIDENCE = 0.8


def _named_athletes(subjects: list[Subject], min_confidence: float) -> list[Athlete]:
    athletes: list[Athlete] = []
    seen: set[tuple[str, str | None]] = set()
    for subject in subjects:
        if subject.excluded_from_caption:
            continue
        match = subject.athlete
        if match is None:
            continue
        if match.source is not Source.MANUAL and match.confidence < min_confidence:
            continue
        athlete = match.value
        key = (athlete.name, athlete.bib)
        if key in seen:
            continue
        seen.add(key)
        athletes.append(athlete)
    return athletes


def caption_name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


_CATEGORIES = {
    "men": {Lang.DE: "Männer", Lang.EN: "men"},
    "women": {Lang.DE: "Frauen", Lang.EN: "women"},
    "boys": {Lang.DE: "Jungen", Lang.EN: "boys"},
    "girls": {Lang.DE: "Mädchen", Lang.EN: "girls"},
}


def placing_text(placing: Placing, lang: Lang) -> str:
    """Word a rank in one language; unknown categories stay as published."""
    if lang is Lang.DE:
        place = f"{placing.rank}. Platz"
    else:
        teen = 10 < placing.rank % 100 < 14
        suffix = "th" if teen else {1: "st", 2: "nd", 3: "rd"}.get(placing.rank % 10, "th")
        place = f"{placing.rank}{suffix} place"
    category = _CATEGORIES.get(placing.category, {}).get(lang, placing.category)
    return f"{place} {category}".strip()


def _placings(event: RunningEvent, athletes: list[Athlete], album: Album) -> list[str | None]:
    if event.placing is None or event.discipline is None:
        return [None] * len(athletes)
    ranked = {p.bib: p for p in album.results if p.race == event.discipline.value and p.kind is event.placing}
    return [
        placing_text(ranked[athlete.bib], album.caption_language) if athlete.bib in ranked else None
        for athlete in athletes
    ]


def _person(athlete: Athlete, name_overrides: Mapping[str, str], placing: str | None = None) -> str:
    name = name_overrides.get(caption_name_key(athlete.name), athlete.name).strip()
    details = ", ".join(value for value in (athlete.bib, athlete.club, placing) if value)
    return f"{name} ({details})" if details else name


def _join(parts: list[str], conjunction: str) -> str:
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} {conjunction} {parts[-1]}"


def build_description(
    record: AnalysisRecord,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    name_overrides: Mapping[str, str] | None = None,
    album: Album | None = None,
) -> str | None:
    """Build a caption from athlete names, DE/EN discipline phrases, and meet name.

    Running captions name the album's race instead, optionally with placings: after
    the race for one person, or beside each name for several.

    Omit unknown disciplines. Return None when no included athlete meets the confidence
    threshold; manually assigned athletes are included regardless of confidence.
    """
    athletes = _named_athletes(record.subjects, min_confidence)
    if not athletes:
        return None

    names = name_overrides or {}
    if isinstance(record.event, RunningEvent):
        race = race_label(record.event, album.races) if album else None
        placings = _placings(record.event, athletes, album) if album and race else [None] * len(athletes)
        if race and len(athletes) == 1 and placings[0]:
            race, placings = f"{race}, {placings[0]}", [None]
        people = _join([_person(a, names, placing) for a, placing in zip(athletes, placings, strict=True)], "&")
        caption = f"{people} | {race}" if race else people
    else:
        module = get(record.sport)
        people = _join([_person(athlete, names) for athlete in athletes], "&")
        phrases = [phrase for lang in (Lang.DE, Lang.EN) if (phrase := module.discipline_phrase(record.event, lang))]
        caption = f"{people} {'/'.join(phrases)}" if phrases else people
    meet_name = (record.meet_name or "").strip()
    return f"{caption} | {meet_name}" if meet_name else caption
