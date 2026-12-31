"""Access tokens as they are stored and what they stand for."""

import uuid
from datetime import datetime

from pydantic import Field

from app.enums import Role
from app.shared.api_model import ApiModel


class NewAccessToken(ApiModel):
    """A token being stored; `token_hash` is the SHA-256 of the secret."""

    token_hash: str
    tenant_id: uuid.UUID
    course_id: int
    role: Role
    sub: str
    expires_at: datetime
    # The signed `uid` claim when the plugin sent a valid one; never logged.
    moodle_user_id: int | None = Field(default=None, repr=False)
    # Exam accommodations: see `Accommodations`.
    exam_extra_time: int = 0
    exam_no_listening: bool = False


class TokenGrant(ApiModel):
    """What a valid bearer token stands for."""

    tenant_id: uuid.UUID
    course_id: int
    role: Role
    sub: str
    expires_at: datetime
    moodle_user_id: int | None = Field(default=None, repr=False)
    # Exam accommodations: see `Accommodations`.
    exam_extra_time: int = 0
    exam_no_listening: bool = False
