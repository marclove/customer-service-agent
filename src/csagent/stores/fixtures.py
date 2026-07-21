import json
from pathlib import Path

from csagent.config import Config
from csagent.models import Customer, Order
from csagent.stores.dynamo import CustomerStore, OrderStore

DATA_DIR = Path("fixtures/data")


def seed_all(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    customers, orders = CustomerStore(cfg), OrderStore(cfg)
    for raw in json.loads((DATA_DIR / "customers.json").read_text()):
        customers.put(Customer(**raw))
    for raw in json.loads((DATA_DIR / "orders.json").read_text()):
        orders.put(Order(**raw))


if __name__ == "__main__":
    seed_all()
    print("seeded customers and orders")
