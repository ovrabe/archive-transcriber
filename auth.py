"""Ověřování uživatelů přes Firebase Auth (Google Sign-In), podepsaná session cookie a denní limit RAG dotazů."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import requests
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

AUTH_MODE_NONE = "none"
AUTH_MODE_FIREBASE = "firebase"
SESSION_COOKIE_NAME = "__session"
DEFAULT_SESSION_TTL_SECONDS = 7 * 86400
MAX_SESSION_TTL_SECONDS = 30 * 86400
MIN_SESSION_TTL_SECONDS = 60
DEFAULT_CLOUD_ASK_DAILY_LIMIT = 50
MIN_SESSION_SECRET_LEN = 16
MAX_COOKIE_VALUE_LEN = 4096
MAX_ID_TOKEN_LEN = 16384
_FIREBASE_ISSUER_PREFIX = "https://securetoken.google.com/"

_GOOGLE_REQ_LOCK = threading.Lock()
_GOOGLE_REQUEST: google_requests.Request | None = None


class AuthError(Exception):
    """Základní chyba autentizace nebo autorizace."""


class InvalidTokenError(AuthError):
    """Neplatný, vypršelý nebo neověřený Firebase ID token (HTTP 401)."""


class EmailNotAllowedError(AuthError):
    """Účet má platný token, ale není na seznamu povolených e-mailů (HTTP 403)."""


def parse_allowed_emails(raw: str | None) -> frozenset[str]:
    """Rozparsuje seznam povolených e-mailů oddělených čárkou, středníkem nebo novým řádkem."""
    if not raw:
        return frozenset()
    parts = re.split(r"[,;\n\r]+", str(raw))
    emails = {part.strip().lower() for part in parts if part.strip()}
    return frozenset(emails)


def _parse_bool_env(raw: str | None, default: bool = True) -> bool:
    if raw is None or not str(raw).strip():
        return default
    val = str(raw).strip().lower()
    if val in ("0", "false", "no", "off"):
        return False
    if val in ("1", "true", "yes", "on"):
        return True
    raise ValueError(f"Neplatná booleovská hodnota: {raw!r}")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = text + ("=" * (-len(text) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


@dataclass(frozen=True)
class SessionInfo:
    """Ověřená relace uživatele ze session cookie."""

    email: str
    sub: str
    iat: int
    exp: int


@dataclass(frozen=True)
class AuthConfig:
    """Konfigurace přihlašování načtená z proměnných prostředí."""

    mode: str = AUTH_MODE_NONE
    firebase_project_id: str = ""
    firebase_api_key: str = ""
    firebase_auth_domain: str = ""
    firebase_app_id: str = ""
    allowed_emails: frozenset[str] = frozenset()
    session_secret: str = ""
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    cookie_secure: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AuthConfig:
        source = os.environ if env is None else env
        mode = str(source.get("AUTH_MODE") or AUTH_MODE_NONE).strip().lower()
        if mode not in (AUTH_MODE_NONE, AUTH_MODE_FIREBASE):
            raise ValueError(
                f"Neplatný AUTH_MODE: {mode!r}. Povolené hodnoty jsou 'none' nebo 'firebase'."
            )

        raw_ttl = str(source.get("SESSION_TTL_SECONDS") or "").strip()
        if raw_ttl:
            try:
                ttl = int(raw_ttl)
            except ValueError as exc:
                raise ValueError(f"Neplatná hodnota SESSION_TTL_SECONDS: {raw_ttl!r}") from exc
            if ttl < MIN_SESSION_TTL_SECONDS or ttl > MAX_SESSION_TTL_SECONDS:
                raise ValueError(
                    f"SESSION_TTL_SECONDS musí být mezi {MIN_SESSION_TTL_SECONDS} a {MAX_SESSION_TTL_SECONDS}."
                )
        else:
            ttl = DEFAULT_SESSION_TTL_SECONDS

        cookie_secure = _parse_bool_env(source.get("SESSION_COOKIE_SECURE"), default=True)
        project_id = str(source.get("FIREBASE_PROJECT_ID") or "").strip()
        api_key = str(source.get("FIREBASE_API_KEY") or "").strip()
        auth_domain = str(source.get("FIREBASE_AUTH_DOMAIN") or "").strip()
        if not auth_domain and project_id:
            auth_domain = f"{project_id}.firebaseapp.com"
        app_id = str(source.get("FIREBASE_APP_ID") or "").strip()
        allowed = parse_allowed_emails(source.get("ALLOWED_EMAILS"))
        secret = str(source.get("SESSION_SECRET") or "")

        if mode == AUTH_MODE_FIREBASE:
            if not project_id:
                raise ValueError("Při AUTH_MODE=firebase je povinná proměnná FIREBASE_PROJECT_ID.")
            if not allowed:
                raise ValueError("Při AUTH_MODE=firebase musí být nastavena proměnná ALLOWED_EMAILS.")
            if len(secret) < MIN_SESSION_SECRET_LEN:
                raise ValueError(
                    f"Při AUTH_MODE=firebase musí mít SESSION_SECRET alespoň {MIN_SESSION_SECRET_LEN} znaků."
                )

        return cls(
            mode=mode,
            firebase_project_id=project_id,
            firebase_api_key=api_key,
            firebase_auth_domain=auth_domain,
            firebase_app_id=app_id,
            allowed_emails=allowed,
            session_secret=secret,
            session_ttl_seconds=ttl,
            cookie_secure=cookie_secure,
        )

    def public_config(self, session: SessionInfo | None = None) -> dict[str, Any]:
        """Vrátí pouze veřejná data bezpečná pro prohlížeč (nikdy nevrací tajemství ani whitelist)."""
        if self.mode != AUTH_MODE_FIREBASE:
            return {"mode": AUTH_MODE_NONE}
        return {
            "mode": AUTH_MODE_FIREBASE,
            "authenticated": session is not None,
            "email": session.email if session is not None else "",
            "firebase": {
                "apiKey": self.firebase_api_key,
                "authDomain": self.firebase_auth_domain,
                "projectId": self.firebase_project_id,
                "appId": self.firebase_app_id,
            },
        }


def sign_session(email: str, sub: str, config: AuthConfig, *, now: int | None = None) -> str:
    """Podepíše session payload pomocí HMAC-SHA256."""
    if not config.session_secret:
        raise ValueError("Chybí SESSION_SECRET pro podpis relace.")
    clean_email = str(email or "").strip().lower()
    clean_sub = str(sub or "").strip()
    if not clean_email or not clean_sub:
        raise ValueError("Pro podpis relace je potřeba email i sub.")
    issued_at = int(time.time() if now is None else now)
    payload = {
        "v": 1,
        "email": clean_email,
        "sub": clean_sub,
        "iat": issued_at,
        "exp": issued_at + config.session_ttl_seconds,
    }
    encoded_payload = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    sig = hmac.new(
        config.session_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64url_encode(sig)}"


def verify_session_token(
    token: str, config: AuthConfig, *, now: int | None = None
) -> SessionInfo | None:
    """Ověří podpis, platnost a whitelist e-mailů v session tokenu."""
    if not token or not isinstance(token, str) or len(token) > MAX_COOKIE_VALUE_LEN:
        return None
    if not config.session_secret or "." not in token:
        return None
    parts = token.split(".")
    if len(parts) != 2:
        return None
    encoded_payload, encoded_sig = parts
    if not encoded_payload or not encoded_sig:
        return None

    try:
        actual_sig = _b64url_decode(encoded_sig)
    except Exception:
        return None
    expected_sig = hmac.new(
        config.session_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None

    try:
        payload = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None

    email = str(payload.get("email") or "").strip().lower()
    sub = str(payload.get("sub") or "").strip()
    iat = payload.get("iat")
    exp = payload.get("exp")
    if (
        not email
        or not sub
        or not isinstance(iat, int)
        or not isinstance(exp, int)
        or isinstance(iat, bool)
        or isinstance(exp, bool)
    ):
        return None

    current_time = int(time.time() if now is None else now)
    if current_time >= exp or iat > current_time + 60:
        return None

    if config.mode == AUTH_MODE_FIREBASE and email not in config.allowed_emails:
        return None

    return SessionInfo(email=email, sub=sub, iat=iat, exp=exp)


def extract_cookie(cookie_header: str | None, name: str = SESSION_COOKIE_NAME) -> str | None:
    """Bezpečně vytáhne hodnotu konkrétní cookie z hlavičky Cookie bez selhání na cizích cookies."""
    if not cookie_header:
        return None
    for part in str(cookie_header).split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        k, v = piece.split("=", 1)
        if k.strip() == name:
            val = v.strip()
            if len(val) >= 2 and val.startswith('"') and val.endswith('"'):
                val = val[1:-1]
            return val or None
    return None


def get_session_from_headers(
    headers: Mapping[str, str], config: AuthConfig, *, now: int | None = None
) -> SessionInfo | None:
    """Načte a ověří session cookie z HTTP hlaviček požadavku."""
    cookie_header = headers.get("Cookie") if hasattr(headers, "get") else None
    token = extract_cookie(cookie_header, SESSION_COOKIE_NAME)
    if not token:
        return None
    return verify_session_token(token, config, now=now)


def build_set_cookie_header(
    token: str,
    *,
    max_age: int,
    secure: bool = True,
    name: str = SESSION_COOKIE_NAME,
) -> str:
    """Sestaví hlavičku Set-Cookie s příznaky HttpOnly, SameSite=Lax a volitelně Secure."""
    parts = [
        f"{name}={token}",
        "Path=/",
        f"Max-Age={max(0, int(max_age))}",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def build_clear_cookie_header(
    *,
    secure: bool = True,
    name: str = SESSION_COOKIE_NAME,
) -> str:
    """Sestaví hlavičku Set-Cookie pro okamžité smazání session cookie."""
    parts = [
        f"{name}=",
        "Path=/",
        "Max-Age=0",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _get_google_request() -> google_requests.Request:
    global _GOOGLE_REQUEST
    with _GOOGLE_REQ_LOCK:
        if _GOOGLE_REQUEST is None:
            _GOOGLE_REQUEST = google_requests.Request(session=requests.Session())
        return _GOOGLE_REQUEST


def verify_firebase_id_token(
    id_token: str,
    config: AuthConfig,
    *,
    verifier: Callable[[str, str], Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """Ověří Firebase ID token, kontroluje email_verified a whitelist povolených e-mailů."""
    token = str(id_token or "").strip()
    if not token or len(token) > MAX_ID_TOKEN_LEN:
        raise InvalidTokenError("Chybí nebo je neplatný Firebase token.")
    if not config.firebase_project_id:
        raise InvalidTokenError("Chybí konfigurace FIREBASE_PROJECT_ID.")

    try:
        if verifier is not None:
            claims = verifier(token, config.firebase_project_id)
        else:
            claims = google_id_token.verify_firebase_token(
                token,
                _get_google_request(),
                audience=config.firebase_project_id,
                clock_skew_in_seconds=10,
            )
    except InvalidTokenError:
        raise
    except (ValueError, google_auth_exceptions.GoogleAuthError) as exc:
        raise InvalidTokenError("Neplatný nebo vypršelý Firebase token.") from exc
    except Exception as exc:
        print(f"[archivni-prepis] Ověření Firebase tokenu selhalo: {exc}", file=sys.stderr)
        raise InvalidTokenError("Ověření tokenu selhalo.") from exc

    if not isinstance(claims, Mapping):
        raise InvalidTokenError("Neplatný formát ověřených údajů tokenu.")

    aud = str(claims.get("aud") or "")
    expected_iss = f"{_FIREBASE_ISSUER_PREFIX}{config.firebase_project_id}"
    iss = str(claims.get("iss") or "")
    sub = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    email_verified = claims.get("email_verified")

    if aud != config.firebase_project_id or iss != expected_iss or not sub:
        raise InvalidTokenError("Firebase token neodpovídá tomuto projektu.")
    if not email or email_verified is not True:
        raise InvalidTokenError("Účet nemá ověřenou e-mailovou adresu.")
    if email not in config.allowed_emails:
        raise EmailNotAllowedError("Tento účet nemá oprávnění pro přístup k archivu.")

    return {
        "email": email,
        "sub": sub,
        "name": str(claims.get("name") or "").strip(),
    }


def daily_limit_from_env(
    env: Mapping[str, str] | None = None,
    *,
    auth_mode: str = AUTH_MODE_NONE,
) -> int:
    """Načte denní limit dotazů pro POST /api/ask (0 = bez limitu)."""
    source = os.environ if env is None else env
    raw = str(source.get("ASK_DAILY_LIMIT") or "").strip()
    if not raw:
        return DEFAULT_CLOUD_ASK_DAILY_LIMIT if auth_mode == AUTH_MODE_FIREBASE else 0
    try:
        limit = int(raw)
    except ValueError as exc:
        raise ValueError(f"Neplatný ASK_DAILY_LIMIT: {raw!r}") from exc
    if limit < 0:
        raise ValueError("ASK_DAILY_LIMIT nesmí být záporné číslo.")
    return limit


class DailyAskLimiter:
    """Bezpečný denní limit pro dotazy na POST /api/ask (resetuje se každý UTC den)."""

    def __init__(self, daily_limit: int, *, clock: Callable[[], str] | None = None):
        if daily_limit < 0:
            raise ValueError("daily_limit nesmí být záporný.")
        self.daily_limit = int(daily_limit)
        self._clock = clock or (lambda: datetime.now(timezone.utc).date().isoformat())
        self._lock = threading.Lock()
        self._current_day = self._clock()
        self._used = 0

    def _roll_day_locked(self) -> str:
        today = self._clock()
        if today != self._current_day:
            self._current_day = today
            self._used = 0
        return today

    def _snapshot_locked(self, day: str) -> dict[str, Any]:
        if self.daily_limit <= 0:
            return {"limit": 0, "used": 0, "remaining": None, "date": day}
        remaining = max(0, self.daily_limit - self._used)
        return {
            "limit": self.daily_limit,
            "used": self._used,
            "remaining": remaining,
            "date": day,
        }

    def try_acquire(self) -> tuple[bool, dict[str, Any]]:
        """Zkusí odečíst jeden dotaz z denního limitu; vrátí (povoleno, stav_limitu)."""
        with self._lock:
            day = self._roll_day_locked()
            if self.daily_limit <= 0:
                return True, self._snapshot_locked(day)
            if self._used >= self.daily_limit:
                return False, self._snapshot_locked(day)
            self._used += 1
            return True, self._snapshot_locked(day)

    def refund(self, day: str) -> None:
        """Vrátí nevyčerpaný pokus zpět při chybě backendu, pokud je stále týž den."""
        with self._lock:
            today = self._roll_day_locked()
            if self.daily_limit > 0 and day == today and self._used > 0:
                self._used -= 1

    def status(self) -> dict[str, Any]:
        """Vrátí aktuální stav denní kvóty bez čerpání."""
        with self._lock:
            day = self._roll_day_locked()
            return self._snapshot_locked(day)
