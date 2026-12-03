# Changelog

## Unreleased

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
