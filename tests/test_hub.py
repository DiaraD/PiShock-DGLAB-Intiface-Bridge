"""Hub, WebSocket API, OSC, scene player and Pawprint (v0.5.0)."""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import pytest
import websockets

from pishock_bridge.dglab_connection import RememberedDevice
from pishock_bridge.dglab_pawprint import (PAWPRINT, PawprintSession, cmd_light, cmd_mode_raw, cmd_mode_trigger, parse_notification,
                                           voltage_from_byte)
from pishock_bridge.hub import Hub, OutputId, percent_to_level
from pishock_bridge.hub.osc import decode, encode_message
from pishock_bridge.hub.scenes import SceneError, validate_scene
from pishock_bridge.hub.server import jsonable
from pishock_bridge.mixer import LevelMixer
from pishock_bridge.models import Settings, Shocker

OPOSSUM_ADDR = 'AA:BB:CC:DD:EE:01'
PAW_ADDR = 'AA:BB:CC:DD:EE:02'
DG_A = f'dglab:{OPOSSUM_ADDR}:A'
DG_B = f'dglab:{OPOSSUM_ADDR}:B'
VIB = 'pishock:11:22:vibration'
SHOCK = 'pishock:11:22:shock'


# ---------------------------------------------------------------- fakes
class FakeDevice:
    def __init__(self):
        self.lock = threading.Lock()
        self.sources = {'A': {}, 'B': {}}
        self.sent = []
        self.config = None

    def set_level(self, channel, source, level):
        with self.lock:
            if level:
                self.sources[channel][source] = level
            else:
                self.sources[channel].pop(source, None)

    def release_source(self, source):
        for ch in 'AB':
            self.set_level(ch, source, 0)

    def level(self, channel):
        with self.lock:
            return max(self.sources[channel].values(), default=0)

    def sensor_command(self, packet):
        self.sent.append(packet)
        return True


class FakeDG:
    def prefer(self, needed):
        self.preferred = dict(needed)

    def __init__(self, events, remembered=None, auto_connect=True):
        self.events = events
        self.devices = {d.address: d for d in remembered or []}
        self.managers = {a: FakeDevice() for a in self.devices}
        self.configured = []

    def start(self): pass
    def confirm(self, device): self.devices[device.address] = device
    def set_auto_connect(self, value): pass
    def shutdown(self, wait=0): pass

    def configure_outputs(self, enabled, url, options, external=None, pawprint=None, session=None):
        self.configured.append({'options': options, 'external': external, 'session': session})

    def configure_sensors(self, pawprint):
        self.sensor_modes = getattr(self, 'sensor_modes', []) + [pawprint]

    def set_level(self, address, channel, source, level):
        self.managers[address].set_level(channel, source, level)
        return True

    def release_source(self, source):
        for m in self.managers.values():
            m.release_source(source)

    def sensor_command(self, address, packet):
        return self.managers[address].sensor_command(packet)


class FakeService:
    """A PiShock service with a real mixer on its own loop; records forwarded levels."""
    def __init__(self):
        import queue
        self.events = queue.Queue()
        self.forwarded = []
        self.pulses = []
        self.stops = []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

        async def forward(target, level):
            self.forwarded.append((target, level))
        self.mixer = LevelMixer(forward)
        self.broker = type('B', (), {'connected': True})()
        self.running = True

    def dispatch(self, coroutine, label=None):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def set_level(self, uid, mode, source, level):
        return self.dispatch(self.mixer.set((uid, mode), source, level))

    def release_source(self, source):
        return self.dispatch(self.mixer.release_source(source))

    def pulse(self, uid, mode, intensity, duration_ms):
        self.pulses.append((uid, mode, intensity, duration_ms))

        async def result():
            return True, f'{intensity}% for {duration_ms / 1000:g}s · ACK'
        return self.dispatch(result())

    def stop_pishock(self, uid=None, reason='stop'):
        self.stops.append((uid, reason))

        async def result():
            return {uid or '11:22': True}
        return self.dispatch(result())

    def update_settings(self): pass

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def wait_until(check, timeout=10.0):
    # Returns as soon as check() holds; the long limit is for a busy Windows PC (servers, threads starting).
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setattr('pishock_bridge.models.config_directory', lambda: tmp_path)
    monkeypatch.setattr('pishock_bridge.hub.scenes.config_directory', lambda: tmp_path)
    settings = Settings(devices=[Shocker(11, 22, 'Collar')])
    settings.dglab_remembered_devices = [
        RememberedDevice(OPOSSUM_ADDR, 'Opossum vibration controller (V1)', 'Opossum').serialize(),
        RememberedDevice(PAW_ADDR, PAWPRINT, 'Paw').serialize()]
    settings.api_token = 'secret-token'
    settings.api_port = free_port()
    h = Hub(settings, dg_factory=FakeDG, settings_path=tmp_path / 'settings.json')
    h.service = FakeService()
    h.start()
    yield h
    service = h.service
    h.shutdown(wait=1)
    if service is not None:
        service.stop()


def allow(h, *outputs):
    for text in outputs:
        h.settings.set_external(OutputId.parse(text).settings_key, True)
    h.save()


def enable_api(h):
    """Turn the API on and wait until it listens. The fixture's free port can be taken by another
    program before the bridge binds it (seen on Windows), so a refused port is replaced; startup
    on a busy PC can also take longer than a few seconds."""
    h.settings.api_enabled = True
    for _attempt in range(3):
        port = h.settings.api_port
        h.save()

        def settled():
            server = h.server
            return server is not None and (server.api_port is not None
                                           or f'port {port}:' in (server.api_error or ''))
        if wait_until(settled, timeout=15.0) and h.server.api_port is not None:
            return f'ws://127.0.0.1:{h.server.api_port}'
        if not settled():
            break
        h.settings.api_port = free_port()
    raise AssertionError(f'the API did not start: {h.server.status() if h.server else "no server"}')


async def hello(url, token='secret-token', **extra):
    ws = await websockets.connect(url)
    await ws.send(json.dumps({'id': 0, 'type': 'hello', 'token': token, 'name': 'test', **extra}))
    reply = json.loads(await ws.recv())
    return ws, reply


async def request(ws, **message):
    message.setdefault('id', 7)
    await ws.send(json.dumps(message))
    while True:
        reply = json.loads(await ws.recv())
        if reply.get('type') != 'event':
            return reply


# ---------------------------------------------------------------- units
def test_percent_and_ids():
    assert [percent_to_level(p) for p in (0, 2, 3, 50, 100, 140, -5)] == [0, 0, 1, 10, 20, 20, 0]
    with pytest.raises(ValueError):
        percent_to_level(float('nan'))
    o = OutputId.parse('dglab:aa-bb-cc-dd-ee-01:A')
    assert o.public == DG_A and o.settings_key == f'dg:{OPOSSUM_ADDR}:A'
    assert OutputId.parse(VIB).settings_key == '11:22:vibration'
    for bad in ('pishock:1:2:zap', 'dglab:AA:A', 'other:x', 5):
        with pytest.raises(ValueError):
            OutputId.parse(bad)


def test_osc_roundtrip_and_bundle():
    packet = encode_message('/bridge/dglab/AABBCCDDEE01/A', 0.5, 3, 'tide', True, False)
    [(address, args)] = decode(packet)
    assert address == '/bridge/dglab/AABBCCDDEE01/A'
    assert args == [0.5, 3, 'tide', True, False]
    inner = [encode_message('/a', 1), encode_message('/b', 'x')]
    bundle = b'#bundle\0' + bytes(8) + b''.join(len(m).to_bytes(4, 'big') + m for m in inner)
    assert decode(bundle) == [('/a', [1]), ('/b', ['x'])]


