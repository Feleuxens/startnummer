"""Model and threshold settings, the reading/deciding split, and scores."""

import random
from itertools import combinations
from uuid import uuid4

import pytest
from pydantic import ValidationError

from startnummer.adapters.face.similarity import FacePairs
from startnummer.core.analysis_setup import (
    FACE_SIMILARITY,
    LOWEST,
    MODELS,
    PRESETS,
    AnalysisSetup,
    FaceModel,
    NumberModel,
    PersonModel,
    Thresholds,
)
from startnummer.core.association import select_faces
from startnummer.core.comparison import Reference, photo_outcome, score
from startnummer.core.enums import Source, Sport, Status
from startnummer.core.identity import FaceItem, cluster_faces, similar_pairs
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete, Confident, Subject
from startnummer.core.pipeline import PhotoReadings, analyze_album, decide_album
from startnummer.core.record import Album
from startnummer.core.types import BibRead, BoundingBox, FaceDetection, OcrResult, PersonDetection


def test_defaults_are_the_values_used_before_they_were_configurable():
    setup = AnalysisSetup()
    assert (setup.person_model, setup.face_model, setup.number_model) == ("yolo11n-pose", "buffalo_l", "ppocrv6-small")
    assert (setup.face_image_size, setup.number_image_size) == (960, 2500)
    assert setup.thresholds.model_dump() == {
        "person_confidence": 0.25,
        "face_confidence": 0.7,
        "face_height": 80,
        "face_similarity": 0.45,
        "number_reading": 0.5,
        "number_confidence": 0.8,
        "shirt_similarity": 0.55,
        "shirt_margin": 0.2,
    }
    assert setup.using() == setup.model_copy(update={"saved": setup.using().saved})


def test_every_model_is_described_and_every_replacement_allows_commercial_use():
    assert {model.id for model in MODELS} == {*PersonModel, *FaceModel, *NumberModel}
    assert {m.id for m in MODELS if not m.commercial_use} == {PersonModel.YOLO11N, FaceModel.BUFFALO_L}


def test_presets_are_valid_setups_and_one_allows_commercial_use():
    allowed = {model.id for model in MODELS if model.commercial_use}
    for preset in PRESETS:
        setup = AnalysisSetup.model_validate(preset.model_dump(exclude={"id", "label"}))
        # Choosing the same models one by one gives the same values for each model.
        picked = AnalysisSetup().using(setup.person_model, setup.face_model, setup.number_model)
        # The models of the starting setup keep the values in use.
        if setup.face_model is not FaceModel.BUFFALO_L:
            assert picked.thresholds.face_similarity == setup.thresholds.face_similarity
        assert picked.thresholds.person_confidence == setup.thresholds.person_confidence
    commercial = next(preset for preset in PRESETS if preset.id == "commercial")
    assert {commercial.person_model, commercial.face_model, commercial.number_model} <= allowed


def test_each_model_keeps_its_own_thresholds():
    tuned = AnalysisSetup(thresholds=Thresholds(face_similarity=0.6, number_confidence=0.9))
    other = tuned.using(face_model=FaceModel.YUNET_SFACE)
    assert other.thresholds.face_similarity == FACE_SIMILARITY[FaceModel.YUNET_SFACE]
    assert other.thresholds.number_confidence == 0.9
    reloaded = AnalysisSetup.model_validate(other.model_dump(mode="json"))
    assert reloaded.using(face_model=FaceModel.BUFFALO_L).thresholds == tuned.thresholds


@pytest.mark.parametrize(
    "change",
    [
        {"thresholds": {"face_similarity": 0.1}},
        {"thresholds": {"unknown": 1}},
        {"face_model": "somebody-elses-model"},
        {"face_image_size": 900},
        {"saved": {"rtmo-s": {"face_similarity": 0.5}}},
        {"saved": {"buffalo_l": {"face_similarity": 7}}},
    ],
)
def test_rejects_values_a_test_could_not_try(change):
    with pytest.raises(ValidationError):
        AnalysisSetup.model_validate(change)


def reference_clusters(items, min_similarity, numbers, exclude):
    """The grouping as it was before exclusions were kept per group."""
    forbidden = {
        frozenset((i, j))
        for i, j in combinations(range(len(items)), 2)
        if items[i].photo == items[j].photo
        or (
            items[i].key in numbers
            and items[j].key in numbers
            and exclude(numbers[items[i].key], numbers[items[j].key])
        )
    }
    groups = {i: {i} for i in range(len(items))}
    owner = list(range(len(items)))
    for _, i, j in sorted(similar_pairs(items, min_similarity), reverse=True):
        a, b = owner[i], owner[j]
        if a == b or any(frozenset((x, y)) in forbidden for x in groups[a] for y in groups[b]):
            continue
        groups[a] |= groups.pop(b)
        for member in groups[a]:
            owner[member] = a
    return {frozenset(items[i].key for i in group) for group in groups.values()}


@pytest.mark.parametrize("exclude", [str.__ne__, lambda a, b: a != b and a not in b and b not in a])
def test_faster_grouping_matches_the_original_for_every_threshold(exclude):
    chance = random.Random(7)
    for _ in range(40):
        people = [[chance.gauss(0, 1) for _ in range(6)] for _ in range(5)]
        items, faces, numbers = [], [], {}
        for photo in range(12):
            for index, person in enumerate(chance.sample(people, chance.randint(1, 3))):
                embedding = [value + chance.gauss(0, 0.6) for value in person]
                items.append(FaceItem((photo, index), photo, [embedding]))
                faces.append((photo, embedding))
                if chance.random() < 0.5:
                    numbers[(photo, index)] = chance.choice(["1", "12", "7", "71"])
        pairs = FacePairs(faces, LOWEST.face_similarity)
        for threshold in (0.2, 0.45, 0.8):
            expected = reference_clusters(items, threshold, numbers, exclude)
            for finder in (similar_pairs, pairs):
                found = cluster_faces(items, min_similarity=threshold, numbers=numbers, exclude=exclude, pairs=finder)
                assert {frozenset(group) for group in found} == expected


