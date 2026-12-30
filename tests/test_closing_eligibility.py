"""The closing eligibility rule as a table: facts in, a state out, no I/O."""

import pytest

from app.contexts.assessment.domain.closing_eligibility import (
    ActivityFact,
    Blocker,
    ClosingCourseConfig,
    ClosingProgress,
    CompletionSnapshot,
    CompletionUnreadable,
    Eligibility,
    evaluate_closing_eligibility,
    required_activities,
)


def act(cmid: int, **over: object) -> ActivityFact:
    fields: dict[str, object] = {
        "cmid": cmid,
        "name": f"A{cmid}",
        "modname": "scorm",
        "openable": True,
        "hidden": False,
        "tracked": True,
        "on_map": True,
    }
    fields.update(over)
    return ActivityFact(**fields)  # type: ignore[arg-type]


def cfg(
    *activities: ActivityFact,
    steps: int = 2,
    final: bool = True,
    unreadable: bool = False,
) -> ClosingCourseConfig:
    return ClosingCourseConfig(
        closing_steps=steps,
        has_final_step=final,
        activities=None if unreadable else tuple(activities),
    )


def done(*cmids: int, reported: tuple[int, ...] = ()) -> CompletionSnapshot:
    return CompletionSnapshot(frozenset(cmids), frozenset(cmids) | set(reported))


NOTHING = CompletionSnapshot(frozenset(), frozenset())
LOST = CompletionUnreadable("completion_unreadable")
FRESH = ClosingProgress()

A, B, C = act(1), act(2), act(3)


def verdict(
    config: ClosingCourseConfig,
    completion: CompletionSnapshot | CompletionUnreadable,
    progress: ClosingProgress = FRESH,
) -> Eligibility:
    return evaluate_closing_eligibility(config, completion, progress)


def case(name: str, got: Eligibility, want_state: str, remaining: int | None) -> None:
    assert got.state == want_state, f"{name}: {got}"
    assert got.remaining_count == remaining, f"{name}: {got}"


# --- no closing / content --------------------------------------------------------------


def test_a_course_with_no_closing_steps_is_not_configured() -> None:
    case("none", verdict(cfg(A, steps=0), done(1)), "not_configured", 0)


def test_not_configured_wins_even_when_moodle_is_unreadable() -> None:
    case("none", verdict(cfg(steps=0, unreadable=True), LOST), "not_configured", 0)


def test_pending_activities_are_counted_and_named_for_operators() -> None:
    got = verdict(cfg(A, B, C), done(1, reported=(2, 3)))
    case("pending", got, "content_incomplete", 2)
    assert got.blocking == (
        Blocker(2, "A2", "not_completed"),
        Blocker(3, "A3", "not_completed"),
    )


def test_all_complete_is_eligible() -> None:
    got = verdict(cfg(A, B, C), done(1, 2, 3))
    case("all", got, "eligible", 0)
    assert got.blocking == ()


def test_an_activity_moodle_does_not_report_blocks_and_says_so() -> None:
    # The service account cannot see it: it would block every student.
    got = verdict(cfg(A, B), done(1))
    case("omitted", got, "content_incomplete", 1)
    assert got.blocking == (Blocker(2, "A2", "not_reported"),)


def test_completed_ids_that_are_not_required_do_not_count() -> None:
    case("extra", verdict(cfg(A, B), done(1, 99)), "content_incomplete", 1)


def test_no_required_content_is_eligible_without_reading_completion() -> None:
    # Nothing to wait for, so an unreadable completion does not matter.
    case("empty", verdict(cfg(), LOST), "eligible", 0)


# --- what is required ------------------------------------------------------------------


@pytest.mark.parametrize(
    "ignored",
    [
        act(9, hidden=True),
        act(9, modname="quiz"),
        act(9, tracked=False),
        act(9, openable=False),
        act(9, on_map=False),
        act(9, closing_step=True),
    ],
    ids=["hidden", "not-scorm", "untracked", "not-openable", "off-map", "closing-step"],
)
def test_activities_that_are_not_required_never_block(ignored: ActivityFact) -> None:
    got = verdict(cfg(A, ignored), done(1))
    case("ignored", got, "eligible", 0)
    assert ignored not in required_activities((A, ignored))


def test_a_restricted_activity_still_blocks_and_is_flagged() -> None:
    restricted = act(7, restricted_by=("group", "date"))
    got = verdict(cfg(A, restricted), done(1, reported=(7,)))
    case("restricted", got, "content_incomplete", 1)
    assert got.blocking == (Blocker(7, "A7", "not_completed", ("group", "date")),)


def test_required_activities_keep_course_order() -> None:
    assert [a.cmid for a in required_activities((C, A, B))] == [3, 1, 2]


# --- the closing flow ------------------------------------------------------------------


def test_a_started_final_is_in_progress() -> None:
    progress = ClosingProgress(final_attempted=True)
    case("started", verdict(cfg(A), done(1), progress), "in_progress", 0)


