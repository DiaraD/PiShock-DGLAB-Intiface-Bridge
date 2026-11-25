import asyncio
import json
from pathlib import Path

import pytest
import websockets
from pishock_bridge.models import Settings, Shocker, load_settings, save_settings
from pishock_bridge.pishock import Broker
from pishock_bridge.controller import Controller
from pishock_bridge.intiface import decode_lovense_command, virtual_address, VirtualDeviceManager


class FakeBroker:
    def __init__(self):
        self.connected = True
        self.sent = []

    async def publish(self, dev, mode, intensity, duration):
        self.sent.append((dev.uid, mode, intensity, duration))

    async def send_stop(self, dev):
        self.sent.append((dev.uid, "stop", 0, 0))
        return self.connected


def fixture():
    s = Settings()
    s.devices = [Shocker(12, 34, "Test")]
    s.set_enabled("12:34", "vibration", True)
    s.set_enabled("12:34", "beep", True)
    broker = FakeBroker()
    events = []
    c = Controller(s, broker, lambda a, b: events.append((a, b)))
    return s, broker, c, s.devices[0]


def test_safe_defaults():
    s = Settings()
    assert not s.is_enabled("1:2", "shock")
    assert not s.is_enabled("1:2", "vibration")
    assert not s.is_enabled("1:2", "beep")
    assert s.max_shock_percent <= 20
    assert s.shock_ms == 4000
    with pytest.raises(ValueError):
        s.intiface_url = "ws://192.168.0.4:54817"
        s.validate()


def test_save_load_no_secret(tmp_path: Path):
    s = Settings(username="a", devices=[Shocker(5, 10, "test")])
    s.set_enabled("5:10", "shock", True)
    s.set_enabled("5:10", "beep", True)
    path = tmp_path / "config.json"
    save_settings(s, path)
    assert "api_key" not in path.read_text()
    restored = load_settings(path)
    assert restored.devices[0].uid == "5:10"
    assert restored.is_enabled("5:10", "shock")  # explicit preference persists
    assert restored.is_enabled("5:10", "beep")


def test_broker_payload_matches_official_v2():
    p = Broker.make_command(99, Shocker(123, 456, "Test"), "shock", 17, 250)
    assert p["Operation"] == "PUBLISH"
    item = p["PublishCommands"][0]
    assert item["Target"] == "c123-ops"
    assert item["Body"]["id"] == 456
    assert item["Body"]["m"] == "s"
    assert item["Body"]["d"] == 250
    assert item["Body"]["i"] == 17
    assert item["Body"]["l"]["u"] == 99
    assert item["Body"]["l"]["ty"] == "api"
    assert item["Body"]["r"] is True


def test_lovense_binary_and_identity():
    d = Shocker(12, 34, "Test")
    address = virtual_address(d, "beep")
    assert len(address) == 12
    assert address != virtual_address(d, "shock")
    resp, levels = decode_lovense_command(b"DeviceType;Battery;Vibrate:7;", address)
    assert isinstance(resp, bytes)
    assert f"Z:11:{address};".encode() in resp
    assert b"100;" in resp
    assert levels == [7]
    assert decode_lovense_command("Vibrate:99;", address)[1] == []
    assert decode_lovense_command("Vibrate:7;", address)[1] == [7]


@pytest.mark.asyncio
async def test_shock_requires_exposure_and_caps_without_second_arm():
    s, broker, c, dev = fixture()
    await c.command(dev, "shock", 20)
    assert not broker.sent
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "shock", 20)
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]
    await c.command(dev, "shock", 0)
    await c.command(dev, "shock", 20)
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_switching_modes_never_transmits_stop():
    s, broker, c, dev = fixture()
    await c.command(dev, "vibration", 10)
    await asyncio.sleep(0.24)
    await c.command(dev, "beep", 20)
    c._state(dev).last_output_at = -1e12
    await c.command(dev, "beep", 20)
    assert [x[1] for x in broker.sent] == ["vibration", "beep"]
    assert not any(x[1] == "stop" for x in broker.sent)
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_intiface_three_independent_connections_emulated():
    s, b, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    accepted = []
    got_all = asyncio.Event()

    async def fake_intiface(ws):
        hello = json.loads(await ws.recv())
        accepted.append(hello)
        if len(accepted) == 3:
            got_all.set()
        await ws.send(b"DeviceType;")
        response = await ws.recv()
        assert response[:1] in (b"Z", b"S", b"W")
        assert response.endswith(b";")
        await ws.send(b"Vibrate:0;")
        assert await ws.recv() == b"OK;"
        await ws.send(b"Vibrate:8;")
        assert await ws.recv() == b"OK;"
        await asyncio.sleep(0.35)

    async with websockets.serve(fake_intiface, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        s.intiface_url = f"ws://127.0.0.1:{port}"
        mgr = VirtualDeviceManager(s, c, lambda *_: None)
        await mgr.start()
        await asyncio.wait_for(got_all.wait(), 3)
        await asyncio.sleep(0.29)
        await mgr.stop()
    assert len({x["address"] for x in accepted}) == 3
    assert {x["identifier"] for x in accepted} == {"LVSDevice"}
    assert all(x["version"] == 0 for x in accepted)
    # Simultaneous modes share one real physical shocker. Rate limiting must
    # prevent output storms even if all three virtual sliders are controlled.
    assert len([x for x in b.sent if x[1] in ("vibration", "beep", "shock")]) <= 1


@pytest.mark.asyncio
async def test_broker_fake_local_websocket(monkeypatch):
    import pishock_bridge.pishock as module
    received = []
    ready = asyncio.Event()

    async def fake_server(ws):
        async for raw in ws:
            p = json.loads(raw)
            received.append(p)
            if p["Operation"] == "PING":
                await ws.send(json.dumps({"IsError": False, "Message": "PONG"}))
            elif p["Operation"] == "PUBLISH":
                await ws.send(json.dumps({"IsError": False, "Message": "Publish successful.", "OriginalCommand": p}))

    async with websockets.serve(fake_server, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(module, "BROKER", f"ws://127.0.0.1:{port}")
        broker = Broker("user", "key", 4, lambda *_: None)
        async def callback(is_online):
            if is_online:
                ready.set()
        broker.on_connection = callback
        task = asyncio.create_task(broker.run())
        try:
            await asyncio.wait_for(ready.wait(), 2)
            await broker.publish(Shocker(1, 2, "Test"), "vibration", 50, 350)
            assert await broker.send_stop(Shocker(1, 2, "Test"))
            await asyncio.sleep(0.05)
        finally:
            broker.request_shutdown()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert [x["Operation"] for x in received] == ["PING", "PUBLISH", "PUBLISH"]
    assert received[-1]["PublishCommands"][0]["Body"]["m"] == "e"


@pytest.mark.asyncio
async def test_reconnection_keeps_exposure_and_does_not_stop():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "shock", 20)
    await c.broker_lost()
    assert s.is_enabled(dev.uid, "shock")
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]
    await c.shutdown_stop()
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]


