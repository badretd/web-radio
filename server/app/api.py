import uuid
import secrets
import hashlib
import mimetypes
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Cookie, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import delete, distinct, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .db import get_db
from .dependencies import Principal, current_principal, require_station_role, token_manager
from .errors import ApiError
from .models import (
    Device,
    AuditEvent,
    Invitation,
    LoginSession,
    Membership,
    Role,
    CatalogShuffleConfig,
    BroadcastState,
    ScheduleDraft,
    ScheduleRevision,
    ScheduleItem,
    PlaybackEvent,
    PlaybackSession,
    PublicPlaybackEvent,
    Asset,
    AssetStatus,
    CatalogEntry,
    CatalogVersion,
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
    MembershipUpdate,
    StationMemberView,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    RecoverAccountRequest,
    RecoverAccountResponse,
    StationCreate,
    StationUpdate,
    StationView,
    TokenResponse,
    UserView,
    CatalogImportPreview,
    CatalogImportItem,
    CatalogImportRequest,
    CatalogManifest,
    CatalogPublishResponse,
    HostedUploadResponse,
    ManifestAsset,
    ScheduleDraftUpdate,
    ScheduleDraftItem,
    ScheduleDraftView,
    SchedulePublishRequest,
    ScheduleResponse,
    ScheduleItemView,
    ScheduleValidation,
    CatalogShuffleUpdate,
    CatalogShuffleView,
    BroadcastControlRequest,
    BroadcastControlView,
    HistoryEvent,
    MetricsResponse,
    PublicNowPlaying,
    PublicPlaybackEventCreate,
    PublicStationView,
    StationPublicUpdate,
    OfflineEntitlementRequest,
    OfflineEntitlementResponse,
    PlaybackEventBatch,
    PlaybackEventBatchResponse,
    PlaybackEventResult,
    PlaybackSessionCreate,
    PlaybackSessionEnd,
    PlaybackSessionView,
)
from .security import (OfflineTokenManager, hash_password, keyed_token_hash, new_opaque_token,
                       normalize_email, verify_password)
from .services import (audit, extend_catalog_shuffle, latest_catalog, preview_catalog, publish_catalog, publish_schedule,
                       revoke_device, rotate_refresh_token, token_pair, validate_schedule)
from player.core.catalog import AUDIO_EXTENSIONS, _audio_properties


router = APIRouter(prefix="/api/v1")
settings = get_settings()
login_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)
accept_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)
register_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)
public_event_limiter = FixedWindowLimiter(120, 60)


@router.get("/time")
def server_time() -> dict[str, datetime]:
    return {"server_time": utcnow()}


def token_response(access: str, refresh: str, settings: Settings, *, browser_session: bool = False) -> TokenResponse:
    return TokenResponse(
        access_token=access,
        refresh_token=None if browser_session else refresh,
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


@router.post("/auth/register", response_model=RegisterResponse, status_code=201)
def register(body: RegisterRequest, request: Request, db: Session = Depends(get_db),
             app_settings: Settings = Depends(get_settings)) -> RegisterResponse:
    email = normalize_email(body.email)
    client_ip = request.client.host if request.client else "unknown"
    if not register_limiter.allow(f"{client_ip}:{email}"):
        raise ApiError(429, "registration_throttled", "Registration is temporarily unavailable")
    if not app_settings.registration_open:
        whitelist = {normalize_email(value) for value in app_settings.registration_email_whitelist}
        if email not in whitelist:
            raise ApiError(403, "registration_closed", "Registration is currently invitation-only")
    recovery_key = "wr_" + new_opaque_token() + new_opaque_token()[:12]
    user = User(email=email, password_hash=hash_password(body.password),
                recovery_key_hash=keyed_token_hash(recovery_key, app_settings.refresh_hash_key))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "account_exists", "An account with this email already exists") from None
    db.refresh(user)
    return RegisterResponse(id=user.id, email=user.email, status=user.status.value,
                            recovery_key=recovery_key)


@router.post("/auth/recover", response_model=RecoverAccountResponse)
def recover_account(body: RecoverAccountRequest, request: Request,
                    db: Session = Depends(get_db),
                    app_settings: Settings = Depends(get_settings)) -> RecoverAccountResponse:
    email = normalize_email(body.email)
    client_ip = request.client.host if request.client else "unknown"
    if not login_limiter.allow(f"recover-ip:{client_ip}") or not login_limiter.allow(f"recover:{email}"):
        raise ApiError(429, "recovery_throttled", "Account recovery is temporarily unavailable")
    digest = keyed_token_hash(body.recovery_key, app_settings.refresh_hash_key)
    user = db.scalar(select(User).where(User.email == email, User.recovery_key_hash == digest))
    if user is None:
        raise ApiError(400, "invalid_recovery_key", "The recovery key is invalid")
    replacement = "wr_" + new_opaque_token() + new_opaque_token()[:12]
    user.password_hash = hash_password(body.new_password)
    user.recovery_key_hash = keyed_token_hash(replacement, app_settings.refresh_hash_key)
    db.execute(update(LoginSession).where(
        LoginSession.user_id == user.id, LoginSession.revoked_at.is_(None)).values(revoked_at=utcnow()))
    audit(db, "auth.recovered", "user", actor_user_id=user.id, target_id=user.id)
    db.commit()
    return RecoverAccountResponse(recovery_key=replacement)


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
    return token_response(access, refresh, app_settings, browser_session=body.browser_session)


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
        same_origin = f"{request.url.scheme}://{request.url.netloc}"
        if origin is None or origin not in {*app_settings.allowed_origins, same_origin}:
            raise ApiError(403, "csrf_check_failed", "The request origin is not allowed")
    access, rotated = rotate_refresh_token(db, raw, app_settings, token_manager)
    set_refresh_cookie(response, rotated, app_settings)
    return token_response(access, rotated, app_settings, browser_session=body.browser_session)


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
    base_slug = body.slug or re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-") or "station"
    slug = base_slug
    suffix = 2
    while db.scalar(select(Station.id).where(Station.slug == slug)):
        slug, suffix = f"{base_slug}-{suffix}", suffix + 1
    station = Station(name=body.name.strip(), slug=slug, timezone=body.timezone,
                      owner_user_id=principal.user.id, retention_days=body.retention_days)
    db.add(station)
    db.flush()
    db.add(Membership(station_id=station.id, user_id=principal.user.id, role=Role.owner))
    audit(db, "station.created", "station", actor_user_id=principal.user.id, station_id=station.id, target_id=station.id)
    db.commit()
    db.refresh(station)
    return StationView.model_validate(station).model_copy(update={"role": Role.owner})


