"""ASGI entry point for uvicorn: `uvicorn api.asgi:app` (settings from the environment).

The process refuses to start without a valid approval signing key (m5b-plan §3.5, §9)."""

from api.app import create_app
from common.config import get_settings
from common.logging import configure_logging

configure_logging(get_settings().log_level)
app = create_app(require_signing_key=True)
