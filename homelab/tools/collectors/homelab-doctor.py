#!/usr/bin/env python3
"""
homelab-doctor.py — Homelab health diagnostician.

Two layers of checks:
  • Network-wide (run once, from the orchestrator) — the "can the homelab reach its own
    services" view: reachability of the core services (webapp, Pi-hole, Vaultwarden,
    notes), TLS certificate expiry, and freshness of the agent reports themselves
    (a stale agent is a silent failure).
  • Per-host (over SSH, for every host in HL_HOSTS) — the box-intrinsic view: local disk
    space and docker container health on opti, rpi and noblenumbat.

Service reachability stays a single vantage point on purpose: "is the webapp up?" is one
question, not three. Disk/docker are per-box because they differ per machine.

Writes <agent-logs>/homelab-doctor-latest.json + a dated history copy via
_report.write_report. Dirs from $HL_AGENT_LOGS_DIR / $HL_REPORTS_DIR; hosts/key from
HL_HOSTS / HL_SSH_KEY (see _hosts.py).
"""

import json
import os
import shutil
import ssl
import subprocess
import urllib.request
from datetime import datetime, timezone

from _report import write_report, now_iso
from _hosts import (hosts, ensure_key, run_on, probe, collect_parallel,
                     MissingKeyError, INTERMITTENT_HOSTS)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AGENT_LOGS_DIR = os.environ.get(
    "HL_AGENT_LOGS_DIR", os.path.join(BASE_DIR, "..", "..", "..", "agent-logs")
)
REPORTS_DIR = os.environ.get(
    "HL_REPORTS_DIR", os.path.join(BASE_DIR, "..", "..", "..", "security-reports")
)
REPORT_BASE = "homelab-doctor-latest"

# name -> (url, https-host:port for cert check or None)
#
# Hostnames here are deliberately mixed. The app tier moved from rpi to opti on
# 2026-09-10; `webapp.rpi.lan` and `bitwarden.rpi.lan` were repointed in DNS rather
# than renamed, because renaming a vault's URL breaks every saved client. So those
# two keep their old names and still resolve to the right box. Notes had no such
# alias and was being probed at rpi:3002, where nothing has listened since the
# move — that is the "URLError" this list has been reporting.
SERVICES = [
    ("Homelab webapp", "https://webapp.lan:8443/api/health",     ("webapp.lan", 8443)),
    ("Vaultwarden",    "https://bitwarden.rpi.lan/",             ("bitwarden.rpi.lan", 443)),
    ("Pi-hole admin",  "http://rpi.lan/admin/",                  None),
    ("Notes",          "http://opti.lan:3002/notes",             None),
    # noblenumbat, by IP so a resolver hiccup can't fake an outage. Jellyfin = "is the
    # media box up"; ntfy = "can the phone channel deliver" (when it can't, notify.py
    # falls back to Discord). Added 2026-11-09 after three silent multi-day outages.
    ("Jellyfin",       "http://192.168.1.6:8096/health",         None),
    ("ntfy",           "http://192.168.1.6:2586/v1/health",      None),
    # plex, the Proxmox VE hypervisor (added 2026-12-06). By IP, like noblenumbat above.
    ("Proxmox UI",     "https://192.168.1.12:8006/",             None),
]

DISK_WARN_PCT = 90

# Storage pool (opti's ZFS pool red, a single disk holding everything). ZFS slows down and
# fragments well before 100%, and at 100% the app tier, vault and homelab.db stop writing,
# so warn early and page hard at 90. The 80% warn goes to the daily digest; the 90%
# critical pushes (rules/alerting.md, ingest.py push_alerts).
POOL_WARN_PCT = 80
POOL_CRIT_PCT = 90
# A dataset with a quota (red/media, set in homelab/hosts/opti/zfs/red-properties.tsv) fails
# writes with "Disk quota exceeded" at 100%; warn while there is still room to act.
QUOTA_WARN_PCT = 90
STALE_HOURS = 36

# Reports on a slower-than-daily cadence get their own threshold; the flat 36h
# default falsely flags the weekly cold copy for 5 of every 7 days. Keep these
# aligned with the webapp's runners.js CATALOG (cadence_h * 2).
STALE_HOURS_OVERRIDES = {}

# Reports from agents that are not on a schedule are exempt from staleness checks —
# "last run 3 weeks ago" is expected for these, not a silent failure.
#
#   leetify-latest  — paid/on-demand (see homelab-techdoc.md "Homelab Agent Platform")
#   coldcopy-latest — the weekly cold copy was DISABLED on 2026-09-10 (Peter: the attic
#                     disk is ~97% full, there is no room for it). Its last report stays
#                     on disk as a record of when backups last ran, but it must not be
#                     checked for freshness: a disabled agent that keeps raising a
#                     staleness alert just trades one permanent false alarm for another.
#                     If the cold copy is ever re-enabled, move this back to
#                     STALE_HOURS_OVERRIDES with 336 (cadence_h 168 x 2).
MANUAL_ONLY_REPORTS = {"leetify-latest.json", "coldcopy-latest.json"}

