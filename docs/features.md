# Capabilities and limits

What the app can and cannot do over the hub's LAN protocol. For how each
screen works, see the [user manual](manual.md). For the wire detail behind each
claim, see the [protocol notes](nexho-protocol.md).

## Setup

- **Zero-config first run.** With no hub set, the app sends you to Settings.
- **Hub discovery.** **Scan network** sweeps the /24 of each LAN interface with
  one `OPS1/` probe per address and lists each hub it finds with its IDU serial.
  You can also enter the hub's IP by hand.
- **Installable (PWA).** A web manifest and a small service worker let you add
  HearthMage to a phone's home screen. It stays LAN-only; the worker caches the
  app shell and shows the home page if a navigation fails offline.

## Room control

- **Read:** each zone's room temperature and target.
- **Set a target** from 5 to 30 C in half-degree steps.
- **Off.** Sent as a 1 C target, because the vendor's own off command (`*T0`)
  did not reliably turn radiators off.
- **Follows the hub.** A change made on the radiator's keypad or in the
  manufacturer's app shows up on the room card.
- **A target the radiator does not confirm is kept.** The card says "Not
  confirmed" and the app re-sends with growing pauses. After two hours without
  an answer it stops, shows the last known target and says the change was not
  delivered.

## Weekly schedules

- **Native programs.** Up to six time frames a day, written to the radiator as
  its own weekly program, with program on/off per zone. The radiator runs it
  even while the app is off.
- **This app owns the week.** Once you set a schedule here, the app stores it
  and is the source of truth.
- **Every push is verified.** After writing, the app reads each day and the
  program state back from the radiator and marks the zone synced only if both
  match. The schedule page shows pending, synced or failed.
- **Failed pushes are retried** in the background, from one minute up to every
  30 minutes, and survive a restart.
- **Hourly drift check.** If something else switched a zone's program on or
  off, the app switches it back (at most three tries a day; skipped during a
  holiday).
- **Load from radiator.** The schedule page can read the week a radiator
  holds, preview it and adopt it.

## Holiday hold

- Keeps a zone low until a date and time, then goes back to the weekly
  schedule or to a temperature you choose. The hold is set on the hub, so it
  works and ends on its own while the app is off.
- Cancelling restores the zone's previous target.

## Radiator settings

- Per radiator: keypad lock, open-window detection, anti-ice temperature
  (0 to 17 C) and sensor offset (-9.9 to +9.9 C).
- A setting is shown only when two reads agree. Only the settings you changed
  are written, and never one whose read failed.

## History

- **Charts.** 24-hour and 30-day charts per room of temperature and target,
  plus the outdoor temperature when a location is set.
- **Retention.** Readings are kept for 30 days in a SQLite database; hourly
  summaries are kept for good.
- **Heating nobody asked for.** The app lists times a room warmed quickly while
  its target was well below the room temperature, with the radiator's status
  replies from the start and end of each. A temperature rise alone cannot
  confirm electricity use.

## Energy and savings

- **Hub energy counters: not available in practice.** The app can read the
  hub's consumption counters and draw daily and monthly kWh bars, but the
  framing is inferred and a live read got `ER` from every radiator.
- **Estimates instead.** For a room without counters, the app estimates heating
  hours from its temperature history. With the radiator power (watts per room)
  and a price per kWh set, it also shows kWh and cost. These are estimates, not
  meter readings, and the page says so.
- **Room model.** After enough history the app fits how each room warms and
  cools, and uses that for the estimate. Until then it counts the time the room
  was below its target.
- **Ways to save.** Advice from the history: what one degree lower would save,
  how long the room takes to warm up, a room that never reaches its target,
  heating overnight, and similar.
- **Times in use.** You can enter when each room is normally used. The advice
  then covers heating while the room was empty, rooms cold on arrival and
  schedule time frames that heat an empty room. This is advice only: it never
  changes a schedule or a target.

## Outdoor temperature (optional)

- With a location set, the app fetches the outdoor temperature once an hour
  from `api.open-meteo.com` over HTTPS, sending only the location rounded to
  0.1 degree. It sharpens the estimates and adds a line to the charts.
- This is the app's only internet call. Leave the location blank and nothing
  leaves your network.

## Home Assistant (MQTT)

- An optional bridge publishes each zone as an auto-discovered climate entity
  with modes off and heat. Set the broker on the Settings page or with
  `HEARTHMAGE_MQTT_HOST`; the broker must be on the LAN.
- **Heat** restores the zone's last target. Retained commands are ignored.
- **This app must stay the only thing that talks to the hub**, which handles
  one conversation at a time. Point Home Assistant and every integration at
  this app over MQTT, never at the hub.

## Privacy and access

- **Cloud reporting switch.** Settings shows whether the hub is sending data
  to the manufacturer's server and can turn that off. It may not close the
  vendor's remote-control relay; see the protocol notes.
- **Optional password** with per-device sessions; see [security](security.md).

## Backup and restore

- Settings exports the config and schedules as one JSON file and imports it
  back. Every change is also snapshotted under `backups/` next to the config.
- Exports leave out the session key, the MQTT password, the outdoor location
  and the times each room is in use.

## Reliability

- **Slow radio, handled.** The hub reaches radiators over 868 MHz RF, which is
  slow and intermittent. A background poller keeps a per-zone cache, so pages
  load at once and never wait on the hub.
- **Quiet radiators.** A room keeps its last reading when its radiator goes
  quiet, and shows "No answer" after ten minutes. Last readings survive a
  restart.
- **Stale hub banner.** The rooms page says so when the hub itself has stopped
  answering.

## Observability

- Structured logs of reads, writes, round-trip times, acks and timeouts
  (`HEARTHMAGE_LOG_LEVEL=DEBUG` for the detail).
- `/healthz` reports poller liveness, time since the hub last answered and
  per-zone freshness: 200 when healthy, 503 when the hub has gone quiet or the
  app is unconfigured.
- `HEARTHMAGE_WIRE_CAPTURE` keeps every hub exchange for named zones in the
  history database for 30 days, for diagnosis.

## Not available

- **Scene presets** (Boost, Party and so on). They have no single-packet
  command on the LAN, so day-to-day control is target and off. A zone with an
  active program still follows its schedule.
- **Metered energy use**, as above: the counters do not answer on this
  hardware.
- **Remote access.** The app is LAN-only by design; use Tailscale to reach it
  from outside (see [security](security.md)).

---
[Documentation index](README.md) · [Project README](../README.md)
