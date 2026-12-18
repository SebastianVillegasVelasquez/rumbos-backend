import uuid

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseORM

UQ_SUITCASE_ITEM = "uq_suitcase_items_user_step"


class SuitcaseItem(BaseORM):
    """A keepsake a student put in the closing suitcase: one step of the closing
    flow, by its key. It records that the student chose to keep the step, never
    that they passed or completed it: those stay in Moodle and in the exam
    attempts (D29). `created_at` is when it was put in."""

    __tablename__ = "suitcase_items"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "moodle_course_id", "sub", "step_key", name=UQ_SUITCASE_ITEM
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    moodle_course_id: Mapped[int] = mapped_column(Integer)
    sub: Mapped[str] = mapped_column(String(128))
    step_key: Mapped[str] = mapped_column(String(80))
