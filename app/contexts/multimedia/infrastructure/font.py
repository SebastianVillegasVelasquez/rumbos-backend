"""Checks an uploaded web font. It is untrusted input: only WOFF2, its
compressed stream is expanded under a cap before any font parser sees it, and
it must then parse as a font.
"""

import io
import struct
from dataclasses import dataclass

import brotli
from fontTools.ttLib import TTFont

from app.contexts.multimedia.domain.errors import FontInvalidError

# What a WOFF2 may expand to. A Latin web font is well under 1 MB.
MAX_EXPANDED_BYTES = 4 * 1024 * 1024
MAX_TABLES = 64
_HEADER = struct.Struct(">4s4sIHHII")
_HEADER_BYTES = 48
_REQUIRED_TABLES = ("cmap", "head", "hhea", "hmtx", "maxp", "name")


@dataclass(frozen=True, slots=True)
class FontInfo:
    family: str


def _base128(data: bytes, at: int) -> tuple[int, int]:
    value = 0
    for i in range(5):
        byte = data[at + i]
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, at + i + 1
    raise FontInvalidError("corrupt")


def _compressed_stream(data: bytes, tables: int, length: int) -> bytes:
    """Walks the table directory to where the Brotli stream starts."""
    at = _HEADER_BYTES
    for _ in range(tables):
        flags = data[at]
        at += 1
        index, version = flags & 0x3F, flags >> 6
        if index == 63:
            tag = data[at : at + 4]
            at += 4
        else:
            tag = {10: b"glyf", 11: b"loca"}.get(index, b"")
        _, at = _base128(data, at)  # original length
        # glyf and loca are transformed at version 0; any other table when not 0.
        transformed = version == 0 if tag in (b"glyf", b"loca") else version != 0
        if transformed:
            _, at = _base128(data, at)
    stream = data[at : at + length]
    if len(stream) != length:
        raise FontInvalidError("corrupt")
    return stream


def inspect_font(data: bytes) -> FontInfo:
    """Raises `FontInvalidError` for anything but a sound single-font WOFF2."""
    if len(data) < _HEADER_BYTES or data[:4] != b"wOF2":
        raise FontInvalidError("not_woff2")
    _, flavor, length, tables, _, sfnt_size, compressed = _HEADER.unpack_from(data)
    if flavor == b"ttcf":
        raise FontInvalidError("collection")
    if length != len(data) or not 0 < tables <= MAX_TABLES:
        raise FontInvalidError("corrupt")
    if sfnt_size > MAX_EXPANDED_BYTES:
        raise FontInvalidError("too_large")
    try:
        decompressor = brotli.Decompressor()
        expanded = decompressor.process(
            _compressed_stream(data, tables, compressed),
            output_buffer_limit=MAX_EXPANDED_BYTES,
        )
        if not decompressor.is_finished():
            raise FontInvalidError(
                "too_large" if len(expanded) >= MAX_EXPANDED_BYTES else "corrupt"
            )
        font = TTFont(io.BytesIO(data), lazy=False)
        if any(tag not in font for tag in _REQUIRED_TABLES):
            raise FontInvalidError("corrupt")
        for tag in _REQUIRED_TABLES:
            font[tag]  # decompiles the table
        family = font["name"].getBestFamilyName() or ""
    except FontInvalidError:
        raise
    except Exception as exc:  # fontTools raises many kinds on bad input
        raise FontInvalidError("corrupt") from exc
    return FontInfo(family=family.strip()[:120])
