# Playback and synchronization

## Play a directory in smart random order

Install either `mpv` or FFmpeg's `ffplay` and ensure the executable is on
`PATH`. Then run:

```powershell
web-radio-player play-directory "D:\Music"
```

The directory is scanned recursively for supported audio files. The player
shuffles them into a cycle and plays every file exactly once before reshuffling.
At a cycle boundary it also avoids immediately replaying the last song (unless
the directory contains only one song). It continues with fresh cycles until you
press `Ctrl+C`.

Use `--once` to stop after one complete pass, or select a backend explicitly:

```powershell
web-radio-player play-directory "D:\Music" --once --backend mpv
web-radio-player play-directory "D:\Music" --backend ffplay
```

Supported extensions are AAC, AIFF, FLAC, M4A, MP3, Ogg, Opus, WAV, and WMA.
This is local playback: it does not publish a catalog, require login, or
synchronize this ad-hoc queue with other players.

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

The schedule API also returns `current_item` and `next_item` as convenient
snapshots. The complete `items` window remains authoritative and lets a player
continue across multiple track boundaries while disconnected.

Before first playback on a device, map the station catalog to that device's
local folder in the same command:

```powershell
web-radio-player --server http://localhost:8000 play STATION_ID --root "D:\Music"
```

The mapping is cached, so later runs can omit `--root`. This repository does not
transfer audio bytes from the API; it distributes the synchronized timeline and
matches its asset hashes to local copies.

### Full-screen spectrum

Use the opt-in terminal visualizer when `ffmpeg` is installed and the player is
running in an interactive terminal:

```powershell
web-radio-player play STATION_ID --visualizer
# Equivalent: --display visualizer
```

It displays real frequency energy decoded from the current audio file, current
and next track metadata, progress, and timeline status. The default remains
`--display compact`; use `--display none` for services and headless sessions.
The alternate screen and cursor are restored on normal exit or `Ctrl+C`.

Customization examples:

```powershell
# More detail and a faster refresh
web-radio-player play STATION_ID --visualizer --visualizer-bands 32 --visualizer-fps 20

# Compatible rendering for terminals without Unicode block glyphs
web-radio-player play STATION_ID --visualizer --visualizer-style ascii
```

Supported band counts are 8, 16, 24, and 32; supported refresh rates are 5, 10,
15, and 20 frames per second. Lower values reduce CPU usage. When connectivity
is lost, the status changes to `offline (cached timeline)` while playback
continues from the downloaded schedule window.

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
