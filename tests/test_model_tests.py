"""Model tests end to end: real child processes with fake models."""

import json
import threading
import time
from dataclasses import replace
from zipfile import ZipFile

import psutil
import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from startnummer.adapters.db.model_tests import ModelTestStore
from startnummer.adapters.runtime import Backend, available_backends
from startnummer.app import model_test_worker, worker
from startnummer.app.api import create_app
from startnummer.app.backup import backup, restore
from startnummer.app.contracts import Edit
from startnummer.app.manage import migrate
from startnummer.app.model_test_worker import ModelTestRunner
from startnummer.app.worker import Worker, session_server
from startnummer.core.analysis_setup import AnalysisSetup, FaceModel, Thresholds
from tests.model_test_fixture import FACE_MARKER, factory, slow_factory
from tests.test_workflow import Detector, Faces, Ocr, import_batch
from tests.test_workflow import environment as environment

HEADERS = {"X-Requested-With": "Startnummer"}


def wait_for(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.05)
    raise AssertionError("Timed out")


class Installation:
    def __init__(self, service, client, runner, queue):
        self.service, self.client, self.runner, self.queue = service, client, runner, queue

    def start(self, **changes):
        body = {
            "batch_id": str(self.batch.album.id),
            "person_models": ["yolo11n-pose"],
            "face_models": ["buffalo_l"],
            "number_models": ["ppocrv6-small", "ppocrv6-medium"],
            "devices": ["cpu"],
            **changes,
        }
        return self.client.post("/api/admin/model-tests", json=body)

    def test(self):
        return self.client.get("/api/admin/model-tests").json()["tests"][0]

    def evaluate(self, test, setup=0, action="evaluate", **thresholds):
        return self.client.post(
            f"/api/admin/model-tests/{test['id']}/{action}",
            json={"setup": setup, "thresholds": Thresholds(**thresholds).model_dump()},
        )

    def held(self):
        """The process with the face data."""
        return psutil.Process(self.runner._open.comparison.pid)


