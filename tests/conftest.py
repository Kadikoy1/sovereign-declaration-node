import os
from pathlib import Path
from urllib.parse import urlsplit

DB = Path(__file__).parent / "test.db"
DB.unlink(missing_ok=True)
db_url = os.getenv("SOVEREIGN_TEST_DATABASE_URL", f"sqlite:///{DB.as_posix()}")
if not db_url.startswith("sqlite:///"):
    target = urlsplit(db_url)
    if (target.scheme != "postgresql+psycopg" or target.hostname not in ("localhost", "127.0.0.1", "::1")
            or target.path != "/sovereign_test" or target.query):
        raise ValueError("PostgreSQL tests require a disposable local sovereign_test database")
os.environ["DATABASE_URL"] = db_url
os.environ["V01_EAS_SCHEMA_UID"] = ""
os.environ["ATTESTOR_PRIVATE_KEY"] = ""
os.environ["GATEWAY_PROXY_SECRET"] = ""
os.environ["ATTESTATION_RETRY_TOKEN"] = ""
os.environ["ATTESTATION_ALERT_URL"] = ""
os.environ["ATTESTATION_ALERT_TOKEN"] = ""
os.environ["AGENTMAIL_API_KEY"] = ""
os.environ["STAGING_AFFIRMATION_PUBLIC_KEY"] = ""
os.environ["ATTESTATION_ALERT_SENDER"] = ""
os.environ["ATTESTATION_ALERT_RECIPIENT"] = ""
os.environ["PUBLIC_BASE_URL"] = "https://protocol.test"
os.environ["CORS_ORIGINS"] = "https://protocol.test"

import pytest
from fastapi.testclient import TestClient
import main
from storage import engine


@pytest.fixture(autouse=True)
def reset_in_memory_rate_limit():
    main._requests.clear()
    yield
    main._requests.clear()


@pytest.fixture(scope="session")
def client():
    with TestClient(main.app) as value:
        yield value
    engine.dispose()
    DB.unlink(missing_ok=True)
