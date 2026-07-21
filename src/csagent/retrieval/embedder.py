"""Embedding backend for KB indexing and query-time retrieval (F3 Grounding):
the ``Embedder`` interface and its Bedrock Titan implementation."""

import json
from typing import Protocol

from csagent.config import Config, bedrock_client


class Embedder(Protocol):
    """Structural interface for text-to-vector embedding, so the vector store
    and index builder don't depend on a concrete provider (swap point for a
    non-Bedrock embedding backend in a future deployment)."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class TitanEmbedder:
    """Embedder backed by Bedrock's Titan embedding model (the only embedding
    path in this codebase; see ``Config`` for why chat and embed models use
    separate clients)."""

    def __init__(self, cfg: Config | None = None):
        """Build the Bedrock client eagerly from ``cfg`` (or a default ``Config()``)."""
        self._cfg = cfg or Config()
        self._client = bedrock_client(self._cfg)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed each text with one ``invoke_model`` call per item (Titan's
        embedding API takes a single input, not a batch) and return the
        vectors in the same order as ``texts``."""
        vectors = []
        for text in texts:
            resp = self._client.invoke_model(
                modelId=self._cfg.embed_model_id,
                body=json.dumps({"inputText": text}),
            )
            vectors.append(json.loads(resp["body"].read())["embedding"])
        return vectors