@pytest.fixture
def installation(environment, monkeypatch):
    monkeypatch.setattr(worker, "available_backends", lambda: [Backend.CPU, Backend.APPLE])
    service, _ = environment
    runner = ModelTestRunner(service.store, service.blobs, factory=factory)
    queue = Worker(service.store, service.blobs, service.sessions, Detector(), Ocr(), Faces(), tests=runner)
    server = session_server(
        service.sessions, service.settings.worker_secret, 0, state=lambda: queue.state, tests=runner
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings = replace(service.settings, worker_url=f"http://127.0.0.1:{server.server_port}")
    app = create_app(
        settings, store=service.store, blobs=service.blobs, sessions=service.sessions, gallery=service.gallery
    )
    try:
        with TestClient(app, headers=HEADERS) as client:
            client.post("/api/session", json={"username": "photographer", "password": "test-password"})
            result = Installation(service, client, runner, queue)
            result.batch = import_batch(service)
            yield result
    finally:
        runner.shut()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def approve_as_alex(service, batch):
    """Analyze normally; the fake reader is confident, so the caption names Alex."""
    owner = batch.album.owner_id
    service.analyze(owner, batch.album.id)
    assert Worker(service.store, service.blobs, service.sessions, Detector(), Ocr(), Faces()).run_once()
    photo = service.store.get(owner, batch.album.id).photos[0]
    return service.approve_photo(owner, batch.album.id, photo.id, photo.revision)


def test_compares_setups_and_thresholds_without_touching_the_album(installation):
    service, client = installation.service, installation.client
    batch = installation.batch
    approve_as_alex(service, batch)
    before = service.store.get(batch.album.owner_id, batch.album.id)
    session = service.sessions.get(batch.album.owner_id, batch.album.id)
    started = installation.start()
    assert started.status_code == 200, started.text
    assert installation.start().status_code == 409  # one at a time
    assert installation.queue.run_once()
    test = installation.test()
    assert test["state"] == "open" and test["error"] is None and test["reference_photos"] == 1
    assert [(run["model"], run["state"]) for run in test["runs"]] == [
        ("yolo11n-pose", "done"),
        ("buffalo_l", "done"),
        ("ppocrv6-small", "done"),
        ("ppocrv6-medium", "done"),
    ]
    assert all(run["ms_per_photo"] is not None for run in test["runs"])
    small, medium = (setup["score"] for setup in test["setups"])
    assert (small["correct"], small["missed"], medium["correct"], medium["missed"]) == (0, 1, 1, 0)

    process = installation.held()
    result = installation.evaluate(test, number_confidence=0.6).json()
    assert result["score"]["correct"] == 1 and result["photos"][0]["people"][0]["name"] == "Alex Example"
    assert installation.held() == process  # no model ran again
    assert installation.evaluate(test, number_reading=0.9).json()["photos"][0]["people"] == []
    kept = installation.evaluate(test, action="keep", number_confidence=0.6).json()["kept"]
    assert kept[0]["score"]["correct"] == 1 and kept[0]["setup"]["thresholds"]["number_confidence"] == 0.6

    assert service.store.get(batch.album.owner_id, batch.album.id) == before
    assert service.sessions.get(batch.album.owner_id, batch.album.id)["session_id"] == session["session_id"]
    assert client.delete(f"/api/admin/model-tests/{test['id']}").status_code == 409
    closed = client.post(f"/api/admin/model-tests/{test['id']}/close").json()
    assert closed["state"] == "closed" and closed["kept"] == kept
    assert installation.evaluate(test).status_code == 409
    installation.runner.check()
    assert not process.is_running()
    assert client.delete(f"/api/admin/model-tests/{test['id']}").status_code == 200
    assert client.get("/api/admin/model-tests").json()["tests"] == []


def test_saves_no_photo_results_and_no_face_data(installation, tmp_path):
    installation.start()
    installation.queue.run_once()
    test = installation.test()
    result = installation.evaluate(test, number_confidence=0.6)
    for forbidden in (str(FACE_MARKER), "embedding", '"box"'):
        assert forbidden not in result.text
    installation.evaluate(test, action="keep", number_confidence=0.6)
    with installation.service.store.engine.connect() as connection:
        saved = json.dumps([str(row) for row in connection.execute(text("SELECT * FROM sn_model_tests"))])
    photo = str(installation.batch.photos[0].id)
    for forbidden in (str(FACE_MARKER), "embedding", "Alex", photo, "photo_id"):
        assert forbidden not in saved
    service = installation.service
    archive = tmp_path / "backup.snbak"
    backup(service.store, service.settings, archive)
    with ZipFile(archive) as files:
        assert str(FACE_MARKER) not in files.read("database.json").decode()
    settings = replace(service.settings, blob_root=tmp_path / "restored")
    engine = create_engine("sqlite:///" + str(tmp_path / "restored.db"))
    restore(engine, settings, archive, migrate=migrate)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT state FROM sn_model_tests")).scalar() == "closed"
    engine.dispose()


@pytest.mark.parametrize("ending", ["close", "timeout", "suspended", "album", "sign-out", "shutdown", "crash"])
def test_every_way_of_closing_ends_the_process(installation, ending):
    installation.start()
    installation.queue.run_once()
    process, runner = installation.held(), installation.runner
    now = time.monotonic()
    if ending == "close":
        installation.client.post(f"/api/admin/model-tests/{installation.test()['id']}/close")
    elif ending == "timeout":
        runner._open.deadlines = (now - 1, time.time() + 60)
    elif ending == "suspended":
        runner._open.deadlines = (now + 60, time.time() - 1)
    elif ending == "album":
        installation.client.delete(f"/api/batches/{installation.batch.album.id}")
    elif ending == "sign-out":
        installation.client.delete("/api/session")
    elif ending == "shutdown":
        installation.queue.stopped.set()
        installation.queue.run()
    else:
        process.kill()
        wait_for(lambda: not runner._open.comparison.alive())
    runner.check()
    assert not process.is_running() and not runner.is_open
    records = ModelTestStore(installation.service.store).list(installation.batch.album.owner_id)
    assert records[0].state == "closed" and records[0].document["setups"][1]["score"]


def test_the_chosen_time_starts_when_the_models_finish(installation):
    installation.start(keep_minutes=5)
    time.sleep(0.2)
    installation.queue.run_once()
    monotonic, wall = installation.runner._open.deadlines
    assert 295 < monotonic - time.monotonic() <= 300 and 295 < wall - time.time() <= 300
    assert installation.start(keep_minutes=4).status_code == 422


def test_one_failing_model_leaves_the_other_setups_usable(installation):
    installation.start(person_models=["rtmo-m", "rtmo-s"], number_models=["ppocrv6-medium"])
    installation.queue.run_once()
    test = installation.test()
    assert test["state"] == "open"
    assert [run["state"] for run in test["runs"]] == ["failed", "done", "done", "done"]
    assert test["runs"][0]["error"] == "The model stopped unexpectedly"
    assert test["setups"][0]["score"] is None and test["setups"][1]["score"]["people_named"] == 1
    assert installation.evaluate(test, setup=0).status_code == 409


def test_a_test_without_any_working_setup_fails_and_holds_nothing(installation):
    installation.start(person_models=["rtmo-m"])
    installation.queue.run_once()
    assert installation.test()["state"] == "failed" and "No setup" in installation.test()["error"]
    assert not installation.runner.is_open
    assert installation.start().status_code == 200


def test_cancelling_a_running_test_stops_its_processes(installation):
    installation.runner.factory = slow_factory
    installation.start()
    working = threading.Thread(target=installation.queue.run_once)
    working.start()
    wait_for(lambda: installation.test()["runs"][0]["state"] == "running")
    children = wait_for(
        lambda: [p for p in psutil.Process().children(recursive=True) if "spawn_main" in str(p.cmdline())]
    )
    installation.client.post(f"/api/admin/model-tests/{installation.test()['id']}/close")
    working.join(timeout=20)
    assert not working.is_alive() and installation.test()["state"] == "closed"
    assert not any(process.is_running() for process in children)


def test_albums_go_before_tests_and_restarts_close_abandoned_ones(installation):
    service, owner = installation.service, installation.batch.album.owner_id
    installation.start()
    service.analyze(owner, installation.batch.album.id)
    assert installation.runner.claim() is None
    installation.queue.run_once()
    assert service.store.jobs(owner, installation.batch.album.id)[0].state == "done"
    assert installation.test()["state"] == "queued"
    ModelTestStore(service.store).claim()
    ModelTestStore(service.store).close_abandoned()
    assert installation.test()["state"] == "closed"


def test_requests_are_checked(installation, monkeypatch):
    assert installation.start(devices=["cuda"]).json()["detail"] == "This worker cannot use: cuda"
    assert installation.start(devices=["auto"]).status_code == 422
    assert installation.start(devices=["cpu", "cpu"]).status_code == 422
    assert installation.start(batch_id="00000000-0000-0000-0000-000000000000").status_code == 404
    assert installation.start(devices=["cpu", "apple"]).status_code == 200
    test = installation.test()
    assert len(test["setups"]) == 4 and len(test["runs"]) == 8
    installation.client.cookies.clear()
    assert installation.client.get("/api/admin/model-tests").status_code == 401
    assert installation.client.get("/api/admin/analysis").status_code == 401


def test_saved_models_and_thresholds_apply_to_the_next_album_and_are_recorded(installation):
    client, service = installation.client, installation.service
    options = client.get("/api/admin/analysis").json()
    assert options["revision"] == 0 and len(options["models"]) == 8
    setup = options["setup"]
    setup["thresholds"]["number_confidence"] = 0.98
    assert client.put("/api/admin/analysis", json={"revision": 0, "setup": setup}).json()["revision"] == 1
    assert client.put("/api/admin/analysis", json={"revision": 0, "setup": setup}).status_code == 409
    # Other settings keep their own revision and values.
    assert client.get("/api/admin").json()["settings"]["revision"] == 0
    batch = installation.batch
    service.analyze(batch.album.owner_id, batch.album.id)
    installation.queue.run_once()
    saved = service.store.get(batch.album.owner_id, batch.album.id)
    assert saved.photos[0].caption is None  # 0.96 is no longer enough
    assert saved.analyzed_with.setup.thresholds.number_confidence == 0.98
    body = {**client.get("/api/admin").json()["settings"], "session_ttl": 120}
    assert client.put("/api/admin/settings", json=body).status_code == 200
    assert client.get("/api/admin/analysis").json()["setup"]["thresholds"]["number_confidence"] == 0.98


def test_real_models_load_one_at_a_time_with_the_lowest_limits():
    from startnummer.app.model_tests import TestedSetup, model_runs

    setup = AnalysisSetup().using(face_model=FaceModel.YUNET_SFACE)
    runs = model_runs([TestedSetup(device=Backend.CPU, setup=setup)])
    options = model_test_worker.model_factory(runs[1], setup).keywords
    assert options["tasks"] == {"faces"} and options["every_detection"]
    assert options["setup"].face_model == "yunet-sface" and options["setup"].thresholds.face_similarity == 0.2


def test_lists_only_devices_this_installation_can_use():
    base = {"torch", "onnxruntime"}
    linux = {"system": "linux", "machine": "x86_64"}
    assert available_backends(**linux, packages=set(), gpu=True) == []
    assert available_backends(**linux, packages={*base, "openvino"}, gpu=True) == ["cpu", "openvino"]
    assert available_backends(**linux, packages={"torch", "onnxruntime-gpu"}, gpu=True) == ["cpu", "cuda"]
    assert available_backends(**linux, packages={"torch", "onnxruntime-gpu"}, gpu=False) == ["cpu"]
    mac = {"system": "darwin", "machine": "arm64", "gpu": False}
    assert available_backends(**mac, packages={*base, "coremltools"}) == ["cpu", "apple"]


def test_editing_the_caption_removes_the_reference(installation):
    service, batch = installation.service, installation.batch
    photo = approve_as_alex(service, batch)
    service.edit(batch.album.owner_id, batch.album.id, photo.id, Edit(revision=photo.revision, caption="Changed"))
    assert installation.start().json()["reference_photos"] == 0


def test_stays_open_after_the_thread_that_ran_the_models_ends(installation):
    # Linux ends a child process together with the thread that started it.
    runner, queue = installation.runner, installation.queue
    loop = threading.Thread(target=queue.run)
    loop.start()
    try:
        test = installation.start().json()
        wait_for(lambda: installation.test()["state"] not in ("queued", "running"))
        wait_for(lambda: queue.state == "idle")
        time.sleep(2.5)  # The queue checks the open test every second.
        assert installation.test()["state"] == "open"
        assert installation.evaluate(test).status_code == 200
        process = installation.held()
    finally:
        queue.stopped.set()
        loop.join(timeout=15)
    assert not loop.is_alive() and not runner.is_open
    assert installation.test()["state"] == "closed"
    wait_for(lambda: not process.is_running())


def test_explains_when_the_results_are_lost(installation):
    installation.start()
    assert installation.queue.run_once()
    installation.held().kill()
    wait_for(lambda: not installation.runner._open.comparison.alive())
    installation.runner.check()
    test = installation.test()
    assert test["state"] == "closed" and "ended unexpectedly" in test["error"]
