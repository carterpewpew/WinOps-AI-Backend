# WinOps AI — Backend

FastAPI backend powering **WinOps AI**, a locally hosted assistant for Windows Server operations engineers. Engineers work from their ticket queue: opening a ticket sends everything in it (record, work notes, the machine's profile and attached logs) plus the matching knowledge base articles (SOPs and resolved cases) to a local LLM, which returns an assessment for that machine with citations to exact log lines.

## Stack

- **API & Auth:** FastAPI, Uvicorn, Pydantic v2, JWT bearer tokens (PyJWT), bcrypt. Every endpoint except `/api/health` and `/api/auth/login` requires a token.
- **Database:** SQLAlchemy (async) with SQLite (`aiosqlite`, default) or PostgreSQL (`asyncpg`). Tables are created on startup.
- **Hybrid RAG:** ChromaDB (dense cosine vector search) + `rank-bm25` (lexical search) merged with Reciprocal Rank Fusion (RRF)
- **LLM & Embeddings:** Local Ollama (`qwen2.5:7b-instruct` + `nomic-embed-text`) with SSE token streaming. If embeddings are unavailable, retrieval falls back to BM25.
- **Document Ingestion:** `.md`, `.txt`, `.pdf` (`pypdf`), and `.docx` (`python-docx`) with secret/PII regex scanning. Admins' submissions go straight into the knowledge base; members' submissions wait for an admin to approve them
- **Tickets:** a pluggable ticket source (`app/tickets/`). Today: a CSV export of the ticket list plus demo enrichment. ServiceNow is reserved for later (`TICKET_SOURCE=servicenow`) and not connected.

## Setup

```bash
python3 -m venv .venv            # Python 3.11–3.13
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# then set SECRET_KEY in .env:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Ollama Models

```bash
ollama pull nomic-embed-text       # embeddings (required for vector search)
ollama pull qwen2.5:7b-instruct    # small, fast chat model
```

Set `OLLAMA_CHAT_MODEL` in `.env` to the model to use. Ticket assessments need real reasoning over logs: a 7B model finds the obvious signal but misses trends and mislabels commands, while a ~27B model (for example `qwen3.8:27b-mlx` with `OLLAMA_THINK=false`) gets the causes right in about a minute on a 36 GB Mac. `OLLAMA_NUM_CTX` (default 12288) must be large enough for a whole ticket; Ollama's own default silently truncates.

## Run

```bash
uvicorn app.main:app --reload --port 8000
```

Data (SQLite DB, ChromaDB, uploaded files) is stored in `./data/`, whatever directory you start from.

On first start the server creates two demo accounts and the demo knowledge base of SOPs (standard operating procedures, `app/db/demo_sops.py`):

| Username | Password | Display name | Role |
|---|---|---|---|
| `admin` | `admin123` | Alex Morgan | admin: everything: users, ticket source, approving knowledge (their own is added at once), re-index and audit log |
| `member` | `member123` | Sam Patel | member: work tickets, chat, submit knowledge for approval |

The display name is what the queue's **Assigned to me** filter matches against the ticket's *Assigned to* column (username and email also match).

There are two roles, admin and member; accounts from older versions with the reviewer role become members at startup. Change these passwords before anyone else can reach the server. Admins create further users from **Settings → Users** in the UI (`GET`/`POST /api/admin/users`); set each user's full name exactly as it appears in the tickets' *Assigned to* column so **Assigned to me** works.

Every startup embeds any approved document missing from ChromaDB (for example, because Ollama was down when it was approved). Admins can trigger the same thing with `POST /api/admin/reindex` or the **Re-index** button in the UI.

API docs: http://127.0.0.1:8000/docs

## Ticket source

With `TICKET_SOURCE=csv` (the default), tickets are read from `TICKET_DATA_DIR` (default `data/tickets/`, which git ignores because exports contain real names and host names):

```
data/tickets/
  tickets.csv                    ticket-list export (required): Number, Short Description, Priority, State, Created, ...
  machines/*.json                {"<host>": {"os", "role", "disks", "recent_changes", ...}}   stands in for the CMDB record
  enrichment/*.json              {"<number>": {"description", "work_notes": [...], "ci": "<host>"}}
  attachments/<NUMBER>/*.log     log files attached to the ticket (.log .txt .json .csv)
```

Only `tickets.csv` is required. Column names from ServiceNow list exports (`Short Description`) and table exports (`short_description`) are both recognised. The host is taken from a configuration-item column, the enrichment `ci`, or parsed from the short description. Admins can upload a new export from **Ticket source** in the sidebar; the previous file is kept as `tickets.previous.csv`.

The demo set in `data/tickets/` is **fictional** (Contoso, `contoso.local`): 10 Windows Server tickets (memory checks, low disk, SCOM heartbeats, a DHCP scope and an RDS temporary profile), each with one clear cause in its logs. Five are assigned to Alex Morgan (`admin`), some to colleagues and two are unassigned. Do not put real exports in the demo set.

Pasted tickets (**New chat** in the UI) go through `POST /api/chat/stream` without a ticket: the model answers from the knowledge base and states its assumptions.

Main endpoints: `GET /api/tickets`, `GET /api/tickets/recent`, `GET /api/tickets/{number}`, `GET /api/tickets/{number}/attachments/{name}`, `POST /api/tickets/{number}/analyze` (SSE), and follow-ups through `POST /api/chat/stream` with the ticket's `conversation_id`.

## Tests

```bash
PYTHONPATH=. pytest -v
```

Tests use a temporary database and vector store, and never call Ollama.