def test_faces_below_the_limits_and_second_detections_are_dropped():
    big, shifted = BoundingBox(0, 0, 100, 100), BoundingBox(5, 5, 105, 105)
    small = BoundingBox(300, 300, 340, 360)
    faces = [FaceDetection(shifted, [], 0.8), FaceDetection(big, [], 0.9), FaceDetection(small, [], 0.95)]
    assert [face.box for face in select_faces(faces, 0.5, 80)] == [big]
    assert [face.box for face in select_faces(faces, 0.92, 40)] == [small]
    # A small detection must not hide the large one it overlaps.
    inner = FaceDetection(BoundingBox(0, 0, 100, 79), [], 0.99)
    assert [face.box for face in select_faces([inner, faces[1]], 0.5, 80)] == [big]


def random_album(seed, count=25):
    """People with faces and numbers of varying quality, as the models would report them."""
    chance = random.Random(seed)
    athletes = [Athlete(name=f"Person {chr(65 + n)}", bib=str(10 + n), club="Example Club") for n in range(6)]
    looks = [[chance.gauss(0, 1) for _ in range(8)] for _ in athletes]
    photos = []
    for _ in range(count):
        persons, bibs, faces = [], [], []
        for place, n in enumerate(chance.sample(range(6), chance.randint(1, 3))):
            x = place * 200
            persons.append(PersonDetection(BoundingBox(x, 0, x + 150, 400), confidence=chance.uniform(0.1, 1)))
            if chance.random() < 0.8:
                height = chance.randint(45, 120)
                faces.append(
                    FaceDetection(
                        BoundingBox(x + 40, 10, x + 110, 10 + height),
                        [value + chance.gauss(0, 0.4) for value in looks[n]],
                        chance.uniform(0.5, 1),
                    )
                )
            if chance.random() < 0.6:
                value = str(10 + n) if chance.random() < 0.9 else "99"
                bibs.append(BibRead(BoundingBox(x + 50, 130, x + 100, 160), value, chance.uniform(0.3, 1)))
        photos.append((persons, OcrResult(bibs, []), faces))
    return EntryList(athletes=athletes), photos


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize(
    "limits", [Thresholds(), Thresholds(face_similarity=0.7, number_confidence=0.6, face_height=50)]
)
def test_trying_thresholds_gives_what_a_real_analysis_would(tmp_path, seed, limits):
    roster, photos = random_album(seed)
    paths = []
    for index in range(len(photos)):
        path = tmp_path / str(index)
        path.write_bytes(str(index).encode())
        paths.append(str(path))

    class Adapter:
        # Real adapters apply the detection thresholds themselves.
        def __init__(self, choose):
            self.choose = choose

        def detect(self, path):
            return self.choose(photos[paths.index(path)])

        read = detect

    album = Album(owner_id=uuid4(), name="Synthetic", sport=Sport.ATHLETICS)
    expected = analyze_album(
        album,
        paths,
        detector=Adapter(lambda p: [person for person in p[0] if person.confidence >= limits.person_confidence]),
        ocr=Adapter(lambda p: OcrResult([b for b in p[1].bibs if b.confidence >= limits.number_reading], [])),
        faces=Adapter(lambda p: select_faces(p[2], limits.face_confidence, limits.face_height)),
        entry_list=roster,
        thresholds=limits,
    )
    readings = [
        PhotoReadings(record.content_hash, persons, ocr, faces)
        for record, (persons, ocr, faces) in zip(expected, photos, strict=True)
    ]
    pairs = FacePairs([(i, face.embedding) for i, p in enumerate(photos) for face in p[2]], LOWEST.face_similarity)
    actual = decide_album(album, readings, entry_list=roster, thresholds=limits, pairs=pairs)
    for a, b in zip(actual, expected, strict=True):
        assert (a.subjects, a.status, a.description) == (b.subjects, b.status, b.description)
    assert any(record.description for record in actual)


def test_scores_count_only_approved_photos_and_skip_excluded_people(record):
    alex = record.subjects[0].athlete.value
    sam, kim = Athlete(name="Sam Example", bib="34"), Athlete(name="Kim Example", bib="56")
    record.subjects += [
        Subject(athlete=Confident(value=person, confidence=0.95, source=Source.ROSTER)) for person in (sam, kim)
    ]
    record.status = Status.AUTO
    missing = Athlete(name="Not Found", bib="78")
    compared = photo_outcome(record, Reference([alex, missing], [sam]), 0.8)
    assert (compared.correct, compared.wrong, compared.missed) == (1, 1, 1)
    assert [person.name for person in compared.missed_people] == [missing.name]
    assert [person.verdict for person in compared.people].count("wrong") == compared.wrong
    alone = photo_outcome(record, None, 0.8)
    assert not alone.missed_people and all(person.verdict is None for person in alone.people)
    assert alone.correct is None and len(alone.people) == 3
    total = score([compared, alone])
    assert (total.photos, total.reference_photos, total.correct, total.wrong, total.missed) == (2, 1, 1, 1, 1)
