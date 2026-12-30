"""The adapter around the pure closing eligibility rule: it gathers the facts
(the course contents, the student's Moodle completion, the student's exam
attempts) and hands them to `evaluate_closing_eligibility`. It decides nothing.

Moodle is asked only when the answer needs it. The rule is first run with the
Moodle facts missing; if it can answer anyway (no closing, a passed final, an
exhausted student, a passed check-in) that is the answer and Moodle is never
called. Otherwise the course contents are fetched (through the shared cache),
then the student's completion (through the snapshot cache), and the rule runs
again on the real facts. Read-only throughout (C4).

Each evaluation logs one line at INFO, `closing_eligibility`, with the state and
the blocking activities (cmid, name, reason). The student is not named in it.
The student never receives the blocking list, only the state and a count.
"""

import json
import logging
from threading import Lock

from app.contexts.assessment.application.assessment_service import (
    AssessmentService,
    Caller,
)
from app.contexts.assessment.domain.closing_eligibility import (
    ActivityFact,
    ClosingCourseConfig,
    ClosingProgress,
    CompletionSnapshot,
    CompletionUnreadable,
    Eligibility,
    evaluate_closing_eligibility,
)
from app.contexts.assessment.domain.closing_gate import restriction_kinds
from app.contexts.assessment.infrastructure.completion import (
    CompletionProvider,
    CompletionUnavailableError,
)
from app.contexts.maps.domain.course_context import CourseContext, has_final_step
from app.contexts.maps.domain.map_settings import MapSettings
from app.contexts.maps.domain.welcome.document import MoodleActivityStep, QuizStep
from app.contexts.moodle.domain.client import CourseContentsProvider
from app.contexts.moodle.domain.errors import MoodleError
from app.contexts.moodle.domain.records import MoodleSection
from app.contexts.moodle.domain.visibility import is_bubble_candidate, is_hidden

log = logging.getLogger("rumbos.closing")


class EligibilityMetrics:
    """Process-local counts of what was answered, like `assessment.application.metrics`:
    `state.<state>` and, for `unknown`, `unknown.<cause>`. Per worker."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = Lock()

    def count(self, result: Eligibility) -> None:
        keys = [f"state.{result.state}"]
        if result.cause:
            keys.append(f"unknown.{result.cause}")
        with self._lock:
            for key in keys:
                self._counts[key] = self._counts.get(key, 0) + 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()


METRICS = EligibilityMetrics()


def closing_step_count(settings: MapSettings) -> int:
    closing = settings.closing
    return len(closing.steps or []) if closing and closing.enabled else 0


def final_in_flow(settings: MapSettings) -> bool:
    """The closing flow holds the final exam step and the exam is switched on."""
    exams = settings.assessments
    return bool(exams.enabled and exams.final is not None) and has_final_step(settings)


def closing_cmids(settings: MapSettings) -> frozenset[int]:
    """Moodle activities the closing flow itself opens: they are the closing, not
    content to finish before it."""
    closing = settings.closing
    if not closing or not closing.enabled:
        return frozenset()
    return frozenset(
        step.cmid
        for step in closing.steps or []
        if isinstance(step, MoodleActivityStep | QuizStep) and step.cmid is not None
    )


def activity_facts(
    sections: list[MoodleSection],
    activity_ids: tuple[int, ...],
    closing_ids: frozenset[int],
) -> tuple[ActivityFact, ...]:
    on_map = set(activity_ids)
    return tuple(
        ActivityFact(
            cmid=module.id,
            name=module.name,
            modname=module.modname,
            openable=is_bubble_candidate(module),
            hidden=is_hidden(section, module),
            tracked=module.completion != 0,
            on_map=module.id in on_map,
            closing_step=module.id in closing_ids,
            restricted_by=tuple(restriction_kinds(module.availability)),
        )
        for section in sections
        for module in section.modules
    )


class EligibilityService:
    def __init__(
        self,
        context: CourseContext,
        caller: Caller,
        assessments: AssessmentService,
        contents: CourseContentsProvider,
        completion: CompletionProvider,
    ) -> None:
        self._ctx = context
        self._caller = caller
        self._assessments = assessments
        self._contents = contents
        self._completion = completion

    async def evaluate(self, *, fresh: bool = False) -> Eligibility:
        result = await self._evaluate(fresh)
        METRICS.count(result)
        log.info(
            "closing_eligibility course=%s state=%s remaining=%s cause=%s blocking=%s",
            self._caller.course_id,
            result.state,
            result.remaining_count,
            result.cause or "-",
            json.dumps(
                [
                    {
                        "cmid": b.cmid,
                        "name": b.name,
                        "reason": b.reason,
                        "restricted_by": list(b.restricted_by),
                    }
                    for b in result.blocking
                ],
                ensure_ascii=False,
            ),
        )
        return result

    async def _evaluate(self, fresh: bool) -> Eligibility:
        settings = self._ctx.settings
        steps = closing_step_count(settings)
        if self._caller.preview:
            # An editor trying the closing skips every student-only condition,
            # as in the exam gate: nothing about Moodle or attempts applies.
            return Eligibility("eligible" if steps else "not_configured", 0)
        progress = await self._progress(settings)
        config = ClosingCourseConfig(
            closing_steps=steps,
            has_final_step=final_in_flow(settings),
            activities=None,
        )
        # First without Moodle: if the answer does not need it, stop here.
        result = evaluate_closing_eligibility(
            config, CompletionUnreadable("completion_unreadable"), progress
        )
        if result.cause != "contents_unreadable":
            return result

        activities = await self._activities(settings)
        config = ClosingCourseConfig(
            config.closing_steps, config.has_final_step, activities
        )
        result = evaluate_closing_eligibility(
            config, CompletionUnreadable("completion_unreadable"), progress
        )
        if activities is None or result.cause != "completion_unreadable":
            return result

        uid = self._caller.moodle_user_id
        if uid is None:
            return evaluate_closing_eligibility(
                config, CompletionUnreadable("user_unlinked"), progress
            )
        return evaluate_closing_eligibility(
            config, await self._snapshot(uid, fresh), progress
        )

    async def _progress(self, settings: MapSettings) -> ClosingProgress:
        standing = await self._assessments.standing()
        item = await self._assessments.final_item()
        return ClosingProgress(
            final_passed=standing.final_passed,
            checkin_exempts=bool(
                standing.checkin_passed and settings.assessments.exemption.enabled
            ),
            final_attempts_left=not (item and item["state"] == "exhausted"),
            final_attempted=bool(item and item["attempts"]["used"] > 0),
        )

    async def _activities(
        self, settings: MapSettings
    ) -> tuple[ActivityFact, ...] | None:
        try:
            result = await self._contents.fetch_course_contents(self._caller.course_id)
        except MoodleError:
            log.warning("closing_eligibility contents_unavailable")
            return None
        return activity_facts(
            result.sections, self._ctx.activity_ids, closing_cmids(settings)
        )

    async def _snapshot(
        self, uid: int, fresh: bool
    ) -> CompletionSnapshot | CompletionUnreadable:
        try:
            return await self._completion.completion_snapshot(
                course_id=self._caller.course_id, moodle_user_id=uid, fresh=fresh
            )
        except CompletionUnavailableError:
            log.warning("closing_eligibility completion_unavailable")
            return CompletionUnreadable("completion_unreadable")
