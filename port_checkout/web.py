"""Local directory UI: who holds which port."""

from __future__ import annotations

import json
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from port_checkout.launch import LaunchError, start, stop
from port_checkout.registry import (
    HOST,
    check_port,
    checkout,
    directory,
    doctor,
    next_free,
    release,
    reserve,
    unreserve,
)

STATIC = Path(__file__).with_name("static")
DIRECTORY_NAME = "port-checkout"
DIRECTORY_PREFER = 8700
DEFAULT_WEB_TTL = 300.0
MAX_BODY_BYTES = 65536
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _header_hostname(value: str) -> str | None:
    """Hostname from an Origin or Host header, or None if it cannot be parsed."""
    text = value.strip()
    if not text:
        return None
    try:
        parsed = urlparse(text if "://" in text else f"//{text}")
        host = parsed.hostname
    except ValueError:
        return None
    return host.lower() if host else None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> tuple[dict | None, int]:
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_len)
        except ValueError:
            return None, 400
        if length < 0:
            return None, 400
        if length > MAX_BODY_BYTES:
            return None, 413
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, 400
        if not isinstance(payload, dict):
            return None, 400
        return payload, 200

    def _cross_origin_post(self) -> bool:
        """True when a browser Origin or a non-loopback Host must be rejected.

        Clients that omit Origin (curl, the CLI, urllib) are unchanged. When
        this server is bound to 127.0.0.1, a Host outside the loopback set is
        the same class of cross-site POST (DNS rebinding / forged Host).
        """
        origin = self.headers.get("Origin")
        if origin is not None and _header_hostname(origin) not in _LOOPBACK_HOSTS:
            return True
        address = getattr(self.server, "server_address", None)
        server_host = address[0] if isinstance(address, tuple) and address else ""
        if server_host == "127.0.0.1":
            host_header = self.headers.get("Host")
            if host_header is not None and _header_hostname(host_header) not in _LOOPBACK_HOSTS:
                return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self._json({"ok": True, "service": DIRECTORY_NAME})
            return
        if parsed.path == "/api/directory":
            self._json(directory())
            return
        if parsed.path == "/api/doctor":
            self._json(doctor())
            return
        if parsed.path == "/api/check":
            qs = parse_qs(parsed.query)
            raw_port = (qs.get("port") or [""])[0]
            try:
                port = int(raw_port)
                self._json(check_port(port))
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc) or "valid port query param required"}, 400)
            return
        if parsed.path == "/api/next":
            qs = parse_qs(parsed.query)
            raw_prefer = (qs.get("prefer") or [""])[0]
            try:
                prefer = int(raw_prefer) if raw_prefer else None
                port = next_free(prefer=prefer)
                self._json({"port": port, "url": f"http://{HOST}:{port}"})
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
            except RuntimeError as exc:
                self._json({"error": str(exc)}, 409)
            return
        if parsed.path in {"/", "/index.html"}:
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if self._cross_origin_post():
            self._json({"error": "cross-origin POST forbidden"}, 403)
            return
        payload, err_status = self._read_json()
        if payload is None:
            msg = "request body too large" if err_status == 413 else "invalid JSON"
            self._json({"error": msg}, err_status)
            return
        parsed = urlparse(self.path)

        if parsed.path == "/api/release":
            name = str(payload.get("name") or "").strip()
            if not name:
                self._json({"error": "name required"}, 400)
                return
            port = release(name)
            if port is None:
                self._json({"error": "no lease"}, 404)
                return
            self._json({"released": name, "port": port})
            return

        if parsed.path == "/api/checkout":
            name = str(payload.get("name") or "").strip()
            if not name:
                self._json({"error": "name required"}, 400)
                return
            raw_prefer = payload.get("prefer")
            raw_ttl = payload.get("ttl")
            try:
                prefer = int(raw_prefer) if raw_prefer not in (None, "") else None
                ttl = float(raw_ttl) if raw_ttl not in (None, "") else DEFAULT_WEB_TTL
                port = checkout(name, prefer=prefer, pid=None, ttl=ttl)
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            except RuntimeError as exc:
                self._json({"error": str(exc)}, 409)
                return
            self._json(
                {
                    "name": name,
                    "port": port,
                    "ttl": ttl,
                    "url": f"http://{HOST}:{port}",
                }
            )
            return

        if parsed.path == "/api/reserve":
            name = str(payload.get("name") or "").strip()
            raw_port = payload.get("port", payload.get("prefer"))
            if not name or raw_port in (None, ""):
                self._json({"error": "name and port required"}, 400)
                return
            try:
                row = reserve(
                    name,
                    int(raw_port),
                    project=str(payload.get("project") or ""),
                    kind=str(payload.get("kind") or "web"),
                    note=str(payload.get("note") or ""),
                )
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            except RuntimeError as exc:
                self._json({"error": str(exc)}, 409)
                return
            self._json(row)
            return

        if parsed.path == "/api/unreserve":
            name = str(payload.get("name") or "").strip()
            if not name:
                self._json({"error": "name required"}, 400)
                return
            port = unreserve(name)
            if port is None:
                self._json({"error": "no reservation"}, 404)
                return
            self._json({"unreserved": name, "port": port})
            return

        if parsed.path in {"/api/start", "/api/stop"}:
            name = str(payload.get("name") or "").strip()
            if not name:
                self._json({"error": "name required"}, 400)
                return
            try:
                if parsed.path == "/api/start":
                    self._json(start(name))
                else:
                    self._json(stop(name))
            except LaunchError as exc:
                body = {"error": str(exc)}
                if exc.log_tail:
                    body["log"] = exc.log_tail
                self._json(body, exc.status)
            return

        self._json({"error": "not found"}, 404)


def serve(host: str = HOST, port: int | None = None) -> None:
    bound = port or checkout(DIRECTORY_NAME, prefer=DIRECTORY_PREFER)
    httpd = ThreadingHTTPServer((host, bound), Handler)
    from port_checkout.hint import print_hint

    print(f"port-checkout: http://{host}:{bound}", flush=True)
    print_hint()
    httpd.serve_forever()
