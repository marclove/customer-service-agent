from dataclasses import dataclass
from typing import Any

from csagent.config import Config
from csagent.stores.dynamo import CaseStore, CustomerStore, OrderStore


@dataclass
class Deps:
    cfg: Config
    cases: CaseStore
    customers: CustomerStore
    orders: OrderStore
    retriever: Any  # .search(query, k) -> list[RetrievedChunk]

    @classmethod
    def default(cls) -> "Deps":
        from csagent.retrieval.embedder import TitanEmbedder
        from csagent.retrieval.store import LocalVectorStore

        cfg = Config()
        return cls(
            cfg=cfg,
            cases=CaseStore(cfg),
            customers=CustomerStore(cfg),
            orders=OrderStore(cfg),
            retriever=LocalVectorStore(cfg.vector_db_path, TitanEmbedder(cfg)),
        )
