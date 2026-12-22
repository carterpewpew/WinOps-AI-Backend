from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification, User


async def notify_users(
    db: AsyncSession,
    user_ids: Iterable[str],
    title: str,
    body: str,
    link_url: str | None = None,
) -> None:
    for user_id in dict.fromkeys(user_ids):
        db.add(Notification(user_id=user_id, title=title, body=body, link_url=link_url))
    await db.flush()


async def notify_roles(
    db: AsyncSession,
    roles: Iterable[str],
    title: str,
    body: str,
    exclude_user_id: str | None = None,
    link_url: str | None = None,
) -> None:
    res = await db.execute(select(User.id).where(User.role.in_(list(roles)), User.is_active.is_(True)))
    ids = [uid for uid in res.scalars().all() if uid != exclude_user_id]
    await notify_users(db, ids, title, body, link_url)
