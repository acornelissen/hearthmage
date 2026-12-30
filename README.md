<p align="center">
  <img src="docs/images/header.svg" alt="HearthMage: local control for Farho Nexho NT heating. LAN-only, no cloud, no account." width="100%">
</p>

# HearthMage

LAN-only web app to control **Farho "Nexho NT"** electric-heating hubs (for
ELKAtherm / Farho radiators) directly over the local network. No vendor cloud,
no proprietary app, no credentials.

The hub speaks an unauthenticated plaintext UDP protocol on port 6653,
worked out by observing the hub on the LAN and validated against real hardware.

<p align="center">
  <img src="docs/images/desktop-rooms.png" alt="The rooms screen, with each room's temperature and target" width="80%">
</p>

## What it does

- Room temperatures and targets in half-degree steps, and off.
- Weekly schedules and holiday holds, stored on the hub.
- History charts, energy estimates and ways to save.
- Optional Home Assistant bridge over MQTT.
- Installs to a phone's home screen.

See [capabilities and limits](docs/features.md) for the detail.

## Quick start

    mise install               # Python and a .venv
    pip install -e ".[dev]"    # add ",mqtt" for the Home Assistant bridge
    python run.py              # then open http://<host>:8080/

On the first visit the app sends you to Settings, where **Scan network** finds
the hub. To try it without a hub: `HEARTHMAGE_FAKE=1 python run.py`.

## Security in brief

- **Keep it on the LAN.** The hub has no authentication. Never port-forward the
  hub or this app; use Tailscale to reach it from outside.
- **Set `HEARTHMAGE_PASSWORD`** on a shared or untrusted network. Without it,
  anyone on the LAN can use the app.
- **Start it with `python run.py`**, not the `uvicorn` command line.

Read the [security notes](docs/security.md) before you deploy.

## Documentation

| Page | What is in it |
| --- | --- |
| [User manual](docs/manual.md) | Every screen, with screenshots |
| [Setup and configuration](docs/configuration.md) | Install, first run, environment variables, data files |
| [Deployment](docs/deployment.md) | macOS (launchd), Linux (systemd), NAS (Docker) |
| [Security](docs/security.md) | Password, sessions, host names, reverse proxy, remote access |
| [Capabilities and limits](docs/features.md) | What works over the LAN and what does not |
| [Nexho protocol](docs/nexho-protocol.md) | The hub's wire protocol, confirmed and inferred |

The full index is in [docs/](docs/README.md).
