"""File-locked port leases.

Agents and apps call checkout(name). The first free port in RANGE is bound-probed
and recorded. Re-checkout of the same name returns the existing live lease.
Dead PIDs and ports that are no longer bindable are swept on every checkout.
"""

from __future__ import annotations

import json
import os
import socket
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_RANGE = (8600, 8999)
DEFAULT_OWNER = "port-checkout"
SELF_NAMES = ("port-checkout", "port-directory")
HOST = "127.0.0.1"


def _is_self(name: Optional[str], kind: Optional[str] = None) -> bool:
    return name in SELF_NAMES or kind == "directory"


def registry_dir() -> Path:
    override = os.environ.get("PORT_CHECKOUT_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "port-checkout"
    return Path.home() / ".local" / "share" / "port-checkout"


def _utc(dt: Optional[datetime] = None) -> str:
    now = dt or datetime.now(timezone.utc)
    return now.replace(microsecond=0).isoformat()


def _parse_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def port_free(port: int, host: str = HOST) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.2)
        if sock.connect_ex((host, port)) == 0:
            return False
    except OSError:
        pass
    finally:
        sock.close()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _parse_range(raw: Optional[str]) -> tuple[int, int]:
    if not raw:
        return DEFAULT_RANGE
    start_s, _, end_s = raw.partition("-")
    start, end = int(start_s), int(end_s or start_s)
    if start > end:
        start, end = end, start
    return start, end


def managed_range() -> tuple[int, int]:
    """Return the logical port pool owned by port-checkout by default (no sockets held)."""
    return _parse_range(os.environ.get("PORT_CHECKOUT_RANGE"))


def _default_owner(port: int, port_range: Optional[tuple[int, int]] = None) -> tuple[bool, Optional[str]]:
    start, end = port_range or managed_range()
    if start <= port <= end:
        return True, DEFAULT_OWNER
    return False, None


