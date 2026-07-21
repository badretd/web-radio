import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .models import AssetKind, AssetStatus, Role


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class RecoverAccountRequest(BaseModel):
    email: EmailStr
    recovery_key: str = Field(min_length=32, max_length=200)
    new_password: str = Field(min_length=12, max_length=256)


class RecoverAccountResponse(BaseModel):
    recovery_key: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=256)
    device_label: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=50)
    browser_session: bool = False


class RefreshRequest(BaseModel):
    refresh_token: str | None = None
    browser_session: bool = False


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_in: int


class UserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    status: str


class RegisterResponse(UserView):
    recovery_key: str


class DeviceView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    label: str
    platform: str
    revoked_at: datetime | None
    last_seen_at: datetime | None


class MembershipView(BaseModel):
    station_id: uuid.UUID
    station_name: str
    role: Role


class StationMemberView(BaseModel):
    user_id: uuid.UUID
    email: str
    role: Role
    joined_at: datetime


class MembershipUpdate(BaseModel):
    role: Role


class MeResponse(BaseModel):
    user: UserView
    memberships: list[MembershipView]
    devices: list[DeviceView]


class StationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str = Field(min_length=1, max_length=100)
    retention_days: int = Field(default=30, ge=1, le=365)
    slug: str | None = Field(default=None, min_length=2, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class StationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    timezone: str | None = Field(default=None, min_length=1, max_length=100)
    retention_days: int | None = Field(default=None, ge=1, le=365)
    public: bool | None = None


class StationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    owner_user_id: uuid.UUID
    retention_days: int
    public: bool = False
    role: Role | None = None


class StationPublicUpdate(BaseModel):
    public: bool


class InvitationCreate(BaseModel):
    role: Role = Role.listener


class InvitationView(BaseModel):
    id: uuid.UUID
    station_id: uuid.UUID
    role: Role
    expires_at: datetime
    token: str


class InvitationAccept(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class AssetMetadata(BaseModel):
    title: str | None = Field(default=None, max_length=500)
    artist: str | None = Field(default=None, max_length=500)
    album: str | None = Field(default=None, max_length=500)
    track_number: int | None = Field(default=None, ge=0)
    disc_number: int | None = Field(default=None, ge=0)
    artwork_hash: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")


class CatalogImportItem(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    byte_size: int = Field(ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    codec: str | None = Field(default=None, max_length=50)
    sample_rate: int | None = Field(default=None, gt=0)
    channels: int | None = Field(default=None, ge=1, le=64)
    kind: AssetKind = AssetKind.music
    metadata: AssetMetadata = Field(default_factory=AssetMetadata)

    @field_validator("sha256")
    @classmethod
    def normalize_hash(cls, value: str) -> str:
        return value.lower()


class CatalogImportRequest(BaseModel):
    assets: list[CatalogImportItem] = Field(max_length=10000)


class CatalogImportResult(BaseModel):
    sha256: str
    asset_id: uuid.UUID | None = None


class CatalogImportPreview(BaseModel):
    current_version: int
    added: list[CatalogImportResult]
    changed: list[CatalogImportResult]
    duplicate: list[CatalogImportResult]
    absent: list[CatalogImportResult]


class CatalogPublishResponse(BaseModel):
    version: int
    published_at: datetime
    asset_count: int


class HostedUploadResponse(CatalogPublishResponse):
    uploaded_files: int
    uploaded_bytes: int


class ManifestAsset(BaseModel):
    asset_id: uuid.UUID
    sha256: str
    byte_size: int
    duration_ms: int | None
    codec: str | None
    sample_rate: int | None
    channels: int | None
    kind: AssetKind
    status: AssetStatus
    metadata: AssetMetadata


class CatalogManifest(BaseModel):
    station_id: uuid.UUID
    version: int
    generated_at: datetime
    assets: list[ManifestAsset]


class ScheduleDraftItem(BaseModel):
    block_type: str = Field(default="track", pattern=r"^(track|loop|catalog|pause)$")
    asset_id: uuid.UUID | None = None
    starts_at: datetime | None = None
    duration_ms: int | None = Field(default=None, gt=0)
    cue_in_ms: int = Field(default=0, ge=0)
    cue_out_ms: int | None = Field(default=None, gt=0)
    notes: str | None = Field(default=None, max_length=1000)
    repeat_count: int = Field(default=2, ge=2, le=100)
    pause_ms: int | None = Field(default=None, ge=1000, le=86_400_000)

    @field_validator("starts_at")
    @classmethod
    def require_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("starts_at must include a UTC offset")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_block(self):
        if self.block_type in {"track", "loop"} and self.asset_id is None:
            raise ValueError("track and loop blocks require asset_id")
        if self.block_type == "pause" and self.pause_ms is None:
            raise ValueError("pause blocks require pause_ms")
        return self


class ScheduleDraftUpdate(BaseModel):
    items: list[ScheduleDraftItem] = Field(max_length=10000)


class BroadcastControlRequest(BaseModel):
    action: str = Field(pattern=r"^(next|skip|stop|resume)$")
    seconds: int = Field(default=30, ge=1, le=600)


class BroadcastControlView(BaseModel):
    station_id: uuid.UUID
    status: str
    action: str
    effective_at: datetime


class ScheduleDraftView(BaseModel):
    station_id: uuid.UUID
    version: int
    items: list[ScheduleDraftItem]


class ScheduleValidation(BaseModel):
    valid: bool
    errors: list[dict]


class SchedulePublishRequest(BaseModel):
    emergency: bool = False


class CatalogShuffleUpdate(BaseModel):
    enabled: bool = True
    horizon_days: int = Field(default=7, ge=1, le=31)
    starts_at: datetime | None = None
    seed: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("starts_at")
    @classmethod
    def require_start_offset(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("starts_at must include a UTC offset")
        return value.astimezone(timezone.utc) if value is not None else None


class CatalogShuffleView(BaseModel):
    station_id: uuid.UUID
    enabled: bool
    horizon_days: int
    next_starts_at: datetime
    revision: int | None = None


class PublicStationView(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str


class PublicPlaybackEventCreate(BaseModel):
    session_id: str = Field(min_length=8, max_length=100)
    listener_id: str | None = Field(default=None, min_length=8, max_length=100)
    event_type: str = Field(pattern=r"^(session_started|session_ended|item_started|item_completed|heartbeat|error)$")
    asset_id: uuid.UUID | None = None
    client_time: datetime
    position_ms: int | None = Field(default=None, ge=0)


class ScheduleItemView(ScheduleDraftItem):
    starts_at: datetime
    position: int
    duration_ms: int
    cue_out_ms: int
    asset: ManifestAsset


class ScheduleResponse(BaseModel):
    station_id: uuid.UUID
    revision_id: uuid.UUID
    revision: int
    catalog_version: int
    covered_from: datetime
    covered_to: datetime
    published_at: datetime
    emergency: bool
    server_time: datetime
    items: list[ScheduleItemView]
    current_item: ScheduleItemView | None = None
    next_item: ScheduleItemView | None = None


class PublicNowPlaying(BaseModel):
    station: PublicStationView
    server_time: datetime
    revision: int
    current_item: ScheduleItemView | None
    next_item: ScheduleItemView | None


class OfflineEntitlementRequest(BaseModel):
    revision_id: uuid.UUID
    allowed_from: datetime
    allowed_to: datetime


class OfflineEntitlementResponse(BaseModel):
    entitlement: str
    station_id: uuid.UUID
    device_id: uuid.UUID
    revision_id: uuid.UUID
    allowed_from: datetime
    allowed_to: datetime
    public_key: str
    issuer: str


class PlaybackSessionCreate(BaseModel):
    app_version: str = Field(min_length=1, max_length=50)
    client_type: str = Field(default="cli", pattern=r"^(cli|web)$")


class PlaybackSessionView(BaseModel):
    id: uuid.UUID
    station_id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None


class PlaybackEventInput(BaseModel):
    id: uuid.UUID
    event_type: str = Field(pattern=r"^(session_started|session_ended|item_started|item_completed|item_skipped|missing_asset|decode_error|sync_correction|heartbeat)$")
    sequence: int = Field(ge=0)
    client_time: datetime
    schedule_revision_id: uuid.UUID | None = None
    schedule_item_id: uuid.UUID | None = None
    position_ms: int | None = Field(default=None, ge=0)
    details: dict = Field(default_factory=dict)


class PlaybackEventBatch(BaseModel):
    events: list[PlaybackEventInput] = Field(min_length=1, max_length=500)


class PlaybackEventResult(BaseModel):
    id: uuid.UUID
    status: str


class PlaybackEventBatchResponse(BaseModel):
    results: list[PlaybackEventResult]


class PlaybackSessionEnd(BaseModel):
    ended_at: datetime | None = None


class MetricsResponse(BaseModel):
    station_id: uuid.UUID
    unique_listeners: int
    listening_minutes: float
    current_listeners: int
    event_counts: dict[str, int]
    player_versions: dict[str, int]
    clients: dict[str, dict[str, int | float]] = Field(default_factory=dict)


class HistoryEvent(BaseModel):
    id: uuid.UUID
    event_type: str
    client_time: datetime
    received_at: datetime
    position_ms: int | None