@router.get("/stations", response_model=list[StationView])
def list_stations(principal: Principal = Depends(current_principal),
                  db: Session = Depends(get_db)) -> list[StationView]:
    rows = db.execute(select(Station, Membership).join(
        Membership, Membership.station_id == Station.id).where(
        Membership.user_id == principal.user.id).order_by(Station.name)).all()
    return [StationView.model_validate(s).model_copy(update={"role": m.role}) for s, m in rows]


@router.get("/stations/by-slug/{slug}", response_model=StationView)
def get_station_by_slug(slug: str, principal: Principal = Depends(current_principal),
                        db: Session = Depends(get_db)) -> StationView:
    station = db.scalar(select(Station).where(Station.slug == slug))
    if station is None:
        raise ApiError(404, "station_not_found", "Station not found")
    membership = require_station_role(db, station.id, principal.user.id, Role.listener)
    return StationView.model_validate(station).model_copy(update={"role": membership.role})


@router.get("/stations/{station_id}", response_model=StationView)
def get_station(
    station_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> StationView:
    membership = require_station_role(db, station_id, principal.user.id, Role.listener)
    station = db.get(Station, station_id)
    return StationView.model_validate(station).model_copy(update={"role": membership.role})


@router.patch("/stations/{station_id}", response_model=StationView)
def update_station(station_id: uuid.UUID, body: StationUpdate,
                   principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> StationView:
    membership = require_station_role(db, station_id, principal.user.id, Role.admin)
    station = db.get(Station, station_id)
    changes = body.model_dump(exclude_unset=True)
    if "timezone" in changes:
        try: ZoneInfo(changes["timezone"])
        except ZoneInfoNotFoundError:
            raise ApiError(422, "invalid_timezone", "Timezone must be a valid IANA name") from None
    for key, value in changes.items(): setattr(station, key, value.strip() if isinstance(value, str) else value)
    audit(db, "station.updated", "station", actor_user_id=principal.user.id,
          station_id=station_id, target_id=station_id, details={"fields": list(changes)})
    try: db.commit()
    except IntegrityError:
        db.rollback(); raise ApiError(409, "slug_exists", "That station slug is already in use") from None
    return StationView.model_validate(station).model_copy(update={"role": membership.role})


@router.delete("/stations/{station_id}", status_code=204)
def delete_station(station_id: uuid.UUID, principal: Principal = Depends(current_principal),
                   db: Session = Depends(get_db)) -> None:
    require_station_role(db, station_id, principal.user.id, Role.owner)
    station = db.get(Station, station_id)
    dependent = any(db.scalar(select(func.count()).select_from(model).where(model.station_id == station_id))
                    for model in (Asset, ScheduleRevision, PlaybackSession, PublicPlaybackEvent))
    if dependent: raise ApiError(409, "station_not_empty", "Remove station content and playback data before deleting it")
    for model in (Invitation, ScheduleDraft, CatalogShuffleConfig, Membership):
        db.execute(delete(model).where(model.station_id == station_id))
    db.execute(delete(AuditEvent).where(AuditEvent.station_id == station_id))
    db.delete(station); db.commit()


@router.delete("/stations/{station_id}/content", status_code=204)
def clear_station_content(station_id: uuid.UUID,
                          principal: Principal = Depends(current_principal),
                          db: Session = Depends(get_db),
                          app_settings: Settings = Depends(get_settings)) -> None:
    """Permanently clear broadcast content while preserving the station and access control."""
    require_station_role(db, station_id, principal.user.id, Role.owner)
    root = app_settings.audio_storage_path.resolve()
    storage_paths = []
    for storage_key in db.scalars(select(Asset.storage_key).where(
            Asset.station_id == station_id, Asset.storage_key.is_not(None))):
        path = (root / storage_key).resolve()
        if root in path.parents:
            storage_paths.append(path)

    revision_ids = select(ScheduleRevision.id).where(ScheduleRevision.station_id == station_id)
    catalog_ids = select(CatalogVersion.id).where(CatalogVersion.station_id == station_id)
    db.execute(delete(PlaybackEvent).where(PlaybackEvent.station_id == station_id))
    db.execute(delete(PublicPlaybackEvent).where(PublicPlaybackEvent.station_id == station_id))
    db.execute(delete(PlaybackSession).where(PlaybackSession.station_id == station_id))
    db.execute(delete(ScheduleItem).where(ScheduleItem.schedule_revision_id.in_(revision_ids)))
    db.execute(delete(ScheduleRevision).where(ScheduleRevision.station_id == station_id))
    db.execute(delete(CatalogEntry).where(CatalogEntry.catalog_version_id.in_(catalog_ids)))
    db.execute(delete(CatalogVersion).where(CatalogVersion.station_id == station_id))
    db.execute(delete(Asset).where(Asset.station_id == station_id))
    for model in (ScheduleDraft, BroadcastState, CatalogShuffleConfig):
        db.execute(delete(model).where(model.station_id == station_id))
    audit(db, "station.content_cleared", "station", actor_user_id=principal.user.id,
          station_id=station_id, target_id=station_id)
    db.commit()

    for path in storage_paths:
        path.unlink(missing_ok=True)


@router.patch("/stations/{station_id}/public", response_model=StationView)
def set_station_public(station_id: uuid.UUID, body: StationPublicUpdate,
                       principal: Principal = Depends(current_principal),
                       db: Session = Depends(get_db)) -> StationView:
    membership = require_station_role(db, station_id, principal.user.id, Role.admin)
    station = db.get(Station, station_id)
    station.public = body.public
    audit(db, "station.public_changed", "station", actor_user_id=principal.user.id,
          station_id=station_id, target_id=station_id, details={"public": body.public})
    db.commit()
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


@router.get("/stations/{station_id}/members", response_model=list[StationMemberView])
def list_station_members(
    station_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> list[StationMemberView]:
    require_station_role(db, station_id, principal.user.id, Role.admin)
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.station_id == station_id)
        .order_by(User.email)
    ).all()
    return [StationMemberView(user_id=user.id, email=user.email, role=member.role,
                              joined_at=member.created_at) for member, user in rows]


@router.patch("/stations/{station_id}/members/{user_id}", response_model=StationMemberView)
def update_station_member(
    station_id: uuid.UUID,
    user_id: uuid.UUID,
    body: MembershipUpdate,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> StationMemberView:
    actor = require_station_role(db, station_id, principal.user.id, Role.admin)
    member = db.scalar(select(Membership).where(
        Membership.station_id == station_id, Membership.user_id == user_id))
    user = db.get(User, user_id)
    if member is None or user is None:
        raise ApiError(404, "member_not_found", "Station member not found")
    if member.role == Role.owner or body.role == Role.owner:
        raise ApiError(403, "owner_role_protected", "Station ownership cannot be changed here")
    if actor.role != Role.owner and (member.role == Role.admin or body.role == Role.admin):
        raise ApiError(403, "role_not_assignable", "Only an owner can manage administrators")
    member.role = body.role
    audit(db, "membership.updated", "membership", actor_user_id=principal.user.id,
          station_id=station_id, target_id=member.id, details={"role": body.role.value})
    db.commit()
    return StationMemberView(user_id=user.id, email=user.email, role=member.role,
                             joined_at=member.created_at)


@router.delete("/stations/{station_id}/members/{user_id}", status_code=204)
def remove_station_member(
    station_id: uuid.UUID,
    user_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> None:
    actor = require_station_role(db, station_id, principal.user.id, Role.admin)
    member = db.scalar(select(Membership).where(
        Membership.station_id == station_id, Membership.user_id == user_id))
    if member is None:
        raise ApiError(404, "member_not_found", "Station member not found")
    if member.role == Role.owner:
        raise ApiError(403, "owner_role_protected", "The station owner cannot be removed")
    if actor.role != Role.owner and member.role == Role.admin:
        raise ApiError(403, "role_not_assignable", "Only an owner can remove administrators")
    audit(db, "membership.removed", "membership", actor_user_id=principal.user.id,
          station_id=station_id, target_id=member.id, details={"user_id": str(user_id)})
    db.delete(member)
    db.commit()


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


@router.post("/stations/{station_id}/catalog/uploads:publish", response_model=HostedUploadResponse, status_code=201)
async def hosted_catalog_upload(
    station_id: uuid.UUID, rights_declared: bool = Form(), files: list[UploadFile] = File(),
    principal: Principal = Depends(current_principal), db: Session = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
) -> HostedUploadResponse:
    require_station_role(db, station_id, principal.user.id, Role.admin)
    if not rights_declared:
        raise ApiError(422, "rights_declaration_required",
                       "Confirm that you have rights to host and publicly play these files")
    if not files:
        raise ApiError(422, "empty_upload", "At least one audio file is required")
    station_root = app_settings.audio_storage_path.resolve() / str(station_id)
    station_root.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    obsolete: list[Path] = []
    records: list[tuple[CatalogImportItem, str]] = []
    total = 0
    try:
        for upload in files:
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in AUDIO_EXTENSIONS:
                raise ApiError(422, "unsupported_audio", f"Unsupported audio file: {upload.filename}")
            storage_key = f"{station_id}/{uuid.uuid4().hex}{suffix}"
            destination = app_settings.audio_storage_path.resolve() / storage_key
            digest, size = hashlib.sha256(), 0
            with destination.open("wb") as target:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk); total += len(chunk)
                    if size > app_settings.upload_max_file_bytes or total > app_settings.upload_max_total_bytes:
                        raise ApiError(413, "upload_too_large", "The configured upload size limit was exceeded")
                    digest.update(chunk); target.write(chunk)
            created.append(destination)
            duration, codec, sample_rate, channels = _audio_properties(destination)
            records.append((CatalogImportItem(
                sha256=digest.hexdigest(), byte_size=size, duration_ms=duration, codec=codec,
                sample_rate=sample_rate, channels=channels,
                metadata={"title": Path(upload.filename or "Track").stem}), storage_key))
        catalog = publish_catalog(db, station_id, principal.user.id,
                                  [item for item, _ in records], commit=False)
        keys = {item.sha256: key for item, key in records}
        for asset in db.scalars(select(Asset).where(
                Asset.station_id == station_id, Asset.sha256.in_(keys))).all():
            if asset.storage_key and asset.storage_key != keys[asset.sha256]:
                obsolete.append(app_settings.audio_storage_path.resolve() / asset.storage_key)
            asset.storage_key = keys[asset.sha256]
        audit(db, "catalog.audio_uploaded", "catalog_version", actor_user_id=principal.user.id,
              station_id=station_id, target_id=catalog.id,
              details={"files": len(records), "bytes": total, "rights_declared": True})
        db.commit()
        referenced = set(keys.values())
        for path in created:
            relative = path.relative_to(app_settings.audio_storage_path.resolve()).as_posix()
            if relative not in referenced:
                path.unlink(missing_ok=True)
        for path in obsolete:
            path.unlink(missing_ok=True)
        return HostedUploadResponse(version=catalog.version, published_at=catalog.published_at,
                                    asset_count=len(catalog.entries), uploaded_files=len(records),
                                    uploaded_bytes=total)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise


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


def draft_etag(station_id: uuid.UUID, version: int) -> str:
    return f'"schedule-draft-{station_id}-{version}"'


@router.get("/stations/{station_id}/schedule/draft", response_model=ScheduleDraftView)
def get_schedule_draft(station_id: uuid.UUID, response: Response,
                       principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> ScheduleDraftView:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    draft = db.get(ScheduleDraft, station_id)
    response.headers["ETag"] = draft_etag(station_id, draft.version if draft else 0)
    return ScheduleDraftView(station_id=station_id, version=draft.version if draft else 0,
                             items=draft.items if draft else [])


@router.put("/stations/{station_id}/schedule/draft", response_model=ScheduleDraftView)
def put_schedule_draft(station_id: uuid.UUID, body: ScheduleDraftUpdate, response: Response,
                       if_match: str | None = Header(default=None),
                       principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> ScheduleDraftView:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    draft = db.get(ScheduleDraft, station_id)
    current_version = draft.version if draft else 0
    if if_match is None:
        raise ApiError(428, "if_match_required", "If-Match is required")
    if if_match != draft_etag(station_id, current_version):
        raise ApiError(412, "draft_version_conflict", "The schedule draft has changed",
                       {"current_version": current_version})
    payload = [item.model_dump(mode="json") for item in body.items]
    if draft is None:
        draft = ScheduleDraft(station_id=station_id, version=1, items=payload)
        db.add(draft)
    else:
        draft.version += 1
        draft.items = payload
    audit(db, "schedule.draft_updated", "schedule_draft", actor_user_id=principal.user.id,
          station_id=station_id, target_id=station_id, details={"version": draft.version})
    db.commit()
    response.headers["ETag"] = draft_etag(station_id, draft.version)
    return ScheduleDraftView(station_id=station_id, version=draft.version, items=draft.items)


@router.post("/stations/{station_id}/schedule/draft:validate", response_model=ScheduleValidation)
def validate_schedule_draft(station_id: uuid.UUID, principal: Principal = Depends(current_principal),
                            db: Session = Depends(get_db)) -> ScheduleValidation:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    draft = db.get(ScheduleDraft, station_id)
    errors, _ = validate_schedule(db, station_id, [ScheduleDraftItem.model_validate(item) for item in (draft.items if draft else [])])
    if draft is None or not draft.items:
        errors.append({"code": "empty_schedule"})
    return ScheduleValidation(valid=not errors, errors=errors)


@router.post("/stations/{station_id}/schedule/draft:publish", response_model=ScheduleResponse, status_code=201)
def publish_schedule_draft(station_id: uuid.UUID, body: SchedulePublishRequest,
                           principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> ScheduleResponse:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    revision = publish_schedule(db, station_id, principal.user.id, body.emergency)
    state = db.get(BroadcastState, station_id)
    if state is not None:
        state.stopped = False
        state.offset_ms = 0
        state.last_action = "resume"
        state.effective_at = utcnow()
        db.commit()
    return schedule_view(revision, utcnow())


@router.post("/stations/{station_id}/broadcast/control", response_model=BroadcastControlView)
def control_broadcast(station_id: uuid.UUID, body: BroadcastControlRequest,
                      principal: Principal = Depends(current_principal),
                      db: Session = Depends(get_db)) -> BroadcastControlView:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    state = db.get(BroadcastState, station_id) or BroadcastState(
        station_id=station_id, stopped=False, offset_ms=0, last_action="resume",
        effective_at=utcnow())
    now = utcnow()
    state.stopped = body.action == "stop"
    if body.action in {"resume", "next", "skip"}:
        state.stopped = False
    if body.action == "skip":
        state.offset_ms += body.seconds * 1000
    elif body.action == "next":
        revision = db.scalar(select(ScheduleRevision).where(
            ScheduleRevision.station_id == station_id,
            ScheduleRevision.covered_to > now).order_by(ScheduleRevision.revision.desc()).limit(1))
        if revision is not None:
            virtual_now = now + timedelta(milliseconds=state.offset_ms)
            following = next((item for item in revision.items if item.starts_at.replace(
                tzinfo=timezone.utc) > virtual_now), None)
            if following is not None:
                state.offset_ms = max(0, int((following.starts_at.replace(
                    tzinfo=timezone.utc) - now).total_seconds() * 1000))
    state.last_action = body.action
    state.effective_at = now
    db.add(state)
    audit(db, "broadcast." + body.action, "station", actor_user_id=principal.user.id,
          station_id=station_id, target_id=station_id, details={"seconds": body.seconds})
    db.commit()
    return BroadcastControlView(station_id=station_id,
                                status="stopped" if state.stopped else "broadcasting",
                                action=body.action, effective_at=now)


@router.get("/stations/{station_id}/broadcast/control", response_model=BroadcastControlView)
def get_broadcast_control(station_id: uuid.UUID,
                          principal: Principal = Depends(current_principal),
                          db: Session = Depends(get_db)) -> BroadcastControlView:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    state = db.get(BroadcastState, station_id)
    return BroadcastControlView(station_id=station_id,
        status="stopped" if state and state.stopped else "broadcasting",
        action=state.last_action if state else "resume",
        effective_at=state.effective_at if state else utcnow())


@router.put("/stations/{station_id}/schedule/catalog-shuffle", response_model=CatalogShuffleView)
def configure_catalog_shuffle(
    station_id: uuid.UUID, body: CatalogShuffleUpdate,
    principal: Principal = Depends(current_principal), db: Session = Depends(get_db),
) -> CatalogShuffleView:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    config = db.get(CatalogShuffleConfig, station_id)
    start = body.starts_at or utcnow()
    if config is None:
        config = CatalogShuffleConfig(
            station_id=station_id, enabled=body.enabled, horizon_days=body.horizon_days,
            seed=body.seed or secrets.token_hex(16), cycle=0, remaining_asset_ids=[],
            last_asset_id=None, next_starts_at=start, publisher_user_id=principal.user.id,
        )
        db.add(config)
    else:
        config.enabled = body.enabled
        config.horizon_days = body.horizon_days
        config.publisher_user_id = principal.user.id
        if body.starts_at is not None or body.seed is not None:
            config.next_starts_at = start
            config.seed = body.seed or config.seed
            config.cycle = 0
            config.remaining_asset_ids = []
            config.last_asset_id = None
    if not body.enabled:
        db.commit()
        return CatalogShuffleView(station_id=station_id, enabled=False,
                                  horizon_days=config.horizon_days,
                                  next_starts_at=config.next_starts_at)
    window_start = config.next_starts_at
    if window_start.tzinfo is None:
        window_start = window_start.replace(tzinfo=timezone.utc)
    revision = extend_catalog_shuffle(
        db, config, window_start + timedelta(days=body.horizon_days))
    return CatalogShuffleView(station_id=station_id, enabled=True,
                              horizon_days=config.horizon_days,
                              next_starts_at=config.next_starts_at, revision=revision.revision)


@router.get("/stations/{station_id}/schedule/catalog-shuffle", response_model=CatalogShuffleView)
def get_catalog_shuffle(
    station_id: uuid.UUID,
    principal: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> CatalogShuffleView:
    require_station_role(db, station_id, principal.user.id, Role.scheduler)
    config = db.get(CatalogShuffleConfig, station_id)
    if config is None:
        return CatalogShuffleView(station_id=station_id, enabled=False, horizon_days=7,
                                  next_starts_at=utcnow())
    revision = db.scalar(select(ScheduleRevision).where(
        ScheduleRevision.station_id == station_id).order_by(
            ScheduleRevision.revision.desc()).limit(1))
    return CatalogShuffleView(station_id=station_id, enabled=config.enabled,
                              horizon_days=config.horizon_days,
                              next_starts_at=config.next_starts_at,
                              revision=revision.revision if revision else None)


def schedule_view(revision: ScheduleRevision, now: datetime, offset_ms: int = 0) -> ScheduleResponse:
    def as_utc(value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    shift = timedelta(milliseconds=offset_ms)
    items = [ScheduleItemView(
        asset_id=item.asset_id, position=item.position, starts_at=as_utc(item.starts_at) - shift,
        duration_ms=item.duration_ms, cue_in_ms=item.cue_in_ms, cue_out_ms=item.cue_out_ms,
        notes=item.notes, asset=ManifestAsset(asset_id=item.asset_id, **item.asset_snapshot)
    ) for item in revision.items]
    current_item = next((item for item in items
                         if item.starts_at <= now < item.starts_at + timedelta(milliseconds=item.duration_ms)), None)
    next_item = next((item for item in items if item.starts_at > now), None)
    return ScheduleResponse(
        station_id=revision.station_id, revision_id=revision.id, revision=revision.revision,
        catalog_version=revision.catalog_version, covered_from=as_utc(revision.covered_from),
        covered_to=as_utc(revision.covered_to), published_at=as_utc(revision.published_at), emergency=revision.emergency,
        server_time=now, items=items, current_item=current_item, next_item=next_item)


@router.get("/stations/{station_id}/schedule", response_model=ScheduleResponse)
def get_schedule(station_id: uuid.UUID, response: Response,
                 request: Request,
                 from_time: datetime = Query(alias="from"), to_time: datetime = Query(alias="to"),
                 principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> ScheduleResponse:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    if from_time.tzinfo is None or to_time.tzinfo is None or to_time <= from_time:
        raise ApiError(422, "invalid_schedule_range", "A valid offset-aware range is required")
    if to_time - from_time > timedelta(days=31):
        raise ApiError(422, "schedule_range_too_large", "Schedule ranges are limited to 31 days")
    revision = db.scalar(select(ScheduleRevision).where(
        ScheduleRevision.station_id == station_id, ScheduleRevision.covered_to > from_time,
        ScheduleRevision.covered_from < to_time).order_by(ScheduleRevision.revision.desc()).limit(1))
    if revision is None:
        config = db.get(CatalogShuffleConfig, station_id)
        if config is None or not config.enabled:
            raise ApiError(404, "schedule_not_published", "No schedule covers the requested range")
        start = config.next_starts_at
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if start < from_time.astimezone(timezone.utc):
            config.next_starts_at = from_time.astimezone(timezone.utc)
            start = config.next_starts_at
        revision = extend_catalog_shuffle(
            db, config, max(to_time.astimezone(timezone.utc),
                            start + timedelta(days=config.horizon_days)))
    etag = f'"schedule-{station_id}-{revision.revision}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    state = db.get(BroadcastState, station_id)
    return schedule_view(revision, utcnow(), state.offset_ms if state else 0)


def public_station(db: Session, station_id: uuid.UUID) -> Station:
    station = db.scalar(select(Station).where(Station.id == station_id, Station.public.is_(True)))
    if station is None:
        raise ApiError(404, "public_station_not_found", "Public station not found")
    return station


@router.get("/public/stations", response_model=list[PublicStationView])
def public_stations(db: Session = Depends(get_db)) -> list[PublicStationView]:
    return [PublicStationView(id=station.id, name=station.name, slug=station.slug, timezone=station.timezone)
            for station in db.scalars(select(Station).where(Station.public.is_(True))
                                      .order_by(Station.name)).all()]


@router.get("/public/stations/{station_id}/now", response_model=PublicNowPlaying)
def public_now_playing(station_id: uuid.UUID, db: Session = Depends(get_db)) -> PublicNowPlaying:
    station = public_station(db, station_id)
    now = utcnow()
    state = db.get(BroadcastState, station_id)
    if state is not None and state.stopped:
        return PublicNowPlaying(station=PublicStationView(id=station.id, name=station.name,
            slug=station.slug, timezone=station.timezone), server_time=now, revision=0,
            current_item=None, next_item=None)
    revision = db.scalar(select(ScheduleRevision).where(
        ScheduleRevision.station_id == station_id, ScheduleRevision.covered_from <= now,
        ScheduleRevision.covered_to > now).order_by(ScheduleRevision.revision.desc()).limit(1))
    if revision is None:
        config = db.get(CatalogShuffleConfig, station_id)
        if config is None or not config.enabled:
            raise ApiError(404, "schedule_not_published", "No public schedule covers the current time")
        if config.next_starts_at.replace(tzinfo=timezone.utc) < now:
            config.next_starts_at = now
        revision = extend_catalog_shuffle(db, config, now + timedelta(days=config.horizon_days))
    view = schedule_view(revision, now, state.offset_ms if state else 0)
    return PublicNowPlaying(
        station=PublicStationView(id=station.id, name=station.name, slug=station.slug, timezone=station.timezone),
        server_time=now, revision=revision.revision,
        current_item=view.current_item, next_item=view.next_item)


@router.get("/public/stations/{station_id}/assets/{asset_id}/audio")
def public_audio(station_id: uuid.UUID, asset_id: uuid.UUID,
                 db: Session = Depends(get_db),
                 app_settings: Settings = Depends(get_settings)) -> FileResponse:
    public_station(db, station_id)
    asset = db.scalar(select(Asset).where(
        Asset.id == asset_id, Asset.station_id == station_id,
        Asset.status == AssetStatus.available, Asset.storage_key.is_not(None)))
    if asset is None:
        raise ApiError(404, "audio_not_found", "Hosted audio is not available")
    catalog = latest_catalog(db, station_id)
    if catalog is None or asset.id not in {entry.asset_id for entry in catalog.entries}:
        raise ApiError(404, "audio_not_found", "Hosted audio is not available")
    root = app_settings.audio_storage_path.resolve()
    path = (root / asset.storage_key).resolve()
    if root not in path.parents or not path.is_file():
        raise ApiError(404, "audio_not_found", "Hosted audio is not available")
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                        filename=f"{asset.id}{path.suffix}", content_disposition_type="inline")


@router.post("/public/stations/{station_id}/events", status_code=202)
def public_player_event(station_id: uuid.UUID, body: PublicPlaybackEventCreate,
                        request: Request, db: Session = Depends(get_db)) -> dict[str, bool]:
    public_station(db, station_id)
    client_ip = request.client.host if request.client else "unknown"
    if not public_event_limiter.allow(f"{station_id}:{client_ip}"):
        raise ApiError(429, "telemetry_throttled", "Too many public player events")
    if body.asset_id is not None and db.scalar(select(Asset.id).where(
            Asset.id == body.asset_id, Asset.station_id == station_id)) is None:
        raise ApiError(422, "asset_not_found", "Asset does not belong to this station")
    db.add(PublicPlaybackEvent(
        station_id=station_id, session_id=body.session_id, listener_id=body.listener_id,
        event_type=body.event_type,
        asset_id=body.asset_id, client_time=body.client_time,
        position_ms=body.position_ms))
    db.commit()
    return {"accepted": True}


@router.post("/stations/{station_id}/offline-entitlements", response_model=OfflineEntitlementResponse)
def create_offline_entitlement(station_id: uuid.UUID, body: OfflineEntitlementRequest,
                               principal: Principal = Depends(current_principal), db: Session = Depends(get_db),
                               app_settings: Settings = Depends(get_settings)) -> OfflineEntitlementResponse:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    start = body.allowed_from.astimezone(timezone.utc)
    end = body.allowed_to.astimezone(timezone.utc)
    if end <= start or end - start > timedelta(days=app_settings.offline_max_days) or end <= utcnow():
        raise ApiError(422, "invalid_offline_range", f"Offline windows are limited to {app_settings.offline_max_days} days")
    revision = db.scalar(select(ScheduleRevision).where(
        ScheduleRevision.id == body.revision_id, ScheduleRevision.station_id == station_id,
        ScheduleRevision.covered_from <= start, ScheduleRevision.covered_to >= end))
    if revision is None:
        raise ApiError(404, "schedule_not_found", "The requested revision does not cover the offline window")
    manager = OfflineTokenManager(app_settings)
    token = manager.create(station_id=str(station_id), device_id=str(principal.device_id),
        revision_id=str(revision.id), allowed_from=start, allowed_to=end)
    audit(db, "offline.entitlement_issued", "schedule_revision", actor_user_id=principal.user.id,
          station_id=station_id, target_id=revision.id, details={"device_id": str(principal.device_id)})
    db.commit()
    return OfflineEntitlementResponse(entitlement=token, station_id=station_id, device_id=principal.device_id,
                                      revision_id=revision.id, allowed_from=start, allowed_to=end,
                                      public_key=manager.public_pem(), issuer=app_settings.jwt_issuer)


@router.post("/stations/{station_id}/playback-sessions", response_model=PlaybackSessionView, status_code=201)
def start_playback_session(station_id: uuid.UUID, body: PlaybackSessionCreate,
                           principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> PlaybackSessionView:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    session = PlaybackSession(station_id=station_id, user_id=principal.user.id,
                              device_id=principal.device_id, app_version=body.app_version,
                              client_type=body.client_type)
    db.add(session)
    db.commit()
    db.refresh(session)
    return PlaybackSessionView(id=session.id, station_id=station_id, started_at=session.started_at, ended_at=None)


def owned_playback_session(db: Session, session_id: uuid.UUID, principal: Principal) -> PlaybackSession:
    session = db.scalar(select(PlaybackSession).where(PlaybackSession.id == session_id,
                                                       PlaybackSession.user_id == principal.user.id,
                                                       PlaybackSession.device_id == principal.device_id))
    if session is None:
        raise ApiError(404, "playback_session_not_found", "Playback session not found")
    require_station_role(db, session.station_id, principal.user.id, Role.listener)
    return session


@router.post("/playback-sessions/{session_id}/events:batch", response_model=PlaybackEventBatchResponse)
def ingest_playback_events(session_id: uuid.UUID, body: PlaybackEventBatch,
                           principal: Principal = Depends(current_principal), db: Session = Depends(get_db),
                           app_settings: Settings = Depends(get_settings)) -> PlaybackEventBatchResponse:
    session = owned_playback_session(db, session_id, principal)
    if len(body.events) > app_settings.event_batch_size:
        raise ApiError(413, "event_batch_too_large", "The event batch is too large")
    results = []
    for event in body.events:
        existing = db.get(PlaybackEvent, event.id)
        if existing is not None:
            results.append(PlaybackEventResult(id=event.id, status="duplicate"))
            continue
        details = event.details
        forbidden = {"path", "file_path", "directory", "audio", "content"}
        if len(str(details)) > 4000 or forbidden.intersection(key.casefold() for key in details):
            results.append(PlaybackEventResult(id=event.id, status="rejected"))
            continue
        if event.schedule_revision_id and db.scalar(select(ScheduleRevision.id).where(
                ScheduleRevision.id == event.schedule_revision_id,
                ScheduleRevision.station_id == session.station_id)) is None:
            results.append(PlaybackEventResult(id=event.id, status="rejected"))
            continue
        if event.schedule_item_id and db.scalar(select(ScheduleItem.id).join(ScheduleRevision).where(
                ScheduleItem.id == event.schedule_item_id,
                ScheduleRevision.station_id == session.station_id)) is None:
            results.append(PlaybackEventResult(id=event.id, status="rejected"))
            continue
        try:
            with db.begin_nested():
                db.add(PlaybackEvent(id=event.id, playback_session_id=session.id, station_id=session.station_id,
                    user_id=principal.user.id, event_type=event.event_type, sequence=event.sequence,
                    client_time=event.client_time, schedule_revision_id=event.schedule_revision_id,
                    schedule_item_id=event.schedule_item_id, position_ms=event.position_ms, details=details))
                db.flush()
            results.append(PlaybackEventResult(id=event.id, status="accepted"))
        except IntegrityError:
            results.append(PlaybackEventResult(id=event.id, status="rejected"))
    session.last_event_at = utcnow()
    db.commit()
    return PlaybackEventBatchResponse(results=results)


@router.patch("/playback-sessions/{session_id}", response_model=PlaybackSessionView)
def end_playback_session(session_id: uuid.UUID, body: PlaybackSessionEnd,
                         principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> PlaybackSessionView:
    session = owned_playback_session(db, session_id, principal)
    session.ended_at = body.ended_at or utcnow()
    db.commit()
    return PlaybackSessionView(id=session.id, station_id=session.station_id,
                               started_at=session.started_at, ended_at=session.ended_at)


def metric_view(db: Session, station_id: uuid.UUID, user_id: uuid.UUID | None = None) -> MetricsResponse:
    filters = [PlaybackEvent.station_id == station_id]
    session_filters = [PlaybackSession.station_id == station_id]
    if user_id:
        filters.append(PlaybackEvent.user_id == user_id)
        session_filters.append(PlaybackSession.user_id == user_id)
    events = db.scalars(select(PlaybackEvent).where(*filters).order_by(
        PlaybackEvent.playback_session_id, PlaybackEvent.client_time)).all()
    counts: dict[str, int] = {}
    listeners = set()
    by_session: dict[uuid.UUID, list[PlaybackEvent]] = {}
    for event in events:
        counts[event.event_type] = counts.get(event.event_type, 0) + 1
        listeners.add(event.user_id)
        by_session.setdefault(event.playback_session_id, []).append(event)
    listened = sum(min(60.0, max(0.0, (right.client_time - left.client_time).total_seconds()))
                   for values in by_session.values() for left, right in zip(values, values[1:]))
    cutoff = utcnow() - timedelta(seconds=90)
    current = db.scalar(select(func.count(distinct(PlaybackSession.user_id))).where(
        *session_filters, PlaybackSession.ended_at.is_(None), PlaybackSession.last_event_at >= cutoff)) or 0
    versions = dict(db.execute(select(PlaybackSession.app_version, func.count()).where(*session_filters)
                               .group_by(PlaybackSession.app_version)).all())
    client_sessions = db.scalars(select(PlaybackSession).where(*session_filters)).all()
    clients: dict[str, dict[str, int | float]] = {
        "cli": {"sessions": 0, "unique_listeners": 0, "current_listeners": 0, "listening_minutes": 0.0},
        "web": {"sessions": 0, "unique_listeners": 0, "current_listeners": 0, "listening_minutes": 0.0},
    }
    session_types = {session.id: session.client_type for session in client_sessions}
    for client_type in ("cli", "web"):
        selected = [session for session in client_sessions if session.client_type == client_type]
        clients[client_type]["sessions"] = len(selected)
        clients[client_type]["unique_listeners"] = len({session.user_id for session in selected})
        clients[client_type]["current_listeners"] = len({session.user_id for session in selected
            if session.ended_at is None and session.last_event_at and session.last_event_at.replace(tzinfo=timezone.utc) >= cutoff})
        seconds = sum(min(60.0, max(0.0, (right.client_time - left.client_time).total_seconds()))
                      for session_id, values in by_session.items() if session_types.get(session_id) == client_type
                      for left, right in zip(values, values[1:]))
        clients[client_type]["listening_minutes"] = round(seconds / 60, 2)
    if user_id is None:
        public_events = db.scalars(select(PublicPlaybackEvent).where(
            PublicPlaybackEvent.station_id == station_id).order_by(
                PublicPlaybackEvent.session_id, PublicPlaybackEvent.received_at,
                PublicPlaybackEvent.id)).all()
        public_sessions = {event.session_id for event in public_events}
        public_listeners = {event.listener_id or f"legacy:{event.session_id}"
                            for event in public_events}
        public_by_session: dict[str, list[PublicPlaybackEvent]] = {}
        for event in public_events:
            public_by_session.setdefault(event.session_id, []).append(event)
        active_public = {session for session, values in public_by_session.items()
                         if values[-1].received_at.replace(tzinfo=timezone.utc) >= cutoff
                         and values[-1].event_type != "session_ended"}
        for event in public_events:
            key = f"web_{event.event_type}"
            counts[key] = counts.get(key, 0) + 1
        listeners.update(f"web:{listener}" for listener in public_listeners)
        current += len(active_public)
        if public_sessions:
            versions["web-public"] = len(public_sessions)
        clients["web"]["sessions"] += len(public_sessions)
        clients["web"]["unique_listeners"] += len(public_listeners)
        clients["web"]["current_listeners"] += len(active_public)
        public_seconds = sum(min(60.0, max(0.0, (right.client_time - left.client_time).total_seconds()))
                             for values in public_by_session.values() for left, right in zip(values, values[1:]))
        clients["web"]["listening_minutes"] = round(float(clients["web"]["listening_minutes"]) + public_seconds / 60, 2)
        listened += sum(min(60.0, max(0.0, (right.client_time - left.client_time).total_seconds()))
                        for values in public_by_session.values()
                        for left, right in zip(values, values[1:]))
    return MetricsResponse(station_id=station_id, unique_listeners=len(listeners),
                           listening_minutes=round(listened / 60, 2), current_listeners=current,
                           event_counts=counts, player_versions=versions, clients=clients)


@router.get("/stations/{station_id}/metrics", response_model=MetricsResponse)
def station_metrics(station_id: uuid.UUID, principal: Principal = Depends(current_principal),
                    db: Session = Depends(get_db)) -> MetricsResponse:
    require_station_role(db, station_id, principal.user.id, Role.admin)
    return metric_view(db, station_id)


@router.get("/stations/{station_id}/metrics/me", response_model=MetricsResponse)
def my_metrics(station_id: uuid.UUID, principal: Principal = Depends(current_principal),
               db: Session = Depends(get_db)) -> MetricsResponse:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    return metric_view(db, station_id, principal.user.id)


@router.get("/stations/{station_id}/history/me", response_model=list[HistoryEvent])
def my_history(station_id: uuid.UUID, principal: Principal = Depends(current_principal),
               db: Session = Depends(get_db)) -> list[HistoryEvent]:
    require_station_role(db, station_id, principal.user.id, Role.listener)
    events = db.scalars(select(PlaybackEvent).where(PlaybackEvent.station_id == station_id,
        PlaybackEvent.user_id == principal.user.id).order_by(PlaybackEvent.client_time.desc()).limit(1000)).all()
    return [HistoryEvent(id=e.id, event_type=e.event_type, client_time=e.client_time,
                         received_at=e.received_at, position_ms=e.position_ms) for e in events]
