import binascii
import os
import re
import time
from base64 import b64decode
from dataclasses import dataclass
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError


PASSWORD_HASHER = PasswordHasher()
ISSUER = "dispatch"
ACCESS_AUDIENCE = "dispatch-api"
TRACKING_AUDIENCE = "dispatch-tracking"
TRACKING_TTL_SECONDS = 300


@dataclass(frozen=True)
class AuthSettings:
    secret: bytes
    access_ttl_seconds: int
    production: bool


def auth_settings() -> AuthSettings:
    value = os.getenv("AUTH_JWT_SECRET", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise ValueError("AUTH_JWT_SECRET must be 32 random bytes encoded with secrets.token_urlsafe(32)")
    try:
        secret = b64decode(value + "=", altchars=b"-_", validate=True)
    except binascii.Error:
        raise ValueError("AUTH_JWT_SECRET is not valid base64url") from None
    if len(set(secret)) < 12:
        raise ValueError("AUTH_JWT_SECRET must be generated from random bytes")
    ttl = int(os.getenv("AUTH_ACCESS_TTL_SECONDS", "900"))
    if not 60 <= ttl <= 3600:
        raise ValueError("AUTH_ACCESS_TTL_SECONDS must be between 60 and 3600")
    mode = os.getenv("DISPATCH_ENV", "local")
    if mode not in {"local", "production"}:
        raise ValueError("DISPATCH_ENV must be local or production")
    return AuthSettings(secret, ttl, mode == "production")


def issue_token(
    settings: AuthSettings, account_id: UUID, *, tracking_order_id: int | None = None,
    access_expires: int | None = None,
) -> tuple[str, int]:
    now = int(time.time())
    ttl = settings.access_ttl_seconds
    claims = {"sub": str(account_id), "iat": now, "iss": ISSUER, "aud": ACCESS_AUDIENCE}
    if tracking_order_id is not None:
        claims.update(aud=TRACKING_AUDIENCE, order_id=str(tracking_order_id))
        if access_expires is None:
            raise ValueError("Tracking token requires the access token expiration")
        ttl = min(TRACKING_TTL_SECONDS, access_expires - now)
    claims["exp"] = now + ttl
    return jwt.encode(claims, settings.secret, algorithm="HS256"), ttl


def read_token(settings: AuthSettings, token: str, *, tracking_order_id: int | None = None) -> tuple[UUID, int]:
    audience = ACCESS_AUDIENCE if tracking_order_id is None else TRACKING_AUDIENCE
    claims = jwt.decode(
        token, settings.secret, algorithms=["HS256"], issuer=ISSUER, audience=audience,
        options={"require": ["sub", "iat", "exp", "iss", "aud"], "strict_aud": True},
    )
    if type(claims["iat"]) is not int or type(claims["exp"]) is not int or claims["exp"] <= time.time():
        raise jwt.InvalidTokenError("Invalid expiration")
    if tracking_order_id is not None and claims.get("order_id") != str(tracking_order_id):
        raise jwt.InvalidTokenError("Wrong tracking order")
    return UUID(claims["sub"]), claims["exp"]


def verify_password(encoded: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False