def test_an_attempt_does_not_make_a_course_without_a_final_in_progress() -> None:
    progress = ClosingProgress(final_attempted=True)
    case("nofinal", verdict(cfg(A, final=False), done(1), progress), "eligible", 0)


def test_content_pending_beats_in_progress() -> None:
    # A failed attempt does not hide that content was revoked or added since.
    progress = ClosingProgress(final_attempted=True)
    case("both", verdict(cfg(A, B), done(1), progress), "content_incomplete", 1)


def test_a_passed_final_is_finished() -> None:
    progress = ClosingProgress(final_passed=True, final_attempted=True)
    case("passed", verdict(cfg(A), NOTHING, progress), "finished", 0)


def test_a_flow_the_plugin_says_is_finished_is_finished() -> None:
    progress = ClosingProgress(flow_finished=True)
    case("flow", verdict(cfg(A), NOTHING, progress), "finished", 0)


def test_a_flow_not_known_to_be_finished_is_not_finished() -> None:
    progress = ClosingProgress(flow_finished=None)
    case("flow", verdict(cfg(A), done(1), progress), "eligible", 0)


def test_attempts_used_up_without_passing_is_exhausted() -> None:
    progress = ClosingProgress(final_attempts_left=False, final_attempted=True)
    got = verdict(cfg(A, B), done(1), progress)
    case("exhausted", got, "exhausted", 0)


def test_exhausted_is_said_even_when_moodle_is_unreadable() -> None:
    progress = ClosingProgress(final_attempts_left=False, final_attempted=True)
    case("exhausted", verdict(cfg(A, unreadable=True), LOST, progress), "exhausted", 0)


def test_passing_after_attempts_run_out_is_finished_not_exhausted() -> None:
    progress = ClosingProgress(final_attempts_left=False, final_passed=True)
    case("passed", verdict(cfg(A), done(1), progress), "finished", 0)


# --- the check-in exemption (the final is not required) -------------------------------


def test_a_passed_checkin_does_not_wait_for_the_content() -> None:
    progress = ClosingProgress(checkin_exempts=True)
    case("exempt", verdict(cfg(A, B), NOTHING, progress), "eligible", 0)


def test_a_passed_checkin_does_not_need_moodle_at_all() -> None:
    progress = ClosingProgress(checkin_exempts=True)
    case("exempt", verdict(cfg(unreadable=True), LOST, progress), "eligible", 0)


def test_a_passed_checkin_is_not_exhausted_by_unused_final_attempts() -> None:
    progress = ClosingProgress(checkin_exempts=True, final_attempts_left=False)
    case("exempt", verdict(cfg(A), NOTHING, progress), "eligible", 0)


def test_a_passed_checkin_and_a_flow_of_only_the_final_is_finished() -> None:
    progress = ClosingProgress(checkin_exempts=True)
    case("exempt", verdict(cfg(A, steps=1), NOTHING, progress), "finished", 0)


def test_a_passed_checkin_with_other_steps_left_is_not_finished() -> None:
    progress = ClosingProgress(checkin_exempts=True)
    case("exempt", verdict(cfg(A, steps=3), NOTHING, progress), "eligible", 0)


def test_a_passed_checkin_with_no_final_step_skips_the_content_too() -> None:
    progress = ClosingProgress(checkin_exempts=True)
    case(
        "exempt",
        verdict(cfg(A, final=False, steps=1), NOTHING, progress),
        "eligible",
        0,
    )


# --- Moodle could not be read ----------------------------------------------------------


def test_unreadable_completion_is_unknown_not_a_guess() -> None:
    got = verdict(cfg(A, B), LOST)
    case("lost", got, "unknown", None)
    assert got.cause == "completion_unreadable"
    assert got.blocking == ()


def test_an_unlinked_user_is_unknown_with_its_own_cause() -> None:
    got = verdict(cfg(A), CompletionUnreadable("user_unlinked"))
    case("unlinked", got, "unknown", None)
    assert got.cause == "user_unlinked"


def test_unreadable_course_contents_are_unknown() -> None:
    got = verdict(cfg(unreadable=True), done(1))
    case("contents", got, "unknown", None)
    assert got.cause == "contents_unreadable"


# --- the property that makes backfill unnecessary --------------------------------------


@pytest.mark.parametrize("asks", [2, 5])
def test_asking_again_with_the_same_facts_gives_the_same_answer(asks: int) -> None:
    config, snapshot = cfg(A, B), done(1, reported=(2,))
    first = verdict(config, snapshot)
    assert all(verdict(config, snapshot) == first for _ in range(asks))


def test_a_student_who_finished_before_the_closing_existed_is_eligible() -> None:
    # Everything complete, no attempt, no flow progress: the facts alone decide.
    got = verdict(cfg(A, B, C), done(1, 2, 3), ClosingProgress())
    case("backfill", got, "eligible", 0)
