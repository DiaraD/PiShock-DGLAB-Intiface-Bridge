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


# ---------------------------------------------------------------- v0.3.1 settings rules
class RecordingBroker:
    connected = True

    def __init__(self):
        self.sent = []

    async def publish(self, dev, mode, intensity, duration):
        self.sent.append((mode, intensity, duration))


def _controller(**overrides):
    s = Settings(**overrides)
    s.validate()
    dev = Shocker(1, 2, 'Test')
    s.devices = [dev]
    for mode in ('vibration', 'beep', 'shock'):
        s.set_enabled(dev.uid, mode, True)
    events = []
    broker = RecordingBroker()
    return Controller(s, broker, lambda k, m: events.append((k, m))), broker, dev, events


def test_new_defaults_are_two_seconds():
    s = Settings()
    assert (s.vibration_ms, s.beep_ms, s.beep_cooldown_ms) == (2000, 2000, 2000)
    assert s.shock_ms == 4000 and s.shock_cooldown_ms == 1000


def test_every_value_may_be_zero_and_long_durations_are_allowed():
    zero = Settings(max_shock_percent=0, max_pulse_ms=0, vibration_ms=0, beep_ms=0, shock_ms=0,
                    shock_cooldown_ms=0, beep_cooldown_ms=0, vibration_gap_ms=0, input_zero_grace_ms=0,
                    test_beep_ms=0, beep_threshold_percent=0, shock_threshold_percent=0)
    zero.validate()
    Settings(shock_ms=15000, max_pulse_ms=15000, beep_cooldown_ms=600000).validate()
    with pytest.raises(ValueError):
        Settings(shock_ms=15001).validate()


@pytest.mark.asyncio
async def test_zero_duration_or_zero_max_shock_sends_nothing():
    c, broker, dev, events = _controller(shock_ms=0)
    await c.command(dev, 'shock', 20)
    assert broker.sent == []
    assert any('not sent (shock duration is 0 s)' in str(m) for k, m in events)
    c, broker, dev, events = _controller(max_shock_percent=0)
    await c.command(dev, 'shock', 20)
    assert broker.sent == []
    c, broker, dev, events = _controller(test_beep_ms=0)
    await c.test_beep(dev)
    assert broker.sent == []


@pytest.mark.asyncio
async def test_zero_trigger_fires_on_any_input_but_never_on_release():
    c, broker, dev, _ = _controller(shock_threshold_percent=0, shock_cooldown_ms=0)
    await c.command(dev, 'shock', 0)
    assert broker.sent == []
    await c.command(dev, 'shock', 1)
    assert broker.sent == [('shock', 5, 4000)]
    await c.shutdown_stop()


@pytest.mark.asyncio
async def test_max_duration_zero_means_no_extra_cap():
    c, broker, dev, _ = _controller(max_pulse_ms=0, shock_ms=12000)
    await c.command(dev, 'shock', 20)
    assert broker.sent == [('shock', 20, 12000)]
    c, broker, dev, _ = _controller(max_pulse_ms=3000, shock_ms=12000)
    await c.command(dev, 'shock', 20)
    assert broker.sent == [('shock', 20, 3000)]


# ---------------------------------------------------------------- "Shows as" model choice
@pytest.mark.asyncio
async def test_pishock_device_reregisters_with_a_new_shows_as_model():
    s = Settings()
    dev = Shocker(1, 2, 'Test')
    s.devices = [dev]
    s.set_enabled(dev.uid, 'vibration', True)
    replies = []
    registered = asyncio.Event()

    async def intiface(ws):
        await ws.recv()
        await ws.send(b'DeviceType;')
        replies.append(await ws.recv())
        registered.set()
        await asyncio.sleep(5)

    async with websockets.serve(intiface, '127.0.0.1', 0) as server:
        s.intiface_url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        controller = Controller(s, RecordingBroker(), lambda k, m: None)
        manager = VirtualDeviceManager(s, controller, lambda k, m: None)
        await manager.start()
        await asyncio.wait_for(registered.wait(), 3)
        registered.clear()
        s.set_model_letter('1:2:vibration', 'X', 'Z')       # Hush -> Ferri
        await manager.reconcile()
        await asyncio.wait_for(registered.wait(), 3)
        await manager.stop()
    assert replies[0].startswith(b'Z:11:') and replies[1].startswith(b'X:11:')
    assert s.intiface_models == {'1:2:vibration': 'X'}
    s.set_model_letter('1:2:vibration', 'Z', 'Z')           # back to default: entry removed
    assert s.intiface_models == {}
    with pytest.raises(ValueError):
        Settings(intiface_models={'1:2:shock': 'NOPE'}).validate()


