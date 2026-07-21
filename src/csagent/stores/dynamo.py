"""DynamoDB(-local) access layer for the core data model (stores package).

Each store wraps a single table behind a small get/put API and stores each
pydantic model as an opaque JSON blob in a `data` attribute, with only the
fields needed for keys/queries/filters projected into their own top-level
attributes. Callers get back the same pydantic types defined in
`csagent.models`; nothing here encodes business logic beyond persistence."""

from csagent.config import Config, aws_client
from csagent.models import Case, CaseStatus, Customer, Order, ReviewDecision, ReviewItem, now_iso


def _scan_all(ddb, **scan_kwargs) -> list[dict]:
    """Scan a table across ALL pages. DynamoDB paginates on *scanned* items
    (before the FilterExpression applies), so accumulated non-matching rows can
    push matching items onto later pages — a single scan() page silently drops
    them. Follow LastEvaluatedKey to return every matching item."""
    items: list[dict] = []
    start_key = None
    while True:
        if start_key is not None:
            scan_kwargs["ExclusiveStartKey"] = start_key
        resp = ddb.scan(**scan_kwargs)
        items.extend(resp.get("Items", []))
        start_key = resp.get("LastEvaluatedKey")
        if not start_key:
            return items


class CaseStore:
    """Persistence for `Case` (table `cs-cases`), the workflow's durable record of
    one inbound email's lifecycle. `status` is duplicated as a top-level
    attribute (alongside the full model in `data`) purely so `list_terminal` can
    filter via a DynamoDB FilterExpression instead of deserializing and
    inspecting every item's JSON blob in application code."""

    def __init__(self, cfg: Config | None = None):
        """Bind to the `cs-cases` table using `cfg` (or a fresh default `Config`)."""
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)
        self._table = "cs-cases"

    def put(self, case: Case) -> None:
        """Upsert `case`, overwriting any existing item with the same `case_id`."""
        self._ddb.put_item(
            TableName=self._table,
            Item={
                "case_id": {"S": case.case_id},
                "status": {"S": case.status},
                "data": {"S": case.model_dump_json()},
            },
        )

    def get(self, case_id: str) -> Case | None:
        """Fetch the `Case` for `case_id`, or None if no such case exists."""
        resp = self._ddb.get_item(TableName=self._table, Key={"case_id": {"S": case_id}})
        if "Item" not in resp:
            return None
        return Case.model_validate_json(resp["Item"]["data"]["S"])

    def set_status(self, case_id: str, status: CaseStatus) -> None:
        """Read-modify-write the case's status machine field and bump `updated_at`.
        Raises KeyError if `case_id` doesn't exist (this is not a conditional
        DynamoDB update — there is a read/write race if callers mutate the same
        case concurrently)."""
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.status = status
        case.updated_at = now_iso()
        self.put(case)

    def increment_turn(self, case_id: str) -> int:
        """Read-modify-write to bump `turn_count` by one (F8: caps redraft turns)
        and return the new count. Same read/write-race caveat as `set_status`."""
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.turn_count += 1
        case.updated_at = now_iso()
        self.put(case)
        return case.turn_count

    def list_terminal(self) -> list[Case]:
        """Return all closed or manual-routed cases (most recently updated first),
        for the case-history view."""
        rows = _scan_all(
            self._ddb,
            TableName=self._table,
            FilterExpression="#s IN (:c, :m)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": {"S": "closed"}, ":m": {"S": "manual"}},
        )
        cases = [Case.model_validate_json(i["data"]["S"]) for i in rows]
        return sorted(cases, key=lambda c: c.updated_at, reverse=True)


class CustomerStore:
    """Persistence for `Customer` (table `cs-customers`), keyed by email. Seeded
    from fixtures for the POC (see `stores.fixtures.seed_all`); looked up by the
    agent's order/customer-lookup tool during a turn."""

    def __init__(self, cfg: Config | None = None):
        """Bind to the `cs-customers` table using `cfg` (or a fresh default `Config`)."""
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, customer: Customer) -> None:
        """Upsert `customer`, overwriting any existing item with the same email."""
        self._ddb.put_item(
            TableName="cs-customers",
            Item={"email": {"S": customer.email}, "data": {"S": customer.model_dump_json()}},
        )

    def get(self, email: str) -> Customer | None:
        """Fetch the `Customer` for `email`, or None if unknown."""
        resp = self._ddb.get_item(TableName="cs-customers", Key={"email": {"S": email}})
        return Customer.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None


