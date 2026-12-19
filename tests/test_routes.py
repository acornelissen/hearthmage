import json

import pytest
from fastapi.testclient import TestClient

from hearthmage.app import app, get_client
from hearthmage.domain import HearthError, Room
from hearthmage.fake_client import FakeHearthClient
from hearthmage.schedule import Block


@pytest.fixture()
def client() -> TestClient:
    fake = FakeHearthClient(
        [Room("1", "Living Room", 19.5, 21.0, is_off=False, min_temp=5.0, max_temp=30.0)]
    )
    app.dependency_overrides[get_client] = lambda: fake
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_index_lists_rooms(client: TestClient):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Living Room" in resp.text
    assert "21" in resp.text  # target in the readout / input


def test_zone_status_returns_readout(client: TestClient):
    resp = client.get("/rooms/1/status")
    assert resp.status_code == 200
    assert 'id="readout-1"' in resp.text
    assert "Target 21" in resp.text


def test_zone_status_unknown_zone_does_not_crash(client: TestClient):
    resp = client.get("/rooms/99/status")
    assert resp.status_code == 200
    assert 'id="readout-99"' in resp.text


def test_set_temperature_returns_updated_readout(client: TestClient):
    resp = client.post("/rooms/1/temperature", data={"temperature": "22"})
    assert resp.status_code == 200
    assert 'id="readout-1"' in resp.text
    assert "Target 22" in resp.text


def test_set_temperature_off_shows_off(client: TestClient):
    resp = client.post("/rooms/1/temperature", data={"temperature": "0"})
    assert resp.status_code == 200
    assert "Off" in resp.text
    assert "Target" not in resp.text  # off, so no target line


def test_set_temperature_half_degree_shows_one_decimal(client: TestClient):
    resp = client.post("/rooms/1/temperature", data={"temperature": "20.5"})
    assert resp.status_code == 200
    assert "Target 20.5" in resp.text


def test_readout_carries_the_hub_target_for_the_target_box(client: TestClient):
    # The page script copies this into the target box so the box follows the hub.
    resp = client.get("/rooms/1/status")
    assert 'data-target="21.0"' in resp.text


def test_readout_target_is_empty_when_the_zone_is_off(client: TestClient):
    resp = client.post("/rooms/1/temperature", data={"temperature": "0"})
    assert 'data-target=""' in resp.text


def test_readout_has_no_target_when_the_zone_is_unknown(client: TestClient):
    # No hub value to show, so the target box must be left alone.
    resp = client.get("/rooms/99/status")
    assert "data-target" not in resp.text


def test_target_box_reads_off_when_the_zone_is_off(client: TestClient):
    client.post("/rooms/1/temperature", data={"temperature": "0"})
    resp = client.get("/")
    box = resp.text.split('class="setpoint-input"')[1].split(">")[0]
    assert 'placeholder="Off"' in box
    assert 'value=""' in box


def test_off_button_follows_the_hub_like_the_target_box(client: TestClient):
    # The Off button is rendered disabled when the zone is off. It sits outside
    # the polled readout, so the page script must keep it in step, or a zone
    # that was off at page load could never be turned off again without a reload.
    client.post("/rooms/1/temperature", data={"temperature": "0"})
    page = client.get("/").text
    button = page.split('class="off"')[1].split(">")[0]
    assert "disabled" in button  # server-rendered state when off
    assert '/static/target-box.js' in page
    script = client.get("/static/target-box.js").text
    assert "'.setpoint-off button'" in script
    assert "off.disabled = hub === ''" in script


@pytest.mark.parametrize("silent_for, text", [
    (2700.0, "over 45 min"),
    (3 * 3600.0, "over 3 h"),
])
def test_readout_says_when_the_radiator_has_stopped_answering(silent_for, text):
    fake = FakeHearthClient([
        Room("1", "Lounge", 15.8, 10.0, is_off=False, min_temp=5.0, max_temp=30.0,
             silent_for=silent_for)
    ])
    app.dependency_overrides[get_client] = lambda: fake
    try:
        page = TestClient(app).get("/rooms/1/status").text
    finally:
        app.dependency_overrides.clear()
    assert "hasn&rsquo;t answered for " + text in page
    assert "Showing the last reading" in page
    assert "No answer" in page  # the state chip must not claim Idle/Heating
    assert "Idle" not in page and "At target" not in page


def test_readout_says_when_a_target_is_not_confirmed_yet():
    fake = FakeHearthClient([
        Room("1", "Lounge", 15.8, 21.0, is_off=False, min_temp=5.0, max_temp=30.0,
             unconfirmed=True)
    ])
    app.dependency_overrides[get_client] = lambda: fake
    try:
        page = TestClient(app).get("/rooms/1/status").text
    finally:
        app.dependency_overrides.clear()
    assert "Target 21.0" in page and 'data-target="21.0"' in page  # the wanted target stays
    assert "hasn&rsquo;t confirmed" in page and "Still trying" in page
    assert "Not confirmed" in page  # the chip must not claim Heating
    assert "Heating" not in page


def test_readout_has_no_silence_note_for_a_radiator_that_answers(client: TestClient):
    page = client.get("/rooms/1/status").text
    assert "answered" not in page and "No answer" not in page


def test_setpoint_request_is_logged_with_value_and_client(client: TestClient, caplog):
    with caplog.at_level("INFO", logger="hearthmage.setpoint"):
        client.post("/rooms/1/temperature", data={"temperature": "22"})
    messages = [r.getMessage() for r in caplog.records if r.name == "hearthmage.setpoint"]
    assert messages == ["zone '1' target 22.0 requested by testclient"]


def test_set_temperature_error_shows_message(client: TestClient):
    resp = client.post("/rooms/99/temperature", data={"temperature": "22"})
    assert resp.status_code == 200
    assert 'role="alert"' in resp.text


def test_index_survives_unreachable_hub():
    class BoomClient:
        def list_rooms(self):
            raise HearthError("hub unreachable")

        def set_temperature(self, room_id, temperature):  # pragma: no cover
            raise HearthError("hub unreachable")

    app.dependency_overrides[get_client] = lambda: BoomClient()
    try:
        resp = TestClient(app).get("/")
        assert resp.status_code == 200  # graceful, not a 500
        assert 'role="alert"' in resp.text
    finally:
        app.dependency_overrides.clear()


def _unconfigured(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "_client_hub", None)
    return appmod


def test_setup_redirect_when_unconfigured(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).get("/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"


def test_settings_page_renders_setup_form(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert "Hub IP" in resp.text


def test_discover_lists_found_hubs(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    import hearthmage.discovery as disc

    monkeypatch.setattr(disc, "discover_local", lambda *a, **k: [{"ip": "10.0.0.20", "idu": 15792}])
    resp = TestClient(app).get("/settings/discover")
    assert resp.status_code == 200
    assert "10.0.0.20" in resp.text
    assert "15792" in resp.text
    assert "Use this hub" in resp.text


def test_discover_handles_no_hub_found(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    import hearthmage.discovery as disc

    monkeypatch.setattr(disc, "discover_local", lambda *a, **k: [])
    resp = TestClient(app).get("/settings/discover")
    assert resp.status_code == 200
    assert "No hub found" in resp.text


def test_discover_probes_the_configured_hub_through_its_wire(tmp_path, monkeypatch):
    # The configured hub is handed to the sweep, so its probe takes the hub's
    # wire instead of talking over the poller.
    _configured(tmp_path, monkeypatch)
    import hearthmage.discovery as disc

    seen = []
    monkeypatch.setattr(disc, "discover_local", lambda *a, **k: seen.append(k) or [])
    TestClient(app).get("/settings/discover")
    assert seen == [{"hub": ("10.0.0.20", 6653)}]


def test_discover_with_no_hub_configured_names_none(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    import hearthmage.discovery as disc

    seen = []
    monkeypatch.setattr(disc, "discover_local", lambda *a, **k: seen.append(k) or [])
    TestClient(app).get("/settings/discover")
    assert seen == [{"hub": None}]


def test_save_hub_persists_and_redirects_home(tmp_path, monkeypatch):
    appmod = _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/hub",
        data={"hub_ip": "10.0.0.20", "hub_port": "6653"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert appmod.settings.hub_ip == "10.0.0.20"


@pytest.mark.parametrize("ip", ["8.8.8.8", "100.64.0.7", "nexho.example.com", "2001:db8::1"])
def test_save_hub_off_the_lan_shows_an_accessible_error_and_saves_nothing(tmp_path, monkeypatch, ip):
    appmod = _unconfigured(tmp_path, monkeypatch)
    drops: list[bool] = []
    monkeypatch.setattr(appmod, "_drop_client", lambda: drops.append(True))
    resp = TestClient(app).post(
        "/settings/hub", data={"hub_ip": ip, "hub_port": "6653"}, follow_redirects=False
    )
    assert resp.status_code == 400
    assert 'id="hub_ip_error" role="alert"' in resp.text
    assert 'aria-describedby="hub_ip_error"' in resp.text
    assert 'aria-invalid="true"' in resp.text
    assert f'value="{ip}"' in resp.text  # what the user typed is kept
    assert appmod.settings.hub_ip is None
    assert not (tmp_path / "c.json").exists()
    assert not drops


@pytest.mark.parametrize("port", ["70000", "0", "x", "-1", "6653.5"])
def test_save_hub_with_a_bad_port_shows_a_form_error_not_a_422(tmp_path, monkeypatch, port):
    appmod = _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/hub", data={"hub_ip": "10.0.0.20", "hub_port": port}, follow_redirects=False
    )
    assert resp.status_code == 400
    assert 'id="hub_port_error" role="alert"' in resp.text
    assert 'aria-describedby="hub_port_error"' in resp.text
    assert 'value="10.0.0.20"' in resp.text
    assert appmod.settings.hub_ip is None


def test_save_hub_with_a_blank_port_uses_the_default(tmp_path, monkeypatch):
    appmod = _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/hub", data={"hub_ip": "10.0.0.20", "hub_port": ""}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert (appmod.settings.hub_ip, appmod.settings.hub_port) == ("10.0.0.20", 6653)


def test_settings_page_warns_about_a_stored_hub_off_the_lan(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"hub_ip": "nexho.example.com"}')
    appmod = _unconfigured(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert 'id="hub_ip_error" role="alert"' in resp.text
    assert 'aria-describedby="hub_ip_error"' in resp.text
    assert "not on your local network" in resp.text
    assert 'value="nexho.example.com"' in resp.text  # still shown, still in use


def test_settings_page_has_no_address_warning_for_lan_addresses(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"hub_ip": "10.0.0.20", "mqtt": {"host": "mqtt.local"}}')
    appmod = _unconfigured(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    resp = TestClient(app).get("/settings")
    assert "hub_ip_error" not in resp.text
    assert "mqtt_host_error" not in resp.text
    assert 'aria-invalid' not in resp.text


# ---- auth -----------------------------------------------------------------


def _with_auth(monkeypatch, tmp_path, password="swordfish", env=None):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_PASSWORD": password,
                                                "HEARTHMAGE_SECRET_KEY": "testkey",
                                                **(env or {})})
    monkeypatch.setattr(appmod, "settings", s)
    return appmod


def test_auth_off_by_default_allows_access(client: TestClient):
    # The default module settings have no password, so the app stays open.
    assert client.get("/").status_code == 200


def test_protected_get_redirects_to_login(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    resp = TestClient(app).get("/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_an_htmx_poll_without_a_session_sends_the_tab_to_login(tmp_path, monkeypatch):
    # A session that expires under a polling page: htmx would follow a 303,
    # get the login page as a partial and keep polling /login.
    _with_auth(monkeypatch, tmp_path)
    resp = TestClient(app).get("/rooms/1/status", headers={"HX-Request": "true"},
                               follow_redirects=False)
    assert resp.status_code == 204
    assert resp.headers["HX-Redirect"] == "/login"


def test_login_sets_session_and_grants_access(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    appmod.app.dependency_overrides[get_client] = lambda: FakeHearthClient(
        [Room("1", "Living Room", 19.5, 21.0, is_off=False, min_temp=5.0, max_temp=30.0)]
    )
    try:
        c = TestClient(app)
        bad = c.post("/login", data={"password": "wrong"}, follow_redirects=False)
        assert bad.status_code == 401
        ok = c.post("/login", data={"password": "swordfish"}, follow_redirects=False)
        assert ok.status_code == 303
        # the session cookie now lets us in
        assert c.get("/").status_code == 200
    finally:
        appmod.app.dependency_overrides.clear()


def test_mutating_post_requires_session(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    resp = TestClient(app).post(
        "/rooms/1/temperature", data={"temperature": "20"}, follow_redirects=False
    )
    assert resp.status_code == 403  # no session -> forbidden, not a redirect


def test_cross_origin_post_is_rejected(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    c = TestClient(app)
    c.post("/login", data={"password": "swordfish"})  # obtain a session
    resp = c.post(
        "/rooms/1/temperature",
        data={"temperature": "20"},
        headers={"origin": "http://evil.example"},
        follow_redirects=False,
    )
    assert resp.status_code == 403  # CSRF: origin mismatch
    _ = appmod


def test_cross_origin_post_is_rejected_without_a_password(client: TestClient):
    # No password keeps the app open on the LAN, but a web page on another
    # site must not be able to drive it through a visitor's browser.
    resp = client.post(
        "/rooms/1/temperature",
        data={"temperature": "30"},
        headers={"origin": "http://evil.example"},
    )
    assert resp.status_code == 403
    assert "Target 21" in client.get("/rooms/1/status").text  # nothing was changed


def test_same_origin_and_headerless_posts_still_work_without_a_password(client: TestClient):
    same = client.post(
        "/rooms/1/temperature",
        data={"temperature": "22"},
        headers={"origin": "http://testserver"},
    )
    assert same.status_code == 200
    # curl and scripts send no Origin or Referer; they keep working.
    assert client.post("/rooms/1/temperature", data={"temperature": "23"}).status_code == 200


def test_cross_origin_login_post_is_rejected(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    resp = TestClient(app).post(
        "/login",
        data={"password": "swordfish"},
        headers={"origin": "http://evil.example"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


# ---- Host allowlist (DNS rebinding) and reverse proxies --------------------


def test_rebinding_host_is_rejected_even_with_a_matching_origin(client: TestClient):
    # A page at evil.example whose name now points at the app sends Host and
    # Origin that agree with each other; the Host itself must be refused.
    headers = {"host": "evil.example:8080", "origin": "http://evil.example:8080"}
    resp = client.post("/rooms/1/temperature", data={"temperature": "30"}, headers=headers)
    assert resp.status_code == 400
    assert resp.text == "Unknown host"
    assert client.get("/", headers=headers).status_code == 400
    assert "Target 21" in client.get("/rooms/1/status").text  # nothing was changed


@pytest.mark.parametrize("path", ["/", "/login", "/static/icon.svg", "/healthz", "/sw.js"])
def test_unknown_host_is_rejected_on_every_path(client: TestClient, path):
    resp = client.get(path, headers={"host": "evil.example"}, follow_redirects=False)
    assert resp.status_code == 400


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.1:8080",
        "192.168.1.20:8080",
        "100.101.102.103:8080",  # Tailscale client address
        "[::1]:8080",
        "[fd7a:115c:a1e0::1]",  # Tailscale IPv6
        "localhost",
        "LocalHost:8080",
        "nas",
        "nas.:8080",  # trailing dot
        "nas.local",
        "nas.lan",
        "nas.home.arpa",
        "nas.internal:8080",
    ],
)
def test_lan_hosts_are_accepted(client: TestClient, host):
    assert client.get("/", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "nas.local.evil.example",
        "user@127.0.0.1",
        "127.0.0.1 ",
        "nas lan",
        "::1",  # IPv6 must be bracketed
        "fe80::1:8080",
        "[127.0.0.1]",
        "[::1",
        "[fe80::1%en0]:8080",  # no IPv6 zone ids
        "127.0.0.1:",
        "127.0.0.1:99999",
        "127.0.0.1:80a",
        "nas..lan",
        "nas/evil",
        "",
    ],
)
def test_malformed_or_public_hosts_are_rejected(client: TestClient, host):
    assert client.get("/", headers={"host": host}).status_code == 400


def test_allowed_hosts_lists_exact_names(client: TestClient, monkeypatch):
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "nas.tail1234.ts.net, heat.example.com")
    assert client.get("/", headers={"host": "nas.tail1234.ts.net"}).status_code == 200
    assert client.get("/", headers={"host": "HEAT.example.com.:8080"}).status_code == 200
    assert client.get("/", headers={"host": "other.tail1234.ts.net"}).status_code == 400
    assert client.get("/", headers={"host": "example.com"}).status_code == 400


def test_allowed_hosts_wildcard_matches_one_subdomain_level(client: TestClient, monkeypatch):
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "*.tail1234.ts.net")
    assert client.get("/", headers={"host": "nas.tail1234.ts.net"}).status_code == 200
    assert client.get("/", headers={"host": "a.nas.tail1234.ts.net"}).status_code == 400
    assert client.get("/", headers={"host": "tail1234.ts.net"}).status_code == 400


def test_allowed_hosts_ignores_entries_that_would_open_everything(client: TestClient, monkeypatch):
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "*, *., *.com, evil.example:8080")
    assert client.get("/", headers={"host": "evil.com"}).status_code == 400
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400


def test_forwarded_headers_are_ignored_from_an_untrusted_peer(client: TestClient, monkeypatch):
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "heat.example.com")
    peer = TestClient(app, client=("10.0.0.5", 50000))
    # No trusted proxies configured: Host is what counts.
    assert peer.get("/", headers={"host": "127.0.0.1", "x-forwarded-host": "evil.example"}).status_code == 200
    assert peer.get("/", headers={"host": "evil.example", "x-forwarded-host": "heat.example.com"}).status_code == 400
    proxied = {
        "host": "127.0.0.1:8080",
        "x-forwarded-host": "heat.example.com",
        "x-forwarded-proto": "https",
        "origin": "https://heat.example.com",
    }
    resp = peer.post("/rooms/1/temperature", data={"temperature": "22"}, headers=proxied)
    assert resp.status_code == 403  # Origin is compared with the real Host


def test_forwarded_headers_are_honoured_from_a_trusted_proxy(client: TestClient, monkeypatch):
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "heat.example.com")
    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "192.168.9.9, 10.0.0.0/24")
    proxy = TestClient(app, client=("10.0.0.5", 50000))
    proxied = {
        "host": "127.0.0.1:8080",
        "x-forwarded-host": "heat.example.com",
        "x-forwarded-proto": "https",
        "origin": "https://heat.example.com",
    }
    resp = proxy.post("/rooms/1/temperature", data={"temperature": "22"}, headers=proxied)
    assert resp.status_code == 200
    # The forwarded host is the one checked against the allowlist.
    rebound = {"host": "127.0.0.1:8080", "x-forwarded-host": "evil.example"}
    assert proxy.get("/", headers=rebound).status_code == 400
    # A peer outside the trusted range gets its forwarded headers ignored.
    outsider = TestClient(app, client=("10.0.1.5", 50000))
    resp = outsider.post("/rooms/1/temperature", data={"temperature": "23"}, headers=proxied)
    assert resp.status_code == 403


def test_trusted_proxy_does_not_launder_a_rebinding_host(client: TestClient, monkeypatch):
    # A rebinding page reaching the app through a trusted local hop sends its
    # own name in Host; a LAN name in X-Forwarded-Host must not cover for it.
    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "127.0.0.1")
    proxy = TestClient(app, client=("127.0.0.1", 50000))
    laundered = {"host": "evil.example", "x-forwarded-host": "nas.lan"}
    assert proxy.get("/settings/export", headers=laundered).status_code == 400
    assert proxy.get("/", headers={"host": "127.0.0.1:8080", "x-forwarded-host": "nas.lan"}).status_code == 200


def test_forwarded_port_from_a_trusted_proxy_is_used_for_the_origin_check(
    client: TestClient, monkeypatch
):
    # nginx: proxy_set_header X-Forwarded-Host $host (no port) behind :8443.
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "heat.example.com")
    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "10.0.0.5")
    proxied = {
        "host": "127.0.0.1:8080",
        "x-forwarded-host": "heat.example.com",
        "x-forwarded-proto": "https",
        "x-forwarded-port": "8443",
        "origin": "https://heat.example.com:8443",
    }
    proxy = TestClient(app, client=("10.0.0.5", 50000))
    assert proxy.post("/rooms/1/temperature", data={"temperature": "22"}, headers=proxied).status_code == 200
    # Without the port header, the default https port no longer matches.
    no_port = {k: v for k, v in proxied.items() if k != "x-forwarded-port"}
    assert proxy.post("/rooms/1/temperature", data={"temperature": "22"}, headers=no_port).status_code == 403
    # A malformed port is ignored, never trusted.
    for bad in ("0", "65536", "84a3", "+8443"):
        resp = proxy.post(
            "/rooms/1/temperature", data={"temperature": "22"},
            headers={**proxied, "x-forwarded-port": bad},
        )
        assert resp.status_code == 403, bad
    # From an untrusted peer the port header is ignored like the others.
    outsider = TestClient(app, client=("10.0.0.6", 50000))
    direct = {"host": "127.0.0.1:8080", "x-forwarded-port": "9999", "origin": "http://127.0.0.1:8080"}
    assert outsider.post("/rooms/1/temperature", data={"temperature": "22"}, headers=direct).status_code == 200


def test_port_in_forwarded_host_beats_forwarded_port(client: TestClient, monkeypatch):
    # nginx in Docker published as 8443:443: X-Forwarded-Host carries the
    # public port, X-Forwarded-Port the container's own 443.
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "heat.example.com")
    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "10.0.0.5")
    proxied = {
        "host": "127.0.0.1:8080",
        "x-forwarded-host": "heat.example.com:8443",
        "x-forwarded-proto": "https",
        "x-forwarded-port": "443",
        "origin": "https://heat.example.com:8443",
    }
    proxy = TestClient(app, client=("10.0.0.5", 50000))
    assert proxy.post("/rooms/1/temperature", data={"temperature": "22"}, headers=proxied).status_code == 200
    wrong = {**proxied, "origin": "https://heat.example.com"}
    assert proxy.post("/rooms/1/temperature", data={"temperature": "22"}, headers=wrong).status_code == 403


def test_bad_trusted_proxy_entries_are_reported_at_startup(monkeypatch, caplog):
    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "192.168.77.1/24, 10.0.0.5")
    monkeypatch.setenv("HEARTHMAGE_ALLOWED_HOSTS", "*.startup-test")
    with caplog.at_level("WARNING", logger="hearthmage.security"):
        with TestClient(app):
            pass  # startup only, no request
    messages = [r.getMessage() for r in caplog.records if r.name == "hearthmage.security"]
    assert any("192.168.77.1/24" in m for m in messages)
    assert any("*.startup-test" in m for m in messages)


def test_startup_makes_the_apps_own_data_files_private(monkeypatch):
    # A share's inherited ACL can leave existing files world-readable (seen on
    # the Synology NAS); the next write would fix each one, but some are rarely
    # written, so startup tightens them all.
    import hearthmage.app as appmod

    seen = []
    monkeypatch.setattr(appmod, "tighten_data_files", lambda paths: seen.append(list(paths)))
    with TestClient(app):
        pass
    s = appmod.settings
    assert seen == [[s.config_file, s.schedules_path, s.sync_path, s.holiday_path,
                     s.sessions_path, s.cache_path, s.energy_path, s.models_path,
                     s.occupancy_path]]


def test_startup_removes_leftover_temp_files_next_to_the_config(monkeypatch):
    import os

    import hearthmage.app as appmod

    swept = []
    monkeypatch.setattr(appmod, "remove_stale_temp_files", lambda d: swept.append(d) or 0)
    with TestClient(app):
        pass
    data_dir = os.path.dirname(appmod.settings.config_file) or "."
    assert swept == [data_dir, os.path.join(data_dir, "backups")]


def test_request_scheme_follows_forwarded_proto_only_from_a_trusted_proxy(monkeypatch):
    from starlette.requests import Request as StarletteRequest

    from hearthmage import app as appmod

    def request(peer: str) -> StarletteRequest:
        return StarletteRequest({
            "type": "http", "scheme": "http", "method": "GET", "path": "/",
            "headers": [(b"host", b"127.0.0.1"), (b"x-forwarded-proto", b"https")],
            "client": (peer, 50000), "server": ("127.0.0.1", 8080), "query_string": b"",
        })

    monkeypatch.setenv("HEARTHMAGE_TRUSTED_PROXIES", "10.0.0.1")
    assert appmod._request_scheme(request("10.0.0.1")) == "https"
    assert appmod._request_scheme(request("10.0.0.2")) == "http"


