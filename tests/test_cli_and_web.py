import json
import socket
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from port_checkout.cli import main
from port_checkout.registry import (
    check_port,
    checkout,
    doctor,
    list_leases,
    next_free,
    port_free,
    reserve,
    unreserve,
    user_unit_path,
)
from port_checkout.web import Handler


def _setup_env(monkeypatch, tmp_path: Path, port_range: str = "18800-18810") -> Path:
    reg = tmp_path / "reg"
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(reg))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", port_range)
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    monkeypatch.setenv("PORT_CHECKOUT_USER_UNIT_DIR", str(units))
    catalog = tmp_path / "catalog.json"
    catalog.write_text('{"apps":[]}', encoding="utf-8")
    monkeypatch.setenv("PORT_CHECKOUT_CATALOG", str(catalog))
    return reg


def test_ttl_lease_survives_without_pid_and_expires_when_unbound(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18800-18805")
    port = checkout("agent-a", ttl=1.2)
    assert port == 18800
    leases = list_leases()
    assert len(leases) == 1
    assert leases[0]["pid"] is None
    assert leases[0]["expires_at"]
    # Second agent gets the next port while TTL is active
    port2 = checkout("agent-b", ttl=30)
    assert port2 == 18801
    # After TTL expires and port is still unbound, lease is swept
    time.sleep(1.3)
    names = {item["name"] for item in list_leases()}
    assert "agent-a" not in names
    assert "agent-b" in names


def test_ttl_lease_stays_alive_while_port_bound(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18810-18815")
    port = checkout("bound-agent", ttl=0.2)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    try:
        time.sleep(0.3)
        names = {item["name"] for item in list_leases()}
        assert "bound-agent" in names
    finally:
        sock.close()


def test_list_leases_does_not_rewrite_registry_when_unchanged(tmp_path: Path, monkeypatch):
    reg = _setup_env(monkeypatch, tmp_path, "18820-18825")
    checkout("steady")
    reg_file = reg / "registry.json"
    mtime1 = reg_file.stat().st_mtime_ns
    time.sleep(0.02)
    list_leases()
    mtime2 = reg_file.stat().st_mtime_ns
    assert mtime1 == mtime2


def test_reserve_unreserve_check_and_next_free(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18830-18835")
    assert next_free() == 18830
    assert check_port(18830)["free"] is True

    row = reserve("svc-a", 18830, project="proj", note="test")
    assert row["port"] == 18830
    assert next_free() == 18831
    info = check_port(18830)
    assert info["free"] is False
    assert info["enrolled"] is True
    assert info["name"] == "svc-a"

    assert unreserve("svc-a") == 18830
    assert unreserve("svc-a") is None
    assert check_port(18830)["free"] is True


def test_cli_json_and_quiet_ergonomics(tmp_path: Path, monkeypatch, capsys):
    _setup_env(monkeypatch, tmp_path, "18840-18845")

    # checkout --json suppresses stderr hint and uses TTL (pid=None)
    assert main(["checkout", "cli-app", "--json"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    data = json.loads(out.out)
    assert data["name"] == "cli-app"
    assert data["port"] == 18840
    assert data["ttl"] == 300.0

    # Lease persists for subsequent CLI calls (not tied to dead CLI PID)
    assert main(["which", "cli-app", "--json"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert json.loads(out.out)["port"] == 18840

    # check returns exit 1 for occupied/leased port and 0 for free port
    assert main(["check", "18840", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["leased"] is True
    assert main(["check", "18841", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["free"] is True

    # next returns next free without leasing
    assert main(["next", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 18841

    # list --json shows live bound unregistered ports too
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 18842))
    sock.listen(1)
    try:
        assert main(["list", "--json"]) == 0
        rows = json.loads(capsys.readouterr().out)
        by_port = {r["port"]: r for r in rows}
        assert by_port[18840]["status"] == "leased"
        assert by_port[18842]["status"] == "bound (unregistered)"
    finally:
        sock.close()

    # reserve & unreserve via CLI
    assert main(["reserve", "perm-svc", "18843", "--project", "demo", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 18843
    assert main(["unreserve", "perm-svc", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 18843

    # release works cleanly
    assert main(["release", "cli-app", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["released"] == "cli-app"

    # invalid input returns exit 1 with JSON error, no traceback
    assert main(["checkout", "   ", "--json"]) == 1
    err_data = json.loads(capsys.readouterr().out)
    assert "error" in err_data

    # -q suppresses stderr hint in plain mode
    assert main(["-q", "next"]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "18840"
    assert out.err == ""


def _http_json(
    url: str,
    method: str = "GET",
    body: dict | None = None,
    headers: dict | None = None,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json"} if data is not None else {}
    if headers:
        req_headers.update(headers)
    req = Request(url, data=data, headers=req_headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_web_api_endpoints_and_releasable_checkout(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18850-18855")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        status, body = _http_json(f"{base}/api/health")
        assert status == 200 and body["ok"] is True

        status, body = _http_json(f"{base}/api/next")
        assert status == 200 and body["port"] == 18850

        # Checkout via web API does NOT stamp server PID and IS releasable
        status, body = _http_json(f"{base}/api/checkout", "POST", {"name": "web-app"})
        assert status == 200 and body["port"] == 18850

        status, directory = _http_json(f"{base}/api/directory")
        assert status == 200
        row = next(r for r in directory["rows"] if r["port"] == 18850)
        assert row["leased"] is True
        assert row["pid"] is None
        assert row["alive"] is False

        status, chk = _http_json(f"{base}/api/check?port=18850")
        assert status == 200 and chk["leased"] is True and chk["free"] is False

        status, rel = _http_json(f"{base}/api/release", "POST", {"name": "web-app"})
        assert status == 200 and rel["released"] == "web-app"

        # Reserve & unreserve via web API
        status, res = _http_json(f"{base}/api/reserve", "POST", {"name": "api-svc", "port": 18851})
        assert status == 200 and res["port"] == 18851
        status, unres = _http_json(f"{base}/api/unreserve", "POST", {"name": "api-svc"})
        assert status == 200 and unres["port"] == 18851

        # Invalid prefer returns clean 400 JSON (not 500 HTML)
        status, err = _http_json(f"{base}/api/checkout", "POST", {"name": "bad", "prefer": "not-a-port"})
        assert status == 400 and "error" in err
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_checkout_post_origin_csrf(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18860-18865")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        status, body = _http_json(
            f"{base}/api/checkout",
            "POST",
            {"name": "evil-app"},
            headers={"Origin": "https://evil.example"},
        )
        assert status == 403
        assert body == {"error": "cross-origin POST forbidden"}
        assert "evil-app" not in {item["name"] for item in list_leases()}

        status, body = _http_json(
            f"{base}/api/checkout",
            "POST",
            {"name": "loopback-app"},
            headers={"Origin": "http://127.0.0.1:8700"},
        )
        assert status == 200
        assert body["name"] == "loopback-app"
        assert body["port"] == 18860

        status, body = _http_json(f"{base}/api/checkout", "POST", {"name": "no-origin-app"})
        assert status == 200
        assert body["name"] == "no-origin-app"
        assert body["port"] == 18861
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_user_unit_path_rejects_traversal_names(tmp_path: Path, monkeypatch):
    units = tmp_path / "units"
    units.mkdir()
    monkeypatch.setenv("PORT_CHECKOUT_USER_UNIT_DIR", str(units))
    outside = tmp_path / "evil.service"
    outside.write_text("[Service]\n", encoding="utf-8")

    assert user_unit_path("../evil") is None
    assert user_unit_path("svc", {"unit": "../evil"}) is None
    assert user_unit_path("svc", {"unit": "nested/../../evil"}) is None
    assert outside.is_file()

    safe = units / "ok.service"
    safe.write_text("[Service]\n", encoding="utf-8")
    assert user_unit_path("ok") == safe


def test_doctor_placeholder_ok_and_unbound_launchable_not_ok(tmp_path: Path, monkeypatch):
    _setup_env(monkeypatch, tmp_path, "18880-18890")
    free = [port for port in range(18880, 18891) if port_free(port)]
    assert len(free) >= 2
    placeholder_port, launch_port = free[0], free[1]
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "apps": [
                    {
                        "name": "placeholder",
                        "prefer": placeholder_port,
                        "kind": "web",
                        "note": "stock placeholder without start or unit",
                    },
                    {
                        "name": "launchable",
                        "prefer": launch_port,
                        "kind": "web",
                        "start": ["python3", "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    report = doctor()
    by_name = {app["name"]: app for app in report["apps"]}
    assert by_name["placeholder"]["bound"] is False
    assert by_name["placeholder"]["unit"] is None
    assert by_name["placeholder"]["ok"] is True
    assert by_name["launchable"]["bound"] is False
    assert by_name["launchable"]["ok"] is False
    assert report["ok"] is False
