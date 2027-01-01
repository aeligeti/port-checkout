# port-checkout

Coordinate localhost ports across applications and AI agents. Named leases reuse
their port while active; sticky reservations keep a service's port across
process exits. A local dashboard shows the port map and manages configured
services.

![port-checkout dark mode directory](assets/overview-dark.png)

## Problems it solves

Running multiple local apps alongside AI coding agents causes predictable
port chaos:

- **Silent port collisions**: Agents and scripts hardcode `8000`, `8080`, or
  `3000` and crash with `Address already in use` — or accidentally talk to the
  wrong server.
- **No single source of truth**: You forget which service owns which port, what
  is still running, and which slots are safe to use.
- **Orphaned / rogue listeners**: Background dev servers, systemd user units,
  and reverse-proxy backends drift out of sync with your docs.
- **Agents ignoring conventions**: A line in a prompt saying "pick a free port"
  gets forgotten. Pairing `port-checkout` with a `PreToolUse` hook mechanically
  blocks unregistered literal ports and tells the agent exactly what to run.

The default pool is **8600-8999** (inclusive). The directory UI prefers
**8700** and prints its actual URL when started. Requires Python 3.10+ and a
Unix-like environment with `fcntl`.

## Quickstart

From a source checkout:

```bash
python3 bin/port-checkout install
# Ensure your user-local bin directory is on PATH.
port-checkout list --json
PORT=$(port-checkout checkout my-app --prefer 8767 -q)
# Configure your application to bind to "$PORT".
port-checkout ui
```

`install` links the CLI into the user-local bin directory and adds the source
checkout to Python's user import path. It also installs
`scripts/port-checkout.service.example` as
`~/.config/systemd/user/port-checkout.service`. Keep the checkout in place after
installation.

Applications can request a port directly:

```python
from port_checkout import resolve_port

port = resolve_port("my-app", prefer=8767)
# Bind your application's server to port.
```

CLI leases have a **300-second grace TTL** by default and remain alive while
their port is bound. Use `checkout --ttl SECONDS` to change the grace period or
`--pid PID` to tie the lease to a process instead. A checkout records a lease;
the application must bind the returned port.

## Enforce with an AI agent hook (`PreToolUse`)

A sample guard hook is included at
[examples/port_checkout_guard.py](examples/port_checkout_guard.py). Before an
agent runs a tool call, the hook checks:

- **Shell commands** starting dev servers (`http.server`, `uvicorn`,
  `gunicorn`, `flask`, `vite`, `next`, `tailscale serve`, etc.) with a literal
  port number.
- **Service files** written to `~/.config/systemd/user/*.service` containing a
  literal port.

For each detected port, it queries `port-checkout explain <port> --json`:

- **Already leased or reserved** -> `{"decision": "allow"}`
- **Unregistered** -> `{"decision": "deny", "reason": "..."}` instructing the
  agent to run `port-checkout checkout <name> -q` (temporary server) or
  `port-checkout reserve <name> <port> --project <project>` (permanent service).

Commands that already reference `port-checkout`, `resolve_port`, `$PORT`, or
`${PORT}` pass automatically.

### Hook configuration example

Copy the script to your agent config directory and make it executable:

```bash
chmod +x examples/port_checkout_guard.py
cp examples/port_checkout_guard.py ~/.gemini/config/hooks/port_checkout_guard.py
```

Register it as a `PreToolUse` hook in your agent's `hooks.json` (adapt the
matcher/tool names if your agent CLI uses a different schema):

```json
{
  "hooks": [
    {
      "name": "port-checkout-guard",
      "event": "PreToolUse",
      "matcher": "run_command|write_file|edit_file",
      "command": "python3 ~/.gemini/config/hooks/port_checkout_guard.py",
      "enabled": true
    }
  ]
}
```

Test the hook directly from your shell:

```bash
# Unregistered literal port -> denied with instructions
echo '{"toolCall":{"name":"run_command","args":{"CommandLine":"python3 -m http.server 8799"}}}' \
  | python3 examples/port_checkout_guard.py

# Uses $PORT / port-checkout -> allowed
echo '{"toolCall":{"name":"run_command","args":{"CommandLine":"python3 -m http.server $(port-checkout checkout demo -q)"}}}' \
  | python3 examples/port_checkout_guard.py
```

## CLI

