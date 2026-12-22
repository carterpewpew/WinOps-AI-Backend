from typing import Any
from app.config import settings
from app.rag.bm25_index import bm25_index
from app.rag.embeddings import embed_query
from app.rag.vector_store import vector_store


def reciprocal_rank_fusion(
    dense_hits: list[dict[str, Any]],
    bm25_hits: list[dict[str, Any]],
    k: int = 60,
) -> list[dict[str, Any]]:
    """Combine dense vector results and BM25 keyword results using RRF."""
    fused_scores: dict[str, float] = {}
    items_by_id: dict[str, dict[str, Any]] = {}

    for rank, hit in enumerate(dense_hits):
        cid = hit["chunk_id"]
        items_by_id[cid] = hit
        fused_scores[cid] = fused_scores.get(cid, 0.0) + 1.0 / (k + rank + 1)

    for rank, hit in enumerate(bm25_hits):
        cid = hit["chunk_id"]
        if cid not in items_by_id:
            items_by_id[cid] = hit
        fused_scores[cid] = fused_scores.get(cid, 0.0) + 1.0 / (k + rank + 1)

    ordered = sorted(fused_scores.items(), key=lambda x: x[1], reverse=True)
    results: list[dict[str, Any]] = []
    for cid, rrf_score in ordered:
        item = dict(items_by_id[cid])
        item["rrf_score"] = round(rrf_score, 5)
        results.append(item)
    return results


async def retrieve_relevant_chunks(
    query: str,
    category: str | None = None,
    top_k: int | None = None,
) -> list[dict[str, Any]]:
    """Run hybrid Dense (ChromaDB) + BM25 retrieval over approved knowledge."""
    final_k = top_k or settings.RAG_FINAL_TOP_K

    dense_hits: list[dict[str, Any]] = []
    try:
        q_vec = await embed_query(query)
        dense_hits = vector_store.query_dense(
            query_embedding=q_vec,
            top_k=settings.RAG_TOP_K_DENSE,
            category=category,
        )
        dense_hits = [h for h in dense_hits if h["score"] >= settings.RAG_MIN_SIMILARITY]
    except Exception:
        # Allow BM25 fallback if Ollama embedding service is temporarily unreachable
        dense_hits = []

    bm25_hits = bm25_index.query(
        query_text=query,
        top_k=settings.RAG_TOP_K_BM25,
        category=category,
    )

    if not dense_hits and not bm25_hits:
        return []

    fused = reciprocal_rank_fusion(dense_hits, bm25_hits)
    return fused[:final_k]
