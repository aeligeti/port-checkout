import json
import sys
from pathlib import Path

import pytest

from port_checkout.launch import LaunchError, start, stop
from port_checkout.registry import directory, enroll_catalog, port_free


def _catalog(tmp_path: Path, apps: list[dict]) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"apps": apps}), encoding="utf-8")
    return path


def _env(monkeypatch, tmp_path: Path, apps: list[dict], start_wait: str = "5") -> None:
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path / "reg"))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", "18740-18745")
    monkeypatch.setenv("PORT_CHECKOUT_PROJECTS", str(tmp_path))
    monkeypatch.setenv("PORT_CHECKOUT_CATALOG", str(_catalog(tmp_path, apps)))
    monkeypatch.setenv("PORT_CHECKOUT_START_WAIT", start_wait)
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    monkeypatch.setenv("PORT_CHECKOUT_USER_UNIT_DIR", str(units))


def test_start_and_stop_http_server(tmp_path: Path, monkeypatch):
    (tmp_path / "demo").mkdir()
    _env(
        monkeypatch,
        tmp_path,
        [
            {
                "name": "demo-web",
                "prefer": 18740,
                "project": "demo",
                "cwd": "demo",
                "start": [sys.executable, "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
            }
        ],
    )
    result = start("demo-web")
    try:
        assert result["port"] == 18740
        assert result["url"] == "http://127.0.0.1:18740"
        assert not port_free(18740)
        rows = {row["name"]: row for row in directory()["rows"] if row.get("name")}
        assert rows["demo-web"]["alive"] or rows["demo-web"]["bound"]
        assert rows["demo-web"]["stoppable"]
        assert rows["demo-web"]["launchable"]
    finally:
        stopped = stop("demo-web")
    assert stopped["stopped"] is True
    assert port_free(18740)


def test_start_twice_is_conflict(tmp_path: Path, monkeypatch):
    (tmp_path / "demo").mkdir()
    _env(
        monkeypatch,
        tmp_path,
        [
            {
                "name": "demo-web",
                "prefer": 18741,
                "project": "demo",
                "cwd": "demo",
                "start": [sys.executable, "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
            }
        ],
    )
    start("demo-web")
    try:
        with pytest.raises(LaunchError, match="already running"):
            start("demo-web")
    finally:
        stop("demo-web")


def test_unknown_and_unlaunchable(tmp_path: Path, monkeypatch):
    _env(
        monkeypatch,
        tmp_path,
        [
            {"name": "port-directory", "prefer": 18742, "project": "port-checkout", "kind": "directory"},
            {"name": "no-cmd", "prefer": 18743, "project": "x"},
        ],
    )
    with pytest.raises(LaunchError, match="unknown app"):
        start("missing")
    with pytest.raises(LaunchError, match="no start command"):
        start("no-cmd")
    with pytest.raises(LaunchError, match="already the process"):
        start("port-directory")
    with pytest.raises(LaunchError, match="refusing to stop"):
        stop("port-directory")


def test_directory_marks_launchable_after_enroll(tmp_path: Path, monkeypatch):
    (tmp_path / "demo").mkdir()
    _env(
        monkeypatch,
        tmp_path,
        [
            {
                "name": "demo-web",
                "prefer": 18744,
                "project": "demo",
                "cwd": "demo",
                "kind": "web",
                "start": [sys.executable, "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
            }
        ],
    )
    enroll_catalog()
    rows = {row["name"]: row for row in directory()["rows"] if row.get("name")}
    assert rows["demo-web"]["enrolled"] is True
    assert rows["demo-web"]["launchable"] is True
    assert rows["demo-web"]["stoppable"] is False
    apps = {row["name"]: row for row in directory()["apps"]}
    assert apps["demo-web"]["port"] == 18744
    assert apps["demo-web"]["url"] == "http://127.0.0.1:18744"
    assert apps["demo-web"]["launchable"] is True
    assert apps["demo-web"]["unit"] is None
