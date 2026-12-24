"""Handball matches: team lists, shared shirt numbers, and captions."""

from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")
pytest.importorskip("multipart")
pytest.importorskip("pypdfium2")

from fastapi.testclient import TestClient

from startnummer.adapters.db.store import Store
from startnummer.adapters.entrylist.handball4all import UnsupportedReport, parse_report
from startnummer.app.api import create_app
from startnummer.app.backup import backup, restore
from startnummer.app.contracts import AddPerson, Edit, ManualPerson
from startnummer.app.manage import migrate
from startnummer.app.services import ImportRejected, InputPhoto
from startnummer.app.worker import Worker
from startnummer.core.batch import WorkflowError
from startnummer.core.entrytable import match_subject
from startnummer.core.enums import Source, Sport, Status
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete, Confident, Subject
from startnummer.core.pipeline import analyze_album
from startnummer.core.record import Album
from startnummer.core.teams import TeamSubject, learn_team_shirts
from startnummer.core.types import BibRead, BoundingBox, FaceDetection, OcrResult, PersonDetection, TextRead
from tests.handball_fixture import GUEST, HOME, REPORT_URL, pdf, report
from tests.test_backup import target
from tests.test_workflow import HTML, Detector, Faces, Ocr, image_bytes
from tests.test_workflow import environment as environment

BOX = BoundingBox(35, 90, 65, 120)
FACE = BoundingBox(30, 10, 70, 50)
RED, BLUE, GREEN = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]


# Reading reports


@pytest.mark.parametrize("separate_pages", [False, True])
def test_report_lists_both_teams_without_officials(separate_pages):
    roster = parse_report(report(separate_pages=separate_pages))
    assert roster.team_numbers
    assert roster.competition == "Example Club 2 – Sample Club"
    assert [(a.bib, a.name, a.club) for a in roster.athletes] == [
        ("1", "Kim Keeper", "Example Club 2"),
        ("3", "Alex Example", "Example Club 2"),
        ("7", "Sam Sample", "Example Club 2"),
        ("17", "Jo Müller", "Example Club 2"),
        ("7", "Robin Guest", "Sample Club"),
        ("20", "Toni Visitor", "Sample Club"),
        ("22", "Chris Away", "Sample Club"),
    ]
    assert roster.athletes[1].other_bibs == ["4"]
    assert not any(name.needs_review for name in roster.name_parsing)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (HTML, "not a PDF"),
        (b"%PDF-1.4 damaged", "Could not open"),
        (pdf([[(60, 700, "Another document")]]), "does not list two teams"),
        (report(guest=("Sample Club", [])), "no players for Sample Club"),
        (report(guest=("Sample Club", [("4", "N.N. N.N.")])), "no players for Sample Club"),
    ],
)
def test_unusable_reports_explain_the_problem(data, message):
    with pytest.raises(UnsupportedReport, match=message):
        parse_report(data)


# Matching players


def player(name, bib, club, *others):
    return Athlete(name=name, bib=bib, club=club, other_bibs=list(others))


def match(*extra):
    return EntryList(
        team_numbers=True,
        athletes=[
            player("Alex Example", "7", "Home"),
            player("Robin Guest", "7", "Guest"),
            player("Jo Home", "13", "Home", "14"),
            player("Toni Visitor", "20", "Guest"),
            *extra,
        ],
    )


def bib(value, confidence=0.96, source=Source.OCR):
    return Confident(value=value, confidence=confidence, source=source)


def test_shared_number_needs_a_name_and_athletics_keeps_exact_matches():
    entries = match()
    subject = Subject(bibs=[bib("7")])
    match_subject(subject, [], entries)
    assert subject.athlete is None
    match_subject(subject, ["GUEST"], entries)
    assert subject.athlete.value.name == "Robin Guest"

    digit = [player("Kim One", "1", "Home"), player("Sam Seventeen", "17", "Home")]
    subject = Subject(bibs=[bib("1")])
    match_subject(subject, [], EntryList(team_numbers=True, athletes=digit))
    assert subject.athlete.confidence < 0.8  # the 7 may be hidden
    subject = Subject(bibs=[bib("1")])
    match_subject(subject, [], EntryList(athletes=digit))
    assert subject.athlete.confidence == 0.95
    subject = Subject(bibs=[bib("1", 1, Source.MANUAL)])
    match_subject(subject, [], EntryList(team_numbers=True, athletes=digit))
    assert subject.athlete.confidence == 0.95


