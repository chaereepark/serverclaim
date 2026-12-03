# Security

## Reporting a vulnerability

Please report it privately through GitHub: **Security → Report a vulnerability** on this repository.
Do not open a public issue. You will get an answer within a week; a fix and a release follow once the
problem is confirmed.

Supported: the latest release only.

## What serverclaim does on your machines

Knowing this helps judge what counts as a problem.

- **Runs a bash script on every host** in `servers.json`, over `ssh` with your own keys and account.
  Nothing is installed on the servers and nothing listens on a port. The MCP server speaks only over stdio.
- **Reads `/proc/<pid>/environ`** of your processes (team mode: of everyone it may read) and keeps only
  `SERVERCLAIM_NOTE` (or the old `SERVERMON_NOTE`), `WORLD` and `HARD_CAP_S`. Other variables, secrets included, are not stored or sent.
- **Reads the last lines of job logs** through `/proc/<pid>/fd/1`, or `docker exec … tail` for jobs in
  containers, and stores the last line in the cache.
- **Runs `notify.cmd`** from your `rules.json` through the shell on job end, stall and unused claim.

## Trust boundaries

- `servers.json` and `rules.json` are trusted, like a shell rc file: whoever can edit them can run
  commands as you. Values pasted into the probe script are quoted, and those that cannot be quoted
  (heartbeat glob, disk paths) are dropped unless they are plain path characters.
- Job summaries, command lines and log lines come from other processes, in team mode from other users.
  They are shown as text: terminal escape sequences and control characters are removed first.
- Team mode shares claims, the wait queue and the cache through a directory every member can write.
  Any member can therefore change or drop claims. Claims are advisory and never block a command;
  use a team directory only with people you trust.
- The Claude Code hook only reads the cache. It can refuse a launch, never run one.
