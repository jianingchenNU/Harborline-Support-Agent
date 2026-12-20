"""API errors of the approval routes: `{"error": code, ...details}` with an HTTP status."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi.responses import JSONResponse


class ApiError(Exception):
    """A refusal; `details` hold ids, codes and integers only (never input text or secrets)."""

    def __init__(self, status: int, code: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.details = dict(details or {})

    def response(self) -> JSONResponse:
        return JSONResponse({"error": self.code, **self.details}, status_code=self.status)


__all__ = ["ApiError"]
