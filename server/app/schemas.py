import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .models import AssetKind, AssetStatus, Role


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=256)
    device_label: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=50)


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    status: str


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


class MeResponse(BaseModel):
    user: UserView
    memberships: list[MembershipView]
    devices: list[DeviceView]


class StationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str = Field(min_length=1, max_length=100)
    retention_days: int = Field(default=30, ge=1, le=365)


class StationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    timezone: str
    owner_user_id: uuid.UUID
    retention_days: int
    role: Role | None = None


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
