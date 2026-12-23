"""Open WebUI as pacbot's browser front end, tied to the model's lifetime.

`pacbot web` starts the model (the same container `pacbot up` starts), then Open WebUI in a second rootless
Podman container, then a browser window on it. When that window closes, both containers are stopped and
removed, so the GPU memory and the RAM are free again. Nothing here needs root and nothing starts at boot.
"""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import homelab, service
from .config import Config, data_home
from .service import ServiceError, run

# Browsers tried in this order when [webui] browser = auto. Chromium-family ones get an app window
# (no tabs, no address bar); Firefox gets an ordinary window in its own profile.
CHROMIUM_FAMILY = ["chromium", "google-chrome-stable", "google-chrome", "brave", "brave-browser",
                   "vivaldi-stable", "microsoft-edge-stable", "thorium-browser"]
FIREFOX_FAMILY = ["firefox", "librewolf", "floorp", "zen-browser"]

# A window that closes sooner than this after it was opened most likely handed the URL to a browser that
# was already running with the same profile, so its exit says nothing about the window being closed.
HANDOFF_SECONDS = 4


class Stop(Exception):
    """Raised from a signal handler so the teardown in `session` runs on logout, Ctrl+C or kill."""


# ---------------------------------------------------------------- the Open WebUI container

def url(cfg: Config) -> str:
    return f"http://{cfg.webui.host}:{cfg.webui.port}"


def health(cfg: Config, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url(cfg) + "/health", timeout=timeout) as resp:
            return resp.status == 200
    except (OSError, ValueError):
        return False


def running(cfg: Config) -> bool:
    info = service.container_info(cfg, cfg.webui.container)
    return bool(info and info.get("State", {}).get("Running"))


def secret_key(cfg: Config) -> str:
    """Open WebUI signs its sessions with this. It is made once and kept, so a restart does not log the
    browser out. It stays on this machine, in pacbot's own data folder, readable by you only."""
    path = data_home() / "webui-secret"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        old = os.umask(0o077)
        try:
            path.write_text(secrets.token_urlsafe(32) + "\n")
        finally:
            os.umask(old)
    return path.read_text().strip()


# The name Open WebUI knows the homelab database by. Its tools show up in a chat as homelab_hl_status and so on.
HOMELAB_SERVER_ID = "homelab"


def tool_servers(cfg: Config, say=print) -> list[dict]:
    """The tool servers Open WebUI is given: only homelab-db, which is read-only by design. SSH and file
    tools are not offered here, because Open WebUI runs a tool the moment the model asks for it and has no
    step where you approve it. Those stay in the GTK window. Empty when the token or opti is missing, so a
    chat is never left waiting on a database that does not answer."""
    if not cfg.webui.homelab_tools:
        return []
    tok = homelab.token()
    if not tok:
        say("Homelab tools are off for this session: HL_DB_TOKEN was not found (see 'pacbot homelab').")
        return []
    try:
        homelab.Db(cfg).tools(refresh=True)
    except homelab.HomelabError as e:
        say(f"Homelab tools are off for this session: {e}")
        return []
    return [{
        "type": "mcp", "url": cfg.homelab.db_url, "path": "", "auth_type": "bearer", "key": tok,
        "config": {"enable": True, "access_control": None},
        "info": {"id": HOMELAB_SERVER_ID, "name": "Homelab database",
                 "description": "Read-only: homelab status, hosts, changes, metrics, incidents, runbook search."},
    }]


def secret_env(cfg: Config, say=print) -> dict[str, str]:
    """Settings that hold a secret. They reach Podman through pacbot's own environment (`--env NAME` with no
    value), so the homelab token is never on a command line. It exists in the container while it runs and
    is gone when the container is removed. With config_from_repo = on it is not written to the volume."""
    return {"TOOL_SERVER_CONNECTIONS": json.dumps(tool_servers(cfg, say=say))}