class Photos:
    """One person per photo: (number, face, shirt, printed name)."""

    def __init__(self, tmp_path, *people):
        self.people = {}
        for index, person in enumerate(people):
            path = tmp_path / f"{index}.jpg"
            path.write_bytes(str(index).encode())
            self.people[str(path)] = (*person, None, None, None)[:4]

    def detect(self, path):
        return [PersonDetection(box=BoundingBox(0, 0, 100, 200))]

    def analyze(self, entries):
        photos = self

        class Reader:
            def read(self, path):
                number, _, _, name = photos.people[path]
                return OcrResult(
                    [BibRead(BOX, number, 0.96)] if number else [], [TextRead(BOX, name, 0.9)] if name else []
                )

        class FaceEngine:
            def detect(self, path):
                face = photos.people[path][1]
                if face is None:
                    return []
                return [FaceDetection(FACE, [float(face == index) for index in range(20)])]

        class Shirts:
            def read(self, path, persons):
                return [photos.people[path][2] for _ in persons]

        return analyze_album(
            Album(owner_id=uuid4(), name="Match", sport=Sport.HANDBALL, meet_name="Home – Guest"),
            list(self.people),
            detector=self,
            ocr=Reader(),
            faces=FaceEngine(),
            shirts=Shirts(),
            entry_list=entries,
        )


def names(records):
    return [r.subjects[0].athlete.value.name if r.subjects[0].athlete else None for r in records]


def test_unresolved_shared_number_stays_open_for_the_whole_face_group(tmp_path):
    records = Photos(tmp_path, ("7", 0), (None, 0)).analyze(match())
    assert names(records) == [None, None]
    assert [r.status for r in records] == [Status.NEEDS_REVIEW] * 2
    assert records[1].subjects[0].bibs[0].source is Source.FACE_MATCH  # offers the same choice


def test_printed_name_settles_a_shared_number_for_the_face_group(tmp_path):
    records = Photos(tmp_path, ("7", 0, None, "GUEST"), ("7", 0), (None, 0), ("7", 1)).analyze(match())
    assert names(records) == ["Robin Guest"] * 3 + [None]
    assert records[1].status is Status.AUTO
    assert records[2].description == "Robin Guest (7, Guest) | Home – Guest"


def test_changed_number_is_one_player_and_the_caption_uses_the_visible_one(tmp_path):
    records = Photos(tmp_path, ("14", 0), ("13", 0), (None, 0)).analyze(match())
    assert names(records) == ["Jo Home"] * 3
    assert records[0].description == "Jo Home (14, Home) | Home – Guest"
    assert records[1].description == "Jo Home (13, Home) | Home – Guest"


def test_hidden_digit_is_resolved_only_by_the_face_group(tmp_path):
    entries = match(player("Kim One", "1", "Home"), player("Sam Seventeen", "17", "Home"))
    records = Photos(tmp_path, ("1", 0), ("17", 0), ("1", 1), ("1", 2), ("1", 2)).analyze(entries)
    assert names(records) == ["Sam Seventeen"] * 2 + ["Kim One"] * 3
    assert [r.status for r in records] == [
        Status.AUTO,
        Status.AUTO,
        Status.NEEDS_REVIEW,  # one glimpse of a single digit
        Status.AUTO,
        Status.AUTO,
    ]
    assert records[2].description is None


def test_different_players_are_not_joined_by_similar_faces(tmp_path):
    records = Photos(tmp_path, ("13", 0), ("20", 0)).analyze(match())
    assert names(records) == ["Jo Home", "Toni Visitor"]


def test_numbers_without_a_person_are_ignored(tmp_path):
    photos = Photos(tmp_path, ("20", None))
    photos.detect = lambda path: []
    record = photos.analyze(match())[0]
    assert record.subjects == []


def squads():
    return match(
        *(player(f"Home {n}", str(n), "Home") for n in (31, 32, 33)),
        *(player(f"Guest {n}", str(n), "Guest") for n in (41, 42, 43)),
    )


KNOWN = [(n, i, RED) for i, n in enumerate(("31", "32", "33"))] + [
    (n, i + 3, BLUE) for i, n in enumerate(("41", "42", "43"))
]


