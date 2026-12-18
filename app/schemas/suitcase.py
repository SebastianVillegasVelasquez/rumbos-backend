"""Wire shapes of the closing suitcase (contract v2, section C). Snake_case like
the rest of the trainer contract (decision D12)."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SuitcaseItemOut(_Out):
    step_key: str
    kept_at: datetime


class SuitcaseOut(_Out):
    """What the student chose to keep, oldest first. Only the keys: the client
    already holds the flow and shows the titles. It says nothing about passing
    or completing a step."""

    items: list[SuitcaseItemOut]


class SuitcaseEmptied(_Out):
    removed: int
