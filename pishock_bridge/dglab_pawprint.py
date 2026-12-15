"""DG-LAB Pawprint wireless button sensor ("PPS"), Bluetooth protocol V1.1.

Source: dungeonlab-open/dglab-bluetooth-protocol, paw-prints/README.md (2026).
Service 0x180C: write 0x150A, notify 0x150B. Advertised name ``47L120300``
(V1.1); ``47L120100`` is V1.0 firmware, which the DG-LAB app can update.

The bridge runs the sensor in raw "D0" mode: it reports button, acceleration,
X/Y/Z angle and external voltage every 100 ms, and the hub derives events
(press, release, motion) itself, so scenes and API clients get everything.
A 50 command must be sent right after connecting or the device may drop.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable

from .dglab_output import CHAR_WRITE, CHAR_NOTIFY

PAWPRINT = 'DG-LAB Pawprint button sensor'
COLORS = {'off': 0, 'yellow': 1, 'red': 2, 'purple': 3, 'blue': 4, 'cyan': 5, 'green': 6, 'white': 7}
COLOR_NAMES = {v: k for k, v in COLORS.items()}
BLINK = {'slow': 1, 'fast': 2, 'stop': 3}


def _u8(value: int, low: int, high: int, label: str) -> int:
    if not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f'{label} must be {low}..{high}')
    return value


def cmd_mode_none(color: int = 1) -> bytes:
    """50 command, no-trigger mode (send right after connecting)."""
    return bytes((0x50, _u8(color, 1, 6, 'Indicator colour'), 0x00)) + bytes(14)


def cmd_mode_raw(color: int = 1) -> bytes:
    """50 command, D0 raw sensor mode: a D0 report every 100 ms."""
    return bytes((0x50, _u8(color, 1, 6, 'Indicator colour'), 0xD0, 0x01)) + bytes(13)


def cmd_light(color: int, color2: int | None = None, speed: str | None = None) -> bytes:
    """70 command: steady shoulder-light colour, or flashing between two colours."""
    _u8(color, 0, 7, 'Light colour')
    if color2 is None:
        return bytes((0x70, color))
    return bytes((0x70, color, _u8(color2, 0, 7, 'Light colour'), BLINK[speed or 'slow']))


def cmd_reset_parameter() -> bytes:
    return bytes((0x5F,))


@dataclass(frozen=True)
class RawReading:
    color: int
    sequence: int
    pressed: bool
    acceleration: int     # 0..255, overall motion, no direction
    x: int                # angles, signed -128..127
    y: int
    z: int
    voltage: float        # external input, volts (0..2.1)

    def as_dict(self) -> dict:
        return {'pressed': self.pressed, 'acceleration': self.acceleration,
                'angle': [self.x, self.y, self.z], 'voltage': self.voltage, 'sequence': self.sequence}


def _signed(byte: int) -> int:
    return byte - 256 if byte > 127 else byte


def voltage_from_byte(value: int) -> float:
    """Protocol formula: input <= 232 ? round(input / 8) * 0.07 V : 2.1 V."""
    return 2.1 if value > 232 else round(round(value / 8) * 0.07, 2)


def parse_notification(frame: bytes) -> tuple[str, dict] | None:
    """Decode a 0x150B notification into (kind, data); None if unknown/short."""
    frame = bytes(frame)
    if not frame:
        return None
    head = frame[0]
    if head == 0xD0 and len(frame) >= 9:
        reading = RawReading(frame[1], frame[2], frame[3] != 0, frame[4], _signed(frame[5]),
                             _signed(frame[6]), _signed(frame[7]), voltage_from_byte(frame[8]))
        return 'raw', {'reading': reading}
    if head == 0x51 and len(frame) >= 4:
        return 'status', {'color': frame[1], 'device_type': frame[2], 'battery': frame[3]}
    if head == 0x5A and len(frame) >= 4:
        return 'trigger-on', {'event': frame[2], 'parameter': frame[3]}
    if head == 0x5B and len(frame) >= 3:
        return 'trigger-off', {'event': frame[2]}
    if head == 0x5C and len(frame) >= 4:
        return 'parameter', {'event': frame[2], 'parameter': frame[3]}
    return None


class PawprintSession:
    """Runs one connected Pawprint: raw mode, notifications → events.

    ``publish(kind, data)`` receives: 'status' (battery), 'button'
    (pressed True/False), 'motion' (acceleration crossing the threshold) and
    'raw' (every reading, 10 per second). ``motion_threshold`` is in the
    device's 0..255 acceleration units.
    """
    def __init__(self, client, publish: Callable[[str, dict], None], color: int = 1,
                 motion_threshold: int = 40):
        self.client, self.publish = client, publish
        self.color = color
        self.motion_threshold = motion_threshold
        self.commands: asyncio.Queue = asyncio.Queue()
        self.last: RawReading | None = None
        self.moving = False
        self.battery: int | None = None

    def on_notify(self, _sender, frame):
        decoded = parse_notification(frame)
        if decoded is None:
            return
        kind, data = decoded
        if kind == 'status':
            self.battery = data['battery']
            self.publish('status', {'battery': data['battery']})
        elif kind == 'raw':
            reading: RawReading = data['reading']
            previous = self.last
            self.last = reading
            if previous is None or previous.pressed != reading.pressed:
                if previous is not None or reading.pressed:
                    self.publish('button', {'pressed': reading.pressed})
            moving = reading.acceleration >= self.motion_threshold
            if moving != self.moving:
                self.moving = moving
                self.publish('motion', {'moving': moving, 'acceleration': reading.acceleration})
            self.publish('raw', reading.as_dict())
        else:
            self.publish(kind, data)

    def send(self, packet: bytes):
        """Queue a command (thread-safe via the owning loop)."""
        self.commands.put_nowait(bytes(packet))

    async def _write(self, packet: bytes):
        await asyncio.wait_for(self.client.write_gatt_char(CHAR_WRITE, packet, response=True), timeout=3.0)

    async def run(self):
        # The 50 command must come first, then notifications.
        await self._write(cmd_mode_raw(self.color))
        await asyncio.wait_for(self.client.start_notify(CHAR_NOTIFY, self.on_notify), timeout=4.0)
        try:
            while self.client.is_connected:
                try:
                    packet = await asyncio.wait_for(self.commands.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                await self._write(packet)
        finally:
            if self.last is not None and self.last.pressed:
                self.publish('button', {'pressed': False, 'reason': 'disconnected'})
            try:
                if self.client.is_connected and hasattr(self.client, 'stop_notify'):
                    await asyncio.wait_for(self.client.stop_notify(CHAR_NOTIFY), timeout=2.0)
            except Exception:
                pass
