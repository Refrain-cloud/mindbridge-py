import base64
import hashlib
import hmac
import secrets
import threading
import time
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import UserAccount


PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 260_000
PBKDF2_SALT_BYTES = 16
PBKDF2_DKLEN = 32


def _pbkdf2(password: str, salt: bytes, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=PBKDF2_DKLEN)
    return base64.b64encode(digest).decode("ascii")


def hash_password(password: str) -> str:
    """Hash a password with a per-user salt using PBKDF2-HMAC-SHA256."""
    salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
    encoded = _pbkdf2(password, salt, PBKDF2_ITERATIONS)
    return f"{PBKDF2_ALGORITHM}${PBKDF2_ITERATIONS}${salt.hex()}${encoded}"


def _legacy_sha256(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def password_needs_rehash(hashed: str) -> bool:
    return not (hashed or "").startswith(f"{PBKDF2_ALGORITHM}$")


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    if hashed.startswith(f"{PBKDF2_ALGORITHM}$"):
        try:
            _, iterations, salt_hex, expected = hashed.split("$", 3)
            actual = _pbkdf2(password, bytes.fromhex(salt_hex), int(iterations))
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(actual, expected)
    # Backward compatibility with rows created before salted hashing.
    return hmac.compare_digest(_legacy_sha256(password), hashed)


class LoginRateLimiter:
    """Small in-process guard against credential stuffing on the Basic Auth gate."""

    def __init__(self, attempts: int, window_seconds: int):
        self.attempts = max(1, int(attempts))
        self.window = max(1, int(window_seconds))
        self._events: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            events = [item for item in self._events.get(key, []) if now - item < self.window]
            self._events[key] = events
            if len(events) < self.attempts:
                return 0
            return max(1, int(self.window - (now - events[0])))

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            events = [item for item in self._events.get(key, []) if now - item < self.window]
            events.append(now)
            self._events[key] = events
            if len(self._events) > 10_000:
                self._events = {name: values for name, values in self._events.items() if values}

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


_AUTH_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_AUTH_CACHE_LOCK = threading.Lock()
_AUTH_CACHE_SECONDS = 60.0


def _password_fingerprint(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _cached_verify(username: str, password: str, password_hash: str) -> bool:
    """Avoid running PBKDF2 on every Basic-auth request.

    The cache key contains a SHA-256 fingerprint of the supplied password, not
    the plaintext, and is bound to the current password hash so a password
    change invalidates it immediately.
    """
    key = (username.lower(), _password_fingerprint(password))
    now = time.monotonic()
    with _AUTH_CACHE_LOCK:
        cached = _AUTH_CACHE.get(key)
        if cached is not None and cached[0] > now and cached[1] == password_hash:
            return True
        if cached is not None and cached[0] <= now:
            _AUTH_CACHE.pop(key, None)
    if not verify_password(password, password_hash):
        return False
    with _AUTH_CACHE_LOCK:
        if len(_AUTH_CACHE) > 10_000:
            _AUTH_CACHE.clear()
        _AUTH_CACHE[key] = (now + _AUTH_CACHE_SECONDS, password_hash)
    return True


def reset_auth_cache() -> None:
    with _AUTH_CACHE_LOCK:
        _AUTH_CACHE.clear()


_limiter: LoginRateLimiter | None = None


def _login_limiter() -> LoginRateLimiter:
    global _limiter
    if _limiter is None:
        settings = get_settings()
        _limiter = LoginRateLimiter(settings.login_rate_limit_attempts, settings.login_rate_limit_window_seconds)
    return _limiter


def _client_key(request: Request, username: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}:{username.lower()}"


def _credentials(request: Request) -> tuple[str, str]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Missing Basic authorization",
            headers={"WWW-Authenticate": 'Basic realm="MindBridge"'},
        )
    try:
        decoded = base64.b64decode(header.split(" ", 1)[1]).decode("utf-8")
        username, password = decoded.split(":", 1)
        return username, password
    except Exception as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid Basic authorization",
            headers={"WWW-Authenticate": 'Basic realm="MindBridge"'},
        ) from exc


def current_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> UserAccount:
    username, password = _credentials(request)
    limiter = _login_limiter()
    key = _client_key(request, username)
    retry_after = limiter.retry_after(key)
    if retry_after:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed login attempts; please retry later.",
            headers={"Retry-After": str(retry_after)},
        )

    user = db.query(UserAccount).filter(UserAccount.username == username).first()
    if user is None or not _cached_verify(username, password, user.password_hash):
        limiter.record_failure(key)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Bad credentials",
            headers={"WWW-Authenticate": 'Basic realm="MindBridge"'},
        )

    limiter.reset(key)
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.add(user)
        db.commit()
    return user


def require_admin(user: Annotated[UserAccount, Depends(current_user)]) -> UserAccount:
    if "ROLE_ADMIN" not in user.roles:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin role required")
    return user
