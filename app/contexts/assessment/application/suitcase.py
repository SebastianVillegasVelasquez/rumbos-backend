"""Which steps of a course's closing flow can go in the suitcase.

A keepsake is a step the student takes home: a video, an HTML page, a PDF or a
Moodle activity. An exam, a quiz and the stamp are not: their outcome is the
backend's word (the exam attempts) or Moodle's, so they are never kept on the
client's say-so. The suitcase therefore holds a choice, not a result (D29).
"""

from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.contexts.assessment.application.assessment_service import Caller
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.welcome.document import (
    HtmlStep,
    MoodleActivityStep,
    PdfStep,
    VideoStep,
)
from app.contexts.maps.infrastructure.course_map_repository import (
    SqlAlchemyCourseMapRepository,
)
from app.contexts.maps.infrastructure.publication_repository import (
    SqlAlchemyPublicationRepository,
)

KEEPSAKE_TYPES: tuple[type, ...] = (VideoStep, HtmlStep, PdfStep, MoodleActivityStep)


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


async def course_keepsake_keys(session: AsyncSession, caller: Caller) -> set[str]:
    """The keepsake keys of the caller's course, across its maps. Students see
    what is published; an editor in preview sees the drafts."""
    if caller.preview:
        maps = SqlAlchemyCourseMapRepository(session)
        found: list[MapSettings] = []
        for summary in await maps.list_for_course(caller.course_id):
            full = await maps.get_by_id(summary.id)
            if full:
                found.append(full.settings)
        return keepsake_keys_of(found)
    rows, _ = await SqlAlchemyPublicationRepository(session).list_published(
        caller.course_id, 100, 0
    )
    return keepsake_keys_of(
        MapSettings.model_validate(r.snapshot["settings"]) for r in rows
    )
