import json
import socket
import ssl
from urllib.parse import parse_qsl, urlsplit

import pytest

from hearthmage import weather
from hearthmage.settings import InvalidSetting
from hearthmage.weather import WeatherError, check_latitude, check_longitude, fetch_outdoor

NOW = 1_800_000_000  # on the hour
H = 3600


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self, n):
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk


class FakeConnection:
    """Stands in for http.client.HTTPSConnection: no socket, no DNS."""

    made = []
    status = 200
    body = b""
    fail = None

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.requests = []
        self.closed = False
        FakeConnection.made.append(self)

    def connect(self):
        pass

    def request(self, method, path, headers=None):
        if FakeConnection.fail is not None:
            raise FakeConnection.fail
        self.requests.append((method, path, headers))

    def getresponse(self):
        return FakeResponse(FakeConnection.status, FakeConnection.body)

    def close(self):
        self.closed = True


def reply(times, temps, **extra):
    return json.dumps({"hourly": {"time": times, "temperature_2m": temps}, **extra}).encode()


@pytest.fixture
def fake(monkeypatch):
    FakeConnection.made = []
    FakeConnection.status = 200
    FakeConnection.body = reply([NOW - H, NOW], [3.5, 4.0])
    FakeConnection.fail = None
    monkeypatch.setattr(weather.http.client, "HTTPSConnection", FakeConnection)
    monkeypatch.setattr(weather, "_now", lambda: NOW + 600)
    return FakeConnection


# ---- coordinates -------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    ("52.0907", 52.1), (" -33.86 ", -33.9), ("+5", 5.0), (52.04, 52.0), (90, 90.0),
    (-90.0, -90.0), ("-0.04", 0.0),
])
def test_latitude_is_rounded_to_a_tenth(value, expected):
    result = check_latitude(value)
    assert result == expected and isinstance(result, float)
    assert str(result) != "-0.0"


@pytest.mark.parametrize("value", [
    True, False, None, "", "abc", "nan", "inf", "1e1", "1_0", "52,,1", "5,2,1", ",5", "٥٢", "90.1", "-91",
    float("nan"), float("inf"), -float("inf"), 91, 10**400, [52.0],
])
def test_latitude_refuses_bad_values(value):
    with pytest.raises(InvalidSetting) as info:
        check_latitude(value)
    assert info.value.field == "latitude"


def test_longitude_range_and_rounding():
    assert check_longitude("4.8952") == 4.9
    assert check_longitude(-180) == -180.0
    assert check_longitude("179.96") == 180.0
    for bad in ("180.1", -181, True, float("nan"), "1e2"):
        with pytest.raises(InvalidSetting) as info:
            check_longitude(bad)
        assert info.value.field == "longitude"


# ---- fetch -------------------------------------------------------------------


def test_fetch_parses_the_hourly_temperatures(fake):
    assert fetch_outdoor(52.0907, 5.1214, past_days=30) == {NOW - H: 3.5, NOW: 4.0}
    [conn] = fake.made
    assert conn.closed


def test_request_goes_to_the_constant_host_over_verified_tls(fake):
    fetch_outdoor(52.1, 5.1, past_days=0)
    [conn] = fake.made
    assert (conn.host, conn.port) == ("api.open-meteo.com", 443)
    assert conn.timeout == pytest.approx(10.0)
    assert conn.context.verify_mode == ssl.CERT_REQUIRED and conn.context.check_hostname
    [(method, path, headers)] = conn.requests
    assert method == "GET" and urlsplit(path).path == "/v1/forecast"
    assert headers["User-Agent"] == "hearthmage"


def test_only_rounded_coordinates_and_fixed_parameters_are_sent(fake):
    fetch_outdoor(52.090712, -5.12149, past_days=30)
    [(_, path, _)] = fake.made[0].requests
    assert dict(parse_qsl(urlsplit(path).query)) == {
        "latitude": "52.1",
        "longitude": "-5.1",
        "hourly": "temperature_2m",
        "past_days": "30",
        "forecast_days": "1",
        "timeformat": "unixtime",
        "timezone": "GMT",
    }
    assert "52.09" not in path and "5.12" not in path


