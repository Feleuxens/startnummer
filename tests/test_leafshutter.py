"""Leafshutter adapter against a synthetic API: imports and conditional writes."""

import base64
import json
import re

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from startnummer.adapters.leafshutter import Leafshutter
from startnummer.app.contracts import LeafshutterConnection
from startnummer.app.integrations import Galleries, LeafshutterIntegrations
from startnummer.core.batch import DescriptionWrite, Destination, WorkflowError
from tests.test_workflow import environment as environment

URL = "https://photos.example.test"
TOKEN = "lsh_synthetic-token"
ALBUM = "Alb0000001"


class FakeLeafshutter:
    """Answers like Leafshutter for one album; scopes decide what a token may do."""

    def __init__(self, scopes=("albums:read", "albums:write", "media:originals", "media:upload")):
        self.scopes = set(scopes)
        self.manages = True
        self.requests = []
        self.items = {
            "Img0000001": {"kind": "image", "processed": True, "filename": "IMG_1.jpg", "description": ""},
            "Img0000002": {"kind": "image", "processed": True, "filename": "IMG_2.jpg", "description": "Old"},
            "Vid0000001": {"kind": "video", "processed": True, "filename": "MOV_1.mov", "description": ""},
            "Img0000003": {"kind": "image", "processed": False, "filename": "IMG_3.jpg", "description": ""},
        }

    def scope(self, request):
        path, method = request.url.path, request.method
        if path.endswith("/original"):
            return "media:originals"
        if path.startswith("/api/v1/uploads"):
            return "media:upload"
        if method == "PATCH":
            return "albums:write"
        return "albums:read"

    def __call__(self, request):
        self.requests.append(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized", "message": "no"})
        if self.scope(request) not in self.scopes:
            return httpx.Response(403, json={"error": "insufficient_scope", "message": "no"})
        path, params = request.url.path, request.url.params
        if path == "/api/v1/admin/albums" or path == "/api/v1/uploads/defaults":
            return httpx.Response(200, json=[] if "albums" in path else {})
        if path == "/api/v1/resolve":
            if params["slug"] != "stadtlauf-2026":
                return httpx.Response(404, json={"error": "not_found", "message": "no"})
            return httpx.Response(200, json={"album": ALBUM, "slug": "stadtlauf-2026", "redirect": False})
        if path == f"/api/v1/albums/{ALBUM}":
            return httpx.Response(200, json={"id": ALBUM, "title": "Stadtlauf 2026", "can_manage_media": self.manages})
        if path == f"/api/v1/albums/{ALBUM}/media":
            offset, limit = int(params["offset"]), int(params["limit"])
            entries = [{"id": key, "title": "", **value} for key, value in self.items.items()]
            return (
                httpx.Response(200, json=entries[offset : offset + 2], headers={"x-total-count": str(len(entries))})
                if limit
                else httpx.Response(422)
            )
        if re.fullmatch(r"/api/v1/albums/\w+/media/\w+", path):
            item = self.items.get(path.rsplit("/", 1)[1])
            if item is None:
                return httpx.Response(404, json={"error": "not_found", "message": "no"})
            return httpx.Response(200, json={"description": item["description"]})
        if path.startswith("/api/v1/media/") and request.method == "PATCH":
            item_id = path.rsplit("/", 1)[1]
            item = self.items.get(item_id)
            if item is None:
                return httpx.Response(404, json={"error": "not_found", "message": "no"})
            body = json.loads(request.content)
            expected = body.get("expected_description")
            if expected is not None and expected != item["description"]:
                current = {"id": item_id, "title": "", "description": item["description"]}
                return httpx.Response(409, json={"error": "text_changed", "message": "no", "current": current})
            item["description"] = body.get("description", item["description"])
            return httpx.Response(200, json={"id": item_id, "title": "", "description": item["description"]})
        if path.endswith("/original"):
            return httpx.Response(404, json={"error": "not_found", "message": "no"})
        return httpx.Response(500)


def gallery(server=None):
    server = server or FakeLeafshutter()
    return Leafshutter(URL, TOKEN, transport=httpx.MockTransport(server)), server


def destination(item="Img0000002"):
    return Destination(
        gallery="leafshutter",
        instance=URL,
        image_id=item,
        album_id=ALBUM,
        page_url=f"{URL}/a/stadtlauf-2026/{item}",
    )


@pytest.mark.parametrize(
    "url",
    [
        f"{URL}/a/stadtlauf-2026",
        f"{URL}/a/stadtlauf-2026/",
        f"{URL}/a/stadtlauf-2026~SecretSecretSecret0001",
        f"{URL}/a/stadtlauf-2026/Img0000001",
    ],
)
def test_album_import_lists_processed_photos_with_originals_and_descriptions(url):
    adapter, server = gallery()
    name, photos = adapter.album(url)
    assert name == "Stadtlauf 2026"
    assert [photo.name for photo in photos] == ["IMG_1.jpg", "IMG_2.jpg"]
    assert [photo.description for photo in photos] == [None, "Old"]
    assert photos[0].source_url == f"{URL}/api/v1/media/Img0000001/original"
    assert photos[0].destination == destination("Img0000001")
    # Every page was read, two items at a time.
    offsets = [r.url.params["offset"] for r in server.requests if r.url.path.endswith("/media")]
    assert offsets == ["0", "2"]
    secrets = [r.url.params.get("secret") for r in server.requests if r.url.path == "/api/v1/resolve"]
    assert secrets == (["SecretSecretSecret0001"] if "~" in url else [None])


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.test/a/stadtlauf-2026",
        f"{URL}/album/stadtlauf-2026",
        f"{URL}/a/",
        f"{URL}/a/stadtlauf-2026?x=1",
        "https://user:pass@photos.example.test/a/stadtlauf-2026",
    ],
)
def test_album_import_rejects_other_urls_before_sending_the_token(url):
    adapter, server = gallery()
    with pytest.raises(WorkflowError):
        adapter.album(url)
    assert server.requests == []


