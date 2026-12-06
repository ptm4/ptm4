"""The throwaway container that runs commands for folder mode. It can see one folder of the host and nothing else."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .config import APP_DIR, Config
from .service import ServiceError, run

MAX_OUTPUT = 6000


def image_exists(cfg: Config) -> bool:
    return run(["podman", "image", "exists", cfg.workspace.image], timeout=30).returncode == 0


def build_image(cfg: Config, say=print) -> None:
    """Builds the workspace image from workspace/Containerfile. Takes a few minutes the first time."""
    context = APP_DIR / "workspace"
    if not (context / "Containerfile").is_file():
        raise ServiceError(f"workspace/Containerfile is missing in {APP_DIR}")
    say("Building the command sandbox image. This happens once and takes a few minutes.")
    proc = subprocess.Popen(["podman", "build", "--tag", cfg.workspace.image, str(context)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    tail = []
    for line in proc.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-15:]
        if line.startswith(("STEP", "COMMIT", "Successfully")):
            say("  " + line[:110])
    if proc.wait() != 0:
        raise ServiceError("Building the command sandbox image failed:\n" + "\n".join(tail))
    say("The command sandbox image is ready.")


class Workspace:
    """One running sandbox container bound to one folder."""

    def __init__(self, cfg: Config, folder: Path, name: str | None = None):
        self.cfg = cfg
        self.folder = Path(folder).resolve()
        self.name = name or cfg.workspace.container
        self.started = False

    def start(self, say=print) -> None:
        if not self.folder.is_dir():
            raise ServiceError(f"{self.folder} is not a folder.")
        if not image_exists(self.cfg):
            build_image(self.cfg, say=say)
        run(["podman", "rm", "-f", self.name], timeout=60)
        w = self.cfg.workspace
        argv = ["podman", "run", "--detach", "--rm", "--pull=never", "--name", self.name,
                "--hostname", "sandbox",
                "--memory", w.memory, "--cpus", w.cpus,
                "--security-opt=no-new-privileges",
                "--volume", f"{self.folder}:/work:rw", "--workdir", "/work"]
        if not w.network:
            argv += ["--network", "none"]
        argv += [w.image, "sleep", "infinity"]
        r = run(argv, timeout=120)
        if r.returncode != 0:
            raise ServiceError("Could not start the command sandbox:\n" + (r.stderr.strip() or r.stdout.strip()))
        self.started = True

    def exec(self, command: str, timeout: int | None = None) -> tuple[int, str]:
        """Runs one shell command in /work. Returns (exit code, output). The output is cut to a readable size."""
        if not self.started:
            self.start(say=lambda *_: None)
        timeout = timeout or self.cfg.workspace.command_timeout
        # `timeout` inside the container ends the command itself; the outer limit only catches a stuck podman.
        argv = ["podman", "exec", "--workdir", "/work", self.name,
                "timeout", "--signal=TERM", "--kill-after=5", str(timeout), "bash", "-lc", command]
        r = run(argv, timeout=timeout + 30)
        out = (r.stdout + (("\n" + r.stderr) if r.stderr.strip() else "")).strip()
        if r.returncode == 124:
            out += f"\n[stopped: the command ran longer than {timeout} seconds]"
        return r.returncode, clip(out)

    def stop(self) -> None:
        if self.started:
            run(["podman", "rm", "-f", "-t", "1", self.name], timeout=60)
            self.started = False


def stop_all(cfg: Config) -> int:
    """Removes every command sandbox that is still around, whichever chat started it. Returns how many."""
    r = run(["podman", "ps", "-a", "--format", "{{.Names}}", "--filter", f"name=^{cfg.workspace.container}"], timeout=30)
    names = [n for n in r.stdout.split() if n.startswith(cfg.workspace.container)] if r.returncode == 0 else []
    for name in names:
        run(["podman", "rm", "-f", "-t", "1", name], timeout=60)
    return len(names)


def clip(text: str, limit: int = MAX_OUTPUT) -> str:
    """Keeps the start and the end of long output; the middle is what a reader needs least."""
    if len(text) <= limit:
        return text
    head, tail = text[: limit * 2 // 3], text[-(limit // 3):]
    return f"{head}\n[... {len(text) - len(head) - len(tail)} characters left out ...]\n{tail}"
