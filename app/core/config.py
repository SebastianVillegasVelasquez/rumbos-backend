import re
from functools import cached_property, lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    """Application settings, read from environment variables and `.env`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_user: str
    postgres_password: SecretStr
    postgres_db: str
    postgres_host: str
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    # Origins allowed to call the API from a browser, comma-separated in the
    # environment. Empty (the default) means no CORS middleware at all. `NoDecode`
    # stops pydantic-settings from expecting JSON for this list.
    cors_allowed_origins: Annotated[list[str], NoDecode] = []
    moodle_base_url: str
    moodle_service_token: SecretStr
    # Seconds. Moodle calls fail fast: there are no automatic retries.
    moodle_connect_timeout: float = 5.0
    moodle_read_timeout: float = 15.0
    # In-process cache of Moodle course contents (`moodle.infrastructure.cache`).
    # A cached copy is served as-is for this long...
    moodle_contents_ttl_seconds: float = Field(default=60.0, ge=0)
    # ...and, when Moodle fails, a copy up to this old is served as "stale".
    moodle_stale_max_seconds: float = Field(default=3600.0, ge=0)

    # User-uploaded images (see `multimedia.application.asset_service`). There is no
    # authentication yet, so uploads are anonymous: the quota and this switch
    # only limit the damage. Off by default; keep it off on any deployment
    # reachable from the internet until auth exists.
    assets_uploads_enabled: bool = False
    # Where `LocalDiskAssetStorage` keeps the files.
    assets_dir: str = "data/assets"
    # Refuse to start when the storage directory does not match the database
    # (an unmounted or replaced volume; see
    # `multimedia.infrastructure.fingerprint`). Off: the app starts anyway, logs an
    # error, refuses uploads and reports `storage: "degraded"` on `/health/ready`.
    storage_fail_fast: bool = False
    # Upload limits: per-file bytes and longest side, by kind, and the sum of
    # every stored file.
    assets_max_background_bytes: int = Field(default=8 * 1024 * 1024, ge=1)
    assets_max_bubble_bytes: int = Field(default=2 * 1024 * 1024, ge=1)
    assets_max_background_side: int = Field(default=8192, ge=1, le=16384)
    assets_max_bubble_side: int = Field(default=1024, ge=1, le=16384)
    # Pictures inside content bubbles.
    assets_max_image_bytes: int = Field(default=4 * 1024 * 1024, ge=1)
    assets_max_image_side: int = Field(default=2048, ge=1, le=16384)
    assets_max_total_bytes: int = Field(default=2 * 1024**3, ge=1)
    # Audio uploads (music for maps) are a copyright exposure, so they have
    # their own switch. Unset: on in dev, off in production. It blocks only
    # uploading; playing and selecting library tracks never depend on it.
    audio_uploads_enabled: bool | None = None
    assets_max_audio_bytes: int = Field(default=8 * 1024 * 1024, ge=1)
    # Longest accepted track, in seconds.
    assets_max_audio_seconds: float = Field(default=600.0, gt=0)
    # What a track's cover may be before it is shrunk to a 512 px square (the
    # same limits apply to a picture found inside the audio file).
    assets_max_cover_bytes: int = Field(default=2 * 1024 * 1024, ge=1)
    assets_max_cover_side: int = Field(default=2048, ge=1, le=16384)
    # PDF documents for welcome-flow steps (see
    # `multimedia.infrastructure.document`): the largest accepted file, and
    # how long inspecting one may take before it is refused as corrupt. They count against the same storage quota.
    # A WOFF2 for a level's theme (see
    # `multimedia.infrastructure.font`); same storage quota.
    assets_max_font_bytes: int = Field(default=300 * 1024, ge=1)
    document_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1)
    document_scan_timeout_seconds: float = Field(default=10.0, gt=0)

    # Export and import of maps as `.rumbos` archives (see docs/EXPORT-FORMAT.md).
    # An archive is untrusted input: these bound what is accepted and how much is
    # kept while an editor reviews it.
    import_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    import_max_uncompressed_bytes: int = Field(default=200 * 1024 * 1024, ge=1)
    import_max_entries: int = Field(default=500, ge=3)
    import_ttl_minutes: int = Field(default=30, ge=1)
    import_max_pending_per_course: int = Field(default=3, ge=1)
    # Where uploaded archives wait for the editor's decision. Must be writable by
    # the app; it need not be persistent (a lost file is just an expired import).
    import_staging_dir: str = "data/imports"
    # Uploads per minute, per course and per tenant, kept in process memory.
    import_rate_per_course: int = Field(default=10, ge=1)
    import_rate_per_tenant: int = Field(default=60, ge=1)

    # `dev` or `production`. Only decides the default of `legacy_anonymous_mode`.
    app_env: Literal["dev", "production"] = "dev"
    # Keeps the old behaviour for the "legacy" tenant: requests without a bearer
    # token are served anonymously, as an editor of that tenant, and talk to
    # Moodle with the service token. Unset: on in dev, off in production.
    legacy_anonymous_mode: bool | None = None
    # The `aud` a launch assertion must carry.
    auth_audience: str = Field(default="rumbos", min_length=1)
    # How long a bearer token lives (seconds).
    access_token_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    # Clock skew tolerated when checking `iat` / `exp` of an assertion (seconds).
    launch_leeway_seconds: int = Field(default=30, ge=0, le=30)
    # `/auth/launch` limits per minute, kept in process memory (see
    # `access.application.rate_limit`): per client address, and per tenant once the
    # assertion's signature has been verified.
    launch_rate_per_ip: int = Field(default=30, ge=1)
    launch_rate_per_tenant: int = Field(default=300, ge=1)

    # Trainer and assessment content packs (see docs/TRAINER.md). Drafts are
    # served only when this is on (dev and staging); production serves
    # `published` content only.
    trainer_content_dir: str = "content/trainer"
    trainer_serve_drafts: bool = False
    # Requests per minute one user may send to the trainer (the exam
    # autosaves, so this is generous). Counted per process.
    trainer_rate_per_minute: int = Field(default=240, ge=1)
    # Reporting exam results to Moodle (see docs/TRAINER.md). `none` leaves the
    # outbox pending (the real sender waits for the plugin's endpoint decision),
    # `fake` records them in memory (development).
    # `http` POSTs to each tenant's endpoint (`tenants.mirror_endpoint`, set with
    # `python -m app.scripts.mirror`); a tenant without one is skipped.
    passback_sender: Literal["none", "fake", "http"] = "none"
    passback_http_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # How long a submission waits for Moodle when it sends its result at once
    # (see `results.application.deliver_now`). 0: leave every result to `sync-run`.
    passback_inline_timeout_seconds: float = Field(default=5.0, ge=0, le=30)
    passback_issuer: str = "rumbos-backend"
    passback_key_id: str = "passback-1"
    # EC P-256 private key in PEM; the public half goes to Moodle.
    passback_signing_key_pem: SecretStr | None = None
    # Staging safeguard: the only Moodle course ids whose results may leave the
    # outbox, comma-separated (`12` or `12,13`). Unset: no filter. Set but not a
    # list of positive integers (empty included): the settings do not load, so it
    # can never be read as "no filter". Excluded rows are left as they are and
    # become eligible again when the filter is removed. Exam definitions belong
    # to no course and are always sent.
    passback_only_courses: Annotated[tuple[int, ...] | None, NoDecode] = None
    # On: a result is sent only if its (tenant, course) was enabled with
    # `python -m app.scripts.passback courses`, read from the database at every
    # send, so a course is turned on or off without a restart. With
    # `passback_only_courses` also set, a result must pass both.
    passback_course_allowlist: bool = False
    # Whether the final exam waits for the student to finish the SCORM content
    # shown on the map. `off` is the behaviour before the gate existed (nothing
    # is checked, the exam stays in the trainer list, and every start logs a
    # warning); `enforce` checks it at every start. `enforce` needs a completion
    # provider (see `assessment.infrastructure.completion`): without one the exam stays closed.
    # `observe` (interim) reports the journey from the attempts and keeps the
    # attempt rules, but never checks the content: see docs/CLOSING-GATE.md.
    closing_gate_mode: Literal["off", "observe", "enforce"] = "off"
    # How long one student's Moodle completion snapshot may be reused (closing
    # eligibility), and the least time between two forced re-reads of it. See
    # `assessment.infrastructure.completion` for the reasoning. Per process.
    closing_completion_ttl_seconds: float = Field(default=15.0, ge=0)
    closing_refresh_min_interval_seconds: float = Field(default=5.0, ge=0)
    # Practice attempts older than this many days are purged by the CLI.
    trainer_retention_days: int = Field(default=90, ge=1)

    # How many publications of each map to keep (the latest is never pruned).
    publications_keep: int = Field(default=20, ge=1)

    @cached_property
    def build_database_url(self) -> str:
        """Async SQLAlchemy URL (asyncpg) built from the `POSTGRES_*` settings."""
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @property
    def audio_uploads_on(self) -> bool:
        """Whether editors may upload their own audio."""
        if self.audio_uploads_enabled is not None:
            return self.audio_uploads_enabled
        return self.app_env == "dev"

    @property
    def legacy_mode(self) -> bool:
        """Whether anonymous requests are served as the legacy tenant."""
        if self.legacy_anonymous_mode is not None:
            return self.legacy_anonymous_mode
        return self.app_env == "dev"

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("passback_only_courses", mode="before")
    @classmethod
    def _parse_courses(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        parts = [part.strip() for part in value.split(",")]
        # ASCII digits only: `int()` would also take "+5", "1_000" and others.
        if all(re.fullmatch(r"[0-9]{1,10}", part) for part in parts):
            courses = {int(part) for part in parts}
            # The upper bound is the one of the `moodle_course_id` column.
            if all(0 < course <= 2**31 - 1 for course in courses):
                return tuple(sorted(courses))
        raise ValueError(
            "PASSBACK_ONLY_COURSES must be positive Moodle course ids separated "
            "by commas, such as 12 or 12,13. To turn the filter off, remove the "
            "variable: do not leave it empty."
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
