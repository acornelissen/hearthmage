# Deploy as a service

Two deploy targets are provided; pick the one that matches your host.

- [macOS (launchd)](#macos-launchd)
- [Linux (systemd)](#linux-systemd)
- [NAS (Docker)](#nas-docker)

## macOS (launchd)

Runs as your login account, using the repo's venv and the config under
`~/.config/hearthmage` — no root, no dedicated user. Edit the absolute paths
in `deploy/local.hearthmage.plist` (project directory, your home) to match
your machine, then:

    cp deploy/local.hearthmage.plist ~/Library/LaunchAgents/
    launchctl load -w ~/Library/LaunchAgents/local.hearthmage.plist

It starts at login and restarts on exit. Logs go to
`~/Library/Logs/hearthmage.log` (and `.err.log`). To stop and remove:

    launchctl unload -w ~/Library/LaunchAgents/local.hearthmage.plist

## Linux (systemd)

Copy the project to `/opt/hearthmage`, create the venv there, then create
`/opt/hearthmage/.env` (the unit requires it; see `.env.example`). The unit
sandboxes the service (`ProtectHome=true`), so the default config path under
`~/.config` is not writable — point the config into the app directory:

    HEARTHMAGE_CONFIG_FILE=/opt/hearthmage/config.json

Then:

    sudo useradd --system --no-create-home hearthmage
    sudo chown -R hearthmage:hearthmage /opt/hearthmage
    sudo cp deploy/hearthmage.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now hearthmage

## NAS (Docker)

`Dockerfile` and `deploy/docker-compose.yml` run HearthMage as a container.
The compose file uses **host networking on purpose**: the app finds the hub by
sweeping the LAN, which only works when the container shares the host's
network. That also means no port mapping — the app listens on the host
directly (default 8080; on Synology, DSM's own 5000/5001 don't clash).

On a Synology NAS:

1. Copy this repo to a shared folder on the NAS.
2. In **Container Manager**, create a **Project** pointing at
   `deploy/docker-compose.yml`. It builds the image from the `Dockerfile` at
   the repo root.
3. Start the project. Open `http://<nas-ip>:8080`.

State (config, schedules, `history.db`, backups) lives in a named Docker
volume (`hearthmage-data`) mounted at `/data`. A named volume inherits the
image's uid-`10001` ownership automatically, so there is no folder to create
or `chown` — this is what makes it painless on a NAS with no shell access. To
move settings in or out, use the app's **Export** / **Restore** backup buttons
on the settings page rather than touching the volume directly.

Set a password and MQTT broker (and, if auto-discovery doesn't find the hub,
a fixed `HEARTHMAGE_BASE_IP`) by uncommenting the `environment` entries in the
compose file. If you change `HEARTHMAGE_PORT`, the image's health check still
asks port 8080 and will report the container unhealthy. To build and run it
anywhere Docker is present:

    docker compose -f deploy/docker-compose.yml up -d --build

---
[Documentation index](README.md) · [Project README](../README.md)
