"""Claude Code PreToolUse hook for the Bash tool: `serverclaim hook`.

Reads the hook JSON on stdin. When the command launches a job on a host (over
ssh, or locally with nohup/setsid/&), it checks the cached status:
  - claimed by another session -> deny, with the reason Claude sees
    (SERVERCLAIM_HOOK=ask asks the user instead, =warn only adds context);
  - busy, or not claimed, or no SERVERCLAIM_NOTE -> context for Claude only.
Read-only commands and hosts not in servers.json pass silently. Only the cache
is read, so the hook never probes and stays fast.
"""
import json
import re
import shlex
import sys

from serverclaim import claims
from serverclaim import config
from serverclaim import monitor
from serverclaim import output

SSH_OPTS_WITH_ARG = set("bcDEeFIiJLlmOoPpQRSWw")
LAUNCH = re.compile(
    r"\b(nohup|setsid|torchrun|deepspeed|accelerate\s+launch|roslaunch|"
    r"python[\d.]*\s+\S+\.py|bash\s+\S+\.sh|\./\S+\.sh|docker\s+(run|exec))\b"
    r"|SERVER(CLAIM|MON)_NOTE=")
BACKGROUND = re.compile(r"(^|[^&])&\s*($|;|\))")


def ssh_targets(command):
    """Yields (target, remote command) for each ssh call in a shell command."""
    try:
        toks = shlex.split(command, posix=True)
    except ValueError:
        toks = command.split()
    i = 0
    while i < len(toks):
        if re.fullmatch(r"(\S*/)?ssh", toks[i]):
            j = i + 1
            while j < len(toks) and toks[j].startswith("-"):
                opt = toks[j]
                j += 2 if (len(opt) == 2 and opt[1] in SSH_OPTS_WITH_ARG) else 1
            if j < len(toks):
                yield toks[j], " ".join(toks[j + 1:])
            i = j
        i += 1


def targets(cfg, command):
    """Returns {server name: remote command} for launches in `command`."""
    out = {}
    for tgt, remote in ssh_targets(command):
        if not LAUNCH.search(remote):
            continue
        try:
            names = claims.resolve(cfg, [tgt])
        except SystemExit:
            continue
        for n in names:
            out[n] = remote
    if not out and "ssh" not in command and LAUNCH.search(command) and (
            BACKGROUND.search(command) or
            re.search(r"\b(nohup|setsid)\b", command)):
        local = [s["name"] for s in cfg["servers"] if not s.get("host")]
        if local:
            out[local[0]] = command
    return out


def verdict(mon, launches, mode="deny"):
    """Returns the hook's stdout dict, or None to stay silent."""
    me = claims.session_owner()
    blocks, notes = [], []
    for name, cmd in launches.items():
        c = mon.claims.get(name)
        r = mon.results.get(name, {})
        if c and claims.claim_owner(c) != me:
            blocks.append(
                output.holder_text(name, c) + "." if output.
                is_human(c) else f"{name} is claimed by {c.get('by')} for"
                f" \"{c.get('note')}\". Use another host"
                " (`serverclaim pick sim|train --claim ...`) or"
                " `serverclaim wait`.")
            continue
        if r.get("status") in config.BUSY and not c:
            notes.append(
                f"{name} is busy ({r['status']}:"
                f" {', '.join(a['what'] for a in r.get('acts', []))}).")
        elif not c:
            notes.append(
                f"{name} is not claimed by this session; run"
                f" `serverclaim claim {name} \"<what this tests>\"` first.")
        if not re.search(r"SERVER(CLAIM|MON)_NOTE=", cmd):
            notes.append("Set SERVERCLAIM_NOTE=\"<what this tests>\" on the"
                         " launch so the job shows a summary.")
    if blocks and mode in ("deny", "ask"):
        return dict(
            hookSpecificOutput=dict(hookEventName="PreToolUse",
                                    permissionDecision=mode,
                                    permissionDecisionReason="serverclaim: " +
                                    " ".join(blocks)))
    msgs = blocks + notes
    if not msgs:
        return None
    # no permissionDecision: the normal permission flow still applies
    return dict(hookSpecificOutput=dict(hookEventName="PreToolUse",
                                        additionalContext="serverclaim: " +
                                        " ".join(dict.fromkeys(msgs))))


def main(stdin=sys.stdin, stdout=sys.stdout, mode="deny"):
    """Entry point; always exits 0 so a hook problem never blocks work."""
    try:
        data = json.load(stdin)
        if data.get("tool_name") not in (None, "Bash"):
            return 0
        command = (data.get("tool_input") or {}).get("command") or ""
        cfg = config.load_cfg()
        launches = targets(cfg, command)
        if not launches:
            return 0
        mon = monitor.Monitor(cfg)
        mon.reload()
        out = verdict(mon, launches, mode)
        if out:
            stdout.write(json.dumps(out) + "\n")
    except (ValueError, OSError, KeyError, SystemExit):
        pass
    return 0
