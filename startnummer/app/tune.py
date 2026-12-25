"""Tune models and thresholds on the reviewed albums of a backup, unattended.

Each model reads every album once. One process per album keeps the readings in memory and
tries setups on them; it drops the embeddings as soon as it has compared the faces. This
process sees only counts, and names for the list of photos to check.
"""

import argparse
import csv
import json
import math
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from uuid import UUID

from startnummer.adapters.cache import DEFAULT_CACHE
from startnummer.adapters.runtime import BackendUnavailable
from startnummer.app.model_test_worker import _begin_child, _Process
from startnummer.app.model_tests import models_of
from startnummer.core.analysis_setup import (
    LOWEST,
    MODELS,
    AnalysisSetup,
    FaceModel,
    NumberModel,
    PersonModel,
    Task,
)
from startnummer.core.batch import WorkflowError
from startnummer.core.comparison import Reference, photo_outcome, reference_for
from startnummer.core.interfaces import EntryList
from startnummer.core.pipeline import PhotoReadings, decide_album
from startnummer.core.record import Album
from startnummer.core.tuning import (
    DEFAULT_COSTS,
    FACE_SIZES,
    Costs,
    Space,
    commercial,
    cost,
    count,
    difference,
    family,
    hold_out,
    search,
    total,
)
from startnummer.core.types import OcrResult

NUMBER_SIZES = (1600, 2500)
CACHE_MB = 2048
CHECK_PHOTOS = 3
MAX_DISPUTED = 200
LABELS = {model.id: model.label for model in MODELS}
THRESHOLD_LABELS = {  # As in Administration.
    "face_similarity": "Face match similarity",
    "number_confidence": "Number confidence for naming",
    "number_reading": "Number reading confidence",
    "person_confidence": "Person detection confidence",
    "face_confidence": "Face detection confidence",
    "face_height": "Smallest face height (pixels)",
    "shirt_similarity": "Shirt colour similarity",
    "shirt_margin": "Shirt colour margin",
}


class Variant(NamedTuple):
    """One model at one image size."""

    task: Task
    model: str
    size: int | None = None


class AlbumPlan(NamedTuple):
    """A reviewed album. Contains names, but no image or face data."""

    album: Album
    roster: EntryList
    event: str
    photos: list[tuple[str, str, str]]  # ID, content hash, file name
    references: list[Reference | None]
    paths: list[str]
    number: int  # in albums.csv and the report; stays the same when only some albums are used


def variants_of(setup: AnalysisSetup) -> dict[Task, Variant]:
    models = models_of(setup)
    return {
        Task.PEOPLE: Variant(Task.PEOPLE, models[Task.PEOPLE]),
        Task.FACES: Variant(Task.FACES, models[Task.FACES], setup.face_image_size),
        Task.NUMBERS: Variant(Task.NUMBERS, models[Task.NUMBERS], setup.number_image_size),
    }


def load_variant(variant: Variant, backend: str):
    """Load one model with the lowest allowed thresholds, so every allowed value can be tried."""
    from startnummer.app.inference import load_models

    changes: dict = {"thresholds": LOWEST}
    if variant.task is Task.PEOPLE:
        changes["person_model"] = PersonModel(variant.model)
    elif variant.task is Task.FACES:
        changes.update(face_model=FaceModel(variant.model), face_image_size=variant.size)
    else:
        changes.update(number_model=NumberModel(variant.model), number_image_size=variant.size)
    detector, ocr, faces, _ = load_models(
        CACHE_MB,
        True,
        backend=backend,
        setup=AnalysisSetup().model_copy(update=changes),
        tasks=frozenset({variant.task}),
        every_detection=True,
    )
    return {Task.PEOPLE: detector, Task.FACES: faces, Task.NUMBERS: ocr}[variant.task]


# --- Child process: one model over all albums ---


