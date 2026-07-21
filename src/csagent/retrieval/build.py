"""KB indexing entrypoint (F3 Grounding): reads the authored markdown corpus,
chunks and embeds it, and writes it into the local vector store. Run as a
script (``python -m csagent.retrieval.build``) to (re)build the KB used by
the agent's retrieval tool."""

from pathlib import Path

from csagent.config import Config
from csagent.retrieval.chunker import chunk_markdown
from csagent.retrieval.embedder import Embedder, TitanEmbedder
from csagent.retrieval.store import LocalVectorStore


def build_index(corpus_dir: str, db_path: str, embedder: Embedder) -> int:
    """Chunk and embed every ``*.md`` doc in ``corpus_dir`` into the vector
    store at ``db_path``, using the doc's first line (with any leading ``#``
    stripped) as its title; returns the total chunk count indexed. Re-running
    is idempotent per chunk id since ``LocalVectorStore.add`` upserts rows."""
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
