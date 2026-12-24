"""Put port-checkout on PATH and on Python's import path."""

from __future__ import annotations

import os
import site
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BIN = REPO / "bin" / "port-checkout"


def install() -> list[str]:
    done = []
    user_bin = Path.home() / ".local" / "bin"
    user_bin.mkdir(parents=True, exist_ok=True)
    target = user_bin / "port-checkout"
    if target.exists() or target.is_symlink():
        target.unlink()
    target.symlink_to(BIN)
    done.append(str(target))

    user_site = Path(site.getusersitepackages())
    user_site.mkdir(parents=True, exist_ok=True)
    pth = user_site / "port-checkout.pth"
    pth.write_text(str(REPO) + "\n", encoding="utf-8")
    done.append(str(pth))

    unit_src = REPO / "scripts" / "port-checkout.service.example"
    if unit_src.is_file():
        user_systemd = Path.home() / ".config" / "systemd" / "user"
        user_systemd.mkdir(parents=True, exist_ok=True)
        unit_dst = user_systemd / "port-checkout.service"
        unit_text = unit_src.read_text(encoding="utf-8").replace("%h/port-checkout", str(REPO))
        unit_dst.write_text(unit_text, encoding="utf-8")
        done.append(str(unit_dst))
    return done