def _read_albums(status, outgoing, parent_pid, load, variants, albums, *, lifetime):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # The parent decides when to stop.
    try:
        _guardian = _begin_child(parent_pid, lifetime)
        readers = []
        for variant in variants:
            model = load(variant)
            readers.append(model.read if variant.task is Task.NUMBERS else model.detect)
        cached = hasattr(getattr(readers[0], "__self__", None), "_cache")
        seconds, broken, timed, warm = [0.0] * len(variants), [0] * len(variants), 0, False
        with ThreadPoolExecutor(4) as pool:
            for connection, (paths, shirts) in zip(outgoing, albums, strict=True):
                colours = None
                if shirts and variants[0].task is Task.PEOPLE:
                    from startnummer.adapters.detect.shirts import ShirtColours

                    colours = ShirtColours()
                decoding = {}
                for index, path in enumerate(paths):
                    if cached:  # Decode ahead, so the model rarely waits for the disk or CPU.
                        for ahead in range(index, min(index + 4, len(paths))):
                            if ahead not in decoding:
                                decoding[ahead] = pool.submit(DEFAULT_CACHE.load, paths[ahead])
                        decoding.pop(index).exception()
                    results = []
                    for position, read in enumerate(readers):
                        result = shirt_colours = None
                        try:
                            if not warm:
                                read(path)  # The first photo also prepares the device.
                            started = time.perf_counter()
                            result = read(path)
                            seconds[position] += time.perf_counter() - started
                            if colours is not None:
                                shirt_colours = colours.read(path, result)
                        except Exception:
                            result = None  # The photo counts as failed, as in a normal analysis.
                            broken[position] += 1
                        results.append((result, shirt_colours))
                    warm, timed = True, timed + 1
                    connection.send(results)
                    status.send(("progress", timed))
                connection.send("done")
                connection.close()
        if timed and max(broken) == timed:
            status.send(("error", "Could not read any photo"))
        else:
            speeds = [1000 * spent / max(1, timed - bad) for spent, bad in zip(seconds, broken, strict=True)]
            status.send(("done", list(zip(speeds, broken, strict=True))))
    except BaseException as exc:
        message = str(exc) if isinstance(exc, BackendUnavailable) else f"Stopped unexpectedly ({type(exc).__name__})"
        try:
            status.send(("error", message))
        except OSError:
            pass
    finally:
        DEFAULT_CACHE.clear()
        lifetime.close()
        for connection in outgoing:
            connection.close()
        status.close()


# --- Child process: everything the models saw in one album ---


class _AlbumReadings:
    def __init__(self, plan: AlbumPlan):
        self.plan = plan
        self.roster = plan.roster if plan.roster.athletes else None
        self.readings: dict[Variant, list] = {}
        self.pairs: dict[Variant, Callable] = {}
        self.found: set[tuple[int, int]] = set()

    def collect(self, variants, connection):
        photos = []
        try:
            while (item := connection.recv()) != "done":
                photos.append(item)
        except EOFError:
            return False  # The model failed; setups using it have no results.
        finally:
            connection.close()
        for position, variant in enumerate(variants):
            readings = [results[position] for results in photos]
            if variant.task is Task.FACES:
                readings = self._compare_faces(variant, readings)
            self.readings[variant] = readings
        return True

    def _compare_faces(self, variant, readings):
        from startnummer.adapters.face.similarity import FacePairs

        pairs = FacePairs(
            [(index, face.embedding) for index, (faces, _) in enumerate(readings) for face in faces or ()],
            LOWEST.face_similarity,
        )
        # From here on only the similarities are needed, not the embeddings.
        tokens = iter(pairs.forget_embeddings())
        self.pairs[variant] = pairs
        return [
            (None if faces is None else [face._replace(embedding=next(tokens)) for face in faces], other)
            for faces, other in readings
        ]

    def outcomes(self, setup: AnalysisSetup):
        chosen = variants_of(setup)
        if any(variant not in self.readings for variant in chosen.values()):
            return None
        photos = []
        for (_, content_hash, _), (persons, shirts), (faces, _), (ocr, _) in zip(
            self.plan.photos, *(self.readings[chosen[task]] for task in Task), strict=True
        ):
            failed = persons is None or faces is None or ocr is None
            photos.append(
                PhotoReadings(content_hash, persons or [], ocr or OcrResult([], []), faces or [], shirts, failed)
            )
        records = decide_album(
            self.plan.album,
            photos,
            entry_list=self.roster,
            thresholds=setup.thresholds,
            pairs=self.pairs[chosen[Task.FACES]],
        )
        return [
            photo_outcome(record, reference, setup.thresholds.number_confidence)
            for record, reference in zip(records, self.plan.references, strict=True)
        ]

    def try_setups(self, setups):
        results = []
        for setup in setups:
            outcomes = self.outcomes(setup)
            if outcomes is None:
                results.append(None)
                continue
            results.append(count(outcomes))
            for index, (outcome, reference) in enumerate(zip(outcomes, self.plan.references, strict=True)):
                if reference is None:
                    continue
                missed = {(person.name, person.bib) for person in outcome.missed_people}
                self.found.update(
                    (index, position)
                    for position, athlete in enumerate(reference.expected)
                    if (athlete.name, athlete.bib) not in missed
                )
        return results

    def never_found(self):
        return sum(len(reference.expected) for reference in self.plan.references if reference) - len(self.found)

    def disputed(self, setups):
        """People several setups name although the approved caption doesn't."""
        named: Counter = Counter()
        for setup in setups:
            for index, outcome in enumerate(self.outcomes(setup) or ()):
                named.update(
                    {(index, p.name, p.bib or "", p.club or "") for p in outcome.people if p.verdict == "wrong"}
                )
        return [(key, times) for key, times in named.items()]


