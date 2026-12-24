"""Search for the models and thresholds that leave the least correction work.

Works on counts only. The caller runs a setup on every album and returns what it got right.
"""

import math
import random
from collections.abc import Callable, Iterable, Sequence
from typing import NamedTuple, get_args

from startnummer.core.analysis_setup import MODELS, AnalysisSetup, FaceImageSize, Thresholds
from startnummer.core.comparison import PhotoOutcome

SHIRTS = ("shirt_similarity", "shirt_margin")
FACE_SIZES = get_args(FaceImageSize)
# Setups this close to the best are equal for practical purposes.
TOLERANCE = 1.005


class Counts(NamedTuple):
    """One setup on the approved photos of one album."""

    expected: int = 0  # people in the approved captions
    correct: int = 0
    missed: int = 0
    wrong: int = 0
    background: int = 0  # named, but excluded from the caption by the photographer
    review: int = 0
    failed: int = 0


class Costs(NamedTuple):
    """How much work a mistake causes, compared with adding a missed person."""

    wrong: float = 5.0
    missed: float = 1.0
    background: float = 0.5


DEFAULT_COSTS = Costs()


class Trial(NamedTuple):
    setup: AnalysisSetup
    albums: list[Counts]
    cost: float


def count(outcomes: Iterable[PhotoOutcome]) -> Counts:
    compared = [outcome for outcome in outcomes if outcome.correct is not None]
    return Counts(
        expected=sum(o.correct + o.missed for o in compared),
        correct=sum(o.correct for o in compared),
        missed=sum(o.missed for o in compared),
        wrong=sum(o.wrong for o in compared),
        background=sum(person.verdict is None for o in compared for person in o.people),
        review=sum(o.needs_review for o in compared),
        failed=sum(o.failed for o in compared),
    )


def total(albums: Iterable[Counts]) -> Counts:
    return Counts(*(sum(values) for values in zip(Counts(), *albums, strict=True)))


def cost(albums: Iterable[Counts], costs: Costs = DEFAULT_COSTS) -> float:
    """Correction work for every 100 people in the approved captions."""
    counts = total(albums)
    work = counts.wrong * costs.wrong + counts.missed * costs.missed + counts.background * costs.background
    return 100 * work / max(1, counts.expected)