@contextmanager
def _locked(path: Path) -> Iterator:
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with open(lock_path, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _load(path: Path) -> dict:
    empty = {"leases": [], "reservations": [], "launches": []}
    if not path.exists():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    leases = data.get("leases")
    reservations = data.get("reservations")
    launches = data.get("launches")
    if not isinstance(leases, list):
        leases = []
    if not isinstance(reservations, list):
        reservations = []
    if not isinstance(launches, list):
        launches = []
    return {"leases": leases, "reservations": reservations, "launches": launches}


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _lease_alive(lease: dict, host: str = HOST) -> bool:
    pid = lease.get("pid")
    expires_at = _parse_utc(lease.get("expires_at"))
    now = datetime.now(timezone.utc)
    if pid:
        if _pid_alive(pid):
            return True
        if expires_at is not None and now < expires_at:
            return True
        return False
    if expires_at is not None:
        if now < expires_at:
            return True
        port = lease.get("port")
        if port is not None and not port_free(int(port), host):
            return True
        return False
    return False


def _sweep(leases: list[dict], host: str) -> list[dict]:
    return [lease for lease in leases if _lease_alive(lease, host)]


def list_leases() -> list[dict]:
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        original = data["leases"]
        swept = _sweep(original, HOST)
        if len(swept) != len(original):
            data["leases"] = swept
            _save(path, data)
        return list(swept)


def which(name: str) -> Optional[int]:
    name = name.strip()
    for lease in list_leases():
        if lease.get("name") == name:
            return int(lease["port"])
    for item in list_reservations():
        if item.get("name") == name:
            return int(item["port"])
    return None


def release(name: str) -> Optional[int]:
    name = name.strip()
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        remaining = []
        released = None
        for lease in data["leases"]:
            if lease.get("name") == name and released is None:
                released = int(lease["port"])
                continue
            remaining.append(lease)
        data["leases"] = remaining
        _save(path, data)
        return released


def checkout(
    name: str,
    *,
    prefer: Optional[int] = None,
    port_range: Optional[tuple[int, int]] = None,
    pid: Optional[int] = None,
    ttl: Optional[float] = None,
    host: str = HOST,
) -> int:
    """Return a port for `name`. Ordered scan of the range; skips bound ports.

    When `ttl` is provided without `pid`, the lease is not tied to the caller's
    short-lived PID; instead it stays alive for `ttl` seconds and continues to
    stay alive as long as the leased port is bound.
    """
    name = name.strip()
    if not name:
        raise ValueError("checkout name is required")
    if prefer is not None and not (1 <= int(prefer) <= 65535):
        raise ValueError(f"preferred port must be between 1 and 65535, got {prefer}")
    if ttl is not None and ttl <= 0:
        raise ValueError("ttl must be positive")
    start, end = port_range or _parse_range(os.environ.get("PORT_CHECKOUT_RANGE"))
    holder: Optional[int] = pid
    if holder is None and ttl is None:
        holder = os.getpid()
    now = datetime.now(timezone.utc)
    expires_at = _utc(now + timedelta(seconds=float(ttl))) if ttl is not None else None
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        data["leases"] = _sweep(data["leases"], host)
        remaining = []
        existing = None
        for lease in data["leases"]:
            if lease.get("name") == name and existing is None:
                existing = lease
                continue
            remaining.append(lease)
        if existing is not None:
            port = int(existing["port"])
            still_ours = _lease_alive(existing, host) or port_free(port, host)
            if still_ours:
                existing["pid"] = holder
                if expires_at is not None:
                    existing["expires_at"] = expires_at
                else:
                    existing.pop("expires_at", None)
                existing["checked_out_at"] = _utc(now)
                remaining.append(existing)
                data["leases"] = remaining
                _save(path, data)
                return port
            # Bound, holder dead: someone else took the fixed port. Reassign.
        data["leases"] = remaining
        mine = next(
            (item for item in data.get("reservations") or [] if item.get("name") == name),
            None,
        )
        if prefer is None and mine is not None:
            prefer = int(mine["port"])
        taken = {int(item["port"]) for item in data["leases"]}
        taken |= {
            int(item["port"])
            for item in data.get("reservations") or []
            if item.get("name") != name
        }
        candidates: list[int] = []
        if prefer is not None:
            candidates.append(int(prefer))
        candidates.extend(port for port in range(start, end + 1) if port != prefer)
        chosen = None
        for port in candidates:
            if port in taken:
                continue
            if not port_free(port, host):
                continue
            chosen = port
            break
        if chosen is None:
            raise RuntimeError(
                f"no free port in {start}-{end} for {name!r} "
                f"(taken={sorted(taken) or 'none'})"
            )
        lease_row: dict = {
            "name": name,
            "port": chosen,
            "pid": holder,
            "host": host,
            "prefer": prefer,
            "checked_out_at": _utc(now),
        }
        if expires_at is not None:
            lease_row["expires_at"] = expires_at
        data["leases"].append(lease_row)
        _save(path, data)
        return chosen


def next_free(
    *,
    prefer: Optional[int] = None,
    port_range: Optional[tuple[int, int]] = None,
    host: str = HOST,
) -> int:
    """Return the next free port in range without creating a lease."""
    if prefer is not None and not (1 <= int(prefer) <= 65535):
        raise ValueError(f"preferred port must be between 1 and 65535, got {prefer}")
    start, end = port_range or _parse_range(os.environ.get("PORT_CHECKOUT_RANGE"))
    leases = list_leases()
    reservations = list_reservations()
    taken = {int(item["port"]) for item in leases} | {
        int(item["port"]) for item in reservations
    }
    candidates: list[int] = []
    if prefer is not None:
        candidates.append(int(prefer))
    candidates.extend(port for port in range(start, end + 1) if port != prefer)
    for port in candidates:
        if port in taken:
            continue
        if port_free(port, host):
            return port
    raise RuntimeError(
        f"no free port in {start}-{end} (taken={sorted(taken) or 'none'})"
    )


def explain_port(port: int, host: str = HOST) -> dict:
    """Explain a port's blockers without sweeping or rewriting registry records."""
    port = int(port)
    if not (1 <= port <= 65535):
        raise ValueError(f"port must be between 1 and 65535, got {port}")
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        lease = next(
            (
                dict(item)
                for item in data["leases"]
                if int(item["port"]) == port and _lease_alive(item, host)
            ),
            None,
        )
        reservation = next(
            (dict(item) for item in data["reservations"] if int(item["port"]) == port),
            None,
        )
        bound = not port_free(port, host)
    reasons = []
    if bound:
        reasons.append("bound")
    if lease is not None:
        reasons.append("active_lease")
    if reservation is not None:
        reasons.append("reservation")
    name = (lease or reservation or {}).get("name")
    managed, default_owner = _default_owner(port)
    return {
        "port": port,
        "host": host,
        "free": not reasons,
        "bound": bound,
        "managed": managed,
        "owner": name or default_owner,
        "reasons": reasons or ["free"],
        "lease": lease,
        "reservation": reservation,
    }


def check_port(port: int, host: str = HOST) -> dict:
    """Inspect a single port's lease, reservation, and bind state."""
    port = int(port)
    if not (1 <= port <= 65535):
        raise ValueError(f"port must be between 1 and 65535, got {port}")
    leases = list_leases()
    reservations = list_reservations()
    catalog = catalog_by_name()
    lease = next((item for item in leases if int(item["port"]) == port), None)
    reservation = next((item for item in reservations if int(item["port"]) == port), None)
    bound = not port_free(port, host)
    name = (lease or reservation or {}).get("name")
    app = catalog.get(name) or {} if name else {}
    unit = user_unit_path(name, app) if name else None
    alive = bool(lease and _lease_alive(lease, host))
    managed, default_owner = _default_owner(port)
    return {
        "port": port,
        "host": host,
        "free": not bound and lease is None and reservation is None,
        "bound": bound,
        "managed": managed,
        "owner": name or default_owner,
        "leased": lease is not None,
        "enrolled": reservation is not None,
        "alive": alive,
        "name": name,
        "project": (reservation or app).get("project"),
        "pid": (lease or {}).get("pid"),
        "expires_at": (lease or {}).get("expires_at"),
        "unit": unit.name if unit else None,
        "url": f"http://{host}:{port}" if bound or name else None,
    }


def catalog_path() -> Path:
    override = os.environ.get("PORT_CHECKOUT_CATALOG")
    if override:
        return Path(override).expanduser()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    user_catalog = xdg / "port-checkout" / "catalog.json"
    if user_catalog.is_file():
        return user_catalog
    return Path(__file__).with_name("catalog.json")


def load_catalog() -> list[dict]:
    path = catalog_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("apps") or [])


