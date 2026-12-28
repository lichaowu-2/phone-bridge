# phone-bridge 1.0.4

**Your computer, or the AI running on it, needs to reach you when you're away from the desk. phone-bridge sends text and spoken audio from the computer to your phone's browser. No phone app, no push service, no public port.**

Needs Python 3.9+ (standard library only, nothing to install) on the computer, a browser on the phone, and a private network between them such as Tailscale or a trusted home LAN · [中文](README.zh-CN.md)

**Keep the phone page open to receive messages. With the screen locked or another app in front, you will probably miss live delivery.** Reopen the page in the same browser to catch up on retained messages.

A computer program can send text and audio to a browser, and the browser can open one loopback website. No automatic tunneling is done.

We use this approach ourselves and have put it on GitHub for anyone who needs it. Maintenance is infrequent. We don't accept pull requests. This implementation is new. We haven't used it long-term.

## Install and run

Use Python 3.9+ with its standard library. Copy this directory to the computer and run these commands there. Substitute the path of your Python executable for `python` as needed.

```sh
python -B phone_bridge.py token
python -B phone_bridge.py serve
```

Open `http://127.0.0.1:8770/_phone/` on the computer. Read the token privately from the indicated file, sign in and press **Start receiving**. The first visit starts at the latest ID. Send from another terminal after opening the page.

```sh
python -B phone_bridge.py send --text "Dinner is ready"
python -B phone_bridge.py send --file example.m4a --title "Voice note"
python -B phone_bridge.py status
python -B phone_bridge.py check
python -B phone_bridge.py logout-all
python -B phone_bridge.py token --new
```

`example.m4a` is a placeholder and is not included. Use the path of your own audio file. Send prints the ID. If it reports an HTTP error, the message was not delivered and you can send it again. If the connection breaks before the answer arrives, it says that the message may have been delivered. Look at the phone page before sending again. Limit text to 2,000 characters and audio to 20 MiB. Prefer MP3 or M4A. Playback depends on the browser. Check performs a real login and sends a real test message, then checks the configured page and its local image and script sources. Assets from other sites are listed as skipped. It removes its own login afterwards. Logout clears sessions. Token creation preserves the existing file unless you use `--new`, which revokes every session. The generated token has 24 characters and the sign-in page can show what you type. On iPhone the page asks iOS to play even when the silent switch is on. This is untested on a real device and older iOS versions may stay silent.

## Configuration and phone access

The data directory defaults to `~/.phone-bridge`. Set `PHONE_BRIDGE_HOME` consistently for every command to move it. Only one service can use a data directory at a time. A second one refuses to start, even on another port. Nothing needs cleaning up after a crash. Copy [config.example.json](config.example.json) to `config.json` there and restart after edits. Defaults work without a file. Save it as UTF-8. Unknown keys and syntax errors stop the start and are named. So does a file saved as `config.json.txt` by mistake when there is no `config.json`.

- `listen` is a numeric IP, initially loopback. For remote access follow [Tailscale setup](docs/TAILSCALE.md). On a trusted home LAN you can instead use the computer's LAN IP. Open `http://<computer-IP>:8770/_phone/` on the phone. Without HTTPS the token travels in plaintext over HTTP. Avoid untrusted networks.
- `port` defaults to 8770. `allowed_hosts` lists additional hostnames without scheme or port. The listen IP is included. Wildcard binding requires a list and warns at startup. It also accepts `127.0.0.1`, `localhost` and `[::1]`, but only from the computer itself, so the commands above work. `https` enables Secure cookies and HTTPS Origin validation behind a TLS proxy. The listener itself speaks HTTP.
- `target` defaults to null. Set it to a loopback HTTP origin such as `http://127.0.0.1:8000` and open `/`. Keep `/_phone/` reserved. Use separate directories and ports for multiple sites. Only GET and HEAD pass unless `allow_submit` is true. A site that does not answer within 120 seconds gets a 504 page, and a stream that stays silent that long is closed.
- `retain` keeps the newest 60 messages by default. While old files cannot be deleted, more stay. As long as the oldest one cannot be deleted, none after it are, so they keep piling up. Status counts retained items beyond the last delivered ID per session. Delivery doesn't prove playback. The browser stores its position locally after playback or display. Failures are marked and skipped so the queue can continue.

