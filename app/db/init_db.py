from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import hash_password
from app.db.models import User


async def seed_default_users(db: AsyncSession) -> None:
    """Create default demo accounts if the users table is empty."""
    existing = await db.execute(select(User.id).limit(1))
    if existing.scalar_one_or_none() is not None:
        return

    defaults = [
        User(
            username="admin",
            email="admin@winops.local",
            password_hash=hash_password("admin123"),
            role="admin",
        ),
        User(
            username="reviewer",
            email="reviewer@winops.local",
            password_hash=hash_password("reviewer123"),
            role="reviewer",
        ),
        User(
            username="member",
            email="member@winops.local",
            password_hash=hash_password("member123"),
            role="member",
        ),
    ]
    db.add_all(defaults)
    await db.commit()
