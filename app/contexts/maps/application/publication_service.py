import uuid
from collections.abc import Collection

from app.contexts.maps.application.welcome_documents import (
    unique_in_order,
    usable_documents,
)
from app.contexts.maps.domain.course_map import CourseMapRead, PublicationInfo
from app.contexts.maps.domain.errors import (
    NeverPublishedError,
    PublicationNotFoundError,
)
from app.contexts.maps.domain.map_flows import settings_pdf_ids
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.publication import (
    PublicationChanges,
    PublicationList,
    PublicationState,
    PublicationSummary,
    PublishRequest,
    RestoreResult,
)
from app.contexts.maps.domain.repositories import (
    BubbleRepository,
    CourseMapRepository,
    PublicationRepository,
    View3dRepository,
)
from app.contexts.maps.domain.snapshot import (
    Changes,
    build_snapshot,
    content_hash,
    diff_snapshots,
)
from app.contexts.maps.domain.welcome.document import WelcomeDocument
from app.contexts.multimedia.domain.references import audio_info_of
from app.contexts.multimedia.domain.repositories import AssetRepository
from app.contexts.multimedia.domain.storage import AssetStorage
from app.enums import PublicationStatus
from app.exceptions import CourseMapNotFoundError

MAX_PUBLICATIONS_LISTED = 100


async def publication_infos(
    publications: PublicationRepository, course_map_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, PublicationInfo]:
    """Where each map stands against its latest publication, for a whole page.

    The latest publications of all the maps, then the drafts of those that have
    one, then the hashes computed here: a fixed handful of queries however many
    maps there are. Maps never published need no draft at all.
    """
    metas = await publications.latest_meta(course_map_ids)
    drafts = await publications.load_drafts(list(metas))
    infos: dict[uuid.UUID, PublicationInfo] = {}
    for map_id in course_map_ids:
        meta = metas.get(map_id)
        if meta is None:
            infos[map_id] = PublicationInfo()
            continue
        draft = drafts.get(map_id)
        current = draft is not None and (
            content_hash(build_snapshot(draft)) == meta.content_hash
        )
        infos[map_id] = PublicationInfo(
            status=(
                PublicationStatus.UP_TO_DATE
                if current
                else PublicationStatus.UNPUBLISHED_CHANGES
            ),
            number=meta.number,
            published_at=meta.created_at,
        )
    return infos


def _changes(changes: Changes) -> PublicationChanges:
    return PublicationChanges(
        background_changed=changes.background_changed,
        title_changed=changes.title_changed,
        settings_changed=changes.settings_changed,
        skins_changed=changes.skins_changed,
        bubbles_added=changes.bubbles_added,
        bubbles_removed=changes.bubbles_removed,
        bubbles_moved=changes.bubbles_moved,
        bubbles_restyled=changes.bubbles_restyled,
        bubbles_reordered=changes.bubbles_reordered,
        view3d_changed=changes.view3d_changed,
        audio_changed=changes.audio_changed,
        content_changed=changes.content_changed,
    )


class PublicationService:
    """Publishes a map's draft, compares it with what students see, and brings
    an earlier publication back into the draft.

    The draft is the normalized rows every editor endpoint already uses; a
    publication is an immutable snapshot of it. There is no authentication, so
    none of this is access control: it keeps students' view consistent.
    """

    def __init__(
        self,
        publications: PublicationRepository,
        course_maps: CourseMapRepository,
        bubbles: BubbleRepository,
        view3d: View3dRepository,
        assets: AssetRepository,
        keep: int,
        storage: AssetStorage | None = None,
    ) -> None:
        self._publications = publications
        self._course_maps = course_maps
        self._bubbles = bubbles
        self._view3d = view3d
        self._assets = assets
        self._keep = keep
        self._storage = storage

    async def state(self, course_map_id: uuid.UUID) -> PublicationState:
        draft = await self._publications.load_draft(course_map_id)
        if draft is None:
            raise CourseMapNotFoundError(course_map_id)
        snapshot = build_snapshot(draft)
        digest = content_hash(snapshot)
        latest = await self._publications.latest(course_map_id)
        if latest is None:
            return PublicationState(
                status=PublicationStatus.NEVER_PUBLISHED,
                current_number=None,
                current_published_at=None,
                current_note=None,
                draft_hash=digest,
                changes=None,
            )
        return PublicationState(
            status=(
                PublicationStatus.UP_TO_DATE
                if digest == latest.content_hash
                else PublicationStatus.UNPUBLISHED_CHANGES
            ),
            current_number=latest.number,
            current_published_at=latest.created_at,
            current_note=latest.note,
            draft_hash=digest,
            changes=_changes(diff_snapshots(latest.snapshot, snapshot)),
        )

    async def publish(
        self, course_map_id: uuid.UUID, data: PublishRequest
    ) -> PublicationSummary:
        return await self._publications.publish(
            course_map_id, data.draft_hash, data.note, self._keep
        )

    async def list_publications(
        self, course_map_id: uuid.UUID, limit: int
    ) -> PublicationList:
        if await self._course_maps.get_by_id(course_map_id) is None:
            raise CourseMapNotFoundError(course_map_id)
        return PublicationList(
            items=await self._publications.list_summaries(course_map_id, limit)
        )

    async def discard_changes(
        self, course_map_id: uuid.UUID, expected_revision: int
    ) -> RestoreResult:
        """Puts the latest publication back into the draft (409 `never_published`
        if there is none)."""
        if await self._course_maps.get_by_id(course_map_id) is None:
            raise CourseMapNotFoundError(course_map_id)
        latest = await self._publications.latest(course_map_id)
        if latest is None:
            raise NeverPublishedError
        return await self._load(course_map_id, latest.snapshot, expected_revision)

    async def restore(
        self, course_map_id: uuid.UUID, number: int, expected_revision: int
    ) -> RestoreResult:
        """Loads publication `number` into the draft. It does NOT publish."""
        if await self._course_maps.get_by_id(course_map_id) is None:
            raise CourseMapNotFoundError(course_map_id)
        record = await self._publications.get(course_map_id, number)
        if record is None:
            raise PublicationNotFoundError(number)
        return await self._load(course_map_id, record.snapshot, expected_revision)

    async def _welcome_documents(self, settings: MapSettings) -> list[WelcomeDocument]:
        ids = unique_in_order(settings_pdf_ids(settings))
        if not ids:
            return []
        found = await usable_documents(self._assets, self._storage, ids)
        return [found[i] for i in ids]

    async def _load(
        self,
        course_map_id: uuid.UUID,
        snapshot: dict[str, object],
        expected_revision: int,
    ) -> RestoreResult:
        warnings = await self._publications.restore_into_draft(
            course_map_id, snapshot, expected_revision
        )
        if warnings is None:  # deleted between the lookup and the write
            raise CourseMapNotFoundError(course_map_id)
        course_map = await self._course_maps.get_by_id(course_map_id)
        if course_map is None:
            raise CourseMapNotFoundError(course_map_id)
        music = course_map.settings.audio
        return RestoreResult(
            map=CourseMapRead(
                **course_map.model_dump(),
                skin_rules=await self._course_maps.list_skin_rules(course_map_id),
                bubbles=await self._bubbles.list_by_course_map(course_map_id),
                view3d=await self._view3d.get(course_map_id),
                audio_info=(
                    audio_info_of(await self._assets.get_by_id(music.asset_id))
                    if music is not None
                    else None
                ),
                welcome_documents=await self._welcome_documents(course_map.settings),
            ),
            warnings=warnings,
        )
