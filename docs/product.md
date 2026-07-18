# Product and workflows

## Goals

Web Radio gives a small trusted group a shared, radio-like listening experience
without sending the music through the server. Everyone hears the scheduled asset
at approximately the same position, may cache a schedule for offline use, and can
rejoin live playback after network interruption. Station administrators can see
aggregate and per-member listening history subject to disclosed privacy rules.

## Actors

- **Owner** creates the station, manages all settings and membership.
- **Admin** imports catalog metadata, edits and publishes schedules, and views
  station metrics.
- **Scheduler** edits schedules but cannot manage members or retention settings.
- **Listener** registers devices, reconciles a local library, and listens.

One user can belong to multiple stations with a different role in each.

## Primary workflow

1. An owner creates a station and invites members.
2. An admin scans the canonical folder with the local scanner. The scanner reads
   tags, duration, and audio properties and computes a SHA-256 content hash.
3. The admin previews differences, then uploads metadata and hashes—not music—to
   the server. Publishing produces a numbered catalog manifest.
4. Every listener chooses their corresponding local folder. Their player scans
   it and maps files to manifest asset IDs by hash. Paths never leave the device.
5. A scheduler builds a UTC timeline, validates gaps and overlaps, then publishes
   an immutable revision.
6. Players fetch the current revision and a future window, synchronize clocks,
   and play the item whose interval contains the current station time.
7. Players periodically submit batched playback events. Loss of connectivity
   does not stop playback while a cached revision and required files exist.

## Voice drops

A voice drop is an asset with `kind=voice_drop`. The preferred workflow is to
place it in the shared folder before all listeners reconcile. A later feature may
allow distribution of small station-owned drops; it must be opt-in, size-limited,
malware-scanned, and covered by an explicit rights declaration.

## Expected failure states

The UI must distinguish these cases rather than silently skipping them:

- asset missing locally;
- local file hash differs from the manifest;
- no published schedule covers the current time;
- schedule cached but required asset not available;
- device clock offset cannot be estimated reliably;
- authorization expired while offline;
- a newer schedule revision exists than the cached one.

For a missing asset, continue the absolute timeline with silence and join the
next playable item at its scheduled offset. Never shift later items forward.

## Deliberate non-goals for version 1

- hosting or streaming the shared music library;
- public radio discovery or anonymous listening;
- DRM or prevention of copying local files;
- automatic DJ transitions, loudness normalization, or crossfade;
- collaborative real-time schedule editing;
- billing and subscription management.

