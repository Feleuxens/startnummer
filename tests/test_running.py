"""Running albums: races, placings, and their captions from import to review."""

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient

from startnummer.app.api import create_app
from startnummer.app.contracts import AddPerson as AddPersonRequest
from startnummer.app.contracts import AlbumSettings, DisciplineAssignment, Edit, ManualPerson, Selection
from startnummer.app.services import ImportConflict, ImportRejected, InputPhoto
from startnummer.app.worker import Worker
from startnummer.core.batch import Batch, Conflict, WorkflowError
from startnummer.core.description import placing_text
from startnummer.core.enums import Lang, NameOrder, Source, Sport
from startnummer.core.models import Placing, RankingKind
from tests.raceresult_fixture import EVENT_URL, FakeEvent
from tests.test_workflow import HTML, Detector, Faces, Ocr, image_bytes
from tests.test_workflow import environment as environment


@pytest.fixture
def running(environment):
    service, _ = environment
    event = FakeEvent()
    service.fetch = event
    return service, event


def imported(service, *, url=EVENT_URL, html=None, sport=Sport.RUNNING, count=1, **options):
    photos = [InputPhoto(f"{i}.jpg", image_bytes()) for i in range(count)]
    return service.import_batch(
        service.settings.owner_id, "Run", "City Run", photos, None, html, url, sport=sport, **options
    )


def analyzed(service, **options):
    batch = imported(service, **options)
    analyze(service, batch)
    return service.store.get(batch.album.owner_id, batch.album.id)


def analyze(service, batch):
    service.analyze(batch.album.owner_id, batch.album.id)
    assert Worker(service.store, service.blobs, service.sessions, Detector(), Ocr(), Faces()).run_once()


def edit(service, batch, **values):
    photo = service.store.get(batch.album.owner_id, batch.album.id).photos[0]
    return service.edit(batch.album.owner_id, batch.album.id, photo.id, Edit(revision=photo.revision, **values))


def settings(album, **values):
    base = {
        "revision": album.settings_revision,
        "name": album.name,
        "meet_name": album.meet_name,
        "overrides": album.caption_name_overrides,
    }
    return AlbumSettings(**base | values)


def save(service, batch, **values):
    album = service.store.get(batch.album.owner_id, batch.album.id).album
    return service.edit_album_settings(album.owner_id, album.id, settings(album, **values))


def current(service, batch):
    return service.store.get(batch.album.owner_id, batch.album.id).photos[0]


def test_import_suggests_the_race_and_leaves_placings_out(running):
    service, _ = running
    batch = analyzed(service)
    assert batch.album.sport is Sport.RUNNING
    assert [race.source_name for race in batch.album.races] == ["Halbmarathon", "Kinderlauf", "Staffellauf"]
    assert batch.roster.races == []
    assert batch.album.results and batch.album.caption_language is Lang.DE
    photo = batch.photos[0]
    assert photo.analysis.record.event.discipline.value == "contest-1"
    assert photo.analysis.record.event.discipline.source is Source.ROSTER
    assert photo.caption == "Alex Example (12, Example Club) | Halbmarathon | City Run"


def test_placing_is_optional_and_language_is_configurable(running):
    service, _ = running
    batch = analyzed(service)
    owner, batch_id = batch.album.owner_id, batch.album.id
    photo = edit(service, batch, placing="gender")
    assert photo.caption == "Alex Example (12, Example Club) | Halbmarathon, 2. Platz Männer | City Run"
    photo = service.approve_photo(owner, batch_id, photo.id, photo.revision)
    save(service, batch, name="Renamed only")
    assert current(service, batch).approved
    save(service, batch, caption_language="en")
    photo = current(service, batch)
    assert photo.caption == "Alex Example (12, Example Club) | Halbmarathon, 2nd place men | City Run"
    assert not photo.approved
    assert "1st place Master M30" in edit(service, batch, placing="age_group").caption
    # Nobody here has an overall rank.
    assert edit(service, batch, placing="overall").caption.endswith("| Halbmarathon | City Run")
    assert edit(service, batch, placing=None).caption.endswith("| Halbmarathon | City Run")