@pytest.mark.asyncio
async def test_shock_no_overlap_with_pending_duration():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    s.shock_cooldown_ms = 0
    await c.command(dev, "shock", 20)
    await c.command(dev, "shock", 0)
    await c.command(dev, "shock", 20)
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_multiple_shockers_independent():
    s, broker, c, dev = fixture()
    other = Shocker(12, 35, "Second")
    s.devices.append(other)
    s.set_enabled(other.uid, "vibration", True)
    await c.command(dev, "vibration", 0)
    await c.command(other, "vibration", 0)
    await c.command(dev, "vibration", 5)
    await c.command(other, "vibration", 10)
    await asyncio.sleep(0.24)
    assert [x[0] for x in broker.sent if x[1] == "vibration"] == [dev.uid, other.uid]


def test_http_user_lookup_uses_api_key_header_not_query(monkeypatch):
    """Regression for PiShock September 2026 HTTP authentication change."""
    import pishock_bridge.pishock as api
    from urllib.parse import parse_qs, urlsplit
    observed = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self, *_):
            return b'{"UserID": 1234}'

    def fake_urlopen(req, timeout, context):
        observed["url"] = req.full_url
        observed["header"] = req.get_header("X-pishock-api-key")
        assert timeout == 8
        return FakeResponse()

    monkeypatch.setattr(api, "urlopen", fake_urlopen)
    assert api.resolve_user_id("test account", "my-SUPER-SECRET") == 1234
    assert observed["header"] == "my-SUPER-SECRET"
    assert "SUPER-SECRET" not in observed["url"]
    assert parse_qs(urlsplit(observed["url"]).query) == {"username": ["test account"]}


def test_http_failure_diagnostic_does_not_log_secret_url(monkeypatch):
    from urllib.error import HTTPError
    import pishock_bridge.pishock as api

    def fake_urlopen(req, **_):
        raise HTTPError("https://auth.pishock.com/failure?apikey=SUPPOSED_SECRET", 403,
                        "Auth problem with SUPPOSED_SECRET", hdrs=None, fp=None)

    monkeypatch.setattr(api, "urlopen", fake_urlopen)
    with pytest.raises(api.PiShockRequestError) as err:
        api.resolve_user_id("me", "SUPPOSED_SECRET")
    assert "HTTP 403" in str(err.value)
    assert "SUPPOSED_SECRET" not in str(err.value)


def test_discovery_header_and_fallback(monkeypatch):
    import pishock_bridge.pishock as api
    captured = []

    def fake_json_get(url, query, key):
        captured.append((url, query, key))
        if len(captured) == 1:
            raise api.PiShockRequestError("HTTP 503 returned by PiShock")
        return [{"clientId": 20, "shockers": [{"shockerId": 3, "name": "Demo"}]}]

    monkeypatch.setattr(api, "_json_get", fake_json_get)
    devices = api.discover_devices(8, "SECRET")
    assert len(devices) == 1
    assert devices[0].uid == "20:3"
    assert captured[0][1] == {"UserId": 8, "api": "true"}
    assert "Token" not in captured[0][1]
    assert captured[0][2] == "SECRET"


@pytest.mark.asyncio
async def test_startup_error_reports_stage_and_safe_reason(monkeypatch):
    from pishock_bridge.service import BridgeService, BridgeStartupError
    import pishock_bridge.service as service
    import pishock_bridge.pishock as api

    def failed_auth(*_):
        raise api.PiShockRequestError("User ID lookup: HTTP 401 returned by PiShock")

    monkeypatch.setattr(service, "resolve_user_id", failed_auth)
    s = Settings(username="test")
    bridge = BridgeService(s, "secret")
    with pytest.raises(BridgeStartupError, match="HTTP 401"):
        await bridge._run()
    events = list(bridge.events.queue)
    assert ("broker", "Authenticating") in events
    assert any(name == "log" and "looking up User ID" in msg for name, msg in events)
    assert "secret" not in repr(events)