def test_shirt_colour_suggests_the_team_but_keeps_the_photo_in_review(tmp_path):
    keeper = ("7", 9, GREEN)
    records = Photos(tmp_path, *KNOWN, ("7", 7, RED), ("7", 8, BLUE), keeper).analyze(squads())
    assert names(records)[6:] == ["Alex Example", "Robin Guest", None]
    assert [r.status for r in records[6:]] == [Status.NEEDS_REVIEW] * 3
    assert records[6].description == "Alex Example (7, Home) | Home – Guest"
    assert "shirt colour" in records[6].subjects[0].athlete.note
    assert all(r.status is Status.AUTO for r in records[:6])


def test_conflicting_shirts_in_a_face_group_stay_open(tmp_path):
    records = Photos(tmp_path, *KNOWN, ("7", 7, RED), ("7", 7, BLUE)).analyze(squads())
    assert names(records)[6:] == [None, None]


@pytest.mark.parametrize(
    "shirts",
    [
        [RED] * 6,  # similar kits
        [RED, RED, RED, BLUE, BLUE, None],  # too few known players
        [RED, BLUE, RED, BLUE, RED, BLUE],  # colours don't follow the teams
    ],
)
def test_unreliable_shirt_colours_are_not_used(shirts):
    subjects = [TeamSubject(Subject(), number=n, shirt=s) for (n, _, _), s in zip(KNOWN, shirts, strict=True)]
    assert learn_team_shirts(subjects, squads()) == {}


def test_a_goalkeeper_does_not_change_the_team_colour():
    subjects = [TeamSubject(Subject(), number=n, shirt=s) for n, _, s in KNOWN]
    subjects += [TeamSubject(Subject(), number="13", shirt=GREEN)] * 50
    assert learn_team_shirts(subjects, squads()) == {"Home": RED, "Guest": BLUE}


