"""What is accepted as an uploaded web font (no database)."""

import struct

import pytest

from app.contexts.multimedia.domain.errors import FontInvalidError
from app.contexts.multimedia.infrastructure.font import MAX_EXPANDED_BYTES, inspect_font
from tests import fonts

FONT = fonts.woff2()


def reason(data: bytes) -> str:
    with pytest.raises(FontInvalidError) as exc:
        inspect_font(data)
    return exc.value.reason


def patched(offset: int, fmt: str, value: object) -> bytes:
    data = bytearray(FONT)
    struct.pack_into(fmt, data, offset, value)
    return bytes(data)


def test_a_woff2_is_accepted_with_its_family_name() -> None:
    assert inspect_font(FONT).family == "Prueba Sans"


@pytest.mark.parametrize(
    "data",
    [b"", b"wOF2", b"wOFF" + FONT[4:], b"\x00\x01\x00\x00" + FONT[4:], b"<svg/>" * 20],
)
def test_other_formats_are_refused(data: bytes) -> None:
    assert reason(data) == "not_woff2"


def test_a_collection_is_refused() -> None:
    assert reason(patched(4, ">4s", b"ttcf")) == "collection"


def test_a_declared_size_over_the_cap_is_refused() -> None:
    assert reason(patched(16, ">I", MAX_EXPANDED_BYTES + 1)) == "too_large"


@pytest.mark.parametrize(
    "data",
    [
        FONT[:-10],
        FONT + b"\x00",
        patched(12, ">H", 0),
        patched(20, ">I", 5),
        FONT[:48] + b"\xff" * (len(FONT) - 48),
    ],
)
def test_a_damaged_font_is_refused(data: bytes) -> None:
    assert reason(data) == "corrupt"
