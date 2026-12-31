import uuid
from typing import Any

from app.contexts.maps.application.resolution_service import MapResolutionService
from app.contexts.maps.application.welcome_documents import (
    unique_in_order,
    usable_documents,
)
from app.contexts.maps.domain.course_map import SkinRule
from app.contexts.maps.domain.errors import NotPublishedError
from app.contexts.maps.domain.map_flows import stored_settings_pdf_ids
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.published import (
    PublishedBubble,
    PublishedMapList,
    PublishedMapRead,
    PublishedMapSummary,
    PublishedRow,
    PublishedSkin,
)
from app.contexts.maps.domain.repositories import PublicationRepository
from app.contexts.maps.domain.resolved import ResolvedMap
from app.contexts.maps.domain.view3d.bindings import View3d
from app.contexts.maps.domain.welcome.document import WelcomeDocument
from app.contexts.multimedia.application.availability import availability
from app.contexts.multimedia.domain.audio_info import AudioInfo
from app.contexts.multimedia.domain.references import audio_info_of
from app.contexts.multimedia.domain.repositories import AssetRepository
from app.contexts.multimedia.domain.storage import AssetStorage
from app.enums import BubbleIcon, BubbleKind, BubbleStatus


def _bubble_ids(row: PublishedRow) -> list[uuid.UUID]:
    return [uuid.UUID(b["id"]) for b in row.snapshot["bubbles"]]


class PublishedMapService:
    """The student side: the latest publication of each map, joined with live data.

    The content is the snapshot; `position`, `moodleSectionId` and bubble
    `status` are live. A bubble that no longer exists in the draft reads as
    `no_complete` (it was published, so it is shown, and it is not done).
    """

    def __init__(
        self,
        publications: PublicationRepository,
        resolver: MapResolutionService,
        assets: AssetRepository,
        storage: AssetStorage | None = None,
    ) -> None:
        self._publications = publications
        self._resolver = resolver
        self._assets = assets
        # Only asked whether the music's file exists (`audioInfo.available`);
        # without one, music is reported as available.
        self._storage = storage

    async def list_maps(
        self, *, moodle_course_id: int | None, limit: int, offset: int
    ) -> PublishedMapList:
        rows, total = await self._publications.list_published(
            moodle_course_id, limit, offset
        )
        statuses = await self._publications.bubble_statuses(
            [i for row in rows for i in _bubble_ids(row)]
        )
        items = []
        for row in rows:
            ids = _bubble_ids(row)
            items.append(
                PublishedMapSummary(
                    id=row.course_map_id,
                    title=row.snapshot["title"],
                    moodle_course_id=row.moodle_course_id,
                    moodle_section_id=row.moodle_section_id,
                    position=row.position,
                    image_url=row.snapshot["imageUrl"],
                    bubble_count=len(ids),
                    complete_count=sum(
                        1 for i in ids if statuses.get(i) is BubbleStatus.COMPLETE
                    ),
                    publication_number=row.number,
                    published_at=row.published_at,
                    theme=row.snapshot["settings"].get("theme"),
                )
            )
        return PublishedMapList(items=items, total=total, limit=limit, offset=offset)

    async def _welcome_documents(self, snap: dict[str, Any]) -> list[WelcomeDocument]:
        ids = unique_in_order(stored_settings_pdf_ids(snap["settings"]))
        if not ids:
            return []
        found = await usable_documents(self._assets, self._storage, ids)
        return [found[i] for i in ids]

    async def get_map(self, course_map_id: uuid.UUID) -> PublishedMapRead:
        row = await self._require(course_map_id)
        statuses = await self._publications.bubble_statuses(_bubble_ids(row))
        snap: dict[str, Any] = row.snapshot
        settings, audio_info = await self._music(snap)
        return PublishedMapRead(
            id=row.course_map_id,
            title=snap["title"],
            moodle_course_id=row.moodle_course_id,
            moodle_section_id=row.moodle_section_id,
            position=row.position,
            image_url=snap["imageUrl"],
            settings=settings,
            default_skin_id=snap["defaultSkinId"],
            skin_rules=[
                SkinRule(modname=r["modname"], skin_id=r["skinId"])
                for r in snap["skinRules"]
            ],
            skins={
                skin_id: PublishedSkin(
                    name=skin["name"],
                    is_default=skin["isDefault"],
                    config=skin["config"],
                )
                for skin_id, skin in snap["skins"].items()
            },
            bubbles=[
                PublishedBubble(
                    id=b["id"],
                    activity_id=b.get("activityId"),
                    kind=BubbleKind(b.get("kind", BubbleKind.ACTIVITY.value)),
                    content=b.get("content"),
                    x=b["x"],
                    y=b["y"],
                    icon=BubbleIcon(b["icon"]) if b["icon"] else None,
                    skin_id=b["skinId"],
                    sequence=b["sequence"],
                    lesson_text=b.get("lessonText"),
                    stop=b.get("stop"),
                    status=statuses.get(uuid.UUID(b["id"]), BubbleStatus.NO_COMPLETE),
                )
                for b in snap["bubbles"]
            ],
            # Snapshots published before 3D views existed have no such key.
            view3d=(
                View3d.model_validate(snap["view3d"]) if "view3d" in snap else None
            ),
            audio_info=audio_info,
            welcome_documents=await self._welcome_documents(snap),
            publication_number=row.number,
            published_at=row.published_at,
        )

    async def _music(
        self, snap: dict[str, Any]
    ) -> tuple[MapSettings, AudioInfo | None]:
        """The snapshot's settings and the music's frozen description. A track
        that has been deleted or taken down since is left out of both: the map
        plays without music, and the published snapshot itself is untouched."""
        settings = MapSettings.model_validate(snap["settings"])
        if settings.audio is None:
            return settings, None
        track = await self._assets.get_by_id(settings.audio.asset_id)
        live = audio_info_of(track)
        if track is None or live is None:
            return settings.model_copy(update={"audio": None}), None
        # The title, credit and duration are the frozen ones; the licence and
        # the cover are the track's now (like `available`, they are not part
        # of the snapshot, so changing them never makes the map "changed").
        info = AudioInfo.model_validate(snap["audioInfo"]).model_copy(
            update={"license": live.license, "cover_url": live.cover_url}
        )
        if self._storage is not None:
            present = (await availability(self._storage, [track]))[track.id]
            info = info.model_copy(update={"available": present})
        return settings, info

    async def resolve(
        self, course_map_id: uuid.UUID, *, include_hidden: bool = False
    ) -> ResolvedMap:
        """The published bubbles resolved against Moodle, by the same resolver
        (and so the same visibility rules and cache) as the editor's."""
        row = await self._require(course_map_id)
        return await self._resolver.resolve_activities(
            row.moodle_course_id,
            [
                (uuid.UUID(b["id"]), b["activityId"])
                for b in row.snapshot["bubbles"]
                if "activityId" in b  # content bubbles open nothing in Moodle
            ],
            include_hidden=include_hidden,
        )

    async def _require(self, course_map_id: uuid.UUID) -> PublishedRow:
        row = await self._publications.get_published(course_map_id)
        if row is None:
            raise NotPublishedError(course_map_id)
        return row
