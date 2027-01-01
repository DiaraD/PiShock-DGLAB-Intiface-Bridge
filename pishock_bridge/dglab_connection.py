"""DG-LAB BLE bonding, persistent reconnection and optional output hosting.

The write driver is in dglab_output.py; no automatic output on pairing.
Runs an asyncio event loop on its own thread for the lifetime of the GUI.
Windows reconnection may use a paired-device WinRT GATT fallback when the
peripheral no longer advertises outside pairing mode.
"""
from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import link_load

ADDRESS_RE = re.compile(r"^(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$")


@dataclass(frozen=True)
class RememberedDevice:
    address: str
    kind: str
    label: str

    def __post_init__(self):
        if not ADDRESS_RE.fullmatch(self.address):
            raise ValueError("Invalid Bluetooth address")
        if self.kind not in {"Opossum vibration controller (V1)", "DG-LAB Coyote e-stim 3.0",
                             "DG-LAB Coyote e-stim 2.0", "DG-LAB Pawprint button sensor",
                             "DG-LAB Civet edging sensor"}:
            raise ValueError("Unrecognized DG-LAB device type")
        if not 1 <= len(self.label) <= 80:
            raise ValueError("Invalid device label")

    def serialize(self) -> dict:
        return {"address": self.address.upper().replace("-", ":"),
                "kind": self.kind, "label": self.label}

    @classmethod
    def parse(cls, item: dict) -> "RememberedDevice":
        return cls(str(item["address"]), str(item["kind"]), str(item["label"]))


class WindowsPairedGATT:
    """WinRT GATT client using the OS paired-device cache (no advertisement scan).

    The session is not a BleakClient; it implements the minimal async BLE API
    used by DGOutputDriver: write_gatt_char, start_notify and stop_notify.
    Windows-only; the implementation cannot be exercised in Linux tests.
    """
    def __init__(self, device, service, session):
        self.device, self.service, self.session = device, service, session
        self._characteristics = {}
        self._notifications = {}

    @property
    def is_connected(self) -> bool:
        from winrt.windows.devices.bluetooth import BluetoothConnectionStatus
        return self.device.connection_status == BluetoothConnectionStatus.CONNECTED

    async def _characteristic(self, char_uuid: str):
        import uuid
        from winrt.windows.devices.bluetooth import BluetoothCacheMode
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattCommunicationStatus
        key = char_uuid.lower()
        if key in self._characteristics:
            return self._characteristics[key]
        result = await self.service.get_characteristics_async(BluetoothCacheMode.UNCACHED)
        if result.status != GattCommunicationStatus.SUCCESS:
            raise ConnectionError(f'Windows GATT characteristic enumeration: {result.status}')
        found = next((ch for ch in result.characteristics if ch.uuid == uuid.UUID(key)), None)
        if found is None:
            raise ConnectionError(f'DG-LAB GATT characteristic {key} not available')
        self._characteristics[key] = found
        return found

    async def write_gatt_char(self, char_uuid: str, data: bytes, response=True):
        from winrt.windows.storage.streams import Buffer
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattWriteOption, GattCommunicationStatus
        characteristic = await self._characteristic(char_uuid)
        payload = bytes(data)
        buffer = Buffer(len(payload))
        buffer.length = len(payload)
        with memoryview(buffer) as view:
            view[:] = payload
        choice = GattWriteOption.WRITE_WITH_RESPONSE if response else GattWriteOption.WRITE_WITHOUT_RESPONSE
        result = await characteristic.write_value_with_result_and_option_async(buffer, choice)
        if result.status != GattCommunicationStatus.SUCCESS:
            raise ConnectionError(f'Windows GATT write returned {result.status}')

    async def start_notify(self, char_uuid: str, callback):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCommunicationStatus, GattClientCharacteristicConfigurationDescriptorValue as CCCD)
        characteristic = await self._characteristic(char_uuid)
        key = char_uuid.lower()
        if key in self._notifications:
            return
        def on_value(sender, args):
            with memoryview(args.characteristic_value) as frame:
                callback(sender, bytes(frame))
        token = characteristic.add_value_changed(on_value)
        try:
            status = await characteristic.write_client_characteristic_configuration_descriptor_async(CCCD.NOTIFY)
            if status != GattCommunicationStatus.SUCCESS:
                raise ConnectionError(f'Windows GATT notification subscription: {status}')
        except Exception:
            characteristic.remove_value_changed(token)
            raise
        self._notifications[key] = (characteristic, token)

    async def stop_notify(self, char_uuid: str):
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattClientCharacteristicConfigurationDescriptorValue as CCCD)
        key = char_uuid.lower()
        if key not in self._notifications:
            return
        characteristic, token = self._notifications.pop(key)
        characteristic.remove_value_changed(token)
        await characteristic.write_client_characteristic_configuration_descriptor_async(CCCD.NONE)

    async def disconnect(self):
        for key in list(self._notifications):
            try:
                await self.stop_notify(key)
            except Exception:
                pass
        self._characteristics.clear()
        if self.session is not None:
            self.session.maintain_connection = False
            self.session.close()
        if self.service is not None:
            self.service.close()
        self.device.close()


async def connect_paired_windows(address: str):
    """Use Windows' paired device cache instead of a fresh BLE scan.

    WinRT may still refuse connection if the device is not actually bonded to
    this PC, is connected to a phone, or has a stale/randomized identity.
    """
    from winrt.windows.devices.bluetooth import BluetoothLEDevice
    from winrt.windows.devices.bluetooth.genericattributeprofile import GattCommunicationStatus, GattSession
    from winrt.windows.devices.bluetooth import BluetoothCacheMode

    device = await BluetoothLEDevice.from_bluetooth_address_async(int(address.replace(":", "").replace("-", ""), 16))
    if device is None:
        raise ConnectionError("Not found in Windows Bluetooth cache; pair once with this PC")
    service = None
    session = None
    try:
        info = device.device_information
        if not info.pairing.is_paired:
            raise ConnectionError("Windows does not have a Bluetooth bond for this device; use Pair once")
        # Force a device round-trip: cached service metadata is not evidence of a live link.
        result = await device.get_gatt_services_async(BluetoothCacheMode.UNCACHED)
        if result.status != GattCommunicationStatus.SUCCESS or not result.services:
            raise ConnectionError(f"Windows could not read device GATT services ({result.status})")
        import uuid
        # The 180C service holds the write/notify characteristics of the Opossum,
        # Coyote 3.0, Pawprint and Civet; the Coyote 2.0 uses its own 955A180B
        # service. The first returned service may be Battery.
        wanted = (uuid.UUID('0000180c-0000-1000-8000-00805f9b34fb'),
                  uuid.UUID('955a180b-0fe2-f5aa-a094-84b8d4f3e8ad'))
        service = next((svc for want in wanted for svc in result.services if svc.uuid == want), None)
        if service is None:
            raise ConnectionError('Paired device does not expose a DG-LAB GATT service')
        # FromDeviceIdAsync takes a BluetoothDeviceId, not the service's id string ("expected a WinRT object,
        # not 'str'" in Diara's log: this fallback never worked).
        session = await GattSession.from_device_id_async(device.bluetooth_device_id)
        if session is None:
            raise ConnectionError("Windows could not maintain a GATT session")
        session.maintain_connection = True
        return WindowsPairedGATT(device, service, session)
    except Exception:
        if session is not None:
            session.close()
        if service is not None:
            service.close()
        device.close()
        raise


