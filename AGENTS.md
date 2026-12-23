# port-checkout (agents)

`port-checkout` is on `PATH` (`~/.local/bin/port-checkout`) and importable in Python (`from port_checkout import resolve_port`).

## Before starting any local HTTP server

Inspect active ports and lease a port cleanly:

```bash
port-checkout list --json
PORT=$(port-checkout checkout <service-name> --prefer <optional> -q)
```

Or get structured JSON (automatically suppresses stderr hints):

```bash
port-checkout checkout <service-name> --prefer <optional> --json
```

CLI checkouts use a 300s grace TTL (configurable via `--ttl` or bound to a specific `--pid`) so the lease survives CLI exit and stays alive as long as the port is bound.

For permanent services, create a sticky reservation:

```bash
port-checkout reserve <service-name> <port> --project <project> --note "<description>" --json
```

In Python apps:

```python
from port_checkout import resolve_port
port = resolve_port("my-app", prefer=8769)
```

## Checking & managing services

```bash
port-checkout check 8780 --json       # exit 0 if free, 1 if occupied/reserved
port-checkout next --json             # peek next free port without leasing
port-checkout which <service-name> --json
port-checkout release <service-name> --json
port-checkout start <service-name> --json
port-checkout stop <service-name> --json
```

Do not bind an enrolled or occupied port unless `checkout` returned it. Directory UI: `http://127.0.0.1:8700`.