def test_mixer_highest_wins_and_refreshes():
    sent = []

    async def forward(target, level):
        sent.append(level)

    async def run():
        m = LevelMixer(forward)
        await m.set('t', 'intiface', 5)
        await m.set('t', 'api:1', 10)
        await m.set('t', 'intiface', 6)    # below the max: nothing new to forward
        await m.set('t', 'api:1', 10)      # max holder re-sends: forwarded (keeps vibration fresh)
        await m.release_source('api:1')    # falls back to intiface's 6
        m.drop('t', 'intiface')            # silent
        return m.effective['t']
    assert asyncio.run(run()) == 0
    assert sent == [5, 10, 10, 6]


def test_pawprint_protocol_and_session_events():
    assert cmd_mode_raw(2) == bytes((0x50, 2, 0xD0, 0x01)) + bytes(13) and len(cmd_mode_raw()) == 17
    assert cmd_light(2) == b'\x70\x02' and cmd_light(1, 2, 'fast') == bytes((0x70, 1, 2, 2))
    assert voltage_from_byte(80) == 0.7 and voltage_from_byte(250) == 2.1
    kind, data = parse_notification(bytes((0xD0, 1, 9, 1, 50, 0xFF, 3, 0x80, 80)))
    reading = data['reading']
    assert kind == 'raw' and reading.pressed and (reading.x, reading.y, reading.z) == (-1, 3, -128)
    assert parse_notification(bytes((0x51, 1, 3, 77))) == ('status', {'color': 1, 'device_type': 3, 'battery': 77})
    assert parse_notification(b'\x99') is None
    events = []
    session = PawprintSession(None, lambda k, d: events.append((k, d)), motion_threshold=40)
    for pressed, accel in ((0, 0), (1, 10), (1, 60), (0, 5)):
        session.on_notify(None, bytes((0xD0, 1, 0, pressed, accel, 0, 0, 0, 0)))
    summary = [(k, d.get('pressed', d.get('moving'))) for k, d in events if k not in ('raw', 'heartbeat')]
    assert summary == [('button', True), ('motion', True), ('button', False), ('motion', False)]


def test_scene_validation():
    good = {'name': 'x', 'steps': [{'label': 'top'}, {'do': 'set', 'output': DG_A, 'level': 30},
                                   {'do': 'wait_for', 'event': 'press', 'timeout': 2, 'else': 'top'},
                                   {'do': 'goto', 'to': 'top', 'times': 2}]}
    scene = validate_scene(good)
    assert scene['labels'] == {'top': 0} and OutputId.parse(DG_A) in scene['outputs']
    for bad, words in (({'steps': []}, 'non-empty'),
                       ({'steps': [{'do': 'zap'}]}, 'unknown'),
                       ({'steps': [{'do': 'set', 'output': DG_A, 'level': 150}]}, '0–100'),
                       ({'steps': [{'do': 'goto', 'to': 'nowhere'}]}, 'unknown label'),
                       ({'steps': [{'do': 'wait_for', 'event': 'press', 'else': 'nope'}]}, 'unknown label'),
                       ({'steps': [{'do': 'pulse', 'output': SHOCK, 'intensity': 10, 'seconds': 30}]}, 'seconds')):
        with pytest.raises(SceneError, match=words):
            validate_scene(bad)


def test_jsonable_event_payloads():
    assert jsonable('dglab.device-status', (OPOSSUM_ADDR.lower(), 'Connected')) == {
        'device': OPOSSUM_ADDR, 'state': 'Connected'}
    frame = {'A': {'level': 4, 'x': 1}, 'B': {'level': 0}, 'packet_count': 3}
    assert jsonable('dglab.output-frame', (OPOSSUM_ADDR, frame))['channels'] == {'A': {'level': 4}, 'B': {'level': 0}}


# ---------------------------------------------------------------- hub
def test_hub_permissions_and_levels(hub):
    ids = {o['id'] for o in hub.describe_outputs()}
    assert {VIB, SHOCK, DG_A, DG_B} <= ids
    assert [s['id'] for s in hub.describe_sensors()] == [f'pawprint:{PAW_ADDR}']
    with pytest.raises(PermissionError, match='Allow external control'):
        hub.set_level(DG_A, 'api:1', 50)
    allow(hub, DG_A, VIB)
    assert hub.ble_manager.configured[-1]['external'] == {OPOSSUM_ADDR: ['A']}
    hub.set_level(DG_A, 'api:1', 50)
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 10
    hub.set_level(VIB, 'api:1', 40)
    assert wait_until(lambda: hub.service.forwarded[-1:] == [(('11:22', 'vibration'), 8)])
    hub.release('api:1')
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0
    assert wait_until(lambda: hub.service.forwarded[-1] == (('11:22', 'vibration'), 0))
    with pytest.raises(LookupError):
        hub.set_level('dglab:AA:BB:CC:DD:EE:99:A', 'api:1', 5)
    # Turning permission off drops external levels at once
    hub.set_level(DG_A, 'osc', 30)
    hub.set_external(OutputId.parse(DG_A), False)
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0


def test_pattern_override_is_temporary(hub):
    allow(hub, DG_A)
    hub.set_pattern(DG_A, 'api:1', 'dg:TIDE')
    profile = hub.ble_manager.configured[-1]['options'][OPOSSUM_ADDR].profiles['A']
    assert profile.pattern == 'dg:TIDE'
    assert OPOSSUM_ADDR not in hub.settings.dglab_patterns   # nothing saved
    hub.clear_patterns('api:1')
    assert hub.ble_manager.configured[-1]['options'][OPOSSUM_ADDR].profiles['A'].pattern != 'dg:TIDE'


def test_hub_pump_publishes_and_tracks_pawprint(hub):
    events = hub.bus.subscribe()
    hub.dg_events.put(('device-status', (PAW_ADDR, 'Connected')))
    hub.dg_events.put(('pawprint', (PAW_ADDR, 'button', {'pressed': True})))
    hub.dg_events.put(('pawprint', (PAW_ADDR, 'status', {'battery': 81})))
    hub.pump()
    topics = []
    while not events.empty():
        topics.append(events.get_nowait()[0])
    assert topics == ['dglab.device-status', 'pawprint.button', 'pawprint.status']
    [sensor] = hub.describe_sensors()
    assert sensor['connected'] and sensor['pressed'] and sensor['battery'] == 81
    hub.sensor_light(sensor['id'], 'red', 'blue', 'fast')
    assert hub.ble_manager.managers[PAW_ADDR].sent[-1] == bytes((0x70, 2, 4, 2))


# ---------------------------------------------------------------- API
@pytest.mark.asyncio
async def test_api_token_permissions_set_pulse_and_release_on_disconnect(hub):
    url = enable_api(hub)
    ws, reply = await hello(url, token='wrong')
    assert reply['ok'] is False
    await ws.close()

    ws, reply = await hello(url)
    assert reply['ok'] and reply['source'].startswith('api:')
    assert any(o['id'] == DG_A for o in reply['outputs'])
    refused = await request(ws, type='output.set', output=DG_A, level=50)
    assert refused['ok'] is False and 'Allow external control' in refused['error']

    allow(hub, DG_A, SHOCK, VIB)
    ok = await request(ws, type='output.set', output=DG_A, level=52)
    assert ok['ok'] and ok['level'] == 50
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 10
    pulse = await request(ws, type='output.pulse', output=SHOCK, intensity=30, seconds=1)
    assert pulse['ok'] and hub.service.pulses == [('11:22', 'shock', 30, 1000)]
    bad = await request(ws, type='output.pulse', output=SHOCK, intensity=30, seconds=99)
    assert not bad['ok'] and 'Pulse length' in bad['error']

    # Vibration held over the API is kept fresh while the client stays connected
    await request(ws, type='output.set', output=VIB, level=30)
    count = lambda: sum(1 for t, lvl in hub.service.forwarded if lvl == 6)
    first = count()
    for _ in range(60):                    # at least two refreshes; a busy PC may take longer than 1.2 s
        await asyncio.sleep(0.1)
        if count() >= first + 2:
            break
    assert count() >= first + 2

    unknown = await request(ws, type='nonsense')
    assert not unknown['ok']
    await ws.close()
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0)
    assert wait_until(lambda: hub.service.forwarded[-1] == (('11:22', 'vibration'), 0))


