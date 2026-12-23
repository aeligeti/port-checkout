import json
from pathlib import Path

from port_checkout import registry
from port_checkout.cli import main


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
    monkeypatch.setenv("PORT_CHECKOUT_QUIET", "1")
    return units


def test_audit_finds_and_registers_rogues(tmp_path: Path, monkeypatch, capsys):
    units = _setup_env(monkeypatch, tmp_path)

    # Register 18900 legitimately
    registry.reserve("legit-app", 18900, project="test", kind="web")

    # Add a systemd unit pointing at rogue port 18902
    (units / "rogue-api.service").write_text(
        "[Service]\nExecStart=/usr/bin/uvicorn app:app --port 18902\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        registry,
        "_listening_ports",
        lambda start, end: {
            18900: {"process": "legit", "pid": 100},
            18901: {"process": "python3", "pid": 101},
            18902: {"process": "uvicorn", "pid": 102},
        },
    )
    monkeypatch.setattr(registry, "_tailscale_serve_ports", lambda start, end: {18903})

    # Dry audit fails (exit 1) and lists 18901, 18902, 18903
    rc = main(["audit", "--json"])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert report["rogue_count"] == 3
    by_port = {row["port"]: row for row in report["rogue"]}
    assert by_port[18901]["suggested_name"] == "rogue-18901"
    assert by_port[18901]["sources"] == ["listener"]
    assert by_port[18902]["suggested_name"] == "rogue-api"
    assert by_port[18902]["sources"] == ["listener", "systemd"]
    assert by_port[18903]["suggested_name"] == "rogue-18903"
    assert by_port[18903]["sources"] == ["tailscale_serve"]

    # Register rogues (exit 0)
    rc2 = main(["audit", "--register", "--json"])
    assert rc2 == 0
    report2 = json.loads(capsys.readouterr().out)
    assert report2["ok"] is True
    assert len(report2["registered"]) == 3

    # Subsequent audit is clean
    rc3 = main(["audit", "--json"])
    assert rc3 == 0
    report3 = json.loads(capsys.readouterr().out)
    assert report3["ok"] is True
    assert report3["rogue_count"] == 0
