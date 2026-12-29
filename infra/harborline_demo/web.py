"""Internet-facing process. No mail or model credentials, no raw message access."""

import ipaddress
import re
import secrets
import sqlite3
from pathlib import Path

import bridge as b
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
PAGE = Path(__file__).with_name("index.html").read_text("utf-8")
b.init()


@app.middleware("http")
async def secure(request: Request, call_next):
    if request.headers.get("host") not in {b.HOST, b.HOST + ":443"} or request.url.query:
        return JSONResponse({}, status_code=400)
    try:
        response = await call_next(request)
    except sqlite3.Error:
        response = JSONResponse({}, status_code=503)
    response.headers.update(
        {
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "X-Frame-Options": "DENY",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
        }
    )
    return response


@app.get("/live")
def redirect():
    return RedirectResponse("/live/", 308)


@app.get("/live/")
def page():
    nonce = secrets.token_urlsafe(24)
    csp = (
        f"default-src 'none'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
        f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; "
        "img-src 'self' data:; form-action 'none'"
    )
    return HTMLResponse(PAGE.replace("__NONCE__", nonce), headers={"Content-Security-Policy": csp})


@app.get("/live/health")
def health():
    with b.transaction() as db:
        ok = b.ACTIVE.is_file() and b.ready(db)
    return JSONResponse({"ready": ok}, status_code=200 if ok else 503)


@app.post("/live/session")
def start(request: Request):
    h = request.headers
    if (
        h.getlist("origin") != [b.ORIGIN]
        or h.get("sec-fetch-site", "same-origin") != "same-origin"
        or h.get("content-length", "0") != "0"
        or "transfer-encoding" in h
    ):
        return JSONResponse({}, status_code=403)
    try:
        remote = ipaddress.ip_address(h.get("x-harborline-client", ""))
        ip = (
            str(ipaddress.ip_network(f"{remote}/64", strict=False))
            if remote.version == 6
            else str(remote)
        )
    except ValueError:
        return JSONResponse({}, status_code=403)
    code, data = b.create(ip)
    return JSONResponse(data, status_code=code)


@app.get("/live/status")
def status(request: Request):
    h = request.headers
    auth = h.getlist("authorization")
    if (
        len(auth) != 1
        or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", auth[0])
        or h.get("origin", b.ORIGIN) != b.ORIGIN
        or h.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        return JSONResponse({}, status_code=401)
    code, data = b.lookup(auth[0][7:])
    return JSONResponse(data, status_code=code)
