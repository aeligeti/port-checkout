#!/usr/bin/env python3
"""Antigravity PreToolUse hook: enforce port-checkout before binding/registering ports.

Checks:
  - run_command: server start commands & `tailscale serve` with literal ports
  - write_file / edit_file: ~/.config/systemd/user/*.service units with literal ports

Allows a port if it already has an active lease or sticky reservation in port-checkout.
Denies unregistered literal ports with actionable checkout/reserve instructions.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

SERVER_PORT_PATTERNS = [
    # python -m http.server 8080 (optional --bind)
    re.compile(r"\bhttp\.server\s+(?:--bind\s+\S+\s+|-b\s+\S+\s+)?(\d{4,5})\b"),
    # uvicorn / gunicorn / flask / fastapi / vite / next / astro / etc. --port 8799
    re.compile(
        r"\b(?:uvicorn|gunicorn|flask|fastapi|vite|next|nuxt|astro|streamlit|gradio|"
        r"webpack|http-server|serve|dev|start|preview)\b[^\n;&|]*?(?:--port[=\s]+|-p\s+)(\d{4,5})\b"
    ),
    # gunicorn -b 127.0.0.1:8799 / --bind 0.0.0.0:8799
    re.compile(
        r"\bgunicorn\b[^\n;&|]*?(?:--bind[=\s]+|-b\s+)(?:\d+\.\d+\.\d+\.\d+|localhost|\[::\]):(\d{4,5})\b"
    ),
    # tailscale serve ... http://127.0.0.1:8799 or bare port
    re.compile(
        r"\btailscale\s+serve\b(?![^\n;&|]*\b(?:status|reset|off)\b)[^\n;&|]*?(?:127\.0\.0\.1:|localhost:)(\d{4,5})\b"
    ),
    re.compile(
        r"\btailscale\s+serve\b(?![^\n;&|]*\b(?:status|reset|off)\b)(?:[^\n;&|]*?\s)--bg\s+(?:https?://[^\s:]+:)?(\d{4,5})\b"
    ),
]

SYSTEMD_PORT_PATTERNS = [
    re.compile(r"ExecStart=.*?(?:--port[=\s]+|-p\s+)(\d{4,5})\b"),
    re.compile(r"ExecStart=.*?\bhttp\.server\s+(?:--bind\s+\S+\s+|-b\s+\S+\s+)?(\d{4,5})\b"),
    re.compile(r"ExecStart=.*?(?:127\.0\.0\.1|0\.0\.0\.0|localhost):(\d{4,5})\b"),
]

OPT_OUT_MARKERS = ("port-checkout", "resolve_port", "$PORT", "${PORT}")


def _allow() -> None:
    print(json.dumps({"decision": "allow"}))


def _deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}))


def _extract_ports(text: str, patterns: list[re.Pattern[str]]) -> list[int]:
    ports: set[int] = set()
    for pat in patterns:
        for match in pat.finditer(text):
            try:
                p = int(match.group(1))
            except (ValueError, IndexError):
                continue
            if 1024 <= p <= 65535:
                ports.add(p)
    return sorted(ports)


def _is_registered(port: int) -> tuple[bool, str]:
    """Return (registered, detail) using `port-checkout explain <port> --json`."""
    try:
        proc = subprocess.run(
            ["port-checkout", "explain", str(port), "--json"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except Exception:
        # Fail open if port-checkout is unavailable
        return True, "port-checkout unavailable"

    if proc.returncode != 0 or not proc.stdout.strip():
        return True, "explain failed"

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return True, "invalid json"

    if data.get("lease") or data.get("reservation"):
        return True, "registered"
    return False, "unregistered"


def _usage_instructions(ports: list[int], *, context: str) -> str:
    p = ports[0]
    joined = ", ".join(str(x) for x in ports)
    return (
        f"Port(s) {joined} are managed by port-directory (default pool 8600-8999) and are not "
        f"registered for this {context}.\n\n"
        f"How to use port-checkout instead:\n"
        f"  1. Inspect active ports:  port-checkout list\n"
        f"  2. Temporary server:      PORT=$(port-checkout checkout <service-name> --prefer {p} -q)\n"
        f"     (then start your server with --port \"$PORT\")\n"
        f"  3. Permanent service:     port-checkout reserve <service-name> {p} --project <project> --note \"<desc>\"\n"
        f"  4. Python app:            from port_checkout import resolve_port; port = resolve_port(\"<service-name>\", prefer={p})\n"
        f"  5. Directory UI:          http://127.0.0.1:8700\n\n"
        f"Register or check out the port first, then retry."
    )


def _check_command(args: dict) -> None:
    cmd = str(args.get("CommandLine") or "")
    if not cmd or any(m in cmd for m in OPT_OUT_MARKERS):
        _allow()
        return

    ports = _extract_ports(cmd, SERVER_PORT_PATTERNS)
    if not ports:
        _allow()
        return

    unregistered = [p for p in ports if not _is_registered(p)[0]]
    if not unregistered:
        _allow()
        return

    _deny(_usage_instructions(unregistered, context="command"))


def _check_systemd_write(args: dict) -> None:
    path = str(args.get("Path") or "")
    if not re.search(r"/\.config/systemd/user/[^/]+\.service$", path):
        _allow()
        return

    chunks: list[str] = []
    if "Content" in args and args["Content"]:
        chunks.append(str(args["Content"]))
    if "Replacement" in args and args["Replacement"]:
        chunks.append(str(args["Replacement"]))
    for edit in args.get("Edits") or []:
        if isinstance(edit, dict) and edit.get("Replacement"):
            chunks.append(str(edit["Replacement"]))

    text = "\n".join(chunks)
    if not text or any(m in text for m in OPT_OUT_MARKERS):
        _allow()
        return

    ports = _extract_ports(text, SYSTEMD_PORT_PATTERNS)
    if not ports:
        _allow()
        return

    unregistered = [p for p in ports if not _is_registered(p)[0]]
    if not unregistered:
        _allow()
        return

    _deny(_usage_instructions(unregistered, context=f"systemd unit ({path})"))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        _allow()
        return 0

    tool_call = payload.get("toolCall") or {}
    name = tool_call.get("name") or ""
    args = tool_call.get("args") or {}

    if name == "run_command":
        _check_command(args)
    elif name in ("write_file", "edit_file"):
        _check_systemd_write(args)
    else:
        _allow()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
