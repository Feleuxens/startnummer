"""Photos in several galleries: sources, placements, and the batch's publishing target."""

import pytest

from startnummer.adapters.leafshutter import UploadExpired
from startnummer.app.contracts import GalleryInfo, Selection, TargetChoice
from startnummer.core.batch import (
    Batch,
    Conflict,
    Destination,
    Photo,
    Placement,
    Publication,
    WorkflowError,
    WriteResult,
    WriteState,
)
from tests.test_workflow import FakeGallery, analyzed
from tests.test_workflow import environment as environment

LEAFSHUTTER = "https://photos.example.test"
CHEVERETO_KEY = "chevereto:http://gallery.test"
LEAFSHUTTER_KEY = "leafshutter:" + LEAFSHUTTER


def leafshutter_destination(item):
    return Destination(
        gallery="leafshutter",
        instance=LEAFSHUTTER,
        image_id=item,
        album_id="Alb0000001",
        page_url=f"{LEAFSHUTTER}/a/album/{item}",
    )


class FakeLeafshutterGallery:
    """Answers like the Leafshutter adapter, including resumable uploads."""

    def __init__(self):
        self.values = {}
        self.writes = []
        self.albums = []
        self.uploads = {}  # address -> bytes received
        self.created = {}  # external ID -> item
        self.trashed = []
        self.interrupt_after = None  # bytes to accept before failing once

    def inspect(self, change):
        live = self.values[change.destination.image_id]
        state = WriteState.UNCHANGED if live == change.replacement else WriteState.CONFLICT
        return WriteResult(state=state, live_value=live)

    def write(self, change):
        self.writes.append(change)
        live = self.values[change.destination.image_id]
        if live == change.replacement:
            return WriteResult(state=WriteState.UNCHANGED, live_value=live)
        if live != change.expected:
            return WriteResult(state=WriteState.CONFLICT, live_value=live)
        self.values[change.destination.image_id] = change.replacement
        return WriteResult(state=WriteState.APPLIED, live_value=change.replacement)

    def create_album(self, title):
        self.albums.append(title)
        return "NewAlbum01", f"{LEAFSHUTTER}/a/new-album"

    def resolve_album(self, url):
        return "Existing01", f"{LEAFSHUTTER}/a/existing", "Existing album"

    def begin_upload(self, create, size):
        address = f"{LEAFSHUTTER}/upload/u{len(self.uploads)}"
        self.uploads[address] = b""
        return address

    def _created(self, create):
        item = self.created.get(create.external_id)
        if item is None:
            return WriteResult(state=WriteState.PENDING, error="not finished")
        destination = Destination(
            gallery="leafshutter",
            instance=LEAFSHUTTER,
            image_id=item,
            album_id=create.album_id,
            page_url=f"{LEAFSHUTTER}/a/album/{item}",
        )
        return WriteResult(state=WriteState.APPLIED, live_value=self.values[item], destination=destination)

    def send_upload(self, create, data, *, fresh=False):
        if create.upload_ref not in self.uploads:
            raise UploadExpired("expired")
        received = self.uploads[create.upload_ref]
        remaining = data[len(received) :]
        if self.interrupt_after is not None:
            self.uploads[create.upload_ref] += remaining[: self.interrupt_after]
            self.interrupt_after = None
            raise RuntimeError("connection lost")
        self.uploads[create.upload_ref] += remaining
        if create.external_id not in self.created:
            item = f"New{len(self.created):07d}"
            self.created[create.external_id] = item
            self.values[item] = create.description
        return self._created(create)

    def upload_outcome(self, create):
        return self._created(create)

    def trash(self, destination, expected):
        live = self.values[destination.image_id]
        if live != expected:
            return WriteResult(state=WriteState.CONFLICT, live_value=live)
        self.trashed.append(destination.image_id)
        return WriteResult(state=WriteState.APPLIED)