# One connection attempt at a time, across every device: parallel attempts from several workers are the
# hardest thing for a Windows Bluetooth adapter, and a busy adapter drops links it already holds.
CONNECT_GATE = threading.Lock()
BUTTON_WAITS = (2.0, 2.0, 2.0, 5.0)     # B1/B2: quick at first, then with air for the links that are still up
WAITING_FIRST: set = set()  # managers that go before every other reconnect (B1 and B2 while something runs)
CONNECT_TRY_S = 14.0        # Bleak's own limit for one connect: with five links up, 8 s was often not enough
CONNECT_LIMIT_S = 16.0      # the most one BLE connect may take, service discovery included
BATTERY = "00001500-0000-1000-8000-00805f9b34fb"      # one byte, percent (Coyote 3.0, Opossum)


# One search looks for every missing device at once. Searching for them one after the other (8 s each) meant a
# button could be awake and wait for a minute until its turn came, and then be asleep again.
SEARCH_S = 8.0
SEEN_S = 5.0                # a device seen this recently is connected without another search
EAGER_S = 180.0             # after the start, a drop or Reconnect: only EAGER_GAP_S between two searches
EAGER_GAP_S = 3.0
EAGER_BUSY_GAP_S = 8.0      # the same while other links are up: a search takes radio time from them
WANTED: dict[str, str] = {}             # address -> label of every device that should be connected and isn't
SEEN: dict[str, tuple] = {}             # address -> (when, the advertising device)
SIGNAL: dict[str, int] = {}             # address -> dBm when it was found last (-50 strong, below -85 weak)
JUST_LOST: dict[str, float] = {}        # address -> when it broke off: asked for by address before anyone searches
MISSED: dict[str, float] = {}           # address -> end of the last search that looked for it in vain


class _FoundAnother(Exception):
    """The search found a device of another worker: that one connects now."""


async def search_for(addresses: set, timeout: float):
    """The first of these devices that advertises: (address, device), or None."""
    from bleak import BleakScanner

    def one_of_them(found, advertised):
        address = str(found.address).upper()
        if address not in addresses:
            return False
        SIGNAL[address] = getattr(advertised, "rssi", None)
        return True
    device = await BleakScanner.find_device_by_filter(one_of_them, timeout=timeout)
    return None if device is None else (str(device.address).upper(), device)


DIRECT_S = 6.0              # a try without a search: a link Windows still holds answers at once


def known_device(address: str, label: str):
    """The device by its address alone, without seeing it advertise.

    After a broken link Windows or the button can still hold it. The button then thinks it is connected (it blinks
    and reacts) and doesn't advertise, so no search ever finds it, and only restarting it by hand helped (Diara's
    B2 at the end of *Pull 5*). Windows can pick such a link up again when it is asked for the address."""
    from bleak.backends.device import BLEDevice
    return BLEDevice(address, label, None)


def _seen(address: str):
    entry = SEEN.get(address)
    return entry[1] if entry is not None and time.monotonic() - entry[0] < SEEN_S else None


def retry_delay(base: float, failures: int, longest: float = 120.0) -> float:
    """Seconds before the next reconnect: the normal interval first, then doubling up to two minutes, so a
    device that is off or out of range doesn't keep the adapter busy all session (once: 366 tries)."""
    if failures <= 2:
        return base
    return min(longest, base * 2 ** (failures - 2))


def _cancelled_from_outside() -> bool:
    """True when this task itself is being cancelled (shutdown). A CancelledError that comes out of a Bluetooth
    call without that is the Windows stack giving up on a connect: a failed attempt, not a reason to stop."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def link_details(client) -> str:
    """How Windows 11 set this link up, for the log. "" when it can't be read; never raises."""
    try:
        now = client._backend._requester.get_connection_parameters()
        return (f"link every {now.connection_interval * 1.25:g} ms, latency {now.connection_latency}, given up after "
                f"{now.link_timeout / 100:g} s")
    except Exception:
        return ""


def calm_link(client) -> tuple:
    """(request to keep, what was asked): ask Windows 11 for its "balanced" rhythm on this link.

    Windows sets every link up to meet every 15 ms (Diara's log): with six devices the radio has hardly a gap left,
    connecting one more times out and the weakest link breaks. A button needs ten messages a second at most. The
    request counts only as long as the object is kept. Raises when Windows or the link can't do it."""
    from winrt.windows.devices.bluetooth import BluetoothLEPreferredConnectionParameters
    wanted = BluetoothLEPreferredConnectionParameters.balanced
    request = client._backend._requester.request_preferred_connection_parameters(wanted)
    return request, (f"{wanted.min_connection_interval * 1.25:g} to {wanted.max_connection_interval * 1.25:g} ms, "
                     f"given up after {wanted.link_timeout / 100:g} s, answer {getattr(request.status, 'name', request.status)}")


async def pair_initial(address: str, scanner=None, client_factory=None, *, bond: bool = True):
    """Discover and bond a *named and explicitly selected* peripheral.

    Returns a connected BLE client that must remain on a running event loop.
    """
    if scanner is None:
        from bleak import BleakScanner
        scanner = BleakScanner
    device = await scanner.find_device_by_address(address, timeout=7.0)
    if device is None:
        raise ConnectionError("Device not advertising; enable pairing mode and press Pair within 20 seconds")
    if client_factory is None:
        from bleak import BleakClient
        client_factory = BleakClient
    # Only Coyote V3 with newer firmware is known to require an OS bond.
    # V2 and Opossum can support connection without Windows pairing.
    client = client_factory(device, pair=bond, timeout=30.0)
    await client.connect()
    if not client.is_connected:
        raise ConnectionError("Bluetooth connection was not established")
    return client