def test_token_goes_only_to_the_configured_gallery():
    adapter, _ = gallery()
    assert adapter.request_headers(f"{URL}/api/v1/media/Img0000001/original") == {"Authorization": f"Bearer {TOKEN}"}
    assert adapter.request_headers("https://photos.example.test.evil/x") == {}
    assert adapter.request_headers("http://photos.example.test/x") == {}


def test_write_changes_only_the_expected_description():
    adapter, server = gallery()
    change = DescriptionWrite(destination=destination(), expected="Old", replacement="Runner 112")
    assert adapter.write(change).state == "applied"
    assert server.items["Img0000002"]["description"] == "Runner 112"
    # A retry after a lost answer finds its own value.
    retry = adapter.write(change)
    assert (retry.state, retry.live_value) == ("unchanged", "Runner 112")
    # A change made in between is never overwritten.
    server.items["Img0000002"]["description"] = "Edited in Leafshutter"
    conflict = adapter.write(DescriptionWrite(destination=destination(), expected="Runner 112", replacement="New"))
    assert (conflict.state, conflict.live_value) == ("conflict", "Edited in Leafshutter")
    assert server.items["Img0000002"]["description"] == "Edited in Leafshutter"


def test_empty_descriptions_are_none_in_startnummer():
    adapter, server = gallery()
    change = DescriptionWrite(destination=destination("Img0000001"), expected=None, replacement="Runner 7")
    assert adapter.inspect(change).live_value is None
    assert adapter.write(change).state == "applied"
    patch = json.loads(server.requests[-1].content)
    assert patch == {"description": "Runner 7", "expected_description": ""}
    restore = DescriptionWrite(destination=destination("Img0000001"), expected="Runner 7", replacement=None)
    assert adapter.write(restore).state == "applied"
    assert server.items["Img0000001"]["description"] == ""


