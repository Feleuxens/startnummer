"""Running events: races come from the album instead of a fixed discipline list."""

from collections.abc import Sequence
from typing import Literal

from startnummer.core.enums import Source, Sport
from startnummer.core.models import Confident, Race, RankingKind, SportEvent, Subject
from startnummer.core.sports.base import SportBase, register

NO_EVENT = "no_event"  # an explicit decision, unlike an undetermined race
ENTRY_CONFIDENCE = 0.9


class RunningEvent(SportEvent):
    sport: Literal[Sport.RUNNING] = Sport.RUNNING
    discipline: Confident[str] | None = None  # a race ID from the album, or NO_EVENT
    placing: RankingKind | None = None  # the ranking to include in the caption


def race_label(event: RunningEvent, races: Sequence[Race]) -> str | None:
    if event.discipline is None:
        return None
    return next((race.label for race in races if race.id == event.discipline.value), None)


class RunningModule(SportBase):
    sport = Sport.RUNNING

    def new_event(self) -> RunningEvent:
        return RunningEvent()

    def resolve(self, event: RunningEvent, subjects: list[Subject]) -> RunningEvent:
        """Suggest the one race all matched people entered."""
        if event.discipline is not None:
            return event
        entered = [
            set(s.athlete.value.entered_events) for s in subjects if s.athlete and s.athlete.value.entered_events
        ]
        common = set.intersection(*entered) if entered else set()
        if len(common) != 1:
            return event
        discipline = Confident[str](
            value=common.pop(),
            confidence=ENTRY_CONFIDENCE,
            source=Source.ROSTER,
            note="resolved from competition entries",
        )
        return event.model_copy(update={"discipline": discipline})


register(RunningModule())
