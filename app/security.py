import os
import secrets
import time
import uuid
import bcrypt
import jwt
from fastapi import HTTPException

SECRET = os.environ.get("SECRET_KEY") or ""
if len(SECRET) < 32:
    if os.environ.get("ENVIRONMENT", "dev") != "dev":
        raise RuntimeError("Set SECRET_KEY (32+ characters) in .env")
    SECRET = secrets.token_urlsafe(48)  # dev only: logins reset on every restart
MINUTES = int(os.environ.get("TOKEN_MINUTES", "480"))

_revoked: dict[str, float] = {}


def hash_pw(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def check_pw(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode()[:72], h.encode())
    except ValueError:
        return False


def token(uid: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": uid, "jti": uuid.uuid4().hex, "iat": now, "exp": now + MINUTES * 60},
        SECRET,
        algorithm="HS256",
    )


def decode_payload(t: str) -> dict | None:
    try:
        payload = jwt.decode(t, SECRET, algorithms=["HS256"])
        jti = payload.get("jti")
        if jti and is_revoked(jti):
            return None
        return payload
    except jwt.PyJWTError:
        return None


def decode(t: str) -> str | None:
    p = decode_payload(t)
    return p.get("sub") if p else None


def revoke_token(jti: str, exp: float) -> None:
    now = time.time()
    for k, v in list(_revoked.items()):
        if v < now:
            _revoked.pop(k, None)
    _revoked[jti] = float(exp)


def is_revoked(jti: str) -> bool:
    exp = _revoked.get(jti)
    if exp is None:
        return False
    if exp < time.time():
        _revoked.pop(jti, None)
        return False
    return True


_fails: dict[tuple[str, str], list[float]] = {}


def check_attempts(k) -> None:
    now = time.time()
    _fails[k] = [t for t in _fails.get(k, []) if now - t < 900]
    if len(_fails[k]) >= 5:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")


def fail(k) -> None:
    _fails.setdefault(k, []).append(time.time())


def reset(k) -> None:
    _fails.pop(k, None)
