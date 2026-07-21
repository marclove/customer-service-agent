from dataclasses import dataclass

from csagent.config import Config
from csagent.stores.dynamo import CaseStore


@dataclass
class Deps:
    cfg: Config
    cases: CaseStore

    @classmethod
    def default(cls) -> "Deps":
        cfg = Config()
        return cls(cfg=cfg, cases=CaseStore(cfg))
