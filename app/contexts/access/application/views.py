from typing import Literal

from app.enums import Role
from app.shared.api_model import ApiModel


class LaunchResponse(ApiModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int
    role: Role
    course_id: int
    host_origin: str


class Features(ApiModel):
    """What the caller's tenant has switched on."""

    widgets: bool


class MeResponse(ApiModel):
    role: Role
    course_id: int
    features: Features
