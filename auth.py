"""
Authentication: prescriber accounts, password hashing and session cookies.

Design notes
  - Passwords are hashed with Argon2id (argon2-cffi), never anything hand-made.
  - The cookie holds a random 32-byte token; the database stores only its
    SHA-256. A stolen database dump therefore yields no usable sessions.
  - The cookie is HttpOnly + SameSite=Lax, and Secure in production.
  - Every API route depends on current_user. A closed demo can set
    ARPA_AUTH_DISABLED=true, which config.enforce() refuses in production.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

import config
from db import get_conn

logger = logging.getLogger("arpa.auth")
router = APIRouter()

COOKIE_NAME = "arpa_session"
_hasher = PasswordHasher()

# The anonymous identity used only when ARPA_AUTH_DISABLED is set.
DEMO_USER = {
    "user_id": "demo",
    "clinic_id": None,
    "email": "demo@local",
    "full_name": "Demo user",
    "role": "prescriber",
}


def hash_password(raw: str) -> str:
    return _hasher.hash(raw)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class LoginRequest(BaseModel):
    # Deliberately a plain str, not pydantic's EmailStr: that pulls in the
    # email-validator package, and strict RFC validation of an address we only
    # ever use as a lookup key buys nothing here.
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=8, max_length=256)

    @field_validator("email")
    @classmethod
    def _looks_like_an_address(cls, v: str) -> str:
        v = v.strip()
        if "@" not in v or v.startswith("@") or v.endswith("@") or " " in v:
            raise ValueError("Enter a valid email address.")
        return v


def _lookup_session(token: str) -> dict | None:
    digest = _token_digest(token)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.user_id, u.clinic_id, u.email, u.full_name, u.role
                  FROM app_sessions s
                  JOIN app_users u ON u.user_id = s.user_id
                 WHERE s.session_id = %s
                   AND s.revoked_at IS NULL
                   AND s.expires_at > NOW()
                   AND u.is_active
                """,
                (digest,),
            )
            row = cur.fetchone()
    if not row:
        return None
    return {
        "user_id": row[0],
        "clinic_id": row[1],
        "email": row[2],
        "full_name": row[3],
        "role": row[4],
    }


def current_user(arpa_session: str | None = Cookie(default=None, alias=COOKIE_NAME)) -> dict:
    """FastAPI dependency. Raises 401 when there is no valid session."""
    if config.AUTH_DISABLED:
        return DEMO_USER
    if not arpa_session:
        raise HTTPException(status_code=401, detail="Not signed in.")
    user = _lookup_session(arpa_session)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")
    return user


@router.post("/api/auth/login")
def login(body: LoginRequest, request: Request, response: Response):
    email = body.email.strip().lower()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, password_hash, is_active
                  FROM app_users
                 WHERE LOWER(email) = %s
                """,
                (email,),
            )
            row = cur.fetchone()

    # Same message and roughly the same work for every failure, so the response
    # does not reveal whether an account exists.
    invalid = HTTPException(status_code=401, detail="Email or password is incorrect.")
    if not row:
        _hasher.hash("timing-equaliser")
        raise invalid
    user_id, password_hash, is_active = row
    try:
        _hasher.verify(password_hash, body.password)
    except (VerifyMismatchError, InvalidHashError):
        logger.info("failed login for %s", email)
        raise invalid
    if not is_active:
        raise HTTPException(status_code=403, detail="This account is disabled.")

    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=config.SESSION_HOURS)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_sessions (session_id, user_id, expires_at, user_agent)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    _token_digest(token),
                    user_id,
                    expires,
                    (request.headers.get("user-agent") or "")[:300],
                ),
            )
            cur.execute(
                "UPDATE app_users SET last_login_at = NOW() WHERE user_id = %s", (user_id,)
            )
            # Opportunistic cleanup; keeps the table from growing without bound.
            cur.execute("DELETE FROM app_sessions WHERE expires_at < NOW() - INTERVAL '30 days'")

    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=config.SESSION_HOURS * 3600,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    logger.info("login ok user_id=%s", user_id)
    return {"ok": True}


@router.post("/api/auth/logout")
def logout(
    response: Response,
    arpa_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
):
    if arpa_session:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE app_sessions SET revoked_at = NOW() WHERE session_id = %s",
                    (_token_digest(arpa_session),),
                )
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/api/auth/me")
def whoami(user: dict = Depends(current_user)):
    return {
        "user_id": user["user_id"],
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user["role"],
        "clinic_id": user.get("clinic_id"),
        "auth_disabled": config.AUTH_DISABLED,
    }


def create_user(email: str, full_name: str, password: str, role: str = "prescriber",
                clinic_id: str | None = None) -> str:
    """Used by scripts/create_user.py. Returns the new user_id."""
    user_id = uuid.uuid4().hex[:16]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_users (user_id, clinic_id, email, full_name, password_hash, role)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (user_id, clinic_id, email.strip().lower(), full_name.strip(),
                 hash_password(password), role),
            )
    return user_id
