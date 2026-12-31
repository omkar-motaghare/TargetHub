# Controller mocks and the demo lab

The external-controller and serial interfaces can be exercised without physical hardware. These tools
implement real controller contracts around the Hub; they do not enable a fake provider inside TargetHub.

| Tool | Interface it mocks | Platforms |
| --- | --- | --- |
| `tools/simulators/dd_mock_server.py` | The DD Endpoint Control contract: control/status, 202 + delayed confirmation, API key, 400/401/404/423/500 | Windows, Linux, macOS |
| `tools/simulators/virtual_board.py` | A board on a pseudo-terminal: boot log, `board>` prompt, `help`/`version`/`uptime`/`echo`/`reboot`; follows a DD endpoint so it boots when powered on | Linux, macOS, Raspberry Pi |
| `tools/demo_lab.py` | Starts the DD mock, virtual board and local Agent; creates demo targets | Linux, macOS, Raspberry Pi |
| `tools/verify_demo_lab.py` | End-to-end check of a running demo lab | all platforms with a reachable lab |

Only standard-library Python is needed for the controller mocks and demo lab. `verify_demo_lab.py` needs
`httpx` and `websockets` (both in the backend virtualenv).

## The demo lab in five minutes

1. Start a server. The DD mock uses the key `demo-dd-key`, so give the server that key:

   ```bash
   # Docker: add to .env, then docker compose up -d
   TARGETHUB_DD_API_KEY=demo-dd-key
   # or a dev server: export TARGETHUB_DD_API_KEY=demo-dd-key before starting uvicorn
   ```

2. Run the demo lab on any machine that can reach the server:

   ```bash
   python tools/demo_lab.py --hub http://localhost --admin admin --password '<admin password>'
   # fresh server without users: add --bootstrap-token <ADMIN_BOOTSTRAP_TOKEN>
   # server in Docker on this machine: add --dd-url-for-hub http://host.docker.internal:5003
   #   (Linux Docker: use the host's LAN IP, or run the server with --add-host)
   ```

3. Open the UI. You get:
   - **DEMO-BOARD-01**: serial console through the agent and DD power from the server. Power it on and
     watch it boot; power-cycle it and watch it reboot.
   - **DEMO-POWER-02**: DD power only, no agent involved (the "power + reservations" team setup).

4. Optionally verify everything automatically:

   ```bash
   backend/.venv/bin/python tools/verify_demo_lab.py --hub http://localhost --admin admin --password '…'
   ```

   It reserves the board, powers it on through DD, waits for the boot banner on the WebSocket console,
   runs a command, power-resets, checks the reboot and the stored transcript. Exit code 0 means all steps
   passed.

Ctrl+C stops the controller mocks and the Agent. Logs are under the temp directory printed at start.

The Hub runs its real DD and Agent code paths. The mock controller and PTY only replace external
hardware, so this works with `ENVIRONMENT=production`.

## DD mock controls

```bash
python tools/simulators/dd_mock_server.py --port 5003 --hub-mac AA:BB:CC:DD:EE:FF --api-key demo-dd-key \
  --nodes 2 --endpoints 10 --confirm-delay 0.7
curl -H 'X-API-Key: demo-dd-key' -X POST 'http://localhost:5003/_mock/emergency?active=1'
curl -H 'X-API-Key: demo-dd-key' -X POST 'http://localhost:5003/_mock/fail-next?status=500'
curl -H 'X-API-Key: demo-dd-key' -X POST 'http://localhost:5003/_mock/disconnect?node_id=1'
curl -H 'X-API-Key: demo-dd-key' http://localhost:5003/_mock/state
```

With `--api-key`, include the same `X-API-Key` header on all `/_mock` requests too. The mock binds to
`127.0.0.1` by default. A non-loopback `--host` requires `--api-key` unless
`--allow-unauthenticated-network` is explicitly provided for an isolated lab. The mock is not an
authoritative DD API specification; validate real-installation field names and statuses against the
authoritative DD documentation before production use.

## Virtual serial on Windows

Install a virtual null-modem COM-port pair (for example, with com0com), then configure one COM path as
an Agent serial resource and connect the other side to a terminal emulator or test script. The Hub and
Agent treat it like physical serial hardware.
