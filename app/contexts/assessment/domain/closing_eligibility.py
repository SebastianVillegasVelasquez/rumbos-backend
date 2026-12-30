"""Whether a student should be offered the closing flow now: derived, never stored.

`evaluate_closing_eligibility` is the one rule. It does no I/O: it takes the
course's configuration, a snapshot of what Moodle says the student completed and
the little the backend knows about the student's closing flow (their exam
attempts), and answers a state. Asking twice with the same facts gives the same
answer, so there is nothing to backfill: a student who finished the content
before the closing existed is `eligible` the first time anybody asks.

    not_configured      the course has no closing flow (or it has no steps)
    content_incomplete  required content is still pending (`remaining_count`)
    eligible            all required content is done and the flow is not started
    in_progress         the flow is started and not finished
    finished            the flow is done (the final exam passed, or nothing left)
    exhausted           every attempt at the final is used without passing
    unknown             Moodle could not be read: do not prompt, retry later

`unknown` is never "not eligible" and never "eligible". It is the honest answer
when a fact needed for the decision is missing.

What counts as required is the exam gate's rule (`assessment.domain.closing_gate`): an
activity bubble of the map that is a SCORM module, openable, visible to students
and tracked for completion, and that is not a step of the closing flow itself.
A restricted activity counts (the service account cannot tell what a restriction
means for one student); it is flagged in `blocking` so an operator can see it.

What the backend cannot know: which non-exam steps of the closing flow the
student has finished. That lives in Moodle (D29), so `flow_finished` is `None`
today and `in_progress` only reflects the final exam's attempts.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Literal

from app.contexts.assessment.domain.closing_gate import REQUIRED_MODNAMES

EligibilityState = Literal[
    "not_configured",
    "content_incomplete",
    "eligible",
    "in_progress",
    "finished",
    "exhausted",
    "unknown",
]

BlockReason = Literal["not_completed", "not_reported"]
UnknownCause = Literal["contents_unreadable", "completion_unreadable", "user_unlinked"]


@dataclass(frozen=True)
class ActivityFact:
    """One activity of the Moodle course, as the course contents describe it."""

    cmid: int
    name: str
    modname: str
    # `is_bubble_candidate`: has something to open (not a label, has a url).
    openable: bool
    # `is_hidden`: a hidden section or module, or not visible to the account.
    hidden: bool
    # Completion tracking is on (`completion != 0`). An untracked activity never
    # records completion, so requiring it would block every student.
    tracked: bool
    # The map has a bubble for it.
    on_map: bool
    # It is a `moodle_activity` step of the closing flow: not content to finish
    # before the closing, it is the closing.
    closing_step: bool = False
    # Kinds of access restriction (`group`, `date`...); empty: unrestricted.
    restricted_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClosingCourseConfig:
    # Steps of an enabled closing flow; 0 when there is none.
    closing_steps: int
    has_final_step: bool
    # None: the course contents could not be read.
    activities: tuple[ActivityFact, ...] | None


@dataclass(frozen=True)
class CompletionSnapshot:
    """What Moodle reported for one student in one course."""

    # Course-module ids complete (state 1 or 2; a failed one, 3, is not).
    completed: frozenset[int]
    # Every course-module id Moodle reported at all. One it left out is one the
    # service account cannot see: it can never show as completed.
    reported: frozenset[int]


@dataclass(frozen=True)
class CompletionUnreadable:
    cause: Literal["completion_unreadable", "user_unlinked"]


@dataclass(frozen=True)
class ClosingProgress:
    """What the backend knows of the student's closing flow: their exam attempts."""

    final_passed: bool = False
    # A passed check-in with the exemption on: the final is not required and the
    # plugin completes the content from the signed statement.
    checkin_exempts: bool = False
    final_attempts_left: bool = True
    # At least one final attempt exists, open or closed.
    final_attempted: bool = False
    # The flow's own steps, kept in Moodle: None, the backend cannot read them.
    flow_finished: bool | None = None


@dataclass(frozen=True)
class Blocker:
    """Why one required activity is not done. For logs and operators only."""

    cmid: int
    name: str
    reason: BlockReason
    restricted_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class Eligibility:
    state: EligibilityState
    # Required activities still pending; None when it could not be counted.
    remaining_count: int | None
    blocking: tuple[Blocker, ...] = field(default=())
    # Why the state is `unknown`.
    cause: UnknownCause | None = None


def required_activities(
    activities: Collection[ActivityFact],
) -> tuple[ActivityFact, ...]:
    """The activities that must be complete before the closing, in course order."""
    return tuple(
        a
        for a in activities
        if a.on_map
        and a.modname in REQUIRED_MODNAMES
        and a.openable
        and not a.hidden
        and a.tracked
        and not a.closing_step
    )


def evaluate_closing_eligibility(
    course_config: ClosingCourseConfig,
    completion: CompletionSnapshot | CompletionUnreadable,
    closing_progress: ClosingProgress,
) -> Eligibility:
    """The decision table, top to bottom; the first row that applies wins.

    1. no closing steps                          -> not_configured
    2. flow finished, or the final passed        -> finished
    3. check-in exempts and the flow is only the
       final exam step                           -> finished
    4. final required and no attempts left       -> exhausted
    5. exempt: the content is not asked          -> (go to 8)
    6. contents unreadable                       -> unknown
    7. required content pending                  -> content_incomplete
       (required content, completion unreadable  -> unknown)
    8. a final attempt exists                    -> in_progress
    9. otherwise                                 -> eligible
    """
    progress = closing_progress
    if course_config.closing_steps <= 0:
        return Eligibility("not_configured", 0)
    if progress.flow_finished or progress.final_passed:
        return Eligibility("finished", 0)
    exempt = progress.checkin_exempts
    if exempt and course_config.has_final_step and course_config.closing_steps <= 1:
        return Eligibility("finished", 0)
    if course_config.has_final_step and not exempt and not progress.final_attempts_left:
        return Eligibility("exhausted", 0)

    if not exempt:
        if course_config.activities is None:
            return Eligibility("unknown", None, cause="contents_unreadable")
        required = required_activities(course_config.activities)
        if required:
            if isinstance(completion, CompletionUnreadable):
                return Eligibility("unknown", None, cause=completion.cause)
            blocking = tuple(
                Blocker(
                    a.cmid,
                    a.name,
                    "not_completed"
                    if a.cmid in completion.reported
                    else "not_reported",
                    a.restricted_by,
                )
                for a in required
                if a.cmid not in completion.completed
            )
            if blocking:
                return Eligibility("content_incomplete", len(blocking), blocking)

    if course_config.has_final_step and progress.final_attempted:
        return Eligibility("in_progress", 0)
    return Eligibility("eligible", 0)
