"""Regression tests for the v0.3.0 fixes. No hardware, cloud or real Intiface."""
import asyncio
import json
import queue
import sys
import threading
import time
import wave

import pytest
import websockets

from pishock_bridge.models import Settings, Shocker, load_settings_or_default, save_settings
from pishock_bridge.pishock import Broker
from pishock_bridge.controller import Controller, describe_publish_error
from pishock_bridge.intiface import VirtualDeviceManager
from pishock_bridge import dglab_output
from pishock_bridge.dglab_output import (DGOutputDriver, OPOSSUM, COYOTE3, OutputOptions, opossum_b3,
                                         opossum_b0, CHAR_WRITE)
from pishock_bridge.dglab_patterns import ChannelProfile, replace_pattern
from pishock_bridge.dglab_virtual import dg_virtual_session
from pishock_bridge.dglab_connection import (DGConnectionManager, DGMultiConnectionManager,
                                             RememberedDevice)


# ---------------------------------------------------------------- PiShock broker
@pytest.mark.asyncio
async def test_broker_offline_does_not_repeat_teardown_and_backs_off(monkeypatch):
    import pishock_bridge.pishock as module

    def refused(*args, **kwargs):
        # Fail instantly on every OS. (A real closed localhost port is refused at
        # once on Linux but only after ~2 s of SYN retries on Windows.)
        raise ConnectionRefusedError('refused')
    monkeypatch.setattr(module.websockets, 'connect', refused)
    events, calls = [], []
    broker = Broker('u', 'k', 1, lambda kind, msg: events.append((kind, msg)))
    broker.retry_initial, broker.retry_max = 0.01, 0.04

    async def on_connection(online):
        calls.append(online)
    broker.on_connection = on_connection
    task = asyncio.create_task(broker.run())
    await asyncio.sleep(0.4)
    broker.request_shutdown()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    failures = [m for k, m in events if k == 'log' and 'connection failed' in m]
    assert len(failures) >= 3
    assert calls == []  # never connected, so nothing was "lost"
    assert 'retry in 0.04 seconds' in failures[-1]  # capped exponential backoff
    assert not any('k' == part for m in failures for part in m.split())  # no key echoed


def test_broker_failure_descriptions_are_credential_free():
    class Resp:
        status_code = 401
    exc = Exception('wss://broker?Username=u&ApiKey=SECRET')
    exc.response = Resp()
    assert Broker.describe_failure(exc) == 'HTTP 401 (check PiShock username and API key)'
    assert 'SECRET' not in Broker.describe_failure(RuntimeError('SECRET'))
    assert describe_publish_error(asyncio.TimeoutError()) == 'no broker acknowledgement within 3s'
    assert 'rejected' in describe_publish_error(RuntimeError('Broker rejected command'))


# ---------------------------------------------------------------- Intiface sessions
class FailingBroker:
    connected = True

    def __init__(self):
        self.calls = []

    async def publish(self, dev, mode, intensity, duration):
        self.calls.append((mode, intensity, duration))
        raise asyncio.TimeoutError()


@pytest.mark.asyncio
async def test_publish_failure_does_not_drop_the_intiface_session():
    s = Settings()
    dev = Shocker(1, 2, 'Test')
    s.devices = [dev]
    s.set_enabled(dev.uid, 'shock', True)
    events = []
    broker = FailingBroker()
    controller = Controller(s, broker, lambda k, m: events.append((k, m)))
    handshakes = []
    done = asyncio.Event()

    async def intiface(ws):
        handshakes.append(json.loads(await ws.recv()))
        await ws.send(b'DeviceType;')
        await ws.recv()
        await ws.send(b'Vibrate:20;')
        assert await ws.recv() == b'OK;'
        await ws.send(b'Battery;')          # session must still answer afterwards
        assert await ws.recv() == b'100;'
        done.set()
        await asyncio.sleep(0.3)

    async with websockets.serve(intiface, '127.0.0.1', 0) as server:
        s.intiface_url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        manager = VirtualDeviceManager(s, controller, lambda k, m: events.append((k, m)))
        await manager.start()
        await asyncio.wait_for(done.wait(), 3)
        await manager.stop()
        await controller.shutdown_stop()
    assert len(handshakes) == 1
    assert broker.calls == [('shock', 20, 4000)]  # one attempt, no retry, no STOP
    assert any(k == 'log' and 'PiShock command failed (no broker acknowledgement' in m for k, m in events)
    assert any(k == 'command' and m['ok'] is False for k, m in events)
    states = [m['state'] for k, m in events if k == 'intiface-session']
    assert states[:2] == ['connecting', 'registered'] and states[-1] == 'offline'


