# Setup and configuration

## Setup

1. Install the runtime: `mise install` (creates and activates `.venv`).
2. Install dependencies: `pip install -e ".[dev]"` (add the `mqtt` extra —
   `pip install -e ".[dev,mqtt]"` — only if you want the Home Assistant bridge).
3. Run the tests: `pytest`.
4. Dependency lock: `requirements.lock` pins every runtime and `mqtt` dependency
   by hash and is what the Docker build installs. Regenerate it after changing
   `pyproject.toml` with `mise run lock`; `mise run lock-check` fails if it has drifted.
5. Start it: `python run.py`, then open `http://<host>:8080/`.

## First run

The app needs no configuration to start. On the first visit it detects that no
hub is set and redirects you to the settings page, where you either:

- press **Scan network** to discover the hub automatically — it sweeps the /24
  of each LAN interface (at most four; VPN, tunnel, point-to-point and
  Docker/VM bridge interfaces are skipped) with one `OPS1/` UDP probe per
  address and lists any hub it finds with its IDU serial, so you can pick it
  with one click; or
- type the hub's IP by hand (find it in your router's DHCP table and reserve a
  static lease — the hub drops all TCP but answers UDP `OPS1/` on port 6653).

Save the hub and you land on the rooms page. Zone names are edited on the same
settings page. `HEARTHMAGE_BASE_IP` can seed the hub address for a headless start,
but the UI-saved value always wins.

## Configuration

Settings are stored in a JSON config file, edited through the web UI.
Environment variables seed defaults so the app can also be configured headless;
a value saved through the UI wins over its environment seed.

Several sidecar files are written next to the config file: `readings.json`
(last-known temperatures), `schedules.json` (weekly programs), `energy.json`
(last energy reading per zone), `history.db` (SQLite temperature/energy
history), `sync.json` (schedule-sync state), `holiday.json` (holiday holds),
`sessions.json` (signed-in devices, only with a password), `occupancy.json`
(the times each room is in use), `models.json` (what the app has learned about
how each room warms and cools), and a `backups/` folder of timestamped
config/schedule snapshots. Back up the config and schedules with the Settings
page's export. `occupancy.json` is left out of exports on purpose and has to be
re-entered if lost. The rest are caches or history that repopulate on their own.

| Var | Meaning | Default |
| --- | --- | --- |
| `HEARTHMAGE_CONFIG_FILE` | Config file location (readings and schedules are stored beside it) | `~/.config/hearthmage/config.json` |
| `HEARTHMAGE_BASE_IP` | Hub LAN IP (seed; the UI-saved value wins). Must be an IPv4 address in 10/8, 172.16/12 or 192.168/16; anything else is ignored with a warning | — |
| `HEARTHMAGE_HUB_PORT` | Hub UDP port | `6653` |
| `HEARTHMAGE_ZONE_NAMES` | `id:name` pairs, comma-separated | zones show as "Zone N" |
| `HEARTHMAGE_BIND` / `HEARTHMAGE_PORT` | Web server bind / port | `0.0.0.0` / `8080` |
| `HEARTHMAGE_FAKE=1` | In-memory demo data, no hub | off |
| `HEARTHMAGE_LOG_LEVEL` | Log verbosity (`DEBUG`/`INFO`/`WARNING`) | `INFO` |
| `HEARTHMAGE_OFF_ZERO` | Test switch: zone ids, comma-separated. Off is sent to these zones as the vendor's `*T0` instead of a 1 C setpoint | off |
| `HEARTHMAGE_WIRE_CAPTURE` | Diagnostic: zone ids, comma-separated. Keeps every hub exchange in the history database for 30 days and reads those zones' status either side of each half hour | off |
| `HEARTHMAGE_PRICE_PER_KWH` | Unit price seed for cost estimates | `0` |
| `HEARTHMAGE_MQTT_HOST` | MQTT broker host (enables the HA bridge; also set on the Settings page, which then wins). A 10/8, 172.16/12 or 192.168/16 address, loopback, or a single-label, `.local`, `.lan`, `.home.arpa` or `.internal` name; anything else is ignored with a warning | off |
| `HEARTHMAGE_MQTT_PORT` / `_USERNAME` / `_PASSWORD` | Broker port and credentials | `1883` / — / — |
| `HEARTHMAGE_MQTT_BASE_TOPIC` / `_NODE_ID` | Topic prefix and device node id | `hearthmage` / `hub` |
| `HEARTHMAGE_PASSWORD` | Require this password to use the app | off (open) |
| `HEARTHMAGE_SECRET_KEY` | Key that ties sessions to the current password (changing it signs everyone out) | generated and stored |
| `HEARTHMAGE_ALLOWED_HOSTS` | Extra host names the app answers to, comma-separated (`*.` = one subdomain level) | IPs, `localhost`, single-label and `.local`/`.lan`/`.home.arpa`/`.internal` names only |
| `HEARTHMAGE_TRUSTED_PROXIES` | Reverse-proxy IPs or CIDRs whose `X-Forwarded-Host`/`-Proto`/`-Port`/`-For` are honoured | none (headers ignored) |

---
[Documentation index](README.md) · [Project README](../README.md)