def run_argv(cfg: Config, passthrough: tuple[str, ...] = ()) -> list[str]:
    """The podman command that starts Open WebUI. Kept separate so it can be read and tested on its own.
    `passthrough` names variables Podman takes from pacbot's environment instead of from this command."""
    w = cfg.webui
    env = {
        # Where it listens. Host networking lets it reach the model on 127.0.0.1; HOST keeps it off the LAN.
        "HOST": w.host,
        "PORT": str(w.port),
        # One model server: llama.cpp's OpenAI-compatible endpoint. No Ollama.
        "ENABLE_OLLAMA_API": "False",
        "ENABLE_OPENAI_API": "True",
        "OPENAI_API_BASE_URL": cfg.base_url + "/v1",
        "OPENAI_API_KEY": "none",
        # One person on one machine: no login page.
        "WEBUI_AUTH": "False",
        "WEBUI_NAME": "pacbot",
        "WEBUI_SECRET_KEY": secret_key(cfg),
        # Nothing leaves the machine: no model downloads, no update check, no telemetry.
        "OFFLINE_MODE": "True",
        "HF_HUB_OFFLINE": "1",
        "ANONYMIZED_TELEMETRY": "False",
        "DO_NOT_TRACK": "True",
        "SCARF_NO_ANALYTICS": "True",
        # The model answers one request at a time (--parallel 1). These background requests would queue
        # in front of your next question, so they are off. Titles stay on: one short request per chat.
        "ENABLE_AUTOCOMPLETE_GENERATION": "False",
        "ENABLE_FOLLOW_UP_GENERATION": "False",
        "ENABLE_TAGS_GENERATION": "False",
        # Memories live in the volume beside the chats, so they outlast the container. This only allows
        # the feature; `provision` switches it on for the one user after the start.
        "ENABLE_MEMORIES": "True" if w.memories else "False",
        # on: pacbot.conf decides these settings at every start, and changes made in the admin panel are
        # forgotten. off: pacbot.conf only seeds the first start and the admin panel wins after that.
        "ENABLE_PERSISTENT_CONFIG": "False" if w.config_from_repo else "True",
    }
    # No --rm: when it stops by itself its log stays readable until pacbot removes it.
    argv = ["podman", "run", "--detach", "--pull=never",
            "--name", w.container,
            "--label", "pacbot.role=webui",
            "--network", "host",
            "--security-opt=no-new-privileges",
            "--memory", w.memory, "--cpus", w.cpus,
            # A named volume, not a folder: on first use Podman copies the image's bundled embedding and
            # speech models into it, which a bind-mounted empty folder would hide.
            "--volume", f"{w.volume}:/app/backend/data"]
    for k, v in env.items():
        argv += ["--env", f"{k}={v}"]
    for k in passthrough:
        argv += ["--env", k]
    argv.append(cfg.webui.image_ref)
    return argv


# ---------------------------------------------------------------- settings that only the API can set

