"""The look of one level: which preset, which component colour, which fonts and
what the product is called there.

Only the editor's choices are stored. The frontend derives the actual colours,
so a map without a theme (or with the default one) looks exactly as before.
"""

import uuid
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints

from app.contexts.maps.domain.skin import HexColor
from app.shared.api_model import ApiModel

BRAND_NAME_MAX_LENGTH = 40

# No control or bidirectional-override characters: the name goes into titles
# and labels.
BrandName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=BRAND_NAME_MAX_LENGTH,
        pattern=r"^[^\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]+$",
    ),
]


class _Strict(ApiModel):
    model_config = ConfigDict(extra="forbid")


class BuiltinFont(_Strict):
    """A font the app ships (or the system has)."""

    kind: Literal["builtin"]
    id: Literal["rumbos", "nunito-sans", "verdana"]


class UploadedFont(_Strict):
    """Font assets of the tenant: the regular weight and, optionally, the bold."""

    kind: Literal["upload"]
    regular_asset_id: uuid.UUID
    bold_asset_id: uuid.UUID | None = None


FontRef = Annotated[BuiltinFont | UploadedFont, Field(discriminator="kind")]


class ThemeFonts(_Strict):
    """None: the preset's own font. With two weights each, a level can load at
    most four uploaded files."""

    heading: FontRef | None = None
    body: FontRef | None = None


class LevelTheme(_Strict):
    version: Literal[1] = 1
    preset: Literal["rumbos", "fontur"] = "rumbos"
    # None: the preset's own colour.
    component_color: HexColor | None = None
    fonts: ThemeFonts | None = None
    brand_name: BrandName | None = None

    def is_default(self) -> bool:
        """The look of a level that never chose anything."""
        return (
            self.preset == "rumbos"
            and self.component_color is None
            and self.brand_name is None
            and (self.fonts is None or self.fonts == ThemeFonts())
        )

    def font_asset_ids(self) -> list[uuid.UUID]:
        refs = (self.fonts.heading, self.fonts.body) if self.fonts else ()
        found = [
            asset_id
            for ref in refs
            if isinstance(ref, UploadedFont)
            for asset_id in (ref.regular_asset_id, ref.bold_asset_id)
            if asset_id is not None
        ]
        return list(dict.fromkeys(found))
