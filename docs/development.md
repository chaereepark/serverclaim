# Development

[← README](../README.md)

```sh
uv venv && uv pip install -e '.[dev,desktop]'
.venv/bin/python -m pytest -q          # no network, no real hosts: probes are replaced by recorded output
.venv/bin/python -m pytest -q --cov=serverclaim   # coverage
python tools/render_docs.py            # regenerate docs/dashboard.svg and docs/demo.svg
python tools/render_gif.py             # regenerate docs/dashboard.gif (needs google-chrome, ffmpeg)
python tools/render_icons.py           # notification icons and docs/notify-icons.svg
```

All hosts in the images are made up (`tools/demo_data.py`).

Code follows the [Google Python Style Guide](https://google.github.io/styleguide/pyguide.html); the settings are in `pyproject.toml`:

```sh
.venv/bin/isort src tests tools        # imports, google profile
.venv/bin/yapf -ir src tests tools     # formatting, google style
.venv/bin/pylint src tests tools       # lint, 80 columns
```

The tests cover config loading and modes, rule merging, job classification from probe output, outcome judging, claims and the queue, debounce, stall and ETA, and code drift.

## Code layout

`src/serverclaim/`, in the order data flows:

| Module | What it holds |
|---|---|
| `config.py` | Settings, cache paths, job kinds, exit codes, loading `servers.json` / `rules.json` |
| `probe.py` | The bash probe sent to each host; running it locally or over ssh; parsing its output |
| `analyze.py` | One probe result → job kinds, progress, ETA, stall, OK / FAIL |
| `monitor.py` | `Monitor`: collects every host, keeps state, history, events and claim expiry |
| `store.py` | Cache file I/O: locks, JSON, JSONL (skips corrupt lines) |
| `notify.py` | Desktop notifications and the `notify.cmd` hook |
| `claims.py` | Host name matching, claims, the wait queue, picking a host |
| `output.py`, `fmt.py` | `--brief` / `--tsv` text, durations and widths |
| `cli.py` | Argument parsing and the `serverclaim` subcommands |
| `dashboard.py`, `launch.py` | Textual dashboard and the desktop launcher |
| `mcp.py`, `hook.py` | MCP server and the Claude Code `PreToolUse` hook |
| `doctor.py`, `install.py` | Setup checks; collector timer / crontab |

## Limitations in detail

- Advisory only: a session that ignores claims can still start a job on a claimed host.
- Job detection without a pattern (`JOB`) covers three cases: a process tree started with `SERVERCLAIM_NOTE`, any process holding GPU memory, and an interpreter (`python`, `julia`, `Rscript`, `matlab`) using ≥ 80 % CPU on average for 10 minutes. A CPU job in another language, or a mostly idle one, still needs a pattern. CPU is measured over the last 5–10 minutes (from cumulative CPU time between collects); right after the collector starts, or for a new process, ps's lifetime average is used until a second sample exists.
- A `SERVERCLAIM_NOTE` left exported in an interactive shell is ignored only for plain shells; a helper process that inherited it and still uses CPU will show as a job.
- The hook recognises launches by keywords (`nohup`, `python *.py`, `torchrun`, `docker exec`, …). A launch it does not recognise passes without a check, and the cache it reads can be up to a minute old.
- Desktop notifications use `notify-send`; from cron or systemd they reach the desktop through the session bus in `/run/user/<uid>`, which exists only while you are logged in.
- Personal mode: cache, claims and queue are local files, so all sessions must run on the same machine.
- Team mode is lightly tested (unit tests only, not with several real users). Reading another user's job summary, stdout and log needs permission to their `/proc/<pid>/environ` and `fd/1`, which normally means root; without it their jobs show up with the command line and no progress. The shared cache relies on `flock`, which some NFS setups do not honour.
- OK / FAIL comes from log text. A job that dies without printing anything recognizable is recorded as `?`.
- No messaging between sessions. A session learns about an end or stall from `watch` (exit code). Desktop notifications and `notify.cmd` fire for every job end, stall and unused claim in personal mode; in team mode only for your own jobs.
- History keeps 12 hours and the last 500 events.