@pytest.mark.asyncio
async def test_api_events_and_scene_with_pawprint(hub):
    url = enable_api(hub)
    allow(hub, DG_A)
    ws, reply = await hello(url, subscribe=['pawprint.button', 'scene.*'])
    scene = {'name': 'Press game', 'steps': [
        {'do': 'set', 'output': DG_A, 'level': 20},
        {'label': 'loop'},
        {'do': 'wait_for', 'event': 'press', 'timeout': 0.3, 'else': 'missed'},
        {'do': 'set', 'output': DG_A, 'level': 60},
        {'do': 'wait_for', 'event': 'signal', 'name': 'done', 'timeout': 3},
        {'do': 'stop'},
        {'label': 'missed'},
        {'do': 'emit', 'name': 'missed'},
        {'do': 'goto', 'to': 'loop', 'times': 5}]}
    started = await request(ws, type='scene.play', scene=scene)
    assert started['ok'] and started['playing']
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 4)

    seen = []

    async def until(topic, check=lambda d: True):
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 3))
            if message.get('type') == 'event':
                seen.append(message['topic'])
                if message['topic'] == topic and check(message['data']):
                    return message['data']
    await until('scene.event', lambda d: d['name'] == 'missed')   # timeout → else branch
    await asyncio.sleep(0.1)   # a press only counts once the scene is waiting for it
    hub.bus.publish('pawprint.button', {'sensor': f'pawprint:{PAW_ADDR}', 'pressed': True})
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 12)
    await request(ws, type='scene.signal', name='done')
    data = await until('scene.state', lambda d: not d['playing'])
    assert data['reason'] == 'finished'
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0   # scene levels released
    assert seen and all(t == 'pawprint.button' or t.startswith('scene.') for t in seen)  # filter honoured
    await ws.close()


@pytest.mark.asyncio
async def test_scene_refuses_outputs_without_permission_and_stops_on_disconnect(hub):
    url = enable_api(hub)
    ws, _ = await hello(url)
    scene = {'steps': [{'do': 'set', 'output': DG_B, 'level': 50}, {'do': 'wait', 'seconds': 30}]}
    refused = await request(ws, type='scene.play', scene=scene)
    assert not refused['ok'] and 'does not allow external control' in refused['error']
    allow(hub, DG_B)
    assert (await request(ws, type='scene.play', scene=scene))['ok']
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('B') == 10)
    await ws.close()
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('B') == 0)
    assert wait_until(lambda: not hub.server.player.playing)


# ---------------------------------------------------------------- OSC
def test_osc_levels_avatar_map_release_and_events(hub):
    allow(hub, DG_A, DG_B)
    listen, reply_port = free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(('127.0.0.1', reply_port))
    receiver.settimeout(3)
    hub.settings.osc_enabled = True
    hub.settings.osc_listen_port = listen
    hub.settings.osc_send_port = reply_port
    hub.settings.osc_avatar_map = {'Tail': DG_B}
    hub.save()
    assert wait_until(lambda: hub.server is not None and hub.server.osc_port == listen)
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    device = hub.ble_manager.managers[OPOSSUM_ADDR]
    out.sendto(encode_message('/bridge/dglab/AABBCCDDEE01/A', 0.5), ('127.0.0.1', listen))
    assert wait_until(lambda: device.level('A') == 10)
    out.sendto(encode_message('/avatar/parameters/Tail', True), ('127.0.0.1', listen))
    assert wait_until(lambda: device.level('B') == 20)
    out.sendto(encode_message('/avatar/parameters/Unmapped', 1.0), ('127.0.0.1', listen))
    out.sendto(encode_message('/bridge/release'), ('127.0.0.1', listen))
    assert wait_until(lambda: device.level('A') == 0 and device.level('B') == 0)
    hub.bus.publish('pawprint.button', {'sensor': f'pawprint:{PAW_ADDR}', 'pressed': True})
    address, args = decode(receiver.recv(1024))[0]
    assert address == '/bridge/pawprint/AABBCCDDEE02/button' and args == [True]
    out.close()
    receiver.close()


# ---------------------------------------------------------------- device managers (fake BLE)
class PawBLE:
    def __init__(self):
        self.is_connected = True
        self.writes = []
        self.handler = None

    async def start_notify(self, char, handler):
        self.handler = handler

    async def stop_notify(self, char):
        pass

    async def write_gatt_char(self, char, data, response=True):
        self.writes.append(bytes(data))

    async def disconnect(self):
        self.is_connected = False


def _manager(device, client, **config):
    import queue
    from pishock_bridge.dglab_connection import DGConnectionManager

    async def connector(address, **kw):
        return client, 'BLE'
    events = queue.Queue()
    manager = DGConnectionManager(events, device, True, connector=connector)
    manager.configure_outputs({'A': False, 'B': False}, 'ws://127.0.0.1:9', None, **config)
    manager.start()
    return manager, events


def test_pawprint_session_through_the_connection_manager():
    client = PawBLE()
    device = RememberedDevice(PAW_ADDR, PAWPRINT, 'Paw')
    manager, events = _manager(device, client, pawprint={'color': 3})
    try:
        assert wait_until(lambda: client.handler is not None)
        assert client.writes[0] == cmd_mode_trigger(3, 40)  # 50 command first (exact presses by default)
        client.handler(None, bytearray((0x5A, 3, 1, 0)))     # phantom press right after the mode change
        time.sleep(0.35)
        client.handler(None, bytearray((0x5A, 3, 1, 0)))     # a real press
        assert manager.sensor_command(cmd_light(6))
        assert wait_until(lambda: cmd_light(6) in client.writes)
        seen = []
        assert wait_until(lambda: (seen.extend(iter_queue(events)) or
                                   ('pawprint', (PAW_ADDR, 'button', {'pressed': True})) in seen))
        assert not any(kind == 'output-frame' for kind, _ in seen)    # a sensor never gets an output writer
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_external_only_channel_runs_the_writer_and_follows_api_levels():
    from pishock_bridge.dglab_output import opossum_b3
    client = PawBLE()
    device = RememberedDevice(OPOSSUM_ADDR, 'Opossum vibration controller (V1)', 'Opossum')
    manager, _events = _manager(device, client, external={'A'})
    try:
        # The first connect clears every level: one set before it is wiped (failed now and then on a busy PC)
        assert wait_until(lambda: manager._driver is not None, timeout=5)
        manager.set_level('A', 'api:1', 10)
        assert wait_until(lambda: opossum_b3(100, 0) in client.writes, timeout=5)
        manager.set_level('A', 'api:1', 0)
        assert wait_until(lambda: client.writes[-1][:1] == b'\xb0' and opossum_b3(0, 0) in
                          client.writes[client.writes.index(opossum_b3(100, 0)):], timeout=5)
        # Taking the permission away clears external levels on that channel
        manager.set_level('A', 'api:1', 10)
        manager.configure_outputs({'A': False, 'B': False}, 'ws://127.0.0.1:9', None, external=set())
        assert wait_until(lambda: manager.sources['A'] == {}, timeout=5)
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def iter_queue(q):
    import queue
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            return items


# ---------------------------------------------------------------- v0.5 additions: HTTP, Civet, gestures, follow
CIVET_ADDR = 'AA:BB:CC:DD:EE:04'


def http(port, method, path, token='secret-token', body=None):
    import http.client
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    conn.request(method, path, body=data, headers=headers)
    response = conn.getresponse()
    payload = json.loads(response.read() or b'{}')
    conn.close()
    return response.status, payload


