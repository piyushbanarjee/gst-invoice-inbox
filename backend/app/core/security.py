from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import logging
import os
import time
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
import jwt
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.entities import Client, ClientMembership, User, UserRole

JWT_ALGORITHM = "HS256"
DEFAULT_DEV_SECRET = "dev-only-gst-inbox-secret-change-in-production"
logger = logging.getLogger(__name__)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


MIN_JWT_SECRET_LENGTH = 32
MIN_PASSWORD_LENGTH = 10
_login_failures: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def validate_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "").strip()
    if not secret or secret == DEFAULT_DEV_SECRET or len(secret) < MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET must be set to a strong non-default value "
            f"(at least {MIN_JWT_SECRET_LENGTH} characters)."
        )
    return secret


def _jwt_secret() -> str:
    return validate_jwt_secret()


def _login_rate_limits() -> tuple[int, int]:
    try:
        max_attempts = max(1, int(os.getenv("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "5")))
    except ValueError:
        max_attempts = 5
    try:
        window_seconds = max(1, int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "60")))
    except ValueError:
        window_seconds = 60
    return max_attempts, window_seconds


def _prune_attempts(key: tuple[str, str], window_seconds: int, now: float) -> deque[float]:
    bucket = _login_failures[key]
    cutoff = now - window_seconds
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    return bucket


def check_login_rate_limit(client_ip: str, email: str) -> None:
    max_attempts, window_seconds = _login_rate_limits()
    now = time.monotonic()
    bucket = _prune_attempts((client_ip, email), window_seconds, now)
    if len(bucket) >= max_attempts:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait and try again.",
        )


def record_login_failure(client_ip: str, email: str) -> None:
    _max_attempts, window_seconds = _login_rate_limits()
    now = time.monotonic()
    bucket = _prune_attempts((client_ip, email), window_seconds, now)
    bucket.append(now)


def clear_login_failures(client_ip: str, email: str) -> None:
    _login_failures.pop((client_ip, email), None)


def reset_login_rate_limits() -> None:
    _login_failures.clear()


def _jwt_expire_hours() -> int:
    try:
        return int(os.getenv("JWT_EXPIRE_HOURS", "24"))
    except ValueError:
        return 24


def hash_password(password: str) -> str:
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > 72:
        raise ValueError("Passwords must be at most 72 UTF-8 bytes.")
    return bcrypt.hashpw(password_bytes, bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"), password_hash.encode("utf-8")
        )
    except ValueError:
        return False


def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "role": user.role.value,
        "iat": now,
        "exp": now + timedelta(hours=_jwt_expire_hours()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    session: Session = Depends(get_session),
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired authentication token.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub", ""))
    except (jwt.PyJWTError, ValueError, TypeError):
        raise credentials_error

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        raise credentials_error
    if user.must_change_password and request.url.path not in {
        "/api/auth/me",
        "/api/auth/change-password",
    }:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Change your password before using the application.",
        )
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access is required for this action.",
        )
    return current_user


def get_accessible_client_ids(user: User, session: Session) -> Optional[list[int]]:
    """Return None for admin (all clients), or explicit client ID list for staff."""
    if user.role == UserRole.ADMIN:
        return None
    memberships = session.exec(
        select(ClientMembership.client_id).where(ClientMembership.user_id == user.id)
    ).all()
    return list(memberships)


def require_client_access(
    client_id: int, user: User, session: Session
) -> Client:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {client_id} not found.",
        )
    if user.role == UserRole.ADMIN:
        return client

    membership = session.exec(
        select(ClientMembership).where(
            ClientMembership.user_id == user.id,
            ClientMembership.client_id == client_id,
        )
    ).first()
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this client.",
        )
    return client