class FakeCheveretoCreator(FakeGallery):
    """Chevereto with an API key: uploads once per marker, like the adapter."""

    def __init__(self):
        super().__init__()
        self.posts = []
        self.lose_answer = False
        self.found = {}  # marker -> image ID

    def resolve_album(self, url):
        return "7", "http://gallery.test/album/club", "Club night"

    def begin_upload(self, create, size):
        return f"{max(self.values)}@marker{len(self.found) + len(self.posts)}"

    def _destination(self, image_id):
        return Destination(
            instance="http://gallery.test", image_id=image_id, page_url=f"http://gallery.test/image/{image_id}"
        )

    def upload_outcome(self, create):
        image_id = self.found.get(create.upload_ref)
        if image_id is None:
            return WriteResult(state=WriteState.PENDING, error="not found yet")
        return WriteResult(
            state=WriteState.APPLIED, live_value=self.values[image_id], destination=self._destination(image_id)
        )

    def send_upload(self, create, data, *, fresh=False):
        if not fresh:
            return self.upload_outcome(create)
        self.posts.append(create.model_copy(deep=True))
        image_id = max(self.values) + 1
        self.values[image_id] = create.description
        self.found[create.upload_ref] = image_id
        if self.lose_answer:
            self.lose_answer = False
            return WriteResult(state=WriteState.PENDING, error="no answer")
        return self.upload_outcome(create)


class Routing:
    """Two configured galleries, like Galleries."""

    def __init__(self):
        self.chevereto, self.leafshutter = FakeGallery(), FakeLeafshutterGallery()
        self.chevereto_creates = False

    def creates(self, kind):
        return kind == "leafshutter" or self.chevereto_creates

    def configured(self):
        return [
            GalleryInfo(kind="chevereto", url="http://gallery.test"),
            GalleryInfo(kind="leafshutter", url=LEAFSHUTTER),
        ]

    def snapshot(self, kind=None, url=None):
        if kind == "leafshutter" or (url or "").startswith(LEAFSHUTTER):
            return self.leafshutter
        return self.chevereto


@pytest.fixture
def galleries(environment):
    service, _ = environment
    service.gallery = Routing()
    return service, service.gallery


def leafshutter():
    return TargetChoice(expected=CHEVERETO_KEY, gallery="leafshutter", instance=LEAFSHUTTER)


def chevereto():
    return TargetChoice(expected=LEAFSHUTTER_KEY, gallery="chevereto", instance="http://gallery.test")


def approve_all(service, batch):
    selected = [Selection(photo_id=p.id, revision=p.revision) for p in batch.photos]
    service.approve(batch.album.owner_id, batch.album.id, selected)
    return service.store.get(batch.album.owner_id, batch.album.id)


def test_gallery_import_records_its_source_and_targets_its_gallery(galleries):
    service, _ = galleries
    batch = analyzed(service)
    assert batch.target.key == CHEVERETO_KEY
    assert {p.source.kind for p in batch.photos} == {"chevereto"}
    assert {p.source.gallery_key for p in batch.photos} == {CHEVERETO_KEY}
    uploaded = analyzed(service, gallery=False)
    assert uploaded.target is None and uploaded.photos[0].source.kind == "upload"


def test_switching_galleries_keeps_each_placement_and_approvals_that_replace_nothing(galleries):
    service, _ = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    batch = approve_all(service, service.store.get(owner, batch_id))
    first = batch.photos[0]
    chevereto_destination = first.destination

    moved = service.set_target(owner, batch_id, leafshutter())
    photo = moved.photo(first.id)
    assert moved.target.key == LEAFSHUTTER_KEY
    # Not in Leafshutter yet: nothing to compare with, nothing replaced.
    assert photo.destination is None and photo.current_description is None
    assert photo.placements == [Placement(destination=chevereto_destination)]
    assert photo.approved and photo.revision > first.revision
    assert photo.source.gallery_key == CHEVERETO_KEY

    # Leafshutter now has the photo with someone's description.
    with service.store.transaction(owner) as db:
        batch = service.store.load(db, owner, batch_id, lock=True)
        batch.photo(first.id).placements.append(
            Placement(destination=leafshutter_destination("Img0000001"), current_description="Leafshutter text")
        )
        service.store.save(db, batch)
    back = service.set_target(owner, batch_id, chevereto())
    assert back.photo(first.id).destination == chevereto_destination
    assert back.photo(first.id).approved
    again = service.set_target(owner, batch_id, leafshutter())
    photo = again.photo(first.id)
    assert photo.destination == leafshutter_destination("Img0000001")
    assert photo.current_description == "Leafshutter text"
    # Approving the caption replaced nothing there; it must be reviewed again.
    assert not photo.approved and not photo.can_approve


