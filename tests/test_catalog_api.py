import uuid

from sqlalchemy import select

from server.app.models import Asset, AssetStatus, AuditEvent, CatalogEntry, CatalogVersion, Membership, Role, User


def asset_payload(seed: str = "a", **changes):
    payload = {
        "sha256": seed * 64,
        "byte_size": 123,
        "duration_ms": 4_000,
        "codec": "mp3",
        "sample_rate": 44_100,
        "channels": 2,
        "kind": "music",
        "metadata": {
            "title": f"Track {seed}", "artist": "Artist", "album": "Album",
            "track_number": 1, "disc_number": 1, "artwork_hash": None,
        },
    }
    payload.update(changes)
    return payload


def catalog_url(station, suffix):
    return f"/api/v1/stations/{station['id']}/catalog/{suffix}"


def test_catalog_preview_publish_manifest_and_etag(client, station, db_factory):
    owner, created = station
    preview = client.post(catalog_url(created, "imports:preview"), headers=owner["headers"],
                          json={"assets": [asset_payload("A")]})
    assert preview.status_code == 200
    assert preview.json() == {
        "current_version": 0,
        "added": [{"sha256": "a" * 64, "asset_id": None}],
        "changed": [], "duplicate": [], "absent": [],
    }

    published = client.post(catalog_url(created, "imports:publish"), headers=owner["headers"],
                            json={"assets": [asset_payload("A")]})
    assert published.status_code == 201
    assert published.json()["version"] == 1
    assert published.json()["asset_count"] == 1

    manifest = client.get(catalog_url(created, "manifest"), headers=owner["headers"])
    assert manifest.status_code == 200
    assert manifest.json()["version"] == 1
    assert manifest.json()["assets"][0]["sha256"] == "a" * 64
    assert manifest.json()["assets"][0]["status"] == "available"
    assert manifest.headers["etag"].startswith('"catalog-')
    unchanged = client.get(catalog_url(created, "manifest"), headers={
        **owner["headers"], "If-None-Match": manifest.headers["etag"]
    })
    assert unchanged.status_code == 304
    assert unchanged.content == b""

    with db_factory() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "catalog.published")) is not None


def test_catalog_versions_are_immutable_and_asset_id_survives_metadata_change(client, station, db_factory):
    owner, created = station
    url = catalog_url(created, "imports:publish")
    first = asset_payload("b")
    assert client.post(url, headers=owner["headers"], json={"assets": [first]}).status_code == 201
    with db_factory() as db:
        original = db.scalar(select(CatalogEntry).join(CatalogVersion).where(CatalogVersion.version == 1))
        original_id, original_snapshot = original.asset_id, dict(original.snapshot)

    changed = asset_payload("b", duration_ms=5_000)
    preview = client.post(catalog_url(created, "imports:preview"), headers=owner["headers"], json={"assets": [changed]})
    assert preview.json()["changed"][0]["asset_id"] == str(original_id)
    assert client.post(url, headers=owner["headers"], json={"assets": [changed]}).json()["version"] == 2

    with db_factory() as db:
        versions = db.scalars(select(CatalogVersion).order_by(CatalogVersion.version)).all()
        assert [version.version for version in versions] == [1, 2]
        old_entry = db.scalar(select(CatalogEntry).where(CatalogEntry.catalog_version_id == versions[0].id))
        new_entry = db.scalar(select(CatalogEntry).where(CatalogEntry.catalog_version_id == versions[1].id))
        assert old_entry.snapshot == original_snapshot
        assert old_entry.snapshot["duration_ms"] == 4_000
        assert new_entry.snapshot["duration_ms"] == 5_000
        assert old_entry.asset_id == new_entry.asset_id == original_id


def test_absent_asset_becomes_unavailable_and_reappears_with_same_id(client, station, db_factory):
    owner, created = station
    publish = catalog_url(created, "imports:publish")
    client.post(publish, headers=owner["headers"], json={"assets": [asset_payload("c"), asset_payload("d")]})
    with db_factory() as db:
        original_id = db.scalar(select(Asset.id).where(Asset.sha256 == "c" * 64))

    preview = client.post(catalog_url(created, "imports:preview"), headers=owner["headers"],
                          json={"assets": [asset_payload("d")]})
    assert preview.json()["absent"] == [{"sha256": "c" * 64, "asset_id": str(original_id)}]
    client.post(publish, headers=owner["headers"], json={"assets": [asset_payload("d")]})
    manifest = client.get(catalog_url(created, "manifest"), headers=owner["headers"]).json()
    absent = next(asset for asset in manifest["assets"] if asset["sha256"] == "c" * 64)
    assert absent["status"] == "unavailable"

    client.post(publish, headers=owner["headers"], json={"assets": [asset_payload("c")]})
    manifest = client.get(catalog_url(created, "manifest"), headers=owner["headers"]).json()
    returned = next(asset for asset in manifest["assets"] if asset["sha256"] == "c" * 64)
    assert returned["asset_id"] == str(original_id)
    assert returned["status"] == "available"
    with db_factory() as db:
        assert db.get(Asset, original_id).status == AssetStatus.available


def test_duplicate_and_conflicting_hash_imports(client, station):
    owner, created = station
    preview_url = catalog_url(created, "imports:preview")
    item = asset_payload("e")
    duplicate = client.post(preview_url, headers=owner["headers"], json={"assets": [item, item]})
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] == [{"sha256": "e" * 64, "asset_id": None}]
    conflict = client.post(preview_url, headers=owner["headers"],
                           json={"assets": [item, {**item, "byte_size": 999}]})
    assert conflict.status_code == 422
    assert conflict.json()["error"]["code"] == "hash_metadata_conflict"


def test_catalog_authorization_and_unpublished_behavior(client, account, station, db_factory):
    owner, created = station
    outsider = account("catalog-outsider@example.com")
    listener = account("catalog-listener@example.com")
    with db_factory() as db:
        user = db.scalar(select(User).where(User.email == listener["email"]))
        db.add(Membership(station_id=uuid.UUID(created["id"]), user_id=user.id, role=Role.listener))
        db.commit()
    assert client.get(catalog_url(created, "manifest"), headers=owner["headers"]).json()["error"]["code"] == "catalog_not_published"
    assert client.post(catalog_url(created, "imports:preview"), headers=listener["headers"], json={"assets": []}).status_code == 404
    assert client.post(catalog_url(created, "imports:publish"), headers=listener["headers"], json={"assets": []}).status_code == 404
    assert client.get(catalog_url(created, "manifest"), headers=outsider["headers"]).status_code == 404


def test_catalog_payload_validation(client, station):
    owner, created = station
    url = catalog_url(created, "imports:preview")
    for item in (
        {**asset_payload("f"), "sha256": "not-a-hash"},
        {**asset_payload("f"), "byte_size": -1},
        {**asset_payload("f"), "channels": 0},
    ):
        response = client.post(url, headers=owner["headers"], json={"assets": [item]})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
