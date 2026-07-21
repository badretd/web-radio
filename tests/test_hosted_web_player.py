from datetime import datetime, timedelta, timezone
import io
import wave

from sqlalchemy import func, select

from server.app.models import (Asset, CatalogEntry, CatalogVersion, Membership,
                               PublicPlaybackEvent, ScheduleItem, ScheduleRevision)


def wav_bytes() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8_000)
        audio.writeframes(b"\0\0" * 8_000)
    return output.getvalue()


def test_hosted_upload_public_player_audio_and_metrics(client, station):
    owner, radio = station
    station_id = radio["id"]
    uploaded = client.post(
        f"/api/v1/stations/{station_id}/catalog/uploads:publish",
        headers=owner["headers"], data={"rights_declared": "true"},
        files=[("files", ("song.wav", wav_bytes(), "audio/wav"))])
    assert uploaded.status_code == 201
    assert uploaded.json()["uploaded_files"] == 1
    manifest = client.get(f"/api/v1/stations/{station_id}/catalog/manifest",
                          headers=owner["headers"]).json()
    asset_id = manifest["assets"][0]["asset_id"]
    start = datetime.now(timezone.utc) - timedelta(milliseconds=100)
    draft_url = f"/api/v1/stations/{station_id}/schedule/draft"
    etag = client.get(draft_url, headers=owner["headers"]).headers["etag"]
    assert client.put(draft_url, headers={**owner["headers"], "If-Match": etag}, json={"items": [{
        "asset_id": asset_id, "starts_at": start.isoformat(), "duration_ms": 1000,
    }]}).status_code == 200
    assert client.post(draft_url + ":publish", headers=owner["headers"], json={}).status_code == 201
    assert client.patch(f"/api/v1/stations/{station_id}/public", headers=owner["headers"],
                        json={"public": True}).status_code == 200

    stations = client.get("/api/v1/public/stations")
    assert stations.json()[0]["id"] == station_id
    now = client.get(f"/api/v1/public/stations/{station_id}/now")
    assert now.status_code == 200
    assert now.json()["current_item"]["asset_id"] == asset_id
    audio = client.get(f"/api/v1/public/stations/{station_id}/assets/{asset_id}/audio",
                       headers={"Range": "bytes=0-15"})
    assert audio.status_code == 206 and audio.content[:4] == b"RIFF"
    event = client.post(f"/api/v1/public/stations/{station_id}/events", json={
        "session_id": "anonymous-session", "event_type": "heartbeat",
        "asset_id": asset_id, "client_time": datetime.now(timezone.utc).isoformat(),
        "position_ms": 100,
    })
    assert event.status_code == 202
    metrics = client.get(f"/api/v1/stations/{station_id}/metrics", headers=owner["headers"]).json()
    assert metrics["event_counts"]["web_heartbeat"] == 1
    assert metrics["player_versions"]["web-public"] == 1


def test_web_pages_are_available_and_private_audio_is_hidden(client, station):
    assert client.get("/").status_code == 200
    assert client.get("/admin").status_code == 200
    assert "Web Radio" in client.get("/").text
    assert 'id="volume"' in client.get("/").text
    assert 'id="clearStation"' in client.get("/admin").text
    admin_script = client.get("/static/admin.js").text
    assert "sessionStorage" not in admin_script
    assert "browser_session:true" in admin_script
    assert "`/stations/${stationId}/content`" in admin_script
    assert "[hidden]{display:none!important}" in client.get("/static/enhancements.css").text
    player_script = client.get("/static/player.js").text
    assert "item.asset_id}:${item.starts_at}" in player_script
    assert "Audio took too long to load" in player_script
    assert "const drift=" not in player_script
    assert "recoverPlayback" not in player_script
    assert "async function crossBoundary()" in player_script
    assert "setTimeout(crossBoundary" in player_script
    assert "Waiting for next track" in player_script
    assert "setConnection('Waiting for next track',true);crossBoundary()" in player_script
    assert "audio.onended=()=>sync(true)" not in player_script
    enhancements = client.get("/static/enhancements.css").text
    assert "nav button.active{background:#183b35;color:#67efdc}" in enhancements
    assert "visibilitychange" in player_script
    assert client.get(f"/api/v1/public/stations/{station[1]['id']}/now").status_code == 404


