"""PawPrint wireless button sensor (V1.1, Bluetooth name 47L120300).

Everything here uses only the published protocol
(dungeonlab-open/dglab-bluetooth-protocol, paw-prints/README.md): the buttons
are used as shipped and nothing is wired to them except the tick box on B6's
USB-C port (CC1 voltage input).

* Commands are written to 0x150A, notifications arrive on 0x150B (service 0x180C).
* A 0x50 command is sent immediately after every connection and reconnection;
  the button may disconnect otherwise.
* Every notification, every command and every operator marker is written to a
  CSV event log with a monotonic timestamp. The test harness reads only that log.

PawPrints are input devices. They never appear as DG-LAB outputs (see
dglab_ble.INPUT_ONLY_NAMES) and nothing in this module sends output.
"""
from __future__ import annotations

import asyncio
import csv
import datetime as _dt
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

SERVICE_UUID = "0000180c-0000-1000-8000-00805f9b34fb"
CHAR_WRITE = "0000150a-0000-1000-8000-00805f9b34fb"
CHAR_NOTIFY = "0000150b-0000-1000-8000-00805f9b34fb"
NAME_PREFIX = "47L120"           # 47L120100 = V1.0, 47L120300 = V1.1
DEVICE_TYPE_V11 = 0x03
RAW_PERIOD_S = 0.1               # D0 raw mode reports every 100 ms

COLORS = {"off": 0x00, "yellow": 0x01, "red": 0x02, "purple": 0x03,
          "blue": 0x04, "cyan": 0x05, "green": 0x06, "white": 0x07}
COLOR_NAMES = {v: k for k, v in COLORS.items()}
BLINK_SPEED = {"slow": 0x01, "fast": 0x02, "stop": 0x03}

# Indicator (main/"eye") colour range is 0x01..0x06.
DEFAULT_INDICATOR = 0x01

# ---------------------------------------------------------------- voltages
VOLT_STEP = 0.07        # 30 steps across 0..2.1 V, ±5 % (protocol docs)
VOLT_MAX = 2.1


def byte_to_voltage(value: int) -> float:
    """Protocol mapping: input <= 232 ? Round(input / 8) * 0.07 V : 2.1 V."""
    value = int(value)
    if not 0 <= value <= 255:
        raise ValueError("voltage byte must be 0..255")
    if value > 232:
        return VOLT_MAX
    return round(int(value / 8 + 0.5) * VOLT_STEP, 2)


def voltage_to_byte(volts: float) -> int:
    """Inverse of :func:`byte_to_voltage`, rounded to the nearest 0.07 V step."""
    if volts < 0:
        raise ValueError("voltage must be >= 0")
    steps = int(volts / VOLT_STEP + 0.5)
    if steps >= 30:
        return 255
    return steps * 8


def _u8(value: int, label: str, low: int = 0, high: int = 255) -> int:
    value = int(value)
    if not low <= value <= high:
        raise ValueError(f"{label} must be {low}..{high}")
    return value


# ---------------------------------------------------------------- commands
def mode_none() -> bytes:
    """No-trigger mode (15-byte trigger configuration)."""
    return bytes(15)


def mode_raw() -> bytes:
    """D0 raw sensor mode: colour, press state, acceleration, X/Y/Z, voltage every 100 ms."""
    return bytes((0xD0, 0x01)) + bytes(13)


def mode_voltage(event_id: int, *, pullup: bool = True, low_v: float = 0.0,
                 high_v: float = VOLT_MAX, mapping_v: float = 0.0) -> bytes:
    """External voltage trigger (0x0F): fires while the voltage is outside low..high.

    ``pullup=True`` is "high level": internal 3.3 V via 10 kΩ, 4.8 kΩ to ground,
    about 1.07 V with nothing connected. The tick box only pulls CC1 to ground.
    """
    lo, hi = voltage_to_byte(low_v), voltage_to_byte(high_v)
    if lo > hi:
        raise ValueError("low_v must not exceed high_v")
    return bytes((0x0F, _u8(event_id, "event id", 1, 24), 0 if pullup else 1,
                  lo, hi, voltage_to_byte(mapping_v))) + bytes(9)


