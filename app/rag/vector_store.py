from pathlib import Path
from typing import Any
import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import settings


class ChromaVectorStore:
    """ChromaDB wrapper storing only approved knowledge chunks."""

    COLLECTION_NAME = "winops_approved_kb"

    def __init__(self) -> None:
        Path(settings.CHROMA_PERSIST_DIR).mkdir(parents=True, exist_ok=True)
        # Telemetry off: this app is meant to run fully locally (and Chroma's posthog client is
        # incompatible with current posthog releases, which floods the log with errors).
        self._client = chromadb.PersistentClient(
            path=settings.CHROMA_PERSIST_DIR,
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self._collection = self._client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )

    def delete_document(self, doc_id: str) -> None:
        self._collection.delete(where={"doc_id": doc_id})

    def upsert_document_chunks(
        self,
        doc_id: str,
        title: str,
        category: str,
        os_scope: str,
        version: int,
        chunks: list[dict[str, Any]],
        embeddings: list[list[float]],
    ) -> None:
        self.delete_document(doc_id)
        if not chunks:
            return

        ids = [f"{doc_id}:v{version}:{c['chunk_index']}" for c in chunks]
        documents = [c["text"] for c in chunks]
        metadatas = [
            {
                "doc_id": doc_id,
                "title": title,
                "category": category,
                "os_scope": os_scope,
                "version": version,
                "heading": c["heading"],
                "chunk_index": c["chunk_index"],
                "approval_status": "approved",
            }
            for c in chunks
        ]
        self._collection.upsert(ids=ids, documents=documents, embeddings=embeddings, metadatas=metadatas)

    def query_dense(
        self,
        query_embedding: list[float],
        top_k: int = 15,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        where_filter: dict[str, Any] = {"approval_status": "approved"}
        if category and category != "All":
            where_filter = {"$and": [{"approval_status": "approved"}, {"category": category}]}

        count = self._collection.count()
        if count == 0:
            return []

        results = self._collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, count),
            where=where_filter,
            include=["documents", "metadatas", "distances"],
        )

        hits: list[dict[str, Any]] = []
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]
        dists = results.get("distances", [[]])[0]
        ids = results.get("ids", [[]])[0]

        for cid, text, meta, dist in zip(ids, docs, metas, dists):
            similarity = max(0.0, 1.0 - float(dist))
            hits.append(
                {
                    "chunk_id": cid,
                    "text": text,
                    "metadata": meta,
                    "score": similarity,
                }
            )
        return hits

    def has_document_version(self, doc_id: str, version: int) -> bool:
        res = self._collection.get(
            where={"$and": [{"doc_id": doc_id}, {"version": version}]},
            limit=1,
            include=[],
        )
        return bool(res.get("ids"))

    def indexed_doc_ids(self) -> set[str]:
        res = self._collection.get(include=["metadatas"])
        return {m["doc_id"] for m in res.get("metadatas") or [] if m and "doc_id" in m}

    def count(self) -> int:
        return self._collection.count()


vector_store = ChromaVectorStore()