def _api(cfg: Config, path: str, body: dict | None = None, token: str = "", timeout: float = 20):
    """One call to Open WebUI's own API on this machine. Returns the decoded answer."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url(cfg) + path, headers=headers, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read() or b"null")


def provision(cfg: Config, model_key: str, tools_on: bool) -> list[str]:
    """Two settings have no environment variable, so they are set through the API after each start:
    the user's Memory switch, and the running model's entry (native tool calling, which is what hands the
    model the save-memory and search-memory tools, plus the homelab tools ticked by default).
    Returns what could not be set; the session goes on without it."""
    w, failed = cfg.webui, []
    try:
        # With WEBUI_AUTH off there is one built-in user and signing in needs no password.
        token = (_api(cfg, "/api/v1/auths/signin", {"email": "", "password": ""}) or {}).get("token", "")
        if not token:
            return ["Open WebUI gave no session, so memory and the homelab tools were not switched on"]
    except (OSError, ValueError) as e:
        return [f"Open WebUI's API did not answer ({e}), so memory and the homelab tools were not switched on"]

    try:
        settings = _api(cfg, "/api/v1/users/user/settings", token=token) or {}
        ui = dict(settings.get("ui") or {})
        if ui.get("memory") != w.memories:
            ui["memory"] = w.memories
            _api(cfg, "/api/v1/users/user/settings/update", {**settings, "ui": ui}, token=token)
    except (OSError, ValueError) as e:
        failed.append(f"the Memory switch ({e})")

    try:
        tool_ids = [f"server:mcp:{HOMELAB_SERVER_ID}"] if tools_on else []
        try:
            entry = _api(cfg, "/api/v1/models/model?id=" + urllib.request.quote(model_key, safe=""), token=token)
        except urllib.error.HTTPError:
            entry = None
        if entry:
            # Keep whatever you set on the model in the admin panel; only these two keys are pacbot's.
            meta, params = dict(entry.get("meta") or {}), dict(entry.get("params") or {})
            mine = [t for t in meta.get("toolIds") or [] if t != f"server:mcp:{HOMELAB_SERVER_ID}"] + tool_ids
            # An entry pacbot made before this check has capabilities = null, and every chat then fails
            # with "'NoneType' object has no attribute 'get'". Repair it; a dict set in the panel is kept.
            caps_ok = isinstance(meta.get("capabilities"), dict)
            if meta.get("toolIds") != mine or params.get("function_calling") != "native" or not caps_ok:
                meta["toolIds"], params["function_calling"] = mine, "native"
                if not caps_ok:
                    meta["capabilities"] = {}
                _api(cfg, "/api/v1/models/model/update",
                     {"id": model_key, "base_model_id": entry.get("base_model_id"), "name": entry.get("name") or model_key,
                      "meta": meta, "params": params, "access_control": entry.get("access_control"),
                      "is_active": entry.get("is_active", True)}, token=token)
        else:
            title = cfg.models[model_key].title if model_key in cfg.models else model_key
            _api(cfg, "/api/v1/models/create",
                 {"id": model_key, "base_model_id": None, "name": model_key,
                  # capabilities must be a dict, never left out: Open WebUI stores a missing one as null
                  # and then reads meta["capabilities"].get(...) on every chat. An empty dict means every
                  # capability takes Open WebUI's default (on), as for a model with no entry at all.
                  "meta": {"description": title, "toolIds": tool_ids, "capabilities": {}},
                  "params": {"function_calling": "native"}, "access_control": None, "is_active": True}, token=token)
    except (OSError, ValueError) as e:
        failed.append(f"the model's tool settings ({e})")
    return failed


def up(cfg: Config, say=print, model_key: str | None = None) -> None:
    """Starts Open WebUI and waits until it answers. The model should already be running."""
    if running(cfg) and health(cfg):
        return
    model_key = model_key or cfg.default_model
    run(["podman", "rm", "-f", cfg.webui.container], timeout=30)
    if run(["podman", "image", "exists", cfg.webui.image_ref], timeout=30).returncode != 0:
        say(f"Fetching the Open WebUI image ({cfg.webui.image_tag}, about 1.8 GB). This happens once.")
        if subprocess.run(["podman", "pull", cfg.webui.image_ref]).returncode != 0:
            raise ServiceError("Could not fetch the Open WebUI image. Check the network and try again.")
    secret = secret_env(cfg, say=say)
    tools_on = secret["TOOL_SERVER_CONNECTIONS"] != "[]"
    try:
        r = subprocess.run(run_argv(cfg, tuple(secret)), capture_output=True, text=True, timeout=120,
                           env={**os.environ, **secret})
    except subprocess.TimeoutExpired:
        raise ServiceError("Podman did not start Open WebUI within 120 seconds.") from None
    if r.returncode != 0:
        raise ServiceError("Podman could not start Open WebUI:\n" + (r.stderr.strip() or r.stdout.strip()))
    say("Starting Open WebUI ...")
    deadline = time.monotonic() + cfg.webui.start_timeout
    while time.monotonic() < deadline:
        if health(cfg):
            for problem in provision(cfg, model_key, tools_on):
                say(f"Note: could not set {problem}.")
            say("Memory: " + ("on, kept in the volume " + cfg.webui.volume if cfg.webui.memories else "off")
                + ". Homelab tools: " + ("on (read-only database)." if tools_on else "off."))
            return
        if not running(cfg):
            raise ServiceError("Open WebUI stopped while starting. Its last lines:\n" + logs(cfg))
        time.sleep(1)
    tail = logs(cfg)
    down(cfg)
    raise ServiceError(f"Open WebUI did not answer in {cfg.webui.start_timeout} seconds. Its last lines:\n" + tail)


def down(cfg: Config) -> bool:
    """Stops and removes the Open WebUI container. Chats and settings stay in the volume."""
    if service.container_info(cfg, cfg.webui.container) is None:
        return False
    run(["podman", "stop", "-t", "5", cfg.webui.container], timeout=30)
    run(["podman", "rm", "-f", cfg.webui.container], timeout=30)
    return True


def destroy(cfg: Config, data: bool = False, say=print) -> None:
    """Removes the Open WebUI container and image. Its chats and settings (the volume) stay unless asked for."""
    if not shutil.which("podman"):
        return
    run(["podman", "rm", "-f", cfg.webui.container], timeout=60)
    if run(["podman", "image", "exists", cfg.webui.image_ref], timeout=30).returncode == 0:
        run(["podman", "rmi", "-f", cfg.webui.image_ref], timeout=120)
        say(f"Removed image {cfg.webui.image_ref}")
    if data:
        run(["podman", "volume", "rm", "-f", cfg.webui.volume], timeout=60)
        say(f"Removed Open WebUI's chats and settings (volume {cfg.webui.volume}).")
    else:
        say(f"Open WebUI's chats and settings were kept in the Podman volume {cfg.webui.volume}")


def logs(cfg: Config, tail: int = 40) -> str:
    r = run(["podman", "logs", "--tail", str(tail), cfg.webui.container], timeout=20)
    return (r.stdout + r.stderr).strip()


# ---------------------------------------------------------------- the browser window

def browser_argv(cfg: Config, target: str) -> list[str]:
    """The command that opens one window on Open WebUI in a profile of its own, and that keeps running until
    that window is closed. A profile of its own matters: without it the command would hand the URL to a
    browser that is already open and exit at once, and pacbot could not tell when the window closes."""
    choice = cfg.webui.browser.strip()
    profile = data_home() / "browser"
    candidates = CHROMIUM_FAMILY + FIREFOX_FAMILY if choice in ("", "auto") else [choice]
    for name in candidates:
        exe = shutil.which(name)
        if not exe:
            continue
        base = Path(name).name
        if any(base.startswith(f) for f in FIREFOX_FAMILY):
            prof = profile / "firefox"
            prof.mkdir(parents=True, exist_ok=True)
            return [exe, "--new-instance", "--no-remote", "--profile", str(prof), target]
        prof = profile / "chromium"
        prof.mkdir(parents=True, exist_ok=True)
        return [exe, f"--app={target}", f"--user-data-dir={prof}", "--class=pacbot", "--no-first-run",
                "--no-default-browser-check", "--disable-sync", "--new-window"]
    tried = ", ".join(candidates)
    raise ServiceError(f"No browser found (tried {tried}). Install Chromium (sudo pacman -S --needed chromium) "
                       "or set [webui] browser in pacbot.conf.")


# ---------------------------------------------------------------- idle detection

def model_busy(cfg: Config) -> bool | None:
    """True while llama.cpp is working on a request, False when it is idle, None when it cannot be asked."""
    try:
        with urllib.request.urlopen(cfg.base_url + "/slots", timeout=3) as resp:
            slots = json.load(resp)
    except (OSError, ValueError, urllib.error.HTTPError):
        return None
    if not isinstance(slots, list):
        return None
    return any(bool(s.get("is_processing")) for s in slots if isinstance(s, dict))


# ---------------------------------------------------------------- the session

def notify(text: str) -> None:
    """A desktop notification, for when pacbot web was started from the app menu and no terminal is open."""
    if not sys.stderr.isatty() and shutil.which("notify-send"):
        run(["notify-send", "--app-name=pacbot", "--icon=pacbot-mascot-red", "pacbot", text], timeout=5)


def _lock() -> object | None:
    """Only one `pacbot web` at a time. Returns the open lock file, or None when another one holds it."""
    path = data_home() / "web.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.write(str(os.getpid()))
    f.flush()
    return f


def _close_browser(proc: subprocess.Popen) -> None:
    """Closes the window pacbot opened, with everything in its process group."""
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        if sig == signal.SIGTERM:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                return


def teardown(cfg: Config, say=print) -> None:
    """Stops Open WebUI and the model. Safe to call more than once and when nothing runs."""
    web_was = down(cfg)
    model_was = service.container_info(cfg) is not None
    if model_was:
        service.down(cfg, say=lambda *_: None)
    if web_was or model_was:
        g = service.gpu()
        free = f" {g['free_mib']} of {g['total_mib']} MiB GPU memory free." if g else ""
        say("Stopped Open WebUI and the model." + free)


def session(cfg: Config, model_key: str | None = None, open_browser: bool = True, say=print) -> int:
    """Start everything, wait for the window to close (or Ctrl+C, logout, idle), then stop everything."""
    lock = _lock()
    if lock is None:
        say(f"pacbot web is already running. Its window is at {url(cfg)}")
        if open_browser and shutil.which("xdg-open"):
            run(["xdg-open", url(cfg)], timeout=10)
        return 0

    def stop(signum, _frame):
        raise Stop(signal.Signals(signum).name)

    old = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    browser = None
    reason = "the window was closed"
    try:
        service.up(cfg, model_key, say=say)
        up(cfg, say=say, model_key=model_key)
        say(f"Open WebUI is at {url(cfg)}")
        if open_browser:
            argv = browser_argv(cfg, url(cfg))
            opened = time.monotonic()
            # A process group of its own, so the teardown can close the browser and every helper it started.
            browser = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            say("Close the window to stop pacbot and free the GPU.")
        else:
            say("Press Ctrl+C to stop pacbot and free the GPU.")

        idle_limit = cfg.idle_stop_minutes * 60
        last_active = time.monotonic()
        while True:
            time.sleep(2)
            if browser is not None and browser.poll() is not None:
                if time.monotonic() - opened < HANDOFF_SECONDS:
                    reason = ("the browser exited at once, so pacbot cannot tell when its window closes. "
                              "Set [webui] browser in pacbot.conf to a browser that is not already open")
                break
            if not service.container_info(cfg):
                reason = "the model was stopped elsewhere (pacbot down, or the pacbot window)"
                break
            if not running(cfg):
                reason = "Open WebUI stopped by itself. Its last lines:\n" + logs(cfg)
                break
            busy = model_busy(cfg)
            if busy or busy is None:
                last_active = time.monotonic()
            elif idle_limit and time.monotonic() - last_active > idle_limit:
                reason = f"nothing was asked for {cfg.idle_stop_minutes} minutes"
                notify(f"pacbot stopped: {reason}. The GPU memory is free.")
                break
    except Stop as e:
        reason = f"it was told to stop ({e})"
    except ServiceError as e:
        notify(str(e).splitlines()[0])
        raise
    finally:
        for s, h in old.items():
            signal.signal(s, signal.SIG_IGN)
        if browser is not None:
            _close_browser(browser)
        teardown(cfg, say=say)
        for s, h in old.items():
            signal.signal(s, h)
        lock.close()
    say(f"pacbot stopped because {reason}.")
    return 0
