"""What a student reads before entering a stop, and the name of its badge.

Every field is optional and written by the author; the app fills the gaps (a badge
without a name takes the activity's). What the badge says the student learned is the
bubble's lesson text. Whether it is won is never stored: that is Moodle's completion."""

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field

from app.contexts.maps.domain.content import clean_text
from app.shared.api_model import ApiModel

# One line of plain text; blank is stored as null.
_CLEAN = BeforeValidator(lambda v: clean_text(v, multiline=False))
_BLANK_IS_NULL = AfterValidator(lambda v: v or None)


class StopCard(ApiModel):
    mission: Annotated[
        Annotated[str, Field(max_length=240)] | None, _CLEAN, _BLANK_IS_NULL
    ] = None
    # About how long it takes.
    minutes: Annotated[int, Field(ge=1, le=600)] | None = None
    tip: Annotated[
        Annotated[str, Field(max_length=140)] | None, _CLEAN, _BLANK_IS_NULL
    ] = None
    badge: Annotated[
        Annotated[str, Field(max_length=60)] | None, _CLEAN, _BLANK_IS_NULL
    ] = None


# A card with nothing written is no card.
StopCardField = Annotated[
    StopCard | None,
    AfterValidator(
        lambda card: card if card and card.model_dump(exclude_none=True) else None
    ),
]