def list_reservations() -> list[dict]:
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        return list(data.get("reservations") or [])


def reserve(
    name: str,
    prefer: int,
    *,
    project: str = "",
    kind: str = "web",
    note: str = "",
) -> dict:
    """Sticky enrollment. Survives process exit. Other names will not take this port."""
    name = name.strip()
    if not name:
        raise ValueError("reserve name is required")
    if not (1 <= int(prefer) <= 65535):
        raise ValueError(f"preferred port must be between 1 and 65535, got {prefer}")
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        reserved_ports = {
            int(item["port"])
            for item in data["reservations"]
            if item.get("name") != name
        }
        chosen = int(prefer)
        if chosen in reserved_ports:
            start, end = DEFAULT_RANGE
            relocated = None
            for port in range(start, end + 1):
                if port in reserved_ports:
                    continue
                relocated = port
                break
            if relocated is None:
                raise RuntimeError(f"could not reserve a port for {name!r}")
            chosen = relocated
        kept = [item for item in data["reservations"] if item.get("name") != name]
        row = {
            "name": name,
            "port": int(chosen),
            "prefer": int(prefer),
            "project": project,
            "kind": kind,
            "note": note,
            "enrolled_at": _utc(),
        }
        kept.append(row)
        data["reservations"] = kept
        _save(path, data)
        return row


def unreserve(name: str) -> Optional[int]:
    """Remove a sticky enrollment for `name`. Returns its port, or None."""
    name = name.strip()
    if not name:
        return None
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        removed: Optional[int] = None
        remaining = []
        for item in data.get("reservations") or []:
            if item.get("name") == name and removed is None:
                removed = int(item["port"])
                continue
            remaining.append(item)
        if removed is not None:
            data["reservations"] = remaining
            _save(path, data)
        return removed


def enroll_catalog() -> list[dict]:
    catalog = load_catalog()
    catalog_names = {str(app["name"]) for app in catalog if app.get("name")}
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        data["reservations"] = [
            item for item in data["reservations"] if item.get("name") not in catalog_names
        ]
        _save(path, data)
    enrolled = []
    for app in catalog:
        enrolled.append(
            reserve(
                str(app["name"]),
                int(app["prefer"]),
                project=str(app.get("project") or ""),
                kind=str(app.get("kind") or "web"),
                note=str(app.get("note") or ""),
            )
        )
    return enrolled


def catalog_by_name() -> dict[str, dict]:
    return {str(app["name"]): app for app in load_catalog() if app.get("name")}