@pytest.mark.asyncio
async def test_vibration_publish_failure_is_reported_not_leaked():
    s = Settings()
    dev = Shocker(1, 2, 'Test')
    s.devices = [dev]
    s.set_enabled(dev.uid, 'vibration', True)
    events = []
    broker = FailingBroker()
    controller = Controller(s, broker, lambda k, m: events.append((k, m)))
    await controller.command(dev, 'vibration', 10)
    await asyncio.sleep(0.4)
    await controller.shutdown_stop()
    assert broker.calls and broker.calls[0][0] == 'vibration'
    assert not any(c[0] == 'stop' for c in broker.calls)
    assert any(k == 'command' and m['mode'] == 'vibration' and not m['ok'] for k, m in events)


# ---------------------------------------------------------------- DG-LAB writer
class BLE:
    def __init__(self, limit=6, hang_notify=False, hang_write=False):
        self.is_connected = True
        self.limit, self.hang_notify, self.hang_write = limit, hang_notify, hang_write
        self.writes = []

    async def start_notify(self, char, handler):
        if self.hang_notify:
            await asyncio.sleep(60)

    async def stop_notify(self, char):
        pass

    async def write_gatt_char(self, char, data, response=True):
        if self.hang_write:
            await asyncio.sleep(60)
        self.writes.append(bytes(data))
        if len(self.writes) >= self.limit:
            self.is_connected = False


@pytest.mark.asyncio
async def test_writer_starts_even_if_notifications_hang(monkeypatch):
    monkeypatch.setattr(dglab_output, 'NOTIFY_TIMEOUT', 0.05)
    logs = []
    ble = BLE(limit=3, hang_notify=True)
    await DGOutputDriver(ble, COYOTE3, logs.append).run()
    assert len(ble.writes) == 3
    assert any('notifications unavailable' in line for line in logs)


@pytest.mark.asyncio
async def test_hung_gatt_write_surfaces_as_error(monkeypatch):
    monkeypatch.setattr(dglab_output, 'WRITE_TIMEOUT', 0.05)
    with pytest.raises(asyncio.TimeoutError):
        await DGOutputDriver(BLE(hang_write=True), OPOSSUM, lambda _: None).run()


@pytest.mark.asyncio
async def test_opossum_level_is_applied_once_linear():
    ble = BLE(limit=2)
    driver = DGOutputDriver(ble, OPOSSUM, lambda _: None,
                            OutputOptions(profiles={'A': ChannelProfile(), 'B': ChannelProfile(amplitude=60)}))
    driver.update('A', 10)   # 50 %
    driver.update('B', 0)
    await driver.run()
    assert ble.writes[0] == opossum_b3(100, 0)
    assert ble.writes[1] == opossum_b0((100,) * 4, (0,) * 4)  # shape only; zero level -> zero slots


# ---------------------------------------------------------------- DG-LAB Intiface channel
@pytest.mark.asyncio
async def test_dglab_channel_clears_stale_level_when_intiface_goes_away():
    levels, states = [], []

    async def intiface(ws):
        await ws.recv()
        await ws.send(b'DeviceType;')
        await ws.recv()
        await ws.send(b'Vibrate:15;')
        await ws.recv()
        await asyncio.sleep(0.05)
        await ws.close(1001)

    async with websockets.serve(intiface, '127.0.0.1', 0) as server:
        url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        task = asyncio.create_task(dg_virtual_session(
            url, 'AA:BB:CC:DD:EE:FF', OPOSSUM, 'A', lambda ch, lvl: levels.append((ch, lvl)),
            lambda _m: None, reconnect_delay=5, on_state=lambda ch, st: states.append(st)))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if 'offline' in states:
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert ('A', 15) in levels and levels[levels.index(('A', 15)) + 1] == ('A', 0)
    assert states[:3] == ['connecting', 'registered', 'offline']


# ---------------------------------------------------------------- DG-LAB connection manager
def test_failed_pairing_leaves_no_phantom_remembered_device():
    created = []

    class FakeManager:
        def __init__(self, events, remembered, auto_connect):
            self.remembered = remembered
            created.append(self)
        def start(self): pass
        def pair(self, d): pass
        def shutdown(self): pass
        def configure_outputs(self, *a): pass

    new = RememberedDevice('AA:BB:CC:DD:EE:09', OPOSSUM, 'New')
    multi = DGMultiConnectionManager(queue.Queue(), [], manager_factory=FakeManager)
    multi.pair(new)
    assert created[0].remembered is None          # will not auto-reconnect a failed pairing
    assert new.address not in multi.devices       # not listed as remembered yet
    multi.confirm(new)
    assert new.address in multi.devices


