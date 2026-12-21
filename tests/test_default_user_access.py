import asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.init_db import seed_default_users
from app.db.postgres import Base, get_db
from app.main import app


def test_endpoints_work_without_login_token(tmp_path):
    """Protected routes default to the active admin user when no Bearer token is sent."""
    db_file = tmp_path / "test_auth_bypass.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", future=True)
    session_local = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def init_test_db():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_local() as db:
            await seed_default_users(db)

    asyncio.run(init_test_db())

    async def override_get_db():
        async with session_local() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        me_resp = client.get("/api/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["username"] == "admin"
        assert me_resp.json()["role"] == "admin"

        conv_resp = client.get("/api/chat/conversations")
        assert conv_resp.status_code == 200
        assert conv_resp.json() == []

        audit_resp = client.get("/api/audit")
        assert audit_resp.status_code == 200
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())