def test_http_api_status_requests_and_auth(hub):
    hub.settings.http_enabled = True
    hub.settings.http_port = free_port()
    hub.save()
    assert wait_until(lambda: hub.server is not None and hub.server.http_port)
    port = hub.server.http_port
    assert http(port, 'GET', '/v1/status', token='nope')[0] == 401
    assert http(port, 'GET', '/v1/status', token=None)[0] == 401
    status, data = http(port, 'GET', '/v1/status')
    assert status == 200 and any(o['id'] == DG_A for o in data['outputs'])
    status, data = http(port, 'POST', '/v1/output.set', body={'output': DG_A, 'level': 50})
    assert status == 400 and 'Allow external control' in data['error']
    allow(hub, DG_A, SHOCK)
    status, data = http(port, 'POST', '/v1/output.set', body={'output': DG_A, 'level': 50})
    assert status == 200 and data['level'] == 50
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 10
    status, data = http(port, 'POST', '/v1/request', body={'type': 'output.pulse', 'output': SHOCK,
                                                             'intensity': 25, 'seconds': 2})
    assert status == 200 and data['sent'] and hub.service.pulses[-1] == ('11:22', 'shock', 25, 2000)
    assert http(port, 'POST', '/v1/subscribe', body={})[0] == 400
    assert http(port, 'GET', '/v1/output.set')[0] == 405
    status, _ = http(port, 'POST', '/v1/output.release', body={})
    assert status == 200 and hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0


def test_civet_protocol_and_session():
    from pishock_bridge.dglab_civet import CivetSession, cmd_report, cmd_rotate, cmd_zero, parse_pressure
    assert cmd_report() == bytes((0x50, 1, 0xD0)) + bytes(14) and len(cmd_report(False)) == 17
    assert cmd_zero() == bytes.fromhex('66000000000000000000000002') and len(cmd_zero()) == 13
    assert cmd_rotate(3)[10] == 3 and len(cmd_rotate(1)) == 13
    frame = lambda raw: bytes((0xD0, 1)) + bytes(6) + bytes.fromhex(raw) + bytes(7)
    assert parse_pressure(frame('1603')) == 7.9 and parse_pressure(frame('a806')) == 17.04   # protocol examples
    assert parse_pressure(frame('ffff')) == -0.01 and parse_pressure(b'\x51\x00') is None
    events = []
    clock = iter(range(100))
    session = CivetSession(None, lambda k, d: events.append((k, d)), clock=lambda: next(clock) / 10)
    for raw in ('e803', '1004', 'ee02', '2003', '0a03'):
        session.on_notify(None, frame(raw))
    session.on_notify(None, b'\x51\x00')               # not a pressure report: ignored
    # The session only reports time-stamped pressure; detection runs in the hub (civet_detect).
    assert [k for k, _ in events] == ['pressure'] * 5
    assert [(d['kpa'], d['t']) for _k, d in events] == [(10.0, 0.0), (10.4, 0.1), (7.5, 0.2), (8.0, 0.3), (7.78, 0.4)]


def test_pawprint_gestures_reach_scenes_and_osc_ids(hub):
    from pishock_bridge.dglab_pawprint import PawprintSession
    clock = [0.0]
    events = []
    session = PawprintSession(None, lambda k, d: events.append((k, d)), clock=lambda: clock[0], long_press_ms=500)
    # press, release, a second press only after the double window (→ single), then held (→ long)
    for pressed in (1, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 0):
        session.on_notify(None, bytes((0xD0, 1, 0, pressed, 0, 0, 0, 0, 0)))
        clock[0] += 0.1
    assert [d['gesture'] for k, d in events if k == 'gesture'] == ['single', 'long']
    session.configure({'long_press_ms': 1200, 'motion_threshold': 90})
    assert session.long_press_ms == 1200 and session.motion_threshold == 90


@pytest.mark.asyncio
async def test_scene_follow_civet_pressure_and_double_press(hub):
    hub.ble_manager.devices[CIVET_ADDR] = RememberedDevice(CIVET_ADDR, 'DG-LAB Civet edging sensor', 'Civet')
    hub.ble_manager.managers[CIVET_ADDR] = FakeDevice()
    allow(hub, DG_A)
    url = enable_api(hub)
    ws, _ = await hello(url, subscribe=['scene.*'])
    civet = f'civet:{CIVET_ADDR}'
    scene = {'name': 'Edge', 'steps': [
        {'do': 'zero', 'sensor': civet},
        {'do': 'wait_for', 'event': 'double', 'timeout': 3},
        {'do': 'follow', 'sensor': civet, 'output': DG_A, 'seconds': 0.6,
         'in_min': 0, 'in_max': 20, 'out_min': 100, 'out_max': 0},
        {'do': 'wait_for', 'event': 'pressure', 'above': 15, 'timeout': 3, 'else': 'late'},
        {'do': 'emit', 'name': 'edge'},
        {'do': 'wait_for', 'event': 'signal', 'name': 'end', 'timeout': 3},
        {'label': 'late'}]}
    assert (await request(ws, type='scene.play', scene=scene))['ok']
    assert wait_until(lambda: hub.ble_manager.managers[CIVET_ADDR].sent[-1:] == [bytes.fromhex(
        '66000000000000000000000002')])
    await asyncio.sleep(0.1)
    hub.dg_events.put(('device-status', (CIVET_ADDR, 'Connected')))
    hub.dg_events.put(('civet', (CIVET_ADDR, 'pressure', {'kpa': 5.0, 'squeezing': False})))
    hub.pump()
    hub.bus.publish('pawprint.gesture', {'sensor': f'pawprint:{PAW_ADDR}', 'gesture': 'double'})
    # 5 kPa of 0..20 mapped onto 100..0 % → 75 % → level 15
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 15)
    [sensor] = [s for s in hub.describe_sensors() if s['id'] == civet]
    assert sensor['kpa'] == 5.0 and sensor['connected']
    await asyncio.sleep(0.7)       # follow ends, wait_for pressure begins
    hub.dg_events.put(('civet', (CIVET_ADDR, 'pressure', {'kpa': 16.0, 'squeezing': True})))
    hub.pump()
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if message.get('topic') == 'scene.event':
            assert message['data']['name'] == 'edge'
            break
    await request(ws, type='scene.signal', name='end')
    assert wait_until(lambda: not hub.server.player.playing)
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 0
    zero = await request(ws, type='sensor.zero', sensor=civet)
    assert zero['ok']
    await ws.close()


def test_coyote2_through_the_connection_manager_with_swap():
    from pishock_bridge.dglab_output import (OutputOptions, V2_STRENGTH, V2_WAVE_A34, V2_WAVE_B34,
                                             coyote2_strength)
    from pishock_bridge.dglab_patterns import ChannelProfile

    class V2BLE(PawBLE):
        async def write_gatt_char(self, char, data, response=True):
            self.writes.append((char, bytes(data)))

    client = V2BLE()
    device = RememberedDevice('AA:BB:CC:DD:EE:05', 'DG-LAB Coyote e-stim 2.0', 'Coyote 2')
    profile = ChannelProfile(strength=40)
    options = OutputOptions(profiles={'A': profile, 'B': profile}, swap_channels=True)
    manager, _events = _manager(device, client, external={'A'})
    manager.configure_outputs({'A': False, 'B': False}, 'ws://127.0.0.1:9', options, external={'A'})
    try:
        manager.set_level('A', 'api:1', 20)
        assert wait_until(lambda: (V2_STRENGTH, coyote2_strength(40 * 7, 0, swap=True)) in client.writes, 5)
        assert wait_until(lambda: any(c == V2_WAVE_A34 for c, _ in client.writes), 5)   # swapped: A → 0x1505
        assert not any(c == V2_WAVE_B34 for c, _ in client.writes)
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


