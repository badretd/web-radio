import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .models import (
    Asset, AssetStatus, AuditEvent, CatalogEntry, CatalogVersion, Device,
    CatalogShuffleConfig, LoginSession, RefreshToken, ScheduleDraft, ScheduleItem, ScheduleRevision, Station, User, utcnow,
)
from .schemas import CatalogImportItem, ScheduleDraftItem
from .security import TokenManager, keyed_token_hash, new_opaque_token


def audit(
    db: Session,
    action: str,
    target_type: str,
    *,
    actor_user_id: uuid.UUID | None = None,
    station_id: uuid.UUID | None = None,
    target_id: object | None = None,
    details: dict | None = None,
) -> None:
    db.add(
        AuditEvent(
            station_id=station_id,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            details=details or {},
        )
    )


def issue_refresh_token(db: Session, session: LoginSession, settings: Settings) -> str:
    raw = new_opaque_token()
    db.add(
        RefreshToken(
            session_id=session.id,
            token_hash=keyed_token_hash(raw, settings.refresh_hash_key),
            expires_at=session.expires_at,
        )
    )
    return raw


def token_pair(
    db: Session, session: LoginSession, settings: Settings, manager: TokenManager
) -> tuple[str, str]:
    access = manager.create_access_token(
        str(session.user_id), str(session.id), str(session.device_id)
    )
    refresh = issue_refresh_token(db, session, settings)
    return access, refresh


def rotate_refresh_token(
    db: Session, raw_token: str, settings: Settings, manager: TokenManager
) -> tuple[str, str]:
    token_hash = keyed_token_hash(raw_token, settings.refresh_hash_key)
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    if token is None:
        raise ApiError(401, "invalid_refresh_token", "The refresh token is invalid")
    session = token.session
    now = utcnow()
    if token.used_at is not None:
        session.revoked_at = now
        audit(
            db,
            "auth.refresh_reuse",
            "session",
            actor_user_id=session.user_id,
            target_id=session.id,
        )
        db.commit()
        raise ApiError(401, "refresh_token_reused", "The session has been revoked")
    if (
        token.expires_at.replace(tzinfo=timezone.utc) <= now
        or session.revoked_at is not None
        or session.device.revoked_at is not None
    ):
        raise ApiError(401, "invalid_refresh_token", "The refresh token is invalid")
    token.used_at = now
    session.device.last_seen_at = now
    access, refresh = token_pair(db, session, settings, manager)
    db.commit()
    return access, refresh


