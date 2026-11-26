import hashlib
import hmac
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.analyzer import SQLAnalyzer  # noqa: E402
from analysis.schema import DatabaseSchema  # noqa: E402

# Fixed signing secret for the test suite, so the client sessions can be built in the tests.
TEST_CLIENT_SECRET = "sqldiagnose-test-secret"


def sign_client_id(client_id: str, secret: str = TEST_CLIENT_SECRET) -> str:
    """The token the server expects for a client id (see GET /api/v1/session)."""
    return hmac.new(secret.encode("utf-8"), client_id.encode("utf-8"), hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def _fixed_client_secret(monkeypatch):
    """Keeps the client-id signing secret stable across the test suite."""
    monkeypatch.setenv("SQLDIAGNOSE_CLIENT_SECRET", TEST_CLIENT_SECRET)


MUSIC = {
    "singer": {"columns": {"singer_id": "INTEGER", "name": "TEXT", "country": "TEXT", "age": "INTEGER"},
               "primary_keys": ["singer_id"]},
    "concert": {"columns": {"concert_id": "INTEGER", "concert_name": "TEXT", "stadium_id": "INTEGER", "year": "INTEGER"},
                "primary_keys": ["concert_id"],
                "foreign_keys": [{"column": "stadium_id", "target_table": "stadium", "target_column": "stadium_id"}]},
    "stadium": {"columns": {"stadium_id": "INTEGER", "name": "TEXT", "capacity": "INTEGER"},
                "primary_keys": ["stadium_id"]},
    "singer_in_concert": {"columns": {"concert_id": "INTEGER", "singer_id": "INTEGER"},
                          "primary_keys": ["concert_id", "singer_id"],
                          "foreign_keys": [{"column": "concert_id", "target_table": "concert", "target_column": "concert_id"},
                                           {"column": "singer_id", "target_table": "singer", "target_column": "singer_id"}]},
}


@pytest.fixture(scope="session")
def schema() -> DatabaseSchema:
    return DatabaseSchema.from_dict(MUSIC, "music")


@pytest.fixture(scope="session")
def analyzer() -> SQLAnalyzer:
    return SQLAnalyzer()


DATA_DIR = ROOT / "data" / "processed"
MODEL_DIR = ROOT / "models" / "checkpoints" / "codeberta-small-ft" / "best"
needs_data = pytest.mark.skipif(not (DATA_DIR / "test.jsonl").exists(),
                                reason="processed dataset missing (python -m data_pipeline.build_dataset)")
needs_model = pytest.mark.skipif(not (MODEL_DIR / "sqldiagnose_labels.json").exists(),
                                 reason="fine-tuned model missing (make model)")
needs_spider_data = pytest.mark.skipif(not (ROOT / "data" / "raw" / "spider_data").exists(),
                                       reason="Spider raw data missing (make data)")
