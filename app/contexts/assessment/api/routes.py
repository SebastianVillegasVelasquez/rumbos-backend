"""The native exam (check-in and final): contract v2, section B.

Students and editors (in preview) may call it; it answers from the settings of
the caller's own course, and 404 when the feature is off there.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from app.contexts.access.api.dependencies import (
    ScopedSession,
    editor_route,
    student_route,
)
from app.contexts.assessment.api.access import (
    CallerDep,
    ClockDep,
    CourseContextDep,
    CourseSettingsDep,
    rate_limited,
)
from app.contexts.assessment.api.schemas import (
    AssessmentFormEntry,
    AssessmentList,
    AttemptStarted,
    ClosingEligibility,
    ClosingStatus,
    Result,
    SaveAck,
    SaveAnswers,
    SectionRead,
)
from app.contexts.assessment.application.assessment_service import AssessmentService
from app.contexts.assessment.application.closing_service import ClosingService
from app.contexts.assessment.application.eligibility_service import EligibilityService
from app.contexts.assessment.infrastructure.assessment_repository import (
    SqlAlchemyAssessmentRepository,
)
from app.contexts.assessment.infrastructure.completion import (
    CompletionProvider,
    get_completion_provider,
)
from app.contexts.lessons.api.dependencies import CatalogDep
from app.contexts.maps.domain.course_context import has_final_step
from app.contexts.moodle.api.dependencies import get_contents_provider
from app.contexts.moodle.domain.client import CourseContentsProvider
from app.contexts.results.application.deliver_now import (
    PortOpener,
    deliver_now,
    open_port,
)
from app.core.config import Settings, get_settings
from app.core.paths import API_PREFIX

router = APIRouter(
    prefix="/trainer",
    tags=["trainer"],
    dependencies=[Depends(student_route), Depends(rate_limited)],
)


# Editors only, kept apart so every route declares exactly one access level.
editor_router = APIRouter(
    prefix="/trainer",
    tags=["trainer"],
    dependencies=[Depends(editor_route), Depends(rate_limited)],
)


def audio_url(audio_id: str, version: str) -> str:
    return f"{API_PREFIX}/trainer/audio/{audio_id}?v={version}"


def get_service(
    session: ScopedSession,
    catalog: CatalogDep,
    settings: CourseSettingsDep,
    caller: CallerDep,
    clock: ClockDep,
    app_settings: Annotated[Settings, Depends(get_settings)],
) -> AssessmentService:
    return AssessmentService(
        SqlAlchemyAssessmentRepository(session),
        catalog,
        settings.assessments,
        caller,
        clock,
        serve_drafts=app_settings.trainer_serve_drafts or caller.preview,
        audio_url=audio_url,
        issuer=app_settings.passback_issuer,
        # Transitional (D53): only a map whose closing flow holds the final
        # exam step moves the exam out of the trainer list. `observe` shows the
        # same journey as `enforce`, so it moves it too.
        hide_final=app_settings.closing_gate_mode != "off" and has_final_step(settings),
    )


ServiceDep = Annotated[AssessmentService, Depends(get_service)]


def get_port_opener() -> PortOpener:
    """How a submission reaches Moodle. Tests override it."""
    return open_port


def get_delivery(
    request: Request,
    clock: ClockDep,
    app_settings: Annotated[Settings, Depends(get_settings)],
    opener: Annotated[PortOpener, Depends(get_port_opener)],
) -> Callable[[uuid.UUID], Awaitable[None]]:
    async def deliver(attempt_id: uuid.UUID) -> None:
        await deliver_now(
            request.app.state.db_engine, app_settings, attempt_id, clock(), opener
        )

    return deliver


DeliveryDep = Annotated[Callable[[uuid.UUID], Awaitable[None]], Depends(get_delivery)]


def get_closing_service(
    context: CourseContextDep,
    caller: CallerDep,
    service: ServiceDep,
    contents: Annotated[CourseContentsProvider, Depends(get_contents_provider)],
    completion: Annotated[CompletionProvider, Depends(get_completion_provider)],
    app_settings: Annotated[Settings, Depends(get_settings)],
) -> ClosingService:
    return ClosingService(
        context,
        caller,
        service,
        contents,
        completion,
        mode=app_settings.closing_gate_mode,
    )


ClosingDep = Annotated[ClosingService, Depends(get_closing_service)]


def get_eligibility_service(
    context: CourseContextDep,
    caller: CallerDep,
    service: ServiceDep,
    contents: Annotated[CourseContentsProvider, Depends(get_contents_provider)],
    completion: Annotated[CompletionProvider, Depends(get_completion_provider)],
) -> EligibilityService:
    return EligibilityService(context, caller, service, contents, completion)


EligibilityDep = Annotated[EligibilityService, Depends(get_eligibility_service)]


@editor_router.get("/assessments/forms", response_model=list[AssessmentFormEntry])
async def list_forms(catalog: CatalogDep) -> Any:
    """Editors only, read-only: every exam form in the deployed content with its
    language, level, purpose and publication state, drafts included, so a map
    can be configured before the form is published (saving it only warns).
    Ordered by id."""
    forms = [
        {
            "id": form.form_id,
            "title": form.title,
            "language": form.language,
            "level": form.level,
            "purpose": form.purpose,
            "publication_state": form.status,
        }
        for pack in catalog.packs.values()
        for form in pack.forms.values()
    ]
    return sorted(forms, key=lambda f: f["id"])


@router.get(
    "/assessments", response_model=AssessmentList, response_model_exclude_unset=True
)
async def list_assessments(service: ServiceDep) -> Any:
    return await service.overview()


@router.get("/closing", response_model=ClosingStatus)
async def closing_status(closing: ClosingDep) -> Response:
    """Whether the final exam of the closing flow may be started, why not, how
    much SCORM content is done, and the exam's own state. A course without a
    closing flow answers `available: false, reason: not_enabled`.

    With `CLOSING_GATE_MODE=enforce` or `observe` it also carries `outcome`:
    the check-in's outcome, the final's status (`required`, `locked`,
    `not_required_passed_checkin`, `passed` or `exhausted`) and whether the
    SCORM condition is met. Read `outcome.final.status` for the journey, never
    `final.state`. In `observe` the server does not check the content:
    `scorm_gate` is `{satisfied: null, reason: not_checked}`. With `off` the
    `outcome` key is absent and the answer is exactly what it was before it
    existed."""
    body = ClosingStatus.model_validate(await closing.availability())
    return JSONResponse(
        body.model_dump(
            mode="json", exclude=None if body.outcome is not None else {"outcome"}
        )
    )


@router.get("/closing/eligibility", response_model=ClosingEligibility)
async def closing_eligibility(
    eligibility: EligibilityDep, clock: ClockDep, fresh: bool = False
) -> Response:
    """Whether to offer the student the closing flow now. Derived on every call
    (see `ClosingEligibility`), whatever `CLOSING_GATE_MODE` is, and read-only.
    It is a separate route from `/closing` because it asks Moodle, which the
    `observe` and `off` answers of `/closing` must never do. Never cached by
    the browser."""
    result = await eligibility.evaluate(fresh=fresh)
    body = ClosingEligibility(
        state=result.state,
        remaining_count=result.remaining_count,
        evaluated_at=clock(),
    )
    return JSONResponse(
        body.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.post(
    "/assessments/{purpose}/attempts",
    response_model=AttemptStarted,
    status_code=status.HTTP_201_CREATED,
)
async def start_attempt(
    purpose: str, service: ServiceDep, closing: ClosingDep, response: Response
) -> Any:
    """201 for a new attempt; 200 with the attempt already in progress.

    The final exam first passes the closing gate (409 `closing_not_available`,
    or the existing `no_attempts_left`); the check-in is not gated. With
    `CLOSING_GATE_MODE=observe` the gate refuses only an exam already passed
    and attempts used up."""
    if purpose == "final":
        await closing.guard_final_start()
    started, created = await service.start(purpose)
    if not created:
        response.status_code = status.HTTP_200_OK
    return started


@router.get("/attempts/{attempt_id}/sections/{key}", response_model=SectionRead)
async def get_section(attempt_id: uuid.UUID, key: str, service: ServiceDep) -> Any:
    return await service.section(attempt_id, key)


@router.put("/attempts/{attempt_id}/answers", response_model=SaveAck)
async def save_answers(
    attempt_id: uuid.UUID, body: SaveAnswers, service: ServiceDep
) -> Any:
    return await service.save(
        attempt_id, [(a.item_id, a.response) for a in body.answers]
    )


@router.post("/attempts/{attempt_id}/submit", response_model=Result)
async def submit_attempt(
    attempt_id: uuid.UUID, service: ServiceDep, deliver: DeliveryDep
) -> Any:
    result = await service.submit(attempt_id)
    if result["sync"]["state"] != "pending":
        return result
    # Moodle is told before the student is answered, so `sync` can already say so.
    await deliver(attempt_id)
    return await service.result(attempt_id)


@router.get("/attempts/{attempt_id}/result", response_model=Result)
async def get_result(attempt_id: uuid.UUID, service: ServiceDep) -> Any:
    return await service.result(attempt_id)
