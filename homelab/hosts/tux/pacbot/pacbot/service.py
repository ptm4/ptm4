"""Starts, stops and inspects the model server. Everything goes through rootless Podman; nothing here needs root."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import Config, Model, data_home

INSTALL_LINE = "sudo pacman -S --needed podman nvidia-container-toolkit"


class ServiceError(Exception):
    """A problem the user can act on. The message is shown as it is, without a traceback."""


def run(argv: list[str], timeout: float | None = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{argv[0]}: no answer after {timeout} seconds")


# ---------------------------------------------------------------- prerequisites and the GPU

def problems() -> list[str]:
    """What is missing on this machine, each with the line that fixes it. Empty when all is well."""
    out = []
    if not shutil.which("podman") or not shutil.which("nvidia-ctk"):
        out.append(f"Podman or the NVIDIA container toolkit is not installed. Run: {INSTALL_LINE}")
    if not shutil.which("nvidia-smi"):
        out.append("nvidia-smi was not found, so the NVIDIA driver does not seem to be installed.")
    return out


def driver_version() -> str:
    try:
        return Path("/sys/module/nvidia/version").read_text().strip()
    except OSError:
        r = run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], timeout=10)
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else "unknown"


def gpu() -> dict:
    """VRAM in MiB and load in percent. Empty when nvidia-smi cannot be asked."""
    r = run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu,name",
             "--format=csv,noheader,nounits"], timeout=10)
    if r.returncode != 0 or not r.stdout.strip():
        return {}
    used, total, util, name = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",", 3)]
    return {"used_mib": int(used), "total_mib": int(total), "free_mib": int(total) - int(used),
            "util_percent": int(util), "name": name}


def ensure_cdi(cfg: Config) -> None:
    """Podman learns how to hand the GPU to a container from a CDI spec. The spec names driver files by
    version, so it is rebuilt here, as the user, whenever the driver version changed."""
    spec, stamp = cfg.cdi_dir / "nvidia.yaml", cfg.cdi_dir / "driver-version"
    version = driver_version()
    if spec.is_file() and stamp.is_file() and stamp.read_text().strip() == version:
        return
    cfg.cdi_dir.mkdir(parents=True, exist_ok=True)
    r = run(["nvidia-ctk", "cdi", "generate", f"--output={spec}"], timeout=120)
    if r.returncode != 0 or not spec.is_file():
        raise ServiceError("Could not describe the GPU for Podman (nvidia-ctk cdi generate failed):\n"
                           + (r.stderr.strip() or r.stdout.strip()))
    stamp.write_text(version + "\n")


def podman(cfg: Config, *args: str) -> list[str]:
    return ["podman", "--cdi-spec-dir", str(cfg.cdi_dir), *args]


# ---------------------------------------------------------------- state

def container_info(cfg: Config, name: str | None = None) -> dict | None:
    r = run(["podman", "container", "inspect", name or cfg.container, "--format", "json"], timeout=20)
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
        return data[0] if data else None
    except (ValueError, IndexError):
        return None


def health(cfg: Config, timeout: float = 2.0) -> str:
    """'ok' when the model answers, 'loading' while it loads, 'down' when nothing listens."""
    try:
        with urllib.request.urlopen(cfg.base_url + "/health", timeout=timeout) as resp:
            return "ok" if resp.status == 200 else "loading"
    except urllib.error.HTTPError as e:
        return "loading" if e.code == 503 else "down"
    except (OSError, ValueError):
        return "down"


def weights_state(cfg: Config, model: Model) -> str:
    path = cfg.models_dir / model.file
    if path.is_file() and path.stat().st_size == model.size:
        return "ready"
    if path.with_name(path.name + ".part").is_file():
        return "partial"
    return "missing"


def status(cfg: Config) -> dict:
    """Everything the command line and the window show, in one dictionary."""
    probs = problems()
    info = container_info(cfg) if not probs else None
    running = bool(info and info.get("State", {}).get("Running"))
    state, model_key = "stopped", None
    if probs:
        state = "unavailable"
    elif running:
        model_key = (info.get("Config", {}).get("Labels") or {}).get("pacbot.model")
        state = "running" if health(cfg) == "ok" else "starting"
    model = cfg.models.get(model_key) if model_key else None
    return {
        "state": state,
        "problems": probs,
        "model": model_key,
        "model_title": model.title if model else None,
        "context": model.context if model else None,
        "url": cfg.base_url,
        "started_at": info.get("State", {}).get("StartedAt") if running else None,
        "gpu": gpu(),
        "default_model": cfg.default_model,
        "models": {k: {"title": m.title, "note": m.note, "weights": weights_state(cfg, m),
                       "size_gb": round(m.size / 1e9, 1)} for k, m in cfg.models.items()},
    }


# ---------------------------------------------------------------- start and stop

def logs(cfg: Config, tail: int = 40) -> str:
    r = run(["podman", "logs", "--tail", str(tail), cfg.container], timeout=20)
    return (r.stdout + r.stderr).strip()


def down(cfg: Config, say=print) -> bool:
    """Stops the model server. Returns False when it was not running."""
    if container_info(cfg) is None:
        say("The model is not running.")
        return False
    run(["podman", "stop", "-t", "3", cfg.container], timeout=30)
    run(["podman", "rm", "-f", cfg.container], timeout=30)
    say("Stopped. The GPU memory is free again.")
    return True


def up(cfg: Config, key: str | None = None, say=print) -> dict:
    """Starts the model server with one model and waits until it answers."""
    probs = problems()
    if probs:
        raise ServiceError("\n".join(probs))
    model = cfg.model(key)

    info = container_info(cfg)
    if info is not None:
        current = (info.get("Config", {}).get("Labels") or {}).get("pacbot.model")
        if info.get("State", {}).get("Running") and current == model.key:
            say(f"{model.title} is already running at {cfg.base_url}")
            return status(cfg)
        say("Stopping the model that is running now.")
        down(cfg, say=lambda *_: None)

    state = weights_state(cfg, model)
    if state != "ready":
        raise ServiceError(f"The weights for {model.title} are {state}. Run: pacbot pull {model.key}")

    g = gpu()
    if g:
        need = model.vram_need_mib + cfg.vram_reserve_mib
        if g["free_mib"] < need:
            raise ServiceError(
                f"Not enough free GPU memory for {model.title}: {g['free_mib']} MiB is free, "
                f"{model.vram_need_mib} MiB is needed plus {cfg.vram_reserve_mib} MiB for the desktop. "
                "Close what is using the GPU (a game, for example) and try again.")

    ensure_cdi(cfg)
    if run(["podman", "image", "exists", cfg.image_ref], timeout=30).returncode != 0:
        say(f"Fetching the llama.cpp image ({cfg.image_tag}). This happens once.")
        r = subprocess.run(["podman", "pull", cfg.image_ref])
        if r.returncode != 0:
            raise ServiceError("Could not fetch the llama.cpp image. Check the network and try again.")

    argv = podman(
        cfg, "run", "--detach", "--rm", "--pull=never",
        "--name", cfg.container,
        "--label", f"pacbot.model={model.key}",
        "--device", "nvidia.com/gpu=all",
        "--cap-drop=all", "--security-opt=no-new-privileges",
        "--cpuset-cpus", cfg.cpuset, "--memory", cfg.memory,
        "--volume", f"{cfg.models_dir}:/models:ro",
        "--publish", f"{cfg.host}:{cfg.port}:8080",
        cfg.image_ref,
        "--model", f"/models/{model.file}", "--alias", model.key,
        "--host", "0.0.0.0", "--port", "8080",
        "--ctx-size", str(model.context), "--threads", str(cfg.threads),
        "--parallel", "1", "--jinja",
        *model.args)
    r = run(argv, timeout=120)
    if r.returncode != 0:
        raise ServiceError("Podman could not start the model server:\n" + (r.stderr.strip() or r.stdout.strip()))

    say(f"Loading {model.title} ...")
    deadline = time.monotonic() + cfg.start_timeout
    while time.monotonic() < deadline:
        h = health(cfg)
        if h == "ok":
            g = gpu()
            vram = f", {g['used_mib']} of {g['total_mib']} MiB GPU memory in use" if g else ""
            say(f"Running: {model.title} at {cfg.base_url}{vram}")
            return status(cfg)
        info = container_info(cfg)
        if info is None or not info.get("State", {}).get("Running"):
            tail = logs(cfg) if info is not None else "(the container is gone; run 'pacbot up' again to see its output)"
            run(["podman", "rm", "-f", cfg.container], timeout=30)
            raise ServiceError("The model server stopped while loading. Its last lines:\n" + tail)
        time.sleep(1)
    tail = logs(cfg)
    down(cfg, say=lambda *_: None)
    raise ServiceError(f"The model did not finish loading in {cfg.start_timeout} seconds. Its last lines:\n" + tail)


# ---------------------------------------------------------------- weights

def _sha256(path: Path, say=None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def pull(cfg: Config, key: str | None = None, say=print) -> None:
    """Downloads one model's weights (resuming a partial file) and checks them against the pinned checksum."""
    model = cfg.model(key)
    if not re.fullmatch(r"[0-9a-f]{64}", model.sha256):
        # Found out the hard way: a placeholder here used to fail only after the whole download.
        raise ServiceError(
            f"No checksum is set for '{model.key}' in pacbot.conf (sha256 = {model.sha256[:20] or 'empty'}), so the "
            "download could not be verified. Put the file's sha256 from its Hugging Face page there first.")
    cfg.models_dir.mkdir(parents=True, exist_ok=True)
    final = cfg.models_dir / model.file
    part = final.with_name(final.name + ".part")
    if final.is_file() and final.stat().st_size == model.size:
        say(f"{model.title}: already downloaded ({model.size / 1e9:.1f} GB).")
        return
    have = part.stat().st_size if part.is_file() else 0
    if have < model.size:
        req = urllib.request.Request(model.url, headers={"User-Agent": "pacbot"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        say(f"{model.title}: downloading {(model.size - have) / 1e9:.1f} GB from {model.repo}")
        last = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, part.open("ab" if have else "wb") as out:
                if have and resp.status != 206:
                    raise ServiceError("The server did not resume the download. Delete the .part file and try again.")
                while chunk := resp.read(4 * 1024 * 1024):
                    out.write(chunk)
                    have += len(chunk)
                    if time.monotonic() - last > 5:
                        last = time.monotonic()
                        say(f"  {have / 1e9:5.1f} of {model.size / 1e9:.1f} GB")
        except (OSError, urllib.error.URLError) as e:
            raise ServiceError(f"The download stopped ({e}). Run the same command again to resume.") from e
    say(f"{model.title}: checking the checksum")
    got = _sha256(part)
    if got != model.sha256:
        raise ServiceError(
            f"The checksum of {part.name} does not match pacbot.conf.\n  pacbot.conf: {model.sha256}\n  this file:   {got}\n"
            "If pacbot.conf holds the right value, delete the .part file and download again. If the value in "
            "pacbot.conf was wrong, correct it and run the same command: the download is kept and only re-checked.")
    part.rename(final)
    say(f"{model.title}: ready.")


def verify(cfg: Config, key: str | None = None, say=print) -> bool:
    model = cfg.model(key)
    path = cfg.models_dir / model.file
    if not path.is_file():
        say(f"{model.title}: not downloaded.")
        return False
    ok = _sha256(path) == model.sha256
    say(f"{model.title}: checksum {'matches' if ok else 'DOES NOT MATCH'}.")
    return ok


# ---------------------------------------------------------------- remove and rebuild

def destroy(cfg: Config, weights: bool = False, say=print) -> None:
    """Removes the containers, the images and the GPU description. The weights stay unless asked for."""
    if shutil.which("podman"):
        run(["podman", "rm", "-f", cfg.container], timeout=60)
        from .workspace import stop_all          # here, not at the top: workspace imports this module
        stop_all(cfg)
        for image in (cfg.image_ref, cfg.workspace.image):
            if run(["podman", "image", "exists", image], timeout=30).returncode == 0:
                run(["podman", "rmi", "-f", image], timeout=120)
                say(f"Removed image {image}")
    shutil.rmtree(cfg.cdi_dir, ignore_errors=True)
    if weights:
        shutil.rmtree(cfg.models_dir, ignore_errors=True)
        say("Removed the model weights.")
    else:
        say(f"The model weights were kept in {cfg.models_dir}")
    say(f"Chats and settings were kept in {data_home()}")
