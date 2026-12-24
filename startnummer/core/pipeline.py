"""Analyze each photo, link faces within the album, and generate captions.

Detector, OCR, and face engines are injected. Face embeddings are used for
cross-photo bib propagation and are excluded from AnalysisRecord.
"""

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import NamedTuple

from startnummer.core.analysis_setup import DEFAULT_THRESHOLDS, Thresholds
from startnummer.core.association import GroupedSubject, group_subjects, select_faces
from startnummer.core.description import build_description
from startnummer.core.entrytable import ATHLETE_AUTO, match_photo, table_supports, trusted_bib_values
from startnummer.core.enums import Source, Status
from startnummer.core.identity import FaceItem, PairFinder, cluster_faces, similar_pairs
from startnummer.core.interfaces import CueDetector, Detector, EntryList, FaceEngine, OcrReader, ShirtReader
from startnummer.core.models import Confident, Subject
from startnummer.core.record import Album, AnalysisRecord
from startnummer.core.sports import get
from startnummer.core.teams import ColourLimits, Shirt, TeamSubject, numbers_exclude, resolve_teams
from startnummer.core.types import FaceDetection, OcrResult, PersonDetection

# A bib this confident may be propagated to face matches. Review uses this default too.
STRONG_BIB_CONFIDENCE = DEFAULT_THRESHOLDS.number_confidence
PROPAGATION_DISCOUNT = 0.9  # propagated confidence = source confidence * discount

FaceKey = tuple[int, int]  # (photo index, subject index)


@dataclass
class _PhotoAnalysis:
    record: AnalysisRecord
    grouped: list[GroupedSubject]  # index-aligned with record.subjects
    shirts: dict[int, Shirt] = field(default_factory=dict)  # by id() of the grouped subject; transient


def _sha256(path: str) -> str:
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return f"sha256:{digest}"


class StrongBib(NamedTuple):
    bib: Confident[str]
    contested: bool  # True when several distinct confident values were tiebroken


def strong_bib(
    bibs: Sequence[Confident[str]],
    boxes: Sequence | None = None,  # aligned BoundingBoxes; enables the size tiebreak
    min_confidence: float = STRONG_BIB_CONFIDENCE,
    *,
    allowed_values: set[str] | None = None,
) -> StrongBib | None:
    """The subject's usable bib, if any.

    One distinct confident value -> uncontested. Several distinct confident
    values (e.g. a club-logo glyph read as a digit next to the real bib) are
    tiebroken by confidence, then box area; the winner is usable for donation
    and constraints, but contested=True and the photo must go to review.
    """
    eligible = [
        (i, bib)
        for i, bib in enumerate(bibs)
        if bib.confidence >= min_confidence and (allowed_values is None or bib.value in allowed_values)
    ]
    if not eligible:
        return None
    values = {bib.value for _, bib in eligible}
    if len(values) == 1:
        return StrongBib(max((b for _, b in eligible), key=lambda b: b.confidence), False)

    def _area(index: int) -> float:
        if boxes is None or index >= len(boxes):
            return 0.0
        box = boxes[index]
        return (box.x2 - box.x1) * (box.y2 - box.y1)

    _, winner = max(eligible, key=lambda pair: (pair[1].confidence, _area(pair[0])))
    return StrongBib(winner, True)


def _subject_needs_review(subject: Subject, grouped: GroupedSubject, min_bib_confidence: float, matched: bool) -> bool:
    """Flag conflicting bibs, weak athlete matches, or unresolved roster evidence.

    A confident roster match resolves uncontested reads. With no match, ambiguous
    reads need review, as do strong bibs missing from the supplied roster.
    """
    pick = strong_bib(subject.bibs, grouped.bib_boxes, min_bib_confidence)
    if pick is not None and pick.contested:
        return True
    if subject.athlete is not None and subject.athlete.confidence >= ATHLETE_AUTO:
        return False
    if subject.athlete is not None:
        return True  # review partial or name-only suggestions
    if pick is None:
        # Split ownership can leave ambiguous reads below the confidence threshold.
        return _has_ambiguous_bib(subject)
    # A confident, uncontested read that nonetheless didn't match the table.
    return matched and subject.athlete is None


def _has_ambiguous_bib(subject: Subject) -> bool:
    return any(b.note is not None and b.note.startswith("ambiguous") for b in subject.bibs)


