from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.contexts.access.domain.errors import (
    ForbiddenError,
    LaunchInvalidError,
    LaunchRateLimitedError,
    MoodleSourceNotProvidedError,
    TenantDisabledError,
    UnauthorizedError,
)
from app.contexts.assessment.domain.closing_gate import REASON_MESSAGES
from app.contexts.assessment.domain.errors import (
    AssessmentConflictError,
    ClosingNotAvailableError,
    TrainerNotFoundError,
    TrainerRateLimitedError,
)
from app.contexts.lessons.domain.grading import InvalidResponseError
from app.contexts.maps.application.settings_check import error_entry
from app.contexts.maps.domain.errors import (
    ActivityAlreadyPlacedError,
    AudioAssetNotFoundError,
    AudioAssetWrongKindError,
    BackgroundAssetNotFoundError,
    BackgroundAssetWrongKindError,
    BubbleNotFoundError,
    ContentInvalidError,
    ContentTooLargeError,
    DraftChangedSinceReviewError,
    DuplicateSkinRuleError,
    InvalidIfMatchError,
    NeverPublishedError,
    NoChangesToPublishError,
    NotPublishedError,
    OrderMismatchError,
    PreconditionRequiredError,
    PublicationNotFoundError,
    PublishConflictError,
    PublishInvalidError,
    SectionAlreadyMappedError,
    SkinAssetNotFoundError,
    SkinAssetSizeMismatchError,
    SkinAssetWrongKindError,
    SkinIsBuiltinError,
    SkinNotFoundError,
    SkinReferenceNotFoundError,
    ThemeFontUnavailableError,
    TrainerSettingsInvalidError,
    VersionConflictError,
    View3dInvalidError,
    WelcomeInvalidError,
    WidgetsDisabledError,
)
from app.contexts.moodle.domain.errors import (
    MoodleAuthError,
    MoodleCourseNotFoundError,
    MoodleError,
    MoodleUnavailableError,
)
from app.contexts.multimedia.domain.errors import (
    AssetDimensionsTooLargeError,
    AssetInUseError,
    AssetInvalidImageError,
    AssetIsLibraryError,
    AssetNotFoundError,
    AssetQuotaExceededError,
    AssetTooLargeError,
    AssetTypeNotAllowedError,
    AudioCreditRequiredError,
    AudioHasVideoError,
    AudioInvalidError,
    AudioQuarantinedError,
    AudioRightsDeclarationRequiredError,
    AudioTooLongError,
    AudioUploadsDisabledError,
    CoverInvalidError,
    CoverTooLargeError,
    DocumentInvalidError,
    DocumentQuarantinedError,
    DocumentRightsDeclarationRequiredError,
    FontInvalidError,
    FontQuarantinedError,
    FontRightsDeclarationRequiredError,
    InvalidAssetMetadataError,
    InvalidUploadError,
    StorageUnavailableError,
    UploadsDisabledError,
)
from app.exceptions import CourseMapNotFoundError

ExceptionHandler = Callable[[Request, Exception], Awaitable[JSONResponse]]

_SETTINGS_LOC = ("body", "settings")
# The two flows share one shape, so one error mapping.
_FLOWS = frozenset({"welcome", "closing"})
# Each pydantic error kind: the code a client sees, and a fixed message (the
# input is never echoed).
_WELCOME_KINDS: dict[str, tuple[str, str]] = {
    "welcome_invalid_placeholder": (
        "welcome_invalid_placeholder",
        "Only the {curso} placeholder is allowed",
    ),
    "missing": ("required", "This field is required"),
    "extra_forbidden": ("unknown_field", "This field is not allowed here"),
    "too_short": ("too_short", "This text is too short"),
    "string_too_short": ("too_short", "This text is too short"),
    "too_long": ("too_long", "This text is too long"),
    "string_too_long": ("too_long", "This text is too long"),
    "literal_error": ("invalid_value", "This value is not allowed"),
    "invalid_video_id": ("invalid_video_id", "Not a valid video id"),
    "bool_type": ("invalid_type", "This value has the wrong type"),
    "string_type": ("invalid_type", "This value has the wrong type"),
    "int_type": ("invalid_type", "This value has the wrong type"),
    "list_type": ("invalid_type", "This value has the wrong type"),
    "model_attributes_type": ("invalid_type", "This value has the wrong type"),
    "string_pattern_mismatch": ("invalid_format", "This value has the wrong format"),
    "greater_than": ("out_of_range", "This number is out of range"),
    "greater_than_equal": ("out_of_range", "This number is out of range"),
    "less_than_equal": ("out_of_range", "This number is out of range"),
    "uuid_parsing": ("invalid_asset_id", "Not a valid asset id"),
    "uuid_type": ("invalid_asset_id", "Not a valid asset id"),
    "steps_too_many": ("steps_too_many", "At most 12 steps are allowed"),
    "union_tag_invalid": ("step_type_invalid", "Unknown step type"),
    "union_tag_not_found": ("step_type_invalid", "Every step needs a type"),
}
# The tags pydantic adds to a location when it goes through a step's union.
_STEP_TAGS = frozenset(
    {
        "welcome",
        "video",
        "html",
        "pdf",
        "quiz",
        "moodle_activity",
        "shared_module",
        "assessment",
    }
)