@pytest.mark.parametrize(
    "origin, expected",
    [
        ("http://127.0.0.1:8080", 200),
        ("https://127.0.0.1:8080", 403),  # different scheme
        ("http://127.0.0.1:9090", 403),  # different port
        ("http://127.0.0.1", 403),  # default port 80, not 8080
        ("null", 403),
    ],
)
def test_origin_must_match_scheme_host_and_port(client: TestClient, origin, expected):
    headers = {"host": "127.0.0.1:8080", "origin": origin}
    resp = client.post("/rooms/1/temperature", data={"temperature": "22"}, headers=headers)
    assert resp.status_code == expected


def test_referer_with_a_path_counts_as_same_origin(client: TestClient):
    headers = {"host": "127.0.0.1:8080", "referer": "http://127.0.0.1:8080/rooms/1?x=1"}
    resp = client.post("/rooms/1/temperature", data={"temperature": "22"}, headers=headers)
    assert resp.status_code == 200


def test_origin_default_port_matches_a_host_without_port(client: TestClient):
    headers = {"host": "nas.lan", "origin": "http://nas.lan:80"}
    resp = client.post("/rooms/1/temperature", data={"temperature": "22"}, headers=headers)
    assert resp.status_code == 200


def test_healthz_works_for_the_docker_healthcheck(client: TestClient):
    # The Dockerfile HEALTHCHECK fetches http://127.0.0.1:8080/healthz.
    docker = TestClient(app, base_url="http://127.0.0.1:8080")
    assert docker.get("/healthz").status_code == 200


def test_non_ascii_password_can_sign_in(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path, password="geheim-p\u00e4ssword")
    c = TestClient(app)
    wrong = c.post("/login", data={"password": "geheim-password"}, follow_redirects=False)
    assert wrong.status_code == 401
    ok = c.post("/login", data={"password": "geheim-p\u00e4ssword"}, follow_redirects=False)
    assert ok.status_code == 303


