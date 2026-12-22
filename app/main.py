import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db.init_db import add_missing_columns, retire_reviewer_role, seed_default_users
from app.db.postgres import AsyncSessionLocal, Base, engine
from app.db.seed_sops import seed_sample_sops
from app.routers import admin, auth, chat, knowledge, tickets, users
from app.services.ingestion import refresh_indexes

logger = logging.getLogger("winops")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.uses_insecure_secret_key:
        logger.warning(
            "SECRET_KEY is the insecure default. Set a long random SECRET_KEY in .env before "
            "exposing this server to anyone else."
        )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        added = await add_missing_columns(conn)
        if added:
            logger.info("Added database column(s): %s", ", ".join(added))

    async with AsyncSessionLocal() as db:
        if await seed_default_users(db):
            logger.warning(
                "Created demo accounts admin/admin123 and member/member123. "
                "Change or disable them before sharing this server."
            )
        if retired := await retire_reviewer_role(db):
            logger.info("Changed %d reviewer account(s) to member: the roles are now admin and member.", retired)
        changed = await seed_sample_sops(db)
        if changed:
            logger.info("Demo SOPs: %d document(s) added or archived.", changed)

        report = await refresh_indexes(db)
        logger.info(
            "Knowledge index: %d approved docs, %d newly vector-indexed, %d missing, %d stale removed.",
            report["approved_docs"],
            report["newly_indexed"],
            report["still_missing"],
            report["stale_removed"],
        )
        if report["error"]:
            logger.warning(
                "Vector indexing failed (%s). Documents stay keyword-searchable via BM25. Start Ollama, "
                "pull %s, then restart or call POST /api/admin/reindex.",
                report["error"],
                settings.OLLAMA_EMBED_MODEL,
            )

    yield


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix=settings.API_PREFIX)
app.include_router(chat.router, prefix=settings.API_PREFIX)
app.include_router(knowledge.router, prefix=settings.API_PREFIX)
app.include_router(tickets.router, prefix=settings.API_PREFIX)
app.include_router(users.router, prefix=settings.API_PREFIX)
app.include_router(admin.router, prefix=settings.API_PREFIX)
