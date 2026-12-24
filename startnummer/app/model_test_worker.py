"""Run a model test: models in disposable processes, face data in one model-free process.

Each model run sends its readings straight to the comparison process, not through the queue
worker. That process answers threshold changes until the test closes; ending it is what
deletes the face data.
"""

import multiprocessing
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from startnummer.adapters.cache import DEFAULT_CACHE
from startnummer.adapters.db.model_tests import ModelTestStore
from startnummer.adapters.runtime import BackendUnavailable
from startnummer.app.inference import die_with_parent, load_models
from startnummer.app.model_tests import ModelRun, ModelTestDocument, closing_time, models_of
from startnummer.app.services import run
from startnummer.core.analysis_setup import LOWEST, AnalysisSetup, Task, Thresholds
from startnummer.core.batch import Conflict, WorkflowError
from startnummer.core.comparison import Reference, Score, photo_outcome, reference_for, score
from startnummer.core.interfaces import EntryList
from startnummer.core.pipeline import PhotoReadings, decide_album
from startnummer.core.record import Album
from startnummer.core.types import OcrResult


class _Cancelled(Exception):
    pass


def model_factory(model_run: ModelRun, setup: AnalysisSetup) -> Callable:
    """Load one model with the lowest allowed thresholds, so every allowed value can be tried."""
    choice = {Task.PEOPLE: "person_model", Task.FACES: "face_model", Task.NUMBERS: "number_model"}[model_run.task]
    kind = type(getattr(setup, choice))
    return partial(
        load_models,
        backend=model_run.device,
        setup=setup.model_copy(update={choice: kind(model_run.model), "thresholds": LOWEST}),
        tasks=frozenset({model_run.task}),
        every_detection=True,
    )


def _begin_child(parent_pid, lifetime):
    for name in ("STARTNUMMER_CHEVERETO_DSN", "STARTNUMMER_INTEGRATION_KEY"):
        os.environ.pop(name, None)
    return die_with_parent(parent_pid, lifetime)


def _read_album(status, readings, parent_pid, factory, cache_mb, faces_enabled, task, paths, shirts, *, lifetime):
    """Child process: run one model over the album."""
    try:
        _guardian = _begin_child(parent_pid, lifetime)
        started = time.perf_counter()
        detector, ocr, faces, *_ = factory(cache_mb, faces_enabled)
        model = {Task.PEOPLE: detector, Task.FACES: faces, Task.NUMBERS: ocr}[task]
        if model is None:
            raise BackendUnavailable("Face recognition is turned off on this worker")
        load_seconds = time.perf_counter() - started
        read = model.read if task is Task.NUMBERS else model.detect
        colours = None
        if shirts and task is Task.PEOPLE:
            from startnummer.adapters.detect.shirts import ShirtColours

            colours = ShirtColours()
        decode = getattr(getattr(model, "_cache", None), "load", lambda path: None)
        seconds, timed, warm = 0.0, 0, False
        for index, path in enumerate(paths):
            result = shirt_colours = None
            try:
                if path is not None:
                    decode(path)  # Every model needs the decoded photo, so it isn't part of the comparison.
                    if not warm:
                        read(path)  # The first photo also prepares the device.
                        warm = True
                    started = time.perf_counter()
                    result = read(path)
                    seconds, timed = seconds + time.perf_counter() - started, timed + 1
                    if colours is not None:
                        shirt_colours = colours.read(path, result)
            except Exception:
                result = None  # The photo counts as failed, as in a normal analysis.
            readings.send((result, shirt_colours))
            status.send(("progress", index + 1))
        readings.send("done")
        status.send(("done", (load_seconds, seconds / timed * 1000 if timed else None)))
    except BaseException as exc:
        message = str(exc) if isinstance(exc, BackendUnavailable) else "The model stopped unexpectedly"
        try:
            status.send(("error", message))
        except OSError:
            pass
    finally:
        DEFAULT_CACHE.clear()
        lifetime.close()
        readings.close()
        status.close()


