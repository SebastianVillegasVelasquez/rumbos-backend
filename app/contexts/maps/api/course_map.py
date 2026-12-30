import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError

from app.contexts.access.api.dependencies import (
    PrincipalDep,
    ScopedSession,
    editor_route,
    moodle_source_route,
)
from app.contexts.access.infrastructure.tenant_repository import (
    SqlAlchemyTenantRepository,
)
from app.contexts.lessons.api.dependencies import CatalogDep
from app.contexts.lessons.domain.catalog import Catalog
from app.contexts.maps.api.preconditions import IfMatch, parse_if_match, set_etag
from app.contexts.maps.application.course_map_service import CourseMapService
from app.contexts.maps.application.resolution_service import MapResolutionService
from app.contexts.maps.application.settings_check import (
    error_entry,
    trainer_settings_check,
)
from app.contexts.maps.domain.activity import ActivityRead
from app.contexts.maps.domain.bubble import (
    BubbleCreate,
    BubbleOrdered,
    BubbleOrderUpdate,
    BubbleRead,
    BubbleUpdate,
)
from app.contexts.maps.domain.course_map import (
    AppearanceSaved,
    AppearanceUpdate,
    CourseMapCreate,
    CourseMapList,
    CourseMapOrdered,
    CourseMapOrderUpdate,
    CourseMapRead,
    CourseMapUpdate,
    SettingsWarning,
)
from app.contexts.maps.domain.errors import TrainerSettingsInvalidError
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.resolved import ResolvedMap
from app.contexts.maps.domain.view3d.bindings import View3dUpdate
from app.contexts.maps.infrastructure.bubble_repository import (
    SqlAlchemyBubbleRepository,
)
from app.contexts.maps.infrastructure.course_map_repository import (
    SqlAlchemyCourseMapRepository,
)
from app.contexts.maps.infrastructure.publication_repository import (
    SqlAlchemyPublicationRepository,
)
from app.contexts.maps.infrastructure.skin_repository import SqlAlchemySkinRepository
from app.contexts.maps.infrastructure.view3d_repository import (
    SqlAlchemyView3dRepository,
)
from app.contexts.moodle.api.dependencies import (
    get_contents_provider,
    get_moodle_client,
)
from app.contexts.moodle.domain.client import CourseContentsProvider, MoodleClient
from app.contexts.multimedia.api.routes import get_asset_storage
from app.contexts.multimedia.domain.storage import AssetStorage
from app.contexts.multimedia.infrastructure.asset_repository import (
    SqlAlchemyAssetRepository,
)
from app.exceptions import CourseMapNotFoundError

router = APIRouter(
    prefix="/course-maps",
    tags=["course-maps"],
    dependencies=[Depends(editor_route)],
)


def get_course_map_service(
    session: ScopedSession,
    moodle: Annotated[MoodleClient, Depends(get_moodle_client)],
    principal: PrincipalDep,
    storage: Annotated[AssetStorage, Depends(get_asset_storage)],
) -> CourseMapService:
    return CourseMapService(
        SqlAlchemyCourseMapRepository(session),
        SqlAlchemyBubbleRepository(session),
        moodle,
        SqlAlchemySkinRepository(session),
        SqlAlchemyAssetRepository(session),
        SqlAlchemyPublicationRepository(session),
        SqlAlchemyView3dRepository(session),
        tenants=SqlAlchemyTenantRepository(session),
        tenant_id=principal.tenant_id,
        storage=storage,
    )


def get_resolution_service(
    session: ScopedSession,
    contents: Annotated[CourseContentsProvider, Depends(get_contents_provider)],
) -> MapResolutionService:
    return MapResolutionService(
        SqlAlchemyCourseMapRepository(session),
        SqlAlchemyBubbleRepository(session),
        contents,
    )


def check_trainer_settings(
    settings: MapSettings, catalog: Catalog
) -> list[SettingsWarning]:
    """Raises the 422 for a problem; returns the warnings of a save that goes
    through (content that exists but is not published yet)."""
    check = trainer_settings_check(settings, catalog)
    if check.problems:
        raise TrainerSettingsInvalidError(check.problems)
    return [SettingsWarning(**error_entry(w)) for w in check.warnings]


ServiceDep = Annotated[CourseMapService, Depends(get_course_map_service)]
ResolutionServiceDep = Annotated[MapResolutionService, Depends(get_resolution_service)]