def revoke_device(db: Session, device: Device, actor_user_id: uuid.UUID) -> None:
    now = utcnow()
    device.revoked_at = now
    db.execute(
        update(LoginSession)
        .where(LoginSession.device_id == device.id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    audit(db, "device.revoked", "device", actor_user_id=actor_user_id, target_id=device.id)


def asset_snapshot(asset: Asset) -> dict:
    return {
        "sha256": asset.sha256,
        "byte_size": asset.byte_size,
        "duration_ms": asset.duration_ms,
        "codec": asset.codec,
        "sample_rate": asset.sample_rate,
        "channels": asset.channels,
        "kind": asset.kind.value,
        "status": asset.status.value,
        "metadata": asset.metadata_json,
    }


def import_snapshot(item: CatalogImportItem, status: AssetStatus = AssetStatus.available) -> dict:
    return {
        **item.model_dump(mode="json"),
        "status": status.value,
    }


def latest_catalog(db: Session, station_id: uuid.UUID) -> CatalogVersion | None:
    return db.scalar(
        select(CatalogVersion)
        .where(CatalogVersion.station_id == station_id)
        .order_by(CatalogVersion.version.desc())
        .limit(1)
    )


def preview_catalog(db: Session, station_id: uuid.UUID, items: list[CatalogImportItem]) -> dict:
    latest = latest_catalog(db, station_id)
    current = {entry.asset.sha256: entry for entry in latest.entries} if latest else {}
    known = {
        asset.sha256: asset
        for asset in db.scalars(select(Asset).where(Asset.station_id == station_id)).all()
    }
    unique: dict[str, CatalogImportItem] = {}
    duplicate_hashes: list[str] = []
    for item in items:
        previous = unique.get(item.sha256)
        if previous is not None:
            if previous != item:
                raise ApiError(422, "hash_metadata_conflict", "The same hash has conflicting import metadata")
            duplicate_hashes.append(item.sha256)
        else:
            unique[item.sha256] = item

    result: dict[str, list[dict]] = {"added": [], "changed": [], "duplicate": [], "absent": []}
    for sha256, item in unique.items():
        asset = known.get(sha256)
        ref = {"sha256": sha256, "asset_id": asset.id if asset else None}
        if asset is None:
            result["added"].append(ref)
        elif sha256 not in current or current[sha256].snapshot != import_snapshot(item):
            result["changed"].append(ref)
    for sha256 in duplicate_hashes:
        asset = known.get(sha256)
        result["duplicate"].append({"sha256": sha256, "asset_id": asset.id if asset else None})
    for sha256, entry in current.items():
        if sha256 not in unique and entry.snapshot.get("status") == AssetStatus.available.value:
            result["absent"].append({"sha256": sha256, "asset_id": entry.asset_id})
    return {"current_version": latest.version if latest else 0, **result}


def publish_catalog(
    db: Session, station_id: uuid.UUID, publisher_user_id: uuid.UUID,
    items: list[CatalogImportItem], *, commit: bool = True,
) -> CatalogVersion:
    # Authentication queries start a deferred SQLite transaction. Restart it as
    # IMMEDIATE so concurrent publishers cannot choose the same station version.
    if db.bind and db.bind.dialect.name == "sqlite":
        db.commit()
        db.execute(text("BEGIN IMMEDIATE"))
    else:
        db.execute(select(Station.id).where(Station.id == station_id).with_for_update())
    preview_catalog(db, station_id, items)  # validates duplicate hash conflicts
    unique = {item.sha256: item for item in items}
    known = {
        asset.sha256: asset
        for asset in db.scalars(select(Asset).where(Asset.station_id == station_id)).all()
    }
    for item in unique.values():
        asset = known.get(item.sha256)
        if asset is None:
            asset = Asset(station_id=station_id, **item.model_dump(mode="python", exclude={"metadata"}), status=AssetStatus.available)
            asset.metadata_json = item.metadata.model_dump(mode="json")
            db.add(asset)
            db.flush()
            known[item.sha256] = asset
        else:
            asset.kind = item.kind
            asset.byte_size = item.byte_size
            asset.duration_ms = item.duration_ms
            asset.codec = item.codec
            asset.sample_rate = item.sample_rate
            asset.channels = item.channels
            asset.metadata_json = item.metadata.model_dump(mode="json")
            asset.status = AssetStatus.available

    latest = latest_catalog(db, station_id)
    previous_assets = {entry.asset.sha256: entry.asset for entry in latest.entries} if latest else {}
    version = (latest.version if latest else 0) + 1
    catalog = CatalogVersion(station_id=station_id, version=version, publisher_user_id=publisher_user_id)
    db.add(catalog)
    db.flush()
    manifest_assets = list(known[sha] for sha in unique)
    for sha256, asset in previous_assets.items():
        if sha256 not in unique:
            asset.status = AssetStatus.unavailable
            manifest_assets.append(asset)
    for position, asset in enumerate(manifest_assets):
        db.add(CatalogEntry(catalog_version_id=catalog.id, asset_id=asset.id, position=position, snapshot=asset_snapshot(asset)))
    audit(db, "catalog.published", "catalog_version", actor_user_id=publisher_user_id,
          station_id=station_id, target_id=catalog.id, details={"version": version, "asset_count": len(manifest_assets)})
    if commit:
        db.commit()
        db.refresh(catalog)
    else:
        db.flush()
    return catalog


def validate_schedule(db: Session, station_id: uuid.UUID, items: list[ScheduleDraftItem], starts_at: datetime | None = None) -> tuple[list[dict], list[dict]]:
    asset_ids = {item.asset_id for item in items if item.asset_id}
    assets = {asset.id: asset for asset in db.scalars(
        select(Asset).where(Asset.station_id == station_id, Asset.id.in_(asset_ids))
    ).all()} if asset_ids else {}
    errors: list[dict] = []
    normalized: list[dict] = []
    cursor = starts_at or utcnow()
    catalog = latest_catalog(db, station_id)
    for position, item in enumerate(items):
        if item.starts_at is not None:
            requested_start = item.starts_at.astimezone(timezone.utc)
            if requested_start < cursor:
                errors.append({"position": position, "code": "schedule_overlap"})
                continue
            cursor = requested_start
        if item.block_type == "pause":
            cursor += timedelta(milliseconds=item.pause_ms or 0)
            continue
        if item.block_type == "catalog":
            if catalog is None:
                errors.append({"position": position, "code": "catalog_not_published"})
                continue
            expanded = [ScheduleDraftItem(asset_id=entry.asset_id, notes=item.notes)
                        for entry in catalog.entries if entry.asset.status == AssetStatus.available]
            if not expanded:
                errors.append({"position": position, "code": "catalog_empty"})
            nested_errors, nested = validate_schedule(db, station_id, expanded, cursor)
            errors.extend({**error, "position": position} for error in nested_errors)
            normalized.extend(nested)
            if nested:
                cursor = nested[-1]["starts_at"] + timedelta(milliseconds=nested[-1]["duration_ms"])
            continue
        asset = assets.get(item.asset_id)
        if asset is None:
            errors.append({"position": position, "code": "asset_not_found"})
            continue
        if asset.status != AssetStatus.available:
            errors.append({"position": position, "code": "asset_unavailable"})
        cue_out = item.cue_out_ms if item.cue_out_ms is not None else asset.duration_ms
        if cue_out is None or cue_out <= item.cue_in_ms:
            errors.append({"position": position, "code": "invalid_duration"})
            continue
        effective = cue_out - item.cue_in_ms
        if item.duration_ms is not None and item.duration_ms != effective:
            errors.append({"position": position, "code": "duration_mismatch"})
        repeats = item.repeat_count if item.block_type == "loop" else 1
        for _ in range(repeats):
            normalized.append({
                "asset_id": item.asset_id, "starts_at": cursor, "duration_ms": effective,
                "cue_in_ms": item.cue_in_ms, "cue_out_ms": cue_out, "notes": item.notes,
                "asset": asset,
            })
            cursor += timedelta(milliseconds=effective)
    return errors, normalized


def publish_schedule(db: Session, station_id: uuid.UUID, publisher_user_id: uuid.UUID, emergency: bool) -> ScheduleRevision:
    if db.bind and db.bind.dialect.name == "sqlite":
        db.commit()
        db.execute(text("BEGIN IMMEDIATE"))
    else:
        db.execute(select(Station.id).where(Station.id == station_id).with_for_update())
    draft = db.get(ScheduleDraft, station_id)
    if draft is None or not draft.items:
        raise ApiError(422, "empty_schedule", "The schedule draft is empty")
    items = [ScheduleDraftItem.model_validate(item) for item in draft.items]
    # Explicit starts remain supported for API/CLI compatibility. The studio omits
    # starts_at, which anchors the published sequence to the moment of publication.
    anchor = items[0].starts_at if items and items[0].starts_at is not None else utcnow()
    errors, normalized = validate_schedule(db, station_id, items, anchor)
    if errors:
        raise ApiError(422, "invalid_schedule", "The schedule cannot be published", {"errors": errors})
    if not normalized:
        raise ApiError(422, "empty_schedule", "The schedule contains no playable tracks")
    catalog = latest_catalog(db, station_id)
    if catalog is None:
        raise ApiError(422, "catalog_not_published", "A catalog must be published first")
    latest = db.scalar(select(ScheduleRevision).where(ScheduleRevision.station_id == station_id)
                       .order_by(ScheduleRevision.revision.desc()).limit(1))
    revision = ScheduleRevision(
        station_id=station_id, revision=(latest.revision if latest else 0) + 1,
        catalog_version=catalog.version, publisher_user_id=publisher_user_id, emergency=emergency,
        covered_from=normalized[0]["starts_at"],
        covered_to=normalized[-1]["starts_at"] + timedelta(milliseconds=normalized[-1]["duration_ms"]),
    )
    db.add(revision)
    db.flush()
    for position, item in enumerate(normalized):
        asset = item.pop("asset")
        db.add(ScheduleItem(schedule_revision_id=revision.id, position=position,
                            asset_snapshot=asset_snapshot(asset), **item))
    audit(db, "schedule.published", "schedule_revision", actor_user_id=publisher_user_id,
          station_id=station_id, target_id=revision.id, details={"revision": revision.revision})
    db.commit()
    db.refresh(revision)
    return revision


def extend_catalog_shuffle(db: Session, config: CatalogShuffleConfig, through: datetime) -> ScheduleRevision:
    """Publish the next contiguous smart-shuffle window and persist its bag state."""
    import random

    catalog = latest_catalog(db, config.station_id)
    if catalog is None:
        raise ApiError(422, "catalog_not_published", "A catalog must be published first")
    assets = {str(entry.asset_id): entry.asset for entry in catalog.entries
              if entry.asset.status == AssetStatus.available}
    invalid = [asset_id for asset_id, asset in assets.items()
               if asset.duration_ms is None or asset.duration_ms <= 0]
    if invalid:
        raise ApiError(422, "catalog_duration_missing",
                       "Every available catalog asset needs a positive duration",
                       {"asset_ids": invalid})
    if not assets:
        raise ApiError(422, "catalog_empty", "The catalog has no available assets")
    remaining = [value for value in config.remaining_asset_ids if value in assets]
    cursor = config.next_starts_at
    if cursor.tzinfo is None:
        cursor = cursor.replace(tzinfo=timezone.utc)
    generated: list[tuple[Asset, datetime]] = []
    while cursor < through:
        if not remaining:
            remaining = list(assets)
            random.Random(f"{config.seed}:{config.cycle}").shuffle(remaining)
            config.cycle += 1
            if len(remaining) > 1 and remaining[-1] == config.last_asset_id:
                remaining[0], remaining[-1] = remaining[-1], remaining[0]
        asset_id = remaining.pop()
        asset = assets[asset_id]
        generated.append((asset, cursor))
        cursor += timedelta(milliseconds=asset.duration_ms)
        config.last_asset_id = asset_id
    latest = db.scalar(select(ScheduleRevision).where(ScheduleRevision.station_id == config.station_id)
                       .order_by(ScheduleRevision.revision.desc()).limit(1))
    revision = ScheduleRevision(
        station_id=config.station_id, revision=(latest.revision if latest else 0) + 1,
        catalog_version=catalog.version, publisher_user_id=config.publisher_user_id,
        emergency=False, covered_from=generated[0][1], covered_to=cursor,
    )
    db.add(revision)
    db.flush()
    for position, (asset, starts_at) in enumerate(generated):
        db.add(ScheduleItem(
            schedule_revision_id=revision.id, position=position, asset_id=asset.id,
            starts_at=starts_at, duration_ms=asset.duration_ms, cue_in_ms=0,
            cue_out_ms=asset.duration_ms, notes="catalog-shuffle",
            asset_snapshot=asset_snapshot(asset),
        ))
    config.remaining_asset_ids = remaining
    config.next_starts_at = cursor
    audit(db, "schedule.catalog_shuffle_extended", "schedule_revision",
          actor_user_id=config.publisher_user_id, station_id=config.station_id,
          target_id=revision.id, details={"revision": revision.revision})
    db.commit()
    db.refresh(revision)
    return revision