def test_shirt_reader_separates_colours_under_different_light():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from startnummer.adapters.detect.shirts import ShirtColours
    from startnummer.core.types import Keypoint

    noise = np.random.default_rng(1)
    image = np.zeros((200, 400, 3), dtype=np.uint8)
    for index, colour in enumerate(((40, 40, 200), (35, 35, 165), (200, 60, 40), (235, 235, 235))):
        block = np.array(colour) + noise.normal(0, 6, (200, 100, 3))
        image[:, index * 100 : index * 100 + 100] = np.clip(block, 0, 255)

    class Cache:
        def load(self, path):
            return image

    def person(x):
        corners = (Keypoint(x + 20, 40), Keypoint(x + 80, 40), Keypoint(x + 30, 160), Keypoint(x + 70, 160))
        return PersonDetection(BoundingBox(x, 0, x + 100, 200), None, *corners)

    bright, dark, blue, white, unseen = ShirtColours(Cache()).read(
        "photo", [*(person(x) for x in (0, 100, 200, 300)), PersonDetection(BoundingBox(0, 0, 9, 9))]
    )

    def similarity(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert unseen is None
    assert similarity(bright, bright) == pytest.approx(1)
    assert similarity(bright, dark) > 0.55
    assert max(similarity(bright, blue), similarity(bright, white), similarity(blue, white)) < 0.2


# Import and review


@pytest.fixture
def handball(environment):
    service, _ = environment
    service.fetch = lambda url, roster=False: report()
    return service


class Seven(Ocr):
    def read(self, path):
        result = super().read(path)
        return OcrResult([read._replace(value="7") for read in result.bibs], [])


def imported(service, *, ocr=None, count=1, url=REPORT_URL, html=None, sport=Sport.HANDBALL):
    photos = [InputPhoto(f"{i}.jpg", image_bytes()) for i in range(count)]
    batch = service.import_batch(service.settings.owner_id, "Match", "", photos, None, html, url, sport=sport)
    service.analyze(batch.album.owner_id, batch.album.id)
    assert Worker(service.store, service.blobs, service.sessions, Detector(), ocr or Seven(), Faces()).run_once()
    return service.store.get(batch.album.owner_id, batch.album.id)


@pytest.mark.parametrize("uploaded", [False, True])
def test_import_and_choose_between_both_teams(handball, uploaded):
    batch = imported(handball, **({"url": None, "html": report()} if uploaded else {}))
    owner, batch_id, photo = batch.album.owner_id, batch.album.id, batch.photos[0]
    assert batch.album.sport is Sport.HANDBALL
    assert batch.album.meet_name == "Example Club 2 – Sample Club"
    assert photo.caption is None and photo.analysis.record.status is Status.NEEDS_REVIEW
    index = next(i for i, a in enumerate(batch.roster.athletes) if a.name == "Robin Guest")

    def edit(**values):
        current = handball.store.get(owner, batch_id).photos[0]
        return handball.edit(owner, batch_id, photo.id, Edit(revision=current.revision, subject=0, **values))

    with pytest.raises(WorkflowError, match="Several people have this number"):
        edit(roster_bib="7")
    assert edit(roster_index=index).caption == "Robin Guest (7, Sample Club) | Example Club 2 – Sample Club"
    # A corrected number that both teams use must not pick one.
    assert edit(bib="7").caption is None
    assert edit(bib="4").caption.startswith("Alex Example (4, Example Club 2)")
    with pytest.raises(WorkflowError, match="no disciplines"):
        edit(discipline="100m")


def test_added_people_are_compared_with_their_team(handball):
    batch = imported(handball)
    owner, batch_id = batch.album.owner_id, batch.album.id

    def add(club):
        photo = handball.store.get(owner, batch_id).photos[0]
        person = ManualPerson(name="Alex Example", bib="7", club=club)
        return handball.add_person(owner, batch_id, photo.id, AddPerson(revision=photo.revision, person=person))

    add("Sample Club")
    with pytest.raises(WorkflowError, match="already listed"):
        add("Sample Club")
    assert "(7, Sample Club) & Alex Example (7, Example Club 2)" in add("Example Club 2").caption


def test_choice_survives_a_rerun_and_a_backup(handball, tmp_path):
    batch = imported(handball)
    owner, batch_id, photo = batch.album.owner_id, batch.album.id, batch.photos[0]
    index = next(i for i, a in enumerate(batch.roster.athletes) if a.name == "Robin Guest")
    handball.edit(owner, batch_id, photo.id, Edit(revision=photo.revision, subject=0, roster_index=index))
    handball.analyze(owner, batch_id)
    assert Worker(handball.store, handball.blobs, handball.sessions, Detector(), Seven(), Faces()).run_once()
    saved = handball.store.get(owner, batch_id)
    assert saved.photos[0].caption.startswith("Robin Guest (7, Sample Club)")

    archive = tmp_path / "handball.snbak"
    backup(handball.store, handball.settings, archive)
    engine, settings = target(handball, tmp_path)
    restore(engine, settings, archive, migrate=migrate)
    restored = Store(engine).get(owner, batch_id)
    assert restored == saved
    assert restored.roster.team_numbers and restored.roster.athletes[1].other_bibs == ["4"]


def test_numbers_must_be_unique_within_a_team(handball):
    handball.fetch = lambda url, roster=False: report(home=(HOME[0], [*HOME[1], ("7", "Second Seven")]), guest=GUEST)
    with pytest.raises(ImportRejected, match="duplicate bib numbers"):
        imported(handball)


def test_sources_belong_to_a_sport(handball):
    with pytest.raises(ImportRejected, match="This link is for Handball"):
        imported(handball, sport=Sport.ATHLETICS)
    with pytest.raises(ImportRejected, match="Track and field or Running"):
        imported(handball, url="https://ergebnisse.leichtathletik.de/Competitions/Competitoroverview/1")
    with pytest.raises(ImportRejected, match="not a PDF"):
        imported(handball, url=None, html=HTML)


def test_roster_sources_are_listed(handball):
    app = create_app(handball.settings, store=handball.store, blobs=handball.blobs, sessions=handball.sessions)
    headers = {"X-Requested-With": "Startnummer"}
    with TestClient(app) as client:
        assert client.get("/api/roster-sources").status_code == 401
        login = {"username": "photographer", "password": "test-password"}
        assert client.post("/api/session", json=login, headers=headers).is_success
        sources = {item["host"]: item for item in client.get("/api/roster-sources").json()}
    assert sources["spo.handball4all.de"]["sports"] == ["handball"]
    assert sources["spo.handball4all.de"]["file_type"] == "PDF"
    assert sources["my.raceresult.com"]["sports"][0] == "running"
