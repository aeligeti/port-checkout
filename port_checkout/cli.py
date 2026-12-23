"""CLI: port-checkout checkout|release|reserve|unreserve|list|which|check|explain|next|directory|ui|enroll|start|stop|install."""

from __future__ import annotations

import argparse
import json
import sys

from port_checkout.hint import hint_text, is_quiet, print_hint
from port_checkout.launch import LaunchError
from port_checkout.registry import (
    DEFAULT_RANGE,
    HOST,
    audit,
    check_port,
    checkout,
    directory,
    doctor,
    enroll_catalog,
    explain_port,
    next_free,
    release,
    reserve,
    unreserve,
    which,
)

DEFAULT_CLI_TTL = 300.0


def _row_status(row: dict) -> str:
    if row.get("alive"):
        return "running"
    if row.get("bound") and row.get("name"):
        return "active (systemd)" if row.get("unit") else "active"
    if row.get("leased"):
        return "leased"
    if row.get("enrolled"):
        return "enrolled"
    if row.get("bound"):
        return "bound (unregistered)"
    return "free"


def _emit_error(message: str, *, as_json: bool, log_tail: str = "") -> int:
    if as_json:
        payload: dict[str, object] = {"error": message}
        if log_tail:
            payload["log"] = log_tail
        print(json.dumps(payload))
    else:
        print(f"error: {message}", file=sys.stderr)
        if log_tail:
            print(log_tail, file=sys.stderr)
    return 1