| Command | Purpose |
| --- | --- |
| `checkout my-app --prefer 8767` | Lease a port, trying the preferred port first. |
| `reserve my-app 8767 --project example --note "Local web app"` | Create a persistent sticky reservation. |
| `list` | Show catalogued apps, leases, and live bound ports. |
| `which my-app` | Look up a name's held or reserved port. |
| `check 8767` | Inspect a port; exits 0 if free, 1 if occupied or reserved. |
| `explain 8767` | Explain whether a port is free and what makes it unavailable. |
| `next --prefer 8767` | Find a free port without leasing it. |
| `doctor` | Report catalog health, port bindings, user units, and Tailscale Serve status. |
| `audit` | Find unregistered listeners; `--register` reserves discovered ports. |
| `ui` | Run the local directory dashboard on loopback. |

Use `release my-app` to drop a temporary lease, `unreserve my-app` to remove a
reservation, and `enroll` to reserve catalog ports. `start NAME` and `stop NAME`
manage catalogued services with launch commands or user units. `directory`
prints the full pool map as JSON; `install` sets up CLI and Python access.

Data commands support `--json`, which also suppresses stderr hints. `directory`
always emits JSON; `ui` has no `--json` option. All commands accept `-q` /
`--quiet`; `PORT_CHECKOUT_QUIET=1` also suppresses hints. Run
`port-checkout COMMAND --help` for options.

## Configuration and catalog

- `PORT_CHECKOUT_RANGE=8600-8999` sets the allocation pool.
- `PORT_CHECKOUT_DIR` overrides the registry storage directory. By default, the
  registry is `registry.json` under `$XDG_DATA_HOME/port-checkout`, or the
  user-local share directory when `XDG_DATA_HOME` is unset.
- `PORT_CHECKOUT_CATALOG` selects a custom JSON catalog instead of the bundled
  `port_checkout/catalog.json`.

Use a catalog with an `apps` array, for example:

```json
{
  "apps": [
    {
      "name": "example-web",
      "prefer": 8701,
      "project": "example",
      "kind": "web",
      "note": "Example web service"
    }
  ]
}
```

Replace the example with your services. Add a `cwd` and a `start` argument array
to enable launching, or a `unit` naming a configured systemd user service.
Launch arguments support `{port}` and `{host}` placeholders. An entry without a
launch command or unit is a port placeholder. Run `port-checkout enroll` after
configuring the catalog.

Tailscale Serve is optional. If you configure it separately, `doctor` and
`audit` inspect `tailscale serve status` for local backend ports. Missing or
unavailable Tailscale falls back gracefully; the local registry and UI work
without it.

## HTTP API

![port-checkout light mode directory](assets/overview-light.png)

The UI serves these endpoints at its printed URL (normally
`http://127.0.0.1:8700`). POST requests use JSON objects.

| Method and endpoint | Request / purpose |
| --- | --- |
| `GET /api/health` | Service health. |
| `GET /api/directory` | Full directory and pool map. |
| `GET /api/doctor` | Catalog health summary. |
| `GET /api/check?port=8767` | Inspect a port. |
| `GET /api/next?prefer=8767` | Find a free port; `prefer` is optional. |
| `POST /api/checkout` | `{"name":"my-app","prefer":8767,"ttl":300}`; `prefer` and `ttl` are optional. |
| `POST /api/release` | `{"name":"my-app"}` |
| `POST /api/reserve` | `{"name":"my-app","port":8767,"project":"example","note":"Local web app"}`; `project`, `kind`, and `note` are optional. |
| `POST /api/unreserve` | `{"name":"my-app"}` |
| `POST /api/start` | `{"name":"example-web"}`; requires a configured launch command or unit. |
| `POST /api/stop` | `{"name":"example-web"}` |

## Related tools

- [agent-sessions](https://github.com/aeligeti/agent-sessions) — zero-dependency local board & REST API for Grok, Codex, and Agy CLI sessions
- [token-budget](https://github.com/aeligeti/token-budget) — local AI token budget, credits & 5-hour/weekly quota tracker for Grok, Codex, and Antigravity

## License

[MITNC-1.0 (MIT + NO CLAUDE)](LICENSE). See the license for its permissions,
conditions, and excluded parties.

SPDX-License-Identifier: LicenseRef-MITNC-1.0