# ---------------------------------------------------------------- write mode (real Pawprint V1.1, 2026-12-15)
class RefusesAckBLE(PawBLE):
    """Like the real Pawprint on Windows: an acknowledged write to 0x150A is refused."""
    def __init__(self):
        super().__init__()
        self.modes = []

    async def write_gatt_char(self, char, data, response=True):
        self.modes.append(response)
        if response:
            class BleakGATTProtocolError(Exception):
                pass
            raise BleakGATTProtocolError(3, 'GATT Protocol Error: Write Not Permitted')
        await super().write_gatt_char(char, data, response)


def test_pawprint_and_civet_fall_back_to_write_without_response():
    from pishock_bridge.dglab_civet import CivetSession, cmd_report

    async def run(session, client):
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.05)
        session.send(cmd_light(2))
        await asyncio.sleep(1.2)
        client.is_connected = False
        await asyncio.wait_for(task, 3)

    paw = RefusesAckBLE()
    session = PawprintSession(paw, lambda k, d: None)
    asyncio.run(run(session, paw))
    assert paw.writes[0] == cmd_mode_raw(1) and cmd_light(2) in paw.writes   # nothing lost
    assert paw.modes[:3] == [True, False, False] and session.response is False

    civ = RefusesAckBLE()
    civet = CivetSession(civ, lambda k, d: None)
    asyncio.run(run(civet, civ))
    assert civ.writes[0] == cmd_report(True) and civet.response is False


def test_write_mode_comes_from_gatt_properties_when_known():
    from pishock_bridge.dglab_output import write_with_response, CHAR_WRITE

    class Services:
        def __init__(self, props):
            self.props = props

        def get_characteristic(self, uuid):
            assert uuid == CHAR_WRITE
            return type('C', (), {'properties': self.props})()

    client = type('Client', (), {})()
    client.services = Services(['write-without-response'])
    assert write_with_response(client) is False
    client.services = Services(['write'])
    assert write_with_response(client) is True
    assert write_with_response(object()) is True


def test_output_driver_switches_to_write_without_response_when_refused():
    from pishock_bridge.dglab_output import DGOutputDriver, OPOSSUM

    class Limited(RefusesAckBLE):
        async def write_gatt_char(self, char, data, response=True):
            await super().write_gatt_char(char, data, response)
            if len(self.writes) >= 4:
                self.is_connected = False

    client = Limited()
    messages = []
    driver = DGOutputDriver(client, OPOSSUM, messages.append)
    driver.update('A', 10)
    asyncio.run(asyncio.wait_for(driver.run(), 5))
    assert client.writes and client.modes.count(True) == 1     # refused once, never asked again
    assert any('without response' in m for m in messages)


# ---------------------------------------------------------------- Civet: calibration, prolonged test, leak test
def _add_civet(hub):
    hub.ble_manager.devices[CIVET_ADDR] = RememberedDevice(CIVET_ADDR, 'DG-LAB Civet edging sensor', 'Civet')
    hub.ble_manager.managers[CIVET_ADDR] = FakeDevice()
    hub.dg_events.put(('device-status', (CIVET_ADDR, 'Connected')))
    hub.pump()


def _feed(hub, samples):
    for t, kpa in samples:
        hub.dg_events.put(('civet', (CIVET_ADDR, 'pressure', {'kpa': kpa, 't': t})))
        if hub.dg_events.qsize() >= 300:
            hub.pump()
    hub.pump()


def _calibration_samples(run, rest=12.0, clench=8.0, seed=5):
    import random as _r
    rng = _r.Random(seed)
    out, t = [], run.start
    while t <= run.start + run.total_s + 0.5:
        phase = run.prompt(t)['phase']
        out.append((t, rest + rng.gauss(0, 0.05) + (clench if phase.startswith('clench') else 0)))
        t += 0.1
    return out


def test_civet_calibration_makes_detection_relative(hub):
    from pishock_bridge.models import load_settings
    _add_civet(hub)
    with pytest.raises(ValueError, match='Calibrate'):
        hub.civet_start(CIVET_ADDR, 'test', 10)
    events = hub.bus.subscribe()
    hub.civet_start(CIVET_ADDR, 'calibrate')
    with pytest.raises(ValueError, match='already running'):
        hub.civet_start(CIVET_ADDR, 'leak', 10)
    run = hub.civet_runs[CIVET_ADDR][1]
    _feed(hub, _calibration_samples(run))
    seen = []
    while not events.empty():
        topic, data = events.get_nowait()
        if topic == 'civet.calibrate':
            seen.append(data['phase'])
    assert seen[0] == 'rest' and seen[-1] == 'done' and seen.count('rest') == 1
    saved = load_settings(hub.settings_path).civet[CIVET_ADDR]['calibration']
    assert abs(saved['amplitude'] - 8.0) < 0.3 and CIVET_ADDR not in hub.civet_runs
    # Now a 4.5 kPa rise (56 % of the calibrated 8 kPa clench) counts as a squeeze; the fixed
    # 'Squeeze at' threshold no longer applies.
    t0 = run.start + run.total_s + 1
    events = hub.bus.subscribe()
    _feed(hub, [(t0 + i / 10, 12.0 + (4.5 if 20 <= i < 30 else 0)) for i in range(60)])
    topics = [t for t, _ in iter(lambda: events.get_nowait() if not events.empty() else (None, None), (None, None))]
    assert 'civet.squeeze' in topics and 'civet.relax' in topics
    [sensor] = [s for s in hub.describe_sensors() if s['id'] == f'civet:{CIVET_ADDR}']
    assert sensor['calibrated'] and sensor['strength'] is not None and sensor['level'] is not None
    assert hub.sensor_value(f'civet:{CIVET_ADDR}', 'level') is not None


def test_civet_prolonged_test_records_and_recommends(hub, tmp_path):
    from pishock_bridge.civet_detect import load_recording
    _add_civet(hub)
    hub.settings.civet[CIVET_ADDR] = {'calibration': {'rest': 12.0, 'amplitude': 8.0, 'noise': 0.05}}
    hub.save()
    hub.civet_start(CIVET_ADDR, 'test', 5)
    run = hub.civet_runs[CIVET_ADDR][1]
    windows = [(p.t + 0.4, p.t + p.seconds) for p in run.prompts]
    samples = [(run.start + i / 10, 12.0 - i * 0.0005 + (8.0 if any(a <= run.start + i / 10 <= b for a, b in windows)
                                                         else 0.0)) for i in range(5 * 600 + 5)]
    events = hub.bus.subscribe()
    _feed(hub, samples)
    done = [d for t, d in iter(lambda: events.get_nowait() if not events.empty() else (None, None), (None, None))
            if t == 'civet.test' and d.get('phase') == 'done']
    assert done, 'prolonged test did not finish'
    result = done[0]
    assert len(result['rows']) == 6 and result['recommended']['recall'] == 1.0
    loaded, prompts, calibration = load_recording(result['recording'])
    assert len(prompts) == len(run.prompts) and calibration.amplitude == 8.0 and len(loaded) > 2900
    hub.civet_apply(CIVET_ADDR, result['recommended']['sensitivity'], result['recommended']['adaptive'])
    assert hub.settings.civet[CIVET_ADDR]['sensitivity'] == result['recommended']['sensitivity']


def test_civet_leak_test_and_stop_early(hub):
    _add_civet(hub)
    hub.civet_start(CIVET_ADDR, 'leak', 60)
    run = hub.civet_runs[CIVET_ADDR][1]
    _feed(hub, [(run.start + i / 10, 10.0 - i / 10 * 0.002) for i in range(3 * 600)])   # -0.12 kPa/min
    hub.civet_stop(CIVET_ADDR)
    leak = hub.settings.civet[CIVET_ADDR]['leak']
    assert -0.13 < leak['rate_per_min'] < -0.11 and hub.civet_results[CIVET_ADDR]['recording'].endswith('.csv')
    [sensor] = [s for s in hub.describe_sensors() if s['id'] == f'civet:{CIVET_ADDR}']
    assert sensor['idle_leak_per_min'] == leak['rate_per_min']


