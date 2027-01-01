"""DG-LAB protocol encoders and continuous BLE output stream.

Wire formats are from dungeonlab-open/dglab-bluetooth-protocol (2026):
- Opossum B3 sets channel intensity; B0 streams 4x25ms samples per channel.
- Coyote V3 B0 combines absolute channel intensities and 4x25ms waveform
  samples for BOTH channels. A non-output stream is valid (all zeros).
- Coyote V2 (service 955A180B): PWM_AB2 holds both strengths (0..2047, the
  app's number x7); PWM_A34/PWM_B34 take one [X, Y, Z] pulse set per 100 ms.
  3-byte values are little-endian. The official Chinese table maps the high
  strength field and PWM_A34 to channel B; a per-device swap is available.

This module does not infer reactions from input history or dispatch special
failure commands. The host's latest explicit level is translated into packets.
"""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from typing import Callable
from .dglab_patterns import ChannelProfile, samples_for_frame, frequencies_for_frame

CHAR_WRITE = '0000150a-0000-1000-8000-00805f9b34fb'
CHAR_NOTIFY = '0000150b-0000-1000-8000-00805f9b34fb'
TICK_SECONDS = 0.1
NOTIFY_TIMEOUT = 4.0   # notifications are diagnostic only; never block output on them
IDLE_SECONDS = 1.0     # nothing to play on either channel: one zero frame a second is enough
IDLE_AFTER = 5         # zero frames at the full rate first, so going silent is never a single packet
WRITE_TIMEOUT = 3.0    # a GATT write that hangs this long is reported as an error
OPOSSUM = 'Opossum vibration controller (V1)'
COYOTE3 = 'DG-LAB Coyote e-stim 3.0'
COYOTE2 = 'DG-LAB Coyote e-stim 2.0'
COYOTES = (COYOTE3, COYOTE2)
OUTPUT_KINDS = (OPOSSUM, COYOTE3, COYOTE2)

V2_UUID = '955a{:04x}-0fe2-f5aa-a094-84b8d4f3e8ad'
V2_SERVICE = V2_UUID.format(0x180B)
V2_STRENGTH = V2_UUID.format(0x1504)   # PWM_AB2
V2_WAVE_A34 = V2_UUID.format(0x1505)   # PWM_A34 (official table: channel B)
V2_WAVE_B34 = V2_UUID.format(0x1506)   # PWM_B34 (official table: channel A)
V2_BATTERY = V2_UUID.format(0x1500)
V2_MAX = 2047
V2_UNIT = 7          # device value per app intensity step
V2_Z_FULL = 20       # pulse width 20 x 5 us = 100 us at waveform 100 %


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
    # Per-slot frequency codes: official DG-LAB waveforms and Custom steps may
    # vary them every 25 ms (same 4-byte field the V3 protocol defines).
    freq_a = frequencies_for_frame(profile_a, frame_index)
    freq_b = frequencies_for_frame(profile_b, frame_index)
    # B0 uses absolute intensity method 0b11 for each channel on changes.
    return (bytes((0xB0, 0x0F if set_strength else 0,
                   round(a * profile_a.strength / 20) if set_strength else 0,
                   round(b * profile_b.strength / 20) if set_strength else 0)) +
            bytes(freq_a) + bytes(amplitude_a) +
            bytes(freq_b) + bytes(amplitude_b))


def write_not_permitted(exc: BaseException) -> bool:
    """The device refused an acknowledged write (ATT error 3 "Write Not Permitted";
    PROTOCOL_ERROR from the Windows paired-device path)."""
    args = getattr(exc, 'args', ())
    text = str(exc).lower()
    return ('not permitted' in text or 'protocol_error' in text
            or (type(exc).__name__ == 'BleakGATTProtocolError' and bool(args) and args[0] == 3))


def write_with_response(client, char: str = CHAR_WRITE) -> bool:
    """Which write a characteristic accepts, from its GATT properties: False when it
    offers Write Without Response, True otherwise (also when unknown)."""
    services = getattr(client, 'services', None)
    try:
        characteristic = services.get_characteristic(char) if hasattr(services, 'get_characteristic') else None
    except Exception:
        characteristic = None
    return 'write-without-response' not in set(getattr(characteristic, 'properties', ()) or ())


