# pacbot

A local AI assistant for the homelab, on the workstation's CachyOS side (`tux`). You start it for a job and
stop it after. When it is stopped, nothing is running and the GPU memory is free. Nothing starts at boot.

- **The model** runs in a rootless Podman container (llama.cpp `llama-server`, CUDA build) and answers on
  `http://127.0.0.1:8080` only. Nothing on the LAN can reach it.
- **The window** ("pacbot" in the app menu, or `pacbot gui`) has one status light, one Start/Stop button,
  your saved chats, and the chat itself with its options underneath.
- **Folder mode**: with a folder picked, the model can read, search and edit files in that folder and
  nowhere else. Commands it runs happen in a second, throwaway container that sees only that folder.
- **Homelab mode**: the model starts every chat knowing the homelab's hosts and standing rules, can query
  homelab-db, can read the runbooks and skills, and can ask to run SSH commands on the hosts.
- **The browser window** ("pacbot web" in the app menu, or `pacbot web`) is Open WebUI on the same model.
  Opening it starts the model and Open WebUI; closing it stops both and frees the GPU and RAM.
- **The terminal command** `pacbot` does the same start, stop and status without the window.

Hardware it was sized for: Ryzen 7 5800X, 31 GB RAM, RTX 4070 Ti with 12 GB VRAM.

## Where pacbot lives

| What | Where | Rule |
| --- | --- | --- |
| Source, the only place to edit | `homelab/hosts/tux/pacbot/` in the ptm4 working copy | In git. Change it here, then run `sh install.sh` |
| The program that runs | `~/.local/share/pacbot/app` | A copy made by `install.sh`. Never edit it; the next install replaces it |
| Settings | `pacbot.conf` in the source | Machine-only overrides go in `~/.config/pacbot/pacbot.conf` |
| Everything it keeps | `~/.local/share/pacbot` and the Podman volume `pacbot-webui-data` | See "What persists and what does not" |

`pacbot status` prints which source folder and commit the running program was installed from, and how
many files were uncommitted at that moment. `install.sh` says so when it is run from a folder outside git.

## Install

Once, as root, for the two packages the program cannot do without:

```bash
sudo pacman -S --needed podman nvidia-container-toolkit
```

Then, as yourself, from this folder:

```bash
sh install.sh
```

"This folder" is `homelab/hosts/tux/pacbot` in the ptm4 working copy. That copies the program to `~/.local/share/pacbot/app`, adds the `pacbot` command to `~/.local/bin` and a
menu entry, and copies the homelab's rules and runbooks if their source is reachable. Run it again after
any change in this folder to update the installed copy.

Download the model weights (about 29 GB, once):

```bash
pacbot pull
```

## Use

| Command | What it does |
| --- | --- |
| `pacbot gui` | Opens the window |
| `pacbot web` / `pacbot web gemma` | Starts the model and Open WebUI, opens a browser window on it, and stops both when that window closes |
| `pacbot up` / `pacbot up gemma` | Starts the default model, or the named one. Refuses when too little GPU memory is free |
| `pacbot down` | Stops it. The GPU memory is free again within a second or two |
| `pacbot status` | Running or not, which model, GPU memory, which weights are downloaded |
| `pacbot ask "question"` | One question from the terminal. Text can be piped in: `pacbot ask "explain this" < script.ps1` |
| `pacbot bench` | Measures tokens per second and GPU memory of the running model |
| `pacbot logs` | The model server's last lines |
| `pacbot homelab` / `pacbot homelab sync` | What pacbot knows about the homelab / copy the rules, skills and runbooks again |
| `pacbot pull [model]` / `pacbot verify [model]` | Download weights / check them against the pinned checksums |
| `pacbot workspace [--rebuild]` | Builds the command sandbox image that folder mode uses |
| `pacbot destroy [--weights] [--webui-data]` | Removes the containers, the images and the GPU description. Weights stay unless `--weights`, Open WebUI's chats unless `--webui-data` |
| `pacbot rebuild` | `destroy`, then download and verify the weights again. `pacbot up` fetches the image again |

The model and a game do not fit in 12 GB of VRAM together. Run `pacbot down` before starting a game. If a
game is already running, `pacbot up` says so instead of starting.

Other tools can use the model while it runs: `http://127.0.0.1:8080/v1` is an OpenAI-compatible
endpoint, and `http://127.0.0.1:8080` in a browser is llama.cpp's own chat page.

