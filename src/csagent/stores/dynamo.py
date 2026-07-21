from csagent.config import Config, aws_client
from csagent.models import Case, CaseStatus, now_iso


class CaseStore:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)
        self._table = "cs-cases"

    def put(self, case: Case) -> None:
        self._ddb.put_item(
            TableName=self._table,
            Item={
                "case_id": {"S": case.case_id},
                "status": {"S": case.status},
                "data": {"S": case.model_dump_json()},
            },
        )

    def get(self, case_id: str) -> Case | None:
        resp = self._ddb.get_item(TableName=self._table, Key={"case_id": {"S": case_id}})
        if "Item" not in resp:
            return None
        return Case.model_validate_json(resp["Item"]["data"]["S"])

    def set_status(self, case_id: str, status: CaseStatus) -> None:
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.status = status
        case.updated_at = now_iso()
        self.put(case)

    def increment_turn(self, case_id: str) -> int:
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.turn_count += 1
        case.updated_at = now_iso()
        self.put(case)
        return case.turn_count
