# The closing gate: the final exam waits for the SCORM content

The final exam is a step of the closing flow (`closing`, see `WELCOME-FLOW.md`),
not an entry of the trainer. A student reaches it only after completing the
SCORM content shown on the map. The rule is enforced by the backend, so calling
the API directly gets the same answer as the screen.

Status: **phase 1 + the user id + derived eligibility.** The rule, the endpoint,
the guard, the editor's trial run and the signed Moodle user id (`uid`) are built
and tested against a fake completion provider. The real read of Moodle's
completion is built (`MoodleCompletionProvider`) and **has not been run against a
real Moodle** (see "Closing eligibility" and "Before the real provider").
`GET /trainer/closing/eligibility` says whether to offer the closing flow.

To put a test student in each state, and to reset one, see
`TESTING-closing-flow.md`.

## Switch

`CLOSING_GATE_MODE` (environment):

Three modes, chosen per environment; the default is `off`.

| value | behaviour |
| --- | --- |
| `off` (default) | exactly as before the gate: a final attempt starts without any check, the final stays in `GET /trainer/assessments`, `GET /trainer/closing` has no `outcome`. Startup and every final start log a warning (`rumbos.closing`, `CLOSING_GATE_MODE=off`) |
| `observe` (interim) | `GET /trainer/closing` has `outcome`, read from the attempts alone; the start of a final refuses only what the attempts decide; **the content is not checked**. The completion provider and the course contents are never asked for. The final leaves the trainer list as with `enforce`. Startup and every final start log a warning (`CLOSING_GATE_MODE=observe`) |
| `enforce` | the full rule below runs for `GET /trainer/closing` and at every start of a final attempt; `outcome` is there; the final leaves the trainer list |

`enforce` with no completion provider keeps the exam **closed** for students
(`progress_unavailable`). Do not turn it on in production until the provider
exists. Editors in preview are not affected (they skip the SCORM condition).

### What each answer says in each mode

| | `off` | `observe` | `enforce` |
| --- | --- | --- | --- |
| `enforced` | `false` | `false` | `true` |
| `progress` | `null` | `null` | counts, when SCORM was checked |
| `outcome` | key absent | present | present |
| `outcome.scorm_gate` | | always `{"satisfied": null, "reason": "not_checked"}` | see "`outcome`" below |
| `outcome.final.reason` may be a SCORM one (`scorm_incomplete`, `progress_unavailable`, `user_unlinked`) | | never | yes |
| final in `GET /trainer/assessments` | listed | not listed | not listed |

A client tells the modes apart by `outcome` (present or not) and, between the two
that send it, by `scorm_gate.reason == "not_checked"`. `enforced: false` alone
does not mean there is no journey.

### Which guards apply at `POST .../final/attempts`

| refusal | `off` | `observe` | `enforce` |
| --- | --- | --- | --- |
| passed the final | `409 locked` | `409 closing_not_available`, `already_passed` | same as `observe` |
| passed the check-in with the exemption on | **starts** | `409 closing_not_available`, `already_passed` | same as `observe` |
| every attempt used | `409 no_attempts_left` | `409 no_attempts_left` | `409 no_attempts_left` |
| content not done, unreadable, or no Moodle user id | starts | **starts** | `409 closing_not_available` |
| exams off or the final form not published | `404` | `404` (as `off`) | `409 closing_not_available` (`not_enabled`, `form_unavailable`) |

In `observe` and `enforce` a map whose closing flow has no final-exam step is not
gated at all and keeps the final in the trainer list (D53). Editors in preview are
never refused.

### The honest limit of `observe`

**In `observe` the server does not enforce "all the content is done before the
final exam".** `outcome.final.status` is `required`, and `available` is `true`, as
soon as the attempts allow it, even for a student who has sat nothing and opened
nothing. Anyone who calls the API, and any client that offers the final on
`required` alone, lets a student sit it without the content. If the journey must
wait for the content on screen, the client has to decide that itself from what it
knows of Moodle's completion, and that is presentation, not a control. A passing
final reported to Moodle in this mode counts like any other. Use `observe` to let
the journeys work and be tested until the completion provider exists; it is not a
substitute for `enforce`.

## The rule (`app/contexts/assessment/domain/closing_gate.py`, the only place)

`decide(...)` answers for both calls. In order:

