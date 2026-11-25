"""Regression coverage: editable preset waveforms and compatibility with saved files."""
from dataclasses import replace
import json
import pytest
from pishock_bridge.dglab_patterns import (
    ChannelProfile, envelope, editable_points, make_editable, INTERPOLATIONS,
    samples_for_frame,
)


def test_previous_custom_files_still_use_step_behavior():
    p = ChannelProfile.parse({'pattern':'Custom', 'period':1.0, 'custom':'0,100'})
    assert p.interpolation == 'Step'
    assert [envelope(p, t) for t in (0, .125, .375, .5, .75)] == [0,0,0,100,100]


def test_custom_interpolation_is_used_in_actual_ble_samples():
    base = ChannelProfile(pattern='Custom', custom='0,100', period=.2, amplitude=100)
    linear = replace(base, interpolation='Linear')
    sine = replace(base, interpolation='Sine')
    assert samples_for_frame(linear, 0) == (0, 25, 50, 75)
    assert samples_for_frame(sine, 0) == (0, 15, 50, 85)
    assert envelope(sine, .2) == 0  # seamless repetition boundary
    assert all(0 <= envelope(sine, i*.001) <= 100 for i in range(200))


def test_preset_sine_conversion_is_editable_and_preserves_shape():
    p = ChannelProfile(pattern='Sine', period=2, amplitude=75)
    q = make_editable(p)
    assert q.pattern == 'Custom' and q.interpolation == 'Sine'
    assert len(q.custom_values()) == 16
    assert editable_points(p) == q.custom_values()
    assert [envelope(q, t) for t in (0, .5, 1, 1.5)] == [0,38,75,38]
    assert max(abs(envelope(q, i*.025)-envelope(p, i*.025)) for i in range(80)) <= 3


def test_interpolation_persists_and_validates():
    for name in INTERPOLATIONS:
        p = ChannelProfile(pattern='Custom', custom='0,25,100,50', interpolation=name)
        assert ChannelProfile.parse(json.loads(json.dumps(p.serialize()))) == p
    with pytest.raises(ValueError):
        ChannelProfile(interpolation='cubic unknown').validate()
    with pytest.raises(ValueError):
        make_editable(ChannelProfile(pattern='Audio Clip'))
