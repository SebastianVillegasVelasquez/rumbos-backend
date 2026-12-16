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
