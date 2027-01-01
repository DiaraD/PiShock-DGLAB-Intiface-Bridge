"""DG-LAB Pawprint wireless button sensor ("PPS"), Bluetooth protocol V1.1.

Source: dungeonlab-open/dglab-bluetooth-protocol, paw-prints/README.md (2026).
Service 0x180C: write 0x150A, notify 0x150B. Advertised name ``47L120300``
(V1.1); ``47L120100`` is V1.0 firmware, which the DG-LAB app can update.

Two detection modes (per Pawprint, setting ``detection``):

* ``trigger`` (default): the button reports every press and release itself
  (0x05 press trigger, plus its acceleration trigger for motion). In the
  hardware tests this caught 20 of 20 quick taps (15-110 ms). A heartbeat
  ping (re-sending the same 50 command, answered by 0x51) runs every second
  while the button is not held. No angles or acceleration stream.
* ``raw``: D0 reports every ~100 ms (button, acceleration, X/Y/Z angle,
  external voltage); the hub derives events itself. Quick taps shorter than
  one report are hit or miss (12 of 20 in the tests). Needed for angles and
  for scenes that follow acceleration.

Findings from the hardware tests that this module handles:
* Switching a button into a different mode makes it report a phantom press
  (0x5A about 0.07 s later, 0x5B about 1 s later): ignored.
* A 50 command arriving while the button is held makes it report a release
  and a new press within about 30 ms: the heartbeat skips held buttons, and a
  release followed by a press within 60 ms, right after a ping, is treated
  as one press (a quick double tap at any other time stays two presses).

A 50 command must be sent right after connecting or the device may drop.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Callable

from .dglab_output import CHAR_WRITE, CHAR_NOTIFY, gatt_write, write_with_response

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


PRESS_EVENT = 1        # event id of the press trigger
MOTION_EVENT = 2       # event id of the acceleration trigger


def cmd_mode_trigger(color: int = 1, motion_threshold: int | None = 40) -> bytes:
    """50 command, 0x05: report press (0x5A) and release (0x5B) with no debounce,
    plus motion above ``motion_threshold`` (None: no motion detection)."""
    _u8(color, 1, 6, 'Indicator colour')
    if motion_threshold is None:
        motion = bytes(7)
    else:
        threshold = _u8(int(motion_threshold), 1, 400, 'Motion threshold')
        motion = bytes((MOTION_EVENT, 0x01)) + threshold.to_bytes(2, 'big') + bytes(3)
    config = bytes((0x05, PRESS_EVENT, 0x00, 0, 0, 0, 0)) + motion + bytes((0x00,))
    return bytes((0x50, color)) + config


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


DOUBLE_WINDOW = 0.4    # s: a second press this soon after a release makes a double press
DETECTIONS = ('trigger', 'raw')
PHANTOM_WINDOW = 0.6   # s after a mode change: a 0x5A this soon is the mode-change phantom
REARM_GAP = 0.06       # s: a release followed by a press this soon is one press (a 50 command while held)
PING_INTERVAL = 1.0    # s between heartbeat pings in trigger mode
PING_SPLIT_S = 0.25    # s: only a release this soon after a ping can be the ping's split (it reaches the device
                       # within a connection interval or two). Before, every release within 1 s of a ping waited
                       # for a re-press, and the second tap of a quick B1 double press was merged into the first.
SILENT_AFTER = 3.5     # s without any reply while not held: the link is silent
TICK = 0.1             # s: gesture timing and heartbeat resolution in trigger mode


class PawprintSession:
    """Runs one connected Pawprint and turns its notifications into events.

    ``publish(kind, data)`` receives: 'status' (battery, only when it changes),
    'button' (pressed True/False), 'gesture' ('single', 'double' or 'long'),
    'motion' (moving True/False), 'heartbeat' (about once a second while the
    link answers), 'link' ({'silent': True/False}) and, in raw mode only,
    'raw' (every reading, 10 per second) and 'tilt' ({tilted, amount, percent}:
    how far the angles are from the stored upright position, reported when it
    crosses ``tilt_threshold`` for 0.3 s and back below 70 % of it). A 'single' is reported once the
    double-press window has passed. ``motion_threshold`` is in the device's
    acceleration units (0..255 in raw readings).
    """
    def __init__(self, client, publish: Callable[[str, dict], None], color: int = 1,
                 motion_threshold: int = 40, long_press_ms: int = 800, clock=time.monotonic,
                 detection: str = 'raw', tilt_threshold: int = 30, tilt_reference=None):
        if detection not in DETECTIONS:
            raise ValueError(f'detection must be one of {DETECTIONS}')
        self.client, self.publish = client, publish
        self.traffic = None                 # link_load.Traffic: counts messages, for the log
        self.motion_events = True           # Exact mode also reports movement (off when nothing uses it)
        self.color = color
        self.motion_threshold = motion_threshold
        self.long_press_ms = long_press_ms
        self.detection = detection
        self.tilt_threshold = int(tilt_threshold)
        self.tilt_reference = tuple(tilt_reference) if tilt_reference else None
        self.tilted = False
        self.tilt_amount = 0
        self._tilt_since: float | None = None
        self.clock = clock
        self.commands: asyncio.Queue = asyncio.Queue()
        self.last: RawReading | None = None
        self.moving = False
        self.pressed = False
        self.battery: int | None = None
        self.response: bool | None = None   # write with response? (V1.1 accepts only without)
        self._press_at = 0.0
        self._release_at = 0.0
        self._long_sent = False
        self._pending_single = False
        self._swallow = False   # the second press of a double makes no further gesture
        self._mode_sent: bytes | None = None
        self._phantom_until = 0.0
        self._phantom_active = False
        self._reconfigure = False
        self._last_ping = -1e9
        self._release_at = 0.0
        self._last_reply = clock()
        self._silent = False
        self._frames = 0
        self._release_handle = None
        self._loop = None

    def configure(self, options: dict):
        """Live settings from the app (thread-safe enough: plain attribute writes)."""
        threshold = int(options.get('motion_threshold', self.motion_threshold))
        detection = options.get('detection', self.detection)
        events = bool(options.get('motion_events', True))
        if detection in DETECTIONS and (detection != self.detection or
                                        (detection == 'trigger' and (events != self.motion_events or (
                                            events and threshold != self.motion_threshold)))):
            self._reconfigure = True
        self.motion_events = events
        self.motion_threshold = threshold
        self.detection = detection if detection in DETECTIONS else self.detection
        self.long_press_ms = int(options.get('long_press_ms', self.long_press_ms))
        self.tilt_threshold = int(options.get('tilt_threshold', self.tilt_threshold))
        reference = options.get('tilt_reference')
        if reference and tuple(reference) != self.tilt_reference:
            self.tilt_reference = tuple(reference)
            self._tilt_since = None

    def mode_command(self) -> bytes:
        if self.detection == 'trigger':
            return cmd_mode_trigger(self.color, self.motion_threshold if self.motion_events else None)
        return cmd_mode_raw(self.color)

    # ------------------------------------------------------------ tilt (raw mode)
    @staticmethod
    def angle_difference(a: int, b: int) -> int:
        """Smallest difference between two angle bytes (-128..127 wraps around)."""
        return ((a - b + 128) % 256) - 128

    def _tilt(self, reading: 'RawReading', now: float):
        angles = (reading.x, reading.y, reading.z)
        if self.tilt_reference is None:
            self.tilt_reference = angles     # until an upright position is set: the first reading
        amount = max(abs(self.angle_difference(a, r)) for a, r in zip(angles, self.tilt_reference))
        self.tilt_amount = amount
        want = amount >= self.tilt_threshold if not self.tilted else amount > self.tilt_threshold * 0.7
        if want == self.tilted:
            self._tilt_since = None
            return
        self._tilt_since = now if self._tilt_since is None else self._tilt_since
        if now - self._tilt_since >= 0.3 - 1e-9:
            self.tilted, self._tilt_since = want, None
            self.publish('tilt', {'tilted': want, 'amount': amount, 'percent': round(min(100, amount / 1.28))})

    # ------------------------------------------------------------ gestures
    def _gestures(self, pressed: bool, changed: bool):
        now = self.clock()
        if self._pending_single and now - self._release_at > DOUBLE_WINDOW:
            self._pending_single = False   # window over (also when a late second press arrives)
            self.publish('gesture', {'gesture': 'single'})
        if changed and pressed:
            if self._pending_single and now - self._release_at <= DOUBLE_WINDOW:
                self._pending_single = False
                self._swallow = True
                self.publish('gesture', {'gesture': 'double'})
            else:
                self._swallow = False
            self._press_at, self._long_sent = now, False
        elif changed and not pressed:
            if not self._long_sent and not self._swallow:
                self._pending_single, self._release_at = True, now
            self._swallow = False
        if pressed and not self._long_sent and not self._swallow \
                and now - self._press_at >= self.long_press_ms / 1000:
            self._long_sent = True
            self._pending_single = False
            self.publish('gesture', {'gesture': 'long'})

    def _set_pressed(self, pressed: bool):
        if pressed == self.pressed:
            return
        self.pressed = pressed
        self.publish('button', {'pressed': pressed})
        self._gestures(pressed, True)

    def _alive(self, source: str):
        self._last_reply = self.clock()
        if self._silent:
            self._silent = False
            self.publish('link', {'silent': False})
        self.publish('heartbeat', {'source': source})

    # ------------------------------------------------------------ notifications
    def on_notify(self, _sender, frame):
        if self.traffic is not None:
            self.traffic.into()
        decoded = parse_notification(frame)
        if decoded is None:
            return
        kind, data = decoded
        now = self.clock()
        if kind == 'status':
            if data['battery'] != self.battery:
                self.battery = data['battery']
                self.publish('status', {'battery': data['battery']})
            self._alive('ping')
        elif kind == 'raw':
            reading: RawReading = data['reading']
            self.last = reading
            changed = False
            # Against the button's own state, not the previous reading: after a switch from Exact mode the last
            # reading can be minutes old, and a button let go during the switch stayed "held".
            if reading.pressed != self.pressed:
                self.pressed = reading.pressed
                self.publish('button', {'pressed': reading.pressed})
                changed = True
            self._gestures(reading.pressed, changed)
            moving = reading.acceleration >= self.motion_threshold
            if moving != self.moving:
                self.moving = moving
                self.publish('motion', {'moving': moving, 'acceleration': reading.acceleration})
            self._tilt(reading, now)
            self.publish('raw', {**reading.as_dict(), 'tilt': self.tilt_amount})
            self._frames += 1
            if self._frames % 10 == 1:
                self._alive('raw')
            else:
                self._last_reply = now
        elif kind in ('trigger-on', 'trigger-off') and data.get('event') == PRESS_EVENT:
            self._last_reply = now
            if kind == 'trigger-on':
                if now < self._phantom_until and not self.pressed:
                    self._phantom_active = True          # the mode-change phantom: ignore it and its release
                    self._phantom_until = 0.0            # there is only one: the next press is real
                    return
                if self._release_handle is not None:     # release + press within REARM_GAP: one press
                    self._release_handle.cancel()
                    self._release_handle = None
                    return
                self._set_pressed(True)
            else:
                if self._phantom_active:
                    self._phantom_active = False
                    return
                if not self.pressed:
                    return
                if self._loop is not None and now - self._last_ping < PING_SPLIT_S:
                    # A ping may have split this press; wait briefly for the re-press.
                    self._release_at = time.perf_counter()
                    self._release_handle = self._loop.call_later(REARM_GAP, self._deferred_release)
                else:
                    self._set_pressed(False)
        elif kind in ('trigger-on', 'trigger-off') and data.get('event') == MOTION_EVENT:
            moving = kind == 'trigger-on'
            if moving != self.moving:
                self.moving = moving
                self.publish('motion', {'moving': moving, 'acceleration': None})
        else:
            self.publish(kind, data)

    def _deferred_release(self):
        # asyncio runs a timer once it is within one clock tick of its time, and on Windows a tick is
        # 15.6 ms: this can come ~16 ms early. Measure with perf_counter and wait out the rest, so a
        # re-press arriving inside REARM_GAP is always merged.
        remaining = REARM_GAP - (time.perf_counter() - self._release_at)
        if remaining > 0.001 and self._loop is not None:
            self._release_handle = self._loop.call_later(remaining, self._deferred_release)
            return
        self._release_handle = None
        self._set_pressed(False)

    # ------------------------------------------------------------ writing
    def send(self, packet: bytes):
        """Queue a command (thread-safe via the owning loop)."""
        self.commands.put_nowait(bytes(packet))

    async def _write(self, packet: bytes):
        if self.response is None:
            self.response = write_with_response(self.client)
        if self.traffic is not None:
            self.traffic.out()
        self.response = await gatt_write(self.client, CHAR_WRITE, packet, self.response)

    async def _write_mode(self):
        command = self.mode_command()
        if command != self._mode_sent:
            self._phantom_until = self.clock() + PHANTOM_WINDOW   # a mode change: expect a phantom press
            self._phantom_active = False
            if self.detection == 'raw':
                self._phantom_until = 0.0                          # raw frames carry the real state
        self._mode_sent = command
        await self._write(command)

    async def run(self):
        self._loop = asyncio.get_running_loop()
        # The 50 command must come first, then notifications.
        await self._write_mode()
        await asyncio.wait_for(self.client.start_notify(CHAR_NOTIFY, self.on_notify), timeout=4.0)
        self._last_reply = self.clock()
        try:
            while self.client.is_connected:
                try:
                    packet = await asyncio.wait_for(self.commands.get(),
                                                    timeout=TICK if self.detection == 'trigger' else 1.0)
                    await self._write(packet)
                except asyncio.TimeoutError:
                    pass
                if self._reconfigure:
                    self._reconfigure = False
                    if self.detection == 'trigger' and self.pressed:
                        self._set_pressed(False)
                    await self._write_mode()
                now = self.clock()
                if self.detection == 'trigger':
                    self._gestures(self.pressed, False)
                    if (not self.pressed and not self._phantom_active and self._release_handle is None
                            and now - self._last_ping >= PING_INTERVAL):
                        self._last_ping = now
                        await self._write(self._mode_sent)        # same mode: no phantom, answered by 0x51
                if not self.pressed and not self._silent and now - self._last_reply > SILENT_AFTER:
                    self._silent = True
                    self.publish('link', {'silent': True})
        finally:
            if self._release_handle is not None:
                self._release_handle.cancel()
                self._release_handle = None
            if self.pressed or (self.last is not None and self.last.pressed):
                self.publish('button', {'pressed': False, 'reason': 'disconnected'})
            try:
                if self.client.is_connected and hasattr(self.client, 'stop_notify'):
                    await asyncio.wait_for(self.client.stop_notify(CHAR_NOTIFY), timeout=2.0)
            except Exception:
                pass
