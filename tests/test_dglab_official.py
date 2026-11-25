"""Official DG-LAB waveforms, per-slot Coyote frequencies and Custom steps."""
import pytest

from pishock_bridge import dglab_official
from pishock_bridge.dglab_patterns import (ChannelProfile, OFFICIAL, official_for, envelope, frequency_at,
                                           samples_for_frame, frequencies_for_frame, make_editable,
                                           resize_steps, replace_pattern, pattern_label, MAX_STEPS)
from pishock_bridge.dglab_output import coyote3_b0_channel_profiles, DGOutputDriver, OPOSSUM, OutputOptions, opossum_b0


def test_all_official_waveforms_load_in_dglab_order():
    coyote, opossum = official_for('coyote'), official_for('opossum')
    assert len(coyote) == 24 and len(opossum) == 20
    assert [w.name_cn for w in coyote[8:12]] == ['呼吸', '潮汐', '连击', '快速按捏']
    assert [w.name_cn for w in coyote[-2:]] == ['挑逗1', '挑逗2']
    for wave in OFFICIAL.values():
        assert len(wave.frequencies) == len(wave.intensities) == wave.frames * 4
        assert all(10 <= f <= 240 for f in wave.frequencies)
        assert all(0 <= i <= 100 for i in wave.intensities)
    assert pattern_label('dg:TEASE_1') == 'Tease 1'


@pytest.mark.parametrize('key, raw', [(f'dg:{k}', frames) for k, _e, _c, frames in dglab_official.COYOTE])
def test_coyote_packets_reproduce_official_frames_exactly(key, raw):
    profile = ChannelProfile(pattern=key, amplitude=100, strength=40)
    off = ChannelProfile()
    for index, frame in enumerate(raw * 2):  # second loop checks wrap-around
        packet = coyote3_b0_channel_profiles(20, 0, profile_a=profile, profile_b=off, frame_index=index)
        assert packet[4:12] == bytes.fromhex(frame), (key, index)


def test_amplitude_scales_official_intensity_not_frequency():
    profile = ChannelProfile(pattern='dg:BREATHING', amplitude=50)
    assert samples_for_frame(profile, 5) == (50, 50, 50, 50)      # raw 0x64 = 100
    assert frequencies_for_frame(profile, 5) == (10, 10, 10, 10)
    assert profile.duration_seconds() == pytest.approx(1.2)
    assert profile.has_own_frequencies()


def test_official_waveform_drives_opossum_intensity_slots():
    class BLE:
        is_connected = True
        writes = []
        async def write_gatt_char(self, char, data, response=True):
            self.writes.append(bytes(data))
            if len(self.writes) >= 3:
                self.is_connected = False
    import asyncio
    ble = BLE()
    driver = DGOutputDriver(ble, OPOSSUM, lambda _: None,
                            OutputOptions(profiles={'A': ChannelProfile(pattern='ovc:PINPOINT')}))
    driver.update('A', 20)
    asyncio.run(driver.run())
    assert ble.writes[1] == opossum_b0((100,) * 4, (0,) * 4)   # first Pinpoint frame 0x64
    assert ble.writes[2] == opossum_b0((100,) * 4, (0,) * 4)


def test_editing_an_official_waveform_keeps_timing_and_frequencies():
    official = ChannelProfile(pattern='dg:BREATHING', strength=33)
    custom = make_editable(official)
    assert custom.pattern == 'Custom' and custom.interpolation == 'Step'
    assert len(custom.custom_values()) == 12 and custom.period == pytest.approx(1.2)
    assert custom.custom_freq_values() == (10,) * 12
    off = ChannelProfile()
    for index in range(30):
        a = coyote3_b0_channel_profiles(20, 0, profile_a=official, profile_b=off, frame_index=index)
        b = coyote3_b0_channel_profiles(20, 0, profile_a=custom, profile_b=off, frame_index=index)
        assert a == b, index  # Breathing frames are uniform, so the conversion is exact


def test_custom_step_frequencies_validate_and_resize():
    profile = ChannelProfile(pattern='Custom', custom='0,50,100,50', custom_freq='10,20,30,40', period=0.4)
    assert frequencies_for_frame(profile, 0) == (10, 10, 10, 10)
    assert frequencies_for_frame(profile, 2) == (30, 30, 30, 30)
    with pytest.raises(ValueError, match='match'):
        ChannelProfile(pattern='Custom', custom='0,50', custom_freq='10,20,30').validate()
    with pytest.raises(ValueError, match='10..240'):
        ChannelProfile(pattern='Custom', custom='0,50', custom_freq='5,20').validate()
    bigger = resize_steps(profile, 8)
    assert bigger.custom_values() == (0, 0, 50, 50, 100, 100, 50, 50)
    assert bigger.custom_freq_values() == (10, 10, 20, 20, 30, 30, 40, 40)
    assert len(resize_steps(profile, 500).custom_values()) == MAX_STEPS
    # Without per-step frequencies the fixed profile frequency is used.
    plain = ChannelProfile(pattern='Custom', custom='0,100', frequency=77)
    assert frequency_at(plain, 0.3) == 77 and not plain.has_own_frequencies()


def test_switching_to_official_and_back_round_trips_through_settings():
    profile = replace_pattern(ChannelProfile(), 'dg:TIDE')
    assert ChannelProfile.parse(profile.serialize()) == profile
    assert replace_pattern(profile, 'Sine').interpolation == 'Sine'
    with pytest.raises(ValueError):
        replace_pattern(profile, 'dg:NOT_A_WAVE')