@pytest.mark.parametrize("lat, lon", [(91, 5), (52, 181), (float("nan"), 5), ("x", 5), (True, 5)])
def test_bad_location_is_refused_before_any_connection(fake, lat, lon):
    with pytest.raises(WeatherError):
        fetch_outdoor(lat, lon, past_days=1)
    assert fake.made == []


@pytest.mark.parametrize("days", [-1, 93, True, 1.5, "3"])
def test_bad_past_days_is_refused(fake, days):
    with pytest.raises(WeatherError):
        fetch_outdoor(52.1, 5.1, past_days=days)
    assert fake.made == []


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_refused(fake, status):
    fake.status = status
    with pytest.raises(WeatherError, match="redirect"):
        fetch_outdoor(52.1, 5.1, past_days=1)
    assert len(fake.made) == 1 and fake.made[0].closed  # nothing followed


@pytest.mark.parametrize("status", [204, 400, 429, 500])
def test_non_200_is_refused_without_the_body(fake, status):
    fake.status = status
    fake.body = b'{"error": true, "reason": "SECRET-BODY"}'
    with pytest.raises(WeatherError) as info:
        fetch_outdoor(52.1, 5.1, past_days=1)
    assert str(status) in str(info.value)
    assert "SECRET-BODY" not in str(info.value)


def test_oversize_reply_is_refused(fake):
    fake.body = b" " * (256 * 1024 + 1)
    with pytest.raises(WeatherError, match="too large"):
        fetch_outdoor(52.1, 5.1, past_days=1)


def test_reply_at_the_cap_is_read(fake):
    body = reply([NOW], [4.0])
    fake.body = body + b" " * (256 * 1024 - len(body))
    assert fetch_outdoor(52.1, 5.1, past_days=1) == {NOW: 4.0}


@pytest.mark.parametrize("exc", [
    socket.timeout("timed out"), ConnectionRefusedError(), ssl.SSLCertVerificationError("bad cert"),
    socket.gaierror("no such host"),
])
def test_network_failure_is_a_weather_error(fake, exc):
    fake.fail = exc
    with pytest.raises(WeatherError, match="Could not reach"):
        fetch_outdoor(52.1, 5.1, past_days=1)
    assert fake.made[0].closed


@pytest.mark.parametrize("body", [
    b"not json", b"\xff\xfe", b"[1, 2]", b'"text"', b"null",
    b'{"hourly": {"time": [1], "temperature_2m": [NaN]}}',
    b'{"hourly": {"time": [1], "temperature_2m": [Infinity]}}',
    b"[" * 100_000,
])
def test_bad_json_is_refused_without_the_body(fake, body):
    fake.body = body
    with pytest.raises(WeatherError) as info:
        fetch_outdoor(52.1, 5.1, past_days=1)
    assert "not" in str(info.value)


@pytest.mark.parametrize("data", [
    {},
    {"hourly": None},
    {"hourly": []},
    {"hourly": {"time": [NOW]}},
    {"hourly": {"temperature_2m": [1.0]}},
    {"hourly": {"time": NOW, "temperature_2m": 1.0}},
    {"hourly": {"time": [NOW, NOW - H], "temperature_2m": [1.0]}},
    {"hourly": {"time": "abc", "temperature_2m": "abc"}},
])
def test_wrong_shape_is_refused(fake, data):
    fake.body = json.dumps(data).encode()
    with pytest.raises(WeatherError):
        fetch_outdoor(52.1, 5.1, past_days=1)


@pytest.mark.parametrize("ts", [NOW + 1, float(NOW), str(NOW), None, True, -H, 2**40, 10**30])
def test_bad_time_is_refused(fake, ts):
    fake.body = reply([ts], [1.0])
    with pytest.raises(WeatherError, match="time"):
        fetch_outdoor(52.1, 5.1, past_days=1)


@pytest.mark.parametrize("temp", [60.1, -90.5, 1000, 10**400, "5", True, [1.0], {"v": 1}])
def test_bad_temperature_is_refused(fake, temp):
    fake.body = json.dumps({"hourly": {"time": [NOW], "temperature_2m": [temp]}}).encode()
    with pytest.raises(WeatherError, match="temperature"):
        fetch_outdoor(52.1, 5.1, past_days=1)


