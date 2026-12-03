# Changelog

## Unreleased

- Dashboard cards show a small mascot (6x2 cells of `▀` half blocks, no face, any terminal),
  coloured like the notification icons: blue busy or claimed, green free, amber stalled, red failed, gray down.
  `"icons": false` hides it.
- Notifications show the mascot's look for the result (OK, FAIL, stall, released claim), with
  "<host> · <result>" as the title, at normal urgency. The dashboard shows "probing N servers…"
  until the first probe arrives; `serverclaim doctor` ends with a one-line summary in a terminal.
- `cli.py` (3,000 lines) split into modules by role; see [Code layout](docs/development.md#code-layout).
  Code that imported names from `serverclaim.cli` should import them from the new modules.
- Faster probe on hosts with many job processes: environment and cgroup reads use bash builtins,
  and the heartbeat glob runs once per container (one 48-process host: 6.9 s → 1.7 s).
- Fix: a NUL-filled line in `history.jsonl` (left by a crash mid-write) stopped the 12 h trim and
  hid the timeline after it; the file grew without limit. Bad lines are now skipped and dropped,
  and trimming writes atomically.
- Contributing guide, code of conduct, issue and pull request templates.

## 0.4.0 (first public release)

- Renamed from servermon to **serverclaim**. The `servermon` command, `SERVERMON_*` variables and the old
  config and cache directories keep working.
- `serverclaim status` prints `WORD REASON detail`: `IDLE` / `MINE` (exit 0), `BUSY` / `DOWN` (1),
  `RESERVED` (2).
- New job kinds `EVAL` (evaluation, inference, tests) and `DATA` (preprocessing, conversion).
- `BUSY GPU-FULL` when other users fill every GPU, and `RESERVED QUEUED` when another session's
  `wait` gets the host next. Both used to read `IDLE`.
- `SIM+TRAIN` and `HELD` are gone: several kinds show the most important one, a hand claim is
  `CLAIMED` with "ask the user" in the detail.
- Terminal escape sequences are removed from job notes, commands and log lines.
- Tests no longer send real desktop notifications.
