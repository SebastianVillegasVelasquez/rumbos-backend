"""What can go wrong with an asset, mapped to HTTP in the API layer."""

import uuid

from app.contexts.multimedia.domain.records import AssetUsage
from app.exceptions import DomainError


class AssetNotFoundError(DomainError):
    pass


class UploadsDisabledError(DomainError):
    """`ASSETS_UPLOADS_ENABLED` is off."""


class StorageUnavailableError(DomainError):
    """The asset storage does not match the database: new files
    would land in the wrong place."""


class AssetIsLibraryError(DomainError):
    """Library tracks are the operator's: editors can neither change nor delete
    them."""


class AssetTooLargeError(DomainError):
    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"upload exceeds {limit_bytes} bytes")
        self.limit_bytes = limit_bytes


class AssetTypeNotAllowedError(DomainError):
    """Not a PNG, JPEG or static WebP (SVG, GIF, animations, anything else)."""


class AssetInvalidImageError(DomainError):
    """Looks like an allowed format but does not decode."""


class AssetDimensionsTooLargeError(DomainError):
    def __init__(self, limit_side: int, width: int, height: int) -> None:
        super().__init__(f"{width}x{height} exceeds {limit_side} px per side")
        self.limit_side = limit_side
        self.width = width
        self.height = height


class CoverTooLargeError(DomainError):
    """The cover file is over the byte limit."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"cover exceeds {limit_bytes} bytes")
        self.limit_bytes = limit_bytes


class CoverInvalidError(DomainError):
    """Not a usable cover: not PNG, JPEG or static WebP, animated, too many
    pixels, or it does not decode. `reason` is for the log; the client only
    ever sees the fixed message of `cover_invalid`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AudioUploadsDisabledError(DomainError):
    """`AUDIO_UPLOADS_ENABLED` is off."""


class AudioRightsDeclarationRequiredError(DomainError):
    """An audio upload came without `rightsDeclared=true`."""


class AudioQuarantinedError(DomainError):
    """The same audio is already here and has been taken down: sending it again
    must not bring it back under another id."""

    def __init__(self, asset_id: uuid.UUID) -> None:
        super().__init__("audio quarantined")
        self.asset_id = asset_id


class AudioCreditRequiredError(DomainError):
    """An audio track needs a credit (who made it, and under what terms)."""


class AudioInvalidError(DomainError):
    """Not MP3 or AAC/M4A, malformed, or protected. `reason` is for the log; the
    client only ever sees the fixed message of `audio_invalid`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AudioHasVideoError(AudioInvalidError):
    """An MP4 with a video track (a still image with sound, say). Refused on its
    own so the editor is told what to do: send the audio alone, and the picture
    as a cover."""

    def __init__(self) -> None:
        super().__init__("the MP4 contains a video track")


class AudioTooLongError(DomainError):
    def __init__(self, limit_seconds: float) -> None:
        super().__init__(f"audio exceeds {limit_seconds} seconds")
        self.limit_seconds = limit_seconds


class DocumentInvalidError(DomainError):
    """Not a PDF this service will keep. `reason` is one of `not_pdf`,
    `encrypted`, `active_content`, `too_many_pages` and `corrupt`; it is the
    one detail the client is given (it says what to fix, and shows nothing of
    the file)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class FontInvalidError(DomainError):
    """Not a font this service will keep. `reason` is one of `not_woff2`,
    `collection`, `too_large` and `corrupt`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class FontRightsDeclarationRequiredError(DomainError):
    """A font upload came without `rightsDeclared=true`."""


class FontQuarantinedError(DomainError):
    """The same font is already here and has been taken down."""

    def __init__(self, asset_id: uuid.UUID) -> None:
        super().__init__("font is quarantined")
        self.asset_id = asset_id


class DocumentRightsDeclarationRequiredError(DomainError):
    """A document upload came without `rightsDeclared=true`."""


class DocumentQuarantinedError(DomainError):
    """The same document is already here and has been taken down: sending it
    again must not bring it back under another id."""

    def __init__(self, asset_id: uuid.UUID) -> None:
        super().__init__("document quarantined")
        self.asset_id = asset_id


class AssetQuotaExceededError(DomainError):
    """Storing the file would pass `ASSETS_MAX_TOTAL_BYTES`."""


class AssetAlreadyExistsError(DomainError):
    """An asset with the same kind and content already exists."""


class InvalidUploadError(DomainError):
    """The upload form is malformed (no file, unknown kind)."""


class InvalidAssetMetadataError(DomainError):
    """The upload's `title` or `credit` is empty where required or too long."""


class AssetInUseError(DomainError):
    """The asset is referenced by a map, a skin or a publication."""

    def __init__(self, usage: "AssetUsage") -> None:
        super().__init__("asset in use")
        self.usage = usage
