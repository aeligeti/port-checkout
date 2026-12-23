import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from port_checkout import registry
from port_checkout.cli import main
from port_checkout.registry import explain_port


EXPECTED_KEYS = {
    "port",
    "host",
    "free",
    "bound",
    "managed",
    "owner",
    "reasons",
    "lease",
    "reservation",
}


def _setup_env(monkeypatch, tmp_path: Path, port_range: str = "18900-18920") -> Path:
    reg = tmp_path / "reg"
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(reg))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", port_range)
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    monkeypatch.setenv("PORT_CHECKOUT_USER_UNIT_DIR", str(units))
    catalog = tmp_path / "catalog.json"
    catalog.write_text('{"apps":[]}', encoding="utf-8")
    monkeypatch.setenv("PORT_CHECKOUT_CATALOG", str(catalog))
    monkeypatch.delenv("PORT_CHECKOUT_QUIET", raising=False)
    return reg


def _iso(delta_seconds: int) -> str:
    return (
        (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds))
        .replace(microsecond=0)
        .isoformat()
    )


def _write_registry(reg: Path, *, leases=None, reservations=None, launches=None) -> Path:
    reg.mkdir(parents=True, exist_ok=True)
    reg_file = reg / "registry.json"
    payload = {
        "leases": leases or [],
        "reservations": reservations or [],
        "launches": launches or [],
    }
    reg_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return reg_file


def _mock_ports(monkeypatch, bound_ports: set[int]) -> list[tuple[int, str]]:
    calls: list[tuple[int, str]] = []

    def fake_port_free(port: int, host: str = registry.HOST) -> bool:
        calls.append((int(port), host))
        return int(port) not in bound_ports

    monkeypatch.setattr(registry, "port_free", fake_port_free)
    return calls


def _mock_pids(monkeypatch, alive_pids: set[int]) -> None:
    monkeypatch.setattr(registry, "_pid_alive", lambda pid: bool(pid and pid in alive_pids))


def test_explain_port_free_schema_and_no_registry_write(tmp_path: Path, monkeypatch):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, set())

    info = explain_port(18900)
    assert set(info.keys()) == EXPECTED_KEYS
    assert info == {
        "port": 18900,
        "host": registry.HOST,
        "free": True,
        "bound": False,
        "managed": True,
        "owner": registry.DEFAULT_OWNER,
        "reasons": ["free"],
        "lease": None,
        "reservation": None,
    }
    outside = explain_port(19999)
    assert outside["managed"] is False
    assert outside["owner"] is None
    assert json.loads(json.dumps(info)) == info
    assert not (reg / "registry.json").exists()


