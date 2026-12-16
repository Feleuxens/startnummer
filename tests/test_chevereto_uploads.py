"""Chevereto uploads against a synthetic database and API v1, modelled on 4.5.9."""

import re
from datetime import timedelta

import httpx
import pytest
from argon2 import PasswordHasher

from startnummer.adapters import chevereto as module
from startnummer.adapters.chevereto import Chevereto
from startnummer.core.batch import PhotoCreate, PublishTarget, WorkflowError, WriteState, now

URL = "http://gallery.test"
VARIABLES = {"crypt_salt": "synthetic-site-salt", "chevereto_version_installed": "4.5.9", "id_padding": "0"}


class Database:
    """Answers the adapter's queries like Chevereto's tables would."""

    def __init__(self):
        self.albums = {7: {"album_id": 7, "album_name": "Club night", "album_user_id": 3}}
        self.albums[8] = {"album_id": 8, "album_name": "Someone else's", "album_user_id": 4}
        self.images = {41: {"image_id": 41, "user": 3, "album": 7, "filename": "old.jpg", "description": None}}
        self.keys = {}
        self.queries = []

    def connect(self):
        return Connection(self)


class Connection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return Cursor(self.db)


class Cursor:
    def __init__(self, db):
        self.db, self.rows = db, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.db.queries.append(sql)
        images = self.db.images.values()
        if "FROM chv_variables" in sql:
            self.rows = [{"variable_name": k, "variable_value": v} for k, v in VARIABLES.items()]
        elif "FROM chv_api_keys" in sql:
            key = self.db.keys.get(params[0])
            self.rows = [{"api_key_user_id": key[0], "api_key_hash": key[1]}] if key else []
        elif "FROM chv_albums" in sql:
            self.rows = [self.db.albums[params[0]]] if params[0] in self.db.albums else []
        elif "MAX(image_id)" in sql:
            self.rows = [{"newest": max(self.db.images, default=0)}]
        elif "WHERE image_id=%s AND image_id>%s" in sql:
            image_id, after, user, album = params
            self.rows = [
                {"image_id": i["image_id"], "image_description": i["description"]}
                for i in images
                if i["image_id"] == image_id and image_id > after and (i["user"], i["album"]) == (user, album)
            ]
        elif "image_original_filename" in sql:
            after, user, album, filename = params
            self.rows = [
                {"image_id": i["image_id"], "image_description": i["description"]}
                for i in sorted(images, key=lambda i: i["image_id"])
                if i["image_id"] > after and (i["user"], i["album"], i["filename"]) == (user, album, filename)
            ]
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class Upload:
    """API v1 upload: one key, one user; foreign albums are ignored like Chevereto does."""

    def __init__(self, db, key):
        self.db, self.key = db, key
        self.posts = []
        self.lose_answer = False
        self.embedded_description = None

    def __call__(self, request):
        assert request.url.path == "/api/1/upload" and request.method == "POST"
        body = request.content.decode("latin-1")
        fields = dict(re.findall(r'name="(\w+)"\r\n\r\n(.*?)\r\n--', body, re.S))
        filename = re.search(r'name="source"; filename="([^"]*)"', body)[1]
        self.posts.append({**fields, "filename": filename})
        if request.headers.get("x-api-key") != self.key:
            return httpx.Response(400, json={"status_code": 400, "error": {"message": "Invalid API key.", "code": 100}})
        album = gallery().decode(fields["album_id"], VARIABLES) if "album_id" in fields else None
        if album is not None and self.db.albums[album]["album_user_id"] != 3:
            album = None
        image_id = max(self.db.images) + 1
        self.db.images[image_id] = {
            "image_id": image_id,
            "user": 3,
            "album": album,
            "filename": filename,
            "description": fields.get("description", self.embedded_description),
        }
        if self.lose_answer:
            raise httpx.ReadTimeout("lost")
        encoded = gallery().encode(image_id, VARIABLES)
        return httpx.Response(200, json={"status_code": 200, "image": {"id_encoded": encoded}})


def gallery(db=None, key=None, transport=None):
    adapter = Chevereto(URL, "mysql://test:secret@db.test/gallery", api_key=key, transport=transport)
    if db is not None:
        adapter.connect = db.connect
    return adapter


def api_key(db, key_id=1, user_id=3):
    key = f"chv_{gallery().encode(key_id, VARIABLES)}_{'r' * 64}_{'a' * 64}"
    db.keys[key_id] = (user_id, PasswordHasher().hash(key))
    return key


def uploading():
    db = Database()
    key = api_key(db)
    server = Upload(db, key)
    return gallery(db, key, httpx.MockTransport(server)), db, server


def creation(description="Taylor Visitor | Synthetic Meet", filename="IMG_9.jpg"):
    return PhotoCreate(
        target=PublishTarget(gallery="chevereto", instance=URL, album_id="7"),
        album_id="7",
        filename=filename,
        mime_type="image/jpeg",
        blob_key="key",
        description=description,
        external_id="startnummer:op-1",
    )