def test_non_ascii_guess_is_a_plain_wrong_password(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    resp = TestClient(app).post("/login", data={"password": "sw\u00f6rdfish"}, follow_redirects=False)
    assert resp.status_code == 401


def test_changing_the_password_signs_everyone_out(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    c = TestClient(app)
    c.post("/login", data={"password": "swordfish"})
    # Signed in: no hub is configured here, so the home page sends us to setup.
    assert c.get("/", follow_redirects=False).headers["location"] == "/settings"
    # The owner changes the password; the secret key stays the same.
    _with_auth(monkeypatch, tmp_path, password="new-password")
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    denied = c.post("/rooms/1/temperature", data={"temperature": "20"}, follow_redirects=False)
    assert denied.status_code == 403


def test_healthz_stays_public_under_auth(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    # unconfigured hub -> 503, but crucially not a redirect to /login
    assert TestClient(app).get("/healthz").status_code in (200, 503)


class _DetailedClient:
    def list_rooms(self):
        return []

    def __init__(self, stale=False):
        self.stale = stale

    def health(self):
        return {"poller_alive": True, "hub_stale": self.stale, "zones": {"1": {"age": 3.2}}}


def test_healthz_without_session_reveals_only_ok_and_configured(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    app.dependency_overrides[get_client] = lambda: _DetailedClient()
    try:
        resp = TestClient(app).get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"configured": True, "ok": True}
    finally:
        app.dependency_overrides.clear()


def test_healthz_without_session_keeps_the_503_when_stale(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    app.dependency_overrides[get_client] = lambda: _DetailedClient(stale=True)
    try:
        resp = TestClient(app).get("/healthz")
        assert resp.status_code == 503
        assert resp.json() == {"configured": True, "ok": False}
    finally:
        app.dependency_overrides.clear()


def test_healthz_with_session_shows_full_detail(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    app.dependency_overrides[get_client] = lambda: _DetailedClient()
    try:
        c = TestClient(app)
        c.post("/login", data={"password": "swordfish"})
        body = c.get("/healthz").json()
        assert body["zones"] == {"1": {"age": 3.2}} and body["poller_alive"] is True
    finally:
        app.dependency_overrides.clear()


def test_healthz_with_auth_off_shows_full_detail(tmp_path, monkeypatch):
    app.dependency_overrides[get_client] = lambda: _DetailedClient()
    try:
        assert "zones" in TestClient(app).get("/healthz").json()
    finally:
        app.dependency_overrides.clear()


# ---- per-device sessions ----------------------------------------------------

_FIREFOX_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:132.0) Gecko/20100101 Firefox/132.0"
_SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)


class _Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _signed_in(peer=("192.168.1.20", 50000), agent=_FIREFOX_MAC) -> TestClient:
    c = TestClient(app, client=peer, headers={"user-agent": agent})
    resp = c.post("/login", data={"password": "swordfish"}, follow_redirects=False)
    assert resp.status_code == 303
    return c


def _with_session_clock(appmod, clock):
    from hearthmage.auth import SessionStore

    appmod._session_store = SessionStore(appmod.settings.sessions_path, clock=clock)


def test_each_device_gets_its_own_random_session(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    a = _signed_in()
    b = _signed_in(peer=("192.168.1.21", 50000), agent=_SAFARI_IPHONE)
    assert a.cookies["hearth_session"] != b.cookies["hearth_session"]
    assert a.get("/", follow_redirects=False).headers["location"] == "/settings"  # signed in
    assert b.get("/", follow_redirects=False).headers["location"] == "/settings"


def test_session_cookie_attributes_over_plain_http(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    c = TestClient(app)
    resp = c.post("/login", data={"password": "swordfish"}, follow_redirects=False)
    cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
    assert f"Max-Age={90 * 86400}" in cookie
    assert "Secure" not in cookie  # plain-http LAN access must keep working
    assert "strict-transport-security" not in resp.headers


_PROXY_ENV = {"HEARTHMAGE_ALLOWED_HOSTS": "heat.example.com",
              "HEARTHMAGE_TRUSTED_PROXIES": "10.0.0.5"}


def _https_proxy(monkeypatch) -> TestClient:
    for name, value in _PROXY_ENV.items():  # for the module settings (no password)
        monkeypatch.setenv(name, value)
    return TestClient(app, client=("10.0.0.5", 50000), headers={
        "host": "127.0.0.1:8080",
        "x-forwarded-host": "heat.example.com",
        "x-forwarded-proto": "https",
        "x-forwarded-for": "203.0.113.7",
    })


def test_session_cookie_is_secure_and_hsts_sent_over_https(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path, env=_PROXY_ENV)
    proxy = _https_proxy(monkeypatch)
    resp = proxy.post("/login", data={"password": "swordfish"}, follow_redirects=False)
    assert "Secure" in resp.headers["set-cookie"]
    assert resp.headers["strict-transport-security"] == "max-age=31536000"
    assert proxy.get("/login").headers["strict-transport-security"] == "max-age=31536000"


def test_hsts_over_https_even_without_a_password(client, monkeypatch):
    proxy = _https_proxy(monkeypatch)
    assert proxy.get("/").headers["strict-transport-security"] == "max-age=31536000"
    assert "strict-transport-security" not in client.get("/").headers  # plain http


def test_malformed_host_is_a_400_not_a_crash_with_a_password(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    for host in ("[127.0.0.1]", "[::1"):
        assert TestClient(app).get("/", headers={"host": host}).status_code == 400


def test_no_hsts_over_plain_http_with_a_password(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    assert "strict-transport-security" not in TestClient(app).get("/login").headers


def test_forwarded_proto_from_an_untrusted_peer_gets_no_secure_or_hsts(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    c = TestClient(app, client=("10.0.0.9", 50000))
    resp = c.post("/login", data={"password": "swordfish"},
                  headers={"x-forwarded-proto": "https"}, follow_redirects=False)
    assert "Secure" not in resp.headers["set-cookie"]
    assert "strict-transport-security" not in resp.headers


def test_old_shared_hmac_cookie_no_longer_signs_in(tmp_path, monkeypatch):
    import hashlib
    import hmac as hmac_mod

    _with_auth(monkeypatch, tmp_path)
    old = hmac_mod.new(b"testkey", b"authenticated:v2:swordfish", hashlib.sha256).hexdigest()
    c = TestClient(app, cookies={"hearth_session": old})
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"


def test_logout_deletes_the_server_side_session(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    a = _signed_in()
    b = _signed_in(peer=("192.168.1.21", 50000))
    stolen = a.cookies["hearth_session"]
    a.post("/logout")
    replay = TestClient(app, cookies={"hearth_session": stolen})
    assert replay.get("/", follow_redirects=False).headers["location"] == "/login"
    assert b.get("/", follow_redirects=False).headers["location"] == "/settings"  # still in


def test_signing_in_again_replaces_this_devices_session(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    c = _signed_in()
    first = c.cookies["hearth_session"]
    c.post("/login", data={"password": "swordfish"})
    assert c.cookies["hearth_session"] != first
    assert len(appmod._sessions().list(appmod._fingerprint())) == 1


def test_session_expires_after_90_idle_days_and_use_renews_it(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _with_session_clock(appmod, clock)
    c = _signed_in()
    clock.now += 60 * 86400
    renewed = c.get("/", follow_redirects=False)
    assert renewed.headers["location"] == "/settings"
    assert "hearth_session=" in renewed.headers.get("set-cookie", "")  # cookie Max-Age renewed
    clock.now += 60 * 86400  # 120 days after sign-in, 60 after last use
    assert c.get("/", follow_redirects=False).headers["location"] == "/settings"
    clock.now += 90 * 86400 + 1
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"


def test_requests_within_minutes_do_not_rewrite_the_session(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _with_session_clock(appmod, clock)
    c = _signed_in()
    clock.now += 60
    resp = c.get("/", follow_redirects=False)
    assert "set-cookie" not in resp.headers


def test_changing_the_secret_key_signs_everyone_out(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    _with_auth(monkeypatch, tmp_path)
    c = _signed_in()
    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={
        "HEARTHMAGE_PASSWORD": "swordfish", "HEARTHMAGE_SECRET_KEY": "otherkey"}))
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"


def test_sessions_are_stored_next_to_the_config(tmp_path, monkeypatch):
    import os
    import stat as stat_mod

    _with_auth(monkeypatch, tmp_path)
    c = _signed_in()
    path = tmp_path / "sessions.json"
    assert path.exists()
    assert stat_mod.S_IMODE(os.stat(path).st_mode) == 0o600
    assert c.cookies["hearth_session"] not in path.read_text()


def test_settings_lists_signed_in_devices(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    mine = _signed_in()
    _signed_in(peer=("192.168.1.21", 50000), agent=_SAFARI_IPHONE)
    page = mine.get("/settings").text
    assert "Signed-in devices" in page
    assert "Firefox on macOS" in page and "Safari on iPhone" in page
    assert "192.168.1.20" in page and "192.168.1.21" in page
    assert "This device" in page
    assert 'aria-label="Sign out Safari on iPhone at 192.168.1.21' in page
    assert 'aria-label="Sign out Firefox on macOS' not in page  # no per-row button for me
    assert 'role="status"' in page
    assert "Sign out all other devices" in page


def test_sign_out_one_other_device(tmp_path, monkeypatch):
    import re

    _with_auth(monkeypatch, tmp_path)
    mine = _signed_in()
    other = _signed_in(peer=("192.168.1.21", 50000), agent=_SAFARI_IPHONE)
    page = mine.get("/settings").text
    handle = re.search(r'name="device" value="([^"]+)"', page).group(1)
    resp = mine.post("/settings/sessions/sign-out", data={"device": handle}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings?signed_out=one#devices"
    assert other.get("/", follow_redirects=False).headers["location"] == "/login"
    page = mine.get(resp.headers["location"]).text
    assert re.search(r'role="status"[^>]*>\s*Signed out that device\.', page)
    assert "Safari on iPhone" not in page  # gone from the list
    assert mine.get("/", follow_redirects=False).headers["location"] == "/settings"


def test_sign_out_all_other_devices(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    mine = _signed_in()
    others = [_signed_in(peer=(f"192.168.1.{n}", 50000)) for n in (21, 22)]
    resp = mine.post("/settings/sessions/sign-out-others", follow_redirects=False)
    assert resp.headers["location"] == "/settings?signed_out=others#devices"
    assert all(o.get("/", follow_redirects=False).headers["location"] == "/login" for o in others)
    page = mine.get(resp.headers["location"]).text
    assert "Signed out all other devices" in page
    assert mine.get("/", follow_redirects=False).headers["location"] == "/settings"


def test_device_sign_out_needs_a_session_and_same_origin(tmp_path, monkeypatch):
    _with_auth(monkeypatch, tmp_path)
    mine = _signed_in()
    stranger = TestClient(app)
    assert stranger.post("/settings/sessions/sign-out-others").status_code == 403
    cross = mine.post("/settings/sessions/sign-out-others",
                      headers={"origin": "http://evil.example"})
    assert cross.status_code == 403


def test_no_devices_section_without_a_password(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    page = TestClient(app).get("/settings").text
    assert "Signed-in devices" not in page
    assert not (tmp_path / "sessions.json").exists()


# ---- login throttle --------------------------------------------------------


def _with_throttle_clock(appmod, clock):
    from hearthmage.auth import LoginThrottle

    appmod._login_throttle = LoginThrottle(clock=clock)


def _guess(c: TestClient, password="wrong", **kw):
    return c.post("/login", data={"password": password}, follow_redirects=False, **kw)


def test_five_wrong_passwords_then_each_try_waits(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _with_throttle_clock(appmod, clock)
    c = TestClient(app, client=("192.168.1.20", 50000))
    for _ in range(5):
        assert _guess(c).status_code == 401
    blocked = _guess(c, password="swordfish")  # even the right one waits
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "1"
    assert "Try again in 1 second" in blocked.text
    assert 'role="alert"' in blocked.text
    clock.now += 1
    assert _guess(c).status_code == 401  # the wait has passed: a real try
    blocked = _guess(c)
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "2"
    clock.now += 2
    assert _guess(c, password="swordfish").status_code == 303
    assert _guess(TestClient(app, client=("192.168.1.20", 50000))).status_code == 401  # cleared


def test_a_try_inside_the_wait_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _with_throttle_clock(appmod, clock)
    c = TestClient(app, client=("192.168.1.20", 50000))
    for _ in range(6):
        clock.now += 2  # each wait has passed: six real tries
        assert _guess(c).status_code == 401
    for _ in range(10):  # hammering inside the 2 s wait
        assert _guess(c, password="swordfish").headers["retry-after"] == "2"
    clock.now += 2  # the wait still ends 2 s after the last real try
    assert _guess(c, password="swordfish").status_code == 303


def _restart(appmod, clock):
    """What a process restart forgets: the throttle and the loaded store."""
    from hearthmage.auth import LoginThrottle

    appmod._login_throttle = LoginThrottle(clock=clock)
    appmod._session_store = None


def _flood(clock, count=30):
    for n in range(count):
        clock.now += 1
        _guess(TestClient(app, client=(f"198.51.100.{n}", 50000)))


def test_after_a_restart_a_signed_in_owners_address_skips_the_global_cap(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _signed_in()  # the owner's phone, 192.168.1.20, has a session on disk
    _restart(appmod, clock)
    _flood(clock)
    assert _guess(TestClient(app, client=("192.168.1.30", 50000)), password="swordfish").status_code == 429
    new_browser = TestClient(app, client=("192.168.1.20", 50000))
    assert _guess(new_browser, password="swordfish").status_code == 303


def test_after_a_password_change_the_owners_address_skips_the_global_cap(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _signed_in()
    _with_auth(monkeypatch, tmp_path, password="new-password")  # needs a restart
    _restart(appmod, clock)
    _flood(clock)
    owner = TestClient(app, client=("192.168.1.20", 50000))
    assert _guess(owner, password="new-password").status_code == 303


def test_a_device_that_signed_in_before_gets_past_the_global_cap(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    clock = _Clock()
    _with_throttle_clock(appmod, clock)
    owner = TestClient(app, client=("192.168.1.20", 50000))
    assert _guess(owner, password="swordfish").status_code == 303
    for n in range(30):  # many addresses failing: the global cap is on
        clock.now += 1
        _guess(TestClient(app, client=(f"198.51.100.{n}", 50000)))
    assert _guess(TestClient(app, client=("192.168.1.30", 50000)), password="swordfish").status_code == 429
    assert _guess(owner, password="swordfish").status_code == 303


def test_changing_the_password_signs_an_existing_session_out(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    c = _signed_in()
    assert c.get("/", follow_redirects=False).headers["location"] == "/settings"
    _with_auth(monkeypatch, tmp_path, password="new-password")
    assert c.get("/settings", follow_redirects=False).headers["location"] == "/login"
    assert c.post("/settings/sessions/sign-out-others").status_code == 403
    assert appmod._sessions().list(appmod._fingerprint()) == []
    # The old password no longer signs in; the new one does.
    assert _guess(c, password="swordfish").status_code == 401
    assert _guess(c, password="new-password").status_code == 303


def test_wrong_password_page_says_when_a_wait_starts(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    _with_throttle_clock(appmod, _Clock())
    c = TestClient(app, client=("192.168.1.20", 50000))
    for _ in range(4):
        assert "Try again in" not in _guess(c).text
    assert "Try again in 1 second" in _guess(c).text


def test_throttle_is_per_client_address(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    _with_throttle_clock(appmod, _Clock())
    attacker = TestClient(app, client=("192.168.1.66", 50000))
    for _ in range(8):
        _guess(attacker)
    assert _guess(attacker).status_code == 429
    owner = TestClient(app, client=("192.168.1.20", 50000))
    assert _guess(owner, password="swordfish").status_code == 303


def test_many_failing_addresses_slow_every_sign_in(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    _with_throttle_clock(appmod, _Clock())
    for n in range(21):
        assert _guess(TestClient(app, client=(f"198.51.100.{n}", 50000))).status_code == 401
    fresh = TestClient(app, client=("192.168.1.20", 50000))
    assert _guess(fresh, password="swordfish").status_code == 429


def test_failed_sign_in_is_logged_with_the_address(tmp_path, monkeypatch, caplog):
    _with_auth(monkeypatch, tmp_path)
    c = TestClient(app, client=("192.168.1.66", 50000))
    with caplog.at_level("WARNING", logger="hearthmage.security"):
        _guess(c)
    assert any("'192.168.1.66'" in r.getMessage() and r.levelname == "WARNING"
               for r in caplog.records)


def test_trusted_proxy_forwarded_for_is_the_client_address(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path, env=_PROXY_ENV)
    _with_throttle_clock(appmod, _Clock())
    proxy = _https_proxy(monkeypatch)  # forwards for 203.0.113.7
    for _ in range(5):
        _guess(proxy)
    assert _guess(proxy).status_code == 429
    other = {"x-forwarded-for": "203.0.113.8"}
    resp = proxy.post("/login", data={"password": "swordfish"}, headers=other, follow_redirects=False)
    assert resp.status_code == 303
    token = resp.cookies["hearth_session"]  # Secure: httpx keeps it off the http test URL
    page = proxy.get("/settings", headers={**other, "cookie": f"hearth_session={token}"}).text
    assert "203.0.113.8" in page


def test_forwarded_for_from_an_untrusted_peer_is_ignored(tmp_path, monkeypatch):
    appmod = _with_auth(monkeypatch, tmp_path)
    _with_throttle_clock(appmod, _Clock())
    c = TestClient(app, client=("192.168.1.66", 50000))
    for n in range(6):  # a new spoofed address each time does not help
        _guess(c, headers={"x-forwarded-for": f"10.9.9.{n}"})
    assert _guess(c, headers={"x-forwarded-for": "10.9.9.99"}).status_code == 429


def test_no_throttle_or_sessions_without_a_password(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    c = TestClient(app)
    assert all(_guess(c).status_code == 401 for _ in range(10))
    assert not (tmp_path / "sessions.json").exists()


# ---- PWA ------------------------------------------------------------------


def test_manifest_is_served(client: TestClient):
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert "manifest" in resp.headers["content-type"]
    data = resp.json()
    assert data["start_url"] == "/"
    assert data["display"] == "standalone"
    assert data["icons"]  # at least one icon


def test_service_worker_is_served_at_root(client: TestClient):
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]
    assert "caches" in resp.text  # it's a real service worker


def test_service_worker_cache_name_follows_static_files(monkeypatch):
    """A stylesheet change must change sw.js, or installed clients keep the old CSS."""
    import hearthmage.app as appmod

    before = appmod._service_worker_source()
    monkeypatch.setattr(appmod, "_STATIC_SHELL_FILES", ())  # stands in for changed assets
    assert appmod._service_worker_source() != before


def test_service_worker_fetches_pages_from_the_network_first(client: TestClient):
    text = client.get("/sw.js").text
    assert "'/'" not in text.split("const STATIC")[1].split(";")[0]  # home page not cache-first
    assert "fetch(req).catch(() => caches.match('/'))" in text  # offline fallback kept


def test_service_worker_offline_fallback_is_for_page_loads_only(client: TestClient):
    """A failed htmx poll must fail, not come back as the cached home page: htmx
    would swap the whole page into a readout, and every copy would poll again."""
    text = client.get("/sw.js").text
    handler = text.split("addEventListener('fetch'")[1]
    assert "} else if (req.mode === 'navigate') {" in handler
    fallback = handler.split("req.mode === 'navigate'")[1]
    assert "caches.match('/')" in fallback  # the fallback sits inside the navigate branch...
    assert "caches.match('/')" not in handler.split("req.mode === 'navigate'")[0]  # ...and nowhere else
    assert "} else {" not in handler  # no catch-all branch for other requests


def test_index_links_manifest_and_registers_sw(client: TestClient):
    resp = client.get("/")
    assert 'rel="manifest"' in resp.text
    assert "/static/app.js" in resp.text
    assert "serviceWorker.register('/sw.js')" in client.get("/static/app.js").text


# ---- history -------------------------------------------------------------


def _with_history(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.history import HistoryStore

    monkeypatch.setattr(appmod, "history", HistoryStore(str(tmp_path / "history.db")))
    return appmod


def test_history_page_draws_room_and_target_for_the_last_day(client: TestClient, tmp_path, monkeypatch):
    import time

    appmod = _with_history(tmp_path, monkeypatch)
    now = time.time()
    for i in range(6):  # half an hour of readings, target raised part-way
        appmod.history.record_temp("1", 19.0 + i * 0.2, 21.0 if i < 3 else 22.0, ts=now - 3000 + i * 300)
    appmod.history.record_temp("1", 5.0, 30.0, ts=now - 40 * 86400)  # older than both charts
    resp = client.get("/history")
    assert resp.status_code == 200
    assert "Living Room" in resp.text
    assert "Last 24 hours" in resp.text
    day = resp.text.split("Last 24 hours")[1].split("</figure>")[0]
    assert day.count('class="chart-room"') == 1 and day.count('class="chart-target"') == 1
    assert "24-hour range 19.0&ndash;20.0&deg;C" in resp.text
    assert "<span>22.0&deg;</span><span>19.0&deg;</span>" in resp.text  # scale covers the target


def test_history_page_draws_thirty_days_as_daily_averages(client: TestClient, tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    appmod = _with_history(tmp_path, monkeypatch)
    noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    for back in (4, 3, 2):  # whole days ago: off the 24 h chart
        ts = (noon - timedelta(days=back)).timestamp()
        appmod.history.record_temp("1", 16.0, 18.0, ts=ts)
        appmod.history.record_temp("1", 17.0, 18.0, ts=ts + 60)
    resp = client.get("/history")
    assert "Last 24 hours" not in resp.text
    month = resp.text.split("Last 30 days")[1].split("</figure>")[0]
    assert month.count("<polyline") == 2  # daily mean and target
    assert month.count("<polygon") == 1  # the low-to-high band
    assert "<span>18.0&deg;</span><span>16.0&deg;</span>" in month


def test_by_day_weights_hours_by_their_readings():
    from datetime import datetime

    import hearthmage.app as appmod

    day = datetime(2026, 12, 1)
    hours = [
        {"hour": day.replace(hour=1).timestamp(), "n": 3, "current_avg": 16.0, "current_min": 15.0,
         "current_max": 17.0, "setpoint_avg": 18.0, "heat_seconds": 600.0},
        {"hour": day.replace(hour=23).timestamp(), "n": 1, "current_avg": 20.0, "current_min": 20.0,
         "current_max": 20.0, "setpoint_avg": None, "heat_seconds": 30.0},
        {"hour": day.replace(day=2).timestamp(), "n": 0, "current_avg": None, "current_min": None,
         "current_max": None, "setpoint_avg": 18.0, "heat_seconds": 0.0},
    ]
    days = appmod._by_day(hours)
    assert list(days) == [day.date()]
    d = days[day.date()]
    assert (d["current"], d["low"], d["high"], d["setpoint"], d["heat_seconds"]) == (17.0, 15.0, 20.0, 18.0, 630.0)


def test_chart_breaks_lines_at_gaps_and_while_off():
    import hearthmage.app as appmod

    points = [
        {"ts": 0, "current": 18.0, "setpoint": 20.0},
        {"ts": 300, "current": 19.0, "setpoint": 20.0},
        {"ts": 600, "current": 20.0, "setpoint": 1.0},   # off: no target line
        {"ts": 900, "current": 19.0, "setpoint": None},
        {"ts": 3000, "current": 18.0, "setpoint": 18.0},  # readings missing before this
        {"ts": 3300, "current": 18.0, "setpoint": 18.0},
    ]
    chart = appmod._chart(points, 0, 3600, 300)
    assert len(chart["room"]) == 2 and len(chart["target"]) == 2
    assert (chart["lo"], chart["hi"]) == (18.0, 20.0)  # the off target does not stretch the scale
    first_target = chart["target"][0].split()
    assert first_target[0] == "4.0,4.0"  # starts at the left edge, at the top (20 C)
    assert first_target[-1].endswith(",4.0") and len(first_target) == 4  # two buckets wide
    assert chart["room"][0].split()[0] == "4.0,92.0"  # 18 C at the bottom


def test_chart_needs_two_points_and_keeps_a_flat_line_flat():
    import hearthmage.app as appmod

    one = [{"ts": 10, "current": 18.0, "setpoint": 18.0}]
    assert appmod._chart(one, 0, 100, 10) is None
    flat = appmod._chart(one + [{"ts": 20, "current": 18.0, "setpoint": None}], 0, 100, 10)
    assert (flat["lo"], flat["hi"]) == (17.5, 18.5)


def test_history_page_without_data_shows_placeholder(client: TestClient, tmp_path, monkeypatch):
    _with_history(tmp_path, monkeypatch)
    resp = client.get("/history")
    assert resp.status_code == 200
    assert "Not enough readings yet" in resp.text


def test_record_reading_hook_writes_to_history(tmp_path, monkeypatch):
    appmod = _with_history(tmp_path, monkeypatch)
    appmod._record_reading(1, 20.4, 21.0)
    assert len(appmod.history.temp_series("1")) == 1


def _with_waste(tmp_path, monkeypatch, hub_client=None):
    from hearthmage.waste import WasteDetector

    appmod = _with_history(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "waste", WasteDetector())
    monkeypatch.setattr(appmod, "_client", hub_client or FakeHearthClient(
        [Room("1", "Living Room", 13.0, 5.0, is_off=False, min_temp=5.0, max_temp=30.0)]))
    return appmod


def _join_status_captures() -> None:
    import threading

    for t in threading.enumerate():
        if t.name == "status-capture":
            t.join(timeout=5)


_DAY = 1_793_000_000.0  # a fixed timestamp (late October 2026)


def _fast_rise(appmod, zone="1", start=_DAY):
    for minute, temp in [(0, 13.0), (5, 13.0), (10, 13.3), (15, 13.6), (20, 14.0)]:
        appmod._check_waste(zone, start + minute * 60, temp, 5.0)


def test_heating_with_a_low_target_is_recorded_with_radiator_status(tmp_path, monkeypatch):
    appmod = _with_waste(tmp_path, monkeypatch)
    _fast_rise(appmod)
    _join_status_captures()
    [event] = appmod.history.waste_events("1")
    assert (event["start_temp"], event["peak_temp"], event["setpoint"]) == (13.0, 14.0, 5.0)
    snapshot = appmod.history.status_for_event(event["id"])
    assert snapshot["kind"] == "heating" and snapshot["raw"].startswith("OK,")
    assert appmod.history.latest_status("1", "rest") is not None  # baseline before it


def test_waste_check_never_breaks_the_reading_hook(tmp_path, monkeypatch):
    appmod = _with_waste(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(appmod.waste, "feed", boom)
    appmod._record_reading(1, 20.4, 21.0)  # does not raise
    assert len(appmod.history.temp_series("1")) == 1


def test_status_capture_failure_is_tolerated(tmp_path, monkeypatch):
    class Asleep(FakeHearthClient):
        def read_status_raw(self, room_id):
            raise HearthError("asleep")

    appmod = _with_waste(tmp_path, monkeypatch, Asleep(
        [Room("1", "Living Room", 13.0, 5.0, is_off=False, min_temp=5.0, max_temp=30.0)]))
    _fast_rise(appmod)
    _join_status_captures()
    assert len(appmod.history.waste_events("1")) == 1  # the event is kept anyway


def test_history_page_lists_waste_events_and_status_changes(client, tmp_path, monkeypatch):
    appmod = _with_waste(tmp_path, monkeypatch)
    now = appmod.datetime.now(appmod.timezone.utc).timestamp()
    appmod.history.record_status("1", now - 7200, "rest",
                                 "OK,13,0,5,21,19,17,6,11,69,0,0,0,0,1,0,44,244,0,33,v200110")
    event_id = appmod.history.start_waste_event("1", now - 3600, 13.3, 5.0, now - 2640, 14.5)
    appmod.history.update_waste_event(event_id, now - 2640, 14.5, open_=False)
    appmod.history.record_status("1", now - 3500, "heating",
                                 "OK,13,5,5,3,13,40,6,11,72,0,1,0,0,1,0,44,244,0,33,v200110",
                                 event_id=event_id)
    page = client.get("/history").text
    assert "Heating nobody asked for" in page
    assert "16 min" in page and "+1.2" in page and "target 5" in page
    assert "Field 9" in page and "69" in page and "72" in page  # changed while heating
    assert "Clock" not in page  # the clock always moves; not listed


def test_history_page_says_when_nothing_was_wasted(client, tmp_path, monkeypatch):
    _with_waste(tmp_path, monkeypatch)
    assert "No heating without being asked in the last 30 days" in client.get("/history").text


def test_home_page_flags_recent_waste(client, tmp_path, monkeypatch):
    appmod = _with_waste(tmp_path, monkeypatch)
    assert "heated without being asked" not in client.get("/").text
    now = appmod.datetime.now(appmod.timezone.utc).timestamp()
    appmod.history.start_waste_event("1", now - 600, 13.0, 5.0, now - 60, 13.8)
    page = client.get("/").text
    assert "Living Room heated without being asked" in page
    assert 'href="/history#waste-1"' in page


# ---- per-radiator config -------------------------------------------------


def test_config_page_shows_current_settings(client: TestClient):
    resp = client.get("/zones/1/config")
    assert resp.status_code == 200
    assert "Living Room" in resp.text
    assert "Lock the keypad" in resp.text
    assert "Anti-ice temperature" in resp.text
    assert "Sensor offset" in resp.text
    assert "offset calibration" not in resp.text  # 1#20 is not an offset


class _ConfigSpy(FakeHearthClient):
    """Fake that records what the settings form asked to write."""

    def __init__(self, config: dict) -> None:
        super().__init__(
            [Room("1", "Living Room", 19.5, 21.0, is_off=False, min_temp=5.0, max_temp=30.0)]
        )
        self._config["1"] = dict(config)
        self.writes: list[dict] = []

    def set_config(self, room_id, **kwargs) -> None:
        self.writes.append(kwargs)
        super().set_config(room_id, **kwargs)


def _config_client(config: dict):
    spy = _ConfigSpy(config)
    app.dependency_overrides[get_client] = lambda: spy
    return spy, TestClient(app)


_READ = {"keypad_lock": False, "window_sensor": True, "frost_temp": 5, "sensor_offset": 0.7}
# What the page posts back when nothing is touched: each value plus what was read.
_UNTOUCHED = {
    "window_sensor": "1", "frost_temp": "5", "sensor_offset": "0.7",
    "orig_keypad_lock": "0", "orig_window_sensor": "1",
    "orig_frost_temp": "5", "orig_sensor_offset": "0.7",
}


def test_save_config_writes_only_what_changed(client: TestClient):
    # Behaviour change (heatapp-local-xns): the form used to send all four
    # settings on every save; it now sends only the ones the user changed.
    spy, c = _config_client(_READ)
    resp = c.post(
        "/zones/1/config", data={**_UNTOUCHED, "keypad_lock": "1", "frost_temp": "8"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/zones/1/config?saved=1"
    assert spy.writes == [{"keypad_lock": True, "frost_temp": 8}]
    assert spy.read_config("1") == {**_READ, "keypad_lock": True, "frost_temp": 8}


def test_save_config_with_no_change_sends_nothing(client: TestClient):
    spy, c = _config_client(_READ)
    resp = c.post("/zones/1/config", data=_UNTOUCHED, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/zones/1/config?unchanged=1"
    assert spy.writes == []
    assert "Nothing changed" in c.get("/zones/1/config?unchanged=1").text


def test_config_page_marks_an_unread_setting_and_never_writes_it(client: TestClient):
    # Window, anti-ice and offset could not be read. They must show as unknown,
    # not as off/7/0, and a save of the keypad lock must leave them alone.
    spy, c = _config_client(
        {"keypad_lock": False, "window_sensor": None, "frost_temp": None, "sensor_offset": None}
    )
    page = c.get("/zones/1/config").text
    assert page.count("couldn&rsquo;t be read") == 3
    for name in ("window_sensor", "frost_temp", "sensor_offset"):
        field = page.split(f'name="{name}"')[1].split(">")[0]
        assert "disabled" in field
    assert 'name="frost_temp"' in page and 'value="7"' not in page
    # A crafted or stale post that still carries values for the unread settings:
    resp = c.post(
        "/zones/1/config",
        data={"keypad_lock": "1", "frost_temp": "7", "sensor_offset": "0",
              "orig_keypad_lock": "0", "orig_window_sensor": "",
              "orig_frost_temp": "", "orig_sensor_offset": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert spy.writes == [{"keypad_lock": True}]


@pytest.mark.parametrize("data", [
    {"frost_temp": "99", "sensor_offset": "0"},
    {"frost_temp": "7", "sensor_offset": "12"},
    {"frost_temp": "x", "sensor_offset": "0"},
    {"frost_temp": "7", "sensor_offset": "nan"},
])
def test_save_config_rejects_bad_values(client: TestClient, data):
    resp = client.post("/zones/1/config", data=data, follow_redirects=False)
    assert resp.status_code == 400
    fake = app.dependency_overrides[get_client]()
    assert fake.read_config("1")["frost_temp"] == 7  # nothing written


# ---- energy --------------------------------------------------------------


def _with_energy(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.energy_store import EnergyStore
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "energy", EnergyStore(str(tmp_path / "energy.json")))
    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    return appmod


def test_energy_page_renders_cached_zone(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.energy.set_zone("1", 1000, [10, 5, 0, 0, 0, 0, 0, 0], [30], "2026-07-19T10:00:00+00:00")
    resp = client.get("/energy")
    assert resp.status_code == 200
    assert "Living Room" in resp.text
    assert "1.0" in resp.text  # today's 10 counters * 0.1h * 1kW = 1.0 kWh
    assert "Whole home" in resp.text


def test_energy_page_without_any_reading_says_so_instead_of_zero(client: TestClient, tmp_path, monkeypatch):
    # Changed 2026-11-26: "may be asleep, check back shortly" and a 0.0 kWh
    # total misled; on this hub no radiator has ever answered an energy read.
    _with_energy(tmp_path, monkeypatch)
    resp = client.get("/energy")
    assert resp.status_code == 200
    assert "No radiator has reported energy use yet" in resp.text
    assert "hasn&rsquo;t reported energy use" in resp.text
    assert "0.0&nbsp;kWh" not in resp.text
    assert "may be asleep" not in resp.text


def test_energy_total_says_how_many_radiators_it_covers(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    two_rooms = FakeHearthClient()  # Living Room and Bedroom
    app.dependency_overrides[get_client] = lambda: two_rooms
    appmod.energy.set_zone("1", 1000, [10, 0, 0, 0, 0, 0, 0, 0], [], "2026-07-19T10:00:00+00:00")
    assert "1 of 2 radiators reporting" in client.get("/energy").text
    appmod.energy.set_zone("2", 1000, [10, 0, 0, 0, 0, 0, 0, 0], [], "2026-07-19T10:00:00+00:00")
    assert "radiators reporting" not in client.get("/energy").text


def _energy_refreshes(monkeypatch, appmod):
    """Count background energy refreshes; each one blocks until released."""
    import threading

    started: list[list[str]] = []
    release = threading.Event()
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    monkeypatch.setattr(appmod, "_energy_refresh", {"running": False, "started_at": None})

    def refresh(client, room_ids):
        started.append(list(room_ids))
        release.wait(2)

    monkeypatch.setattr(appmod, "_refresh_energy", refresh)
    return started, release, clock


def test_energy_page_runs_one_refresh_at_a_time(client: TestClient, tmp_path, monkeypatch):
    # heatapp-local-1pj.6: every visit used to start a thread of radio reads.
    appmod = _with_energy(tmp_path, monkeypatch)
    started, release, clock = _energy_refreshes(monkeypatch, appmod)
    try:
        assert client.get("/energy").status_code == 200
        _wait(lambda: started)
        clock["now"] += 3600  # long past the interval, but the first is still running
        for _ in range(5):
            assert client.get("/energy").status_code == 200
        assert started == [["1"]]
    finally:
        release.set()
    _wait(lambda: not appmod._energy_refresh["running"])


def test_energy_page_skips_a_refresh_that_ran_recently(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    started, release, clock = _energy_refreshes(monkeypatch, appmod)
    release.set()  # refreshes finish at once
    client.get("/energy")
    _wait(lambda: started and not appmod._energy_refresh["running"])
    clock["now"] += appmod._ENERGY_REFRESH_EVERY - 1
    client.get("/energy")
    assert len(started) == 1
    clock["now"] += 1
    client.get("/energy")
    _wait(lambda: len(started) == 2)


def _wait(check):
    import time as _time

    deadline = _time.time() + 2
    while _time.time() < deadline:
        if check():
            return
        _time.sleep(0.005)
    raise AssertionError("timed out")


def test_mqtt_heat_turns_the_zone_on_through_the_app_client(monkeypatch):
    import hearthmage.app as appmod

    fake = FakeHearthClient(
        [Room("1", "Living Room", 19.5, 21.0, is_off=False, min_temp=5.0, max_temp=30.0)]
    )
    monkeypatch.setattr(appmod, "get_client", lambda: fake)
    handler = appmod._MqttCommandHandler()
    handler.set_temperature("1", 0.0)
    handler.turn_on("1")
    assert fake.list_rooms()[0].target_temp == 21.0
    handler.turn_on("99")  # unknown zone: dropped, not raised into the MQTT loop


@pytest.mark.parametrize("bogus", ["-5", "+7", "1_000", "\u0663"])
def test_set_temperature_refuses_a_zone_id_that_is_not_a_number(client: TestClient, bogus):
    resp = client.post(f"/rooms/{bogus}/temperature", data={"temperature": "22"})
    assert resp.status_code == 404


def test_mqtt_commands_for_bogus_zones_reach_nothing(monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.nexho_client import NexhoLocalClient

    hub = NexhoLocalClient("10.0.0.99")
    sent: list[str] = []
    hub._ask = lambda cmd, *a, **k: sent.append(cmd) or "OK"  # type: ignore[method-assign]
    hub._cached_zones = [1]
    monkeypatch.setattr(appmod, "get_client", lambda: hub)
    handler = appmod._MqttCommandHandler()
    for bogus in ("-5", "0", "+1", "1_0", "\u0661", "2"):
        handler.set_temperature(bogus, 20.0)
        handler.turn_on(bogus)
    assert sent == [] and hub._state == {} and hub._desired == {}


def test_the_hub_client_is_told_which_zones_have_a_holiday_recorded(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.holiday_store import HolidayStore

    monkeypatch.setattr(appmod, "holidays", HolidayStore(str(tmp_path / "holiday.json")))
    appmod.holidays.set("2", until="2999-01-01T08:00", arrival_temp=None, prev_setpoint=21.0)
    appmod.holidays.set("3", until="2020-01-01T08:00", arrival_temp=None, prev_setpoint=21.0)
    assert [appmod._zone_held(z) for z in (1, 2, 3)] == [False, True, False]


@pytest.mark.parametrize("stale", [
    {"until": "2020-01-01T08:00", "arrival_temp": None, "prev_setpoint": 21.0},  # ended
    {"day": 5, "month": 11, "temp": 7.0, "prev_setpoint": None},  # old encoding
])
def test_an_expired_holiday_is_dropped_without_deleting_a_newer_one(tmp_path, monkeypatch, stale):
    # The poller checks holds every cycle. A hold the user saves between the
    # check's read and its clear must survive.
    import hearthmage.app as appmod
    from hearthmage.holiday_store import HolidayStore

    store = HolidayStore(str(tmp_path / "holiday.json"))
    monkeypatch.setattr(appmod, "holidays", store)
    store._data["1"] = dict(stale)
    real_get = store.get

    def get_then_user_saves(zone_id):
        record = real_get(zone_id)
        store.set("1", until="2999-01-01T08:00", arrival_temp=None, prev_setpoint=19.0)
        return record

    monkeypatch.setattr(store, "get", get_then_user_saves)
    assert appmod._current_holiday("1") is None
    assert real_get("1")["until"] == "2999-01-01T08:00"


def test_save_price_persists_and_redirects(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/price", data={"price_per_kwh": "0.29"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/energy"
    assert appmod.settings.price_per_kwh == 0.29


# ---- heating time estimate and radiator power -----------------------------


def _heated(appmod, zone, days_back, minutes, target=20.0):
    """Log ``minutes`` of one-a-minute readings below target at noon that day."""
    from datetime import datetime, timedelta

    start = (datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
             - timedelta(days=days_back)).timestamp()
    if days_back == 0:
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    for i in range(minutes):
        appmod.history.record_temp(zone, 17.0, target, ts=start + i * 60)
    appmod.history.record_temp(zone, 21.0, target, ts=start + minutes * 60)  # reached it


def test_zone_heating_view_counts_hours_below_target_per_day_and_month(tmp_path, monkeypatch):
    from datetime import date

    appmod = _with_energy(tmp_path, monkeypatch)
    _heated(appmod, "1", 1, 90)
    _heated(appmod, "1", 3, 30)
    _heated(appmod, "1", 8, 60)  # older than the seven daily bars
    appmod.history.roll_up()
    room = Room("1", "Living Room", 19.0, 20.0, is_off=False, min_temp=5.0, max_temp=30.0)
    view = appmod._zone_heating_view(room, 0.5, 2000, date.today())
    assert view["days"] == [0.0, 1.5, 0.0, 0.5, 0.0, 0.0, 0.0]
    assert (view["today_hours"], view["week_hours"]) == (0.0, 2.0)
    assert (view["week_kwh"], view["week_cost"]) == (4.0, 2.0)
    assert sum(view["months"]) == 3.0 and len(view["months"]) == len(view["month_labels"]) == 6
    unpowered = appmod._zone_heating_view(room, 0.5, None, date.today())
    assert unpowered["week_hours"] == 2.0 and "week_kwh" not in unpowered


def test_month_back_crosses_the_year():
    from datetime import date

    import hearthmage.app as appmod

    assert appmod._month_back(date(2026, 12, 7), 0) == date(2026, 12, 1)
    assert appmod._month_back(date(2027, 2, 28), 5) == date(2026, 9, 1)


def test_energy_page_shows_heating_estimate_without_radiator_readings(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_price(0.5)
    appmod.settings.set_zone_watts({"1": "2000"})
    _heated(appmod, "1", 1, 90)
    resp = client.get("/energy")
    assert resp.status_code == 200
    assert "No radiator has reported energy use yet" in resp.text  # the reported part is unchanged
    assert "Last 7 days about 3.0&nbsp;kWh" in resp.text and "(1.50)" in resp.text
    assert "7 days 1.5&nbsp;h" in resp.text
    assert "not a meter reading" in resp.text
    assert 'name="watts_1"' in resp.text and 'value="2000"' in resp.text


def test_energy_page_without_power_asks_for_it(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    _heated(appmod, "1", 1, 60)
    resp = client.get("/energy")
    assert "to turn heating time into kWh and cost" in resp.text
    assert "7 days 1.0&nbsp;h" in resp.text and "about" not in resp.text.split("7 days 1.0&nbsp;h")[1][:40]


def test_save_watts_persists_and_redirects(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/watts", data={"watts_1": "1500", "watts_2": "", "other": "9"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/energy#power"
    assert appmod.settings.zone_watts == {"1": 1500}


@pytest.mark.parametrize("bad", ["0", "abc", "1.5", "20001", "-1"])
def test_save_watts_rejects_bad_values_with_a_form_error(client: TestClient, tmp_path, monkeypatch, bad):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_zone_watts({"1": "900"})
    resp = client.post("/settings/watts", data={"watts_1": bad}, follow_redirects=False)
    assert resp.status_code == 400
    assert 'id="watts_1_error" role="alert"' in resp.text
    assert 'aria-describedby="watts_1_error"' in resp.text
    assert f'value="{bad}"' in resp.text  # what was typed is kept
    assert appmod.settings.zone_watts == {"1": 900}  # nothing was saved


def test_save_watts_from_another_site_is_refused(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/watts", data={"watts_1": "1500"},
                       headers={"origin": "http://evil.example"}, follow_redirects=False)
    assert resp.status_code == 403
    assert appmod.settings.zone_watts == {}


# ---- health / observability ---------------------------------------------


def test_healthz_ok_with_fake_client(client: TestClient):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["configured"] is True


def test_healthz_unconfigured_returns_503(tmp_path, monkeypatch):
    _unconfigured(tmp_path, monkeypatch)
    resp = TestClient(app).get("/healthz")
    assert resp.status_code == 503
    assert resp.json()["configured"] is False


def test_healthz_503_when_hub_stale():
    class StaleClient:
        def list_rooms(self):
            return []

        def health(self):
            return {"poller_alive": True, "hub_stale": True, "zones": {}}

    app.dependency_overrides[get_client] = lambda: StaleClient()
    try:
        resp = TestClient(app).get("/healthz")
        assert resp.status_code == 503
        assert resp.json()["ok"] is False
    finally:
        app.dependency_overrides.clear()


def test_index_shows_stale_banner():
    class StaleClient:
        def list_rooms(self):
            return []

        def hub_stale(self):
            return True

    app.dependency_overrides[get_client] = lambda: StaleClient()
    try:
        resp = TestClient(app).get("/")
        assert resp.status_code == 200
        assert "hasn" in resp.text and "hub" in resp.text  # stale banner text present
    finally:
        app.dependency_overrides.clear()


class _ColdClient:
    """A hub client before (or after) the poller's first zone list."""

    def __init__(self, connecting=True, rooms=(), stale=False):
        self._connecting, self._rooms, self._stale = connecting, list(rooms), stale

    def list_rooms(self):
        return self._rooms

    def hub_stale(self):
        return self._stale

    def connecting(self):
        return self._connecting


def _get(cold, path):
    app.dependency_overrides[get_client] = lambda: cold
    try:
        return TestClient(app).get(path)
    finally:
        app.dependency_overrides.clear()


def test_index_says_it_is_connecting_until_the_hub_has_listed_its_zones():
    # heatapp-local-88h: before the poller's first zone list there are no
    # rooms yet; that is not "no rooms on the hub". The live region sits
    # outside the room list, and the poll swaps nothing until rooms exist
    # (so focus stays put and a login or setup page is never swapped in).
    html = _get(_ColdClient(stale=True), "/").text
    status = html.index('<p id="rooms-status"')
    assert 'role="status">Connecting to the hub' in html[status:]
    assert status < html.index('<section id="rooms"')
    assert 'hx-get="/rooms?stale=1" hx-trigger="every 3s" hx-swap="none"' in html
    assert 'id="connecting-settings"' in html  # focus can be restored by id
    assert "No rooms found on the hub yet" not in html


def test_index_with_an_empty_hub_says_no_rooms():
    html = _get(_ColdClient(connecting=False), "/").text
    assert "No rooms found on the hub yet" in html
    assert 'hx-get="/rooms' not in html
    assert 'role="status"></p>' in html  # the live region is there, empty


def test_the_rooms_poll_swaps_nothing_while_still_connecting():
    resp = _get(_ColdClient(), "/rooms?stale=0")
    assert resp.status_code == 204 and resp.text == ""


def test_the_rooms_poll_carries_what_the_page_last_saw():
    html = _get(_ColdClient(), "/").text
    assert 'hx-get="/rooms?stale=0"' in html
    assert '<div id="hub-stale">' in html  # the banner's slot, filled out of band


def test_the_rooms_poll_shows_the_stale_banner_once_the_hub_goes_quiet():
    # Loaded while connecting; then the hub never answers. The poll must bring
    # in the banner and the settings link, and swap nothing once it has.
    resp = _get(_ColdClient(stale=True), "/rooms?stale=0")
    assert resp.status_code == 200
    assert '<div id="hub-stale" hx-swap-oob="true">' in resp.text
    assert 'role="alert">HearthMage hasn' in resp.text
    assert 'id="connecting-settings"' in resp.text
    assert 'hx-get="/rooms?stale=1"' in resp.text  # the next poll says it has seen it
    assert "rooms-status" not in resp.text  # the live region keeps its text
    again = _get(_ColdClient(stale=True), "/rooms?stale=1")
    assert again.status_code == 204


def test_the_rooms_poll_delivers_the_rooms_once_known():
    room = Room("1", "Living Room", 19.5, 21.0, is_off=False, min_temp=5.0, max_temp=30.0)
    resp = _get(_ColdClient(connecting=False, rooms=[room]), "/rooms")
    assert resp.status_code == 200
    assert '<section id="rooms" class="rooms" hx-swap-oob="true">' in resp.text
    assert "Living Room" in resp.text
    assert '<p id="rooms-status" hx-swap-oob="innerHTML">Connected to the hub.</p>' in resp.text


# ---- backup / restore ---------------------------------------------------


def _configured(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.schedule import Block
    from hearthmage.schedule_store import ScheduleStore
    from hearthmage.settings import Settings

    s = Settings(str(tmp_path / "config.json"), env={})
    s.set_hub("10.0.0.20", 6653)
    store = ScheduleStore(str(tmp_path / "schedules.json"))
    store.set_pattern("1", [Block(20, 0, 600)], [0])
    monkeypatch.setattr(appmod, "settings", s)
    monkeypatch.setattr(appmod, "schedules", store)
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "_client_hub", None)
    return appmod


def test_export_returns_bundle(tmp_path, monkeypatch):
    _configured(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert "attachment" in resp.headers["content-disposition"]
    bundle = resp.json()
    assert bundle["config"]["hub_ip"] == "10.0.0.20"
    assert bundle["schedules"]["1"]["0"] == [[20, 0, 600]]


def test_import_restores_and_reloads(tmp_path, monkeypatch):
    appmod = _configured(tmp_path, monkeypatch)
    bundle = {
        "hearthmage_backup": 1,
        "config": {"hub_ip": "10.9.9.9", "hub_port": 6653},
        "schedules": {"2": {"3": [[18, 60, 120]]}},
    }
    resp = TestClient(app).post(
        "/settings/import",
        files={"backup": ("hearth-backup.json", json.dumps(bundle), "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"
    assert appmod.settings.hub_ip == "10.9.9.9"  # live store reloaded
    assert appmod.schedules.get_day("2", 3)[0].target == 18


def test_import_rejects_foreign_file(tmp_path, monkeypatch):
    appmod = _configured(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # the 400 page lists rooms
    resp = TestClient(app).post(
        "/settings/import",
        files={"backup": ("junk.json", '{"not":"a bundle"}', "application/json")},
    )
    assert resp.status_code == 400
    assert "not a valid HearthMage backup" in resp.text


# ---- schedule -----------------------------------------------------------


def _with_store(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.schedule_store import ScheduleStore
    from hearthmage.sync_store import SyncStore

    monkeypatch.setattr(appmod, "schedules", ScheduleStore(str(tmp_path / "sched.json")))
    from hearthmage.holiday_store import HolidayStore

    monkeypatch.setattr(appmod, "sync", SyncStore(str(tmp_path / "sync.json")))
    monkeypatch.setattr(appmod, "_sync_backoff", {}, raising=False)  # no waits carried between tests
    # The sync checks holiday records: never the developer's real ones.
    monkeypatch.setattr(appmod, "holidays", HolidayStore(str(tmp_path / "holiday.json")))
    monkeypatch.setattr(appmod, "_program_corrections", {})
    monkeypatch.setattr(appmod, "_program_disagrees", set())
    monkeypatch.setattr(appmod, "_last_drift_check", None)
    monkeypatch.setattr(appmod, "_PROGRAM_VERIFY_PAUSE", 0)
    return appmod


def test_schedule_page_renders(client: TestClient, tmp_path, monkeypatch):
    _with_store(tmp_path, monkeypatch)
    resp = client.get("/zones/1/schedule")
    assert resp.status_code == 200
    assert "Living Room" in resp.text
    assert "Monday" in resp.text and "Sunday" in resp.text


def test_toggle_program_records_active_state(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    client.post("/zones/1/program", data={"active": "1"}, follow_redirects=False)
    assert appmod.schedules.get_active("1") is True
    client.post("/zones/1/program", data={"active": "0"}, follow_redirects=False)
    assert appmod.schedules.get_active("1") is False


def test_save_schedule_stores_and_redirects(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    resp = client.post(
        "/zones/1/schedule",
        data={
            "days": ["0", "2"],
            "block_target": ["20", "16"],
            "block_start": ["07:00", "09:00"],
            "block_end": ["09:00", "22:00"],
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/zones/1/schedule"
    day0 = appmod.schedules.get_day("1", 0)
    assert [(b.target, b.start, b.end) for b in day0] == [(20, 420, 540), (16, 540, 1320)]
    assert appmod.schedules.get_day("1", 2) == day0  # applied to both selected days


def test_clear_day_removes_from_store(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [3])
    resp = client.post("/zones/1/schedule/clear", data={"day": "3"}, follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.schedules.get_day("1", 3) == []


def test_activate_controls_only_with_saved_schedule(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    resp = client.get("/zones/1/schedule")
    assert "Deactivate" not in resp.text  # nothing to activate yet
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    resp2 = client.get("/zones/1/schedule")
    assert "Activate" in resp2.text and "Deactivate" in resp2.text


def test_source_of_truth_note_only_without_saved_schedule(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    assert "source of truth" in client.get("/zones/1/schedule").text  # empty: note shown
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    assert "source of truth" not in client.get("/zones/1/schedule").text  # set: note hidden


def test_retry_resyncs_failed_zone_from_stored_schedule(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    # A zone was left failed with a stored schedule and program state.
    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0, 1])
    appmod.schedules.set_active("1", True)
    appmod.sync.set("1", "failed")

    fake = FakeHearthClient(
        [Room("1", "Living Room", 19.0, 20.0, is_off=False, min_temp=5.0, max_temp=30.0)]
    )
    appmod._retry_failed_syncs(fake)

    assert appmod.sync.get("1") == "synced"  # retry cleared the failure
    assert fake.applied  # the stored pattern was re-pushed
    assert fake.program_active["1"] is True  # program state re-applied


def _wait_for_sync() -> None:
    """Join the background schedule-sync workers a route started."""
    import threading

    for t in threading.enumerate():
        if t.name == "schedule-sync":
            t.join(timeout=5)


def _room_fake() -> FakeHearthClient:
    return FakeHearthClient(
        [Room("1", "Living Room", 19.0, 20.0, is_off=False, min_temp=5.0, max_temp=30.0)]
    )


def test_save_schedule_rejects_malformed_rows_with_an_error(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    resp = client.post(
        "/zones/1/schedule",
        data={
            "days": ["1"],
            "block_target": ["20", "18"],
            "block_start": ["07:00", "10:00"],
            "block_end": ["09:00", "08:00"],  # second row ends before it starts
        },
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert "Ends before it starts" in resp.text
    assert 'aria-invalid="true"' in resp.text
    assert 'value="10:00"' in resp.text  # what the user typed is kept
    assert appmod.schedules.get_zone("1") == {}  # nothing saved


@pytest.mark.parametrize(
    "data, message",
    [
        ({"block_target": "20", "block_start": "07:00", "block_end": "09:00"}, "Choose at least one day"),
        ({"days": "0"}, "Add at least one time frame"),
        ({"days": "0", "block_target": "200", "block_start": "07:00", "block_end": "08:00"}, "whole number from 5 to 30"),
        ({"days": "0", "block_target": "nan", "block_start": "07:00", "block_end": "08:00"}, "whole number from 5 to 30"),
        ({"days": "0", "block_target": "inf", "block_start": "07:00", "block_end": "08:00"}, "whole number from 5 to 30"),
        ({"days": "0", "block_target": "20.5", "block_start": "07:00", "block_end": "08:00"}, "whole number from 5 to 30"),
        ({"days": "9", "block_target": "20", "block_start": "07:00", "block_end": "08:00"}, "Unknown day"),
        ({"days": "²", "block_target": "20", "block_start": "07:00", "block_end": "08:00"}, "Unknown day"),
        ({"days": "0", "block_target": "20", "block_start": "07:00", "block_end": ""}, "Fill in the temperature"),
        ({"days": "0", "block_target": "20", "block_start": "7am", "block_end": "08:00"}, "HH:MM"),
        ({"days": "0", "block_target": ["20", "18"], "block_start": ["07:00", "08:00"],
          "block_end": ["09:00", "10:00"]}, "Overlaps another time frame"),
    ],
)
def test_save_schedule_validates_input(client, tmp_path, monkeypatch, data, message):
    appmod = _with_store(tmp_path, monkeypatch)
    resp = client.post("/zones/1/schedule", data=data, follow_redirects=False)
    assert resp.status_code == 400
    assert message in resp.text
    assert appmod.schedules.get_zone("1") == {}


def test_save_schedule_accepts_a_frame_ending_at_midnight(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    resp = client.post(
        "/zones/1/schedule",
        data={"days": "0", "block_target": ["20", "21"], "block_start": ["07:00", "18:00"],
              "block_end": ["09:00", "00:00"]},
        follow_redirects=False,
    )
    _wait_for_sync()
    assert resp.status_code == 303
    assert appmod.schedules.get_day("1", 0) == [Block(20, 420, 540), Block(21, 1080, 1440)]
    assert "18:00&ndash;24:00" in client.get("/zones/1/schedule").text


def test_schedule_routes_reject_non_numeric_zone(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    form = {"days": "0", "block_target": "20", "block_start": "07:00", "block_end": "08:00"}
    assert client.post("/zones/__active__/schedule", data=form).status_code == 404
    assert client.post("/zones/abc/program", data={"active": "1"}).status_code == 404
    assert client.get("/zones/x/schedule").status_code == 404
    assert appmod.schedules.get_active("0") is None


def test_clear_rejects_unknown_day(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    resp = client.post("/zones/1/schedule/clear", data={"day": "-1"}, follow_redirects=False)
    assert resp.status_code == 400
    assert appmod.sync.get("1") is None  # no push started, nothing stuck on pending


def test_edit_link_preloads_the_days_frames(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 420, 540), Block(21, 1020, 1440)], [2])
    page = client.get("/zones/1/schedule")
    assert 'href="/zones/1/schedule?edit=2#editor"' in page.text
    edit = client.get("/zones/1/schedule?edit=2").text
    assert "Edit Wednesday" in edit
    assert 'value="17:00"' in edit and 'value="00:00"' in edit  # 24:00 shown as 00:00
    assert 'name="days" value="2" checked' in edit


def test_editing_a_day_then_saving_keeps_every_frame(client, tmp_path, monkeypatch):
    """The reported bug: adding a second slot to a day must not lose the first."""
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    client.post(
        "/zones/1/schedule",
        data={"days": "0", "editing": "1", "block_target": ["20", "21"],
              "block_start": ["07:00", "17:00"], "block_end": ["09:00", "22:00"]},
    )
    _wait_for_sync()
    assert appmod.schedules.get_day("1", 0) == [Block(20, 420, 540), Block(21, 1020, 1320)]


def test_resync_pushes_the_whole_week_with_cleared_days(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0, 1])
    appmod.schedules.clear_day("1", 1)
    fake = _room_fake()
    assert appmod._resync_zone(fake, "1") is True
    sent = {d: blocks for _, blocks, days in fake.applied for d in days}
    assert sorted(sent) == list(range(7))  # every day written
    assert sent[0] == [Block(20, 420, 540)]
    assert sent[1] == []  # the cleared day goes out as cleared


def test_resync_of_a_fully_cleared_zone_clears_the_hub(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    appmod.schedules.clear_day("1", 0)
    fake = _room_fake()
    appmod._resync_zone(fake, "1")
    assert fake.applied == [("1", [], list(range(7)))]


def test_resync_leaves_unowned_zone_programs_alone(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)  # program state only, no schedule set here
    fake = _room_fake()
    appmod._resync_zone(fake, "1")
    assert fake.applied == []  # a vendor-app program is not wiped
    assert fake.program_active["1"] is False


def test_sync_status_reflects_every_day_not_the_last_push(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    class MondayAsleep:
        def set_day_pattern(self, zone, blocks, days):
            if 0 in days:
                raise HearthError("asleep")

    appmod.schedules.set_pattern("1", [Block(20, 0, 60)], [0])
    appmod._request_sync(MondayAsleep(), "1")
    _wait_for_sync()
    appmod.schedules.set_pattern("1", [Block(18, 0, 60)], [5])  # Saturday alone would succeed
    appmod._request_sync(MondayAsleep(), "1")
    _wait_for_sync()
    assert appmod.sync.get("1") == "failed"  # Monday still has not reached the hub


def test_sync_crash_is_recorded_as_failed(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    class Broken:
        def set_day_pattern(self, *a):
            raise RuntimeError("bug")

    appmod.schedules.set_pattern("1", [Block(20, 0, 60)], [0])
    appmod._request_sync(Broken(), "1")
    _wait_for_sync()
    assert appmod.sync.get("1") == "failed"
    assert "1" not in appmod._sync_running


def test_change_during_a_push_is_pushed_again(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 0, 60)], [0])
    pushed: list = []

    class EditsMidPush:
        def set_day_pattern(self, zone, blocks, days):
            pushed.append((list(blocks), list(days)))
            if len(pushed) == 1:  # the user saves again while the first push runs
                appmod.schedules.set_pattern("1", [Block(22, 0, 60)], [0])
                appmod._request_sync(self, "1")

    appmod._request_sync(EditsMidPush(), "1")
    _wait_for_sync()
    final_monday = [b for b, d in pushed if 0 in d][-1]
    assert final_monday == [Block(22, 0, 60)]  # the latest state landed last
    assert appmod.sync.get("1") == "synced"


def test_toggle_program_pushes_program_state(client, tmp_path, monkeypatch):
    _with_store(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    client.post("/zones/1/program", data={"active": "1"}, follow_redirects=False)
    _wait_for_sync()
    assert fake.program_active["1"] is True
    client.post("/zones/1/program", data={"active": "0"}, follow_redirects=False)
    _wait_for_sync()
    assert fake.program_active["1"] is False


def test_retry_loop_follows_the_current_client(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 0, 60)], [0])
    appmod.sync.set("1", "failed")
    current = _room_fake()
    monkeypatch.setattr(appmod, "get_client", lambda: current)

    def one_cycle(_seconds):
        if current.applied:
            raise SystemExit  # stop the endless loop after one retry
    monkeypatch.setattr(appmod._retry_wake, "wait", one_cycle)
    with pytest.raises(SystemExit):
        appmod._retry_loop()
    assert current.applied and appmod.sync.get("1") == "synced"


def test_import_backup_queues_restored_schedules_for_the_hub(client, tmp_path, monkeypatch):
    import io

    import hearthmage.app as appmod
    from hearthmage.settings import Settings
    from hearthmage.sync_store import SyncStore

    from hearthmage.schedule_store import ScheduleStore

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    monkeypatch.setattr(appmod, "schedules", ScheduleStore(str(tmp_path / "schedules.json")))
    monkeypatch.setattr(appmod, "sync", SyncStore(str(tmp_path / "sync.json")))
    bundle = {"hearthmage_backup": 1, "schedules": {"1": {"0": [[20, 420, 540]]}}}
    resp = client.post(
        "/settings/import",
        files={"backup": ("b.json", io.BytesIO(json.dumps(bundle).encode()), "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert appmod.sync.get("1") == "pending"  # queued, without building a hub client here
    assert appmod._retry_wake.is_set()  # retry loop woken to push it now
    fake = _room_fake()
    appmod._retry_failed_syncs(fake)  # what the woken retry loop does
    assert ("1", [Block(20, 420, 540)], [0]) in fake.applied
    assert appmod.sync.get("1") == "synced"


def test_import_backup_rejects_invalid_schedules(client, tmp_path, monkeypatch):
    import io

    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    bundle = {"hearthmage_backup": 1, "schedules": {"1": {"0": [[200, 420, 540]]}}}
    resp = client.post(
        "/settings/import",
        files={"backup": ("b.json", io.BytesIO(json.dumps(bundle).encode()), "application/json")},
    )
    assert resp.status_code == 400


def test_expired_holiday_is_not_shown(client, tmp_path, monkeypatch):
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    appmod.holidays.set("1", until="2020-01-01T08:00", arrival_temp=20.0, prev_setpoint=None)
    assert "Cancel holiday" not in client.get("/zones/1/schedule").text
    assert appmod.holidays.get("1") is None


def test_old_format_holiday_record_is_dropped(client, tmp_path, monkeypatch):
    # Records from before 2026-11-01 were sent to the hub with the wrong fields.
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    appmod.holidays._data["1"] = {"day": 5, "month": 11, "temp": 7.0, "prev_setpoint": None}
    assert "Cancel holiday" not in client.get("/zones/1/schedule").text
    assert appmod.holidays.get("1") is None

def test_push_is_verified_by_reading_the_hub_back(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)

    class Forgetful(FakeHearthClient):
        """Acks every write but the hub still holds nothing for Monday."""

        def read_day_pattern(self, room_id, day):
            return [] if day == 0 else super().read_day_pattern(room_id, day)

    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    assert appmod._resync_zone(_room_fake(), "1") is True  # read-back matches
    forgetful = Forgetful([Room("1", "Living Room", 19.0, 20.0, False, 5.0, 30.0)])
    assert appmod._resync_zone(forgetful, "1") is False  # acked, but not on the hub


def test_push_verification_fails_when_a_day_cannot_be_read(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)

    class Asleep(FakeHearthClient):
        def read_day_pattern(self, room_id, day):
            raise HearthError("asleep")

    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    assert appmod._resync_zone(Asleep([Room("1", "L", 19.0, 20.0, False, 5.0, 30.0)]), "1") is False


class _StubbornProgram(FakeHearthClient):
    """Acks *ON/*OFF but its radiator keeps the program on (as all four did
    live on 2026-11-26 while the app recorded them off)."""

    def read_program_active(self, room_id):
        return True


def _one_room(cls=FakeHearthClient, target=20.0):
    return cls([Room("1", "L", 19.0, target, False, 5.0, 30.0)])


def test_program_switch_is_verified_by_reading_the_hub_back(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    assert appmod._resync_zone(_room_fake(), "1") is True  # read back off: synced
    stubborn = _one_room(_StubbornProgram)
    assert appmod._resync_zone(stubborn, "1") is False  # acked, but still on at the hub
    assert stubborn.program_active["1"] is False  # the switch-off was still sent


def test_a_program_read_back_that_settles_after_the_pause_counts(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    pauses = []
    monkeypatch.setattr(appmod, "_PROGRAM_VERIFY_PAUSE", 2.0)
    monkeypatch.setattr(appmod.time, "sleep", pauses.append)
    reads = iter([True, False])  # still on just after the ack, off a moment later

    class Slow(FakeHearthClient):
        def read_program_active(self, room_id):
            return next(reads)

    appmod.schedules.set_active("1", False)
    assert appmod._resync_zone(_one_room(Slow), "1") is True
    assert pauses == [2.0]


def test_program_switch_fails_the_sync_when_it_cannot_be_read_back(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)

    class Unreadable(FakeHearthClient):
        def read_program_active(self, room_id):
            raise HearthError("asleep")

    appmod.schedules.set_active("1", True)
    assert appmod._resync_zone(_one_room(Unreadable), "1") is False


def test_an_unknown_program_value_trusts_the_ack(tmp_path, monkeypatch):
    # Only 11 and 253 were seen live; anything else is not taken as a verdict.
    appmod = _with_store(tmp_path, monkeypatch)

    class Unknown(FakeHearthClient):
        def read_program_active(self, room_id):
            return None

    appmod.schedules.set_active("1", False)
    hub = _one_room(Unknown)
    assert appmod._resync_zone(hub, "1") is True
    appmod.sync.set("1", "synced")
    appmod._check_program_drift(hub)
    assert appmod.sync.get("1") == "synced"


def test_a_recorded_holiday_skips_the_program_read_back(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.holidays.set("1", until=_in_days(3) + "T08:00", arrival_temp=20.0, prev_setpoint=None)
    appmod.schedules.set_active("1", False)
    assert appmod._resync_zone(_one_room(_StubbornProgram), "1") is True


def test_a_program_that_never_reads_back_right_is_given_up_on(tmp_path, monkeypatch):
    # Each push can send *OFF, which moves setpoints, so it must not repeat forever.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    stubborn = _one_room(_StubbornProgram)
    results = [appmod._resync_zone(stubborn, "1") for _ in range(appmod._PROGRAM_CORRECTIONS_PER_DAY + 1)]
    assert results == [False] * appmod._PROGRAM_CORRECTIONS_PER_DAY + [True]
    appmod.sync.set("1", "synced")
    appmod._check_program_drift(stubborn)  # capped: not pushed again today
    assert appmod.sync.get("1") == "synced"
    appmod._request_sync(stubborn, "1")  # the user's own change starts the count afresh
    _wait_for_sync()
    assert appmod.sync.get("1") == "failed"  # it checks (and disagrees) again


class _OffMovesSetpoint(FakeHearthClient):
    """Like the live radiators: *OFF moves the hub's setpoint to 7, which the
    client only learns at its next poll. Records the targets sent."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.sent = []

    def set_program_active(self, room_id, active):
        super().set_program_active(room_id, active)
        if not active:
            self.hub_setpoint = 7.0

    def set_temperature(self, room_id, temperature):
        self.sent.append(temperature)
        super().set_temperature(room_id, temperature)


def test_switching_the_program_off_puts_the_target_back(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    hub = _one_room(_OffMovesSetpoint, target=5.0)
    assert appmod._resync_zone(hub, "1") is True
    assert hub.sent == [5.0]
    # Switching it on leaves the target to the program.
    appmod.schedules.set_active("1", True)
    hub.sent.clear()
    appmod._resync_zone(hub, "1")
    assert hub.sent == []


def test_a_target_set_during_the_program_push_is_not_overwritten(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)

    class UserMeanwhile(_OffMovesSetpoint):
        def set_program_active(self, room_id, active):
            super().set_program_active(room_id, active)
            FakeHearthClient.set_temperature(self, room_id, 22.0)  # the user, from the UI

    hub = _one_room(UserMeanwhile, target=5.0)
    appmod._resync_zone(hub, "1")
    assert hub.sent == []
    assert hub.list_rooms()[0].target_temp == 22.0


def test_a_program_that_drifts_on_the_hub_is_pushed_again(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    appmod.sync.set("1", "synced")
    fake = _room_fake()
    fake.program_active["1"] = True  # something switched it back on at the hub
    appmod._check_program_drift(fake)
    assert appmod.sync.get("1") == "pending"
    appmod._retry_failed_syncs(fake)
    assert fake.program_active["1"] is False
    assert appmod.sync.get("1") == "synced"


def test_the_drift_check_leaves_a_zone_the_user_changed_meanwhile(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    appmod.sync.set("1", "synced")

    class Hub(FakeHearthClient):
        def read_program_active(self, room_id):
            # While this read waits for the wire, the user switches the
            # program on and that push completes.
            appmod.schedules.set_active("1", True)
            appmod._sync_gen["1"] = appmod._sync_gen.get("1", 0) + 1
            return True

    appmod._check_program_drift(_one_room(Hub))
    assert appmod.sync.get("1") == "synced"


def test_the_drift_check_leaves_agreeing_unreadable_and_held_zones_alone(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    for zone in ("1", "2", "3"):
        appmod.schedules.set_active(zone, False)
        appmod.sync.set(zone, "synced")
    appmod.holidays.set("3", until=_in_days(3) + "T08:00", arrival_temp=20.0, prev_setpoint=None)
    read = []

    class Hub(FakeHearthClient):
        def read_program_active(self, room_id):
            read.append(room_id)
            if room_id == "2":
                raise HearthError("asleep")
            return room_id == "3"  # zone 3 reads on, but a holiday hold is recorded

    rooms = [Room(z, z, 19.0, 20.0, False, 5.0, 30.0) for z in ("1", "2", "3")]
    appmod._check_program_drift(Hub(rooms))
    assert read == ["1", "2"]  # the held zone is not even read
    assert [appmod.sync.get(z) for z in ("1", "2", "3")] == ["synced"] * 3


def test_the_drift_check_runs_at_most_hourly(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    appmod.schedules.set_active("1", False)
    appmod.sync.set("1", "synced")
    reads = []

    class Hub(FakeHearthClient):
        def read_program_active(self, room_id):
            reads.append(room_id)
            return False

    hub = _one_room(Hub)
    appmod._check_program_drift(hub)  # the first cycle after start checks at once
    clock["now"] += appmod._DRIFT_CHECK_EVERY - 1
    appmod._check_program_drift(hub)
    clock["now"] += 2
    appmod._check_program_drift(hub)
    assert reads == ["1", "1"]


def test_holiday_back_to_the_weekly_schedule_records_the_program_on(client, tmp_path, monkeypatch):
    # The hub resumes the program when the hold ends (*RH ...#251); the app
    # must agree, or its program check would switch it off again.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    form = {"until": _in_days(4), "until_time": "17:30", "arrival": "temp", "arrival_temp": "20"}
    assert client.post("/zones/1/holiday", data=form, follow_redirects=False).status_code == 303
    assert appmod.schedules.get_active("1") is False  # a fixed temperature changes nothing
    form["arrival"] = "program"
    assert client.post("/zones/1/holiday", data=form, follow_redirects=False).status_code == 303
    assert appmod.schedules.get_active("1") is True


def test_cancelling_a_back_to_the_schedule_holiday_undoes_it(client, tmp_path, monkeypatch):
    # The program was off and the hold switched it on; cancelling early puts
    # it back off and restores the target the zone had, not the hold level.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", 21.0)
    form = {"until": _in_days(4), "until_time": "17:30", "arrival": "program", "arrival_temp": ""}
    assert client.post("/zones/1/holiday", data=form, follow_redirects=False).status_code == 303
    fake.set_temperature("1", 7.0)  # the zone sits at its hold level
    assert client.post("/zones/1/holiday/cancel", follow_redirects=False).status_code == 303
    _wait_for_sync()
    assert appmod.schedules.get_active("1") is False
    assert fake.list_rooms()[0].target_temp == 21.0
    assert fake.program_active["1"] is False  # the hub's clear resumed it; ours was pushed


def test_a_schedule_holiday_leaves_a_never_set_program_unmanaged(client, tmp_path, monkeypatch):
    # A zone whose program the app never set (run from the vendor app) must not
    # become one the app's program check starts switching; cancel still
    # restores its target.
    appmod = _with_store(tmp_path, monkeypatch)
    assert appmod.schedules.get_active("1") is None
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", 21.0)
    form = {"until": _in_days(4), "until_time": "17:30", "arrival": "program", "arrival_temp": ""}
    client.post("/zones/1/holiday", data=form, follow_redirects=False)
    assert appmod.schedules.get_active("1") is None
    fake.set_temperature("1", 7.0)  # the hold level
    client.post("/zones/1/holiday/cancel", follow_redirects=False)
    _wait_for_sync()
    assert appmod.schedules.get_active("1") is None
    assert fake.list_rooms()[0].target_temp == 21.0
    assert "1" not in fake.program_active  # never switched


def test_restarting_a_schedule_holiday_with_a_temperature_puts_the_flag_back(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    form = {"until": _in_days(4), "until_time": "17:30", "arrival": "program", "arrival_temp": ""}
    client.post("/zones/1/holiday", data=form, follow_redirects=False)
    assert appmod.schedules.get_active("1") is True
    form.update(arrival="temp", arrival_temp="20")
    client.post("/zones/1/holiday", data=form, follow_redirects=False)
    assert appmod.schedules.get_active("1") is False
    assert appmod.holidays.get("1")["prev_active"] is False


def test_cancelling_keeps_a_program_change_made_during_the_hold(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", True)
    form = {"until": _in_days(4), "until_time": "17:30", "arrival": "temp", "arrival_temp": "20"}
    assert client.post("/zones/1/holiday", data=form, follow_redirects=False).status_code == 303
    appmod.schedules.set_active("1", False)  # the user switched it off meanwhile
    assert client.post("/zones/1/holiday/cancel", follow_redirects=False).status_code == 303
    assert appmod.schedules.get_active("1") is False


def test_no_target_is_restored_during_a_holiday_hold(tmp_path, monkeypatch):
    # The hold level is not the user's target: re-sending it would also teach
    # the client 7 C as the zone's last on-target.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.holidays.set("1", until=_in_days(3) + "T08:00", arrival_temp=20.0, prev_setpoint=21.0)
    appmod.schedules.set_active("1", False)
    hub = _one_room(_OffMovesSetpoint, target=7.0)
    appmod._resync_zone(hub, "1")
    assert hub.sent == []


def test_load_from_radiator_previews_without_saving(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    fake.programs[("1", 2)] = [Block(19, 360, 480), Block(21, 1080, 1440)]
    resp = client.post("/zones/1/schedule/load")
    assert resp.status_code == 200
    assert "On the radiator" in resp.text
    assert "18:00&ndash;24:00" in resp.text
    assert 'name="day2" value="19,360,480;21,1080,1440"' in resp.text
    assert appmod.schedules.get_zone("1") == {}  # nothing replaced yet


def test_load_from_radiator_reports_an_unreadable_day(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()

    def asleep_on_wednesday(room_id, day):
        if day == 2:
            raise HearthError("Zone 1 day 2: no answer")
        return []

    monkeypatch.setattr(fake, "read_day_pattern", asleep_on_wednesday)
    resp = client.post("/zones/1/schedule/load")
    assert "Couldn&#39;t read Wednesday" in resp.text
    assert "Replace saved schedule" not in resp.text


def test_load_from_radiator_says_when_it_already_matches(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    fake.programs[("1", 0)] = [Block(20, 420, 540)]
    resp = client.post("/zones/1/schedule/load")
    assert "already matches" in resp.text
    assert "Replace saved schedule" not in resp.text


def test_apply_loaded_week_replaces_and_syncs(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0, 1])
    resp = client.post(
        "/zones/1/schedule/load/apply",
        data={"day2": "19,360,480;21,1080,1440", **{f"day{d}": "" for d in (0, 1, 3, 4, 5, 6)}},
        follow_redirects=False,
    )
    _wait_for_sync()
    assert resp.status_code == 303
    assert appmod.schedules.get_zone("1") == {2: [Block(19, 360, 480), Block(21, 1080, 1440)]}
    assert appmod.sync.get("1") == "synced"


@pytest.mark.parametrize("bad", ["19,360", "99,360,480", "19,480,360", "x", "19,0,600;20,300,700"])
def test_apply_loaded_week_rejects_tampered_input(client, tmp_path, monkeypatch, bad):
    appmod = _with_store(tmp_path, monkeypatch)
    resp = client.post("/zones/1/schedule/load/apply", data={"day0": bad})
    assert resp.status_code == 400
    assert appmod.schedules.get_zone("1") == {}


def test_settings_cloud_toggle(client, tmp_path, monkeypatch):
    fake = app.dependency_overrides[get_client]()
    fake.cloud_reporting = True
    part = client.get("/settings/cloud")
    assert "is sending data to the manufacturer" in part.text
    resp = client.post("/settings/cloud", data={"enabled": "0"}, headers={"HX-Request": "true"})
    assert fake.cloud_reporting is False
    assert "is not sending data" in resp.text
    resp = client.post("/settings/cloud", data={"enabled": "1"}, follow_redirects=False)
    assert fake.cloud_reporting is True
    assert resp.status_code == 303  # no-JS fallback returns to the settings page


def test_settings_cloud_reports_an_unreachable_hub(client, monkeypatch):
    fake = app.dependency_overrides[get_client]()

    def unreachable():
        raise HearthError("No response from hub")

    monkeypatch.setattr(fake, "read_cloud_reporting", unreachable)
    assert "Couldn&#39;t read this setting from the hub" in client.get("/settings/cloud").text


def _with_holiday(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.holiday_store import HolidayStore

    monkeypatch.setattr(appmod, "holidays", HolidayStore(str(tmp_path / "holiday.json")))
    return appmod


def _in_days(n: int) -> str:
    from datetime import date, timedelta

    return (date.today() + timedelta(days=n)).isoformat()


def test_start_holiday_sends_days_from_today(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    resp = client.post(
        "/zones/1/holiday",
        data={"until": _in_days(4), "until_time": "17:30", "arrival": "temp", "arrival_temp": "20"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/zones/1/schedule"
    fake = app.dependency_overrides[get_client]()
    assert fake.holiday["1"] == {"active": True, "days": 4, "hour": 17, "minute": 30,
                                 "arrival_temp": 20.0}
    stored = appmod.holidays.get("1")
    assert stored["until"] == f"{_in_days(4)}T17:30"
    assert stored["arrival_temp"] == 20.0
    assert stored["prev_setpoint"] == 21.0  # the room's target before the hold


@pytest.mark.parametrize("asked, restore", [(22.0, 22.0), (0, None)])
def test_start_holiday_remembers_the_target_asked_for_even_if_unconfirmed(
    client: TestClient, tmp_path, monkeypatch, asked, restore
):
    # The user asked for 22 (or Off); the radiator has not confirmed it when the
    # holiday starts. set_holiday drops that waiting setpoint, so the card goes
    # back to the last confirmed 18. Cancelling the holiday early must restore
    # what the user asked for, not the 18. Off stays "nothing to restore".
    from dataclasses import replace

    appmod = _with_holiday(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", asked)
    real_set_holiday = fake.set_holiday

    def set_holiday_dropping_the_waiting_setpoint(room_id, **kwargs):
        fake._rooms[room_id] = replace(fake._rooms[room_id], target_temp=18.0, is_off=False)
        real_set_holiday(room_id, **kwargs)

    monkeypatch.setattr(fake, "set_holiday", set_holiday_dropping_the_waiting_setpoint)
    resp = client.post(
        "/zones/1/holiday",
        data={"until": _in_days(4), "until_time": "17:30", "arrival": "program"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert appmod.holidays.get("1")["prev_setpoint"] == restore


def test_starting_a_holiday_again_keeps_the_setpoint_to_restore(
    client: TestClient, tmp_path, monkeypatch
):
    # A second submit (double click, stale tab) while the hold runs must not
    # replace the 21 to restore with the hold's own frost level.
    from dataclasses import replace

    appmod = _with_holiday(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    form = {"until_time": "17:30", "arrival": "program"}
    client.post("/zones/1/holiday", data={**form, "until": _in_days(4)}, follow_redirects=False)
    fake._rooms["1"] = replace(fake._rooms["1"], target_temp=7.0)  # the radiator now holds frost
    resp = client.post("/zones/1/holiday", data={**form, "until": _in_days(6)}, follow_redirects=False)
    assert resp.status_code == 303
    stored = appmod.holidays.get("1")
    assert stored["prev_setpoint"] == 21.0
    assert stored["until"] == f"{_in_days(6)}T17:30"  # the new end still applies


def test_a_holiday_that_has_ended_does_not_pass_on_its_setpoint(
    client: TestClient, tmp_path, monkeypatch
):
    appmod = _with_holiday(tmp_path, monkeypatch)
    appmod.holidays.set("1", until="2020-01-01T08:00", arrival_temp=None, prev_setpoint=25.0)
    client.post(
        "/zones/1/holiday",
        data={"until": _in_days(4), "until_time": "17:30", "arrival": "program"},
        follow_redirects=False,
    )
    assert appmod.holidays.get("1")["prev_setpoint"] == 21.0  # the room's target now


def test_start_holiday_talks_to_the_hub_off_the_event_loop(client, tmp_path, monkeypatch):
    # A hub write can block for half a minute when the radiator is asleep. On the
    # event loop that would freeze every other request, /healthz included.
    import asyncio

    _with_holiday(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    seen = {}

    def set_holiday(room_id, **kwargs):
        try:
            asyncio.get_running_loop()
            seen["on_event_loop"] = True
        except RuntimeError:
            seen["on_event_loop"] = False

    monkeypatch.setattr(fake, "set_holiday", set_holiday)
    resp = client.post(
        "/zones/1/holiday",
        data={"until": _in_days(4), "until_time": "17:30", "arrival": "temp", "arrival_temp": "20"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert seen == {"on_event_loop": False}


def test_start_holiday_can_resume_the_schedule(client: TestClient, tmp_path, monkeypatch):
    _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    client.post("/zones/1/holiday",
                data={"until": _in_days(2), "until_time": "08:00", "arrival": "program"})
    fake = app.dependency_overrides[get_client]()
    assert fake.holiday["1"]["arrival_temp"] is None


@pytest.mark.parametrize("data, message", [
    ({"until": _in_days(-1), "until_time": "08:00", "arrival": "program"}, "in the future"),
    ({"until": _in_days(300), "until_time": "08:00", "arrival": "program"}, "240 days"),
    ({"until": "not-a-date", "until_time": "08:00", "arrival": "program"}, "date"),
    ({"until": _in_days(2), "until_time": "8am", "arrival": "program"}, "HH:MM"),
    ({"until": _in_days(2), "until_time": "08:00", "arrival": "temp", "arrival_temp": "99"}, "5 to 30"),
])
def test_start_holiday_rejects_bad_input(client, tmp_path, monkeypatch, data, message):
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    resp = client.post("/zones/1/holiday", data=data, follow_redirects=False)
    assert resp.status_code == 400
    assert message in resp.text
    assert "1" not in app.dependency_overrides[get_client]().holiday  # nothing sent
    assert appmod.holidays.get("1") is None


def test_cancel_holiday_clears_and_restores_setpoint(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    appmod.holidays.set("1", until=f"{_in_days(3)}T08:00", arrival_temp=20.0, prev_setpoint=21.0)
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", 7)
    resp = client.post("/zones/1/holiday/cancel", follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.holidays.get("1") is None
    assert fake.holiday["1"]["active"] is False  # hub hold cleared
    room = next(r for r in fake.list_rooms() if r.id == "1")
    assert room.target_temp == 21.0  # setpoint restored


def test_cancel_holiday_keeps_the_hold_when_the_hub_does_not_answer(client, tmp_path, monkeypatch):
    # The radiator is asleep: the hub still holds the zone, so the app must keep
    # its record (and the setpoint to restore) and let the user try again.
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    appmod.holidays.set("1", until=f"{_in_days(3)}T08:00", arrival_temp=20.0, prev_setpoint=21.0)
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", 7)

    def asleep(room_id):
        raise HearthError("Holiday clear failed for zone 1: 'ER,1'")

    monkeypatch.setattr(fake, "clear_holiday", asleep)
    resp = client.post("/zones/1/holiday/cancel", follow_redirects=False)
    assert resp.status_code == 502
    assert "didn&#39;t cancel the holiday" in resp.text or "didn't cancel the holiday" in resp.text
    assert "Cancel holiday" in resp.text  # still offered, so it can be retried
    assert appmod.holidays.get("1")["prev_setpoint"] == 21.0
    room = next(r for r in fake.list_rooms() if r.id == "1")
    assert room.target_temp == 7.0  # no restore while the hold is still on


def test_cancel_holiday_leaves_a_running_program_alone(client, tmp_path, monkeypatch):
    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_pattern("1", [Block(20, 420, 540)], [0])
    appmod.schedules.set_active("1", True)
    appmod.holidays.set("1", until=f"{_in_days(3)}T08:00", arrival_temp=None, prev_setpoint=21.0)
    fake = app.dependency_overrides[get_client]()
    fake.set_temperature("1", 7)
    client.post("/zones/1/holiday/cancel")
    room = next(r for r in fake.list_rooms() if r.id == "1")
    assert room.target_temp == 7.0  # not forced to a manual target over the program


def test_schedule_page_shows_active_holiday(client: TestClient, tmp_path, monkeypatch):
    from datetime import date, timedelta

    appmod = _with_holiday(tmp_path, monkeypatch)
    _with_store(tmp_path, monkeypatch)
    until = date.today() + timedelta(days=3)
    appmod.holidays.set("1", until=f"{until.isoformat()}T17:30", arrival_temp=20.0,
                        prev_setpoint=21.0)
    page = client.get("/zones/1/schedule").text
    assert "Cancel holiday" in page
    assert f"{until:%a %d %b}, 17:30" in page
    assert "20&deg;C" in page
    appmod.holidays.set("1", until=f"{until.isoformat()}T17:30", arrival_temp=None,
                        prev_setpoint=None)
    assert "weekly schedule" in client.get("/zones/1/schedule").text


def test_retry_keeps_failed_when_still_unreachable(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.sync.set("1", "failed")

    class Boom:
        def set_day_pattern(self, *a):
            raise HearthError("still asleep")

    appmod._retry_failed_syncs(Boom())
    assert appmod.sync.get("1") == "failed"  # stays failed for the next retry


class _AsleepZone:
    """A hub whose radiator never answers a schedule write; counts the attempts."""

    def __init__(self) -> None:
        self.day_writes = 0
        self.toggles = 0

    def set_day_pattern(self, *a):
        self.day_writes += 1
        raise HearthError("still asleep")

    def set_program_active(self, *a):
        self.toggles += 1
        raise HearthError("still asleep")


def test_resync_stops_sending_days_at_the_first_write_the_hub_does_not_take(tmp_path, monkeypatch):
    # Two day-groups: once one write fails the radiator is asleep, so the other
    # would only be another doomed RF attempt.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.schedules.set_pattern("1", [Block(18, 0, 600)], [1])
    appmod.schedules.set_active("1", True)
    hub = _AsleepZone()
    assert appmod._resync_zone(hub, "1") is False
    assert hub.day_writes == 1


def test_switching_the_program_on_drops_a_setpoint_still_waiting_for_the_radiator(
    client: TestClient, tmp_path, monkeypatch
):
    # A manual 22 C is still being retried for a sleeping radiator. If the user
    # now hands the zone to its weekly program, that old 22 must not be sent
    # after the program is on. Switching the program off leaves it alone.
    _with_store(tmp_path, monkeypatch)
    fake = app.dependency_overrides[get_client]()
    cancelled: list[str] = []
    fake.cancel_waiting_setpoint = cancelled.append
    client.post("/zones/1/program", data={"active": "0"}, follow_redirects=False)
    assert cancelled == []
    client.post("/zones/1/program", data={"active": "1"}, follow_redirects=False)
    assert cancelled == ["1"]


def test_program_switch_is_still_sent_when_the_week_will_not_go_through(tmp_path, monkeypatch):
    # Switching the weekly program off is how a user stops unwanted heating. It
    # is one short command and must not wait for a week write that keeps failing.
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.schedules.set_active("1", False)

    class WeekFails(FakeHearthClient):
        def set_day_pattern(self, *a):
            raise HearthError("program write timed out")

    hub = WeekFails([Room("1", "L", 19.0, 20.0, False, 5.0, 30.0)])
    assert appmod._resync_zone(hub, "1") is False  # still not synced...
    assert hub.program_active["1"] is False  # ...but the switch-off reached the hub


def test_a_change_or_a_new_hub_clears_the_retry_wait(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.sync.set("1", "failed")
    asleep = _AsleepZone()
    for _ in range(4):  # fail until the wait is several minutes long
        appmod._retry_failed_syncs(asleep)
        clock["now"] += appmod._RETRY_MAX_WAIT
    assert appmod._sync_backoff["1"][0] == 4
    # The hub address is corrected: retries must not sit out the old wait.
    appmod._drop_client()
    assert appmod._sync_backoff == {}
    fake = _room_fake()
    appmod._retry_failed_syncs(fake)
    assert appmod.sync.get("1") == "synced"
    # And a user's own change starts the count afresh rather than adding to it.
    appmod._sync_backoff["1"] = (5, clock["now"] + 9999)
    appmod._request_sync(fake, "1")
    assert "1" not in appmod._sync_backoff or appmod._sync_backoff["1"][0] <= 1


def test_retry_backs_off_from_a_zone_that_keeps_failing(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.sync.set("1", "failed")
    hub = _AsleepZone()

    appmod._retry_failed_syncs(hub)  # first retry: tried, fails
    assert hub.day_writes == 1
    clock["now"] += 59
    appmod._retry_failed_syncs(hub)  # too soon
    assert hub.day_writes == 1
    clock["now"] += 2  # 61 s after the first failure
    appmod._retry_failed_syncs(hub)
    assert hub.day_writes == 2
    clock["now"] += 61  # the wait has doubled to 120 s, so this is still too soon
    appmod._retry_failed_syncs(hub)
    assert hub.day_writes == 2
    clock["now"] += 60
    appmod._retry_failed_syncs(hub)
    assert hub.day_writes == 3
    clock["now"] += 100 * 3600  # however long it has failed, the wait is capped
    appmod._retry_failed_syncs(hub)
    clock["now"] += appmod._RETRY_MAX_WAIT + 1
    appmod._retry_failed_syncs(hub)
    assert hub.day_writes == 5


def test_a_newly_queued_or_recovered_zone_is_pushed_without_waiting(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    appmod.schedules.set_pattern("1", [Block(20, 0, 600)], [0])
    appmod.sync.set("1", "failed")
    appmod._retry_failed_syncs(_AsleepZone())  # now backing off
    # A backup import (or a new change) queues the zone as pending: push at once.
    appmod.sync.set("1", "pending")
    fake = _room_fake()
    appmod._retry_failed_syncs(fake)
    assert appmod.sync.get("1") == "synced"
    # ...and the success wipes the backoff, so a later failure starts from 60 s.
    assert "1" not in appmod._sync_backoff


# ---- MQTT settings --------------------------------------------------------


def _mqtt_env(tmp_path, monkeypatch, env=None):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env=env or {}))
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "_client_hub", None)
    restarts: list[bool] = []
    monkeypatch.setattr(appmod, "_restart_mqtt", lambda: restarts.append(True))
    return appmod, restarts


def test_settings_page_shows_mqtt_section_without_password(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert "Home Assistant (MQTT)" in resp.text
    assert "10.0.0.5" in resp.text
    assert "sekret" not in resp.text  # the stored password is never rendered
    assert "leave blank to keep" in resp.text  # placeholder signals one is set


def test_settings_page_warns_when_ui_is_open(tmp_path, monkeypatch):
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    assert "anyone on" in resp.text  # open-UI warning


def test_settings_page_no_warning_with_auth(tmp_path, monkeypatch):
    _mqtt_env(
        tmp_path, monkeypatch,
        env={"HEARTHMAGE_PASSWORD": "swordfish", "HEARTHMAGE_SECRET_KEY": "testkey"},
    )
    c = TestClient(app)
    c.post("/login", data={"password": "swordfish"})
    resp = c.get("/settings")
    assert resp.status_code == 200
    assert "anyone on" not in resp.text


def test_save_mqtt_persists_and_restarts_bridge(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.0.0.5", "port": "1883", "username": "hearth",
              "password": "sekret", "base_topic": "home/heat"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"
    cfg = appmod.settings.mqtt_config()
    assert cfg["host"] == "10.0.0.5"
    assert cfg["password"] == "sekret"
    assert cfg["base_topic"] == "home/heat"
    assert restarts  # the bridge was restarted with the new settings


def test_save_mqtt_blank_password_keeps_stored(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.0.0.5", "port": "1883", "username": "hearth",
              "password": "", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert appmod.settings.mqtt_config()["password"] == "sekret"


def test_save_mqtt_new_host_with_blank_password_is_rejected(tmp_path, monkeypatch):
    # The stored password must not follow the settings to a new broker: the
    # bridge would send it in a plaintext CONNECT to whatever host was typed.
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.6.6.6", "port": "1883", "username": "hearth",
              "password": "", "base_topic": "elsewhere"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert 'id="mqtt_password_error" role="alert"' in resp.text
    assert 'aria-describedby="mqtt_password_error"' in resp.text
    assert 'aria-invalid="true"' in resp.text
    assert 'value="10.6.6.6"' in resp.text  # what the user typed is kept
    assert 'value="elsewhere"' in resp.text
    assert "sekret" not in resp.text
    assert "leave blank to keep" not in resp.text  # would contradict the error
    assert 'placeholder="Enter the broker password"' in resp.text
    assert not restarts
    from hearthmage.settings import Settings
    cfg = Settings(str(tmp_path / "c.json"), env={}).mqtt_config()
    assert (cfg["host"], cfg["password"], cfg["base_topic"]) == ("10.0.0.5", "sekret", "hearthmage")


def test_save_mqtt_changed_port_or_username_with_blank_password_is_rejected(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    for port, username in (("8883", "hearth"), ("1883", "intruder")):
        resp = TestClient(app).post(
            "/settings/mqtt",
            data={"host": "10.0.0.5", "port": port, "username": username,
                  "password": "", "base_topic": "hearthmage"},
            follow_redirects=False,
        )
        assert resp.status_code == 400
    assert not restarts
    cfg = appmod.settings.mqtt_config()
    assert (cfg["port"], cfg["username"]) == (1883, "hearth")


def test_save_mqtt_refused_by_the_save_itself_gives_the_form_error(tmp_path, monkeypatch):
    # A concurrent save can change the stored broker after any early check
    # the route makes; the save's own refusal (taken under the settings lock)
    # must give the form error, not a 500.
    from hearthmage.settings import MqttPasswordReentry

    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    monkeypatch.setattr(appmod.settings, "mqtt_password_needs_reentry", lambda *a: False)

    def refuse(*args, **kwargs):
        raise MqttPasswordReentry("broker changed under us")

    monkeypatch.setattr(appmod.settings, "set_mqtt", refuse)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.6.6.6", "port": "1883", "username": "hearth",
              "password": "", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert not restarts
    assert appmod.settings.mqtt_config()["host"] == "10.0.0.5"


def test_settings_page_survives_an_infinite_stored_port(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"mqtt": {"host": "10.0.0.5", "port": Infinity}}')
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert 'value="1883"' in resp.text


def test_import_with_an_infinite_port_is_rejected(tmp_path, monkeypatch):
    _mqtt_env(tmp_path, monkeypatch)
    raw = b'{"hearthmage_backup": 1, "config": {"mqtt": {"host": "10.0.0.5", "port": Infinity}}}'
    resp = TestClient(app).post(
        "/settings/import", files={"backup": ("b.json", raw, "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert not (tmp_path / "c.json").exists()


def test_save_mqtt_first_save_does_not_send_env_password_to_new_host(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(
        tmp_path, monkeypatch,
        env={"HEARTHMAGE_MQTT_HOST": "10.0.0.5", "HEARTHMAGE_MQTT_PASSWORD": "envpass"},
    )
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.6.6.6", "port": "1883", "username": "",
              "password": "", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert not restarts
    assert not (tmp_path / "c.json").exists()


def test_save_mqtt_new_host_with_new_password_or_clear_is_saved(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    c = TestClient(app)
    resp = c.post(
        "/settings/mqtt",
        data={"host": "10.0.0.6", "port": "1883", "username": "hearth",
              "password": "fresh", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert appmod.settings.mqtt_config()["password"] == "fresh"
    resp = c.post(
        "/settings/mqtt",
        data={"host": "10.0.0.7", "port": "1883", "username": "hearth",
              "password": "", "clear_password": "1", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    cfg = appmod.settings.mqtt_config()
    assert (cfg["host"], cfg["password"]) == ("10.0.0.7", None)
    assert len(restarts) == 2


def test_import_does_not_carry_stored_password_to_a_new_broker(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "brokerpass")
    bundle = {"hearthmage_backup": 1,
              "config": {"mqtt": {"host": "10.6.6.6", "port": 1883, "username": "hearth"}}}
    resp = TestClient(app).post(
        "/settings/import",
        files={"backup": ("b.json", json.dumps(bundle).encode(), "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    from hearthmage.settings import Settings
    restored = Settings(str(tmp_path / "c.json"), env={}).mqtt_config()
    assert (restored["host"], restored["password"]) == ("10.6.6.6", None)


def test_save_mqtt_clear_password(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.0.0.5", "port": "1883", "username": "hearth",
              "password": "", "clear_password": "1", "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert appmod.settings.mqtt_config()["password"] is None


def test_disable_mqtt_clears_and_restarts(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "sekret")
    resp = TestClient(app).post("/settings/mqtt/disable", follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.settings.mqtt_enabled is False
    assert restarts


def test_export_redacts_mqtt_password_and_secret_key(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "brokerpass")
    appmod.settings.secret_key()  # force one to be generated and stored
    resp = TestClient(app).get("/settings/export")
    assert resp.status_code == 200
    assert "brokerpass" not in resp.text
    assert "secret_key" not in resp.text


def test_import_round_trip_preserves_stored_password(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "set", "brokerpass")
    c = TestClient(app)
    exported = c.get("/settings/export").content
    resp = c.post(
        "/settings/import",
        files={"backup": ("b.json", exported, "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    from hearthmage.settings import Settings
    restored = Settings(str(tmp_path / "c.json"), env={})
    assert restored.mqtt_config()["password"] == "brokerpass"


def test_save_mqtt_blank_host_saves_nothing(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "   ", "port": "1883", "username": "", "password": "",
              "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert appmod.settings.mqtt_config() is None
    assert not restarts


def test_save_mqtt_bad_port_falls_back(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    for bad in ("nope", "0", "70000"):
        TestClient(app).post(
            "/settings/mqtt",
            data={"host": "10.0.0.5", "port": bad, "username": "", "password": "",
                  "base_topic": "hearthmage"},
            follow_redirects=False,
        )
        assert appmod.settings.mqtt_config()["port"] == 1883


def test_save_mqtt_strips_host(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    TestClient(app).post(
        "/settings/mqtt",
        data={"host": "  10.0.0.5  ", "port": "1883", "username": "", "password": "",
              "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert appmod.settings.mqtt_config()["host"] == "10.0.0.5"


def test_restart_mqtt_disconnects_before_stopping_the_loop(tmp_path, monkeypatch):
    # paho's documented order: disconnect() lets the network thread send
    # DISCONNECT and leave its select at once; loop_stop() then joins it.
    import hearthmage.app as appmod
    from hearthmage.mqtt_bridge import MqttBridge
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    appmod.settings.set_mqtt("10.0.0.5", 1883, "", "keep", "")
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "mqtt_bridge", None)
    calls = []

    class FakeClient:
        def disconnect(self):
            calls.append("disconnect")

        def loop_stop(self):
            calls.append("loop_stop")

    monkeypatch.setattr(appmod, "_mqtt_client", FakeClient())
    monkeypatch.setattr(MqttBridge, "connect", lambda self, *a: FakeClient())
    appmod._restart_mqtt()
    assert calls == ["disconnect", "loop_stop"]
    monkeypatch.setattr(appmod, "_mqtt_client", None)
    monkeypatch.setattr(appmod, "mqtt_bridge", None)


def test_restart_mqtt_stops_old_client_and_is_serialised(tmp_path, monkeypatch):
    import threading
    import time

    import hearthmage.app as appmod
    from hearthmage.mqtt_bridge import MqttBridge
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    appmod.settings.set_mqtt("10.0.0.5", 1883, "", "keep", "")
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "_mqtt_client", None)
    monkeypatch.setattr(appmod, "mqtt_bridge", None)

    created = []

    class FakeClient:
        def __init__(self):
            self.stopped = False

        def loop_stop(self):
            self.stopped = True

        def disconnect(self):
            pass

    def fake_connect(self, host, port, username, password):
        time.sleep(0.01)  # widen the race window
        client = FakeClient()
        created.append(client)
        return client

    monkeypatch.setattr(MqttBridge, "connect", fake_connect)

    threads = [threading.Thread(target=appmod._restart_mqtt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(created) == 2
    live = [c for c in created if not c.stopped]
    assert len(live) == 1  # exactly one client survives; no leak
    assert appmod._mqtt_client is live[0]
    appmod._restart_mqtt()  # a later restart can still stop the survivor
    assert live[0].stopped
    appmod._mqtt_client.loop_stop()
    monkeypatch.setattr(appmod, "_mqtt_client", None)
    monkeypatch.setattr(appmod, "mqtt_bridge", None)


def test_settings_page_lazy_loads_the_cloud_section(client, tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={}))
    monkeypatch.setattr(appmod, "get_client", lambda: _room_fake())  # the page lists rooms
    assert 'hx-get="/settings/cloud"' not in client.get("/settings").text  # no hub yet
    appmod.settings.set_hub("10.0.0.5", 6653)
    assert 'hx-get="/settings/cloud"' in client.get("/settings").text


# ---- LAN-only broker and import --------------------------------------------


@pytest.mark.parametrize("host", ["8.8.8.8", "100.64.0.7", "mqtt.example.com", "2001:db8::1"])
def test_save_mqtt_off_the_lan_shows_an_accessible_error_and_saves_nothing(tmp_path, monkeypatch, host):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": host, "port": "1883", "username": "u", "password": "p",
              "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert 'id="mqtt_host_error" role="alert"' in resp.text
    assert 'aria-describedby="mqtt_host_error"' in resp.text
    assert 'aria-invalid="true"' in resp.text
    assert f'value="{host}"' in resp.text
    assert "mqtt_password_error" not in resp.text  # the password is not the problem
    assert not restarts
    assert not (tmp_path / "c.json").exists()


def test_settings_page_warns_about_a_stored_broker_off_the_lan(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"mqtt": {"host": "100.64.0.9"}}')
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert 'id="mqtt_host_error" role="alert"' in resp.text
    assert 'aria-describedby="mqtt_host_error"' in resp.text
    assert "not on your local network" in resp.text
    assert 'value="100.64.0.9"' in resp.text


def test_stored_broker_ip_literal_off_the_lan_is_not_used_at_all(tmp_path, monkeypatch):
    # A literal never resolves, so the bridge never connects to it.
    (tmp_path / "c.json").write_text('{"mqtt": {"host": "100.64.0.9"}}')
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    broker = resp.text.split('id="mqtt_host_error"', 1)[1].split("</", 1)[0]
    assert "100.64.0.9" in broker
    assert "does not connect to it" in broker
    assert "resolves" not in broker
    assert "still uses it" not in broker


def test_stored_broker_warning_says_it_is_used_only_on_a_local_address(tmp_path, monkeypatch):
    # The bridge refuses a broker that resolves off the LAN, so the page must
    # not say it is still in use; the hub's warning keeps its own wording.
    (tmp_path / "c.json").write_text('{"hub_ip": "nexho.example.com", "mqtt": {"host": "mqtt.example.com"}}')
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    broker = resp.text.split('id="mqtt_host_error"', 1)[1].split("</", 1)[0]
    assert "mqtt.example.com" in broker
    assert "only while it resolves to a local address" in broker
    assert "still uses it" not in broker
    hub = resp.text.split('id="hub_ip_error"', 1)[1].split("</", 1)[0]
    assert "still uses it" in hub


@pytest.mark.parametrize(
    "config", [{"hub_ip": "8.8.8.8"}, {"mqtt": {"host": "mqtt.example.com", "port": 1883}}]
)
def test_import_with_an_address_off_the_lan_is_rejected(tmp_path, monkeypatch, config):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # the 400 page lists rooms
    appmod.settings.set_hub("10.0.0.20", 6653)
    before = (tmp_path / "c.json").read_text()
    bundle = {"hearthmage_backup": 1, "config": config}
    resp = TestClient(app).post(
        "/settings/import",
        files={"backup": ("b.json", json.dumps(bundle).encode(), "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert 'role="alert"' in resp.text
    assert "not on your local network" in resp.text
    assert (tmp_path / "c.json").read_text() == before


def test_a_hub_port_error_keeps_the_warning_about_the_stored_hub(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"hub_ip": "nexho.example.com"}')
    appmod = _unconfigured(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    resp = TestClient(app).post(
        "/settings/hub", data={"hub_ip": "10.0.0.20", "hub_port": "70000"}, follow_redirects=False
    )
    assert resp.status_code == 400
    assert 'id="hub_port_error" role="alert"' in resp.text
    assert 'id="hub_ip_error" role="alert"' in resp.text  # standing warning still shown
    assert "nexho.example.com" in resp.text  # and it names the stored address
    assert appmod.settings.hub_ip == "nexho.example.com"


def test_a_password_reentry_error_keeps_the_warning_about_the_stored_broker(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"mqtt": {"host": "100.64.0.9", "password": "p"}}')
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.0.0.5", "port": "1883", "username": "", "password": "",
              "base_topic": "hearthmage"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert 'id="mqtt_password_error" role="alert"' in resp.text
    assert 'id="mqtt_host_error" role="alert"' in resp.text
    assert "100.64.0.9" in resp.text.split('id="mqtt_host_error"', 1)[1].split("</p>", 1)[0]


# ---- hub client lifecycle (review of heatapp-local-6vg, 2026-11-26) -------


def _hub_configured(tmp_path, monkeypatch):
    import hearthmage.app as appmod
    from hearthmage.settings import Settings

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_hub("10.0.0.20", 6653)
    monkeypatch.setattr(appmod, "settings", s)
    monkeypatch.setattr(appmod, "_start_retry_loop", lambda: None)
    monkeypatch.setattr(appmod, "mqtt_bridge", None)
    return appmod


def test_a_new_hub_client_is_not_built_while_the_old_one_is_stopping(tmp_path, monkeypatch):
    import threading

    import hearthmage.nexho_client as nc

    appmod = _hub_configured(tmp_path, monkeypatch)
    events: list[str] = []
    stopping, finish = threading.Event(), threading.Event()

    class Old:
        def stop(self):
            stopping.set()
            finish.wait(2)
            events.append("old stopped")

    class New:
        def __init__(self, *a, **k):
            events.append("new built")

        def start(self):
            pass

        def list_rooms(self):
            return []

    monkeypatch.setattr(nc, "NexhoLocalClient", New)
    monkeypatch.setattr(appmod, "_client", Old())
    monkeypatch.setattr(appmod, "_client_hub", ("10.0.0.20", 6653))
    dropper = threading.Thread(target=appmod._drop_client)
    dropper.start()
    assert stopping.wait(2)
    builder = threading.Thread(target=appmod.get_client)
    builder.start()
    builder.join(0.2)  # time enough to build, if it could
    finish.set()
    dropper.join(2)
    builder.join(2)
    assert events == ["old stopped", "new built"]


def test_mqtt_discovery_follows_the_pollers_zone_list(tmp_path, monkeypatch):
    # A first run has no readings cache: the rooms are unknown when the client
    # is built, so discovery must go out when the poller finds them.
    import hearthmage.nexho_client as nc

    appmod = _hub_configured(tmp_path, monkeypatch)
    built: dict = {}

    class New:
        def __init__(self, *a, **k):
            built.update(k)

        def start(self):
            pass

        def list_rooms(self):
            return []

    class Bridge:
        def __init__(self):
            self.published: list = []

        def publish_discovery(self, zones):
            self.published.append(zones)

        def has_zones(self):
            return any(self.published)

    bridge = Bridge()
    monkeypatch.setattr(nc, "NexhoLocalClient", New)
    monkeypatch.setattr(appmod, "_client", None)
    monkeypatch.setattr(appmod, "_client_hub", None)
    monkeypatch.setattr(appmod, "mqtt_bridge", bridge)
    appmod.get_client()
    built["on_zones"]([("1", "Lounge"), ("2", "Zone 2")])  # the poller's first zone list
    assert bridge.published[-1] == [("1", "Lounge"), ("2", "Zone 2")]


def test_a_schedule_push_cut_off_by_a_client_swap_goes_to_the_new_client(tmp_path, monkeypatch):
    # A backup import swaps clients while a push runs on the old one: that is
    # not the hub refusing the schedule, so no "failed" and no retry backoff.
    appmod = _with_store(tmp_path, monkeypatch)
    from hearthmage.schedule import Block

    appmod.schedules.set_pattern("1", [Block(20, 0, 60)], [0])

    class Stopped(FakeHearthClient):
        def stopped(self):
            return True

        def set_day_pattern(self, *a, **k):
            raise HearthError("The hub connection was restarted. Try again.")

    current = _room_fake()
    monkeypatch.setattr(appmod, "get_client", lambda: current)
    appmod.sync.set("1", "pending")
    appmod._sync_running.add("1")
    appmod._sync_until_settled(Stopped(_room_fake().list_rooms()), "1")
    assert current.applied and appmod.sync.get("1") == "synced"
    assert "1" not in appmod._sync_backoff

# ---- names, topic, price and import hardening ---------------------------


def test_save_names_makes_one_snapshot_and_ignores_other_keys(tmp_path, monkeypatch):
    from hearthmage.backups import list_backups

    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    appmod.settings.set_hub("10.0.0.20", 6653)
    before = len(list_backups(appmod.settings.config_file))
    data = {f"name_{i}": f"Room {i}" for i in range(1, 8)}
    data.update({"name_../x": "bad", "other": "x", "name_": "x", "name_1a": "x"})
    resp = TestClient(app).post("/settings/names", data=data, follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.settings.zone_names == {str(i): f"Room {i}" for i in range(1, 8)}
    assert len(list_backups(appmod.settings.config_file)) == before + 1


def test_save_names_too_long_shows_an_accessible_error_and_saves_nothing(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    appmod.settings.set_hub("10.0.0.20", 6653)
    resp = TestClient(app).post(
        "/settings/names", data={"name_1": "x" * 41, "name_2": "Hall"}, follow_redirects=False
    )
    assert resp.status_code == 400
    assert 'id="name_1_error" role="alert"' in resp.text
    assert 'aria-describedby="name_1_error"' in resp.text
    assert "longer than 40 characters" in resp.text
    assert appmod.settings.zone_names == {}


def test_save_mqtt_bad_base_topic_shows_an_accessible_error_and_saves_nothing(tmp_path, monkeypatch):
    appmod, restarts = _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(
        "/settings/mqtt",
        data={"host": "10.0.0.5", "port": "1883", "base_topic": "home/#"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert 'id="mqtt_base_topic_error" role="alert"' in resp.text
    assert 'aria-describedby="mqtt_base_topic_error"' in resp.text
    assert 'value="home/#"' in resp.text
    assert not restarts
    assert not appmod.settings.mqtt_enabled


@pytest.mark.parametrize("price", ["-1", "nan", "inf", "abc", ""])
def test_save_price_rejects_bad_values_with_a_form_error(client, tmp_path, monkeypatch, price):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_price(0.2)
    resp = client.post("/settings/price", data={"price_per_kwh": price}, follow_redirects=False)
    assert resp.status_code == 400
    assert 'id="price_per_kwh_error" role="alert"' in resp.text
    assert 'aria-describedby="price_per_kwh_error"' in resp.text
    assert appmod.settings.price_per_kwh == 0.2


def _import(bundle_bytes):
    return TestClient(app).post(
        "/settings/import",
        files={"backup": ("b.json", bundle_bytes, "application/json")},
        follow_redirects=False,
    )


def test_failed_import_renders_the_normal_settings_page(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch, env={"HEARTHMAGE_PASSWORD": "pw"})
    appmod.settings.set_hub("10.0.0.20", 6653)
    appmod.settings.set_mqtt("10.0.0.5", 1883, "hearth", "clear", "", base_topic="home/heat")
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    cookie = TestClient(app).post("/login", data={"password": "pw"}, follow_redirects=False)
    c = TestClient(app, cookies=cookie.cookies)
    resp = c.post(
        "/settings/import",
        files={"backup": ("b.json", b"{}", "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert "not a valid HearthMage backup" in resp.text
    assert "no password set" not in resp.text  # auth state is right
    assert 'value="10.0.0.5"' in resp.text  # MQTT fields are filled in
    assert 'value="home/heat"' in resp.text
    assert "Room names" in resp.text  # rooms are listed


@pytest.mark.parametrize(
    "config",
    [
        {"mqtt": {"host": "10.0.0.5", "base_topic": "a/#"}},
        {"zone_names": {"1": "x" * 41}},
        {"zone_names": {"abc": "x"}},
        {"price_per_kwh": -3},
        {"price_per_kwh": float("inf")},
        {"zone_watts": {"1": 99999}},
    ],
)
def test_import_rejects_bad_topic_names_and_price(tmp_path, monkeypatch, config):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    appmod.settings.set_hub("10.0.0.20", 6653)
    before = (tmp_path / "c.json").read_text()
    body = json.dumps({"hearthmage_backup": 1, "config": config}).encode()
    resp = _import(body)
    assert resp.status_code == 400
    assert 'role="alert"' in resp.text
    assert (tmp_path / "c.json").read_text() == before


def test_import_holds_the_old_settings_lock_while_it_restores_and_swaps(tmp_path, monkeypatch):
    import threading

    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    old = appmod.settings
    old.set_hub("10.0.0.20", 6653)
    seen: list[bool] = []

    def spy(bundle, config, schedules):
        # A thread that wants the old lock must block while the import runs.
        got: list[bool] = []
        t = threading.Thread(target=lambda: got.append(old._lock.acquire(timeout=0.2)))
        t.start()
        t.join()
        seen.append(got[0])
        if got[0]:
            old._lock.release()
        raise ValueError("stop here")

    monkeypatch.setattr(appmod, "restore_bundle", spy)
    _import(b'{"hearthmage_backup": 1}')
    assert seen == [False]


def test_import_over_one_mebibyte_is_rejected_without_reading_it_all(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    appmod.settings.set_hub("10.0.0.20", 6653)
    before = (tmp_path / "c.json").read_text()
    resp = _import(b" " * (1024 * 1024 + 1))
    assert resp.status_code == 400
    assert "That file is too large to be a HearthMage backup." in resp.text
    assert (tmp_path / "c.json").read_text() == before


def test_import_reads_at_most_the_limit_plus_one_byte(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())

    class Upload:
        total = 0

        async def read(self, size=-1):
            assert size > 0, "must read in chunks"
            self.total += size
            return b"x" * size

    upload = Upload()

    async def run():
        from starlette.requests import Request

        scope = {"type": "http", "method": "POST", "path": "/settings/import", "headers": [],
                 "query_string": b"", "server": ("testserver", 80), "scheme": "http"}
        return await appmod.import_backup(Request(scope), upload)

    import asyncio

    resp = asyncio.run(run())
    assert resp.status_code == 400
    assert upload.total == 1024 * 1024 + 1


def test_a_real_export_is_far_below_the_upload_limit(tmp_path, monkeypatch):
    appmod = _configured(tmp_path, monkeypatch)
    body = TestClient(app).get("/settings/export").content
    assert len(body) < 64 * 1024


# ---- review round -------------------------------------------------------



def test_import_with_a_huge_content_length_gets_the_settings_page_at_413(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    resp = TestClient(app).post(
        "/settings/import",
        files={"backup": ("b.json", b" " * (2 * 1024 * 1024), "application/json")},
        follow_redirects=False,
    )
    assert resp.status_code == 413
    assert "Content-Security-Policy" in resp.headers
    assert "That file is too large to be a HearthMage backup." in resp.text
    assert 'aria-describedby="import_error"' in resp.text


@pytest.mark.parametrize("path", ["/settings/price", "/settings/names", "/settings/watts"])
def test_other_posts_are_capped_at_64_kib(tmp_path, monkeypatch, path):
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).post(path, content=b"name_1=" + b"A" * (70 * 1024),
                                headers={"content-type": "application/x-www-form-urlencoded"})
    assert resp.status_code == 413
    assert "Content-Security-Policy" in resp.headers


def _drive_cap(path, chunk_size=65536, content_length=None):
    """Run _UploadCap over an app that reads the whole body, feeding endless
    chunks. Returns (sent messages, chunks read, inner app finished)."""
    import asyncio

    import hearthmage.app as appmod

    state = {"chunks": 0, "inner_done": False}

    async def inner(scope, receive, send):
        # Like FastAPI: a body error becomes its own 400 response.
        try:
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    raise RuntimeError("client disconnected")
                if not msg.get("more_body"):
                    break
        except RuntimeError:
            await send({"type": "http.response.start", "status": 400, "headers": []})
            await send({"type": "http.response.body", "body": b"parse error"})
        state["inner_done"] = True

    async def receive():
        state["chunks"] += 1
        if state["chunks"] > 10_000:
            raise AssertionError("kept feeding the app")
        return {"type": "http.request", "body": b"x" * chunk_size, "more_body": True}

    sent: list = []

    async def send(msg):
        sent.append(msg)

    headers = [] if content_length is None else [(b"content-length", content_length)]
    scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
    asyncio.run(appmod._UploadCap(inner)(scope, receive, send))
    return sent, state


def test_cap_trip_mid_body_answers_413_not_the_apps_parse_error():
    sent, state = _drive_cap("/settings/price")
    assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [413]
    assert state["chunks"] * 65536 <= 2 * 65536 + 65536


def test_cap_ignores_get_requests():
    import asyncio

    import hearthmage.app as appmod

    seen = []

    async def inner(scope, receive, send):
        seen.append(await receive())

    async def receive():
        return {"type": "http.request", "body": b"x" * (200 * 1024), "more_body": False}

    scope = {"type": "http", "method": "GET", "path": "/", "headers": []}
    asyncio.run(appmod._UploadCap(inner)(scope, receive, lambda m: None))
    assert seen


def test_names_form_for_many_zones_is_far_below_the_cap():
    body = "&".join(f"name_{i}={'x' * 40}" for i in range(1, 1000))
    assert len(body) < 64 * 1024


def test_import_with_a_surrogate_name_is_rejected_and_settings_still_renders(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    appmod.settings.set_hub("10.0.0.20", 6653)
    body = b'{"hearthmage_backup": 1, "config": {"zone_names": {"1": "\\ud800"}}}'
    resp = _import(body)
    assert resp.status_code == 400
    assert TestClient(app).get("/settings").status_code == 200


def test_import_error_names_the_field_and_the_file_input_points_at_it(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    body = json.dumps({"hearthmage_backup": 1, "config": {"zone_names": {"3": "x" * 41}}}).encode()
    resp = _import(body)
    assert resp.status_code == 400
    assert "Zone 3" in resp.text and "40 characters" in resp.text
    assert 'id="import_error"' in resp.text
    assert 'aria-describedby="import_error"' in resp.text


def test_import_writes_stripped_names_to_disk(tmp_path, monkeypatch):
    appmod = _configured(tmp_path, monkeypatch)
    body = json.dumps({"hearthmage_backup": 1, "config": {"zone_names": {"1": "  Kitchen  "}}}).encode()
    assert _import(body).status_code == 303
    assert json.loads((tmp_path / "config.json").read_text())["zone_names"] == {"1": "Kitchen"}


def test_a_name_error_for_a_zone_the_page_does_not_list_still_shows(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    appmod.settings.set_hub("10.0.0.20", 6653)
    resp = TestClient(app).post("/settings/names", data={"name_99": "x" * 41}, follow_redirects=False)
    assert resp.status_code == 400
    assert "Zone 99" in resp.text
    assert 'role="alert"' in resp.text


def test_settings_page_warns_about_a_stored_bad_base_topic(tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text('{"mqtt": {"host": "10.0.0.5", "base_topic": "a/#"}}')
    _mqtt_env(tmp_path, monkeypatch)
    resp = TestClient(app).get("/settings")
    assert resp.status_code == 200
    assert 'id="mqtt_base_topic_error" role="alert"' in resp.text
    assert "a/#" in resp.text


def test_save_price_over_the_cap_is_a_form_error(client, tmp_path, monkeypatch):
    _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/price", data={"price_per_kwh": "101"}, follow_redirects=False)
    assert resp.status_code == 400


def test_names_that_normalise_to_the_same_zone_are_a_form_error(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())
    appmod.settings.set_hub("10.0.0.20", 6653)
    resp = TestClient(app).post("/settings/names", data={"name_1": "A", "name_01": "B"},
                                follow_redirects=False)
    assert resp.status_code == 400
    assert "twice" in resp.text
    assert appmod.settings.zone_names == {}


# ---- a radiator that will not keep the program state (heatapp-local-dgp) ----


def _give_up_on_zone_1(appmod, monkeypatch):
    """Drive the retry loop until it stops correcting a stubborn zone 1."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock["now"])
    appmod.schedules.set_active("1", False)
    appmod.sync.set("1", "failed")
    stubborn = _one_room(_StubbornProgram)
    for _ in range(appmod._PROGRAM_CORRECTIONS_PER_DAY + 1):
        appmod._retry_failed_syncs(stubborn)
        clock["now"] += appmod._RETRY_MAX_WAIT + 1
    return clock, stubborn


def test_a_zone_given_up_on_is_shown_as_disagreeing_not_synced(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    _give_up_on_zone_1(appmod, monkeypatch)
    assert appmod.sync.get("1") == "disagrees"
    assert "1" not in appmod.sync.unsettled_zones()  # the retry loop leaves it alone


def test_the_drift_check_clears_disagreeing_once_the_hub_agrees(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    _give_up_on_zone_1(appmod, monkeypatch)
    hub = _room_fake()
    hub.program_active["1"] = False  # the radiator now keeps it off
    appmod._check_program_drift(hub)
    assert appmod.sync.get("1") == "synced"


def test_a_disagreeing_zone_is_tried_again_the_next_day(tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    clock, stubborn = _give_up_on_zone_1(appmod, monkeypatch)
    appmod._check_program_drift(stubborn)  # still capped today
    assert appmod.sync.get("1") == "disagrees"
    clock["now"] += 86400 + appmod._DRIFT_CHECK_EVERY
    appmod._check_program_drift(stubborn)
    assert appmod.sync.get("1") == "pending"


def test_the_schedule_page_says_which_way_the_radiator_disagrees(client, tmp_path, monkeypatch):
    appmod = _with_store(tmp_path, monkeypatch)
    appmod.schedules.set_active("1", False)
    appmod.sync.set("1", "disagrees")
    for url in ("/zones/1/schedule", "/zones/1/schedule/sync"):
        text = client.get(url).text
        assert "keeps its weekly program on" in text
        assert "Sent to the hub" not in text
    appmod.schedules.set_active("1", True)
    assert "keeps its weekly program off" in client.get("/zones/1/schedule/sync").text


# ---- outdoor location, weather fetch and room models -------------------------


def _held(appmod, zone, days_back, hours, temp=20.0, target=20.0, closed=False):
    """Log ``hours`` whole hours of one-a-minute readings from noon that day.
    ``closed`` adds one more reading at the end, so the log covers the last
    minute too."""
    from datetime import datetime, timedelta

    start = (datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
             - timedelta(days=days_back)).timestamp()
    for i in range(hours * 60 + (1 if closed else 0)):
        appmod.history.record_temp(zone, temp, target, ts=start + i * 60)


def test_save_location_stores_it_rounded_and_shows_it(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/location", data={"latitude": " 52.37 ", "longitude": "-4.89"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings#outdoor"
    assert appmod.settings.location == (52.4, -4.9)
    page = client.get("/settings").text
    assert 'id="latitude"' in page and 'value="52.4"' in page and 'value="-4.9"' in page
    assert "api.open-meteo.com" in page and "Leave both fields blank" in page
    assert "No outdoor reading yet" in page


def test_settings_page_shows_the_latest_outdoor_reading(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    appmod.history.record_outdoor({7200: 1.0, 3600 * 400000: 4.25})
    assert "Latest outdoor reading 4.2&nbsp;&deg;C" in client.get("/settings").text


def test_save_location_blank_clears_it(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    resp = client.post("/settings/location", data={"latitude": "", "longitude": " "},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.settings.location is None
    page = client.get("/settings").text
    assert 'name="latitude"' in page and "No outdoor reading yet" not in page


@pytest.mark.parametrize(
    "lat, lon, field",
    [("52.1", "", "longitude"), ("", "5.1", "latitude"), ("abc", "5.1", "latitude"),
     ("91", "5.1", "latitude"), ("52.1", "1e2", "longitude")],
)
def test_save_location_rejects_bad_input_with_a_field_error(client: TestClient, tmp_path, monkeypatch, lat, lon, field):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("10", "20")
    resp = client.post("/settings/location", data={"latitude": lat, "longitude": lon},
                       follow_redirects=False)
    assert resp.status_code == 400
    assert f'id="{field}_error" role="alert"' in resp.text
    assert f'aria-describedby="{field}_error"' in resp.text
    field_input = resp.text.split(f'id="{field}" name="{field}"')[1].split(">")[0]
    assert "autofocus" in field_input and 'aria-invalid="true"' in field_input
    assert f'value="{lat}"' in resp.text and f'value="{lon}"' in resp.text  # what was typed is kept
    assert appmod.settings.location == (10.0, 20.0)  # nothing was saved


def test_save_location_from_another_site_is_refused(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"},
                       headers={"origin": "http://evil.example"}, follow_redirects=False)
    assert resp.status_code == 403
    assert appmod.settings.location is None


def test_import_rejects_a_bad_location(tmp_path, monkeypatch):
    appmod, _ = _mqtt_env(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "get_client", lambda: FakeHearthClient())  # no real hub
    appmod.settings.set_hub("10.0.0.20", 6653)
    before = (tmp_path / "c.json").read_text()
    config = {"location": {"latitude": 52.1, "longitude": 500}}
    resp = _import(json.dumps({"hearthmage_backup": 1, "config": config}).encode())
    assert resp.status_code == 400
    assert "outdoor location is not valid" in resp.text
    assert (tmp_path / "c.json").read_text() == before
    assert appmod.settings.location is None


def test_moving_the_location_drops_the_old_places_outdoor_temperatures(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    appmod.history.record_outdoor({7200: 3.0})
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"})
    assert appmod.history.outdoor_series() == {7200: 3.0}  # same place: kept
    client.post("/settings/location", data={"latitude": "", "longitude": ""})
    assert appmod.history.outdoor_series() == {7200: 3.0}  # no place: kept for the models
    assert "1" in appmod._models
    client.post("/settings/location", data={"latitude": "40.4", "longitude": "-3.7"})
    assert appmod.history.outdoor_series() == {}
    assert appmod._models == {}  # refitted without the old place's temperatures
    calls = []
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: calls.append(a) or {18000: 9.0})
    appmod._fetch_weather(now=20000.0)
    assert calls == [(40.4, -3.7, 30)]  # a month's backfill for the new place


def test_a_fetch_for_a_place_the_history_is_not_for_starts_over(client: TestClient, tmp_path, monkeypatch):
    # The config can name a new place without the form (hand edit, file restore).
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("40.4", "-3.7")
    appmod.history.record_outdoor({3600: 3.0, 7200: 3.0}, place=(52.1, 5.1))
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    calls = []
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: calls.append(a) or {10800: 21.0})
    appmod._fetch_weather(now=11000.0)
    assert calls == [(40.4, -3.7, 30)]  # a month for the new place, not a two-day top-up
    assert appmod.history.outdoor_series() == {10800: 21.0}
    assert appmod._models == {}  # refitted without the old place's temperatures


def test_pausing_and_resuming_the_same_location_keeps_its_outdoor_temperatures(client: TestClient, tmp_path, monkeypatch):
    # Clearing keeps the history (it still describes this house); saving the
    # same place again must not then delete it: the backfill brings back
    # only a month of what is kept for good.
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {7200: 3.0})
    appmod._fetch_weather(now=20000.0)
    client.post("/settings/location", data={"latitude": "", "longitude": ""})
    client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"})
    assert appmod.history.outdoor_series() == {7200: 3.0}
    client.post("/settings/location", data={"latitude": "", "longitude": ""})
    client.post("/settings/location", data={"latitude": "40.4", "longitude": "-3.7"})
    assert appmod.history.outdoor_series() == {}  # a different place: dropped


def test_a_failed_location_save_does_not_mix_two_places(client: TestClient, tmp_path, monkeypatch):
    # A save that fails on disk must leave the old place in force, so the
    # weather thread does not store the new place's hours over the old
    # one's, and a retry that succeeds still drops the old ones.
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {7200: 3.0})
    appmod._fetch_weather(now=20000.0)
    from hearthmage import settings as settings_mod

    real_write = settings_mod.write_json_atomic

    def full_disk(path, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings_mod, "write_json_atomic", full_disk)
    resp = client.post("/settings/location", data={"latitude": "40.4", "longitude": "-3.7"})
    assert resp.status_code == 500
    assert appmod.settings.location == (52.1, 5.1)
    monkeypatch.setattr(settings_mod, "write_json_atomic", real_write)
    client.post("/settings/location", data={"latitude": "40.4", "longitude": "-3.7"})
    assert appmod.history.outdoor_series() == {}


def test_importing_another_location_drops_the_old_places_outdoor_temperatures(tmp_path, monkeypatch):
    appmod = _configured(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    appmod.history.record_outdoor({7200: 3.0})
    same = {"hearthmage_backup": 1, "config": {"location": {"latitude": 52.1, "longitude": 5.1}}}
    assert _import(json.dumps(same).encode()).status_code == 303
    assert appmod.history.outdoor_series() == {7200: 3.0}
    other = {"hearthmage_backup": 1, "config": {"location": {"latitude": 40.4, "longitude": -3.7}}}
    assert _import(json.dumps(other).encode()).status_code == 303
    assert appmod.settings.location == (40.4, -3.7)
    assert appmod.history.outdoor_series() == {}


def test_a_fetch_for_a_place_left_while_it_ran_is_not_stored(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")

    def fetch_while_moving(lat, lon, past_days):
        appmod.settings.set_location("40.4", "-3.7")  # the owner saves a new place meanwhile
        return {7200: 3.0}

    monkeypatch.setattr(appmod.weather, "fetch_outdoor", fetch_while_moving)
    appmod._fetch_weather(now=20000.0)
    assert appmod.history.outdoor_series() == {}


def _weather_loop_spy(appmod, monkeypatch):
    """Let the weather loop start, but run a recorder instead of fetching."""
    import threading

    started = threading.Event()
    monkeypatch.setattr(appmod, "_start_background", True)
    monkeypatch.setattr(appmod, "_weather_started", False)
    monkeypatch.setattr(appmod, "_weather_loop", started.set)
    return started


def test_no_weather_thread_starts_without_a_location(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    started = _weather_loop_spy(appmod, monkeypatch)
    client.post("/settings/location", data={"latitude": "", "longitude": ""})
    appmod._start_weather_loop()
    assert not started.wait(0.2)
    assert appmod._weather_started is False


def test_no_weather_thread_starts_in_fake_mode(client: TestClient, tmp_path, monkeypatch):
    from hearthmage.settings import Settings

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_FAKE": "1"}))
    started = _weather_loop_spy(appmod, monkeypatch)
    client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"})
    assert appmod.settings.location == (52.1, 5.1)
    assert not started.wait(0.2)


def test_tests_start_no_weather_thread_unless_they_ask(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_weather_started", False)
    client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"})
    assert appmod._weather_started is False  # conftest keeps _start_background off


def test_saving_a_location_starts_the_weather_thread_once(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    started = _weather_loop_spy(appmod, monkeypatch)
    client.post("/settings/location", data={"latitude": "52.1", "longitude": "5.1"})
    assert started.wait(2)
    assert appmod._weather_started is True
    calls = []
    monkeypatch.setattr(appmod.threading, "Thread", lambda *a, **k: calls.append(k))
    appmod._start_weather_loop()  # already running: the save just wakes it
    assert calls == []


def test_weather_fetch_backfills_a_month_first_then_tops_up(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    calls = []

    def fake_fetch(lat, lon, past_days):
        calls.append((lat, lon, past_days))
        return {7200: 3.5, 10800: 4.0}

    monkeypatch.setattr(appmod.weather, "fetch_outdoor", fake_fetch)
    appmod._fetch_weather(now=20000.0)
    assert calls == []  # no location: nothing is sent
    appmod.settings.set_location("52.1", "5.1")
    appmod._fetch_weather(now=20000.0)
    assert calls == [(52.1, 5.1, 30)]
    assert appmod.history.outdoor_series() == {7200: 3.5, 10800: 4.0}
    appmod._fetch_weather(now=20000.0)  # the newest hour is recent: a short top-up
    assert calls[-1] == (52.1, 5.1, 2)
    appmod._fetch_weather(now=10800.0 + 2 * 86400)  # over a day behind: backfill again
    assert calls[-1] == (52.1, 5.1, 30)


def test_weather_failures_log_one_warning_an_hour_with_the_short_message(tmp_path, monkeypatch, caplog):
    from hearthmage.weather import WeatherError

    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    clock = [1000.0]
    monkeypatch.setattr(appmod, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(appmod, "_weather_warned_at", None)

    def failing(lat, lon, past_days):
        raise WeatherError("The weather service answered HTTP 503.")

    monkeypatch.setattr(appmod.weather, "fetch_outdoor", failing)
    with caplog.at_level("DEBUG", logger="hearthmage.weather"):
        appmod._weather_cycle(0.0)
        clock[0] += 1800
        appmod._weather_cycle(0.0)  # inside the hour: not logged again
        clock[0] += 1800
        monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {7200: float("nan")})
        appmod._weather_cycle(0.0)  # a bad value never crashes the loop
    records = [r for r in caplog.records if r.name == "hearthmage.weather"]
    assert [r.levelname for r in records] == ["WARNING", "WARNING"]
    assert records[0].getMessage() == "Outdoor temperature not updated: The weather service answered HTTP 503."
    assert "ValueError" in records[1].getMessage()
    assert appmod.history.outdoor_series() == {}


def test_history_page_draws_the_outdoor_temperature(client: TestClient, tmp_path, monkeypatch):
    import time

    appmod = _with_history(tmp_path, monkeypatch)
    now = time.time()
    for i in range(6):
        appmod.history.record_temp("1", 19.0 + i * 0.2, 21.0, ts=now - 3000 + i * 300)
    hour = int(now // 3600) * 3600
    appmod.history.record_outdoor({hour - 3 * 3600: 2.0, hour - 2 * 3600: 3.0, hour - 3600: 4.0})
    for back in (3, 2):  # whole days ago, for the 30-day chart
        appmod.history.record_temp("1", 16.0, 18.0, ts=now - back * 86400)
        appmod.history.record_temp("1", 17.0, 18.0, ts=now - back * 86400 + 60)
        appmod.history.record_outdoor({hour - back * 86400: 6.0, hour - back * 86400 + 3600: 8.0})
    resp = client.get("/history")
    day = resp.text.split("Last 24 hours")[1].split("</figure>")[0]
    assert day.count('class="chart-outdoor"') == 1
    assert day.count('class="chart-room"') == 1 and day.count('class="chart-target"') == 1
    assert "outdoor temperature" in day  # in the chart's text alternative
    assert "<span>21.0&deg;</span><span>2.0&deg;</span>" in day  # the scale takes it in
    month = resp.text.split("Last 30 days")[1].split("</figure>")[0]
    assert month.count('class="chart-outdoor"') == 1  # daily means: 7.0, 7.0 and today's
    legend = resp.text.split('class="chart-legend"')[1].split("</p>")[0]
    assert "Outdoor" in legend


def test_history_page_without_outdoor_data_has_no_outdoor_line(client: TestClient, tmp_path, monkeypatch):
    import time

    appmod = _with_history(tmp_path, monkeypatch)
    now = time.time()
    for i in range(6):
        appmod.history.record_temp("1", 19.0, 21.0, ts=now - 3000 + i * 300)
    resp = client.get("/history")
    assert "chart-outdoor" not in resp.text


def test_chart_draws_outdoor_on_the_same_scale_and_breaks_at_gaps():
    import hearthmage.app as appmod

    points = [{"ts": 0, "current": 18.0, "setpoint": None}, {"ts": 3600, "current": 20.0, "setpoint": None}]
    outdoor = {0: 10.0, 3600: 12.0, 4 * 3600: 11.0, 5 * 3600: 11.5, 9 * 3600: 0.0}
    chart = appmod._chart(points, 0, 7200, 300, outdoor)
    assert (chart["lo"], chart["hi"]) == (10.0, 20.0)  # values outside the window are left out
    assert chart["outdoor"] == ["4.0,92.0 160.0,74.4"]
    wide = appmod._chart(points, 0, 6 * 3600, 300, outdoor)
    assert len(wide["outdoor"]) == 2  # the missing hours break the line
    assert appmod._chart(points, 0, 7200, 300)["outdoor"] == []


def _rough_model():
    from hearthmage.thermal import RoomModel

    # Full power holds the room 8 C above a 14 C baseline: holding 20 C needs
    # 75% duty, 19 C needs 62.5%.
    return RoomModel(warm_rate=2.0, tau_hours=4.0, confidence="rough",
                     warm_episodes=5, cool_episodes=4, baseline=14.0)


def test_energy_page_with_a_learned_model_counts_holding_the_target(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_price(0.5)
    appmod.settings.set_zone_watts({"1": "2000"})
    # Three days sat at its 20 C target, never below it: enough log for a
    # weekly figure (advice.MIN_LOG_DAYS).
    _held(appmod, "1", 5, 72, closed=True)
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    resp = client.get("/energy")
    assert resp.status_code == 200
    # 72 h at 75% duty = 54 full-power hours, 108 kWh at 2000 W, 54.00 at 0.5.
    assert "7 days 54.0&nbsp;h" in resp.text
    assert "(about 108.0&nbsp;kWh, 54.00)" in resp.text
    assert ("Time at full power to warm the room and hold its target, learned\n"
            "        from this room&rsquo;s history (a rough fit so far).") in resp.text
    assert "Daily (hours at full power)" in resp.text
    assert "not a meter reading" in resp.text
    save = resp.text.split("Ways to save</h3>")[1].split("</ul>")[0]
    # One degree less saves 12.5% duty over those 72 hours: 9 h, so 21 h over
    # a week, 42 kWh, 21.00.
    assert "Holding 20&nbsp;C one degree lower" in save
    assert "would save roughly 42.0&nbsp;kWh a\n            week (21.00)." in save
    assert "From its coldest unheated level this week" in save
    assert "roughly 335&nbsp;minutes to reach 20&nbsp;C" in save  # preheat from 14 C
    assert "<strong>Approximate.</strong>" in resp.text  # a rough fit is marked as one
    assert "roughly 45&nbsp;minutes" in save  # coast down 1 C
    advice = save[save.index("Turn it down one degree"):save.index("before you leave the room")]
    assert "about" not in advice  # a rough model says "roughly" (patterns around it may say "about")
    assert save.index("Turn it down one degree") < save.index("Start heating later") < save.index("Stop heating earlier")


def test_energy_advice_without_power_gives_a_share_of_the_heating(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    _held(appmod, "1", 5, 72, closed=True)
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    save = client.get("/energy").text.split("Ways to save</h3>")[1].split("</ul>")[0]
    assert "cut this\n            room&rsquo;s heating by roughly 17%" in save  # 0.125 / 0.75
    assert "kWh" in save and 'href="#power"' in save


def test_energy_page_before_the_first_fit_says_it_is_learning(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    _held(appmod, "1", 1, 4)
    _heated(appmod, "1", 2, 60)
    resp = client.get("/energy")
    # The figure is time below target, holds included: never "warm-up only".
    assert ("Learning this room from its history. Until then this is\n"
            "        the time the room was below its target, holding it included.") in resp.text
    assert "warm-up time only" not in resp.text.lower()
    assert "7 days 1.0&nbsp;h" in resp.text  # time below target only
    assert "Daily (hours below target)" in resp.text
    assert "Ways to save" not in resp.text  # nothing to say: no empty heading


def test_energy_page_without_a_usable_model_falls_back_to_time_below_target(client: TestClient, tmp_path, monkeypatch):
    from hearthmage.thermal import NO_MODEL

    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_zone_watts({"1": "2000"})
    _held(appmod, "1", 1, 4)
    _heated(appmod, "1", 2, 60)
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), NO_MODEL)})
    resp = client.get("/energy")
    assert ("Time the room was below its target, holding it included, until\n"
            "        the app has learned this room.") in resp.text
    assert "warm-up time only" not in resp.text.lower()
    assert "7 days 1.0&nbsp;h" in resp.text and "(about 2.0&nbsp;kWh)" in resp.text
    assert "Ways to save" not in resp.text


def test_energy_page_shows_a_warning_pattern(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    for back in (1, 2, 3):  # three days stuck 5 C under a 20 C target for 3 hours
        _held(appmod, "1", back, 3, temp=15.0, target=20.0)
    save = client.get("/energy").text.split("Ways to save</h3>")[1].split("</ul>")[0]
    assert '<li class="save-warn"><strong>Room does not reach its target.</strong>' in save
    assert "about 5.0 C below its target" in save


def test_energy_page_starts_a_background_fit_and_uses_it(client: TestClient, tmp_path, monkeypatch):
    import time

    from hearthmage.thermal import RoomModel

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    monkeypatch.setattr(appmod, "_fit_running", False)
    seen = []

    def fake_fit(points, outdoor=None):
        seen.append((list(points), outdoor))
        return _rough_model()

    monkeypatch.setattr(appmod, "fit_room", fake_fit)
    appmod.history.record_temp("1", 18.0, 20.0, ts=time.time() - 600)
    appmod.history.record_outdoor({int(time.time() // 3600) * 3600 - 3600: 5.0})
    client.get("/energy")  # answers at once; the fit runs beside it
    for _ in range(100):
        if appmod._room_model("1") is not None:
            break
        time.sleep(0.02)
    _fit_and_wait(appmod, [])  # the thread has stored the model before the test's settings go away
    assert isinstance(appmod._room_model("1"), RoomModel)
    assert len(seen) == 1 and seen[0][0][0][1:] == (18.0, 20.0) and len(seen[0][1]) == 1
    client.get("/energy")
    _fit_and_wait(appmod, [])
    assert len(seen) == 1  # fitted less than six hours ago: not again


# ---- follow-ups: fetch status, comma decimals, export, stored models -------

def test_save_location_accepts_a_decimal_comma(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    resp = client.post("/settings/location", data={"latitude": "52,37", "longitude": "-4,89"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert appmod.settings.location == (52.4, -4.9)
    page = client.get("/settings").text
    # A number field refuses a comma in some browsers: these are text fields.
    assert 'id="latitude" name="latitude" type="text"' in page
    assert 'inputmode="decimal"' in page


def test_settings_page_shows_when_the_outdoor_temperature_was_last_checked(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    assert "Last checked" not in client.get("/settings").text  # nothing fetched yet
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {7200: 4.0})
    appmod._weather_cycle(1_800_000_000.0)
    page = client.get("/settings").text
    assert "Last checked" in page and "failed" not in page


def test_settings_page_shows_a_failed_outdoor_check(client: TestClient, tmp_path, monkeypatch):
    from hearthmage.weather import WeatherError

    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    monkeypatch.setattr(appmod, "_weather_warned_at", None)

    def failing(lat, lon, past_days):
        raise WeatherError("The weather service answered HTTP 503.")

    monkeypatch.setattr(appmod.weather, "fetch_outdoor", failing)
    appmod._weather_cycle(1_800_000_000.0)
    page = client.get("/settings").text
    assert "failed:\n          The weather service answered HTTP 503. HearthMage tries again within the hour." in page
    assert "Last checked" not in page
    # The status is for one place: after a move it says nothing about the new one.
    appmod.settings.set_location("40.0", "3.0")
    assert "HTTP 503" not in client.get("/settings").text


def test_no_fetch_status_without_a_location(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod._weather_cycle(1_800_000_000.0)
    assert appmod._weather_status is None


def test_export_leaves_the_location_out(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    resp = client.get("/settings/export")
    assert resp.status_code == 200
    assert "location" not in resp.json()["config"]
    assert "52.1" not in resp.text


def test_energy_page_says_when_hours_had_missing_readings(client: TestClient, tmp_path, monkeypatch):
    import time

    appmod = _with_energy(tmp_path, monkeypatch)
    now = time.time()
    hour = (int(now) // 3600 - 4) * 3600
    # A reading every five minutes up to now, but one hour has only its first ten minutes.
    ts = hour
    while ts <= now:
        if not hour + 2 * 3600 + 600 < ts < hour + 3 * 3600:
            appmod.history.record_temp("1", 19.0, 21.0, ts=ts)
        ts += 300
    page = client.get("/energy").text
    assert "1 hour in the last 7 days\n        had missing readings, so the 7-day figure may be low." in page


def test_energy_page_has_no_gap_note_for_a_complete_log(client: TestClient, tmp_path, monkeypatch):
    import time

    appmod = _with_energy(tmp_path, monkeypatch)
    now = time.time()
    ts = (int(now) // 3600 - 4) * 3600
    while ts <= now:
        appmod.history.record_temp("1", 19.0, 21.0, ts=ts)
        ts += 300
    assert "had missing readings" not in client.get("/energy").text


def _fit_and_wait(appmod, zones):
    import time

    appmod._start_fits(zones)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with appmod._models_lock:
            if not appmod._fit_running:
                return
        time.sleep(0.01)
    raise AssertionError("the fit did not finish")


def test_fitted_models_are_stored_and_loaded_after_a_restart(tmp_path, monkeypatch):
    import json
    import os
    import stat

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    monkeypatch.setattr(appmod, "_fit_running", False)
    monkeypatch.setattr(appmod, "_fit_zone", lambda store, zone, now: _rough_model())
    _fit_and_wait(appmod, ["1"])
    path = appmod.settings.models_path
    assert path == str(tmp_path / "models.json")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    stored = json.loads(open(path).read())
    assert stored["zones"]["1"]["model"]["warm_rate"] == 2.0
    # A new process: nothing in memory, then the file is read at startup.
    monkeypatch.setattr(appmod, "_models", {})
    monkeypatch.setattr(appmod, "_models_fitted_at", {})
    appmod._load_models()
    assert appmod._room_model("1") == _rough_model()
    # It was fitted a moment ago, so it is not refitted straight away.
    monkeypatch.setattr(appmod, "_fit_zone", lambda *a: (_ for _ in ()).throw(AssertionError("refitted")))
    _fit_and_wait(appmod, ["1"])


@pytest.mark.parametrize("content", [
    "", "not json", "[]", '{"version": 2, "zones": {}}', '{"version": 1, "zones": []}',
    '{"version": 1, "zones": {"1": 5, "x": {}, "9999": {}, "2": {"fitted_at": "now", "model": {}}}}',
    '{"version": 1, "zones": {"1": {"fitted_at": NaN, "model": {}}}}',
    '{"version": 1, "zones": {"1": {"fitted_at": 1e12, "model": {"version": 1, "confidence": "good"}}}}',
    "[" * 100_000,
])
def test_a_bad_models_file_is_ignored(tmp_path, monkeypatch, content):
    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    (tmp_path / "models.json").write_text(content)
    appmod._load_models()
    assert appmod._models == {}


def test_stored_models_that_are_too_old_or_from_the_future_are_not_loaded(tmp_path, monkeypatch):
    import json
    import time

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    model = _rough_model().to_dict()
    now = time.time()
    (tmp_path / "models.json").write_text(json.dumps({"version": 1, "zones": {
        "1": {"fitted_at": now - 40 * 86400, "model": model},
        "2": {"fitted_at": now + 3600, "model": model},
        "3": {"fitted_at": now - 7 * 3600, "model": model},
    }}))
    appmod._load_models()
    assert set(appmod._models) == {"3"}
    # Older than the refit interval: shown now, and due for a refit.
    assert appmod._monotonic() - appmod._models["3"][0] >= appmod._FIT_EVERY


def test_forgetting_the_models_empties_the_file_and_drops_a_running_fit(tmp_path, monkeypatch):
    import json
    import threading

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    monkeypatch.setattr(appmod, "_fit_running", False)
    monkeypatch.setattr(appmod, "_fit_zone", lambda store, zone, now: _rough_model())
    _fit_and_wait(appmod, ["1"])
    started, release = threading.Event(), threading.Event()

    def slow_fit(store, zone, now):
        started.set()
        release.wait(10)
        return _rough_model()

    monkeypatch.setattr(appmod, "_fit_zone", slow_fit)
    appmod._start_fits(["2"])
    assert started.wait(10)
    appmod._forget_models()  # the location moved while zone 2 was being fitted
    release.set()
    _fit_and_wait(appmod, [])
    assert appmod._models == {}
    assert json.loads((tmp_path / "models.json").read_text())["zones"] == {}


def test_nothing_is_stored_or_loaded_when_background_work_is_off(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    (tmp_path / "models.json").write_text("{}")
    appmod._load_models()
    appmod._forget_models()
    assert (tmp_path / "models.json").read_text() == "{}"


def test_a_huge_number_in_the_models_file_does_not_stop_startup(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    big = "1" + "0" * 400
    (tmp_path / "models.json").write_text('{"version": 1, "zones": {"1": {"fitted_at": %s, "model": {}}}}' % big)
    appmod._load_models()
    assert appmod._models == {}


def test_a_failure_to_store_the_outdoor_temperature_reads_as_a_sentence(client: TestClient, tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    monkeypatch.setattr(appmod, "_weather_warned_at", None)
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {7200: 4.0})

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(appmod.history, "record_outdoor", boom)
    appmod._weather_cycle(1_800_000_000.0)
    page = " ".join(client.get("/settings").text.split())
    assert "failed: Could not store the temperatures (OSError). HearthMage tries again" in page


def test_startup_drops_outdoor_hours_and_models_from_another_place(tmp_path, monkeypatch):
    # config.json was edited by hand to a new place while the app was off.
    import json

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    appmod.history.record_outdoor({7200: 4.0}, place=(52.1, 5.1))
    (tmp_path / "models.json").write_text(json.dumps({"version": 1, "zones": {
        "1": {"fitted_at": __import__("time").time() - 60, "model": _rough_model().to_dict()}}}))
    appmod.settings.set_location("40.0", "3.0")
    appmod._load_models()
    assert "1" in appmod._models
    appmod._forget_another_places_data()
    assert appmod.history.outdoor_series() == {}
    assert appmod._models == {}
    assert json.loads((tmp_path / "models.json").read_text())["zones"] == {}


def test_startup_keeps_outdoor_hours_and_models_for_the_same_or_no_place(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.history.record_outdoor({7200: 4.0}, place=(52.1, 5.1))
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    appmod._forget_another_places_data()  # no location set: fetching is paused, data stays
    appmod.settings.set_location("52.1", "5.1")
    appmod._forget_another_places_data()
    assert appmod.history.outdoor_series() == {7200: 4.0}
    assert "1" in appmod._models


# ---- wire capture ----------------------------------------------------------

def test_captured_exchanges_are_stored_clipped(tmp_path, monkeypatch):
    import queue

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_wire_queue", queue.Queue(maxsize=3))
    appmod._capture_exchange("R#1#1#0#0*?T/", "OK,14,05,005")
    appmod._capture_exchange("R#1#1#0#0*?F/", None)
    appmod._capture_exchange("X" * 500, "Y" * 500)
    appmod._capture_exchange("dropped", "the queue is full")  # never blocks the wire
    assert appmod._store_captured(block=False) == 3
    rows = appmod.history.wire_series()
    assert [(r["cmd"], r["reply"]) for r in rows[:2]] == [
        ("R#1#1#0#0*?T/", "OK,14,05,005"), ("R#1#1#0#0*?F/", None)]
    assert len(rows[2]["cmd"]) == 200 and len(rows[2]["reply"]) == 200
    assert appmod._store_captured(block=False) == 0


def test_status_probes_fall_either_side_of_each_half_hour():
    import hearthmage.app as appmod

    hour = 1_800_000_000 - 1_800_000_000 % 3600
    assert appmod._next_probe(hour) == hour + 3 * 60
    assert appmod._next_probe(hour + 3 * 60) == hour + 27 * 60
    assert appmod._next_probe(hour + 30 * 60) == hour + 33 * 60
    assert appmod._next_probe(hour + 40 * 60) == hour + 57 * 60
    assert appmod._next_probe(hour + 58 * 60) == hour + 3600 + 3 * 60


def test_a_status_probe_reads_each_zone_and_survives_a_silent_one(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    asked = []

    class Client:
        def read_status_raw(self, zone):
            asked.append(zone)
            if zone == "1":
                raise HearthError("asleep")
            return "OK"

    monkeypatch.setattr(appmod, "_client", Client())
    appmod._probe_status(["1", "4"])
    assert asked == ["1", "4"]
    monkeypatch.setattr(appmod, "_client", None)
    appmod._probe_status(["1"])  # no client yet: nothing to do


def test_wire_capture_stays_off_without_the_switch(tmp_path, monkeypatch):
    from hearthmage.settings import Settings

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "_start_background", True)
    monkeypatch.setattr(appmod, "_wire_started", False)
    started = []
    monkeypatch.setattr(appmod.threading, "Thread", lambda **kw: started.append(kw["name"]) or _NoThread())
    appmod._start_wire_capture()
    assert started == [] and appmod._wire_started is False
    # Named zones but fake mode: still off.
    monkeypatch.setattr(appmod, "settings", Settings(
        str(tmp_path / "c.json"), env={"HEARTHMAGE_WIRE_CAPTURE": "1", "HEARTHMAGE_FAKE": "1"}))
    appmod._start_wire_capture()
    assert started == []
    monkeypatch.setattr(appmod, "settings", Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_WIRE_CAPTURE": "1"}))
    appmod._start_wire_capture()
    appmod._start_wire_capture()  # once only
    assert started == ["wire-writer", "wire-probe"]


class _NoThread:
    def start(self):
        pass


def test_settings_page_reports_an_outdoor_check_that_brought_nothing(client: TestClient, tmp_path, monkeypatch):
    # An answer with no temperatures in it is not a successful check.
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")
    monkeypatch.setattr(appmod, "_weather_warned_at", None)
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {})
    appmod._weather_cycle(1_800_000_000.0)
    page = " ".join(client.get("/settings").text.split())
    assert "failed: The weather service sent no temperatures. HearthMage tries again" in page
    assert "Last checked" not in page


def test_no_fetch_status_when_the_location_moved_during_the_fetch(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.settings.set_location("52.1", "5.1")

    def moving(lat, lon, past_days):
        appmod.settings.set_location("40.0", "3.0")
        return {7200: 4.0}

    monkeypatch.setattr(appmod.weather, "fetch_outdoor", moving)
    appmod._weather_cycle(1_800_000_000.0)
    assert appmod._weather_status is None
    assert appmod.history.outdoor_series() == {}


def _stopped_while(monkeypatch, appmod, name):
    """Make the history call ``name`` die, as a crash at that point would."""
    def boom(*args, **kwargs):
        raise OSError("stopped here")

    monkeypatch.setattr(appmod.history, name, boom)


def test_models_are_forgotten_before_another_places_hours_at_startup(tmp_path, monkeypatch):
    # A stop between the two steps must not leave models fitted on the old
    # place's temperatures with nothing left to say they are stale.
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.history.record_outdoor({7200: 4.0}, place=(52.1, 5.1))
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    appmod.settings.set_location("40.0", "3.0")
    _stopped_while(monkeypatch, appmod, "clear_outdoor")
    with pytest.raises(OSError):
        appmod._forget_another_places_data()
    assert appmod._models == {}


def test_models_are_forgotten_before_the_old_places_hours_on_a_move(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.history.record_outdoor({7200: 4.0}, place=(52.1, 5.1))
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    appmod.settings.set_location("40.0", "3.0")
    _stopped_while(monkeypatch, appmod, "clear_outdoor")
    with pytest.raises(OSError):
        appmod._forget_outdoor_if_moved((52.1, 5.1))
    assert appmod._models == {}


def test_models_are_forgotten_before_a_fetch_replaces_another_places_hours(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.history.record_outdoor({7200: 4.0}, place=(52.1, 5.1))
    monkeypatch.setattr(appmod, "_models", {"1": (appmod._monotonic(), _rough_model())})
    appmod.settings.set_location("40.0", "3.0")
    monkeypatch.setattr(appmod.weather, "fetch_outdoor", lambda *a: {10800: 9.0})
    _stopped_while(monkeypatch, appmod, "record_outdoor")
    with pytest.raises(OSError):
        appmod._fetch_weather(1_800_000_000.0)
    assert appmod._models == {}


# --- times in use (occupancy) ---

def _in_use_form(spans, days, **extra):
    return {"span_start": [s for s, _ in spans], "span_end": [e for _, e in spans],
            "days": [str(d) for d in days], **extra}


def test_occupancy_page_starts_empty_and_links_back(client: TestClient):
    resp = client.get("/zones/1/occupancy")
    assert resp.status_code == 200
    assert "When it is in use" in resp.text and resp.text.count("Not set") == 7
    assert 'href="/zones/1/schedule"' in resp.text and 'href="/energy"' in resp.text
    assert 'href="/zones/1/occupancy"' in client.get("/zones/1/schedule").text


def test_save_occupancy_for_several_days_then_edit_and_clear(client: TestClient):
    import hearthmage.app as appmod

    resp = client.post("/zones/1/occupancy", data=_in_use_form([("18:00", "00:00"), ("07:00", "08:30")], [0, 4]),
                       follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/zones/1/occupancy"
    assert appmod.occupancies.get_zone("1") == {0: [(420, 510), (1080, 1440)], 4: [(420, 510), (1080, 1440)]}
    page = client.get("/zones/1/occupancy").text
    assert "07:00&ndash;08:30" in page and "18:00&ndash;24:00" in page
    assert page.count("Not in use") == 5
    edit = client.get("/zones/1/occupancy?edit=4").text
    assert "Edit Friday" in edit and 'name="span_end" value="00:00"' in edit
    resp = client.post("/zones/1/occupancy/clear", data={"day": "0"}, follow_redirects=False)
    assert resp.status_code == 303
    assert list(appmod.occupancies.get_zone("1")) == [4]


@pytest.mark.parametrize("spans, days, message", [
    ([("09:00", "08:00")], [0], "Ends before it starts"),
    ([("09:00", "")], [0], "Fill in the start and the end."),
    ([("9am", "10:00")], [0], "Enter times as HH:MM."),
    ([("09:00", "11:00"), ("10:00", "12:00")], [0], "Overlaps another time."),
    ([("09:00", "10:00")], [], "Choose at least one day."),
    ([("09:00", "10:00")], [9], "Unknown day selected."),
    ([], [0], "Add at least one time."),
    ([(f"{h:02d}:00", f"{h:02d}:30") for h in range(7)], [0], "A day can hold at most 6 times."),
])
def test_bad_occupancy_form_is_refused_with_its_reason(client: TestClient, spans, days, message):
    import hearthmage.app as appmod

    resp = client.post("/zones/1/occupancy", data=_in_use_form(spans, days))
    assert resp.status_code == 400 and message in resp.text
    assert appmod.occupancies.get_zone("1") == {}


@pytest.mark.parametrize("zone", ["abc", "1234", "0", "999"])
def test_occupancy_for_something_that_is_not_a_zone_is_not_found(client: TestClient, zone):
    resp = client.post(f"/zones/{zone}/occupancy", data=_in_use_form([("09:00", "10:00")], [0]))
    assert resp.status_code == 404
    assert client.post(f"/zones/{zone}/occupancy/clear", data={"day": "0"}).status_code == 404


def test_occupancy_values_are_escaped_when_shown_again(client: TestClient):
    resp = client.post("/zones/1/occupancy", data=_in_use_form([('"><b>x', "10:00")], [0]))
    assert resp.status_code == 400 and "<b>x" not in resp.text


def test_cross_site_occupancy_post_is_refused(client: TestClient):
    resp = client.post("/zones/1/occupancy", data=_in_use_form([("09:00", "10:00")], [0]),
                       headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403


def _hourly(appmod, zone, hour_ts, heat, temp=20.0, target=20.0):
    with appmod.history._lock, appmod.history._connect() as conn:
        conn.execute(
            "INSERT INTO temp_hourly (zone, hour, n, current_avg, current_min, current_max, setpoint_avg, "
            "heat_seconds, covered_seconds) VALUES (?, ?, 6, ?, ?, ?, ?, ?, 3600)",
            (zone, hour_ts, temp, temp, temp, target, heat),
        )


def test_energy_page_flags_heating_outside_the_times_in_use(client: TestClient, tmp_path, monkeypatch):
    import time as _time
    from datetime import datetime

    appmod = _with_energy(tmp_path, monkeypatch)
    page = client.get("/energy").text
    assert 'href="/zones/1/occupancy">Say when Living Room is in use</a>' in page
    # In use only 18:00 to 22:00, every day; heated for an hour at 03:00 on four nights.
    appmod.occupancies.set_pattern("1", [(1080, 1320)], list(range(7)))
    today = datetime.fromtimestamp(_time.time()).replace(hour=3, minute=0, second=0, microsecond=0)
    for back in range(1, 5):
        _hourly(appmod, "1", int(today.timestamp()) - back * 86400, 3600.0, temp=17.0, target=18.0)
    page = " ".join(client.get("/energy").text.split())
    assert "<strong>Heated while empty.</strong> About 4 hours of heating in the last 7 days" in page
    assert "Uses the <a href=\"/zones/1/occupancy\">times Living Room is in use</a>" in page


def test_energy_page_compares_a_running_schedule_with_the_times_in_use(client: TestClient, tmp_path, monkeypatch):
    from hearthmage.schedule import Block
    from hearthmage.schedule_store import ScheduleStore

    appmod = _with_energy(tmp_path, monkeypatch)
    monkeypatch.setattr(appmod, "schedules", ScheduleStore(str(tmp_path / "sched.json")))
    appmod.occupancies.set_pattern("1", [(1080, 1320)], [0, 1, 2, 3, 4])
    appmod.schedules.set_pattern("1", [Block(20, 840, 1320)], [0, 1, 2, 3, 4])
    assert "The schedule heats an empty room" not in client.get("/energy").text  # program not running
    appmod.schedules.set_active("1", True)
    page = " ".join(client.get("/energy").text.split())
    assert "<strong>The schedule heats an empty room.</strong>" in page
    assert "Mon to Fri 14:00 to 17:00" in page


def test_a_failure_in_the_occupancy_advice_leaves_the_other_advice(client: TestClient, tmp_path, monkeypatch):
    import time as _time

    appmod = _with_energy(tmp_path, monkeypatch)
    appmod.occupancies.set_pattern("1", [(1080, 1320)], [0])

    def boom(*args, **kwargs):
        raise RuntimeError("bug in the new code")

    class P:
        severity, title, detail = "warn", "Never reaches its target", "Still here."

    monkeypatch.setattr(appmod, "_occupancy_findings", boom)
    monkeypatch.setattr(appmod, "find_patterns", lambda *a: [P()])
    page = client.get("/energy").text
    assert "Never reaches its target" in page and "Still here." in page


def test_a_struggling_room_is_not_given_the_capped_warm_up_as_a_figure(tmp_path, monkeypatch):
    appmod = _with_energy(tmp_path, monkeypatch)
    seen = {}

    def fake(week, rows, lead, watts, price, **kw):
        seen.update(lead=lead, **kw)
        return []

    class Struggles:
        kind, minutes = "preheat_struggles", None

    monkeypatch.setattr(appmod.occupancy_advice, "history_findings", fake)
    appmod._occupancy_findings("1", {0: [(0, 60)]}, [], None, [Struggles()], None, 0.0, None, 1_800_000_000.0)
    assert seen["lead"] == 240 and seen["lead_known"] is False


def test_controller_replies_at_detection_and_closure(client, tmp_path, monkeypatch):
    class Probe(FakeHearthClient):
        holidays = iter([6, 0])

        def read_holiday_raw(self, zone):
            return f"OK,RH,13,6,5,10,23,59,5,253,253,0,0,253,{next(self.holidays)},1,0"

    hub = Probe([Room("1", "Living Room", 13.0, 5.0, is_off=False, min_temp=5.0, max_temp=30.0)])
    appmod = _with_waste(tmp_path, monkeypatch, hub)
    start = appmod.time.time() - 3600
    _fast_rise(appmod, start=start)
    _join_status_captures()
    [event] = appmod.history.waste_events("1")
    key = event["id"]
    assert set(appmod.history.event_snapshots([key])[key]) == {"heating", "holiday_start"}
    appmod._check_waste("1", start + 36 * 60, 13.9, 5)
    _join_status_captures()
    rows = appmod.history.event_snapshots([key])[key]
    assert set(rows) == {"heating", "holiday_start", "ended", "holiday_end"}
    assert rows["holiday_start"]["raw"].endswith(",6,1,0")
    assert rows["holiday_end"]["raw"].endswith(",0,1,0")
    page = client.get("/history").text
    assert "RH[14] = 6" in page and "RH[14] = 0" in page
    assert "Closure · Status" in page and "Detection · Holiday" in page


def test_missed_status_does_not_drop_holiday_or_mix_events(tmp_path, monkeypatch):
    class Intermittent:
        def read_status_raw(self, zone):
            raise HearthError("asleep")

        def read_holiday_raw(self, zone):
            return "OK,RH,13,6,5,10,23,59,5,253,253,0,0,253,6,1,0"

    appmod = _with_waste(tmp_path, monkeypatch, Intermittent())
    _fast_rise(appmod)
    _join_status_captures()
    [event] = appmod.history.waste_events("1")
    key = event["id"]
    assert appmod.history.status_for_event(key) is None
    assert set(appmod.history.event_snapshots([key])[key]) == {"holiday_start"}
    assert appmod.history.event_snapshots([key + 1]) == {}
