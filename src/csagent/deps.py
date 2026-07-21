"""Dependency container threaded through the workflow and agent-assembly code:
bundles config, all DynamoDB-backed stores, and the KB retriever into one
object so orchestrator/workflow steps and tests can take a single ``Deps``
argument instead of five. Belongs to no single PRD feature — it's the wiring
every other package's entry points depend on."""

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
    """Everything a workflow step or agent turn needs to touch persistent
    state: the resolved Config, one store per DynamoDB(-local) table, and the
    KB retriever. ``retriever`` is typed ``Any`` rather than a formal
    Retriever protocol import to avoid a hard dependency from this low-level
    module on the retrieval package; it must expose
    ``.search(query, k) -> list[RetrievedChunk]``."""

    cfg: Config
    cases: CaseStore
    customers: CustomerStore
    orders: OrderStore
    reviews: ReviewItemStore
    retriever: Any  # .search(query, k) -> list[RetrievedChunk]
    processed: ProcessedMessageStore

    @classmethod
    def default(cls) -> "Deps":
        """Build a Deps wired to the real LocalStack-backed stores and the
        local sqlite vector store with Titan embeddings — the concrete
        instance used outside of tests (eval harness, review UI, crash-
        recovery/durable-workflow demo)."""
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
