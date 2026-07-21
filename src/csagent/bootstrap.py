from csagent.config import Config, aws_client

TABLES = ["cs-cases", "cs-review-items", "cs-customers", "cs-orders", "cs-processed-messages"]
KEY_ATTR = {
    "cs-cases": "case_id",
    "cs-review-items": "case_id",
    "cs-customers": "email",
    "cs-orders": "order_id",
    "cs-processed-messages": "message_id",
}


def bootstrap_local(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    ddb = aws_client("dynamodb", cfg)
    existing = ddb.list_tables()["TableNames"]
    for table in TABLES:
        if table not in existing:
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": KEY_ATTR[table], "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": KEY_ATTR[table], "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
    s3 = aws_client("s3", cfg)
    have = {b["Name"] for b in s3.list_buckets()["Buckets"]}
    for bucket in [cfg.inbound_bucket, cfg.outbound_bucket]:
        if bucket not in have:
            s3.create_bucket(Bucket=bucket)
    events = aws_client("events", cfg)
    buses = {b["Name"] for b in events.list_event_buses()["EventBuses"]}
    if cfg.event_bus not in buses:
        events.create_event_bus(Name=cfg.event_bus)


if __name__ == "__main__":
    bootstrap_local()
    print("LocalStack resources ready")
