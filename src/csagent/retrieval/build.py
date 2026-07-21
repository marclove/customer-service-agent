from pathlib import Path

from csagent.config import Config
from csagent.retrieval.chunker import chunk_markdown
from csagent.retrieval.embedder import Embedder, TitanEmbedder
from csagent.retrieval.store import LocalVectorStore


def build_index(corpus_dir: str, db_path: str, embedder: Embedder) -> int:
    store = LocalVectorStore(db_path, embedder)
    total = 0
    for doc in sorted(Path(corpus_dir).glob("*.md")):
        text = doc.read_text()
        title = text.splitlines()[0].lstrip("# ").strip()
        chunks = chunk_markdown(doc.stem, title, text)
        store.add(chunks)
        total += len(chunks)
    return total


if __name__ == "__main__":
    cfg = Config()
    n = build_index(cfg.corpus_dir, cfg.vector_db_path, TitanEmbedder(cfg))
    print(f"indexed {n} chunks into {cfg.vector_db_path}")
