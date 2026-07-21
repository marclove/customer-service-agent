from dataclasses import dataclass
from typing import Any

from csagent.config import Config
from csagent.stores.dynamo import (
    CaseStore,
    CustomerStore,
    OrderStore,
    ProcessedMessageStore,
    ReviewItemStore,
)


@dataclass
class Deps:
    cfg: Config
    cases: CaseStore
    customers: CustomerStore
    orders: OrderStore
    reviews: ReviewItemStore
    retriever: Any  # .search(query, k) -> list[RetrievedChunk]
    processed: ProcessedMessageStore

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
            reviews=ReviewItemStore(cfg),
            retriever=LocalVectorStore(cfg.vector_db_path, TitanEmbedder(cfg)),
            processed=ProcessedMessageStore(cfg),
        )
