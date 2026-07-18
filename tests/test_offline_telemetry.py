import uuid
from datetime import datetime, timedelta, timezone

from player.core.cache import PlayerCache
from server.app.security import OfflineTokenManager


def prepared_schedule(client, station):
    owner, radio = station
    catalog = {"assets": [{"sha256": "e" * 64, "byte_size": 5, "duration_ms": 3_600_000,
                            "codec": "mp3", "sample_rate": 44100, "channels": 2,
                            "kind": "music", "metadata": {}}]}
    client.post(f"/api/v1/stations/{radio['id']}/catalog/imports:publish",
                headers=owner["headers"], json=catalog)
    manifest = client.get(f"/api/v1/stations/{radio['id']}/catalog/manifest",
                          headers=owner["headers"]).json()
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=1)
    draft_url = f"/api/v1/stations/{radio['id']}/schedule/draft"
    response = client.get(draft_url, headers=owner["headers"])
    client.put(draft_url, headers={**owner["headers"], "If-Match": response.headers["etag"]},
               json={"items": [{"asset_id": manifest["assets"][0]["asset_id"],
                                 "starts_at": start.isoformat(), "duration_ms": 3_600_000}]})
    schedule = client.post(draft_url + ":publish", headers=owner["headers"], json={}).json()
    return owner, radio, manifest, schedule, start


def test_signed_offline_entitlement_and_player_readiness(client, station, settings, tmp_path):
    owner, radio, manifest, schedule, start = prepared_schedule(client, station)
    end = start + timedelta(minutes=30)
    response = client.post(f"/api/v1/stations/{radio['id']}/offline-entitlements",
        headers=owner["headers"], json={"revision_id": schedule["revision_id"],
        "allowed_from": start.isoformat(), "allowed_to": end.isoformat()})
    assert response.status_code == 200
    entitlement = response.json()
    claims = OfflineTokenManager(settings).decode(entitlement["entitlement"])
    assert claims["device_id"]
    assert claims["revision_id"] == schedule["revision_id"]
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"audio")
    cache = PlayerCache(tmp_path / "player.db")
    try:
        asset_id = manifest["assets"][0]["asset_id"]
        cache.connection.execute("INSERT INTO mappings VALUES (?, ?, ?, ?)",
                                 (radio["id"], asset_id, str(audio), "e" * 64))
        cache.connection.commit()
        assert cache.store_offline_bundle(schedule, manifest, entitlement)["ready"] is True
        assert cache.offline_bundle(radio["id"], start + timedelta(minutes=2))["schedule"]["revision"] == 1
    finally:
        cache.close()


def test_durable_queue_uploads_idempotently_and_metrics_are_scoped(client, station, tmp_path):
    owner, radio = station
    started = client.post(f"/api/v1/stations/{radio['id']}/playback-sessions",
                          headers=owner["headers"], json={"app_version": "test-1"})
    assert started.status_code == 201
    session_id = started.json()["id"]
    event_id = str(uuid.uuid4())
    event = {"id": event_id, "event_type": "heartbeat", "sequence": 1,
             "client_time": datetime.now(timezone.utc).isoformat(), "position_ms": 1000, "details": {}}
    url = f"/api/v1/playback-sessions/{session_id}/events:batch"
    assert client.post(url, headers=owner["headers"], json={"events": [event]}).json()["results"][0]["status"] == "accepted"
    assert client.post(url, headers=owner["headers"], json={"events": [event]}).json()["results"][0]["status"] == "duplicate"
    metrics = client.get(f"/api/v1/stations/{radio['id']}/metrics", headers=owner["headers"]).json()
    assert metrics["unique_listeners"] == 1
    assert metrics["event_counts"] == {"heartbeat": 1}
    assert metrics["player_versions"] == {"test-1": 1}
    cache = PlayerCache(tmp_path / "queue.db")
    try:
        queued = cache.enqueue_event(session_id, 2, {"event_type": "session_ended",
            "client_time": datetime.now(timezone.utc).isoformat(), "details": {}})
        assert cache.pending_event_batches()[0]["events"][0]["id"] == queued
        cache.mark_events_uploaded([queued])
        assert cache.pending_event_batches() == []
    finally:
        cache.close()


def test_offline_window_is_bounded(client, station):
    owner, radio, _, schedule, start = prepared_schedule(client, station)
    response = client.post(f"/api/v1/stations/{radio['id']}/offline-entitlements",
        headers=owner["headers"], json={"revision_id": schedule["revision_id"],
        "allowed_from": start.isoformat(), "allowed_to": (start + timedelta(days=8)).isoformat()})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_offline_range"
