"""Why an exam or the closing flow says no, mapped to HTTP in the API layer."""

from app.exceptions import DomainError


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
    codes (`assessment.domain.closing_gate.Reason`); `completed` and `total` are the SCORM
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