def test_several_people_show_placings_beside_their_names(running):
    service, _ = running
    batch = analyzed(service)
    photo = edit(service, batch, placing="gender")
    index = next(i for i, athlete in enumerate(batch.roster.athletes) if athlete.bib == "15")
    photo = service.add_person(
        batch.album.owner_id, batch.album.id, photo.id, AddPersonRequest(revision=photo.revision, roster_index=index)
    )
    assert photo.caption == (
        "Alex Example (12, Example Club, 2. Platz Männer) & Sam Sample (15, Sample & Co, 1. Platz Männer)"
        " | Halbmarathon | City Run"
    )


def test_choosing_another_race_uses_only_its_results(running):
    service, _ = running
    batch = analyzed(service)
    edit(service, batch, placing="gender")
    assert edit(service, batch, discipline="contest-2").caption.endswith(") | Kinderlauf | City Run")
    assert edit(service, batch, discipline="no_event").caption == "Alex Example (12, Example Club) | City Run"
    for unknown in ("contest-9", "100m"):
        with pytest.raises(WorkflowError, match="album's races"):
            edit(service, batch, discipline=unknown)


def test_race_names_can_be_changed_restored_added_and_removed(running):
    service, _ = running
    batch = analyzed(service)
    races = [{"id": race.id, "name": race.label} for race in batch.album.races]
    races[0]["name"] = "21,1 km"
    album = save(service, batch, races=[*races, {"name": "Firmenlauf"}])
    assert [(race.source_name, race.name) for race in album.races] == [
        ("Halbmarathon", "21,1 km"),
        ("Kinderlauf", None),
        ("Staffellauf", None),
        ("", "Firmenlauf"),
    ]
    photo = current(service, batch)
    assert photo.caption == "Alex Example (12, Example Club) | 21,1 km | City Run"
    assert photo.analysis.record.event.discipline.value == "contest-1"

    added = album.races[-1].id
    assert "| Firmenlauf |" in edit(service, batch, discipline=added).caption
    with pytest.raises(WorkflowError, match="Firmenlauf"):
        save(service, batch, races=races)
    edit(service, batch, discipline="contest-1")
    races[0]["name"] = ""
    album = save(service, batch, races=races)
    assert [race.label for race in album.races] == ["Halbmarathon", "Kinderlauf", "Staffellauf"]
    with pytest.raises(WorkflowError, match="Halbmarathon"):
        save(service, batch, races=races[1:])
    with pytest.raises(WorkflowError, match="Enter a name"):
        save(service, batch, races=[*races, {"name": " "}])
    with pytest.raises(Conflict):
        save(service, batch, races=[*races, {"id": "contest-9", "name": "Unknown"}])


def test_leaving_out_races_and_language_keeps_them(running):
    service, _ = running
    batch = imported(service)
    before = batch.album
    album = save(service, batch, name="Other")
    assert (album.races, album.caption_language, album.results) == (
        before.races,
        before.caption_language,
        before.results,
    )


def test_bulk_assignment_previews_and_sets_placings(running):
    service, _ = running
    batch = analyzed(service, count=2)
    owner, batch_id = batch.album.owner_id, batch.album.id

    def request(**values):
        photos = service.store.get(owner, batch_id).photos
        return DisciplineAssignment(
            photos=[Selection(photo_id=p.id, revision=p.revision) for p in photos], discipline="contest-1", **values
        )

    preview = service.preview_discipline(owner, batch_id, request(placing="gender"))
    assert all("2. Platz Männer" in change.after_caption for change in preview.photos)
    service.assign_discipline(owner, batch_id, request(placing="gender"))
    assert all("2. Platz" in p.caption for p in service.assign_discipline(owner, batch_id, request()))
    assert all("Platz" not in p.caption for p in service.assign_discipline(owner, batch_id, request(placing="none")))


def test_analyzing_again_keeps_the_placing_choice(running):
    service, _ = running
    batch = analyzed(service)
    edit(service, batch, placing="gender")
    analyze(service, batch)
    assert "2. Platz Männer" in current(service, batch).caption


