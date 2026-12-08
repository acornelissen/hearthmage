"""Hourly outdoor temperature from Open-Meteo, to set heating cost against.

This is the app's only call to the internet; everything else stays on the LAN.
It is opt-in (off until a location is set) and sends nothing but the location
rounded to 0.1 degree (about 10 km) and fixed parameters. The host and path are
constants, the connection is HTTPS with certificate checks, redirects are
refused, environment proxies are not used (``http.client`` never reads them),
and the reply is size-capped, time-limited as a whole and parsed strictly. Any failure is one
``WeatherError`` whose message never carries the reply body.

Import direction: ``settings`` may import this module. This module imports
``settings`` only inside ``_invalid`` (at call time), so there is no cycle.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlencode

log = logging.getLogger("hearthmage.weather")

HOST = "api.open-meteo.com"
PORT = 443
PATH = "/v1/forecast"
USER_AGENT = "hearthmage"  # generic on purpose: no version, host or contact detail
MAX_PAST_DAYS = 92  # Open-Meteo's documented limit
_TIMEOUT = 10.0  # seconds, for the connect and for each read
# Seconds for the whole exchange once connected, to the last byte (the
# connect and TLS handshake are bounded by the socket timeout above).
# The socket timeout above only limits each recv, so without this a server
# sending a byte every few seconds could hold the fetch for hours.
_DEADLINE = 20.0
_MAX_BYTES = 256 * 1024  # 92 days of hourly values is about 36 KiB
_CHUNK = 16 * 1024
_HOUR = 3600
_MAX_TS = 2**34  # year 2514; keeps a stray huge number out of SQLite
_MIN_TEMP = -90.0
_MAX_TEMP = 60.0
# Plain decimal text only: float() would also take "nan", "1e3", "1_0" and
# non-ASCII digits. A decimal comma is taken as a point ("52,1").
_COORD_RE = re.compile(r"[+-]?[0-9]{1,3}([.,][0-9]{1,12})?\Z")
_now = time.time  # indirection so tests can move the clock


class WeatherError(Exception):
    """The outdoor temperature could not be fetched. The message is short and
    safe to show or log; it never includes the reply body."""


def _invalid(field: str, message: str) -> Exception:
    from hearthmage.settings import InvalidSetting  # lazy: settings imports us

    return InvalidSetting(field, message)


def _coordinate(value, limit: float, field: str, message: str) -> float:
    if isinstance(value, str):
        text = value.strip()
        value = float(text.replace(",", ".")) if _COORD_RE.match(text) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(field, message)
    # Compared before float(): NaN and infinity fail it, and float() would
    # raise on a huge int.
    if not -limit <= value <= limit:
        raise _invalid(field, message)
    return round(float(value), 1) + 0.0  # -0.0 becomes 0.0


def check_latitude(value) -> float:
    """The latitude rounded to 0.1 degree, or InvalidSetting. Takes the form's
    text or a stored number."""
    return _coordinate(value, 90.0, "latitude", "Enter a latitude from -90 to 90, like 52.1.")


def check_longitude(value) -> float:
    """The longitude rounded to 0.1 degree, or InvalidSetting. Takes the form's
    text or a stored number."""
    return _coordinate(value, 180.0, "longitude", "Enter a longitude from -180 to 180, like 5.1.")


def request_path(lat: float, lon: float, past_days: int) -> str:
    """The path and query for one fetch. Only the rounded location and fixed
    parameters go in."""
    query = urlencode([
        ("latitude", f"{lat:.1f}"),
        ("longitude", f"{lon:.1f}"),
        ("hourly", "temperature_2m"),
        ("past_days", str(past_days)),
        ("forecast_days", "1"),  # 0 would leave out today's hours so far
        ("timeformat", "unixtime"),
        ("timezone", "GMT"),
    ])
    return f"{PATH}?{query}"


def fetch_outdoor(lat, lon, past_days: int) -> dict[int, float]:
    """Hourly outdoor temperature (C) by hour start (unix seconds, UTC) for
    the last ``past_days`` days and today up to now. Hours the service has
    no value for are left out, and so are hours still ahead (forecasts).
    Raises WeatherError on any failure."""
    try:
        lat = check_latitude(lat)
        lon = check_longitude(lon)
    except ValueError:  # InvalidSetting is a ValueError
        raise WeatherError("The location is not valid.") from None
    if isinstance(past_days, bool) or not isinstance(past_days, int) or not 0 <= past_days <= MAX_PAST_DAYS:
        raise WeatherError(f"past_days must be 0 to {MAX_PAST_DAYS}.")
    log.debug("fetching outdoor temperature for %.1f, %.1f (%d past days)", lat, lon, past_days)
    body = _get(request_path(lat, lon, past_days))
    return parse_reply(body, now=_now())


def _get(path: str) -> bytes:
    """One GET to the constant host. Returns the body of a 200 reply."""
    context = ssl.create_default_context()  # verifies the certificate and host name
    conn = http.client.HTTPSConnection(HOST, PORT, timeout=_TIMEOUT, context=context)
    watchdog = _Watchdog()
    try:
        try:
            conn.connect()
            # Hand over the socket itself: a reply that will close makes
            # http.client drop conn.sock while the response keeps reading.
            watchdog.arm(getattr(conn, "sock", None))
            if watchdog.fired:  # it fired before there was a socket to cut
                raise WeatherError(_TOO_LONG)
            conn.request("GET", path, headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Connection": "close",
            })
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise WeatherError(f"The weather service redirected (HTTP {resp.status}); not followed.")
            if resp.status != 200:
                raise WeatherError(f"The weather service answered HTTP {resp.status}.")
            body = _read_capped(resp)
        except WeatherError:
            raise
        except (OSError, http.client.HTTPException) as exc:  # ssl.SSLError and timeouts are OSError
            if watchdog.fired:
                raise WeatherError(_TOO_LONG) from None
            raise WeatherError(f"Could not reach the weather service ({type(exc).__name__}).") from None
        if watchdog.fired:  # a cut can also look like the end of the reply
            raise WeatherError(_TOO_LONG)
        return body
    finally:
        watchdog.stop()
        conn.close()


_TOO_LONG = "The weather service reply took too long."


class _Watchdog:
    """Shuts the armed socket once ``_DEADLINE`` has passed. That wakes a
    read blocked on it, so the whole exchange, headers and body included,
    ends in time however slowly the bytes come."""

    def __init__(self) -> None:
        self._sock = None
        self._lock = threading.Lock()  # so a cut never races the close
        self._stopped = False
        self.fired = False
        self._timer = threading.Timer(_DEADLINE, self._fire)
        self._timer.daemon = True
        self._timer.start()

    def _fire(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self.fired = True
            self._cut()

    def arm(self, sock) -> None:
        """Watch ``sock``; cut it at once if the deadline already passed."""
        with self._lock:
            self._sock = sock
            if self.fired and not self._stopped:
                self._cut()

    def _cut(self) -> None:
        if self._sock is not None:
            try:
                # The plain socket's shutdown, also for a TLS socket: it
                # acts on the file descriptor and leaves the TLS state alone.
                socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
            except OSError:
                pass  # already closed

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
        self._timer.cancel()


def _read_capped(resp) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(_CHUNK)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > _MAX_BYTES:
            raise WeatherError("The weather service reply is too large.")
        chunks.append(chunk)


def _no_constants(name: str):
    raise ValueError(name)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_reply(body: bytes, now: float) -> dict[int, float]:
    """The hour -> temperature map from an Open-Meteo reply, or WeatherError.
    Hours after ``now`` are dropped."""
    try:
        data = json.loads(body.decode("utf-8"), parse_constant=_no_constants)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise WeatherError("The weather service reply is not valid JSON.") from None
    if not isinstance(data, dict):
        raise WeatherError("The weather service reply is not a JSON object.")
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        raise WeatherError("The weather service reply has no hourly data.")
    times = hourly.get("time")
    temps = hourly.get("temperature_2m")
    if not isinstance(times, list) or not isinstance(temps, list) or len(times) != len(temps):
        raise WeatherError("The weather service reply has an unexpected shape.")
    result: dict[int, float] = {}
    for ts, temp in zip(times, temps):
        if isinstance(ts, bool) or not isinstance(ts, int) or not 0 <= ts <= _MAX_TS or ts % _HOUR:
            raise WeatherError("The weather service reply has a bad time.")
        if temp is None:
            continue  # no value for that hour yet
        # The range check comes first: it also refuses NaN and infinity, and
        # math.isfinite would raise on a huge int.
        if not _is_number(temp) or not _MIN_TEMP <= temp <= _MAX_TEMP or not math.isfinite(temp):
            raise WeatherError("The weather service reply has a bad temperature.")
        if ts > now:
            continue  # a forecast, not what happened
        result[ts] = float(temp)
    return result
