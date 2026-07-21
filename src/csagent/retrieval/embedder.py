import json
from typing import Protocol

from csagent.config import Config, bedrock_client


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class TitanEmbedder:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._client = bedrock_client(self._cfg)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            resp = self._client.invoke_model(
                modelId=self._cfg.embed_model_id,
                body=json.dumps({"inputText": text}),
            )
            vectors.append(json.loads(resp["body"].read())["embedding"])
        return vectors
