"""Cookie-based Session Authentication & Dark-Glass Login Page for Crux VPS Deployments.

Active ONLY when `CRUX_AUTH_ENABLED=1` is set in the environment.
Works natively across all browsers AND embedded webview panes (unlike HTTP Basic Auth popups).
Uses scrypt password hashing, HMAC-SHA256 signed HttpOnly cookies, constant-time comparisons,
and sliding-window brute-force rate limiting.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque
from typing import Final

SESSION_COOKIE_NAME: Final[str] = "crux_session"
SESSION_TTL_SEC: Final[int] = 30 * 24 * 3600  # 30 days
_FAIL_WINDOW_SEC: Final[int] = 900  # 15 minutes
_MAX_FAILS_PER_WINDOW: Final[int] = 10

_FALLBACK_PROCESS_SECRET: Final[str] = secrets.token_hex(32)


def hash_password_scrypt(password: str) -> str:
    """Create a salted scrypt password hash (`scrypt$<salt_hex>$<dk_hex>`)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password_scrypt(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a `scrypt$<salt_hex>$<dk_hex>` hash in constant time."""
    parts = stored_hash.strip().split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(dk, expected)


def is_auth_enabled() -> bool:
    return os.getenv("CRUX_AUTH_ENABLED", "").strip() == "1"


def sanitize_next_url(raw_next: str | None, *, default: str = "/app") -> str:
    """Return a safe same-origin relative path for post-login redirects (prevents open redirects)."""
    if not raw_next:
        return default
    candidate = raw_next.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return default
    path_only = candidate.split("?", 1)[0].split("#", 1)[0]
    if path_only in {"/login", "/api/auth/login", "/api/auth/logout"}:
        return default
    return candidate


def _signing_secret() -> bytes:
    raw = (
        os.getenv("CRUX_SESSION_SECRET", "").strip()
        or os.getenv("CRUX_ADMIN_TOKEN", "").strip()
        or _FALLBACK_PROCESS_SECRET
    )
    return raw.encode("utf-8")


def verify_credentials(username: str, password: str) -> bool:
    """Validate username and password against environment configuration using constant-time checks."""
    expected_user = os.getenv("CRUX_LOGIN_USER", "").strip()
    if not expected_user:
        return False
    user_ok = hmac.compare_digest(username.strip().encode("utf-8"), expected_user.encode("utf-8"))

    stored_hash = os.getenv("CRUX_LOGIN_PASSWORD_HASH", "").strip()
    if stored_hash:
        pw_ok = verify_password_scrypt(password, stored_hash)
    else:
        plain_pw = os.getenv("CRUX_LOGIN_PASSWORD", "").strip()
        if not plain_pw:
            return False
        pw_ok = hmac.compare_digest(password.encode("utf-8"), plain_pw.encode("utf-8"))

    return user_ok and pw_ok


def create_session_token(username: str, *, ttl_sec: int = SESSION_TTL_SEC, now_ts: int | None = None) -> str:
    """Issue a signed HMAC-SHA256 session cookie token."""
    issued = int(time.time()) if now_ts is None else now_ts
    payload = {"u": username, "iat": issued, "exp": issued + ttl_sec}
    raw_b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_signing_secret(), raw_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw_b64}.{sig}"


def verify_session_token(token: str | None, *, now_ts: int | None = None) -> str | None:
    """Verify a signed session token and return the username if valid and unexpired."""
    if not token or "." not in token:
        return None
    raw_b64, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(_signing_secret(), raw_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig.encode("ascii"), expected_sig.encode("ascii")):
        return None
    try:
        padded = raw_b64 + "=" * (-len(raw_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        exp = int(payload.get("exp", 0))
        usr = str(payload.get("u", "")).strip()
    except Exception:
        return None
    cur = int(time.time()) if now_ts is None else now_ts
    if not usr or cur >= exp:
        return None
    expected_user = os.getenv("CRUX_LOGIN_USER", "").strip()
    if expected_user and not hmac.compare_digest(usr.encode("utf-8"), expected_user.encode("utf-8")):
        return None
    return usr


class LoginRateLimiter:
    """Sliding-window brute-force limiter per client IP."""

    def __init__(self, *, max_fails: int = _MAX_FAILS_PER_WINDOW, window_sec: int = _FAIL_WINDOW_SEC) -> None:
        self.max_fails = max_fails
        self.window_sec = window_sec
        self._fails: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        dq = self._fails.get(key)
        if dq is None:
            dq = deque()
            self._fails[key] = dq
        cutoff = now - self.window_sec
        while dq and dq[0] < cutoff:
            dq.popleft()
        if not dq:
            self._fails.pop(key, None)
        return dq

    def is_blocked(self, key: str, *, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        dq = self._prune(key, t)
        return len(dq) >= self.max_fails

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        t = time.monotonic() if now is None else now
        dq = self._prune(key, t)
        dq.append(t)
        self._fails[key] = dq

    def record_success(self, key: str) -> None:
        self._fails.pop(key, None)


LOGIN_PAGE_HTML: Final[str] = r"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CRUX — Sign In</title>
  <style>
    :root { color-scheme: dark; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: radial-gradient(circle at 20% 15%, rgba(56, 189, 248, 0.10), transparent 42%),
                  radial-gradient(circle at 80% 85%, rgba(52, 211, 153, 0.08), transparent 45%),
                  #06080d;
      color: #f3f4f6;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      padding: 20px;
    }
    .card {
      width: 100%;
      max-width: 380px;
      padding: 28px 26px;
      border-radius: 16px;
      background: rgba(15, 19, 28, 0.88);
      border: 1px solid rgba(255, 255, 255, 0.10);
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
      backdrop-filter: blur(18px);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 6px;
    }
    .dot {
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: #34d399;
      box-shadow: 0 0 12px rgba(52, 211, 153, 0.8);
    }
    h1 { font-size: 18px; font-weight: 700; letter-spacing: 0.03em; }
    p.sub { color: #9ca3af; font-size: 13px; margin-bottom: 20px; line-height: 1.45; }
    label { display: block; font-size: 12px; color: #cbd5e1; margin-bottom: 6px; font-weight: 500; }
    input {
      width: 100%;
      padding: 10px 12px;
      margin-bottom: 14px;
      border-radius: 9px;
      border: 1px solid rgba(255, 255, 255, 0.14);
      background: rgba(0, 0, 0, 0.42);
      color: #f9fafb;
      font-size: 14px;
      outline: none;
    }
    input:focus { border-color: #60a5fa; box-shadow: 0 0 0 2px rgba(96, 165, 250, 0.22); }
    button {
      width: 100%;
      padding: 11px 14px;
      border-radius: 9px;
      border: 1px solid rgba(52, 211, 153, 0.45);
      background: rgba(52, 211, 153, 0.18);
      color: #d1fae5;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { background: rgba(52, 211, 153, 0.28); }
    button:disabled { opacity: 0.55; cursor: wait; }
    .err {
      display: none;
      margin-bottom: 12px;
      padding: 9px 11px;
      border-radius: 8px;
      background: rgba(251, 113, 133, 0.14);
      border: 1px solid rgba(251, 113, 133, 0.40);
      color: #fecdd3;
      font-size: 12.5px;
    }
    .card-footer {
      margin-top: 18px;
      padding-top: 14px;
      border-top: 1px solid rgba(255, 255, 255, 0.08);
      text-align: center;
    }
    .back-link {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      color: #9ca3af;
      font-size: 12.5px;
      text-decoration: none;
      transition: color 140ms ease;
    }
    .back-link:hover { color: #f3f4f6; }
  </style>
</head>
<body>
  <main class="card">
    <div class="brand"><span class="dot"></span><h1>CRUX INTELLIGENCE</h1></div>
    <p class="sub">Sign in to access live trade setups, your personal Trade Journal, and 24/7 Watchdog alerts.</p>
    <div id="err" class="err" role="alert"></div>
    <form id="login-form">
      <label for="username">Username</label>
      <input id="username" name="username" type="text" autocomplete="username" required autofocus />
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password" required />
      <button id="submit-btn" type="submit">Sign In</button>
    </form>
    <div class="card-footer">
      <a class="back-link" href="/">← Back to Overview</a>
    </div>
  </main>
  <script>
    function getSafeNextUrl() {
      const raw = (new URLSearchParams(window.location.search).get('next') || '').trim();
      if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\') || /[\x00-\x1f\x7f]/.test(raw)) {
        return '/app';
      }
      const pathOnly = raw.split('?')[0].split('#')[0];
      if (pathOnly === '/login' || pathOnly === '/api/auth/login' || pathOnly === '/api/auth/logout') {
        return '/app';
      }
      return raw;
    }
    const form = document.getElementById('login-form');
    const err = document.getElementById('err');
    const btn = document.getElementById('submit-btn');
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      err.style.display = 'none';
      btn.disabled = true;
      btn.textContent = 'Signing in...';
      try {
        const resp = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            username: document.getElementById('username').value.trim(),
            password: document.getElementById('password').value,
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          err.textContent = data.detail || 'Invalid username or password.';
          err.style.display = 'block';
          return;
        }
        window.location.href = getSafeNextUrl();
      } catch (ex) {
        err.textContent = 'Connection error: ' + ex;
        err.style.display = 'block';
      } finally {
        btn.disabled = false;
        btn.textContent = 'Sign In';
      }
    });
  </script>
</body>
</html>
"""