def test_lovense_real_protocol_model_firmware_address():
    """STPIHKAL says model:firmware:MAC (old WSDM doc has conflicting example)."""
    address = 'A1B2C3D4E5F6'
    reply, levels = decode_lovense_command(b'DeviceType;', address)
    assert reply == b'Z:11:A1B2C3D4E5F6;'
    assert levels == []


@pytest.mark.asyncio
async def test_intiface_rejected_handshake_logged_without_peer_reason():
    """Failure must be visible instead of false 'virtual device connected'."""
    s, broker, controller, dev = fixture()
    s.set_enabled(dev.uid, 'vibration', True)
    s.set_enabled(dev.uid, 'beep', False)
    reject_seen = asyncio.Event()
    events = []

    async def rejecting_server(ws):
        assert json.loads(await ws.recv())['identifier'] == 'LVSDevice'
        await ws.close(code=1008, reason='SENSITIVE_SOME_UNTRUSTED_PEER_TEXT')
        reject_seen.set()

    async with websockets.serve(rejecting_server, '127.0.0.1', 0) as server:
        s.intiface_url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        mgr = VirtualDeviceManager(s, controller, lambda a, b: events.append((a, b)))
        await mgr.start()
        await asyncio.wait_for(reject_seen.wait(), timeout=2)
        await asyncio.sleep(0.1)
        assert not mgr.connected
        await mgr.stop()
    messages = [msg for name, msg in events if name == 'log']
    assert any('code 1008' in msg and 'No DeviceType' in msg for msg in messages)
    assert 'SENSITIVE_SOME_UNTRUSTED_PEER_TEXT' not in repr(events)
    assert not any('control command received' in msg for msg in messages)


@pytest.mark.asyncio
async def test_intiface_waits_for_device_type_before_initialization():
    """Successful WebSocket handshake alone must not count as recognized device."""
    s, broker, controller, dev = fixture()
    s.set_enabled(dev.uid, 'beep', False)
    observed = asyncio.Event()
    release = asyncio.Event()
    events = []

    async def accepts_but_never_initializes(ws):
        assert json.loads(await ws.recv())['identifier'] == 'LVSDevice'
        observed.set()
        await release.wait()
        await ws.close(code=1000)

    async with websockets.serve(accepts_but_never_initializes, '127.0.0.1', 0) as server:
        s.intiface_url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        mgr = VirtualDeviceManager(s, controller, lambda a, b: events.append((a, b)))
        await mgr.start()
        await asyncio.wait_for(observed.wait(), timeout=2)
        assert not mgr.connected
        release.set()
        await asyncio.sleep(0.1)
        await mgr.stop()
    assert any('No DeviceType query received' in msg for kind, msg in events if kind == 'log')


@pytest.mark.asyncio
async def test_virtual_disconnect_requires_new_zero():
    """A new websocket session cannot replay an old positive intensity."""
    s, b, c, dev = fixture()
    s.set_enabled(dev.uid, 'beep', False)
    ready = asyncio.Event()
    disconnected = asyncio.Event()
    events = []

    async def mock_intiface(ws):
        await ws.recv()
        await ws.send(b'DeviceType;')
        assert (await ws.recv()).startswith(b'Z:11:')
        await ws.send(b'Vibrate:0;')
        assert await ws.recv() == b'OK;'
        await ws.send(b'Vibrate:10;')
        assert await ws.recv() == b'OK;'
        ready.set()
        await asyncio.sleep(0.06)
        await ws.close(code=1000)
        disconnected.set()

    async with websockets.serve(mock_intiface, '127.0.0.1', 0) as server:
        s.intiface_url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        mgr = VirtualDeviceManager(s, c, lambda a, m: events.append((a, m)))
        await mgr.start()
        await asyncio.wait_for(ready.wait(), timeout=2)
        await asyncio.wait_for(disconnected.wait(), timeout=2)
        await asyncio.sleep(0.06)
        state = c._state(dev)
        assert not state.zero_seen['vibration']
        assert state.last_level['vibration'] == 0
        await mgr.stop()


@pytest.mark.asyncio
async def test_intiface_probe_happy_path_without_cloud_calls():
    from pishock_bridge.intiface import probe_intiface
    handshakes = []

    async def fake_server(ws):
        hello = json.loads(await ws.recv())
        handshakes.append(hello)
        await ws.send(b'DeviceType;')
        response = await ws.recv()
        assert isinstance(response, bytes)
        assert response == f"Z:11:{hello['address']};".encode('ascii')
        await ws.send(b'Battery;')
        assert await ws.recv() == b'100;'
        await asyncio.sleep(1)

    async with websockets.serve(fake_server, '127.0.0.1', 0) as server:
        url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        result = await probe_intiface(url)
    assert 'DeviceType request received and answered' in result
    assert len(handshakes) == 1
    assert handshakes[0]['identifier'] == 'LVSDevice'


@pytest.mark.asyncio
async def test_intiface_probe_rejected_status_code():
    from pishock_bridge.intiface import probe_intiface

    async def fake_server(ws):
        await ws.recv()
        await ws.close(code=1008, reason='API_KEY_SHOULD_NOT_LOG')

    async with websockets.serve(fake_server, '127.0.0.1', 0) as server:
        url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        result = await probe_intiface(url)
    assert '1008' in result
    assert 'API_KEY_SHOULD_NOT_LOG' not in result