async def gatt_write(client, char: str, packet: bytes, response: bool, timeout: float = 3.0) -> bool:
    """Write; if an acknowledged write is refused, send it without response instead.

    Returns the mode that worked, so callers can keep using it. Seen on a real
    Pawprint V1.1 (Windows): 0x150A refuses Write With Response.
    """
    try:
        await asyncio.wait_for(client.write_gatt_char(char, bytes(packet), response=response), timeout=timeout)
        return response
    except Exception as exc:
        if not (response and write_not_permitted(exc)):
            raise
    await asyncio.wait_for(client.write_gatt_char(char, bytes(packet), response=False), timeout=timeout)
    return False


def decode_v3_frequency(code: int) -> int:
    """V3 wire frequency code (10..240) back to the period value 10..1000."""
    code = max(10, min(240, int(code)))
    if code <= 100:
        return code
    if code <= 200:
        return (code - 100) * 5 + 100
    return (code - 200) * 10 + 600


def coyote2_strength(a: int, b: int, swap: bool = False) -> bytes:
    """PWM_AB2: channel A and B strengths 0..2047 → 3 bytes, little-endian.

    Official table: bits 21-11 = channel B, bits 10-0 = channel A.
    """
    _range(a, 0, V2_MAX, 'A strength')
    _range(b, 0, V2_MAX, 'B strength')
    high, low = (a, b) if swap else (b, a)
    return ((high << 11) | low).to_bytes(3, 'little')


def coyote2_wave(x: int, y: int, z: int) -> bytes:
    """PWM_x34: X pulses (0..31), Y idle ms (0..1023), Z width x5 us (0..31)."""
    _range(x, 0, 31, 'X')
    _range(y, 0, 1023, 'Y')
    _range(z, 0, 31, 'Z')
    return ((z << 15) | (y << 5) | x).to_bytes(3, 'little')


def coyote2_xy(frequency: int) -> tuple[int, int]:
    """Official recommendation: X = sqrt(F/1000)*15, Y = F - X (F = 10..1000)."""
    frequency = max(10, min(1000, int(frequency)))
    x = max(1, min(31, round(math.sqrt(frequency / 1000) * 15)))
    return x, max(0, min(1023, frequency - x))


def coyote2_wave_char(channel: str, swap: bool = False) -> str:
    """Physical channel → characteristic (official table: B34 drives A)."""
    if channel not in ('A', 'B'):
        raise ValueError('Channel must be A or B')
    return (V2_WAVE_B34 if channel == 'A' else V2_WAVE_A34) if not swap else \
           (V2_WAVE_A34 if channel == 'A' else V2_WAVE_B34)


def coyote2_frame(level: int, profile: ChannelProfile, frame_index: int) -> tuple[bytes | None, tuple]:
    """One 100 ms V2 pulse set for a channel: (packet or None when silent, 4 display samples)."""
    if not level:
        return None, (0, 0, 0, 0)
    amplitudes = samples_for_frame(profile, frame_index)
    codes = frequencies_for_frame(profile, frame_index)
    z = round(sum(amplitudes) / 4 * V2_Z_FULL / 100)
    period = round(sum(decode_v3_frequency(c) for c in codes) / 4)
    x, y = coyote2_xy(period)
    return coyote2_wave(x, y, max(0, min(31, z))), tuple(amplitudes)


def coyote2_units(level: int, strength: int) -> int:
    """Input level 0..20 and 'Strength at 100 %' (app units) → device value."""
    return min(V2_MAX, round(level * strength / 20) * V2_UNIT)


