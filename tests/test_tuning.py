"""The search for good settings, and the unattended command around it."""

import argparse
import csv
import json
import random
import threading
from dataclasses import replace

import psutil
import pytest

from startnummer.adapters.face.similarity import FacePairs
from startnummer.core.analysis_setup import AnalysisSetup, FaceModel, NumberModel, Thresholds
from startnummer.core.comparison import Reference, photo_outcome
from startnummer.core.enums import Source, Sport
from startnummer.core.identity import FaceItem
from startnummer.core.models import Athlete, Confident, Subject
from startnummer.core.record import AnalysisRecord
from startnummer.core.sports import get
from startnummer.core.tuning import Costs, Counts, Space, commercial, cost, count, difference, hold_out, search

SPACE = Space((640, 960, 1280), (1600, 2500, 4000), False)


def landscape(setup):
    """Best at a face similarity of 0.55, a number confidence of 0.7, and 1280 pixels."""
    values = setup.thresholds
    work = 400 * abs(values.face_similarity - 0.55) + 300 * abs(values.number_confidence - 0.7)
    work += {640: 60, 960: 20, 1280: 0}[setup.face_image_size]
    work += {FaceModel.BUFFALO_L: 0, FaceModel.YUNET_AURAFACE: 10, FaceModel.YUNET_SFACE: 40}[setup.face_model]
    missed = min(1000, 50 + round(work))
    return Counts(expected=1000, correct=1000 - missed, missed=missed)


def test_search_finds_the_best_values_of_every_combination():
    starts = [AnalysisSetup().using(face_model=model) for model in FaceModel]
    best = search(starts, SPACE, lambda setups: [[landscape(setup)] * 3 for setup in setups])
    assert len(best) == 3
    for trial in best.values():
        assert trial.setup.face_image_size == 1280
        assert abs(trial.setup.thresholds.face_similarity - 0.55) <= 0.02
        assert abs(trial.setup.thresholds.number_confidence - 0.7) <= 0.02
        # Values without any effect stay where they were.
        assert trial.setup.thresholds.shirt_similarity == Thresholds().shirt_similarity
        AnalysisSetup.model_validate(trial.setup.model_dump())  # can be saved
    ranked = sorted(best.values(), key=lambda trial: trial.cost)
    assert [trial.setup.face_model for trial in ranked] == ["buffalo_l", "yunet-auraface", "yunet-sface"]
    assert not commercial(ranked[0].setup)


def test_search_stops_in_time_but_always_tries_every_combination():
    starts = [AnalysisSetup().using(number_model=model) for model in NumberModel]
    tried = []

    def measure(setups):
        tried.extend(setups)
        return [[landscape(setup)] for setup in setups]

    assert len(search(starts, SPACE, measure, out_of_time=lambda: True)) == 2
    assert len(tried) == 2


def test_a_combination_that_cannot_run_is_left_out():
    starts = [AnalysisSetup().using(face_model=model) for model in FaceModel]
    best = search(
        starts,
        SPACE,
        lambda setups: [None if s.face_model == "yunet-sface" else [landscape(s)] for s in setups],
        explore=4,
        refine=2,
    )
    assert {key[1] for key in best} == {"buffalo_l", "yunet-auraface"}


def test_albums_of_one_event_stay_on_the_same_side():
    events = [f"meet {index // 3}" for index in range(30)]
    held = hold_out(events)
    assert 8 <= len(held) <= 12 and held == hold_out(events)
    assert not {events[i] for i in held} & {events[i] for i in range(30) if i not in held}
    assert hold_out(["one", "two", "three"]) == set()


def test_costs_weigh_mistakes_and_a_difference_shows_its_uncertainty():
    counts = [Counts(expected=100, correct=90, missed=10, wrong=2, background=4)]
    assert cost(counts) == 10 + 2 * 5 + 4 * 0.5
    assert cost(counts, Costs(1, 1, 0)) == 12
    worse = [Counts(expected=100, correct=80, missed=20)] * 8
    better = [Counts(expected=100, correct=95, missed=5)] * 8
    events = [str(index) for index in range(8)]
    change, low, high = difference(better, worse, events)
    assert change == low == high == -15
    rng = random.Random(3)
    noisy = [Counts(expected=100, missed=20 + rng.choice((-9, 9))) for _ in events]
    _, low, high = difference(noisy, worse, events)
    assert low < 0 < high


