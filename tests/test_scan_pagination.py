"""Unit test for the DynamoDB scan-pagination helper (offline, no LocalStack).

Regression guard: a single scan() page silently drops matching items once the
table accumulates enough non-matching rows (pagination is on scanned items,
before the FilterExpression). `_scan_all` must follow LastEvaluatedKey.
"""

from csagent.stores.dynamo import _scan_all


class FakeDdb:
    """Returns a fixed sequence of scan pages, echoing ExclusiveStartKey so we
    can assert the caller threaded pagination correctly."""

    def __init__(self, pages):
        self._pages = pages
        self.start_keys = []

    def scan(self, **kwargs):
        self.start_keys.append(kwargs.get("ExclusiveStartKey"))
        return self._pages[len(self.start_keys) - 1]


def test_scan_all_follows_last_evaluated_key():
    ddb = FakeDdb([
        {"Items": [{"id": {"S": "a"}}], "LastEvaluatedKey": {"id": {"S": "a"}}},
        {"Items": [{"id": {"S": "b"}}], "LastEvaluatedKey": {"id": {"S": "b"}}},
        {"Items": [{"id": {"S": "c"}}]},  # last page: no LastEvaluatedKey
    ])
    rows = _scan_all(ddb, TableName="t")
    assert [r["id"]["S"] for r in rows] == ["a", "b", "c"]
    # first call has no start key, then follows each page's LastEvaluatedKey
    assert ddb.start_keys == [None, {"id": {"S": "a"}}, {"id": {"S": "b"}}]


def test_scan_all_single_page():
    ddb = FakeDdb([{"Items": [{"id": {"S": "x"}}]}])
    assert _scan_all(ddb, TableName="t") == [{"id": {"S": "x"}}]


def test_scan_all_empty():
    ddb = FakeDdb([{"Items": []}])
    assert _scan_all(ddb, TableName="t") == []
