from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user, require_roles
from app.config import settings
from app.db.models import AuditLog, Notification, User
from app.db.postgres import get_db
from app.llm.ollama_client import check_ollama_health
from app.rag.vector_store import vector_store

router = APIRouter(tags=["admin"])


@router.get("/health")
async def health_check():
    ollama = await check_ollama_health()
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "ollama": ollama,
        "vector_db": {
            "provider": "chromadb",
            "approved_chunks": vector_store.count(),
        },
        "servicenow_enabled": settings.SERVICENOW_ENABLED,
    }


@router.get("/audit")
async def get_audit_logs(
    limit: int = 100,
    _: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit))
    logs = res.scalars().all()
    return [
        {
            "id": log.id,
            "actor_id": log.actor_id,
            "action": log.action,
            "target_type": log.target_type,
            "target_id": log.target_id,
            "details": log.details_json,
            "created_at": log.created_at.isoformat(),
        }
        for log in logs
    ]


@router.get("/notifications")
async def list_notifications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(Notification)
        .where(Notification.user_id == current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(30)
    )
    items = res.scalars().all()
    return [
        {
            "id": n.id,
            "title": n.title,
            "body": n.body,
            "link_url": n.link_url,
            "is_read": n.is_read,
            "created_at": n.created_at.isoformat(),
        }
        for n in items
    ]
