from collections.abc import AsyncIterator
import json
import httpx

from app.config import settings


async def check_ollama_health() -> dict:
    """Check if Ollama is reachable and whether configured models are available."""
    try:
        async with httpx.AsyncClient(base_url=settings.OLLAMA_BASE_URL, timeout=5.0) as client:
            resp = await client.get("/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            return {
                "reachable": True,
                "chat_model": settings.OLLAMA_CHAT_MODEL,
                "embed_model": settings.OLLAMA_EMBED_MODEL,
                "available_models": models,
            }
    except Exception as exc:
        return {
            "reachable": False,
            "chat_model": settings.OLLAMA_CHAT_MODEL,
            "embed_model": settings.OLLAMA_EMBED_MODEL,
            "error": str(exc),
        }


async def stream_chat_completion(messages: list[dict[str, str]]) -> AsyncIterator[str]:
    """Stream assistant tokens from Ollama /api/chat."""
    payload = {
        "model": settings.OLLAMA_CHAT_MODEL,
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": settings.OLLAMA_TEMPERATURE,
            "num_ctx": settings.OLLAMA_NUM_CTX,
        },
    }
    if settings.OLLAMA_THINK is not None:
        payload["think"] = settings.OLLAMA_THINK
    # Large local models can take a while to load and to read a long ticket before the first token.
    async with httpx.AsyncClient(base_url=settings.OLLAMA_BASE_URL, timeout=httpx.Timeout(600.0, connect=10.0)) as client:
        async with client.stream("POST", "/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line:
                    continue
                data = json.loads(line)
                token = data.get("message", {}).get("content", "")
                if token:
                    yield token
                if data.get("done"):
                    break
