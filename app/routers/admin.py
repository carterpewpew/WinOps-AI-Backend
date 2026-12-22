from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user, require_roles
from app.config import settings
from app.db.models import AuditLog, KnowledgeDocument, Notification, User
from app.db.postgres import get_db
from app.integrations.servicenow import servicenow_configured
from app.llm.ollama_client import check_ollama_health
from app.rag.vector_store import vector_store
from app.services.audit import record_audit
from app.services.ingestion import refresh_indexes

router = APIRouter(tags=["admin"])


@router.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    ollama = await check_ollama_health()
    approved = await db.scalar(
        select(func.count()).select_from(KnowledgeDocument).where(KnowledgeDocument.status == "approved")
    )
    unindexed = await db.scalar(
        select(func.count())
        .select_from(KnowledgeDocument)
        .where(KnowledgeDocument.status == "approved", KnowledgeDocument.indexed_at.is_(None))
    )
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "ollama": ollama,
        "vector_db": {
            "provider": "chromadb",
            "approved_chunks": vector_store.count(),
            "approved_docs": approved or 0,
            "unindexed_docs": unindexed or 0,
        },
        "servicenow_enabled": servicenow_configured(),
    }


@router.post("/admin/reindex")
async def reindex_knowledge(
    admin: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
):
    """Embed approved documents missing from ChromaDB and rebuild BM25."""
    report = await refresh_indexes(db)
    await record_audit(db, actor_id=admin.id, action="KNOWLEDGE_REINDEX", target_type="knowledge_index", details=report)
    await db.commit()
    return report


@router.get("/audit")
async def get_audit_logs(
    limit: int = 100,
    _: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(min(max(limit, 1), 500)))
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
        for log in res.scalars().all()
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
    return [
        {
            "id": n.id,
            "title": n.title,
            "body": n.body,
            "link_url": n.link_url,
            "is_read": n.is_read,
            "created_at": n.created_at.isoformat(),
        }
        for n in res.scalars().all()
    ]


@router.post("/notifications/read-all")
async def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        update(Notification)
        .where(Notification.user_id == current_user.id, Notification.is_read.is_(False))
        .values(is_read=True)
    )
    await db.commit()
    return {"updated": result.rowcount or 0}


@router.post("/notifications/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(Notification).where(Notification.id == notification_id, Notification.user_id == current_user.id)
    )
    notification = res.scalar_one_or_none()
    if not notification:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    notification.is_read = True
    await db.commit()
    return {"id": notification.id, "is_read": True}