## Security and limits

**Anyone with the token can see everything the site exposes. Enabling submissions gives them its actions too. Only relay a site you trust. Its scripts share the inbox origin and can read your messages.** Cookie sessions cannot send messages. Use the generated random token, never a short homemade password. Protect `token.txt` with account-only permissions, especially on Windows. Keep secrets out of messages. Text, audio, session metadata and a bounded event log are plaintext on disk. Content also reaches the phone.

Five consecutive failed logins block new logins from that peer for ten minutes. Behind a proxy, everyone can share that peer. Existing sessions continue. A request with a wrong `Authorization` header and no valid cookie is refused after a one-second delay. With a valid cookie, a header other than our token is passed on to the site, so a site with its own authorization keeps working. Sending still requires our token. Sessions last 30 days. Use one receiving tab per browser origin. Clearing browser storage starts over at the newest item. Gaps from old messages that were removed or records that are damaged are reported.

The relay supports ordinary HTTP, single audio byte ranges and streaming downloads. No WebSocket, service worker installation, chunked request uploads or rewriting of URLs constructed dynamically by scripts. Use uncompressed HTML and relative links. Arbitrary scripts, external resources and complex sites may not work. Keep this service off the public internet.

## Troubleshooting and verification

First check Tailscale on the phone, then the listen IP, Host list, port, access rules and `status`. A busy port requires closing its owner or explicitly changing the configuration. If the start says that another service is already using the data directory, stop that service first. A damaged message in `inbox/` is skipped and noted in `bridge.log`, and the phone page shows the missed-messages line. If old messages cannot be deleted, for example because another program has the file open, this is noted in `bridge.log` and retried on a later send or start. If only the audio file is left, it is retried on the next start. If `sessions.json` is damaged, it is kept under a new name `sessions.damaged-*.json`, noted in `bridge.log`, and every phone must sign in again. A missing listen IP retries for up to 15 minutes. Missing images often use `file:///` or drive paths. Serve them over HTTP. For slow-starting MP4 with a trailing index, use an existing ffmpeg installation to move it forward.

```sh
ffmpeg -i input.mp4 -c copy -movflags +faststart output.mp4
python -B -m unittest discover -v
```

Automated coverage uses Windows, loopback only, with Python 3.14, 3.13 and 3.11 for 1.0.4. macOS, Linux, other Python versions, iPhone and Android have not been tried. See the [manual checklist](docs/MANUAL.md) and [adaptation guide](docs/ADAPTING.md).

## Changes

### 1.0.4

- A damaged message that contains `NaN` or `Infinity` is now skipped too. Before, the phone page could not read it and stayed stuck there.
- Files in `inbox/` whose names are not exact message IDs, such as one with a leading zero, no longer cause a false missed-messages line. They are left alone.
- Check no longer stops at an address it cannot parse. An invalid `<base href>` is ignored, and an invalid image or script address counts as a failed asset. A port out of range, such as 80000, does not count as invalid: the address is skipped as not on this site.

### 1.0.3

- A second service on the same data directory is refused. Before, the two could overwrite each other's messages. Stop a running older version before starting this one, because it does not take part in the check.
- A message that was stored is no longer reported as failed when only the removal of old messages fails. If the answer is lost, send says that the message may have been delivered.
- A damaged message no longer blocks the ones after it. It is reported as missed.
- An IPv6 `listen` address works in any valid spelling, such as `0:0:0:0:0:0:0:1`.
- Impossible times in `sessions.json` count as damage instead of stopping status.
- Audio files left in `inbox/` without a message are removed at start.
- Check follows `<base href>` when it looks for images and scripts.

### 1.0.2

- With a wildcard `listen`, send, status and check now work on the computer itself.
- Titles with full-width spaces or combined emoji are kept. Titles with control characters are still dropped.
- Without a token, the message now suggests `token` instead of `token --new`, and status reports the missing token.
- A settings file saved as `config.json.txt` by mistake is reported instead of silently ignored.
- `.gitignore` covers the settings file and all generated data files.
- The Tailscale guide states more clearly that it is unchecked and untested.

## License

[MIT](LICENSE) · LICHAOWU
