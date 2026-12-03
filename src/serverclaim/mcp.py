"""MCP server (stdio) exposing serverclaim to AI agents.

    claude mcp add --scope user serverclaim -- serverclaim mcp

Each tool runs the serverclaim CLI in a subprocess, so claims are owned by the
calling session exactly as from a shell (CLAUDE_CODE_SESSION_ID is inherited).
Newline-delimited JSON-RPC 2.0 on stdin/stdout; nothing else goes to stdout.
"""
import json
import subprocess
import sys

from serverclaim import __version__

PROTOCOL = "2025-06-18"
INSTRUCTIONS = (
    "serverclaim tracks what runs on the shared GPU / simulation servers and"
    " who has claimed them. Before launching anything on a server, call"
    " server_status (exit 0 = usable by you) or pick_server with claim_note."
    " Start the job with SERVERCLAIM_NOTE=\"<what it tests>\" in its"
    " environment. Exit 1 = busy, 2 = claimed by another session: pick"
    " another host, never force. To wait for a host or for a job to end,"
    " prefer running `serverclaim wait ...` / `serverclaim watch <host>` as a"
    " background shell command; wait_for_server / watch_job block this tool"
    " call.")

_HOSTS = {
    "type": "string",
    "description": "server name, alias, number or ssh host; comma-separated"
                   " for several (all or nothing)"
}
_KIND = {"type": "string", "enum": ["sim", "train"]}
_NOTE = {
    "type": "string",
    "description": "one line: what is being tested (purpose + variant), not"
                   " the command"
}


def _tool(name, desc, props=None, required=(), build=None):
    return dict(name=name,
                description=desc,
                inputSchema=dict(type="object",
                                 properties=props or {},
                                 required=list(required)),
                build=build)


def _opt(flag, value):
    return [] if value in (None, "") else [flag, str(value)]


TOOLS = [
    _tool(
        "servers_overview",
        "One line per server: status, job summary, progress/ETA, claim,"
        " last outcome, code drift.", {"hosts": _HOSTS},
        build=lambda a: ["--brief", "--short", *a.get("hosts", "").split(",")]
        if a.get("hosts") else ["--brief", "--short"]),
    _tool(
        "server_status",
        "Per host: WORD, REASON, detail. IDLE / MINE = usable by you"
        " (exit 0); BUSY <TRAIN|EVAL|DATA|SIM|JOB|BUILD|GPU-FULL> or DOWN"
        " (exit 1); RESERVED <CLAIMED|QUEUED> (exit 2). A claim made by"
        " hand says so in the detail: ask the user.", {"hosts": _HOSTS},
        ["hosts"], lambda a: ["status", a["hosts"]]),
    _tool(
        "pick_server",
        "Best free server for a sim or train job; with claim_note it is"
        " also claimed for this session.", {
            "kind": _KIND,
            "claim_note": _NOTE
        }, ["kind"],
        lambda a: ["pick", a["kind"], *_opt("--claim", a.get("claim_note"))]),
    _tool(
        "claim_server",
        "Reserve hosts for this session (all or nothing). Released"
        " automatically when the job ends, or if nothing starts within the"
        " grace period.", {
            "hosts": _HOSTS,
            "note": _NOTE,
            "hours": {
                "type": "number",
                "description": "expiry, default 12"
            }
        }, ["hosts", "note"], lambda a:
        ["claim", a["hosts"], a["note"], *_opt("--hours", a.get("hours"))]),
    _tool("release_server", "Drop this session's claim on hosts.",
          {"hosts": _HOSTS}, ["hosts"], lambda a: ["release", a["hosts"]]),
    _tool(
        "set_job_note",
        "Summary for a job already running on a host (shown instead of"
        " the command line).", {
            "host": _HOSTS,
            "note": _NOTE
        }, ["host", "note"], lambda a: ["note", a["host"], a["note"]]),
    _tool("job_log",
          "Tail of the running (or last finished) job's log on a host.", {
              "host": _HOSTS,
              "lines": {
                  "type": "integer",
                  "description": "default 40"
              }
          }, ["host"],
          lambda a: ["log", a["host"], *_opt("-n", a.get("lines"))]),
    _tool("list_claims",
          "Current claims and the wait queue.",
          build=lambda a: ["claims"]),
    _tool("code_versions",
          "Versions of the configured repos/files on every host; DIFF where"
          " they disagree.",
          build=lambda a: ["code"]),
    _tool(
        "wait_for_server",
        "Block until a server of this kind frees up (FIFO with other"
        " sessions), then claim it. Blocks this call: prefer `serverclaim"
        " wait` in a background shell.", {
            "kind": _KIND,
            "claim_note": _NOTE,
            "timeout_minutes": {
                "type": "number",
                "description": "give up after this long, default 30"
            }
        }, ["kind", "claim_note"], lambda a: [
            "wait", a["kind"], "--claim", a["claim_note"], "--timeout",
            str(a.get("timeout_minutes", 30) / 60)
        ]),
    _tool(
        "watch_job",
        "Block until the job on a host ends or stalls; returns the outcome"
        " (exit 0 OK, 1 timeout, 2 FAIL, 3 unknown, 4 STALL). Blocks this"
        " call: prefer `serverclaim watch` in a background shell.", {
            "host": _HOSTS,
            "timeout_minutes": {
                "type": "number",
                "description": "default 30"
            }
        }, ["host"], lambda a: [
            "watch", a["host"], "--timeout",
            str(a.get("timeout_minutes", 30) / 60)
        ]),
]
_BY_NAME = {t["name"]: t for t in TOOLS}


def call(name, args):
    """Runs one tool; returns (text, is_error)."""
    t = _BY_NAME.get(name)
    if not t:
        return f"unknown tool {name}", True
    argv = [x for x in t["build"](args or {}) if x != ""]
    p = subprocess.run([sys.executable, "-m", "serverclaim", *argv],
                       capture_output=True,
                       text=True,
                       stdin=subprocess.DEVNULL,
                       check=False)
    text = (p.stdout + p.stderr).strip() or "(no output)"
    # busy / claimed exit codes are answers, not tool failures
    return f"{text}\n[exit {p.returncode}]", False


def handle(msg):
    """JSON-RPC response for one message; None for notifications."""
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None
    if method == "initialize":
        result = dict(protocolVersion=msg.get("params",
                                              {}).get("protocolVersion",
                                                      PROTOCOL),
                      capabilities=dict(tools={}),
                      serverInfo=dict(name="serverclaim", version=__version__),
                      instructions=INSTRUCTIONS)
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=[{
            k: v for k, v in t.items() if k != "build"
        } for t in TOOLS])
    elif method == "tools/call":
        p = msg.get("params", {})
        text, err = call(p.get("name"), p.get("arguments"))
        result = dict(content=[dict(type="text", text=text)], isError=err)
    else:
        return dict(jsonrpc="2.0",
                    id=mid,
                    error=dict(code=-32601, message=f"no method {method}"))
    return dict(jsonrpc="2.0", id=mid, result=result)


def serve(stdin=sys.stdin, stdout=sys.stdout):
    """Reads requests line by line until stdin closes."""
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = dict(jsonrpc="2.0",
                        id=None,
                        error=dict(code=-32700, message="parse error"))
        else:
            resp = handle(msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
