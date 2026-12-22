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
from app.services.notifications import notify_roles, notify_users

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

REVIEWER_ROLES = ("admin",)  # only admins approve knowledge
SOURCE_TYPES = {"sop", "resolved_case"}


class KnowledgeSubmitRequest(BaseModel):
    title: str
    category: str = "General"
    os_scope: str = "Windows Server 2019/2022"
    source_type: str = "resolved_case"
    content_markdown: str


class ReviewDecisionRequest(BaseModel):
    decision: str  # approve | reject | archive
    review_notes: str | None = None


def _validate_category(category: str) -> str:
    if category not in settings.KNOWLEDGE_CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown category '{category}'. Allowed: {', '.join(settings.KNOWLEDGE_CATEGORIES)}",
        )
    return category


def _require_text(value: str, field: str) -> str:
    value = value.strip()
    if not value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{field} cannot be empty")
    return value


def _doc_out(d: KnowledgeDocument) -> dict:
    return {
        "id": d.id,
        "title": d.title,
        "category": d.category,
        "os_scope": d.os_scope,
        "source_type": d.source_type,
        "status": d.status,
        "version": d.version,
        "submitted_by": d.submitted_by,
        "pii_warnings": d.pii_warnings or [],
        "review_notes": d.review_notes,
        "indexed_at": d.indexed_at.isoformat() if d.indexed_at else None,
        "updated_at": d.updated_at.isoformat(),
        "content_markdown": d.content_markdown,
    }


async def _finish_submission(db: AsyncSession, doc: KnowledgeDocument, submitter: User) -> dict | None:
    """Admins' submissions are approved and indexed at once; everyone else's wait for review."""
    if submitter.role != "admin":
        await _announce_submission(db, doc, submitter)
        return None
    doc.status = "approved"
    doc.reviewed_by = submitter.id
    doc.review_notes = "Added directly by an admin."
    index_result = await index_approved_document(db, doc)
    await record_audit(
        db,
        actor_id=submitter.id,
        action="KNOWLEDGE_APPROVE",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"version": doc.version, "notes": doc.review_notes, "index": index_result},
    )
    return index_result


async def _announce_submission(db: AsyncSession, doc: KnowledgeDocument, submitter: User) -> None:
    body = f"{submitter.username} submitted \"{doc.title}\" ({doc.category}) for review."
    if doc.pii_warnings:
        body += f" Secret/PII warnings: {', '.join(doc.pii_warnings)}."
    await notify_roles(db, REVIEWER_ROLES, "New knowledge awaiting review", body, exclude_user_id=submitter.id)


@router.get("/categories")
async def list_categories(_: User = Depends(get_current_user)):
    return settings.KNOWLEDGE_CATEGORIES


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
    return [_doc_out(d) for d in res.scalars().all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def submit_knowledge(
    payload: KnowledgeSubmitRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    title = _require_text(payload.title, "Title")
    content = _require_text(payload.content_markdown, "Content")
    category = _validate_category(payload.category)
    if payload.source_type not in SOURCE_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid source_type")

    warnings = scan_for_secrets(content)
    doc = KnowledgeDocument(
        title=title,
        category=category,
        os_scope=payload.os_scope.strip() or "Windows Server 2019/2022",
        source_type=payload.source_type,
        content_markdown=content,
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
    index_result = await _finish_submission(db, doc, current_user)
    await db.commit()
    return {"id": doc.id, "status": doc.status, "pii_warnings": warnings, "index": index_result}


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_knowledge_file(
    title: str = Form(...),
    category: str = Form("General"),
    os_scope: str = Form("Windows Server 2019/2022"),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    title = _require_text(title, "Title")
    category = _validate_category(category)

    raw_bytes = await file.read(settings.MAX_UPLOAD_BYTES + 1)
    if len(raw_bytes) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File is larger than {settings.MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
        )

    safe_name = Path(file.filename or "document.txt").name
    try:
        text = extract_text_from_upload(safe_name, raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - corrupt PDFs/DOCX raise library-specific errors
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Could not read file: {exc}") from exc
    text = text.strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No text could be extracted from the file")

    warnings = scan_for_secrets(text)
    doc = KnowledgeDocument(
        title=title,
        category=category,
        os_scope=os_scope.strip() or "Windows Server 2019/2022",
        source_type="sop",
        content_markdown=text,
        status="pending_review",
        submitted_by=current_user.id,
        pii_warnings=warnings,
    )
    db.add(doc)
    await db.flush()

    # Prefix with the document id so two uploads with the same file name never overwrite each other.
    storage_dir = Path(settings.DOCS_STORAGE_DIR)
    storage_dir.mkdir(parents=True, exist_ok=True)
    dest = storage_dir / f"{doc.id}_{safe_name}"
    dest.write_bytes(raw_bytes)
    doc.file_path = str(dest)

    await record_audit(
        db,
        actor_id=current_user.id,
        action="KNOWLEDGE_UPLOADED",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"filename": safe_name, "pii_warnings": warnings},
    )
    index_result = await _finish_submission(db, doc, current_user)
    await db.commit()
    return {"id": doc.id, "status": doc.status, "pii_warnings": warnings, "index": index_result}


@router.post("/{doc_id}/review")
async def review_knowledge(
    doc_id: str,
    payload: ReviewDecisionRequest,
    reviewer: User = Depends(require_roles(*REVIEWER_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
    doc = res.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    decision = payload.decision.lower()
    if decision not in {"approve", "reject", "archive"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid decision")

    notes = (payload.review_notes or "").strip() or None
    index_result = None
    if decision == "approve":
        if doc.status == "approved":
            doc.version += 1
        doc.status = "approved"
    elif decision == "reject":
        doc.status = "rejected"
    else:
        doc.status = "archived"
    doc.reviewed_by = reviewer.id
    doc.review_notes = notes

    if decision == "approve":
        index_result = await index_approved_document(db, doc)
    else:
        await remove_document_from_index(db, doc.id)

    await record_audit(
        db,
        actor_id=reviewer.id,
        action=f"KNOWLEDGE_{decision.upper()}",
        target_type="knowledge_document",
        target_id=doc.id,
        details={"version": doc.version, "notes": notes, "index": index_result},
    )

    if doc.submitted_by != reviewer.id:
        verb = {"approve": "approved", "reject": "rejected", "archive": "archived"}[decision]
        body = f"{reviewer.username} {verb} \"{doc.title}\"."
        if notes:
            body += f" Notes: {notes}"
        await notify_users(db, [doc.submitted_by], f"Knowledge {verb}", body)

    await db.commit()
    return {"id": doc.id, "status": doc.status, "version": doc.version, "index": index_result}
