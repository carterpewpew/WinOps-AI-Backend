from pathlib import Path
from typing import Any
import chromadb

from app.config import settings


class ChromaVectorStore:
    """ChromaDB wrapper storing only approved knowledge chunks."""

    COLLECTION_NAME = "winops_approved_kb"

    def __init__(self) -> None:
        Path(settings.CHROMA_PERSIST_DIR).mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=settings.CHROMA_PERSIST_DIR)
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

    def count(self) -> int:
        return self._collection.count()


vector_store = ChromaVectorStore()
