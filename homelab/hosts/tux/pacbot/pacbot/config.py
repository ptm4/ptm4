"""Reads pacbot.conf: the shipped defaults first, then the user's overrides on top."""
from __future__ import annotations

import configparser
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

# pacbot.conf sits next to the package, both in the repo and in the installed copy.
APP_DIR = Path(__file__).resolve().parent.parent


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "pacbot"


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pacbot"


@dataclass
class Model:
    key: str
    title: str
    note: str
    repo: str
    revision: str
    file: str
    sha256: str
    size: int
    vram_need_mib: int
    context: int
    args: list[str]

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.file}"


@dataclass
class Workspace:
    image: str
    container: str
    network: bool
    memory: str
    cpus: str
    command_timeout: int


@dataclass
class Homelab:
    db_url: str
    ssh_hosts: list[str]
    sources: list[str]
    prompt_files: list[str]
    ssh_timeout: int


@dataclass
class WebUI:
    image: str = "ghcr.io/open-webui/open-webui"
    image_tag: str = "v0.7.2"
    image_digest: str = "sha256:16d9a3615b45f14a0c89f7ad7a3bf151f923ed32c2e68f9204eb17d1ce40774b"
    container: str = "pacbot-webui"
    volume: str = "pacbot-webui-data"
    host: str = "127.0.0.1"
    port: int = 3080
    memory: str = "3g"
    cpus: str = "2"
    start_timeout: int = 120
    browser: str = "auto"
    config_from_repo: bool = True
    memories: bool = True
    homelab_tools: bool = True

    @property
    def image_ref(self) -> str:
        return f"{self.image}@{self.image_digest}"


@dataclass
class Config:
    image: str
    image_tag: str
    image_digest: str
    container: str
    host: str
    port: int
    default_model: str
    cpuset: str
    threads: int
    memory: str
    vram_reserve_mib: int
    start_timeout: int
    idle_stop_minutes: int
    workspace: Workspace
    homelab: Homelab
    webui: WebUI = field(default_factory=WebUI)
    effort: dict[str, int] = field(default_factory=dict)
    effort_default: str = "medium"
    auto_still_asks: list[str] = field(default_factory=list)
    models: dict[str, Model] = field(default_factory=dict)

    @property
    def image_ref(self) -> str:
        return f"{self.image}@{self.image_digest}"

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def models_dir(self) -> Path:
        return data_home() / "models"

    @property
    def cdi_dir(self) -> Path:
        return data_home() / "cdi"

    def effort_params(self, level: str | None) -> dict:
        """What to add to a request so the model thinks as long as this effort level allows.
        Checked against llama.cpp b12464 with Qwen3.6: the first form switches thinking off, the second
        cuts it after that many tokens. Leaving both out lets the model think as long as it likes."""
        budget = self.effort.get(level or self.effort_default, -1)
        if budget == 0:
            return {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}
        if budget > 0:
            return {"thinking_budget_tokens": budget}
        return {}

    def risky(self, command: str) -> bool:
        """True for a command that Auto mode still stops and asks about (see [permissions] in pacbot.conf)."""
        for pattern in self.auto_still_asks:
            try:
                if re.search(pattern, command, re.I):
                    return True
            except re.error:
                continue
        return False

    def model(self, key: str | None) -> Model:
        key = key or self.default_model
        if key not in self.models:
            raise ConfigError(f"no model called '{key}'. Known models: {', '.join(self.models)}")
        return self.models[key]


class ConfigError(Exception):
    pass


def _on(value: str) -> bool:
    return value.strip().lower() in ("on", "yes", "true", "1")


def load() -> Config:
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=None)
    shipped = APP_DIR / "pacbot.conf"
    if not shipped.is_file():
        raise ConfigError(f"pacbot.conf is missing at {shipped}")
    parser.read([shipped, config_home() / "pacbot.conf"], encoding="utf-8")
    try:
        s = parser["service"]
        w = parser["workspace"]
        h = parser["homelab"]
        cfg = Config(
            image=s["image"], image_tag=s["image_tag"], image_digest=s["image_digest"],
            container=s["container"], host=s["host"], port=s.getint("port"),
            default_model=s["default_model"], cpuset=s["cpuset"], threads=s.getint("threads"),
            memory=s["memory"], vram_reserve_mib=s.getint("vram_reserve_mib"),
            start_timeout=s.getint("start_timeout"),
            idle_stop_minutes=s.getint("idle_stop_minutes", fallback=30),
            workspace=Workspace(
                image=w["image"], container=w["container"],
                network=w.get("network", "on").strip().lower() in ("on", "yes", "true", "1"),
                memory=w["memory"], cpus=w["cpus"], command_timeout=w.getint("command_timeout")),
            homelab=Homelab(
                db_url=h["db_url"], ssh_hosts=h["ssh_hosts"].split(), sources=shlex.split(h["sources"]),
                prompt_files=h["prompt_files"].split(), ssh_timeout=h.getint("ssh_timeout")),
        )
        # [webui] is optional in the file, so an older personal pacbot.conf keeps working.
        if parser.has_section("webui"):
            u, d = parser["webui"], WebUI()
            cfg.webui = WebUI(
                image=u.get("image", d.image), image_tag=u.get("image_tag", d.image_tag),
                image_digest=u.get("image_digest", d.image_digest), container=u.get("container", d.container),
                volume=u.get("volume", d.volume), host=u.get("host", d.host), port=u.getint("port", d.port),
                memory=u.get("memory", d.memory), cpus=u.get("cpus", d.cpus),
                start_timeout=u.getint("start_timeout", d.start_timeout), browser=u.get("browser", d.browser),
                config_from_repo=_on(u.get("config_from_repo", "on")),
                memories=_on(u.get("memories", "on")), homelab_tools=_on(u.get("homelab_tools", "on")))
            if cfg.webui.port == cfg.port:
                raise ConfigError(f"[webui] port and [service] port are both {cfg.port}; give them different ports")
        # Effort levels are optional in the file, so an older personal pacbot.conf keeps working.
        levels = dict(parser["effort"]) if parser.has_section("effort") else {}
        cfg.effort_default = levels.pop("default", "medium").strip().lower()
        cfg.effort = {k.strip().lower(): int(v) for k, v in levels.items()} or \
            {"off": 0, "low": 500, "medium": 2000, "high": -1}
        if cfg.effort_default not in cfg.effort:
            cfg.effort_default = next(iter(cfg.effort))
        if parser.has_section("permissions"):
            cfg.auto_still_asks = [ln.strip() for ln in parser["permissions"].get("auto_still_asks", "").splitlines()
                                   if ln.strip()]
        for section in parser.sections():
            if not section.startswith("model:"):
                continue
            m = parser[section]
            key = section.split(":", 1)[1]
            cfg.models[key] = Model(
                key=key, title=m["title"], note=m.get("note", ""), repo=m["repo"], revision=m["revision"],
                file=m["file"], sha256=m["sha256"].lower(), size=m.getint("size"),
                vram_need_mib=m.getint("vram_need_mib"), context=m.getint("context"),
                args=shlex.split(m.get("args", "")))
    except (KeyError, ValueError) as e:
        raise ConfigError(f"pacbot.conf is missing or has a bad value for {e}") from e
    if cfg.default_model not in cfg.models:
        raise ConfigError(f"default_model '{cfg.default_model}' has no [model:{cfg.default_model}] section")
    return cfg