class _Comparison(NamedTuple):
    """What the comparison process needs to know about the album; no image data."""

    album: Album
    roster: EntryList
    photos: list[tuple[str, str]]  # ID and content hash
    references: list[Reference | None]
    runs: list[ModelRun]
    setups: list


def _compare(control, incoming, parent_pid, plan: _Comparison, *, lifetime):
    """Child process: collect readings, then answer threshold changes until it is ended."""
    try:
        _guardian = _begin_child(parent_pid, lifetime)
        readings = {}
        for model_run, connection in zip(plan.runs, incoming, strict=True):
            photos = []
            try:
                while (item := connection.recv()) != "done":
                    photos.append(item)
                readings[(model_run.device, model_run.task, model_run.model)] = photos
            except EOFError:
                pass  # The model failed; setups using it have no results.
            finally:
                connection.close()
            control.send(("collected", None))
        answer = _Evaluator(plan, readings)
        while True:
            index, thresholds = control.recv()
            try:
                control.send(("result", answer(index, thresholds)))
            except Exception as exc:
                control.send(("error", type(exc).__name__))
    except (EOFError, OSError):
        pass  # The worker closed the test.
    finally:
        lifetime.close()
        control.close()


class _Evaluator:
    def __init__(self, plan: _Comparison, readings):
        from startnummer.adapters.face.similarity import FacePairs

        self.plan, self.setups, self.readings = plan, plan.setups, readings
        self.roster = plan.roster if plan.roster.athletes else None
        # Compare all faces now; every later threshold reuses these similarities.
        self.pairs = {
            key: FacePairs(
                [(index, face.embedding) for index, (faces, _) in enumerate(photos) for face in faces or ()],
                LOWEST.face_similarity,
            )
            for key, photos in readings.items()
            if key[1] is Task.FACES
        }

    def __call__(self, index: int, thresholds: dict):
        tested = self.setups[index]
        keys = {task: (tested.device, task, model) for task, model in models_of(tested.setup).items()}
        if any(key not in self.readings for key in keys.values()):
            return None
        limits = Thresholds.model_validate(thresholds)
        photos = []
        for (_, content_hash), (persons, shirts), (faces, _), (ocr, _) in zip(
            self.plan.photos,
            self.readings[keys[Task.PEOPLE]],
            self.readings[keys[Task.FACES]],
            self.readings[keys[Task.NUMBERS]],
            strict=True,
        ):
            failed = persons is None or faces is None or ocr is None
            photos.append(
                PhotoReadings(content_hash, persons or [], ocr or OcrResult([], []), faces or [], shirts, failed)
            )
        records = decide_album(
            self.plan.album,
            photos,
            entry_list=self.roster,
            thresholds=limits,
            pairs=self.pairs[keys[Task.FACES]],
        )
        outcomes = [
            photo_outcome(record, reference, limits.number_confidence)
            for record, reference in zip(records, self.plan.references, strict=True)
        ]
        return {
            "score": score(outcomes).model_dump(mode="json"),
            "photos": [
                {"photo_id": photo_id, **outcome.model_dump(mode="json")}
                for (photo_id, _), outcome in zip(self.plan.photos, outcomes, strict=True)
            ],
        }


class _Process:
    """A child process that never outlives this object or the worker."""

    def __init__(self, target, *args, close=()):
        context = multiprocessing.get_context("spawn")
        lifetime, self._lifetime = context.Pipe(duplex=False)
        self._process = context.Process(target=target, args=args, kwargs={"lifetime": lifetime}, daemon=True)
        # Linux ends a child with the thread that started it, not only with the worker.
        # The comparison outlives the thread that runs the models, so give it its own.
        self._ended = threading.Event()
        started = Future()
        threading.Thread(target=self._keep, args=(started,), daemon=True).start()
        try:
            started.result()
        except BaseException:
            self._lifetime.close()
            raise
        finally:
            lifetime.close()
            for connection in close:  # Now owned by the child.
                connection.close()

    def _keep(self, started):
        try:
            self._process.start()
        except BaseException as exc:
            started.set_exception(exc)
            return
        started.set_result(None)
        self._ended.wait()

    @property
    def pid(self):
        return self._process.pid

    def alive(self):
        return self._process.is_alive()

    def end(self):
        try:
            for stop in (self._process.terminate, self._process.kill):
                if self._process.is_alive():
                    stop()
                    self._process.join(timeout=5)
            if self._process.is_alive():
                raise WorkflowError("A model-test process could not be stopped")
            self._process.join()
        finally:
            self._ended.set()
            self._lifetime.close()


