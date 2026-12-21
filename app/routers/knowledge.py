from pathlib import Path
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user, require_roles
from app.config import settings
from app.db.models import KnowledgeDocument, User
from app.db.postgres import get_db
from app.services.audit import record_audit
from app.services.ingestion import (
    extract_text_from_upload,
    index_approved_document,
    remove_document_from_index,
    scan_for_secrets,
)

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class KnowledgeSubmitRequest(BaseModel):
    title: str
    category: str = "General"
    os_scope: str = "Windows Server 2019/2022"
    source_type: str = "resolved_case"
    content_markdown: str


class ReviewDecisionRequest(BaseModel):
    decision: str  # approve | reject | archive
    review_notes: str | None = None


@router.get("")
async def list_knowledge(
    status_filter: str | None = None,
    category: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(KnowledgeDocument).order_by(KnowledgeDocument.updated_at.desc())
    if current_user.role == "member":
        # Members see approved knowledge plus their own submissions
        stmt = stmt.where(
            (KnowledgeDocument.status == "approved") | (KnowledgeDocument.submitted_by == current_user.id)
        )
    if status_filter:
        stmt = stmt.where(KnowledgeDocument.status == status_filter)
    if category and category != "All":
        stmt = stmt.where(KnowledgeDocument.category == category)

    res = await db.execute(stmt)
    docs = res.scalars().all()
    return [
        {
            "id": d.id,
            "title": d.title,
            "category": d.category,
            "os_scope": d.os_scope,
            "source_type": d.source_type,
            "status": d.status,
            "version": d.version,
            "pii_warnings": d.pii_warnings or [],
            "review_notes": d.review_notes,
            "indexed_at": d.indexed_at.isoformat() if d.indexed_at else None,
            "updated_at": d.updated_at.isoformat(),
            "content_markdown": d.content_markdown,
        }
        for d in docs
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
async def submit_knowledge(
    payload: KnowledgeSubmitRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    warnings = scan_for_secrets(payload.content_markdown)
    doc = KnowledgeDocument(
        title=payload.title.strip(),
        category=payload.category,
        os_scope=payload.os_scope,
        source_type=payload.source_type,
        content_markdown=payload.content_markdown.strip(),
        status="pending_review",
        submitted_by=current_user.id,
        pii_warnings=warnings,
    )
    db.add(doc)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        action="KNOWLEDGE_SUBMITTED",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"title": doc.title, "category": doc.category, "pii_warnings": warnings},
    )
    await db.commit()
    return {"id": doc.id, "status": doc.status, "pii_warnings": warnings}


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_knowledge_file(
    title: str = Form(...),
    category: str = Form("General"),
    os_scope: str = Form("Windows Server 2019/2022"),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    raw_bytes = await file.read()
    try:
        text = extract_text_from_upload(file.filename or "upload.txt", raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    storage_dir = Path(settings.DOCS_STORAGE_DIR)
    storage_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "document.txt").name
    dest = storage_dir / f"{current_user.id[:8]}_{safe_name}"
    dest.write_bytes(raw_bytes)

    warnings = scan_for_secrets(text)
    doc = KnowledgeDocument(
        title=title.strip(),
        category=category,
        os_scope=os_scope,
        source_type="sop",
        file_path=str(dest),
        content_markdown=text,
        status="pending_review",
        submitted_by=current_user.id,
        pii_warnings=warnings,
    )
    db.add(doc)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        action="KNOWLEDGE_UPLOADED",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"filename": safe_name, "pii_warnings": warnings},
    )
    await db.commit()
    return {"id": doc.id, "status": doc.status, "pii_warnings": warnings}


@router.post("/{doc_id}/review")
async def review_knowledge(
    doc_id: str,
    payload: ReviewDecisionRequest,
    reviewer: User = Depends(require_roles("admin", "reviewer")),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
    doc = res.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    decision = payload.decision.lower()
    if decision not in {"approve", "reject", "archive"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid decision")

    index_result = None
    if decision == "approve":
        if doc.status == "approved":
            doc.version += 1
        doc.status = "approved"
        doc.reviewed_by = reviewer.id
        doc.review_notes = payload.review_notes
        index_result = await index_approved_document(db, doc)
    elif decision == "reject":
        doc.status = "rejected"
        doc.reviewed_by = reviewer.id
        doc.review_notes = payload.review_notes
        await remove_document_from_index(db, doc.id)
    elif decision == "archive":
        doc.status = "archived"
        doc.reviewed_by = reviewer.id
        doc.review_notes = payload.review_notes
        await remove_document_from_index(db, doc.id)

    await record_audit(
        db,
        actor_id=reviewer.id,
        action=f"KNOWLEDGE_{decision.upper()}",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"version": doc.version, "notes": payload.review_notes, "index": index_result},
    )
    await db.commit()
    return {"id": doc.id, "status": doc.status, "version": doc.version, "index": index_result}
