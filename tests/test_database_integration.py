"""Opt-in isolated SQL integration checks; never target a live gallery database."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from startnummer.adapters.db.schema import Base
from startnummer.adapters.db.store import Store
from startnummer.core.batch import Batch, Conflict, DescriptionWrite, Destination, Photo, WriteState
from startnummer.core.enums import Sport
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete
from startnummer.core.record import Album


@pytest.fixture
def postgres(monkeypatch):
    url = os.environ.get("STARTNUMMER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set STARTNUMMER_TEST_DATABASE_URL for isolated Postgres checks")
    admin = create_engine(url)
    schema = "sn_test_" + uuid4().hex
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated_url = (
        make_url(url).update_query_dict({"options": "-csearch_path=" + schema}).render_as_string(hide_password=False)
    )
    engine = create_engine(isolated_url)
    monkeypatch.setenv("STARTNUMMER_DATABASE_URL", isolated_url)
    yield Store(engine)
    engine.dispose()
    with admin.begin() as connection:
        connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    admin.dispose()


def batch(store):
    owner = uuid4()
    value = Batch(
        album=Album(owner_id=owner, name="SQL test", sport=Sport.ATHLETICS),
        roster=EntryList(athletes=[Athlete(name="Synthetic Runner", bib="12", entered_events=["100m"])]),
        photos=[
            Photo(
                display_name="synthetic.jpg",
                blob_key="test",
                content_hash="sha256:" + "a" * 64,
                size=1,
                mime_type="image/jpeg",
            )
        ],
    )
    with store.transaction(owner) as session:
        store.save(session, value)
    return value


def test_postgres_migration_upgrade_and_downgrade(postgres):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    config = Config("alembic.ini")
    command.upgrade(config, "head")
    assert set(Base.metadata.tables).issubset(inspect(postgres.engine).get_table_names())
    saved = batch(postgres)
    assert postgres.get(saved.album.owner_id, saved.album.id) == saved
    command.downgrade(config, "base")
    assert not set(Base.metadata.tables).intersection(inspect(postgres.engine).get_table_names())


def test_postgres_concurrent_claims_and_fenced_atomic_completion(postgres):
    Base.metadata.create_all(postgres.engine)
    first, second = batch(postgres), batch(postgres)
    for item in (first, second):
        postgres.enqueue(item.album.owner_id, item.album.id)
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = list(executor.map(lambda _: postgres.claim(), range(2)))
    assert len({job.id for job in jobs}) == 2
    assert all(job.attempts == 1 for job in jobs)
    original = jobs[0]

    def broken_merge(value):
        value.photos[0].caption = "Must not commit"
        raise RuntimeError("simulated storage failure")

    with pytest.raises(RuntimeError):
        postgres.complete(original, broken_merge)
    assert postgres.get(original.owner_id, original.batch_id).photos[0].caption is None
    assert postgres.jobs(original.owner_id, original.batch_id)[0].state == "running"
    stale = original.model_copy(update={"lease_token": uuid4()})
    with pytest.raises(Conflict):
        postgres.complete(stale, lambda value: None)
    postgres.complete(original, lambda value: setattr(value.photos[0], "caption", "Saved together"))
    assert postgres.jobs(original.owner_id, original.batch_id)[0].state == "done"
    assert postgres.get(original.owner_id, original.batch_id).photos[0].caption == "Saved together"


def test_mariadb_exact_null_safe_writes_and_restore():
    dsn = os.environ.get("STARTNUMMER_TEST_MYSQL_DSN")
    if not dsn:
        pytest.skip("Set STARTNUMMER_TEST_MYSQL_DSN to an isolated SQL test database")
    from startnummer.adapters.chevereto import Chevereto

    # A database dedicated to adapter tests is mandatory; never use 'chevereto'.
    if not make_url(dsn).database.startswith("startnummer_test_"):
        pytest.fail("MariaDB tests require a startnummer_test_* database")
    gallery = Chevereto("http://gallery.test", dsn, allow_legacy=True)
    with gallery.connect() as db, db.cursor() as cursor:
        cursor.execute("CREATE TABLE IF NOT EXISTS chv_variables (variable_name VARCHAR(100), variable_value TEXT)")
        cursor.execute("DELETE FROM chv_variables")
        cursor.executemany(
            "INSERT INTO chv_variables VALUES (%s,%s)",
            [("crypt_salt", "isolated-synthetic-gallery"), ("chevereto_version_installed", "4.5.9")],
        )
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS chv_images (image_id INT PRIMARY KEY, "
            "image_description TEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci)"
        )
        cursor.execute("DELETE FROM chv_images")
        cursor.execute("INSERT INTO chv_images VALUES (1,NULL),(2,'Résumé')")
        db.commit()
    target = Destination(instance="http://gallery.test", image_id=1, page_url="http://gallery.test/image/1")
    change = DescriptionWrite(destination=target, expected=None, replacement="A 'quoted' caption")
    assert gallery.write(change).state is WriteState.APPLIED
    assert gallery.inspect(change).state is WriteState.UNCHANGED
    assert gallery.inspect(change).live_value == change.replacement
    assert gallery.write(change).state is WriteState.UNCHANGED
    assert (
        gallery.write(change.model_copy(update={"expected": "wrong", "replacement": "overwrite"})).state
        is WriteState.CONFLICT
    )
    assert (
        gallery.write(DescriptionWrite(destination=target, expected=change.replacement, replacement=None)).state
        is WriteState.APPLIED
    )
    exact = DescriptionWrite(
        destination=target.model_copy(update={"image_id": 2}), expected="resume", replacement="changed"
    )
    assert gallery.inspect(exact).state is WriteState.CONFLICT
    assert gallery.inspect(exact).live_value == "Résumé"
    assert gallery.write(exact).state is WriteState.CONFLICT
    assert gallery.write(exact.model_copy(update={"expected": "Résumé"})).state is WriteState.APPLIED


def test_mariadb_upload_queries_find_the_key_user_album_and_new_photo():
    dsn = os.environ.get("STARTNUMMER_TEST_MYSQL_DSN")
    if not dsn:
        pytest.skip("Set STARTNUMMER_TEST_MYSQL_DSN to an isolated SQL test database")
    from argon2 import PasswordHasher

    from startnummer.adapters.chevereto import Chevereto
    from startnummer.core.batch import PhotoCreate, PublishTarget

    if not make_url(dsn).database.startswith("startnummer_test_"):
        pytest.fail("MariaDB tests require a startnummer_test_* database")
    gallery = Chevereto("http://gallery.test", dsn, allow_legacy=True)
    variables = {"crypt_salt": "isolated-synthetic-gallery", "chevereto_version_installed": "4.5.9"}
    key = f"chv_{gallery.encode(5, variables)}_{'r' * 64}_{'a' * 64}"
    gallery.api_key = key
    tables = ("chv_api_keys", "chv_albums", "chv_images")
    with gallery.connect() as db, db.cursor() as cursor:
        cursor.execute("CREATE TABLE IF NOT EXISTS chv_variables (variable_name VARCHAR(100), variable_value TEXT)")
        cursor.execute("DELETE FROM chv_variables")
        cursor.executemany("INSERT INTO chv_variables VALUES (%s,%s)", list(variables.items()))
        for table in tables:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")
        cursor.execute("CREATE TABLE chv_api_keys (api_key_id INT PRIMARY KEY, api_key_user_id INT, api_key_hash TEXT)")
        cursor.execute("CREATE TABLE chv_albums (album_id INT PRIMARY KEY, album_name TEXT, album_user_id INT)")
        cursor.execute(
            "CREATE TABLE chv_images (image_id INT PRIMARY KEY, image_user_id INT, image_album_id INT, "
            "image_original_filename TEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci, image_description TEXT)"
        )
        cursor.execute("INSERT INTO chv_api_keys VALUES (5,3,%s)", (PasswordHasher().hash(key),))
        cursor.execute("INSERT INTO chv_albums VALUES (7,'Club night',3),(8,'Other',4)")
        cursor.execute("INSERT INTO chv_images VALUES (41,3,7,'img_9.jpg',NULL)")
        db.commit()
    try:
        assert gallery.probe_key() == 3
        assert gallery.resolve_album(f"http://gallery.test/album/{gallery.encode(7, variables)}")[0] == "7"
        create = PhotoCreate(
            target=PublishTarget(gallery="chevereto", instance="http://gallery.test", album_id="7"),
            album_id="7",
            filename="IMG_9.jpg",
            mime_type="image/jpeg",
            blob_key="key",
            description="Caption",
            external_id="startnummer:op",
        )
        create.upload_ref = gallery.begin_upload(create, 6)
        assert create.upload_ref.startswith("41@")
        # The case-insensitive collation must not match another photo's filename.
        assert gallery.upload_outcome(create).state is WriteState.PENDING
        with gallery.connect() as db, db.cursor() as cursor:
            cursor.execute("INSERT INTO chv_images VALUES (42,3,7,'IMG_9.jpg','Caption')")
            db.commit()
        found = gallery.upload_outcome(create)
        assert found.state is WriteState.APPLIED and found.destination.image_id == 42
    finally:
        with gallery.connect() as db, db.cursor() as cursor:
            # The description test expects its own narrower table.
            for table in tables:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
            db.commit()


def test_postgres_finish_and_new_analysis_serialize_face_lifecycle(postgres):
    import threading
    from concurrent.futures import TimeoutError

    from startnummer.adapters.face.sessions import FaceSessions
    from startnummer.app.services import Services

    Base.metadata.create_all(postgres.engine)
    saved = batch(postgres)
    owner, batch_id = saved.album.owner_id, saved.album.id
    entered, release = threading.Event(), threading.Event()
    sessions = FaceSessions()
    sessions.put(owner, batch_id, {str(saved.photos[0].id): [{"subject": 0, "box": [0, 0, 1, 1]}]})
    finish = sessions.finish

    def held_finish(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        finish(*args, **kwargs)

    sessions.finish = held_finish
    service = Services(postgres, None, None, sessions)
    with ThreadPoolExecutor(max_workers=2) as pool:
        ending = pool.submit(service.finish, owner, batch_id)
        try:
            assert entered.wait(5)
            queued = pool.submit(service.analyze, owner, batch_id)
            with pytest.raises(TimeoutError):
                queued.result(timeout=0.1)
        finally:
            release.set()
        ending.result(timeout=5)
        assert queued.result(timeout=5).state == "queued"
    assert not sessions.get(owner, batch_id)["available"]


def test_postgres_delete_fences_worker_and_clears_session(postgres):
    from types import SimpleNamespace

    from startnummer.adapters.face.sessions import FaceSessions
    from startnummer.app.services import Services

    Base.metadata.create_all(postgres.engine)
    saved = batch(postgres)
    owner, batch_id = saved.album.owner_id, saved.album.id
    postgres.enqueue(owner, batch_id)
    job = postgres.claim()
    sessions = FaceSessions()
    sessions.put(owner, batch_id, {str(saved.photos[0].id): [{"subject": 0, "box": [0, 0, 1, 1]}]})

    async def delete_blob(owner, key):
        pass

    Services(postgres, SimpleNamespace(delete=delete_blob), None, sessions).delete_batch(owner, batch_id)
    with pytest.raises(Conflict, match="lease"):
        postgres.complete(job, lambda value: None)
    assert not sessions.get(owner, batch_id)["available"]
    assert not postgres.heartbeat(job, 90, 1, "stale")


def test_postgres_batch_read_waits_for_worker_result_commit(postgres):
    import threading
    from concurrent.futures import TimeoutError

    Base.metadata.create_all(postgres.engine)
    saved = batch(postgres)
    owner, batch_id = saved.album.owner_id, saved.album.id
    postgres.enqueue(owner, batch_id)
    job = postgres.claim()
    entered, release = threading.Event(), threading.Event()

    def held_merge(value):
        value.photos[0].caption = "Completed result"
        entered.set()
        assert release.wait(5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        completing = pool.submit(postgres.complete, job, held_merge)
        try:
            assert entered.wait(5)
            reading = pool.submit(postgres.get, owner, batch_id)
            with pytest.raises(TimeoutError):
                reading.result(timeout=0.1)
        finally:
            release.set()
        completing.result(timeout=5)
        assert reading.result(timeout=5).photos[0].caption == "Completed result"
    assert postgres.jobs(owner, batch_id)[0].state == "done"


def test_postgres_connection_saves_recheck_revisions_after_probing(postgres, tmp_path):
    import threading
    from dataclasses import replace

    from cryptography.fernet import Fernet

    from startnummer.adapters.db.schema import IntegrationRow
    from startnummer.app.contracts import CheveretoConnection
    from startnummer.app.integrations import Integrations
    from startnummer.app.settings import Settings

    Base.metadata.create_all(postgres.engine)
    gate = threading.Barrier(2)
    settings = Settings(
        database_url=str(postgres.engine.url),
        blob_root=tmp_path,
        password="test",
        session_secret="s" * 32,
        worker_secret="w" * 32,
        owner_id=uuid4(),
        integration_key=Fernet.generate_key().decode(),
    )

    class Gallery:
        def probe(self):
            gate.wait(timeout=5)
            return {"identity": "a" * 64, "version": "4.5.9"}

    manager = Integrations(postgres, settings, factory=lambda *_: Gallery())
    request = CheveretoConnection(
        url="http://gallery.test", host="db.test", database="gallery", username="test", password="synthetic-password"
    )

    def save():
        try:
            return manager.save(request).revision
        except Conflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: save(), range(2)))
    assert sorted(map(str, outcomes)) == ["1", "conflict"]
    with postgres.transaction() as session:
        row = session.get(IntegrationRow, settings.owner_id)
        assert row.revision == 1 and "synthetic-password" not in row.credentials
    assert not Integrations(postgres, replace(settings, owner_id=uuid4())).status().configured
