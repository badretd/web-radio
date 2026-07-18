import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Cookie, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .db import get_db
from .dependencies import Principal, current_principal, require_station_role, token_manager
from .errors import ApiError
from .models import (
    Device,
    Invitation,
    LoginSession,
    Membership,
    Role,
    Station,
    User,
    utcnow,
)
from .rate_limit import FixedWindowLimiter
from .schemas import (
    DeviceView,
    InvitationAccept,
    InvitationCreate,
    InvitationView,
    LoginRequest,
    MeResponse,
    MembershipView,
    RefreshRequest,
    RegisterRequest,
    StationCreate,
    StationView,
    TokenResponse,
    UserView,
    CatalogImportPreview,
    CatalogImportRequest,
    CatalogManifest,
    CatalogPublishResponse,
    ManifestAsset,
)
from .security import hash_password, keyed_token_hash, new_opaque_token, normalize_email, verify_password
from .services import audit, latest_catalog, preview_catalog, publish_catalog, revoke_device, rotate_refresh_token, token_pair


router = APIRouter(prefix="/api/v1")
settings = get_settings()
login_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)
accept_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)


def token_response(access: str, refresh: str, settings: Settings) -> TokenResponse:
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_minutes * 60,
    )


def set_refresh_cookie(response: Response, refresh: str, settings: Settings) -> None:
    response.set_cookie(
        "refresh_token",
        refresh,
        max_age=settings.refresh_token_days * 86400,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
        path="/api/v1/auth",
    )


@router.post("/auth/register", response_model=UserView, status_code=201)
def register(body: RegisterRequest, db: Session = Depends(get_db)) -> User:
    user = User(email=normalize_email(body.email), password_hash=hash_password(body.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "account_exists", "An account with this email already exists") from None
    db.refresh(user)
    return user


@router.post("/auth/login", response_model=TokenResponse)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
) -> TokenResponse:
    email = normalize_email(body.email)
    client_ip = request.client.host if request.client else "unknown"
    if not login_limiter.allow(f"ip:{client_ip}") or not login_limiter.allow(f"account:{email}"):
        raise ApiError(429, "login_throttled", "Login is temporarily unavailable")
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(user.password_hash if user else None, body.password):
        raise ApiError(401, "invalid_credentials", "Email or password is incorrect")
    device = Device(user_id=user.id, label=body.device_label, platform=body.platform, last_seen_at=utcnow())
    db.add(device)
    db.flush()
    session = LoginSession(
        user_id=user.id,
        device_id=device.id,
        expires_at=utcnow() + timedelta(days=app_settings.refresh_token_days),
    )
    db.add(session)
    db.flush()
    access, refresh = token_pair(db, session, app_settings, token_manager)
    audit(db, "auth.login", "session", actor_user_id=user.id, target_id=session.id)
    db.commit()
    set_refresh_cookie(response, refresh, app_settings)
    return token_response(access, refresh, app_settings)


@router.post("/auth/refresh", response_model=TokenResponse)
def refresh(
    body: RefreshRequest,
    request: Request,
    response: Response,
    refresh_cookie: str | None = Cookie(default=None, alias="refresh_token"),
    db: Session = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
) -> TokenResponse:
    raw = body.refresh_token or refresh_cookie
    if not raw:
        raise ApiError(401, "invalid_refresh_token", "The refresh token is invalid")
    if body.refresh_token is None:
        origin = request.headers.get("origin")
        if origin is None or origin not in app_settings.allowed_origins:
            raise ApiError(403, "csrf_check_failed", "The request origin is not allowed")
    access, rotated = rotate_refresh_token(db, raw, app_settings, token_manager)
    set_refresh_cookie(response, rotated, app_settings)
    return token_response(access, rotated, app_settings)


