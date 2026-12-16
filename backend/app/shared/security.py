"""认证：pbkdf2 密码哈希（零外部依赖）+ PyJWT。契约 9.5：JWT 12h。"""
import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Header

from .config import settings
from .errors import ApiError

_ITER = 100_000


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, _ITER)
    return "pbkdf2$" + str(_ITER) + "$" + salt.hex() + "$" + dk.hex()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def create_token(user: dict) -> str:
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "role": user["role"],
        "agent_id": user.get("agent_id"),
        "exp": datetime.now(timezone.utc) + timedelta(hours=settings.JWT_EXPIRE_HOURS),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise ApiError(40101, "token 已过期，请重新登录")
    except jwt.InvalidTokenError:
        raise ApiError(40101)


async def current_user(authorization: str = Header(default="")) -> dict:
    if not authorization.startswith("Bearer "):
        raise ApiError(40101, "缺少 Bearer token")
    return decode_token(authorization[7:])


def user_from_token_param(token: str) -> dict:
    """WS 握手用（token 在查询参数里）。"""
    if not token:
        raise ApiError(40101, "缺少 token")
    return decode_token(token)
