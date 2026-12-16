from pathlib import Path

import httpx
import pytest

from api.app import create_app
from common.config import Settings

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_readyz_with_real_services() -> None:
    settings = Settings(  # pyright: ignore[reportCallIssue]
        _env_file=REPO_ROOT / ".env",
        email_webhook_secret="integration-test-webhook-secret-0123",  # the API needs one to start
    )
    app = create_app(settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/readyz")
    assert r.status_code == 200
    assert r.json()["checks"]["database"] == "ok"
    assert r.json()["checks"]["valkey"] == "ok"
