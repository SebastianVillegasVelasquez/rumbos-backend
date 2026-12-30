"""`app.scripts.closing eligibility` and `eligibility-report`: the operator's view
of why a student is, or is not, offered the closing flow. Run over the real HTTP
client against a fake Moodle, so the calls made (reads only) and what is printed
are what is checked."""

import json
import uuid
from typing import Any
from urllib.parse import parse_qs

import httpx
from pydantic import SecretStr

from app.contexts.access.infrastructure.scope import Scope
from app.contexts.moodle.infrastructure.http_client import HttpMoodleClient
from app.models.tenant import LEGACY_TENANT_ID, LEGACY_TENANT_ISSUER
from app.scripts import closing as cli
from tests import test_closing_api as api
from tests.sessions import new_session
from tests.test_assessment_api import COURSE
from tests.test_closing_outcome import sit
from tests.test_service_account_check import BY_GROUP, CONTENTS, TOKEN, status

env = api.env
clock = api.clock
draft_content_is_served = api.draft_content_is_served
provider = api.provider
mode = api.mode

SCORM_A, SCORM_B, QUIZ, HIDDEN = api.SCORM_A, api.SCORM_B, api.QUIZ, api.HIDDEN_SCORM
USER = 987654
READ_ONLY = {
    "core_course_get_contents",
    "core_completion_get_activities_completion_status",
    "core_enrol_get_enrolled_users",
}


def enrolled(*ids: int, teachers: tuple[int, ...] = ()) -> list[dict[str, Any]]:
    return [
        {"id": i, "fullname": "Nombre Secreto", "roles": [{"shortname": "student"}]}
        for i in ids
    ] + [{"id": i, "roles": [{"shortname": "editingteacher"}]} for i in teachers]


class FakeSite:
    """`completion` maps a user id to the answer (or an error object)."""

    def __init__(
        self, completion: dict[int, Any], users: list[dict[str, Any]] | None = None
    ) -> None:
        self.completion = completion
        self.users = users or []
        self.calls: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append(form)
        function = form["wsfunction"]
        if function == "core_course_get_contents":
            body: Any = CONTENTS
        elif function == "core_enrol_get_enrolled_users":
            body = self.users
        else:
            body = self.completion[int(form["userid"])]
        return httpx.Response(200, content=json.dumps(body))


def answer(*statuses: dict[str, Any]) -> dict[str, Any]:
    return {"statuses": list(statuses), "warnings": []}


DENIED = {"exception": "x", "errorcode": "accessexception", "message": "secret text"}


async def run(
    env: dict[str, Any],
    site: FakeSite,
    command: str = "eligibility",
    *,
    tenant: uuid.UUID = LEGACY_TENANT_ID,
    uid: int = USER,
) -> tuple[int, str]:
    lines: list[str] = []
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(site.handle)) as http,
        new_session(env["engine"], Scope(tenant)) as session,
    ):
        moodle = HttpMoodleClient(http, LEGACY_TENANT_ISSUER, SecretStr(TOKEN))
        if command == "eligibility":
            code = await cli.eligibility_for_user(
                session, moodle, tenant, COURSE, uid, out=lines.append
            )
        else:
            code = await cli.eligibility_report(
                session, moodle, tenant, COURSE, out=lines.append
            )
    return code, "\n".join(lines)


async def published(env: dict[str, Any], **kw: Any) -> None:
    # SCORM_B is restricted for the service account (hidden by the gate's rule);
    # QUIZ is not SCORM; HIDDEN is hidden: only SCORM_A is required.
    await api.world(env, bubbles=(SCORM_A, SCORM_B, QUIZ, HIDDEN), **kw)


# --- eligibility, one student ----------------------------------------------------------


async def test_it_names_the_blocking_activity_and_why(env: dict[str, Any]) -> None:
    await published(env)
    site = FakeSite({USER: answer(status(SCORM_A, state=0))})
    code, text = await run(env, site)
    assert code == 0, text
    assert "state: content_incomplete" in text
    assert "remaining required activities: 1" in text
    assert (
        f"blocking cmid={SCORM_A} name='Secret name {SCORM_A}' reason=not_completed "
        "restricted_by=- modname=scorm" in text
    )
    assert "Nothing was written." in text


async def test_a_student_with_everything_done_is_eligible(env: dict[str, Any]) -> None:
    await published(env)
    code, text = await run(env, FakeSite({USER: answer(status(SCORM_A, state=2))}))
    assert code == 0, text
    assert "state: eligible" in text and "blocking" not in text.replace(
        "Nothing was written", ""
    )


