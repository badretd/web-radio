# Playback and synchronization

## Timeline algorithm

1. Estimate `server_time - local_wall_time` from several `/time` requests using
   the lowest-round-trip samples.
2. Anchor the estimate to a monotonic clock so wall-clock adjustments do not move
   playback unexpectedly.
3. Select the newest applicable published revision.
4. Find the item whose UTC interval contains estimated server time.
5. Seek to `cue_in_ms + (now - starts_at)` and begin playback.
6. Keep later item boundaries fixed to the schedule, regardless of load delays or
   missing files.

The target for a healthy LAN/Internet connection is start alignment within 250
ms. This is a product target, not a hard real-time guarantee. Measure actual start
error and expose it in diagnostics.

## Drift handling

Recheck time periodically and after reconnect/resume. Small drift SHOULD be
corrected gradually where the audio backend supports rate adjustment. For drift
over 500 ms, seek at a safe point or the next item boundary. Never repeatedly
seek around a threshold; use hysteresis.

WebSocket notifications announce new revisions and invalidate caches, but are not
the clock source. Playback remains correct if notifications are delayed because
the timeline uses absolute timestamps and clients poll as a fallback.

## Offline playback

“Download schedule” stores a signed schedule response, its manifest, and the
asset availability map for a selected UTC range. It does not copy music. Before
confirming readiness, the client verifies that every referenced asset is mapped
and readable.

An offline entitlement includes station, device, allowed range, revision ID, and
expiry and is signed by the server. The default maximum window is seven days.
After access is revoked, already-issued entitlements remain usable until expiry;
administrators must understand this tradeoff.

Pending playback events are stored locally with stable UUIDs and uploaded after
reconnection. The server deduplicates by event ID.

## Resume and revision selection

On reconnect, a player compares revision IDs. If a newer revision changes future
items, switch to it. If it changes the item currently playing, default to the new
timeline at the next boundary; an emergency flag may force immediate seek. Store
the applied revision ID in every playback event.

## Audio behavior

- Validate readability and hash during reconciliation, not at every play.
- Pre-open the next asset shortly before its boundary.
- Use schedule duration as authoritative; report material decoder-duration
  differences to the user.
- On decode failure, emit an error event, play silence for the remaining interval,
  and continue at the next absolute boundary.