def test_legacy_settings_restore_explicit_shock_preference(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"username": "hello", "enabled": {"12:34": {
        "vibration": True, "shock": True}}, "devices": [
        {"client_id": 12, "shocker_id": 34, "name": "Old"}]}))
    settings = load_settings(path)
    assert settings.is_enabled("12:34", "shock")
    assert settings.is_enabled("12:34", "vibration")


@pytest.mark.asyncio
async def test_disable_does_not_change_exposure_or_send_stop():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "shock", 20)
    await c.disable(dev, "shock")
    assert s.is_enabled(dev.uid, "shock")
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]


@pytest.mark.asyncio
async def test_all_modes_disabled_means_no_intiface_virtual_sessions():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "vibration", False)
    s.set_enabled(dev.uid, "beep", False)
    manager = VirtualDeviceManager(s, c, lambda *_: None)
    await manager.start()
    assert manager.tasks == {}
    await manager.stop()


@pytest.mark.asyncio
async def test_direct_beep_id_check_has_finite_duration():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "beep", False)
    await c.test_beep(dev)
    assert broker.sent == [(dev.uid, "beep", 0, 1500)]
    await c.shutdown_stop()
    assert len(broker.sent) == 1


@pytest.mark.asyncio
async def test_slider_burst_latest_wins_and_coalesced():
    s, broker, c, dev = fixture()
    await c.command(dev, "vibration", 0)
    for level in range(1, 16):
        await c.command(dev, "vibration", level)
    await asyncio.sleep(0.25)
    vibrations = [x for x in broker.sent if x[1] == "vibration"]
    assert len(vibrations) == 1
    assert vibrations[0][2] == 75  # last slider level, not first
    for _ in range(20):
        await c.command(dev, "vibration", 15)
    await asyncio.sleep(0.1)
    assert len([x for x in broker.sent if x[1] == "vibration"]) == 1
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_slider_changed_nonzero_retriggers_after_throttle():
    s, broker, c, dev = fixture()
    s.vibration_gap_ms = 800
    await c.command(dev, "vibration", 0)
    await c.command(dev, "vibration", 5)
    await asyncio.sleep(0.23)
    await c.command(dev, "vibration", 13)
    await asyncio.sleep(0.85)
    vibrations = [x[2] for x in broker.sent if x[1] == "vibration"]
    assert vibrations == [25, 65]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_slider_zero_cancels_pending_and_rearms_same_level():
    s, broker, c, dev = fixture()
    await c.command(dev, "vibration", 0)
    await c.command(dev, "vibration", 7)
    await c.command(dev, "vibration", 0)
    await asyncio.sleep(0.22)
    assert not [x for x in broker.sent if x[1] == "vibration"]
    await c.command(dev, "vibration", 7)
    await asyncio.sleep(0.24)
    assert [x[2] for x in broker.sent if x[1] == "vibration"] == [35]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_shutdown_cancels_queued_slider_without_cloud_stop():
    s, broker, c, dev = fixture()
    await c.command(dev, "vibration", 7)
    await c.shutdown_stop()
    await asyncio.sleep(0.23)
    assert broker.sent == []


@pytest.mark.asyncio
async def test_broker_late_stop_ack_not_misattributed(monkeypatch):
    """An async STOP ack cannot complete a later vibration publish."""
    import pishock_bridge.pishock as module
    ready = asyncio.Event()
    async def server_fn(ws):
        async for raw in ws:
            msg = json.loads(raw)
            if msg["Operation"] == "PING":
                await ws.send(json.dumps({"Message": "PONG"}))
            elif msg["Operation"] == "PUBLISH":
                mode = msg["PublishCommands"][0]["Body"]["m"]
                if mode == "e":
                    await asyncio.sleep(0.03)
                    await ws.send(json.dumps({"Message": "Publish successful.", "OriginalCommand": raw}))
                else:
                    await asyncio.sleep(0.15)
                    await ws.send(json.dumps({"Message": "Publish successful.", "OriginalCommand": raw}))

    async with websockets.serve(server_fn, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(module, "BROKER", f"ws://127.0.0.1:{port}")
        broker = Broker("u", "key", 99, lambda *_: None)
        broker.on_connection = lambda online: _signal(online, ready)
        runner = asyncio.create_task(broker.run())
        try:
            await asyncio.wait_for(ready.wait(), 2)
            d = Shocker(2, 5, "Test")
            await broker.send_stop(d)
            start = asyncio.get_running_loop().time()
            await broker.publish(d, "vibration", 50, 300)
            assert asyncio.get_running_loop().time() - start >= 0.15
        finally:
            broker.request_shutdown()
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)


async def _signal(online, event):
    if online:
        event.set()


def test_three_virtual_models_are_distinct_and_compatible():
    from pishock_bridge.intiface import MODE_MODELS
    assert {x[0] for x in MODE_MODELS.values()} == {"Z", "S", "W"}
    for mode, (letter, _label) in MODE_MODELS.items():
        output, intensity = decode_lovense_command(b"DeviceType;Vibrate:8;", "AABBCCDDEEFF", mode)
        assert output.startswith(f"{letter}:11:AABBCCDDEEFF;".encode())
        assert intensity == [8]


