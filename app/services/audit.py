from sqlalchemy.ext.asyncio import AsyncSession
from app.db.models import AuditLog


async def record_audit(
    db: AsyncSession,
    actor_id: str | None,
    action: str,
    target_type: str,
    target_id: str | None = None,
    details: dict | None = None,
) -> None:
    """Persist an immutable audit log entry."""
    entry = AuditLog(
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details_json=details,
    )
    db.add(entry)
    await db.flush()