async def reconnect_remembered(address: str, *, device=None, limit: float | None = None, client_factory=None, winrt_connector=None, windows=False,
                               prefer_paired_cache=False):
    """Reconnect using BLE, then the Windows bonded GATT cache.

    Prefer the paired cache for newer Coyote V3 firmware, which may advertise
    anonymously after bonding. Otherwise, use an ordinary BLE connection first.
    Failure of either path is not a signal that the device needs a factory reset.
    """
    if client_factory is None:
        from bleak import BleakClient
        client_factory = BleakClient
    if winrt_connector is None:
        winrt_connector = connect_paired_windows
    failure_details = []
    methods = (["cache", "ble"] if windows and prefer_paired_cache
               else (["ble", "cache"] if windows else ["ble"]))
    for method in methods:
        try:
            if method == "cache":
                client = await asyncio.wait_for(winrt_connector(address), timeout=14.0)
                if not client.is_connected:
                    await client.disconnect()
                    raise ConnectionError("Windows GATT session was not connected")
                return client, "Windows paired-device cache"
            # With the device from a search Bleak connects at once; with an address it searches first.
            client = client_factory(device or address, pair=False, timeout=limit or CONNECT_TRY_S)
            try:
                # An overall limit: on Windows a connect (or its service discovery) can hang far past the
                # client's own timeout, and the device's worker then hangs with it (a test: 3.5 minutes).
                await asyncio.wait_for(client.connect(), timeout=limit or CONNECT_LIMIT_S)
                if not client.is_connected:
                    raise ConnectionError("BLE device did not connect")
            except BaseException:
                # A failed attempt must let go: Windows can keep a half-open attempt, and the device then
                # stops advertising ("not found" until pairing mode).
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=3.0)
                except BaseException:
                    pass
                raise
            return client, "BLE"
        except asyncio.CancelledError as exc:
            if _cancelled_from_outside():
                raise
            failure_details.append(f"{method}: connect cancelled by Windows ({str(exc)[:70]})")
        except Exception as exc:
            failure_details.append(f"{method}: {type(exc).__name__} ({str(exc)[:85]})")
    raise ConnectionError("; ".join(failure_details))


