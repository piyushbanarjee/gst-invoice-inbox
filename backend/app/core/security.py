from datetime import datetime, timedelta, timezone
import os
import logging
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
import jwt
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.entities import Client, ClientMembership, User, UserRole

JWT_ALGORITHM = "HS256"
DEFAULT_DEV_SECRET = "dev-only-gst-inbox-secret-change-in-production"
logger = logging.getLogger(__name__)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def _jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", DEFAULT_DEV_SECRET)
    if secret == DEFAULT_DEV_SECRET and os.getenv("SEED_ON_STARTUP", "true").lower() == "false":
        logger.warning("JWT_SECRET is using the default development secret while SEED_ON_STARTUP=false.")
    return secret


def _jwt_expire_hours() -> int:
    try:
        return int(os.getenv("JWT_EXPIRE_HOURS", "24"))
    except ValueError:
        return 24


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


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
