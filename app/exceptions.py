"""Domain errors, raised by repositories/services and mapped to HTTP in the API layer."""


class DomainError(Exception):
    """Base class for expected, business-level failures."""


class CourseMapNotFoundError(DomainError):
    pass


class TrainerNotFoundError(DomainError):
    """An unknown id, or a trainer feature that is off for the caller's course
    (the same answer, so nothing is revealed about what exists)."""


class AssessmentConflictError(DomainError):
    """The request clashes with the state of an attempt. `code` is one of
    `no_attempts_left`, `locked`, `submitted`, `expired`, `in_progress`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ClosingNotAvailableError(DomainError):
    """The final exam cannot be started yet. `reason` is one of the gate's
    codes (`app.closing.gate.Reason`); `completed` and `total` are the SCORM
    counts, present only when that is the reason."""

    def __init__(
        self, reason: str, completed: int | None = None, total: int | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.completed = completed
        self.total = total


class TrainerRateLimitedError(DomainError):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many requests")
        self.retry_after = retry_after


class TrainerSettingsInvalidError(DomainError):
    """The trainer or assessment settings name content that is not deployed,
    or an assessment step without an exam. `problems` as `WelcomeInvalidError`."""

    def __init__(self, problems: list[dict[str, str]]) -> None:
        super().__init__("trainer settings invalid")
        self.problems = problems


class ArchiveInvalidError(DomainError):
    """A `.rumbos` archive is malformed, hostile or inconsistent. `problems` are
    `{path, code, message}` dicts (never the offending input)."""

    def __init__(self, problems: list[dict[str, str]]) -> None:
        super().__init__("archive invalid")
        self.problems = problems


class ArchiveVersionUnsupportedError(DomainError):
    """The archive was written for a newer reader, or in a format this one does
    not know."""

    def __init__(self, supported: int) -> None:
        super().__init__("archive version unsupported")
        self.supported = supported


class ArchiveTooLargeError(DomainError):
    """The archive is bigger than `IMPORT_MAX_BYTES`."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"archive exceeds {limit_bytes} bytes")
        self.limit_bytes = limit_bytes
