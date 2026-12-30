import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api import health
from app.api.errors import register_exception_handlers
from app.api.security_headers import NoStoreForAuth
from app.contexts.access.api import routes as access_routes
from app.contexts.access.infrastructure.scope import SYSTEM, bind_scope
from app.contexts.assessment.api import routes as assessment_routes
from app.contexts.assessment.api import suitcase
from app.contexts.assessment.infrastructure.completion import MoodleCompletionProvider
from app.contexts.lessons.domain.catalog import load_catalog
from app.contexts.maps.api import course_map, publications, published, skins, view3d
from app.contexts.moodle.infrastructure.cache import CachedMoodleClient
from app.contexts.moodle.infrastructure.http_client import HttpMoodleClient
from app.contexts.multimedia.api import routes as multimedia_routes
from app.contexts.multimedia.infrastructure.app_meta_repository import (
    SqlAlchemyAppMetaRepository,
)
from app.contexts.multimedia.infrastructure.asset_repository import (
    SqlAlchemyAssetRepository,
)
from app.contexts.multimedia.infrastructure.fingerprint import (
    StorageDegradedError,
    StorageState,
    StorageUnwritableError,
    check_storage,
)
from app.contexts.practice.api import audio
from app.contexts.practice.api import routes as practice_routes
from app.core.config import Settings, get_settings
from app.core.database import create_engine
from app.core.paths import API_PREFIX

logger = logging.getLogger(__name__)


async def verify_storage(engine: AsyncEngine, settings: Settings) -> StorageState:
    """The start-up check of `multimedia.infrastructure.fingerprint`. A directory
    that cannot be written always stops the start; a mismatch stops it only with
    `STORAGE_FAIL_FAST`, and otherwise leaves the app up but degraded."""
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            bind_scope(session, SYSTEM)  # every tenant's assets count
            report = await check_storage(
                SqlAlchemyAssetRepository(session),
                SqlAlchemyAppMetaRepository(session),
                Path(settings.assets_dir),
                fail_fast=settings.storage_fail_fast,
            )
    except (StorageUnwritableError, StorageDegradedError):
        raise
    except Exception:
        # No answer is not "fine": uploads stay refused until a start can tell.
        logger.exception(
            "Could not verify the asset storage against the database (were "
            "the migrations run?); treating it as degraded"
        )
        if settings.storage_fail_fast:
            raise
        return StorageState.DEGRADED
    return report.state


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_engine(settings.build_database_url)
    app.state.db_engine = engine
    try:
        # A pack that does not load stops the start: nothing is served half-loaded.
        app.state.catalog = load_catalog(Path(settings.trainer_content_dir))
        app.state.storage_state = await verify_storage(engine, settings)
    except BaseException:
        await engine.dispose()
        raise
    if settings.closing_gate_mode == "off":
        logging.getLogger("rumbos.closing").warning(
            "CLOSING_GATE_MODE=off: the final exam does not wait for the SCORM "
            "content to be completed and stays listed in the trainer. Set "
            "CLOSING_GATE_MODE=enforce once a completion provider is in place."
        )
    elif settings.closing_gate_mode == "observe":
        logging.getLogger("rumbos.closing").warning(
            "CLOSING_GATE_MODE=observe: the closing journey is reported from the "
            "attempts, and the server does NOT enforce that the content is done "
            "before the final exam."
        )
    # No automatic retries: a Moodle failure surfaces immediately.
    timeout = httpx.Timeout(
        connect=settings.moodle_connect_timeout,
        read=settings.moodle_read_timeout,
        write=settings.moodle_read_timeout,
        pool=settings.moodle_connect_timeout,
    )
    moodle_http = httpx.AsyncClient(timeout=timeout)
    app.state.moodle_http = moodle_http
    live_moodle = HttpMoodleClient(
        moodle_http, settings.moodle_base_url, settings.moodle_service_token
    )
    # One cache for the whole process, shared by every request.
    app.state.moodle_client = CachedMoodleClient(
        live_moodle,
        ttl_seconds=settings.moodle_contents_ttl_seconds,
        stale_max_seconds=settings.moodle_stale_max_seconds,
    )
    # Read-only: a student's completion, with the service account (C4: nothing
    # here writes to Moodle).
    app.state.completion_provider = MoodleCompletionProvider(
        live_moodle,
        ttl_seconds=settings.closing_completion_ttl_seconds,
        refresh_min_interval_seconds=settings.closing_refresh_min_interval_seconds,
    )
    try:
        yield
    finally:
        await moodle_http.aclose()
        await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. `settings` only drives the middleware; the lifespan
    reads its own (resources are created when the server starts)."""
    settings = settings or get_settings()
    application = FastAPI(
        title="Rumbos Backend",
        lifespan=lifespan,
        # The documentation lives under the prefix too, so one proxy rule
        # (`/api/`) covers the whole service.
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=f"{API_PREFIX}/redoc",
        swagger_ui_oauth2_redirect_url=f"{API_PREFIX}/docs/oauth2-redirect",
    )
    if settings.cors_allowed_origins:
        # Browsers on other origins (the deployed frontend) need this; in
        # development the Vite proxy makes requests same-origin, so the default
        # is no middleware. No cookies or credentials are involved, so
        # credentials stay off.
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            # `If-Match` carries the revision/version a write is based on;
            # `ETag` is how the frontend reads it from single-resource responses.
            # `Range`/`If-Range`: ranged playback of audio fetched cross-origin.
            allow_headers=[
                "Content-Type",
                "Authorization",
                "If-Match",
                "Range",
                "If-Range",
            ],
            # `Content-Range` and `Accept-Ranges` are not exposed to scripts by
            # default; a player that fetches ranges needs both.
            expose_headers=["ETag", "Content-Range", "Accept-Ranges", "Content-Length"],
        )
    application.add_middleware(NoStoreForAuth)
    register_exception_handlers(application)
    application.include_router(health.router, prefix=API_PREFIX)
    application.include_router(access_routes.router, prefix=API_PREFIX)
    application.include_router(course_map.router, prefix=API_PREFIX)
    application.include_router(publications.router, prefix=API_PREFIX)
    application.include_router(published.router, prefix=API_PREFIX)
    application.include_router(multimedia_routes.router, prefix=API_PREFIX)
    application.include_router(skins.router, prefix=API_PREFIX)
    application.include_router(view3d.router, prefix=API_PREFIX)
    application.include_router(assessment_routes.router, prefix=API_PREFIX)
    application.include_router(assessment_routes.editor_router, prefix=API_PREFIX)
    application.include_router(audio.router, prefix=API_PREFIX)
    application.include_router(practice_routes.router, prefix=API_PREFIX)
    application.include_router(practice_routes.editor_router, prefix=API_PREFIX)
    application.include_router(suitcase.router, prefix=API_PREFIX)
    return application


app = create_app()