def welcome_path(loc: tuple[int | str, ...], flow: str = "welcome") -> str:
    """`welcome.steps[2].html` from pydantic's location inside the flow, which
    also names the branch of the union each step went through (dropped)."""
    out = flow
    after_index = False
    for part in loc:
        if after_index and part in _STEP_TAGS:
            after_index = False
            continue
        after_index = isinstance(part, int)
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


def welcome_problems(
    errors: Sequence[Any],
) -> list[dict[str, str]] | None:
    """`{path, code, message}` for each error when every one of them is about
    `settings.welcome` or `settings.closing`; `None` when some other part of
    the body is wrong too (the generic answer then lists them all). Never
    echoes the input."""
    if not errors or any(
        tuple(e["loc"][:2]) != _SETTINGS_LOC
        or len(e["loc"]) < 3
        or e["loc"][2] not in _FLOWS
        for e in errors
    ):
        return None
    problems = []
    for e in errors:
        flow = str(e["loc"][2])
        loc = tuple(e["loc"][3:])
        path = welcome_path(loc, flow)
        code, message = _WELCOME_KINDS.get(e["type"], ("invalid", "Invalid value"))
        in_step = len(loc) > 1 and loc[0] == "steps"
        if (
            in_step
            and ("video" in loc[2:])
            and code
            in (
                "invalid_video_id",
                "invalid_value",
            )
        ):
            code, message = "video_invalid", "Not a valid video"
        if code == "too_short" and loc == ("steps",):
            message = "At least one step is required"
        problems.append({"path": path, "code": code, "message": message})
    return problems