@pytest.mark.asyncio
async def test_vibration_nonzero_first_command_works_and_stale_same_level_not_replayed():
    s, b, c, d = fixture()
    await c.command(d, "vibration", 12)
    await asyncio.sleep(0.25)
    assert [x[2] for x in b.sent if x[1] == "vibration"] == [60]
    for _ in range(30):
        await c.command(d, "vibration", 12)
    await asyncio.sleep(0.25)
    assert len([x for x in b.sent if x[1] == "vibration"]) == 1


@pytest.mark.asyncio
async def test_beep_rapid_zero_positive_spam_is_capped():
    s, b, c, d = fixture()
    for _ in range(100):
        await c.command(d, "beep", 0)
        await c.command(d, "beep", 20)
    assert len([x for x in b.sent if x[1] == "beep"]) == 1
    c._state(d).last_beep_at -= s.beep_cooldown_ms / 1000 + 0.1
    c._state(d).last_output_at -= 1
    await c.command(d, "beep", 0)
    await c.command(d, "beep", 20)
    assert len([x for x in b.sent if x[1] == "beep"]) == 2


@pytest.mark.asyncio
async def test_local_duration_no_extra_cloud_stop_for_beep_vib():
    s, b, c, d = fixture()
    s.beep_ms = 50
    await c.command(d, "beep", 0)
    await c.command(d, "beep", 20)
    await asyncio.sleep(0.09)
    assert len(b.sent) == 1  # bounded API duration, no duplicate stop request


@pytest.mark.asyncio
async def test_shutdown_preserves_shock_exposure_without_sending_stop():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "vibration", 10)
    await asyncio.sleep(0.24)
    await c.shutdown_stop()
    assert s.is_enabled(dev.uid, "shock")
    assert not any(x[1] == "stop" for x in broker.sent)


@pytest.mark.asyncio
async def test_transient_zero_does_not_erase_real_vibration():
    s, b, c, d = fixture()
    await c.command(d, "vibration", 15)
    await c.command(d, "vibration", 0)
    await asyncio.sleep(0.06)
    await c.command(d, "vibration", 16)
    await asyncio.sleep(0.21)
    assert [x[2] for x in b.sent if x[1] == "vibration"] == [80]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_final_zero_is_cancelled_before_publication():
    s, b, c, d = fixture()
    await c.command(d, "vibration", 15)
    await c.command(d, "vibration", 0)
    await asyncio.sleep(0.43)
    assert not [x for x in b.sent if x[1] == "vibration"]


@pytest.mark.asyncio
async def test_beep_high_level_repeats_only_after_gap():
    s, b, c, d = fixture()
    s.beep_cooldown_ms = 1000
    for _ in range(40):
        await c.command(d, "beep", 20)
    assert len([x for x in b.sent if x[1] == "beep"]) == 1
    await asyncio.sleep(1.04)
    await c.command(d, "beep", 20)
    assert len([x for x in b.sent if x[1] == "beep"]) == 2
    await c.command(d, "beep", 0)
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_trigger_threshold_rejects_beep_and_shock_below_ninety_percent():
    s, b, c, d = fixture()
    s.set_enabled(d.uid, "shock", True)
    await c.command(d, "shock", 0)
    await c.command(d, "shock", 17)
    await c.command(d, "beep", 17)
    assert not [x for x in b.sent if x[1] in ("shock", "beep")]
    await c.command(d, "beep", 20)
    assert [x[1] for x in b.sent] == ["beep"]


@pytest.mark.asyncio
async def test_direct_vibration_diagnostic_independent_of_exposure():
    s, b, c, d = fixture()
    s.set_enabled(d.uid, "vibration", False)
    await c.test_vibration(d)
    assert (d.uid, "vibration", 50, 2000) in b.sent  # v0.3.1 default: 2 s
    await c.test_vibration(d)
    assert len([x for x in b.sent if x[1] == "vibration"]) == 1
    await c.shutdown_stop()


def test_vibration_multi_component_commands_and_updated_settings():
    assert decode_lovense_command(b"Vibrate1:19;", "ABC")[1] == [19]
    assert decode_lovense_command(b"Vibrate2:10;", "ABC")[1] == [10]
    cfg = Settings(max_pulse_ms=4000, shock_ms=4000, beep_threshold_percent=90,
                   beep_cooldown_ms=4000, vibration_gap_ms=2000)
    cfg.validate()


@pytest.mark.asyncio
async def test_shock_fresh_high_retriggers_after_gap_without_zero(monkeypatch):
    import pishock_bridge.controller as controller_module
    ticks = [1000.0]
    monkeypatch.setattr(controller_module.time, "monotonic", lambda: ticks[0])
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "shock", 20)
    assert [x[1] for x in broker.sent] == ["shock"]
    ticks[0] += 1
    await c.command(dev, "shock", 20)
    assert [x[1] for x in broker.sent] == ["shock"]
    ticks[0] += 10
    # Simulate the prior bounded duration ending: pending timer uses real
    # asyncio time, while this test advances only the monotonic mock.
    c._state(dev).active_mode = None
    c._state(dev).last_shock_at = 1004
    await c.command(dev, "shock", 20)
    assert [x[1] for x in broker.sent] == ["shock", "shock"]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_dglab_ble_discovery_read_only_with_fake_scanner():
    from types import SimpleNamespace
    from pishock_bridge.dglab_ble import scan_dglab, identify_device
    class Scanner:
        @staticmethod
        async def discover(timeout):
            assert timeout == 8
            return [SimpleNamespace(name="47L127000", address="AA:01"),
                    SimpleNamespace(name="47L121000", address="AA:02"),
                    SimpleNamespace(name="D-LAB ESTIM01", address="AA:03"),
                    SimpleNamespace(name="headphones", address="AA:04")]
    result = await scan_dglab(8, scanner=Scanner)
    assert len(result) == 3
    assert {x.address for x in result} == {"AA:01", "AA:02", "AA:03"}
    assert identify_device("47L127000") == "Opossum vibration controller (V1)"
    assert identify_device("unknown") is None
    with pytest.raises(ValueError):
        await scan_dglab(60, scanner=Scanner)