def _status(photo: "_PhotoAnalysis", min_bib_confidence: float, matched: bool, uncertain: bool = False) -> Status:
    record = photo.record
    if not record.subjects or uncertain:
        return Status.NEEDS_REVIEW
    for subject, grouped in zip(record.subjects, photo.grouped, strict=True):
        if _subject_needs_review(subject, grouped, min_bib_confidence, matched):
            return Status.NEEDS_REVIEW
    return Status.AUTO


def _propagate_bibs(
    photos: list[_PhotoAnalysis],
    *,
    min_similarity: float,
    min_bib_confidence: float,
    entry_list: EntryList | None = None,
    pairs: PairFinder = similar_pairs,
) -> list[list[FaceKey]]:
    """Within-album: give face-matched subjects without a strong bib the bib of
    their cluster. With a roster, only exact roster bibs and manual corrections
    constrain clusters or donate bibs. Unsupported reads remain review evidence.
    With team numbers, core.teams decides what a cluster's numbers mean.
    """
    team_numbers = entry_list is not None and entry_list.team_numbers
    items = [
        FaceItem(key=(pi, si), photo=pi, embeddings=[f.embedding for f in grouped.faces])
        for pi, photo in enumerate(photos)
        for si, grouped in enumerate(photo.grouped)
        if grouped.faces
    ]

    def _pick(key: FaceKey) -> StrongBib | None:
        photo = photos[key[0]]
        return strong_bib(
            photo.record.subjects[key[1]].bibs,
            photo.grouped[key[1]].bib_boxes,
            min_bib_confidence,
            allowed_values=trusted_bib_values(photo.record.subjects[key[1]].bibs, entry_list),
        )

    strong_bibs = {key: pick.bib.value for key in (item.key for item in items) if (pick := _pick(key)) is not None}

    clusters = cluster_faces(
        items,
        min_similarity=min_similarity,
        numbers=strong_bibs,
        exclude=partial(_excluded_by_team_list, entry_list) if team_numbers else str.__ne__,
        pairs=pairs,
    )
    if team_numbers:
        return clusters
    for cluster in clusters:
        donors = {key: _pick(key) for key in cluster if key in strong_bibs}
        values = {pick.bib.value for pick in donors.values()}
        if len(values) != 1:
            continue
        donor = max((pick.bib for pick in donors.values()), key=lambda b: b.confidence)
        for key in cluster:
            if key in donors:
                continue
            subject = photos[key[0]].record.subjects[key[1]]
            subject.bibs.append(
                Confident(
                    value=donor.value,
                    confidence=donor.confidence * PROPAGATION_DISCOUNT,
                    source=Source.FACE_MATCH,
                    note="propagated from face match within album",
                )
            )
    return clusters


def _excluded_by_team_list(entries: EntryList, a: str, b: str) -> bool:
    return numbers_exclude(a, b, entries)


def _resolve_teams(
    photos: list[_PhotoAnalysis], groups: list[list[FaceKey]], entries: EntryList, thresholds: Thresholds
) -> set[FaceKey]:
    subjects = {}
    for pi, photo in enumerate(photos):
        for si, (subject, grouped) in enumerate(zip(photo.record.subjects, photo.grouped, strict=True)):
            pick = strong_bib(
                subject.bibs,
                grouped.bib_boxes,
                thresholds.number_confidence,
                allowed_values=trusted_bib_values(subject.bibs, entries),
            )
            contested = pick is not None and pick.contested
            subjects[(pi, si)] = TeamSubject(
                subject,
                number=pick.bib.value if pick is not None and not contested else None,
                contested=contested,
                shirt=photo.shirts.get(id(grouped)),
            )
    limits = ColourLimits(thresholds.shirt_similarity, thresholds.shirt_margin)
    return resolve_teams(subjects, groups, entries, limits)


