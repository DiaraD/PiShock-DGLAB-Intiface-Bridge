"""DG-LAB Civet edging sensor, Bluetooth protocol.

Source: dungeonlab-open/dglab-bluetooth-protocol, civet-edging-sensor/README.md.
Advertised name ``47L124000`` (press the power button five times if it does
not show up; the Bluetooth icon turns yellow). Service 0x180C: write 0x150A,
notify 0x150B; battery 0x180A/0x1500.

After subscribing, the 50 command with D0 starts a pressure report every
100 ms: bytes 8-9 are a little-endian signed int16, /100 = kPa (e.g. 16 03 →
7.90 kPa). The hub turns the stream into 'pressure', 'squeeze' and 'relax'
events. The 66 command zeroes the pressure or flips the display.
"""
from __future__ import annotations

import asyncio
import time
from typing import Callable

from .dglab_output import CHAR_WRITE, CHAR_NOTIFY, gatt_write, write_with_response

CIVET = 'DG-LAB Civet edging sensor'
CHAR_BATTERY = '00001500-0000-1000-8000-00805f9b34fb'
BATTERY_SECONDS = 60.0
HYSTERESIS = 0.8          # a squeeze ends below this fraction of the threshold


def cmd_report(start: bool = True, color: int = 1) -> bytes:
    """50 command: start (D0) or stop (00) the 100 ms pressure reports."""
    return bytes((0x50, color & 0xFF, 0xD0 if start else 0x00)) + bytes(14)


def cmd_zero() -> bytes:
    """66 command as given in the protocol: set the current pressure as zero."""
    return bytes.fromhex('66000000000000000000000002')


def cmd_rotate(orientation: int) -> bytes:
    """66 command: display orientation 1 or 3."""
    if orientation not in (1, 3):
        raise ValueError('Orientation must be 1 or 3')
    return bytes((0x66,)) + bytes(9) + bytes((orientation, 0, 0))


def parse_pressure(frame: bytes) -> float | None:
    """kPa from a D0 report, or None for anything else."""
    frame = bytes(frame)
    if len(frame) < 10 or frame[0] != 0xD0:
        return None
    return int.from_bytes(frame[8:10], 'little', signed=True) / 100


class CivetSession:
    """Runs one connected Civet: start reports, decode, derive events.

    ``publish(kind, data)`` receives 'pressure' ({kpa}, every report),
    'squeeze' ({kpa}) when pressure rises to ``squeeze_kpa``, 'relax' when it
    falls back below 80 % of it, and 'status' ({battery}) when readable.
    """
    def __init__(self, client, publish: Callable[[str, dict], None], squeeze_kpa: float = 10.0,
                 clock=time.monotonic):
        self.client, self.publish = client, publish
        self.squeeze_kpa = float(squeeze_kpa)
        self.clock = clock
        self.commands: asyncio.Queue = asyncio.Queue()
        self.kpa: float | None = None
        self.peak = 0.0
        self.squeezing = False
        self.battery: int | None = None
        self.response: bool | None = None   # write with response? (decided on first write)

    def configure(self, options: dict):
        self.squeeze_kpa = float(options.get('squeeze_kpa', self.squeeze_kpa))

    def on_notify(self, _sender, frame):
        kpa = parse_pressure(frame)
        if kpa is None:
            return
        self.kpa = kpa
        self.peak = max(self.peak, kpa)
        if not self.squeezing and kpa >= self.squeeze_kpa:
            self.squeezing = True
            self.publish('squeeze', {'kpa': kpa})
        elif self.squeezing and kpa < self.squeeze_kpa * HYSTERESIS:
            self.squeezing = False
            self.publish('relax', {'kpa': kpa})
        self.publish('pressure', {'kpa': kpa, 'squeezing': self.squeezing})

    def send(self, packet: bytes):
        self.commands.put_nowait(bytes(packet))

    async def _write(self, packet: bytes):
        if self.response is None:
            self.response = write_with_response(self.client)
        self.response = await gatt_write(self.client, CHAR_WRITE, packet, self.response)

    async def _battery(self):
        if not hasattr(self.client, 'read_gatt_char'):
            return
        try:
            value = await asyncio.wait_for(self.client.read_gatt_char(CHAR_BATTERY), timeout=3.0)
            if value:
                self.battery = int(bytes(value)[0])
                self.publish('status', {'battery': self.battery})
        except Exception:
            pass   # battery is informational only

    async def run(self):
        await asyncio.wait_for(self.client.start_notify(CHAR_NOTIFY, self.on_notify), timeout=4.0)
        await self._write(cmd_report(True))
        await self._battery()
        next_battery = self.clock() + BATTERY_SECONDS
        try:
            while self.client.is_connected:
                try:
                    packet = await asyncio.wait_for(self.commands.get(), timeout=1.0)
                    await self._write(packet)
                except asyncio.TimeoutError:
                    pass
                if self.clock() >= next_battery:
                    next_battery = self.clock() + BATTERY_SECONDS
                    await self._battery()
        finally:
            if self.squeezing:
                self.publish('relax', {'kpa': self.kpa, 'reason': 'disconnected'})
            try:
                if self.client.is_connected:
                    await asyncio.wait_for(self._write(cmd_report(False)), timeout=2.0)
                    if hasattr(self.client, 'stop_notify'):
                        await asyncio.wait_for(self.client.stop_notify(CHAR_NOTIFY), timeout=2.0)
            except Exception:
                pass