1. `not_enabled`: assessments off, no `final` policy, or no enabled closing flow
2. `no_final_step`: the closing flow has no `assessment` step with `purpose: final`
3. `form_unavailable`: the final form is not published (an editor sees drafts)
4. editor in preview: **available**, nothing else is checked
5. `already_passed`: passed the final, or the check-in while `exemption.enabled`
6. `no_attempts_left`
7. SCORM: `progress_unavailable` if Moodle could not be read (closed, never open);
   `user_unlinked` if there is SCORM to check but the launch carried no Moodle
   user id (see "The Moodle user id"); `scorm_incomplete` with `completed` /
   `total`; otherwise available

Required SCORM content = the **activity bubbles of the map that holds the final
exam** that point at a module with `modname: scorm`, are visible to students
(section and module visible, not a label or a link-less module) and that Moodle
tracks for completion (`completion != 0`). Hidden, deleted, non-SCORM and
untracked ones do not count. The required set is built from those bubbles
only, and only over that set is an activity that Moodle's answer omits counted
as **not completed**; an activity that is not in the set never blocks, whatever
Moodle says about it. A map
with **no** required SCORM opens the exam at once (logged). Non-SCORM bubbles
never block. To widen the rule change `REQUIRED_MODNAMES`.

### Open question: restricted activities (not decided)

An activity hidden from students by its own `visible` flag, or whose section is
hidden, is out of the set. One that is only **restricted** (`availability`:
group, grouping, date, completion, ...) looks visible to the service account,
which sees everything, so it is in the set and **blocks** a student who can
never open it (typical: a group or grouping restriction). The backend cannot
tell these apart without a per-student view of the course. Run the report and
decide per case (exclude it, or fix the course):

```
python -m app.scripts.closing restricted --course <moodle course id>
```

It lists the required SCORM that carry a restriction, the kinds of condition,
and flags group and grouping ones. Read-only.

## The Moodle user id

The plugin signs `uid`, an integer, optional, in the launch assertion. The
backend keeps it only on the short-lived access token (`access_tokens.
moodle_user_id`, expired rows are purged with the token), never returns it and
never logs it (it is out of the repr of the principal and the caller). A
missing `uid` is normal for an older plugin; one that is not an integer in
`1..2147483647` is ignored with a log line that does not carry its value.
Claims the backend does not know are not refused (PyJWT validates only the
required ones), so a plugin may add claims before the backend learns them.

With `CLOSING_GATE_MODE=enforce`, SCORM to check and no `uid`, the exam is
closed with reason `user_unlinked` and the message "Your Moodle account could
not be identified in this session. Open the course again from Moodle; if it
keeps happening, contact support." (`message_key`
`closing.not_available.user_unlinked`). A map with no required SCORM does not
need the id.

## `GET /trainer/closing`

Student or editor in preview. Always 200 once authenticated.

```
{
  "enforced": true,          true only in enforce (otherwise progress is null)
  "preview": false,          true for an editor: a start is a trial run
  "available": false,
  "reason": "scorm_incomplete",   null when available; see the rule above
  "progress": {"completed": 1, "total": 2},   null unless it was computed
  "final": { ...exam list item... } | null    state, attempts, already_passed, best
}
```

`progress` counts are safe to show. Which activities are missing is never told.
`final` has the shape of an item of `GET /trainer/assessments`.

### `final.state` is not the journey: read `outcome.final.status`

The two can disagree, by design of the older field:

| the student | `final.state` | `outcome.final.status` |
| --- | --- | --- |
| content not done (`enforce`) | `available` | `locked` |
| passed the check-in | `available` | `not_required_passed_checkin` |

`final` is the exam's list item: `state` describes only that exam's own attempts
and whether its form is served, and ignores the SCORM condition and the check-in
exemption. It cannot change without changing the bytes of `off` and the meaning of
`GET /trainer/assessments`, so **using `final.state` of this endpoint to decide the
journey is deprecated**. Clients decide from `outcome.final.status` (and from
`available` for "may a start succeed now"). `final.attempts`, `final.in_progress`
and `final.best` stay good to read.

### `outcome`: the student's journey (`observe` and `enforce`)

With `CLOSING_GATE_MODE=observe` or `enforce` the answer also carries `outcome`,
read from the student's attempts on every call (the backend stores no journey
state, D29). The block and the table below describe `enforce`; for `observe`
apply the differences listed above.