def test_refreshing_results_updates_only_captions_that_changed(running):
    service, event = running
    batch = analyzed(service, count=2)
    owner, batch_id = batch.album.owner_id, batch.album.id
    edit(service, batch, placing="gender")
    for photo in service.store.get(owner, batch_id).photos:
        service.approve_photo(owner, batch_id, photo.id, photo.revision)
    event.lists["results"]["Ergebnisse|MW", "1"] = event.ranking(
        "MWPl", {"#1_Männlich": [("1.", "12", "Example, Alex", "1990")]}
    )
    with pytest.raises(Conflict):
        service.refresh_results(owner, batch_id, 5)
    service.refresh_results(owner, batch_id, 0)
    first, second = service.store.get(owner, batch_id).photos
    assert "1. Platz Männer" in first.caption and not first.approved
    assert second.approved

    saved = service.store.get(owner, batch_id).album.results
    for lists in ({}, {"results": {}}):
        event.lists = lists
        with pytest.raises(WorkflowError, match="kept"):
            service.refresh_results(owner, batch_id, 1)
    assert service.store.get(owner, batch_id).album.results == saved


def test_edited_captions_survive_refreshed_results(running):
    service, event = running
    batch = analyzed(service)
    edit(service, batch, placing="gender", caption="My words")
    event.lists["results"]["Ergebnisse|MW", "1"] = event.ranking(
        "MWPl", {"#1_Männlich": [("1.", "12", "Example, Alex", "1990")]}
    )
    service.refresh_results(batch.album.owner_id, batch.album.id, 0)
    photo = current(service, batch)
    assert photo.caption == "My words" and "1. Platz" in photo.proposal


def test_import_without_published_results(running):
    service, event = running
    del event.lists["results"]
    batch = imported(service)
    assert batch.album.results == [] and batch.album.results_updated_at is None
    assert len(batch.roster.athletes) == 5


@pytest.mark.parametrize(("country", "language"), [("AT", "de"), ("GB", "en"), ("CH", "en"), ("", "en")])
def test_language_follows_the_country_or_else_the_account(running, country, language):
    service, event = running
    service.store.save_settings(service.settings.owner_id, 0, {"caption_language": "en"})
    event.country = country
    assert imported(service).album.caption_language == language


def test_preview_binds_the_import_to_roster_and_sport(running):
    service, event = running
    preview = service.preview_roster(None, EVENT_URL, NameOrder.AUTO, Sport.RUNNING)
    assert [race.source_name for race in preview.roster.races][0] == "Halbmarathon"
    with pytest.raises(ImportConflict):
        imported(service, sport=Sport.ATHLETICS, roster_digest=preview.digest)
    imported(service, roster_digest=preview.digest)
    people = event.lists["participants"]["Online|Teilnehmer", "0"]["data"]
    people["#2_Kinderlauf"].append(["41", "6", "41", "New, Noa", "2018", ""])
    with pytest.raises(ImportConflict):
        imported(service, roster_digest=preview.digest)


def test_athletics_maps_race_names_to_disciplines(running):
    service, event = running
    event.contests = {"1": "100m Männer", "2": "10km-Lauf", "3": "Weitsprung"}
    people = event.lists["participants"]["Online|Teilnehmer", "0"]
    people["data"] = dict(
        zip(["#1_100m Männer", "#2_10km-Lauf", "#3_Weitsprung"], people["data"].values(), strict=True)
    )
    batch = imported(service, sport=Sport.ATHLETICS)
    events = {athlete.name: athlete.entered_events for athlete in batch.roster.athletes}
    assert events["Alex Example"] == ["100m"]
    assert events["Mia Little"] == []  # a road race is not the 10,000 m track event
    assert events["FAST Racing"] == ["long_jump"]
    assert batch.album.races == [] and batch.album.results == []


