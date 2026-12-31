# DD power system

TargetHub controls boards wired to a **DD (Doordarshan) power system** through the DD Endpoint Control
REST API. Calls are made **from the TargetHub server**, so a team can use reservations plus power control
with **no agents at all**.

DD switches relay *endpoints* (1 to N) on *nodes* behind a *hub* (identified by its MAC address). DD only
switches power; there is no reset line. In TargetHub:

| Operation | What happens |
| --- | --- |
| `status` | `GET /api/hubs/<mac>/nodes/<id>/endpoints/<n>`: last state reported by the device |
| `on` / `off` | `POST /api/endpoints/control` with `state` ON/OFF, then poll status until the device **confirms** |
| `cycle` | OFF (confirmed), wait `cycle_delay_seconds`, ON |
| `reset` | Same as `cycle` (power-cycle reset) |

DD answers `202 Accepted` when it has **published** a command, not when the relay has switched. TargetHub
therefore polls the status endpoint until `current_state` matches, up to `confirm_timeout_seconds`. If the
device does not confirm in time, the operation still succeeds but reports `confirmed: false`
("accepted; device has not confirmed yet"), so users are never told a board is off when it might not be.
For `cycle` and `reset`, an unconfirmed OFF is a hard stop: TargetHub returns failure and never sends ON.
Poll errors and malformed responses are reported separately from a normal confirmation timeout. Redirects
are disabled so an API key cannot be forwarded to another origin.

## 1. Give the server the API key

The key never goes into the database or the UI. Put it in the server environment:

```bash
echo 'TARGETHUB_DD_API_KEY=<key>' >> .env
docker compose up -d        # recreates the api container with the new variable
```

Several DD servers? Use a variable per server (`TARGETHUB_DD_LAB2_KEY=…`) and reference it per capability.
TargetHub sends the key as `X-API-Key`.

## 2. Add the capability

**Admin → Targets** → edit (or add) the target → add a capability of type **Power** with backend
**DD power system (server)**, then fill in:

| Field | Example | Notes |
| --- | --- | --- |
| DD server URL | `http://dd-server:5003` | As reachable **from the TargetHub server/container** |
| Hub MAC / Hub ID | `441D64C0B6B4` | The 12-digit value shown by DD. Colons/dashes are accepted and normalized. |
| Node ID | `1` | |
| Endpoint | `2` | Relay endpoint on that node |
| API key env var (on the server) | `TARGETHUB_DD_API_KEY` | Name of the environment variable, not the key |
| Cycle off-time | `3` s | Off-time during cycle/reset (0.5 to 60) |
| Confirm timeout | `10` s | How long to wait for device confirmation (0 to 120) |

The equivalent `provider_config` for the API/SDK:

```json
{"driver": "dd", "base_url": "https://dd-server:5003", "hub_mac": "AA:BB:CC:DD:EE:FF",
 "node_id": 1, "endpoint": 2, "api_key_env": "TARGETHUB_DD_API_KEY",
 "cycle_delay_seconds": 3, "confirm_timeout_seconds": 10, "timeout_seconds": 10}
```

An inline `api_key` is rejected on purpose. When the DD server is HTTP-only, a trusted closed lab may
also set `"allow_insecure_http": true`; credentials over plaintext HTTP are otherwise refused. The same
restriction applies to agent-local DD resources. Prefer HTTPS or a private reverse proxy for production.

Click **Test connection** in the capability editor: the server reads the endpoint status with these
settings (nothing is switched) and shows the state or the exact error. **Admin → Overview** also warns when
the API key variable is missing.

## 3. Test

Reserve the target, open a **power** session and run **Status**, then **Power on**. The result shows the
confirmed state, endpoint name and whether the node is connected.

## Errors

| DD response | What TargetHub shows | Typical fix |
| --- | --- | --- |
| 400 | DD rejected the request (check hub MAC, node ID and endpoint) | Fix the capability fields |
| 401 | DD API key is missing or was rejected | Set or rotate the env variable, `docker compose up -d` |
| 404 | DD node or endpoint not found | Wrong node/endpoint, or the node is not registered |
| 423 | DD hub is under emergency lock; power control is blocked | Clear the emergency on the DD side |
| 500 | DD failed to publish the command | DD/MQTT broker problem |
| no answer | DD unreachable | Network/firewall between server and DD; with Docker, the container must resolve and reach the DD host |

## Network notes

- With Docker, `localhost` inside the container is the container itself. Use the DD server's hostname or
  IP. For a DD server (or the mock) on the same Windows/macOS machine use `http://host.docker.internal:5003`.
- The TargetHub server must be able to reach DD. Agent-side or GPIO fallback power is intentionally not
  supported; expose DD on a server-reachable internal address instead.

## Trying it without hardware

`tools/simulators/dd_mock_server.py` implements the DD contract (including async confirmation, emergency
lock and failures) and `tools/demo_lab.py` wires it to demo targets. See
[Controller mocks](../development/simulators.md).

## Node 23 / relays 6-10

Create one Power capability for each physical relay. All five capabilities use the same DD server,
hub MAC and node ID (`23`); only the endpoint differs (`6`, `7`, `8`, `9`, `10`). Assign each
capability to the TargetHub target representing that board.

This keeps power ownership tied to the board reservation instead of exposing a shared relay panel:

```text
Target A -> DD node 23 -> endpoint 6
Target B -> DD node 23 -> endpoint 7
Target C -> DD node 23 -> endpoint 8
Target D -> DD node 23 -> endpoint 9
Target E -> DD node 23 -> endpoint 10
```

## Verification status

The driver is tested against the repository mock's currently documented contract (control, status, 202
semantics, 400/401/404/423/500, unconfirmed commands and cycle ordering). The supplied
`endpoint_control_api.docx` matches the implemented request paths, response fields, state values,
authentication header and asynchronous confirmation semantics. A focused automated test covers
node 23 endpoints 6 through 10.

The live DD URL, hub MAC, API key and endpoint-to-board mapping are deployment configuration and are
not stored in source. Before production use, run the DD section of the
[manual verification checklist](../MANUAL_VERIFICATION_CHECKLIST.md) against the real DD server.
