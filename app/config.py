from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Backend repository root (the folder containing `app/`). Relative paths in settings
# resolve against this, so the app behaves the same whatever directory uvicorn starts in.
BASE_DIR = Path(__file__).resolve().parent.parent

INSECURE_DEFAULT_SECRET_KEY = "dev-secret-key-change-in-production"

DEFAULT_KNOWLEDGE_CATEGORIES = [
    "General",
    "RDP",
    "Performance",
    "IIS",
    "DNS",
    "Active Directory",
    "Services",
    "Disk",
    "Monitoring",
    "Clustering",
    "Networking",
]


def _resolve(path_str: str) -> str:
    path = Path(path_str).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return str(path.resolve())


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and `<backend>/.env`."""

    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "WinOps AI Troubleshooting Assistant"
    API_PREFIX: str = "/api"

    # Relative SQLite paths resolve against the backend root.
    DATABASE_URL: str = "sqlite+aiosqlite:///data/winops_ai.db"

    SECRET_KEY: str = INSECURE_DEFAULT_SECRET_KEY
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 720

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_CHAT_MODEL: str = "qwen2.5:7b-instruct"
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"
    OLLAMA_TEMPERATURE: float = 0.15
    # Ticket analysis sends the ticket, machine details, logs and SOPs in one prompt.
    # Ollama's own default window is small and silently truncates, so set it explicitly.
    OLLAMA_NUM_CTX: int = 12288
    # For "thinking" models (qwen3, deepseek-r1...): false skips the hidden reasoning pass, which is
    # several times faster. Leave unset for models without a thinking mode.
    OLLAMA_THINK: bool | None = None

    CHROMA_PERSIST_DIR: str = "data/chroma"
    DOCS_STORAGE_DIR: str = "data/docs"
    MAX_UPLOAD_BYTES: int = 10 * 1024 * 1024

    KNOWLEDGE_CATEGORIES: list[str] = DEFAULT_KNOWLEDGE_CATEGORIES

    RAG_TOP_K_DENSE: int = 15
    RAG_TOP_K_BM25: int = 15
    RAG_FINAL_TOP_K: int = 5
    # Dense (vector) hits below this cosine similarity are discarded before fusion.
    RAG_MIN_SIMILARITY: float = 0.25

    # Where tickets come from: "csv" (an exported ticket list plus optional demo
    # enrichment in TICKET_DATA_DIR) or "servicenow" (not connected yet).
    TICKET_SOURCE: str = "csv"
    TICKET_DATA_DIR: str = "data/tickets"
    TICKET_CSV_FILENAME: str = "tickets.csv"
    # Upper bound on log/attachment text sent to the LLM per request (characters).
    TICKET_EVIDENCE_CHAR_BUDGET: int = 14000

    SERVICENOW_ENABLED: bool = False
    SERVICENOW_INSTANCE_URL: str = ""
    SERVICENOW_USERNAME: str = ""
    SERVICENOW_PASSWORD: str = ""
    # Encoded query used to pull "my" tickets once ServiceNow is connected.
    SERVICENOW_TICKET_QUERY: str = "assigned_to=javascript:gs.getUserID()^active=true"

    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        self.CHROMA_PERSIST_DIR = _resolve(self.CHROMA_PERSIST_DIR)
        self.DOCS_STORAGE_DIR = _resolve(self.DOCS_STORAGE_DIR)
        self.TICKET_DATA_DIR = _resolve(self.TICKET_DATA_DIR)

        if self.DATABASE_URL.startswith("sqlite"):
            prefix, sep, db_path = self.DATABASE_URL.partition(":///")
            if sep and db_path and db_path != ":memory:" and not db_path.startswith("/"):
                self.DATABASE_URL = f"{prefix}:///{_resolve(db_path)}"
        return self

    @property
    def sqlite_path(self) -> Path | None:
        if not self.DATABASE_URL.startswith("sqlite"):
            return None
        _, sep, db_path = self.DATABASE_URL.partition(":///")
        if not sep or not db_path or db_path == ":memory:":
            return None
        return Path(db_path)

    @property
    def uses_insecure_secret_key(self) -> bool:
        return self.SECRET_KEY == INSECURE_DEFAULT_SECRET_KEY or self.SECRET_KEY.startswith("change-this")


settings = Settings()