def test_explain_port_bound_unregistered_does_not_infer_ownership(
    tmp_path: Path, monkeypatch, capsys
):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, {18901})
    _mock_pids(monkeypatch, {99999})

    (tmp_path / "catalog.json").write_text(
        json.dumps(
            {
                "apps": [
                    {
                        "name": "cat-app",
                        "prefer": 18901,
                        "project": "cat-proj",
                        "unit": "cat-app.service",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "units" / "cat-app.service").write_text("[Unit]\n", encoding="utf-8")
    _write_registry(
        reg,
        launches=[{"name": "cat-app", "pid": 99999}],
    )

    info = explain_port(18901)
    assert set(info.keys()) == EXPECTED_KEYS
    assert info["free"] is False
    assert info["bound"] is True
    assert info["reasons"] == ["bound"]
    assert info["lease"] is None
    assert info["reservation"] is None

    assert main(["-q", "explain", "18901"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.strip().splitlines()
    assert lines[0] == "18901 unavailable"
    body = captured.out.lower()
    assert "bound" in body
    assert "unknown" in body
    assert "cat-app" not in captured.out
    assert "cat-proj" not in captured.out
    assert "99999" not in captured.out


def test_explain_port_reason_combinations_order_and_copies(tmp_path: Path, monkeypatch):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, {18903, 18904, 18906})
    _mock_pids(monkeypatch, {1001, 1002, 1003, 1004})
    future = _iso(300)

    _write_registry(
        reg,
        leases=[
            {
                "name": "lease-only",
                "port": 18901,
                "pid": 1001,
                "host": registry.HOST,
                "expires_at": future,
            },
            {
                "name": "bound-and-leased",
                "port": 18903,
                "pid": 1002,
                "host": registry.HOST,
            },
            {
                "name": "lease-and-res-svc",
                "port": 18905,
                "pid": 1003,
                "host": registry.HOST,
                "expires_at": future,
            },
            {
                "name": "lease-svc",
                "port": 18906,
                "pid": 1004,
                "host": registry.HOST,
                "expires_at": future,
                "custom_meta": "keep-me",
            },
        ],
        reservations=[
            {
                "name": "res-only",
                "port": 18902,
                "prefer": 18902,
                "project": "alpha",
                "kind": "web",
                "note": "sticky only",
            },
            {
                "name": "bound-and-res",
                "port": 18904,
                "prefer": 18904,
                "project": "beta",
                "kind": "api",
                "note": "bound reserved",
            },
            {
                "name": "res-and-lease-svc",
                "port": 18905,
                "prefer": 18905,
                "project": "gamma",
                "kind": "web",
                "note": "unbound both",
            },
            {
                "name": "res-svc",
                "port": 18906,
                "prefer": 18906,
                "project": "delta",
                "kind": "worker",
                "note": "all three",
            },
        ],
    )

    lease_only = explain_port(18901)
    assert lease_only["free"] is False
    assert lease_only["bound"] is False
    assert lease_only["reasons"] == ["active_lease"]
    assert lease_only["lease"]["name"] == "lease-only"
    assert lease_only["reservation"] is None

    res_only = explain_port(18902)
    assert res_only["free"] is False
    assert res_only["bound"] is False
    assert res_only["reasons"] == ["reservation"]
    assert res_only["lease"] is None
    assert res_only["reservation"]["name"] == "res-only"

    bound_lease = explain_port(18903)
    assert bound_lease["reasons"] == ["bound", "active_lease"]
    assert bound_lease["lease"]["name"] == "bound-and-leased"
    assert bound_lease["reservation"] is None

    bound_res = explain_port(18904)
    assert bound_res["reasons"] == ["bound", "reservation"]
    assert bound_res["lease"] is None
    assert bound_res["reservation"]["name"] == "bound-and-res"

    lease_res = explain_port(18905)
    assert lease_res["bound"] is False
    assert lease_res["reasons"] == ["active_lease", "reservation"]
    assert lease_res["lease"]["name"] == "lease-and-res-svc"
    assert lease_res["reservation"]["name"] == "res-and-lease-svc"

    all_three = explain_port(18906)
    assert set(all_three.keys()) == EXPECTED_KEYS
    assert all_three["free"] is False
    assert all_three["bound"] is True
    assert all_three["reasons"] == ["bound", "active_lease", "reservation"]
    assert all_three["lease"]["name"] == "lease-svc"
    assert all_three["lease"]["custom_meta"] == "keep-me"
    assert all_three["reservation"]["name"] == "res-svc"
    assert all_three["reservation"]["project"] == "delta"
    assert all_three["reservation"]["note"] == "all three"

    # Returned dicts must be copies preserving stored state
    all_three["lease"]["name"] = "mutated"
    all_three["reservation"]["project"] = "mutated"
    again = explain_port(18906)
    assert again["lease"]["name"] == "lease-svc"
    assert again["reservation"]["project"] == "delta"


def test_explain_port_ttl_and_pid_liveness(tmp_path: Path, monkeypatch):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, {18917})
    _mock_pids(monkeypatch, {2001, 2002})
    future = _iso(300)
    past = _iso(-300)

    _write_registry(
        reg,
        leases=[
            {"name": "live-pid-no-exp", "port": 18910, "pid": 2001},
            {"name": "live-pid-past-exp", "port": 18911, "pid": 2002, "expires_at": past},
            {"name": "dead-pid-future-exp", "port": 18912, "pid": 3001, "expires_at": future},
            {"name": "dead-pid-past-exp", "port": 18913, "pid": 3002, "expires_at": past},
            {"name": "dead-pid-no-exp", "port": 18914, "pid": 3003},
            {"name": "ttl-future-unbound", "port": 18915, "pid": None, "expires_at": future},
            {"name": "ttl-past-unbound", "port": 18916, "pid": None, "expires_at": past},
            {"name": "ttl-past-bound", "port": 18917, "pid": None, "expires_at": past},
            {"name": "no-pid-no-exp", "port": 18918, "pid": None},
        ],
    )

    assert explain_port(18910)["reasons"] == ["active_lease"]
    assert explain_port(18911)["reasons"] == ["active_lease"]
    assert explain_port(18912)["reasons"] == ["active_lease"]

    for dead_port in (18913, 18914, 18916, 18918):
        dead_info = explain_port(dead_port)
        assert dead_info["free"] is True
        assert dead_info["reasons"] == ["free"]
        assert dead_info["lease"] is None

    assert explain_port(18915)["reasons"] == ["active_lease"]

    bound_expired = explain_port(18917)
    assert bound_expired["free"] is False
    assert bound_expired["bound"] is True
    assert bound_expired["reasons"] == ["bound", "active_lease"]
    assert bound_expired["lease"]["name"] == "ttl-past-bound"


def test_explain_port_custom_host_propagation(tmp_path: Path, monkeypatch):
    reg = _setup_env(monkeypatch, tmp_path)
    calls = _mock_ports(monkeypatch, {18905})
    _mock_pids(monkeypatch, set())
    _write_registry(
        reg,
        leases=[
            {
                "name": "custom-host-lease",
                "port": 18905,
                "pid": None,
                "host": "127.0.0.2",
                "expires_at": _iso(-60),
            }
        ],
    )

    info = explain_port(18905, host="127.0.0.2")
    assert info["host"] == "127.0.0.2"
    assert info["bound"] is True
    assert info["reasons"] == ["bound", "active_lease"]
    assert calls
    assert all(call == (18905, "127.0.0.2") for call in calls)


@pytest.mark.parametrize("bad_port", [0, -1, 65536])
def test_explain_port_invalid_ports(tmp_path: Path, monkeypatch, bad_port: int):
    _setup_env(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        explain_port(bad_port)


def test_explain_does_not_rewrite_registry(tmp_path: Path, monkeypatch, capsys):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, set())
    _mock_pids(monkeypatch, {4001})

    reg_file = _write_registry(
        reg,
        leases=[
            {"name": "expired-dead", "port": 18901, "pid": 9999, "expires_at": _iso(-60)},
            {"name": "alive", "port": 18902, "pid": 4001, "expires_at": _iso(300)},
        ],
        reservations=[
            {"name": "sticky", "port": 18903, "prefer": 18903, "project": "p", "note": "n"}
        ],
    )
    raw_before = reg_file.read_text(encoding="utf-8")
    mtime_before = reg_file.stat().st_mtime_ns

    assert explain_port(18901)["free"] is True
    assert explain_port(18902)["reasons"] == ["active_lease"]
    assert explain_port(18903)["reasons"] == ["reservation"]

    assert reg_file.read_text(encoding="utf-8") == raw_before
    assert reg_file.stat().st_mtime_ns == mtime_before

    # CLI explain on live state also leaves registry contents and mtime untouched
    reg_file = _write_registry(
        reg,
        leases=[{"name": "alive", "port": 18902, "pid": 4001, "expires_at": _iso(300)}],
        reservations=[
            {"name": "sticky", "port": 18903, "prefer": 18903, "project": "p", "note": "n"}
        ],
    )
    cli_raw_before = reg_file.read_text(encoding="utf-8")
    cli_mtime_before = reg_file.stat().st_mtime_ns

    assert main(["explain", "18902", "--json"]) == 0
    assert main(["-q", "explain", "18903"]) == 0
    capsys.readouterr()

    assert reg_file.read_text(encoding="utf-8") == cli_raw_before
    assert reg_file.stat().st_mtime_ns == cli_mtime_before


def test_cli_explain_json_fidelity_and_exit_codes(tmp_path: Path, monkeypatch, capsys):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, {18901, 18904})
    _mock_pids(monkeypatch, {5001})
    future = _iso(180)

    _write_registry(
        reg,
        leases=[
            {"name": "svc-lease", "port": 18902, "pid": 5001, "expires_at": future},
            {"name": "svc-combo-lease", "port": 18904, "pid": 5001, "expires_at": future},
        ],
        reservations=[
            {
                "name": "svc-res",
                "port": 18903,
                "prefer": 18903,
                "project": "proj-x",
                "note": "note-x",
            },
            {
                "name": "svc-combo-res",
                "port": 18904,
                "prefer": 18904,
                "project": "proj-y",
                "note": "note-y",
            },
        ],
    )

    for port in (18900, 18901, 18902, 18903, 18904):
        expected = explain_port(port)
        assert main(["explain", str(port), "--json"]) == 0
        captured = capsys.readouterr()
        assert captured.err == ""
        assert json.loads(captured.out) == expected


def test_cli_explain_human_details_and_missing_metadata(tmp_path: Path, monkeypatch, capsys):
    reg = _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, {18905})
    _mock_pids(monkeypatch, {4242})
    future = _iso(120)

    _write_registry(
        reg,
        leases=[
            {"name": "full-lease", "port": 18901, "pid": 4242, "expires_at": future},
            {"name": "anon-lease", "port": 18902, "pid": None, "expires_at": future},
            {"name": "no-exp-lease", "port": 18903, "pid": 4242},
            {"name": "combo-lease", "port": 18905, "pid": 4242, "expires_at": future},
        ],
        reservations=[
            {
                "name": "meta-res",
                "port": 18904,
                "prefer": 18904,
                "project": "example-project",
                "note": "dashboard ui",
            },
            {
                "name": "bare-res",
                "port": 18906,
                "prefer": 18906,
                "project": "",
                "note": "",
            },
            {
                "name": "combo-res",
                "port": 18905,
                "prefer": 18905,
                "project": "suite",
                "note": "primary port",
            },
        ],
    )

    assert main(["-q", "explain", "18900"]) == 0
    assert capsys.readouterr().out.strip() == "18900 free"

    assert main(["-q", "explain", "18901"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18901 unavailable"
    assert "active_lease" in out
    assert "full-lease" in out
    assert "4242" in out
    assert future in out

    assert main(["-q", "explain", "18902"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18902 unavailable"
    assert "anon-lease" in out
    assert "unknown owner" in out.lower()
    assert future in out

    assert main(["-q", "explain", "18903"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18903 unavailable"
    assert "no-exp-lease" in out
    assert "4242" in out
    assert "no recorded expiry" in out.lower()

    assert main(["-q", "explain", "18904"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18904 unavailable"
    assert "reservation" in out
    assert "meta-res" in out
    assert "example-project" in out
    assert "dashboard ui" in out

    assert main(["-q", "explain", "18906"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18906 unavailable"
    assert "reservation" in out
    assert "bare-res" in out

    assert main(["-q", "explain", "18905"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "18905 unavailable"
    assert "bound" in out
    assert "active_lease" in out
    assert "reservation" in out
    assert "combo-lease" in out
    assert "combo-res" in out
    assert "4242" in out
    assert future in out
    assert "suite" in out
    assert "primary port" in out


def test_cli_explain_quiet_hints_and_invalid_inputs(tmp_path: Path, monkeypatch, capsys):
    _setup_env(monkeypatch, tmp_path)
    _mock_ports(monkeypatch, set())

    # Default plain mode prints hint on stderr
    assert main(["explain", "18900"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "18900 free"
    assert "port-checkout:" in captured.err

    # -q suppresses stderr hint (before or after subcommand)
    assert main(["-q", "explain", "18900"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "18900 free"
    assert captured.err == ""

    assert main(["explain", "18900", "-q"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "18900 free"
    assert captured.err == ""

    # PORT_CHECKOUT_QUIET=1 suppresses stderr hint
    monkeypatch.setenv("PORT_CHECKOUT_QUIET", "1")
    assert main(["explain", "18900"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "18900 free"
    assert captured.err == ""
    monkeypatch.delenv("PORT_CHECKOUT_QUIET", raising=False)

    # Invalid port range uses _emit_error (exit 1)
    assert main(["-q", "explain", "0"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error:")

    assert main(["explain", "65536", "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    err_payload = json.loads(captured.out)
    assert "error" in err_payload

    # Non-integer port uses argparse error (SystemExit 2)
    with pytest.raises(SystemExit) as exc_info:
        main(["explain", "not-a-port"])
    assert exc_info.value.code != 0