def test_running_accepts_other_rosters_and_no_roster(running):
    service, _ = running
    batch = analyzed(service, url=None, html=HTML)
    assert [(race.id, race.label) for race in batch.album.races] == [("100m", "100m")]
    assert batch.photos[0].caption == "Alex Example (12, Example Club) | 100m | City Run"

    empty = imported(service, url=None)
    album = save(service, empty, races=[{"name": "Stadtlauf"}])
    photo = service.add_person(
        album.owner_id,
        album.id,
        empty.photos[0].id,
        AddPersonRequest(revision=0, person=ManualPerson(name="Kim Runner")),
    )
    photo = edit(service, empty, discipline=album.races[0].id)
    assert photo.caption == "Kim Runner | Stadtlauf | City Run"
    with pytest.raises(WorkflowError, match="my.raceresult.com"):
        service.refresh_results(album.owner_id, album.id, album.settings_revision)


def test_athletics_albums_reject_races_and_placings(running):
    service, _ = running
    batch = analyzed(service, url=None, html=HTML, sport=Sport.ATHLETICS)
    assert batch.photos[0].caption == "Alex Example (12, Example Club) über 100m/over 100m | City Run"
    with pytest.raises(WorkflowError, match="running albums"):
        edit(service, batch, placing="gender")
    with pytest.raises(WorkflowError, match="running albums"):
        save(service, batch, races=[{"name": "Stadtlauf"}])


def test_saved_albums_from_before_races_still_load(running):
    service, _ = running
    batch = imported(service, url=None, html=HTML, sport=Sport.ATHLETICS)
    document = batch.model_dump(mode="json")
    for key in ("races", "results", "results_updated_at", "caption_language"):
        del document["album"][key]
    del document["roster"]["races"]
    assert Batch.model_validate(document) == batch


def test_only_allowed_hosts_are_contacted(environment):
    service, _ = environment
    service.fetch = service._fetch  # the fixture allows only roster.test
    with pytest.raises(ImportRejected, match="supported roster URL"):
        service.preview_roster(None, EVENT_URL, NameOrder.AUTO, Sport.RUNNING)


def test_http_import_edit_and_refresh(running):
    service, event = running
    app = create_app(service.settings, store=service.store, blobs=service.blobs, sessions=service.sessions, fetch=event)
    headers = {"X-Requested-With": "Startnummer"}
    with TestClient(app) as client:
        assert client.post(
            "/api/session", json={"username": "photographer", "password": "test-password"}, headers=headers
        ).is_success
        form = {"roster_url": EVENT_URL, "sport": "running"}
        assert client.post("/api/roster/preview", data=form, headers=headers).json()["roster"]["races"]
        assert client.post("/api/roster/preview", data=form | {"sport": "handball"}, headers=headers).status_code == 422
        response = client.post(
            "/api/batches", data=form, files={"photos": ("a.jpg", image_bytes(), "image/jpeg")}, headers=headers
        )
        album = response.json()["album"]
        assert album["sport"] == "running" and album["meet_name"] == "Example Run 2026"
        path = f"/api/batches/{album['id']}"
        refreshed = client.post(f"{path}/results", json={"revision": 0}, headers=headers)
        assert refreshed.is_success and refreshed.json()["settings_revision"] == 1
        assert client.post(f"{path}/results", json={"revision": 0}, headers=headers).status_code == 409

        names = client.get("/api/account/caption-names").json()
        assert names["caption_language"] == "de"
        saved = client.put(
            "/api/account/caption-names", json=names | {"caption_language": "en"}, headers=headers
        ).json()
        assert (saved["caption_language"], saved["revision"]) == ("en", names["revision"] + 1)
        kept = {"revision": saved["revision"], "overrides": []}
        saved = client.put("/api/account/caption-names", json=kept, headers=headers).json()
        assert saved["caption_language"] == "en"


@pytest.mark.parametrize(
    ("rank", "expected"),
    [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"), (12, "12th"), (21, "21st"), (111, "111th")],
)
def test_english_ordinals(rank, expected):
    placing = Placing(bib="1", race="r", kind=RankingKind.GENDER, rank=rank, category="women")
    assert placing_text(placing, Lang.EN) == f"{expected} place women"
    assert placing_text(placing, Lang.DE) == f"{rank}. Platz Frauen"
