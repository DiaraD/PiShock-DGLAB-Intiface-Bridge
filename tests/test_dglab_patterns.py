"""Regression tests for independently configurable and visible DG-LAB envelopes."""
import asyncio
import json
import queue
import pytest

from pishock_bridge.dglab_patterns import ChannelProfile, samples_for_frame, preview_samples
from pishock_bridge.dglab_output import (opossum_b3,
    OPOSSUM, COYOTE3, OutputOptions, DGOutputDriver, coyote3_b0_channel_profiles,
    opossum_b0, CHAR_WRITE)
from pishock_bridge.models import Settings, save_settings, load_settings
from pishock_bridge.dglab_connection import DGMultiConnectionManager, RememberedDevice


class FakeBLE:
    def __init__(self, maxwrites=14):
        self.is_connected = True
        self.writes = []
        self.maxwrites = maxwrites
    async def start_notify(self, *args): pass
    async def stop_notify(self, *args): pass
    async def write_gatt_char(self, uuid, payload, response=True):
        self.writes.append(bytes(payload))
        if len(self.writes) >= self.maxwrites:
            self.is_connected = False


def test_pattern_samples_and_preview_match_exact_frame_start():
    for name in ('Steady', 'Pulse', 'Sine', 'Ramp', 'Triangle', 'Custom'):
        p = ChannelProfile(pattern=name, period=1.0, amplitude=80)
        p.validate()
        first = samples_for_frame(p, 0)
        assert len(first) == 4 and all(0 <= x <= 80 for x in first)
        assert preview_samples(p, 100)[0] == first[0]
    assert samples_for_frame(ChannelProfile(pattern='Steady', amplitude=100), 0) == (100,) * 4
    assert samples_for_frame(ChannelProfile(pattern='Pulse', amplitude=70, period=.4), 1) == (70,) * 4
    assert samples_for_frame(ChannelProfile(pattern='Pulse', amplitude=70, period=.4), 2) == (0,) * 4


def test_custom_independent_a_b_packets():
    pa = ChannelProfile(pattern='Pulse', period=.4, amplitude=80, frequency=30, strength=12)
    pb = ChannelProfile(pattern='Steady', amplitude=20, frequency=120, strength=40)
    a = coyote3_b0_channel_profiles(10, 20, profile_a=pa, profile_b=pb,
                                     frame_index=0, set_strength=True)
    assert len(a) == 20
    assert a[2:4] == bytes((6, 40))
    assert a[4:8] == bytes([30]*4)
    assert a[8:12] == bytes([80]*4)
    assert a[12:16] == bytes([120]*4)
    assert a[16:20] == bytes([20]*4)
    b = coyote3_b0_channel_profiles(10,20,profile_a=pa,profile_b=pb,
                                    frame_index=1,set_strength=False)
    assert b[8:12] == bytes([80]*4)
    c = coyote3_b0_channel_profiles(10,20,profile_a=pa,profile_b=pb,
                                    frame_index=2,set_strength=False)
    assert c[8:12] == bytes([0]*4) and c[16:20] == bytes([20]*4)


def test_opossum_packet_custom_samples():
    assert opossum_b0((0, 50, 100, 0), (100, 50, 0, 100))[8:12] == bytes((0,50,100,0))
    assert opossum_b0((0, 50, 100, 0), (100, 50, 0, 100))[16:20] == bytes((100,50,0,100))
    with pytest.raises(ValueError): opossum_b0((1,2), (0,0,0,0))


@pytest.mark.asyncio
async def test_coyote_live_writer_respects_both_profiles_and_reports_actual_writes():
    ble = FakeBLE(maxwrites=7)
    frames = []
    pa = ChannelProfile(pattern='Steady', amplitude=60, frequency=75, strength=20)
    pb = ChannelProfile(pattern='Steady', amplitude=95, frequency=140, strength=80)
    driver = DGOutputDriver(ble, COYOTE3, lambda _:None,
        OutputOptions(profiles={'A': pa, 'B': pb}), on_frame=frames.append)
    driver.update('A', 10)
    driver.update('B', 16)
    await driver.run()
    first = ble.writes[0]
    assert first[2] == 10 and first[3] == 64
    assert first[4:8] == bytes([75]*4)
    assert first[8:12] == bytes([60]*4)
    assert first[12:16] == bytes([140]*4)
    assert first[16:20] == bytes([95]*4)
    assert frames[0]['A']['level'] == 50 and frames[0]['B']['level'] == 80
    assert frames[0]['A']['samples'] == (60,)*4


