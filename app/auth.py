import hashlib
import hmac
import os
import time
from typing import Literal

import asyncpg
import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app import config, db, ratelimit
from app.errors import AppError

router = APIRouter(prefix="/api/auth", tags=["auth"])
bearer = HTTPBearer(auto_error=False)


def make_token(user_id, role: str) -> str:
    claims = {"sub": str(user_id), "role": role, "exp": int(time.time()) + 7 * 86400}
    return jwt.encode(claims, config.JWT_SECRET, algorithm="HS256")


def decode_token(token: str | None) -> dict:
    if not token:
        raise AppError(401, "UNAUTHORIZED", "Missing bearer token")
    try:
        return jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise AppError(401, "UNAUTHORIZED", "Invalid or expired token")


def require(*roles: str):
    """Dependency: valid token AND one of the given roles."""
    def check(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
        user = decode_token(cred.credentials if cred else None)
        if user["role"] not in roles:
            raise AppError(403, "FORBIDDEN", "Your role cannot do this")
        return user
    return check


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


class Login(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=100)


class Register(Login):
    role: Literal["customer", "restaurant", "rider"]  # admins cannot self-register


@router.post("/register", status_code=201)
async def register(body: Register, request: Request):
    await ratelimit.hit(f"register:{ratelimit.client_ip(request)}", 10)
    capacity = 2 if body.role == "rider" else 0
    try:
        user_id = await db.pool.fetchval(
            "INSERT INTO users (role, email, password_hash, capacity) VALUES ($1,$2,$3,$4) RETURNING id",
            body.role, body.email.lower(), hash_password(body.password), capacity)
    except asyncpg.UniqueViolationError:
        raise AppError(409, "EMAIL_TAKEN", "Email already registered")
    return {"id": str(user_id), "token": make_token(user_id, body.role)}


@router.post("/login")
async def login(body: Login, request: Request):
    await ratelimit.hit(f"login:{ratelimit.client_ip(request)}", 10)  # slows password guessing
    user = await db.pool.fetchrow(
        "SELECT id, role, password_hash FROM users WHERE email=$1", body.email.lower())
    if not user or not check_password(body.password, user["password_hash"]):
        raise AppError(401, "BAD_CREDENTIALS", "Wrong email or password")
    return {"id": str(user["id"]), "token": make_token(user["id"], user["role"])}


async def seed_admin() -> None:
    """Admins cannot self-register. Set ADMIN_EMAIL and ADMIN_PASSWORD to create one at startup."""
    if config.ADMIN_EMAIL and config.ADMIN_PASSWORD:
        await db.pool.execute(
            "INSERT INTO users (role, email, password_hash) VALUES ('admin', $1, $2) "
            "ON CONFLICT (email) DO UPDATE SET role = 'admin', password_hash = EXCLUDED.password_hash",
            config.ADMIN_EMAIL.lower(), hash_password(config.ADMIN_PASSWORD))