@router.post("/auth/logout", status_code=204)
def logout(
    response: Response,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> None:
    session = db.get(LoginSession, principal.session_id)
    if session and session.user_id == principal.user.id and session.revoked_at is None:
        session.revoked_at = utcnow()
        audit(db, "auth.logout", "session", actor_user_id=principal.user.id, target_id=session.id)
        db.commit()
    response.delete_cookie("refresh_token", path="/api/v1/auth")


@router.get("/me", response_model=MeResponse)
def me(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> MeResponse:
    rows = db.execute(
        select(Membership, Station)
        .join(Station, Membership.station_id == Station.id)
        .where(Membership.user_id == principal.user.id)
    ).all()
    devices = db.scalars(select(Device).where(Device.user_id == principal.user.id)).all()
    return MeResponse(
        user=UserView.model_validate(principal.user),
        memberships=[MembershipView(station_id=s.id, station_name=s.name, role=m.role) for m, s in rows],
        devices=[DeviceView.model_validate(device) for device in devices],
    )


@router.delete("/me/sessions/{session_id}", status_code=204)
def revoke_session(
    session_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> None:
    session = db.scalar(
        select(LoginSession).where(LoginSession.id == session_id, LoginSession.user_id == principal.user.id)
    )
    if session is None:
        raise ApiError(404, "session_not_found", "Session not found")
    session.revoked_at = utcnow()
    audit(db, "session.revoked", "session", actor_user_id=principal.user.id, target_id=session.id)
    db.commit()


@router.delete("/me/devices/{device_id}", status_code=204)
def remove_device(
    device_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> None:
    device = db.scalar(select(Device).where(Device.id == device_id, Device.user_id == principal.user.id))
    if device is None:
        raise ApiError(404, "device_not_found", "Device not found")
    revoke_device(db, device, principal.user.id)
    db.commit()


@router.post("/stations", response_model=StationView, status_code=201)
def create_station(
    body: StationCreate,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> StationView:
    try:
        ZoneInfo(body.timezone)
    except ZoneInfoNotFoundError:
        raise ApiError(422, "invalid_timezone", "Timezone must be a valid IANA name") from None
    station = Station(
        name=body.name.strip(), timezone=body.timezone, owner_user_id=principal.user.id, retention_days=body.retention_days
    )
    db.add(station)
    db.flush()
    db.add(Membership(station_id=station.id, user_id=principal.user.id, role=Role.owner))
    audit(db, "station.created", "station", actor_user_id=principal.user.id, station_id=station.id, target_id=station.id)
    db.commit()
    db.refresh(station)
    return StationView.model_validate(station).model_copy(update={"role": Role.owner})


@router.get("/stations/{station_id}", response_model=StationView)
def get_station(
    station_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> StationView:
    membership = require_station_role(db, station_id, principal.user.id, Role.listener)
    station = db.get(Station, station_id)
    return StationView.model_validate(station).model_copy(update={"role": membership.role})


@router.post("/stations/{station_id}/invitations", response_model=InvitationView, status_code=201)
def invite(
    station_id: uuid.UUID,
    body: InvitationCreate,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
) -> InvitationView:
    membership = require_station_role(db, station_id, principal.user.id, Role.admin)
    if body.role == Role.owner or (body.role == Role.admin and membership.role != Role.owner):
        raise ApiError(403, "role_not_assignable", "You cannot invite a member with that role")
    raw = new_opaque_token()
    invitation = Invitation(
        station_id=station_id,
        role=body.role,
        token_hash=keyed_token_hash(raw, app_settings.refresh_hash_key),
        expires_at=utcnow() + timedelta(hours=app_settings.invitation_hours),
        invited_by=principal.user.id,
    )
    db.add(invitation)
    db.flush()
    audit(db, "invitation.created", "invitation", actor_user_id=principal.user.id, station_id=station_id, target_id=invitation.id, details={"role": body.role.value})
    db.commit()
    return InvitationView(id=invitation.id, station_id=station_id, role=body.role, expires_at=invitation.expires_at, token=raw)


@router.post("/invitations/accept", response_model=StationView)
def accept_invitation(
    body: InvitationAccept,
    request: Request,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
) -> StationView:
    client_ip = request.client.host if request.client else "unknown"
    if not accept_limiter.allow(client_ip):
        raise ApiError(429, "invitation_throttled", "Invitation acceptance is temporarily unavailable")
    invitation = db.scalar(
        select(Invitation).where(Invitation.token_hash == keyed_token_hash(body.token, app_settings.refresh_hash_key))
    )
    now = utcnow()
    if invitation is None or invitation.accepted_at is not None or invitation.expires_at.replace(tzinfo=now.tzinfo) <= now:
        raise ApiError(400, "invalid_invitation", "The invitation is invalid or expired")
    existing = db.scalar(select(Membership).where(Membership.station_id == invitation.station_id, Membership.user_id == principal.user.id))
    if existing:
        raise ApiError(409, "already_a_member", "The account is already a station member")
    invitation.accepted_at = now
    db.add(Membership(station_id=invitation.station_id, user_id=principal.user.id, role=invitation.role))
    audit(db, "invitation.accepted", "invitation", actor_user_id=principal.user.id, station_id=invitation.station_id, target_id=invitation.id)
    db.commit()
    station = db.get(Station, invitation.station_id)
    return StationView.model_validate(station).model_copy(update={"role": invitation.role})


@router.post("/stations/{station_id}/catalog/imports:preview", response_model=CatalogImportPreview)
def catalog_import_preview(
    station_id: uuid.UUID,
    body: CatalogImportRequest,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> CatalogImportPreview:
    require_station_role(db, station_id, principal.user.id, Role.admin)
    return CatalogImportPreview.model_validate(preview_catalog(db, station_id, body.assets))


@router.post("/stations/{station_id}/catalog/imports:publish", response_model=CatalogPublishResponse, status_code=201)
def catalog_import_publish(
    station_id: uuid.UUID,
    body: CatalogImportRequest,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> CatalogPublishResponse:
    require_station_role(db, station_id, principal.user.id, Role.admin)
    catalog = publish_catalog(db, station_id, principal.user.id, body.assets)
    return CatalogPublishResponse(version=catalog.version, published_at=catalog.published_at, asset_count=len(catalog.entries))


@router.get("/stations/{station_id}/catalog/manifest", response_model=CatalogManifest)
def catalog_manifest(
    station_id: uuid.UUID,
    request: Request,
    response: Response,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> CatalogManifest | Response:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    catalog = latest_catalog(db, station_id)
    if catalog is None:
        raise ApiError(404, "catalog_not_published", "No catalog has been published")
    etag = f'"catalog-{station_id}-{catalog.version}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return CatalogManifest(
        station_id=station_id,
        version=catalog.version,
        generated_at=catalog.published_at,
        assets=[ManifestAsset(asset_id=entry.asset_id, **entry.snapshot) for entry in catalog.entries],
    )
