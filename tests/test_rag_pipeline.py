from app.rag.bm25_index import BM25ChunkIndex
from app.rag.chunker import chunk_markdown
from app.rag.retriever import reciprocal_rank_fusion


def test_chunk_markdown_preserves_headings():
    md = "# RDP Troubleshooting\nCheck port 3389.\n\n## Firewall\nRun Get-NetFirewallRule."
    chunks = chunk_markdown(md, max_chars=200, overlap_chars=20)
    assert len(chunks) == 2
    assert chunks[0].heading == "RDP Troubleshooting"
    assert chunks[1].heading == "Firewall"


def test_bm25_matches_exact_error_code():
    idx = BM25ChunkIndex()
    idx.rebuild(
        [
            {
                "chunk_id": "c1",
                "text": "RDP error 0x204 indicates TCP 3389 or TermService failure.",
                "metadata": {"category": "RDP"},
            },
            {
                "chunk_id": "c2",
                "text": "IIS HTTP 503 indicates stopped App Pool.",
                "metadata": {"category": "IIS"},
            },
        ]
    )
    hits = idx.query("getting error 0x204 on remote desktop", top_k=5)
    assert hits[0]["chunk_id"] == "c1"


def test_rrf_combines_dense_and_bm25():
    dense = [{"chunk_id": "a", "text": "A", "metadata": {}}, {"chunk_id": "b", "text": "B", "metadata": {}}]
    bm25 = [{"chunk_id": "b", "text": "B", "metadata": {}}, {"chunk_id": "c", "text": "C", "metadata": {}}]
    fused = reciprocal_rank_fusion(dense, bm25)
    assert fused[0]["chunk_id"] == "b"


def test_dense_hits_below_min_similarity_are_dropped(monkeypatch):
    import asyncio

    from app.config import settings
    from app.rag import retriever

    async def fake_embed_query(q):
        return [0.0]

    def fake_dense(query_embedding, top_k, category):
        return [
            {"chunk_id": "strong", "text": "A", "metadata": {}, "score": 0.9},
            {"chunk_id": "weak", "text": "B", "metadata": {}, "score": 0.05},
        ]

    monkeypatch.setattr(retriever, "embed_query", fake_embed_query)
    monkeypatch.setattr(retriever.vector_store, "query_dense", fake_dense)
    monkeypatch.setattr(retriever.bm25_index, "query", lambda **kwargs: [])
    monkeypatch.setattr(settings, "RAG_MIN_SIMILARITY", 0.25)

    hits = asyncio.run(retriever.retrieve_relevant_chunks("anything"))
    assert [h["chunk_id"] for h in hits] == ["strong"]