def mode_press(event_id: int, *, on_release: bool = False, activation_debounce: int = 0,
               deactivation_debounce: int = 0, rise_time: int = 0, drop_on_release: int = 0,
               fall_time: int = 0, rise_on_press: int = 0) -> bytes:
    """Press/release trigger (0x05) without acceleration/angle detection.

    Debounce values 0..7 map to 0..0.7 s. ``on_release`` selects "trigger on release".
    """
    packed = ((1 if on_release else 0) << 7) | (_u8(activation_debounce, "activation debounce", 0, 7) << 3) \
        | _u8(deactivation_debounce, "deactivation debounce", 0, 7)
    return bytes((0x05, _u8(event_id, "event id", 1, 24), packed,
                  _u8(rise_time, "rise time"), _u8(drop_on_release, "drop"),
                  _u8(fall_time, "fall time"), _u8(rise_on_press, "rise"),
                  0x00)) + bytes(6) + bytes((0x00,))


def cmd_mode(config: bytes, indicator: int = DEFAULT_INDICATOR) -> bytes:
    """0x50 command: indicator colour + 15-byte trigger configuration (17 bytes)."""
    if len(config) != 15:
        raise ValueError("trigger configuration must be 15 bytes")
    return bytes((0x50, _u8(indicator, "indicator colour", 0x01, 0x06))) + bytes(config)


def cmd_light(color: int | str) -> bytes:
    """0x70: steady shoulder-light colour."""
    value = COLORS[color] if isinstance(color, str) else color
    return bytes((0x70, _u8(value, "colour", 0, 7)))


def cmd_blink(color1: int | str, color2: int | str, speed: str = "slow") -> bytes:
    """0x70: alternate two shoulder-light colours (slow/fast), or stop."""
    c1 = COLORS[color1] if isinstance(color1, str) else color1
    c2 = COLORS[color2] if isinstance(color2, str) else color2
    if {c1, c2} == {COLORS["blue"], COLORS["white"]}:
        # Blue/white alternation is the button's own pairing signal.
        raise ValueError("blue/white alternation is reserved for pairing")
    return bytes((0x70, _u8(c1, "colour", 0, 7), _u8(c2, "colour", 0, 7), BLINK_SPEED[speed]))


def cmd_reset_parameter() -> bytes:
    return bytes((0x5F,))


# ---------------------------------------------------------------- messages
@dataclass
class Message:
    kind: str                       # battery | trigger | cancel | param | raw | angles | unknown
    raw: bytes
    color: int | None = None
    event_id: int | None = None
    param: int | None = None
    battery: int | None = None
    device_type: int | None = None
    seq: int | None = None
    pressed: bool | None = None
    accel: int | None = None
    x: int | None = None
    y: int | None = None
    z: int | None = None
    voltage_byte: int | None = None
    angle_ranges: tuple | None = None

    @property
    def voltage(self) -> float | None:
        return None if self.voltage_byte is None else byte_to_voltage(self.voltage_byte)


def _s8(value: int) -> int:
    return value - 256 if value > 127 else value


def _s16(hi: int, lo: int) -> int:
    v = (hi << 8) | lo
    return v - 65536 if v > 32767 else v


def parse(packet: bytes | bytearray | Iterable[int]) -> Message:
    data = bytes(packet)
    if not data:
        return Message("unknown", data)
    head = data[0]
    if head == 0x51 and len(data) >= 4:
        return Message("battery", data, color=data[1], device_type=data[2], battery=data[3])
    if head == 0x5A and len(data) >= 4:
        return Message("trigger", data, color=data[1], event_id=data[2], param=data[3])
    if head == 0x5B and len(data) >= 3:
        return Message("cancel", data, color=data[1], event_id=data[2])
    if head == 0x5C and len(data) >= 4:
        return Message("param", data, color=data[1], event_id=data[2], param=data[3])
    if head == 0xD0 and len(data) >= 9:
        return Message("raw", data, color=data[1], seq=data[2], pressed=data[3] != 0,
                       accel=data[4], x=_s8(data[5]), y=_s8(data[6]), z=_s8(data[7]),
                       voltage_byte=data[8])
    if head == 0xF1 and len(data) >= 14 and data[1] == 0x61:
        vals = [_s16(data[i], data[i + 1]) for i in range(2, 14, 2)]
        # Divide by 2 and clamp to -128..127 before use (protocol docs).
        clamped = tuple(max(-128, min(127, int(v / 2))) for v in vals)
        return Message("angles", data, angle_ranges=clamped)
    return Message("unknown", data)