def test_inspect_reports_unchanged_conflict_and_missing_photos():
    adapter, server = gallery()
    assert adapter.inspect(DescriptionWrite(destination=destination(), expected=None, replacement="Old")).state == (
        "unchanged"
    )
    assert adapter.inspect(DescriptionWrite(destination=destination(), expected=None, replacement="New")).state == (
        "conflict"
    )
    missing = adapter.inspect(DescriptionWrite(destination=destination("Gone000001"), expected=None, replacement="x"))
    assert missing.state == "failure"
    assert all(r.method == "GET" for r in server.requests)


def test_other_galleries_are_refused_without_a_request():
    adapter, server = gallery()
    chevereto = Destination(instance=URL, image_id=5, page_url=URL + "/image/5")
    other = destination().model_copy(update={"instance": "https://other.example.test"})
    for target in (chevereto, other):
        change = DescriptionWrite(destination=target, expected=None, replacement="x")
        assert adapter.write(change).state == "failure"
        assert adapter.inspect(change).state == "failure"
    assert server.requests == []


def test_probe_reports_scopes_and_writes_nothing():
    adapter, server = gallery()
    assert adapter.probe() == {
        "scopes": {"albums:read": True, "albums:write": True, "media:originals": True, "media:upload": True}
    }
    assert all(item["description"] in ("", "Old") for item in server.items.values())
    without_upload, _ = gallery(FakeLeafshutter(scopes=("albums:read", "albums:write", "media:originals")))
    assert without_upload.probe()["scopes"]["media:upload"] is False
    without_originals, _ = gallery(FakeLeafshutter(scopes=("albums:read", "albums:write")))
    with pytest.raises(WorkflowError, match="media:originals"):
        without_originals.probe()
    wrong_token = Leafshutter(URL, "lsh_wrong", transport=httpx.MockTransport(FakeLeafshutter()))
    with pytest.raises(WorkflowError, match="refused"):
        wrong_token.probe()


def test_destinations_keep_gallery_ids_apart():
    assert Destination.model_validate({"instance": URL, "image_id": 5, "page_url": "x"}).gallery == "chevereto"
    with pytest.raises(ValidationError):
        Destination(instance=URL, image_id="Img0000001", page_url="x")
    with pytest.raises(ValidationError):
        Destination(gallery="leafshutter", instance=URL, image_id=5, album_id=ALBUM, page_url="x")
    with pytest.raises(ValidationError):
        Destination(gallery="leafshutter", instance=URL, image_id="Img0000001", page_url="x")


def test_connection_requires_a_leafshutter_token():
    with pytest.raises(ValidationError):
        LeafshutterConnection(url=URL, token="not-a-token")
    assert LeafshutterConnection(url=URL + "/", token=TOKEN).url == URL


class Settings:
    def __init__(self, **values):
        self.owner_id = values.get("owner_id")
        self.integration_key = values.get("integration_key")
        self.leafshutter_url = values.get("leafshutter_url")
        self.leafshutter_token = values.get("leafshutter_token")


class FakeChevereto:
    def __init__(self, url):
        self.url = url

    def public_url(self):
        return self.url

    def creates(self):
        return False

    def snapshot(self):
        return "chevereto-adapter"


def test_galleries_route_album_urls_and_destinations(monkeypatch):
    leafshutter = LeafshutterIntegrations(None, Settings(leafshutter_url=URL, leafshutter_token=TOKEN))
    monkeypatch.setattr(leafshutter, "configured_url", lambda: URL)
    monkeypatch.setattr(leafshutter, "snapshot", lambda: gallery()[0])
    galleries = Galleries(FakeChevereto("https://gallery.example.test"), leafshutter)
    assert [g.kind for g in galleries.configured()] == ["chevereto", "leafshutter"]
    assert galleries.snapshot(url="https://gallery.example.test/album/abc") == "chevereto-adapter"
    assert isinstance(galleries.snapshot(url=f"{URL}/a/stadtlauf-2026"), Leafshutter)
    assert isinstance(galleries.snapshot(kind="leafshutter"), Leafshutter)
    with pytest.raises(WorkflowError):
        galleries.snapshot(url="https://unknown.example.test/a/x")


