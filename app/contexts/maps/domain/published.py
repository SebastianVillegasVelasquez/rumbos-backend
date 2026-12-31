"""What students see: the latest publication of a map, joined with live data.

Everything comes from the snapshot EXCEPT `position`, `moodleSectionId` and
each bubble's `status`, which are read from the live rows.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from app.contexts.maps.domain.content import BlocksContent, WidgetContent
from app.contexts.maps.domain.course_map import SkinRule
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.stop_card import StopCardField
from app.contexts.maps.domain.theme import LevelTheme
from app.contexts.maps.domain.view3d.bindings import View3d
from app.contexts.maps.domain.welcome.document import WelcomeDocument
from app.contexts.multimedia.domain.audio_info import AudioInfo
from app.enums import BubbleIcon, BubbleKind, BubbleStatus
from app.shared.api_model import ApiModel


class PublishedRow(ApiModel):
    """A map's latest publication with its live columns: what repositories return."""

    course_map_id: uuid.UUID
    moodle_course_id: int
    moodle_section_id: int | None
    position: int
    number: int
    published_at: datetime
    snapshot: dict[str, Any]


class PublishedMapSummary(ApiModel):
    id: uuid.UUID
    title: str
    moodle_course_id: int
    moodle_section_id: int | None
    position: int
    image_url: str
    bubble_count: int
    complete_count: int
    publication_number: int
    published_at: datetime
    theme: LevelTheme | None = None  # as published


class PublishedMapList(ApiModel):
    items: list[PublishedMapSummary]
    total: int
    limit: int
    offset: int


class PublishedSkin(ApiModel):
    name: str
    is_default: bool
    config: dict[str, Any]  # the frozen config, exactly as published


class PublishedBubble(ApiModel):
    id: uuid.UUID
    # Null for a content bubble.
    activity_id: int | None
    kind: BubbleKind = BubbleKind.ACTIVITY
    # Frozen as published, whatever the tenant allows today; the frontend
    # decides whether to run a widget. Null for an activity bubble.
    content: BlocksContent | WidgetContent | None = Field(
        default=None, discriminator="type"
    )
    x: float
    y: float
    icon: BubbleIcon | None
    skin_id: uuid.UUID | None
    sequence: int
    status: BubbleStatus
    lesson_text: str | None = None
    stop: StopCardField = None


class PublishedMapRead(ApiModel):
    id: uuid.UUID
    title: str
    moodle_course_id: int
    moodle_section_id: int | None
    position: int
    image_url: str
    settings: MapSettings
    default_skin_id: uuid.UUID | None
    skin_rules: list[SkinRule]
    skins: dict[str, PublishedSkin]
    bubbles: list[PublishedBubble]
    # The frozen 3D scene and zone bindings; null for a map published without
    # one. Aliased by hand: the camelCase generator would spell it `view3D`.
    view3d: View3d | None = Field(alias="view3d")
    # The music's title, credit and duration as they were when published; null
    # when the map has no music, or the track has since been taken down (then
    # `settings.audio` is null too).
    audio_info: AudioInfo | None = None
    # The documents of the frozen welcome and closing flows' PDF steps, read
    # live: whether each is still available is not part of the publication.
    welcome_documents: list[WelcomeDocument] = Field(
        default_factory=list,
        description="Documents of the PDF steps of both flows: the welcome "
        "flow's first, then the closing flow's, each once.",
    )
    publication_number: int
    published_at: datetime
