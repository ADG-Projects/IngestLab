"""Simple password-protection middleware for IngestLab.

Activated only when the ``INGESTLAB_PASSWORD`` environment variable is set.
Uses HMAC-signed cookies for session management — no extra dependencies.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

PASSWORD: str = os.getenv("INGESTLAB_PASSWORD", "")
SECRET_KEY: str = os.getenv("INGESTLAB_SECRET_KEY", "") or secrets.token_hex(32)
COOKIE_NAME = "ingestlab_session"
SESSION_MAX_AGE = 7 * 24 * 3600  # 7 days

# Paths that never require authentication
PUBLIC_PATHS: set[str] = {
    "/login",
    "/logout",
    "/healthz",
}
# Prefixes that are public (login page CSS)
PUBLIC_PREFIXES: tuple[str, ...] = (
    "/styles.css",
    "/tokens.css",
    "/base.css",
)


# ---------------------------------------------------------------------------
# Cookie helpers (HMAC-signed, no third-party deps)
# ---------------------------------------------------------------------------

def _sign(payload: str) -> str:
    """Return ``payload.signature`` where signature is an HMAC-SHA256 hex digest."""
    sig = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify(token: str) -> Optional[str]:
    """Verify an HMAC-signed token. Returns the payload or *None*."""
    if "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return payload


def _make_session_cookie() -> str:
    """Create a signed session value embedding the expiry timestamp."""
    expires = int(time.time()) + SESSION_MAX_AGE
    return _sign(str(expires))


def _session_valid(cookie_value: str) -> bool:
    """Check that the cookie is correctly signed and not expired."""
    payload = _verify(cookie_value)
    if payload is None:
        return False
    try:
        expires = int(payload)
    except ValueError:
        return False
    return time.time() < expires


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

class AuthMiddleware(BaseHTTPMiddleware):
    """Deny unauthenticated requests with a redirect (HTML) or 401 (API/fetch)."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path

        # Allow public routes through unconditionally
        if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
            return await call_next(request)

        # Check session cookie
        cookie = request.cookies.get(COOKIE_NAME)
        if cookie and _session_valid(cookie):
            return await call_next(request)

        # Not authenticated — decide response format
        accept = request.headers.get("accept", "")
        if "text/html" in accept and not path.startswith("/api/"):
            return RedirectResponse(url="/login", status_code=302)

        return JSONResponse({"detail": "Authentication required"}, status_code=401)


# ---------------------------------------------------------------------------
# Login / Logout routes
# ---------------------------------------------------------------------------

auth_router = APIRouter()

_LOGIN_HTML = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>IngestLab — Login</title>
<style>
  :root {
    --bg: #0c1929; --card: #13243d; --accent: #f5a524;
    --text: #e2e8f0; --muted: #94a3b8; --err: #ef4444;
    --radius: 12px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    background: var(--bg); color: var(--text);
    display: flex; align-items: center; justify-content: center;
    min-height: 100vh;
  }
  .card {
    background: var(--card); border-radius: var(--radius);
    padding: 2.5rem 2rem; width: 360px; max-width: 90vw;
    box-shadow: 0 8px 32px rgba(0,0,0,.4);
    text-align: center;
  }
  .card h1 { font-size: 1.5rem; margin-bottom: .25rem; }
  .card .subtitle { color: var(--muted); font-size: .85rem; margin-bottom: 1.5rem; }
  .card input[type=password] {
    width: 100%; padding: .7rem 1rem; border: 1px solid rgba(255,255,255,.12);
    border-radius: 8px; background: rgba(255,255,255,.06); color: var(--text);
    font-size: 1rem; outline: none; transition: border-color .2s;
  }
  .card input[type=password]:focus { border-color: var(--accent); }
  .card button {
    width: 100%; margin-top: 1rem; padding: .7rem; border: none;
    border-radius: 8px; background: var(--accent); color: #000;
    font-weight: 600; font-size: 1rem; cursor: pointer;
    transition: opacity .15s;
  }
  .card button:hover { opacity: .85; }
  .error {
    color: var(--err); font-size: .85rem; margin-top: .75rem;
    min-height: 1.2em;
  }
  .logo {
    width: 48px; height: 48px; margin-bottom: 1rem;
  }
</style>
</head>
<body>
<form class="card" method="post" action="/login">
  <svg class="logo" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">
    <rect width="64" height="64" rx="12" fill="#0a223f"/>
    <path d="M18 42l14-20 14 20-14-7z" fill="#f5a524"/>
  </svg>
  <h1>IngestLab</h1>
  <p class="subtitle">Enter the password to continue</p>
  <input type="password" name="password" autofocus required placeholder="Password"/>
  <button type="submit">Sign in</button>
  <p class="error">{{ERROR}}</p>
</form>
</body>
</html>
"""


@auth_router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    # Already authenticated? Redirect to home.
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie and _session_valid(cookie):
        return RedirectResponse(url="/", status_code=302)
    return HTMLResponse(_LOGIN_HTML.replace("{{ERROR}}", ""))


@auth_router.post("/login")
async def login_submit(password: str = Form(...)):
    if not hmac.compare_digest(password, PASSWORD):
        html = _LOGIN_HTML.replace("{{ERROR}}", "Incorrect password")
        return HTMLResponse(html, status_code=401)
    response = RedirectResponse(url="/", status_code=302)
    response.set_cookie(
        COOKIE_NAME,
        _make_session_cookie(),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    return response


@auth_router.get("/api/auth-status")
async def auth_status():
    """Let the frontend know that auth is enabled (so it can show the logout button)."""
    return {"auth_enabled": True}


@auth_router.get("/logout")
async def logout():
    response = RedirectResponse(url="/login", status_code=302)
    response.delete_cookie(COOKIE_NAME, path="/")
    return response