def test_shutdown_waits_for_clean_bluetooth_disconnect():
    disconnected = threading.Event()

    class Client:
        is_connected = True
        async def disconnect(self):
            disconnected.set()

    async def connector(address, **kw):
        return Client(), 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0A', OPOSSUM, 'Opossum')
    events = queue.Queue()
    multi = DGMultiConnectionManager(
        events, [device], manager_factory=lambda ev, remembered, auto_connect:
        DGConnectionManager(ev, remembered, auto_connect, connector=connector))
    multi.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            if events.get(timeout=0.1) == ('device-status', (device.address, 'Connected')):
                break
        except queue.Empty:
            pass
    multi.shutdown(wait=3)
    assert disconnected.is_set()


def test_unexposing_a_channel_streams_a_zero_frame_before_the_writer_stops():
    """Integration: Intiface level 10 -> channel hidden -> last frame carries 0."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state = {}

    async def intiface(ws):
        await ws.recv()
        await ws.send(b'DeviceType;')
        await ws.recv()
        await ws.send(b'Vibrate:10;')
        await ws.recv()
        await asyncio.sleep(10)

    async def serve():
        async with websockets.serve(intiface, '127.0.0.1', 0) as server:
            state['port'] = server.sockets[0].getsockname()[1]
            ready.set()
            await asyncio.sleep(15)

    def run_server():
        state['task'] = loop.create_task(serve())
        try:
            loop.run_until_complete(state['task'])
        except asyncio.CancelledError:
            pass

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    ready.wait(3)
    ble = BLE(limit=10_000)

    async def connector(address, **kw):
        return ble, 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0B', OPOSSUM, 'Opossum')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector)
    url = f'ws://127.0.0.1:{state["port"]}'
    manager.configure_outputs({'A': True}, url, None)
    manager.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and opossum_b3(100, 0) not in ble.writes:
            time.sleep(0.05)
        assert opossum_b3(100, 0) in ble.writes, 'level 10 never reached the writer'
        manager.configure_outputs({'A': False}, url, None)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and ble.writes[-1:] != [opossum_b0(0, 0)]:
            time.sleep(0.05)
        time.sleep(0.4)
        frames = [w for w in ble.writes if w[0] == 0xB0]
        assert frames[-1] == opossum_b0(0, 0)
        assert opossum_b3(0, 0) in ble.writes[ble.writes.index(opossum_b3(100, 0)):]
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)
        loop.call_soon_threadsafe(state['task'].cancel)
        thread.join(timeout=3)


# ---------------------------------------------------------------- settings / patterns / audio
def test_corrupt_settings_are_backed_up_not_overwritten(tmp_path):
    path = tmp_path / 'settings.json'
    path.write_text('{"username": "me", "max_shock_percent": 900}', encoding='utf-8')
    settings, warning = load_settings_or_default(path)
    assert settings == Settings() and 'defaults are in use' in warning
    backups = list(tmp_path.glob('settings.invalid-*.json'))
    assert len(backups) == 1 and '900' in backups[0].read_text()
    save_settings(settings, path)  # a later save cannot destroy the user's file
    assert '900' in backups[0].read_text()


def test_window_preferences_validate_and_persist(tmp_path):
    s = Settings(ui_dark=False, ui_geometry='1200x800+10+10')
    save_settings(s, tmp_path / 's.json')
    loaded, warning = load_settings_or_default(tmp_path / 's.json')
    assert warning is None and loaded.ui_dark is False and loaded.ui_geometry == '1200x800+10+10'
    with pytest.raises(ValueError):
        Settings(ui_dark='yes').validate()


def test_replace_pattern_matches_editor_rules():
    base = ChannelProfile(interpolation='Step')
    assert replace_pattern(base, 'Sine').interpolation == 'Sine'
    assert replace_pattern(base, 'Ramp').interpolation == 'Linear'
    assert replace_pattern(base, 'Pulse').interpolation == 'Step'
    with pytest.raises(ValueError, match='audio'):
        replace_pattern(base, 'Audio Clip')


def test_wav_import_works_without_soundfile(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'soundfile', None)  # simulate a missing libsndfile
    from pishock_bridge.dglab_audio import import_audio_file
    path = tmp_path / 'ramp.wav'
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(8000)
        frames = bytearray()
        for i in range(8000):  # 1 s, loudness rising linearly
            value = int(30000 * (i / 8000) * (1 if i % 2 else -1))
            frames += value.to_bytes(2, 'little', signed=True) * 2
        w.writeframes(bytes(frames))
    profile = import_audio_file(path)
    samples = profile.audio_values()
    assert profile.pattern == 'Audio Clip' and len(samples) == 40
    assert samples[-1] == 100 and samples[0] < 5 and list(samples) == sorted(samples)
    with pytest.raises(RuntimeError, match='soundfile'):
        import_audio_file(tmp_path / 'x.mp3')
