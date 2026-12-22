import asyncio
import os
import tempfile

# Point all storage at a throwaway folder before the app (and its settings) are imported.
_TMP = tempfile.mkdtemp(prefix="winops-tests-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP}/global.db"
os.environ["CHROMA_PERSIST_DIR"] = f"{_TMP}/chroma"
os.environ["DOCS_STORAGE_DIR"] = f"{_TMP}/docs"
os.environ["TICKET_DATA_DIR"] = f"{_TMP}/tickets"
os.environ["TICKET_SOURCE"] = "csv"
os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:9"  # nothing listens here: Ollama calls fail fast

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.db.init_db import seed_default_users  # noqa: E402
from app.db.postgres import Base, get_db, get_session_factory  # noqa: E402
from app.main import app  # noqa: E402

EMBED_DIM = 8


def fake_embeddings(texts: list[str]) -> list[list[float]]:
    vectors = []
    for text in texts:
        vec = [0.0] * EMBED_DIM
        for i, ch in enumerate(text.lower()):
            vec[i % EMBED_DIM] += ord(ch) % 7
        vectors.append([v + 1.0 for v in vec])
    return vectors


@pytest.fixture
def session_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            await seed_default_users(db)

    asyncio.run(init())
    yield factory
    asyncio.run(engine.dispose())


@pytest.fixture
def working_embeddings(monkeypatch):
    async def _embed(texts):
        return fake_embeddings(texts)

    monkeypatch.setattr("app.services.ingestion.embed_texts", _embed)


@pytest.fixture
def client(session_factory):
    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    try:
        # No `with`: the lifespan (seeding, startup indexing) is not run in tests.
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def login(client: TestClient, username: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": f"{username}123"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def login_new_member(client: TestClient, username: str = "colleague") -> dict[str, str]:
    """Create another member (through the admin API) and sign in as them."""
    admin = login(client, "admin")
    resp = client.post(
        "/api/admin/users", json={"username": username, "password": "colleague-pass", "role": "member"}, headers=admin
    )
    assert resp.status_code == 201, resp.text
    signed_in = client.post("/api/auth/login", json={"username": username, "password": "colleague-pass"})
    return {"Authorization": f"Bearer {signed_in.json()['access_token']}"}