def _format_explain(info: dict) -> list[str]:
    port = info["port"]
    if info["free"]:
        return [f"{port} free"]

    lines = [f"{port} unavailable"]
    host = info.get("host") or HOST
    lease = info.get("lease")
    reservation = info.get("reservation")

    for reason in info.get("reasons") or []:
        if reason == "bound":
            lines.append(f"  bound: socket bound on {host} (unknown owner)")
        elif reason == "active_lease":
            row = lease if isinstance(lease, dict) else {}
            name = row.get("name") or "unknown"
            pid = row.get("pid")
            owner = f"pid {pid}" if pid else "unknown owner"
            expiry = row.get("expires_at") or "no recorded expiry"
            lines.append(
                f"  active_lease: service={name}, owner={owner}, expiry={expiry}"
            )
        elif reason == "reservation":
            row = reservation if isinstance(reservation, dict) else {}
            name = row.get("name") or "unknown"
            parts = [f"service={name}"]
            if row.get("project"):
                parts.append(f"project={row['project']}")
            if row.get("note"):
                parts.append(f"note={row['note']}")
            if row.get("expires_at"):
                parts.append(f"expiry={row['expires_at']}")
            lines.append(f"  reservation: {', '.join(parts)}")
        else:
            lines.append(f"  {reason}")
    return lines


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Suppress stderr hints",
    )

    parser = argparse.ArgumentParser(
        prog="port-checkout",
        description="Checkout localhost ports in order so agents and apps do not collide.",
        epilog=hint_text(),
        parents=[common],
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    take = sub.add_parser(
        "checkout",
        parents=[common],
        help="Lease the next free port (or reuse this name's lease)",
    )
    take.add_argument("name", help="Stable service name, e.g. my-app")
    take.add_argument("--prefer", type=int, default=None, help="Try this port first")
    take.add_argument(
        "--pid",
        type=int,
        default=None,
        help="Bind lease lifetime to this PID instead of a grace TTL",
    )
    take.add_argument(
        "--ttl",
        type=float,
        default=None,
        help=f"Grace window in seconds before an unbound lease expires (default: {int(DEFAULT_CLI_TTL)})",
    )
    take.add_argument("--json", action="store_true", help="Print a JSON object")

    drop = sub.add_parser("release", parents=[common], help="Drop the lease for a name")
    drop.add_argument("name")
    drop.add_argument("--json", action="store_true", help="Print a JSON object")

    res = sub.add_parser(
        "reserve",
        parents=[common],
        help="Create or update a sticky reservation that survives process exit",
    )
    res.add_argument("name", help="Stable service name")
    res.add_argument("port", type=int, help="Preferred sticky port")
    res.add_argument("--project", default="", help="Project name")
    res.add_argument("--kind", default="web", help="Service kind (default: web)")
    res.add_argument("--note", default="", help="Short description")
    res.add_argument("--json", action="store_true", help="Print a JSON object")

    unres = sub.add_parser(
        "unreserve",
        parents=[common],
        help="Remove a sticky reservation for a name",
    )
    unres.add_argument("name")
    unres.add_argument("--json", action="store_true", help="Print a JSON object")

    ls = sub.add_parser(
        "list",
        parents=[common],
        help="Show enrolled apps, active leases, and live bound ports in the pool",
    )
    ls.add_argument("--json", action="store_true", help="Print JSON")

    lookup = sub.add_parser(
        "which",
        parents=[common],
        help="Print the port held or reserved by a name, if any",
    )
    lookup.add_argument("name")
    lookup.add_argument("--json", action="store_true", help="Print a JSON object")

    chk = sub.add_parser(
        "check",
        parents=[common],
        help="Inspect a single port (exit 0 if free, 1 if occupied or reserved)",
    )
    chk.add_argument("port", type=int)
    chk.add_argument("--json", action="store_true", help="Print a JSON object")

    exp = sub.add_parser(
        "explain",
        parents=[common],
        help="Explain why a port is free or unavailable",
    )
    exp.add_argument("port", type=int)
    exp.add_argument("--json", action="store_true", help="Print a JSON object")

    nxt = sub.add_parser(
        "next",
        parents=[common],
        help="Print the next free port in the pool without taking a lease",
    )
    nxt.add_argument("--prefer", type=int, default=None, help="Try this port first")
    nxt.add_argument("--json", action="store_true", help="Print a JSON object")

    sub.add_parser("directory", parents=[common], help="Print the full pool map as JSON")

    doc = sub.add_parser(
        "doctor",
        parents=[common],
        help="Check health of all catalogued apps (port bind, systemd unit, tailscale serve)",
    )
    doc.add_argument("--json", action="store_true", help="Print JSON")

    aud = sub.add_parser(
        "audit",
        parents=[common],
        help="Find unregistered (rogue) ports in the managed range",
    )
    aud.add_argument(
        "--register",
        action="store_true",
        help="Reserve any rogue ports found in the managed range",
    )
    aud.add_argument("--json", action="store_true", help="Print JSON")

    ui = sub.add_parser("ui", parents=[common], help="Run the local directory UI")
    ui.add_argument("--host", default=HOST, help=f"Bind host (default: {HOST})")
    ui.add_argument("--port", type=int, default=None, help="Bind port (default: 8700)")

    enr = sub.add_parser(
        "enroll",
        parents=[common],
        help="Reserve catalog ports for all known apps",
    )
    enr.add_argument("--json", action="store_true", help="Print JSON")

    run = sub.add_parser(
        "start",
        parents=[common],
        help="Launch a catalogued app on its sticky port",
    )
    run.add_argument("name")
    run.add_argument("--json", action="store_true", help="Print a JSON object")

    halt = sub.add_parser(
        "stop",
        parents=[common],
        help="Stop a running catalogued app",
    )
    halt.add_argument("name")
    halt.add_argument("--json", action="store_true", help="Print a JSON object")

    inst = sub.add_parser(
        "install",
        parents=[common],
        help="Put port-checkout on PATH and make it importable",
    )
    inst.add_argument("--json", action="store_true", help="Print JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False)) or args.cmd == "directory"
    quiet = bool(getattr(args, "quiet", False)) or as_json or is_quiet()
    if not quiet:
        print_hint()

    try:
        if args.cmd == "checkout":
            ttl = args.ttl
            if args.pid is None and ttl is None:
                ttl = DEFAULT_CLI_TTL
            port = checkout(args.name, prefer=args.prefer, pid=args.pid, ttl=ttl)
            url = f"http://{HOST}:{port}"
            if as_json:
                payload: dict[str, object] = {
                    "name": args.name,
                    "port": port,
                    "url": url,
                }
                if args.pid is not None:
                    payload["pid"] = args.pid
                if ttl is not None:
                    payload["ttl"] = ttl
                print(json.dumps(payload))
            else:
                print(port)
                if not quiet:
                    print(url, file=sys.stderr)
            return 0

        if args.cmd == "release":
            port = release(args.name)
            if port is None:
                return _emit_error(f"no lease for {args.name}", as_json=as_json)
            if as_json:
                print(json.dumps({"released": args.name, "port": port}))
            else:
                print(port)
            return 0

        if args.cmd == "reserve":
            row = reserve(
                args.name,
                args.port,
                project=args.project,
                kind=args.kind,
                note=args.note,
            )
            if as_json:
                print(json.dumps(row))
            else:
                print(row["port"])
            return 0

        if args.cmd == "unreserve":
            port = unreserve(args.name)
            if port is None:
                return _emit_error(f"no reservation for {args.name}", as_json=as_json)
            if as_json:
                print(json.dumps({"unreserved": args.name, "port": port}))
            else:
                print(port)
            return 0

        if args.cmd == "which":
            port = which(args.name)
            if port is None:
                return _emit_error(f"no port for {args.name}", as_json=as_json)
            if as_json:
                print(
                    json.dumps(
                        {
                            "name": args.name,
                            "port": port,
                            "url": f"http://{HOST}:{port}",
                        }
                    )
                )
            else:
                print(port)
            return 0

        if args.cmd == "check":
            info = check_port(args.port)
            if as_json:
                print(json.dumps(info))
            else:
                if info["free"]:
                    print(f"{info['port']} free")
                else:
                    label = info["name"] or "unregistered"
                    print(f"{info['port']} in-use ({label})")
            return 0 if info["free"] else 1

        if args.cmd == "explain":
            info = explain_port(args.port)
            if as_json:
                print(json.dumps(info))
            else:
                for line in _format_explain(info):
                    print(line)
            return 0

        if args.cmd == "next":
            port = next_free(prefer=args.prefer)
            if as_json:
                print(
                    json.dumps(
                        {
                            "port": port,
                            "url": f"http://{HOST}:{port}",
                            "range": list(DEFAULT_RANGE),
                        }
                    )
                )
            else:
                print(port)
            return 0

        if args.cmd == "list":
            data = directory()
            active_rows = [
                row
                for row in data["rows"]
                if row["bound"] or row["enrolled"] or row["leased"]
            ]
            if as_json:
                out = [
                    {**row, "status": _row_status(row)}
                    for row in active_rows
                ]
                print(json.dumps(out, indent=2))
                return 0
            if not active_rows:
                print("nothing enrolled")
                return 0
            print(f"{'PORT':<8}{'NAME':<32}{'PID':<10}STATUS")
            for row in active_rows:
                name = row.get("name") or "-"
                pid = row.get("pid") or "-"
                print(f"{row['port']:<8}{name:<32}{str(pid):<10}{_row_status(row)}")
            return 0

        if args.cmd == "directory":
            print(json.dumps(directory(), indent=2))
            return 0

        if args.cmd == "audit":
            report = audit(register_rogues=bool(args.register))
            if as_json:
                print(json.dumps(report, indent=2))
            elif not report["rogue"]:
                start, end = report["range"]
                print(f"audit ok: no rogue ports in {start}-{end}")
            else:
                print(f"{'PORT':<8}{'SUGGESTED':<24}{'SOURCES':<26}DETAIL")
                for row in report["rogue"]:
                    detail = (
                        row["units"][0]
                        if row["units"]
                        else (row["process"] or "-")
                    )
                    print(
                        f"{row['port']:<8}{row['suggested_name']:<24}"
                        f"{','.join(row['sources']):<26}{detail}"
                    )
                if args.register and report["registered"]:
                    print(f"registered {len(report['registered'])} rogue port(s)")
            return 0 if report["ok"] else 1

        if args.cmd == "doctor":
            report = doctor()
            if as_json:
                print(json.dumps(report, indent=2))
            else:
                print(f"{'PORT':<8}{'NAME':<24}{'BOUND':<8}{'UNIT':<12}{'TS':<6}OK")
                for row in report["apps"]:
                    print(
                        f"{row['port']:<8}{row['name']:<24}"
                        f"{'yes' if row['bound'] else 'no':<8}"
                        f"{(row['unit_state'] or '-'):<12}"
                        f"{'yes' if row['tailscale_serve'] else 'no':<6}"
                        f"{'ok' if row['ok'] else 'FAIL'}"
                    )
            return 0 if report["ok"] else 1

        if args.cmd == "ui":
            from port_checkout.web import serve

            serve(host=args.host, port=args.port)
            return 0

        if args.cmd == "enroll":
            rows = enroll_catalog()
            if as_json:
                print(json.dumps(rows, indent=2))
                return 0
            print(f"{'PORT':<8}{'NAME':<36}PROJECT")
            for row in sorted(rows, key=lambda item: int(item["port"])):
                print(f"{row['port']:<8}{row['name']:<36}{row.get('project') or ''}")
            if not quiet:
                print(f"enrolled {len(rows)} apps", file=sys.stderr)
            return 0

        if args.cmd in {"start", "stop"}:
            from port_checkout.launch import start, stop

            result = start(args.name) if args.cmd == "start" else stop(args.name)
            if as_json:
                print(json.dumps(result))
            elif args.cmd == "start":
                print(result["port"])
                if not quiet:
                    print(result["url"], file=sys.stderr)
            else:
                print(result["port"])
                if not quiet:
                    print(f"stopped {result['name']}", file=sys.stderr)
            return 0

        if args.cmd == "install":
            from port_checkout.install import install

            paths = install()
            if as_json:
                print(json.dumps({"installed": paths}))
            else:
                for path in paths:
                    print(path)
                if not quiet:
                    print(
                        "port-checkout is on PATH and importable as: from port_checkout import resolve_port",
                        file=sys.stderr,
                    )
            return 0

    except LaunchError as exc:
        return _emit_error(str(exc), as_json=as_json, log_tail=exc.log_tail)
    except (ValueError, RuntimeError) as exc:
        return _emit_error(str(exc), as_json=as_json)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