def hold_out(events: Sequence[str], share: float = 0.25, seed: int = 1) -> set[int]:
    """Albums the search never sees. Albums of one event stay together, as they show the same people."""
    names = sorted(set(events))
    if len(names) < 4:
        return set()
    random.Random(seed).shuffle(names)
    held: set[int] = set()
    for name in names[: len(names) // 2]:
        if len(held) >= share * len(events):
            break
        held |= {index for index, event in enumerate(events) if event == name}
    return held


def family(setup: AnalysisSetup) -> tuple[str, str, str]:
    return setup.person_model.value, setup.face_model.value, setup.number_model.value


def commercial(setup: AnalysisSetup) -> bool:
    allowed = {model.id for model in MODELS if model.commercial_use}
    return set(family(setup)) <= allowed


def bounds(name: str) -> tuple[float, float]:
    rules = Thresholds.model_fields[name].metadata
    return (
        next(rule.ge for rule in rules if hasattr(rule, "ge")),
        next(rule.le for rule in rules if hasattr(rule, "le")),
    )


def distance(a: AnalysisSetup, b: AnalysisSetup) -> float:
    moved = 0.0
    for name in Thresholds.model_fields:
        low, high = bounds(name)
        moved += abs(getattr(a.thresholds, name) - getattr(b.thresholds, name)) / (high - low)
    return moved + 0.1 * ((a.face_image_size != b.face_image_size) + (a.number_image_size != b.number_image_size))


class Space(NamedTuple):
    """The values a search may choose."""

    face_sizes: Sequence[int]
    number_sizes: Sequence[int]
    shirts: bool  # only team matches use shirt colours

    def names(self):
        return [name for name in Thresholds.model_fields if self.shirts or name not in SHIRTS]

    def anywhere(self, setup: AnalysisSetup, rng: random.Random) -> AnalysisSetup:
        return self._with(setup, {name: rng.uniform(*bounds(name)) for name in self.names()}, rng, 1.0)

    def near(self, setup: AnalysisSetup, width: float, rng: random.Random) -> AnalysisSetup:
        names = self.names()
        # Few changes at a time find the way more reliably than moving everything.
        chosen = rng.sample(names, rng.choice((1, 1, 2, 3)))
        values = {}
        for name in chosen:
            low, high = bounds(name)
            values[name] = getattr(setup.thresholds, name) + rng.gauss(0, width * (high - low))
        return self._with(setup, values, rng, 0.1)

    def _with(self, setup, values, rng, resize):
        chosen = {}
        for name, value in values.items():
            low, high = bounds(name)
            value = min(high, max(low, value))
            chosen[name] = round(value) if name == "face_height" else round(value, 2)
        update = {"thresholds": setup.thresholds.model_copy(update=chosen)}
        if rng.random() < resize:
            update["face_image_size"] = rng.choice(self.face_sizes)
        if rng.random() < resize:
            update["number_image_size"] = rng.choice(self.number_sizes)
        return setup.model_copy(update=update)


def _key(setup: AnalysisSetup):
    return (
        *family(setup),
        setup.face_image_size,
        setup.number_image_size,
        *setup.thresholds.model_dump().values(),
    )


def search(
    starts: Sequence[AnalysisSetup],
    space: Space,
    measure: Callable[[list[AnalysisSetup]], list[list[Counts] | None]],
    *,
    costs: Costs = DEFAULT_COSTS,
    explore: int = 100,
    refine: int = 40,
    out_of_time: Callable[[], bool] = lambda: False,
    report: Callable[[str], None] = lambda message: None,
    seed: int = 1,
) -> dict[tuple[str, str, str], Trial]:
    """Tune every combination of models on its own; the best trial of each."""
    rng = random.Random(seed)
    trials: dict[tuple, Trial] = {}
    asked = set()

    def run(setups):
        new = []
        for setup in setups:
            if _key(setup) not in asked:
                asked.add(_key(setup))
                new.append(setup)
        for setup, albums in zip(new, measure(new) if new else [], strict=True):
            if albums is not None:
                trials[_key(setup)] = Trial(setup, albums, cost(albums, costs))

    def of(start):
        return sorted((t for t in trials.values() if family(t.setup) == family(start)), key=lambda t: t.cost)

    # The starting values first, so even an interrupted search can compare every combination.
    run(starts)
    starts = [start for start in starts if of(start)]
    for index, start in enumerate(starts):
        if out_of_time():
            break
        wide = [space.near(start, 0.2, rng) for _ in range(explore // 2)]
        run([*wide, *(space.anywhere(start, rng) for _ in range(explore - len(wide)))])
        report(f"Explored {index + 1} of {len(starts)} combinations")
    width, rounds = 0.15, 0
    while width > 0.01 and not out_of_time():
        for start in starts:
            if out_of_time():
                break
            leaders = of(start)[:4]
            run([space.near(rng.choice(leaders).setup, width, rng) for _ in range(refine)])
        width *= 0.7
        rounds += 1
        if trials:
            report(f"Refined {rounds} times, {len(trials)} attempts, cost {min(t.cost for t in trials.values()):.1f}")
    return {family(start): _settle(of(start), start) for start in starts}


def _settle(ranked: Sequence[Trial], start: AnalysisSetup) -> Trial:
    """Of practically equal trials, the one closest to the starting values: less likely to be luck."""
    good = [trial for trial in ranked if trial.cost <= ranked[0].cost * TOLERANCE]
    return min(good, key=lambda trial: distance(trial.setup, start))


def difference(
    ours: Sequence[Counts],
    theirs: Sequence[Counts],
    events: Sequence[str],
    costs: Costs = DEFAULT_COSTS,
    *,
    draws: int = 2000,
    seed: int = 1,
) -> tuple[float, float, float]:
    """Change in cost, with the range that 90% of random selections of these events give."""
    names = sorted(set(events))
    members = {name: [i for i, event in enumerate(events) if event == name] for name in names}
    rng = random.Random(seed)
    changes = []
    for _ in range(draws):
        chosen = [i for name in rng.choices(names, k=len(names)) for i in members[name]]
        changes.append(cost([ours[i] for i in chosen], costs) - cost([theirs[i] for i in chosen], costs))
    changes.sort()
    return (
        cost(ours, costs) - cost(theirs, costs),
        changes[math.floor(0.05 * draws)],
        changes[math.ceil(0.95 * draws) - 1],
    )
