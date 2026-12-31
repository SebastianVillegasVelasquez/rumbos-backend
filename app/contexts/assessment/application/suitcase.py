"""Which steps of a course's closing flow can go in the suitcase.

A keepsake is a step the student takes home: a video, an HTML page, a PDF, a
Moodle activity, a quiz or the stamp. The greeting is nothing to keep, and the
exam is never kept on the client's say-so: the app shows it in the suitcase when
the exam attempts say it was passed. Keeping a quiz or the stamp says the student
went by it, not how it went. The suitcase holds a choice, not a result (D29).

It also remembers, as `stop:<cmid>`, the stops of the map whose badge was already
celebrated. The badge itself is Moodle's completion and is not stored.
"""

from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.contexts.assessment.application.assessment_service import Caller
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.welcome.document import (
    HtmlStep,
    MoodleActivityStep,
    PdfStep,
    QuizStep,
    StampStep,
    VideoStep,
)
from app.contexts.maps.infrastructure.course_map_repository import (
    SqlAlchemyCourseMapRepository,
)
from app.contexts.maps.infrastructure.publication_repository import (
    SqlAlchemyPublicationRepository,
)

KEEPSAKE_TYPES: tuple[type, ...] = (
    VideoStep,
    HtmlStep,
    PdfStep,
    MoodleActivityStep,
    QuizStep,
    StampStep,
)


def is_stop_of(step_key: str, activity_ids: Iterable[int]) -> bool:
    """Whether the key is the badge of one of these activities."""
    return step_key in {f"stop:{cmid}" for cmid in activity_ids}


def keepsake_keys_of(settings: Iterable[MapSettings]) -> set[str]:
    """The keys of every keepsake step of the enabled closing flows."""
    keys: set[str] = set()
    for item in settings:
        closing = item.closing
        if closing is None or not closing.enabled:
            continue
        keys.update(
            step.key for step in closing.steps or [] if isinstance(step, KEEPSAKE_TYPES)
        )
    return keys


async def can_keep(session: AsyncSession, caller: Caller, step_key: str) -> bool:
    """Whether the key is a keepsake or a stop of the caller's course, across its
    maps. Students see what is published; an editor in preview sees the drafts, and
    has no badges."""
    if caller.preview:
        maps = SqlAlchemyCourseMapRepository(session)
        found: list[MapSettings] = []
        for summary in await maps.list_for_course(caller.course_id):
            full = await maps.get_by_id(summary.id)
            if full:
                found.append(full.settings)
        return step_key in keepsake_keys_of(found)
    rows, _ = await SqlAlchemyPublicationRepository(session).list_published(
        caller.course_id, 100, 0
    )
    if step_key.startswith("stop:"):
        return is_stop_of(
            step_key,
            (
                bubble["activityId"]
                for r in rows
                for bubble in r.snapshot["bubbles"]
                if "activityId" in bubble
            ),
        )
    return step_key in keepsake_keys_of(
        MapSettings.model_validate(r.snapshot["settings"]) for r in rows
    )
