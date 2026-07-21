import json
import sqlite3
from pathlib import Path

import numpy as np
from pydantic import BaseModel

from csagent.retrieval.embedder import Embedder


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    title: str
    text: str
    score: float


class LocalVectorStore:
    """The POC Retriever. Production swap point: Bedrock Knowledge Bases."""

    def __init__(self, db_path: str, embedder: Embedder):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS chunks ("
            "chunk_id TEXT PRIMARY KEY, doc_id TEXT, title TEXT, text TEXT, embedding TEXT)"
        )
        self._embedder = embedder

    def add(self, chunks: list[dict]) -> None:
        vectors = self._embedder.embed([c["text"] for c in chunks])
        rows = [
            (c["chunk_id"], c["doc_id"], c["title"], c["text"], json.dumps(v))
            for c, v in zip(chunks, vectors)
        ]
        self._db.executemany("INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
        self._db.commit()

    def search(self, query: str, k: int = 4) -> list[RetrievedChunk]:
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
