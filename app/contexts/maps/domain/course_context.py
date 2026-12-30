"""Which of a course's maps its exams and practice take their settings from."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.welcome.document import AssessmentStep


@dataclass(frozen=True)
class CourseContext:
    """The map a course's exam settings come from, and its activity bubbles."""

    settings: MapSettings
    activity_ids: tuple[int, ...]


def context_of_snapshot(snapshot: dict[str, Any]) -> CourseContext:
    """The settings and activity bubbles of one published map."""
    return CourseContext(
        MapSettings.model_validate(snapshot["settings"]),
        tuple(
            b["activityId"]
            for b in snapshot["bubbles"]
            if b.get("activityId") is not None
        ),
    )


def choose_context(found: Sequence[CourseContext]) -> CourseContext:
    """The map a course's closing and exam settings come from: the first that
    enables the assessments, else the first that enables the trainer, else all
    defaults (off). `found` is in level order."""
    for context in found:
        if context.settings.assessments.enabled:
            return context
    for context in found:
        if context.settings.trainer.enabled:
            return context
    return CourseContext(MapSettings(), ())


def has_final_step(settings: MapSettings) -> bool:
    closing = settings.closing
    return bool(
        closing
        and closing.enabled
        and any(
            isinstance(step, AssessmentStep) and step.purpose == "final"
            for step in closing.steps or []
        )
    )