def analyze_album(
    album: Album,
    image_paths: Sequence[str],
    *,
    detector: Detector,
    ocr: OcrReader,
    faces: FaceEngine | None = None,
    shirts: ShirtReader | None = None,
    cues: CueDetector | None = None,
    entry_list: EntryList | None = None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_faces: Callable[[int, int, Sequence[FaceDetection]], None] | None = None,
    on_face_groups: Callable[[list[list[FaceKey]]], None] | None = None,
) -> list[AnalysisRecord]:
    """Read every photo, then decide who is who.

    The adapters already apply the detection thresholds; the rest apply here.
    """
    module = get(album.sport)
    photos: list[_PhotoAnalysis] = []
    teams = entry_list is not None and entry_list.team_numbers

    time_total_person = 0
    time_total_ocr = 0
    time_total_face = 0
    time_total_grouping = 0

    start_time = perf_counter()
    for index, path in enumerate(image_paths):
        record = _new_record(album, _sha256(path), entry_list)
        record.source_path = path
        grouped = []
        shirt_colours: dict[int, Shirt] = {}
        if on_progress:
            on_progress(index, len(image_paths), "detecting")
        try:
            intermediate_start = perf_counter()
            persons = detector.detect(path)
            time_total_person += perf_counter() - intermediate_start

            intermediate_start = perf_counter()
            ocr_result = ocr.read(path)
            time_total_ocr += perf_counter() - intermediate_start

            intermediate_start = perf_counter()
            face_detections = faces.detect(path) if faces is not None else []
            time_total_face += perf_counter() - intermediate_start

            intermediate_start = perf_counter()
            grouped = group_subjects(persons, ocr_result.bibs, face_detections, ocr_result.texts)
            time_total_grouping += perf_counter() - intermediate_start
            if shirts is not None and teams:
                wearers = [g for g in grouped if g.person is not None]
                read = shirts.read(path, [g.person for g in wearers])
                shirt_colours = {id(g): s for g, s in zip(wearers, read, strict=True) if s is not None}
            if cues is not None:
                record.event = module.infer(record.event, cues.detect(path))
            record.subjects = [Subject(bibs=list(g.bibs)) for g in grouped]
        except Exception as exc:
            # A model failure is a photo outcome, not the end of the batch.
            # Do not persist exception text, which may include paths or secrets.
            record.status = Status.FAILED
            record.failure_reason = f"Photo analysis failed ({type(exc).__name__})"
            grouped = []
            record.subjects = []
        photos.append(_PhotoAnalysis(record=record, grouped=grouped, shirts=shirt_colours))
        if on_progress:
            on_progress(index + 1, len(image_paths), "analyzing")

    if faces is not None and on_progress:
        on_progress(len(image_paths), len(image_paths), "linking faces")
    _decide(
        album, photos, entry_list, thresholds, link_faces=faces is not None, on_faces=on_faces, on_groups=on_face_groups
    )

    print(f"Finished pipeline in {perf_counter() - start_time}")
    print(f"Person detection (accumulated): {time_total_person}")
    print(f"Ocr detection (accumulated): {time_total_ocr}")
    print(f"Face detection (accumulated): {time_total_face}")
    print(f"Grouping detection (accumulated): {time_total_grouping}")

    return [photo.record for photo in photos]


def _new_record(album: Album, content_hash: str, entry_list: EntryList | None) -> AnalysisRecord:
    return AnalysisRecord(
        owner_id=album.owner_id,
        album_id=album.id,
        content_hash=content_hash,
        meet_name=(album.meet_name or "").strip()
        or ((entry_list.competition or "").strip() if entry_list is not None else None)
        or None,
        event=get(album.sport).new_event(),
    )


class PhotoReadings(NamedTuple):
    """Everything the models saw in one photo. Contains face data; never persisted."""

    content_hash: str
    persons: Sequence[PersonDetection]
    ocr: OcrResult
    faces: Sequence[FaceDetection]
    shirts: Sequence[Shirt | None] | None = None  # aligned with persons
    failed: bool = False


def select_readings(readings: PhotoReadings, thresholds: Thresholds) -> PhotoReadings:
    """What the adapters would have returned with these thresholds."""
    keep = [person.confidence >= thresholds.person_confidence for person in readings.persons]
    return readings._replace(
        persons=[person for person, kept in zip(readings.persons, keep, strict=True) if kept],
        shirts=None
        if readings.shirts is None
        else [shirt for shirt, kept in zip(readings.shirts, keep, strict=True) if kept],
        ocr=OcrResult(
            bibs=[read for read in readings.ocr.bibs if read.confidence >= thresholds.number_reading],
            texts=[read for read in readings.ocr.texts if read.confidence >= thresholds.number_reading],
        ),
        faces=select_faces(readings.faces, thresholds.face_confidence, thresholds.face_height),
    )