def user_unit_dir() -> Path:
    override = os.environ.get("PORT_CHECKOUT_USER_UNIT_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "systemd" / "user"


def user_unit_path(name: str, app: Optional[dict] = None) -> Optional[Path]:
    app = app if app is not None else catalog_by_name().get(name) or {}
    unit_name = str(app.get("unit") or f"{name}.service")
    if not unit_name.endswith(".service"):
        unit_name = f"{unit_name}.service"
    if "/" in unit_name or ".." in unit_name:
        return None
    path = user_unit_dir() / unit_name
    return path if path.is_file() else None


def catalog_status(
    *,
    leases: Optional[list[dict]] = None,
    reservations: Optional[list[dict]] = None,
    bound_map: Optional[dict[int, bool]] = None,
) -> list[dict]:
    """One row per catalog app, with the live port if running else the sticky port."""
    leases_by_name: dict[str, dict] = {}
    for lease in (leases if leases is not None else list_leases()):
        name = lease.get("name")
        if name:
            leases_by_name[str(name)] = lease
    res_by_name = {
        str(item["name"]): item
        for item in (reservations if reservations is not None else list_reservations())
        if item.get("name")
    }
    rows = []
    for app in load_catalog():
        name = str(app["name"])
        lease = leases_by_name.get(name)
        res = res_by_name.get(name)
        unit = user_unit_path(name)
        if lease:
            port = int(lease["port"])
        elif res:
            port = int(res["port"])
        else:
            port = int(app["prefer"])
        if bound_map is not None and port in bound_map:
            bound = bound_map[port]
        else:
            bound = not port_free(port)
        alive = bool(lease and _lease_alive(lease, HOST)) or bound
        launchable = bool(app.get("start") or unit)
        stoppable = alive and bool(app.get("start") or unit)
        if _is_self(name, app.get("kind")):
            launchable = False
            stoppable = False
        rows.append(
            {
                "name": name,
                "port": port,
                "prefer": int(app.get("prefer") or port),
                "project": app.get("project"),
                "kind": app.get("kind"),
                "note": app.get("note") or None,
                "url": f"http://{HOST}:{port}",
                "bound": bound,
                "alive": alive,
                "launchable": launchable,
                "stoppable": stoppable,
                "pid": (lease or {}).get("pid"),
                "unit": unit.name if unit else None,
            }
        )
    return rows


def list_launches() -> list[dict]:
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        original = data.get("launches") or []
        kept = [
            item
            for item in original
            if _pid_alive(item.get("pid")) or _pid_alive(item.get("pgid"))
        ]
        if len(kept) != len(original):
            data["launches"] = kept
            _save(path, data)
        return list(kept)


def record_launch(row: dict) -> dict:
    name = str(row["name"]).strip()
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        kept = [item for item in data.get("launches") or [] if item.get("name") != name]
        kept.append(row)
        data["launches"] = kept
        _save(path, data)
        return row


def drop_launch(name: str) -> Optional[dict]:
    name = name.strip()
    path = registry_dir() / "registry.json"
    with _locked(path):
        data = _load(path)
        dropped = None
        remaining = []
        for item in data.get("launches") or []:
            if item.get("name") == name and dropped is None:
                dropped = item
                continue
            remaining.append(item)
        data["launches"] = remaining
        _save(path, data)
        return dropped


def directory(port_range: Optional[tuple[int, int]] = None) -> dict:
    """Enrolled apps + live leases + bound ports in the auto-assign pool."""
    start, end = port_range or _parse_range(os.environ.get("PORT_CHECKOUT_RANGE"))
    leases = list_leases()
    reservations = list_reservations()
    catalog = catalog_by_name()
    launches = {item.get("name"): item for item in list_launches()}
    lease_by_port = {int(item["port"]): item for item in leases}
    res_by_port = {int(item["port"]): item for item in reservations}
    ports = set(range(start, end + 1)) | set(res_by_port) | set(lease_by_port)
    rows = []
    bound_map: dict[int, bool] = {}
    for port in sorted(ports):
        lease = lease_by_port.get(port)
        reservation = res_by_port.get(port)
        bound = not port_free(port)
        bound_map[port] = bound
        name = (lease or reservation or {}).get("name")
        app = catalog.get(name) or {}
        unit = user_unit_path(name, app) if name else None
        alive = bool(lease and _lease_alive(lease, HOST) and (lease.get("pid") or bound))
        is_self = _is_self(name, app.get("kind")) or _is_self(name, (lease or reservation or {}).get("kind"))
        launchable = bool(app.get("start") or unit) and not is_self
        stoppable = bool(name) and not is_self and (alive or bound) and bool(app.get("start") or unit)
        managed, default_owner = _default_owner(port, (start, end))
        rows.append(
            {
                "port": port,
                "bound": bound,
                "free": not bound and name is None,
                "managed": managed,
                "owner": name or default_owner,
                "leased": lease is not None,
                "enrolled": reservation is not None,
                "name": name,
                "project": (reservation or app).get("project"),
                "kind": (reservation or app).get("kind"),
                "note": (reservation or app).get("note") or None,
                "pid": (lease or launches.get(name) or {}).get("pid"),
                "expires_at": (lease or {}).get("expires_at"),
                "alive": alive,
                "unit": unit.name if unit else None,
                "prefer": (reservation or lease or app).get("prefer"),
                "checked_out_at": (lease or reservation or {}).get("checked_out_at")
                or (reservation or {}).get("enrolled_at"),
                "url": f"http://127.0.0.1:{port}" if bound or name else None,
                "launchable": launchable,
                "stoppable": stoppable,
            }
        )
    return {
        "host": HOST,
        "range": [start, end],
        "default_owner": DEFAULT_OWNER,
        "leases": len(leases),
        "enrolled": len(reservations),
        "bound": sum(1 for row in rows if row["bound"]),
        "rows": rows,
        "apps": catalog_status(
            leases=leases,
            reservations=reservations,
            bound_map=bound_map,
        ),
    }


def doctor() -> dict:
    """Single-call suite health summary: port bind, systemd user unit, and tailscale serve."""
    import re
    import subprocess

    apps = catalog_status()
    ts_ports: set[int] = set()
    try:
        ts_proc = subprocess.run(
            ["tailscale", "serve", "status"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if ts_proc.returncode == 0:
            for match in re.finditer(r":(\d+)\b", ts_proc.stdout):
                ts_ports.add(int(match.group(1)))
    except (OSError, subprocess.SubprocessError):
        pass

    catalog = catalog_by_name()
    results = []
    unhealthy = 0
    for row in apps:
        app = dict(row)
        source = catalog.get(str(app.get("name") or "")) or {}
        if not app.get("start"):
            app["start"] = source.get("start")
        unit = app.get("unit")
        unit_state = None
        if unit:
            try:
                u_proc = subprocess.run(
                    ["systemctl", "--user", "is-active", unit],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                unit_state = (u_proc.stdout or "").strip() or f"exit-{u_proc.returncode}"
            except (OSError, subprocess.SubprocessError):
                unit_state = "unknown"
        ok = (
            True
            if (not app.get("start") and unit is None and app.get("kind") != "directory")
            else (bool(app.get("bound")) and unit_state in (None, "active"))
        )
        if not ok:
            unhealthy += 1
        results.append(
            {
                "name": app["name"],
                "port": app["port"],
                "bound": app["bound"],
                "unit": unit,
                "unit_state": unit_state,
                "tailscale_serve": app["port"] in ts_ports,
                "ok": ok,
                "url": app["url"],
            }
        )
    return {
        "ok": unhealthy == 0,
        "total": len(results),
        "healthy": len(results) - unhealthy,
        "unhealthy": unhealthy,
        "apps": results,
    }


_GENERIC_PROCS = {
    "python",
    "python3",
    "node",
    "mainthread",
    "java",
    "ruby",
    "go",
    "uvicorn",
    "gunicorn",
    "ttyd",
}


def _listening_ports(start: int, end: int) -> dict[int, dict]:
    """Return {port: {'process': str|None, 'pid': int|None}} for TCP listeners in [start, end]."""
    import re
    import subprocess

    found: dict[int, dict] = {}
    try:
        proc = subprocess.run(
            ["ss", "-ltnp"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if not line.startswith("LISTEN"):
                    continue
                parts = line.split()
                if len(parts) < 4:
                    continue
                local_addr = parts[3]
                match = re.search(r":(\d+)$", local_addr)
                if not match:
                    continue
                port = int(match.group(1))
                if not (start <= port <= end):
                    continue
                proc_name = None
                pid = None
                pm = re.search(r'\("([^"]+)",pid=(\d+)', line)
                if pm:
                    proc_name = pm.group(1)
                    pid = int(pm.group(2))
                prev = found.get(port)
                if prev is None or (prev.get("pid") is None and pid is not None):
                    found[port] = {"process": proc_name, "pid": pid}
            return found
    except (OSError, subprocess.SubprocessError):
        pass

    for port in range(start, end + 1):
        if not port_free(port):
            found[port] = {"process": None, "pid": None}
    return found


def _tailscale_serve_ports(start: int, end: int) -> set[int]:
    """Return backend proxy ports in [start, end] from `tailscale serve status`."""
    import re
    import subprocess

    ports: set[int] = set()
    try:
        proc = subprocess.run(
            ["tailscale", "serve", "status"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            for match in re.finditer(r"https?://(?:127\.0\.0\.1|localhost):(\d+)\b", proc.stdout):
                port = int(match.group(1))
                if start <= port <= end:
                    ports.add(port)
    except (OSError, subprocess.SubprocessError):
        pass
    return ports


def _systemd_unit_ports(start: int, end: int) -> dict[int, list[str]]:
    """Return {port: [unit_name, ...]} from user systemd unit ExecStart lines."""
    import re

    patterns = (
        re.compile(r"ExecStart=.*?(?:--port[=\s]+|-p\s+)(\d{4,5})\b"),
        re.compile(r"ExecStart=.*?\bhttp\.server\s+(?:--bind\s+\S+\s+|-b\s+\S+\s+)?(\d{4,5})\b"),
        re.compile(r"ExecStart=.*?(?:127\.0\.0\.1|0\.0\.0\.0|localhost):(\d{4,5})\b"),
    )
    found: dict[int, list[str]] = {}
    unit_dir = user_unit_dir()
    if not unit_dir.is_dir():
        return found
    for path in sorted(unit_dir.glob("*.service")):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pat in patterns:
            for match in pat.finditer(text):
                port = int(match.group(1))
                if start <= port <= end:
                    found.setdefault(port, [])
                    if path.name not in found[port]:
                        found[port].append(path.name)
    return found


def _suggest_rogue_name(port: int, process: Optional[str], units: list[str]) -> str:
    import re

    if units:
        stem = units[0].removesuffix(".service")
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-").lower()
        if clean:
            return clean
    if process and process.lower() not in _GENERIC_PROCS:
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", process).strip("-").lower()
        if clean:
            return clean
    return f"rogue-{port}"


def audit(
    port_range: Optional[tuple[int, int]] = None,
    *,
    register_rogues: bool = False,
) -> dict:
    """Audit managed range for unregistered listeners, systemd units, and tailscale serve backends."""
    start, end = port_range or managed_range()
    leases = list_leases()
    reservations = list_reservations()
    registered_ports = {int(item["port"]) for item in leases} | {
        int(item["port"]) for item in reservations
    }
    used_names = {item["name"]: int(item["port"]) for item in reservations if item.get("name")}
    for item in leases:
        if item.get("name"):
            used_names.setdefault(item["name"], int(item["port"]))

    listeners = _listening_ports(start, end)
    ts_ports = _tailscale_serve_ports(start, end)
    unit_ports = _systemd_unit_ports(start, end)

    observed = sorted(set(listeners) | ts_ports | set(unit_ports))
    rogue: list[dict] = []
    registered: list[dict] = []

    for port in observed:
        if port in registered_ports:
            continue
        info = listeners.get(port) or {}
        units = unit_ports.get(port) or []
        sources: list[str] = []
        if port in listeners:
            sources.append("listener")
        if units:
            sources.append("systemd")
        if port in ts_ports:
            sources.append("tailscale_serve")
        name = _suggest_rogue_name(port, info.get("process"), units)
        if name in used_names and used_names[name] != port:
            name = f"{name}-{port}"
        entry = {
            "port": port,
            "owner": DEFAULT_OWNER,
            "sources": sources,
            "process": info.get("process"),
            "pid": info.get("pid"),
            "units": units,
            "suggested_name": name,
        }
        rogue.append(entry)

        if register_rogues:
            detail = f"Auto-registered rogue port ({', '.join(sources)})"
            if units:
                detail += f" unit={units[0]}"
            elif info.get("process"):
                detail += f" proc={info['process']}"
            row = reserve(
                name,
                port,
                project="audit",
                kind="rogue",
                note=detail,
            )
            used_names[name] = port
            registered_ports.add(port)
            registered.append(row)

    remaining = 0 if register_rogues else len(rogue)
    return {
        "ok": remaining == 0,
        "range": [start, end],
        "default_owner": DEFAULT_OWNER,
        "observed_count": len(observed),
        "rogue_count": len(rogue),
        "rogue": rogue,
        "registered": registered,
    }
