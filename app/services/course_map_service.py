import uuid
from collections import Counter
from typing import Any

from app.contexts.access.domain.repositories import TenantRepository
from app.contexts.moodle.domain.client import MoodleClient
from app.contexts.moodle.domain.records import MoodleModule, MoodleSection
from app.contexts.multimedia.application.availability import availability
from app.contexts.multimedia.domain.references import (
    asset_id_of_image_url,
    audio_info_of,
    is_canonical_asset_url,
)
from app.contexts.multimedia.domain.repositories import AssetRepository
from app.contexts.multimedia.domain.storage import AssetStorage
from app.enums import AssetKind, BubbleKind
from app.exceptions import (
    AudioAssetNotFoundError,
    AudioAssetWrongKindError,
    BackgroundAssetNotFoundError,
    BackgroundAssetWrongKindError,
    BubbleNotFoundError,
    ContentInvalidError,
    ContentTooLargeError,
    CourseMapNotFoundError,
    DuplicateSkinRuleError,
    OrderMismatchError,
    PreconditionRequiredError,
    SkinReferenceNotFoundError,
    ThemeFontUnavailableError,
    WelcomeInvalidError,
    WidgetsDisabledError,
)
from app.repositories.protocols import (
    BubbleRepository,
    CourseMapRepository,
    PublicationRepository,
    SkinRepository,
    View3dRepository,
)
from app.schemas.activity import ActivityRead
from app.schemas.bubble import (
    BubbleCreate,
    BubbleOrdered,
    BubbleOrderUpdate,
    BubbleRead,
    BubbleUpdate,
)
from app.schemas.content import (
    MAX_MAP_CONTENT_BYTES,
    BlocksContent,
    ImageBlock,
    WidgetContent,
    image_asset_ids,
    parse_content,
    stored_size,
    to_stored,
)
from app.schemas.course_map import (
    AppearanceUpdate,
    CourseMapBase,
    CourseMapCreate,
    CourseMapList,
    CourseMapOrdered,
    CourseMapOrderUpdate,
    CourseMapRead,
    CourseMapSummary,
    CourseMapUpdate,
)
from app.schemas.map_settings import AudioInfo, MapSettings
from app.schemas.theme import LevelTheme
from app.schemas.view3d import View3dUpdate
from app.schemas.welcome import PdfStep, WelcomeDocument
from app.services.publication_service import publication_infos
from app.view3d.validation import check_view3d
from app.welcome_flow.documents import unique_in_order, usable_documents
from app.welcome_flow.flow import (
    flow_problems,
    settings_flows,
    settings_pdf_ids,
    stamp_images,
)


def is_bubble_candidate(module: MoodleModule) -> bool:
    """Whether a Moodle module is meaningful as a bubble on the map.

    A candidate is a module that is not a `label` (just text on the course
    page), has a `url`, and does not have `noviewlink` set (nothing to open).

    Deliberately NOT used: `visibleoncoursepage == 0` ("stealth" activities,
    reachable by link but not listed) stays a candidate, and `candisplay` is
    not consulted. Hiding is a separate concern, see `is_hidden`.

    This is the single place to change the candidate rule.
    """
    return module.modname != "label" and bool(module.url) and not module.noviewlink


def is_hidden(section: MoodleSection, module: MoodleModule) -> bool:
    """Whether learners would not see this module.

    True if the section is not visible, the module is not visible, or
    `uservisible` is false. `uservisible` alone is not trusted: the service
    token belongs to a privileged user who can see hidden content, so Moodle
    reports `uservisible: true` for things learners cannot see. A hidden
    section hides all its modules even when each module says `visible: 1`.
    """
    return not (section.visible and module.visible and module.uservisible)


def section_number(section: MoodleSection, position: int) -> int:
    """The section's number in the course; its list position if Moodle omits it."""
    return section.section if section.section is not None else position