def test_nulls_are_skipped_and_limits_kept(fake):
    fake.body = reply([NOW - 3 * H, NOW - 2 * H, NOW - H, NOW], [None, -90, 60, None])
    assert fetch_outdoor(52.1, 5.1, past_days=1) == {NOW - 2 * H: -90.0, NOW - H: 60.0}


def test_hours_still_ahead_are_dropped(fake):
    fake.body = reply([NOW, NOW + H, NOW + 2 * H], [4.0, 5.0, 6.0])
    assert fetch_outdoor(52.1, 5.1, past_days=1) == {NOW: 4.0}


def test_values_are_floats(fake):
    fake.body = reply([NOW], [4])
    result = fetch_outdoor(52.1, 5.1, past_days=1)
    assert result == {NOW: 4.0} and isinstance(result[NOW], float)


def test_nothing_is_logged_above_debug(fake, caplog):
    caplog.set_level("DEBUG", logger="hearthmage.weather")
    fetch_outdoor(52.0907, 5.1214, past_days=1)
    assert all(r.levelname == "DEBUG" for r in caplog.records)
    assert "52.09" not in caplog.text


def test_module_has_no_settings_import_at_load():
    # settings.py may import weather; weather must only import settings lazily.
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(weather))
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = [a.name for n in top for a in n.names] + [n.module for n in top if isinstance(n, ast.ImportFrom)]
    assert not any(name and "settings" in name for name in names)


# ---- whole-reply deadline -----------------------------------------------------


def _trickle_server(head: bytes, trickle: bytes):
    """A loopback server that answers one request with ``head`` at once, then
    ``trickle`` one byte every 0.2 s, stopping after 8 s or when the client
    goes. Returns its port."""
    import threading
    import time

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def serve():
        conn, _ = listener.accept()
        listener.close()
        with conn:
            request = b""
            while b"\r\n\r\n" not in request:
                data = conn.recv(4096)
                if not data:
                    return
                request += data
            try:
                conn.sendall(head)
                stop = time.monotonic() + 8.0
                for byte in trickle:
                    if time.monotonic() > stop:
                        return
                    conn.sendall(bytes([byte]))
                    time.sleep(0.2)
            except OSError:
                return  # the client cut the connection

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def _to_loopback(monkeypatch, port):
    """Point the module's HTTPS connection at a plain-HTTP loopback server."""
    import http.client

    def connect(host, port_, timeout=None, context=None):
        return http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)

    monkeypatch.setattr(weather.http.client, "HTTPSConnection", connect)
    monkeypatch.setattr(weather, "_DEADLINE", 1.0)


@pytest.mark.parametrize("head, trickle", [
    # The body arrives a byte at a time: each recv is quick, the whole is not.
    (b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n", b"{" * 100),
    # A reply that will close hands the socket to the response
    # (http.client sets conn.sock to None); it must still be cut.
    (b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nConnection: close\r\n\r\n", b"{" * 100),
    # Neither a length nor chunking: read until close, same hand-over.
    (b"HTTP/1.1 200 OK\r\n\r\n", b"{" * 100),
    # So do the headers.
    (b"HTTP/1.1 200 OK\r\n", b"X-Slow: " + b"a" * 100),
])
def test_a_trickling_reply_is_cut_at_the_deadline(monkeypatch, head, trickle):
    import time

    _to_loopback(monkeypatch, _trickle_server(head, trickle))
    started = time.monotonic()
    with pytest.raises(WeatherError, match="took too long"):
        weather._get("/v1/forecast")
    assert time.monotonic() - started < 2.0  # the deadline (1 s) plus a margin


@pytest.mark.parametrize("text, want", [("52,14", 52.1), ("-0,04", 0.0), (" 5,1 ", 5.1), ("+52,1", 52.1)])
def test_a_decimal_comma_is_read_as_a_point(text, want):
    assert check_latitude(text) == want
    assert check_longitude(text) == want