def test_environment_connection_is_complete_or_an_error():
    partial = LeafshutterIntegrations(None, Settings(leafshutter_url=URL, integration_key=Fernet.generate_key()))
    assert partial.environment_managed
    with pytest.raises(WorkflowError, match="STARTNUMMER_LEAFSHUTTER_TOKEN"):
        partial._environment()


def test_stored_connection_imports_albums_without_echoing_the_token(environment):
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from startnummer.adapters.db.schema import LeafshutterIntegrationRow
    from startnummer.app.api import create_app
    from tests.test_workflow import HTML

    service, _ = environment
    key = Fernet.generate_key().decode()
    settings = replace(service.settings, chevereto_url=None, chevereto_dsn=None, integration_key=key)
    server = FakeLeafshutter()

    def factory(url, token):
        return Leafshutter(url, token, transport=httpx.MockTransport(server))

    app = create_app(
        settings,
        store=service.store,
        blobs=service.blobs,
        sessions=service.sessions,
        fetch=service.fetch,
        leafshutter_factory=factory,
    )
    headers = {"X-Requested-With": "Startnummer"}
    with TestClient(app) as client:
        client.post("/api/session", json={"username": "photographer", "password": "test-password"}, headers=headers)
        tested = client.post(
            "/api/admin/integrations/leafshutter/test", json={"url": URL, "token": TOKEN}, headers=headers
        )
        assert tested.status_code == 200 and tested.json()["scopes"]["media:upload"] is True
        saved = client.put("/api/admin/integrations/leafshutter", json={"url": URL, "token": TOKEN}, headers=headers)
        assert saved.status_code == 200 and TOKEN not in saved.text
        assert saved.json()["configured"] and saved.json()["token_set"] and saved.json()["revision"] == 1
        # A blank token keeps the saved one.
        kept = client.put("/api/admin/integrations/leafshutter", json={"url": URL, "revision": 1}, headers=headers)
        assert kept.status_code == 200 and kept.json()["revision"] == 2
        with service.store.transaction() as session:
            stored = session.get(LeafshutterIntegrationRow, service.settings.owner_id).credentials
        assert TOKEN not in stored
        assert json.loads(Fernet(key.encode()).decrypt(stored.encode()))["token"] == TOKEN
        session_info = client.get("/api/session").json()
        assert session_info["galleries"] == [{"kind": "leafshutter", "url": URL, "creates": True}]
        imported = client.post(
            "/api/batches",
            data={"gallery_url": f"{URL}/a/stadtlauf-2026"},
            files={"roster_file": ("roster.html", HTML, "text/html")},
            headers=headers,
        )
        assert imported.status_code == 200, imported.text
        destinations = [photo["destination"] for photo in imported.json()["photos"]]
        assert {d["gallery"] for d in destinations} == {"leafshutter"}
        assert sorted(d["image_id"] for d in destinations) == ["Img0000001", "Img0000002"]
        assert all(r.method == "GET" for r in server.requests if r.url.path.startswith("/api/v1/albums"))


