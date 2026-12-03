---
name: serverclaim
description: Use before running a simulation, training run or any long job on a shared server, when asked which server is free or busy, how far a job has got, or to reserve / wait for a server. Covers status, claims, the wait queue, job summaries and outcomes via the serverclaim CLI or its MCP tools.
---

# Shared servers with serverclaim

1. **Check first.** `serverclaim status <host>` (exit 0 = free or yours) or `serverclaim --brief --short`.
   Busy (1) or claimed by another session (2): use another host. Never `--force`.
2. **Claim with a summary of what is tested**, not the command:
   `serverclaim pick sim|train --claim "<purpose + variant>"` prints `server: <name>`.
   Nothing free: run `serverclaim wait sim|train --claim "..."` **in the background** (FIFO queue).
3. **Launch with the same summary** in the job's environment:
   `ssh <host> 'SERVERCLAIM_NOTE="<summary>" nohup ... > run.log 2>&1 &'`
   (`docker exec -e SERVERCLAIM_NOTE=...` for containers). A job already running: `serverclaim note <host> "<summary>"`.
4. **Wait for the end without polling:** `serverclaim watch <host>` in the background.
   Exit 0 OK, 1 timeout, 2 FAIL, 3 unknown, 4 STALL.
5. **Logs:** `serverclaim log <host> [-n N]`, not ssh + tail.
6. Claims auto-release when the job ends, or after 30 min if nothing started. `serverclaim release <host>` when you give up.

The same operations are available as MCP tools (`servers_overview`, `server_status`, `pick_server`,
`claim_server`, `release_server`, `set_job_note`, `job_log`, `list_claims`); prefer the shell
commands above for `wait` / `watch`, since they block.
