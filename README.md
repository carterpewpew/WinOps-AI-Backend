# WinOps AI — Backend

FastAPI backend powering **WinOps AI**, a locally hosted, RAG-grounded Windows infrastructure troubleshooting assistant.

## Stack

- **API & Auth:** FastAPI, Uvicorn, Pydantic v2, PyJWT, bcrypt
- **Database:** SQLAlchemy (Async) with SQLite (`aiosqlite`) or PostgreSQL (`asyncpg`), Alembic
- **Hybrid RAG:** ChromaDB (dense cosine vector search) + `rank-bm25` (`BM25Okapi` lexical search) merged with Reciprocal Rank Fusion (RRF)
- **LLM & Embeddings:** Local Ollama (`qwen2.5:7b-instruct` + `nomic-embed-text`) with SSE token streaming and BM25 fallback
- **Document Ingestion:** `.md`, `.txt`, `.pdf` (`pypdf`), and `.docx` (`python-docx`) with secret/PII regex scanning and reviewer approval gating

## Setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

## Ollama Models

```bash
ollama pull qwen2.5:7b-instruct
ollama pull nomic-embed-text
```

## Tests

```bash
PYTHONPATH=. pytest -v
```
