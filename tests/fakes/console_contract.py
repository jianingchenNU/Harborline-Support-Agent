"""Checks a real response of the console API against its model (M7.B2).

FastAPI does not check a returned `JSONResponse` against the documented model, so
`fakes.m54b_env.Env.call` hands every response here: the status must be documented, an error must
carry a code documented for that operation and status with exactly the keys of that code, and an
answer must fit its model (strict JSON types, no unknown key, no missing key).

`UNSERVED_FIELDS` are in the contract but not yet in a response. A task that adds one must
remove it here: a field in this list that IS sent fails the check.
"""

from __future__ import annotations

import re
from functools import cache

import httpx
from pydantic import BaseModel, ValidationError

from api.console.contract import contract_document
from api.console.models import ErrorBody
from api.console.operations import OPERATIONS

# (operation, path in the body); every field is served since M7.B5
UNSERVED_FIELDS: frozenset[tuple[str, str]] = frozenset()
# the keys an error carries besides `error`
DETAILS: dict[str, frozenset[str]] = {
    "not_pending": frozenset({"status"}),
    "already_decided": frozenset({"status"}),
    "stale_revision": frozenset({"revision"}),
    "not_releasable": frozenset({"reason"}),
    "not_discardable": frozenset({"reason"}),
    "reply_text_rejected": frozenset({"findings"}),
    "edit_rejected_by_policy": frozenset({"decision", "rule_ids"}),
}

# names of stored values that no response may have (rest-api.md "Never returned")
NEVER = {
    "access_token",
    "token",
    "token_sha256",
    "pat_id",
    "session_id",
    "digest",
    "password",
    "raw_uri",
    "raw_sha256",
    "uri",
    "sha256",
    "headers",
    "auth_results",
    "authentication_results",
    "extracted_text",
    "policy_facts",
    "sop_facts",
    "evidence_snapshot",
    "thread_id",
    "checkpoint_ns",
    "jti",
    "against",
}


@cache
def _routes() -> tuple[tuple[str, re.Pattern[str], str], ...]:
    found: list[tuple[str, re.Pattern[str], str]] = []
    for path, methods in contract_document()["paths"].items():
        pattern = re.compile(re.sub(r"\{[a-z_]+\}", "[^/]+", path))
        for method, operation in methods.items():
            found.append((method.upper(), pattern, operation["operationId"]))
    return tuple(found)


def operation_of(method: str, path: str) -> str | None:
    bare = path.partition("?")[0]
    for wanted, pattern, operation_id in _routes():
        if wanted == method.upper() and pattern.fullmatch(bare):
            return operation_id
    return None


def _where(loc: tuple[int | str, ...]) -> str:
    text = ""
    for part in loc:
        text += "[]" if isinstance(part, int) else f".{part}"
    return text.removeprefix(".")


def check_body(model: type[BaseModel], raw: bytes, unserved: frozenset[str] = frozenset()) -> None:
    """`raw` fits `model`, apart from the `unserved` paths, which must be missing everywhere."""
    problems: list[tuple[str, str]] = []
    try:
        model.model_validate_json(raw, strict=True)
    except ValidationError as err:
        # neither the input nor a value of it goes into the message
        problems = [(e["type"], _where(e["loc"])) for e in err.errors(include_input=False)]
    missing = {where for kind, where in problems if kind == "missing" and where in unserved}
    rest = [p for p in problems if p[0] != "missing" or p[1] not in unserved]
    assert not rest, f"the response does not fit {model.__name__}: {rest}"
    # an empty list has no element that could miss a field
    body = httpx.Response(200, content=raw).json()
    sent = sorted(where for where in unserved if where not in missing and _present(body, where))
    assert not sent, f"sent now, remove from UNSERVED_FIELDS: {sent}"


def _present(body: object, where: str) -> bool:
    head, _, rest = where.partition(".")
    name = head.removesuffix("[]")
    if not isinstance(body, dict) or name not in body:
        return False
    if not rest:
        return True
    value = body[name]
    values = value if head.endswith("[]") else [value]
    return any(_present(v, rest) for v in values)


def check_response(method: str, path: str, response: httpx.Response) -> None:
    """Nothing for a path the contract does not have."""
    operation_id = operation_of(method, path)
    if operation_id is None:
        return
    operation = OPERATIONS[operation_id]
    status = response.status_code
    if status == operation.status:
        if operation.media_types:
            assert response.headers["content-type"] in operation.media_types
            return
        if operation.result is None:
            assert response.content == b""
            return
        unserved = frozenset(where for op, where in UNSERVED_FIELDS if op == operation_id)
        check_body(operation.result, response.content, unserved)
        return
    assert status in operation.errors, f"{operation_id}: undocumented status {status}"
    check_body(ErrorBody, response.content)
    body = response.json()
    code = body["error"]
    assert code in operation.errors[status], f"{operation_id}: undocumented {status} {code}"
    assert set(body) - {"error"} == DETAILS.get(code, frozenset()), f"{code}: {sorted(body)}"


__all__ = ["DETAILS", "NEVER", "UNSERVED_FIELDS", "check_body", "check_response", "operation_of"]