@dataclass(frozen=True)
class OutputOptions:
    coyote_max_strength: int = 20   # device-native units 0..200, not percent
    coyote_frequency: int = 80     # encoded V3 frequency 10..240
    coyote_waveform: int = 30     # waveform intensity 0..100
    profiles: dict[str, ChannelProfile] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)  # 'A'/'B' -> Lovense letter ("Shows as")
    swap_channels: bool = False   # Coyote 2.0 only: if A and B turn out reversed on the hardware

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
        if kind not in OUTPUT_KINDS:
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
        self.traffic = None     # link_load.Traffic: counts messages, for the log
        self.asked = (0, 0)     # Coyote 3.0: the strengths sent last (0..200), and ...
        self.actual: tuple | None = None      # ... what it says it really gives (B1)
        self._sequence = 0
        self._sent = (0, 0)     # what really went out: never above the limit once it is known
        self._limits = {'A': [0, 201], 'B': [0, 201]}     # [highest strength it took, lowest it refused]
        self._again = False     # the strength has to go out once more (answers can come while a write still runs)
        self._told: set = set()
        self._zeros = 0         # zero frames in a row
        self._written = 0.0
        self.on_frame = on_frame
        self._subscribed = False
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
        if self.traffic is not None:
            self.traffic.into()
        frame = bytes(packet)
        if len(frame) >= 3 and frame[0] in (0xB1, 0xB3):
            self._notified.append(frame[:4])
            if len(self._notified) > 6:
                self._notified.pop(0)
        if self.kind == COYOTE3 and len(frame) >= 4 and frame[0] == 0xB1:
            self.actual = (frame[2], frame[3])
            if frame[1] == self._sequence:
                for channel, sent, gives, asked in zip('AB', self._sent, self.actual, self.asked):
                    self._learn_limit(channel, sent, gives, asked)
        # No inferred command changes, autonomous stops, or waveform adjustments.

    def _learn_limit(self, channel: str, sent: int, gives: int, asked: int):
        """The Coyote keeps a limit of its own (DG-LAB app). A strength above it isn't held at the limit: Diara's
        gave 99 for 99 and 0 for 107, so everything stronger was silence. Find it in a few steps, from below."""
        limit = self._limits[channel]
        if gives < sent:
            limit[1] = min(limit[1], sent)
        limit[0] = max(limit[0], min(gives, limit[1] - 1))
        if asked < limit[1]:
            return
        if limit[1] - limit[0] > 1 or gives != limit[0]:
            self._again = True                           # not there yet: send the next step
        elif channel not in self._told:
            self._told.add(channel)
            self.emit(f'{self.kind}: channel {channel} gives at most {limit[0]} of 200. That limit is stored in the '
                      f'Coyote itself (DG-LAB app); {asked} was asked for and it stays at {limit[0]}')

    def _within_limit(self, channel: str, asked: int) -> int:
        low, high = self._limits[channel]
        return asked if asked < high else (low + high) // 2 if high - low > 1 else low

    def _pattern_samples(self, channel: str, level: int) -> tuple:
        """The channel's 4x25 ms envelope slots; all zero while the input level is 0.

        The *level* is carried by the channel intensity (Opossum B3 / Coyote
        absolute strength). The 25 ms slots carry only the pattern shape, so the
        input level is applied once (linear), not twice.
        """
        if not level:
            return (0, 0, 0, 0)
        profile = self.options.profiles.get(channel)
        if profile is not None:
            return samples_for_frame(profile, self.packet_count)
        return (100, 100, 100, 100)

    async def _write(self, packet: bytes, char: str = CHAR_WRITE, response: bool | None = None):
        if self.traffic is not None:
            self.traffic.out()
        used = await gatt_write(self.client, char, packet, self._response if response is None else response,
                                WRITE_TIMEOUT)
        if response is None and used != self._response:
            self._response = used
            self.emit(f'{self.kind}: device refused acknowledged writes; using write without response')

    def _profiles(self) -> tuple[ChannelProfile, ChannelProfile]:
        default = ChannelProfile(amplitude=self.options.coyote_waveform,
                                 frequency=self.options.coyote_frequency,
                                 strength=self.options.coyote_max_strength)
        return self.options.profiles.get('A', default), self.options.profiles.get('B', default)

    async def _subscribe(self):
        """Best-effort notification subscription (only used for diagnostics)."""
        if not hasattr(self.client, 'start_notify'):
            return
        try:
            await asyncio.wait_for(self.client.start_notify(CHAR_NOTIFY, self.notification),
                                   timeout=NOTIFY_TIMEOUT)
            self._subscribed = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.emit(f'{self.kind}: notifications unavailable ({type(exc).__name__}); '
                      'continuing — output does not depend on them')

    async def run(self):
        if not hasattr(self.client, 'write_gatt_char'):
            raise ConnectionError('Bluetooth connection is read-only (Windows cache session); reconnect using Bleak for output')
        self._subscribed = False
        if self.kind != COYOTE2:   # V2 has no 0x150B notify characteristic
            await self._subscribe()
        self.emit(f'{self.kind}: BLE output stream ready (100ms frames, two channels)')
        try:
            while self.client.is_connected:
                a, b = self.levels['A'], self.levels['B']
                if self._again:
                    self._again, self._last_levels = False, None
                silent = not a and not b and self._last_levels == (0, 0)
                # Not a Coyote: three of four drops came while it got only one message a second.
                if silent and self.kind == OPOSSUM and self._zeros >= IDLE_AFTER and time.monotonic() - self._written < IDLE_SECONDS:
                    await asyncio.sleep(TICK_SECONDS)      # a new level still goes out within one tick
                    continue
                self._zeros = self._zeros + 1 if silent else 0
                self._written = time.monotonic()
                sample_a = self._pattern_samples('A', a)
                sample_b = self._pattern_samples('B', b)
                if self.kind == OPOSSUM:
                    if self._last_levels != (a, b):
                        await self._write(opossum_b3(round(a * 10), round(b * 10)))
                    await self._write(opossum_b0(sample_a, sample_b))
                elif self.kind == COYOTE2:
                    pa, pb = self._profiles()
                    swap = self.options.swap_channels
                    if self._last_levels != (a, b):
                        await self._write(coyote2_strength(coyote2_units(a, pa.strength),
                                                           coyote2_units(b, pb.strength), swap),
                                          V2_STRENGTH, True)
                    packet_a, sample_a = coyote2_frame(a, pa, self.packet_count)
                    packet_b, sample_b = coyote2_frame(b, pb, self.packet_count)
                    # Each pulse set plays 100 ms; a silent channel simply gets none.
                    if packet_a is not None:
                        await self._write(packet_a, coyote2_wave_char('A', swap), True)
                    if packet_b is not None:
                        await self._write(packet_b, coyote2_wave_char('B', swap), True)
                else:
                    if self.options.profiles:
                        default = ChannelProfile(amplitude=self.options.coyote_waveform,
                                                 frequency=self.options.coyote_frequency,
                                                 strength=self.options.coyote_max_strength)
                        pa = self.options.profiles.get('A', default)
                        pb = self.options.profiles.get('B', default)
                        packet = coyote3_b0_channel_profiles(a, b, profile_a=pa,
                            profile_b=pb, frame_index=self.packet_count,
                            set_strength=self._last_levels != (a, b))
                    else:
                        packet = coyote3_b0(a, b, strength_limit=self.options.coyote_max_strength,
                                   frequency=self.options.coyote_frequency,
                                   waveform=self.options.coyote_waveform,
                                   set_strength=self._last_levels != (a, b))
                    sample_a, sample_b = tuple(packet[8:12]), tuple(packet[16:20])
                    if packet[1]:            # a new strength: with a number on it the Coyote answers what it really gives
                        self._sequence = self._sequence % 15 + 1
                        self.asked, self.actual = (packet[2], packet[3]), None
                        self._sent = (self._within_limit('A', packet[2]), self._within_limit('B', packet[3]))
                        packet = bytes((packet[0], self._sequence << 4 | packet[1], *self._sent)) + packet[4:]
                    await self._write(packet)
                self._last_levels = (a, b)
                self.packet_count += 1
                if self.on_frame is not None and (self.packet_count % 5 == 1 or self._zeros > IDLE_AFTER):
                    self.on_frame({'packet_count': self.packet_count, 'asked': self.asked, 'actual': self.actual,
                                   'A': {'level': a * 5, 'samples': sample_a},
                                   'B': {'level': b * 5, 'samples': sample_b}})
                await asyncio.sleep(TICK_SECONDS)
        finally:
            if self._subscribed and hasattr(self.client, 'stop_notify'):
                try:
                    if self.client.is_connected:
                        await asyncio.wait_for(self.client.stop_notify(CHAR_NOTIFY), timeout=2.0)
                except Exception:
                    pass  # never mask the original writer error
