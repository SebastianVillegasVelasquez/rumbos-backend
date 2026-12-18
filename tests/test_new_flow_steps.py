import pytest
from pydantic import TypeAdapter, ValidationError

from app.schemas.welcome import Step

"""Route and stamp steps, and the words of a video step."""

from typing import Any

from app.schemas.welcome import ClosingFlow, Welcome
from app.welcome_flow.flow import flow_problems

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