class DGConnectionManager:
    """One remembered DG-LAB device with an optional two-channel Intiface driver."""
    def __init__(self, event_queue: queue.Queue, remembered: RememberedDevice | None = None,
                 auto_connect: bool = True, connector: Callable | None = None,
                 pairer: Callable | None = None, retry_seconds: float = 12.0):
        self.events = event_queue
        self.actions: queue.Queue[tuple] = queue.Queue()
        self.remembered = remembered
        self.auto_connect = auto_connect
        self.once = False          # Reconnect pressed: connect this time even if it doesn't connect by itself
        self.connector = connector or reconnect_remembered
        self.pairer = pairer or pair_initial
        self.retry_seconds = retry_seconds
        self.preferred = 0         # 1: needed right now, retried often; 2: also before every other device;
                                   # -1: not needed by what runs now, so not searched for until it is over
        self.traffic = None        # link_load.Traffic while connected
        self._calm = None          # calm_link's request: dropped, and the link goes back to Windows' own rhythm
        self.battery: int | None = None
        self.eager_from = -1e9     # searched for often from then on, for EAGER_S
        self._counted = None       # (client, address) whose messages are counted
        self.misses = 0            # searches in vain since it was connected last
        self.direct = False        # it just broke off: first ask for it by address
        self.was_up = False        # it has been connected since the bridge started
        self.failures = 0          # reconnects that failed in a row: they space out (retry_delay)
        self.output_config = {'enabled': {'A': False, 'B': False},
                              'url': 'ws://127.0.0.1:54817', 'options': None,
                              'external': set(), 'pawprint': {}}
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        # Per-channel levels by control source ('intiface', 'api:3', 'osc', 'scene');
        # the writer streams the highest. Written from any thread.
        self._sources_lock = threading.Lock()
        self.sources: dict[str, dict[str, int]] = {'A': {}, 'B': {}}
        self._driver = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sensor = None

    # ---- levels from control sources (thread-safe) ---------------------------
    def set_level(self, channel: str, source: str, level: int):
        if channel not in ('A', 'B'):
            raise ValueError('Channel must be A or B')
        level = max(0, min(20, int(level)))
        with self._sources_lock:
            if level:
                self.sources[channel][source] = level
            else:
                self.sources[channel].pop(source, None)
            effective = max(self.sources[channel].values(), default=0)
            driver = self._driver
            if driver is not None:
                driver.levels[channel] = effective

    def release_source(self, source: str, channel: str | None = None):
        for ch in ((channel,) if channel else ('A', 'B')):
            self.set_level(ch, source, 0)

    def _clear_sources(self, keep=None, channel: str | None = None):
        keep = (keep,) if isinstance(keep, str) or keep is None else tuple(keep)
        with self._sources_lock:
            for ch in ((channel,) if channel else ('A', 'B')):
                self.sources[ch] = {k: v for k, v in self.sources[ch].items() if k in keep}
                if self._driver is not None:
                    self._driver.levels[ch] = max(self.sources[ch].values(), default=0)

    def sensor_command(self, packet: bytes) -> bool:
        """Send a command to a connected Pawprint (thread-safe). False if not connected."""
        sensor, loop = self._sensor, self._loop
        if sensor is None or loop is None:
            return False
        loop.call_soon_threadsafe(sensor.send, packet)
        return True

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name="DG-LAB-BLE-GATT")
        self.thread.start()

    def pair(self, candidate: RememberedDevice):
        self.actions.put(("pair", candidate))
        self._ensure_running()

    def _wait(self) -> float:
        """Seconds between two tries."""
        delay = retry_delay(self.retry_seconds, self.failures)
        if self.preferred == 2:
            return BUTTON_WAITS[min(self.failures, len(BUTTON_WAITS) - 1)]
        if self.preferred == 1:
            return 15.0 if self.failures <= 2 else 30.0
        if time.monotonic() - self.eager_from < EAGER_S:
            return min(delay, EAGER_BUSY_GAP_S if link_load.now() else EAGER_GAP_S)
        return delay

    def _link_works(self, client) -> bool:
        """Connected, and a sensor also answered in the last seconds (a button held down isn't asked, so it may be
        quiet). A toy whose link is dead fails on the next write, and that reconnects it by itself."""
        if client is None or not client.is_connected:
            return False
        if self._sensor is None or self.traffic is None or getattr(self._sensor, 'pressed', False):
            return True
        return time.monotonic() - self.traffic.last_got < 6.0

    def _my_turn(self, waited: float) -> bool:
        """B1 and B2 go first, but a button that stays away doesn't keep the rest waiting longer than a minute."""
        if self.preferred < 0 and not self.once:
            return False                 # every search takes radio time from the links that are in use
        if self.preferred == 2:
            WAITING_FIRST.add(id(self))
            return True
        return not WAITING_FIRST or waited > 60

    def prefer(self, level: int) -> None:
        self.preferred = level
        if level < 2:
            WAITING_FIRST.discard(id(self))
        if level > 0:
            self.failures = 0

    def reconnect(self):
        self.actions.put(("reconnect", None))
        self._ensure_running()

    def forget(self):
        self.actions.put(("forget", None))

    def release(self):
        """Let go of the Bluetooth link and stay off (still remembered) until reconnect(): frees the device's
        place on the adapter, and lets a PawPrint advertise again."""
        self.actions.put(("release", None))
        self._ensure_running()

    def set_auto_connect(self, value: bool):
        self.actions.put(("auto", bool(value)))

    def configure_outputs(self, enabled: dict, url: str, options, external=(), pawprint=None, session=()):
        """``session``: channels a running session chose on its Session page. Only the session's own levels
        pass there (not API/OSC/scenes), so *Allow external control* isn't needed for a session."""
        self.output_config = {'enabled': dict(enabled), 'url': url, 'options': options,
                              'external': set(external or ()), 'pawprint': dict(pawprint or {}),
                              'session': set(session or ())}
        sensor, loop = self._sensor, self._loop
        if sensor is not None and loop is not None and hasattr(sensor, 'configure'):
            try:   # sensor sensitivity etc. apply at once, without reconnecting
                loop.call_soon_threadsafe(sensor.configure, dict(pawprint or {}))
            except RuntimeError:
                pass
        self.actions.put(('configure', None))

    def shutdown(self):
        self._stop.set()
        WAITING_FIRST.discard(id(self))
        self.actions.put(("quit", None))

    def _thread_main(self):
        # The worker must never stay dead: on Diara's PC a Coyote's worker ended silently right after a drop
        # (an error that isn't an Exception), and from then on Reconnect and Reset Bluetooth went nowhere until
        # the app was restarted. Now it logs why and starts again.
        while not self._stop.is_set():
            try:
                asyncio.run(self._run())
                return
            except BaseException as exc:      # noqa: BLE001 - CancelledError too
                if self._stop.is_set():
                    return
                label = self.remembered.label if self.remembered else "DG-LAB device"
                self.events.put(("status", f"{label}: Bluetooth worker stopped ({type(exc).__name__}: "
                                           f"{str(exc)[:100]}); starting it again"))
                if self.remembered is not None:
                    self.events.put(("device-status", (self.remembered.address, "Disconnected")))
                self._driver = None
                self._sensor = None
                self._loop = None
                self._stop.wait(1.0)

    def _ensure_running(self):
        """Reconnect/Release/Pair on a worker that died anyway: start it again instead of queueing into nothing."""
        if self.thread is not None and not self.thread.is_alive() and not self._stop.is_set():
            self.thread = None
            self.start()

    async def _run(self):
        current = None
        active = None
        attempted = 0.0
        from .dglab_output import DGOutputDriver, OPOSSUM, COYOTE3, OUTPUT_KINDS, TICK_SECONDS
        from .dglab_virtual import dg_virtual_session, VIRTUAL_MODELS
        from .dglab_pawprint import PAWPRINT, PawprintSession
        from .dglab_civet import CIVET, CivetSession
        self._loop = asyncio.get_running_loop()
        virtual_models: dict[str, str] = {}
        sensor_task = None
        sensor_client = None
        failed_sensor_client = None

        async def stop_sensor():
            nonlocal sensor_task, sensor_client
            if sensor_task is not None:
                sensor_task.cancel()
                await asyncio.gather(sensor_task, return_exceptions=True)
            sensor_task = sensor_client = None
            self._sensor = None
        driver = None
        output_task = None
        virtual_tasks = {}
        output_client = None
        virtual_url = None
        failed_output_client = None
        unwritable_logged_client = None

        async def stop_output(clear: str | None = 'intiface'):
            nonlocal driver, output_task, output_client, virtual_url
            for task in virtual_tasks.values():
                task.cancel()
            if virtual_tasks:
                await asyncio.gather(*virtual_tasks.values(), return_exceptions=True)
            virtual_tasks.clear()
            if output_task is not None:
                # Let the regular 100 ms stream carry one zero-level frame before the
                # writer stops, so the controller is not left on its last level.
                # (Same packets as an Intiface 0; no extra command type.)
                try:
                    if (driver is not None and not output_task.done()
                            and output_client is not None and output_client.is_connected
                            and driver._last_levels and any(driver._last_levels)):
                        driver.levels = {'A': 0, 'B': 0}
                        await asyncio.sleep(TICK_SECONDS * 2.5)
                except Exception:
                    pass
                output_task.cancel()
                await asyncio.gather(output_task, return_exceptions=True)
                output_task = None
            driver = output_client = virtual_url = None
            self._driver = None
            # clear='all' (user action, shutdown): every source must send again.
            # clear='intiface' (link lost, channel off): Intiface sessions restart
            # and re-send; levels still held by a live API client, OSC or a running
            # scene resume when the writer comes back (they are released when that
            # client disconnects, the scene ends, or external control is turned off).
            if clear == 'all':
                self._clear_sources()
            elif clear == 'intiface':
                self.release_source('intiface')

        pending_request = None
        if self.remembered and (self.auto_connect or self.once):
            pending_request = ("reconnect", None)
        self.eager_from = time.monotonic()
        self.events.put(("status", "Disconnected"))
        try:
            while not self._stop.is_set():
                action = pending_request
                pending_request = None
                while True:
                    try:
                        new_action = self.actions.get_nowait()
                    except queue.Empty:
                        break
                    action = new_action
                if action:
                    cmd, arg = action
                    if cmd == "quit":
                        break
                    if cmd == "forget":
                        failed_output_client = None
                        await stop_output('all')
                        await stop_sensor()
                        if self.remembered is not None:
                            WANTED.pop(self.remembered.address.upper().replace('-', ':'), None)
                        self.remembered = None
                        self.auto_connect = False
                        if current is not None:
                            await self._release_link(current)
                        current = active = None
                        self.events.put(("status", "Forgotten (no DG-LAB device selected)"))
                    elif cmd == "release":
                        failed_output_client = None
                        await stop_output('all')
                        await stop_sensor()
                        self.auto_connect = False
                        self.once = False
                        if current is not None:
                            await self._release_link(current)
                        current = active = None
                        if self.remembered is not None:
                            self.events.put(("device-status", (self.remembered.address, "Released")))
                            self.events.put(("status", f"{self.remembered.label}: Bluetooth released"))
                    elif cmd == "auto":
                        self.auto_connect = bool(arg)
                    elif (cmd == "pair" and current is not None and current.is_connected
                          and active is not None and arg.address.upper() == active.address.upper()):
                        # Pair on a device that is already connected dropped a good link (Diara's log: the
                        # Coyote connected, Pair closed it, and it then wasn't advertising any more).
                        self.events.put(("status", f"{arg.label}: already connected; Pair is not needed"))
                    elif cmd == "pair":
                        failed_output_client = None
                        await stop_output('all')
                        await stop_sensor()
                        if current is not None:
                            await self._release_link(current)
                        current = active = None
                        self.events.put(("status", "Pairing selected DG-LAB device with this PC…"))
                        try:
                            # Ask Windows to bond only for newer Coyote V3; other
                            # DG-LAB models may be connectable without bonding.
                            if self.pairer is pair_initial:
                                current = await self.pairer(arg.address, bond=arg.kind.endswith("3.0"))
                            else:
                                current = await self.pairer(arg.address)
                            if not current.is_connected:
                                raise ConnectionError("Pairing returned no GATT connection")
                            active = arg
                            self.remembered = arg
                            self.auto_connect = True
                            attempted = time.monotonic()
                            self.events.put(("remembered", arg))
                            self.events.put(("device-status", (arg.address, "Connected")))
                            self.events.put(("status", f"Connected and remembered: {arg.label}"))
                        except (Exception, asyncio.CancelledError) as exc:
                            if isinstance(exc, asyncio.CancelledError) and _cancelled_from_outside():
                                raise
                            self.events.put(("device-status", (arg.address, "Connection failed")))
                            self.events.put(("status", f"{arg.label}: Initial connection failed: {type(exc).__name__}: {str(exc)[:165]}"))
                    elif cmd == "reconnect" and self.remembered and self._link_works(current):
                        # Reconnect closed a good link, and a PawPrint that was let go can't be found again until it
                        # is held (Diara's log, 2027-01-01: pressed while the search still ran, B1 and B2 came and
                        # were closed a second later).
                        self.events.put(("status", f"{self.remembered.label}: already connected; Reconnect is not needed"))
                    elif cmd == "reconnect" and self.remembered:
                        self.eager_from = time.monotonic()
                        self.once = True
                        self.failures = 0
                        failed_output_client = None
                        failed_sensor_client = None
                        await stop_output('all')
                        await stop_sensor()
                        attempted = 0.0
                        if current is not None:
                            await self._release_link(current)
                        current = active = None
                if current is not None and not current.is_connected:
                    self._link_lost()
                    self.direct = True
                    self.eager_from = time.monotonic()
                    failed_output_client = None
                    await stop_output()
                    await stop_sensor()
                    await self._release_link(current, quiet=True)
                    current = active = None
                    label = self.remembered.label if self.remembered else "DG-LAB controller"
                    if self.remembered:
                        self.events.put(("device-status", (self.remembered.address, "Disconnected")))
                    self.events.put(("status", f"{label}: Bluetooth disconnected; " + (
                        "reconnect pending" if self.auto_connect else "press Reconnect to connect it again")))
                missing = current is None and self.remembered is not None and (self.auto_connect or self.once)
                shared = self.connector is reconnect_remembered      # the real Bluetooth, not a test's stand-in
                seen, due = None, time.monotonic() - attempted >= (0.0 if self.once else self._wait())
                if shared and self.remembered is not None:
                    here = self.remembered.address.upper().replace('-', ':')
                    if missing and (self.preferred >= 0 or self.once):
                        WANTED[here] = self.remembered.label
                        seen = _seen(here)
                        if MISSED.get(here, -1e9) > attempted:       # another worker's search looked for it too
                            attempted = MISSED[here]
                            self.failures += 1
                            self.misses += 1
                            self.once = False
                            due = False
                            self.events.put(("device-status", (self.remembered.address, "Retry pending")))
                        elif due and seen is None:                   # someone else's device waits to be connected
                            due = not any(_seen(a) for a in list(SEEN) if a in WANTED)
                            due = due and (self.direct or not any(
                                a in WANTED and time.monotonic() - t < 15 for a, t in list(JUST_LOST.items())))
                    else:
                        WANTED.pop(here, None)
                if (missing and (seen is not None or (due and self._my_turn(time.monotonic() - attempted)))
                        and CONNECT_GATE.acquire(blocking=False)):
                    before = attempted
                    attempted = time.monotonic()
                    another = False
                    try:
                        import sys
                        if shared:
                            by_address = seen is None and (self.direct or (
                                self.misses % 3 == 2 if self.was_up else self.misses % 10 == 9))
                            self.direct = False
                            JUST_LOST.pop(here, None)
                            if by_address:
                                self.misses += 1
                                self.events.put(("status", f"Asking Windows for {self.remembered.label} without a search "
                                                 "(it may think it is still connected)…"))
                                link_load.searching(self.remembered.label)
                                current, method = await self.connector(
                                    self.remembered.address, limit=DIRECT_S, windows=(sys.platform == "win32"),
                                    device=known_device(self.remembered.address, self.remembered.label),
                                    prefer_paired_cache=False)
                                method += ", without a search"
                            elif seen is None:
                                names = ", ".join(sorted(WANTED.values()))
                                self.events.put(("status", f"Searching for {names} (hold a PawPrint to wake it)…"))
                                link_load.searching(names)
                                found = await search_for(set(WANTED), SEARCH_S)
                                if found is None:
                                    MISSED.update(dict.fromkeys(WANTED, time.monotonic()))
                                    self.misses += 1
                                elif found[0] != here:
                                    SEEN[found[0]] = (time.monotonic(), found[1])
                                    raise _FoundAnother
                                else:
                                    seen = found[1]
                            SEEN.pop(here, None)
                            if by_address:
                                pass
                            elif seen is None and not self.remembered.kind.endswith("3.0"):
                                raise ConnectionError("not found; is it on and awake?")
                            elif seen is not None:
                                strength = SIGNAL.get(here)
                                self.events.put(("status", f"Reconnecting {self.remembered.label} without pairing mode…"
                                                 + (f" (signal {strength} dBm)" if strength is not None else "")))
                                link_load.searching(self.remembered.label)
                                current, method = await self.connector(
                                    self.remembered.address, device=seen, windows=(sys.platform == "win32"),
                                    prefer_paired_cache=False)
                            else:         # a bonded Coyote 3.0 can advertise without its name or address
                                current, method = await asyncio.wait_for(
                                    connect_paired_windows(self.remembered.address), 14.0), "Windows paired-device cache"
                        else:
                            self.events.put(("status", f"Reconnecting {self.remembered.label} without pairing mode…"))
                            link_load.searching(self.remembered.label)
                            current, method = await self.connector(
                                self.remembered.address, windows=(sys.platform == "win32"))
                        if not current.is_connected:
                            raise ConnectionError("Bluetooth GATT not connected")
                        active = self.remembered
                        self.once = False
                        self.failures = self.misses = 0
                        self.was_up = True
                        self.events.put(("device-status", (active.address, "Connected")))
                        WAITING_FIRST.discard(id(self))
                        self.events.put(("status", f"Connected: {active.label} using {method}"))
                        note = link_details(current)
                        if note:
                            self.events.put(("status", f"{active.label}: {note}"))
                    except _FoundAnother:
                        another = True           # not a failure, and its own turn comes right after that one
                    except (Exception, asyncio.CancelledError) as exc:
                        if isinstance(exc, asyncio.CancelledError) and _cancelled_from_outside():
                            raise
                        current = None
                        self.once = False
                        self.failures += 1
                        wait = self._wait()
                        self.events.put(("device-status", (self.remembered.address, "Retry pending")))
                        self.events.put(("status", f"{self.remembered.label}: Reconnection unsuccessful "
                                         f"({type(exc).__name__}: {str(exc)[:140]}); "
                                         + (f"next try in {wait:.0f} s" if self.auto_connect else
                                            "press Reconnect to try again")))
                    finally:
                        # the pause counts from the end of a search, not its start
                        attempted = before if another else time.monotonic()
                        link_load.search_over()
                        CONNECT_GATE.release()
                self._count_link(current, active)
                cfg = self.output_config
                enabled = cfg['enabled']
                supported = active is not None and active.kind in OUTPUT_KINDS
                writable = current is not None and hasattr(current, 'write_gatt_char')
                # Intiface sessions for exposed channels; the BLE writer also runs
                # for channels only allowed for external control (API/OSC/scenes).
                wanted = set(ch for ch in ('A', 'B') if enabled.get(ch)) if supported and writable else set()
                permitted = set(cfg.get('external', ())) & {'A', 'B'}
                for_session = set(cfg.get('session', ())) & {'A', 'B'}
                external = (permitted | for_session) if supported and writable else set()
                for ch in ('A', 'B'):
                    if ch not in permitted:   # permission off: drop API/OSC/scene levels (kept while reconnecting)
                        self._clear_sources(keep=('intiface', 'session', 'session-pulse') if ch in for_session
                                            else 'intiface',
                                            channel=ch)
                writer_wanted = wanted | external
                if (active is not None and active.kind in (PAWPRINT, CIVET) and writable and current.is_connected
                        and current is not failed_sensor_client):
                    if sensor_task is None or sensor_client is not current:
                        await stop_sensor()
                        addr = active.address
                        opts = cfg.get('pawprint', {})   # this device's sensor options
                        if active.kind == PAWPRINT:
                            sensor = PawprintSession(
                                current, lambda kind, data, a=addr: self.events.put(('pawprint', (a, kind, data))),
                                color=int(opts.get('color', 1)),
                                motion_threshold=int(opts.get('motion_threshold', 40)),
                                long_press_ms=int(opts.get('long_press_ms', 800)),
                                detection=opts.get('detection', 'trigger'),
                                tilt_threshold=int(opts.get('tilt_threshold', 30)),
                                tilt_reference=opts.get('tilt_reference'))
                            sensor.motion_events = bool(opts.get('motion_events', True))
                        else:
                            sensor = CivetSession(
                                current, lambda kind, data, a=addr: self.events.put(('civet', (a, kind, data))),
                                squeeze_kpa=float(opts.get('squeeze_kpa', 10)))
                        sensor.traffic = self.traffic
                        sensor_task = asyncio.create_task(sensor.run())
                        sensor_client = current
                        self._sensor = sensor
                        self.events.put(('output-state', (addr, 'Sensor stream starting')))
                    elif sensor_task.done():
                        err = sensor_task.exception() if not sensor_task.cancelled() else None
                        self.events.put(('status', f'{active.label}: sensor stream ended: '
                                                   f'{type(err).__name__}: {str(err)[:100]}'))
                        self.events.put(('output-state', (active.address, f'Sensor stream ended: {type(err).__name__}')))
                        failed_sensor_client = current
                        await stop_sensor()
                if current is not None and any(enabled.values()) and not writable and output_task is None and current is not unwritable_logged_client:
                    # Current GATT adapter must implement write_gatt_char.
                    self.events.put(('status', f'{active.label}: Paired cache connected, but writable BLE link unavailable'))
                    unwritable_logged_client = current
                if writer_wanted and current is not failed_output_client and (driver is None or output_client is not current):
                    await stop_output(None)
                    addr = active.address
                    driver = DGOutputDriver(current, active.kind, lambda msg: self.events.put(('status', msg)),
                                            cfg['options'],
                                            on_frame=lambda frame, a=addr: self.events.put(('output-frame', (a, frame))))
                    driver.traffic = self.traffic
                    with self._sources_lock:   # a new writer (e.g. after a reconnect) resumes held levels
                        for ch in ('A', 'B'):
                            driver.levels[ch] = max(self.sources[ch].values(), default=0)
                        self._driver = driver
                    output_client = current
                    output_task = asyncio.create_task(driver.run())
                    self.events.put(('output-state', (active.address, 'BLE writer starting')))
                if driver is not None:
                    if cfg['options'] is not None and driver.options != cfg['options']:
                        driver.options = cfg['options']
                        driver._last_levels = None  # new strength target gets applied once
                    if virtual_url is not None and virtual_url != cfg['url']:
                        for task in virtual_tasks.values():
                            task.cancel()
                        await asyncio.gather(*virtual_tasks.values(), return_exceptions=True)
                        virtual_tasks.clear()
                    virtual_url = cfg['url']
                    if output_task.done():
                        err = output_task.exception() if not output_task.cancelled() else None
                        self.events.put(('status', f'{active.label}: DG output worker ended: {type(err).__name__}: {str(err)[:100]}'))
                        self.events.put(('output-state', (active.address, f'BLE writer ended: {type(err).__name__}: {str(err)[:100]}')))
                        failed_output_client = current  # report error; no blind output retry on same BLE link
                        await stop_output()
                        if err is not None:
                            # A writer that failed means the link is gone, even when Windows still reports it
                            # connected ("the object has been closed"): drop it, show it as disconnected, and
                            # let the normal reconnect build a fresh link. Before, the device stayed "Connected"
                            # and every level went nowhere.
                            self._link_lost()
                            self.direct = True
                            await stop_sensor()
                            await self._release_link(current, quiet=True)
                            address, label = active.address, active.label
                            current = active = None
                            failed_output_client = None
                            attempted = time.monotonic() - self.retry_seconds + 1.0   # try again in about 1 s
                            self.events.put(("device-status", (address, "Disconnected")))
                            self.events.put(("status", f"{label}: the Bluetooth link failed while writing; "
                                             + ("reconnecting" if self.auto_connect else
                                                "press Reconnect to connect it again")))
                            await asyncio.sleep(0.1)
                            continue
                    else:
                        for channel in ('A', 'B'):
                            key = channel
                            letter = ((cfg['options'].models.get(key) if cfg['options'] is not None
                                       and hasattr(cfg['options'], 'models') else None)
                                      or VIRTUAL_MODELS[active.kind][key][0])
                            if key in virtual_tasks and virtual_models.get(key) != letter:
                                # New "Shows as" model: re-register this channel only.
                                self.set_level(key, 'intiface', 0)
                                virtual_tasks[key].cancel()
                                await asyncio.gather(virtual_tasks.pop(key), return_exceptions=True)
                            if key not in wanted and key in virtual_tasks:
                                self.set_level(key, 'intiface', 0)
                                virtual_tasks[key].cancel()
                                await asyncio.gather(virtual_tasks.pop(key), return_exceptions=True)
                            if key in wanted and key not in virtual_tasks:
                                virtual_models[key] = letter
                                virtual_tasks[key] = asyncio.create_task(dg_virtual_session(
                                    cfg['url'], active.address, active.kind, key,
                                    lambda ch, lvl: self.set_level(ch, 'intiface', lvl),
                                    lambda msg: self.events.put(('status', msg)),
                                    on_state=lambda ch, st, a=active.address:
                                        self.events.put(('intiface-state', (a, ch, st))),
                                    model=letter))
                        if not writer_wanted:
                            await stop_output()
                await asyncio.sleep(0.1)
        finally:
            await stop_output('all')
            await stop_sensor()
            self._count_link(None, None)
            if self.remembered is not None:
                WANTED.pop(self.remembered.address.upper().replace('-', ':'), None)
            if current is not None:
                await self._release_link(current)

    def _count_link(self, current, active) -> None:
        """Start counting on a new link; stop (without calling it a drop) when it was let go on purpose."""
        if current is None or active is None:
            if self._counted is not None:
                link_load.link_down(self._counted[1])
            self._counted = self.traffic = self._calm = None
        elif self._counted is None or self._counted[0] is not current:
            self._counted = (current, active.address)
            self.traffic = link_load.link_up(active.address, active.label)
            self.battery = None
            if self.connector is reconnect_remembered:
                asyncio.get_running_loop().create_task(self._settle(current, active))

    async def _settle(self, client, device) -> None:
        """A moment after connecting: the calmer rhythm, then what Windows made of it, and the battery, for the log.
        The Coyote keeps the fast rhythm: it is the link that breaks, so the others make room for it."""
        try:
            await asyncio.sleep(2.0)
            if not device.kind.startswith("DG-LAB Coyote"):
                try:
                    self._calm, asked = calm_link(client)
                    self.events.put(("status", f"{device.label}: asked for a calmer link, {asked}"))
                    await asyncio.sleep(4.0)
                    self.events.put(("status", f"{device.label}: now {link_details(client) or 'unknown'}"))
                except Exception as exc:
                    self.events.put(("status", f"{device.label}: no calmer link ({type(exc).__name__}: {str(exc)[:80]})"))
            if "Pawprint" not in device.kind and client.is_connected:
                try:
                    data = await asyncio.wait_for(client.read_gatt_char(BATTERY), timeout=5.0)
                    if data and data[0] <= 100:
                        self.battery = int(data[0])
                        self.events.put(("status", f"{device.label}: battery {self.battery} %"))
                except Exception as exc:
                    self.events.put(("status", f"{device.label}: battery unknown ({type(exc).__name__})"))
        except Exception:
            pass

    def _link_lost(self) -> None:
        """A link that broke by itself: log what was going on, and pass it on (a story puts it in its report)."""
        if self.remembered is not None and self.connector is reconnect_remembered:
            JUST_LOST[self.remembered.address.upper().replace('-', ':')] = time.monotonic()
        drop = link_load.link_down(self._counted[1]) if self._counted is not None else None
        self._counted = self.traffic = self._calm = None
        if drop is not None:
            battery = getattr(self._sensor, 'battery', None) or self.battery
            if battery is not None:
                drop["battery"] = battery
            self.events.put(("link-drop", drop))
            self.events.put(("status", f"{drop['device']}: {link_load.describe(drop)}"))

    async def _release_link(self, client, quiet: bool = False) -> bool:
        """Disconnect and say whether it worked. A link Windows still holds after the bridge is gone keeps the
        device's place on the adapter, and a PawPrint then needs pairing mode to be found again."""
        label = self.remembered.label if self.remembered else "DG-LAB device"
        try:
            await asyncio.wait_for(client.disconnect(), timeout=3.0)
            if not quiet:
                self.events.put(("status", f"{label}: Bluetooth link closed"))
            return True
        except Exception as exc:
            self.events.put(("status", f"{label}: Bluetooth link NOT closed cleanly "
                                       f"({type(exc).__name__}: {str(exc)[:80]})"))
            return False


