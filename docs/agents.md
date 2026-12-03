# Using serverclaim from AI agent sessions

[← README](../README.md)

<img src="lifecycle.svg" alt="Job lifecycle: queued with serverclaim wait, claimed by the session, running with SERVERCLAIM_NOTE, ended and judged OK or FAIL, session told through the watch exit code or the notify.cmd hook" width="100%">

## Three ways in

| | How | What the agent gets |
|---|---|---|
| CLI | paste the block below into `CLAUDE.md` | shell commands with stable exit codes |
| MCP | `claude mcp add --scope user serverclaim -- serverclaim mcp` | tools: `servers_overview`, `server_status`, `pick_server`, `claim_server`, `release_server`, `set_job_note`, `job_log`, `list_claims`, `code_versions`, `wait_for_server`, `watch_job` |
| Plugin | `/plugin marketplace add chaereepark/serverclaim`, then `/plugin install serverclaim@serverclaim` | the MCP server, a skill with the rules below, and a `PreToolUse` hook |

## CLAUDE.md block

```markdown
Before running anything on a server, run `serverclaim status <host>` (exit 0 = free or yours).
To launch: `serverclaim pick sim|train --claim "<what this tests>"` (or `wait …` in the background when
nothing is free), then start the job with `SERVERCLAIM_NOTE="<what this tests>"` in its environment.
Exit 1 = busy, 2 = claimed by another session: pick another host, never --force.
After launching, run `serverclaim watch <host>` in the background; its exit code is the outcome.
Read logs with `serverclaim log <host>`, not ssh + tail.
```

## Claims

- **Belong to a session**, keyed by `CLAUDE_CODE_SESSION_ID` (or `SERVERCLAIM_OWNER`). Re-claiming your own host renews it; another session gets exit code `2`.
- **Released by themselves** when no job shows up within 30 minutes, so a failed launch does not hold a host for 12 hours.
- **Claims made by hand** in the dashboard (`c`) show as `CLAIMED by <you> by hand`; agents get exit `2` with "ask the user before using it", so they ask instead of treating it as another session's job.
- **No polling.** `wait` and `watch` block, so an agent runs them in the background and is woken when they exit.

## The hook

`serverclaim hook` looks at Bash commands that launch a job on a known host (over ssh, or locally with `nohup` / `setsid` / `&`).

- A host claimed by another session → **refused**, with the reason Claude sees.
- A busy or unclaimed host, or a launch without `SERVERCLAIM_NOTE` → only a **reminder** for Claude.
- Read-only commands pass silently; only the cache is read.

`SERVERCLAIM_HOOK=ask` asks you instead of refusing, `=warn` never refuses. The plugin and hook need the `serverclaim` CLI on `PATH`.