def _hold_album(control, parent_pid, plan: AlbumPlan, *, lifetime):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        _guardian = _begin_child(parent_pid, lifetime)
        os.nice(5)  # Trying setups uses every core; keep the computer usable.
        album = _AlbumReadings(plan)
        actions = {
            "collect": album.collect,
            "try": album.try_setups,
            "never_found": album.never_found,
            "disputed": album.disputed,
        }
        while True:
            name, *arguments = control.recv()
            try:
                control.send(("result", actions[name](*arguments)))
            except (EOFError, OSError):
                raise
            except Exception as exc:
                control.send(("error", type(exc).__name__))
    except (EOFError, OSError):
        pass  # The parent is done.
    finally:
        lifetime.close()
        control.close()


# --- Parent process ---


class Albums:
    """The processes holding the readings, one per album."""

    def __init__(self, plans: list[AlbumPlan]):
        self.plans, self._held = plans, []
        context = multiprocessing.get_context("spawn")
        try:
            for plan in plans:
                control, answers = context.Pipe()
                process = _Process(_hold_album, answers, os.getpid(), plan, close=[answers])
                self._held.append((process, control))
        except BaseException:
            self.close()
            raise

    def ask(self, *message, only=None):
        """Ask all albums at once and wait for every answer."""
        chosen = [self._held[i] for i in (range(len(self._held)) if only is None else only)]
        for _, control in chosen:
            control.send(message)
        return [self.answer(process, control) for process, control in chosen]

    @staticmethod
    def answer(process, control):
        while not control.poll(1):
            if not process.alive() and not control.poll():
                raise WorkflowError("An album's process stopped unexpectedly, possibly because memory ran out")
        try:
            kind, value = control.recv()
        except EOFError:
            raise WorkflowError("An album's process stopped unexpectedly, possibly because memory ran out") from None
        if kind != "result":
            raise WorkflowError(f"Could not compare the results ({value})")
        return value

    def read(self, load, variants, progress, stopped):
        """Run one model over every album.

        Returns milliseconds per photo and unreadable photos of each variant, or the error.
        """
        context = multiprocessing.get_context("spawn")
        reader, status = context.Pipe(duplex=False)
        outgoing = []
        for _, control in self._held:
            incoming, sender = context.Pipe(duplex=False)
            control.send(("collect", variants, incoming))
            incoming.close()  # The album has its own copy.
            outgoing.append(sender)
        result: list[tuple[float, int]] | str = "Stopped unexpectedly"
        process = _Process(
            _read_albums,
            status,
            outgoing,
            os.getpid(),
            load,
            variants,
            [(plan.paths, plan.roster.team_numbers) for plan in self.plans],
            close=[status, *outgoing],
        )
        try:
            while True:
                if stopped.is_set():
                    raise WorkflowError("Stopped before the models finished; nothing was tuned")
                if not reader.poll(0.5):
                    continue
                try:
                    kind, value = reader.recv()
                except EOFError:
                    break
                if kind == "progress":
                    progress(value)
                else:
                    result = value
                    break
            if isinstance(result, str):
                process.end()
            collected = [self.answer(*held) for held in self._held]
            return result if all(collected) or isinstance(result, str) else "Stopped unexpectedly"
        finally:
            reader.close()
            process.end()

    def close(self):
        for process, control in self._held:
            process.end()
            control.close()
        self._held = []