class OrderStore:
    """Persistence for `Order` (table `cs-orders`), keyed by `order_id`. Seeded
    from fixtures for the POC (see `stores.fixtures.seed_all`); the agent's
    order-lookup tool reads from here when grounding a reply in order/shipping
    status (F2, F3)."""

    def __init__(self, cfg: Config | None = None):
        """Bind to the `cs-orders` table using `cfg` (or a fresh default `Config`)."""
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, order: Order) -> None:
        """Upsert `order`, overwriting any existing item with the same `order_id`."""
        self._ddb.put_item(
            TableName="cs-orders",
            Item={
                "order_id": {"S": order.order_id},
                "customer_email": {"S": order.customer_email},
                "data": {"S": order.model_dump_json()},
            },
        )

    def get(self, order_id: str) -> Order | None:
        """Fetch the `Order` for `order_id`, or None if it doesn't exist."""
        resp = self._ddb.get_item(TableName="cs-orders", Key={"order_id": {"S": order_id}})
        return Order.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None

    def list_for_customer(self, email: str) -> list[Order]:
        """Return all orders placed by `email`, unsorted (`customer_email` is a
        projected top-level attribute purely so this can filter server-side)."""
        rows = _scan_all(
            self._ddb,
            TableName="cs-orders",
            FilterExpression="customer_email = :e",
            ExpressionAttributeValues={":e": {"S": email}},
        )
        return [Order.model_validate_json(i["data"]["S"]) for i in rows]


class ReviewItemStore:
    """Persistence for `ReviewItem` (table `cs-review-items`), the human-facing
    review queue entry for a case's draft (F7). One item per case (keyed by
    `case_id`); `status` and `created_at` are projected to top-level attributes
    so `list_pending` can filter and order server-side."""

    def __init__(self, cfg: Config | None = None):
        """Bind to the `cs-review-items` table using `cfg` (or a fresh default `Config`)."""
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, item: ReviewItem) -> None:
        """Upsert `item`, overwriting any existing item with the same `case_id`."""
        self._ddb.put_item(
            TableName="cs-review-items",
            Item={"case_id": {"S": item.case_id}, "status": {"S": item.status},
                  "created_at": {"S": item.created_at}, "data": {"S": item.model_dump_json()}},
        )

    def get(self, case_id: str) -> ReviewItem | None:
        """Fetch the `ReviewItem` for `case_id`, or None if none exists."""
        resp = self._ddb.get_item(TableName="cs-review-items", Key={"case_id": {"S": case_id}})
        return ReviewItem.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None

    def list_pending(self) -> list[ReviewItem]:
        """Return items still awaiting a decision, oldest first, for the review
        queue UI (F7)."""
        rows = _scan_all(
            self._ddb,
            TableName="cs-review-items",
            FilterExpression="#s = :p",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":p": {"S": "pending_review"}},
        )
        items = [ReviewItem.model_validate_json(i["data"]["S"]) for i in rows]
        return sorted(items, key=lambda i: i.created_at)

    def record_decision(self, case_id: str, decision: ReviewDecision,
                        edited_body: str | None, notes: str | None) -> ReviewItem:
        """Apply a reviewer's approve/edit/reject decision (F7) to the item and
        persist it as decided. `notes` carries reviewer feedback that a reject
        decision feeds back into the next redraft turn (F8). Raises KeyError if
        `case_id` has no review item."""
        item = self.get(case_id)
        if item is None:
            raise KeyError(case_id)
        item.status = "decided"
        item.decision = decision
        item.edited_body = edited_body
        item.reviewer_notes = notes
        item.decided_at = now_iso()
        self.put(item)
        return item


class ProcessedMessageStore:
    """Idempotency-key store for inbound SES message IDs (I1 production model).

    The ingestion point claims a message ID with a conditional write before doing
    any further work; a duplicate delivery (SQS at-least-once) fails the condition
    and is skipped, so each email is processed exactly once. Table keyed by
    `message_id`.
    """

    def __init__(self, cfg: Config | None = None):
        """Bind to the processed-messages table named by `cfg.processed_messages_table`
        (or a fresh default `Config`)."""
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)
        self._table = self._cfg.processed_messages_table

    def claim(self, message_id: str) -> bool:
        """Atomically claim `message_id`. Returns True if newly claimed (this
        caller should process it), False if it was already claimed (duplicate)."""
        from botocore.exceptions import ClientError

        try:
            self._ddb.put_item(
                TableName=self._table,
                Item={"message_id": {"S": message_id}, "claimed_at": {"S": now_iso()}},
                ConditionExpression="attribute_not_exists(message_id)",
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def release(self, message_id: str) -> None:
        """Release a claim so a redelivery can retry — used when processing fails
        after the claim but before the Case is created, so a transient error
        doesn't permanently drop the email."""
        self._ddb.delete_item(
            TableName=self._table, Key={"message_id": {"S": message_id}}
        )
