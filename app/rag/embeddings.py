import httpx
from app.config import settings


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Generate embeddings via local Ollama /api/embed endpoint."""
    if not texts:
        return []
    async with httpx.AsyncClient(base_url=settings.OLLAMA_BASE_URL, timeout=120.0) as client:
        resp = await client.post(
            "/api/embed",
            json={"model": settings.OLLAMA_EMBED_MODEL, "input": texts},
        )
        resp.raise_for_status()
        data = resp.json()
        return data["embeddings"]


async def embed_query(query: str) -> list[float]:
    vectors = await embed_texts([query])
    return vectors[0]