def _event(batch):
    name = batch.album.meet_name or batch.roster.competition or str(batch.album.id)
    return " ".join(name.split()).casefold()


def _answers(path: Path | None):
    """The photographer's decisions on disputed people from an earlier run."""
    if path is None:
        return {}
    found = {}
    with path.open(newline="", encoding="utf-8-sig") as source:
        header = source.readline()
        source.seek(0)
        # Some spreadsheets save semicolons, depending on the language.
        rows = csv.DictReader(source, delimiter=";" if header.count(";") > header.count(",") else ",")
        if not {"answer", "name", "number", "photo_id"} <= set(rows.fieldnames or ()):
            raise WorkflowError("The answers file needs the columns of check-these.csv")
        for row in rows:
            answer = (row.get("answer") or "").strip().casefold()
            if answer not in {"", "caption", "background", "wrong"}:
                raise WorkflowError(f"Unknown answer {answer!r}; use caption, background, or wrong")
            if answer in {"caption", "background"}:
                found.setdefault(row["photo_id"], []).append((row["name"], row["number"], answer))
    return found


def _reference(photo, roster, answers):
    reference = reference_for(photo, roster)
    for name, number, answer in answers.get(str(photo.id), ()) if reference else ():
        athlete = next((a for a in roster.athletes if a.name == name and (not number or number in a.numbers)), None)
        if athlete is not None:
            (reference.expected if answer == "caption" else reference.ignored).append(athlete)
    return reference


def unpack(archive: Path, directory: Path, answers) -> tuple[list[AlbumPlan], list[str], AnalysisSetup]:
    """Reviewed albums, the names of albums that can't be scored, and the saved setup."""
    from sqlalchemy import create_engine

    from startnummer.adapters.blob.filesystem import FilesystemBlobStore
    from startnummer.adapters.db.store import Store
    from startnummer.app.backup import inspect_backup, restore
    from startnummer.app.manage import migrate
    from startnummer.app.operations import analysis_setup
    from startnummer.app.settings import Settings

    owner = UUID(inspect_backup(archive)["owner_id"])
    url = f"sqlite:///{directory / 'albums.db'}"
    unused = "unused-by-this-temporary-installation"
    settings = Settings(
        database_url=url,
        blob_root=directory / "photos",
        password=unused,
        session_secret=unused,
        worker_secret=unused,
        cookie_secure=False,
        owner_id=owner,
    )
    engine = create_engine(url)
    try:
        restore(engine, settings, archive, migrate=migrate)
        store, blobs = Store(engine), FilesystemBlobStore(settings.blob_root)
        plans, skipped = [], []
        for listed in reversed(store.list_batches(owner)):
            batch = store.get(owner, listed["id"])
            references = [_reference(photo, batch.roster, answers) for photo in batch.photos]
            if not any(reference and reference.expected for reference in references):
                skipped.append(batch.album.name)
                continue
            plans.append(
                AlbumPlan(
                    batch.album,
                    batch.roster,
                    _event(batch),
                    [(str(photo.id), photo.content_hash, photo.display_name) for photo in batch.photos],
                    references,
                    [str(blobs._path(owner, photo.blob_key)) for photo in batch.photos],
                    len(plans) + 1,
                )
            )
        return plans, skipped, analysis_setup(store, owner).setup
    finally:
        engine.dispose()


