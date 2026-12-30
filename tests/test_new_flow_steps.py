import pytest
from pydantic import TypeAdapter, ValidationError

from app.contexts.maps.domain.welcome.document import Step

"""Route and stamp steps, and the words of a video step."""

from typing import Any

from app.contexts.maps.domain.map_flows import flow_problems
from app.contexts.maps.domain.welcome.document import ClosingFlow, Welcome

VIDEO = {
    "type": "video",
    "key": "video001",
    "title": "Video",
    "video": {"provider": "vimeo", "videoId": "123456789"},
}
STOP = {"title": "Hello", "question": "Say?", "options": ["Hi", "No"], "correct": 0}
ROUTE = {"type": "route", "key": "route001", "title": "Route", "stops": [STOP]}
STAMP = {"type": "stamp", "key": "stamp001", "title": "Passport"}


def welcome(*steps: dict[str, Any]) -> Welcome:
    return Welcome.model_validate({"steps": list(steps)})


def test_a_video_without_words_is_stored_as_before() -> None:
    stored = welcome(VIDEO).model_dump(mode="json", by_alias=True)
    assert "words" not in stored["steps"][0]
    with_word = welcome({**VIDEO, "words": [{"text": "Hi", "atSeconds": 3}]})
    dumped = with_word.model_dump(mode="json", by_alias=True)
    assert dumped["steps"][0]["words"] == [{"text": "Hi", "atSeconds": 3}]


def test_route_is_welcome_only_and_stamp_closing_only() -> None:
    assert flow_problems(welcome(ROUTE)) == []
    closing = ClosingFlow.model_validate({"steps": [STAMP]})
    assert flow_problems(closing, name="closing") == []
    assert [p["code"] for p in flow_problems(welcome(STAMP))] == [
        "step_type_not_allowed"
    ]


def test_optional_texts_are_stored_only_when_written() -> None:
    check_in = {
        "type": "assessment",
        "key": "checkin1",
        "title": "Check-in",
        "purpose": "check_in",
    }
    question = {"prompt": "Why?", "choices": ["A", "B"]}
    plain = welcome(VIDEO, check_in).model_dump(mode="json", by_alias=True)["steps"]
    assert "question" not in plain[0] and "passTo" not in plain[1]
    full = welcome({**VIDEO, "question": question}, {**check_in, "passTo": "B2"})
    stored = full.model_dump(mode="json", by_alias=True)["steps"]
    assert stored[0]["question"] == question and stored[1]["passTo"] == "B2"


def test_route_stops_carry_explanations() -> None:
    stop = {"title": "Start at A1", "text": "No English needed."}
    route = {**ROUTE, "stops": [stop], "intro": "Follow these steps."}
    adapter: TypeAdapter[Step] = TypeAdapter(Step)
    dumped = adapter.dump_python(adapter.validate_python(route), by_alias=True)

    assert dumped["intro"] == "Follow these steps."
    assert dumped["stops"] == [stop]


def test_the_boarding_pass_name_is_optional_and_bounded() -> None:
    step = {
        "type": "assessment",
        "key": "checkin01",
        "title": "Entry",
        "purpose": "check_in",
    }
    adapter: TypeAdapter[Step] = TypeAdapter(Step)

    def stored(**extra: str) -> dict[str, Any]:
        value = adapter.validate_python({**step, **extra})
        dumped: dict[str, Any] = adapter.dump_python(value, by_alias=True)
        return dumped

    assert "passBrand" not in stored()
    assert "passBrand" not in stored(passBrand="")
    assert stored(passBrand="Puerto")["passBrand"] == "Puerto"
    with pytest.raises(ValidationError):
        stored(passBrand="x" * 41)


def test_a_stamp_may_name_a_picture_for_each_outcome() -> None:
    passed, visited = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", None
    plain = welcome(STAMP).model_dump(mode="json", by_alias=True)["steps"][0]
    assert "passedAssetId" not in plain and "visitedAssetId" not in plain

    custom = welcome({**STAMP, "passedAssetId": passed, "visitedAssetId": visited})
    stored = custom.model_dump(mode="json", by_alias=True)["steps"][0]
    assert stored["passedAssetId"] == passed
    assert "visitedAssetId" not in stored


def test_a_stamp_picture_must_be_an_asset_id() -> None:
    with pytest.raises(ValidationError):
        welcome({**STAMP, "passedAssetId": "not-an-id"})
