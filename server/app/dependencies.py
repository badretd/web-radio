import uuid
from dataclasses import dataclass

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .errors import ApiError
from .models import Device, LoginSession, Membership, Role, User, UserStatus, utcnow
from .security import TokenManager


bearer = HTTPBearer(auto_error=False)
token_manager = TokenManager(get_settings())


@dataclass(frozen=True)
class Principal:
    user: User
    session_id: uuid.UUID
    device_id: uuid.UUID


def current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> Principal:
    if credentials is None:
        raise ApiError(401, "authentication_required", "Authentication is required")
    try:
        claims = token_manager.decode_access_token(credentials.credentials)
        user_id = uuid.UUID(claims["sub"])
        session_id = uuid.UUID(claims["session_id"])
        device_id = uuid.UUID(claims["device_id"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise ApiError(401, "invalid_token", "The access token is invalid or expired") from None
    user = db.get(User, user_id)
    if user is None or user.status != UserStatus.active:
        raise ApiError(401, "invalid_token", "The access token is invalid or expired")
    session = db.get(LoginSession, session_id)
    device = db.get(Device, device_id)
    now = utcnow()
    expired = session is not None and session.expires_at.replace(tzinfo=now.tzinfo) <= now
    if (session is None or session.user_id != user.id or session.device_id != device_id or
            session.revoked_at is not None or expired or device is None or
            device.user_id != user.id or device.revoked_at is not None):
        raise ApiError(401, "invalid_token", "The access token is invalid or expired")
    return Principal(user, session_id, device_id)


ROLE_LEVEL = {Role.listener: 0, Role.scheduler: 1, Role.admin: 2, Role.owner: 3}


def require_station_role(
    db: Session, station_id: uuid.UUID, user_id: uuid.UUID, minimum: Role
) -> Membership:
    membership = db.scalar(
        select(Membership).where(
            Membership.station_id == station_id, Membership.user_id == user_id
        )
    )
    # Deliberately use the same response for a missing station and missing membership.
    if membership is None or ROLE_LEVEL[membership.role] < ROLE_LEVEL[minimum]:
        raise ApiError(404, "station_not_found", "Station not found")
    return membership
