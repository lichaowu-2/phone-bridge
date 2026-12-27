# Adapting phone-bridge 1.0.4 · [中文](ADAPTING.zh-CN.md)

## Files and common edits

- `phone_bridge.py` parses commands, contacts the listener directly without system proxies and checks local resources. `bridge.py` owns binding, authentication, persistent sessions, ordering, retention and byte ranges. `forwarding.py` filters headers and relays one loopback origin.
- `phone.html` contains all browser markup, styles, translations and playback logic. Edit CSS for appearance and the `words` dictionary for both languages. Language follows the browser. `localStorage` holds the cursor for the current origin.
- `config.example.json` supplies defaults. Change `retain` in the data directory's config.json to a positive integer. Restarting with a smaller value removes old messages. Change `TTL` in bridge.py for both cookie and server expiry, then restart and revoke existing sessions.
- `tests/test_bridge.py` exercises the HTTP service and CLI. See [manual tests](MANUAL.md) for the browser. To replace Tailscale, use a trusted private network, bind to its IP and restrict access to the intended devices. If terminating HTTPS locally, preserve Host and Origin, enable `https` and list the public-facing private hostname.

## Storage

Use one data directory per listener. `token.txt` holds the generated credential. `sessions.lock` coordinates processes. The running service keeps `server.lock` locked, and the system releases it when the process ends, so the file itself can stay. `sessions.json` maps cookie hashes to login, last seen and highest fetched ID. `inbox/` holds JSON records and audio binaries. Numbered audio files without a record are removed at start. `sequence.json` stores the highest issued and removed IDs independently. Stop the service before moving data. Copy this file with the inbox to preserve numbering across machines. The clock alone cannot guarantee monotonic IDs on a new computer with no history. `bridge.log` rolls over at roughly 1 MiB.

## HTTP integration

Pass `Authorization: Bearer <TOKEN>` as a header. Never put it in a URL. POST `/_phone/api/send` with application/json and `{"text":"hello"}` or raw audio with an audio Content-Type and optional URL-encoded `?title=...`. Titles over 200 characters or containing controls are dropped. Success returns an integer id. Oversize inputs return 413, unsupported formats 415. A 500 means that the message was not delivered. If the connection breaks without an answer, it may have been delivered, so don't resend blindly.

GET `/_phone/api/next?after=-1` returns null id and latest. Save latest, then poll with `after=<ID>` and a timeout longer than 25 seconds. A null id means wait again. Check missed for gaps. Never subtract IDs to count messages. Display text or fetch the audio url with authentication. Advance after completion. The browser keeps retrying while the computer is unreachable. It skips an item with a visible warning after three wrong answers (incomplete data or an error status) or an unsupported format. The server's fetched position is informational.

## Invariants

Never start without a valid token. Authenticate loopback too. Default to loopback only and read-only forwarding. Never accept a cookie for send.

**You can add** your own integrations through the authenticated send endpoint.
