# Security

HearthMage is built for a home LAN. This page lists what protects it and what
it expects from you.

- **LAN-only.** The Nexho hub has no auth on its LAN interface. Never
  port-forward or expose it (or this app) to the internet.
- **One optional internet call.** If you set a location under Settings >
  Outdoor temperature, the app asks `api.open-meteo.com` once an hour, over
  HTTPS, for the outdoor temperature there. It sends only the location rounded
  to 0.1 degree (about 10 km). Leave the location blank and nothing leaves
  your network.
- **Optional password.** By default the app is open to anyone on the LAN, which
  is fine on a trusted home network. On a shared or untrusted network (guest
  wifi, IoT VLAN), set `HEARTHMAGE_PASSWORD` to require a sign-in: the app is then
  the only thing that can control the heaters, since the hub itself can't
  authenticate. Mutating requests also get a same-origin (CSRF) check.
- **Sessions (with a password).** Each signed-in browser gets its own random
  session, kept server-side in `sessions.json` next to the config (mode 0600;
  only a SHA-256 of each session id is stored). A session not used for 90 days
  expires; Settings lists the signed-in devices and can sign out one or all
  others. Changing `HEARTHMAGE_PASSWORD` or `HEARTHMAGE_SECRET_KEY` signs every
  device out. The cookie is `HttpOnly`, `SameSite=Strict`, and `Secure` when
  the request came over HTTPS (directly or via a trusted proxy's
  `X-Forwarded-Proto`). Upgrading from a version before per-device sessions
  signs every device out once.
- **Sign-in throttle (with a password).** Per client address, five wrong
  passwords are free; after that each try waits 1 s, doubling up to 15
  minutes. A try inside the wait gets `429`, is not checked and changes
  nothing, so the wait always ends on schedule, at most 15 minutes after the
  last checked try. More than 20 failures across all addresses without a
  10-minute pause slows every sign-in the same way, so many addresses (or
  rotating within an IPv6 range) cannot brute force. Known addresses skip that
  global slowdown (their own wait still applies): one that signed in correctly
  in the last 90 days, or that a session in `sessions.json` was opened from,
  so a restart or a password change does not forget them. Devices already
  signed in are never slowed. A correct password clears that address.
- **Limit: an attacker who shares your address.** If an attacker reaches the
  app from the same address as you (for example through a proxy that is not
  listed in `HEARTHMAGE_TRUSTED_PROXIES`, so every client shows the proxy's
  address), the app cannot tell you apart: you share one wait. Signed-in
  devices are unaffected. Each wait lasts at most 15 minutes, but someone
  retrying every second will usually take the next try before you do, so sign
  in from a device that is already signed in, or list the proxy as trusted. The throttle lives in memory and resets when
  the app restarts. Failed sign-ins are logged at `WARNING` with the address.
- **HSTS (HTTPS only).** Every response that came over HTTPS (directly or via
  a trusted proxy's `X-Forwarded-Proto`), password or not, carries
  `Strict-Transport-Security: max-age=31536000`; plain-HTTP responses never do.
  HSTS and the `Secure` cookie bind to the host name on every port, so do not
  also open the same name over plain HTTP (e.g. `https://heat.example.com` via
  the proxy and `http://heat.example.com:8080` direct): use the IP or another
  name for direct access.
- **Bind deliberately.** `HEARTHMAGE_BIND` defaults to `0.0.0.0` (all interfaces).
  To limit exposure, bind to a specific LAN address, or bind to `127.0.0.1` and
  put a reverse proxy (with TLS) in front.
- **Known host names only.** The app answers only when the browser reached it
  by an IP address, `localhost`, a single-label name (`nas`), or a name ending
  in `.local`, `.lan`, `.home.arpa` or `.internal`. Any other name gets
  `400 Unknown host`; this stops DNS rebinding, where a web page re-points its
  own domain at the app. Add other names to `HEARTHMAGE_ALLOWED_HOSTS`
  (comma-separated, exact; `*.example.com` matches one level of subdomain).
  Prefer exact names: a wildcard over a suffix other people can register
  under (`*.duckdns.org`, `*.co.uk`) lets anyone with a sibling name rebind.
- **Reverse proxy.** `X-Forwarded-Host`, `X-Forwarded-Proto`,
  `X-Forwarded-Port` and `X-Forwarded-For` (the client address for the
  throttle and the devices list) count only from addresses in
  `HEARTHMAGE_TRUSTED_PROXIES`; from anyone else they are ignored. The proxy
  must set `X-Forwarded-Host` itself (overwriting any value the client sent),
  append the client to `X-Forwarded-For`, and pass `Host` through unchanged
  or as its upstream address; both must pass the host check above.
- **Start it with `python run.py`**, not the `uvicorn` command line: the CLI
  turns on uvicorn's own proxy-header handling, which trusts `X-Forwarded-For`
  and `X-Forwarded-Proto` from `127.0.0.1` before the app's check runs.

## Also built in

- **No sign-in for `/healthz`.** It answers without a session even when a
  password is set, so a monitor or the Docker health check can read it. It
  reports whether the hub is answering and how fresh each zone is.
- **Response headers.** Every response carries a Content-Security-Policy
  without `unsafe-inline`, plus `nosniff`, frame, referrer and permissions
  policies. The API docs pages (`/docs`, `/openapi.json`) are off.
- **Upload limits.** A form post is capped at 64 KiB and a backup import at
  about 1 MiB; anything larger gets `413`.
- **Hub and broker stay on the LAN.** The hub address must be a private IPv4
  address. The MQTT broker must be a private address, loopback or a LAN name,
  and is checked again each time the app connects. The stored MQTT password is
  only ever sent to the broker it was entered for.
- **Private files.** The config, sessions, schedules, history and backups are
  written owner-only (mode 0600; the `backups/` folder 0700).
- **Exports hold no secrets.** A backup export leaves out the session key, the
  MQTT password, the outdoor location and the times each room is in use.

## Reaching it from outside

**Use Tailscale.** Install Tailscale on the NAS and open the app
from your tailnet, by the NAS's Tailscale IP (works as is) or its MagicDNS name:
set `HEARTHMAGE_ALLOWED_HOSTS` to that exact name (e.g.
`nas.tail1234.ts.net`). Tailscale needs no proxy setting: do not add
`127.0.0.1` to `HEARTHMAGE_TRUSTED_PROXIES` because of it (with userspace
networking, tailnet connections can arrive from `127.0.0.1`). Never
port-forward the app or the hub on your router.

---
[Documentation index](README.md) · [Project README](../README.md)