def album_numbers(text: str) -> set[int]:
    """Read a selection such as 1,3,15-30."""
    chosen: set[int] = set()
    for part in text.split(","):
        first, dash, last = (piece.strip() for piece in part.partition("-"))
        if not (first.isdecimal() and (last.isdecimal() if dash else True)):
            raise argparse.ArgumentTypeError("use the numbers in albums.csv, such as 1,3,15-30")
        low, high = int(first), int(last or first)
        if not 1 <= low <= high <= 100_000:
            raise argparse.ArgumentTypeError(f"{part.strip()!r} is not a valid range")
        chosen.update(range(low, high + 1))
    return chosen


def select(plans: list[AlbumPlan], numbers: set[int] | None) -> list[AlbumPlan]:
    if numbers is None:
        return plans
    if unknown := sorted(numbers - {plan.number for plan in plans}):
        raise WorkflowError(f"No album has the number {unknown[0]}; choose from 1 to {len(plans)} in albums.csv")
    return [plan for plan in plans if plan.number in numbers]


def shorten(plan: AlbumPlan, photos: int) -> AlbumPlan:
    return plan._replace(photos=plan.photos[:photos], references=plan.references[:photos], paths=plan.paths[:photos])


def all_variants(face_sizes, number_sizes) -> dict[str, list[Variant]]:
    return {
        **{model.value: [Variant(Task.PEOPLE, model.value)] for model in PersonModel},
        **{model.value: [Variant(Task.FACES, model.value, size) for size in face_sizes] for model in FaceModel},
        **{model.value: [Variant(Task.NUMBERS, model.value, size) for size in number_sizes] for model in NumberModel},
    }


