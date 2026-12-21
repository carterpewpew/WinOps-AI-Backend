from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "WinOps AI Troubleshooting Assistant"
    API_PREFIX: str = "/api"

    DATABASE_URL: str = "sqlite+aiosqlite:///../data/winops_ai.db"

    SECRET_KEY: str = "dev-secret-key-change-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 720

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_CHAT_MODEL: str = "qwen2.5:7b-instruct"
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"
    OLLAMA_TEMPERATURE: float = 0.15
    OLLAMA_NUM_CTX: int = 8192

    CHROMA_PERSIST_DIR: str = "../data/chroma"
    DOCS_STORAGE_DIR: str = "../data/docs"

    RAG_TOP_K_DENSE: int = 15
    RAG_TOP_K_BM25: int = 15
    RAG_FINAL_TOP_K: int = 5
    RAG_MIN_SIMILARITY: float = 0.25

    SERVICENOW_ENABLED: bool = False
    SERVICENOW_INSTANCE_URL: str = ""
    SERVICENOW_USERNAME: str = ""
    SERVICENOW_PASSWORD: str = ""

    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


settings = Settings()