def test_the_api_key_is_checked_against_its_stored_hash_without_uploading():
    adapter, db, server = uploading()
    assert adapter.probe_key() == 3
    db.keys[1] = (3, PasswordHasher().hash("chv_replaced"))
    with pytest.raises(WorkflowError, match="doesn't know this API key"):
        adapter.probe_key()
    with pytest.raises(WorkflowError, match="unknown format"):
        gallery(db, "chv_not-a-key").probe_key()
    with pytest.raises(WorkflowError, match="Add a Chevereto API key"):
        gallery(db).probe_key()
    assert server.posts == []


def test_new_photos_go_only_to_albums_the_key_user_owns():
    adapter, db, _ = uploading()
    encoded = adapter.encode(7, VARIABLES)
    assert adapter.resolve_album(f"{URL}/album/club-night.{encoded}") == ("7", f"{URL}/album/{encoded}", "Club night")
    foreign = adapter.encode(8, VARIABLES)
    with pytest.raises(WorkflowError, match="must own this album"):
        adapter.resolve_album(f"{URL}/album/{foreign}")
    with pytest.raises(WorkflowError, match="must own this album"):
        adapter.begin_upload(creation().model_copy(update={"album_id": "8"}), 6)
    with pytest.raises(WorkflowError, match="can't be created"):
        adapter.create_album("New")


def test_upload_creates_the_photo_with_its_description_in_the_album():
    adapter, db, server = uploading()
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    assert create.upload_ref.startswith("41@")
    result = adapter.send_upload(create, b"photo!", fresh=True)
    assert result.state is WriteState.APPLIED and result.live_value == create.description
    assert result.destination.image_id == 42 and result.destination.gallery == "chevereto"
    assert result.destination.page_url == f"{URL}/image/{adapter.encode(42, VARIABLES)}"
    assert server.posts == [
        {
            "format": "json",
            "album_id": adapter.encode(7, VARIABLES),
            "description": create.description,
            "filename": "IMG_9.jpg",
        }
    ]
    assert db.images[42]["album"] == 7


def test_a_retry_finds_an_upload_whose_answer_was_lost_and_never_posts_twice():
    adapter, db, server = uploading()
    server.lose_answer = True
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    assert adapter.send_upload(create, b"photo!", fresh=True).state is WriteState.PENDING
    # Checking and retrying both find the photo; neither uploads.
    assert adapter.upload_outcome(create).destination.image_id == 42
    assert adapter.send_upload(create, b"photo!").state is WriteState.APPLIED
    assert len(server.posts) == 1


def test_an_attempt_that_never_arrived_allows_a_new_one_only_after_it_settles(monkeypatch):
    adapter, db, server = uploading()
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    waiting = adapter.send_upload(create, b"photo!")
    assert waiting.state is WriteState.PENDING and "few minutes" in waiting.error
    assert create.upload_ref is not None and server.posts == []
    later = now() + module.UPLOAD_SETTLE + timedelta(seconds=1)
    monkeypatch.setattr(module, "now", lambda: later)
    expired = adapter.upload_outcome(create)
    assert expired.state is WriteState.PENDING and "apply again" in expired.error
    assert create.upload_ref is None and server.posts == []


def test_a_refused_upload_starts_over_and_names_the_reason():
    adapter, db, server = uploading()
    adapter.api_key = api_key(db, key_id=2)
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    result = adapter.send_upload(create, b"photo!", fresh=True)
    assert result.state is WriteState.FAILURE and "refused the API key" in result.error
    assert create.upload_ref is None and 42 not in db.images


def test_a_photo_without_a_caption_keeps_what_chevereto_gave_it():
    adapter, db, server = uploading()
    server.embedded_description = "OLYMPUS DIGITAL CAMERA"
    create = creation(description=None, filename="dir/IMG_1.jpg")
    create.upload_ref = adapter.begin_upload(create, 6)
    result = adapter.send_upload(create, b"photo!", fresh=True)
    assert result.state is WriteState.APPLIED and result.live_value == "OLYMPUS DIGITAL CAMERA"
    assert "description" not in server.posts[0] and server.posts[0]["filename"] == "IMG_1.jpg"


def test_an_upload_outside_the_album_is_a_failure():
    adapter, db, server = uploading()
    create = creation()
    create.upload_ref = adapter.begin_upload(create, 6)
    db.albums[7]["album_user_id"] = 4  # The album changed hands after the check.
    result = adapter.send_upload(create, b"photo!", fresh=True)
    assert result.state is WriteState.FAILURE and "isn't in the album" in result.error


def test_chevereto_has_no_trash():
    adapter, db, _ = uploading()
    result = adapter.trash(None, None)
    assert result.state is WriteState.FAILURE and "no trash" in result.error