def test_cooldown_ui_validation_and_saved_shock_duration(tmp_path):
    cfg = Settings(beep_cooldown_ms=0, vibration_gap_ms=0, shock_cooldown_ms=0)
    cfg.validate()
    assert Settings().shock_cooldown_ms == 1000
    path = tmp_path / "settings.json"
    cfg.shock_ms = 300  # Older saved values are not silently overwritten
    save_settings(cfg, path)
    assert load_settings(path).shock_ms == 300
    assert load_settings(path).shock_cooldown_ms == 0
    cfg.shock_cooldown_ms = -1
    with pytest.raises(ValueError):
        cfg.validate()


@pytest.mark.asyncio
async def test_ble_scan_checks_advertisement_local_name_and_reports_unknowns():
    from types import SimpleNamespace
    from pishock_bridge.dglab_ble import diagnose_dglab
    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv=False):
            assert timeout == 15
            assert return_adv is True
            return {
                "x1": (SimpleNamespace(name="unknown", address="11"),
                       SimpleNamespace(local_name="47L127000")),
                "x2": (SimpleNamespace(name=None, address="22"),
                       SimpleNamespace(local_name="47L121000_C3")),
                "x3": (SimpleNamespace(name="Headphones", address="33"),
                       SimpleNamespace(local_name=None)),
                "x4": (SimpleNamespace(name=None, address="44"),
                       SimpleNamespace(local_name=None)),
            }
    report = await diagnose_dglab(15, scanner=Scanner)
    assert len(report.matched) == 2
    assert report.total_visible == 4
    assert report.unnamed_count == 1
    assert report.other_names == ["Headphones"]
    assert {x.address for x in report.matched} == {"11", "22"}


@pytest.mark.asyncio
async def test_ble_scan_without_matching_names_reports_visible_ble_devices():
    from types import SimpleNamespace
    from pishock_bridge.dglab_ble import diagnose_dglab
    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv=False):
            return [SimpleNamespace(name="unrelated controller", address="AB")]
    report = await diagnose_dglab(scanner=Scanner)
    assert report.matched == []
    assert report.total_visible == 1
    assert report.other_names == ["unrelated controller"]


@pytest.mark.asyncio
async def test_subthreshold_shock_slider_jitter_never_truncates_fixed_duration():
    s, b, c, d = fixture()
    s.input_zero_grace_ms = 120
    s.set_enabled(d.uid, "shock", True)
    await c.command(d, "shock", 20)
    assert [x[1] for x in b.sent] == ["shock"]
    await c.command(d, "shock", 7)
    await asyncio.sleep(0.04)
    assert [x[1] for x in b.sent] == ["shock"]
    await c.command(d, "shock", 20)
    await asyncio.sleep(0.16)
    assert [x[1] for x in b.sent] == ["shock"]
    await c.command(d, "shock", 7)
    await asyncio.sleep(0.17)
    assert [x[1] for x in b.sent] == ["shock"]


@pytest.mark.asyncio
async def test_shock_slider_zero_does_not_send_stop():
    s, b, c, d = fixture()
    s.set_enabled(d.uid, "shock", True)
    await c.command(d, "shock", 20)
    await c.command(d, "shock", 0)
    assert [x[1] for x in b.sent] == ["shock"]


def test_remembered_dglab_validation_and_roundtrip():
    from pishock_bridge.dglab_connection import RememberedDevice
    item = RememberedDevice('AA-BB-CC-DD-EE-FF', 'Opossum vibration controller (V1)', 'Opossum')
    assert RememberedDevice.parse(item.serialize()).address == 'AA:BB:CC:DD:EE:FF'
    with pytest.raises(ValueError):
        RememberedDevice('not a bluetooth address', item.kind, 'Opossum')
    with pytest.raises(ValueError):
        RememberedDevice('AA:BB:CC:DD:EE:FF', 'Unknown model', 'Opossum')


def test_remembered_dglab_persists_in_settings(tmp_path):
    from pishock_bridge.models import Settings, save_settings, load_settings
    from pishock_bridge.dglab_connection import RememberedDevice
    settings = Settings()
    settings.dglab_remembered = RememberedDevice('AA:BB:CC:DD:EE:FF',
        'Opossum vibration controller (V1)', 'Controller').serialize()
    settings.dglab_auto_connect = True
    f = tmp_path/'settings.json'
    save_settings(settings, f)
    loaded = load_settings(f)
    assert loaded.dglab_remembered == settings.dglab_remembered
    assert loaded.dglab_auto_connect


