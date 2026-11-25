"""DG-LAB protocol encoders and continuous BLE output stream.

Wire formats are from dungeonlab-open/dglab-bluetooth-protocol (2026):
- Opossum B3 sets channel intensity; B0 streams 4x25ms samples per channel.
- Coyote V3 B0 combines absolute channel intensities and 4x25ms waveform
  samples for BOTH channels. A non-output stream is valid (all zeros).

This module does not infer reactions from input history or dispatch special
failure commands. The host's latest explicit level is translated into packets.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable
from .dglab_patterns import ChannelProfile, samples_for_frame

CHAR_WRITE = '0000150a-0000-1000-8000-00805f9b34fb'
CHAR_NOTIFY = '0000150b-0000-1000-8000-00805f9b34fb'
TICK_SECONDS = 0.1
OPOSSUM = 'Opossum vibration controller (V1)'
COYOTE3 = 'DG-LAB Coyote e-stim 3.0'
COYOTE2 = 'DG-LAB Coyote e-stim 2.0'


def _range(n: int, minimum: int, maximum: int, label: str) -> int:
    if not isinstance(n, int) or not minimum <= n <= maximum:
        raise ValueError(f'{label} must be {minimum}..{maximum}')
    return n


def opossum_b3(a: int, b: int) -> bytes:
    """Persist 0..200 channel intensities (three-byte B3 write)."""
    return bytes((0xB3, _range(a, 0, 200, 'A'), _range(b, 0, 200, 'B')))


def opossum_b0(a: int | tuple, b: int | tuple) -> bytes:
    """One 100ms frame, A and B each four identical 25ms samples."""
    sample_a = (a,) * 4 if isinstance(a, int) else tuple(a)
    sample_b = (b,) * 4 if isinstance(b, int) else tuple(b)
    if len(sample_a) != 4 or len(sample_b) != 4:
        raise ValueError('Opossum B0 requires four 25ms samples per channel')
    for v in sample_a:
        _range(v, 0, 100, 'A pulse')
    for v in sample_b:
        _range(v, 0, 100, 'B pulse')
    return bytes((0xB0,)) + bytes(7) + bytes(sample_a) + bytes(4) + bytes(sample_b)


def coyote3_b0(a: int, b: int, *, strength_limit: int, frequency: int,
               waveform: int, set_strength: bool = False) -> bytes:
    """20-byte V3 command; absolute hardware intensity plus steady waveform.

    a/b = Intiface levels 0..20. Frequency is an encoded V3 wire frequency
    10..240; waveform is the 0..100 pulse intensity. The hardware manages
    its own persistent soft limits, which this application never modifies.
    """
    _range(a, 0, 20, 'A level')
    _range(b, 0, 20, 'B level')
    _range(strength_limit, 0, 200, 'Coyote strength scale')
    _range(frequency, 10, 240, 'Coyote frequency')
    _range(waveform, 0, 100, 'Coyote waveform intensity')
    actual_a = round(a * strength_limit / 20)
    actual_b = round(b * strength_limit / 20)
    # 0x0F = (A absolute=11)<<2 | (B absolute=11), with sequence 0.
    # Sequence zero does not request B1, per the published protocol.
    mode = 0x0F if set_strength else 0x00
    return bytes([0xB0, mode, actual_a if set_strength else 0,
                  actual_b if set_strength else 0]) + (bytes([frequency]) * 4) + \
           (bytes([waveform if a else 0]) * 4) + \
           (bytes([frequency]) * 4) + (bytes([waveform if b else 0]) * 4)


def coyote3_b0_channel_profiles(a: int, b: int, *, profile_a: ChannelProfile,
                                profile_b: ChannelProfile, frame_index: int,
                                set_strength: bool = False) -> bytes:
    """Coyote V3 B0 packet from independent A/B profiles (4×25ms per channel)."""
    _range(a, 0, 20, 'A level')
    _range(b, 0, 20, 'B level')
    profile_a.validate()
    profile_b.validate()
    amplitude_a = samples_for_frame(profile_a, frame_index) if a else (0,) * 4
    amplitude_b = samples_for_frame(profile_b, frame_index) if b else (0,) * 4
    # B0 uses absolute intensity method 0b11 for each channel on changes.
    return (bytes((0xB0, 0x0F if set_strength else 0,
                   round(a * profile_a.strength / 20) if set_strength else 0,
                   round(b * profile_b.strength / 20) if set_strength else 0)) +
            bytes((profile_a.frequency,) * 4) + bytes(amplitude_a) +
            bytes((profile_b.frequency,) * 4) + bytes(amplitude_b))


@dataclass(frozen=True)
class OutputOptions:
    coyote_max_strength: int = 20   # device-native units 0..200, not percent
    coyote_frequency: int = 80     # encoded V3 frequency 10..240
    coyote_waveform: int = 30     # waveform intensity 0..100
    profiles: dict[str, ChannelProfile] = field(default_factory=dict)

    def validate(self):
        _range(self.coyote_max_strength, 0, 200, 'Coyote max strength')
        _range(self.coyote_frequency, 10, 240, 'Coyote frequency')
        _range(self.coyote_waveform, 0, 100, 'Coyote waveform')
        for channel, profile in self.profiles.items():
            if channel not in ('A', 'B'):
                raise ValueError('Unknown channel profile')
            profile.validate()


class DGOutputDriver:
    """One writer per physical device; both channel commands share its BLE link.

    No autonomous output generator: each stream frame uses the current levels
    received from Intiface. Changes to level zero are normal zero frames, not
    a separately dispatched stop operation. No automatic waveform resumption
    after reconnection (new driver begins with zero input levels).
    """
    def __init__(self, client, kind: str, emit: Callable[[str], None],
                 options: OutputOptions | None = None, on_frame: Callable | None = None):
        if kind not in {OPOSSUM, COYOTE3}:
            raise NotImplementedError(f'Output protocol not implemented: {kind}')
        self.client = client
        self.kind = kind
        self.emit = emit
        self.options = options or OutputOptions()
        self.options.validate()
        self.levels = {'A': 0, 'B': 0}
        self._last_levels: tuple[int, int] | None = None
        self._notified = []
        self.packet_count = 0
        self.on_frame = on_frame
        # Most DG-LAB manuals list this as a Write characteristic; Bleak must
        # use write-with-response when the peripheral does not advertise Write
        # Without Response. Determine the mode from actual GATT properties.
        self._response = True
        services = getattr(client, 'services', None)
        if services is not None and hasattr(services, 'get_characteristic'):
            characteristic = services.get_characteristic(CHAR_WRITE)
            if characteristic is not None:
                properties = getattr(characteristic, 'properties', ())
                self._response = 'write-without-response' not in properties

    def update(self, channel: str, level: int):
        if channel not in ('A', 'B'):
            raise ValueError('Channel must be A or B')
        self.levels[channel] = _range(level, 0, 20, 'Intiface level')

    def notification(self, sender, packet):
        frame = bytes(packet)
        if len(frame) >= 3 and frame[0] in (0xB1, 0xB3):
            self._notified.append(frame[:4])
            if len(self._notified) > 6:
                self._notified.pop(0)
        # No inferred command changes, autonomous stops, or waveform adjustments.

    async def run(self):
        if not hasattr(self.client, 'write_gatt_char'):
            raise ConnectionError('Bluetooth connection is read-only (Windows cache session); reconnect using Bleak for output')
        if hasattr(self.client, 'start_notify'):
            await self.client.start_notify(CHAR_NOTIFY, self.notification)
        self.emit(f'{self.kind}: BLE output stream ready (100ms frames, two channels)')
        try:
            while self.client.is_connected:
                a, b = self.levels['A'], self.levels['B']
                if self.kind == OPOSSUM:
                    if self._last_levels != (a, b):
                        await self.client.write_gatt_char(
                            CHAR_WRITE, opossum_b3(round(a * 10), round(b * 10)), response=self._response)
                    sample_a = samples_for_frame(self.options.profiles['A'], self.packet_count) if 'A' in self.options.profiles else (round(a * 5),) * 4
                    sample_b = samples_for_frame(self.options.profiles['B'], self.packet_count) if 'B' in self.options.profiles else (round(b * 5),) * 4
                    if 'A' in self.options.profiles:
                        sample_a = tuple(round(v * a / 20) for v in sample_a)
                    if 'B' in self.options.profiles:
                        sample_b = tuple(round(v * b / 20) for v in sample_b)
                    await self.client.write_gatt_char(
                        CHAR_WRITE, opossum_b0(sample_a, sample_b), response=self._response)
                else:
                    if self.options.profiles:
                        pa = self.options.profiles.get('A', ChannelProfile(amplitude=self.options.coyote_waveform,
                                                                            frequency=self.options.coyote_frequency,
                                                                            strength=self.options.coyote_max_strength))
                        pb = self.options.profiles.get('B', ChannelProfile(amplitude=self.options.coyote_waveform,
                                                                            frequency=self.options.coyote_frequency,
                                                                            strength=self.options.coyote_max_strength))
                        packet = coyote3_b0_channel_profiles(a, b, profile_a=pa,
                            profile_b=pb, frame_index=self.packet_count,
                            set_strength=self._last_levels != (a, b))
                        sample_a, sample_b = tuple(packet[8:12]), tuple(packet[16:20])
                    else:
                        packet = coyote3_b0(a, b, strength_limit=self.options.coyote_max_strength,
                                   frequency=self.options.coyote_frequency,
                                   waveform=self.options.coyote_waveform,
                                   set_strength=self._last_levels != (a, b))
                        sample_a, sample_b = tuple(packet[8:12]), tuple(packet[16:20])
                    await self.client.write_gatt_char(CHAR_WRITE, packet, response=self._response)
                self._last_levels = (a, b)
                self.packet_count += 1
                if self.on_frame is not None and self.packet_count % 5 == 1:
                    self.on_frame({'packet_count': self.packet_count,
                                   'A': {'level': a * 5, 'samples': sample_a},
                                   'B': {'level': b * 5, 'samples': sample_b}})
                await asyncio.sleep(TICK_SECONDS)
        finally:
            if hasattr(self.client, 'stop_notify') and self.client.is_connected:
                await self.client.stop_notify(CHAR_NOTIFY)