@router.get("", response_model=CourseMapList)
async def list_course_maps(
    service: ServiceDep,
    moodle_course_id: Annotated[int | None, Query(alias="moodleCourseId")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 24,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CourseMapList:
    return await service.list_course_maps(
        moodle_course_id=moodle_course_id, q=q, limit=limit, offset=offset
    )


@router.post("", response_model=CourseMapRead, status_code=status.HTTP_201_CREATED)
async def create_course_map(
    data: CourseMapCreate,
    service: ServiceDep,
    response: Response,
) -> CourseMapRead:
    created = await service.create_course_map(data)
    set_etag(response, created.revision)
    return created


@router.put("/order", response_model=CourseMapOrdered)
async def reorder_course_maps(
    data: CourseMapOrderUpdate, service: ServiceDep, principal: PrincipalDep
) -> CourseMapOrdered:
    if not principal.can_see_course(data.moodle_course_id):
        raise CourseMapNotFoundError(data.moodle_course_id)
    return await service.reorder_course_maps(data)


@router.get("/{course_map_id}", response_model=CourseMapRead)
async def get_course_map(
    course_map_id: uuid.UUID, service: ServiceDep, response: Response
) -> CourseMapRead:
    course_map = await service.get_course_map(course_map_id)
    set_etag(response, course_map.revision)
    return course_map


@router.patch("/{course_map_id}", response_model=CourseMapRead)
async def update_course_map(
    course_map_id: uuid.UUID,
    data: CourseMapUpdate,
    service: ServiceDep,
    response: Response,
    revision: IfMatch,
) -> CourseMapRead:
    """Needs `If-Match: "<revision>"` (428 without, 412 when stale)."""
    updated = await service.update_course_map(course_map_id, data, revision)
    set_etag(response, updated.revision)
    return updated


@router.put("/{course_map_id}/appearance", response_model=AppearanceSaved)
async def update_appearance(
    course_map_id: uuid.UUID,
    data: AppearanceUpdate,
    service: ServiceDep,
    response: Response,
    revision: IfMatch,
    catalog: CatalogDep,
) -> AppearanceSaved:
    """Needs `If-Match: "<revision>"` (428 without, 412 when stale). 422
    `trainer_settings_invalid` with `errors[{path, rule, message_key}]`; a save
    that names content which is not published yet succeeds with `warnings`."""
    warnings = check_trainer_settings(data.settings, catalog)
    updated = await service.update_appearance(course_map_id, data, revision)
    set_etag(response, updated.revision)
    return AppearanceSaved.model_validate(
        {**updated.model_dump(), "warnings": warnings}
    )


async def require_request_body(request: Request) -> None:
    """422 when the request has no body at all.

    FastAPI reads a JSON `null` body as "missing", so `view3d` declares its body
    optional (`null` removes the 3D view); this keeps a request that merely
    forgot its body from doing that.
    """
    if not (await request.body()).strip():
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body",), "msg": "Field required"}]
        )


@router.put(
    "/{course_map_id}/view3d",
    response_model=CourseMapRead,
    dependencies=[Depends(require_request_body)],
)
async def update_view3d(
    course_map_id: uuid.UUID,
    service: ServiceDep,
    response: Response,
    revision: IfMatch,
    data: Annotated[View3dUpdate | None, Body()] = None,
) -> CourseMapRead:
    """Replaces the 3D scene and its zone bindings; a `null` body removes the
    3D view. Needs `If-Match: "<revision>"` (428 without, 412 when stale);
    422 `scene_unknown` / `zone_out_of_range` / `duplicate_zone` /
    `duplicate_bubble` / `bubble_not_in_map`."""
    updated = await service.update_view3d(course_map_id, data, revision)
    set_etag(response, updated.revision)
    return updated


@router.delete("/{course_map_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_course_map(course_map_id: uuid.UUID, service: ServiceDep) -> Response:
    await service.delete_course_map(course_map_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{course_map_id}/activities",
    response_model=list[ActivityRead],
    dependencies=[Depends(moodle_source_route)],
)
async def list_activities(
    course_map_id: uuid.UUID,
    service: ServiceDep,
    include_hidden: Annotated[bool, Query(alias="includeHidden")] = False,
    only_section: Annotated[bool, Query(alias="onlySection")] = False,
) -> list[ActivityRead]:
    return await service.list_activities(
        course_map_id, include_hidden=include_hidden, only_section=only_section
    )


@router.get(
    "/{course_map_id}/resolved",
    response_model=ResolvedMap,
    dependencies=[Depends(moodle_source_route)],
)
async def resolve_course_map(
    course_map_id: uuid.UUID,
    service: ResolutionServiceDep,
    include_hidden: Annotated[bool, Query(alias="includeHidden")] = False,
) -> ResolvedMap:
    return await service.resolve(course_map_id, include_hidden=include_hidden)


@router.post(
    "/{course_map_id}/bubbles",
    response_model=BubbleRead,
    status_code=status.HTTP_201_CREATED,
)
async def add_bubble(
    course_map_id: uuid.UUID,
    data: BubbleCreate,
    service: ServiceDep,
    response: Response,
) -> BubbleRead:
    created = await service.add_bubble(course_map_id, data)
    set_etag(response, created.version)
    return created


@router.put("/{course_map_id}/bubbles/order", response_model=BubbleOrdered)
async def reorder_bubbles(
    course_map_id: uuid.UUID, data: BubbleOrderUpdate, service: ServiceDep
) -> BubbleOrdered:
    return await service.reorder_bubbles(course_map_id, data)


@router.patch("/{course_map_id}/bubbles/{bubble_id}", response_model=BubbleRead)
async def update_bubble(
    course_map_id: uuid.UUID,
    bubble_id: uuid.UUID,
    data: BubbleUpdate,
    service: ServiceDep,
    response: Response,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> BubbleRead:
    """`If-Match: "<version>"` is required unless the body is only `status`
    (live demo data), which neither needs nor bumps the version."""
    content_edit = bool(data.model_fields_set - {"status"})
    version = parse_if_match(if_match, required=content_edit)
    updated = await service.update_bubble(course_map_id, bubble_id, data, version)
    set_etag(response, updated.version)
    return updated


@router.delete(
    "/{course_map_id}/bubbles/{bubble_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_bubble(
    course_map_id: uuid.UUID,
    bubble_id: uuid.UUID,
    service: ServiceDep,
    version: IfMatch,
) -> Response:
    """Needs `If-Match: "<version>"` (428 without, 412 when stale)."""
    await service.remove_bubble(course_map_id, bubble_id, version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