def test_civet_run_fails_when_readings_stop_and_api_controls(hub):
    _add_civet(hub)
    server = hub.ensure_server(force=True)

    def api(kind, **message):
        return server.call(server.handle('api:9', kind, {'sensor': f'civet:{CIVET_ADDR}', **message})).result(3)

    assert api('sensor.calibrate')['run'] == 'calibrate'
    with pytest.raises(ValueError):
        api('sensor.test', test='prompted', minutes=10)          # already running
    run = hub.civet_runs[CIVET_ADDR][1]
    run.last_sample -= 5                                         # no readings for 5 s
    hub.tick()
    assert CIVET_ADDR not in hub.civet_runs                      # failed and cleared
    api('sensor.test', test='leak', minutes=30)
    assert api('sensor.test', action='cancel')['run'] == 'leak' and CIVET_ADDR not in hub.civet_runs
    assert api('sensor.settings', sensitivity='high', adaptive=False) == {'sensitivity': 'high', 'adaptive': False}


@pytest.mark.asyncio
async def test_scene_calibrates_then_waits_for_a_level(hub):
    _add_civet(hub)
    allow(hub, DG_A)
    server = hub.ensure_server(force=True)
    scene = {'name': 'Cal', 'steps': [
        {'do': 'calibrate', 'sensor': f'civet:{CIVET_ADDR}', 'else': 'failed'},
        {'do': 'wait_for', 'event': 'level', 'above': 60, 'timeout': 20, 'else': 'failed'},
        {'do': 'emit', 'name': 'clenched'}, {'do': 'stop'},
        {'label': 'failed'}, {'do': 'emit', 'name': 'failed'}]}
    events = hub.bus.subscribe()
    server.call(server.player.play(scene)).result(3)
    assert wait_until(lambda: CIVET_ADDR in hub.civet_runs)
    run = hub.civet_runs[CIVET_ADDR][1]
    _feed(hub, _calibration_samples(run))
    await asyncio.sleep(0.3)
    t0 = run.start + run.total_s + 1
    _feed(hub, [(t0 + i / 10, 12.0 + (6.0 if i >= 10 else 0)) for i in range(30)])     # 75 % of the clench
    assert wait_until(lambda: not server.player.playing, 5)
    names = [d['name'] for t, d in iter(lambda: events.get_nowait() if not events.empty() else (None, None),
                                        (None, None)) if t == 'scene.event']
    assert names == ['clenched']



# ---------------------------------------------------------------- hardware-test fixes (2026-12-16)
def test_trigger_mode_command_layout():
    # 0x05, press id 1, on press, no debounce, no parameters, motion id 2 above 40, mapping 0
    assert cmd_mode_trigger(1, 40) == bytes.fromhex('5001' '050100' '00000000' '0201' '0028' '000000' '00')
    assert cmd_mode_trigger(3, None) == bytes.fromhex('5003' '050100') + bytes(12)
    assert len(cmd_mode_trigger()) == 17


def _trigger_session(events, **kw):
    client = PawBLE()
    session = PawprintSession(client, lambda k, d: events.append((k, d)), detection='trigger', **kw)
    return client, session


def _buttons(events):
    return [d['pressed'] for k, d in events if k == 'button']


def test_trigger_mode_phantom_quick_taps_and_ping_splits():
    events = []

    async def scenario():
        client, session = _trigger_session(events, long_press_ms=2000)
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.02)
        first = client.writes[0]
        assert first == cmd_mode_trigger(1, 40)
        client.handler(None, bytes((0x5A, 1, 1, 0)))       # phantom after the mode change
        await asyncio.sleep(0.05)
        client.handler(None, bytes((0x5B, 1, 1)))          # and its release ~1 s later in reality
        await asyncio.sleep(0.4)
        assert _buttons(events) == []
        client.handler(None, bytes((0x5A, 1, 1, 0)))       # a 20 ms quick tap
        await asyncio.sleep(0.02)
        client.handler(None, bytes((0x5B, 1, 1)))
        await asyncio.sleep(0.15)
        assert _buttons(events) == [True, False]
        session._last_ping = session.clock()               # a ping just went out (don't rely on the schedule)
        client.handler(None, bytes((0x5A, 1, 1, 0)))       # a held press...
        await asyncio.sleep(0.05)
        writes_while_held = len(client.writes)
        client.handler(None, bytes((0x5B, 1, 1)))          # ...split by a 50 command: release + press 30 ms
        client.handler(None, bytes((0x5A, 1, 1, 0)))
        await asyncio.sleep(1.3)
        assert _buttons(events) == [True, False, True]      # still one press
        assert len(client.writes) == writes_while_held      # no heartbeat ping while held
        client.handler(None, bytes((0x5B, 1, 1)))
        await asyncio.sleep(1.2)
        assert _buttons(events) == [True, False, True, False]
        assert client.writes.count(first) >= 2              # pings resumed: the same 50 command
        client.is_connected = False
        await asyncio.wait_for(task, 2)
    asyncio.run(scenario())
    assert ('gesture', {'gesture': 'double'}) in events     # the tap and the held press came 0.15 s apart


def test_trigger_mode_heartbeat_battery_once_motion_and_silence(monkeypatch):
    monkeypatch.setattr('pishock_bridge.dglab_pawprint.SILENT_AFTER', 0.4)
    events = []

    async def scenario():
        client, session = _trigger_session(events)
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.02)
        for _ in range(2):
            client.handler(None, bytes((0x51, 1, 3, 80)))
        client.handler(None, bytes((0x5A, 1, 2, 0)))       # motion trigger
        client.handler(None, bytes((0x5B, 1, 2)))
        await asyncio.sleep(0.7)                            # no replies: silent
        client.handler(None, bytes((0x51, 1, 3, 80)))
        await asyncio.sleep(0.05)
        client.is_connected = False
        await asyncio.wait_for(task, 2)
    asyncio.run(scenario())
    kinds = [k for k, _ in events]
    assert kinds.count('status') == 1 and kinds.count('heartbeat') == 3
    assert [d['moving'] for k, d in events if k == 'motion'] == [True, False]
    assert [d['silent'] for k, d in events if k == 'link'] == [True, False]


def test_switching_detection_live_rewrites_the_mode():
    events = []

    async def scenario():
        client, session = _trigger_session(events)
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.02)
        session.configure({'detection': 'raw'})
        await asyncio.sleep(0.2)
        assert cmd_mode_raw(1) in client.writes
        client.is_connected = False
        await asyncio.wait_for(task, 2)
    asyncio.run(scenario())


def test_pishock_stop_requests_need_no_permission(hub):
    url = enable_api(hub)

    async def scenario():
        ws, _ = await hello(url)
        reply = await request(ws, type='pishock.stop', output=SHOCK)
        assert reply['ok'] and reply['stopped'] == {'11:22': True}
        reply = await request(ws, type='pishock.stop')
        assert reply['ok']
        reply = await request(ws, type='pishock.stop', output=DG_A)
        assert not reply['ok'] and 'Only PiShock' in reply['error']
        reply = await request(ws, type='stop.all')
        assert reply['ok']
        await ws.close()
    asyncio.run(scenario())
    assert [uid for uid, _ in hub.service.stops] == ['11:22', None, None]


def test_release_all_external_sends_a_stop(hub):
    hub.release_all_external()
    assert hub.service.stops and hub.service.stops[-1][0] is None
    time.sleep(0.2)    # let the dispatched work finish before the fixture stops the loop


