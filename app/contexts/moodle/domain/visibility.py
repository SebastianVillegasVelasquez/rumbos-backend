"""Which modules of a course a learner can see and open."""

from app.contexts.moodle.domain.records import MoodleModule, MoodleSection


def is_bubble_candidate(module: MoodleModule) -> bool:
    """Whether a Moodle module is meaningful as a bubble on the map.

    A candidate is a module that is not a `label` (just text on the course
    page), has a `url`, and does not have `noviewlink` set (nothing to open).

    Deliberately NOT used: `visibleoncoursepage == 0` ("stealth" activities,
    reachable by link but not listed) stays a candidate, and `candisplay` is
    not consulted. Hiding is a separate concern, see `is_hidden`.

    This is the single place to change the candidate rule.
    """
    return module.modname != "label" and bool(module.url) and not module.noviewlink


def is_hidden(section: MoodleSection, module: MoodleModule) -> bool:
    """Whether learners would not see this module.

    True if the section is not visible, the module is not visible, or
    `uservisible` is false. `uservisible` alone is not trusted: the service
    token belongs to a privileged user who can see hidden content, so Moodle
    reports `uservisible: true` for things learners cannot see. A hidden
    section hides all its modules even when each module says `visible: 1`.
    """
    return not (section.visible and module.visible and module.uservisible)