def test_upload_requires_rights_declaration(client, station):
    response = client.post(
        f"/api/v1/stations/{station[1]['id']}/catalog/uploads:publish",
        headers=station[0]["headers"], data={"rights_declared": "false"},
        files=[("files", ("song.wav", wav_bytes(), "audio/wav"))])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "rights_declaration_required"


def test_public_listener_identity_survives_new_playback_sessions(client, station):
    owner, radio = station
    station_id = radio["id"]
    assert client.patch(f"/api/v1/stations/{station_id}/public", headers=owner["headers"],
                        json={"public": True}).status_code == 200
    url = f"/api/v1/public/stations/{station_id}/events"
    now = datetime.now(timezone.utc).isoformat()
    for session_id in ("page-session-one", "page-session-two"):
        assert client.post(url, json={
            "session_id": session_id, "listener_id": "stable-browser-listener",
            "event_type": "heartbeat", "client_time": now, "position_ms": 0,
        }).status_code == 202
    metrics = client.get(f"/api/v1/stations/{station_id}/metrics",
                         headers=owner["headers"]).json()
    assert metrics["unique_listeners"] == 1
    assert metrics["clients"]["web"]["unique_listeners"] == 1


def test_owner_can_clear_station_content_without_deleting_station(
        client, station, settings, db_factory):
    owner, radio = station
    station_id = radio["id"]
    uploaded = client.post(
        f"/api/v1/stations/{station_id}/catalog/uploads:publish",
        headers=owner["headers"], data={"rights_declared": "true"},
        files=[("files", ("song.wav", wav_bytes(), "audio/wav"))])
    asset_id = uploaded.json()["assets"][0]["asset_id"] if "assets" in uploaded.json() else client.get(
        f"/api/v1/stations/{station_id}/catalog/manifest", headers=owner["headers"]).json()["assets"][0]["asset_id"]
    draft_url = f"/api/v1/stations/{station_id}/schedule/draft"
    etag = client.get(draft_url, headers=owner["headers"]).headers["etag"]
    starts_at = datetime.now(timezone.utc).isoformat()
    assert client.put(draft_url, headers={**owner["headers"], "If-Match": etag}, json={
        "items": [{"asset_id": asset_id, "starts_at": starts_at, "duration_ms": 1000}]
    }).status_code == 200
    assert client.post(draft_url + ":publish", headers=owner["headers"], json={}).status_code == 201
    assert client.patch(f"/api/v1/stations/{station_id}/public", headers=owner["headers"],
                        json={"public": True}).status_code == 200
    assert client.post(f"/api/v1/public/stations/{station_id}/events", json={
        "session_id": "clear-test", "event_type": "heartbeat",
        "client_time": starts_at, "position_ms": 0,
    }).status_code == 202

    response = client.delete(f"/api/v1/stations/{station_id}/content", headers=owner["headers"])
    assert response.status_code == 204
    preserved = client.get(f"/api/v1/stations/{station_id}", headers=owner["headers"])
    assert preserved.status_code == 200 and preserved.json()["public"] is True
    assert client.get(f"/api/v1/stations/{station_id}/catalog/manifest",
                      headers=owner["headers"]).status_code == 404
    assert not list(settings.audio_storage_path.rglob("*.*"))
    with db_factory() as db:
        for model in (Asset, CatalogEntry, CatalogVersion, ScheduleItem,
                      ScheduleRevision, PublicPlaybackEvent):
            assert db.scalar(select(func.count()).select_from(model)) == 0
        assert db.scalar(select(func.count()).select_from(Membership)) == 1
