import re
from typing import Any
from rank_bm25 import BM25Okapi


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z0-9_.\-:]+", text.lower())


class BM25ChunkIndex:
    """In-memory BM25 index for exact Windows error codes, Event IDs, and command flags."""

    def __init__(self) -> None:
        self._records: list[dict[str, Any]] = []
        self._bm25: BM25Okapi | None = None

    def rebuild(self, records: list[dict[str, Any]]) -> None:
        self._records = records
        if not records:
            self._bm25 = None
            return
        corpus = [_tokenize(r["text"]) for r in records]
        self._bm25 = BM25Okapi(corpus)

    def query(self, query_text: str, top_k: int = 15, category: str | None = None) -> list[dict[str, Any]]:
        if not self._bm25 or not self._records:
            return []

        tokens = _tokenize(query_text)
        if not tokens:
            return []

        scores = self._bm25.get_scores(tokens)
        token_set = set(tokens)
        scored: list[tuple[dict[str, Any], float]] = []
        for rec, score in zip(self._records, scores):
            effective_score = float(score)
            # For very small corpora (e.g. 2-3 SOPs), BM25 IDF can be <= 0 even on exact matches
            if effective_score <= 0:
                overlap = len(token_set & set(_tokenize(rec["text"])))
                if overlap > 0:
                    effective_score = overlap * 0.01
            if effective_score > 0:
                scored.append((rec, effective_score))

        ranked = sorted(scored, key=lambda item: item[1], reverse=True)

        hits: list[dict[str, Any]] = []
        for rec, score in ranked:
            if category and category != "All" and rec["metadata"].get("category") != category:
                continue
            hits.append(
                {
                    "chunk_id": rec["chunk_id"],
                    "text": rec["text"],
                    "metadata": rec["metadata"],
                    "score": float(score),
                }
            )
            if len(hits) >= top_k:
                break
        return hits


bm25_index = BM25ChunkIndex()
