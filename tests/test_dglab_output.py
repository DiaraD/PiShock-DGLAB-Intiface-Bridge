"""No hardware accessed: protocol vectors and fake BLE/Intiface integration."""
import asyncio
import json

import pytest
import websockets

from pishock_bridge.dglab_output import (OPOSSUM, COYOTE3, COYOTE2,
    OutputOptions, DGOutputDriver, opossum_b3, opossum_b0, coyote3_b0,
    CHAR_WRITE, CHAR_NOTIFY)
from pishock_bridge.dglab_virtual import dg_virtual_address, dg_virtual_session, VIRTUAL_MODELS
from pishock_bridge.intiface import decode_lovense_command
from pishock_bridge.models import Settings, save_settings, load_settings


def test_opossum_exact_protocol_vectors():
    assert opossum_b3(160, 20) == bytes.fromhex('B3A014')
    assert opossum_b0(25, 50) == bytes.fromhex('B0 00000000000000 19191919 00000000 32323232')
    assert len(opossum_b0(0, 100)) == 20
    with pytest.raises(ValueError): opossum_b0(101, 0)
    with pytest.raises(ValueError): opossum_b3(201, 0)


def test_coyote_v3_exact_protocol_vectors():
    frame = coyote3_b0(10, 20, strength_limit=20, frequency=80,
                       waveform=30, set_strength=True)
    assert frame == bytes.fromhex('B0 0F 0A 14 50505050 1E1E1E1E 50505050 1E1E1E1E')
    assert len(frame) == 20
    neutral = coyote3_b0(0, 0, strength_limit=20, frequency=80,
                         waveform=30, set_strength=False)
    assert neutral[1:4] == b'\x00\x00\x00'
    assert neutral[8:12] == b'\x00' * 4
    assert neutral[16:20] == b'\x00' * 4
    with pytest.raises(ValueError): coyote3_b0(20, 0, strength_limit=201, frequency=80, waveform=30)


def test_v3_per_channel_independence():
    frame = coyote3_b0(20, 0, strength_limit=42, frequency=100,
                       waveform=38, set_strength=True)
    assert frame[2] == 42 and frame[3] == 0
    assert frame[8:12] == bytes([38] * 4)
    assert frame[16:20] == bytes(4)
    assert dg_virtual_address('AA:BB:CC:DD:EE:FF', 'A') != dg_virtual_address('AA:BB:CC:DD:EE:FF','B')
    assert VIRTUAL_MODELS[OPOSSUM]['A'] == VIRTUAL_MODELS[OPOSSUM]['B'] == ('L','Ambi')
    assert VIRTUAL_MODELS[COYOTE3]['A'] == VIRTUAL_MODELS[COYOTE3]['B'] == ('W','Domi')


class MockBLE:
    def __init__(self, limit=10):
        self.is_connected = True
        self.limit = limit
        self.writes = []
        self.notifications = []
        self.stopped = []

    async def start_notify(self, char, handler):
        self.notifications.append((char, handler))

    async def stop_notify(self, char):
        self.stopped.append(char)

    async def write_gatt_char(self, char, value, response=False):
        self.writes.append((char, bytes(value), response))
        if len(self.writes) >= self.limit:
            self.is_connected = False


@pytest.mark.asyncio
async def test_opossum_driver_writes_both_channels():
    ble = MockBLE(limit=4)
    logs = []
    driver = DGOutputDriver(ble, OPOSSUM, logs.append)
    driver.update('A', 10)
    driver.update('B', 20)
    await driver.run()
    assert ble.notifications[0][0] == CHAR_NOTIFY
    assert ble.writes[0] == (CHAR_WRITE, opossum_b3(100, 200), True)
    # v0.3.0: level goes into B3 only; without a profile the slots are a full
    # steady envelope (previously the level was applied a second time here).
    assert ble.writes[1] == (CHAR_WRITE, opossum_b0(100, 100), True)
    assert all(response for _, _, response in ble.writes)


