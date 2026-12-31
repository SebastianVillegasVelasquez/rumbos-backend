"""The closing suitcase: what a student chose to keep from the closing flow.
Students and editors (to try it) may call it. It answers 404 for a step that is
neither a keepsake of the course's closing flow nor a stop of its map, so nothing is revealed about what
exists, and it never records a result: passing stays the backend's word."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path

from app.contexts.access.api.dependencies import ScopedSession, student_route
from app.contexts.assessment.api.access import CallerDep, rate_limited
from app.contexts.assessment.api.suitcase_schemas import SuitcaseEmptied, SuitcaseOut
from app.contexts.assessment.application.suitcase import can_keep
from app.contexts.assessment.domain.errors import TrainerNotFoundError
from app.contexts.assessment.infrastructure.suitcase_repository import (
    SqlAlchemySuitcaseRepository,
)

router = APIRouter(
    prefix="/trainer/closing/suitcase",
    tags=["trainer"],
    dependencies=[Depends(student_route), Depends(rate_limited)],
)

StepKey = Annotated[str, Path(min_length=1, max_length=80)]


async def _out(session: ScopedSession, caller: CallerDep) -> dict[str, Any]:
    kept = await SqlAlchemySuitcaseRepository(session).keys(caller.sub)
    return {"items": [{"step_key": key, "kept_at": at} for key, at in kept]}


@router.get("", response_model=SuitcaseOut)
async def get_suitcase(session: ScopedSession, caller: CallerDep) -> Any:
    return await _out(session, caller)


@router.put("/{step_key}", response_model=SuitcaseOut)
async def keep(step_key: StepKey, session: ScopedSession, caller: CallerDep) -> Any:
    """Puts a step in the suitcase (idempotent) and answers with the whole bag."""
    if not await can_keep(session, caller, step_key):
        raise TrainerNotFoundError
    await SqlAlchemySuitcaseRepository(session).keep(
        caller.course_id, caller.sub, step_key
    )
    return await _out(session, caller)


@router.delete("", response_model=SuitcaseEmptied)
async def empty(session: ScopedSession, caller: CallerDep) -> Any:
    """Empties the caller's own suitcase in this course."""
    return {"removed": await SqlAlchemySuitcaseRepository(session).empty(caller.sub)}