@pytest.mark.asyncio
async def test_dglab_pair_uses_ble_device_and_requests_windows_bond():
    from pishock_bridge.dglab_connection import pair_initial
    from types import SimpleNamespace
    captured = {}
    fake_dev = SimpleNamespace(address='AA:BB:CC:DD:EE:FF')
    class FakeScanner:
        @staticmethod
        async def find_device_by_address(address, timeout):
            assert address == fake_dev.address
            assert timeout < 20
            return fake_dev
    class FakeClient:
        def __init__(self, dev, pair, timeout):
            captured['dev'] = dev
            captured['pair'] = pair
            captured['timeout'] = timeout
            self.is_connected = False
        async def connect(self):
            self.is_connected = True
    c = await pair_initial(fake_dev.address, scanner=FakeScanner, client_factory=FakeClient)
    assert c.is_connected
    assert captured['dev'] is fake_dev and captured['pair'] is True


@pytest.mark.asyncio
async def test_dglab_pair_missing_advertisement_requires_initial_pairing_mode():
    from pishock_bridge.dglab_connection import pair_initial
    class Missing:
        @staticmethod
        async def find_device_by_address(address, timeout):
            return None
    with pytest.raises(ConnectionError, match='pairing mode'):
        await pair_initial('AA:BB:CC:DD:EE:FF', scanner=Missing)


@pytest.mark.asyncio
async def test_dglab_reconnect_windows_fallback_after_ble_scan_failure():
    from pishock_bridge.dglab_connection import reconnect_remembered
    called = []
    class FailingClient:
        def __init__(self, address, pair, timeout):
            called.append(('initial', address, pair, timeout))
        async def connect(self):
            raise ConnectionError('not advertising')
    class FakeGATT:
        is_connected = True
        async def disconnect(self):
            pass
    async def winrt(address):
        called.append(('fallback', address))
        return FakeGATT()
    conn, mode = await reconnect_remembered('AA:BB:CC:DD:EE:FF',
        client_factory=FailingClient, winrt_connector=winrt, windows=True)
    assert conn is not None and mode == 'Windows paired-device cache'
    assert called[0][2] is False
    assert called[1][0] == 'fallback'
    called.clear()
    with pytest.raises(ConnectionError, match='not advertising'):
        await reconnect_remembered('AA:BB:CC:DD:EE:FF', client_factory=FailingClient,
            winrt_connector=winrt, windows=False)
    assert len(called) == 1


@pytest.mark.asyncio
async def test_dglab_reconnect_no_repairing_when_discovered():
    from pishock_bridge.dglab_connection import reconnect_remembered
    class Client:
        def __init__(self, address, pair, timeout):
            assert not pair
            self.is_connected = False
        async def connect(self):
            self.is_connected = True
    conn, method = await reconnect_remembered('AA:BB:CC:DD:EE:FF', client_factory=Client)
    assert conn.is_connected and method == 'BLE'


def test_dglab_connection_manager_pairs_then_remembers_no_output():
    from pishock_bridge.dglab_connection import DGConnectionManager, RememberedDevice
    import queue
    import time
    output = queue.Queue()
    paired = RememberedDevice('AA:BB:CC:DD:EE:FF','Opossum vibration controller (V1)','Opossum')
    class FakeClient:
        is_connected = True
        async def disconnect(self):
            self.is_connected = False
    async def pairer(address):
        assert address == paired.address
        return FakeClient()
    mgr = DGConnectionManager(output, auto_connect=False, pairer=pairer, retry_seconds=999)
    mgr.start()
    mgr.pair(paired)
    try:
        results = []
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                item = output.get(timeout=.1)
                results.append(item)
                if item[0] == 'remembered':
                    break
            except queue.Empty:
                pass
        assert ('remembered', paired) in results
    finally:
        mgr.shutdown()
        mgr.thread.join(timeout=2)


def test_dglab_multiple_remembered_devices_persist(tmp_path):
    from pishock_bridge.models import Settings, load_settings, save_settings
    from pishock_bridge.dglab_connection import RememberedDevice
    a = RememberedDevice('AA:BB:CC:DD:EE:01','Opossum vibration controller (V1)', 'Opossum')
    b = RememberedDevice('AA:BB:CC:DD:EE:02','DG-LAB Coyote e-stim 3.0', 'PowerBox')
    s = Settings(dglab_remembered_devices=[a.serialize(), b.serialize()])
    save_settings(s, tmp_path/'settings.json')
    s2 = load_settings(tmp_path/'settings.json')
    assert len(s2.dglab_remembered_devices) == 2
    assert s2.dglab_remembered_devices[1]['label'] == 'PowerBox'
    s2.dglab_remembered_devices.append(a.serialize())
    with pytest.raises(ValueError, match='Duplicate'):
        s2.validate()


def test_dglab_legacy_single_device_settings_migrate(tmp_path):
    import json
    from pishock_bridge.models import load_settings
    from pishock_bridge.dglab_connection import RememberedDevice
    item = RememberedDevice('AA:BB:CC:DD:EE:FE','Opossum vibration controller (V1)', 'Opossum')
    f = tmp_path/'settings.json'
    f.write_text(json.dumps({'dglab_remembered':item.serialize()}))
    loaded = load_settings(f)
    assert loaded.dglab_remembered_devices == [item.serialize()]


