import io
import re
from datetime import datetime, timezone
from typing import Any
from docx import Document as DocxDocument
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KnowledgeDocument
from app.rag.bm25_index import bm25_index
from app.rag.chunker import chunk_markdown
from app.rag.embeddings import embed_texts
from app.rag.vector_store import vector_store

SECRET_PATTERNS = [
    ("Possible password assignment", re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*\S+")),
    ("Possible API/Bearer token", re.compile(r"(?i)(bearer\s+[a-z0-9\-._~+/]+=*|api[_-]?key\s*[:=]\s*\S+)")),
    ("Private key block", re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]


def scan_for_secrets(text: str) -> list[str]:
    warnings: list[str] = []
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            warnings.append(label)
    return warnings


def extract_text_from_upload(filename: str, raw_bytes: bytes) -> str:
    lower = filename.lower()
    if lower.endswith((".md", ".txt")):
        return raw_bytes.decode("utf-8", errors="replace")
    if lower.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(raw_bytes))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages).strip()
    if lower.endswith(".docx"):
        doc = DocxDocument(io.BytesIO(raw_bytes))
        return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
    raise ValueError("Unsupported file type. Allowed: .md, .txt, .pdf, .docx")


async def rebuild_bm25_from_db(db: AsyncSession) -> None:
    """Rebuild the in-memory BM25 index from all approved KnowledgeDocuments."""
    result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.status == "approved"))
    docs = result.scalars().all()
    records: list[dict[str, Any]] = []
    for doc in docs:
        for chunk in chunk_markdown(doc.content_markdown):
            records.append(
                {
                    "chunk_id": f"{doc.id}:v{doc.version}:{chunk.chunk_index}",
                    "text": chunk.text,
                    "metadata": {
                        "doc_id": doc.id,
                        "title": doc.title,
                        "category": doc.category,
                        "os_scope": doc.os_scope,
                        "version": doc.version,
                        "heading": chunk.heading,
                        "chunk_index": chunk.chunk_index,
                        "approval_status": "approved",
                    },
                }
            )
    bm25_index.rebuild(records)


async def index_document_vectors(doc: KnowledgeDocument) -> dict[str, Any]:
    """Chunk, embed via Ollama and upsert one approved document into ChromaDB.

    Does not touch BM25; callers rebuild it once after indexing. Embedding failures are
    reported, not raised, so approval still succeeds and BM25 keeps the document searchable.
    """
    chunks = chunk_markdown(doc.content_markdown)
    chunk_dicts = [{"chunk_index": c.chunk_index, "heading": c.heading, "text": c.text} for c in chunks]

    chroma_indexed = False
    chroma_error: str | None = None
    try:
        embeddings = await embed_texts([c["text"] for c in chunk_dicts])
        vector_store.upsert_document_chunks(
            doc_id=doc.id,
            title=doc.title,
            category=doc.category,
            os_scope=doc.os_scope,
            version=doc.version,
            chunks=chunk_dicts,
            embeddings=embeddings,
        )
        chroma_indexed = True
        doc.indexed_at = datetime.now(timezone.utc)
    except Exception as exc:
        chroma_error = str(exc) or exc.__class__.__name__
        doc.indexed_at = None

    return {"chunks": len(chunk_dicts), "chroma_indexed": chroma_indexed, "chroma_error": chroma_error}


async def index_approved_document(db: AsyncSession, doc: KnowledgeDocument) -> dict[str, Any]:
    """Index one approved document into ChromaDB, then refresh BM25."""
    result = await index_document_vectors(doc)
    await db.flush()
    await rebuild_bm25_from_db(db)
    return result


async def remove_document_from_index(db: AsyncSession, doc_id: str) -> None:
    vector_store.delete_document(doc_id)
    await db.flush()
    await rebuild_bm25_from_db(db)


async def refresh_indexes(db: AsyncSession) -> dict[str, Any]:
    """Bring ChromaDB and BM25 in line with the database.

    - Indexes approved documents whose current version is missing from ChromaDB
      (e.g. Ollama was down when they were approved, or the Chroma folder was wiped).
    - Removes ChromaDB chunks for documents that are no longer approved.
    - Rebuilds BM25 from approved documents.

    Stops embedding after the first failure so a down Ollama does not stall startup.
    """
    result = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.status == "approved"))
    approved = result.scalars().all()
    approved_ids = {d.id for d in approved}

    removed = 0
    for stale_id in vector_store.indexed_doc_ids() - approved_ids:
        vector_store.delete_document(stale_id)
        removed += 1

    indexed = 0
    pending = [d for d in approved if not vector_store.has_document_version(d.id, d.version)]
    error: str | None = None
    for doc in pending:
        outcome = await index_document_vectors(doc)
        if not outcome["chroma_indexed"]:
            error = outcome["chroma_error"]
            break
        indexed += 1
    for doc in approved:
        if doc not in pending and doc.indexed_at is None:
            doc.indexed_at = datetime.now(timezone.utc)

    await db.commit()
    await rebuild_bm25_from_db(db)
    return {
        "approved_docs": len(approved),
        "newly_indexed": indexed,
        "still_missing": len(pending) - indexed,
        "stale_removed": removed,
        "error": error,
    }
