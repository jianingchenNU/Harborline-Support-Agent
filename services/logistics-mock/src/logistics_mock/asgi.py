"""ASGI entry point: `uvicorn logistics_mock.asgi:app` (settings from the environment)."""

from logistics_mock.app import create_app
from logistics_mock.config import get_settings

from common.logging import configure_logging

configure_logging(get_settings().log_level)
app = create_app()