def register_exception_handlers(app: FastAPI) -> None:
    """Map domain errors to HTTP responses."""

    def _handler(code: int, detail: Any) -> ExceptionHandler:
        async def handle(request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse(status_code=code, content={"detail": detail})

        return handle

    app.add_exception_handler(
        LaunchInvalidError,
        _handler(
            status.HTTP_401_UNAUTHORIZED,
            # One answer for every verification failure, whatever went wrong.
            {"code": "launch_invalid", "message": "The launch could not be verified"},
        ),
    )
    app.add_exception_handler(
        TenantDisabledError,
        _handler(
            status.HTTP_403_FORBIDDEN,
            {"code": "tenant_disabled", "message": "This site is disabled"},
        ),
    )

    async def rate_limited(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, LaunchRateLimitedError)
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": {"code": "rate_limited", "message": "Too many launches"}
            },
            headers={"Retry-After": str(exc.retry_after)},
        )

    app.add_exception_handler(LaunchRateLimitedError, rate_limited)

    async def unauthorized(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": {"code": "unauthorized", "message": "Sign in again"}},
            headers={"WWW-Authenticate": "Bearer"},
        )

    app.add_exception_handler(UnauthorizedError, unauthorized)
    app.add_exception_handler(
        ForbiddenError,
        _handler(
            status.HTTP_403_FORBIDDEN,
            {"code": "forbidden", "message": "Your role cannot do this"},
        ),
    )
    app.add_exception_handler(
        MoodleSourceNotProvidedError,
        _handler(
            status.HTTP_501_NOT_IMPLEMENTED,
            {
                "code": "moodle_source_not_provided",
                "message": "This site's Moodle data comes from the plugin",
            },
        ),
    )

    app.add_exception_handler(
        CourseMapNotFoundError,
        _handler(status.HTTP_404_NOT_FOUND, "Course map not found"),
    )
    app.add_exception_handler(
        BubbleNotFoundError, _handler(status.HTTP_404_NOT_FOUND, "Bubble not found")
    )
    app.add_exception_handler(
        SectionAlreadyMappedError,
        _handler(
            status.HTTP_409_CONFLICT,
            {
                "code": "map_already_exists_for_section",
                "message": "This course already has a map for that section",
            },
        ),
    )

    async def activity_already_placed(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ActivityAlreadyPlacedError)
        detail: dict[str, Any] = {
            "code": "activity_already_placed",
            "message": "This activity already has a bubble on a map of the course",
        }
        if exc.course_map_id is not None:
            detail["courseMapId"] = str(exc.course_map_id)
            detail["courseMapTitle"] = exc.course_map_title
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": detail}
        )

    app.add_exception_handler(ActivityAlreadyPlacedError, activity_already_placed)

    async def order_mismatch(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, OrderMismatchError)
        detail = {
            "code": "order_mismatch",
            "message": "The ids must be exactly the existing items, each once",
            "missingIds": [str(i) for i in exc.missing],
            "unexpectedIds": [str(i) for i in exc.unexpected],
            "duplicatedIds": [str(i) for i in exc.duplicated],
        }
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": detail},
        )

    app.add_exception_handler(OrderMismatchError, order_mismatch)

    app.add_exception_handler(
        AssetNotFoundError, _handler(status.HTTP_404_NOT_FOUND, "Asset not found")
    )

    app.add_exception_handler(
        PreconditionRequiredError,
        _handler(
            status.HTTP_428_PRECONDITION_REQUIRED,
            {
                "code": "precondition_required",
                "message": 'Send the revision you are editing in If-Match, e.g. "3"',
            },
        ),
    )
    app.add_exception_handler(
        NoChangesToPublishError,
        _handler(
            status.HTTP_409_CONFLICT,
            {
                "code": "no_changes_to_publish",
                "message": "The draft is identical to the current publication",
            },
        ),
    )

    async def draft_changed(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, DraftChangedSinceReviewError)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": {
                    "code": "draft_changed_since_review",
                    "message": "The draft changed after you reviewed it",
                    "currentHash": exc.current_hash,
                }
            },
        )

    app.add_exception_handler(DraftChangedSinceReviewError, draft_changed)

    async def publish_invalid(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, PublishInvalidError)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "publish_invalid",
                    "message": "The map refers to things that no longer exist",
                    "problems": [
                        {"code": code, "message": message}
                        for code, message in exc.problems
                    ],
                }
            },
        )

    app.add_exception_handler(PublishInvalidError, publish_invalid)
    app.add_exception_handler(
        PublishConflictError,
        _handler(
            status.HTTP_409_CONFLICT,
            {
                "code": "publish_conflict",
                "message": "Another publish was in progress; review and try again",
            },
        ),
    )
    app.add_exception_handler(
        NeverPublishedError,
        _handler(
            status.HTTP_409_CONFLICT,
            {
                "code": "never_published",
                "message": "This map has no publication to go back to",
            },
        ),
    )
    app.add_exception_handler(
        PublicationNotFoundError,
        _handler(status.HTTP_404_NOT_FOUND, "Publication not found"),
    )
    app.add_exception_handler(
        NotPublishedError,
        _handler(
            status.HTTP_404_NOT_FOUND,
            {"code": "not_published", "message": "This map is not published"},
        ),
    )

    app.add_exception_handler(
        InvalidIfMatchError,
        _handler(
            status.HTTP_400_BAD_REQUEST,
            {
                "code": "invalid_if_match",
                "message": 'If-Match must be one quoted number, e.g. "3"',
            },
        ),
    )

    async def version_conflict(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, VersionConflictError)
        detail: dict[str, Any] = {
            "code": "version_conflict",
            "message": "Someone else changed this since you loaded it",
        }
        current = exc.current_revision
        if current is not None:
            detail["currentRevision"] = current
        else:
            current = exc.current_version
            detail["currentVersion"] = current
        # The current state's tag, so a client can see what it is behind.
        return JSONResponse(
            status_code=status.HTTP_412_PRECONDITION_FAILED,
            content={"detail": detail},
            headers={"ETag": f'"{current}"'},
        )

    app.add_exception_handler(VersionConflictError, version_conflict)

    def _coded(
        code: int,
        name: str,
        message: str,
        extras: Callable[[Any], dict[str, Any]] | None = None,
    ) -> ExceptionHandler:
        """`detail = { code, message, ...extras }`, messages fixed on purpose
        (Pillow's own error text never reaches the client)."""

        async def handle(request: Request, exc: Exception) -> JSONResponse:
            detail: dict[str, Any] = {"code": name, "message": message}
            if extras is not None:
                detail.update(extras(exc))
            return JSONResponse(status_code=code, content={"detail": detail})

        return handle

    app.add_exception_handler(
        InvalidUploadError,
        _coded(
            422,
            "invalid_upload",
            "Send multipart/form-data with a `file` and a `kind` of "
            "'background', 'bubble', 'image' or 'audio'",
        ),
    )
    app.add_exception_handler(
        InvalidAssetMetadataError,
        _coded(
            422,
            "invalid_asset_metadata",
            "The title must be 1-120 characters (200 for a document) and the "
            "credit at most 300",
        ),
    )
    app.add_exception_handler(
        AssetInUseError,
        _coded(
            409,
            "asset_in_use",
            "The asset is used by a map, a skin, a publication or an audio track",
            lambda exc: {
                "usage": {
                    "maps": exc.usage.maps,
                    "skins": exc.usage.skins,
                    "publications": exc.usage.publications,
                    "tracks": exc.usage.tracks,
                }
            },
        ),
    )
    app.add_exception_handler(
        BackgroundAssetNotFoundError,
        _coded(
            422,
            "background_asset_not_found",
            "The map's imageUrl points at an image that does not exist",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        BackgroundAssetWrongKindError,
        _coded(
            422,
            "background_asset_wrong_kind",
            "The map's imageUrl must be a background image, not a bubble image",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        AssetIsLibraryError,
        _coded(403, "asset_is_library", "Library tracks cannot be changed or deleted"),
    )
    app.add_exception_handler(
        AudioAssetNotFoundError,
        _coded(
            422,
            "audio_asset_not_found",
            "The map's music points at an audio track that does not exist",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        AudioAssetWrongKindError,
        _coded(
            422,
            "audio_asset_wrong_kind",
            "The map's music must be an audio track",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        UploadsDisabledError,
        _coded(503, "uploads_disabled", "Image uploads are disabled"),
    )
    app.add_exception_handler(
        StorageUnavailableError,
        _coded(
            503,
            "storage_unavailable",
            "The file storage is unavailable; uploads are refused until the "
            "operator fixes it",
        ),
    )
    app.add_exception_handler(
        AudioUploadsDisabledError,
        _coded(503, "audio_uploads_disabled", "Audio uploads are disabled"),
    )
    app.add_exception_handler(
        AudioRightsDeclarationRequiredError,
        _coded(
            422,
            "audio_rights_declaration_required",
            "Declare that you have the rights to this audio",
        ),
    )
    app.add_exception_handler(
        AudioCreditRequiredError,
        _coded(422, "audio_credit_required", "An audio track needs a credit"),
    )
    app.add_exception_handler(
        AudioInvalidError,
        # The parser's reason stays in the log, never in the response.
        _coded(422, "audio_invalid", "The file is not a valid MP3 or M4A (AAC) audio"),
    )
    app.add_exception_handler(
        AudioHasVideoError,
        _coded(
            422,
            "audio_has_video",
            "This MP4 contains a video track. Upload the audio only (an M4A or "
            "MP3 file) and add the picture as the cover",
        ),
    )
    app.add_exception_handler(
        AudioQuarantinedError,
        _coded(422, "audio_quarantined", "This audio has been taken down"),
    )
    app.add_exception_handler(
        DocumentInvalidError,
        # What to fix, and nothing of the file: the reason is one of a fixed set.
        _coded(
            422,
            "document_invalid",
            "The file is not a PDF this site can use",
            lambda exc: {"reason": exc.reason},
        ),
    )
    app.add_exception_handler(
        DocumentRightsDeclarationRequiredError,
        _coded(
            422,
            "document_rights_declaration_required",
            "Declare that you have the right to share this document",
        ),
    )
    app.add_exception_handler(
        FontInvalidError,
        _coded(
            422,
            "font_invalid",
            "The file is not a font this site can use",
            lambda exc: {"reason": exc.reason},
        ),
    )
    app.add_exception_handler(
        FontRightsDeclarationRequiredError,
        _coded(
            422,
            "font_rights_declaration_required",
            "Declare that you have a web licence for this font",
        ),
    )
    app.add_exception_handler(
        FontQuarantinedError,
        _coded(
            409,
            "font_quarantined",
            "This font was taken down",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        ThemeFontUnavailableError,
        _coded(
            422,
            "theme_font_unavailable",
            "A font of the theme is not available",
            lambda exc: {"assetId": str(exc.asset_id)},
        ),
    )
    app.add_exception_handler(
        DocumentQuarantinedError,
        _coded(422, "document_quarantined", "This document has been taken down"),
    )
    app.add_exception_handler(
        AudioTooLongError,
        _coded(
            422,
            "audio_too_long",
            "The audio is too long",
            lambda exc: {"maxSeconds": exc.limit_seconds},
        ),
    )
    app.add_exception_handler(
        AssetTooLargeError,
        _coded(
            413,
            "asset_too_large",
            "The file is too large",
            lambda exc: {"limitBytes": exc.limit_bytes},
        ),
    )
    app.add_exception_handler(
        AssetTypeNotAllowedError,
        _coded(
            422,
            "asset_type_not_allowed",
            "Only PNG, JPEG and static WebP images are accepted",
        ),
    )
    app.add_exception_handler(
        AssetInvalidImageError,
        _coded(422, "asset_invalid_image", "The file is not a valid image"),
    )
    app.add_exception_handler(
        AssetDimensionsTooLargeError,
        _coded(
            422,
            "asset_dimensions_too_large",
            "The image is too large in pixels",
            lambda exc: {
                "maxSide": exc.limit_side,
                "width": exc.width or None,
                "height": exc.height or None,
            },
        ),
    )
    app.add_exception_handler(
        CoverTooLargeError,
        _coded(
            413,
            "cover_too_large",
            "The cover image is too large",
            lambda exc: {"limitBytes": exc.limit_bytes},
        ),
    )
    app.add_exception_handler(
        CoverInvalidError,
        # The reason stays in the log, never in the response.
        _coded(
            422,
            "cover_invalid",
            "The cover must be a static PNG, JPEG or WebP image",
        ),
    )
    app.add_exception_handler(
        AssetQuotaExceededError,
        _coded(507, "asset_quota_exceeded", "The storage quota is full"),
    )

    app.add_exception_handler(
        SkinNotFoundError, _handler(status.HTTP_404_NOT_FOUND, "Skin not found")
    )
    app.add_exception_handler(
        SkinIsBuiltinError,
        _coded(403, "skin_is_builtin", "Built-in skins cannot be changed or deleted"),
    )
    app.add_exception_handler(
        SkinReferenceNotFoundError,
        _coded(
            422,
            "skin_not_found",
            "A referenced skin does not exist",
            lambda exc: {"skinIds": [str(i) for i in exc.skin_ids]},
        ),
    )
    app.add_exception_handler(
        DuplicateSkinRuleError,
        _coded(
            422,
            "duplicate_skin_rule",
            "An activity type can have only one skin rule",
            lambda exc: {"modnames": exc.modnames},
        ),
    )
    app.add_exception_handler(
        SkinAssetNotFoundError,
        _coded(
            422,
            "skin_asset_not_found",
            "A skin state refers to an asset that does not exist",
            lambda exc: {"states": {s: str(a) for s, a in exc.missing.items()}},
        ),
    )
    app.add_exception_handler(
        SkinAssetWrongKindError,
        _coded(
            422,
            "skin_asset_wrong_kind",
            "Skin states must use bubble images, not backgrounds",
            lambda exc: {"states": {s: str(a) for s, a in exc.wrong.items()}},
        ),
    )
    app.add_exception_handler(
        SkinAssetSizeMismatchError,
        _coded(
            422,
            "skin_asset_size_mismatch",
            "All state images of a skin must have the same width and height",
            lambda exc: {
                "sizes": [
                    {
                        "state": state,
                        "assetId": str(asset_id),
                        "width": width,
                        "height": height,
                    }
                    for state, asset_id, width, height in exc.sizes
                ]
            },
        ),
    )

    async def welcome_invalid(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, WelcomeInvalidError)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "welcome_invalid",
                    "message": "The welcome curtain settings are not valid",
                    "problems": exc.problems,
                }
            },
        )

    app.add_exception_handler(WelcomeInvalidError, welcome_invalid)

    async def trainer_settings_invalid(
        request: Request, exc: Exception
    ) -> JSONResponse:
        assert isinstance(exc, TrainerSettingsInvalidError)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "trainer_settings_invalid",
                    "message": "The trainer or assessment settings are not valid",
                    # The first shape, kept as it was.
                    "problems": [
                        {k: p[k] for k in ("path", "code", "message")}
                        for p in exc.problems
                    ],
                    # One entry per broken rule, with the path the editor's own
                    # model uses and a key to translate; no values, no personal data.
                    "errors": [error_entry(p) for p in exc.problems],
                }
            },
        )

    app.add_exception_handler(TrainerSettingsInvalidError, trainer_settings_invalid)

    app.add_exception_handler(
        TrainerNotFoundError, _handler(status.HTTP_404_NOT_FOUND, "Not found")
    )

    async def assessment_conflict(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AssessmentConflictError)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": {
                    "code": exc.code,
                    "message": "The request conflicts with the state of the exam",
                }
            },
        )

    app.add_exception_handler(AssessmentConflictError, assessment_conflict)

    async def closing_not_available(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ClosingNotAvailableError)
        # A generic reason and, for unfinished SCORM, the counts: never which
        # activity, nor anything about Moodle.
        detail: dict[str, object] = {
            "code": "closing_not_available",
            "message_key": f"closing.not_available.{exc.reason}",
            "message": REASON_MESSAGES.get(
                exc.reason, "The final exam is not available yet."
            ),
            "reason": exc.reason,
        }
        if exc.total is not None:
            detail["completed"] = exc.completed
            detail["total"] = exc.total
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": detail}
        )

    app.add_exception_handler(ClosingNotAvailableError, closing_not_available)

    async def trainer_rate_limited(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, TrainerRateLimitedError)
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": {"code": "rate_limited", "message": "Too many requests"}
            },
            headers={"Retry-After": str(exc.retry_after)},
        )

    app.add_exception_handler(TrainerRateLimitedError, trainer_rate_limited)

    async def invalid_response(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "invalid_response",
                    "message": "That is not a possible answer to this item",
                }
            },
        )

    app.add_exception_handler(InvalidResponseError, invalid_response)

    async def request_invalid(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        problems = welcome_problems(exc.errors())
        if problems is None:
            return await request_validation_exception_handler(request, exc)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "welcome_invalid",
                    "message": "The welcome curtain settings are not valid",
                    "problems": problems,
                }
            },
        )

    app.add_exception_handler(RequestValidationError, request_invalid)

    async def content_invalid(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ContentInvalidError)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": "content_invalid",
                    "message": "The content of the bubble is not valid",
                    "problems": exc.problems,
                }
            },
        )

    app.add_exception_handler(ContentInvalidError, content_invalid)
    app.add_exception_handler(
        ContentTooLargeError,
        _coded(
            413,
            "content_too_large",
            "The content is too large",
            lambda exc: {"limitBytes": exc.limit_bytes, "scope": exc.scope},
        ),
    )
    app.add_exception_handler(
        WidgetsDisabledError,
        _coded(403, "widgets_disabled", "Widgets are not enabled for this site"),
    )

    async def view3d_invalid(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, View3dInvalidError)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {"code": exc.code, "message": exc.message, **exc.extras}
            },
        )

    app.add_exception_handler(View3dInvalidError, view3d_invalid)

    # Moodle failures. Messages are generic on purpose: never the token, nor
    # Moodle's own error text. Starlette picks the handler for the most
    # specific class, so the `MoodleError` fallback only catches the rest.
    app.add_exception_handler(
        MoodleUnavailableError,
        _handler(status.HTTP_503_SERVICE_UNAVAILABLE, "Moodle is unavailable"),
    )
    app.add_exception_handler(
        MoodleAuthError,
        _handler(status.HTTP_502_BAD_GATEWAY, "Moodle integration error"),
    )
    app.add_exception_handler(
        MoodleCourseNotFoundError,
        _handler(status.HTTP_404_NOT_FOUND, "Moodle course not found"),
    )
    app.add_exception_handler(
        MoodleError,
        _handler(status.HTTP_502_BAD_GATEWAY, "Moodle integration error"),
    )
