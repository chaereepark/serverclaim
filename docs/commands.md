# Commands

[← README](../README.md)

| Command | What it does |
|---|---|
| `serverclaim` | Dashboard. `Enter` details, `c` claim/release, `t` timeline range, `e` events, `r` refresh, `q` quit |
| `serverclaim --brief [--short] [--no-header] [--wrap] [hosts]` | One line per server; in a terminal, cut at its width (`--wrap` to keep whole lines); piped output is never cut |
| `serverclaim --tsv` / `--json` | Fixed columns / full data |
| `serverclaim status <host>[,<host>]` | `WORD [REASON [detail]]`, tab-separated; see below |
| `serverclaim pick sim\|train [--claim NOTE]` | Best free host for the job; with `--claim`, reserve it (prints `server: <name>`) |
| `serverclaim wait sim\|train --claim NOTE` | Queue until a host frees up, then claim it |
| `serverclaim claim <host>[,<host>] NOTE` | Reserve hosts, all or nothing. `--grace MIN`, `--keep`, `--hours H` |
| `serverclaim note <host> NOTE` | Summary for a job that is already running |
| `serverclaim watch <host>` | Block until the job ends or stalls |
| `serverclaim log <host> [pid] [-n N]` | Tail the running (or last finished) job's log, through `docker exec` if needed |
| `serverclaim release <host>[,<host>]` | Drop your claim; tells you if it was already auto-released |
| `serverclaim claims` | Claims and the wait queue |
| `serverclaim code` | Versions of the configured repos/files on every host, `DIFF` where they disagree |
| `serverclaim stats [--hours H]` | Busy share per server |
| `serverclaim init [--mode personal\|team]` | Write `~/.config/serverclaim/servers.json` from the example |
| `serverclaim init --from-ssh-config [PATH] [--hosts a,b]` | Hosts from an ssh config: wildcards and git forges skipped, `Include` followed |
| `serverclaim mode [personal\|team]` | Show or switch the mode |
| `serverclaim collector install\|uninstall\|status` | Probe every minute with a systemd user timer (`--cron` for crontab); install removes an old crontab line |
| `serverclaim doctor [--json]` | Checks config, collector, cache age, desktop notifications and ssh / `pgrep` / GPUs on every host; exit 1 if anything failed |
| `serverclaim mcp` | MCP server on stdio |
| `serverclaim hook [deny\|ask\|warn]` | Claude Code `PreToolUse` hook for the Bash tool |

## `serverclaim status`

| Word | Exit | Reason (2nd column) |
|---|---|---|
| `IDLE` | 0 | free, GPUs free |
| `MINE` | 0 | claimed by you; the job kind if one of yours is running |
| `BUSY` | 1 | `TRAIN` `EVAL` `DATA` `SIM` `JOB` `BUILD`, or `GPU-FULL` (no job of yours, but other users fill every GPU) |
| `DOWN` | 1 | last probe failed |
| `RESERVED` | 2 | `CLAIMED` (another session, or a person by hand: the detail says "ask the user"), `QUEUED` (free, but `wait` gives it to another session next) |

```text
$ serverclaim status gpu-1
BUSY    TRAIN   "detector fine-tune" 31/50 (62%) ETA ~5h30m
$ serverclaim status gpu-2,sim-2
gpu-2   BUSY    GPU-FULL        8/8 GPUs used by alice
sim-2   IDLE
```

When several jobs run on one host the reason is the first of `TRAIN > EVAL > SIM > DATA > JOB > BUILD`; `--json` lists them all.
`EVAL` covers evaluation, inference and tests (`eval*.py`, `*_infer*.py`, `pytest`, …), `DATA` preprocessing and conversion; patterns in `detect.eval` / `detect.data`. A train-pattern match stays `TRAIN`.

Hosts can be given as name, alias, a bare number (`50` → `gpu 50`, not `box (5090)`), or the ssh target.

## Exit codes

| | 0 | 1 | 2 | 3 | 4 |
|---|---|---|---|---|---|
| `claim` `note` `release` `status` | ok / usable by you | busy or down | reserved: claimed by another session or by hand, or queued | unknown host | |
| `watch` | ended OK | timeout | ended FAIL | ended, outcome unknown | STALL |

## Machine-friendly output

`status` prints a fixed first word (`IDLE` `MINE` `BUSY` `DOWN` `RESERVED`) then tab-separated reason and detail, `--tsv` has fixed columns, `--json` keys are listed in `serverclaim --help`, and exit codes are stable.
