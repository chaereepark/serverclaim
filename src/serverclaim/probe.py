"""The bash probe sent to each host, and running and parsing it."""
import re
import shlex
import subprocess

from serverclaim import config

# pylint: disable=line-too-long
PROBE = r"""
echo @@UID; id -u; id -un
echo @@LOAD; cut -d' ' -f1 /proc/loadavg; nproc
echo @@MEM; free -m | awk '/^Mem:/{print $2, $7}'
echo @@DISK; df -P -BG __DISKS__ 2>/dev/null | awk 'NR>1{print $6, $2, $4}' | sort -u
echo @@GPU; nvidia-smi --query-gpu=index,uuid,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>/dev/null
echo @@GPUPROC; nvidia-smi --query-compute-apps=pid,used_memory,gpu_uuid --format=csv,noheader,nounits 2>/dev/null
echo @@PS; ps -eo pid=,ppid=,uid=,user:20=,etimes=,pcpu=,args= --cols 400 2>/dev/null
echo @@CPUT; ps __PSWHO__ -o pid=,times= 2>/dev/null
# bash builtins below: forks cost ~20 ms each on a busy host, per process
envget() {  # pid, NAME... -> first value of any NAME, tabs dropped, 120 chars
  local l v
  { while IFS= read -r -d '' l; do
      for v in "${@:2}"; do
        [[ $l == "$v="* ]] && { l=${l#*=}; l=${l//$'\t'/}; printf '%s' "${l:0:120}"; return 0; }
      done
    done < "/proc/$1/environ"; } 2>/dev/null
}
echo @@NOTED
noted=""
for f in $(grep -lsaE '(SERVERCLAIM|SERVERMON)_NOTE=' /proc/[0-9]*/environ 2>/dev/null); do
  p=${f#/proc/}; p=${p%/environ}
  n=$(envget "$p" SERVERCLAIM_NOTE SERVERMON_NOTE)
  [ -n "$n" ] && printf '%s\t%s\n' "$p" "$n" && noted="$noted $p"
done
echo @@ENV
for p in $(pgrep __WHO__ -f __JOBS__); do
  [ -r /proc/$p/environ ] || continue
  n=""; w=""
  { while IFS= read -r -d '' l; do
      case $l in
        SERVERCLAIM_NOTE=*|SERVERMON_NOTE=*) [ -z "$n" ] && { n=${l#*=}; n=${n//$'\t'/}; n=${n:0:120}; } ;;
        WORLD=*) [ -z "$w" ] && { w=${l#*=}; w=${w//$'\t'/}; } ;;
      esac
    done < /proc/$p/environ; } 2>/dev/null
  [ -n "$n$w" ] && printf '%s\t%s\t%s\n' "$p" "$n" "$w"
done
echo @@LOGS
now=$(date +%s)
declare -A hbc
for p in $( { pgrep __WHO__ -f __LOGJOBS__; printf '%s\n' $noted; } | sort -un); do
  f=$(readlink /proc/$p/fd/1 2>/dev/null) || continue
  case "$f" in /*) ;; *) continue ;; esac
  r=/proc/$p/root$f
  [ -f "$r" ] || continue
  m=$(stat -c %Y "$r" 2>/dev/null) || continue
  cap=$(envget "$p" HARD_CAP_S)
  cid=""
  { while IFS= read -r l; do
      [[ $l =~ ([0-9a-f]{64}) ]] && { cid=${BASH_REMATCH[1]:0:12}; break; }
    done < /proc/$p/cgroup; } 2>/dev/null
  hb=""
  if [ -n "__HB__" ]; then
    # one glob per container (cid, "" = host): it can hold many files
    if [ -n "${hbc[x$cid]+set}" ]; then hb=${hbc[x$cid]}; else
      hf=$(ls -t /proc/$p/root__HB__ 2>/dev/null); hf=${hf%%$'\n'*}
      [ -n "$hf" ] && hb=$((now-$(stat -c %Y "$hf" 2>/dev/null || echo $now)))
      hbc[x$cid]=$hb
    fi
  fi
  t=$(tail -c 4000 "$r" 2>/dev/null | awk '{gsub(/[\r\t]/, "")} /EVENT /{ev=$0} /[^[:space:]]/{last=$0} END{printf "%s\t%s", substr(ev, 1, 240), substr(last, 1, 240)}')
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$p" "$((now-m))" "$cap" "$f" "$cid" "$hb" "${t%%$'\t'*}" "${t#*$'\t'}"
done
"""

