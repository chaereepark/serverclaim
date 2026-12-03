"""Cache file I/O: locks, JSON and JSONL."""
import contextlib
import fcntl
import json

from serverclaim import config


@contextlib.contextmanager
def file_lock(path, block=True):
    config.CACHE.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_jsonl(path):
    """Returns the records of a JSONL file, skipping lines that don't parse.

    A crash mid-append can leave a NUL-filled line; one bad line must not
    hide every record after it.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def write_lines(path, recs):
    """Rewrites a JSONL file atomically."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, default=str) + "\n" for r in recs),
                   encoding="utf-8")
    tmp.replace(path)


def write_json(path, obj):
    config.CACHE.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, default=str), encoding="utf-8")
    tmp.replace(path)


def append_lines(path, objs):
    if not objs:
        return
    config.CACHE.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(o) + "\n" for o in objs))