class _OpenTest:
    def __init__(self, owner_id, test_id, comparison, control):
        self.owner_id, self.test_id = owner_id, test_id
        self.comparison, self.control = comparison, control
        self.lock = threading.Lock()  # one question at a time
        self.deadlines = None

    def expired(self):
        # A laptop's monotonic clock may pause during suspend; neither clock may extend the test.
        return self.deadlines is not None and (
            time.monotonic() >= self.deadlines[0] or time.time() >= self.deadlines[1]
        )

    def ask(self, index, thresholds, timeout=110):
        with self.lock:
            try:
                self.control.send((index, thresholds))
                if not self.control.poll(timeout):
                    raise WorkflowError("Comparing the results took too long")
                kind, value = self.control.recv()
            except (EOFError, OSError):
                raise Conflict("This model test was closed") from None
            if kind != "result":
                raise WorkflowError("Could not compare the results")
            return value


class ModelTestRunner:
    """Holds at most one model test in the queue worker."""

    def __init__(self, store, blobs, cache_mb=512, faces_enabled=True, *, factory=model_factory):
        self.records, self.store, self.blobs = ModelTestStore(store), store, blobs
        self.cache_mb, self.faces_enabled, self.factory = cache_mb, faces_enabled, factory
        self._open: _OpenTest | None = None
        self._lock = threading.Lock()

    def claim(self):
        return self.records.claim() if self._open is None else None

    @property
    def is_open(self):
        return self._open is not None

    def run(self, row, stopped: threading.Event):
        """Run every model, then leave the comparison process open."""
        document = ModelTestDocument.model_validate(row.document)
        test = None
        try:
            batch = self.store.get(row.owner_id, row.batch_id)
            document.photos = len(batch.photos)
            context = multiprocessing.get_context("spawn")
            control, answers = context.Pipe()
            channels = [context.Pipe(duplex=False) for _ in document.runs]
            incoming = [reader for reader, _ in channels]
            plan = _Comparison(
                batch.album,
                batch.roster,
                [(str(photo.id), photo.content_hash) for photo in batch.photos],
                [reference_for(photo, batch.roster) for photo in batch.photos],
                document.runs,
                document.setups,
            )
            try:
                comparison = _Process(_compare, answers, incoming, os.getpid(), plan, close=[answers, *incoming])
                test = _OpenTest(row.owner_id, row.id, comparison, control)
                with TemporaryDirectory(prefix="startnummer-model-test-") as directory:
                    paths = self._stage(batch, Path(directory))
                    for model_run, (_, outgoing) in zip(document.runs, channels, strict=True):
                        self._run_model(row, document, model_run, outgoing, paths, batch, stopped)
                        self._collected(test, row, document, stopped)
            finally:
                for _, outgoing in channels:
                    outgoing.close()
            document.phase, document.completed = "comparing", 0
            self._progress(row, document, stopped)
            for index, tested in enumerate(document.setups):
                result = test.ask(index, tested.setup.thresholds.model_dump())
                tested.score = None if result is None else Score.model_validate(result["score"])
                self._progress(row, document, stopped)
            if all(tested.score is None for tested in document.setups):
                raise WorkflowError("No setup could run; check the errors beside each model")
            document.phase = "open"
            document.expires_at = closing_time(document.keep_minutes)
            lifetime = document.keep_minutes * 60
            test.deadlines = (time.monotonic() + lifetime, time.time() + lifetime)
            with self._lock:
                self._open = test
            if stopped.is_set() or not self.records.save(
                row.id, document.model_dump(mode="json"), expected="running", state="open"
            ):
                self.shut()
        except _Cancelled:
            self._discard(test)
        except Exception as exc:
            self._discard(test)
            document.error = str(exc) if isinstance(exc, WorkflowError) else "The model test stopped unexpectedly"
            self.records.save(row.id, document.model_dump(mode="json"), expected="running", state="failed")

    def _progress(self, row, document, stopped):
        if stopped.is_set() or not self.records.save(row.id, document.model_dump(mode="json"), expected="running"):
            raise _Cancelled

    def _stage(self, batch, directory):
        paths = []
        for photo in batch.photos:
            try:
                path = directory / f"{photo.id}.image"
                path.write_bytes(run(self.blobs.read(batch.album.owner_id, photo.blob_key)))
                paths.append(str(path))
            except Exception:
                paths.append(None)
        return paths

    def _run_model(self, row, document, model_run, outgoing, paths, batch, stopped):
        model_run.state, document.phase, document.completed = "running", "reading", 0
        self._progress(row, document, stopped)
        setup = next(t.setup for t in document.setups if models_of(t.setup)[model_run.task] == model_run.model)
        reader, status = multiprocessing.get_context("spawn").Pipe(duplex=False)
        process = _Process(
            _read_album,
            status,
            outgoing,
            os.getpid(),
            self.factory(model_run, setup),
            self.cache_mb,
            self.faces_enabled,
            model_run.task,
            paths,
            batch.roster.team_numbers,
            close=[status, outgoing],
        )
        model_run.state, model_run.error = "failed", "The model stopped unexpectedly"
        shown = dict(state="running", error=None)
        next_save = 0.0
        try:
            while True:
                if reader.poll(0.2):
                    try:
                        kind, value = reader.recv()
                    except EOFError:
                        break
                    if kind == "progress":
                        document.completed = value
                    elif kind == "error":
                        model_run.error = value
                        break
                    else:
                        model_run.load_seconds, model_run.ms_per_photo = value
                        model_run.state, model_run.error = "done", None
                        break
                if time.monotonic() >= next_save:
                    # Also how a cancelled test is noticed while a model loads.
                    current = document.model_copy(
                        update={"runs": [r.model_copy(update=shown) if r is model_run else r for r in document.runs]}
                    )
                    self._progress(row, current, stopped)
                    next_save = time.monotonic() + 1
        finally:
            reader.close()
            process.end()
        self._progress(row, document, stopped)

    def _collected(self, test, row, document, stopped):
        while not test.control.poll(0.5):
            if not test.comparison.alive():
                raise WorkflowError("The comparison process stopped unexpectedly")
            self._progress(row, document, stopped)
        try:
            test.control.recv()
        except (EOFError, OSError):
            raise WorkflowError("The comparison process stopped unexpectedly") from None

    @staticmethod
    def _discard(test):
        if test is not None:
            test.comparison.end()
            test.control.close()

    def evaluate(self, owner_id, test_id, index, thresholds):
        test = self._open
        if test is None or (test.owner_id, test.test_id) != (owner_id, test_id) or test.expired():
            raise Conflict("This model test was closed")
        result = test.ask(index, thresholds)
        if result is None:
            raise Conflict("This setup has no results")
        return result

    def check(self):
        """End the test when its time is up or it was closed in the database."""
        test = self._open
        if test is None:
            return
        if test.expired():
            self.shut()
        elif not test.comparison.alive():
            self._end(test)
            self.records.lost(test.owner_id, test.test_id, "The results ended unexpectedly. Start the test again.")
        elif self.records.state(test.test_id) not in ("running", "open"):  # Running until its counts are saved.
            self._end(test)

    def _end(self, test):
        with self._lock:
            if self._open is not test:
                return
            self._open = None
        self._discard(test)

    def shut(self):
        test = self._open
        if test is not None:
            self._end(test)  # First, so a database problem cannot keep the face data.
            self.records.close(test.owner_id, test.test_id)
