# Capabilities and limits

What the app can and cannot do over the hub's LAN protocol. For how each
screen works, see the [user manual](manual.md).

- **Zero-config first run and hub auto-discovery:** with no hub set, the app
  guides you to setup and can find the hub itself by scanning the local network
  (`OPS1/` probe per /24 address), matching each reply's IDU serial. No manual
  IP hunting required, though you can enter one by hand.
- **Works:** list zones, read room temperature + setpoint, set a zone's target
  temperature in half-degree steps, and turn a zone off (a 0 setpoint) — all
  locally.
- **Weekly schedules:** per-day heating blocks, written to the hub as native
  programs, with per-zone program on/off. The hub cannot serve schedule detail
  back over the LAN, so this app owns the definitions (stored locally) and
  pushes them in the background; the schedule page shows the sync state
  (pending / synced / failed). The sync state is persisted, and a background
  task re-pushes any failed zone from the stored schedule once the radiator is
  reachable again, so a push that failed while a radiator was asleep is not lost
  on restart.
- **Backup and restore:** the settings page exports your hub config and
  schedules as one JSON file and imports it back, and every change to those
  files is snapshotted automatically (kept under a `backups/` folder next to
  the config). Since the hub cannot return schedule detail over the LAN, this
  export is the only recovery path if the config directory is lost.
- **Energy monitoring:** per-radiator consumption read from the hub's run-time
  counters, shown as 7-day and monthly kWh bars with a whole-home total and
  optional cost (set a price per kWh). The poller sweeps energy hourly (one zone
  per cycle so it never stalls temperature polling), and the page also refreshes
  on demand; readings are cached to disk. (The counter framing is inferred and
  unconfirmed — a live attempt got `ER` from every radiator, so this data may not
  be available over the LAN on this hardware; see the [protocol notes](nexho-protocol.md).)
- **Home Assistant (MQTT):** an optional MQTT bridge publishes each zone as a
  Home Assistant climate entity (auto-discovered) and accepts temperature and
  off commands, so HomeKit, geofencing, and automations work through HA. It is
  off unless `HEARTHMAGE_MQTT_HOST` is set. **This app must stay the only thing
  that talks to the hub** (the hub handles one conversation at a time); point
  Home Assistant and every integration at this app over MQTT, never at the hub
  directly.
- **Holiday hold:** hold a zone at a frost temperature until a date, set on the
  hub itself so it keeps working (and auto-resumes) even while this app is off.
  Cancelling restores the zone's previous setpoint. Confirmed live.
- **Installable (PWA):** a web manifest and a small service worker let you add
  HearthMage to a phone's home screen and open it like an app. It stays LAN-only;
  the service worker caches the app shell for fast loads and shows the home page
  if a navigation fails offline.
- **History:** the poller's temperature readings and daily energy totals are
  logged to a small SQLite database, shown as per-zone temperature sparklines on
  a History page. This also retains energy history past the hub's own short
  window.
- **Per-radiator settings:** each zone has a settings page to lock the
  radiator's keypad, toggle open-window detection, and set the temperature-offset
  calibration, read from and written to the radiator over the LAN (confirmed
  live).
- **Observability:** structured logs of per-zone reads/writes, hub round-trip
  timing, and acks/timeouts (set `HEARTHMAGE_LOG_LEVEL=DEBUG` for the detail). A
  `/healthz` endpoint reports poller liveness, how long since the hub last
  answered, and per-zone freshness (200 when healthy, 503 when the hub has gone
  quiet or the app is unconfigured). The rooms page shows a banner when the hub
  has not answered for several poll intervals.
- **Not available:** scene presets (Boost, Party, and so on). Those have no
  single-packet opcode on the LAN, so day-to-day control is setpoint and off
  (a zone with an active program still follows its schedule).
- **RF flakiness, handled:** the hub reaches radiators over 868 MHz RF, which is
  slow and intermittent. A **background poller** thread reads the hub on an
  interval and keeps a per-zone cache, so the page loads instantly. Each zone
  hydrates on its own (loading -> reading), holds its last known value when the
  radiator goes quiet, and shows "Off / not responding" when a zone has never
  answered. Last-known readings survive restarts (cached on disk).

---
[Documentation index](README.md) · [Project README](../README.md)