# ---------------------------------------------------------------- CSV log
LOG_FIELDS = ("t_mono", "t_wall", "button", "source", "kind", "event_id", "param", "color",
              "battery", "device_type", "seq", "pressed", "accel", "x", "y", "z",
              "voltage_byte", "voltage", "note", "hex")


class EventLog:
    """Append-only CSV event log. Thread-safe; every row is flushed at once."""
    def __init__(self, path: Path, clock: Callable[[], float] = time.monotonic):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.Lock()
        new = not self.path.exists() or self.path.stat().st_size == 0
        self._fh = open(self.path, "a", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._fh, fieldnames=LOG_FIELDS)
        if new:
            self._writer.writeheader()
            self._fh.flush()

    def _row(self, button: str, source: str, kind: str, **values) -> dict:
        row = {k: "" for k in LOG_FIELDS}
        row.update({"t_mono": f"{self._clock():.6f}",
                    "t_wall": _dt.datetime.now().isoformat(timespec="milliseconds"),
                    "button": button, "source": source, "kind": kind})
        for key, value in values.items():
            if key in row and value is not None:
                row[key] = int(value) if isinstance(value, bool) else value
        return row

    def write(self, button: str, source: str, kind: str, **values) -> None:
        row = self._row(button, source, kind, **values)
        with self._lock:
            if self._fh.closed:
                return
            self._writer.writerow(row)
            self._fh.flush()

    def message(self, button: str, msg: Message) -> None:
        self.write(button, "rx", msg.kind, event_id=msg.event_id, param=msg.param, color=msg.color,
                   battery=msg.battery, device_type=msg.device_type, seq=msg.seq,
                   pressed=msg.pressed, accel=msg.accel, x=msg.x, y=msg.y, z=msg.z,
                   voltage_byte=msg.voltage_byte,
                   voltage=None if msg.voltage is None else f"{msg.voltage:.2f}",
                   note="" if msg.angle_ranges is None else " ".join(map(str, msg.angle_ranges)),
                   hex=msg.raw.hex())

    def command(self, button: str, packet: bytes, note: str = "") -> None:
        self.write(button, "tx", "command", note=note, hex=bytes(packet).hex())

    def marker(self, kind: str, note: str = "", button: str = "") -> None:
        """Operator/harness marker: segment boundaries, tallies, observations."""
        self.write(button, "marker", kind, note=note)

    def state(self, button: str, kind: str, note: str = "") -> None:
        self.write(button, "state", kind, note=note)

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()


_INT_FIELDS = ("event_id", "param", "color", "battery", "device_type", "seq", "pressed",
               "accel", "x", "y", "z", "voltage_byte")


def read_log(path: Path) -> list[dict]:
    """Rows of an event log with numeric fields converted (empty -> None)."""
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            row = dict(raw)
            row["t_mono"] = float(row["t_mono"])
            for key in _INT_FIELDS:
                row[key] = int(row[key]) if row.get(key) not in (None, "") else None
            row["voltage"] = float(row["voltage"]) if row.get("voltage") not in (None, "") else None
            rows.append(row)
    return rows


# ---------------------------------------------------------------- BLE link
@dataclass
class FoundButton:
    name: str
    address: str
    rssi: int | None = None


async def discover(timeout: float = 8.0, scanner=None) -> list[FoundButton]:
    """PawPrint buttons currently advertising (by name prefix 47L120)."""
    if scanner is None:
        from bleak import BleakScanner
        scanner = BleakScanner
    found = await scanner.discover(timeout=timeout, return_adv=True)
    entries = found.values() if isinstance(found, dict) else ((d, None) for d in found)
    buttons = []
    for device, adv in entries:
        name = (getattr(adv, "local_name", None) or getattr(device, "name", None) or "").strip()
        if name.upper().startswith(NAME_PREFIX):
            rssi = getattr(adv, "rssi", None)
            buttons.append(FoundButton(name, str(device.address), rssi))
    buttons.sort(key=lambda b: -(b.rssi if b.rssi is not None else -999))
    return buttons