@pytest.mark.asyncio
async def test_coyote_driver_writes_change_then_waveform():
    ble = MockBLE(limit=3)
    driver = DGOutputDriver(ble, COYOTE3, lambda _: None,
                            OutputOptions(20, 80, 30))
    driver.update('A', 10)
    await driver.run()
    assert ble.writes[0][1][0] == 0xB0 and ble.writes[0][1][1] == 0x1F     # number 1: it answers what it gives
    assert ble.writes[1][1][1] == 0
    assert ble.writes[1][1][8:12] == bytes([30] * 4)
    assert ble.writes[1][1][16:20] == bytes(4)


def test_coyote_v2_encoders_follow_the_published_layout():
    from pishock_bridge.dglab_output import (coyote2_strength, coyote2_wave, coyote2_xy, coyote2_wave_char,
                                             decode_v3_frequency, V2_WAVE_A34, V2_WAVE_B34)
    # [1, 9, 20]: steady 100 Hz at 100 us (protocol example); little-endian 3 bytes
    assert coyote2_wave(1, 9, 20) == ((20 << 15) | (9 << 5) | 1).to_bytes(3, 'little') == bytes((0x21, 0x01, 0x0A))
    # Strength: official table puts channel B in bits 21-11 and A in bits 10-0
    assert coyote2_strength(7, 2047) == ((2047 << 11) | 7).to_bytes(3, 'little')
    assert coyote2_strength(7, 2047, swap=True) == ((7 << 11) | 2047).to_bytes(3, 'little')
    with pytest.raises(ValueError):
        coyote2_strength(2048, 0)
    # Official table: PWM_B34 (0x1506) drives A; swapping flips it
    assert coyote2_wave_char('A') == V2_WAVE_B34 and coyote2_wave_char('A', swap=True) == V2_WAVE_A34
    # Recommended split X = sqrt(F/1000)*15, Y = F - X
    assert coyote2_xy(100) == (5, 95) and coyote2_xy(10) == (2, 8) and coyote2_xy(1000) == (15, 985)
    assert [decode_v3_frequency(c) for c in (10, 100, 150, 200, 240)] == [10, 100, 350, 600, 1000]


@pytest.mark.asyncio
async def test_coyote_v2_driver_writes_strength_once_and_waveform_every_frame():
    from pishock_bridge.dglab_output import V2_STRENGTH, V2_WAVE_A34, V2_WAVE_B34, coyote2_strength
    from pishock_bridge.dglab_patterns import ChannelProfile
    ble = MockBLE(limit=6)
    profile = ChannelProfile(pattern='Steady', amplitude=100, frequency=10, strength=50)
    driver = DGOutputDriver(ble, COYOTE2, lambda _: None,
                            OutputOptions(profiles={'A': profile, 'B': profile}))
    driver.update('A', 20)            # full level on A only
    await driver.run()
    assert ble.notifications == []    # V2 has no 0x150B notify characteristic
    chars = [c for c, _v, _r in ble.writes]
    assert chars[0] == V2_STRENGTH and chars.count(V2_STRENGTH) == 1      # strength only on change
    assert ble.writes[0][1] == coyote2_strength(50 * 7, 0)                 # 'Strength at 100 %' x7
    assert set(chars[1:]) == {V2_WAVE_B34}                                 # only channel A pulses
    value = int.from_bytes(ble.writes[1][1], 'little')
    assert value >> 15 == 20 and value & 31 >= 1                           # 100 % → Z = 20 (100 us)
    assert all(response for _c, _v, response in ble.writes)


def test_settings_channel_exposure_persists(tmp_path):
    s = Settings()
    s.dglab_enabled['AA:BB:CC:DD:EE:FF'] = {'A': True, 'B': False}
    s.dglab_coyote_strength = 23
    path = tmp_path / 'settings.json'
    save_settings(s, path)
    restored = load_settings(path)
    assert restored.dglab_enabled['AA:BB:CC:DD:EE:FF'] == {'A': True, 'B': False}
    assert restored.dglab_coyote_strength == 23
    with pytest.raises(ValueError):
        restored.dglab_coyote_frequency = 0
        restored.validate()