def test_target_must_be_configured_and_current(galleries):
    service, _ = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    with pytest.raises(WorkflowError, match="configured"):
        service.set_target(
            owner, batch_id, TargetChoice(expected=CHEVERETO_KEY, gallery="leafshutter", instance="https://other.test")
        )
    with pytest.raises(Conflict):
        service.set_target(owner, batch_id, leafshutter().model_copy(update={"expected": None}))
    assert service.store.get(owner, batch_id).target.key == CHEVERETO_KEY


def test_publishing_goes_to_the_target_and_results_reach_their_own_placement(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    with service.store.transaction(owner) as db:
        batch = service.store.load(db, owner, batch_id, lock=True)
        for index, photo in enumerate(batch.photos):
            item = f"Img000000{index + 1}"
            routing.leafshutter.values[item] = None
            photo.placements.append(Placement(destination=leafshutter_destination(item)))
        service.store.save(db, batch)
    batch = approve_all(service, service.set_target(owner, batch_id, leafshutter()))
    selected = [Selection(photo_id=p.id, revision=p.revision) for p in batch.photos]
    results = service.apply(owner, batch_id, selected)
    assert [r.result.state for r in results] == [WriteState.APPLIED, WriteState.APPLIED]
    assert routing.chevereto.writes == [] and set(routing.leafshutter.values.values()) == {"Approved athlete caption"}
    # Back in Chevereto, the description there is still its own.
    back = service.set_target(owner, batch_id, chevereto())
    photo = back.photos[0]
    assert photo.current_description is None
    assert photo.placement(LEAFSHUTTER_KEY).current_description == "Approved athlete caption"
    # Restoring the Leafshutter write updates only that placement.
    revision = photo.revision
    assert service.restore(owner, batch_id, results[0].id).state == WriteState.APPLIED
    photo = service.store.get(owner, batch_id).photo(photo.id)
    assert photo.placement(LEAFSHUTTER_KEY).current_description is None
    assert photo.revision == revision and routing.chevereto.writes == []


def test_chevereto_cannot_receive_photos_it_does_not_have(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    service.set_target(owner, batch_id, leafshutter())
    batch = approve_all(service, service.set_target(owner, batch_id, chevereto()))
    with service.store.transaction(owner) as db:
        stored = service.store.load(db, owner, batch_id, lock=True)
        stored.photos[0].source = stored.photos[0].source.model_copy(update={"kind": "upload", "gallery_key": None})
        stored.photos[0].placements = [stored.photos[0].placement(CHEVERETO_KEY)]
        stored.photos[0].destination = None
        service.store.save(db, stored)
    photo = service.store.get(owner, batch_id).photos[0]
    assert [p["photo_id"] for p in service.preview(owner, batch_id)] == [batch.photos[1].id]
    with pytest.raises(Conflict, match="not in the publishing gallery"):
        service.apply(owner, batch_id, [Selection(photo_id=photo.id, revision=photo.revision)])
    assert routing.leafshutter.uploads == {}


def selections(service, batch_id):
    return [
        Selection(photo_id=item["photo_id"], revision=item["revision"])
        for item in service.preview(service.settings.owner_id, batch_id)
    ]


def test_every_photo_is_created_in_a_new_album_with_approved_captions_only(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    batch = service.store.get(owner, batch_id)
    service.approve(owner, batch_id, [Selection(photo_id=batch.photos[0].id, revision=batch.photos[0].revision)])
    service.set_target(owner, batch_id, leafshutter().model_copy(update={"album_title": "Stadtlauf 2026"}))
    preview = service.preview(owner, batch_id)
    assert [(item["kind"], item["description"]) for item in preview] == [
        ("create", "Approved athlete caption"),
        ("create", None),
    ]
    results = service.apply(owner, batch_id, selections(service, batch_id))
    assert [r.result.state for r in results] == [WriteState.APPLIED, WriteState.APPLIED]
    assert routing.leafshutter.albums == ["Stadtlauf 2026"]
    assert len(routing.leafshutter.created) == 2 and len({r.create.external_id for r in results}) == 2
    assert sorted(routing.leafshutter.values.values(), key=str) == ["Approved athlete caption", None]
    assert routing.chevereto.writes == []
    batch = service.store.get(owner, batch_id)
    assert batch.target.album_id == "NewAlbum01"
    first, second = batch.photos
    assert first.destination.key == LEAFSHUTTER_KEY and first.current_description == "Approved athlete caption"
    assert first.approved and first.source.kind == "chevereto"
    assert first.placement(CHEVERETO_KEY) is not None
    assert second.destination is not None and second.current_description is None
    # Approving later updates the created photo; nothing is uploaded again.
    service.approve(owner, batch_id, [Selection(photo_id=second.id, revision=second.revision)])
    again = service.apply(owner, batch_id, selections(service, batch_id))
    assert [r.kind for r in again] == ["update", "update"]
    assert [r.result.state for r in again] == [WriteState.UNCHANGED, WriteState.APPLIED]
    assert len(routing.leafshutter.created) == 2 and routing.leafshutter.albums == ["Stadtlauf 2026"]


def test_uploaded_photos_publish_by_creating_them(galleries):
    service, routing = galleries
    owner = service.settings.owner_id
    batch = approve_all(service, analyzed(service, gallery=False))
    batch = service.set_target(
        owner, batch.album.id, TargetChoice(gallery="leafshutter", instance=LEAFSHUTTER, album_url=LEAFSHUTTER + "/a/x")
    )
    assert (batch.target.album_id, batch.target.album_title) == ("Existing01", "Existing album")
    results = service.apply(owner, batch.album.id, selections(service, batch.album.id))
    assert [r.result.state for r in results] == [WriteState.APPLIED]
    assert results[0].create.album_id == "Existing01" and routing.leafshutter.albums == []
    assert service.store.get(owner, batch.album.id).photos[0].source.kind == "upload"


def test_interrupted_upload_resumes_and_checking_never_uploads(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    service.set_target(owner, batch_id, leafshutter())
    first = selections(service, batch_id)[:1]
    routing.leafshutter.interrupt_after = 10
    with pytest.raises(RuntimeError):
        service.apply(owner, batch_id, first)
    with service.store.transaction(owner) as db:
        [operation] = service.store.publications(db, owner, batch_id)
    assert operation.result.state == WriteState.PENDING and operation.create.upload_ref is not None
    checked = service.reconcile(owner, batch_id, operation.id)
    assert checked.result.state == WriteState.PENDING and routing.leafshutter.created == {}
    [address] = routing.leafshutter.uploads
    assert len(routing.leafshutter.uploads[address]) == 10
    results = service.apply(owner, batch_id, first)
    assert results[0].id == operation.id and results[0].result.state == WriteState.APPLIED
    assert list(routing.leafshutter.uploads) == [address] and len(routing.leafshutter.created) == 1
    assert service.reconcile(owner, batch_id, operation.id).result.state == WriteState.UNCHANGED


def test_expired_upload_starts_again_without_a_copy(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    service.set_target(owner, batch_id, leafshutter())
    routing.leafshutter.interrupt_after = 0
    with pytest.raises(RuntimeError):
        service.apply(owner, batch_id, selections(service, batch_id)[:1])
    routing.leafshutter.uploads.clear()
    results = service.apply(owner, batch_id, selections(service, batch_id)[:1])
    assert results[0].result.state == WriteState.APPLIED
    assert len(routing.leafshutter.uploads) == 1 and len(routing.leafshutter.created) == 1


def test_restoring_a_created_photo_moves_it_to_the_trash_while_unchanged(galleries):
    service, routing = galleries
    owner, batch_id = service.settings.owner_id, analyzed(service).album.id
    batch = approve_all(service, service.set_target(owner, batch_id, leafshutter()))
    created = service.apply(owner, batch_id, selections(service, batch_id))
    first, second = (r.result.destination for r in created)
    routing.leafshutter.values[second.image_id] = "Edited in Leafshutter"
    assert service.restore(owner, batch_id, created[1].id).state == WriteState.CONFLICT
    assert service.restore(owner, batch_id, created[0].id).state == WriteState.APPLIED
    assert routing.leafshutter.trashed == [first.image_id]
    batch = service.store.get(owner, batch_id)
    photo = batch.photo(created[0].photo_id)
    assert photo.destination is None and photo.approved
    assert batch.photo(created[1].photo_id).destination == second
    assert service.restore(owner, batch_id, created[0].id).state == WriteState.UNCHANGED
    assert routing.leafshutter.trashed == [first.image_id]


def test_older_documents_load_with_source_and_target_from_their_destination():
    destination = {"instance": "http://gallery.test", "image_id": 3, "page_url": "http://gallery.test/image/3"}
    photo = {
        "display_name": "a.jpg",
        "blob_key": "k",
        "content_hash": "sha256:" + "a" * 64,
        "size": 1,
        "mime_type": "image/jpeg",
        "destination": destination,
        "current_description": "Old",
    }
    uploaded = {key: value for key, value in photo.items() if key not in ("destination", "current_description")}
    batch = Batch.model_validate(
        {
            "album": {"owner_id": "00000000-0000-0000-0000-000000000001", "name": "Old", "sport": "athletics"},
            "roster": {"athletes": []},
            "photos": [uploaded, photo],
        }
    )
    assert batch.target.key == CHEVERETO_KEY
    assert batch.photos[0].source.kind == "upload"
    assert (batch.photos[1].source.kind, batch.photos[1].source.gallery_key) == ("chevereto", CHEVERETO_KEY)
    assert batch.photos[1].placements == []
    assert Batch.model_validate(batch.model_dump(mode="json")) == batch
    old_publication = Publication.model_validate(
        {
            "owner_id": "00000000-0000-0000-0000-000000000001",
            "batch_id": "00000000-0000-0000-0000-000000000002",
            "photo_id": "00000000-0000-0000-0000-000000000003",
            "revision": 1,
            "change": {"destination": destination, "expected": None, "replacement": "x"},
        }
    )
    assert old_publication.change.destination.gallery == "chevereto"


def test_record_description_refuses_unknown_galleries():
    photo = Photo(display_name="a", blob_key="k", content_hash="h", size=1, mime_type="image/jpeg")
    with pytest.raises(WorkflowError):
        photo.record_description(leafshutter_destination("Img0000001"), "x")


def test_chevereto_with_an_api_key_receives_missing_photos_in_an_existing_album(galleries):
    service, routing = galleries
    routing.chevereto, routing.chevereto_creates = FakeCheveretoCreator(), True
    owner = service.settings.owner_id
    imported = analyzed(service)
    # A Chevereto import's own album receives its missing photos.
    assert imported.target.album_url is not None and imported.target.album_id is None
    batch_id = analyzed(service, gallery=False).album.id
    target = TargetChoice(gallery="chevereto", instance="http://gallery.test")
    service.set_target(owner, batch_id, target)
    assert {item["kind"] for item in service.preview(owner, batch_id)} == {"create"}
    with pytest.raises(Conflict, match="existing Chevereto album"):
        service.apply(owner, batch_id, selections(service, batch_id))
    chosen = target.model_copy(update={"expected": CHEVERETO_KEY, "album_url": "http://gallery.test/album/club"})
    assert service.set_target(owner, batch_id, chosen).target.album_id == "7"

    routing.chevereto.lose_answer = True
    first = service.apply(owner, batch_id, selections(service, batch_id))
    assert [r.result.state for r in first] == [WriteState.PENDING]
    # The retry reuses the saved marker: it finds the photo instead of posting again.
    retried = service.apply(owner, batch_id, selections(service, batch_id))
    assert retried[0].id == first[0].id and retried[0].result.state is WriteState.APPLIED
    assert len(routing.chevereto.posts) == 1 and routing.chevereto.posts[0].album_id == "7"
    batch = service.store.get(owner, batch_id)
    assert all(p.destination is not None and p.destination.gallery == "chevereto" for p in batch.photos)
    with pytest.raises(WorkflowError, match="no trash"):
        service.restore(owner, batch_id, first[0].id)
