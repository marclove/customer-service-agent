"""Local vector store for the KB (F3 Grounding): a SQLite-backed,
brute-force cosine-similarity index that the agent's retrieval tool queries
to ground drafted claims in cited passages. POC stand-in for Bedrock
Knowledge Bases."""

import json
import sqlite3
from pathlib import Path

import numpy as np
from pydantic import BaseModel

from csagent.retrieval.embedder import Embedder


class RetrievedChunk(BaseModel):
    """One KB passage returned by a search, with its cosine similarity
    ``score`` against the query; this is what becomes a "kb"-type Citation
    once the agent cites it in a draft."""

    chunk_id: str
    doc_id: str
    title: str
    text: str
    score: float


class LocalVectorStore:
    """The POC Retriever. Production swap point: Bedrock Knowledge Bases."""

    def __init__(self, db_path: str, embedder: Embedder):
        """Open (or create) the SQLite file at ``db_path`` and ensure the
        ``chunks`` table exists; embeddings are stored as JSON-encoded text
        since sqlite3 has no native vector/array column type."""
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS chunks ("
            "chunk_id TEXT PRIMARY KEY, doc_id TEXT, title TEXT, text TEXT, embedding TEXT)"
        )
        self._embedder = embedder

    def add(self, chunks: list[dict]) -> None:
        """Embed and upsert a batch of chunk dicts (as produced by
        ``chunk_markdown``); ``INSERT OR REPLACE`` on ``chunk_id`` makes
        re-indexing a doc idempotent rather than appending duplicates."""
        vectors = self._embedder.embed([c["text"] for c in chunks])
        rows = [
            (c["chunk_id"], c["doc_id"], c["title"], c["text"], json.dumps(v))
            for c, v in zip(chunks, vectors)
        ]
        self._db.executemany("INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
        self._db.commit()

    def search(self, query: str, k: int = 4) -> list[RetrievedChunk]:
        """Embed ``query`` and rank every stored chunk by cosine similarity,
        returning the top ``k``. Brute-force: scans and scores the whole
        table in Python/numpy on every call, which is fine at POC corpus size
        (~20 docs) but would need a real ANN index to scale. Guards against a
        zero-norm vector (denom == 0) by scoring it 0.0 rather than dividing
        by zero."""
        qv = np.array(self._embedder.embed([query])[0])
        qn = np.linalg.norm(qv)
        results = []
        for chunk_id, doc_id, title, text, emb in self._db.execute("SELECT * FROM chunks"):
            v = np.array(json.loads(emb))
            denom = qn * np.linalg.norm(v)
            score = float(np.dot(qv, v) / denom) if denom else 0.0
            results.append(RetrievedChunk(chunk_id=chunk_id, doc_id=doc_id, title=title, text=text, score=score))
        results.sort(key=lambda r: r.score, reverse=True)
        return results[:k]