@pytest.mark.asyncio
async def test_opossum_pattern_stream_changes_packets_over_time():
    ble = FakeBLE(maxwrites=9)
    driver = DGOutputDriver(ble, OPOSSUM, lambda _:None,
        OutputOptions(profiles={'A':ChannelProfile(pattern='Pulse',period=.4),
                                'B':ChannelProfile(pattern='Steady',amplitude=40)}))
    driver.update('A', 20)
    driver.update('B', 10)
    await driver.run()
    frames = [w for w in ble.writes if w[0]==0xB0]
    assert frames[0][8:12] == bytes([100]*4)
    assert frames[1][8:12] == bytes([100]*4)
    assert frames[2][8:12] == bytes([0]*4)
    # v0.3.0: the input level is carried by B3 only (B=10/20 -> 100/200); the
    # 25 ms slots carry the pattern shape (Steady at 40%), so level is applied once.
    assert [w for w in ble.writes if w[0] == 0xB3][0] == opossum_b3(200, 100)
    assert all(fr[16:20] == bytes([40]*4) for fr in frames)


def test_profiles_persist_by_bluetooth_device_and_channel(tmp_path):
    s = Settings()
    a, b = 'AA:BB:CC:DD:EE:01','AA:BB:CC:DD:EE:02'
    s.dglab_patterns = {a: {'A':ChannelProfile(pattern='Triangle',amplitude=40).serialize(),
                             'B':ChannelProfile(pattern='Custom',custom='0,100,0').serialize()},
                        b: {'A':ChannelProfile(pattern='Sine',amplitude=15).serialize()}}
    save_settings(s, tmp_path/'settings.json')
    restored = load_settings(tmp_path/'settings.json')
    assert restored.dglab_patterns[a]['A']['pattern'] == 'Triangle'
    assert restored.dglab_patterns[b]['A']['amplitude'] == 15
    assert restored.dglab_patterns[a]['B']['custom'] == '0,100,0'
    with pytest.raises(ValueError): ChannelProfile(pattern='Custom', custom='0,101').validate()
    with pytest.raises(ValueError): ChannelProfile(period=.01).validate()


def test_multi_manager_passes_own_waveforms_to_each_physical_device():
    class FakeManager:
        def __init__(self, events, remembered, auto_connect):
            self.received = None
        def configure_outputs(self, enabled, url, options):
            self.received = (enabled, options)
    a = RememberedDevice('AA:BB:CC:DD:EE:01', OPOSSUM, 'First')
    b = RememberedDevice('AA:BB:CC:DD:EE:02', COYOTE3, 'Second')
    multi = DGMultiConnectionManager(queue.Queue(), [a,b], auto_connect=False,
                                     manager_factory=FakeManager)
    opt_a = OutputOptions(profiles={'A':ChannelProfile(pattern='Pulse')})
    opt_b = OutputOptions(profiles={'A':ChannelProfile(pattern='Sine')})
    multi.configure_outputs({a.address:{'A':True},b.address:{'B':True}}, 'ws://127.0.0.1:54817',
                            {a.address:opt_a,b.address:opt_b})
    assert multi.managers[a.address].received == ({'A':True}, opt_a)
    assert multi.managers[b.address].received == ({'B':True}, opt_b)


def test_additional_envelopes_are_bounded_and_distinct():
    from pishock_bridge.dglab_patterns import PATTERNS, envelope
    for pattern in ('Breathing', 'Heartbeat', 'Stutter', 'Steps'):
        assert pattern in PATTERNS
        p = ChannelProfile(pattern=pattern, amplitude=70, period=2.0)
        p.validate()
        series = [envelope(p, i * .025) for i in range(80)]
        assert all(0 <= n <= 70 for n in series)
        assert len(set(series)) >= 2
    assert ChannelProfile(pattern='Heartbeat').validate() is None


def test_graph_point_helpers_clamp_and_limit():
    from pishock_bridge.dglab_patterns import (move_custom_point,
        add_custom_point, remove_custom_point)
    x = (0,25,50,100)
    assert move_custom_point(x, 2, 125) == (0,25,100,100)
    assert move_custom_point(x, 1, -9) == (0,0,50,100)
    assert add_custom_point(x, 2, 35) == (0,25,35,50,100)
    assert remove_custom_point(x, 1) == (0,50,100)
    with pytest.raises(ValueError):
        remove_custom_point((20, 40), 1)
    with pytest.raises(ValueError):
        add_custom_point(tuple(range(100)), 10, 55)


def test_new_identical_models_still_have_different_virtual_addresses():
    from pishock_bridge.dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
    for kind, model in ((OPOSSUM, ('L', 'Ambi')), (COYOTE3, ('W', 'Domi'))):
        assert VIRTUAL_MODELS[kind]['A'] == VIRTUAL_MODELS[kind]['B'] == model
        assert dg_virtual_address('AA:BB:CC:DD:EE:FF','A') != dg_virtual_address('AA:BB:CC:DD:EE:FF','B')


def test_pattern_variants_serialize_and_reload():
    import json
    for pattern in ('Breathing', 'Heartbeat', 'Stutter', 'Steps'):
        p = ChannelProfile(pattern=pattern, period=3.0, amplitude=55)
        restored = ChannelProfile.parse(json.loads(json.dumps(p.serialize())))
        assert p == restored