def test_excluded_people_are_counted_apart_from_wrong_ones():
    alex, sam, kim = (Athlete(name=name, bib=str(i)) for i, name in enumerate(("Alex", "Sam", "Kim")))
    record = AnalysisRecord(
        owner_id="0" * 32, album_id="0" * 32, content_hash="sha256:" + "0" * 64, event=get(Sport.ATHLETICS).new_event()
    )
    record.subjects = [
        Subject(athlete=Confident(value=a, confidence=1, source=Source.MANUAL)) for a in (alex, sam, kim)
    ]
    outcome = photo_outcome(record, Reference([alex], [sam]), 0.8)
    alone = photo_outcome(record, None, 0.8)
    counts = count([outcome, alone])
    assert (counts.expected, counts.correct, counts.wrong, counts.background) == (1, 1, 1, 1)


def test_forgetting_embeddings_keeps_the_same_pairs():
    rng = random.Random(5)
    faces = [(index // 2, [rng.gauss(0, 1) for _ in range(4)]) for index in range(30)]
    pairs = FacePairs(faces, 0.2)
    items = [FaceItem(index, photo, [embedding]) for index, (photo, embedding) in enumerate(faces)]
    before = pairs(items, 0.4)
    placeholders = pairs.forget_embeddings()
    assert before
    assert before == pairs([item._replace(embeddings=[p]) for item, p in zip(items, placeholders, strict=True)], 0.4)
    assert all(len(placeholder) == 1 for placeholder in placeholders)


# --- The command, with a real backup and real child processes ---

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from startnummer.app import tune as command  # noqa: E402
from startnummer.app.backup import backup  # noqa: E402
from startnummer.app.manage import migrate  # noqa: E402, F401
from startnummer.app.worker import Worker  # noqa: E402
from startnummer.core.batch import WorkflowError  # noqa: E402
from tests.model_test_fixture import FACE_MARKER  # noqa: E402
from tests.test_workflow import Detector, Faces, Ocr, import_batch  # noqa: E402
from tests.test_workflow import environment as environment  # noqa: E402
from tests.tune_fixture import load, load_broken  # noqa: E402


@pytest.fixture
def archive(environment, tmp_path):
    """Five reviewed albums of different events, one without approvals."""
    service, _ = environment
    owner = service.settings.owner_id
    for number in range(6):
        batch = import_batch(service)
        with service.store.transaction(owner) as session:
            loaded = service.store.load(session, owner, batch.album.id, lock=True)
            loaded.album.name = f"Secret album {number}"
            loaded.album.meet_name = f"Secret meet {number}"
            service.store.save(session, loaded)
        if number == 5:
            continue
        service.analyze(owner, batch.album.id)
        worker = Worker(service.store, service.blobs, service.sessions, Detector(), Ocr(), Faces())
        assert worker.run_once()
        photo = service.store.get(owner, batch.album.id).photos[0]
        service.approve_photo(owner, batch.album.id, photo.id, photo.revision)
    target = tmp_path / "albums.snbak"
    backup(service.store, replace(service.settings, username="photographer"), target)
    return target


def run(archive, output, tmp_path, **changes):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    options = dict(load=load, explore=4, refine=2, work_directory=work)
    result = command.tune(archive, output, **{**options, **changes})
    assert list(work.iterdir()) == []  # The unpacked photos are gone.
    assert not [
        p for p in psutil.Process().children(recursive=True) if "multiprocessing.spawn" in " ".join(p.cmdline())
    ]
    return result


def test_tunes_on_a_backup_and_writes_a_report_without_names(archive, tmp_path):
    output = tmp_path / "report"
    assert run(archive, output, tmp_path) is False  # rtmo-m cannot run, the others are still tuned
    report = (output / "report.md").read_text()
    for private in ("Secret", "Alex", "original.jpg", str(FACE_MARKER)):
        assert private not in report + (output / "report.json").read_text()
    assert "RTMO-m could not run" in report and "1 albums were skipped" in report
    assert "Best result allowing commercial use" in report and "Final check" in report
    data = json.loads((output / "report.json").read_text())
    for chosen in data["setups"].values():
        AnalysisSetup.model_validate(chosen["setup"])
        assert len(chosen["albums"]) == 5
    current, best = data["setups"]["Your current setup"], data["setups"]["Best result"]
    assert sum(album["missed"] for album in current["albums"]) == 5  # the small model is too unsure
    assert sum(album["missed"] for album in best["albums"]) == 0
    albums = (output / "albums.csv").read_text(encoding="utf-8-sig")
    assert "Secret album 0" in albums and "skipped,Secret album 5" in albums
    assert (output / "albums.csv").stat().st_mode & 0o077 == 0


def test_uses_only_the_selected_albums_and_keeps_their_numbers(archive, tmp_path):
    output = tmp_path / "report"
    run(archive, output, tmp_path, numbers={2, 4, 5})
    data = json.loads((output / "report.json").read_text())
    assert data["albums"] == [2, 4, 5]
    assert all(len(chosen["albums"]) == 3 for chosen in data["setups"].values())
    report = (output / "report.md").read_text()
    assert "| 5 | Tuning |" in report and "| 1 | Tuning |" not in report
    assert "2 albums were left out by your selection" in report
    albums = list(csv.DictReader((output / "albums.csv").open(encoding="utf-8-sig")))
    assert [row["used"] for row in albums] == ["no", "yes", "no", "yes", "yes", "no"]
    with pytest.raises(WorkflowError, match="number 6"):
        run(archive, output, tmp_path, numbers={1, 6})


def test_leaves_out_unwanted_models(archive, tmp_path, capsys):
    output = tmp_path / "report"
    assert run(archive, output, tmp_path, without=frozenset({"rtmo-m", "ppocrv6-medium"})) is True
    assert "Model 6 of 6" in capsys.readouterr().out
    report = (output / "report.md").read_text()
    assert "RTMO-s" in report and "RTMO-m" not in report and "PP-OCRv6 medium" not in report
    with pytest.raises(WorkflowError, match="at least one model"):
        run(archive, output, tmp_path, without=frozenset({"ppocrv6-small", "ppocrv6-medium"}))


def test_reads_an_album_selection():
    assert command.album_numbers("1, 3,15-17") == {1, 3, 15, 16, 17}
    for wrong in ("", "0", "3-1", "1,,2", "one", "-3", "2-"):
        with pytest.raises(argparse.ArgumentTypeError):
            command.album_numbers(wrong)


def test_check_tries_every_model_quickly(archive, tmp_path, capsys):
    assert run(archive, tmp_path / "report", tmp_path, check=True) is False
    printed = capsys.readouterr().out
    assert "RTMO-m" in printed and "Failed" in printed
    assert not (tmp_path / "report/report.md").exists()
    assert "Secret album 0" in (tmp_path / "report/albums.csv").read_text(encoding="utf-8-sig")


def test_a_model_that_reads_no_photo_counts_as_failed(archive, tmp_path, capsys):
    assert run(archive, tmp_path / "report", tmp_path, check=True, load=load_broken) is False
    assert "Could not read any photo" in capsys.readouterr().out


def test_stopping_early_removes_everything(archive, tmp_path):
    stopped = threading.Event()
    stopped.set()
    with pytest.raises(WorkflowError, match="Stopped"):
        run(archive, tmp_path / "report", tmp_path, stopped=stopped)


def test_answers_correct_the_reference(archive, tmp_path):
    with command.TemporaryDirectory() as directory:
        plans, _, _ = command.unpack(archive, command.Path(directory), {})
    photo_id = plans[0].photos[0][0]
    path = tmp_path / "check-these.csv"

    def answer(value, name="Alex Example", delimiter=","):
        with path.open("w", newline="") as target:
            rows = csv.writer(target, delimiter=delimiter)
            rows.writerow(["answer", "name", "number", "photo_id"])
            rows.writerow([value, name, "12", photo_id])
        return command._answers(path)

    with command.TemporaryDirectory() as directory:
        changed, _, _ = command.unpack(archive, command.Path(directory), answer("background"))
    assert [a.name for a in changed[0].references[0].ignored] == ["Alex Example"]
    assert answer("") == answer("wrong") == {}
    assert answer("caption", delimiter=";") == answer("caption") != {}
    with pytest.raises(WorkflowError, match="Unknown answer"):
        answer("maybe")
