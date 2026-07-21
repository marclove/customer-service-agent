import pytest

from csagent.bootstrap import bootstrap_local
from csagent.config import Config, aws_client


@pytest.fixture(scope="session")
def localstack():
    """Bootstrap LocalStack resources once; skip suite if LocalStack is down."""
    cfg = Config()
    try:
        aws_client("s3", cfg).list_buckets()
    except Exception:
        pytest.skip("LocalStack not running on :4566 (docker compose up -d localstack)")
    bootstrap_local(cfg)
    return cfg