def test_dglab_multi_connection_managers_are_independent():
    import queue
    from pishock_bridge.dglab_connection import DGMultiConnectionManager, RememberedDevice
    a = RememberedDevice('AA:BB:CC:DD:EE:01','Opossum vibration controller (V1)', 'Opossum')
    b = RememberedDevice('AA:BB:CC:DD:EE:02','DG-LAB Coyote e-stim 3.0', 'PowerBox')
    class FakeManager:
        def __init__(self, events, remembered, auto_connect):
            self.commands = []
        def start(self): self.commands.append('start')
        def pair(self, d): self.commands.append('pair')
        def reconnect(self): self.commands.append('reconnect')
        def forget(self): self.commands.append('forget')
        def set_auto_connect(self, val): self.commands.append(('auto',val))
        def shutdown(self): self.commands.append('shutdown')
    multi = DGMultiConnectionManager(queue.Queue(), [a,b], manager_factory=FakeManager)
    multi.start()
    assert len(multi.devices) == 2
    multi.reconnect(b.address)
    assert 'reconnect' in multi.managers[b.address].commands
    assert 'reconnect' not in multi.managers[a.address].commands
    multi.forget(a.address)
    assert a.address not in multi.devices and b.address in multi.devices
    assert len(multi.managers) == 1
    multi.shutdown()


@pytest.mark.asyncio
async def test_dglab_newer_coyote_prefers_windows_paired_cache():
    from pishock_bridge.dglab_connection import reconnect_remembered
    calls=[]
    class Connected:
        is_connected = True
    async def cache(address):
        calls.append('cache')
        return Connected()
    class NotNeededClient:
        def __init__(self, *a, **k):
            calls.append('ble')
            raise AssertionError('Should not scan before Windows cache')
    client, via = await reconnect_remembered('AA:BB:CC:DD:EE:FF', windows=True,
        prefer_paired_cache=True, winrt_connector=cache, client_factory=NotNeededClient)
    assert client.is_connected and via == 'Windows paired-device cache'
    assert calls == ['cache']


@pytest.mark.asyncio
async def test_dglab_nondiscovery_mode_initial_connection_does_not_force_bond():
    from pishock_bridge.dglab_connection import pair_initial
    from types import SimpleNamespace
    calls=[]
    class Scanner:
        @staticmethod
        async def find_device_by_address(address,timeout):
            return SimpleNamespace(address=address)
    class Client:
        def __init__(self, dev, pair, timeout):
            calls.append(pair)
            self.is_connected = False
        async def connect(self): self.is_connected=True
    await pair_initial('AA:BB:CC:DD:EE:FF', scanner=Scanner, client_factory=Client, bond=False)
    assert calls == [False]


@pytest.mark.asyncio
async def test_fixed_shock_duration_no_early_or_deadline_stop():
    """Regression: OSC fluctuates but V2 4s shock is a single finite request."""
    s, b, c, d = fixture()
    s.set_enabled(d.uid, "shock", True)
    s.shock_ms = 4000
    await c.command(d, "shock", 20)
    await c.command(d, "shock", 0)
    await c.command(d, "shock", 3)
    await c.command(d, "shock", 20)
    await c.command(d, "beep", 20)
    await c.command(d, "vibration", 20)
    await asyncio.sleep(0.22)
    assert b.sent == [(d.uid, "shock", 20, 4000)]
    state = c._state(d)
    # Simulate timer expiry without sleeping four seconds; no e command follows.
    state.stop_task.cancel()
    state.stop_task = None
    await c._deadline_stop(d, state, "shock", 0)
    assert b.sent == [(d.uid, "shock", 20, 4000)]
    assert state.active_mode is None


@pytest.mark.asyncio
async def test_disabling_fixed_shock_does_not_send_stop():
    s, b, c, d = fixture()
    s.set_enabled(d.uid, "shock", True)
    await c.command(d, "shock", 20)
    await c.disable(d, "shock")
    assert [x[1] for x in b.sent] == ["shock"]


@pytest.mark.asyncio
async def test_broker_v2_four_seconds_payload_not_short_pulse():
    body = Broker.make_command(5, Shocker(5311, 34666, "Example"), "shock", 20, 4000)["PublishCommands"][0]["Body"]
    assert body["m"] == "s" and body["i"] == 20 and body["d"] == 4000
    assert body["l"]["h"] is False  # finite request, not streaming/held trigger


@pytest.mark.asyncio
async def test_zero_cooldown_retriggers_after_duration_without_global_rate_limit():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    s.shock_ms = 4000
    s.shock_cooldown_ms = 0
    await c.command(dev, "shock", 20)
    state = c._state(dev)
    state.stop_task.cancel()
    await c._deadline_stop(dev, state, "shock", 0)
    await c.command(dev, "shock", 20)
    assert broker.sent == [(dev.uid, "shock", 20, 4000),
                           (dev.uid, "shock", 20, 4000)]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_publish_exception_propagates_without_emitting_stop():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)

    async def failed(*args):
        raise RuntimeError("broker failure")
    broker.publish = failed
    with pytest.raises(RuntimeError, match="broker failure"):
        await c.command(dev, "shock", 20)
    assert broker.sent == []
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_shock_release_beep_and_disconnect_never_send_e():
    s, broker, c, dev = fixture()
    s.set_enabled(dev.uid, "shock", True)
    await c.command(dev, "shock", 20)
    await c.command(dev, "shock", 0)
    await c.command(dev, "beep", 20)
    await c.broker_lost()
    await c.shutdown_stop()
    assert broker.sent == [(dev.uid, "shock", 20, 4000)]