class PawPrintLink:
    """One connected PawPrint. Logs everything it sends and receives.

    ``on_message(label, message)`` and ``on_disconnect(label)`` are called on
    the event loop thread.
    """
    def __init__(self, label: str, address: str, log: EventLog, *, client_factory=None,
                 on_message: Callable[[str, Message], None] | None = None,
                 on_disconnect: Callable[[str], None] | None = None,
                 indicator: int = DEFAULT_INDICATOR):
        self.label = label
        self.address = address
        self.log = log
        self.client_factory = client_factory
        self.on_message = on_message
        self.on_disconnect = on_disconnect
        self.indicator = indicator
        self.client = None
        self.mode: bytes = mode_none()
        self.last_battery: int | None = None
        self.last_message_at: float | None = None
        self.log_raw_every = 1          # log 1 in N raw (D0) rows; other messages are always logged
        self._raw_count = 0
        self._light: bytes | None = None

    @property
    def is_connected(self) -> bool:
        return bool(self.client is not None and self.client.is_connected)

    def _disconnected(self, _client=None) -> None:
        self.log.state(self.label, "disconnected")
        if self.on_disconnect is not None:
            self.on_disconnect(self.label)

    def _notify(self, _sender, data) -> None:
        msg = parse(bytes(data))
        self.last_message_at = time.monotonic()
        if msg.kind == "battery":
            self.last_battery = msg.battery
        if msg.kind == "raw":
            self._raw_count += 1
            if self._raw_count % max(1, int(self.log_raw_every)) == 0:
                self.log.message(self.label, msg)
        else:
            self.log.message(self.label, msg)
        if self.on_message is not None:
            self.on_message(self.label, msg)

    async def write(self, packet: bytes, note: str = "") -> None:
        if self.client is None:
            raise ConnectionError(f"{self.label} not connected")
        self.log.command(self.label, packet, note)
        await asyncio.wait_for(self.client.write_gatt_char(CHAR_WRITE, bytes(packet), response=True),
                               timeout=3.0)

    async def connect(self) -> None:
        if self.client_factory is None:
            from bleak import BleakClient
            self.client_factory = BleakClient
        self.client = self.client_factory(self.address, disconnected_callback=self._disconnected,
                                          timeout=15.0)
        await self.client.connect()
        self.log.state(self.label, "connected", note=self.address)
        # Required: a 0x50 command immediately after connecting.
        await self.write(cmd_mode(self.mode, self.indicator), "init after connect")
        await asyncio.wait_for(self.client.start_notify(CHAR_NOTIFY, self._notify), timeout=5.0)
        # Again, now that notifications are on, so the 0x51 battery reply is captured.
        await self.write(cmd_mode(self.mode, self.indicator), "init (battery report)")
        if self._light is not None:
            await self.write(self._light, "restore light")

    async def reconnect(self) -> None:
        """New connection; the current mode is re-sent as the required 0x50."""
        await self.close()
        await self.connect()

    async def set_mode(self, config: bytes, note: str = "") -> None:
        self.mode = bytes(config)
        await self.write(cmd_mode(self.mode, self.indicator), note or "set mode")

    async def set_light(self, color: int | str) -> None:
        self._light = cmd_light(color)
        await self.write(self._light, f"light {color}")

    async def blink(self, color1, color2, speed: str = "slow") -> None:
        self._light = cmd_blink(color1, color2, speed)
        await self.write(self._light, f"blink {color1}/{color2} {speed}")

    async def request_battery(self) -> None:
        """Re-sending the current 0x50 makes the button answer with 0x51."""
        await self.write(cmd_mode(self.mode, self.indicator), "battery request")

    async def close(self) -> None:
        client, self.client = self.client, None
        if client is None:
            return
        try:
            if client.is_connected:
                try:
                    await asyncio.wait_for(client.stop_notify(CHAR_NOTIFY), timeout=2.0)
                except Exception:
                    pass
                await client.disconnect()
        except Exception:
            pass