# a file's version: git dir -> branch@sha(+N dirty), file -> md5 prefix; one
# line per glob match
CODE_FN = r"""
cv() {
  for f in $2; do
    [ -e "$f" ] || continue
    if git -C "$f" rev-parse --show-toplevel >/dev/null 2>&1 && [ -d "$f" ]; then
      v="$(git -C "$f" rev-parse --abbrev-ref HEAD 2>/dev/null)@$(git -C "$f" rev-parse --short=10 HEAD 2>/dev/null)"
      d=$(timeout 10 git -C "$f" status --porcelain -uno 2>/dev/null | wc -l)
      [ "$d" -gt 0 ] && v="$v+${d}dirty"
    elif [ -f "$f" ]; then
      v=$(md5sum < "$f" | cut -c1-12)
    else
      continue
    fi
    case "$f" in "$HOME"/*) f="~/${f#"$HOME"/}" ;; esac
    printf '%s\t%s\t%s\n' "$1" "$f" "$v"
  done
}
"""

_RX = {}


def _scoped(x):
    # a leading global flag like (?i) is only legal at the start, so scope it
    # before joining
    m = re.match(r"\(\?([aiLmsux]+)\)", x)
    return f"(?{m.group(1)}:{x[m.end():]})" if m else f"(?:{x})"


def rx(pattern):
    if isinstance(pattern, list):
        pattern = "|".join(
            _scoped(x) for x in pattern) if pattern else r"(?!x)x"
    if pattern not in _RX:
        _RX[pattern] = re.compile(pattern)
    return _RX[pattern]


def probe_script(rules):
    """Returns the bash probe with patterns and paths filled in.

    Values pasted unquoted (heartbeat glob, disk paths) are dropped unless
    they are plain path characters.
    """
    d = rules["detect"]
    hb = d.get("sim_heartbeat") or ""
    if not re.fullmatch(r"[\w./*?\[\]-]*", hb):
        hb = ""  # pasted into the script unquoted (for globbing)
    disks = " ".join(f'"{x}"' for x in rules.get("disk_paths", ["$HOME"])
                     if re.fullmatch(r"[\w./$-]+", x)) or '"$HOME"'
    # Team mode: everyone's jobs (environ/logs only where readable).
    who = "" if config.TEAM else '-u "$(id -u)"'
    return (PROBE.replace("__JOBS__", shlex.quote(d["job_pgrep"])).replace(
        "__WHO__",
        who).replace("__PSWHO__", "-e" if config.TEAM else who).replace(
            "__LOGJOBS__",
            shlex.quote(d["log_pgrep"])).replace("__HB__", hb).replace(
                "__DISKS__", disks))


def run_script(host, script, timeout=25):
    """Runs a bash script locally (host None) or over ssh; rc not checked."""
    if host is None:
        cmd = ["bash", "-s"]
    else:
        cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o",
            "ServerAliveInterval=5", host, "bash -s"
        ]
    return subprocess.run(cmd,
                          input=script,
                          capture_output=True,
                          text=True,
                          timeout=timeout,
                          check=False)


def run_probe(host, rules, timeout=25):
    p = run_script(host, probe_script(rules), timeout)
    if "@@PS" not in p.stdout:
        raise RuntimeError((p.stderr.strip().splitlines() or ["no output"])[-1])
    return p.stdout


# terminal escapes and control characters (tabs separate fields)
CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f]")


def parse(raw):
    """Splits probe output into sections.

    Notes, commands and log lines come from other processes (other users'
    in team mode), so escape sequences are dropped before display.
    """
    sec, out = None, {}
    for line in raw.splitlines():
        line = CTRL_RE.sub("", line)
        if line.startswith("@@"):
            sec = line[2:].strip()
            out[sec] = []
        elif sec and line.strip():
            out[sec].append(line)
    return out
