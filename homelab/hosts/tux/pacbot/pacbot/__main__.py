"""The `pacbot` command: start, stop and inspect the local model, ask it things, open the window."""
from __future__ import annotations

import argparse
import json
import sys

from . import APP_NAME, __version__, config, service
from .client import Chat, ChatError

STATE_WORDS = {"running": "RUNNING", "starting": "STARTING", "stopped": "STOPPED", "unavailable": "NOT SET UP"}


def cmd_status(cfg, args) -> int:
    st = service.status(cfg)
    if args.json:
        print(json.dumps(st, indent=2))
        return 0
    line = STATE_WORDS[st["state"]]
    if st["model_title"]:
        line += f"  {st['model_title']}  {st['url']}"
    print(line)
    for p in st["problems"]:
        print("  problem: " + p)
    src = config.APP_DIR / "SOURCE"
    if src.is_file():
        info = dict(ln.split("=", 1) for ln in src.read_text().splitlines() if "=" in ln)
        state = "not in git" if info.get("commit") == "none" else f"commit {info.get('commit')}"
        if info.get("uncommitted", "0") not in ("0", ""):
            state += f", {info['uncommitted']} uncommitted files at install"
        print(f"  Program: installed {info.get('installed', '?')} from {info.get('source', '?')} ({state})")
    else:
        print(f"  Program: running in place from {config.APP_DIR}")
    from . import web
    if web.running(cfg):
        print(f"  Open WebUI running at {web.url(cfg)}")
    g = st["gpu"]
    if g:
        print(f"  GPU memory: {g['used_mib']} of {g['total_mib']} MiB in use ({g['free_mib']} free)")
    for key, m in st["models"].items():
        mark = "*" if key == st["default_model"] else " "
        print(f"  {mark} {key:<8} {m['title']:<22} {m['size_gb']:>5} GB  weights {m['weights']}")
    return 0


def cmd_up(cfg, args) -> int:
    service.up(cfg, args.model)
    return 0


def cmd_down(cfg, args) -> int:
    from . import web
    if web.down(cfg):
        print("Stopped Open WebUI.")
    service.down(cfg)
    return 0


def cmd_web(cfg, args) -> int:
    from . import web
    return web.session(cfg, args.model, open_browser=not args.no_browser)


def cmd_logs(cfg, args) -> int:
    print(service.logs(cfg, tail=args.lines))
    return 0


def cmd_pull(cfg, args) -> int:
    for key in ([args.model] if args.model else list(cfg.models)):
        service.pull(cfg, key)
    return 0


def cmd_verify(cfg, args) -> int:
    ok = all([service.verify(cfg, key) for key in ([args.model] if args.model else list(cfg.models))])
    return 0 if ok else 1


def cmd_destroy(cfg, args) -> int:
    from . import web
    web.destroy(cfg, data=args.webui_data)
    service.destroy(cfg, weights=args.weights)
    return 0


def cmd_rebuild(cfg, args) -> int:
    service.destroy(cfg, weights=False)
    for key in cfg.models:
        service.pull(cfg, key)
        service.verify(cfg, key)
    print("Rebuilt. Run 'pacbot up' to fetch the image again and start the model.")
    return 0


def cmd_ask(cfg, args) -> int:
    if service.health(cfg) != "ok":
        raise service.ServiceError("The model is not running. Start it with: pacbot up")
    question = " ".join(args.question) if args.question else sys.stdin.read()
    if not question.strip():
        raise service.ServiceError("Give a question, or pipe text in: pacbot ask 'explain this' < file.txt")
    if args.effort and args.effort not in cfg.effort:
        raise service.ServiceError(f"no effort level called '{args.effort}'. Known levels: {', '.join(cfg.effort)}")
    reply = Chat(cfg.base_url).stream(
        [{"role": "user", "content": question}],
        on_text=lambda t: (sys.stdout.write(t), sys.stdout.flush()),
        extra=cfg.effort_params(args.effort))
    print()
    if args.stats and reply.timings:
        t = reply.timings
        print(f"[{t.get('predicted_n', 0)} tokens at {t.get('predicted_per_second', 0):.1f} per second; "
              f"prompt read at {t.get('prompt_per_second', 0):.0f} per second]", file=sys.stderr)
    return 0