def decide_album(
    album: Album,
    readings: Sequence[PhotoReadings],
    *,
    entry_list: EntryList | None = None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    link_faces: bool = True,
    pairs: PairFinder = similar_pairs,
) -> list[AnalysisRecord]:
    """Decide who is who from saved readings, with the same rules as analyze_album."""
    photos = []
    for photo in readings:
        record = _new_record(album, photo.content_hash, entry_list)
        if photo.failed:
            record.status = Status.FAILED
            photos.append(_PhotoAnalysis(record=record, grouped=[]))
            continue
        chosen = select_readings(photo, thresholds)
        grouped = group_subjects(chosen.persons, chosen.ocr.bibs, chosen.faces, chosen.ocr.texts)
        by_person = {id(p): s for p, s in zip(chosen.persons, chosen.shirts or (), strict=False) if s is not None}
        shirts = {id(g): by_person[id(g.person)] for g in grouped if id(g.person) in by_person}
        record.subjects = [Subject(bibs=list(g.bibs)) for g in grouped]
        photos.append(_PhotoAnalysis(record=record, grouped=grouped, shirts=shirts))
    _decide(album, photos, entry_list, thresholds, link_faces=link_faces, pairs=pairs)
    return [photo.record for photo in photos]


def _decide(
    album: Album,
    photos: list[_PhotoAnalysis],
    entry_list: EntryList | None,
    thresholds: Thresholds,
    *,
    link_faces: bool,
    pairs: PairFinder = similar_pairs,
    on_faces: Callable[[int, int, Sequence[FaceDetection]], None] | None = None,
    on_groups: Callable[[list[list[FaceKey]]], None] | None = None,
) -> None:
    teams = entry_list is not None and entry_list.team_numbers
    min_bib_confidence = thresholds.number_confidence
    if entry_list is not None:
        for photo in photos:
            _match_and_filter(photo, entry_list, min_bib_confidence)

    groups: list[list[FaceKey]] = []
    if link_faces:
        groups = _propagate_bibs(
            photos,
            min_similarity=thresholds.face_similarity,
            min_bib_confidence=min_bib_confidence,
            entry_list=entry_list,
            pairs=pairs,
        )
        if on_groups:
            on_groups(groups)

    by_colour: set[FaceKey] = set()
    if teams:
        by_colour = _resolve_teams(photos, groups, entry_list, thresholds)
    elif entry_list is not None:
        # Revisit tentative matches after propagation; preserve confirmed identities.
        for photo in photos:
            _match_photo(photo, entry_list, min_bib_confidence)

    for index, photo in enumerate(photos):
        if photo.record.status is Status.FAILED:
            continue
        photo.record.event = get(photo.record.sport).resolve(photo.record.event, photo.record.subjects)
        photo.record.status = _status(
            photo,
            min_bib_confidence,
            entry_list is not None,
            uncertain=any((index, si) in by_colour for si in range(len(photo.record.subjects))),
        )
        photo.record.description = build_description(photo.record, album=album)
        if on_faces:
            for subject_index, grouped in enumerate(photo.grouped):
                if grouped.faces:
                    on_faces(index, subject_index, grouped.faces)


def _hints(photo: _PhotoAnalysis) -> list[list[str]]:
    return [[t.value for t in g.texts] for g in photo.grouped]


def _match_photo(photo: _PhotoAnalysis, entries: EntryList, min_bib_confidence: float) -> None:
    match_photo(photo.record.subjects, _hints(photo), entries, min_bib_confidence=min_bib_confidence)


def _match_and_filter(photo: _PhotoAnalysis, entries: EntryList, min_bib_confidence: float) -> None:
    """Match the roster and remove unsupported, unowned reads.

    Small numbers on scoreboards and banners often equal a shirt number, so with team
    numbers a read needs a person or face.
    """
    _match_photo(photo, entries, min_bib_confidence)
    keep = [
        (subject, grouped)
        for subject, grouped in zip(photo.record.subjects, photo.grouped, strict=True)
        if not (
            grouped.person_box is None
            and not grouped.faces
            and (
                entries.team_numbers
                or (subject.athlete is None and not any(table_supports(b.value, entries) for b in subject.bibs))
            )
        )
    ]
    photo.record.subjects = [s for s, _ in keep]
    photo.grouped = [g for _, g in keep]
