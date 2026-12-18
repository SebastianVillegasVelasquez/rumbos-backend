"""Storage of the closing suitcase. It runs on a scoped session, so only the
caller's tenant and course are visible; `sub` narrows to one user."""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SuitcaseItem


class SqlAlchemySuitcaseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def keys(self, sub: str) -> list[tuple[str, datetime]]:
        """The step keys the user kept, in the order they were put in."""
        rows = (
            await self._s.execute(
                select(SuitcaseItem.step_key, SuitcaseItem.created_at)
                .where(SuitcaseItem.sub == sub)
                .order_by(SuitcaseItem.created_at, SuitcaseItem.step_key)
            )
        ).all()
        found = [(r.step_key, r.created_at) for r in rows]
        await self._s.rollback()
        return found

    async def keep(self, course_id: int, sub: str, step_key: str) -> None:
        """Puts a step in the suitcase. Keeping it twice is the same as once."""
        exists = await self._s.scalar(
            select(SuitcaseItem.id).where(
                SuitcaseItem.sub == sub, SuitcaseItem.step_key == step_key
            )
        )
        if exists is not None:
            await self._s.rollback()
            return
        self._s.add(
            SuitcaseItem(moodle_course_id=course_id, sub=sub, step_key=step_key)
        )
        try:
            await self._s.commit()
        except IntegrityError:  # a racing keep: it is already there
            await self._s.rollback()

    async def empty(self, sub: str) -> int:
        done = await self._s.execute(
            delete(SuitcaseItem).where(SuitcaseItem.sub == sub)
        )
        await self._s.commit()
        return int(done.rowcount)  # type: ignore[attr-defined]
