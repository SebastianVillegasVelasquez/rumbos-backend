"""A music track as a player shows it."""

from app.shared.api_model import ApiModel


class AudioInfo(ApiModel):
    """What a player shows about a map's music. Read-only: a draft reads it
    live from the asset, a publication freezes `title`, `credit` and
    `duration_seconds`.

    The rest is read live on every request, for drafts and publications alike,
    and is never part of a snapshot or of its hash: `available` (false when the
    audio file is missing from the storage), `license` and `cover_url` (the
    track's licence text, and where its cover is, if it has one)."""

    title: str
    credit: str
    duration_seconds: float
    available: bool = True
    license: str | None = None
    cover_url: str | None = None
