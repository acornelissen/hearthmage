import pytest

from hearthmage.settings import Settings


def test_env_seeds_when_no_file(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_BASE_IP": "10.0.0.20"})
    assert s.hub_ip == "10.0.0.20"
    assert s.hub_port == 6653
    assert s.is_configured()


def test_not_configured_without_ip(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    assert s.hub_ip is None
    assert not s.is_configured()


def test_fake_mode_counts_as_configured(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_FAKE": "1"})
    assert s.is_configured()


def test_set_hub_persists_across_reload(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_hub("10.0.0.50", 6653)
    reloaded = Settings(path, env={})
    assert reloaded.hub_ip == "10.0.0.50"
    assert reloaded.hub_port == 6653
    assert reloaded.is_configured()


def test_saved_file_overrides_env(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_hub("10.0.0.99")
    s = Settings(path, env={"HEARTHMAGE_BASE_IP": "10.0.0.1"})
    assert s.hub_ip == "10.0.0.99"  # explicit UI value wins over env default


def test_zone_names_merge_env_and_file(tmp_path):
    path = str(tmp_path / "c.json")
    s = Settings(path, env={"HEARTHMAGE_ZONE_NAMES": "1:Lounge,2:Bedroom"})
    assert s.zone_names == {"1": "Lounge", "2": "Bedroom"}
    s.set_zone_name("2", "Master Bedroom")
    s.set_zone_name("3", "Kitchen")
    reloaded = Settings(path, env={"HEARTHMAGE_ZONE_NAMES": "1:Lounge,2:Bedroom"})
    assert reloaded.zone_names == {"1": "Lounge", "2": "Master Bedroom", "3": "Kitchen"}


def test_blank_name_clears_it(tmp_path):
    path = str(tmp_path / "c.json")
    s = Settings(path, env={})
    s.set_zone_name("1", "Lounge")
    s.set_zone_name("1", "  ")
    assert "1" not in Settings(path, env={}).zone_names


def test_price_defaults_to_zero_and_persists(tmp_path):
    path = str(tmp_path / "c.json")
    assert Settings(path, env={}).price_per_kwh == 0.0
    Settings(path, env={}).set_price(0.28)
    assert Settings(path, env={}).price_per_kwh == 0.28


def test_price_seeded_from_env(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_PRICE_PER_KWH": "0.31"})
    assert s.price_per_kwh == 0.31


def test_bad_price_falls_back_to_zero(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_PRICE_PER_KWH": "free"})
    assert s.price_per_kwh == 0.0


def test_auth_disabled_without_password(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    assert s.auth_enabled is False
    assert s.auth_password is None


def test_auth_enabled_with_password(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_PASSWORD": "swordfish"})
    assert s.auth_enabled is True
    assert s.auth_password == "swordfish"


def test_secret_key_is_generated_and_persisted(tmp_path):
    path = str(tmp_path / "c.json")
    key = Settings(path, env={}).secret_key()
    assert len(key) >= 32
    assert Settings(path, env={}).secret_key() == key  # stable across reloads


def test_mqtt_disabled_without_host(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    assert s.mqtt_enabled is False
    assert s.mqtt_config() is None


def test_mqtt_config_from_env(tmp_path):
    s = Settings(
        str(tmp_path / "c.json"),
        env={
            "HEARTHMAGE_MQTT_HOST": "10.0.0.5",
            "HEARTHMAGE_MQTT_PORT": "8883",
            "HEARTHMAGE_MQTT_USERNAME": "hearth",
            "HEARTHMAGE_MQTT_BASE_TOPIC": "home/heat",
        },
    )
    assert s.mqtt_enabled is True
    cfg = s.mqtt_config()
    assert cfg["host"] == "10.0.0.5"
    assert cfg["port"] == 8883
    assert cfg["username"] == "hearth"
    assert cfg["password"] is None
    assert cfg["base_topic"] == "home/heat"


def test_mqtt_file_overrides_env(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt(
        "10.0.0.6", 8883, "filer", "set", "sekret", base_topic="attic/heat"
    )
    s = Settings(
        path,
        env={
            "HEARTHMAGE_MQTT_HOST": "10.0.0.5",
            "HEARTHMAGE_MQTT_PORT": "1883",
            "HEARTHMAGE_MQTT_USERNAME": "enver",
            "HEARTHMAGE_MQTT_PASSWORD": "envpass",
            "HEARTHMAGE_MQTT_BASE_TOPIC": "home/heat",
        },
    )
    cfg = s.mqtt_config()
    assert cfg["host"] == "10.0.0.6"
    assert cfg["port"] == 8883
    assert cfg["username"] == "filer"
    assert cfg["password"] == "sekret"
    assert cfg["base_topic"] == "attic/heat"
    assert cfg["node_id"] == "hub"  # node_id stays env-only


def test_mqtt_enabled_from_file(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "", "keep", "")
    assert Settings(path, env={}).mqtt_enabled is True


def test_mqtt_blank_password_keeps_stored(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "keep", "", base_topic="attic")
    cfg = Settings(path, env={}).mqtt_config()
    assert cfg["password"] == "sekret"
    assert cfg["base_topic"] == "attic"


@pytest.mark.parametrize(
    "host, port, username",
    [("10.0.0.7", 1883, "u"), ("10.0.0.6", 8883, "u"), ("10.0.0.6", 1883, "other")],
)
def test_keeping_the_password_for_a_different_broker_is_refused(tmp_path, host, port, username):
    # The stored password must never be sent in a plaintext CONNECT to a broker
    # it was not entered for: a changed host, port or username needs re-entry.
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    s = Settings(path, env={})
    assert s.mqtt_password_needs_reentry(host, port, username) is True
    with pytest.raises(ValueError):
        s.set_mqtt(host, port, username, "keep", "")
    cfg = Settings(path, env={}).mqtt_config()
    assert (cfg["host"], cfg["port"], cfg["username"], cfg["password"]) == (
        "10.0.0.6", 1883, "u", "sekret"
    )


def test_same_broker_after_trimming_needs_no_reentry(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    assert Settings(path, env={}).mqtt_password_needs_reentry(" 10.0.0.6 ", "1883", " u ") is False


def test_a_different_broker_with_a_new_or_cleared_password_is_saved(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    Settings(path, env={}).set_mqtt("10.0.0.7", 1883, "u", "set", "fresh")
    assert Settings(path, env={}).mqtt_config()["password"] == "fresh"
    Settings(path, env={}).set_mqtt("10.0.0.8", 1883, "u", "clear", "")
    cfg = Settings(path, env={}).mqtt_config()
    assert (cfg["host"], cfg["password"]) == ("10.0.0.8", None)


def test_a_different_broker_with_no_stored_password_needs_no_reentry(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "", "keep", "")
    s = Settings(path, env={})
    assert s.mqtt_password_needs_reentry("10.0.0.7", 1884, "new") is False
    s.set_mqtt("10.0.0.7", 1884, "new", "keep", "")
    assert Settings(path, env={}).mqtt_config()["host"] == "10.0.0.7"


def test_stored_password_without_a_host_is_not_kept_for_a_new_host(tmp_path):
    path = tmp_path / "c.json"
    import json as _json
    path.write_text(_json.dumps({"mqtt": {"password": "sekret"}}))
    s = Settings(str(path), env={})
    with pytest.raises(ValueError):
        s.set_mqtt("10.0.0.7", 1883, "", "keep", "")


def test_mqtt_clear_action_removes_password(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "clear", "")
    s = Settings(path, env={})
    assert s.mqtt_config()["password"] is None
    assert s.mqtt_password_set is False


def test_mqtt_password_set_flag(tmp_path):
    path = str(tmp_path / "c.json")
    s = Settings(path, env={})
    assert s.mqtt_password_set is False
    s.set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    assert Settings(path, env={}).mqtt_password_set is True


def test_mqtt_password_set_from_env(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_MQTT_PASSWORD": "envpass"})
    assert s.mqtt_password_set is True


def test_clear_mqtt_disables_bridge(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "u", "set", "sekret")
    Settings(path, env={}).clear_mqtt()
    s = Settings(path, env={})
    assert s.mqtt_enabled is False
    assert s.mqtt_config() is None


_ENV_BROKER = {
    "HEARTHMAGE_MQTT_HOST": "10.0.0.5",
    "HEARTHMAGE_MQTT_USERNAME": "hearth",
    "HEARTHMAGE_MQTT_PASSWORD": "envpass",
}


def test_first_save_with_blank_password_keeps_the_env_password(tmp_path):
    # The form says "(set) leave blank to keep". With the broker configured by
    # environment variables, the first save from the UI must not drop the
    # password, or the bridge reconnects unauthenticated and is refused.
    path = str(tmp_path / "c.json")
    Settings(path, env=_ENV_BROKER).set_mqtt("10.0.0.5", 1883, "hearth", "keep", "", base_topic="home")
    cfg = Settings(path, env=_ENV_BROKER).mqtt_config()
    assert cfg["password"] == "envpass"
    assert cfg["base_topic"] == "home"


def test_first_save_for_a_different_broker_does_not_carry_the_env_password(tmp_path):
    path = str(tmp_path / "c.json")
    s = Settings(path, env=_ENV_BROKER)
    assert s.mqtt_password_needs_reentry("10.0.0.99", 1883, "hearth") is True
    with pytest.raises(ValueError):
        s.set_mqtt("10.0.0.99", 1883, "hearth", "keep", "")
    assert s.mqtt_config()["host"] == "10.0.0.5"  # nothing changed in memory
    assert Settings(path, env={}).mqtt_config() is None  # and nothing was written


def test_clearing_the_password_is_final_even_with_an_env_password(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env=_ENV_BROKER).set_mqtt("10.0.0.5", 1883, "hearth", "clear", "")
    s = Settings(path, env=_ENV_BROKER)
    assert s.mqtt_config()["password"] is None
    # ...and a later blank-password save keeps it cleared rather than re-reading env.
    s.set_mqtt("10.0.0.5", 1883, "hearth", "keep", "")
    assert Settings(path, env=_ENV_BROKER).mqtt_config()["password"] is None


def test_disable_stays_disabled_when_env_configures_a_broker(tmp_path):
    # Disable used to drop the stored object, which handed control straight
    # back to the environment: the bridge reconnected while the UI said stopped.
    path = str(tmp_path / "c.json")
    Settings(path, env=_ENV_BROKER).clear_mqtt()
    s = Settings(path, env=_ENV_BROKER)
    assert s.mqtt_enabled is False
    assert s.mqtt_config() is None
    assert s.mqtt_password_set is False
    # Saving the form again turns it back on.
    s.set_mqtt("10.0.0.6", 1883, "", "keep", "")
    assert Settings(path, env=_ENV_BROKER).mqtt_config()["host"] == "10.0.0.6"


def test_mqtt_bad_port_falls_back(tmp_path):
    s = Settings(
        str(tmp_path / "c.json"),
        env={"HEARTHMAGE_MQTT_HOST": "10.0.0.5", "HEARTHMAGE_MQTT_PORT": "nope"},
    )
    assert s.mqtt_config()["port"] == 1883


def test_bad_port_env_falls_back(tmp_path):
    s = Settings(
        str(tmp_path / "c.json"),
        env={"HEARTHMAGE_BASE_IP": "10.0.0.20", "HEARTHMAGE_HUB_PORT": "nope"},
    )
    assert s.hub_port == 6653


def test_stored_mqtt_object_is_authoritative(tmp_path):
    """Once an mqtt object exists in the file, env vars are ignored entirely:
    a UI 'clear password' must stick even with HEARTHMAGE_MQTT_* exported."""
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.6", 1883, "", "clear", "")
    s = Settings(
        path,
        env={
            "HEARTHMAGE_MQTT_PASSWORD": "envpass",
            "HEARTHMAGE_MQTT_USERNAME": "enver",
            "HEARTHMAGE_MQTT_PORT": "9999",
            "HEARTHMAGE_MQTT_BASE_TOPIC": "env/topic",
        },
    )
    cfg = s.mqtt_config()
    assert cfg["password"] is None
    assert cfg["username"] is None
    assert cfg["port"] == 1883
    assert cfg["base_topic"] == "hearthmage"
    assert s.mqtt_password_set is False


def test_stored_mqtt_without_host_disables_despite_env_host(tmp_path):
    path = str(tmp_path / "c.json")
    import json as _json
    (tmp_path / "c.json").write_text(_json.dumps({"mqtt": {"port": 1884}}))
    s = Settings(path, env={"HEARTHMAGE_MQTT_HOST": "10.0.0.5"})
    assert s.mqtt_enabled is False
    assert s.mqtt_config() is None


# ---- concurrency: one lock over every read and write of the stored data ------


class _RecordingLock:
    """Wraps the real lock and logs each check/write with the lock depth, plus
    every full release, so a test can see whether a step ran under the lock."""

    def __init__(self, inner):
        self.inner, self.depth, self.log = inner, 0, []

    def __enter__(self):
        self.inner.acquire()
        self.depth += 1
        return self

    def __exit__(self, *exc):
        self.depth -= 1
        if self.depth == 0:
            self.log.append("released")
        self.inner.release()


def _record(s, monkeypatch):
    import hearthmage.settings as settings_mod

    lock = s._lock = _RecordingLock(s._lock)
    check = s.mqtt_password_needs_reentry

    def recorded_check(*args):
        lock.log.append(("check", lock.depth))
        return check(*args)

    s.mqtt_password_needs_reentry = recorded_check
    write = settings_mod.write_json_atomic

    def recorded_write(*args):
        lock.log.append(("write", lock.depth))
        return write(*args)

    monkeypatch.setattr(settings_mod, "write_json_atomic", recorded_write)
    return lock


def test_set_mqtt_checks_and_writes_under_one_hold_of_the_lock(tmp_path, monkeypatch):
    # Two saves interleaving between the re-entry check and the field writes
    # used to leave an attacker's host with the owner's new password.
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.5", 1883, "", "keep", "")
    s = Settings(path, env={})
    lock = _record(s, monkeypatch)
    s.set_mqtt("10.0.0.5", 1883, "", "keep", "", base_topic="t")
    assert lock.log == [("check", 1), ("write", 1), "released"]


def test_set_mqtt_with_a_new_password_writes_under_the_lock(tmp_path, monkeypatch):
    s = Settings(str(tmp_path / "c.json"), env={})
    lock = _record(s, monkeypatch)
    s.set_mqtt("10.0.0.9", 1883, "", "set", "S")
    assert lock.log == [("write", 1), "released"]


def test_set_mqtt_replaces_the_mqtt_object_in_one_step(tmp_path):
    # A reader holding the old object must never see the new host with the
    # old password: the stored dict is replaced, not edited field by field.
    path = str(tmp_path / "c.json")
    s = Settings(path, env={})
    s.set_mqtt("10.0.0.5", 1883, "u", "set", "old")
    before = s._data["mqtt"]
    s.set_mqtt("10.0.0.9", 1883, "u", "set", "new")
    assert before == {"host": "10.0.0.5", "port": 1883, "username": "u",
                      "base_topic": "hearthmage", "password": "old"}
    assert s._data["mqtt"]["host"] == "10.0.0.9"


def test_readers_and_other_writers_take_the_lock(tmp_path, monkeypatch):
    s = Settings(str(tmp_path / "c.json"), env={})
    lock = _record(s, monkeypatch)
    calls = [
        lambda: s.mqtt_config(), lambda: s.mqtt_password_set, lambda: s.hub_ip,
        lambda: s.hub_port, lambda: s.zone_names, lambda: s.price_per_kwh,
        lambda: s.secret_key(), lambda: s.set_hub("10.0.0.20"), lambda: s.set_price(0.3),
        lambda: s.set_zone_name("1", "Hall"), lambda: s.clear_mqtt(),
    ]
    for call in calls:
        lock.log.clear()
        call()
        assert "released" in lock.log, call
        assert all(depth >= 1 for _, depth in (e for e in lock.log if e != "released"))


# ---- ports that json accepts but int() cannot take -----------------------------


def test_non_finite_or_out_of_range_ports_fall_back_when_read(tmp_path):
    path = tmp_path / "c.json"
    for bad in ("Infinity", "-Infinity", "NaN", "70000", "0", '"x"'):
        path.write_text(
            '{"hub_ip": "10.0.0.20", "hub_port": %s, "mqtt": {"host": "10.0.0.5", '
            '"port": %s, "password": "p"}}' % (bad, bad)
        )
        s = Settings(str(path), env={})
        assert s.hub_port == 6653, bad
        assert s.mqtt_config()["port"] == 1883, bad
        assert s.mqtt_password_needs_reentry("10.0.0.5", 1883, "") is False, bad


def test_set_mqtt_with_a_non_finite_port_stores_the_default(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt("10.0.0.5", float("inf"), "", "keep", "")
    assert Settings(path, env={}).mqtt_config()["port"] == 1883


# ---- LAN-only addresses: the hub and the broker must stay on the home network --


@pytest.mark.parametrize("ip", ["8.8.8.8", "100.64.0.7", "hub.local", "::1", "127.0.0.1", ""])
def test_set_hub_refuses_an_address_off_the_lan_and_writes_nothing(tmp_path, ip):
    from hearthmage.lan import AddressRejected

    path = tmp_path / "c.json"
    with pytest.raises(AddressRejected) as caught:
        Settings(str(path), env={}).set_hub(ip, 6653)
    assert caught.value.field == "hub_ip"
    assert not path.exists()


@pytest.mark.parametrize("port", [0, 70000, "x", "", float("inf")])
def test_set_hub_refuses_an_unusable_port_and_writes_nothing(tmp_path, port):
    from hearthmage.lan import AddressRejected

    path = tmp_path / "c.json"
    Settings(str(path), env={}).set_hub("10.0.0.20", 6653)
    before = path.read_text()
    with pytest.raises(AddressRejected) as caught:
        Settings(str(path), env={}).set_hub("10.0.0.21", port)
    assert caught.value.field == "hub_port"
    assert path.read_text() == before


def test_set_hub_takes_the_port_as_form_text(tmp_path):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_hub(" 192.168.1.20 ", "6654")
    s = Settings(path, env={})
    assert (s.hub_ip, s.hub_port) == ("192.168.1.20", 6654)
    import json as _json
    assert _json.loads((tmp_path / "c.json").read_text())["hub_port"] == 6654


@pytest.mark.parametrize("host", ["8.8.8.8", "100.64.0.7", "mqtt.example.com", "2001:db8::1", "134744072"])
def test_set_mqtt_refuses_a_broker_off_the_lan_and_writes_nothing(tmp_path, host):
    from hearthmage.lan import AddressRejected

    path = tmp_path / "c.json"
    Settings(str(path), env={}).set_mqtt("10.0.0.5", 1883, "u", "set", "sekret")
    before = path.read_text()
    for action in ("set", "keep", "clear"):
        with pytest.raises(AddressRejected) as caught:
            Settings(str(path), env={}).set_mqtt(host, 1883, "u", action, "new")
        assert caught.value.field == "host"
    assert path.read_text() == before


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "mosquitto", "mqtt.lan", "192.168.1.9"])
def test_set_mqtt_accepts_a_lan_or_same_box_broker(tmp_path, host):
    path = str(tmp_path / "c.json")
    Settings(path, env={}).set_mqtt(host, 1883, "", "keep", "")
    assert Settings(path, env={}).mqtt_config()["host"] == host


def _settings_warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "hearthmage.settings" and r.levelname == "WARNING"]


def test_an_env_hub_address_off_the_lan_is_ignored_with_a_warning(tmp_path, caplog):
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_BASE_IP": "8.8.8.8"})
    assert s.hub_ip is None
    assert not s.is_configured()
    assert any("HEARTHMAGE_BASE_IP" in m and "8.8.8.8" in m for m in _settings_warnings(caplog))


def test_an_env_broker_off_the_lan_is_ignored_with_a_warning(tmp_path, caplog):
    env = {"HEARTHMAGE_MQTT_HOST": "mqtt.example.com", "HEARTHMAGE_MQTT_PASSWORD": "envpass"}
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(tmp_path / "c.json"), env=env)
    assert s.mqtt_config() is None
    assert s.mqtt_enabled is False
    assert any("HEARTHMAGE_MQTT_HOST" in m for m in _settings_warnings(caplog))


def test_good_env_and_stored_addresses_log_nothing(tmp_path, caplog):
    path = tmp_path / "c.json"
    path.write_text('{"hub_ip": "10.0.0.20", "mqtt": {"host": "mqtt.local"}}')
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        Settings(str(path), env={"HEARTHMAGE_BASE_IP": "10.0.0.21", "HEARTHMAGE_MQTT_HOST": "broker"})
    assert _settings_warnings(caplog) == []


def test_a_stored_address_off_the_lan_is_kept_but_warned_about(tmp_path, caplog):
    # A config saved before the LAN check keeps working (the owner may have a
    # name that resolves to the LAN); the settings page and the log say so.
    path = tmp_path / "c.json"
    path.write_text('{"hub_ip": "nexho.example.com", "mqtt": {"host": "100.64.0.9"}}')
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(path), env={})
    assert s.hub_ip == "nexho.example.com"
    assert s.mqtt_config()["host"] == "100.64.0.9"
    assert s.hub_ip_on_lan is False
    assert s.mqtt_host_on_lan is False
    warnings = _settings_warnings(caplog)
    assert any("nexho.example.com" in m for m in warnings)
    assert any("100.64.0.9" in m for m in warnings)


def test_a_stored_broker_off_the_lan_is_logged_as_used_only_on_a_local_address(tmp_path, caplog):
    # The bridge connects only while the broker resolves to a LAN address, so
    # the log must not claim the broker is simply still in use.
    path = tmp_path / "c.json"
    path.write_text('{"mqtt": {"host": "mqtt.example.com"}}')
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        Settings(str(path), env={})
    [message] = [m for m in _settings_warnings(caplog) if "mqtt.example.com" in m]
    assert "only while it resolves to a local address" in message
    assert "still using" not in message


def test_a_stored_broker_ip_literal_off_the_lan_is_logged_as_not_used(tmp_path, caplog):
    path = tmp_path / "c.json"
    path.write_text('{"mqtt": {"host": "8.8.8.8"}}')
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        Settings(str(path), env={})
    [message] = [m for m in _settings_warnings(caplog) if "8.8.8.8" in m]
    assert "not connecting to it" in message
    assert "resolves" not in message and "still using" not in message


def test_lan_flags_are_true_when_nothing_or_a_lan_address_is_set(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    assert (s.hub_ip_on_lan, s.mqtt_host_on_lan) == (True, True)
    s.set_hub("10.0.0.20", 6653)
    s.set_mqtt("mqtt.local", 1883, "", "keep", "")
    assert (s.hub_ip_on_lan, s.mqtt_host_on_lan) == (True, True)


def test_sessions_are_stored_next_to_the_config(tmp_path):
    s = Settings(str(tmp_path / "conf" / "config.json"), env={})
    assert s.sessions_path == str(tmp_path / "conf" / "sessions.json")


# ---- bulk zone names, topic and name rules ------------------------------


def test_set_zone_names_applies_all_with_one_snapshot(tmp_path):
    from hearthmage.backups import list_backups

    path = str(tmp_path / "c.json")
    s = Settings(path, env={})
    s.set_zone_names({str(i): f"Room {i}" for i in range(1, 13)})
    assert s.zone_names["12"] == "Room 12"
    assert len(list_backups(path)) == 1


def test_set_zone_names_blank_clears_and_strips(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_zone_names({"1": "  Kitchen  ", "2": "Hall"})
    s.set_zone_names({"1": "", "2": " Hall "})
    assert s.zone_names == {"2": "Hall"}


@pytest.mark.parametrize("bad", ["x" * 41, "Bed\x00room", "Bed\nroom", "a\x7fb"])
def test_set_zone_names_rejects_a_bad_name_and_saves_nothing(tmp_path, bad):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_zone_names({"1": "Kitchen"})
    with pytest.raises(InvalidSetting) as err:
        s.set_zone_names({"1": "Changed", "2": bad})
    assert err.value.field == "name_2"
    assert s.zone_names == {"1": "Kitchen"}


def test_set_zone_names_accepts_exactly_40_characters(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_zone_names({"1": "x" * 40})
    assert s.zone_names["1"] == "x" * 40


def test_set_zone_names_rejects_a_non_numeric_zone_key(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting):
        s.set_zone_names({"../x": "Kitchen"})


@pytest.mark.parametrize(
    "topic", ["", "a", "hearth_mage/home-1", "A/b/C", "x" * 64]
)
def test_set_mqtt_accepts_a_valid_base_topic(tmp_path, topic):
    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_mqtt("10.0.0.5", 1883, "", "clear", "", base_topic=topic)
    assert s.mqtt_config()["base_topic"] == (topic or "hearthmage")


@pytest.mark.parametrize(
    "topic",
    ["#", "a/#", "+/a", "a+b", "/a", "a/", "a//b", "a b", "a.b", "é", "x" * 65, "a\nb"],
)
def test_set_mqtt_rejects_a_bad_base_topic_and_saves_nothing(tmp_path, topic):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting) as err:
        s.set_mqtt("10.0.0.5", 1883, "", "clear", "", base_topic=topic)
    assert err.value.field == "base_topic"
    assert not s.mqtt_enabled


def test_a_bad_env_base_topic_falls_back_with_a_warning(tmp_path, caplog):
    env = {"HEARTHMAGE_MQTT_HOST": "10.0.0.5", "HEARTHMAGE_MQTT_BASE_TOPIC": "a/#"}
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(tmp_path / "c.json"), env=env)
    assert s.mqtt_config()["base_topic"] == "hearthmage"
    assert "HEARTHMAGE_MQTT_BASE_TOPIC" in caplog.text


def test_a_bad_env_node_id_falls_back_with_a_warning(tmp_path, caplog):
    env = {"HEARTHMAGE_MQTT_HOST": "10.0.0.5", "HEARTHMAGE_MQTT_NODE_ID": "x" * 33}
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(tmp_path / "c.json"), env=env)
    assert s.mqtt_config()["node_id"] == "hub"
    assert "HEARTHMAGE_MQTT_NODE_ID" in caplog.text


def test_valid_env_topic_and_node_id_are_used(tmp_path):
    env = {"HEARTHMAGE_MQTT_HOST": "10.0.0.5", "HEARTHMAGE_MQTT_BASE_TOPIC": "home/heat",
           "HEARTHMAGE_MQTT_NODE_ID": "hub_2"}
    config = Settings(str(tmp_path / "c.json"), env=env).mqtt_config()
    assert (config["base_topic"], config["node_id"]) == ("home/heat", "hub_2")


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf"), "abc"])
def test_set_price_rejects_negative_and_non_finite(tmp_path, bad):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting):
        s.set_price(bad)
    assert s.price_per_kwh == 0.0


# ---- review round: unicode, env names, reload, topic fallback, keys -------


@pytest.mark.parametrize(
    "bad", ["\ud800", "", "͸", "a b", "a b", "‮evil", "a⁦b", "a⁩b"]
)
def test_zone_names_reject_surrogates_private_use_unassigned_and_bidi(tmp_path, bad):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting):
        s.set_zone_names({"1": bad})


def test_zone_names_keep_emoji_joiners_and_accents(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={})
    name = "👨‍👩 Café"
    s.set_zone_names({"1": name})
    assert s.zone_names["1"] == name


def test_zone_keys_are_normalised_and_capped_at_three_digits(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_zone_names({"007": "Bond"})
    assert s.zone_names == {"7": "Bond"}
    with pytest.raises(InvalidSetting):
        s.set_zone_names({"1234": "Too many"})


def test_the_error_names_the_zone(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting, match="Zone 3.*40"):
        s.set_zone_names({"3": "x" * 41})


def test_env_zone_names_are_validated_at_load(tmp_path, caplog):
    env = {"HEARTHMAGE_ZONE_NAMES": "1:" + "L" * 60 + ",abc:Weird,2:Hall,005:Five"}
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(tmp_path / "c.json"), env=env)
    assert s.zone_names == {"2": "Hall", "5": "Five"}
    assert "HEARTHMAGE_ZONE_NAMES" in caplog.text


def test_reload_rereads_the_file_in_place(tmp_path):
    import json as _json

    path = tmp_path / "c.json"
    s = Settings(str(path), env={})
    s.set_hub("10.0.0.20")
    path.write_text(_json.dumps({"hub_ip": "10.0.0.99"}))
    s.reload()
    assert s.hub_ip == "10.0.0.99"
    s.set_price(0.1)  # a save after the reload keeps the reloaded data
    assert _json.loads(path.read_text())["hub_ip"] == "10.0.0.99"


def test_a_stored_bad_base_topic_falls_back_with_a_warning(tmp_path, caplog):
    path = tmp_path / "c.json"
    path.write_text('{"mqtt": {"host": "10.0.0.5", "base_topic": "a/#"}}')
    with caplog.at_level("WARNING", logger="hearthmage.settings"):
        s = Settings(str(path), env={})
    assert s.mqtt_config()["base_topic"] == "hearthmage"
    assert s.mqtt_base_topic_rejected == "a/#"
    assert "base topic" in caplog.text


def test_price_is_capped_and_negative_zero_is_zero(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_price(100)
    with pytest.raises(InvalidSetting):
        s.set_price(100.01)
    s.set_price("-0")
    assert str(s.price_per_kwh) == "0.0"


def test_zone_zero_is_refused_like_the_message_says(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting):
        s.set_zone_names({"0": "Nothing"})
    s.set_zone_names({"999": "Last"})
    assert s.zone_names == {"999": "Last"}


def test_duplicate_zones_after_normalising_are_refused(tmp_path):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting, match="twice"):
        s.set_zone_names({"1": "A", "01": "B"})


@pytest.mark.parametrize("mark", [chr(0x200E), chr(0x200F), chr(0x061C)])
def test_zone_names_reject_directional_marks(tmp_path, mark):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    with pytest.raises(InvalidSetting):
        s.set_zone_names({"1": f"a{mark}b"})


# ---- radiator power -------------------------------------------------------


def test_zone_watts_persist_and_blank_clears(tmp_path):
    path = str(tmp_path / "c.json")
    s = Settings(path, env={})
    assert s.zone_watts == {}
    s.set_zone_watts({"1": "1500", "02": " 800 ", "3": ""})
    assert Settings(path, env={}).zone_watts == {"1": 1500, "2": 800}
    s.set_zone_watts({"1": ""})
    assert Settings(path, env={}).zone_watts == {"2": 800}


@pytest.mark.parametrize(
    "bad",
    [{"1": "0"}, {"1": "20001"}, {"1": "-5"}, {"1": "1.5"}, {"1": "1e3"}, {"1": "abc"},
     {"1": "١٥٠٠"}, {"1": True}, {"1": 1500.0}, {"1": None}, {"abc": "1500"},
     {"0": "1500"}, {"1": "100", "01": "200"}],
)
def test_set_zone_watts_rejects_bad_values_and_saves_nothing(tmp_path, bad):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_zone_watts({"2": "800"})
    with pytest.raises(InvalidSetting):
        s.set_zone_watts({"3": "900", **bad})
    assert s.zone_watts == {"2": 800}


def test_zone_watts_leaves_out_a_bad_stored_value(tmp_path):
    import json

    path = tmp_path / "c.json"
    path.write_text(json.dumps({"zone_watts": {"1": 1500, "2": "lots", "x": 5, "3": 99999, "4": True}}))
    assert Settings(str(path), env={}).zone_watts == {"1": 1500}
    path.write_text(json.dumps({"zone_watts": [1500]}))
    s = Settings(str(path), env={})
    assert s.zone_watts == {}
    s.set_zone_watts({"1": "700"})  # a stored non-object is replaced, not crashed on
    assert s.zone_watts == {"1": 700}


# ---- outdoor location -------------------------------------------------------


def test_location_is_off_by_default_and_not_seeded_from_the_environment(tmp_path):
    s = Settings(str(tmp_path / "c.json"), env={"HEARTHMAGE_LATITUDE": "52.1", "HEARTHMAGE_LOCATION": "52.1,5.1"})
    assert s.location is None


def test_location_is_stored_rounded_and_blank_clears_it(tmp_path):
    import json

    path = tmp_path / "c.json"
    s = Settings(str(path), env={})
    s.set_location(" 52.3712 ", "-4.8961")
    assert json.loads(path.read_text())["location"] == {"latitude": 52.4, "longitude": -4.9}
    assert Settings(str(path), env={}).location == (52.4, -4.9)
    s.set_location("", "  ")
    assert "location" not in json.loads(path.read_text())
    assert Settings(str(path), env={}).location is None


@pytest.mark.parametrize("lat, lon", [("40.0", "-3.7"), ("", "")])
def test_a_failed_location_write_leaves_the_location_unchanged(tmp_path, monkeypatch, lat, lon):
    # The weather thread trusts settings.location: a change that never
    # reached the disk must not be used as if it had.
    from hearthmage import settings as settings_mod

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_location("52.1", "5.1")

    def full_disk(path, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings_mod, "write_json_atomic", full_disk)
    with pytest.raises(OSError):
        s.set_location(lat, lon)
    assert s.location == (52.1, 5.1)


@pytest.mark.parametrize(
    "lat, lon, field",
    [("52.1", "", "longitude"), ("", "5.1", "latitude"), ("91", "5.1", "latitude"),
     ("52.1", "181", "longitude"), ("nan", "5.1", "latitude"),
     ("52,1,0", "5.1", "latitude"), ("1e1", "5.1", "latitude"), ("52.1", "inf", "longitude"), ("١٥", "5.1", "latitude")],
)
def test_set_location_rejects_bad_or_half_input_and_saves_nothing(tmp_path, lat, lon, field):
    from hearthmage.settings import InvalidSetting

    s = Settings(str(tmp_path / "c.json"), env={})
    s.set_location("10", "20")
    with pytest.raises(InvalidSetting) as caught:
        s.set_location(lat, lon)
    assert caught.value.field == field
    assert s.location == (10.0, 20.0)


@pytest.mark.parametrize(
    "stored",
    [{"latitude": 99, "longitude": 5}, {"latitude": True, "longitude": 5}, {"latitude": 52.1},
     {"latitude": 52.1, "longitude": 5.1, "extra": 1}, [52.1, 5.1], "52.1,5.1",
     {"latitude": "nan", "longitude": 5}],
)
def test_location_leaves_out_a_bad_stored_value(tmp_path, stored):
    import json

    path = tmp_path / "c.json"
    path.write_text(json.dumps({"location": stored}))
    assert Settings(str(path), env={}).location is None


def test_location_rounds_a_hand_edited_value(tmp_path):
    import json

    path = tmp_path / "c.json"
    path.write_text(json.dumps({"location": {"latitude": 52.3712, "longitude": 4.8961}}))
    assert Settings(str(path), env={}).location == (52.4, 4.9)


@pytest.mark.parametrize("raw, want", [
    (None, []), ("", []), ("1", ["1"]), (" 1, 4 ,1", ["1", "4"]), ("01", ["1"]),
    ("0,256,-1,x,1.5,٣,2", ["2"]), ("1,2,3,4,5,6,7,8,9,10", ["1", "2", "3", "4", "5", "6", "7", "8"]),
])
def test_wire_capture_zones_come_from_the_environment(tmp_path, raw, want):
    env = {} if raw is None else {"HEARTHMAGE_WIRE_CAPTURE": raw}
    assert Settings(str(tmp_path / "c.json"), env=env).wire_capture_zones == want


@pytest.mark.parametrize("raw, want", [(None, []), ("1", ["1"]), ("1, 3", ["1", "3"]), ("x,0,999", [])])
def test_off_zero_zones_come_from_the_environment(tmp_path, raw, want):
    env = {} if raw is None else {"HEARTHMAGE_OFF_ZERO": raw}
    assert Settings(str(tmp_path / "c.json"), env=env).off_zero_zones == want
