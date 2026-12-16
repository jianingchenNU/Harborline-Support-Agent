"""Sign a `.eml` file and POST it to the inbound email webhook of a running API.

    uv run python scripts/send_eml.py tests/fixtures/eml/order_status_new.eml \
        --url http://127.0.0.1:18000

The secret is read through `common.config` (EMAIL_WEBHOOK_SECRET) and never printed. Prints the
status code and the JSON answer; exit code 0 only for a 2xx answer.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx

from api.inbound import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from common.config import get_settings

DEFAULT_URL = "http://127.0.0.1:8000"
ENDPOINT = "/v1/inbound/email/generic"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("eml", type=Path, help="path of the .eml file (sent byte for byte)")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"API base URL (default {DEFAULT_URL})")
    args = parser.parse_args(argv)

    secret = get_settings().email_webhook_secret
    if secret is None or not secret.get_secret_value():
        print("send_eml: EMAIL_WEBHOOK_SECRET is not set (run `make env`)", file=sys.stderr)
        return 2
    eml: Path = args.eml
    url: str = args.url
    body = eml.read_bytes()
    timestamp = str(int(time.time()))
    response = httpx.post(
        url.rstrip("/") + ENDPOINT,
        content=body,
        headers={
            "Content-Type": "message/rfc822",
            TIMESTAMP_HEADER: timestamp,
            SIGNATURE_HEADER: sign(secret.get_secret_value(), timestamp, body),
        },
        timeout=30.0,
    )
    print(response.status_code, response.text)
    return 0 if response.is_success else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
