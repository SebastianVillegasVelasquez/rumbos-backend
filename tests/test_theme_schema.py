"""Validation of a level's theme and how it is stored (no database)."""

import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.snapshot import collect_asset_ids
from app.contexts.maps.domain.theme import LevelTheme
from app.contexts.transfer.application.validation import _check_settings, _Problems

FONT_ID = uuid.uuid4()
BOLD_ID = uuid.uuid4()
THEME = {
    "preset": "fontur",
    "componentColor": "#FFC425",
    "brandName": "  La región de los encuentros ",
    "fonts": {
        "heading": {
            "kind": "upload",
            "regularAssetId": str(FONT_ID),
            "boldAssetId": str(BOLD_ID),
        },
        "body": {"kind": "builtin", "id": "verdana"},
    },
}


def test_a_full_theme_is_stored_and_read_back() -> None:
    stored = MapSettings.model_validate({"theme": THEME}).to_stored()

    assert stored["theme"]["brandName"] == "La región de los encuentros"
    again = MapSettings.model_validate(stored)
    assert again.theme is not None
    assert again.theme.font_asset_ids() == [FONT_ID, BOLD_ID]


@pytest.mark.parametrize("theme", [None, {}, {"preset": "rumbos", "fonts": {}}])
def test_the_original_look_adds_no_key(theme: object) -> None:
    stored = MapSettings.model_validate({"theme": theme}).to_stored()

    assert stored == MapSettings().to_stored()
    assert "theme" not in stored


@pytest.mark.parametrize(
    "theme",
    [
        {"preset": "otro"},
        {"version": 2},
        {"componentColor": "red"},
        {"componentColor": "#FFF"},
        {"componentColor": "#FFC425; }"},
        {"brandName": ""},
        {"brandName": "x" * 41},
        {"brandName": "dos\nlineas"},
        {"brandName": "al\u202erevés"},
        {"fonts": {"body": {"kind": "builtin", "id": "futura"}}},
        {"fonts": {"body": {"kind": "url", "href": "https://example.com/f.woff2"}}},
        {"fonts": {"body": {"kind": "upload", "regularAssetId": "../x"}}},
        {"extra": True},
    ],
)
def test_an_invalid_theme_is_refused(theme: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LevelTheme.model_validate(theme)


def test_a_published_theme_keeps_its_fonts() -> None:
    snapshot = {
        "imageUrl": "https://example.com/m.png",
        "settings": MapSettings.model_validate({"theme": THEME}).to_stored(),
        "skins": {},
        "bubbles": [],
    }

    assert collect_asset_ids(snapshot) == sorted([FONT_ID, BOLD_ID], key=str)


def test_an_archive_cannot_bring_an_uploaded_font() -> None:
    found = _Problems()
    archive_map = SimpleNamespace(settings={"theme": THEME})

    _check_settings(found, "maps[0]", archive_map, {}, set())  # type: ignore[arg-type]

    assert [p["code"] for p in found.found] == ["theme_font_not_portable"]