async def test_an_activity_moodle_leaves_out_is_said_to_be_not_reported(
    env: dict[str, Any],
) -> None:
    await published(env)
    code, text = await run(env, FakeSite({USER: answer(status(QUIZ, "quiz", 1))}))
    assert code == 0, text
    assert f"blocking cmid={SCORM_A}" in text and "reason=not_reported" in text


async def test_a_restricted_required_activity_is_flagged(env: dict[str, Any]) -> None:
    contents = [
        {
            "id": 1,
            "section": 1,
            "modules": [
                {
                    "id": SCORM_A,
                    "name": "S",
                    "modname": "scorm",
                    "url": "https://m/1",
                    "completion": 2,
                    "availability": BY_GROUP,
                }
            ],
        }
    ]
    await published(env)
    site = FakeSite({USER: answer(status(SCORM_A, state=0))})
    site.handle = _with_contents(site, contents)  # type: ignore[method-assign]
    _, text = await run(env, site)
    assert "restricted_by=group" in text


def _with_contents(site: FakeSite, contents: Any) -> Any:
    original = site.handle

    def handle(request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form["wsfunction"] == "core_course_get_contents":
            return httpx.Response(200, content=json.dumps(contents))
        return original(request)

    return handle


async def test_unreadable_completion_is_unknown_and_exits_one(
    env: dict[str, Any],
) -> None:
    await published(env)
    code, text = await run(env, FakeSite({USER: DENIED}))
    assert code == 1
    assert "state: unknown" in text and "cause: completion_unreadable" in text
    assert "accessexception" in text  # the code only
    assert "secret text" not in text


async def test_a_course_without_a_closing_flow_says_so(env: dict[str, Any]) -> None:
    await published(env, closing=None)
    code, text = await run(env, FakeSite({USER: answer()}))
    assert code == 0 and "state: not_configured" in text


async def test_an_unknown_tenant_is_refused(env: dict[str, Any]) -> None:
    code, text = await run(env, FakeSite({}), tenant=uuid.uuid4())
    assert code == 2 and "There is no tenant" in text


async def test_it_prints_no_token_user_id_or_student_name(env: dict[str, Any]) -> None:
    await published(env)
    site = FakeSite({USER: answer(status(SCORM_A, state=0))})
    _, text = await run(env, site)
    assert TOKEN not in text and str(USER) not in text


async def test_it_only_reads(env: dict[str, Any]) -> None:
    await published(env)
    site = FakeSite({USER: answer(status(SCORM_A, state=0))})
    await run(env, site)
    assert {c["wsfunction"] for c in site.calls} <= READ_ONLY


# --- the course report -----------------------------------------------------------------


async def test_the_report_counts_students_by_state_and_skips_teachers(
    env: dict[str, Any], provider: Any, mode: Any
) -> None:
    mode("observe")
    await published(env)
    s = await env["student"]("alumno1", moodle_user_id=11)
    provider.complete(COURSE, 11, SCORM_A)
    assert (await sit(s, "final", "right"))["passed"]  # a passed final, by subject
    site = FakeSite(
        {
            1: answer(status(SCORM_A, state=1)),  # done
            2: answer(status(SCORM_A, state=2)),  # done
            3: answer(status(SCORM_A, state=0)),  # pending
            4: DENIED,  # unreadable
            5: answer(),  # unreported: blocks
        },
        users=enrolled(1, 2, 3, 4, 5, teachers=(9,)),
    )
    code, text = await run(env, site, "report")
    assert code == 0, text
    assert "enrolled students: 5" in text
    assert "  eligible: 2" in text
    assert "  content_incomplete: 2" in text
    assert "  unknown (completion_unreadable): 1" in text
    assert "students with a passed final exam (by launch subject): 1" in text
    assert "students with a passed check-in (by launch subject): 0" in text
    assert "finished is not counted per enrolled student" in text
    assert "Nombre Secreto" not in text and TOKEN not in text
    # Reads only; the teacher (9) was never asked about.
    assert {c["wsfunction"] for c in site.calls} <= READ_ONLY
    assert not any(c.get("userid") == "9" for c in site.calls)


async def test_the_report_for_a_course_without_a_closing_reads_nothing(
    env: dict[str, Any],
) -> None:
    await published(env, closing=None)
    site = FakeSite({}, users=enrolled(1))
    code, text = await run(env, site, "report")
    assert code == 0 and "no closing flow" in text
    assert site.calls == []


async def test_the_report_says_so_when_enrolment_cannot_be_read(
    env: dict[str, Any],
) -> None:
    await published(env)
    site = FakeSite({}, users=DENIED)  # type: ignore[arg-type]
    code, text = await run(env, site, "report")
    assert code == 1 and "nothing could be counted" in text