def test_controller_stop_cancels_locally_and_sends_m_e():
    from pishock_bridge.controller import Controller

    class Broker:
        connected = True

        def __init__(self):
            self.stops = []

        async def send_stop(self, shocker):
            self.stops.append(shocker.uid)
            return True
    settings = Settings(devices=[Shocker(1, 2, 'One'), Shocker(3, 4, 'Two')])
    broker, logs = Broker(), []
    controller = Controller(settings, broker, lambda k, m: logs.append(m))
    assert asyncio.run(controller.stop_all('test')) == {'1:2': True, '3:4': True}
    assert broker.stops == ['1:2', '3:4'] and any('STOP sent' in line for line in logs)
    broker.connected = False
    assert asyncio.run(controller.stop(settings.devices[0], 'test')) is False


# ---------------------------------------------------------------- AI-written scenes
def test_scene_ai_brief_extract_and_checks(hub):
    from pishock_bridge.hub.scene_ai import SceneAIError, extract, instructions, problems
    allow(hub, DG_A)
    brief = instructions(hub)
    assert DG_A in brief and f'{DG_B}' in brief and 'NOT allowed' in brief and f'pawprint:{PAW_ADDR}' in brief
    one = {'name': 'x', 'steps': [{'do': 'wait', 'seconds': 1}]}
    assert extract(json.dumps(one)) == [one]
    assert extract('Sure!\n```json\n' + json.dumps({'scenes': [one, one]}) + '\n```\nEnjoy') == [one, one]
    assert extract('here: ' + json.dumps([one]) + ' done') == [one]
    with pytest.raises(SceneAIError):
        extract('I cannot do that.')
    assert problems(hub, {'steps': [{'do': 'set', 'output': DG_A, 'level': 30}]}) == []
    issues = problems(hub, {'steps': [{'do': 'set', 'output': DG_B, 'level': 30},
                                      {'do': 'set', 'output': 'dglab:11:22:33:44:55:66:A', 'level': 5}]})
    assert any('not allowed' in i for i in issues) and any('not one of the listed' in i for i in issues)
    assert problems(hub, {'steps': [{'do': 'goto', 'to': 'nowhere'}]})


def test_scene_ai_sends_problems_back_until_fixed(hub):
    from pishock_bridge.hub.scene_ai import SceneAIError, write_scenes
    allow(hub, DG_A)
    bad = {'name': 'Warm-up', 'steps': [{'do': 'set', 'output': DG_B, 'level': 30}]}
    good = [{'name': f'Warm-up {i}', 'steps': [{'do': 'ramp', 'output': DG_A, 'to': 20 + i * 5, 'seconds': 60},
                                                {'do': 'wait', 'min': 5, 'max': 20}]} for i in range(3)]
    replies = iter([json.dumps(bad), '```json\n' + json.dumps({'scenes': good}) + '\n```'])
    seen = []

    def complete(messages):
        seen.append(messages)
        return next(replies)
    progress = []
    scenes = write_scenes(hub, 'three warm-ups', complete, progress=progress.append)
    assert scenes == good and len(seen) == 2
    feedback = seen[1][-1]['content']
    assert 'not allowed' in feedback and seen[1][0]['role'] == 'system' and DG_A in seen[1][0]['content']
    assert any('problems' in p for p in progress)
    with pytest.raises(SceneAIError, match='No valid scene after 3 tries'):
        write_scenes(hub, 'x', lambda m: 'no json here')
    with pytest.raises(SceneAIError, match='Describe'):
        write_scenes(hub, '  ', lambda m: '')


def test_scene_steps_in_plain_words():
    from pishock_bridge.hub.scene_ai import describe_steps
    scene = {'steps': [{'label': 'top'}, {'do': 'set', 'output': DG_A, 'level': 30},
                       {'do': 'ramp', 'output': DG_A, 'to': 60, 'seconds': 10},
                       {'do': 'wait', 'min': 3, 'max': 9},
                       {'do': 'wait_for', 'event': 'press', 'timeout': 5, 'else': 'top'},
                       {'do': 'goto', 'to': 'top', 'times': 3}]}
    lines = describe_steps(scene, {DG_A: 'Opossum / channel A'})
    assert lines == ['1. [top] — label “top” —', '2. Opossum / channel A → 30 %',
                     '3. Opossum / channel A → 60 % over 10 s', '4. Wait 3–9 s (random)',
                     '5. Wait for press (max 5 s, else → top)', '6. Go to “top” (3×)']


# ---------------------------------------------------------------- Pawprint tilt (from the angles)
def test_pawprint_tilt_from_angles_with_hysteresis_and_wraparound():
    from pishock_bridge.dglab_pawprint import PawprintSession
    clock = [0.0]
    events = []
    session = PawprintSession(None, lambda k, d: events.append((k, d)), clock=lambda: clock[0],
                              detection='raw', tilt_threshold=30, tilt_reference=(0, 0, 120))

    def feed(x, y, z, frames=1):
        for _ in range(frames):
            session.on_notify(None, bytes((0xD0, 1, 0, 0, 0, x & 0xFF, y & 0xFF, z & 0xFF, 0)))
            clock[0] += 0.1
    feed(0, 0, 120, 5)
    feed(40, 0, 120, 1)              # a 0.1 s wobble: no event
    feed(0, 0, 120, 3)
    feed(35, 0, 120, 4)              # tilted for 0.3 s+
    feed(25, 0, 120, 5)              # 25 > 70 % of 30: still tilted (hysteresis)
    feed(10, 0, 120, 4)              # back upright
    feed(0, 0, -120, 4)              # z from 120 to -120 is only 16 apart (wraps around): upright
    tilts = [d for k, d in events if k == 'tilt']
    assert [t['tilted'] for t in tilts] == [True, False]
    assert tilts[0]['amount'] == 35 and session.tilt_amount == 16
    raw = [d for k, d in events if k == 'raw']
    assert raw[-1]['tilt'] == 16
    session.configure({'tilt_reference': [10, 0, 120], 'tilt_threshold': 50})
    assert session.tilt_reference == (10, 0, 120) and session.tilt_threshold == 50


@pytest.mark.asyncio
async def test_upright_position_and_scene_waits_for_tilt(hub):
    from pishock_bridge.models import load_settings
    hub.dg_events.put(('device-status', (PAW_ADDR, 'Connected')))
    hub.dg_events.put(('pawprint', (PAW_ADDR, 'raw', {'pressed': False, 'acceleration': 3, 'angle': [5, -10, 120],
                                                     'voltage': 0.0, 'sequence': 1, 'tilt': 0})))
    hub.pump()
    assert hub.pawprint_set_upright(PAW_ADDR) == [5, -10, 120]
    assert load_settings(hub.settings_path).pawprint[PAW_ADDR]['tilt_reference'] == [5, -10, 120]
    assert hub.sensor_value(f'pawprint:{PAW_ADDR}', 'tilt') == 0
    allow(hub, DG_A)
    server = hub.ensure_server(force=True)
    scene = {'steps': [{'do': 'wait_for', 'event': 'tilt', 'timeout': 5, 'else': 'no'},
                       {'do': 'set', 'output': DG_A, 'level': 40},
                       {'do': 'wait_for', 'event': 'upright', 'timeout': 5}, {'label': 'no'}]}
    server.call(server.player.play(scene)).result(3)
    await asyncio.sleep(0.2)
    hub.dg_events.put(('pawprint', (PAW_ADDR, 'tilt', {'tilted': True, 'amount': 40, 'percent': 31})))
    hub.pump()
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level('A') == 8)
    hub.dg_events.put(('pawprint', (PAW_ADDR, 'tilt', {'tilted': False, 'amount': 5, 'percent': 4})))
    hub.pump()
    assert wait_until(lambda: not server.player.playing)


