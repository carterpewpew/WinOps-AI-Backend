import asyncio

from sqlalchemy import select

from app.config import settings
from app.db.models import KnowledgeDocument, User
from app.rag.vector_store import vector_store
from app.services.ingestion import refresh_indexes
from tests.conftest import login, login_new_member

SOP = "## Symptoms\nDNS lookups fail with error 9002.\n\n## Fix\nRun `Get-DnsServerZone` (Read-Only)."


def _submit(client, headers, **overrides):
    payload = {
        "title": "DNS 9002 resolution",
        "category": "DNS",
        "os_scope": "Windows Server 2022",
        "source_type": "resolved_case",
        "content_markdown": SOP,
    }
    payload.update(overrides)
    return client.post("/api/knowledge", json=payload, headers=headers)


def test_categories_include_general(client):
    resp = client.get("/api/knowledge/categories", headers=login(client, "member"))
    assert resp.status_code == 200
    assert "General" in resp.json()
    assert resp.json() == settings.KNOWLEDGE_CATEGORIES


def test_submission_validation(client):
    headers = login(client, "member")
    assert _submit(client, headers, category="Nonsense").status_code == 400
    assert _submit(client, headers, title="   ").status_code == 400
    assert _submit(client, headers, content_markdown="").status_code == 400


def test_secret_scan_flags_passwords(client):
    resp = _submit(client, login(client, "member"), content_markdown="password = hunter2")
    assert resp.status_code == 201
    assert "Possible password assignment" in resp.json()["pii_warnings"]


def test_review_flow_with_roles_notifications_and_indexing(client, working_embeddings):
    member = login(client, "member")
    reviewer = login(client, "admin")

    doc_id = _submit(client, member).json()["id"]

    # Admins hear about the submission
    reviewer_notes = client.get("/api/notifications", headers=reviewer).json()
    assert any("awaiting review" in n["title"] for n in reviewer_notes)

    # Members cannot review
    forbidden = client.post(f"/api/knowledge/{doc_id}/review", json={"decision": "approve"}, headers=member)
    assert forbidden.status_code == 403

    approved = client.post(
        f"/api/knowledge/{doc_id}/review",
        json={"decision": "approve", "review_notes": "Looks good"},
        headers=reviewer,
    )
    assert approved.status_code == 200
    body = approved.json()
    assert body["status"] == "approved"
    assert body["index"]["chroma_indexed"] is True
    assert vector_store.has_document_version(doc_id, 1)

    # The submitter is told, and can mark it read
    member_notes = client.get("/api/notifications", headers=member).json()
    assert member_notes[0]["title"] == "Knowledge approved"
    assert "Looks good" in member_notes[0]["body"]
    assert client.post("/api/notifications/read-all", headers=member).json()["updated"] >= 1
    assert all(n["is_read"] for n in client.get("/api/notifications", headers=member).json())

    # Archiving removes it from the vector index
    archived = client.post(f"/api/knowledge/{doc_id}/review", json={"decision": "archive"}, headers=reviewer)
    assert archived.json()["status"] == "archived"
    assert not vector_store.has_document_version(doc_id, 1)


def test_upload_names_files_by_document_and_limits_size(client, monkeypatch):
    headers = login(client, "member")
    files = {"file": ("runbook.md", SOP.encode(), "text/markdown")}
    data = {"title": "Runbook", "category": "DNS", "os_scope": "Windows Server 2022"}

    first = client.post("/api/knowledge/upload", data=data, files=files, headers=headers)
    second = client.post("/api/knowledge/upload", data=data, files=files, headers=headers)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] != second.json()["id"]

    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 10)
    too_big = client.post("/api/knowledge/upload", data=data, files=files, headers=headers)
    assert too_big.status_code == 413

    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 10_000)
    bad_type = client.post(
        "/api/knowledge/upload", data=data, files={"file": ("x.exe", b"MZ", "application/octet-stream")}, headers=headers
    )
    assert bad_type.status_code == 400


def test_refresh_indexes_repairs_documents_missed_while_ollama_was_down(client, session_factory, monkeypatch):
    reviewer = login(client, "admin")
    doc_id = _submit(client, login(client, "member")).json()["id"]

    # Ollama unreachable (conftest points it at a closed port): approval still works, BM25 only
    resp = client.post(f"/api/knowledge/{doc_id}/review", json={"decision": "approve"}, headers=reviewer)
    assert resp.json()["index"]["chroma_indexed"] is False
    assert client.get("/api/health").json()["vector_db"]["unindexed_docs"] >= 1

    async def _embed(texts):
        from tests.conftest import fake_embeddings

        return fake_embeddings(texts)

    monkeypatch.setattr("app.services.ingestion.embed_texts", _embed)

    async def run():
        async with session_factory() as db:
            report = await refresh_indexes(db)
            doc = (await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))).scalar_one()
            return report, doc.indexed_at

    report, indexed_at = asyncio.run(run())
    assert report["newly_indexed"] >= 1
    assert report["error"] is None
    assert indexed_at is not None
    assert vector_store.has_document_version(doc_id, 1)


def test_reindex_endpoint_is_admin_only(client, working_embeddings):
    assert client.post("/api/admin/reindex", headers=login(client, "member")).status_code == 403
    resp = client.post("/api/admin/reindex", headers=login(client, "admin"))
    assert resp.status_code == 200
    assert resp.json()["error"] is None


def test_members_see_their_own_pending_submissions_only(client, session_factory):
    member = login(client, "member")
    _submit(client, member, title="Mine")
    _submit(client, login_new_member(client), title="Someone else's")

    titles = {d["title"] for d in client.get("/api/knowledge", headers=member).json()}
    assert "Mine" in titles
    assert "Someone else's" not in titles

    async def member_id():
        async with session_factory() as db:
            return (await db.execute(select(User.id).where(User.username == "member"))).scalar_one()

    mine = [d for d in client.get("/api/knowledge", headers=member).json() if d["title"] == "Mine"]
    assert mine[0]["submitted_by"] == asyncio.run(member_id())


def test_admin_submissions_go_straight_into_the_knowledge_base(client, working_embeddings):
    admin = login(client, "admin")

    body = _submit(client, admin).json()
    assert body["status"] == "approved"
    assert body["index"]["chroma_indexed"] is True
    assert vector_store.has_document_version(body["id"], 1)
    assert not client.get("/api/notifications", headers=admin).json()  # nothing waits for review

    # A member's submission waits for an admin
    assert _submit(client, login(client, "member"), title="Member case").json()["status"] == "pending_review"
    assert any("awaiting review" in n["title"] for n in client.get("/api/notifications", headers=admin).json())


def test_old_reviewer_accounts_become_members(client, session_factory):
    from app.db.init_db import retire_reviewer_role

    async def run():
        async with session_factory() as db:
            db.add(User(username="old-reviewer", email="old@winops.local", password_hash="x", role="reviewer"))
            await db.commit()
            changed = await retire_reviewer_role(db)
            role = (await db.execute(select(User.role).where(User.username == "old-reviewer"))).scalar_one()
            return changed, role

    assert asyncio.run(run()) == (1, "member")
