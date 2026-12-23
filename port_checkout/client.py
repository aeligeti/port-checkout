"""What applications call: checkout a named port, then print the directory hint."""

from __future__ import annotations

import os
from typing import Optional

from port_checkout.hint import print_hint
from port_checkout.registry import checkout


def resolve_port(
    name: str,
    prefer: Optional[int] = None,
    *,
    env: Optional[str] = None,
    hint: bool = True,
) -> int:
    """Return a sticky port for this app name.

    If `env` is set (e.g. MY_APP_PORT) that wins. Otherwise checkout
    from the shared directory. Prints a one-line hint to stderr by default.
    """
    if env:
        raw = os.environ.get(env)
        if raw:
            port = int(raw)
            try:
                checkout(name, prefer=port)
            except Exception:
                pass
            if hint:
                print_hint()
            return port
    port = checkout(name, prefer=prefer)
    if hint:
        print_hint()
    return port