def test_a_quick_double_tap_stays_two_presses_unless_a_ping_just_went_out():
    """Diara's first fast B1 double tap became a stop: the bridge saw one 0.25 s press. Every release within
    1 s of a heartbeat ping waited 60 ms for a re-press, and the second tap was merged into the first. Only a
    release right after a ping can be the ping's split now."""
    import pishock_bridge.dglab_pawprint as dp
    events = []

    async def scenario():
        client, session = _trigger_session(events, long_press_ms=2000)
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.6)                            # past the mode-change phantom window
        session._last_ping = session.clock() - 0.5          # a ping half a second ago: the old rule merged
        client.handler(None, bytes((0x5A, 1, 1, 0)))       # tap 1
        await asyncio.sleep(0.04)
        client.handler(None, bytes((0x5B, 1, 1)))
        await asyncio.sleep(0.03)                           # 30 ms later: tap 2
        client.handler(None, bytes((0x5A, 1, 1, 0)))
        await asyncio.sleep(0.04)
        client.handler(None, bytes((0x5B, 1, 1)))
        await asyncio.sleep(0.2)
        assert _buttons(events) == [True, False, True, False]
        events.clear()
        session._last_ping = session.clock()                # a ping just went out: release + re-press is its split
        client.handler(None, bytes((0x5A, 1, 1, 0)))
        await asyncio.sleep(0.04)
        client.handler(None, bytes((0x5B, 1, 1)))
        # no sleep here: on a busy Windows 30 ms can become more than REARM_GAP, and then it IS two presses
        client.handler(None, bytes((0x5A, 1, 1, 0)))
        await asyncio.sleep(dp.REARM_GAP + 0.1)
        assert _buttons(events) == [True]
        client.is_connected = False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())


def test_a_rearm_timer_that_fires_early_still_waits_the_full_gap(monkeypatch):
    """Windows: asyncio may run a timer up to one 15.6 ms clock tick early. The merge window must still
    be REARM_GAP long, measured with perf_counter."""
    import pishock_bridge.dglab_pawprint as dp
    events = []

    async def scenario():
        client, session = _trigger_session(events, long_press_ms=2000)
        task = asyncio.create_task(session.run())
        await asyncio.sleep(0.6)                            # past the mode-change phantom window
        loop = asyncio.get_running_loop()
        real_call_later = loop.call_later
        def early(delay, cb, *a):                           # only the release timer fires early
            if getattr(cb, "__name__", "") == "_deferred_release":
                delay = max(0.0, delay - 0.03)
            return real_call_later(delay, cb, *a)
        monkeypatch.setattr(loop, "call_later", early)
        client.handler(None, bytes((0x5A, 1, 1, 0)))
        session._last_ping = session.clock()
        client.handler(None, bytes((0x5B, 1, 1)))
        await asyncio.sleep(dp.REARM_GAP - 0.015)           # the timer has fired (early) by now...
        client.handler(None, bytes((0x5A, 1, 1, 0)))       # ...but the re-press is inside the gap
        await asyncio.sleep(0.2)
        assert _buttons(events) == [True]                   # one press, not press-release-press
        client.is_connected = False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_enable_api_moves_on_when_its_port_was_taken(hub):
    """The test helper itself: another program holding the picked port must not fail the tests."""
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(('127.0.0.1', 0))
    blocker.listen()
    try:
        hub.settings.api_port = blocker.getsockname()[1]
        url = enable_api(hub)
        assert not url.endswith(f':{blocker.getsockname()[1]}')
        ws, reply = await hello(url)
        assert reply['ok']
        await ws.close()
    finally:
        blocker.close()


def test_a_device_set_not_to_connect_by_itself_connects_only_on_reconnect():
    # Found on a 3-place Bluetooth adapter: an unused, remembered Opossum kept retrying and pushed out B1/B2.
    import queue
    from pishock_bridge.dglab_connection import DGConnectionManager
    client = PawBLE()
    tries = []

    async def connector(address, **kw):
        tries.append(address)
        return client, 'BLE'
    manager = DGConnectionManager(queue.Queue(), RememberedDevice(PAW_ADDR, PAWPRINT, 'Paw'), False,
                                  connector=connector, retry_seconds=0.05)
    manager.configure_outputs({'A': False, 'B': False}, 'ws://127.0.0.1:9', None)
    manager.start()
    try:
        time.sleep(0.4)
        assert tries == []                                  # not by itself
        manager.reconnect()
        assert wait_until(lambda: len(tries) == 1)          # but when asked
        time.sleep(0.3)
        assert len(tries) == 1
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)


def test_the_choice_of_devices_that_connect_by_themselves_reaches_each_manager():
    import queue
    from pishock_bridge.dglab_connection import DGMultiConnectionManager
    opossum = RememberedDevice('AA:BB:CC:DD:EE:01', 'Opossum vibration controller (V1)', 'Opossum')
    box = RememberedDevice('AA:BB:CC:DD:EE:02', 'DG-LAB Coyote e-stim 3.0', 'Powerbox')

    class FakeManager:
        def __init__(self, events, remembered, auto_connect):
            self.auto_connect, self.calls = auto_connect, []
        def start(self): pass
        def set_auto_connect(self, value): self.calls.append(value)
        def shutdown(self): pass
    multi = DGMultiConnectionManager(queue.Queue(), [opossum, box], manager_factory=FakeManager)
    multi.set_manual(['aa:bb:cc:dd:ee:01'])                        # before start: applied directly
    assert multi.managers[opossum.address].auto_connect is False and multi.managers[box.address].auto_connect
    multi.start()
    multi.set_auto_connect(True)                                    # the global switch keeps the choice
    assert multi.managers[opossum.address].calls[-1] is False and multi.managers[box.address].calls[-1] is True
    multi.set_device_auto(opossum.address, True)
    assert multi.managers[opossum.address].calls[-1] is True and multi.manual == set()


def test_the_list_of_devices_that_dont_connect_by_themselves_is_checked():
    from pishock_bridge.models import Settings
    Settings(dglab_manual=['AA:BB:CC:DD:EE:01']).validate()
    with pytest.raises(ValueError):
        Settings(dglab_manual=['not an address']).validate()



def test_a_session_channel_keeps_the_sessions_level_but_no_other_external_one():
    # Found in a test session: the Powerbox showed 5 % and never fired, because session levels were dropped
    # unless "Allow external control" was ticked. A session now has its own permission on its own channels.
    from pishock_bridge.dglab_output import opossum_b3
    client = PawBLE()
    device = RememberedDevice(OPOSSUM_ADDR, 'Opossum vibration controller (V1)', 'Opossum')
    manager, _events = _manager(device, client, session={'A'})
    try:
        manager.set_level('A', 'session', 10)
        manager.set_level('A', 'api:1', 20)
        assert wait_until(lambda: opossum_b3(100, 0) in client.writes, timeout=5)    # the writer runs
        assert wait_until(lambda: manager.sources['A'] == {'session': 10}, timeout=5)  # API isn't allowed
        manager.configure_outputs({'A': False, 'B': False}, 'ws://127.0.0.1:9', None, session=set())
        assert wait_until(lambda: manager.sources['A'] == {}, timeout=5)               # ends with the session
    finally:
        manager.shutdown()
        manager.thread.join(timeout=3)



def test_a_session_may_pulse_its_own_pishock_mode_only_while_it_runs():
    from pishock_bridge.controller import Controller
    settings = Settings(devices=[Shocker(11, 22, "Collar")])
    controller = Controller(settings, None, lambda *a: None)
    assert not controller.allowed("11:22", "shock")
    controller.session_keys = {"11:22:shock"}
    assert controller.allowed("11:22", "shock") and not controller.allowed("11:22", "vibration")
    controller.session_keys = set()
    assert not controller.allowed("11:22", "shock")