class UploadingLeafshutter(FakeLeafshutter):
    """Adds tus uploads, albums and the trash to the synthetic API."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.uploads = {}  # id -> {"metadata", "length", "data", "result"}
        self.external = {}
        self.trashed = []
        self.drop_final_answer = False
        self.reject_header_size = None

    def __call__(self, request):
        path = request.url.path
        if path == "/upload/" and request.method == "POST":
            if request.headers.get("authorization") != f"Bearer {TOKEN}" or "media:upload" not in self.scopes:
                return httpx.Response(403)
            header = request.headers["upload-metadata"]
            if self.reject_header_size is not None and len(header) > self.reject_header_size:
                return httpx.Response(431)
            metadata = {
                key: base64.b64decode(value).decode() for key, value in (pair.split(" ") for pair in header.split(","))
            }
            upload_id = f"up{len(self.uploads)}"
            self.uploads[upload_id] = {
                "metadata": metadata,
                "length": int(request.headers["upload-length"]),
                "data": b"",
            }
            return httpx.Response(201, headers={"location": f"/upload/{upload_id}"})
        if path.startswith("/upload/"):
            upload = self.uploads.get(path.rsplit("/", 1)[1])
            if upload is None:
                return httpx.Response(404)
            if request.method == "HEAD":
                return httpx.Response(200, headers={"upload-offset": str(len(upload["data"]))})
            if int(request.headers["upload-offset"]) != len(upload["data"]):
                return httpx.Response(409)
            upload["data"] += request.content
            headers = {"upload-offset": str(len(upload["data"]))}
            if len(upload["data"]) < upload["length"]:
                return httpx.Response(204, headers=headers)
            upload["result"] = self.finish(upload["metadata"])
            if self.drop_final_answer:
                return httpx.Response(204, headers=headers)
            return httpx.Response(200, json=upload["result"], headers=headers)
        if path.startswith("/api/v1/uploads/") and path != "/api/v1/uploads/defaults":
            upload = self.uploads.get(path.rsplit("/", 1)[1])
            if upload is None or "result" not in upload:
                return httpx.Response(404, json={"error": "not_found", "message": "no"})
            return httpx.Response(200, json=upload["result"])
        if path == "/api/v1/albums" and request.method == "POST":
            return httpx.Response(201, json={"id": "NewAlbum01", "slug": "stadtlauf-2026", "title": "x"})
        if path.startswith("/api/v1/media/") and request.method == "DELETE":
            item = path.rsplit("/", 1)[1]
            self.trashed.append(item)
            return httpx.Response(204)
        return super().__call__(request)

    def finish(self, metadata):
        known = self.external.get(metadata["externalId"])
        if known:
            return {
                "status": "duplicate",
                "code": "duplicate_external_id",
                "item": known,
                "link": f"/a/stadtlauf-2026/{known}",
                "message": "x",
            }
        if metadata["filename"] == "same-bytes.jpg":
            return {
                "status": "duplicate",
                "code": "duplicate_file",
                "item": "Img0000002",
                "link": "/a/stadtlauf-2026/Img0000002",
                "message": "x",
            }
        item = f"New{len(self.external):07d}"
        self.external[metadata["externalId"]] = item
        self.items[item] = {
            "kind": "image",
            "processed": False,
            "filename": metadata["filename"],
            "description": metadata.get("description", ""),
        }
        return {"status": "accepted", "item": item, "link": f"/a/stadtlauf-2026/{item}"}


def creation(description="Runner 112", filename="IMG_9.jpg", external_id="startnummer:op-1"):
    from startnummer.core.batch import PhotoCreate, PublishTarget

    return PhotoCreate(
        target=PublishTarget(gallery="leafshutter", instance=URL, album_id=ALBUM),
        album_id=ALBUM,
        filename=filename,
        mime_type="image/jpeg",
        blob_key="key",
        description=description,
        external_id=external_id,
    )


def uploading(**kwargs):
    server = UploadingLeafshutter(**kwargs)
    return Leafshutter(URL, TOKEN, transport=httpx.MockTransport(server)), server


def test_upload_creates_a_photo_with_its_description_and_metadata():
    from datetime import UTC, datetime

    adapter, server = uploading()
    create = creation().model_copy(update={"date_modified": datetime(2026, 5, 17, 12, tzinfo=UTC)})
    create.upload_ref = adapter.begin_upload(create, 6)
    assert create.upload_ref == f"{URL}/upload/up0"
    metadata = server.uploads["up0"]["metadata"]
    assert metadata == {
        "album": ALBUM,
        "filename": "IMG_9.jpg",
        "filetype": "image/jpeg",
        "externalId": "startnummer:op-1",
        "description": "Runner 112",
        "lastModified": "1779019200000",
    }
    result = adapter.send_upload(create, b"photo!")
    assert result.state == "applied" and result.live_value == "Runner 112"
    assert result.destination.image_id == "New0000000" and result.destination.album_id == ALBUM
    assert result.destination.page_url == f"{URL}/a/stadtlauf-2026/New0000000"
    # Sending again finds the finished upload; nothing new is made.
    assert adapter.send_upload(create, b"photo!").destination == result.destination
    assert len(server.external) == 1


def test_upload_resumes_from_the_gallery_offset_and_survives_a_lost_answer():
    adapter, server = uploading()
    server.drop_final_answer = True
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    server.uploads["up0"]["data"] = b"pho"  # an earlier attempt sent half
    result = adapter.send_upload(create, b"photo!")
    assert server.uploads["up0"]["data"] == b"photo!"
    assert result.state == "applied" and result.destination.image_id == "New0000000"
    checked = adapter.upload_outcome(create)
    assert checked.state == "applied" and checked.destination == result.destination


def test_upload_outcome_only_asks():
    adapter, server = uploading()
    create = creation()
    assert adapter.upload_outcome(create).state == "pending"
    create.upload_ref = adapter.begin_upload(create, 6)
    assert adapter.upload_outcome(create).state == "pending"
    assert server.uploads["up0"]["data"] == b"" and server.external == {}


def test_expired_upload_is_reported_for_a_new_start():
    from startnummer.adapters.leafshutter import UploadExpired

    adapter, _ = uploading()
    create = creation().model_copy(update={"upload_ref": f"{URL}/upload/gone"})
    with pytest.raises(UploadExpired):
        adapter.send_upload(create, b"photo!")


def test_long_descriptions_are_set_after_the_upload():
    adapter, server = uploading()
    long_caption = "Runner " * 400
    create = creation(description=long_caption)
    create.upload_ref = adapter.begin_upload(create, 6)
    assert "description" not in server.uploads["up0"]["metadata"]
    result = adapter.send_upload(create, b"photo!")
    assert result.state == "applied" and server.items["New0000000"]["description"] == long_caption


def test_a_photo_with_the_same_bytes_is_adopted_and_compared():
    adapter, server = uploading()
    create = creation(filename="same-bytes.jpg")
    create.upload_ref = adapter.begin_upload(create, 6)
    result = adapter.send_upload(create, b"photo!")
    assert (result.state, result.live_value) == ("conflict", "Old")
    assert result.destination.image_id == "Img0000002" and server.items["Img0000002"]["description"] == "Old"


def test_uploads_need_the_upload_scope_and_a_gallery_address():
    adapter, _ = uploading(scopes=("albums:read", "albums:write", "media:originals"))
    with pytest.raises(WorkflowError, match="media:upload"):
        adapter.begin_upload(creation(), 6)
    adapter, server = uploading()
    server.reject_header_size = 10
    with pytest.raises(WorkflowError, match="header size"):
        adapter.begin_upload(creation(), 6)
    foreign = creation().model_copy(update={"upload_ref": "https://evil.example.test/upload/x"})
    assert adapter.send_upload(foreign, b"photo!").state == "failure"
    assert all(r.url.host == "photos.example.test" for r in server.requests)


def test_new_album_and_trash():
    adapter, server = uploading()
    assert adapter.create_album("Stadtlauf 2026") == ("NewAlbum01", f"{URL}/a/stadtlauf-2026")
    changed = adapter.trash(destination(), "Something else")
    assert changed.state == "conflict" and server.trashed == []
    assert adapter.trash(destination(), "Old").state == "applied"
    assert server.trashed == ["Img0000002"]


def test_an_existing_album_needs_the_right_to_add_photos():
    adapter, server = uploading()
    assert adapter.resolve_album(f"{URL}/a/stadtlauf-2026/") == (ALBUM, f"{URL}/a/stadtlauf-2026", "Stadtlauf 2026")
    server.manages = False
    with pytest.raises(WorkflowError, match="may not add photos"):
        adapter.resolve_album(f"{URL}/a/stadtlauf-2026")
    with pytest.raises(WorkflowError, match="not found"):
        adapter.resolve_album(f"{URL}/a/elsewhere")
