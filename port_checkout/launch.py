"""Start and stop catalogued apps from the port directory."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from port_checkout.registry import (
    HOST,
    _pid_alive,
    _utc,
    catalog_by_name,
    checkout,
    drop_launch,
    list_launches,
    list_leases,
    port_free,
    record_launch,
    registry_dir,
    release,
    user_unit_path,
    which,
)

DIRECTORY_NAME = "port-checkout"
SELF_NAMES = ("port-checkout", "port-directory")
_STARTING: set[str] = set()
_STARTING_LOCK = threading.Lock()


class LaunchError(RuntimeError):
    def __init__(self, message: str, *, log_tail: str = "", status: int = 400):
        super().__init__(message)
        self.log_tail = log_tail
        self.status = status


def projects_root() -> Path:
    override = os.environ.get("PORT_CHECKOUT_PROJECTS")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def _wait_seconds() -> float:
    raw = os.environ.get("PORT_CHECKOUT_START_WAIT")
    if raw:
        return max(1.0, float(raw))
    return 12.0


def _tool(cwd: Path, name: str, fallback: Optional[str] = None) -> str:
    for rel in (f".venv/bin/{name}", f"venv/bin/{name}", f"../venv_prod/bin/{name}"):
        candidate = cwd / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    if fallback:
        found = shutil.which(fallback)
        if found:
            return found
        return fallback
    raise LaunchError(f"{name} not found under {cwd}")


def _interpolate(value: str, *, port: int, cwd: Path) -> str:
    replacements = {
        "{port}": lambda: str(port),
        "{host}": lambda: HOST,
        "{python}": lambda: _tool(cwd, "python", sys.executable),
        "{streamlit}": lambda: _tool(cwd, "streamlit"),
        "{uvicorn}": lambda: _tool(cwd, "uvicorn"),
    }
    for token, replacement in replacements.items():
        if token in value:
            value = value.replace(token, replacement())
    return value


def resolve_app(name: str) -> dict:
    app = catalog_by_name().get(name)
    if app is None:
        raise LaunchError(f"unknown app {name!r}", status=404)
    return app


def resolve_port(name: str, app: Optional[dict] = None) -> int:
    app = app or resolve_app(name)
    port = which(name)
    if port is not None:
        return port
    return int(app["prefer"])


def resolve_cwd(app: dict) -> Path:
    raw = app.get("cwd") or app.get("project") or ""
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        path = projects_root() / path
    return path.resolve()


def resolve_command(app: dict, port: int) -> list[str]:
    cwd = resolve_cwd(app)
    raw = app.get("start")
    if not raw:
        raise LaunchError(f"{app.get('name')} has no start command")
    argv = [_interpolate(str(part), port=port, cwd=cwd) for part in raw]
    if not argv:
        raise LaunchError(f"{app.get('name')} has an empty start command")
    executable = Path(argv[0]).expanduser()
    if not executable.is_absolute() and "/" in argv[0]:
        executable = cwd / executable
        argv[0] = str(executable)
    if "/" in argv[0] or argv[0].startswith("."):
        if not Path(argv[0]).is_file():
            raise LaunchError(f"command not found: {argv[0]}")
        if not os.access(argv[0], os.X_OK):
            raise LaunchError(f"command is not executable: {argv[0]}")
    elif shutil.which(argv[0]) is None:
        raise LaunchError(f"command not found: {argv[0]}")
    return argv


def _env_for(app: dict, port: int, cwd: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PORT"] = str(port)
    env["HOST"] = HOST
    env["PYTHONUNBUFFERED"] = "1"
    env["PORT_CHECKOUT_LAUNCHED"] = "1"
    for rel in (".venv/bin", "venv/bin"):
        venv_bin = cwd / rel
        if venv_bin.is_dir():
            env["PATH"] = str(venv_bin) + os.pathsep + env.get("PATH", "")
            break
    extra = app.get("env") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            env[str(key)] = _interpolate(str(value), port=port, cwd=cwd)
    return env


def _log_path(name: str) -> Path:
    path = registry_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{name}.log"


def _log_tail(path: Path, lines: int = 30) -> str:
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _hex_port(port: int) -> str:
    return f"{port:04X}"


def pids_on_port(port: int) -> list[int]:
    """PIDs with a TCP LISTEN socket on `port` (Linux /proc)."""
    inodes: set[int] = set()
    needle = ":" + _hex_port(port)
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if not table.exists():
            continue
        try:
            lines = table.read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10:
                continue
            if parts[3] != "0A":
                continue
            if not parts[1].upper().endswith(needle):
                continue
            try:
                inode = int(parts[9])
            except ValueError:
                continue
            if inode:
                inodes.add(inode)
    if not inodes:
        return []
    found: set[int] = set()
    proc = Path("/proc")
    try:
        pids = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return []
    for pid_dir in pids:
        fd_dir = pid_dir / "fd"
        try:
            for fd in fd_dir.iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if not target.startswith("socket:"):
                    continue
                raw = target[len("socket:[") :].rstrip("]")
                try:
                    inode = int(raw)
                except ValueError:
                    continue
                if inode in inodes:
                    found.add(int(pid_dir.name))
                    break
        except OSError:
            continue
    return sorted(found)


def _kill_pid(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
        return
    except ProcessLookupError:
        return
    except PermissionError:
        pass
    except OSError:
        pass
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return


def _terminate(pids: list[int], port: Optional[int] = None) -> None:
    unique = []
    seen: set[int] = set()
    for pid in pids:
        if not pid or pid in seen or pid == os.getpid():
            continue
        seen.add(pid)
        unique.append(pid)
    for pid in unique:
        _kill_pid(pid, signal.SIGTERM)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        alive = [pid for pid in unique if _pid_alive(pid)]
        if port is not None and not port_free(port):
            alive = alive or unique
        elif not alive:
            return
        time.sleep(0.1)
    for pid in unique:
        if _pid_alive(pid):
            _kill_pid(pid, signal.SIGKILL)
    if port is not None:
        for pid in pids_on_port(port):
            if pid != os.getpid():
                _kill_pid(pid, signal.SIGKILL)


def _already_running(name: str, port: int) -> bool:
    for lease in list_leases():
        if lease.get("name") == name and _pid_alive(lease.get("pid")):
            return True
    if port and not port_free(port):
        return True
    return False


def _systemctl_user(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def _wait_for_port(name: str, port: int, log_path: Path, unit_name: str = "") -> dict:
    unit_name = unit_name or f"{name}.service"
    deadline = time.monotonic() + _wait_seconds()
    while time.monotonic() < deadline:
        if not port_free(port):
            listeners = pids_on_port(port)
            holder = listeners[0] if listeners else os.getpid()
            checkout(name, prefer=port, pid=holder)
            launch_row = {
                "name": name,
                "pid": holder,
                "pgid": holder,
                "port": port,
                "command": ["systemctl", "--user", "start", unit_name],
                "cwd": str(Path.home()),
                "log": str(log_path),
                "started_at": _utc(),
            }
            record_launch(launch_row)
            return {
                "name": name,
                "port": port,
                "pid": holder,
                "url": f"http://{HOST}:{port}",
                "log": str(log_path),
            }
        time.sleep(0.2)
    tail = _log_tail(log_path)
    raise LaunchError(
        f"{name} did not bind {port} within {_wait_seconds():.0f}s",
        log_tail=tail,
        status=500,
    )


def _start_unit(name: str, app: dict, port: int, unit_name: str = "") -> dict:
    unit_name = unit_name or f"{name}.service"
    log_path = _log_path(name)
    result = _systemctl_user("start", unit_name)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
        raise LaunchError(f"systemctl --user start {unit_name} failed: {detail}", status=500)
    checkout(name, prefer=port, pid=os.getpid())
    if app.get("kind") == "scheduler" or not app.get("prefer"):
        return {
            "name": name,
            "port": port,
            "pid": None,
            "url": f"http://{HOST}:{port}",
            "log": str(log_path),
        }
    try:
        return _wait_for_port(name, port, log_path, unit_name)
    except LaunchError:
        _systemctl_user("stop", unit_name)
        drop_launch(name)
        release(name)
        raise


def start(name: str) -> dict:
    name = name.strip()
    app = catalog_by_name().get(name)
    if name in SELF_NAMES or (app or {}).get("kind") == "directory":
        raise LaunchError("port-checkout is already the process serving this UI")
    unit = user_unit_path(name, app)
    if app is None and not unit:
        raise LaunchError(f"unknown app {name!r}", status=404)
    app = app or {"name": name, "prefer": which(name) or 0}
    if not app.get("start") and not unit:
        raise LaunchError(f"{name} has no start command")
    port = resolve_port(name, app) if app.get("prefer") or which(name) else 0
    if unit:
        with _STARTING_LOCK:
            if name in _STARTING:
                raise LaunchError(f"{name} is already starting", status=409)
            _STARTING.add(name)
        try:
            if port and _already_running(name, port):
                raise LaunchError(f"{name} is already running on {port}", status=409)
            return _start_unit(name, app, port, unit.name)
        finally:
            with _STARTING_LOCK:
                _STARTING.discard(name)
    cwd = resolve_cwd(app)
    if not cwd.is_dir():
        raise LaunchError(f"working directory does not exist: {cwd}")
    with _STARTING_LOCK:
        if name in _STARTING:
            raise LaunchError(f"{name} is already starting", status=409)
        _STARTING.add(name)
    log_path = _log_path(name)
    try:
        if _already_running(name, port):
            raise LaunchError(f"{name} is already running on {port}", status=409)
        argv = resolve_command(app, port)
        env = _env_for(app, port, cwd)
        log_path.write_text("", encoding="utf-8")
        with open(log_path, "a", encoding="utf-8") as log:
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=str(cwd),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
            except OSError as exc:
                raise LaunchError(f"failed to spawn {name}: {exc}") from exc
        checkout(name, prefer=port, pid=proc.pid)
        launch_row = {
            "name": name,
            "pid": proc.pid,
            "pgid": proc.pid,
            "port": port,
            "command": argv,
            "cwd": str(cwd),
            "log": str(log_path),
            "started_at": _utc(),
        }
        record_launch(launch_row)
        deadline = time.monotonic() + _wait_seconds()
        while time.monotonic() < deadline:
            bound = not port_free(port)
            if bound:
                listeners = pids_on_port(port)
                holder = listeners[0] if listeners else proc.pid
                if holder != proc.pid:
                    checkout(name, prefer=port, pid=holder)
                    launch_row = {**launch_row, "pid": holder}
                    record_launch(launch_row)
                return {
                    "name": name,
                    "port": port,
                    "pid": holder,
                    "url": f"http://{HOST}:{port}",
                    "log": str(log_path),
                }
            if proc.poll() is not None:
                drop_launch(name)
                release(name)
                tail = _log_tail(log_path)
                detail = tail.strip() or f"exit {proc.returncode}"
                raise LaunchError(
                    f"{name} exited before binding {port}: {detail}",
                    log_tail=tail,
                    status=500,
                )
            time.sleep(0.2)
        tail = _log_tail(log_path)
        _terminate([proc.pid, *pids_on_port(port)], port)
        drop_launch(name)
        release(name)
        raise LaunchError(
            f"{name} did not bind {port} within {_wait_seconds():.0f}s",
            log_tail=tail,
            status=500,
        )
    finally:
        with _STARTING_LOCK:
            _STARTING.discard(name)


def stop(name: str) -> dict:
    name = name.strip()
    app = catalog_by_name().get(name) or {}
    if name in SELF_NAMES or app.get("kind") == "directory":
        raise LaunchError("refusing to stop port-checkout from itself")
    unit = user_unit_path(name, app)
    if unit:
        result = _systemctl_user("stop", unit.name)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
            raise LaunchError(f"systemctl --user stop {unit.name} failed: {detail}", status=500)
    port = which(name)
    if port is None and app.get("prefer") is not None:
        port = int(app["prefer"])
    if port is None:
        raise LaunchError(f"no port for {name}", status=404)
    pids: list[int] = []
    for item in list_launches():
        if item.get("name") == name:
            if item.get("pgid"):
                pids.append(int(item["pgid"]))
            if item.get("pid"):
                pids.append(int(item["pid"]))
    for lease in list_leases():
        if lease.get("name") == name and lease.get("pid"):
            pids.append(int(lease["pid"]))
    pids.extend(pids_on_port(port))
    _terminate(pids, port)
    drop_launch(name)
    released = release(name)
    return {
        "name": name,
        "port": released or port,
        "stopped": True,
        "url": f"http://{HOST}:{port}",
    }


def launchable_names() -> list[str]:
    return [
        name
        for name, app in catalog_by_name().items()
        if app.get("start") and name not in SELF_NAMES and app.get("kind") != "directory"
    ]
