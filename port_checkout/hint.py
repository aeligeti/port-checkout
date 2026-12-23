"""Short reminder printed by the CLI and by apps after they take a port."""

from __future__ import annotations

import os
import sys

DIRECTORY_NAME = "port-checkout"
DIRECTORY_PREFER = 8700


def is_quiet() -> bool:
    raw = os.environ.get("PORT_CHECKOUT_QUIET", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def directory_url() -> str:
    try:
        from port_checkout.registry import which

        port = which(DIRECTORY_NAME) or which("port-directory") or DIRECTORY_PREFER
    except Exception:
        port = DIRECTORY_PREFER
    return f"http://127.0.0.1:{port}"


def hint_text() -> str:
    return (
        f"port-checkout: who uses which port → {directory_url()}  "
        f"(apps: port-checkout checkout <name> [--prefer N])"
    )


def print_hint(*, file=None) -> None:
    if is_quiet():
        return
    print(hint_text(), file=file or sys.stderr)