def check_exact_order(existing: list[uuid.UUID], requested: list[uuid.UUID]) -> None:
    """Raises `OrderMismatchError` unless `requested` is `existing` reordered:
    same ids, none missing, none unknown, none repeated."""
    counts = Counter(requested)
    known = set(existing)
    duplicated = [i for i, n in counts.items() if n > 1]
    missing = [i for i in existing if i not in counts]
    unexpected = [i for i in counts if i not in known]
    if missing or unexpected or duplicated:
        raise OrderMismatchError(missing, unexpected, duplicated)


class CourseMapService:
    """Orchestrates course maps and bubbles.

    Depends only on the repository and Moodle client Protocols, never on
    SQLAlchemy or httpx, so it can be tested against in-memory fakes.
    Transaction boundaries live in the repositories.
    """

    def __init__(
        self,
        course_maps: CourseMapRepository,
        bubbles: BubbleRepository,
        moodle: MoodleClient,
        skins: SkinRepository,
        assets: AssetRepository,
        publications: PublicationRepository,
        view3d: View3dRepository,
        *,
        tenants: TenantRepository | None = None,
        tenant_id: uuid.UUID | None = None,
        storage: AssetStorage | None = None,
    ) -> None:
        # Only asked whether the music's file exists (`audioInfo.available`);
        # without one, music is reported as available.
        self._storage = storage
        self._tenants = tenants
        self._tenant_id = tenant_id
        self._course_maps = course_maps
        self._bubbles = bubbles
        self._moodle = moodle
        self._skins = skins
        self._assets = assets
        self._publications = publications
        self._view3d = view3d

    async def create_course_map(self, data: CourseMapCreate) -> CourseMapRead:
        await self._check_background(data.image_url)
        await self._check_theme(data.theme)
        # The repository appends the map to the course and enforces one map
        # per section (`SectionAlreadyMappedError`).
        created = await self._course_maps.create(data)
        return CourseMapRead(
            **created.model_dump(), skin_rules=[], bubbles=[], view3d=None
        )

    async def reorder_course_maps(self, data: CourseMapOrderUpdate) -> CourseMapOrdered:
        """Sets the order of a course's maps; `map_ids` must be exactly its maps."""
        existing = await self._course_maps.list_for_course(data.moodle_course_id)
        check_exact_order([m.id for m in existing], data.map_ids)
        await self._course_maps.set_order(data.moodle_course_id, data.map_ids)
        return CourseMapOrdered(
            items=await self._with_publication(
                await self._course_maps.list_for_course(data.moodle_course_id)
            )
        )

    async def list_course_maps(
        self,
        *,
        moodle_course_id: int | None,
        q: str | None,
        limit: int,
        offset: int,
    ) -> CourseMapList:
        items, total = await self._course_maps.list(
            moodle_course_id, (q or "").strip() or None, limit, offset
        )
        return CourseMapList(
            items=await self._with_publication(items),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_course_map(self, course_map_id: uuid.UUID) -> CourseMapRead:
        course_map = await self._require_course_map(course_map_id)
        return await self._read(course_map)

    async def update_course_map(
        self,
        course_map_id: uuid.UUID,
        data: CourseMapUpdate,
        expected_revision: int,
    ) -> CourseMapRead:
        """Applies only the fields present in `data` (partial update), if the
        map is still at `expected_revision` (`VersionConflictError` otherwise)."""
        if data.image_url is not None:
            await self._check_background(data.image_url)
        updated = await self._course_maps.update(course_map_id, data, expected_revision)
        if updated is None:
            raise CourseMapNotFoundError(course_map_id)
        return await self._read(updated)

    async def update_appearance(
        self,
        course_map_id: uuid.UUID,
        data: AppearanceUpdate,
        expected_revision: int,
    ) -> CourseMapRead:
        """Replaces settings, default skin and skin rules, all or nothing.

        Every skin referenced must exist and no activity type may appear in two
        rules; music must be an audio track the tenant can use (its own or the
        library's). Nothing is written unless all of it is valid.
        """
        await self._require_course_map(course_map_id)
        await self._check_welcome(data.settings)
        await self._check_audio(data.settings)
        await self._check_theme(data.settings.theme)
        counts = Counter(r.modname for r in data.skin_rules)
        duplicated = sorted(modname for modname, n in counts.items() if n > 1)
        if duplicated:
            raise DuplicateSkinRuleError(duplicated)

        wanted = {r.skin_id for r in data.skin_rules}
        if data.default_skin_id is not None:
            wanted.add(data.default_skin_id)
        missing = wanted - await self._skins.existing_ids(wanted)
        if missing:
            raise SkinReferenceNotFoundError(sorted(missing))

        applied = await self._course_maps.replace_appearance(
            course_map_id,
            data.settings,
            data.default_skin_id,
            data.skin_rules,
            expected_revision,
        )
        if not applied:  # deleted between the lookup and the write
            raise CourseMapNotFoundError(course_map_id)
        return await self.get_course_map(course_map_id)

    async def update_view3d(
        self,
        course_map_id: uuid.UUID,
        data: View3dUpdate | None,
        expected_revision: int,
    ) -> CourseMapRead:
        """Replaces the map's scene and every zone binding, all or nothing
        (`None` removes the 3D view). The scene must exist, each zone must be
        in range and used once, each bubble bound once and on this map; the
        first problem is reported as a 422 with its code. Nothing is written
        unless all of it is valid."""
        await self._require_course_map(course_map_id)
        view3d = data.to_view3d() if data is not None else None
        if view3d is not None:
            bubbles = await self._bubbles.list_by_course_map(course_map_id)
            check_view3d(view3d, [b.id for b in bubbles])
        applied = await self._view3d.replace(course_map_id, view3d, expected_revision)
        if not applied:  # deleted between the lookup and the write
            raise CourseMapNotFoundError(course_map_id)
        return await self.get_course_map(course_map_id)

    async def delete_course_map(self, course_map_id: uuid.UUID) -> None:
        """Deletes the map; its bubbles go with it (ON DELETE CASCADE)."""
        if not await self._course_maps.delete(course_map_id):
            raise CourseMapNotFoundError(course_map_id)

    async def add_bubble(
        self, course_map_id: uuid.UUID, data: BubbleCreate
    ) -> BubbleRead:
        course_map = await self._require_course_map(course_map_id)
        if data.kind is BubbleKind.CONTENT:
            stored = await self._checked_content(course_map_id, data.content, None)
            data = data.model_copy(update={"content": stored})
        # The bubble carries its map's Moodle course (immutable), which is what
        # makes an activity unique per course.
        return await self._bubbles.create(
            course_map_id, course_map.moodle_course_id, data
        )

    async def update_bubble(
        self,
        course_map_id: uuid.UUID,
        bubble_id: uuid.UUID,
        data: BubbleUpdate,
        expected_version: int | None,
    ) -> BubbleRead:
        """Applies only the fields present in `data` (partial update).

        A body of only `status` is live demo data, not draft content: it needs
        no version and does not bump it. Any other field (x, y, icon, skinId,
        alone or mixed with status) is a content edit and needs
        `expected_version` (`PreconditionRequiredError` without it,
        `VersionConflictError` if stale).
        """
        guarded = bool(data.model_fields_set - {"status"})
        if guarded and expected_version is None:
            raise PreconditionRequiredError
        bubble = await self._require_bubble(course_map_id, bubble_id)
        if "content" in data.model_fields_set:
            if bubble.kind is not BubbleKind.CONTENT:
                raise ContentInvalidError(
                    [
                        {
                            "path": "",
                            "code": "not_a_content_bubble",
                            "message": "Only a content bubble has content",
                        }
                    ]
                )
            stored = await self._checked_content(course_map_id, data.content, bubble_id)
            data = data.model_copy(update={"content": stored})
        if data.skin_id is not None and not await self._skins.existing_ids(
            {data.skin_id}
        ):
            raise SkinReferenceNotFoundError([data.skin_id])
        updated = await self._bubbles.update(
            bubble_id, data, expected_version if guarded else None
        )
        if updated is None:  # deleted between the lookup and the write
            raise BubbleNotFoundError(bubble_id)
        return updated

    async def reorder_bubbles(
        self, course_map_id: uuid.UUID, data: BubbleOrderUpdate
    ) -> BubbleOrdered:
        """Sets the guided path: `bubble_ids` must be exactly the map's bubbles."""
        await self._require_course_map(course_map_id)
        existing = await self._bubbles.list_by_course_map(course_map_id)
        check_exact_order([b.id for b in existing], data.bubble_ids)
        await self._bubbles.set_order(course_map_id, data.bubble_ids)
        return BubbleOrdered(
            bubbles=await self._bubbles.list_by_course_map(course_map_id)
        )

    async def remove_bubble(
        self, course_map_id: uuid.UUID, bubble_id: uuid.UUID, expected_version: int
    ) -> None:
        await self._require_bubble(course_map_id, bubble_id)
        if not await self._bubbles.delete(bubble_id, expected_version):
            raise BubbleNotFoundError(bubble_id)

    async def list_activities(
        self,
        course_map_id: uuid.UUID,
        *,
        include_hidden: bool = False,
        only_section: bool = False,
    ) -> list[ActivityRead]:
        """The map's Moodle course activities, flattened in Moodle's order.

        Order is section number, then position in the section's `modules`
        list. Each activity says whether a bubble on ANY map of the course
        already references it (by module id), which map, and whether learners
        would not see it. Hidden activities are left out unless
        `include_hidden`. With `only_section`, only the activities of the
        map's Moodle section are listed (ignored for a map without one).
        Raises the `Moodle*Error`s from the client unchanged.
        """
        course_map = await self._require_course_map(course_map_id)
        bubbles = await self._bubbles.list_by_course(course_map.moodle_course_id)
        sections = await self._moodle.get_course_contents(course_map.moodle_course_id)

        # Keyed by module id only; section ids live in a different namespace
        # and are never put in here.
        bubble_by_module: dict[int, BubbleRead] = {}
        for bubble in bubbles:
            if bubble.activity_id is not None:  # content bubbles have none
                bubble_by_module.setdefault(bubble.activity_id, bubble)
        section_filter = course_map.moodle_section_id if only_section else None

        activities: list[ActivityRead] = []
        for position, section in enumerate(sections):
            if section_filter is not None and section.id != section_filter:
                continue
            number = section_number(section, position)
            for module in section.modules:
                if not is_bubble_candidate(module):
                    continue
                hidden = is_hidden(section, module)
                if hidden and not include_hidden:
                    continue
                placed = bubble_by_module.get(module.id)
                activities.append(
                    ActivityRead(
                        activity_id=module.id,
                        name=module.name,
                        modname=module.modname,
                        url=module.url or "",
                        section_id=section.id,
                        section_name=section.name,
                        section_number=number,
                        hidden=hidden,
                        placed=placed is not None,
                        bubble_id=placed.id if placed else None,
                        placed_in_map_id=placed.course_map_id if placed else None,
                    )
                )
        return activities

    async def _with_publication(
        self, items: list[CourseMapSummary]
    ) -> list[CourseMapSummary]:
        """Each summary with where it stands against what students see, for the
        whole page at once."""
        infos = await publication_infos(self._publications, [m.id for m in items])
        return [m.model_copy(update={"publication": infos[m.id]}) for m in items]

    async def _checked_content(
        self,
        course_map_id: uuid.UUID,
        raw: object,
        replacing: uuid.UUID | None,
    ) -> dict[str, Any]:
        """The stored form of `raw` content, if the caller may write it.

        In order: the content is valid (`ContentInvalidError`, or
        `ContentTooLargeError` for one bubble's size), a widget needs the
        tenant's flag (`WidgetsDisabledError`), its images are usable assets of
        the tenant (`ContentInvalidError`), and the map's content stays within
        its budget (`ContentTooLargeError`). `replacing` is the bubble whose
        content is being swapped, which does not count twice.
        """
        content = parse_content(raw)
        if isinstance(content, WidgetContent) and not await self._widgets_allowed():
            raise WidgetsDisabledError
        await self._check_images(content)
        stored = to_stored(content)
        used = sum(
            stored_size(to_stored(b.content))
            for b in await self._bubbles.list_by_course_map(course_map_id)
            if b.content is not None and b.id != replacing
        )
        # Two simultaneous writes can each pass this check and overshoot the
        # budget slightly; it bounds growth, it is not an accounting system.
        if used + stored_size(stored) > MAX_MAP_CONTENT_BYTES:
            raise ContentTooLargeError(MAX_MAP_CONTENT_BYTES, "map")
        return stored

    async def _widgets_allowed(self) -> bool:
        if self._tenants is None or self._tenant_id is None:
            return False
        tenant = await self._tenants.get_by_id(self._tenant_id)
        return tenant is not None and tenant.widgets_enabled

    async def _check_images(self, content: BlocksContent | WidgetContent) -> None:
        """Every image block names an image of this tenant that is in service.

        An asset another tenant owns is not visible here, so it does not exist;
        the operator library holds audio only, which is the wrong kind."""
        if not isinstance(content, BlocksContent):
            return
        found = await self._assets.get_many(image_asset_ids(to_stored(content)))
        problems: list[dict[str, str]] = []
        for index, block in enumerate(content.body.blocks):
            if not isinstance(block, ImageBlock):
                continue
            asset = found.get(block.asset_id)
            path = f"body.blocks[{index}].assetId"
            if asset is None or asset.is_quarantined:
                problems.append(
                    {
                        "path": path,
                        "code": "asset_not_found",
                        "message": "The image does not exist",
                    }
                )
            elif asset.kind not in (AssetKind.IMAGE, AssetKind.BACKGROUND):
                problems.append(
                    {
                        "path": path,
                        "code": "asset_wrong_kind",
                        "message": "The asset is not an image",
                    }
                )
        if problems:
            raise ContentInvalidError(problems)

    async def _check_background(self, image_url: str) -> None:
        """A background served by this API must be an existing background asset.

        Raises `BackgroundAssetNotFoundError` / `BackgroundAssetWrongKindError`.
        """
        asset_id = asset_id_of_image_url(image_url)
        if asset_id is None:
            return
        asset = (
            await self._assets.get_by_id(asset_id)
            if is_canonical_asset_url(image_url)
            else None  # not the canonical spelling: it names no stored asset
        )
        if asset is None:
            raise BackgroundAssetNotFoundError(asset_id)
        if asset.kind is not AssetKind.BACKGROUND:
            raise BackgroundAssetWrongKindError(asset_id)

    async def _check_welcome(self, settings: MapSettings) -> None:
        """The welcome flow and the closing flow, if any, must follow every
        rule of `app.welcome_flow`.

        Raises `WelcomeInvalidError` listing every problem."""
        problems: list[dict[str, str]] = []
        welcome_keys = {s.key for s in settings.welcome.steps or []}
        pdfs: list[tuple[str, int, uuid.UUID]] = []
        for name, flow in settings_flows(settings):
            problems += flow_problems(
                flow,
                name=name,
                other_keys=welcome_keys if name == "closing" else (),
            )
            pdfs += [
                (name, index, step.asset_id)
                for index, step in enumerate(flow.steps or [])
                if isinstance(step, PdfStep)
            ]
        if pdfs:
            documents = await usable_documents(
                self._assets, self._storage, [asset_id for _, _, asset_id in pdfs]
            )
            for flow_name, index, asset_id in pdfs:
                if not documents[asset_id].available:
                    problems.append(
                        {
                            "path": f"{flow_name}.steps[{index}].assetId",
                            "code": "document_unavailable",
                            "message": "The document does not exist or is not "
                            "available",
                        }
                    )
        problems += await self._stamp_image_problems(settings)
        if problems:
            raise WelcomeInvalidError(problems)

    async def _stamp_image_problems(
        self, settings: MapSettings
    ) -> list[dict[str, str]]:
        """Every stamp picture must be a PNG image of this tenant that is in
        service (another tenant's asset is not visible, so it does not exist)."""
        named = [
            (name, index, field, asset_id)
            for name, flow in settings_flows(settings)
            for index, field, asset_id in stamp_images(flow)
        ]
        if not named:
            return []
        found = await self._assets.get_many({asset_id for *_, asset_id in named})
        problems: list[dict[str, str]] = []
        for name, index, field, asset_id in named:
            asset = found.get(asset_id)
            path = f"{name}.steps[{index}].{field}"
            if asset is None or asset.is_quarantined:
                code, message = "asset_not_found", "The image does not exist"
            elif asset.kind is not AssetKind.IMAGE:
                code, message = "asset_wrong_kind", "The asset is not an image"
            elif asset.mime != "image/png":
                code, message = "stamp_not_png", "The stamp must be a PNG image"
            else:
                continue
            problems.append({"path": path, "code": code, "message": message})
        return problems

    async def _check_audio(self, settings: MapSettings) -> None:
        """Music must be an existing audio asset that is in service.

        Raises `AudioAssetNotFoundError` / `AudioAssetWrongKindError`. An asset
        another tenant owns is not visible here, so it does not exist."""
        if settings.audio is None:
            return
        asset = await self._assets.get_by_id(settings.audio.asset_id)
        if asset is None or asset.is_quarantined:
            raise AudioAssetNotFoundError(settings.audio.asset_id)
        if asset.kind is not AssetKind.AUDIO:
            raise AudioAssetWrongKindError(settings.audio.asset_id)

    async def _check_theme(self, theme: LevelTheme | None) -> None:
        """Every uploaded font a theme names must be a font of this tenant that
        is in service. Raises `ThemeFontUnavailableError`."""
        for asset_id in theme.font_asset_ids() if theme else []:
            asset = await self._assets.get_by_id(asset_id)
            if (
                asset is None
                or asset.is_quarantined
                or asset.kind is not AssetKind.FONT
            ):
                raise ThemeFontUnavailableError(asset_id)

    async def _audio_info(self, settings: MapSettings) -> AudioInfo | None:
        if settings.audio is None:
            return None
        track = await self._assets.get_by_id(settings.audio.asset_id)
        info = audio_info_of(track)
        if info is None or track is None or self._storage is None:
            return info
        present = (await availability(self._storage, [track]))[track.id]
        return info.model_copy(update={"available": present})

    async def _read(self, course_map: CourseMapBase) -> CourseMapRead:
        return CourseMapRead(
            **course_map.model_dump(),
            skin_rules=await self._course_maps.list_skin_rules(course_map.id),
            bubbles=await self._bubbles.list_by_course_map(course_map.id),
            view3d=await self._view3d.get(course_map.id),
            audio_info=await self._audio_info(course_map.settings),
            welcome_documents=await self._welcome_documents(course_map.settings),
        )

    async def _welcome_documents(self, settings: MapSettings) -> list[WelcomeDocument]:
        ids = unique_in_order(settings_pdf_ids(settings))
        if not ids:
            return []
        found = await usable_documents(self._assets, self._storage, ids)
        return [found[i] for i in ids]

    async def _require_course_map(self, course_map_id: uuid.UUID) -> CourseMapBase:
        course_map = await self._course_maps.get_by_id(course_map_id)
        if course_map is None:
            raise CourseMapNotFoundError(course_map_id)
        return course_map

    async def _require_bubble(
        self, course_map_id: uuid.UUID, bubble_id: uuid.UUID
    ) -> BubbleRead:
        """A bubble addressed through the wrong map counts as not found."""
        bubble = await self._bubbles.get_by_id(bubble_id)
        if bubble is None or bubble.course_map_id != course_map_id:
            raise BubbleNotFoundError(bubble_id)
        return bubble
