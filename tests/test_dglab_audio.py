"""An MP3/WAV is amplitude input, not raw Coyote carrier or decoded audio playback."""
import base64
import json
import math
import wave
from pathlib import Path

import pytest
from pishock_bridge.dglab_audio import import_audio_file
from pishock_bridge.dglab_patterns import ChannelProfile, envelope, samples_for_frame, preview_samples
from pishock_bridge.dglab_output import coyote3_b0_channel_profiles, opossum_b0


def sample_wav(path: Path):
    rate = 16000
    with wave.open(str(path),'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        # Four 25ms chunks, 0, 0.25, 0.5, 1.0 amplitude of 440 Hz.
        data = bytearray()
        for i, amp in enumerate((0, .25, .5, 1)):
            for s in range(400):
                value = round(25000 * amp * math.sin(2*math.pi*440*s/rate))
                data.extend(int(value).to_bytes(2, 'little', signed=True))
        wav.writeframes(data)


def test_audio_wav_conversion_preserves_25ms_intensity_and_loops(tmp_path):
    f = tmp_path / 'Pattern.wav'
    sample_wav(f)
    imported = import_audio_file(f, ChannelProfile(amplitude=70, frequency=110, strength=35))
    assert imported.pattern == 'Audio Clip'
    assert imported.audio_name == 'Pattern.wav'
    assert imported.duration_seconds() == pytest.approx(.1)
    assert imported.frequency == 110 and imported.strength == 35
    assert all(abs(a-b) <= 2 for a,b in zip(imported.audio_values(), (0,25,50,100)))
    assert samples_for_frame(imported,0) == tuple(round(a*70/100) for a in imported.audio_values())
    assert samples_for_frame(imported,1) == samples_for_frame(imported,0)
    assert envelope(imported,.05) == pytest.approx(35,abs=2)
    packet = coyote3_b0_channel_profiles(20, 0, profile_a=imported,
                 profile_b=ChannelProfile(), frame_index=0)
    assert packet[8:12] == bytes(samples_for_frame(imported,0))
    assert packet[16:20] == bytes(4)
    payload = json.loads(json.dumps(imported.serialize()))
    assert ChannelProfile.parse(payload) == imported
    assert len(preview_samples(imported,10)) == 10


def test_audio_decode_rejects_invalid_or_oversize():
    with pytest.raises(ValueError):
        ChannelProfile(pattern='Audio Clip').validate()
    with pytest.raises(ValueError):
        ChannelProfile(pattern='Audio Clip',audio_data='%%%').validate()
    with pytest.raises(ValueError):
        ChannelProfile(pattern='Audio Clip',audio_data=base64.b64encode(bytes([101,0])).decode()).validate()


def test_audio_input_rejects_silence_and_unsupported_extension(tmp_path):
    p=tmp_path/'silent.wav'
    with wave.open(str(p),'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000)
        wav.writeframes(bytes(3200))
    with pytest.raises(ValueError,match='no measurable'):
        import_audio_file(p)
    with pytest.raises(ValueError,match='Supported'):
        import_audio_file(tmp_path/'example.txt')