# vpn-stack-heal writes this every 2 min on hosts running the gluetun stack; a stale
# or non-ok file means VPN port forwarding needed healing (or the watchdog itself died)
VPN_STATUS_PATH = "/var/lib/vpn-stack-heal/status.json"
VPN_STALE_MIN = 10

# mergerfs pool mount (opti); hosts without it simply skip the pool metric
POOL_PATH = "/srv/pool"

# homelab-autoupdate.sh + homelab-autoreboot.sh both log here (see tools/automation)
AUTOUPDATE_LOG = "/var/log/homelab-autoupdate.log"
AUTOUPDATE_STALE_HOURS = 48

# Pool health (zpool status). red is scrubbed monthly by Debian's /etc/cron.d/zfsutils-linux
# (2nd Sunday; at most 35 days apart), so a finished scrub older than this means the
# schedule itself stopped.
POOL_SCRUB_WARN_DAYS = 40

# smartd runs as our own unit with our own config on opti (homelab/hosts/opti/smartd/),
# not OMV's smartmontools.service. Hosts without the config skip the check.
SMARTD_CONF = "/etc/homelab/smartd.conf"
SMARTD_UNIT = "hl-smartd.service"


def _unverified_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def check_service(url):
    """Return (up, detail). 'up' if any HTTP response comes back."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=6, context=_unverified_ctx()) as r:
            return True, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return True, f"HTTP {e.code}"  # responded → service is up
    except Exception as e:
        return False, type(e).__name__


def cert_days_left_openssl(host, port):
    if not shutil.which("openssl"):
        return None
    try:
        p = subprocess.run(
            ["openssl", "s_client", "-connect", f"{host}:{port}", "-servername", host],
            input="", capture_output=True, text=True, timeout=8,
        )
        end = subprocess.run(["openssl", "x509", "-noout", "-enddate"],
                             input=p.stdout, capture_output=True, text=True, timeout=8)
        # notAfter=Jun  5 12:00:00 2027 GMT
        line = end.stdout.strip()
        if line.startswith("notAfter="):
            dt = datetime.strptime(line.split("=", 1)[1].strip(), "%b %d %H:%M:%S %Y %Z")
            return (dt.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).days
    except Exception:
        return None
    return None


def host_disk_pct(host):
    """Root-fs used % on `host`, over SSH. None if unavailable.

    On android `/` is the read-only system partition, which Android keeps
    near-100% by design — measuring it is a permanent false alarm. The disk
    that can actually fill (apps, models, termux) is /data.
    """
    path = "/data" if host.name == "android" else "/"
    out, rc = run_on(host, ["df", "-P", path], timeout=15)
    if rc != 0:
        return None
    lines = out.splitlines()
    if len(lines) >= 2:
        parts = lines[1].split()
        if len(parts) >= 5:
            try:
                return float(parts[4].rstrip("%"))
            except ValueError:
                return None
    return None


def host_containers(host):
    """Docker containers on `host`, over SSH. None if docker absent/unavailable."""
    _, rc = run_on(host, ["sh", "-c", "command -v docker >/dev/null 2>&1"], timeout=10)
    if rc != 0:
        return None
    out, rc = run_on(host, ["docker", "ps", "--format", "{{.Names}}\t{{.Status}}"], timeout=15)
    if rc != 0:
        return None
    return [dict(zip(("name", "status"), l.split("\t", 1)))
            for l in out.splitlines() if l.strip()]


def report_freshness():
    stale = []
    now = datetime.now(timezone.utc).timestamp()
    for d in (REPORTS_DIR, AGENT_LOGS_DIR):
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith("-latest.json") or fn == "homelab-doctor-latest.json":
                continue
            if fn in MANUAL_ONLY_REPORTS:
                continue
            age_h = (now - os.path.getmtime(os.path.join(d, fn))) / 3600
            if age_h > STALE_HOURS_OVERRIDES.get(fn, STALE_HOURS):
                stale.append((fn, round(age_h, 1)))
    return stale


def host_pool_disk(host):
    """Storage-pool usage on `host`. None where the host has no pool.

    Asks ZFS for the pool rather than running `df` on a path. Two reasons, both
    learned the hard way during the 2026-07-25 restructure:

      * `df` on a single dataset answers the wrong question — sibling datasets are
        mounted elsewhere so their usage is invisible (red/media alone holds
        ~500 GB), and ZFS reports a dataset's "size" as its own usage plus the
        pool's free space, not the array's capacity. That read as "3% of 3069 GB"
        against an array really ~16% full.
      * The mount path is not stable. /srv/pool was the mergerfs pool; during the
        migration it became a compatibility bind onto /srv/red/fs, and a boot
        where that bind was ordered ahead of zfs-mount.service left it pointing
        at the empty directory *underneath* the dataset — on the boot disk — at
        which point a path-based check silently reported the 456 GB boot disk as
        "the pool". /srv/pool has since been removed outright (2026-07-26); the
        two scripts that still referenced it now use /srv/red/fs directly.

    The pool is the pool wherever its datasets happen to be mounted, so measure it
    by name. `df POOL_PATH` remains the fallback for a host with a plain
    (mergerfs/ext4) pool and no ZFS.
    """
    zout, zrc = run_on(host, ["zpool", "list", "-Hp", "-o", "name,size,alloc"],
                       timeout=15)
    if zrc == 0 and zout.strip():
        # One pool per host here; sum across pools if that ever stops being true.
        names, size_b, alloc_b = [], 0, 0
        for line in zout.strip().splitlines():
            fields = line.split()
            if len(fields) < 3:
                continue
            try:
                size_b += int(fields[1])
                alloc_b += int(fields[2])
            except ValueError:
                continue
            names.append(fields[0])
        if names and size_b > 0:
            return {"used_pct": round(alloc_b / size_b * 100, 1),
                    "size_gb": round(size_b / 1024 ** 3, 1),
                    "avail_gb": round((size_b - alloc_b) / 1024 ** 3, 1),
                    "pool_name": ",".join(names)}

    # No ZFS on this host — fall back to the historical mergerfs mount point.
    out, rc = run_on(host, ["df", "-P", POOL_PATH], timeout=15)
    if rc != 0:
        return None
    lines = out.splitlines()
    if len(lines) < 2:
        return None
    parts = lines[1].split()
    if len(parts) < 5:
        return None
    # A bind mount onto the root disk is NOT a pool; reporting the boot device as
    # pool capacity is exactly the bug this guard exists to prevent.
    if parts[0].startswith("/dev/") and parts[5:6] == ["/"]:
        return None
    try:
        return {"used_pct": float(parts[4].rstrip("%")),
                "size_gb": round(int(parts[1]) / 1024 / 1024, 1),
                "avail_gb": round(int(parts[3]) / 1024 / 1024, 1)}
    except ValueError:
        return None


def host_autoupdate(host):
    """Last homelab-autoupdate run, parsed from its log on `host`. None where not deployed."""
    # Pull only the four line kinds this function reads, from the WHOLE log, and let
    # the caller below pick the last run block out of them.
    #
    # This used to be `tail -n 400`, and the count had already been raised once (from
    # 50) for the reason it failed again on 2026-09-10: a run block contains raw apt
    # output, so its length is a function of how many packages were upgraded, which is
    # unbounded. rpi's run that morning was long enough to push the "start" marker out
    # of the window, and the parser reported "autoupdate log has no parseable last run"
    # for a run that had completed successfully. A monitor that calls a working thing
    # broken is worse than one that says nothing.
    #
    # Filtering by content rather than by position removes the guess entirely: the
    # output is a handful of lines per run no matter how noisy the run was, so there is
    # no window left to fall out of. Passed as a plain argv — no shell, so nothing here
    # has to survive three layers of quoting.
    out, rc = run_on(host, [
        "grep", "-E",
        "=== homelab-autoupdate (start|done) ===|ERROR:|reboot required|reboot-required present",
        AUTOUPDATE_LOG,
    ], timeout=15)
    # grep exits 1 for "no matches", which for a host that has never run autoupdate is
    # a fact, not a failure — fall through to the "no run found" branch below.
    if rc not in (0, 1):
        return None
    lines = out.splitlines()
    start = None
    for i, l in enumerate(lines):
        if "=== homelab-autoupdate start ===" in l:
            start = i
    if start is None:
        return {"last_run": None, "result": "unknown", "reboot_required": False,
                "detail": "no run found in log tail"}
    last_run = lines[start].split(" ", 1)[0]
    result, detail = "unknown", "run did not finish"
    reboot = False
    for l in lines[start:]:
        if "ERROR:" in l:
            result, detail = "error", l.split("ERROR:", 1)[1].strip()
        elif "=== homelab-autoupdate done ===" in l and result != "error":
            result, detail = "ok", "completed"
        # order matters: "no reboot required" contains "reboot required"
        if "no reboot required" in l:
            reboot = False
        elif "reboot required" in l or "reboot-required present" in l:
            reboot = True
    return {"last_run": last_run, "result": result,
            "reboot_required": reboot, "detail": detail}


def host_autoupdate_hold(host):
    """Deliberate maintenance hold on `host`, if any.

    /etc/homelab/autoupdate.disabled is written by the webapp's Settings ->
    Maintenance toggle (JSON like {"by": "webapp · settings", "at": "...",
    "reason": null}) and means the host is skipping autoupdate on purpose — a
    stale/no-run timer there is not a dead timer. A separate SSH round trip
    rather than folding into host_autoupdate()'s grep, so that command's
    already-fragile rc handling (see its docstring) stays untouched.
    """
    out, rc = run_on(host, ["cat", "/etc/homelab/autoupdate.disabled"], timeout=10)
    if rc != 0 or not out.strip():
        return None
    try:
        return json.loads(out)
    except ValueError:
        return {"by": None, "at": None, "reason": None}


def autoupdate_findings(name, au):
    """Findings for a host's autoupdate state (failed run, or timer gone silent).

    A deliberate hold (au["hold"], from host_autoupdate_hold) explains a stale or
    absent run on purpose, so it suppresses the stale-timer finding below instead
    of firing one alongside it. This file only has warn/critical severities — no
    "info" tier to downgrade a hold into — so a held host is surfaced via
    collect_host()'s summary line ("autoupdate held") rather than a finding here.
    """
    hold = au.get("hold")
    if au.get("result") == "error":
        return [{"severity": "warn", "message": f"[{name}] autoupdate failed: {au.get('detail')}"}]
    try:
        ts = datetime.strptime(au["last_run"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
        if age_h > AUTOUPDATE_STALE_HOURS:
            if hold:
                return []
            return [{"severity": "warn",
                     "message": f"[{name}] autoupdate hasn't run for {age_h:.0f}h "
                                f"(runs daily) — timer dead?"}]
    except (KeyError, TypeError, ValueError):
        if hold:
            return []
        return [{"severity": "warn",
                 "message": f"[{name}] autoupdate log has no parseable last run"}]
    return []


def host_vpn_status(host):
    """vpn-stack-heal's status.json on `host`, parsed. None where not deployed."""
    out, rc = run_on(host, ["cat", VPN_STATUS_PATH], timeout=10)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return {"status": "unparseable"}