class DGMultiConnectionManager:
    """Independent retained GATT connections for each remembered DG-LAB unit.

    Each underlying manager retries on disconnection. Both
    Opossum and Coyote can remain remembered and connected simultaneously.
    Never automatically pairs or forgets a separate device.
    """
    def __init__(self, events: queue.Queue, remembered: list[RememberedDevice] | None = None,
                 auto_connect: bool = True, manager_factory=None):
        self.events = events
        self.auto_connect = auto_connect
        self.manager_factory = manager_factory or DGConnectionManager
        self.managers: dict[str, DGConnectionManager] = {}
        self.devices: dict[str, RememberedDevice] = {}
        self._started = False
        self.output_enabled = {}
        self.output_url = 'ws://127.0.0.1:54817'
        self.output_options = None
        self.output_external: dict = {}
        self.pawprint_config: dict = {}
        self.manual: set[str] = set()      # remembered, but connected only when Reconnect is pressed
        for item in remembered or []:
            self._ensure(item)

    def _ensure(self, device: RememberedDevice, remembered: bool = True):
        """Return the device's manager, creating it if needed.

        ``remembered=False`` is used for a first pairing attempt: the manager
        is created idle (no auto-reconnect) and the device only becomes
        remembered once pairing succeeds (see :meth:`confirm`). A failed
        pairing therefore never leaves a phantom device retrying forever.
        """
        key = device.address.upper().replace('-', ':')
        if key in self.managers:
            if remembered or key in self.devices:
                self.devices[key] = device
            return self.managers[key]
        manager = self.manager_factory(self.events, remembered=device if remembered else None,
                                       auto_connect=self.auto_connect and key not in self.manual)
        if remembered:
            self.devices[key] = device
        self.managers[key] = manager
        self._configure(key, manager)
        if self._started:
            manager.start()
        return manager

    def start(self):
        self._started = True
        for manager in self.managers.values():
            manager.start()

    def pair(self, device: RememberedDevice):
        self._ensure(device, remembered=False).pair(device)

    def confirm(self, device: RememberedDevice):
        """Record a successfully paired device as remembered."""
        key = device.address.upper().replace('-', ':')
        if key in self.managers:
            self.devices[key] = device
        else:
            self._ensure(device)

    def is_remembered(self, address: str) -> bool:
        return address.upper().replace('-', ':') in self.devices

    def prefer(self, needed: dict) -> None:
        """{address: 1 or 2}: devices something needs right now. The others aren't searched for meanwhile (they
        stay connected if they are); with nothing needed everything goes back to normal."""
        rest = -1 if needed else 0
        for address, manager in self.managers.items():
            if hasattr(manager, 'prefer'):
                manager.prefer(needed.get(address.upper(), rest))

    def reconnect(self, address: str | None = None):
        if address is None:
            targets = self.managers.values()
        else:
            targets = [self.managers[address.upper().replace('-', ':')]] if address.upper().replace('-', ':') in self.managers else []
        for manager in targets:
            manager.reconnect()

    def forget(self, address: str):
        key = address.upper().replace('-', ':')
        manager = self.managers.pop(key, None)
        self.devices.pop(key, None)
        if manager:
            manager.shutdown()

    def set_auto_connect(self, value: bool):
        self.auto_connect = bool(value)
        for key, manager in self.managers.items():
            manager.set_auto_connect(bool(value) and key not in self.manual)

    def set_manual(self, addresses) -> None:
        """Devices that stay remembered but don't reconnect by themselves: each one takes a place on the
        Bluetooth adapter, and an unused one can push out a device the session needs."""
        self.manual = {str(a).upper().replace('-', ':') for a in addresses or ()}
        for key, manager in self.managers.items():
            want = self.auto_connect and key not in self.manual
            if self._started:
                manager.set_auto_connect(want)
            else:
                manager.auto_connect = want

    def set_device_auto(self, address: str, value: bool) -> None:
        key = address.upper().replace('-', ':')
        manual = set(self.manual)
        manual.discard(key) if value else manual.add(key)
        self.set_manual(manual)

    def configure_outputs(self, enabled: dict, url: str, options, external: dict | None = None,
                          pawprint: dict | None = None, session: dict | None = None):
        """``external``: address -> channels allowed for API/OSC/scenes;
        ``pawprint``: address -> sensor settings (colour, motion threshold)."""
        self.output_enabled = {address.upper().replace('-', ':'): dict(channels)
                               for address, channels in enabled.items()}
        self.output_url = url
        self.output_options = options
        self.output_external = {a.upper().replace('-', ':'): set(c) for a, c in (external or {}).items()}
        self.pawprint_config = {a.upper().replace('-', ':'): dict(c) for a, c in (pawprint or {}).items()}
        self.output_session = {a.upper().replace('-', ':'): set(c) for a, c in (session or {}).items()}
        for address, manager in self.managers.items():
            self._configure(address, manager)

    def configure_sensors(self, pawprint: dict) -> None:
        """New sensor settings only, and only for the sensors whose settings changed (a story switches modes)."""
        before = self.pawprint_config
        self.pawprint_config = {a.upper().replace('-', ':'): dict(c) for a, c in pawprint.items()}
        for address, manager in self.managers.items():
            if self.pawprint_config.get(address) != before.get(address):
                self._configure(address, manager)

    def _configure(self, address, manager):
        if not hasattr(manager, 'configure_outputs'):
            return
        options = self.output_options.get(address) if isinstance(self.output_options, dict) else self.output_options
        try:
            manager.configure_outputs(self.output_enabled.get(address, {}), self.output_url, options,
                                      external=self.output_external.get(address, set()),
                                      pawprint=self.pawprint_config.get(address, {}),
                                      session=getattr(self, 'output_session', {}).get(address, set()))
        except TypeError:  # older/fake managers without external control
            manager.configure_outputs(self.output_enabled.get(address, {}), self.output_url, options)

    def set_level(self, address: str, channel: str, source: str, level: int) -> bool:
        manager = self.managers.get(address.upper().replace('-', ':'))
        if manager is None or not hasattr(manager, 'set_level'):
            return False
        manager.set_level(channel, source, level)
        return True

    def release_source(self, source: str) -> None:
        for manager in self.managers.values():
            if hasattr(manager, 'release_source'):
                manager.release_source(source)

    def sensor_command(self, address: str, packet: bytes) -> bool:
        manager = self.managers.get(address.upper().replace('-', ':'))
        return bool(manager is not None and hasattr(manager, 'sensor_command') and manager.sensor_command(packet))

    def shutdown(self, wait: float = 0.0) -> list[str]:
        """Stop every worker; with ``wait`` > 0, give each a chance to close its
        Bluetooth link cleanly (so the controller can advertise again at once).
        Returns the names of devices whose worker was still busy when time ran out."""
        import time as _time
        for manager in self.managers.values():
            manager.shutdown()
        deadline = _time.monotonic() + wait
        for manager in self.managers.values():
            thread = getattr(manager, 'thread', None)
            remaining = deadline - _time.monotonic()
            if thread is not None and remaining > 0:
                thread.join(timeout=remaining)
        return [self.devices[k].label if k in self.devices else k for k, m in self.managers.items()
                if getattr(m, 'thread', None) is not None and m.thread.is_alive()]

    def release(self, address: str | None = None) -> None:
        targets = (self.managers.values() if address is None else
                   [m for k, m in self.managers.items() if k == address.upper().replace('-', ':')])
        for manager in targets:
            if hasattr(manager, 'release'):
                manager.release()