@pytest.mark.asyncio
async def test_intiface_receives_distinct_a_b_and_routes_levels():
    inputs = []
    open_sessions = []
    both_ready = asyncio.Event()

    async def fake_intiface(ws):
        hello = json.loads(await ws.recv())
        open_sessions.append(hello)
        if len(open_sessions) == 2:
            both_ready.set()
        await ws.send(b'DeviceType;')
        answer = await ws.recv()
        assert answer[0:1] == b'L'
        await ws.send(b'Vibrate:12;')
        assert await ws.recv() == b'OK;'
        await asyncio.sleep(0.4)

    async with websockets.serve(fake_intiface, '127.0.0.1', 0) as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        def issue(channel, level):
            inputs.append((channel, level))
        t1 = asyncio.create_task(dg_virtual_session(url, 'AA:BB:CC:DD:EE:FF', OPOSSUM,
                                                    'A', issue, lambda _: None))
        t2 = asyncio.create_task(dg_virtual_session(url, 'AA:BB:CC:DD:EE:FF', OPOSSUM,
                                                    'B', issue, lambda _: None))
        try:
            await asyncio.wait_for(both_ready.wait(), 4)
            for _ in range(30):
                if len(inputs) >= 2:
                    break
                await asyncio.sleep(.05)
            assert set(inputs) >= {('A', 12), ('B', 12)}
            assert len({hello['address'] for hello in open_sessions}) == 2
        finally:
            t1.cancel(); t2.cancel()
            await asyncio.gather(t1, t2, return_exceptions=True)

@pytest.mark.asyncio
async def test_connected_multimanager_exposes_channels_without_pishock():
    import queue
    import time
    from pishock_bridge.dglab_connection import DGMultiConnectionManager, RememberedDevice
    accepted = []
    levels_issued = asyncio.Event()

    async def intiface_server(ws):
        hello = json.loads(await ws.recv())
        accepted.append(hello)
        await ws.send(b'DeviceType;')
        assert (await ws.recv()).endswith(b';')
        await ws.send(b'Vibrate:7;')
        assert await ws.recv() == b'OK;'
        levels_issued.set()
        await asyncio.sleep(.8)

    async def connector(_address, **kwargs):
        return MockBLE(limit=500), 'fake BLE'

    async with websockets.serve(intiface_server, '127.0.0.1', 0) as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        dev = RememberedDevice('AA:BB:CC:DD:EE:12', OPOSSUM, 'Opossum Fake')
        events = queue.Queue()
        from pishock_bridge.dglab_connection import DGConnectionManager
        def factory(*args, **kwargs):
            return DGConnectionManager(*args, connector=connector, **kwargs)
        multi = DGMultiConnectionManager(events, [dev], auto_connect=True, manager_factory=factory)
        multi.configure_outputs({dev.address:{'A':True}}, url, OutputOptions())
        multi.start()
        try:
            await asyncio.wait_for(levels_issued.wait(), 8)
            assert len(accepted) == 1
            assert accepted[0]['identifier'] == 'LVSDevice'
            assert accepted[0]['address'] == dg_virtual_address(dev.address, 'A')
        finally:
            multi.shutdown()
            await asyncio.sleep(.4)


def test_the_coyotes_own_limit_is_noticed_and_said_once():
    said, frames, given = [], [], []

    class Coyote(MockBLE):
        limit_b = 30                                  # like Diara's: above it there is nothing at all

        async def write_gatt_char(self, char, value, response=False):
            await super().write_gatt_char(char, value, response)
            if value[1]:
                self.notifications[0][1](None, bytes((0xB1, value[1] >> 4, value[2], value[3] if value[3] <= self.limit_b else 0)))

    async def go():
        ble = Coyote(limit=10_000)
        driver = DGOutputDriver(ble, COYOTE3, said.append, OutputOptions(200, 80, 30), on_frame=frames.append)
        task = asyncio.create_task(driver.run())
        for level in (2, 16, 20, 0):
            driver.update('B', level)
            await asyncio.sleep(1.5)
            given.append(driver.actual[1])
        ble.is_connected = False
        await task
    asyncio.run(go())
    limited = [text for text in said if 'limit' in text]
    assert len(limited) == 1 and 'channel B gives at most 30 of 200' in limited[0]
    assert given == [20, 30, 30, 0]                  # held at the limit instead of silence; off is off