@pytest.mark.asyncio
async def test_dglab_channel_announces_the_chosen_model():
    reply = []
    done = asyncio.Event()

    async def intiface(ws):
        await ws.recv()
        await ws.send(b'DeviceType;')
        reply.append(await ws.recv())
        done.set()
        await asyncio.sleep(2)

    async with websockets.serve(intiface, '127.0.0.1', 0) as server:
        url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        task = asyncio.create_task(dg_virtual_session(url, 'AA:BB:CC:DD:EE:FF', COYOTE3, 'B',
                                                      lambda *_: None, lambda _m: None, model='R'))
        await asyncio.wait_for(done.wait(), 3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert reply[0].startswith(b'R:11:')


def test_a_writer_that_fails_on_a_closed_link_drops_it_and_reconnects():
    # Found on a real PC: "BLE writer ended: OSError: The object has been closed" while Windows still reported
    # the Coyote connected. The device stayed "Connected", and every session level went nowhere.
    class ClosedBLE(BLE):
        async def write_gatt_char(self, char, data, response=True):
            raise OSError("The object has been closed.")

    links = [ClosedBLE(), BLE(limit=10_000)]
    made = []

    async def connector(address, **kw):
        made.append(links[min(len(made), 1)])
        return made[-1], 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0C', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector)
    manager.configure_outputs({}, '', None, session={'A'})
    manager.set_level('A', 'session', 10)
    manager.start()
    seen = []
    try:
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and not links[1].writes:
            try:
                seen.append(events.get(timeout=0.1))
            except queue.Empty:
                pass
        assert links[1].writes, "no fresh link after the failed one"
        time.sleep(0.3)
        while not events.empty():
            seen.append(events.get())
        statuses = [d for kind, d in seen if kind == "device-status"]
        assert (device.address, "Disconnected") in statuses
        assert statuses.index((device.address, "Disconnected")) < len(statuses) - 1   # then Connected again
        assert any(kind == "status" and "link failed while writing" in d for kind, d in seen)
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_a_failed_or_hung_ble_connect_is_cleaned_up_and_time_limited(monkeypatch):
    # From Diara's bridge.log: a Coyote reconnect hung for 3.5 minutes, and buttons were "not found" hundreds of
    # times after a failed attempt, until pairing mode. Every failed attempt must let go, and none may hang.
    import pishock_bridge.dglab_connection as dc
    monkeypatch.setattr(dc, "CONNECT_LIMIT_S", 0.2)
    made = []

    class Hanging:
        def __init__(self, address, **kw):
            self.is_connected = False
            self.disconnected = False
            made.append(self)

        async def connect(self):
            await asyncio.sleep(30)

        async def disconnect(self):
            self.disconnected = True

    started = time.monotonic()
    with pytest.raises(ConnectionError) as err:
        asyncio.run(dc.reconnect_remembered("AA:BB:CC:DD:EE:01", client_factory=Hanging))
    assert time.monotonic() - started < 2 and "TimeoutError" in str(err.value)
    assert made and made[0].disconnected

    class Refused(Hanging):
        async def connect(self):
            raise OSError("refused")
    made.clear()
    with pytest.raises(ConnectionError):
        asyncio.run(dc.reconnect_remembered("AA:BB:CC:DD:EE:01", client_factory=Refused))
    assert made[0].disconnected


def test_reconnects_space_out_for_a_device_that_is_not_there():
    from pishock_bridge.dglab_connection import retry_delay
    assert [retry_delay(12, n) for n in (0, 1, 2, 3, 4, 5, 6, 9)] == [12, 12, 12, 24, 48, 96, 120, 120]


def test_buttons_that_something_needs_come_back_first():
    import queue
    from pishock_bridge.dglab_connection import WAITING_FIRST, DGConnectionManager
    button, coyote = DGConnectionManager(queue.Queue()), DGConnectionManager(queue.Queue())
    button.failures = coyote.failures = 6
    assert button._wait() == 120
    button.prefer(2)
    coyote.prefer(1)
    button.failures = coyote.failures = 6
    assert (button._wait(), coyote._wait()) == (5.0, 30.0)        # with air for the links that are still up
    button.failures = coyote.failures = 0
    assert (button._wait(), coyote._wait()) == (2.0, 15.0)
    idle = DGConnectionManager(queue.Queue())
    idle.prefer(-1)
    assert not idle._my_turn(9999)                                # nothing needs it: no search meanwhile
    idle.once = True
    assert button._my_turn(3) and not coyote._my_turn(20) and coyote._my_turn(61)   # never shut out for good
    button.prefer(0)
    coyote.prefer(0)
    button.failures = 6
    assert coyote._my_turn(1) and button._wait() == 120 and not WAITING_FIRST


def test_release_lets_go_and_stays_off_until_reconnect():
    links = []

    class Link(BLE):
        def __init__(self):
            super().__init__(limit=10_000)
            self.closed = False

        async def disconnect(self):
            self.closed = True
            self.is_connected = False

    async def connector(address, **kw):
        links.append(Link())
        return links[-1], 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0D', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector)
    manager.start()
    seen = []

    def wait_for(pred, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                seen.append(events.get(timeout=0.05))
            except queue.Empty:
                pass
            if pred():
                return True
        return False
    try:
        assert wait_for(lambda: (device.address, "Connected") in [d for k, d in seen if k == "device-status"])
        manager.release()
        assert wait_for(lambda: (device.address, "Released") in [d for k, d in seen if k == "device-status"])
        assert wait_for(lambda: any(k == "status" and "Bluetooth released" in d for k, d in seen))
        assert links[0].closed
        time.sleep(0.5)
        assert len(links) == 1                                   # stays off by itself
        manager.reconnect()
        assert wait_for(lambda: len(links) == 2)
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def _drain_until(events, seen, pred, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            seen.append(events.get(timeout=0.05))
        except queue.Empty:
            pass
        if pred():
            return True
    return False


def test_a_connect_that_windows_cancels_is_a_failed_attempt_not_a_dead_worker():
    # Diara's log, 16:58: the Coyote dropped, "Reconnecting 47L121000 without pairing mode..." and then nothing
    # for that device until the app was restarted. Reconnect and Reset Bluetooth went into a dead worker.
    calls = []

    async def connector(address, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise asyncio.CancelledError()               # what bleak's Windows backend can raise on its own
        return BLE(limit=10_000), 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0E', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector, retry_seconds=0.2)
    manager.start()
    seen = []
    try:
        assert _drain_until(events, seen, lambda: (device.address, "Connected") in
                            [d for k, d in seen if k == "device-status"])
        assert any(k == "status" and "Reconnection unsuccessful" in d for k, d in seen)
        assert manager.thread.is_alive()
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_a_worker_that_dies_anyway_starts_again_by_itself():
    class Odd(BaseException):
        pass
    calls = []

    async def connector(address, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise Odd("not an Exception")
        return BLE(limit=10_000), 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:0F', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector)
    manager.start()
    seen = []
    try:
        assert _drain_until(events, seen, lambda: (device.address, "Connected") in
                            [d for k, d in seen if k == "device-status"])
        assert any(k == "status" and "Bluetooth worker stopped (Odd" in d and "starting it again" in d
                   for k, d in seen)
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_reconnect_restarts_a_worker_thread_that_is_gone():
    links = []

    async def connector(address, **kw):
        links.append(BLE(limit=10_000))
        return links[-1], 'BLE'

    device = RememberedDevice('AA:BB:CC:DD:EE:10', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, False, connector=connector)
    manager.thread = threading.Thread(target=lambda: None)
    manager.thread.start()
    manager.thread.join()                                  # a worker that is gone
    seen = []
    try:
        manager.reconnect()
        assert _drain_until(events, seen, lambda: bool(links))
        assert manager.thread.is_alive()
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_pair_on_a_device_that_is_already_connected_keeps_the_link():
    # Diara's log, 17:06: the Coyote connected, Pair closed the link, and the Coyote then wasn't advertising.
    links, paired = [], []

    async def connector(address, **kw):
        links.append(BLE(limit=10_000))
        return links[-1], 'BLE'

    async def pairer(address, **kw):
        paired.append(address)
        raise ConnectionError("Device not advertising")

    device = RememberedDevice('AA:BB:CC:DD:EE:11', COYOTE3, 'Coyote')
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector, pairer=pairer)
    manager.start()
    seen = []
    try:
        assert _drain_until(events, seen, lambda: (device.address, "Connected") in
                            [d for k, d in seen if k == "device-status"])
        manager.pair(device)
        assert _drain_until(events, seen, lambda: any(k == "status" and "Pair is not needed" in d
                                                      for k, d in seen))
        assert not paired and len(links) == 1 and links[0].is_connected
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)
