<div align="center">

<img src="docs/logo.svg" alt="serverclaim" width="420">

**See what every GPU / simulation server is running,<br>and let several AI agent sessions share them without stepping on each other.**

[![release](https://img.shields.io/github/v/release/chaereepark/serverclaim?color=61afef)](https://github.com/chaereepark/serverclaim/releases)
![python](https://img.shields.io/badge/python-3.10%2B-3776ab)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)
![platform](https://img.shields.io/badge/platform-linux-informational)
![servers](https://img.shields.io/badge/server%20side-ssh%20%2B%20bash%20only-success)

[Install](#install) · [Quick start](#quick-start) · [For AI agents](#for-ai-agent-sessions) · [Commands](docs/commands.md) · [Configuration](docs/configuration.md) · [FAQ](#faq)

<img src="docs/dashboard.gif" alt="Dashboard walk-through: moving between server cards, opening a running job's details, a failed job's error line, claiming a free host by hand, and switching the timeline range" width="100%">

</div>

## Why serverclaim

`nvitop` and `gpustat` show **how busy** a GPU is. They don't show **which experiment** is on it, **when it ends**, whether it **crashed an hour ago**, or **who gets the machine next**. That gap gets worse when the ones launching jobs are several Claude Code / Codex sessions: they all see the same idle box at once, poll in `sleep 60` loops, and ssh in to `tail` logs.

### Highlights

- 🏷️ **What is being tested, not what is running.** Each job carries a one-line summary (`SERVERCLAIM_NOTE`), e.g. `"nav regression, hospital world"`, with progress and ETA.
- ✅ **Judges the result.** When a job disappears it re-reads the log and records **OK / FAIL / ?** with the failing line. Silent jobs are flagged **STALL**.
- 🚦 **Agent sessions don't collide.** Session-owned claims, a FIFO wait queue, and a Claude Code hook that refuses a launch on another session's host.
- 🔔 **No polling.** `wait` / `watch` block until something happens, so an agent runs them in the background and is woken up. Desktop notifications for you, with a [face per result](#notifications).
- 🧠 **Knows ML work.** `TRAIN`, `EVAL`, `DATA`, `SIM`, `BUILD`; `GPU-FULL` when other people fill the GPUs.
- 🪶 **Nothing on the servers.** ssh + bash + `ps` (+ `nvidia-smi`). No daemon, no root, no open port; works for jobs inside Docker.

### Compared with other tools

| | nvitop / gpustat / all-smi | Slurm / Kubernetes | claude-squad / vibe-kanban | **serverclaim** |
|---|:-:|:-:|:-:|:-:|
| Live per-process GPU detail | ✅ | partial | – | coarse |
| *What* experiment + progress / ETA | – | job name | – | ✅ |
| Finished OK / FAIL, with the error line | – | exit code | – | ✅ |
| Stall detection | – | – | – | ✅ |
| Agent sessions share hosts safely | – | not agent-aware | manages sessions, not machines | ✅ |
| Setup on servers | install per host | cluster + root | – | **ssh only** |
| Enforces allocation | – | ✅ | – | ❌ advisory |

serverclaim is not a scheduler: nothing is enforced and people keep using the servers as before. It sits on top of whatever already launches your jobs.

## Install

```sh
uv tool install git+https://github.com/chaereepark/serverclaim      # or:
pipx install git+https://github.com/chaereepark/serverclaim
```

Python 3.10+ on Linux. The servers need only `ssh` (key auth), `bash`, `ps`, and `nvidia-smi` where there are GPUs.
For the desktop dock launcher add the `desktop` extra: `uv tool install "serverclaim[desktop] @ git+https://github.com/chaereepark/serverclaim"`.

## Quick start

```sh
serverclaim init --from-ssh-config   # hosts from ~/.ssh/config
# then give hosts a sim_rank / train_rank in ~/.config/serverclaim/servers.json,
# or pick / wait will never offer them (lower rank = preferred)
serverclaim collector install        # probe every minute (systemd timer or crontab)
serverclaim doctor                   # checks ssh, collector, cache; says what to fix

serverclaim                          # dashboard
serverclaim --brief                  # one line per server
```

## Using the dashboard

<img src="docs/dashboard.svg" alt="serverclaim dashboard: one card per server with status, job summary, progress and ETA, claim, a pixel mascot coloured by state, CPU/MEM/GPU/disk and a 4 h timeline" width="100%">

The mascot on each card shows the state at a glance: blue busy or claimed, green free, amber stalled, red failed, gray down.

`Enter` details · `c` claim / release · `t` timeline 1h/4h/12h · `e` events · `r` refresh · `q` quit

## Notifications

<img src="docs/notify-icons.svg" alt="Notification icons: green smiling mascot for job OK, red X-eyed for job FAIL, amber sleepy for stalled, gray with lowered flag for claim released" width="520">

When a job ends, stalls or a claim goes unused, a desktop notification pops up titled `<host> · <result>`, with the failing log line for a FAIL. The icon's colour and face tell the result at a glance. Turn it off with `notify.desktop: false`, or send the same events anywhere with a `notify.cmd` hook ([Configuration](docs/configuration.md)).

## From the command line

<img src="docs/demo.svg" alt="Animated terminal: brief overview, status and a refused claim, waiting in the queue until a host frees up, then watch reporting a FAIL and log showing the error" width="100%">

```text
$ serverclaim --brief --short
idle: gpu-2, sim-2 | busy: workstation(TRAIN), gpu-1(TRAIN), sim-1(SIM) | claimed: sim-3 | waiting: 1 train
gpu-1   TRAIN  9h00m  "detector fine-tune, 8xGPU"  [31/50 (62%) ETA ~5h30m, STALL: no output for 41m]
gpu-2   IDLE   3h00m  last job "tokenizer sweep v3" FAIL 40m ago (CUDA out of memory)
sim-1   SIM    5h00m  "nav regression, hospital world"  [batch 7/12 ETA ~3h35m]
sim-3   IDLE     10m  CLAIMED by claude-3b8f2d10: "mapping smoke test" (released in 25m if nothing starts)
```

## Everyday commands

| Command | What it does |
|---|---|
| `serverclaim status <host>` | `IDLE` / `MINE` (0), `BUSY <TRAIN\|EVAL\|DATA\|SIM\|GPU-FULL…>` (1), `RESERVED <CLAIMED\|QUEUED>` (2) |
| `serverclaim pick sim\|train --claim "<note>"` | Claim the best free host |
| `serverclaim wait sim\|train --claim "<note>"` | Queue until one frees up, then claim it |
| `serverclaim watch <host>` | Block until the job ends; exit code = outcome |
| `serverclaim log <host>` | Tail the job's log (via `docker exec` if needed) |
| `serverclaim release <host>` | Drop your claim |

Exit codes: `0` = usable by you, `1` = busy, `2` = reserved by another session. All commands and codes → [docs/commands.md](docs/commands.md).

## For AI agent sessions

Paste into `CLAUDE.md`:

```markdown
Servers: `serverclaim pick sim|train --claim "<what it tests>"` (or `wait` to queue; never --force),
launch with `SERVERCLAIM_NOTE="<what it tests>"`, then `serverclaim watch <host>` in the background.
```

Or go further with the MCP server (`claude mcp add --scope user serverclaim -- serverclaim mcp`) or the plugin, which adds the `PreToolUse` hook → [docs/agents.md](docs/agents.md).

## How it works

<img src="docs/architecture.svg" alt="Hosts are probed by the collector over ssh every minute; results go to a cache of JSON files; the dashboard, CLI and agent sessions read the cache" width="100%">

- **One writer.** Only the collector probes hosts (in parallel, over SSH) and writes `~/.cache/serverclaim/`. Everyone else reads the cache, so ten sessions asking at once cost nothing.
- **Rules, not agents.** Process patterns in `rules.json` classify TRAIN / EVAL / DATA / SIM / BUILD; stdout is read through `/proc/<pid>/fd/1`.
- **Debounced.** `DOWN` and `IDLE` need two probes in a row, so the gap between batch runs does not end a job.

## Limitations

- **Advisory only**: a session that ignores claims can still launch on a claimed host.
- OK / FAIL comes from log text; a job that dies silently is `?`.
- Personal mode keeps claims in local files, so all sessions must run on one machine. Team mode is lightly tested.

Full list → [docs/development.md](docs/development.md#limitations-in-detail).

## FAQ

**Do I need root, or to install anything on the servers?**
No. The collector runs one bash script per host over your own ssh login. Nothing is installed there and nothing listens on a port.

**Is it a scheduler like Slurm?**
No. It never blocks a command; claims are advisory. It sits on top of however you already launch jobs, so people who don't use it are not affected.

**Does it work without Claude Code?**
Yes. The dashboard and CLI work on their own. Claude Code, Codex or any agent that can run shell commands gets the extra: claims, the wait queue and exit codes made for scripts; Claude Code also gets the MCP server and the hook.

**My job shows as `JOB` (or not at all).**
Add a pattern for it in `~/.config/serverclaim/rules.json` (see [Configuration](docs/configuration.md)), or start it with `SERVERCLAIM_NOTE="<what it is>"`: a noted process tree is picked up while it uses CPU.

**Jobs in Docker?**
Yes. Logs are read through `/proc/<pid>/fd/1` or `docker exec`, and root-owned simulators in containers can count as yours (`sim_count_root`).

**macOS or Windows?**
The servers must be Linux. The machine running serverclaim is tested on Linux only.

## Docs

| | |
|---|---|
| [Commands](docs/commands.md) | Every command, exit codes, output formats |
| [Configuration](docs/configuration.md) | `servers.json`, `rules.json`, notifications, team mode, detection rules |
| [Agents](docs/agents.md) | CLI / MCP / plugin setup, claims, the hook |
| [Development](docs/development.md) | Tests, style, regenerating images, detailed limitations |
| [Security](SECURITY.md) | What runs where, trust boundaries, how to report a vulnerability |
| [Changelog](CHANGELOG.md) | Changes per release |
| [Contributing](CONTRIBUTING.md) | Development setup, tests, style, pull requests |

## Credits & License

Dashboard layout inspired by [all-smi](https://github.com/cccvu/all-smi) and [nvitop-cluster](https://github.com/Micuks/nvitop-cluster). Built with [Textual](https://github.com/Textualize/textual) and [Rich](https://github.com/Textualize/rich).

[MIT](LICENSE) © chaereepark

<div align="center">

If serverclaim saves you a `ssh … nvidia-smi` or two, a ⭐ helps other people find it.

</div>