### Open WebUI (`pacbot web`)

`pacbot web` is the second front end. It opens [Open WebUI](https://docs.openwebui.com) on the same model,
with no login, and ties everything to that one window:

1. It starts the model exactly as `pacbot up` does, with the same GPU memory check, so it refuses while
   a game holds the VRAM.
2. It starts Open WebUI in a second rootless Podman container (`pacbot-webui`) on `http://127.0.0.1:3080`,
   pointed at the model's `/v1` endpoint. Nothing on the LAN can reach it.
3. It opens a browser window on it, in a browser profile of its own under `~/.local/share/pacbot/browser`
   (an app window for Chromium-family browsers). Your usual browser profile is not touched.
4. When that window closes, or after `idle_stop_minutes` without a request, or on logout or Ctrl+C, it
   closes the window, stops and removes both containers, and prints how much GPU memory is free.
   `pacbot down`, or "Stop it and quit" in the GTK window, also ends it.

Only one `pacbot web` runs at a time; starting it again opens the running one. Open WebUI's chats and
settings live in the Podman volume `pacbot-webui-data`, not in `~/.local/share/pacbot/chats`. With
`config_from_repo = on` (the default), the settings pacbot gives Open WebUI win at every start.

What Open WebUI does not have that the GTK window does: folder mode and its sandbox, the homelab's
standing context and SSH, System access, the approval modes and Undo, and the Effort picker. Use
`pacbot gui` for those.

#### Memory across chats

With `memories = on` (the default), the model can save facts about you and your work and look them up in
later chats. It decides by itself when to save one, and you can tell it to ("remember that ...").

- Memories are stored in the volume `pacbot-webui-data`, beside the chats. Closing the window, `pacbot
  down`, a reboot and `pacbot destroy` all leave them alone. Only `pacbot destroy --webui-data` removes them.
- See, edit and delete them in Open WebUI under Settings > Personalization > Memory.
- They belong to Open WebUI. The GTK window's chats do not read or write them.
- How it works: at each start pacbot switches on the user's Memory setting and sets the running model to
  native tool calling, which is what gives the model Open WebUI's `add_memory`, `search_memories` and
  `replace_memory_content` tools. Looking up a memory uses the bundled embedding model on the CPU.

#### Homelab tools

With `homelab_tools = on` (the default), chats get the homelab database's tools, ticked by default for the
running model: status, hosts, changes, metrics, incidents, dataplane, schema, runbook search and read-only
SQL. They show up as `homelab_hl_status` and so on. Untick "Homelab database" under the chat box's tools
menu to leave them out of one chat.

- **Read-only, and only that.** Open WebUI runs a tool the moment the model asks for it. There is no step
  where you approve it, so nothing that can change a host is offered here. SSH stays in the GTK window.
- **Same database, same token** as Homelab mode: `[homelab] db_url` and `HL_DB_TOKEN`, found the same way.
  The token is handed to the container through pacbot's environment, never on a command line. It exists
  in the container while it runs and is not written to the volume.
- **If the token is missing or opti does not answer** when `pacbot web` starts, the tools are left out of
  that session and the start says so. Chats still work.
- Every call is in homelab-db's own audit log on opti, like the calls Claude Code makes.

Its cost while running: a few hundred MB of RAM idle and no GPU memory (its embedding model runs on the
CPU, and only when a document is uploaded). On disk: the image (about 1.8 GB to download, more unpacked;
`podman image ls` shows it) plus the volume. Stopped, it costs nothing but that disk.

### The window

The header shows the state (RUNNING, STARTING, STOPPED, NOT SET UP), the model picker and the one
Start/Stop button. Saved chats are on the left. Under the input sits a row of options that shape a chat:

| Option | What it does |
| --- | --- |
| Folder | Pick the folder the model may work in. The small x next to it leaves the folder. Either starts a new chat |
| Mode | How much the model may do before you see it: Ask before changes, Approve after edit, or Auto |
| Plan first | The model looks around without changing anything, shows a plan, and acts after "Go ahead" |
| Homelab | Gives the model the homelab's context, database and SSH. It can be switched in the middle of a chat |
| System | Lets the model reach the rest of this computer. It can be switched in the middle of a chat |
| Effort | How long the model may think before it answers |

Things the window does by itself:

- **Send starts the model.** If the model is stopped, sending a message starts it and sends the message
  when it is ready. If the start fails, the message goes back into the box.
- **It stops an idle model.** After `idle_stop_minutes` (30) without a question the model is stopped and
  the GPU is free. Set it to 0 in `pacbot.conf` to switch that off. It only happens while the window is open.
- **It tells you when it needs you.** When the window is not in front, a desktop notification appears when
  an answer is done and when a change, command or SSH call is waiting for your OK.
- **It keeps your chats.** Every chat is saved after each step in `~/.local/share/pacbot/chats`. Click one
  on the left to read it again or continue it, with the folder and options it had. The x deletes it.
- **A chat keeps working when you look at another one.** Opening another chat, or starting a new one, does
  not stop the one that is thinking or running a command. Its line in the list says "working", "needs your
  OK" when a change or command is waiting for you, and "new answer" when it has finished. Open it again and
  everything that happened meanwhile is there, including an answer that is still being written. Only Stop,
  Esc, stopping the model, deleting the chat or closing pacbot ends a chat's work.
- **Chats take turns at the model.** The model answers one chat at a time. A second chat that asks while
  another is being answered waits its turn; its "Working for N s" counter runs while it waits.
- **Each chat has its own command sandbox**, named `pacbot-work-<chat id>`. An idle chat's sandbox is removed
  when you leave the chat and comes back, empty, the next time that chat runs a command.

Keys: Enter sends, Shift+Enter makes a new line, Esc stops the model mid-answer, Ctrl+N starts a new chat,
Ctrl+B shows or hides the chat list, Ctrl+L puts the cursor in the input.

### Modes

The picker under the input has three settings. They follow the names in the Claude apps.

| Mode | File changes | Commands (sandbox, your system, SSH) |
| --- | --- | --- |
| Ask before changes | Each one shows its diff and waits for your OK | Each one shows the command and waits for your OK |
| Approve after edit | Made at once. After each step a line names the files, with Review and "Undo these" | Each one waits for your OK |
| Auto | Made at once, listed the same way | Run at once, with the exception below |

In Auto, a command on your real system or over SSH still stops and asks when it matches one of the patterns
under `[permissions] auto_still_asks` in `pacbot.conf`: `rm -r`, disk tools, reboot and shutdown,
`systemctl stop`, `zfs destroy`, `docker rm`, `git push` and `git commit`, recursive `chmod` and `chown`,
package removal, firewall commands and a few more. Read-only commands such as `df -h`, `docker ps`,
`journalctl` and `zpool list` run without asking. Remove a line to stop being asked about that kind, or
empty the list for no questions at all. The patterns are a seatbelt against obvious mistakes, not a
guarantee: a destructive command written in an unusual way gets through.

Auto does not change what the model can reach. Without the System option it still cannot touch anything
outside the picked folder, and without Homelab it has no SSH.

### Changes and undo

When the model edits or creates files, a line above the chat says how many files this chat changed.
**Review** shows each file's diff, with **Undo** per file and **Undo all**. Undo puts a file back as it was
before this chat first touched it, and refuses if the file has been changed again since, so nothing newer
is lost. `/undo` does the same as Undo all. Files changed by a command the model ran are not tracked; for
those, use git.

### Plan first

With "Plan first" on, or with `/plan <what you want>`, the model gets only the tools that cannot change
anything (list, read, search, the homelab database and documents). It answers with a numbered plan and a
**Go ahead** button. Type something instead of pressing it to adjust the plan.

### Compact

A chat fills the model's memory (its context). The line under the input shows how full it is, and a
**Compact** button appears from 50%. Compacting has the model summarise the chat so far and continue from
the summary. `/compact` does the same. At 75% it happens by itself before your next message. The
transcript on screen stays; only what the model remembers is shortened.

### Instructions files

At the start of a chat pacbot adds these to the model's instructions, if they exist:

- `~/.config/pacbot/instructions.md`: your own standing instructions, for every chat.
- `PACBOT.md`, `AGENTS.md` and `CLAUDE.md` in the picked folder, the same files other coding tools read.

A note in the chat says which were read. Each is cut at 8000 characters.

### Slash commands

Type `/help` for the list. Built in: `/new`, `/plan`, `/compact`, `/undo`, and the prompts `/review`,
`/explain`, `/test`, `/commit` (writes the one-line git command for you to run, and does not run it) and
`/health` (homelab status). Add your own as `~/.config/pacbot/commands/NAME.md`, or for one folder as
`.pacbot/commands/NAME.md` inside it. The file's text is the prompt, and `$ARGS` in it is replaced by
whatever you type after the command.

### Effort

The picker under the input sets how long the model may think before it answers. It applies from your next
message, so you can change it in the middle of a chat, and the model does not restart.

| Level | Thinking allowed | Measured on Qwen3.6, one counting question | Use it for |
| --- | --- | --- | --- |
| off | none | 2 seconds, wrong answer | Lookups, rewording, simple edits, anything where speed matters more |
| low | 500 tokens | 11 seconds, right answer | Everyday scripting questions |
| medium (default) | 2000 tokens | 23 seconds, right answer | Multi-step work and folder mode |
| high | no limit | 25 to 47 seconds, right answer | Hard problems you are willing to wait for |

The levels and their budgets are the `[effort]` section of `pacbot.conf`. From the terminal:
`pacbot ask --effort low "question"`. How it works underneath: "off" sends `enable_thinking: false` to the
model's chat template, a budget sends `thinking_budget_tokens`, and "high" sends neither. Both were
checked against llama.cpp build b12464 with Qwen3.6; other models may ignore one or both.

### Folder mode

Pick a folder in the window. The model then has six tools: list files, read a file, search, edit a file,
write a file, run a command.

- File tools work on the picked folder only. A path that leads outside it is refused.
- Commands never run on the host. They run in the chat's `pacbot-work-...` container, which has the folder mounted
  at `/work` and nothing else of the host. It has bash, PowerShell 7 (`pwsh`, with PSScriptAnalyzer and
  Pester), python3, git, ripgrep, jq and shellcheck. It is deleted when the chat or the window closes, so
  anything a command installs in it is gone afterwards.
- In "Ask before changes" mode every file change and every command waits for your OK and shows the diff or
  the command first. The other two modes are described under "Modes".
- The folder itself is real. Edits the model makes there stay. Work in a git repository so you can
  review them with `git diff` and undo them.

### Homelab mode

The Homelab option under the input (on by default) gives the model these things.

| What | Where it comes from | Needs your OK |
| --- | --- | --- |
| Standing context: the host table, SSH rules, the "never do these" list | `rules/01-homelab-context.md` and `skills/homelab-ssh/SKILL.md`, placed in the model's instructions | No |
| Documents: every rule, runbook and skill, read on demand | A local copy of `homelab/agentic/{rules,skills,runbooks}` from ptm4, in `~/.local/share/pacbot/homelab` | No |
| The homelab database: status, hosts, changes, metrics, incidents, doc search, read-only SQL | homelab-db on opti (`:9100`), the same MCP tools Claude Code gets | No, it is read-only by design |
| SSH: one command on `opti`, `rpi`, `noblenumbat` or `android` | The `ssh` client on this machine, with the aliases in `~/.ssh/config` | Depends on the mode |

- **SSH follows the mode.** In "Ask before changes" and "Approve after edit" every SSH command shows the host
  and the exact command and waits for your OK. In Auto it runs at once unless it matches the
  `auto_still_asks` patterns. The Linux hosts have passwordless sudo, so think before leaving Auto on with
  Homelab.
- **The token is not copied.** pacbot reads `HL_DB_TOKEN` from the environment, from
  `~/.config/pacbot/homelab.env`, or from the `export HL_DB_TOKEN=` line in your shell profile. It is never
  written to a file by pacbot and never shown.
- **The copy refreshes by itself** when the window opens and a source is reachable: first the ptm4 working
  copy on the Storage disk, then opti's deployed copy on the share. `pacbot homelab` shows its age. When no
  source is reachable the last copy stays in use.
- **If opti is down** the database tools are left out of that chat and the model says so. The documents
  and SSH to the other hosts still work.
- New skills and runbooks added under `homelab/agentic/` show up after the next sync. Nothing in pacbot
  needs changing for them.

### System access

The System option under the input (off by default) lets the model reach the rest of this computer and not
only the picked folder. It works with or without a folder.

| With System on, the model can | Needs your OK |
| --- | --- |
| List, read and search files anywhere you can read them, by absolute path or `~` | No |
| Change or create a file outside the picked folder | Depends on the mode |
| Run a command on the real system as you, with `host_command` | Depends on the mode |
| Run a command as root | Not possible. `sudo` fails at once, and the model is told to hand you the line instead |

- **They follow the mode.** In "Ask before changes" both wait for your OK. In "Approve after edit" outside
  edits go through and are listed for review, and host commands wait. In Auto both run at once, except host
  commands that match the `auto_still_asks` patterns.
- **Some places stay closed**: `~/.ssh` (except `config`, `known_hosts` and `*.pub`), `~/.gnupg`, the
  Bitwarden data, browser profiles, keyrings, `/etc/shadow`, and any file named like a private key
  (`id_ed25519`, `*.pem`, `*.key`, `*.kdbx`). The list is at the top of `pacbot/agent.py`.
- **Secrets are blanked.** When the model reads or searches a file outside the folder, or sees the output
  of a host command, the value of anything named like a token, password, secret or API key is replaced
  with `[hidden by pacbot]`. This is a filter on names, not a guarantee: a secret under an unusual name
  gets through.
- **These are guard rails, not a wall.** A host command you approve can read or change anything your user
  can. Read the command before you allow it.
- The sandbox stays the place to test code. With a folder picked, the model is told to use `run_command`
  for that and to keep `host_command` for things about the machine itself.

## What persists and what does not

| Thing | Where | Kept when stopped |
| --- | --- | --- |
| Model weights | `~/.local/share/pacbot/models` | Yes. `pacbot destroy --weights` removes them |
| llama.cpp image, sandbox image | Podman's store for your user | Yes. `pacbot destroy` removes them |
| GPU description for Podman (CDI spec) | `~/.local/share/pacbot/cdi` | Yes. Rebuilt automatically after a driver update |
| Copy of the homelab's rules, skills and runbooks | `~/.local/share/pacbot/homelab` | Yes. Replaced at each sync |
| Saved chats | `~/.local/share/pacbot/chats` | Yes. Delete one with its x in the window |
| Open WebUI chats, memories and settings | Podman volume `pacbot-webui-data` | Yes. `pacbot destroy --webui-data` removes them |
| Open WebUI's session key, its browser profile | `~/.local/share/pacbot/webui-secret`, `~/.local/share/pacbot/browser` | Yes |
| Window choices (folder, model, options) | `~/.config/pacbot/window.json` | Yes |
| The containers and everything written inside them | nowhere | No |

Nothing is enabled in systemd and no container has a restart policy. After a reboot everything is off.

## Configuration

Every tunable is in `pacbot.conf`: image digest, port, CPU and memory caps, the homelab sources and hosts,
and one section per model (source, checksum, context size, llama.cpp flags). To change a value on this
machine only, put just that key in `~/.config/pacbot/pacbot.conf`.

### Host caps

- CPU: the model container is pinned to cores 2-7 (`cpuset`), with 6 llama.cpp threads. Cores 0 and 1
  stay free for the desktop.
- RAM: 18 GB hard limit (`memory`). If the model exceeds it, the container is killed, not the desktop.
- VRAM: NVIDIA has no hard limit on a consumer card. Each model declares what it needs
  (`vram_need_mib`), and `pacbot up` refuses to start unless that plus `vram_reserve_mib` is free.

### Tuning the main model

Qwen3.6-35B-A3B is a mixture-of-experts model: 35 billion parameters, about 3 billion used per token.
`-ngl 99` puts every layer on the GPU, then `--n-cpu-moe N` moves the expert weights of the first N of
its 40 layers back to system RAM. A lower N is faster and uses more VRAM. To retune: change N in
`[model:qwen] args`, run `pacbot up`, then `pacbot bench`, and keep at least 1 GB of VRAM free with your
usual desktop apps open. Record what you measured under "Measured" below and set `vram_need_mib` to match.

### Updating llama.cpp

`image_digest` pins the exact image. To move to a newer build, look up the current digest of the
`server-cuda` tag, change `image_digest`, and run `pacbot up`. The old image is removed by `pacbot destroy`.

### Adding a model

Add a `[model:name]` section with the Hugging Face repo, the commit (`revision`), the file name, its
sha256 and size, then `pacbot pull name`. The checksum and size are on the file's page on Hugging Face.

## Measured

| Date | Model | Flags | Generation | GPU memory in use | Notes |
| --- | --- | --- | --- | --- | --- |
| 2026-11-20 | qwen (Qwen3.6-35B-A3B UD-Q4_K_M) | `-ngl 99 --n-cpu-moe 28 -fa on`, context 32768 | 42 to 49 tokens per second | 10.4 of 12.0 GB, 1.9 GB free | Desktop, Steam, Discord and a browser open. Kernel 7.3.4, driver 620.70.06 |
| 2026-12-05 | qwen4 (Qwen4-35B-A3B Heretic IQ4_XS), llama.cpp b13004 | `-ngl 99 --n-cpu-moe 30 -fa on`, context 32768 | about 21 tokens per second (provisional) | 11.2 of 12.0 GB, 1.1 GB free | Not a clean run: a game was starting during it. About 6 GB of RAM in the container. `--n-cpu-moe 30` and `vram_need_mib = 9600` are untuned starting values: re-bench with nothing else on the GPU |
| 2026-11-20 | turbo-fable (Qwen3.8-27B fine-tune, Q4_K_M, dense) | `-ngl 31 -fa on -ctk q8_0 -ctv q8_0`, context 16384 | 4.7 tokens per second | 10.9 of 12.0 GB, 1.4 GB free | 31 of 65 layers on the GPU, 9.3 GB of RAM. `-ngl 28` gave 4.2 |

Gemma has not been measured yet. Add a row after any retune: `pacbot bench` prints the numbers.

## Troubleshooting

- **NOT SET UP in the window**: Podman or the NVIDIA toolkit is missing. The red line shows the command.
- **"Not enough free GPU memory"**: something else holds VRAM, usually a game or a browser with many
  tabs. `nvidia-smi` lists what. Close it, or start the lighter model with `pacbot up gemma`.
- **The model server stopped while loading**: `pacbot up` prints its last lines. An out-of-memory message
  there means `--n-cpu-moe` is too low for the VRAM that was free; raise it.
- **After an NVIDIA driver update the GPU is not found in the container**: `pacbot up` rebuilds the GPU
  description when the driver version changes. To force it, delete `~/.local/share/pacbot/cdi`.
- **Folder mode cannot run commands**: build the sandbox image by hand to see the error:
  `pacbot workspace --rebuild`.
- **Homelab database tools are missing in a chat**: run `pacbot homelab`. "token NOT found" means
  `HL_DB_TOKEN` is not in any of the three places listed above. If the token is found, opti or
  `homelab-db.service` is down (runbook 09).
- **An SSH command fails with "Permission denied" or a host key question**: the alias is not usable
  non-interactively. Check it in a terminal with `ssh <alias> true` (runbook 01).

## Remove

```bash
pacbot destroy --weights
```

```bash
sh install.sh --remove
```

The two packages can go too if nothing else uses them: `sudo pacman -Rns podman nvidia-container-toolkit`.

## Artwork

`data/pacbot.svg` is the pacbot mascot: a round steel robot head with two yellow chomping eyes and a red
antenna lamp. It was drawn for this project. `data/logo.png` and `data/logo-small.png` are renders of it for
the window; after changing the SVG, rebuild them with
`rsvg-convert -w 256 -h 256 data/pacbot.svg -o data/logo.png` and
`rsvg-convert -w 192 -h 192 data/pacbot.svg -o data/logo-small.png`.

## Layout

| Path | Purpose |
| --- | --- |
| `pacbot.conf` | All settings |
| `install.sh` | Installs or removes the program for the current user |
| `pacbot/service.py` | Start, stop, status, weights download, destroy |
| `pacbot/web.py` | `pacbot web`: the Open WebUI container, its memory and homelab tools, its browser window, and the teardown when it closes |
| `pacbot/client.py` | Streaming client for the model's API |
| `pacbot/agent.py` | The chat session: tools, approvals, plan mode, compact, change tracking and undo |
| `pacbot/chats.py` | Saving and reopening chats |
| `pacbot/prompts.py` | Slash commands |
| `pacbot/homelab.py` | Homelab context copy, homelab-db client, SSH tool |
| `pacbot/workspace.py` | The command sandbox container |
| `pacbot/ui/` | The window (GTK 4, libadwaita) |
| `workspace/Containerfile` | What is inside the command sandbox |
| `data/` | The icon (`pacbot.svg`) and its PNG renders |
| `dev/gui_check.py` | Draws the window off-screen with made-up events, for checking changes |
| `dev/real_check.py` | Two real chats against the running model, clicking away from one while it works |