def vpn_findings(name, vpn):
    """Findings for a host's VPN watchdog state (non-ok status, or watchdog gone stale)."""
    if vpn.get("status") == "unparseable":
        return [{"severity": "warn", "message": f"[{name}] VPN watchdog status.json unparseable"}]
    findings = []
    sev = {"warn": "warn", "critical": "critical"}.get(vpn.get("status"))
    if sev:
        acts = "; ".join(vpn.get("actions") or []) or "no detail"
        # Stable head, volatile detail after " | " (rules/alerting.md): the watchdog's
        # actions carry minutes, IPs and which step it took, and that churn used to read
        # as a new problem every 30 min (60 pushes in 3 days, Nov 2026).
        head = ("port forwarding dead" if "port forwarding dead" in acts
                else "VPN stack degraded")
        if sev == "critical":
            head += " for over an hour; check the Proton/WireGuard config"
        findings.append({"severity": sev,
                         "message": f"[{name}] VPN watchdog {vpn['status']}: {head} | {acts}"})
    try:
        ts = datetime.strptime(vpn["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age_min = (datetime.now(timezone.utc) - ts).total_seconds() / 60
        if age_min > VPN_STALE_MIN:
            findings.append({"severity": "warn",
                             "message": f"[{name}] VPN watchdog silent for {age_min:.0f} min "
                                        f"(runs every 2) — timer dead?"})
    except (KeyError, ValueError):
        findings.append({"severity": "warn",
                         "message": f"[{name}] VPN watchdog status has no valid timestamp"})
    return findings


def host_unmounted_datasets(host):
    """ZFS datasets that should be mounted but aren't — the silent-shadowing check.

    A ZFS mountpoint is an ordinary directory until the dataset mounts over it. If
    that mount never happens, writes land on whatever filesystem the directory
    itself lives on — normally the boot disk — and nothing errors: `ls` works, `df`
    reports a filesystem, the write succeeds. The data is simply invisible to the
    share, absent from every snapshot, outside every backup, and quietly filling /.

    Caught in the wild 2026-07-26: a bind mount ordered ahead of zfs-mount.service
    latched onto the empty directory beneath /srv/red/fs and served it for ~15
    minutes. Nothing in the fleet would have reported it. Hence this check.

    Asks ZFS directly (`mounted` property) rather than inspecting paths, since the
    whole failure mode is that the path looks fine.
    """
    out, rc = run_on(host, ["zfs", "list", "-H", "-o", "name,mountpoint,mounted"],
                     timeout=15)
    if rc != 0 or not out.strip():
        return []  # no ZFS on this host — not an error
    bad = []
    for line in out.strip().splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        name, mountpoint, mounted = fields[0], fields[1], fields[2]
        # legacy/none datasets are mounted by fstab (or deliberately not at all)
        if mountpoint in ("-", "none", "legacy"):
            continue
        if mounted != "yes":
            bad.append({"dataset": name, "mountpoint": mountpoint})
    return bad


def host_dataset_quotas(host):
    """ZFS datasets that carry a quota, with how full each is. [] where none / no ZFS.

    `used` counts the dataset, its snapshots and children — the same thing `quota`
    limits — so used/quota is exactly how close writes are to failing.
    """
    out, rc = run_on(host, ["zfs", "list", "-Hp", "-t", "filesystem", "-o", "name,used,quota"],
                     timeout=15)
    if rc != 0 or not out.strip():
        return []
    res = []
    for line in out.strip().splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        try:
            used_b, quota_b = int(fields[1]), int(fields[2])
        except ValueError:
            continue
        if quota_b <= 0:  # 0 = no quota
            continue
        res.append({"dataset": fields[0],
                    "used_pct": round(used_b / quota_b * 100, 1),
                    "used_gb": round(used_b / 1024 ** 3, 1),
                    "quota_gb": round(quota_b / 1024 ** 3, 1)})
    return res


def host_zfs_next_kernel_gap(host):
    """The kernel this host boots next, if it has NO zfs module — else None.

    zfs is an out-of-tree DKMS module: it exists for a kernel only if that kernel's
    headers were installed when it landed. If they weren't, nothing errors at upgrade
    time; the gap shows up only at the next boot, as a pool that won't import. On opti
    that is red, i.e. docker data, homelab.db and the \\\\opti\\red share.

    Caught in the wild 2026-11-09: opti got linux-image 6.12.95 on 2026-10-04 with
    no matching headers, and sat one power blip away from losing the pool for five
    weeks. The autoreboot guard refused nightly but paged nobody. This check is the
    standing alarm for it, independent of /var/run/reboot-required.

    "Boots next" = newest kernel with a /boot/vmlinuz (GRUB_DEFAULT=0 on these hosts),
    the same rule homelab-autoreboot.sh's guard uses. Hosts without ZFS return None.
    """
    script = (
        "PATH=$PATH:/usr/sbin:/sbin; "
        "command -v zpool >/dev/null 2>&1 && zpool list >/dev/null 2>&1 || exit 3; "
        "k=$(for d in $(ls -1 /lib/modules); do if [ -e /boot/vmlinuz-$d ]; then echo $d; fi; done "
        "| sort -V | tail -1); "
        "[ -n \"$k\" ] || exit 3; "
        "if modinfo -k \"$k\" zfs >/dev/null 2>&1 "
        "|| ls /lib/modules/$k/updates/dkms/zfs.ko* >/dev/null 2>&1; "
        "then echo \"ok $k\"; else echo \"missing $k\"; fi"
    )
    out, rc = run_on(host, ["sh", "-c", script], timeout=15)
    if rc != 0:
        return None  # no ZFS here, or the probe itself failed — not this check's call
    fields = out.strip().split()
    if len(fields) == 2 and fields[0] == "missing":
        return fields[1]
    return None


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _vdev_problems(vdevs, acc):
    """Walk zpool status -j vdev tree; collect every vdev with errors or a bad state."""
    for v in (vdevs or {}).values():
        r, w, c = _int(v.get("read_errors")), _int(v.get("write_errors")), _int(v.get("checksum_errors"))
        state = v.get("state") or "?"
        if r or w or c or state not in ("ONLINE", "AVAIL"):
            acc.append({"vdev": v.get("name") or "?", "state": state,
                        "read": r, "write": w, "checksum": c})
        _vdev_problems(v.get("vdevs"), acc)
    return acc


def pool_health_findings(hostname, status, now_epoch):
    """Findings for one host's `zpool status -j --json-int` output (already parsed).

    Pure function so it can be tested against hand-made DEGRADED / error samples without
    touching the live pool. Returns (summary, findings); summary is {pool: {...}}.

    Severity follows the alerting convention (critical = act within hours or data is at
    risk; warn = daily digest). On red, a single disk with no second copy, any pool state
    other than ONLINE, any read/write/checksum error, a permanent data error or a scrub
    that found errors is critical: there is no redundancy to absorb the next one. A stale
    scrub is warn. Message shape per rules/alerting.md: the stable problem plus what to do
    BEFORE " | ", the counts after it, so the open-problem key does not change as counts do.
    """
    summary, findings = {}, []
    for name, p in sorted((status.get("pools") or {}).items()):
        state = p.get("state") or "?"
        data_errors = _int(p.get("error_count"))
        problems = _vdev_problems(p.get("vdevs"), [])
        # The root vdev repeats the pool's own state; keep it only if nothing below explains it.
        leaf = [x for x in problems if x["vdev"] != name] or problems
        scan = p.get("scan_stats") or {}
        scrub = None
        if scan.get("function") == "SCRUB":
            scrub = {"state": scan.get("state"), "end": _int(scan.get("end_time")) or None,
                     "errors": _int(scan.get("errors"))}
        summary[name] = {"state": state, "data_errors": data_errors,
                         "vdev_problems": leaf, "scrub": scrub}
        act = (f"run `zpool status -v {name}`, do not reboot, clear or scrub, and copy "
               f"anything irreplaceable off the pool")

        if state != "ONLINE":
            findings.append({"severity": "critical",
                             "message": (f"[{hostname}] ZFS pool {name} is {state}, not ONLINE; "
                                         f"{act} | data on it is at risk")})
        bad = [x for x in leaf if x["read"] or x["write"] or x["checksum"]]
        if bad:
            detail = "; ".join(f"{x['vdev']} {x['state']} read {x['read']} write {x['write']} "
                               f"cksum {x['checksum']}" for x in bad)
            findings.append({"severity": "critical",
                             "message": (f"[{hostname}] ZFS pool {name} has disk read/write/"
                                         f"checksum errors; {act} | {detail}")})
        if data_errors:
            findings.append({"severity": "critical",
                             "message": (f"[{hostname}] ZFS pool {name} has permanent data errors "
                                         f"(damaged files); `zpool status -v {name}` lists them, "
                                         f"copy what you can off the pool | "
                                         f"{data_errors} error(s)")})
        if scrub and scrub["state"] == "FINISHED" and scrub["errors"]:
            findings.append({"severity": "critical",
                             "message": (f"[{hostname}] last scrub of ZFS pool {name} found errors; "
                                         f"{act} | {scrub['errors']} error(s)")})
        if scrub is None or (scrub["state"] == "FINISHED" and scrub["end"]
                             and (now_epoch - scrub["end"]) / 86400 > POOL_SCRUB_WARN_DAYS):
            age = ("no scrub on record" if scrub is None else
                   f"last scrub finished {int((now_epoch - scrub['end']) / 86400)} days ago")
            findings.append({"severity": "warn",
                             "message": (f"[{hostname}] ZFS pool {name} has no recent scrub; check "
                                         f"/etc/cron.d/zfsutils-linux on {hostname} | {age}")})
    return summary, findings


def host_pool_health(host):
    """`zpool status` health for `host`: (summary, findings). (None, []) without ZFS.

    Until 2026-11 nothing read pool health at all — the doctor only measured capacity and
    ZED is not installed — so a DEGRADED pool or climbing checksum errors paged nobody.
    `zpool status -j` (OpenZFS 2.3) works unprivileged and gives structured counts.
    """
    script = ("PATH=$PATH:/usr/sbin:/sbin; command -v zpool >/dev/null 2>&1 || exit 3; "
              "zpool list -H >/dev/null 2>&1 || exit 3; zpool status -j --json-int")
    out, rc = run_on(host, ["sh", "-c", script], timeout=20)
    if rc == 3:
        return None, []
    try:
        status = json.loads(out) if rc == 0 else None
    except ValueError:
        status = None
    if not isinstance(status, dict):
        # A pool we cannot read is itself a problem (hung pool, broken zfs userland).
        return {"error": f"zpool status failed (rc {rc})"}, [{
            "severity": "warn",
            "message": (f"[{host.name}] zpool status could not be read, pool health unknown; "
                        f"run `zpool status` by hand | rc {rc}")}]
    return pool_health_findings(host.name, status, datetime.now(timezone.utc).timestamp())


def host_smartd(host):
    """State of hl-smartd on hosts that carry our smartd config; None elsewhere."""
    script = (f"[ -f {SMARTD_CONF} ] || exit 3; "
              f"systemctl is-active {SMARTD_UNIT} 2>/dev/null || true")
    out, rc = run_on(host, ["sh", "-c", script], timeout=15)
    if rc != 0:
        return None  # no config here (3), or SSH itself failed — reported elsewhere
    lines = (out or "").strip().splitlines()
    return lines[-1] if lines else "unknown"


def collect_host(host):
    """Per-host disk + docker + VPN watchdog over SSH. Returns (host_dict, findings)."""
    findings = []
    dpct = host_disk_pct(host)
    if dpct is not None and dpct >= DISK_WARN_PCT:
        findings.append({"severity": "warn", "message": f"[{host.name}] Root disk {dpct}% full"})
    pool = host_pool_disk(host)
    if pool is not None:
        pname = pool.get("pool_name", POOL_PATH)
        # Warn and critical are worded differently on purpose: ingest.py keys open alerts
        # with digits collapsed, so only the words tell a crossing of 90 from one of 80.
        if pool["used_pct"] >= POOL_CRIT_PCT:
            findings.append({"severity": "critical",
                             "message": (f"[{host.name}] Storage pool {pname} is CRITICALLY full: "
                                         f"{pool['used_pct']}% used, {pool['avail_gb']} GB free — "
                                         f"free space now, before the app tier and homelab.db "
                                         f"stop writing")})
        elif pool["used_pct"] >= POOL_WARN_PCT:
            findings.append({"severity": "warn",
                             "message": (f"[{host.name}] Storage pool {pname} filling up: "
                                         f"{pool['used_pct']}% used, {pool['avail_gb']} GB free")})
    quotas = host_dataset_quotas(host)
    for q in quotas:
        if q["used_pct"] >= QUOTA_WARN_PCT:
            findings.append({"severity": "warn",
                             "message": (f"[{host.name}] ZFS dataset {q['dataset']} near its quota: "
                                         f"{q['used_pct']}% of {q['quota_gb']} GB — writes into it "
                                         f"fail with 'Disk quota exceeded' at 100%")})
    # Critical, not warn: an unmounted dataset means writes are silently landing on
    # the boot disk instead of the pool, and every symptom otherwise reads as normal.
    unmounted = host_unmounted_datasets(host)
    for ds in unmounted:
        findings.append({"severity": "critical",
                         "message": (f"[{host.name}] ZFS dataset {ds['dataset']} is NOT mounted at "
                                     f"{ds['mountpoint']} — writes there are going to the "
                                     f"underlying disk, invisible to the share and to backups")})
    # Critical: the next reboot (planned or a power blip) comes up without the pool.
    gap_kernel = host_zfs_next_kernel_gap(host)
    if gap_kernel:
        findings.append({"severity": "critical",
                         "message": (f"[{host.name}] next-boot kernel {gap_kernel} has no zfs "
                                     f"module — a reboot or power blip comes up WITHOUT the "
                                     f"ZFS pool. Install linux-headers-amd64 so DKMS builds it "
                                     f"(opti-deploy.yml does), and do not reboot until "
                                     f"`modinfo -k {gap_kernel} zfs` resolves")})
    # Pool health (state, vdev I/O/checksum errors, data errors, scrub result).
    pool_health, pool_health_f = host_pool_health(host)
    findings += pool_health_f
    # smartd is the realtime disk alarm; if it dies, disk failures page nobody.
    smartd = host_smartd(host)
    if smartd is not None and smartd != "active":
        findings.append({"severity": "warn",
                         "message": (f"[{host.name}] {SMARTD_UNIT} is not running, so disk SMART "
                                     f"failures will not push; check `systemctl status {SMARTD_UNIT}` "
                                     f"(and that SMART is still off in the OMV UI) | state {smartd}")})
    autoupdate = host_autoupdate(host)
    if autoupdate is not None:
        autoupdate["hold"] = host_autoupdate_hold(host)
        findings += autoupdate_findings(host.name, autoupdate)
    containers = host_containers(host)
    down = [c for c in (containers or []) if "Up" not in (c.get("status") or "")]
    for c in down:
        findings.append({"severity": "warn",
                         "message": f"[{host.name}] container {c['name']} not up: {c['status']}"})
    vpn = host_vpn_status(host)
    if vpn is not None:
        findings += vpn_findings(host.name, vpn)

    parts = []
    if dpct is not None:
        parts.append(f"disk {dpct}%")
    if pool is not None:
        parts.append(f"pool {pool['used_pct']}%")
    for pname, ph in sorted((pool_health or {}).items()):
        if isinstance(ph, dict):
            scrub = ph.get("scrub") or {}
            when = (datetime.fromtimestamp(scrub["end"], timezone.utc).strftime("%Y-%m-%d")
                    if scrub.get("end") else "never")
            parts.append(f"{pname} {ph['state']}, scrubbed {when}")
    if containers is not None:
        parts.append(f"{len(containers)} container(s)")
    if vpn is not None:
        parts.append(f"vpn {vpn.get('status', '?')}")
    if autoupdate is not None:
        if autoupdate.get("hold"):
            parts.append("autoupdate held")
        else:
            parts.append(f"autoupdate {autoupdate['result']}")
    summary = ", ".join(parts) or "no disk/docker data"
    status = "warn" if findings else "ok"
    return ({"host": host.name, "status": status, "summary": summary,
             "metrics": {"disk_used_pct": dpct, "pool": pool, "quotas": quotas,
                         "containers": containers, "pool_health": pool_health,
                         "smartd": smartd,
                         "vpn": vpn, "autoupdate": autoupdate}}, findings)


def build_log(services_state, host_dicts, stale, findings):
    L = ["# Homelab Doctor", "", f"_Generated {now_iso()}_", "",
         "## Services (network-wide)", "",
         "| Service | Up | Detail | Cert days left |", "|---|---|---|---|"]
    for s in services_state:
        L.append(f"| {s['name']} | {'✅' if s['up'] else '❌'} | {s['detail']} | "
                 f"{s.get('cert_days_left', '—')} |")
    L.append("")
    L.append("## Hosts (disk + docker)")
    L.append("")
    for hd in host_dicts:
        m = hd["metrics"]
        L.append(f"### {hd['host']}")
        L.append("")
        L.append(f"- Root disk: {m.get('disk_used_pct') if m.get('disk_used_pct') is not None else '?'}%")
        pool = m.get("pool")
        if pool is not None:
            L.append(f"- Pool {pool.get('pool_name', POOL_PATH)}: {pool['used_pct']}% used "
                     f"({pool['avail_gb']} GB free)")
        for q in m.get("quotas") or []:
            L.append(f"- Dataset {q['dataset']}: {q['used_pct']}% of its {q['quota_gb']} GB quota")
        au = m.get("autoupdate")
        if au is not None:
            L.append(f"- Autoupdate: {au['result']} (last run {au.get('last_run') or '?'})"
                     + (" — reboot pending" if au.get("reboot_required") else ""))
        vpn = m.get("vpn")
        if vpn is not None:
            L.append(f"- VPN watchdog: {vpn.get('status', '?')} — forwarded port "
                     f"{vpn.get('forwarded_port', '?')}, qbt {vpn.get('qbt_listen_port', '?')}, "
                     f"exit IP {vpn.get('public_ip') or '?'} (as of {vpn.get('ts', '?')})")
        containers = m.get("containers")
        if containers is None:
            L.append("- Docker: not present / unavailable")
        elif containers:
            L += ["", "| Container | Status |", "|---|---|"]
            for c in containers:
                L.append(f"| {c['name']} | {c['status']} |")
        else:
            L.append("- Docker: no running containers")
        L.append("")
    if stale:
        L += ["## Stale reports", ""]
        for fn, age in stale:
            L.append(f"- {fn} — {age}h old")
        L.append("")
    L += ["## Concerns / watch list", ""]
    if findings:
        for it in findings:
            L.append(f"- **{it['severity'].upper()}** — {it['message']}")
    else:
        L.append("- None.")
    L.append("")
    return "\n".join(L)


def main():
    os.makedirs(AGENT_LOGS_DIR, exist_ok=True)
    findings = []

    # ── Network-wide: services + certs (single vantage point) ──
    services_state = []
    for name, url, cert in SERVICES:
        up, detail = check_service(url)
        entry = {"name": name, "url": url, "up": up, "detail": detail}
        if cert:
            days = cert_days_left_openssl(*cert)
            if days is not None:
                entry["cert_days_left"] = days
                # 45 days, not 14. These are self-signed LAN certs with no ACME or
                # any other renewal automation behind them (checked 2026-09-10: no
                # cert cron, no renew timer) — replacing one means generating it,
                # updating nginx and restarting the proxy, by hand. A fortnight's
                # notice suits a process that renews itself; it is not enough for a
                # process that is a person remembering. The current pair expire
                # 2028-11-04, so this costs nothing today and matters in two years.
                if days < 45:
                    findings.append({"severity": "warn" if days >= 0 else "critical",
                                     "message": f"{name} TLS cert expires in {days} day(s)"})
        services_state.append(entry)
        if not up:
            findings.append({"severity": "critical",
                             "message": f"{name} unreachable ({detail})"})

    # ── Per-host: disk + docker over SSH (parallel fan-out; see _hosts.collect_parallel) ──
    host_dicts = []

    def _per_host(host):
        ok, detail = probe(host)
        if not ok:
            return ("unreachable", detail)
        return ("ok",) + collect_host(host)

    try:
        ensure_key()
        for host, res, err in collect_parallel(hosts(), _per_host):
            if err is not None:
                findings.append({"severity": "warn",
                                 "message": f"[{host.name}] collector error: {err}"})
                host_dicts.append({"host": host.name, "status": "unknown",
                                   "summary": f"collector error: {err}", "metrics": {}})
                continue
            if res[0] == "unreachable":
                detail = res[1]
                # Expected-absent hosts report, but do not accuse. See INTERMITTENT_HOSTS.
                if host.name not in INTERMITTENT_HOSTS:
                    findings.append({"severity": "warn",
                                     "message": f"[{host.name}] unreachable over SSH — {detail}"})
                host_dicts.append({"host": host.name, "status": "unknown",
                                   "summary": f"unreachable ({detail})", "metrics": {}})
                continue
            _, hd, hf = res
            host_dicts.append(hd)
            findings += hf
    except MissingKeyError as e:
        findings.append({"severity": "warn",
                         "message": f"Per-host disk/docker checks skipped — {e}"})

    # ── Report freshness (local agent-logs) ──
    stale = report_freshness()
    for fn, age in stale:
        findings.append({"severity": "warn",
                         "message": f"Stale report: {fn} last updated {age}h ago"})

    if any(f["severity"] == "critical" for f in findings):
        status = "critical"
    elif findings:
        status = "warn"
    else:
        status = "ok"

    up_count = sum(1 for s in services_state if s["up"])
    summary = f"{up_count}/{len(services_state)} services up"
    reachable = [h for h in host_dicts if h["status"] != "unknown"]
    summary += f", {len(reachable)}/{len(host_dicts)} host(s)"
    if findings:
        summary += f", {len(findings)} flag(s)"

    report = {
        "tool": "homelab-doctor",
        "run_at": now_iso(),
        "status": status,
        "summary": summary,
        "findings": findings,
        "services": services_state,
        "hosts": host_dicts,
        "stale_reports": [{"file": f, "age_hours": a} for f, a in stale],
        "log": build_log(services_state, host_dicts, stale, findings),
    }
    latest, dated = write_report(REPORT_BASE, report)
    print(f"Report written: {latest} + {dated} (status={status})")


if __name__ == "__main__":
    main()
