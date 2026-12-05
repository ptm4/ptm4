# Runbook 13: release-monitor playbook

release-monitor is a one-shot watcher (source in `homelab/tools/release-monitor/`, deploy
compose in `homelab/hosts/noblenumbat/release-monitor/`). On noblenumbat it lives in
`/opt/release-monitor/` and runs inside gluetun's network namespace. It writes to
`/srv/media/downloads/releases`, which qBittorrent sees as `/data/downloads/releases`.

**State on 2026-11-26.** The container is stopped (Exited 2). The keyword was the site's own
name, so every new post triggered it. Every file-host link returned 404, and notifications went
to the `homelab` topic. The four plays below fix those problems. Run them in order.

All commands run on noblenumbat (`ssh noblenumbat`) unless marked otherwise.

---

## Play 1: set a specific keyword

The keyword has to appear **only** in the release you want. It can't be the site name, a word
in every file name, or a generic term. Matching is case-insensitive whole-word matching, run
against the title, the page text and every link's text and URL slug.

1. Choose the exact title as the site writes it, e.g. `Some Game II`. Hyphens and punctuation
   are ignored, so the slug `some-game-ii` also matches.
2. Edit `/opt/release-monitor/config`:
   ```
   SEARCH_KEYWORD=Some Game II
   ```
3. Dry-run it. A dry run sends nothing, downloads nothing and writes no state:
   ```bash
   cd /opt/release-monitor
   docker run --rm --network container:gluetun --env-file config \
     -v "$PWD/release-monitor:/app/rm:ro" alpine:3.20 /app/rm -check
   ```
   **Pass:** `matching links` is 0 before the release, or only the teaser post. If it shows
   dozens of matches, the keyword is too broad. Make it longer and run the check again.

## Play 2: move notifications to their own topic

`homelab` is the alert channel (rule `alerting.md`). Priority-4 pushes there break the "a push
means act" contract.

1. Generate a hard-to-guess topic:
   ```bash
   echo "release-watch-$(head -c6 /dev/urandom | od -An -tx1 | tr -d ' \n')"
   ```
2. Set it in `config`, and keep `NTFY_SERVER=http://ntfy`, because gluetun blocks the LAN
   address:
   ```
   NTFY_TOPIC=release-watch-xxxxxxxxxxxx
   NTFY_PRIORITY=4
   ```
3. Subscribe to that topic in the ntfy app on your phone (server `http://192.168.1.6:2586`).
4. **Pass:** after Play 4's start, the low-priority "monitor started" message arrives on the
   new topic and nothing new appears in `homelab`.

## Play 3: grab .torrent files

Direct `.torrent` links and `magnet:` links are different cases:

- **A `.torrent` link** (URL ends in `.torrent`) is downloaded into
  `/srv/media/downloads/releases`.
- **A magnet link** is only listed in the notification and never fetched. Tap it on the phone,
  or paste it into qBittorrent.
- **File-host links** (datanodes.to, filekeeper.net, ...) are landing pages, even when the URL
  ends in `.rar`. Fetching them is what produced the 404s, so exclude them.

1. Limit downloads to torrents only. In `config`:
   ```
   AUTO_DOWNLOAD=true
   DOWNLOAD_EXTENSIONS=.torrent
   MAX_FILES=3
   ```
   With `.torrent` as the only extension, `.rar`/`.bin` file-host links no longer count as
   direct files. They show up in the notification as pages and nothing tries to fetch them.
2. Have qBittorrent pick up new torrents automatically. In the WebUI, go to Tools → Options →
   Downloads → **Monitored Folder**:
   - Add `/data/downloads/releases`, set to "Default save location" or to a category path.
   - Optional: under "Copy .torrent files for finished downloads" / "delete .torrent files
     afterwards", choose whichever housekeeping you prefer.
3. qBittorrent also runs behind gluetun, so its port forward has to be alive for good speeds.
   If torrents stall, check `/var/lib/vpn-stack-heal/status.json` first (runbook 03).
4. **Pass:** put a test `.torrent` in `/srv/media/downloads/releases`. qBittorrent adds it
   within about 1 minute.

> Magnet-only posts: the tool doesn't hand magnets to qBittorrent. If that matters, the next
> step is a small code change in `main.go` that writes each magnet to a `.magnet` file
> (qBittorrent's monitored folder accepts those too). It isn't done yet.

## Play 4: run it efficiently

1. **Poll a small page, not the homepage.** The homepage is ~240 KiB and about 480 links per
   poll. For a WordPress site, the search results or RSS feed are much smaller and only contain
   relevant posts:
   ```
   TARGET_URL=https://<site>/?s=Some+Game+II
   ```
   (or `https://<site>/feed/`). Run `-check` again (Play 1, step 3) to confirm the page parses
   and the title or links match.
2. **Keep the interval sane.** `POLL_INTERVAL=5m` (the minimum is 30s). Use `15m` if the
   release date is days away. Each poll gets ±10% jitter.
3. **Stop restart loops.** `restart: on-failure` retries forever, which is how it looped on the
   404s. In `/opt/release-monitor/compose.yml`, and in the repo copy
   `homelab/hosts/noblenumbat/release-monitor/compose.yml`, use:
   ```yaml
   restart: on-failure:5
   ```
4. **Reset the old state.** The current state file holds the bad detection:
   ```bash
   rm /srv/media/downloads/releases/.release-monitor-*.json
   ```
5. **Start it and check:**
   ```bash
   cd /opt/release-monitor && docker compose up -d
   docker logs -f release-monitor     # or Dozzle on opti :9999
   ```
   **Pass:** the log shows `baseline recorded` with a small match count, then
   `ntfy=http://ntfy/release-watch-...`. The startup ping arrives, and after that the log only
   shows quiet poll lines.
6. **After gluetun is recreated** (VPN heal, image update), the monitor loses its network.
   Run `docker restart release-monitor`. Its state file keeps the baseline.
7. **When it's done** (exit 0), it stays down. To watch the next release, repeat Play 1,
   delete the state file, and run `docker compose up -d`.

---

## Final config (reference)

```
TARGET_URL=https://<site>/?s=<Exact+Title>
SEARCH_KEYWORD=<Exact Title>
NTFY_SERVER=http://ntfy
NTFY_TOPIC=release-watch-<random>
NTFY_PRIORITY=4
POLL_INTERVAL=5m
IGNORE_EXISTING=true
FOLLOW_POST=true
AUTO_DOWNLOAD=true
DOWNLOAD_EXTENSIONS=.torrent
MAX_FILES=3
VPN_INTERFACE=tun0
```
