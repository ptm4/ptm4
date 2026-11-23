# release-monitor

A one-shot watcher. It polls one page every 5 minutes for a keyword. When something new matches,
it pushes an ntfy notification with the post URL and every direct-file, magnet and download link
it finds on the post, downloads the direct files to `OUTPUT_DIR`, and exits. It's a single
static binary built from Go's standard library only, and all configuration is through environment
variables. `config.example` documents every variable.

## Build

```bash
go build -o release-monitor main.go
```

For a static binary to copy onto a server:

```bash
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o release-monitor main.go
```

Go isn't installed on tux. Build in a container from this directory instead:

```bash
podman run --rm -v "$PWD":/src:Z -w /src -e CGO_ENABLED=0 docker.io/library/golang:1.25-alpine go build -trimpath -ldflags="-s -w" -o release-monitor main.go
```

## Try it before the release

`-check` fetches the page once and prints what it sees: whether the keyword is in the title, how
many times the text mentions it, which links match, and which download links the page has. It
sends no notifications, downloads nothing and writes no state.

```bash
cp config.example config   # then edit it
set -a; . ./config; set +a
./release-monitor -check
```

## Run

```bash
./release-monitor
```

It logs to stdout with RFC 3339 timestamps. The run goes like this:

1. **First poll.** Records a baseline of what already matches, e.g. a teaser post, so it doesn't
   fire on that (`IGNORE_EXISTING=true`). Then it sends a low-priority "monitor started" ntfy
   message, which shows the topic works.
2. **Every `POLL_INTERVAL`.** A **new** link matching the keyword triggers. So does the title
   starting to match, or the keyword count in the page text going up.
3. **On detection.** It opens the post (`FOLLOW_POST`), extracts the links and sends the
   notification (priority `NTFY_PRIORITY`, tapping it opens the post). Then it downloads up to
   `MAX_FILES` direct files and sends a "download complete" or "download failed" message.
4. **Exit.** It exits. A later start sees the finished state file and exits straight away.
   Delete the `.release-monitor-<hash>.json` file in `STATE_DIR` to watch again.

Magnet links and download *pages* (file hosts, mirror pages) are listed in the notification but
not fetched. Only links ending in a known file extension are downloaded.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Detected, notified and downloaded. Also stopped by SIGINT/SIGTERM, or already completed. |
| 1 | Configuration error, unusable state file, or ntfy rejected the startup message (4xx). |
| 2 | Detected, but the notification or a download failed. Restart it to retry. |

## Unattended operation

- **Restarts are safe.** State is saved in `STATE_DIR` after each step. If the process restarts
  while polling, it keeps the original baseline, so a release posted while it was down still
  triggers. If it restarts after detection, it skips polling, re-sends the notification if that
  failed, and resumes downloads from their `.part` files with HTTP Range requests.
- **Downloads** go to `name.part` and are renamed only once complete and the size matches. Names
  from Content-Disposition or the URL are cut down to one safe filename, so a hostile server can't
  write outside `OUTPUT_DIR`, and existing files are never overwritten (`name (1).ext`). An HTML
  response (a landing or captcha page) is rejected, not saved as the file. A download that stalls
  for `STALL_TIMEOUT` is retried up to 8 times with backoff. Links with the same file name as one
  already downloaded are treated as mirrors and skipped.
- **Timeouts and limits.** Page fetches time out after 45 s and read at most 10 MiB. ntfy sends
  retry 5 times.
- **Unreachable site.** After about an hour of failed polls (at least 3) it sends one "can't
  check the site" message, and a "checking again" note when it recovers.
- **VPN guard** (`VPN_INTERFACE`). It won't fetch or download while that interface is missing or
  down, and it aborts an active download if the interface drops, then resumes it later. This guard
  only refuses to start traffic. The real leak protection is running inside the VPN's network
  namespace (below), where there's no other route out.
- Run it as an unprivileged user. It needs write access to `OUTPUT_DIR` and `STATE_DIR` only.

## On the homelab: noblenumbat, behind gluetun

noblenumbat already runs gluetun (ProtonVPN WireGuard, interface `tun0`) and ntfy. Run the
monitor as a container that shares gluetun's network namespace. All of its traffic then goes
through the VPN or nowhere.

Two facts were checked on 2026-11-22:

- gluetun's `FIREWALL_OUTBOUND_SUBNETS` is `172.60.0.0/24`, so the LAN ntfy address
  `192.168.1.6:2586` is **blocked** from inside it.
- From inside gluetun, ntfy answers at **`http://ntfy`** (Docker DNS on `yams_network`). Set
  `NTFY_SERVER=http://ntfy`.

Example compose service. The binary is mounted into a stock Alpine image for its CA bundle:

```yaml
services:
  release-monitor:
    image: alpine:3.20
    container_name: release-monitor
    network_mode: "container:gluetun"
    user: "1000:1000"
    env_file: ./config            # from config.example; unquoted values
    command: ["/app/release-monitor"]
    volumes:
      - ./release-monitor:/app/release-monitor:ro
      - /path/to/downloads:/downloads      # OUTPUT_DIR=/downloads
    restart: on-failure           # exit 0 (done) stays down; exit 2 retries
```

Notes:

- `restart: on-failure` restarts after exit 2. Exit 0 means finished, so the container stays down.
- Containers using `network_mode: container:gluetun` lose their network when gluetun is
  recreated. Restart the monitor after any gluetun change. Its state file means nothing is lost.
- Follow the logs with `docker logs -f release-monitor`, or through Dozzle.

### Alternative: systemd on a host already behind a VPN

```ini
# /etc/systemd/system/release-monitor.service
[Unit]
Description=release-monitor
Wants=network-online.target
After=network-online.target

[Service]
EnvironmentFile=/etc/release-monitor/config
ExecStart=/usr/local/bin/release-monitor
User=release-monitor
Restart=on-failure
RestartSec=5min
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/srv/downloads/releases

[Install]
WantedBy=multi-user.target
```

## Limits

- It parses HTML with regular expressions (stdlib only) and runs no JavaScript. A site that
  renders posts client-side, or that sits behind a Cloudflare bot check, won't work. `-check`
  shows this quickly.
- Matching is on whole words: `Game4` won't match a keyword of `Game 4`.
- One URL and one keyword per process. Run several instances for several releases. Each gets
  its own state file.