def cmd_bench(cfg, args) -> int:
    if service.health(cfg) != "ok":
        raise service.ServiceError("The model is not running. Start it with: pacbot up")
    prompt = ("Write a PowerShell function that returns the ten largest files under a path, "
              "with comment-based help, then explain it in three sentences.")
    reply = Chat(cfg.base_url).stream([{"role": "user", "content": prompt}], max_tokens=args.tokens, temperature=0)
    t, g = reply.timings, service.gpu()
    print(f"model            {service.status(cfg)['model_title']}")
    print(f"generated        {t.get('predicted_n', 0)} tokens at {t.get('predicted_per_second', 0):.1f} per second")
    print(f"prompt read      {t.get('prompt_n', 0)} tokens at {t.get('prompt_per_second', 0):.0f} per second")
    if g:
        print(f"GPU memory       {g['used_mib']} of {g['total_mib']} MiB in use, {g['free_mib']} free")
    return 0


def cmd_workspace(cfg, args) -> int:
    from . import workspace
    if service.problems():
        raise service.ServiceError("\n".join(service.problems()))
    if args.rebuild or not workspace.image_exists(cfg):
        workspace.build_image(cfg)
    else:
        print(f"The command sandbox image is already built ({cfg.workspace.image}). Use --rebuild to build it again.")
    return 0


def cmd_homelab(cfg, args) -> int:
    from . import homelab
    if args.action == "sync":
        homelab.sync(cfg)
        try:
            print(f"Homelab database: {len(homelab.Db(cfg).tools(refresh=True))} tools available")
        except homelab.HomelabError as e:
            print(f"Homelab database: {e}")
    i = homelab.info(cfg)
    context = f"copied {i['synced_at']} from {i['source']} ({i['files']} files)" if i["context"] \
        else "not copied yet. Run: pacbot homelab sync"
    print(f"context    {context}")
    print(f"database   token {'found' if i['token'] else 'NOT found (HL_DB_TOKEN)'}, "
          f"tool list {'cached' if i['db_tools'] else 'not fetched yet'}")
    print(f"ssh hosts  {' '.join(i['hosts'])}  (every command asks first)")
    return 0


def cmd_gui(cfg, args) -> int:
    from .ui.app import main as gui_main
    return gui_main()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pacbot", description=f"{APP_NAME}: a local model you start for a job and stop after.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", metavar="command")

    s = sub.add_parser("up", help="start the model (name one, or the default starts)")
    s.add_argument("model", nargs="?")
    s.set_defaults(fn=cmd_up)
    sub.add_parser("down", help="stop the model and free the GPU").set_defaults(fn=cmd_down)
    s = sub.add_parser("status", help="is it running, which model, GPU memory")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("ask", help="ask one question from the terminal")
    s.add_argument("question", nargs="*")
    s.add_argument("--stats", action="store_true", help="print the speed afterwards")
    s.add_argument("--effort", help="how long it may think: off, low, medium or high")
    s.set_defaults(fn=cmd_ask)
    sub.add_parser("gui", help="open the window").set_defaults(fn=cmd_gui)
    s = sub.add_parser("web", help="start the model and Open WebUI, open its window, stop both when it closes")
    s.add_argument("model", nargs="?")
    s.add_argument("--no-browser", action="store_true", help="open no window; Ctrl+C stops everything")
    s.set_defaults(fn=cmd_web)
    s = sub.add_parser("logs", help="the model server's last lines")
    s.add_argument("-n", "--lines", type=int, default=40)
    s.set_defaults(fn=cmd_logs)
    s = sub.add_parser("bench", help="measure speed and GPU memory of the running model")
    s.add_argument("--tokens", type=int, default=400)
    s.set_defaults(fn=cmd_bench)
    s = sub.add_parser("pull", help="download model weights (all, or one)")
    s.add_argument("model", nargs="?")
    s.set_defaults(fn=cmd_pull)
    s = sub.add_parser("verify", help="check downloaded weights against their checksums")
    s.add_argument("model", nargs="?")
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("homelab", help="what pacbot knows about the homelab; 'sync' copies the rules and runbooks again")
    s.add_argument("action", nargs="?", choices=["status", "sync"], default="status")
    s.set_defaults(fn=cmd_homelab)
    s = sub.add_parser("workspace", help="build the command sandbox image that folder mode uses")
    s.add_argument("--rebuild", action="store_true")
    s.set_defaults(fn=cmd_workspace)
    s = sub.add_parser("destroy", help="remove the containers and images; weights stay unless --weights")
    s.add_argument("--weights", action="store_true")
    s.add_argument("--webui-data", action="store_true", help="also delete Open WebUI's chats and settings")
    s.set_defaults(fn=cmd_destroy)
    sub.add_parser("rebuild", help="destroy, then download and verify everything again").set_defaults(fn=cmd_rebuild)

    args = p.parse_args(argv)
    if not args.command:
        p.print_help()
        return 0
    try:
        return args.fn(config.load(), args)
    except (service.ServiceError, config.ConfigError, ChatError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
