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
    assert fetched.json()["current_item"] is None
    assert fetched.json()["next_item"]["asset_id"] == asset_id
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


def test_schedule_derives_each_start_from_previous_track(client, station):
    owner, radio = station
    asset_id = _publish_asset(client, radio, owner)
    url = f"/api/v1/stations/{radio['id']}/schedule/draft"
    etag = client.get(url, headers=owner["headers"]).headers["etag"]
    starts = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=10)
    body = {"items": [{"asset_id": asset_id, "starts_at": starts.isoformat()},
                      {"asset_id": asset_id}, {"asset_id": asset_id}]}
    assert client.put(url, headers={**owner["headers"], "If-Match": etag}, json=body).status_code == 200
    published = client.post(url + ":publish", headers=owner["headers"], json={})
    assert published.status_code == 201
    items = published.json()["items"]
    parse = lambda value: datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parse(items[1]["starts_at"]) == starts + timedelta(seconds=10)
    assert parse(items[2]["starts_at"]) == starts + timedelta(seconds=20)


def test_schedule_honors_explicit_gaps_and_rejects_backwards_starts(client, station):
    owner, radio = station
    asset_id = _publish_asset(client, radio, owner)
    url = f"/api/v1/stations/{radio['id']}/schedule/draft"
    starts = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=10)
    gap_start = starts + timedelta(seconds=30)
    etag = client.get(url, headers=owner["headers"]).headers["etag"]
    body = {"items": [
        {"asset_id": asset_id, "starts_at": starts.isoformat()},
        {"asset_id": asset_id, "starts_at": gap_start.isoformat()},
    ]}
    assert client.put(url, headers={**owner["headers"], "If-Match": etag}, json=body).status_code == 200
    published = client.post(url + ":publish", headers=owner["headers"], json={})
    assert published.status_code == 201
    assert datetime.fromisoformat(published.json()["items"][1]["starts_at"].replace("Z", "+00:00")) == gap_start

    draft = client.get(url, headers=owner["headers"])
    backwards = {"items": [
        {"asset_id": asset_id, "starts_at": starts.isoformat()},
        {"asset_id": asset_id, "starts_at": (starts + timedelta(seconds=5)).isoformat()},
    ]}
    assert client.put(url, headers={**owner["headers"], "If-Match": draft.headers["etag"]},
                      json=backwards).status_code == 200
    validation = client.post(url + ":validate", headers=owner["headers"]).json()
    assert validation["valid"] is False
    assert validation["errors"] == [{"position": 1, "code": "schedule_overlap"}]


def test_catalog_shuffle_publishes_no_repeat_cycles_and_auto_extends(client, station):
    owner, radio = station
    assets = []
    for index in range(3):
        assets.append({"sha256": str(index) * 64, "byte_size": 10,
                       "duration_ms": 21_600_000, "codec": "mp3",
                       "kind": "music", "metadata": {"title": f"Track {index}"}})
    published = client.post(
        f"/api/v1/stations/{radio['id']}/catalog/imports:publish",
        headers=owner["headers"], json={"assets": assets})
    assert published.status_code == 201
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=1)
    configured = client.put(
        f"/api/v1/stations/{radio['id']}/schedule/catalog-shuffle",
        headers=owner["headers"],
        json={"horizon_days": 1, "starts_at": start.isoformat(), "seed": "test-seed"})
    assert configured.status_code == 200
    assert configured.json()["enabled"] is True
    saved = client.get(
        f"/api/v1/stations/{radio['id']}/schedule/catalog-shuffle",
        headers=owner["headers"])
    assert saved.status_code == 200
    assert saved.json()["enabled"] is True
    assert saved.json()["horizon_days"] == 1
    first = client.get(
        f"/api/v1/stations/{radio['id']}/schedule", headers=owner["headers"],
        params={"from": start.isoformat(), "to": (start + timedelta(days=1)).isoformat()})
    ids = [item["asset_id"] for item in first.json()["items"]]
    assert len(set(ids[:3])) == 3
    assert ids[2] != ids[3]
    covered_to = datetime.fromisoformat(first.json()["covered_to"].replace("Z", "+00:00"))
    extended = client.get(
        f"/api/v1/stations/{radio['id']}/schedule", headers=owner["headers"],
        params={"from": covered_to.isoformat(),
                "to": (covered_to + timedelta(hours=1)).isoformat()})
    assert extended.status_code == 200
    assert extended.json()["revision"] == first.json()["revision"] + 1
    assert extended.json()["items"][0]["asset_id"] != ids[-1]
