import uuid
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Cookie, Depends, Header, Query, Request, Response
from sqlalchemy import delete, distinct, func, select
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
    CatalogShuffleConfig,
    ScheduleDraft,
    ScheduleRevision,
    ScheduleItem,
    PlaybackEvent,
    PlaybackSession,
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
    ScheduleDraftUpdate,
    ScheduleDraftItem,
    ScheduleDraftView,
    SchedulePublishRequest,
    ScheduleResponse,
    ScheduleItemView,
    ScheduleValidation,
    CatalogShuffleUpdate,
    CatalogShuffleView,
    HistoryEvent,
    MetricsResponse,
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


router = APIRouter(prefix="/api/v1")
settings = get_settings()
login_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)
accept_limiter = FixedWindowLimiter(settings.login_attempts, settings.login_window_seconds)


@router.get("/time")
def server_time() -> dict[str, datetime]:
    return {"server_time": utcnow()}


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
    return schedule_view(publish_schedule(db, station_id, principal.user.id, body.emergency), utcnow())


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


def schedule_view(revision: ScheduleRevision, now: datetime) -> ScheduleResponse:
    def as_utc(value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    items = [ScheduleItemView(
        asset_id=item.asset_id, position=item.position, starts_at=as_utc(item.starts_at),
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
    response.headers["ETag"] = etag
    return schedule_view(revision, utcnow())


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
                              device_id=principal.device_id, app_version=body.app_version)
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
    return MetricsResponse(station_id=station_id, unique_listeners=len(listeners),
                           listening_minutes=round(listened / 60, 2), current_listeners=current,
                           event_counts=counts, player_versions=versions)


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
