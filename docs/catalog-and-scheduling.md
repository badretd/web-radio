# Catalog and scheduling

## Asset identity and scanning

Each asset has a server-generated UUID. File matching uses SHA-256 over the exact
file bytes. Tags and filenames are not identities because users can edit them.
The scanner reports:

- hash, byte size, duration in milliseconds, codec, sample rate, and channels;
- normalized title, artist, album, track/disc number, and optional artwork hash;
- asset kind: `music`, `voice_drop`, `jingle`, or `other`.

The scan endpoint accepts metadata in batches. A dry-run returns added, changed,
duplicate, and absent assets. Only an explicit publish creates the next immutable
manifest version. An absent file is marked unavailable in the next manifest; it
is not hard-deleted while referenced by a schedule or historical event.

Hashing large libraries is expensive. Clients SHOULD cache `(path, size, modified
time, hash)` locally, but MUST recalculate when size or modified time changes.
For strict verification they MAY offer a full rehash.

## Local reconciliation

After downloading a manifest, a player scans its chosen roots and creates a local
`asset_id -> path` mapping when hashes match. Duplicate matches require a stable
choice but are not an error. Reconciliation displays matched, missing, mismatched,
and ignored totals. Only the hash and status may be reported to the server.

## Draft schedules

A draft is an ordered queue. The first item contains an absolute start; each
following item normally omits its start and the server derives it from the exact
end of the preceding item. An explicit later start creates intentional silence.
Items also contain optional cue-in/cue-out and display notes. They may not
overlap. The effective interval is:

```text
[starts_at, starts_at + (cue_out_ms - cue_in_ms))
```

If cue-out is omitted, the catalog duration is used. Publishing fails when an
asset is unavailable, duration is invalid, items overlap, or the requested range
contains unresolved local-time ambiguity.

## Publication and revisions

Editing happens in a mutable draft. Publishing validates the full affected range
inside a transaction and creates an immutable, monotonically increasing revision.
A revision records who published it, when, catalog version, covered interval, and
all item snapshots. Players fetch revisions rather than mutable rows.

Changing an already published future period creates a new revision; it never
mutates a downloaded revision. The API uses optimistic concurrency (`If-Match`
with the draft version) to prevent lost edits.

Recommended policy: freeze items starting within five minutes unless an admin
performs an emergency publish. Online players receive the change immediately;
offline players continue their downloaded revision and report the revision they
actually used.

## Smart 24/7 catalog shuffle

After publishing a catalog, enable the station's persistent shuffle mode:

```powershell
web-radio-player schedule-catalog-shuffle STATION_ID
```

The server immediately publishes seven days of continuous shared schedule. It
keeps a persisted shuffle bag: each available catalog asset is scheduled once
before any asset is selected again. A new bag is shuffled only after the old one
is empty, and its first track cannot equal the preceding bag's last track unless
the catalog contains only one asset. All listeners consume the same immutable
schedule, so random selection happens once on the server rather than separately
on each player.

When a player requests time beyond the current window, the server automatically
publishes the next window and continues from the saved bag. Choose a window from
1 to 31 days with `--days`; seven days is the default:

```powershell
web-radio-player schedule-catalog-shuffle STATION_ID --days 14
```

Every available catalog entry must have a positive duration. Publish catalog
changes normally; newly added tracks join after the current bag is exhausted,
while unavailable tracks are removed from the remaining bag. `--seed` is useful
for reproducible testing, and `--starts-at` accepts an offset-aware ISO timestamp
when playback should begin at a specific instant.

If configuration reports `catalog_duration_missing`, upgrade/reinstall the
player, scan and publish the catalog again, then retry the command. The scanner
uses Mutagen to read durations from compressed formats; an old catalog published
before this support was added retains its missing duration snapshots.
