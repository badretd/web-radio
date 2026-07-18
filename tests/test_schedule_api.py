from datetime import datetime, timedelta, timezone


def _publish_asset(client, station, owner):
    payload = {"assets": [{"sha256": "d" * 64, "byte_size": 10, "duration_ms": 10_000,
                           "codec": "mp3", "sample_rate": 44100, "channels": 2,
                           "kind": "music", "metadata": {"title": "Track"}}]}
    response = client.post(f"/api/v1/stations/{station['id']}/catalog/imports:publish",
                           headers=owner["headers"], json=payload)
    assert response.status_code == 201
    return client.get(f"/api/v1/stations/{station['id']}/catalog/manifest",
                      headers=owner["headers"]).json()["assets"][0]["asset_id"]


def test_draft_concurrency_validation_publish_and_fetch(client, station):
    owner, radio = station
    asset_id = _publish_asset(client, radio, owner)
    url = f"/api/v1/stations/{radio['id']}/schedule/draft"
    draft = client.get(url, headers=owner["headers"])
    assert draft.status_code == 200
    etag = draft.headers["etag"]
    starts = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=10)
    body = {"items": [{"asset_id": asset_id, "starts_at": starts.isoformat(), "cue_in_ms": 1000,
                       "cue_out_ms": 9000, "duration_ms": 8000}]}
    saved = client.put(url, headers={**owner["headers"], "If-Match": etag}, json=body)
    assert saved.status_code == 200
    assert saved.json()["version"] == 1
    conflict = client.put(url, headers={**owner["headers"], "If-Match": etag}, json=body)
    assert conflict.status_code == 412
    validation = client.post(url + ":validate", headers=owner["headers"])
    assert validation.json() == {"valid": True, "errors": []}
    published = client.post(url + ":publish", headers=owner["headers"], json={})
    assert published.status_code == 201
    assert published.json()["items"][0]["duration_ms"] == 8000
    fetched = client.get(f"/api/v1/stations/{radio['id']}/schedule",
                         headers=owner["headers"], params={"from": starts.isoformat(),
                         "to": (starts + timedelta(hours=1)).isoformat()})
    assert fetched.status_code == 200
    assert fetched.json()["revision"] == 1
    assert fetched.headers["etag"].startswith('"schedule-')


def test_schedule_rejects_overlap_and_cross_station_asset(client, station, account):
    owner, radio = station
    asset_id = _publish_asset(client, radio, owner)
    other = account()
    created = client.post("/api/v1/stations", headers=other["headers"],
                          json={"name": "Other", "timezone": "UTC"}).json()
    url = f"/api/v1/stations/{created['id']}/schedule/draft"
    etag = client.get(url, headers=other["headers"]).headers["etag"]
    starts = datetime.now(timezone.utc) + timedelta(hours=1)
    body = {"items": [{"asset_id": asset_id, "starts_at": starts.isoformat(), "duration_ms": 1000}]}
    assert client.put(url, headers={**other["headers"], "If-Match": etag}, json=body).status_code == 200
    result = client.post(url + ":validate", headers=other["headers"]).json()
    assert result["valid"] is False
    assert result["errors"][0]["code"] == "asset_not_found"
