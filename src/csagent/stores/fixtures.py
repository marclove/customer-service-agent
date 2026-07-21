"""One-shot loader that populates DynamoDB(-local) with the fixture customers
and orders shipped under fixtures/data, for local dev/demo runs of the POC
(stores package)."""

import json
from pathlib import Path

from csagent.config import Config
from csagent.models import Customer, Order
from csagent.stores.dynamo import CustomerStore, OrderStore

DATA_DIR = Path("fixtures/data")


def seed_all(cfg: Config | None = None) -> None:
    """Load fixtures/data/{customers,orders}.json and write each record via
    CustomerStore/OrderStore. Uses put (upsert), so re-running is safe/idempotent.
    Paths are relative to the process's current working directory, not this
    module's location — must be run from the repo root."""
    cfg = cfg or Config()
    customers, orders = CustomerStore(cfg), OrderStore(cfg)
    for raw in json.loads((DATA_DIR / "customers.json").read_text()):
        customers.put(Customer(**raw))
    for raw in json.loads((DATA_DIR / "orders.json").read_text()):
        orders.put(Order(**raw))


if __name__ == "__main__":
    seed_all()
    print("seeded customers and orders")