def say(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def tune(
    archive: Path,
    output: Path,
    *,
    backend: str = "auto",
    answers: Path | None = None,
    numbers: set[int] | None = None,
    without: frozenset[str] = frozenset(),
    hours: float = 3.0,
    check: bool = False,
    work_directory: Path | None = None,
    costs: Costs = DEFAULT_COSTS,
    load=load_variant,
    explore: int = 100,
    refine: int = 40,
    stopped: threading.Event | None = None,
) -> bool:
    """Returns whether every model could run."""
    stopped = stopped or threading.Event()
    if any(without >= {model.value for model in kind} for kind in (PersonModel, FaceModel, NumberModel)):
        raise WorkflowError("Leave at least one model for people, faces, and numbers")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(prefix="startnummer-tune-", dir=work_directory) as directory:
        say("Unpacking the backup into a temporary folder")
        plans, skipped, current = unpack(archive, Path(directory), _answers(answers))
        if not plans:
            raise WorkflowError("No album in this backup has both a roster and approved photos")
        available, plans = plans, select(plans, numbers)
        _write_albums(output, available, plans, skipped)
        if check:
            plans = [shorten(plans[0], CHECK_PHOTOS)]
        photos = sum(len(plan.photos) for plan in plans)
        say(f"{len(plans)} albums with {photos} photos; {len(skipped)} without a roster or approved photos skipped")
        if len(plans) < len(available) and not check:
            say(f"{len(available) - len(plans)} albums left out by --albums")
        face_sizes = sorted({*FACE_SIZES, current.face_image_size})
        number_sizes = sorted({*NUMBER_SIZES, current.number_image_size})
        albums = Albums(plans)
        try:
            models = {
                model: variants
                for model, variants in all_variants(face_sizes, number_sizes).items()
                if model not in without
            }
            speed, failed = _read_all(albums, photos, partial(load, backend=backend), models, stopped)
            space = Space(face_sizes, number_sizes, any(plan.roster.team_numbers for plan in plans))
            starts = _starts(current, {*failed, *without})
            if check:
                works = bool(starts) and all(albums.ask("try", starts)[0])
                say("Every model works." if works and not failed else "Some models failed; see above.")
                return works and not failed
            if not starts:
                raise WorkflowError("No combination of models could run; see the errors above")
            _search_and_report(
                albums,
                starts,
                current,
                space,
                speed,
                failed,
                skipped,
                output,
                costs,
                hours,
                explore,
                refine,
                stopped,
                len(available) - len(plans),
            )
        finally:
            albums.close()  # Ends the processes holding face data.
    return not failed


def _read_all(albums, photos, load, models, stopped):
    speed, failed = {}, {}
    for number, (model, variants) in enumerate(models.items(), 1):
        say(f"Model {number} of {len(models)}: {LABELS[model]}")
        started = shown = time.monotonic()

        def progress(done, started=started):
            nonlocal shown
            if time.monotonic() - shown >= 60:
                shown = time.monotonic()
                left = (shown - started) / done * (photos - done) / 60
                say(f"  {done} of {photos} photos, about {math.ceil(left)} minutes left for this model")

        result = albums.read(load, variants, progress, stopped)
        if isinstance(result, str):
            failed[model] = result
            say(f"  Failed: {result}")
            continue
        for variant, (milliseconds, broken) in zip(variants, result, strict=True):
            speed[variant] = milliseconds
            size = f"{variant.size} px: " if variant.size else ""
            problem = f"; could not read {broken} photos" if broken else ""
            say(f"  {size}{milliseconds:.0f} ms per photo{problem}")
    return speed, failed


def _starts(current, unusable):
    combinations = product(PersonModel, FaceModel, NumberModel)
    return [
        current.using(person, face, number).model_copy(update={"saved": {}})
        for person, face, number in combinations
        if not {person.value, face.value, number.value} & unusable
    ]


def _search_and_report(
    albums, starts, current, space, speed, failed, skipped, output, costs, hours, explore, refine, stopped, left_out
):
    events = [plan.event for plan in albums.plans]
    held = hold_out(events)
    training = [index for index in range(len(events)) if index not in held]
    everything = range(len(events))
    say(f"Tuning on {len(training)} albums; {len(held)} are kept for the final check")

    def measure(setups, only=training):
        answers = albums.ask("try", setups, only=only)
        return [None if None in album else list(album) for album in zip(*answers, strict=True)]

    deadline = time.monotonic() + hours * 3600
    best = search(
        starts,
        space,
        measure,
        costs=costs,
        explore=explore,
        refine=refine,
        out_of_time=lambda: stopped.is_set() or time.monotonic() >= deadline,
        report=say,
    )
    current = current.model_copy(update={"saved": {}})
    rows = sorted(best.values(), key=lambda trial: trial.cost)
    setups = [trial.setup for trial in rows]
    chosen = {"Best result": rows[0].setup}
    if allowed := [setup for setup in setups if commercial(setup)]:
        chosen["Best result allowing commercial use"] = allowed[0]
    if family(current) in best:
        chosen["Your current models, tuned"] = best[family(current)].setup
        chosen["Your current setup"] = current
    counts = dict(zip(chosen, measure(list(chosen.values()), everything), strict=True))
    unseen = measure(setups, sorted(held)) if held else [None] * len(setups)
    never = sum(albums.ask("never_found"))
    disputed = _disputed(albums, setups)
    write_report(
        output,
        chosen,
        counts,
        rows,
        unseen,
        events,
        [plan.number for plan in albums.plans],
        held,
        speed,
        failed,
        len(skipped),
        left_out,
        never,
        disputed,
        costs,
    )
    _write_disputed(output, albums.plans, disputed, len(setups))
    say(f"Finished. Read {output / 'report.md'}")


def _disputed(albums, setups):
    found = [
        (index, *key, times)
        for index, album in enumerate(albums.ask("disputed", setups))
        for key, times in album
        if times >= max(1, len(setups) // 2)
    ]
    return sorted(found, key=lambda row: (-row[-1], row[:4]))[:MAX_DISPUTED]


def _milliseconds(setup, speed):
    return sum(speed[variant] for variant in variants_of(setup).values())


def write_report(
    output,
    chosen,
    counts,
    rows,
    unseen,
    events,
    numbers,
    held,
    speed,
    failed,
    skipped,
    left_out,
    never,
    disputed,
    costs,
):
    """Counts and settings only; albums are numbered, so the report can be shared."""
    current = counts.get("Your current setup")
    lines = [
        "# Tuning report",
        "",
        "This file contains no names, photos, or album titles. `albums.csv` lists which album has which number.",
        "",
        f"Cost is the correction work for every 100 people in approved captions: {costs.missed:g} for a missed "
        f"person, {costs.wrong:g} for a wrong one, {costs.background:g} for naming someone you had excluded. "
        "Lower is better.",
        "",
        "## Result",
        "",
        "| | Models | Cost, all albums | Cost, unseen albums | Correct | Missed | Wrong | Excluded people named "
        "| Photos to review | Time per photo |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    final = sorted(held)
    for name, setup in chosen.items():
        sums = total(counts[name])
        only_unseen = f"{cost([counts[name][i] for i in final], costs):.1f}" if final else "–"
        lines.append(
            f"| {name} | {_models(setup)} | {cost(counts[name], costs):.1f} | {only_unseen} | {sums.correct} "
            f"| {sums.missed} | {sums.wrong} | {sums.background} | {sums.review} "
            f"| {_milliseconds(setup, speed):.0f} ms |"
        )
    lines += ["", "## Is it really better?", ""]
    if current is None:
        lines.append("Your current setup could not run here, so there is no comparison with it.")
    elif not final:
        lines.append("Too few different events to keep some for a final check. Treat the result as a guess.")
    else:
        lines += [
            f"Compared with your current setup on {len(final)} albums the search never used. The range shows how much "
            "the change varies when other events are chosen from them.",
            "",
        ]
        for name in chosen:
            if name == "Your current setup":
                continue
            change, low, high = difference(
                [counts[name][i] for i in final], [current[i] for i in final], [events[i] for i in final], costs
            )
            verdict = "better" if high < 0 else "worse" if low > 0 else "no clear difference"
            lines.append(f"- **{name}:** {verdict} (cost {change:+.1f}, range {low:+.1f} to {high:+.1f})")
    lines += ["", "## Settings to enter", "", "| Setting | " + " | ".join(chosen) + " |"]
    lines.append("| --- |" + " --- |" * len(chosen))
    settings = [
        ("Finding people", lambda s: LABELS[s.person_model]),
        ("Recognizing faces", lambda s: LABELS[s.face_model]),
        ("Reading numbers", lambda s: LABELS[s.number_model]),
        ("Photo size for finding faces", lambda s: s.face_image_size),
        ("Photo size for reading numbers", lambda s: s.number_image_size),
        *((label, lambda s, name=name: getattr(s.thresholds, name)) for name, label in THRESHOLD_LABELS.items()),
    ]
    for label, value in settings:
        lines.append(f"| {label} | " + " | ".join(str(value(setup)) for setup in chosen.values()) + " |")
    lines += [
        "",
        "## Every combination, tuned",
        "",
        "| Models | Cost while tuning | Cost, unseen albums | Time per photo |",
        "| --- | --- | --- | --- |",
    ]
    for trial, album_counts in zip(rows, unseen, strict=True):
        checked = f"{cost(album_counts, costs):.1f}" if album_counts else "–"
        lines.append(
            f"| {_models(trial.setup)} | {trial.cost:.1f} | {checked} | {_milliseconds(trial.setup, speed):.0f} ms |"
        )
    lines += [
        "",
        "## Albums",
        "",
        "Correct / missed / wrong / excluded people named",
        "",
        "| Album | Used for | " + " | ".join(chosen) + " |",
        "| --- | --- |" + " --- |" * len(chosen),
    ]
    for index in range(len(events)):
        cells = [
            f"{c.correct} / {c.missed} / {c.wrong} / {c.background}" for c in (counts[name][index] for name in chosen)
        ]
        used = "Final check" if index in held else "Tuning"
        lines.append(f"| {numbers[index]} | {used} | " + " | ".join(cells) + " |")
    lines += ["", "## Limits", ""]
    lines.append(f"- {never} people in approved captions were found by no attempt. No threshold can fix those.")
    lines.append(f"- {len(disputed)} people were named by at least half of the setups but are not in the caption.")
    lines.append(f"- {skipped} albums were skipped, as they have no roster or no approved photos.")
    if left_out:
        lines.append(f"- {left_out} albums were left out by your selection.")
    lines += [f"- {LABELS[model]} could not run: {error}" for model, error in failed.items()]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    data = {
        "costs": costs._asdict(),
        "setups": {
            name: {
                "setup": setup.model_dump(mode="json", exclude={"saved"}),
                "albums": [album._asdict() for album in counts[name]],
            }
            for name, setup in chosen.items()
        },
        "albums": numbers,
        "final_check": [numbers[index] for index in final],
    }
    (output / "report.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _models(setup):
    return " · ".join(LABELS[model] for model in family(setup))


def _cell(value):
    """Keep a spreadsheet from running roster text as a formula."""
    text = str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def _private(output, name):
    """A file with names, for the photographer only."""
    path = output / name
    path.touch(mode=0o600)
    path.chmod(0o600)
    return path.open("w", newline="", encoding="utf-8-sig")


def _write_albums(output, available, chosen, skipped):
    used = {plan.number for plan in chosen}
    with _private(output, "albums.csv") as target:
        rows = csv.writer(target)
        rows.writerow(["number", "album", "used"])
        rows.writerows(
            (plan.number, _cell(plan.album.name), "yes" if plan.number in used else "no") for plan in available
        )
        rows.writerows(("skipped", _cell(name), "no") for name in skipped)


def _write_disputed(output, plans, disputed, setups):
    with _private(output, "check-these.csv") as target:
        rows = csv.writer(target)
        rows.writerow(["answer", "album", "photo", "name", "number", "club", "named by", "photo_id"])
        for index, photo, name, number, club, times in disputed:
            photo_id, _, file_name = plans[index].photos[photo]
            rows.writerow(
                ["", _cell(plans[index].album.name), _cell(file_name), name, number, _cell(club)]
                + [f"{times} of {setups} setups", photo_id]
            )


def add_arguments(parser):
    parser.add_argument("archive", type=Path, help="Backup with the reviewed albums")
    parser.add_argument("--output", type=Path, required=True, help="Folder for the report")
    parser.add_argument("--backend", default="auto", choices=("auto", "cpu", "openvino", "cuda", "apple"))
    parser.add_argument("--check", action="store_true", help=f"Only try every model on {CHECK_PHOTOS} photos")
    parser.add_argument("--answers", type=Path, help="check-these.csv from an earlier run, with your answers")
    parser.add_argument(
        "--albums", type=album_numbers, help="Use only these albums, by their number in albums.csv, such as 1,3,15-30"
    )
    parser.add_argument(
        "--without",
        action="append",
        default=[],
        choices=[str(model.id) for model in MODELS],
        help="Leave out this model, for example because it is too slow; repeat for more",
    )
    parser.add_argument("--hours", type=float, default=3.0, help="Longest search after the models finish")
    parser.add_argument("--work-directory", type=Path, help="Where to unpack the photos temporarily")


def main(args) -> int:
    stopped = threading.Event()

    def stop(*_):
        if not stopped.is_set():
            print("Stopping. A search in progress still writes its report.", file=sys.stderr, flush=True)
        stopped.set()

    previous = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        worked = tune(
            args.archive,
            args.output,
            backend=args.backend,
            answers=args.answers,
            numbers=args.albums,
            without=frozenset(args.without),
            hours=args.hours,
            check=args.check,
            work_directory=args.work_directory,
            stopped=stopped,
        )
        return 0 if worked or not args.check else 1
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
