from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.auth.security import hash_password
from app.db.models import User

# Demo accounts and the names they appear under in the demo tickets' "Assigned to" column.
DEMO_DISPLAY_NAMES = {"admin": "Alex Morgan", "member": "Sam Patel"}

# Columns added after the first release. create_all() does not alter existing tables, so add them here.
_ADDED_COLUMNS = {"users": {"display_name": "VARCHAR(128)"}}


async def add_missing_columns(conn: AsyncConnection) -> list[str]:
    """Add columns introduced after a database was created. Returns the columns it added."""

    def existing_columns(sync_conn, table: str) -> set[str]:
        return {c["name"] for c in inspect(sync_conn).get_columns(table)}

    added = []
    for table, columns in _ADDED_COLUMNS.items():
        present = await conn.run_sync(existing_columns, table)
        for name, ddl in columns.items():
            if name not in present:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                added.append(f"{table}.{name}")
    return added


async def retire_reviewer_role(db: AsyncSession) -> int:
    """There are two roles, admin and member. Make any account left with the old reviewer role a member."""
    result = await db.execute(text("UPDATE users SET role = 'member' WHERE role = 'reviewer'"))
    await db.commit()
    return result.rowcount or 0


async def seed_default_users(db: AsyncSession) -> bool:
    """Create the demo accounts if the users table is empty, and give demo accounts their display names.

    Returns True if it created the accounts.
    """
    existing = (await db.execute(select(User))).scalars().all()
    if existing:
        for user in existing:
            if not user.display_name and user.username in DEMO_DISPLAY_NAMES:
                user.display_name = DEMO_DISPLAY_NAMES[user.username]
        await db.commit()
        return False

    db.add_all(
        [
            User(
                username=username,
                display_name=DEMO_DISPLAY_NAMES[username],
                email=f"{username}@winops.local",
                password_hash=hash_password(f"{username}123"),
                role=role,
            )
            for username, role in [("admin", "admin"), ("member", "member")]
        ]
    )
    await db.commit()
    return True
