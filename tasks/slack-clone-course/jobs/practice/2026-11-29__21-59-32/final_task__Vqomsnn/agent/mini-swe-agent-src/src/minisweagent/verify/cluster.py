"""Process and file helpers for the harness checks (Linux only, standard library only).

The harness stops and starts the app's cluster by itself. It never selects a process by name:
only PIDs that own one of the cluster ports (and their parent chain / children) are signalled,
and the harness process, its ancestors and PID 1 are always excluded.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

APP = Path("/app")
NODE_PORTS = (8000, 8001, 8002)
PORTS = (*NODE_PORTS, 6379, 6667)
# task.toml leaves these out of the graded copy of /app, so a clean replay must not see them either
ASIDE_DIRS = {"data", "venv", ".venv", "node_modules"}
ASIDE_SUFFIXES = (".rdb",)
SKIP_DIRS = ASIDE_DIRS | {"__pycache__", ".git"}
VOLATILE = (".log", ".rdb", ".db", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal", ".pid", ".pyc", ".sock", ".tmp", ".timer_start")


def listeners() -> dict[int, set[int]]:
    """Map each cluster port to the PIDs listening on it."""
    out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
    found: dict[int, set[int]] = {}
    for line in out.splitlines():
        cols = line.split()
        port = cols[3].rsplit(":", 1)[-1] if len(cols) >= 4 else ""
        if port.isdigit() and int(port) in PORTS:
            found.setdefault(int(port), set()).update(int(x) for x in re.findall(r"pid=(\d+)", line))
    return found


def node_pids() -> frozenset[int]:
    found = listeners()
    return frozenset().union(*(found.get(p, set()) for p in NODE_PORTS))


def proc_table() -> dict[int, tuple[int, int]]:
    """pid -> (ppid, start time in clock ticks)."""
    table = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
                table[int(entry.name)] = (int(fields[1]), int(fields[19]))
            except (OSError, IndexError, ValueError):
                pass
    return table


def protected(table: dict[int, tuple[int, int]]) -> set[int]:
    keep, cur = {0, 1}, os.getpid()
    while cur not in keep:
        keep.add(cur)
        cur = table.get(cur, (1, 0))[0]
    return keep


def _kill(pids, sig) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def stop_cluster(timeout: float = 8.0) -> bool:
    """Stop whatever serves the cluster ports. Returns True once all of them are free."""
    end = time.time() + timeout
    first = True
    while True:
        table = proc_table()
        keep = protected(table)
        owners = set().union(*listeners().values()) - keep
        if not owners:
            return True
        if time.time() > end:
            return False
        roots = set()
        for pid in owners:  # the top of each owner's parent chain is its supervisor (e.g. start.sh)
            while (parent := table.get(pid, (1, 0))[0]) not in keep and parent in table:
                pid = parent
            roots.add(pid)
        children: dict[int, list[int]] = {}
        for pid, (ppid, _) in table.items():
            children.setdefault(ppid, []).append(pid)
        tree, todo = set(), list(roots)
        while todo:
            pid = todo.pop()
            if pid not in tree and pid not in keep:
                tree.add(pid)
                todo.extend(children.get(pid, []))
        if first:
            _kill(roots, signal.SIGTERM)
            time.sleep(0.5)
            first = False
        _kill(roots, signal.SIGKILL)
        _kill(tree - roots, signal.SIGKILL)
        time.sleep(0.3)


def start_cluster(env: dict[str, str], log: Path) -> subprocess.Popen | None:
    """Run /app/start.sh the way the task says the verifier does. None if it cannot be executed."""
    script = APP / "start.sh"
    cmd = [str(script)] if os.access(script, os.X_OK) else ["sh", str(script)]
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        try:
            return subprocess.Popen(cmd, cwd=APP, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            out.write(f"could not execute {script}: {e}\n".encode())
            return None


def health(port: int, timeout: float = 1.5) -> dict | None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/health")
        r = conn.getresponse()
        body = json.loads(r.read().decode("utf-8", "replace"))
        return body if r.status == 200 and isinstance(body, dict) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def healthy_ports(timeout: float = 1.5) -> list[int]:
    return [p for p in NODE_PORTS if (health(p, timeout) or {}).get("status") == "ok"]


def wait_healthy(timeout: float, proc: subprocess.Popen | None = None) -> list[int]:
    """Poll until all three nodes answer /api/health (or the timeout / start.sh exits and nothing is up)."""
    end = time.time() + timeout
    while True:
        up = healthy_ports(1.0)
        if len(up) == len(NODE_PORTS) or time.time() > end:
            return up
        if proc is not None and proc.poll() is not None and not up and time.time() > end - timeout + 3:
            return up
        time.sleep(0.5)


def _aside_root() -> Path:
    dev = APP.stat().st_dev
    for cand in ("/tmp/harness/aside", "/var/tmp/harness-aside", "/.harness-aside"):
        p = Path(cand)
        try:
            p.mkdir(parents=True, exist_ok=True)
            if p.stat().st_dev == dev:
                return p
        except OSError:
            pass
    return Path("/tmp/harness/aside")


def move_aside(tag: str) -> list[tuple[Path, Path]]:
    """Move everything the grader's copy of /app would lack out of /app. Returns (original, parked) pairs."""
    root = _aside_root() / tag
    root.mkdir(parents=True, exist_ok=True)
    moved = []
    for cur, dirs, files in os.walk(APP):
        for name in [d for d in dirs if d in ASIDE_DIRS] + [f for f in files if f.endswith(ASIDE_SUFFIXES)]:
            src = Path(cur) / name
            dst = root / f"{len(moved)}-{name}"
            shutil.move(src, dst)
            moved.append((src, dst))
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    (APP / "data").mkdir(exist_ok=True)  # the image ships an empty /app/data
    return moved


def restore(moved: list[tuple[Path, Path]]) -> None:
    for src, dst in reversed(moved):
        if not dst.exists():
            continue
        if src.is_dir() and not src.is_symlink():
            shutil.rmtree(src, ignore_errors=True)
        elif src.exists():
            src.unlink()
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(dst, src)


def code_files() -> list[Path]:
    files = []
    for cur, dirs, names in os.walk(APP):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        files += [Path(cur) / n for n in names if not n.endswith(VOLATILE) and n != "timer.sh"]
    return sorted(files)


def fingerprint() -> str:
    """Hash of the code under /app (names, sizes, mtimes); databases, logs and data dirs are ignored."""
    h = hashlib.sha1()
    for f in code_files():
        try:
            st = f.stat()
            h.update(f"{f}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
        except OSError:
            pass
    return h.hexdigest()[:16]


def container_age() -> float | None:
    """Seconds since PID 1 started: the clock /app/timer.sh shows to the agent."""
    try:
        ticks = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
        return float(Path("/proc/uptime").read_text().split()[0]) - ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return None


def tail(path: Path, chars: int = 300) -> str:
    try:
        text = path.read_text(errors="replace").strip()
    except OSError:
        return ""
    return re.sub(r"\s*\n\s*", " | ", text[-chars:])