```
"outcome": {
  "checkin": {
    "status": "not_taken" | "passed" | "not_passed",
    "percent": "80.17" | null,       score of the deciding attempt (display, 2 decimals)
    "pass_percent": 80, "pass_operator": "gt" | "gte",
    "attempts": {"used": 1, "max": 1}
  } | null,                          null: the map has no check-in
  "final": {
    "status": "required" | "locked" | "not_required_passed_checkin" | "passed" | "exhausted",
    "reason": null | "scorm_incomplete" | "progress_unavailable" | "user_unlinked" |
              "form_unavailable" | "not_enabled" | "no_final_step",   only when locked
    "attempts": {"used": 0, "max": 3} | null,
    "percent": "66.67" | null,       score of the deciding final (display, 2 decimals)
    "pass_percent": 80 | null,       the rule it was graded with
    "pass_operator": "gt" | "gte" | null
  },
  "scorm_gate": {"satisfied": true | false | null,
                 "reason": "passed_checkin" | "not_checked" | null}
}
```

With `off` the `outcome` key is absent and the answer is byte-for-byte what it was
before this existed (pinned by a test that compares bytes). The existing `final`
(the exam's list item), `available`, `reason` and `progress` are unchanged.

| the student | `checkin.status` | `final.status` | `scorm_gate` | `available` / `reason` |
| --- | --- | --- | --- | --- |
| has sat nothing | `not_taken` | `locked` (`scorm_incomplete`) until the content is done, then `required` | `false`, then `true` | same as `final.status` says |
| passed the check-in | `passed` | `not_required_passed_checkin` | `true`, reason `passed_checkin` | `false` / `already_passed` (unchanged) |
| did not pass the check-in | `not_passed` | `locked`, then `required` | as above | as above |
| passed the final | as it was | `passed` | as it was | `false` / `already_passed` |
| failed every final attempt | as it was | `exhausted` | as it was | `false` / `no_attempts_left` |

How the frontend reads it (product rules C3):

1. **Check-in passed** (`final.status == "not_required_passed_checkin"`): show the
   congratulations screen, then the closing flow **without** the final-exam step.
   The plugin marks every activity of the course complete from the signed
   statement of the passing attempt (see "What the plugin acts on"); the
   frontend never asks for that.
2. **Check-in not passed**: the student works through the map; when the content is
   done `final.status` is `required` and the closing flow opens **with** the
   final-exam step.
3. **Final passed**: `final.status == "passed"`: congratulations.
4. **Final exhausted**: `final.status == "exhausted"`. What happens next is not
   built: see `docs/CLOSING-RESTART.md`.

### The final's score and threshold

`outcome.final.percent`, `pass_percent` and `pass_operator` describe the **deciding**
final: the passing one, else the best score. It is what `{threshold}` (and
`{score}`) of the final mean after a reload. With no final sat `percent` is `null`
and the rule is the map's current one; all three are `null` when the map has no
final exam. The deciding attempt is not necessarily the latest: right after an
attempt, use that attempt's result.

Every attempt result (`POST .../submit`, `GET .../result`) carries `pass_percent`
and `pass_operator`, the rule saved with that attempt, for the check-in and the
final alike.

Clients read `passed` (a result) and `status` (the outcome). They never compare
`percent` with `pass_percent`: the verdict is made on the exact score, and
`percent` is rounded for display.

Rules worth knowing:

* `not_passed` is reported as soon as an attempt is closed without a pass, even if
  the map allows more check-in attempts; `attempts` says how many are left. An
  attempt still in progress is `not_taken`.
* `pass_percent` / `pass_operator` are the rule the deciding attempt was **graded
  with** (the passing one, else the best), frozen with the attempt: tightening the
  rule later does not change what a student was told. Never recompute the verdict
  from `percent` (rounded); read `status`.
* A passed check-in exempts the final only while `assessments.exemption.enabled`.
  With the exemption off the final stays `required`/`locked` as for anybody.
* An editor in preview sees `not_taken` and a `required`/`locked` final: a trial
  run is not a result.
* A passed check-in decides the status even while the final form is not published;
  it also skips the Moodle read (no completion is needed to say "not required").

## The congratulations text

`MapSettings.congratulations` (optional) holds what the congratulations screen
says, on the Rumbos card the frontend already has. One object per exam: `checkin`
(shown after a passed check-in) and `final` (after a passed final), each with
`title`, `body` and `ctaLabel`:

```json
"congratulations": {
  "checkin": {"title": "¡Lo lograste!", "body": "Sacaste {score} y el mínimo era {threshold}.", "ctaLabel": "Continuar"},
  "final": null
}
```

| rule | value |
| --- | --- |
| `title` | one line, up to 80 characters |
| `body` | up to 600 characters, line breaks allowed |
| `ctaLabel` | one line, up to 40 characters |
| markup | plain text only: `<` and `>` are refused |
| placeholders | `{score}` and `{threshold}`, nothing else: any other `{` or `}` is refused |
| `null` | the whole object, one exam, or one field: the frontend's default copy |

Texts are cleaned like every other text of the settings (normalised, control and
zero-width characters dropped, ends trimmed) **before** they are checked and
stored, so a hidden character cannot split a placeholder to slip past; a text
that ends up empty is `null`. Unset, the key is left out of the stored settings, so
no stored map or publication changes its hash.

Refusals are `422 trainer_settings_invalid` with the usual `errors[{path, rule,
message_key}]` and the same details in `problems[]`; no value is echoed. Paths are
`congratulations.checkin.title`, `.body`, `.cta_label`; rules (`message_key`
`trainer_settings.<rule>`): `congratulations_too_long`,
`congratulations_markup_not_allowed`, `congratulations_placeholder_unknown`. A
shape error (an unknown field such as `html`, a non-string) is the generic
validation 422. A stored text always loads, whatever the rules become.

**What the frontend does with it:** show it as **text** (never as HTML), and fill
the two placeholders itself, in one pass of plain string replacement over exactly
`{score}` and `{threshold}` and nothing else: `{score}` is the score it already
has and `{threshold}` is the pass mark of the same exam: for `checkin`,
`outcome.checkin.percent` and `outcome.checkin.pass_percent`; for `final`,
`outcome.final.percent` and `outcome.final.pass_percent` (or the same fields of
the attempt's result). Do not fill a final text with the check-in's threshold: the
two can differ if the rule changed between them. The backend never interpolates,
formats or evaluates a text.

## The failure, exhausted and route texts

Three more optional blocks of `MapSettings`, written by the editor. Each has the
same fields as a congratulations text: `title`, `body`, `ctaLabel`.

| block (JSON key) | when the frontend shows it | placeholders |
| --- | --- | --- |
| `failure` | after each failed attempt | `{attempt}`, `{attempts_max}`, `{attempts_left}`, `{threshold}` |
| `exhausted` | every final attempt used without passing (`outcome.final.status: exhausted`) | none |
| `routeInstructions` | on the map, after a failed check-in (`outcome.checkin.status: not_passed`) | none |

```json
"failure": {"title": "Casi", "body": "Intento {attempt} de {attempts_max}: te quedan {attempts_left}. Mínimo: {threshold}.", "ctaLabel": "Volver"},
"exhausted": null,
"routeInstructions": {"body": "Recorre el mapa y completa cada actividad."}
```

Everything else is as for the congratulations texts: the same caps, plain text
(`<` and `>` refused), cleaned before it is checked, `null` (a block or a field)
means the frontend's default copy (the backend holds none), an unset block is no
key in the stored settings (no map changes its hash), and a stored text always
loads. **Only the placeholders in the table**: any other `{` or `}` is refused,
so a block with none takes no brace at all, and `{score}` is not one of
`failure`'s.

Refusals are `422 trainer_settings_invalid`; paths are `failure.body`,
`exhausted.title`, `route_instructions.cta_label`, ...; rules (`message_key`
`trainer_settings.<rule>`): `journey_text_too_long`,
`journey_text_markup_not_allowed`, `journey_text_placeholder_unknown`.

**What the frontend does with them:** show them as text, and fill the
placeholders of `failure` in one pass of plain string replacement. The values,
right after the failed attempt:

| placeholder | value |
| --- | --- |
| `{attempt}` | `attempts.used` of the attempt's result |
| `{attempts_max}` | `outcome.final.attempts.max` (or `outcome.checkin.attempts.max`): the limit in force now, which is the one the start applies |
| `{attempts_left}` | the larger of 0 and `{attempts_max}` minus `{attempt}` |
| `{threshold}` | `pass_percent` of the attempt's result |

`attempts` of a result counts the attempts that exist when it is read, and its
`max` is the one saved when that attempt started: read an older result again and
`used` is today's count, not that attempt's number.

## What the plugin acts on (C4)

The only thing that may cause a write to a student's Moodle completion is a
**verified signed statement** from this backend, never anything the browser says.
The statement of every closed attempt (`app/contexts/results/domain/result_statement.py`, ES256, through
the existing outbox) already carries what the plugin needs to decide "mark all
the content complete":

| claim | use |
| --- | --- |
| `purpose` | `check_in` or `final` |
| `passed` | the frozen pass rule was met |
| `completes_course` | `passed` and the frozen policy had the exemption on |
| `jti` | the attempt id: accept each once (a resent statement changes nothing) |
| `sub`, `tenant`, `course_id` | whose course to complete |

So a passing `check_in` statement with `completes_course: true` is the signal to
mark the content complete, and the plugin must refuse to do it for anything else
(an unsigned message, a failed attempt, a `jti` already applied). A forged
frontend message that asked for completion would be a self-service completion
exploit. No endpoint is added for this and no claim was added: the statement is
unchanged, so the signing vectors and the plugin's verifier keep working.

## `POST /trainer/assessments/final/attempts`

Runs the same check first (in `observe` only its attempt refusals count: see
"Which guards apply"). Refusals:

* `409 {"detail": {"code": "closing_not_available", "message_key":
  "closing.not_available.<reason>", "message", "reason", "completed"?, "total"?}}`
* `409 {"detail": {"code": "no_attempts_left"}}`: the existing code, unchanged

The check-in is not gated. Resuming an open final attempt passes through the
gate too. Reading sections, saving and submitting an attempt are not re-checked
(an attempt exists only if its start passed); an attempt opened while the gate
was off can still be finished and expires with its time limit.

## Editor's trial run

An editor in preview can run the whole closing flow and its final-exam step.
The attempt is stored with `preview: true` (as for the check-in) and the
response of start and result carries `"preview": true`. It never counts toward
a student's attempts (`max_attempts` is not applied, reads filter by `preview`),
never writes a row in `passback_outbox` (`sync.state` is `not_required`), is
left out of `assessments export`, counted apart by `assessments stats`, and deleted by
`app.scripts.assessments purge-preview` (cron, 24 h). An editor cannot read a
student's attempt, nor the reverse.

## Freshness

* The module list (which bubbles are SCORM and visible) comes from the shared
  course-contents cache: at most `MOODLE_CONTENTS_TTL_SECONDS` (60 s) old, and
  up to `MOODLE_STALE_MAX_SECONDS` only while Moodle is down. It describes the
  course, not the student.
* The student's completion is **never cached**: it is read at every call. A
  student who has just finished the last SCORM is let in on the next call, and a
  revoked completion closes the exam on the next call.
* If either read fails the exam stays closed (`progress_unavailable`, retry).

## Closing eligibility: when to offer "Continuar al cierre"

`GET /trainer/closing/eligibility` (students, and editors in preview) answers
`{state, remaining_count, evaluated_at}`. It is **derived on every call** from
Moodle completion (read server-side with the service account, never from the
browser) and from the student's exam attempts. Nothing about it is stored, so
asking twice gives the same answer, and a student who finished the content before
the closing existed is `eligible` the first time anybody asks: there is nothing to
backfill. It is read-only (C4) and does not depend on `CLOSING_GATE_MODE` or any
mirror, passback or `uid` switch.

It is a separate route from `GET /trainer/closing` on purpose: it asks Moodle,
which `/closing` must never do in `observe` or `off` (tests pin that), and it has
its own failure meaning (`unknown`). `/closing` is unchanged, byte for byte.

### What was wrong (audit, from code; not reproduced on a real site)

* **(a) confirmed.** The backend had no read of a student's Moodle completion in
  any deployed environment: `app.state.completion_provider` was set only by tests,
  so `get_completion_provider` always returned the refusing provider
  (`UnavailableCompletionProvider`). In `enforce` every student with required
  SCORM got `progress_unavailable`; in `observe` Moodle was never asked
  (`scorm_gate: {satisfied: null, reason: not_checked}`).
* The backend also had **no "all content done" signal at all** (D29): the
  `Continuar al cierre` decision (U31 L2/L3) lived outside this repository, in the
  frontend, from the host state the plugin sends it. That is a code prediction,
  not something this repository can confirm or refute.
* **(b) cannot be answered here.** No backend state exists that "only appears if
  the student completed the last activity in this session". The only per-student
  state is the exam attempts. Whether the frontend or the plugin has such a
  dependency has to be checked in those repositories.
* **(c) partly.** The course contents are cached in process for
  `MOODLE_CONTENTS_TTL_SECONDS` (60 s): a map edited in Moodle is seen up to that
  late. "Required" was and is the same single rule (`required_scorm_cmids`); the
  eligibility uses the same facts and a test pins that they agree.

### The states a student can be in

| Situation | `GET /trainer/closing` before this change | `GET /trainer/closing/eligibility` |
|---|---|---|
| Course has no closing steps | `available: false, reason: not_enabled` | `not_configured` |
| Closing, required SCORM pending | `observe`: not checked, `scorm_gate.satisfied: null`; `enforce`: `progress_unavailable` (no provider) | `content_incomplete`, `remaining_count: n` |
| All required SCORM done, no attempt | `observe`: `required` (no content check); `enforce`: `progress_unavailable` | `eligible` |
| Check-in passed (exemption on) | `not_required_passed_checkin` | `eligible` (content not asked), or `finished` if the flow is only the final step |
| Final attempt started or failed, attempts left | `required` | `in_progress` (content done) or `content_incomplete` |
| Final passed | `passed` | `finished` |
| Every final attempt used, not passed | `exhausted` | `exhausted` |
| Moodle completion or contents unreadable | `enforce`: `progress_unavailable`; `observe`: not asked | `unknown`, `remaining_count: null` |
| Launch without a Moodle user id | `enforce`: `user_unlinked` | `unknown` |

### The decision table (`app/contexts/assessment/domain/closing_eligibility.py`)

`evaluate_closing_eligibility(course_config, completion_snapshot, closing_progress)`
is pure. The first row that applies wins.

| # | Facts | State |
|---|---|---|
| 1 | no closing steps | `not_configured` |
| 2 | the final is passed, or the plugin says the flow is finished | `finished` |
| 3 | check-in exempts and the flow is only the final exam step | `finished` |
| 4 | final step in the flow, check-in does not exempt, no attempts left | `exhausted` |
| 5 | check-in exempts: the content is not asked | go to 8 |
| 6 | course contents unreadable | `unknown` (`contents_unreadable`) |
| 7a | required content exists and completion is unreadable, or the launch has no `uid` | `unknown` (`completion_unreadable`, `user_unlinked`) |
| 7b | required content pending | `content_incomplete` |
| 8 | a final attempt exists and the final is in the flow | `in_progress` |
| 9 | otherwise | `eligible` |

**Required** is the exam gate's rule: an activity bubble of the map that is SCORM,
openable, visible to students and tracked for completion, and not a step of the
closing flow itself. A restricted one counts and is flagged for operators. A
Moodle state of 1 or 2 is complete; 3 (complete, failed) is not.

**`unknown`** is "do not prompt, ask again later". It is neither "not eligible"
nor "eligible". The app should retry after about 5 s, then back off to 15 s, and
stop after a few tries; the next time the student opens the map it asks again.
Each answer is counted per process (`assessment.application.eligibility_service.METRICS`,
`state.<state>` and `unknown.<cause>`) and logged.

**What the backend cannot know.** Which non-exam steps of the closing flow the
student finished lives in Moodle (D29). Until the plugin signs a statement for it,
`finished` means "the final passed, or nothing is left but a final the check-in
exempts", and a course whose closing has no final exam step never leaves
`eligible`. The app must keep hiding the card from its own host state in that
case. The pure rule has the seam (`flow_finished`, `None` today).

### Freshness: Moodle lag

Completion can appear a moment after a SCORM closes. The student's snapshot is
reused for `CLOSING_COMPLETION_TTL_SECONDS` (15 s). Why 15: it absorbs a burst of
polls (many tabs, a retry loop) into one Moodle call, and is short enough that the
next ordinary poll shows the truth. After an activity closes, the app calls
`GET /trainer/closing/eligibility?fresh=true` once; a forced read happens at most
every `CLOSING_REFRESH_MIN_INTERVAL_SECONDS` (5 s) per student, and asked sooner
the cached snapshot answers (never an error). If it still says
`content_incomplete`, retry the same way after 5 s and 10 s. A failed Moodle read
is never cached and never served stale. Caches are per process, like the contents
cache. `evaluated_at` is when the answer was computed, not when Moodle was read.

### Operator commands (read-only; keep the output to operators)

```bash
# Why is this student (not) offered the closing? Prints the blocking activities.
python -m app.scripts.closing eligibility \
  --tenant <tenant id> --uid <Moodle user id> --course <course id>

# How many enrolled students are eligible / content_incomplete, per course.
python -m app.scripts.closing eligibility-report \
  --tenant <tenant id> --course <course id>
```

The blocking list (cmid, name, reason, restriction kinds) exists only there and in
the INFO log line `closing_eligibility` (state, count, blocking as JSON, no student
identity). Students get the state and the count. The `eligibility` command cannot
see exam attempts (a launch `sub` cannot be derived from a Moodle user id): a
student who passed the final is `finished` in the app and may show `eligible`
there. The report cannot join attempts to the enrolled list either, so it prints
`finished` as separate counts of distinct launch subjects with a passed final and a
passed check-in in the course.

## Before the real provider (built, not yet run against a real Moodle)

`CompletionProvider.completed_cmids(course_id, sub)` is the port
(`app/contexts/assessment/infrastructure/completion.py`). The real implementation needs two things that do
not exist yet:

1. **A Moodle user id.** `sub` is a pseudonymous 32-hex id; Moodle cannot be
   asked about it. The plugin has to sign one more claim in the launch
   assertion (working name `uid`, the Moodle user id). Nothing in the backend
   reads it until the plugin signs it, and it must never reach a log.
2. **Proof that the service account may read other users' completion.** Run this
   once against a real site with a test student, before the provider is built.

### The check command (run this first)

In the backend's environment, with its real `MOODLE_BASE_URL` and
`MOODLE_SERVICE_TOKEN`:

```bash
python -m app.scripts.closing check-service-account \
  --tenant <tenant id> --uid <Moodle id of the test student> --course <course id>
```

It makes two reads (`core_course_get_contents` and
`core_completion_get_activities_completion_status`) and writes nothing. It says
whether completion came back, and if not Moodle's error code with the likely
cause; the tracked activities of the course the completion answer **leaves out**,
with what the contents say of each (hidden, restriction kinds, visible to the
service account); and for the published map the gate would use, each required
SCORM with its `state` and `tracking`, or `OMITTED`, plus the map activities that
are not in the contents at all. It prints no token, user id, name or Moodle error
text, so the output can be shared. Exit status 0: completion read; 1: not read;
2: unknown tenant.

**A limit of the gate rule that this report exposes.** The gate treats
`uservisible: false` in the course contents as hidden, and the contents are read
by the service account. So a SCORM that **the service account** cannot see (a
restriction that applies to it, for instance) is **not required**: for that
activity the gate fails open, whatever students see. This corrects the assumption
under "Open question: restricted activities" that the service account sees
everything. The report lists such activities under "the gate does NOT require"
and flags the ones with no hidden flag. The rule is unchanged: fix the account's
role or the course, or decide the rule with the provider.

What Moodle's function does (read in the code of the plugin's dev site,
`completion/classes/external.php`, not run against the production site): reading
another user needs `report/progress:view`, and a shared group in a course with
separate groups; and it **skips every activity the calling account cannot see**.
Visibility is the service account's, not the student's. A required SCORM that the
answer leaves out although the contents show it as visible would count as not
completed for everybody (`OMITTED`), and one the student cannot see but the
account can is still required and reported (the restriction question above).

The command does not test freshness (point 4 below): complete the SCORM as the
test student and run it again.

### The same by hand

```bash
# Moodle web service call, from any machine that can reach the site.
# MOODLE_URL is the backend's MOODLE_BASE_URL; the token is the backend's
# MOODLE_SERVICE_TOKEN (typed, not kept in shell history).
read -rs WSTOKEN; export WSTOKEN
MOODLE_URL=https://your-moodle.example
COURSE_ID=<course id>            # a course with at least one tracked SCORM
USER_ID=<Moodle id of the test student, enrolled in that course>

# (a) the function is enabled for the service: prints True
curl -sS "$MOODLE_URL/webservice/rest/server.php" \
  --data-urlencode "wstoken=$WSTOKEN" \
  --data-urlencode "wsfunction=core_webservice_get_site_info" \
  --data-urlencode "moodlewsrestformat=json" |
  python -c "import json,sys; print('core_completion_get_activities_completion_status' in [f['name'] for f in json.load(sys.stdin)['functions']])"

# (b) read the test student's completion
curl -sS "$MOODLE_URL/webservice/rest/server.php" \
  --data-urlencode "wstoken=$WSTOKEN" \
  --data-urlencode "wsfunction=core_completion_get_activities_completion_status" \
  --data-urlencode "moodlewsrestformat=json" \
  --data-urlencode "courseid=$COURSE_ID" \
  --data-urlencode "userid=$USER_ID"
```

What has to be true (all four) before the provider is written:

1. (a) prints `True`.
2. (b) answers `{"statuses":[...],"warnings":[]}`, not an `exception` /
   `errorcode` object (`accessexception`, `requiredcapability`, ... means the
   service account's role lacks the capability to view other users' completion
   in that course; the message names it: ask the Moodle admin to grant it).
3. Each SCORM `cmid` of the course appears with `modname: "scorm"` and
   `tracking` 1 or 2. `state` is `0` (incomplete), `1` (complete), `2` (complete,
   pass) or `3` (complete, fail); the provider will count only 1 and 2.
4. Freshness: complete a SCORM as the test student (or have it completed), run
   (b) again straight away: that `cmid` must read `1` or `2` at once; reset the
   student's attempt in Moodle and run (b) again: it must read `0`. A delay
   here is the real maximum age of the signal.

Report the output (without the token) and the numbers `state` took.

## Marking SCORM complete on staging (a Moodle step, not a backend tool)

The backend reads Moodle and never writes completion, so a staging helper does
not belong here. To exercise the gate end to end with a test student, in Moodle
(or with a plugin CLI if the plugin team provides one): complete the SCORM
activities as that student, or use *Course administration > Reports > Activity
completion* ("Override" cell) / *Course completion* to mark an activity
complete or incomplete for the user. The backend sees the change on its next
call (see the freshness check above).

## Order of deploy and of rollback

Deploy: **backend first** (migration `e1f4a7c2b630`, mode `off`), then the
plugin that signs `uid` and the frontend, then `enforce` once the completion
provider exists. `observe` is opt-in per environment and can be set as soon as the
backend that has it is deployed; going back to `off` is the same one-line change
and restart, and needs no data change. After the deploy run `alembic current`: the entrypoint starts
the container even when a migration fails, and the new code selects the new
column, so with the column missing **every** authenticated request fails. If
`current` is not `e1f4a7c2b630`, roll the image back.

Rollback, in this order:

1. **Backend to `CLOSING_GATE_MODE=off` first** and restart it. The final exam
   is open as before and is listed in the trainer again, so whatever the
   frontend or the plugin does next cannot lock students out. `/trainer/closing`
   keeps answering.
2. Then revert the frontend and, if needed, the plugin. Leaving the plugin's
   `uid` in place is harmless: a backend without this change ignores the claim
   (verify it, see below).
3. Only then, if the whole change must go, roll the backend image back and, last,
   `alembic downgrade d2a9e5b7c316` (drops `access_tokens.moodle_user_id`).
   Never downgrade while the new image still runs: it selects that column.

## Checking the deployed service ignores claims it does not know

The code does (the tests send unknown claims), but what runs in the deployed
service is what counts. A launch needs the tenant's private key, which only the
plugin side holds; run this where that key is, against the deployed backend
(a test `sub`, role `student`). It redeems one assertion and creates one
short-lived token; a 200 means the extra claims were accepted.

```python
import json, secrets, sys, time, urllib.request
import jwt  # PyJWT, with cryptography

KEY = open(sys.argv[1]).read()  # the tenant's private key (PEM)
ISS, KID, COURSE = sys.argv[2], sys.argv[3], int(sys.argv[4])
URL = sys.argv[5].rstrip("/") + "/api/v1/auth/launch"
now = int(time.time())
claims = {
    "iss": ISS,
    "aud": "rumbos",
    "sub": "0" * 32,
    "course": COURSE,
    "role": "student",
    "iat": now,
    "exp": now + 60,
    "jti": secrets.token_urlsafe(16),
    "uid": 1,
    "claim_the_backend_does_not_know": {"x": [1, 2]},
}
token = jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID})
req = urllib.request.Request(
    URL, json.dumps({"assertion": token}).encode(), {"Content-Type": "application/json"}
)
print(urllib.request.urlopen(req).status)  # expect 200
```

Run it before and after the backend deploy: a 200 both times means the old
backend tolerates the plugin's new claim and the new one stores it.
