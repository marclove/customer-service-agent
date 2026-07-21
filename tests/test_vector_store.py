import numpy as np

from csagent.retrieval.store import LocalVectorStore


class FakeEmbedder:
    """Deterministic letter-frequency embedding: identical text → identical
    vector, so exact/near-duplicate queries rank their chunk first."""

    def embed(self, texts):
        out = []
        for t in texts:
            v = np.zeros(26)
            for ch in t.lower():
                if "a" <= ch <= "z":
                    v[ord(ch) - 97] += 1
            n = np.linalg.norm(v)
            out.append((v / n if n else v).tolist())
        return out


CHUNKS = [
    {"chunk_id": "ship#0", "doc_id": "ship", "title": "Shipping", "text": "Standard shipping arrives in five to eight business days."},
    {"chunk_id": "care#0", "doc_id": "care", "title": "Care", "text": "Wool rugs: vacuum weekly, blot spills immediately."},
]


def test_search_returns_best_match_first(tmp_path):
    store = LocalVectorStore(str(tmp_path / "kb.sqlite3"), FakeEmbedder())
    store.add(CHUNKS)
    results = store.search("standard shipping arrives in business days", k=2)
    assert results[0].chunk_id == "ship#0"
    assert results[0].score >= results[1].score


def test_add_is_idempotent_per_chunk_id(tmp_path):
    store = LocalVectorStore(str(tmp_path / "kb.sqlite3"), FakeEmbedder())
    store.add(CHUNKS)
    store.add(CHUNKS)
    assert len(store.search("shipping", k=10)) == 2
